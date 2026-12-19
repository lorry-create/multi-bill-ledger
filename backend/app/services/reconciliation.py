"""跨来源待对账（T04）服务层。

核心职责：
1. 本地规则召回，生成/刷新 `reconciliation_links` 待确认候选；
2. 用户决策（确认关联 / 保留独立 / 撤销关联 / 手动关联）与全量审计日志；
3. 为月报、预算、PDF、流水列表与 CSV 导出提供唯一一致的“统计排除集合”查询接口。
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterable
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import Session, aliased

from .. import models
from ..config import Settings
from ..contracts import ErrorDetails, FieldError
from ..crypto import CryptoError, decrypt_json, encrypt_json
from ..db import as_utc, begin_sqlite_write, utcnow
from ..errors import ApiError
from ..intelligence.reconciler import (
    TxnView,
    canonical_pair_key,
    find_reconciliation_candidates,
)
from ..reconciliation_schemas import (
    ReconciliationAuditItem,
    ReconciliationCounts,
    ReconciliationDecisionRequest,
    ReconciliationItem,
    ReconciliationListResponse,
    ReconciliationManualLinkRequest,
    ReconciliationScanResponse,
    ReconciliationTxnSummary,
)

logger = logging.getLogger("app.services.reconciliation")
SHANGHAI = ZoneInfo("Asia/Shanghai")
_STALE = "stale"  # Internal state. A fresh scan can revive the pair at a new version.
_LEDGER_MATCH_FIELDS = {"amount_fen", "currency", "occurred_at", "flow_type"}

def _not_found(message: str = "对账记录不存在") -> ApiError:
    return ApiError("RESOURCE_NOT_FOUND", 404, message, ErrorDetails())


def _conflict(code: str, message: str) -> ApiError:
    return ApiError(code, 409, message, ErrorDetails())


def _unprocessable(field: str, code: str, message: str) -> ApiError:
    return ApiError(
        "VALIDATION_ERROR",
        422,
        message,
        ErrorDetails(fields=[FieldError(field=field, row_id=None, code=code, message=message)]),
    )


def excluded_txn_ids_for_link(relation_type: str, primary_id: str, secondary_id: str) -> list[str]:
    """根据对账场景返回确认后应从收支统计中排除的交易 ID 列表。"""
    if relation_type == "r3_internal_transfer":
        return [primary_id, secondary_id]
    # r1_same_expense 与 r4_refund_dedupe 均保留主交易（支付平台侧），排除从交易（银行卡侧）
    return [secondary_id]


def confirmed_link_edges(user_id: str):
    """只投影本人已确认双侧的关联边，不读取摘要或交易密文。"""
    link = models.ReconciliationLink
    primary = aliased(models.Transaction)
    secondary = aliased(models.Transaction)
    return (
        select(
            link.id.label("link_id"), link.relation_type.label("relation_type"),
            link.primary_txn_id.label("primary_txn_id"), link.secondary_txn_id.label("secondary_txn_id"),
        )
        .join(primary, and_(
            primary.id == link.primary_txn_id, primary.user_id == user_id, primary.status == "confirmed",
        ))
        .join(secondary, and_(
            secondary.id == link.secondary_txn_id, secondary.user_id == user_id, secondary.status == "confirmed",
        ))
        .where(link.user_id == user_id, link.status == "confirmed",
               link.relation_type.in_(("r1_same_expense", "r3_internal_transfer", "r4_refund_dedupe")))
    )


def confirmed_reconciliation_index(db: Session, user_id: str) -> dict[str, dict[str, Any]]:
    """每个交易最多归属一个关联；历史重叠时排除优先，同等按关联 ID 稳定归属。"""
    edges = db.execute(confirmed_link_edges(user_id).order_by(models.ReconciliationLink.id)).all()
    index: dict[str, dict[str, Any]] = {}
    for edge in edges:
        excluded = excluded_txn_ids_for_link(edge.relation_type, edge.primary_txn_id, edge.secondary_txn_id)
        for txn_id, role in ((edge.primary_txn_id, "primary"), (edge.secondary_txn_id, "secondary")):
            should_exclude = txn_id in excluded
            prior = index.get(txn_id)
            if prior is not None and (prior["excluded_from_stats"] or not should_exclude):
                continue
            index[txn_id] = {
                "link_id": edge.link_id,
                "relation_type": edge.relation_type,
                "role": role,
                "excluded_from_stats": should_exclude,
                "status_code": f"{edge.relation_type[:2]}_{'excluded' if should_exclude else role}",
            }
    return index


def excluded_txn_ids_for_user(db: Session, user_id: str) -> set[str]:
    """返回该用户所有因已确认对账而应排除在月报/预算/净口径之外的交易 ID。"""
    idx = confirmed_reconciliation_index(db, user_id)
    return {txn_id for txn_id, info in idx.items() if info["excluded_from_stats"]}


def _adjacent_months(month: str) -> list[str]:
    year, mon = (int(p) for p in month.split("-"))
    prev_y, prev_m = (year - 1, 12) if mon == 1 else (year, mon - 1)
    next_y, next_m = (year + 1, 1) if mon == 12 else (year, mon + 1)
    return [f"{prev_y:04d}-{prev_m:02d}", month, f"{next_y:04d}-{next_m:02d}"]


def _account_lookup(db: Session, user_id: str, key: str) -> dict[str, tuple[str, str]]:
    """返回 account_id -> (可读标签, account_type)。"""
    accounts = db.scalars(
        select(models.Account).where(models.Account.user_id == user_id)
    ).all()
    out: dict[str, tuple[str, str]] = {}
    for acc in accounts:
        label = acc.bank_code.upper()
        try:
            payload = decrypt_json(key, acc.encrypted_payload)
            bank_name = str(payload.get("bank_name") or "").strip()
            alias = str(payload.get("alias") or "").strip()
            last4 = str(payload.get("card_last4") or "").strip()
            parts = [p for p in (alias or bank_name, f"尾号{last4}" if last4 else "") if p]
            if parts:
                label = " · ".join(parts)
        except CryptoError:
            pass
        out[acc.id] = (label, acc.account_type)
    return out


def _parse_dt(raw: object) -> datetime | None:
    if isinstance(raw, datetime):
        return raw if raw.tzinfo else raw.replace(tzinfo=SHANGHAI)
    if not isinstance(raw, str) or not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw)
        return dt if dt.tzinfo else dt.replace(tzinfo=SHANGHAI)
    except ValueError:
        return None


def _to_txn_view(
    record: models.Transaction,
    key: str,
    accounts: dict[str, tuple[str, str]],
) -> TxnView | None:
    try:
        payload = decrypt_json(key, record.encrypted_payload)
    except CryptoError:
        return None
    occ_str = str(payload.get("occurred_at") or "")
    dt = _parse_dt(occ_str)
    if dt is None:
        return None
    acc_label, acc_type = accounts.get(record.account_id or "", (None, None))
    precision = str(payload.get("time_precision") or "datetime")
    if precision not in ("datetime", "date"):
        precision = "datetime"
    return TxnView(
        id=record.id,
        source=record.source,
        account_id=record.account_id,
        account_label=acc_label,
        account_type=acc_type,
        occurred_at=dt,
        occurred_at_str=occ_str,
        time_precision=precision,
        amount_fen=int(payload.get("amount_fen") or 0),
        currency=str(payload.get("currency") or "CNY"),
        flow_type=str(payload.get("flow_type") or record.flow_type),
        merchant=str(payload.get("merchant") or ""),
        description=str(payload.get("description") or ""),
        category=str(payload.get("category") or record.category),
        month_index=record.month_index,
    )


def _to_summary(txn: TxnView) -> ReconciliationTxnSummary:
    return ReconciliationTxnSummary(
        id=txn.id,
        source=txn.source,
        account_id=txn.account_id,
        account_label=txn.account_label,
        occurred_at=txn.occurred_at_str,
        time_precision=txn.time_precision,
        amount_fen=txn.amount_fen,
        currency=txn.currency,
        flow_type=txn.flow_type,
        merchant=txn.merchant,
        description=txn.description,
        category=txn.category,
        month_index=txn.month_index,
    )


def _write_audit(
    db: Session,
    *,
    user_id: str,
    link_id: str,
    action: str,
    from_status: str | None,
    to_status: str,
    key: str,
    note: str | None = None,
) -> None:
    encrypted_note = (
        encrypt_json(key, {"note": note.strip()}) if note and note.strip() else None
    )
    db.add(
        models.ReconciliationAuditLog(
            id=str(uuid.uuid4()),
            user_id=user_id,
            link_id=link_id,
            action=action,
            from_status=from_status,
            to_status=to_status,
            encrypted_note=encrypted_note,
        )
    )


def _overlap(link, *txn_ids):
    return or_(
        link.primary_txn_id.in_(txn_ids),
        link.secondary_txn_id.in_(txn_ids),
    )


def on_transaction_edit(db: Session, user_id: str, txn_id: str, changed_fields: Iterable[str]) -> None:
    """Protect confirmed exclusions and retire old proposals in the edit's transaction."""
    changed = set(changed_fields)
    if not changed.intersection(_LEDGER_MATCH_FIELDS | {"merchant", "description"}):
        return
    link = models.ReconciliationLink
    affected = (link.user_id == user_id, _overlap(link, txn_id))
    if changed.intersection(_LEDGER_MATCH_FIELDS) and db.scalar(
        select(link.id).where(*affected, link.status == "confirmed").limit(1)
    ) is not None:
        raise _conflict("RECONCILIATION_CONFLICT", "该交易已确认对账，请先撤销关联，再修改金额、时间或流向")
    db.execute(
        update(link).where(*affected, link.status == "pending")
        .values(status=_STALE, version=link.version + 1, updated_at=utcnow())
    )


