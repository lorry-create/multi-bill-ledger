"""自动同步核心服务：同步令牌、平台连接器、任务调度、文件与结构化流水安全自动入账。"""

from __future__ import annotations

import calendar
import json
import logging
import re
import uuid
from datetime import date, datetime, timedelta
from pathlib import PurePath

from sqlalchemy import case, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import models
from ..config import Settings
from ..contracts import (
    Category,
    ClassificationSource,
    ConfirmInput,
    ConfirmResult,
    ConfirmRow,
    ErrorDetails,
    FieldError,
    IngestionMethod,
    Issue,
    Source,
    TransactionDraft,
    TransactionInput,
)
from ..crypto import CryptoError, decrypt_json, encrypt_bytes, encrypt_json, file_digest
from ..db import as_utc, begin_sqlite_write, utcnow
from ..deps import SyncAuthContext
from ..errors import ApiError
from ..intelligence.bank_parser import decrypt_pdf_in_memory, parse_bank_rows
from ..intelligence.base import (
    ISSUE_DUPLICATE_EXISTING,
    IntelligenceFailure,
    IntelligenceProvider,
    assert_one_result_per_row,
)
from ..intelligence.fallback import FallbackIntelligence, parse_occurred_at
from ..intelligence.tables import find_header, index_of, load_table
from ..security import new_token, token_fingerprint
from ..sync_schemas import (
    AgentConnectorConfig,
    AgentFileIngestResult,
    AgentHeartbeatInput,
    AgentHeartbeatOutput,
    AgentPendingRun,
    AgentRecordsIngestInput,
    AgentRecordsIngestResult,
    AgentRunUpdateInput,
    SyncConnectorItem,
    SyncConnectorList,
    SyncConnectorPatch,
    SyncConnectorStatus,
    SyncMonthlyRunCreateInput,
    SyncMonthlyRunGroup,
    SyncRunCreateInput,
    SyncRunItem,
    SyncRunList,
    SyncRunStatus,
    SyncTokenCreated,
    SyncTokenItem,
    SyncTokenList,
    SyncTriggerType,
)
from . import accounts as accounts_service
from . import imports
from .dedupe import CST, month_index

logger = logging.getLogger("app.services.sync")

SYNC_TOKEN_PREFIX = "mbl_sync_"
_BROWSER_INGEST_PREFIX = "browser:"
_MAIL_INGEST_PREFIX = "mail:"
_BROWSER_FILE_PREFIXES = {
    Source.wechat: ("微信支付账单流水文件", "微信支付账单明细", "微信支付账单"),
    Source.alipay: ("alipay_record", "支付宝"),
}
AGENT_ONLINE_TTL_SECONDS = 90
_ACTIVE_RUN_LOCK_MINUTES = 15
_WECHAT_RANGE_DATE = re.compile(
    r"(起始时间|终止时间)\s*[:：]\s*[\[［]?\s*(\d{4}[-/]\d{1,2}[-/]\d{1,2})(?!\d)"
)

_DEFAULT_CRONS = {
    Source.alipay.value: "0 10 1 * *",
    Source.wechat.value: "*/5 * * * *",
}

_ACTIVE_RUN_STATUSES = {
    SyncRunStatus.queued.value,
    SyncRunStatus.waiting_login.value,
    SyncRunStatus.running.value,
}

_TERMINAL_RUN_STATUSES = {
    SyncRunStatus.completed.value,
    SyncRunStatus.needs_review.value,
    SyncRunStatus.failed.value,
}


# ---------------------------------------------------------------- 辅助函数


def _not_found(message: str = "资源不存在") -> ApiError:
    return ApiError("RESOURCE_NOT_FOUND", 404, message, ErrorDetails())


def _is_recent(ts, ttl_seconds: int = AGENT_ONLINE_TTL_SECONDS) -> bool:  # noqa: ANN001
    utc_ts = as_utc(ts)
    if utc_ts is None:
        return False
    return (utcnow() - utc_ts).total_seconds() <= ttl_seconds


def _decode_detail(key: str, encrypted_detail: str | None) -> tuple[str | None, str | None]:
    if not encrypted_detail:
        return None, None
    try:
        data = decrypt_json(key, encrypted_detail)
        if not isinstance(data, dict):
            return None, None
        return data.get("error_code"), data.get("message")
    except CryptoError:
        return None, None


def _encode_detail(key: str, error_code: str | None, message: str | None) -> str | None:
    if not error_code and not message:
        return None
    return encrypt_json(key, {"error_code": error_code, "message": message})


def _unbound_active_run():
    run = models.SyncRun
    return (run.import_batch_id.is_(None)) & (run.status.in_(_ACTIVE_RUN_STATUSES))


def _run_age_anchor():
    return func.coalesce(models.SyncRun.started_at, models.SyncRun.created_at)


def _expire_sync_runs(db: Session, user_id: str, key: str) -> None:
    run = models.SyncRun
    now = utcnow()
    legacy_queue = (
        run.monthly_request_id.is_not(None) & run.target_end_month.is_(None)
        & (run.status == SyncRunStatus.queued.value)
    )
    expired = (
        (run.user_id == user_id) & _unbound_active_run()
        & (legacy_queue | (_run_age_anchor() <= now - timedelta(minutes=_ACTIVE_RUN_LOCK_MINUTES)))
    )
    if db.scalar(select(run.id).where(expired).limit(1)) is None:
        return
    sources = db.scalars(
        update(run).where(expired).values(
            status=SyncRunStatus.failed.value,
            finished_at=now,
            encrypted_detail=case(
                (legacy_queue, _encode_detail(key, "SYNC_MONTHLY_QUEUE_REPLACED", "旧版逐月排队任务已停止，请按新版账期重新提交。")),
                else_=_encode_detail(key, "SYNC_RUN_TIMEOUT", "同步任务等待或运行超时。确认桌面助手与支付平台已就绪后，请重试。"),
            ),
        ).returning(run.source)
    ).all()
    connector = models.SyncConnector
    if sources:
        remaining_waits = select(run.source).where(
            run.user_id == user_id, run.status == SyncRunStatus.waiting_login.value,
        )
        db.execute(
            update(connector).where(
                connector.user_id == user_id,
                connector.source.in_(set(sources)),
                connector.source.not_in(remaining_waits),
                connector.agent_status == SyncConnectorStatus.waiting_login.value,
            ).values(agent_status=SyncConnectorStatus.online.value, updated_at=now)
        )
    db.commit()


def _run_not_active() -> ApiError:
    return ApiError("SYNC_RUN_NOT_ACTIVE", 409, "同步任务已结束，请从同步历史重新发起。")


def _get_ingest_run(
    db: Session, auth: SyncAuthContext, run_id: str, source: Source, key: str,
) -> models.SyncRun:
    _expire_sync_runs(db, auth.user.id, key)
    run = db.get(models.SyncRun, run_id)
    if run is None or run.user_id != auth.user.id or run.source != source.value:
        raise _not_found("同步任务不存在")
    if run.monthly_request_id and run.token_id != auth.token.id:
        raise _not_found("同步任务不存在")
    if run.import_batch_id is None and run.status not in _ACTIVE_RUN_STATUSES:
        raise _run_not_active()
    return run


def _reserve_ingest_run(db: Session, run: models.SyncRun, auth: SyncAuthContext) -> None:
    now = utcnow()
    result = db.execute(
        update(models.SyncRun).where(
            models.SyncRun.id == run.id, _unbound_active_run(),
            _run_age_anchor() > now - timedelta(minutes=_ACTIVE_RUN_LOCK_MINUTES),
        ).values(
            status=SyncRunStatus.running.value, token_id=auth.token.id, started_at=_run_age_anchor(),
        )
    )
    if result.rowcount != 1:
        raise _run_not_active()


