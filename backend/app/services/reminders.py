"""按月账单导入与对账提醒服务（T05）。"""

from __future__ import annotations

import calendar
import re
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import models
from ..contracts import ErrorDetails, FieldError
from ..crypto import CryptoError, decrypt_json
from ..db import utcnow
from ..errors import ApiError
from ..reminder_schemas import (
    MonthlyReminderResponse,
    ReminderActionItem,
    ReminderConfigOut,
    ReminderConfigPatch,
    SourceCoverageItem,
)

from . import reconciliation as reconciliation_service

SHANGHAI = ZoneInfo("Asia/Shanghai")
_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def default_target_month(now_local: datetime | None = None) -> str:
    """默认检查上个自然月（每月月初提醒导入上月完整账单）。"""
    dt = now_local or datetime.now(SHANGHAI)
    year, month = (dt.year - 1, 12) if dt.month == 1 else (dt.year, dt.month - 1)
    return f"{year:04d}-{month:02d}"


def _get_or_default_config(db: Session, user_id: str) -> ReminderConfigOut:
    row = db.get(models.ReminderConfig, user_id)
    if row is None:
        return ReminderConfigOut()
    return ReminderConfigOut(
        enabled=row.enabled,
        day_of_month=row.day_of_month,
        remind_wechat=row.remind_wechat,
        remind_alipay=row.remind_alipay,
        remind_bank_accounts=row.remind_bank_accounts,
        remind_reconciliation=row.remind_reconciliation,
        dismissed_month=row.dismissed_month,
    )


def update_reminder_config(
    db: Session, user_id: str, patch: ReminderConfigPatch
) -> ReminderConfigOut:
    if patch.dismissed_month is not None and patch.dismissed_month != "":
        if not _MONTH_RE.match(patch.dismissed_month):
            raise ApiError(
                "VALIDATION_ERROR",
                422,
                "dismissed_month 必须为 YYYY-MM 或空串",
                ErrorDetails(
                    fields=[
                        FieldError(
                            field="dismissed_month",
                            row_id=None,
                            code="INVALID_MONTH",
                            message="月份格式应为 YYYY-MM",
                        )
                    ]
                ),
            )

    row = db.get(models.ReminderConfig, user_id)
    if row is None:
        row = models.ReminderConfig(user_id=user_id)
        db.add(row)

    if patch.enabled is not None:
        row.enabled = patch.enabled
    if patch.day_of_month is not None:
        row.day_of_month = patch.day_of_month
    if patch.remind_wechat is not None:
        row.remind_wechat = patch.remind_wechat
    if patch.remind_alipay is not None:
        row.remind_alipay = patch.remind_alipay
    if patch.remind_bank_accounts is not None:
        row.remind_bank_accounts = patch.remind_bank_accounts
    if patch.remind_reconciliation is not None:
        row.remind_reconciliation = patch.remind_reconciliation
    if patch.dismissed_month is not None:
        row.dismissed_month = patch.dismissed_month or None
    row.updated_at = utcnow()
    db.commit()
    return _get_or_default_config(db, user_id)


def _month_date_bounds(month: str) -> tuple[str, str]:
    y, m = (int(p) for p in month.split("-"))
    last = calendar.monthrange(y, m)[1]
    return f"{month}-01", f"{month}-{last:02d}"