def _pair_matches(link, primary: TxnView, secondary: TxnView) -> bool:
    return any(
        candidate.relation_type == link.relation_type
        and candidate.primary.id == link.primary_txn_id
        and candidate.secondary.id == link.secondary_txn_id
        for candidate in find_reconciliation_candidates([primary, secondary])
    )


def candidate_no_longer_matches(
    db: Session, key: str, link: models.ReconciliationLink,
    primary: models.Transaction, secondary: models.Transaction,
) -> bool:
    """Recheck older proposals whose source records were edited before invalidation existed."""
    if link.match_source == "manual" or not any(
        as_utc(record.updated_at) > as_utc(link.updated_at) for record in (primary, secondary)
    ):
        return False
    accounts = _account_lookup(db, link.user_id, key)
    a, b = (_to_txn_view(record, key, accounts) for record in (primary, secondary))
    return a is None or b is None or not _pair_matches(link, a, b)


def _available_pending(link):
    confirmed = aliased(models.ReconciliationLink)
    occupied = select(confirmed.id).where(
        confirmed.user_id == link.user_id,
        confirmed.status == "confirmed",
        _overlap(confirmed, link.primary_txn_id, link.secondary_txn_id),
    ).exists()
    return (link.status == "pending") & ~occupied


def _pending_groups(
    db: Session, user_id: str, links: list[models.ReconciliationLink],
) -> tuple[list[models.ReconciliationLink], dict[str, str]]:
    requested = [link for link in links if link.status == "pending"]
    if not requested:
        return links, {}

    model = models.ReconciliationLink
    pending = db.scalars(
        select(model).where(model.user_id == user_id, _available_pending(model))
        .order_by(model.confidence.desc(), model.id)
    ).all()
    by_id = {link.id: link for link in pending}
    by_txn: dict[str, list[str]] = {}
    for link in pending:
        for txn_id in (link.primary_txn_id, link.secondary_txn_id):
            by_txn.setdefault(txn_id, []).append(link.id)

    groups: dict[str, str] = {}
    seen: set[str] = set()
    included = {link.id for link in links}
    for requested_link in requested:
        if requested_link.id not in by_id or requested_link.id in seen:
            continue
        component: list[str] = []
        remaining = [requested_link.id]
        visited_txns: set[str] = set()
        seen.add(requested_link.id)
        while remaining:
            link_id = remaining.pop()
            component.append(link_id)
            link = by_id[link_id]
            for txn_id in (link.primary_txn_id, link.secondary_txn_id):
                if txn_id in visited_txns:
                    continue
                visited_txns.add(txn_id)
                for other in by_txn[txn_id]:
                    if other not in seen:
                        seen.add(other)
                        remaining.append(other)
        if len(component) > 1:
            group_id = min(component)
            groups.update((link_id, group_id) for link_id in component)
            included.update(component)

    visible = [link for link in links if link.status != "pending" or link.id in by_id]
    visible_ids = {link.id for link in visible}
    visible.extend(link for link in pending if link.id in included and link.id not in visible_ids)
    return visible, groups