def _check_wechat_file_period(data: bytes, filename: str, target_month: str) -> None:
    mismatch = ApiError(
        "WECHAT_BILL_PERIOD_MISMATCH", 422,
        f"微信账单文件的账期与 {target_month} 不符或无法确认。请重新申请该月账单后重试。",
    )
    try:
        rows = load_table(data, filename)
        table = find_header(rows, ("交易时间", "交易单号"))
    except IntelligenceFailure as exc:
        raise mismatch from exc
    preamble = "\n".join(" ".join(row) for row in rows[:table.header_line - 1])
    bounds = _WECHAT_RANGE_DATE.findall(preamble)
    if len(bounds) != 2 or [label for label, _ in bounds] != ["起始时间", "终止时间"]:
        raise mismatch
    first, last = (parse_occurred_at(raw) for _, raw in bounds)
    if first is None or last is None:
        raise mismatch
    start, end = first.date(), last.date()
    today = utcnow().astimezone(CST).date()
    if (
        start.strftime("%Y-%m") != target_month or end.strftime("%Y-%m") != target_month
        or start.day != 1 or end > today
        or (end.strftime("%Y-%m") != today.strftime("%Y-%m")
            and end.day != calendar.monthrange(end.year, end.month)[1])
    ):
        raise mismatch
    column = index_of(table.header, "交易时间")
    if column is None:
        raise mismatch
    for row in table.rows:
        occurred = parse_occurred_at(row[column]) if column < len(row) else None
        if occurred is None or not start <= occurred.date() <= end:
            raise mismatch


def _to_token_item(row: models.SyncToken) -> SyncTokenItem:
    exp = as_utc(row.expires_at)
    expired = exp is not None and exp <= utcnow()
    online = row.revoked_at is None and not expired and _is_recent(row.last_seen_at)
    return SyncTokenItem(
        id=row.id,
        name=row.name,
        token_prefix=row.token_prefix,
        created_at=as_utc(row.created_at),
        expires_at=exp,
        last_seen_at=as_utc(row.last_seen_at),
        revoked_at=as_utc(row.revoked_at),
        expired=expired,
        online=online,
    )


def _to_run_item(
    row: models.SyncRun,
    key: str,
    *,
    review_completed: bool = False,
    encrypted_confirmation: str | None = None,
    can_delete: bool = False,
) -> SyncRunItem:
    error_code, message = _decode_detail(key, row.encrypted_detail)
    status = SyncRunStatus(row.status)
    imported_count = row.imported_count
    skipped_duplicate_count = row.skipped_duplicate_count
    needs_review_count = row.needs_review_count
    if review_completed:
        status = SyncRunStatus.completed
        needs_review_count = 0
        error_code = None
        # Reused runs link to the batch without claiming its newly created transactions.
        if row.idempotency_key is not None:
            message = None
            if encrypted_confirmation:
                try:
                    result = ConfirmResult.model_validate(decrypt_json(key, encrypted_confirmation))
                except (CryptoError, ValueError):
                    logger.warning("无法读取同步批次确认快照: %s", row.import_batch_id)
                else:
                    imported_count = result.created_count
                    skipped_duplicate_count = result.duplicate_count
    return SyncRunItem(
        id=row.id,
        source=Source(row.source),
        trigger_type=SyncTriggerType(row.trigger_type),
        browser_upload=row.token_id is None and (row.idempotency_key or "").startswith(_BROWSER_INGEST_PREFIX),
        target_month=row.target_month,
        target_end_month=row.target_end_month,
        monthly_request_id=row.monthly_request_id,
        account_id=row.account_id,
        status=status,
        import_batch_id=row.import_batch_id,
        fetched_count=row.fetched_count,
        imported_count=imported_count,
        skipped_duplicate_count=skipped_duplicate_count,
        needs_review_count=needs_review_count,
        error_code=error_code,
        message=message,
        created_at=as_utc(row.created_at),
        started_at=as_utc(row.started_at),
        finished_at=as_utc(row.finished_at),
        can_delete=can_delete,
    )


# ---------------------------------------------------------------- 令牌管理


def create_token(
    db: Session,
    user_id: str,
    name: str,
    *,
    expires_in_days: int | None = None,
) -> SyncTokenCreated:
    cleaned = name.strip()
    if not cleaned:
        raise ApiError(
            "VALIDATION_ERROR",
            422,
            "设备名称不能为空",
            ErrorDetails(
                fields=[FieldError(field="name", row_id=None, code="NAME_REQUIRED", message="设备名称不能为空")]
            ),
        )
    now = utcnow()
    expires_at = (
        now + timedelta(days=expires_in_days) if expires_in_days is not None else None
    )
    plain = f"{SYNC_TOKEN_PREFIX}{new_token()}"
    row = models.SyncToken(
        id=str(uuid.uuid4()),
        user_id=user_id,
        name=cleaned,
        token_prefix=plain[:16],
        token_hash=token_fingerprint(plain),
        created_at=now,
        expires_at=expires_at,
    )
    db.add(row)
    db.commit()
    return SyncTokenCreated(
        id=row.id,
        name=row.name,
        token_prefix=row.token_prefix,
        plain_token=plain,
        created_at=as_utc(row.created_at),
        expires_at=as_utc(row.expires_at),
        last_seen_at=None,
        revoked_at=None,
        expired=False,
        online=False,
    )


def list_tokens(db: Session, user_id: str) -> SyncTokenList:
    rows = db.scalars(
        select(models.SyncToken)
        .where(models.SyncToken.user_id == user_id)
        .order_by(models.SyncToken.created_at.desc())
    ).all()
    return SyncTokenList(items=[_to_token_item(row) for row in rows])


def revoke_token(db: Session, user_id: str, token_id: str) -> None:
    row = db.get(models.SyncToken, token_id)
    if row is None or row.user_id != user_id:
        raise _not_found("同步令牌不存在")
    if row.revoked_at is None:
        row.revoked_at = utcnow()
        db.commit()


# ---------------------------------------------------------------- 连接器管理


def ensure_connectors(db: Session, user_id: str) -> dict[str, models.SyncConnector]:
    existing = db.scalars(
        select(models.SyncConnector).where(models.SyncConnector.user_id == user_id)
    ).all()
    by_source = {row.source: row for row in existing}
    changed = False
    for source in (Source.alipay.value, Source.wechat.value):
        if source not in by_source:
            row = models.SyncConnector(
                id=str(uuid.uuid4()),
                user_id=user_id,
                source=source,
                enabled=True,
                auto_confirm=True,
                schedule_cron=_DEFAULT_CRONS[source],
                agent_status=SyncConnectorStatus.offline.value,
                updated_at=utcnow(),
            )
            db.add(row)
            by_source[source] = row
            changed = True
    if changed:
        db.commit()
    return by_source


def _agent_presence(db: Session, user_id: str) -> tuple[bool, object]:
    now = utcnow()
    tokens = db.scalars(
        select(models.SyncToken).where(
            models.SyncToken.user_id == user_id,
            models.SyncToken.revoked_at.is_(None),
        )
    ).all()
    last_seen = None
    for tok in tokens:
        exp = as_utc(tok.expires_at)
        if exp is not None and exp <= now:
            continue
        ts = as_utc(tok.last_seen_at)
        if ts is not None and (last_seen is None or ts > last_seen):
            last_seen = ts
    return _is_recent(last_seen), last_seen


def list_connectors(db: Session, user_id: str) -> SyncConnectorList:
    by_source = ensure_connectors(db, user_id)
    agent_online, last_seen = _agent_presence(db, user_id)
    items: list[SyncConnectorItem] = []
    for source in (Source.alipay, Source.wechat):
        row = by_source[source.value]
        effective_status = (
            SyncConnectorStatus(row.agent_status)
            if agent_online
            else SyncConnectorStatus.offline
        )
        items.append(
            SyncConnectorItem(
                source=source,
                enabled=row.enabled,
                auto_confirm=row.auto_confirm,
                schedule_cron=row.schedule_cron,
                agent_status=effective_status,
                last_synced_month=row.last_synced_month,
                last_synced_at=as_utc(row.last_synced_at),
            )
        )
    return SyncConnectorList(
        agent_online=agent_online,
        agent_last_seen_at=last_seen,
        items=items,
    )