def build_monthly_reminders(
    db: Session,
    user_id: str,
    key: str,
    *,
    month: str | None = None,
    now_local: datetime | None = None,
) -> MonthlyReminderResponse:
    local_now = now_local or datetime.now(SHANGHAI)
    target = month or default_target_month(local_now)
    config = _get_or_default_config(db, user_id)

    current_ym = f"{local_now.year:04d}-{local_now.month:02d}"
    prev_ym = default_target_month(local_now)
    if target < prev_ym:
        is_due = True
    elif target == prev_ym:
        is_due = local_now.day >= config.day_of_month
    else:
        is_due = target == current_ym and local_now.day >= config.day_of_month

    dismissed = bool(config.dismissed_month == target)

    # 1) 统计 target 月已确认交易（排除已确认对账中剔除的重复/互转记录，按 source 与 account_id）
    excluded_ids = reconciliation_service.excluded_txn_ids_for_user(db, user_id)
    txn_rows = db.execute(
        select(
            models.Transaction.id,
            models.Transaction.source,
            models.Transaction.account_id,
            models.Transaction.category,
        ).where(
            models.Transaction.user_id == user_id,
            models.Transaction.month_index == target,
            models.Transaction.status == "confirmed",
        )
    ).all()
    by_source: dict[str, int] = {}
    by_account: dict[str, int] = {}
    uncategorized = 0
    for txn_id, src, acc_id, cat in txn_rows:
        if txn_id in excluded_ids:
            continue
        by_source[src] = by_source.get(src, 0) + 1
        if acc_id:
            by_account[acc_id] = by_account.get(acc_id, 0) + 1
        if cat == "pending":
            uncategorized += 1

    # 2) 统计当前尚未确认的导入批次（pending_review / uploaded / processing）
    pending_batches = db.scalars(
        select(models.ImportBatch).where(
            models.ImportBatch.user_id == user_id,
            models.ImportBatch.status.in_(["pending_review", "uploaded", "processing"]),
        )
    ).all()
    pending_by_source: dict[str, list[models.ImportBatch]] = {}
    pending_by_account: dict[str, list[models.ImportBatch]] = {}
    for b in pending_batches:
        pending_by_source.setdefault(b.source, []).append(b)
        if b.account_id:
            pending_by_account.setdefault(b.account_id, []).append(b)

    # 兼容 complete 字段：仅表示已有本月确认记录，不表示整月账单齐全。
    coverage: list[SourceCoverageItem] = []
    items: list[ReminderActionItem] = []

    platform_specs = [
        ("wechat", "微信支付", config.remind_wechat),
        ("alipay", "支付宝", config.remind_alipay),
    ]
    for src_code, label, should_remind in platform_specs:
        if not should_remind:
            continue
        cnt = by_source.get(src_code, 0)
        p_batches = pending_by_source.get(src_code, [])
        if cnt > 0:
            status = "complete"
            route = f"/transactions?source={src_code}"
        elif p_batches:
            status = "pending_batch"
            route = f"/import/{p_batches[0].id}"
        else:
            status = "missing"
            route = f"/import?source={src_code}"

        coverage.append(
            SourceCoverageItem(
                key=f"source:{src_code}",
                label=label,
                source=src_code,  # type: ignore[arg-type]
                transaction_count=cnt,
                pending_batch_count=len(p_batches),
                status=status,  # type: ignore[arg-type]
                action_route=route,
            )
        )
        if status == "pending_batch":
            items.append(
                ReminderActionItem(
                    id=f"pending-batch-{src_code}",
                    kind="pending_batch",
                    severity="warning",
                    title=f"{label}有 {len(p_batches)} 个待核对批次",
                    detail=f"请核对并确认入账，使 {target} 月报数据完整。",
                    action_label="继续核对",
                    action_route=route,
                )
            )
        elif status == "missing":
            items.append(
                ReminderActionItem(
                    id=f"missing-source-{src_code}-{target}",
                    kind="missing_source",
                    severity="info",
                    title=f"{target} 尚未导入{label}账单",
                    detail=f"可手动上传 CSV/XLSX/截图，或前往自动同步页由电脑助手一键取件。",
                    action_label="去导入",
                    action_route=route,
                )
            )

    # 3) 检查用户已启用的银行卡 / 信用卡账户
    if config.remind_bank_accounts:
        accounts = db.scalars(
            select(models.Account)
            .where(
                models.Account.user_id == user_id,
                models.Account.enabled.is_(True),
            )
            .order_by(models.Account.created_at)
        ).all()
        for acc in accounts:
            label = acc.bank_code.upper()
            try:
                payload = decrypt_json(key, acc.encrypted_payload)
                alias = str(payload.get("alias") or payload.get("bank_name") or "").strip()
                last4 = str(payload.get("card_last4") or "").strip()
                if alias:
                    label = f"{alias}（{last4}）" if last4 else alias
            except CryptoError:
                pass
            cnt = by_account.get(acc.id, 0)
            p_batches = pending_by_account.get(acc.id, [])
            if cnt > 0:
                status = "complete"
                route = f"/transactions?source=bank&account_id={acc.id}"
            elif p_batches:
                status = "pending_batch"
                route = f"/import/{p_batches[0].id}"
            else:
                status = "missing"
                route = f"/import?source=bank&account_id={acc.id}"

            acc_type = "credit" if acc.account_type == "credit" else "debit"
            coverage.append(
                SourceCoverageItem(
                    key=f"account:{acc.id}",
                    label=label,
                    source="bank",
                    account_id=acc.id,
                    account_type=acc_type,
                    transaction_count=cnt,
                    pending_batch_count=len(p_batches),
                    status=status,  # type: ignore[arg-type]
                    action_route=route,
                )
            )
            if status == "pending_batch":
                items.append(
                    ReminderActionItem(
                        id=f"pending-batch-acc-{acc.id}",
                        kind="pending_batch",
                        severity="warning",
                        title=f"{label} 有待核对银行流水",
                        detail=f"导入草稿已生成，请确认入账后参与 {target} 月报与跨来源对账。",
                        action_label="继续核对",
                        action_route=route,
                    )
                )
            elif status == "missing":
                card_kind = "信用卡账单" if acc_type == "credit" else "储蓄卡流水"
                items.append(
                    ReminderActionItem(
                        id=f"missing-acc-{acc.id}-{target}",
                        kind="missing_account",
                        severity="info",
                        title=f"{target} 尚未导入 {label}",
                        detail=f"支持上传该卡 {card_kind}（CSV / XLSX / 加密 PDF），导入后可自动跨来源去重。",
                        action_label="导入该卡",
                        action_route=route,
                    )
                )

    # 4) 检查跨来源待对账候选数
    pending_recon = 0
    if config.remind_reconciliation:
        pending_recon = int(
            db.scalar(
                select(func.count())
                .select_from(models.ReconciliationLink)
                .where(
                    models.ReconciliationLink.user_id == user_id,
                    models.ReconciliationLink.status == "pending",
                    models.ReconciliationLink.month_index == target,
                )
            )
            or 0
        )
        if pending_recon > 0:
            items.append(
                ReminderActionItem(
                    id=f"pending-recon-{target}",
                    kind="pending_reconciliation",
                    severity="warning",
                    title=f"{target} 有 {pending_recon} 组跨来源待对账候选",
                    detail="核对微信/支付宝与银行卡之间的同笔消费、转账或退款，避免月报重复统计。",
                    action_label="去对账",
                    action_route="/reconciliation",
                )
            )

    # 5) 待分类交易提醒
    if uncategorized > 0:
        d_from, d_to = _month_date_bounds(target)
        items.append(
            ReminderActionItem(
                id=f"uncategorized-{target}",
                kind="uncategorized_txns",
                severity="info",
                title=f"{target} 有 {uncategorized} 笔待分类交易",
                detail="补充分类并勾选「记住商户」后，下月同商户将自动归类。",
                action_label="去补分类",
                action_route=f"/transactions?category=pending&date_from={d_from}&date_to={d_to}",
            )
        )

    return MonthlyReminderResponse(
        target_month=target,
        reference_date=local_now.date().isoformat(),
        is_due=is_due,
        dismissed=dismissed,
        all_complete=len(items) == 0,
        pending_reconciliation_count=pending_recon,
        uncategorized_count=uncategorized,
        config=config,
        coverage=coverage,
        items=items,
    )