def _counts_for_user(db: Session, user_id: str, *, month: str | None = None) -> ReconciliationCounts:
    stmt = select(models.ReconciliationLink.status).where(
        models.ReconciliationLink.user_id == user_id,
        models.ReconciliationLink.status != _STALE,
        or_(models.ReconciliationLink.status != "pending", _available_pending(models.ReconciliationLink)),
    )
    if month:
        month_txn_ids = select(models.Transaction.id).where(
            models.Transaction.user_id == user_id,
            models.Transaction.month_index == month,
        )
        stmt = stmt.where(
            or_(
                models.ReconciliationLink.month_index == month,
                models.ReconciliationLink.primary_txn_id.in_(month_txn_ids),
                models.ReconciliationLink.secondary_txn_id.in_(month_txn_ids),
            )
        )
    statuses = db.scalars(stmt).all()
    counts = {"pending": 0, "confirmed": 0, "dismissed": 0, "reverted": 0}
    for st in statuses:
        if st in counts:
            counts[st] += 1
    return ReconciliationCounts(**counts)


def _hydrate_links(
    db: Session,
    user_id: str,
    key: str,
    links: list[models.ReconciliationLink],
) -> list[ReconciliationItem]:
    if not links:
        return []
    txn_ids: set[str] = set()
    for link in links:
        txn_ids.add(link.primary_txn_id)
        txn_ids.add(link.secondary_txn_id)

    accounts = _account_lookup(db, user_id, key)
    txns = db.scalars(
        select(models.Transaction).where(
            models.Transaction.user_id == user_id,
            models.Transaction.id.in_(txn_ids),
        )
    ).all()
    txn_map: dict[str, TxnView] = {}
    for rec in txns:
        view = _to_txn_view(rec, key, accounts)
        if view is not None:
            txn_map[rec.id] = view

    items: list[ReconciliationItem] = []
    for link in links:
        primary = txn_map.get(link.primary_txn_id)
        secondary = txn_map.get(link.secondary_txn_id)
        if primary is None or secondary is None:
            continue
        detail: dict[str, Any] = {}
        try:
            detail = decrypt_json(key, link.encrypted_detail)
        except CryptoError:
            detail = {}
        affected = sorted({primary.month_index, secondary.month_index})
        excluded = (
            excluded_txn_ids_for_link(link.relation_type, primary.id, secondary.id)
            if link.status == "confirmed"
            else []
        )
        items.append(
            ReconciliationItem(
                id=link.id,
                relation_type=link.relation_type,  # type: ignore[arg-type]
                status=link.status,  # type: ignore[arg-type]
                match_source=link.match_source,  # type: ignore[arg-type]
                confidence=link.confidence,
                reason=str(detail.get("reason") or detail.get("rule_reason") or ""),
                rule_reason=str(detail.get("rule_reason") or ""),
                ai_reason=detail.get("ai_reason"),
                signals=list(detail.get("signals") or []),
                version=link.version,
                month_index=link.month_index,
                affected_months=affected,
                excluded_txn_ids=excluded,
                primary_txn=_to_summary(primary),
                secondary_txn=_to_summary(secondary),
                created_at=link.created_at,
                updated_at=link.updated_at,
                decided_at=link.decided_at,
            )
        )
    return items