def patch_connector(
    db: Session, user_id: str, source: Source, payload: SyncConnectorPatch
) -> SyncConnectorItem:
    by_source = ensure_connectors(db, user_id)
    row = by_source[source.value]
    if payload.enabled is not None:
        row.enabled = payload.enabled
    if payload.auto_confirm is not None:
        row.auto_confirm = payload.auto_confirm
    if payload.schedule_cron is not None:
        row.schedule_cron = payload.schedule_cron.strip()
    row.updated_at = utcnow()
    db.commit()

    agent_online, _ = _agent_presence(db, user_id)
    effective_status = (
        SyncConnectorStatus(row.agent_status)
        if agent_online
        else SyncConnectorStatus.offline
    )
    return SyncConnectorItem(
        source=source,
        enabled=row.enabled,
        auto_confirm=row.auto_confirm,
        schedule_cron=row.schedule_cron,
        agent_status=effective_status,
        last_synced_month=row.last_synced_month,
        last_synced_at=as_utc(row.last_synced_at),
    )


# ---------------------------------------------------------------- Web 同步任务管理


def _pingan_card_tail(db: Session, user_id: str, account_id: str | None, key: str) -> str:
    problem = ApiError("PINGAN_ACCOUNT_INVALID", 422, "请选择已启用且填写卡尾号的平安借记卡。")
    if not account_id:
        raise problem
    account = accounts_service.load_owned_account(db, user_id, account_id)
    if account.bank_code != "pingan" or account.account_type != "debit" or not account.enabled:
        raise problem
    try:
        tail = decrypt_json(key, account.encrypted_payload).get("card_last4")
    except CryptoError:
        raise problem from None
    if not isinstance(tail, str) or not re.fullmatch(r"[0-9]{4}", tail):
        raise problem
    return tail


def _lock_desktop_queue(db: Session, user_id: str) -> None:
    begin_sqlite_write(db)
    db.execute(select(models.User.id).where(models.User.id == user_id).with_for_update())


def create_run(
    db: Session, user_id: str, payload: SyncRunCreateInput, key: str
) -> SyncRunItem:
    _expire_sync_runs(db, user_id, key)
    bank = payload.source == Source.bank
    if bank:
        if not payload.target_month or not "1000-01" <= payload.target_month <= utcnow().astimezone(CST).strftime("%Y-%m"):
            raise ApiError("PINGAN_PERIOD_INVALID", 422, "请选择当前月或更早的平安银行账期。")
    elif payload.account_id is not None:
        raise ApiError("VALIDATION_ERROR", 422, "此平台不接受银行账户参数。")
    else:
        ensure_connectors(db, user_id)
    _lock_desktop_queue(db, user_id)
    if bank:
        _pingan_card_tail(db, user_id, payload.account_id, key)
    existing = db.scalars(
        select(models.SyncRun).where(
            models.SyncRun.user_id == user_id,
            models.SyncRun.source == payload.source.value,
            models.SyncRun.status.in_(_ACTIVE_RUN_STATUSES),
        )
    ).all()
    for row in existing:
        if bank or row.monthly_request_id or row.target_month == payload.target_month:
            raise ApiError(
                "SYNC_RUN_IN_PROGRESS",
                409,
                "该平台已有正在进行的同步任务，请稍候查看结果",
                ErrorDetails(),
            )

    run = models.SyncRun(
        id=str(uuid.uuid4()),
        user_id=user_id,
        source=payload.source.value,
        trigger_type=SyncTriggerType.manual.value,
        auto_confirm=not bank and not payload.require_review,
        target_month=payload.target_month,
        account_id=payload.account_id,
        status=SyncRunStatus.queued.value,
        created_at=utcnow(),
    )
    db.add(run)
    db.commit()
    return _to_run_item(run, key)


def _select_run_history(user_id: str):
    run, batch = models.SyncRun, models.ImportBatch
    # The batch is authoritative after manual confirmation, including older history.
    return (
        select(run, batch.id, batch.encrypted_confirm_result)
        .outerjoin(
            batch,
            (run.import_batch_id == batch.id)
            & (run.user_id == batch.user_id)
            & (run.status == SyncRunStatus.needs_review.value)
            & (batch.status == imports.STATUS_COMPLETED),
        )
        .where(run.user_id == user_id)
    )


def _monthly_run_group(db: Session, user_id: str, request_id: str, key: str) -> SyncMonthlyRunGroup:
    run = models.SyncRun
    result = db.execute(_select_run_history(user_id).where(run.monthly_request_id == request_id)
                        .order_by(run.target_month, run.id))
    return SyncMonthlyRunGroup(request_id=request_id, items=[
        _to_run_item(row, key, review_completed=batch_id is not None, encrypted_confirmation=confirmation)
        for row, batch_id, confirmation in result
    ])


def create_monthly_runs(
    db: Session, user_id: str, payload: SyncMonthlyRunCreateInput, key: str,
) -> SyncMonthlyRunGroup:
    start, end = payload.start_month, payload.end_month
    first_year, first_month = map(int, start.split("-"))
    last_year, last_month = map(int, end.split("-"))
    span = (last_year - first_year) * 12 + last_month - first_month + 1
    if payload.source == Source.wechat:
        raise ApiError("SYNC_MONTHS_INVALID", 422, "电脑微信每次请选择一个月。")
    if not 1 <= span <= 3 or start < "1000-01" or end > utcnow().astimezone(CST).strftime("%Y-%m"):
        raise ApiError("SYNC_MONTHS_INVALID", 422, "请选择最多 3 个连续月份，结束月份不得晚于当前月。")
    if payload.source != Source.bank and payload.account_id is not None:
        raise ApiError("VALIDATION_ERROR", 422, "此平台不接受银行账户参数。")

    _expire_sync_runs(db, user_id, key)
    request_id = str(payload.request_id)
    _lock_desktop_queue(db, user_id)
    existing = _monthly_run_group(db, user_id, request_id, key)
    if existing.items:
        item = existing.items[0]
        if (len(existing.items) != 1 or item.target_month != start or item.target_end_month != end
            or item.source != payload.source or item.account_id != payload.account_id):
            raise ApiError("IDEMPOTENCY_CONFLICT", 409, "此次提交编号已用于其他账期或账户，请重新选择。")
        return existing
    if payload.source == Source.bank:
        _pingan_card_tail(db, user_id, payload.account_id, key)
    run = models.SyncRun
    if db.scalar(select(run.id).where(run.user_id == user_id, run.source == payload.source.value,
                                        run.status.in_(_ACTIVE_RUN_STATUSES)).limit(1)):
        raise ApiError("SYNC_RUN_IN_PROGRESS", 409, "该平台已有正在进行的同步任务，请稍候查看结果。")
    row = run(
        id=str(uuid.uuid4()), user_id=user_id, source=payload.source.value,
        trigger_type=SyncTriggerType.manual.value, auto_confirm=False, target_month=start, target_end_month=end,
        monthly_request_id=request_id, account_id=payload.account_id,
        status=SyncRunStatus.queued.value, created_at=utcnow(),
    )
    db.add(row)
    db.commit()
    return SyncMonthlyRunGroup(request_id=request_id, items=[_to_run_item(row, key)])


def get_monthly_runs(db: Session, user_id: str, request_id: str, key: str) -> SyncMonthlyRunGroup:
    _expire_sync_runs(db, user_id, key)
    group = _monthly_run_group(db, user_id, request_id, key)
    if not group.items:
        raise _not_found("多账期同步任务不存在")
    return group


def _failure_history_scope(user_id: str, *, source: Source | None = None, run_id: str | None = None):
    run = models.SyncRun
    scope = (
        (run.user_id == user_id)
        & (run.status == SyncRunStatus.failed.value)
        & (run.imported_count == 0)
        & run.history_deleted_at.is_(None)
    )
    if source is not None:
        scope &= run.source == source.value
    if run_id is not None:
        scope &= run.id == run_id
    return scope


def _failure_batch_ids(user_id: str):
    batch, transaction = models.ImportBatch, models.Transaction
    return select(batch.id).where(
        batch.user_id == user_id,
        batch.status == imports.STATUS_FAILED,
        batch.encrypted_confirm_result.is_(None),
        ~select(transaction.id).where(transaction.import_batch_id == batch.id).exists(),
    ).correlate(None)


