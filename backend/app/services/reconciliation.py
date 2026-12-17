"""跨来源待对账（T04）服务层。

核心职责：
1. 规则召回 + DeepSeek 语义复核，生成/刷新 `reconciliation_links` 待确认候选；
2. 用户决策（确认关联 / 保留独立 / 撤销关联 / 手动关联）与全量审计日志；
3. 为月报、预算、PDF、流水列表与 CSV 导出提供唯一一致的“统计排除集合”查询接口。
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime
from typing import Any, Callable
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from .. import models
from ..config import Settings
from ..contracts import ErrorDetails, FieldError
from ..crypto import CryptoError, decrypt_json, encrypt_json
from ..db import utcnow
from ..errors import ApiError
from ..intelligence.reconciler import (
    ReconciliationCandidate,
    TxnView,
    canonical_pair_key,
    find_reconciliation_candidates,
    verify_candidates_with_deepseek,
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

AiVerifierFn = Callable[[list[ReconciliationCandidate]], tuple[int, str | None]]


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


def confirmed_reconciliation_index(db: Session, user_id: str) -> dict[str, dict[str, Any]]:
    """查询用户所有已确认对账链接，构造 txn_id → 对账状态与统计口径索引。"""
    links = db.scalars(
        select(models.ReconciliationLink).where(
            models.ReconciliationLink.user_id == user_id,
            models.ReconciliationLink.status == "confirmed",
        )
    ).all()
    index: dict[str, dict[str, Any]] = {}
    for link in links:
        rel = link.relation_type
        if rel == "r3_internal_transfer":
            index[link.primary_txn_id] = {
                "link_id": link.id,
                "relation_type": rel,
                "role": "primary",
                "excluded_from_stats": True,
                "status_code": "r3_excluded",
            }
            index[link.secondary_txn_id] = {
                "link_id": link.id,
                "relation_type": rel,
                "role": "secondary",
                "excluded_from_stats": True,
                "status_code": "r3_excluded",
            }
        elif rel == "r4_refund_dedupe":
            index[link.primary_txn_id] = {
                "link_id": link.id,
                "relation_type": rel,
                "role": "primary",
                "excluded_from_stats": False,
                "status_code": "r4_primary",
            }
            index[link.secondary_txn_id] = {
                "link_id": link.id,
                "relation_type": rel,
                "role": "secondary",
                "excluded_from_stats": True,
                "status_code": "r4_excluded",
            }
        else:
            # r1_same_expense
            index[link.primary_txn_id] = {
                "link_id": link.id,
                "relation_type": rel,
                "role": "primary",
                "excluded_from_stats": False,
                "status_code": "r1_primary",
            }
            index[link.secondary_txn_id] = {
                "link_id": link.id,
                "relation_type": rel,
                "role": "secondary",
                "excluded_from_stats": True,
                "status_code": "r1_excluded",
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


def _counts_for_user(db: Session, user_id: str, *, month: str | None = None) -> ReconciliationCounts:
    stmt = select(models.ReconciliationLink.status).where(
        models.ReconciliationLink.user_id == user_id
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
        models.ReconciliationLink.user_id == user_id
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
    items = _hydrate_links(db, user_id, key, links)
    counts = _counts_for_user(db, user_id, month=month)
    ai_enabled = bool(settings and settings.deepseek_api_key.strip())
    ai_model = settings.deepseek_model if ai_enabled and settings else None
    return ReconciliationListResponse(
        items=items,
        counts=counts,
        ai_enabled=ai_enabled,
        ai_model=ai_model,
    )


def scan_reconciliations(
    db: Session,
    user_id: str,
    key: str,
    *,
    month: str | None = None,
    use_ai: bool = True,
    settings: Settings | None = None,
    ai_verifier: AiVerifierFn | None = None,
) -> ReconciliationScanResponse:
    """扫描用户已确认交易，运行「规则硬召回 + DeepSeek 语义复核」并入库待确认候选。"""
    stmt = select(models.Transaction).where(
        models.Transaction.user_id == user_id,
        models.Transaction.status == "confirmed",
    )
    if month:
        stmt = stmt.where(models.Transaction.month_index.in_(_adjacent_months(month)))
    records = list(db.scalars(stmt).all())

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

    ai_evaluated = 0
    ai_fallback_reason: str | None = None
    ai_targets: list[ReconciliationCandidate] = []
    if use_ai and candidates:
        for cand in candidates:
            existing = existing_by_pair.get(cand.pair_key)
            if existing is not None and existing.status == "pending" and existing.match_source == "deepseek":
                try:
                    old_detail = decrypt_json(key, existing.encrypted_detail)
                    if old_detail.get("ai_reason"):
                        cand.match_source = "deepseek"
                        cand.confidence = existing.confidence
                        cand.ai_reason = str(old_detail.get("ai_reason"))
                        cand.reason = str(old_detail.get("reason") or cand.reason)
                        continue
                except CryptoError:
                    pass
            ai_targets.append(cand)

    if use_ai and ai_targets:
        if ai_verifier is not None:
            ai_evaluated, ai_fallback_reason = ai_verifier(ai_targets)
        else:
            api_key = settings.deepseek_api_key if settings else None
            base_url = settings.deepseek_base_url if settings else None
            model = settings.deepseek_model if settings else None
            ai_evaluated, ai_fallback_reason = verify_candidates_with_deepseek(
                ai_targets,
                api_key=api_key,
                base_url=base_url,
                model=model,
            )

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
        elif existing.status == "pending":
            existing.primary_txn_id = cand.primary.id
            existing.secondary_txn_id = cand.secondary.id
            existing.relation_type = cand.relation_type
            existing.match_source = cand.match_source
            existing.confidence = cand.confidence
            existing.month_index = link_month
            existing.encrypted_detail = encrypt_json(key, detail_payload)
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


def decide_reconciliation(
    db: Session,
    user_id: str,
    key: str,
    link_id: str,
    req: ReconciliationDecisionRequest,
) -> ReconciliationItem:
    """执行用户对账决策：confirm（确认关联）/ dismiss（保留独立）/ revert（撤销关联）。"""
    link = db.scalar(
        select(models.ReconciliationLink).where(
            models.ReconciliationLink.id == link_id,
            models.ReconciliationLink.user_id == user_id,
        )
    )
    if link is None:
        raise _not_found()

    if req.expected_version is not None and link.version != req.expected_version:
        raise _conflict("VERSION_CONFLICT", "对账记录已被其他操作更新，请刷新后重试")

    prev_status = link.status
    now = utcnow()

    if req.action == "confirm":
        # 检查两条交易是否已被其他已确认对账占用
        clash = db.scalar(
            select(models.ReconciliationLink).where(
                models.ReconciliationLink.user_id == user_id,
                models.ReconciliationLink.status == "confirmed",
                models.ReconciliationLink.id != link.id,
                or_(
                    models.ReconciliationLink.primary_txn_id.in_(
                        [link.primary_txn_id, link.secondary_txn_id]
                    ),
                    models.ReconciliationLink.secondary_txn_id.in_(
                        [link.primary_txn_id, link.secondary_txn_id]
                    ),
                ),
            )
        )
        if clash is not None:
            raise _conflict(
                "RECONCILIATION_CONFLICT",
                "其中一笔交易已归属其他已确认对账组，请先撤销原关联后再操作",
            )
        if req.relation_type is not None:
            link.relation_type = req.relation_type
        link.status = "confirmed"
        link.decided_at = now
        link.version += 1
        link.updated_at = now
        _write_audit(
            db,
            user_id=user_id,
            link_id=link.id,
            action="confirmed",
            from_status=prev_status,
            to_status="confirmed",
            key=key,
            note=req.note,
        )
    elif req.action == "dismiss":
        link.status = "dismissed"
        link.decided_at = now
        link.version += 1
        link.updated_at = now
        _write_audit(
            db,
            user_id=user_id,
            link_id=link.id,
            action="dismissed",
            from_status=prev_status,
            to_status="dismissed",
            key=key,
            note=req.note,
        )
    elif req.action == "revert":
        if prev_status not in ("confirmed", "dismissed"):
            raise _unprocessable("action", "INVALID_STATE", "仅已关联或已忽略的记录可撤销")
        link.status = "reverted"
        link.decided_at = now
        link.version += 1
        link.updated_at = now
        _write_audit(
            db,
            user_id=user_id,
            link_id=link.id,
            action="reverted",
            from_status=prev_status,
            to_status="reverted",
            key=key,
            note=req.note,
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

    txns = list(
        db.scalars(
            select(models.Transaction).where(
                models.Transaction.user_id == user_id,
                models.Transaction.id.in_([req.primary_txn_id, req.secondary_txn_id]),
                models.Transaction.status == "confirmed",
            )
        ).all()
    )
    by_id = {t.id: t for t in txns}
    if req.primary_txn_id not in by_id or req.secondary_txn_id not in by_id:
        raise _not_found("指定交易不存在或不属于当前用户")

    pk = canonical_pair_key(req.primary_txn_id, req.secondary_txn_id)
    clash = db.scalar(
        select(models.ReconciliationLink).where(
            models.ReconciliationLink.user_id == user_id,
            models.ReconciliationLink.status == "confirmed",
            models.ReconciliationLink.pair_key != pk,
            or_(
                models.ReconciliationLink.primary_txn_id.in_(
                    [req.primary_txn_id, req.secondary_txn_id]
                ),
                models.ReconciliationLink.secondary_txn_id.in_(
                    [req.primary_txn_id, req.secondary_txn_id]
                ),
            ),
        )
    )
    if clash is not None:
        raise _conflict("RECONCILIATION_CONFLICT", "其中一笔交易已存在已确认对账关联")

    primary_rec = by_id[req.primary_txn_id]
    secondary_rec = by_id[req.secondary_txn_id]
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