def list_reconciliations(
    db: Session,
    user_id: str,
    key: str,
    *,
    status: str | None = None,
    month: str | None = None,
    relation_type: str | None = None,
    settings: Settings | None = None,
) -> ReconciliationListResponse:
    stmt = select(models.ReconciliationLink).where(
        models.ReconciliationLink.user_id == user_id,
        models.ReconciliationLink.status != _STALE,
        or_(models.ReconciliationLink.status != "pending", _available_pending(models.ReconciliationLink)),
    )
    if status:
        stmt = stmt.where(models.ReconciliationLink.status == status)
    if month:
        month_txn_ids = select(models.Transaction.id).where(
            models.Transaction.user_id == user_id,
            models.Transaction.month_index == month,
        )
        stmt = stmt.where(
            or_(
                models.ReconciliationLink.month_index == month,
                models.ReconciliationLink.primary_txn_id.in_(month_txn_ids),
                models.ReconciliationLink.secondary_txn_id.in_(month_txn_ids),
            )
        )
    if relation_type:
        stmt = stmt.where(models.ReconciliationLink.relation_type == relation_type)
    stmt = stmt.order_by(
        models.ReconciliationLink.confidence.desc(),
        models.ReconciliationLink.created_at.desc(),
    )
    links = list(db.scalars(stmt).all())
    links, groups = _pending_groups(db, user_id, links)
    items = _hydrate_links(db, user_id, key, links)
    for item in items:
        item.ambiguity_group = groups.get(item.id)
    counts = _counts_for_user(db, user_id, month=month)
    return ReconciliationListResponse(
        items=items,
        counts=counts,
        ai_enabled=False,
        ai_model=None,
    )