def list_runs(
    db: Session,
    user_id: str,
    key: str,
    *,
    source: Source | None = None,
    status: SyncRunStatus | None = None,
    limit: int = 20,
) -> SyncRunList:
    _expire_sync_runs(db, user_id, key)
    run = models.SyncRun
    can_delete = _failure_history_scope(user_id, source=source) & or_(
        run.import_batch_id.is_(None), run.import_batch_id.in_(_failure_batch_ids(user_id)),
    )
    stmt = _select_run_history(user_id).where(or_(
        run.history_deleted_at.is_(None), run.status != SyncRunStatus.failed.value,
    )).add_columns(can_delete)
    if source is not None:
        stmt = stmt.where(models.SyncRun.source == source.value)
    if status is not None:
        effective_status = case(
            (models.ImportBatch.id.is_not(None), SyncRunStatus.completed.value),
            else_=models.SyncRun.status,
        )
        stmt = stmt.where(effective_status == status.value)
    stmt = stmt.order_by(models.SyncRun.created_at.desc()).limit(max(1, min(limit, 100)))
    return SyncRunList(
        items=[
            _to_run_item(
                row, key, review_completed=batch_id is not None,
                encrypted_confirmation=confirmation, can_delete=deletable,
            )
            for row, batch_id, confirmation, deletable in db.execute(stmt)
        ],
        deletable_failure_count=db.scalar(select(func.count()).select_from(run).where(can_delete)),
    )


def delete_failed_history(
    db: Session, user_id: str, *, source: Source | None = None, run_id: str | None = None,
) -> int:
    run, batch = models.SyncRun, models.ImportBatch
    begin_sqlite_write(db)
    scope = _failure_history_scope(user_id, source=source, run_id=run_id)
    # Lock linked batches before marking history so a concurrent retry or confirmation wins its own state check.
    batches = _failure_batch_ids(user_id).where(
        batch.id.in_(select(run.import_batch_id).where(scope, run.import_batch_id.is_not(None))),
    ).order_by(batch.id).with_for_update()
    result = db.execute(
        update(run).where(scope, or_(run.import_batch_id.is_(None), run.import_batch_id.in_(batches)))
        .values(history_deleted_at=utcnow())
        .execution_options(synchronize_session=False)
    )
    if run_id is not None and result.rowcount == 0:
        if db.scalar(select(run.id).where(run.id == run_id, run.user_id == user_id)) is None:
            raise _not_found("同步历史记录不存在")
        raise ApiError(
            "SYNC_HISTORY_STATE_CONFLICT", 409,
            "只能删除尚未清理且未产生入账交易的失败记录。已入账、待核对、排队中或进行中的记录无法删除。",
        )
    db.commit()
    return result.rowcount


def get_run(db: Session, user_id: str, run_id: str, key: str) -> SyncRunItem:
    _expire_sync_runs(db, user_id, key)
    match = db.execute(_select_run_history(user_id).where(models.SyncRun.id == run_id)).one_or_none()
    if match is None:
        raise _not_found("同步任务不存在")
    row, batch_id, confirmation = match
    return _to_run_item(
        row, key, review_completed=batch_id is not None, encrypted_confirmation=confirmation,
    )


# ---------------------------------------------------------------- Agent 心跳与状态回报


def agent_heartbeat(
    db: Session, auth: SyncAuthContext, payload: AgentHeartbeatInput, key: str
) -> AgentHeartbeatOutput:
    _expire_sync_runs(db, auth.user.id, key)
    now = utcnow()
    auth.token.last_seen_at = now
    by_source = ensure_connectors(db, auth.user.id)

    for src, report in payload.connectors.items():
        connector = by_source.get(src.value)
        if connector is None:
            continue
        connector.agent_status = report.status.value
        connector.updated_at = now

    claim_sources = [source for source, connector in by_source.items() if connector.enabled]
    if payload.can_collect_pingan:
        claim_sources.append(Source.bank.value)
    queued_runs = []
    if payload.claim_limit and claim_sources:
        # Account-wide lock also serializes claims made by two different desktop devices.
        _lock_desktop_queue(db, auth.user.id)
        run = models.SyncRun
        collecting = db.scalar(select(run.id).where(
            run.user_id == auth.user.id, _unbound_active_run(), run.status != SyncRunStatus.queued.value,
        ).limit(1))
        if not collecting:
            queue = select(run).where(
                run.user_id == auth.user.id, run.source.in_(claim_sources), run.status == SyncRunStatus.queued.value,
            )
            if not payload.can_collect_month_range:
                queue = queue.where(run.target_end_month.is_(None))
            queued_runs = db.scalars(queue.order_by(run.created_at, run.target_month, run.id).limit(1)).all()

    pending: list[AgentPendingRun] = []
    for run in queued_runs:
        connector = by_source.get(run.source)
        tail = None
        if run.source == Source.bank.value:
            try:
                tail = _pingan_card_tail(db, auth.user.id, run.account_id, key)
            except ApiError:
                db.execute(update(models.SyncRun).where(
                    models.SyncRun.id == run.id, models.SyncRun.status == SyncRunStatus.queued.value,
                ).values(status=SyncRunStatus.failed.value, finished_at=now,
                         encrypted_detail=_encode_detail(key, "PINGAN_ACCOUNT_INVALID", None)))
                continue
        claimed = db.execute(
            update(models.SyncRun).where(
                models.SyncRun.id == run.id, models.SyncRun.status == SyncRunStatus.queued.value,
            ).values(status=SyncRunStatus.running.value, token_id=auth.token.id, started_at=now)
        )
        if claimed.rowcount != 1:
            continue
        pending.append(
            AgentPendingRun(
                run_id=run.id,
                source=Source(run.source),
                target_month=run.target_month,
                target_end_month=run.target_end_month,
                auto_confirm=bool(connector and run.auto_confirm and connector.auto_confirm),
                account_last4=tail,
            )
        )

    db.commit()

    configs = {
        Source(src): AgentConnectorConfig(
            enabled=row.enabled,
            auto_confirm=row.auto_confirm,
            schedule_cron=row.schedule_cron,
        )
        for src, row in by_source.items()
    }
    return AgentHeartbeatOutput(
        server_time=now,
        pending_runs=pending,
        connector_configs=configs,
    )


def agent_update_run(
    db: Session,
    auth: SyncAuthContext,
    run_id: str,
    payload: AgentRunUpdateInput,
    key: str,
) -> SyncRunItem:
    _expire_sync_runs(db, auth.user.id, key)
    run = db.get(models.SyncRun, run_id)
    if run is None or run.user_id != auth.user.id:
        raise _not_found("同步任务不存在")
    if (run.source == Source.bank.value or run.monthly_request_id) and run.token_id != auth.token.id:
        raise _not_found("同步任务不存在")

    now = utcnow()
    by_source = ensure_connectors(db, auth.user.id)
    changes = {"status": payload.status.value, "token_id": auth.token.id}
    if payload.status in {SyncRunStatus.running, SyncRunStatus.waiting_login}:
        changes["started_at"] = _run_age_anchor()
    if payload.status.value in _TERMINAL_RUN_STATUSES:
        changes["finished_at"] = now
    if payload.error_code is not None or payload.message is not None:
        changes["encrypted_detail"] = _encode_detail(key, payload.error_code, payload.message)
    updated = db.execute(
        update(models.SyncRun).where(models.SyncRun.id == run.id, _unbound_active_run()).values(**changes)
    )
    if updated.rowcount != 1:
        raise _run_not_active()

    connector = by_source.get(run.source)
    if connector is not None:
        if payload.status == SyncRunStatus.waiting_login:
            connector.agent_status = SyncConnectorStatus.waiting_login.value
        elif payload.status == SyncRunStatus.running or payload.status.value in _TERMINAL_RUN_STATUSES:
            connector.agent_status = SyncConnectorStatus.online.value
        connector.updated_at = now

    db.commit()
    return _to_run_item(run, key)


# ---------------------------------------------------------------- Safe Auto-Confirm 核心逻辑


def _blocking_draft_issues(draft: TransactionDraft) -> list[Issue]:
    """返回会阻止自动入账的行级问题（已精确去重跳过的不算阻塞）。"""
    return [
        issue
        for issue in draft.issues
        if not (
            draft.duplicate_status == "duplicate"
            and issue.code == ISSUE_DUPLICATE_EXISTING
        )
    ]


