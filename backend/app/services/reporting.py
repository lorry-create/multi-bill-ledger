"""月度报表的确定性计算。

唯一口径来源。`seed_demo` 的金额核对和 `GET /api/reports/monthly` 都调这里，
不允许各算一套——否则"核对通过的数"和"接口返回的数"迟早不一致，而且
没人能第一时间发现（docs/13：报告不维护另一套容易过期的累计总数）。

三条硬约束，全部来自契约与验收文档：
1. 只统计 `status == confirmed` 的交易；
2. 每次按用户 + 月份现算，不建汇总表；
3. `balance_fen` 是「收支差额」，**不是账户余额**，字段名和文档都不许混。
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from .. import models
from ..contracts import (
    BudgetStatus,
    Category,
    FlowType,
    MonthlyReport,
    MonthlyReportDailyTrendItem,
    MonthlyReportExpenseByCategoryItem,
    MonthlyReportNetExpenseEvidence,
    NetExpenseAdjustment,
    NetExpenseEvidenceSide,
    ResolvedCategory,
    Totals,
)
from ..crypto import CryptoError, decrypt_json
from ..errors import ApiError
from . import reconciliation as reconciliation_service
from .dedupe import day_key

NET_EXPENSE_EVIDENCE_WARNING = "已排除的记录中有数据无法读取，本月净支出仍按可核对记录统计，暂无法展示完整对账拆解。"


def compute_totals(rows: list[dict]) -> Totals:
    """按 flow_type 汇总。退款是净支出的减项，不是收入。"""
    income = sum(r["amount_fen"] for r in rows if r["flow_type"] == FlowType.income)
    gross = sum(r["amount_fen"] for r in rows if r["flow_type"] == FlowType.expense)
    refund = sum(r["amount_fen"] for r in rows if r["flow_type"] == FlowType.refund)
    net = gross - refund
    return Totals(
        income_fen=income,
        gross_expense_fen=gross,
        refund_fen=refund,
        net_expense_fen=net,
        balance_fen=income - net,
    )


def _incomplete_report() -> ApiError:
    return ApiError(
        "MONTHLY_REPORT_INCOMPLETE",
        503,
        "本月部分账单或预算无法读取，暂不能生成月报或导出 PDF。请联系管理员检查存储密钥和备份。",
    )


def _read_required_payload(key: str, encrypted_payload: str | None) -> dict:
    # 迁移异常或老数据可能缺失载荷；和密文损坏一样明确拒绝。
    if not encrypted_payload:
        raise _incomplete_report()
    try:
        return decrypt_json(key, encrypted_payload)
    except CryptoError:
        # 不把密文、单号或明细带进错误；损坏不是空月，不能静默下调报表或预算。
        raise _incomplete_report() from None


def month_days(month: str) -> list[date]:
    """YYYY-MM → 该月每个自然日。daily_trend 要求"无交易日各项为 0"，所以必须补满。"""
    year, mon = (int(part) for part in month.split("-"))
    last = calendar.monthrange(year, mon)[1]
    return [date(year, mon, day) for day in range(1, last + 1)]


def _category_order() -> dict[str, int]:
    """按契约里 ResolvedCategory 的声明顺序排，保证同一份数据每次顺序一致。"""
    return {item.value: index for index, item in enumerate(ResolvedCategory)}


def monthly_input_statement(user_id: str, month: str):
    """Projection used by the real report and the read-only impact check."""
    txn = models.Transaction
    edges = reconciliation_service.confirmed_link_edges(user_id).subquery()
    return (
        select(txn, edges).outerjoin(edges, or_(edges.c.primary_txn_id == txn.id,
                                                edges.c.secondary_txn_id == txn.id))
        .where(txn.user_id == user_id, txn.month_index == month, txn.status == "confirmed")
    )


def collect_monthly_input(joined):
    stored: dict[str, models.Transaction] = {}
    by_link = {}
    for item in joined:
        record = item[0]
        if record is None:
            continue
        stored.setdefault(record.id, record)
        if item.link_id is not None:
            by_link[item.link_id] = item
    return stored, [by_link[link_id] for link_id in sorted(by_link)]


def monthly_exclusions(stored, edges) -> dict[str, str]:
    excluded_by: dict[str, str] = {}
    for edge in sorted(edges, key=lambda item: item.link_id):
        for txn_id in reconciliation_service.excluded_txn_ids_for_link(
            edge.relation_type, edge.primary_txn_id, edge.secondary_txn_id,
        ):
            if txn_id in stored:
                excluded_by.setdefault(txn_id, edge.link_id)
    return excluded_by


def read_monthly_transaction(key: str, encrypted_payload: str, month: str) -> tuple[dict, date]:
    row = _read_required_payload(key, encrypted_payload)
    amount = row.get("amount_fen")
    day = _day_of(row.get("occurred_at"))
    # 不把缺字段、坏密文或无效日期伪装成零。
    if (type(amount) is not int or amount < 0 or row.get("flow_type") not in tuple(FlowType)
            or day is None or day.isoformat()[:7] != month):
        raise _incomplete_report()
    return row, day


def included_monthly_rows(raw_rows, exclusions) -> dict:
    return {txn_id: row for txn_id, row in raw_rows.items() if txn_id not in exclusions}


def _evidence(
    stored: dict, ordered: list, excluded_by: dict[str, str],
    raw_rows: dict[str, dict], days: dict[str, date], final: Totals,
) -> MonthlyReportNetExpenseEvidence:
    def side(txn_id: str, link_id: str) -> NetExpenseEvidenceSide:
        row = raw_rows.get(txn_id)
        if row is None:
            return NetExpenseEvidenceSide(disposition="outside_month", delta_fen=0)
        own_exclusion = excluded_by.get(txn_id)
        if own_exclusion == link_id:
            disposition = "excluded"
            delta = -compute_totals([row]).net_expense_fen
        else:
            disposition = "already_accounted" if own_exclusion is not None else "retained"
            delta = 0
        return NetExpenseEvidenceSide(
            disposition=disposition, delta_fen=delta, source=stored[txn_id].source,
            date=days[txn_id], flow_type=row["flow_type"], amount_fen=row["amount_fen"],
        )

    attributed = set(excluded_by.values())
    adjustments = []
    for edge in ordered:
        if edge.link_id not in attributed:
            continue
        primary = side(edge.primary_txn_id, edge.link_id)
        secondary = side(edge.secondary_txn_id, edge.link_id)
        adjustments.append(NetExpenseAdjustment(
            link_id=edge.link_id, relation_type=edge.relation_type,
            adjustment_fen=primary.delta_fen + secondary.delta_fen, primary=primary, secondary=secondary,
        ))
    raw_net = compute_totals(list(raw_rows.values())).net_expense_fen
    return MonthlyReportNetExpenseEvidence(
        raw_net_expense_fen=raw_net,
        adjustment_fen=sum(item.adjustment_fen for item in adjustments),
        final_net_expense_fen=final.net_expense_fen,
        adjustments=adjustments,
    )


@dataclass
class MonthlyLedger:
    stored: dict
    ordered: list
    excluded_by: dict[str, str]
    raw_rows: dict[str, dict]
    days: dict[str, date]
    evidence_complete: bool

    def included(self) -> dict[str, dict]:
        return included_monthly_rows(self.raw_rows, self.excluded_by)


def load_monthly_ledger(db: Session, user_id: str, month: str, key: str) -> MonthlyLedger:
    """Read the same confirmed, owned and reconciled projection for reports and tools."""
    stored, ordered = collect_monthly_input(db.execute(monthly_input_statement(user_id, month)))
    excluded_by = monthly_exclusions(stored, ordered)
    raw_rows: dict[str, dict] = {}
    days: dict[str, date] = {}
    evidence_complete = True
    for txn_id, record in stored.items():
        try:
            row, day = read_monthly_transaction(key, record.encrypted_payload, month)
        except ApiError:
            if txn_id not in excluded_by:
                raise
            # 正式净额本来就不含该行；但原始净额和调整都不能再证明。
            evidence_complete = False
            continue
        raw_rows[txn_id] = row
        days[txn_id] = day

    return MonthlyLedger(stored, ordered, excluded_by, raw_rows, days, evidence_complete)


def build_monthly_report(
    db: Session, user_id: str, month: str, key: str, *, ledger: MonthlyLedger | None = None,
) -> MonthlyReport:
    """正式统计与净支出拆账来自同一组已确认流水。"""
    ledger = ledger or load_monthly_ledger(db, user_id, month, key)
    rows = ledger.included()
    days = ledger.days
    totals = compute_totals(list(rows.values()))
    evidence = _evidence(ledger.stored, ledger.ordered, ledger.excluded_by, ledger.raw_rows, days, totals) if ledger.evidence_complete else None

    by_category: dict[str, int] = {}
    daily: dict[date, dict[str, int]] = {}
    net_by_category: dict[str, int] = {}

    for txn_id, row in rows.items():
        flow = row["flow_type"]
        amount = row["amount_fen"]
        category = row.get("category") or Category.pending.value

        if flow == FlowType.expense:
            by_category[category] = by_category.get(category, 0) + amount
            net_by_category[category] = net_by_category.get(category, 0) + amount
        elif flow == FlowType.refund:
            net_by_category[category] = net_by_category.get(category, 0) - amount

        day = days[txn_id]
        bucket = daily.setdefault(
            day,
            {"income_fen": 0, "gross_expense_fen": 0, "refund_fen": 0},
        )
        if flow == FlowType.income:
            bucket["income_fen"] += amount
        elif flow == FlowType.expense:
            bucket["gross_expense_fen"] += amount
        elif flow == FlowType.refund:
            bucket["refund_fen"] += amount

    order = _category_order()
    expense_items: list[MonthlyReportExpenseByCategoryItem] = []
    for cat_value, amount in sorted(by_category.items(), key=lambda pair: order.get(pair[0], 999)):
        # 契约：仅返回毛支出大于 0 的类别
        if amount <= 0:
            continue
        try:
            category = Category(cat_value)
        except ValueError:
            # 库里存在已废弃的类别码时跳过该条，不让整张月报 500
            continue
        expense_items.append(
            MonthlyReportExpenseByCategoryItem(category=category, amount_fen=amount)
        )

    trend = []
    for day in month_days(month):
        bucket = daily.get(day, {"income_fen": 0, "gross_expense_fen": 0, "refund_fen": 0})
        trend.append(
            MonthlyReportDailyTrendItem(
                date=day,
                income_fen=bucket["income_fen"],
                gross_expense_fen=bucket["gross_expense_fen"],
                refund_fen=bucket["refund_fen"],
                net_expense_fen=bucket["gross_expense_fen"] - bucket["refund_fen"],
            )
        )

    return MonthlyReport(
        month=month,
        totals=totals,
        expense_by_category=expense_items,
        daily_trend=trend,
        budgets=_budget_statuses(db, user_id, month, key, net_by_category, order),
        net_expense_evidence=evidence,
        **({} if ledger.evidence_complete else {"net_expense_evidence_unavailable_reason": "excluded_data_unreadable"}),
    )


def _day_of(value: str | None) -> date | None:
    """取和入库归月一致的上海自然日，不能直接截取带其他时区的 ISO 字串。"""
    if not isinstance(value, str) or not value:
        return None
    try:
        return date.fromisoformat(day_key(datetime.fromisoformat(value)))
    except ValueError:
        return None


def _budget_statuses(
    db: Session,
    user_id: str,
    month: str,
    key: str,
    net_by_category: dict[str, int],
    order: dict[str, int],
) -> list[BudgetStatus]:
    records = db.scalars(
        select(models.Budget).where(
            models.Budget.user_id == user_id,
            models.Budget.month == month,
        )
    ).all()

    items: list[BudgetStatus] = []
    for record in records:
        payload = _read_required_payload(key, record.encrypted_payload)
        budget_fen = payload.get("amount_fen")
        if type(budget_fen) is not int or budget_fen < 0:
            raise _incomplete_report()
        # 用净支出而不是毛支出：退款回到预算里，才符合"这个月还能花多少"的直觉（A10）
        spent = net_by_category.get(record.category, 0)
        try:
            category = ResolvedCategory(record.category)
        except ValueError:
            # pending 或历史类别码不能出现在预算里（契约要求 ResolvedCategory）
            continue
        items.append(
            BudgetStatus(
                category=category,
                budget_fen=max(0, budget_fen),
                spent_fen=spent,
                remaining_fen=budget_fen - spent,
                over_fen=max(0, spent - budget_fen),
            )
        )
    items.sort(key=lambda item: order.get(item.category.value, 999))
    return items