def scan_reconciliations(
    db: Session,
    user_id: str,
    key: str,
    *,
    month: str | None = None,
    use_ai: bool = False,
    settings: Settings | None = None,
) -> ReconciliationScanResponse:
    """本地生成待确认候选；兼容旧 use_ai 请求，但不外发对账明细。"""
    stmt = select(models.Transaction).where(
        models.Transaction.user_id == user_id,
        models.Transaction.status == "confirmed",
    )
    if month:
        stmt = stmt.where(models.Transaction.month_index.in_(_adjacent_months(month)))
    # Use the same transaction lock as edits and decisions. Candidate scoring and
    # persistence must see the same input rows, even if the pair is new.
    begin_sqlite_write(db)
    records = list(db.scalars(stmt.order_by(models.Transaction.id).with_for_update()).all())

    accounts = _account_lookup(db, user_id, key)
    views: list[TxnView] = []
    for rec in records:
        view = _to_txn_view(rec, key, accounts)
        if view is not None:
            views.append(view)

    # 读取已有链接：已确认关联的交易不再重复参与新配对；用户明确忽略/撤销的 pair 不重复打扰
    existing_links = list(
        db.scalars(
            select(models.ReconciliationLink).where(
                models.ReconciliationLink.user_id == user_id
            )
        ).all()
    )
    existing_by_pair: dict[str, models.ReconciliationLink] = {
        link.pair_key: link for link in existing_links
    }
    confirmed_txn_ids: set[str] = set()
    ignored_pairs: set[str] = set()
    for link in existing_links:
        if link.status == "confirmed":
            confirmed_txn_ids.add(link.primary_txn_id)
            confirmed_txn_ids.add(link.secondary_txn_id)
            ignored_pairs.add(link.pair_key)
        elif link.status in ("dismissed", "reverted"):
            ignored_pairs.add(link.pair_key)

    candidates = find_reconciliation_candidates(
        views,
        excluded_txn_ids=confirmed_txn_ids,
        ignored_pair_keys=ignored_pairs,
    )
    if month:
        candidates = [
            cand
            for cand in candidates
            if cand.primary.month_index == month or cand.secondary.month_index == month
        ]

    retained = {candidate.pair_key for candidate in candidates}
    by_txn = {view.id: view for view in views}
    for link in existing_links:
        if link.status != "pending" or link.pair_key in retained:
            continue
        a, b = by_txn.get(link.primary_txn_id), by_txn.get(link.secondary_txn_id)
        if a is None or b is None or (month and month not in (a.month_index, b.month_index)):
            continue
        if not _pair_matches(link, a, b):
            link.status = _STALE
            link.version += 1
            link.updated_at = utcnow()

    ai_evaluated = 0
    ai_fallback_reason = "对账仅在本地进行，不发送交易明细" if use_ai else None

    created = 0
    updated = 0
    for cand in candidates:
        pk = cand.pair_key
        detail_payload = {
            "reason": cand.reason or cand.rule_reason,
            "rule_reason": cand.rule_reason,
            "ai_reason": cand.ai_reason,
            "signals": cand.signals,
            "primary_month": cand.primary.month_index,
            "secondary_month": cand.secondary.month_index,
        }
        link_month = month if month and (
            cand.primary.month_index == month or cand.secondary.month_index == month
        ) else cand.primary.month_index

        existing = existing_by_pair.get(pk)
        if existing is None:
            link = models.ReconciliationLink(
                id=str(uuid.uuid4()),
                user_id=user_id,
                primary_txn_id=cand.primary.id,
                secondary_txn_id=cand.secondary.id,
                pair_key=pk,
                relation_type=cand.relation_type,
                status="pending",
                match_source=cand.match_source,
                confidence=cand.confidence,
                month_index=link_month,
                version=1,
                encrypted_detail=encrypt_json(key, detail_payload),
            )
            db.add(link)
            db.flush()
            _write_audit(
                db,
                user_id=user_id,
                link_id=link.id,
                action="created",
                from_status=None,
                to_status="pending",
                key=key,
                note=f"匹配来源：{cand.match_source}，置信度 {cand.confidence}%",
            )
            created += 1
        elif existing.status in ("pending", _STALE):
            existing.primary_txn_id = cand.primary.id
            existing.secondary_txn_id = cand.secondary.id
            existing.relation_type = cand.relation_type
            existing.match_source = cand.match_source
            existing.confidence = cand.confidence
            existing.month_index = link_month
            existing.encrypted_detail = encrypt_json(key, detail_payload)
            existing.status = "pending"
            existing.version += 1
            existing.updated_at = utcnow()
            updated += 1

    db.commit()

    listed = list_reconciliations(
        db,
        user_id,
        key,
        status="pending",
        month=month,
        settings=settings,
    )
    return ReconciliationScanResponse(
        scanned_transactions=len(views),
        created_candidates=created,
        updated_candidates=updated,
        ai_evaluated=ai_evaluated,
        ai_fallback_reason=ai_fallback_reason,
        items=listed.items,
        counts=listed.counts,
    )