def _can_auto_confirm_drafts(
    drafts: list[TransactionDraft],
    *,
    has_duplicate_file: bool,
    auto_confirm: bool,
) -> tuple[bool, list[TransactionDraft], list[TransactionDraft], str]:
    """判断是否满足 Safe Auto-Confirm 准入条件。

    返回：(是否允许自动确认, 待新增的 clean 行, 精确重复行, 阻塞原因)。
    """
    if not auto_confirm:
        return False, [], [], "用户已关闭自动入账，已生成待确认批次"
    if has_duplicate_file:
        return False, [], [], "检测到此前已上传过完全相同的账单文件，已转待复核"
    if not drafts:
        return False, [], [], "账单内未解析出有效交易行，已转待复核"

    clean: list[TransactionDraft] = []
    exact_dups: list[TransactionDraft] = []
    for draft in drafts:
        if draft.duplicate_status == "suspected":
            return False, [], [], "检测到疑似重复交易，已转人工复核"
        if draft.duplicate_status == "duplicate":
            exact_dups.append(draft)
            continue
        if _blocking_draft_issues(draft):
            return False, [], [], "存在字段缺失或解析异常行，已转人工复核"
        if (
            draft.occurred_at is None
            or draft.occurred_at.tzinfo is None
            or draft.amount_fen is None
            or draft.amount_fen < 1
            or draft.flow_type is None
            or not (draft.merchant or "").strip()
            or draft.category is None
        ):
            return False, [], [], "部分交易缺少必填字段，已转人工复核"
        clean.append(draft)

    return True, clean, exact_dups, ""


def _build_confirm_input(batch: models.ImportBatch, clean_drafts: list[TransactionDraft]) -> ConfirmInput:
    rows = [
        ConfirmRow(
            row_id=draft.row_id,
            transaction=TransactionInput(
                source_transaction_id=draft.source_transaction_id,
                occurred_at=draft.occurred_at,  # type: ignore[arg-type]
                amount_fen=draft.amount_fen,  # type: ignore[arg-type]
                currency="CNY",
                flow_type=draft.flow_type,  # type: ignore[arg-type]
                merchant=draft.merchant,
                description=draft.description,
                category=draft.category or Category.pending,
            ),
            allow_suspected_duplicate=False,
        )
        for draft in clean_drafts
    ]
    return ConfirmInput(
        request_id=f"autosync-{batch.id}",
        expected_version=batch.version,
        rows=rows,
    )


def _update_connector_cursor(
    db: Session,
    user_id: str,
    source: str,
    target_month: str | None,
    drafts: list[TransactionDraft],
) -> None:
    by_source = ensure_connectors(db, user_id)
    connector = by_source[source]
    now = utcnow()
    connector.last_synced_at = now
    months = [
        month_index(draft.occurred_at)
        for draft in drafts
        if draft.occurred_at is not None
    ]
    best_month = target_month or (max(months) if months else None)
    if best_month and (
        connector.last_synced_month is None or best_month >= connector.last_synced_month
    ):
        connector.last_synced_month = best_month
    connector.updated_at = now


def finalize_sync_batch(
    db: Session,
    batch: models.ImportBatch,
    settings: Settings,
) -> None:
    """在 ImportWorker 处理完批次后，若该批次来自自动同步则执行 Safe Auto-Confirm 并回写 SyncRun。"""
    run = db.scalar(
        select(models.SyncRun)
        .where(models.SyncRun.import_batch_id == batch.id)
        .order_by(models.SyncRun.idempotency_key.is_(None), models.SyncRun.created_at)
    )
    if run is None:
        return

    key = settings.data_encryption_key
    now = utcnow()

    if batch.status == imports.STATUS_FAILED:
        _, issues = imports.load_drafts(batch, key)
        err_code = issues[0].code if issues else "BATCH_FAILED"
        err_msg = issues[0].message if issues else "账单解析失败"
        run.status = SyncRunStatus.failed.value
        run.finished_at = now
        run.encrypted_detail = _encode_detail(key, err_code, err_msg)
        _commit_file_run(db, run, key)
        return

    if batch.status != imports.STATUS_PENDING_REVIEW:
        return

    contract_batch = imports.to_contract(batch, key, db=db)
    drafts = contract_batch.rows
    if (run.token_id is None and (run.idempotency_key or "").startswith(_BROWSER_INGEST_PREFIX)) or (
        (run.idempotency_key or "").startswith("pingan-desktop:")
    ):
        # A manual confirmation may have completed while the worker was finalizing.
        db.execute(
            update(models.SyncRun)
            .where(models.SyncRun.id == run.id, models.SyncRun.status != SyncRunStatus.completed.value)
            .values(
                status=SyncRunStatus.needs_review.value,
                fetched_count=len(drafts),
                needs_review_count=len(drafts),
                finished_at=now,
                encrypted_detail=None,
            )
        )
        db.commit()
        return
    run.fetched_count = len(drafts)

    allowed, clean, exact_dups, reason = _can_auto_confirm_drafts(
        drafts,
        has_duplicate_file=contract_batch.duplicate_match is not None,
        auto_confirm=bool(run.auto_confirm),
    )

    if not allowed:
        run.status = SyncRunStatus.needs_review.value
        run.needs_review_count = len(drafts)
        run.finished_at = now
        run.encrypted_detail = _encode_detail(key, "NEEDS_REVIEW", reason)
        _commit_file_run(db, run, key)
        return

    if not clean:
        # 全部行均为已入账的精确重复：直接标记完成，跳过 0 条新增
        batch.status = imports.STATUS_COMPLETED
        batch.version += 1
        batch.updated_at = now
        run.status = SyncRunStatus.completed.value
        run.imported_count = 0
        run.skipped_duplicate_count = len(exact_dups)
        run.needs_review_count = 0
        run.finished_at = now
        run.encrypted_detail = _encode_detail(
            key, None, f"账单中的 {len(exact_dups)} 笔交易此前均已入账，本次自动跳过"
        )
        _update_connector_cursor(db, run.user_id, run.source, run.target_month, drafts)
        _commit_file_run(db, run, key)
        return

    confirm_payload = _build_confirm_input(batch, clean)
    try:
        result = imports.confirm_batch(db, batch, confirm_payload, settings)
    except ApiError as exc:
        run.status = SyncRunStatus.needs_review.value
        run.needs_review_count = len(clean)
        run.finished_at = now
        run.encrypted_detail = _encode_detail(key, exc.code, exc.message)
        _commit_file_run(db, run, key)
        return

    run.status = SyncRunStatus.completed.value
    run.imported_count = result.created_count
    run.skipped_duplicate_count = result.duplicate_count + len(exact_dups)
    run.needs_review_count = 0
    run.finished_at = now
    run.encrypted_detail = _encode_detail(
        key,
        None,
        f"自动入账完成：新增 {result.created_count} 笔，跳过重复 {run.skipped_duplicate_count} 笔",
    )
    _update_connector_cursor(db, run.user_id, run.source, run.target_month, drafts)
    _commit_file_run(db, run, key)


def _commit_file_run(db: Session, run: models.SyncRun, key: str) -> None:
    """A later click can refer to the same import without parsing it a second time."""
    db.execute(
        update(models.SyncRun)
        .where(
            models.SyncRun.import_batch_id == run.import_batch_id,
            models.SyncRun.id != run.id,
            models.SyncRun.idempotency_key.is_(None),
        )
        .values(
            status=run.status,
            fetched_count=run.fetched_count,
            needs_review_count=run.needs_review_count,
            finished_at=run.finished_at,
            encrypted_detail=(
                run.encrypted_detail if run.status == SyncRunStatus.failed.value
                else _encode_detail(key, None, "相同账单已提交，已复用原批次")
            ),
        )
    )
    db.commit()