def _lock_confirmation_pair(
    db: Session, user_id: str, primary: str, secondary: str,
) -> dict[str, models.Transaction]:
    """Serialize writes to an overlapping pair; leave unrelated ledger rows alone."""
    begin_sqlite_write(db)
    txn = models.Transaction
    records = db.scalars(
        select(txn).where(txn.user_id == user_id, txn.id.in_((primary, secondary)), txn.status == "confirmed")
        .order_by(txn.id).with_for_update().execution_options(populate_existing=True)
    )
    return {record.id: record for record in records}


def decide_reconciliation(
    db: Session,
    user_id: str,
    key: str,
    link_id: str,
    req: ReconciliationDecisionRequest,
) -> ReconciliationItem:
    """执行用户对账决策：confirm（确认关联）/ dismiss（保留独立）/ revert（撤销关联）。"""
    from . import reconciliation_impact

    link = db.scalar(
        select(models.ReconciliationLink).where(
            models.ReconciliationLink.id == link_id,
            models.ReconciliationLink.user_id == user_id,
        )
    )
    if link is None:
        raise _not_found()

    pair = _lock_confirmation_pair(db, user_id, link.primary_txn_id, link.secondary_txn_id)
    db.refresh(link)

    def version_conflict():
        if req.expected_preview is not None:
            return reconciliation_impact.stale_preview()
        return _conflict("VERSION_CONFLICT", "对账记录已被其他操作更新，请刷新后重试")

    if link.status == _STALE or (req.expected_version is not None and link.version != req.expected_version):
        raise version_conflict()

    prev_status, link_version = link.status, link.version
    now = utcnow()
    changes = dict(decided_at=now, version=link_version + 1, updated_at=now)

    if req.action == "confirm":
        if req.expected_preview is not None:
            # The model requires these for guarded confirm. Recheck the work
            # snapshot from this write transaction, never accept client totals.
            assert req.expected_version is not None and req.relation_type is not None
            reconciliation_impact.assert_preview_current(
                db, user_id, key, link.id, month=req.expected_preview.month,
                expected_version=req.expected_version, relation_type=req.relation_type,
                token=req.expected_preview.token,
            )
        else:
            primary, secondary = pair.get(link.primary_txn_id), pair.get(link.secondary_txn_id)
            if primary is None or secondary is None:
                raise _not_found("关联的原交易已不存在")
            if link.status == "pending" and candidate_no_longer_matches(db, key, link, primary, secondary):
                raise version_conflict()
            clash = db.scalar(
                select(models.ReconciliationLink.id).where(
                    models.ReconciliationLink.user_id == user_id,
                    models.ReconciliationLink.status == "confirmed",
                    models.ReconciliationLink.id != link.id,
                    _overlap(models.ReconciliationLink, link.primary_txn_id, link.secondary_txn_id),
                ).limit(1)
            )
            if clash is not None:
                raise _conflict(
                    "RECONCILIATION_CONFLICT",
                    "其中一笔交易已归属其他已确认对账组，请先撤销原关联后再操作",
                )
            if prev_status == "pending":
                other = models.ReconciliationLink
                alternative = db.scalar(select(other.id).where(
                    other.user_id == user_id,
                    other.id != link.id,
                    _available_pending(other),
                    _overlap(other, link.primary_txn_id, link.secondary_txn_id),
                ).limit(1))
                if alternative is not None:
                    raise _conflict(
                        "RECONCILIATION_AMBIGUOUS", "有多组配对共享同一笔流水，请选择一个备选并预览后确认",
                    )
        if req.relation_type is not None:
            changes["relation_type"] = req.relation_type
        next_status = "confirmed"
    elif req.action == "dismiss":
        next_status = "dismissed"
    else:
        if prev_status not in ("confirmed", "dismissed"):
            raise _unprocessable("action", "INVALID_STATE", "仅已关联或已忽略的记录可撤销")
        next_status = "reverted"

    changes["status"] = next_status
    model = models.ReconciliationLink
    stmt = update(model).where(model.id == link_id, model.user_id == user_id, model.version == link_version)
    if req.expected_preview is not None:
        stmt = stmt.where(model.status == "pending")
    result = db.execute(stmt.values(**changes).execution_options(synchronize_session=False))
    if result.rowcount != 1:
        raise version_conflict()
    _write_audit(
        db, user_id=user_id, link_id=link.id, action=next_status, from_status=prev_status,
        to_status=next_status, key=key, note=req.note,
    )
    db.commit()
    db.refresh(link)
    hydrated = _hydrate_links(db, user_id, key, [link])
    if not hydrated:
        raise _not_found("关联的原交易已不存在")
    return hydrated[0]


def create_manual_link(
    db: Session,
    user_id: str,
    key: str,
    req: ReconciliationManualLinkRequest,
) -> ReconciliationItem:
    """手动关联本人任意两笔已确认交易（支持部分退款或特殊转账等人工兜底场景）。"""
    if req.primary_txn_id == req.secondary_txn_id:
        raise _unprocessable("secondary_txn_id", "SAME_TRANSACTION", "不能将同一笔交易与自身关联")

    by_id = _lock_confirmation_pair(db, user_id, req.primary_txn_id, req.secondary_txn_id)
    if req.primary_txn_id not in by_id or req.secondary_txn_id not in by_id:
        raise _not_found("指定交易不存在或不属于当前用户")

    primary_rec = by_id[req.primary_txn_id]
    secondary_rec = by_id[req.secondary_txn_id]
    expected = req.expected_versions
    if expected is not None and (primary_rec.version, secondary_rec.version) != (expected.primary, expected.secondary):
        raise _conflict("VERSION_CONFLICT", "所选交易已修改，请刷新账单后重新选择")

    pk = canonical_pair_key(req.primary_txn_id, req.secondary_txn_id)
    model = models.ReconciliationLink
    occupied = select(model.id).where(
        model.user_id == user_id,
        model.status == "confirmed",
        _overlap(model, req.primary_txn_id, req.secondary_txn_id),
    )
    if expected is None:
        occupied = occupied.where(model.pair_key != pk)
    if db.scalar(occupied.limit(1)) is not None:
        raise _conflict("RECONCILIATION_CONFLICT", "其中一笔交易已存在已确认对账关联")

    reason = req.note.strip() if req.note and req.note.strip() else "用户手动核实并关联两笔交易"
    detail_payload = {
        "reason": reason,
        "rule_reason": reason,
        "ai_reason": None,
        "signals": ["用户手动核实"],
        "primary_month": primary_rec.month_index,
        "secondary_month": secondary_rec.month_index,
    }
    now = utcnow()
    existing = db.scalar(
        select(models.ReconciliationLink).where(
            models.ReconciliationLink.user_id == user_id,
            models.ReconciliationLink.pair_key == pk,
        )
    )
    if existing is not None:
        prev = existing.status
        existing.primary_txn_id = req.primary_txn_id
        existing.secondary_txn_id = req.secondary_txn_id
        existing.relation_type = req.relation_type
        existing.status = "confirmed"
        existing.match_source = "manual"
        existing.confidence = 100
        existing.month_index = primary_rec.month_index
        existing.version += 1
        existing.decided_at = now
        existing.updated_at = now
        existing.encrypted_detail = encrypt_json(key, detail_payload)
        link = existing
        _write_audit(
            db,
            user_id=user_id,
            link_id=link.id,
            action="manual_linked",
            from_status=prev,
            to_status="confirmed",
            key=key,
            note=reason,
        )
    else:
        link = models.ReconciliationLink(
            id=str(uuid.uuid4()),
            user_id=user_id,
            primary_txn_id=req.primary_txn_id,
            secondary_txn_id=req.secondary_txn_id,
            pair_key=pk,
            relation_type=req.relation_type,
            status="confirmed",
            match_source="manual",
            confidence=100,
            month_index=primary_rec.month_index,
            version=1,
            decided_at=now,
            encrypted_detail=encrypt_json(key, detail_payload),
        )
        db.add(link)
        db.flush()
        _write_audit(
            db,
            user_id=user_id,
            link_id=link.id,
            action="manual_linked",
            from_status=None,
            to_status="confirmed",
            key=key,
            note=reason,
        )

    db.commit()
    db.refresh(link)
    return _hydrate_links(db, user_id, key, [link])[0]


def list_audit_logs(
    db: Session, user_id: str, key: str, link_id: str
) -> list[ReconciliationAuditItem]:
    link = db.scalar(
        select(models.ReconciliationLink).where(
            models.ReconciliationLink.id == link_id,
            models.ReconciliationLink.user_id == user_id,
        )
    )
    if link is None:
        raise _not_found()
    logs = db.scalars(
        select(models.ReconciliationAuditLog)
        .where(
            models.ReconciliationAuditLog.link_id == link_id,
            models.ReconciliationAuditLog.user_id == user_id,
        )
        .order_by(models.ReconciliationAuditLog.created_at.desc())
    ).all()
    out: list[ReconciliationAuditItem] = []
    for row in logs:
        note: str | None = None
        if row.encrypted_note:
            try:
                note = decrypt_json(key, row.encrypted_note).get("note")
            except CryptoError:
                note = None
        out.append(
            ReconciliationAuditItem(
                id=row.id,
                link_id=row.link_id,
                action=row.action,
                from_status=row.from_status,
                to_status=row.to_status,
                note=note,
                created_at=row.created_at,
            )
        )
    return out