def record_browser_confirmation(
    db: Session, batch: models.ImportBatch, result: ConfirmResult
) -> None:
    db.execute(
        update(models.SyncRun)
        .where(
            models.SyncRun.user_id == batch.user_id,
            models.SyncRun.import_batch_id == batch.id,
            or_(
                models.SyncRun.idempotency_key.startswith(_BROWSER_INGEST_PREFIX) & models.SyncRun.token_id.is_(None),
                models.SyncRun.idempotency_key.startswith(_MAIL_INGEST_PREFIX) & models.SyncRun.token_id.is_(None),
                models.SyncRun.idempotency_key.startswith("pingan-desktop:"),
            ),
        )
        .values(
            status=SyncRunStatus.completed.value,
            imported_count=result.created_count,
            skipped_duplicate_count=result.duplicate_count,
            needs_review_count=0,
            finished_at=utcnow(),
            encrypted_detail=None,
        )
    )


def browser_ingest_file(
    db: Session,
    *,
    user_id: str,
    source: Source,
    filename: str | None,
    file_stream,  # noqa: ANN001
    file_password: str | None = None,
    account_id: str | None = None,
    settings: Settings,
) -> AgentFileIngestResult:
    name = (filename or "").lower()
    suffix = PurePath(name).suffix
    if source in {Source.wechat, Source.alipay}:
        if (
            not any(p in name if p == "支付宝" else name.startswith(p) for p in _BROWSER_FILE_PREFIXES[source])
            or suffix not in {".csv", ".xlsx", ".zip"}
        ):
            raise ApiError("BROWSER_BILL_UNSUPPORTED", 415, "该账单文件不符合目录监听规则，请手动上传")
    elif source == Source.bank:
        if suffix not in {".csv", ".xlsx", ".pdf", ".zip"}:
            raise ApiError("BROWSER_BILL_UNSUPPORTED", 415, "银行账单仅支持 CSV、XLSX、PDF 或 ZIP 格式")
    else:
        raise ApiError("BROWSER_BILL_UNSUPPORTED", 415, "暂不支持该来源的目录监听导入")

    clean_account_id = (account_id or "").strip() or None
    if clean_account_id is not None:
        accounts_service.load_owned_account(db, user_id, clean_account_id)

    target = imports.resolve_target(IngestionMethod.file, filename, settings, source=source)
    data = imports.read_limited(file_stream, target)
    imports.check_content(target, data)

    final_target = target
    final_bytes = data
    if target.media_type == "application/zip":
        final_target, final_bytes = imports.unpack_zip_in_memory(
            data,
            file_password,
            source=source,
            settings=settings,
        )
    if final_target.media_type == "application/pdf":
        final_bytes = decrypt_pdf_in_memory(final_bytes, file_password)

    idem = f"{_BROWSER_INGEST_PREFIX}{source.value}:{file_digest(settings.data_encryption_key, final_bytes)}"
    lookup = select(models.SyncRun).where(
        models.SyncRun.user_id == user_id, models.SyncRun.idempotency_key == idem
    )
    run = db.scalar(lookup)
    if run is None:
        now = utcnow()
        batch = imports.create_batch(
            db,
            user_id=user_id,
            source=source,
            method=IngestionMethod.file,
            target=final_target,
            data=final_bytes,
            account_id=clean_account_id if source is Source.bank else None,
            settings=settings,
            commit=False,
        )
        run = models.SyncRun(
            id=str(uuid.uuid4()), user_id=user_id, source=source.value,
            trigger_type=SyncTriggerType.realtime.value, status=SyncRunStatus.running.value,
            auto_confirm=False, idempotency_key=idem, import_batch_id=batch.id,
            created_at=now, started_at=now,
        )
        db.add(run)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            run = db.scalar(lookup)
            if run is None:
                raise

    batch = db.get(models.ImportBatch, run.import_batch_id)
    if batch is None:
        raise _not_found("同步批次不存在")
    return AgentFileIngestResult(
        run_id=run.id, batch_id=batch.id, batch_status=batch.status,
        run_status=SyncRunStatus(run.status), poll_url=f"/api/sync/runs/{run.id}",
    )


# ---------------------------------------------------------------- Agent 投递通道


def _require_idempotency_key(raw: str | None) -> str:
    cleaned = (raw or "").strip()
    if not cleaned:
        raise ApiError(
            "IDEMPOTENCY_KEY_REQUIRED",
            422,
            "自动投递接口必须提供 Idempotency-Key 请求头",
            ErrorDetails(
                fields=[
                    FieldError(
                        field="Idempotency-Key",
                        row_id=None,
                        code="IDEMPOTENCY_KEY_REQUIRED",
                        message="缺少 Idempotency-Key 请求头",
                    )
                ]
            ),
        )
    return cleaned[:128]


def agent_ingest_file(
    db: Session,
    auth: SyncAuthContext,
    *,
    source: Source,
    target_month: str | None,
    run_id: str | None,
    auto_confirm: bool | None,
    idempotency_key: str | None,
    filename: str | None,
    file_stream,  # noqa: ANN001
    settings: Settings,
    account_last4: str | None = None,
    target_end_month: str | None = None,
) -> AgentFileIngestResult:
    request_key = _require_idempotency_key(idempotency_key)
    if source == Source.bank:
        if not run_id:
            raise ApiError("PINGAN_TASK_REQUIRED", 422, "请从平安银行采集任务上传账单。")
        return _ingest_pingan_file(db, auth, run_id, target_month, target_end_month, account_last4, filename, file_stream, settings)
    key = settings.data_encryption_key
    bound_run = _get_ingest_run(db, auth, run_id, source, key) if run_id else None
    if target_end_month and bound_run is None:
        raise ApiError("SYNC_MONTHS_INVALID", 422, "跨月账单必须关联已认领的账期任务。")
    target = imports.resolve_target(IngestionMethod.file, filename, settings)
    data = imports.read_limited(file_stream, target)
    imports.check_content(target, data)
    if bound_run is not None and (target_end_month or bound_run.target_end_month):
        _verify_range_submission(bound_run, target_month, target_end_month)
        if source == Source.alipay:
            try:
                parsed = FallbackIntelligence().parse_bill_file(data, target.file_name, source.value)
            except IntelligenceFailure as exc:
                raise ApiError(exc.code, 422, exc.message) from exc
            today = utcnow().astimezone(CST).date()
            if not parsed.rows or any(
                not _in_run_period(row.occurred_at, bound_run, today)
                for row in parsed.rows
            ):
                raise ApiError("ALIPAY_PERIOD_NOT_VERIFIED", 422, "支付宝文件为空、含非所选月流水或无法确认日期。")
    if (
        bound_run is not None and source == Source.wechat
        and bound_run.trigger_type == SyncTriggerType.manual.value and bound_run.target_month
    ):
        if target_month and target_month != bound_run.target_month:
            raise ApiError("WECHAT_BILL_PERIOD_MISMATCH", 422, f"本次微信同步账期为 {bound_run.target_month}，请按该账期重试。")
        _check_wechat_file_period(data, target.file_name, bound_run.target_month)
        target_month = bound_run.target_month
    digest = file_digest(key, data)
    # Manual download and filesystem watch may see the same saved WeChat file.
    idem = f"wechat-file:{digest}" if source == Source.wechat else request_key
    lookup = select(models.SyncRun).where(
        models.SyncRun.user_id == auth.user.id,
        models.SyncRun.source == source.value,
        models.SyncRun.import_batch_id.is_not(None),
    )
    existing_run = db.scalar(lookup.where(models.SyncRun.idempotency_key == idem))
    if existing_run is None and source == Source.wechat:
        prior = imports.find_matching_prior_batch(
            db, user_id=auth.user.id, method=IngestionMethod.file,
            fdigest=digest, visual_fp=None, key=key,
        )
        if prior is not None:
            existing_run = db.scalar(
                lookup.where(
                    models.SyncRun.import_batch_id == prior.batch_id,
                    models.SyncRun.idempotency_key.is_not(None),
                    models.SyncRun.token_id.is_not(None),
                )
            )
    if existing_run is not None:
        return _reuse_agent_file_run(db, auth, existing_run, run_id, key)

    by_source = ensure_connectors(db, auth.user.id)
    connector = by_source[source.value]
    effective_auto_confirm = (
        connector.auto_confirm if auto_confirm is None else bool(auto_confirm)
    )

    now = utcnow()
    if bound_run is not None:
        run = bound_run
        # 用户要求人工核对时，旧助手/连接器的开关也不能覆盖本次选择。
        effective_auto_confirm = bool(run.auto_confirm and effective_auto_confirm)
        if run.import_batch_id is not None:
            raise ApiError("SYNC_RUN_ALREADY_BOUND", 409, "该同步任务已关联其他批次")
        _reserve_ingest_run(db, run, auth)
        run.idempotency_key = idem
        run.auto_confirm = effective_auto_confirm
        if target_month:
            run.target_month = target_month
    else:
        run = models.SyncRun(
            id=str(uuid.uuid4()),
            user_id=auth.user.id,
            token_id=auth.token.id,
            source=source.value,
            trigger_type=SyncTriggerType.schedule.value,
            target_month=target_month,
            status=SyncRunStatus.running.value,
            auto_confirm=effective_auto_confirm,
            idempotency_key=idem,
            created_at=now,
            started_at=now,
        )
        db.add(run)

    batch = imports.create_batch(
        db,
        user_id=auth.user.id,
        source=source,
        method=IngestionMethod.file,
        target=target,
        data=data,
        settings=settings,
        commit=False,
    )
    run.import_batch_id = batch.id
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        existing_run = db.scalar(lookup.where(models.SyncRun.idempotency_key == idem))
        if existing_run is None:
            raise
        return _reuse_agent_file_run(db, auth, existing_run, run_id, key)

    return AgentFileIngestResult(
        run_id=run.id,
        batch_id=batch.id,
        batch_status=batch.status,
        run_status=SyncRunStatus(run.status),
        poll_url=f"/api/sync/runs/{run.id}",
    )


def _verify_range_submission(run: models.SyncRun, start: str | None, end: str | None) -> None:
    if start != run.target_month or end != run.target_end_month:
        raise ApiError("SYNC_MONTHS_INVALID", 422, "文件投递的起止账期与任务不一致，请用新版助手重试。")


def _in_run_period(occurred_at: datetime | None, run: models.SyncRun, today: date) -> bool:
    if occurred_at is None or run.target_month is None:
        return False
    local = as_utc(occurred_at).astimezone(CST)
    month = local.strftime("%Y-%m")
    return run.target_month <= month <= (run.target_end_month or run.target_month) and local.date() <= today


def _ingest_pingan_file(
    db: Session, auth: SyncAuthContext, run_id: str, target_month: str | None,
    target_end_month: str | None,
    account_last4: str | None, filename: str | None, file_stream, settings: Settings,
) -> AgentFileIngestResult:
    if PurePath(filename or "").suffix.lower() not in {".csv", ".xlsx"}:
        raise ApiError("PINGAN_FILE_UNSUPPORTED", 415, "本机采集支持 CSV 或 XLSX；旧版 XLS 请另存后手动导入。")
    target = imports.resolve_target(IngestionMethod.file, filename, settings, source=Source.bank)
    data = imports.read_limited(file_stream, target)
    imports.check_content(target, data)
    key = settings.data_encryption_key
    _get_ingest_run(db, auth, run_id, Source.bank, key)
    begin_sqlite_write(db)
    model = models.SyncRun
    run = db.scalar(select(model).where(
        model.id == run_id, model.user_id == auth.user.id, model.token_id == auth.token.id,
        model.source == Source.bank.value,
    ).with_for_update().execution_options(populate_existing=True))
    if run is None:
        raise _not_found("同步任务不存在")
    if run.target_end_month or target_end_month:
        _verify_range_submission(run, target_month, target_end_month)
    elif run.target_month is None or target_month != run.target_month:
        raise ApiError("PINGAN_PERIOD_INVALID", 422, "文件投递账期与本次任务不一致。")

    if run.import_batch_id:
        batch = imports.load_owned(db, auth.user.id, run.import_batch_id)
        if imports.read_filename_meta(batch, key)["file_digest"] != file_digest(key, data):
            raise ApiError("SYNC_RUN_ALREADY_BOUND", 409, "该任务已经接收过另一份账单。")
        return _reuse_agent_file_run(db, auth, run, run.id, key)

    if account_last4 != _pingan_card_tail(db, auth.user.id, run.account_id, key):
        raise ApiError("PINGAN_ACCOUNT_MISMATCH", 422, "已核对的卡尾号与归账账户不一致。")
    try:
        parsed = parse_bank_rows(load_table(data, target.file_name))
    except IntelligenceFailure as exc:
        raise ApiError("PINGAN_FILE_UNREADABLE", 422, "未识别到银行交易明细，请核对 Excel 表头或手动导入。") from exc
    if not parsed.rows:
        raise ApiError("PINGAN_MONTH_EMPTY", 422, "所选文件中没有可录入交易。")
    if len(parsed.rows) > imports.MAX_DRAFT_ROWS:
        raise ApiError("PINGAN_FILE_TOO_MANY_ROWS", 422, "账单超过 500 笔，请拆分后手动导入。")
    today = utcnow().astimezone(CST).date()
    if any(not _in_run_period(row.occurred_at, run, today) for row in parsed.rows):
        raise ApiError("PINGAN_PERIOD_INVALID", 422, "文件含账期外流水或无法确认日期，请按所选起止日期重新导出。")

    _reserve_ingest_run(db, run, auth)
    batch = imports.create_batch(
        db, user_id=auth.user.id, source=Source.bank, method=IngestionMethod.file, target=target,
        data=data, settings=settings, account_id=run.account_id, commit=False,
    )
    run.idempotency_key = f"pingan-desktop:{run.id}"
    run.auto_confirm = False
    run.import_batch_id = batch.id
    db.commit()
    return AgentFileIngestResult(
        run_id=run.id, batch_id=batch.id, batch_status=batch.status,
        run_status=SyncRunStatus(run.status), poll_url=f"/api/sync/runs/{run.id}",
    )


def _reuse_agent_file_run(
    db: Session, auth: SyncAuthContext, existing: models.SyncRun,
    run_id: str | None, key: str,
) -> AgentFileIngestResult:
    batch = db.get(models.ImportBatch, existing.import_batch_id)
    if batch is None:
        raise _not_found("同步批次不存在")
    run = existing
    if run_id and run_id != existing.id:
        run = db.get(models.SyncRun, run_id)
        if run is None or run.user_id != auth.user.id or run.source != existing.source:
            raise _not_found("同步任务不存在")
        if run.import_batch_id not in (None, batch.id):
            raise ApiError("SYNC_RUN_ALREADY_BOUND", 409, "该同步任务已关联其他批次")
        if run.import_batch_id is None:
            _reserve_ingest_run(db, run, auth)
            run.import_batch_id = batch.id
            run.status = (
                SyncRunStatus.completed.value if batch.status == imports.STATUS_COMPLETED
                else existing.status
            )
            run.fetched_count = existing.fetched_count
            run.needs_review_count = (
                existing.needs_review_count if run.status == SyncRunStatus.needs_review.value else 0
            )
            run.finished_at = utcnow() if run.status in _TERMINAL_RUN_STATUSES else None
            # 复用失败批次时保留失败码，避免重复扫码后丢失分批重试入口。
            run.encrypted_detail = (
                existing.encrypted_detail if run.status == SyncRunStatus.failed.value
                else _encode_detail(key, None, "相同账单已提交，已复用原批次")
            )
            db.commit()
    return AgentFileIngestResult(
        run_id=run.id, batch_id=batch.id, batch_status=batch.status,
        run_status=(
            SyncRunStatus.completed if batch.status == imports.STATUS_COMPLETED
            else SyncRunStatus(run.status)
        ),
        poll_url=f"/api/sync/runs/{run.id}",
    )


def agent_ingest_records(
    db: Session,
    auth: SyncAuthContext,
    payload: AgentRecordsIngestInput,
    *,
    idempotency_key: str | None,
    provider: IntelligenceProvider,
    settings: Settings,
) -> AgentRecordsIngestResult:
    """PC 微信支付通知卡片等结构化流水的批量投递、分类、判重与安全自动入账。"""
    if payload.source == Source.bank:
        raise ApiError("PINGAN_TASK_REQUIRED", 422, "银行卡只接受本机任务的文件投递。")
    idem = _require_idempotency_key(idempotency_key)
    key = settings.data_encryption_key
    bound_run = (
        _get_ingest_run(db, auth, payload.run_id, payload.source, key) if payload.run_id else None
    )
    if (
        bound_run is not None and payload.source == Source.wechat
        and bound_run.trigger_type == SyncTriggerType.manual.value and bound_run.target_month
    ):
        raise ApiError("WECHAT_BILL_FILE_REQUIRED", 422, "按账期同步微信只接受该月的账单流水文件。")
    if bound_run is not None and bound_run.monthly_request_id:
        raise ApiError("SYNC_MONTHS_INVALID", 422, "多账期同步只接受所选月的账单文件。")
    existing_run = db.scalar(
        select(models.SyncRun).where(
            models.SyncRun.user_id == auth.user.id,
            models.SyncRun.idempotency_key == idem,
        )
    )
    if existing_run is not None:
        return AgentRecordsIngestResult(
            run_id=existing_run.id,
            batch_id=existing_run.import_batch_id,
            status=SyncRunStatus(existing_run.status),
            fetched_count=existing_run.fetched_count,
            imported_count=existing_run.imported_count,
            skipped_duplicate_count=existing_run.skipped_duplicate_count,
            needs_review_count=existing_run.needs_review_count,
        )

    now = utcnow()
    by_source = ensure_connectors(db, auth.user.id)
    connector = by_source[payload.source.value]
    effective_auto_confirm = (
        connector.auto_confirm
        if payload.auto_confirm is None
        else bool(payload.auto_confirm)
    )

    if bound_run is not None:
        run = bound_run
        # 用户要求人工核对时，旧助手/连接器的开关也不能覆盖本次选择。
        effective_auto_confirm = bool(run.auto_confirm and effective_auto_confirm)
        if run.import_batch_id is not None:
            raise ApiError("SYNC_RUN_ALREADY_BOUND", 409, "该同步任务已关联其他批次")
        _reserve_ingest_run(db, run, auth)
        run.idempotency_key = idem
    else:
        run = models.SyncRun(
            id=str(uuid.uuid4()),
            user_id=auth.user.id,
            token_id=auth.token.id,
            source=payload.source.value,
            trigger_type=payload.trigger_type.value,
            target_month=payload.target_month,
            status=SyncRunStatus.running.value,
            idempotency_key=idem,
            created_at=now,
            started_at=now,
        )
        db.add(run)
        db.flush()

    # 1) 构造标准化草稿列表
    drafts: list[TransactionDraft] = []
    for index, item in enumerate(payload.records, start=1):
        occ = item.occurred_at
        if occ.tzinfo is None:
            occ = occ.replace(tzinfo=CST)
        drafts.append(
            TransactionDraft(
                row_id=f"sync-{index}-{item.external_event_id[:24]}",
                source_transaction_id=item.source_transaction_id,
                occurred_at=occ,
                amount_fen=item.amount_fen,
                currency="CNY",
                flow_type=item.flow_type,
                merchant=item.merchant.strip(),
                description=item.description.strip(),
                category=Category.pending,
                classification_source=ClassificationSource.pending,
                classification_reason="",
                duplicate_status="unique",
                issues=[],
            )
        )

    issues: list[Issue] = []

    # 2) 走现有规则/AI 智能分类
    rules = imports.load_rules(db, auth.user.id, payload.source.value, key)
    try:
        use_llm = bool(settings.deepseek_api_key and provider.name != "fallback-rules")
        results = provider.classify_transactions(drafts, rules, use_llm=use_llm)
        assert_one_result_per_row(drafts, results)
    except IntelligenceFailure as exc:
        issues.append(Issue(row_id=None, field="category", code=exc.code, message=exc.message))
    else:
        by_row = {res.row_id: res for res in results}
        drafts = [
            draft.model_copy(
                update={
                    "category": by_row[draft.row_id].category,
                    "classification_source": by_row[draft.row_id].classification_source,
                    "classification_reason": by_row[draft.row_id].classification_reason,
                    "issues": list(draft.issues) + list(by_row[draft.row_id].issues),
                }
            )
            for draft in drafts
        ]
        for res in results:
            issues.extend(res.issues)

    # 3) 原样重投的通知原件可识别同一行。不同原件继续走交易号或疑似判重。
    raw_evidence = json.dumps(
        [item.model_dump(mode="json") for item in payload.records],
        ensure_ascii=False,
    ).encode("utf-8")
    fingerprint = file_digest(key, raw_evidence)
    drafts = imports.mark_duplicates(
        db,
        user_id=auth.user.id,
        source=payload.source.value,
        drafts=drafts,
        key=key,
        issues=issues,
        document_id=f"file:{fingerprint}",
    )

    # 4) 建审计批次（保留原始卡片 JSON 密文，完整可追溯）
    batch_name = f"{payload.source.value}_autosync_{now.strftime('%Y%m%d_%H%M%S')}.json"
    batch = models.ImportBatch(
        id=str(uuid.uuid4()),
        user_id=auth.user.id,
        source=payload.source.value,
        ingestion_method=IngestionMethod.file.value,
        status=imports.STATUS_PENDING_REVIEW,
        version=1,
        progress_current=len(drafts),
        progress_total=len(drafts),
        created_at=now,
        updated_at=now,
        started_at=now,
        expires_at=now + timedelta(hours=settings.batch_draft_ttl_hours),
        encrypted_filename=encrypt_json(
            key,
            {
                "name": batch_name,
                "media_type": "application/json",
                "file_digest": fingerprint,
                "visual_fp": None,
                "duplicate_match": None,
            },
        ),
        encrypted_original=encrypt_bytes(key, raw_evidence),
        encrypted_rows=encrypt_json(
            key,
            {
                "rows": [draft.model_dump(mode="json") for draft in drafts],
                "issues": [issue.model_dump(mode="json") for issue in issues],
            },
        ),
        encrypted_issues=None,
    )
    db.add(batch)
    db.flush()
    run.auto_confirm = effective_auto_confirm
    run.import_batch_id = batch.id
    run.fetched_count = len(drafts)

    # 5) 评估 Safe Auto-Confirm
    allowed, clean, exact_dups, reason = _can_auto_confirm_drafts(
        drafts,
        has_duplicate_file=False,
        auto_confirm=effective_auto_confirm,
    )

    if not allowed:
        run.status = SyncRunStatus.needs_review.value
        run.needs_review_count = len(drafts)
        run.finished_at = now
        run.encrypted_detail = _encode_detail(key, "NEEDS_REVIEW", reason)
        db.commit()
    elif not clean:
        batch.status = imports.STATUS_COMPLETED
        batch.version += 1
        batch.updated_at = now
        run.status = SyncRunStatus.completed.value
        run.imported_count = 0
        run.skipped_duplicate_count = len(exact_dups)
        run.needs_review_count = 0
        run.finished_at = now
        run.encrypted_detail = _encode_detail(
            key, None, f"{len(exact_dups)} 笔微信流水均已入账，本次自动跳过"
        )
        _update_connector_cursor(db, run.user_id, run.source, run.target_month, drafts)
        db.commit()
    else:
        db.commit()
        confirm_payload = _build_confirm_input(batch, clean)
        result = imports.confirm_batch(db, batch, confirm_payload, settings)
        run.status = SyncRunStatus.completed.value
        run.imported_count = result.created_count
        run.skipped_duplicate_count = result.duplicate_count + len(exact_dups)
        run.needs_review_count = 0
        run.finished_at = utcnow()
        run.encrypted_detail = _encode_detail(
            key,
            None,
            f"自动入账完成：新增 {result.created_count} 笔，跳过重复 {run.skipped_duplicate_count} 笔",
        )
        _update_connector_cursor(db, run.user_id, run.source, run.target_month, drafts)
        db.commit()

    return AgentRecordsIngestResult(
        run_id=run.id,
        batch_id=batch.id,
        status=SyncRunStatus(run.status),
        fetched_count=run.fetched_count,
        imported_count=run.imported_count,
        skipped_duplicate_count=run.skipped_duplicate_count,
        needs_review_count=run.needs_review_count,
    )
