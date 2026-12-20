"""Read-only ledger projections and a narrow, consent-gated rule writer."""

import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import func, select

from .. import models
from ..contracts import Category, ResolvedCategory, Source
from ..crypto import CryptoError, decrypt_json
from ..errors import ApiError
from ..intelligence.normalize import normalize_merchant
from ..services import accounts, reporting, rules, rule_suggestions
from ..services.dedupe import CST
from .intent import (CATEGORY_NAMES, SOURCES, Intent, month_number, normalize, previous_month, span_months, valid_month)

METRICS = dict(net_expense="净支出", gross_expense="毛支出", income="收入", refund="退款", balance="收支差额")
LEDGER_SOURCE = {"id": "ledger_report", "label": "本人已确认、计入统计的账单"}
SAFE_INTEGER = 2**53 - 1


@dataclass(frozen=True)
class BillFacts:
    operation: str
    metric: str
    status: str
    count: int
    total_fen: int | None = None
    uncertain: bool = False


@dataclass(frozen=True)
class BillRead:
    text: str
    chart: dict | None = None
    facts: BillFacts | None = None
    choices: tuple[str, ...] = ()
    selected_label: str | None = None


def yuan(amount: int) -> str:
    return f"{'-' if amount < 0 else ''}¥{Decimal(abs(amount)) / 100:,.2f}"


def chart(kind, metric, title, start, end, points):
    if not points or any(abs(p["value_fen"]) > SAFE_INTEGER for p in points):
        return None
    if kind == "donut" and (any(p["value_fen"] < 0 for p in points) or not sum(p["value_fen"] for p in points)):
        return None
    return {"version": 1, "kind": kind, "metric": metric, "title": title, "unit": "fen",
            "period": {"start_month": start, "end_month": end}, "points": points}


def point(key, label, value):
    return {"key": key, "label": label, "value_fen": value}


def _row_category(row):
    value = row.get("category")
    return value if value in CATEGORY_NAMES else Category.pending.value


def _scope(db, user_id, key, month, category, source):
    ledger = reporting.load_monthly_ledger(db, user_id, month, key)
    selected = [(i, row) for i, row in ledger.included().items()
                if (not category or _row_category(row) == category) and (not source or ledger.stored[i].source == source)]
    return ledger, selected


def _warning(*ledgers):
    return "" if all(ledger.evidence_complete for ledger in ledgers) else (
        " 已排除的部分流水无法读取，正式统计仍可使用，完整对账拆解暂不可用。"
    )


def _period_label(start: str, end: str) -> str:
    return start if start == end else f"{start} 至 {end}"


def _scopes(db, user_id, key, intent):
    end = intent.end_month or intent.month
    if (not valid_month(intent.month, "9999-12") or not valid_month(end, "9999-12") or
            not 0 <= month_number(end) - month_number(intent.month) <= 2):
        raise ApiError("SYNC_MONTHS_INVALID", 422, "请选择最多三个连续月份。")
    return [(month, *_scope(db, user_id, key, month, intent.category, intent.source))
            for month in span_months(intent.month, end)]


def read_ranked_amounts(db, user_id, key, intent: Intent, aggregate=None):
    scopes = _scopes(db, user_id, key, intent)
    end = scopes[-1][0]
    period_label = _period_label(intent.month, end)
    ledgers = [ledger for _, ledger, _ in scopes]
    flow = intent.metric if intent.metric in ("income", "refund") else "expense"
    name = {"expense":"消费", "income":"收入", "refund":"退款"}[flow]
    metric = "expense_amount" if flow == "expense" else flow
    scope = "".join(f" · {label}" for label in (SOURCES.get(intent.source), CATEGORY_NAMES.get(intent.category)) if label)
    rows = sorted(
        ((i, row) for _, _, selected in scopes for i, row in selected if row["flow_type"] == flow),
        key=lambda item: (-item[1]["amount_fen"] if intent.ascending else item[1]["amount_fen"],
                          datetime.fromisoformat(item[1]["occurred_at"]), item[0]),
        reverse=True,
    )[:intent.limit]
    if aggregate is not None:
        aggregate.append(BillFacts("rank", metric, "matched" if rows else "empty", len(rows),
                                   sum(row["amount_fen"] for _, row in rows)))
    if not rows:
        return f"{period_label}{scope} 没有符合条件且计入统计的已确认{name}。" + _warning(*ledgers), None
    points = [point(str(n), f"{n}. {str(row.get('merchant') or '未命名流水')[:40]}", row["amount_fen"])
              for n, (_, row) in enumerate(rows, 1)]
    direction = "最小" if intent.ascending else "最大"
    title = f"{name}排行（{'从小到大' if intent.ascending else '从大到小'}）"
    summary = f"{period_label}{scope} {direction}的 {len(rows)} 笔{name}{'（毛支出）' if flow == 'expense' else ''}："
    summary += "；".join(f"{p['label']} {yuan(p['value_fen'])}" for p in points)
    if len(rows) < intent.limit:
        summary += f"。你要查 {intent.limit} 笔；这个范围内只有 {len(rows)} 笔符合条件的已确认{name}。"
    return summary + _warning(*ledgers), chart("bar", metric, title, intent.month, end, points)


def read_monthly_metrics(db, user_id, key, intent: Intent, aggregate=None):
    month, category = intent.month, intent.category
    scopes = _scopes(db, user_id, key, intent)
    end = scopes[-1][0]
    ledgers = [ledger for _, ledger, _ in scopes]
    totals = reporting.compute_totals([row for _, _, selected in scopes for _, row in selected])
    slug = intent.metric if intent.metric != "summary" else ("gross_expense" if category or intent.chart == "donut" else "net_expense")
    label = SOURCES.get(intent.source, "") + CATEGORY_NAMES.get(category, "") + METRICS[slug]
    current = getattr(totals, f"{slug}_fen")
    text = f"{_period_label(month, end)} {label} {yuan(current)}。"
    if category and intent.metric == "summary" and totals.refund_fen:
        text += f" 退款 {yuan(totals.refund_fen)}，净支出 {yuan(totals.net_expense_fen)}。"
    if slug == "net_expense":
        text += f" 毛支出 {yuan(totals.gross_expense_fen)}，退款 {yuan(totals.refund_fen)}。"
    relevant_flows = {
        "net_expense": {"expense", "refund"}, "gross_expense": {"expense"},
        "income": {"income"}, "refund": {"refund"}, "balance": {"expense", "refund", "income"},
    }[slug]
    count = sum(row["flow_type"] in relevant_flows for _, _, rows in scopes for _, row in rows)
    if aggregate is not None:
        aggregate.append(BillFacts("aggregate", slug, "matched" if count else "empty", count, current))
    empty = not any(selected for _, _, selected in scopes)
    if empty:
        text += " 此范围内没有符合条件且计入统计的已确认流水，图表按统计零值显示。"
    elif slug in ("income", "refund") and not any(
        row["flow_type"] == slug for _, _, rows in scopes for _, row in rows
    ):
        text += f" 此范围内没有符合条件且计入统计的已确认{METRICS[slug]}。"
    text += _warning(*ledgers)
    if intent.compare:
        previous = previous_month(month)
        old, old_selected = _scope(db, user_id, key, previous, category, intent.source)
        before = getattr(reporting.compute_totals([row for _, row in old_selected]), f"{slug}_fen")
        delta = current - before
        sign = "增加" if delta > 0 else "减少" if delta < 0 else "持平"
        change = sign + (yuan(abs(delta)) if delta else "")
        scope = "本月至今" if month == datetime.now(CST).strftime("%Y-%m") else f"{month} 整月"
        text += f" {scope}与 {previous} 整月的 {yuan(before)} 相比{change}。" + _warning(old)
        if intent.chart not in ("line", "donut"):
            return text, chart("bar", slug, label + "月度对比", previous, month,
                               [point(previous, previous, before), point(month, month, current)])
    if intent.chart == "line":
        if month != end:
            points = [point(m, m, getattr(reporting.compute_totals([row for _, row in rows]), f"{slug}_fen"))
                      for m, _, rows in scopes]
            return text, chart("line", slug, label + "月趋势", month, end, points)
        _, ledger, selected = scopes[0]
        days = defaultdict(list)
        for i, row in selected:
            days[ledger.days[i]].append(row)
        points = [point(day.isoformat(), day.isoformat(), getattr(reporting.compute_totals(days[day]), f"{slug}_fen"))
                  for day in reporting.month_days(month)]
        return text, chart("line", slug, label + "日趋势", month, end, points)
    if intent.chart == "donut":
        gross_by_category = defaultdict(int)
        for ledger in ledgers:
            for i, row in ledger.included().items():
                if (not intent.source or ledger.stored[i].source == intent.source) and row["flow_type"] == "expense":
                    gross_by_category[_row_category(row)] += row["amount_fen"]
        all_gross = sum(gross_by_category.values())
        if all_gross:
            if category:
                focus = totals.gross_expense_fen
                points = [point(category, CATEGORY_NAMES[category], focus), point("remainder", "其余支出", all_gross - focus)]
                text += f" 占{SOURCES.get(intent.source, '')}该账期毛支出 {Decimal(focus) * 100 / all_gross:.1f}%。"
            else:
                ordered = sorted(gross_by_category.items(), key=lambda item: (-item[1], item[0]))
                points = [point(code, CATEGORY_NAMES[code], value) for code, value in ordered]
            return text, chart("donut", "gross_expense", "毛支出占比", month, end, points)
        return text + " 没有正的毛支出作为占比分母。", None
    bars = [point(m, m, getattr(reporting.compute_totals([row for _, row in selected]), f"{slug}_fen"))
            for m, _, selected in scopes]
    if empty and len(bars) == 1:
        bars[0]["label"] = f"{month}（无符合记录）"
    return text, chart("bar", slug, label + ("月度汇总" if len(bars) > 1 else "汇总"), month, end, bars)


@dataclass(frozen=True)
class CounterpartyRead(BillRead):
    pass


_PARTY_SCAN_MONTHS = 60
_PARTY_SCAN_ROWS = 20_000
_ACCOUNT_SUFFIX = re.compile(r"(?:对公账户|对公账号|对公户|企业账户|结算账户|银行账户)$")


def _name_key(label: str) -> str:
    return re.sub(r"[\W_]+", "", normalize(label).casefold())


def _without_account(key: str) -> str:
    return _ACCOUNT_SUFFIX.sub("", key)


def _near_institution(a: str, b: str) -> bool:
    a, b = _without_account(a), _without_account(b)
    if a == b:
        return True
    # Same long stem with institution type changed is a candidate only, not an alias merge.
    stem_a, stem_b = re.sub(r"(?:大学|学院)$", "", a), re.sub(r"(?:大学|学院)$", "", b)
    return len(stem_a) >= 7 and stem_a == stem_b and stem_a != a and stem_b != b


def _counterparty_months(db, user_id, intent, current):
    base = (models.Transaction.user_id == user_id, models.Transaction.status == "confirmed",
            models.Transaction.month_index <= current)
    if intent.cumulative:
        found = db.execute(select(models.Transaction.month_index, func.count(models.Transaction.id))
            .where(*base).group_by(models.Transaction.month_index)
            .order_by(models.Transaction.month_index).limit(_PARTY_SCAN_MONTHS + 1)).all()
        if not found:
            return [], current, current, None
        if len(found) > _PARTY_SCAN_MONTHS or sum(n for _, n in found) > _PARTY_SCAN_ROWS:
            return [], current, current, "已导入账单超出单次查询上限。请先指定不超过三个月的账期，再按对方名称查询。"
        months = [month for month, _ in found if valid_month(month, current)]
        if len(months) != len(found):
            return [], current, current, "账本中有无法核实的账期。暂不能给出累计金额，请指定明确的月份重试。"
        return months, months[0], current, None
    first, end = intent.month, intent.end_month or intent.month
    if (not valid_month(first, current) or not valid_month(end, current) or
        not 0 <= month_number(end) - month_number(first) <= 2):
        return [], current, current, "请指定最多三个连续且不晚于当前月的账期。"
    size = db.scalar(select(func.count(models.Transaction.id)).where(
        *base, models.Transaction.month_index >= first, models.Transaction.month_index <= end,
    ))
    if size > _PARTY_SCAN_ROWS:
        return [], first, end, "该范围内应核对的流水过多，请缩小账期后再查。"
    return span_months(first, end), first, end, None


def read_counterparty_income(db, user_id, encryption_key, intent: Intent, *, now=None) -> CounterpartyRead:
    """Match only labels in the caller's confirmed, deduplicated, imported ledger."""
    day = ((now or datetime.now(CST)).astimezone(CST)).date()
    current = day.isoformat()[:7]
    name = intent.counterparty or ""
    query_key = _name_key(name)
    if not query_key:
        return CounterpartyRead("请给出账本上的对方名称，再查询已导入并计入统计的收款。")
    months, start, end, error = _counterparty_months(db, user_id, intent, current)
    if error:
        return CounterpartyRead(error)
    flow = "refund" if intent.metric == "refund" else "income"
    label = "退款" if flow == "refund" else "收入"
    only_day = date.fromisoformat(intent.day) if intent.day else None
    totals = {}
    matching_records = []
    incomplete_evidence = False
    for month in months:
        ledger = reporting.load_monthly_ledger(db, user_id, month, encryption_key)
        incomplete_evidence = incomplete_evidence or not ledger.evidence_complete
        for row_id, row in ledger.included().items():
            if (row["flow_type"] != flow or ledger.days[row_id] > day or (only_day and ledger.days[row_id] != only_day) or
                    (intent.source and ledger.stored[row_id].source != intent.source)):
                continue
            party = row.get("merchant")
            if not isinstance(party, str) or not party.strip() or len(party.strip()) > 120:
                continue
            party = party.strip()
            if not _name_key(party):
                continue
            key = _name_key(party)
            if key == query_key:
                matching_records.append((ledger.days[row_id], row["amount_fen"]))
            current_total = totals.get(key, (party, 0, 0))
            totals[key] = current_total[0], current_total[1] + row["amount_fen"], current_total[2] + 1
    actual = totals.get(query_key)
    similar = [] if intent.counterparty_exact else [
        (key, entry[0]) for key, entry in totals.items() if key != query_key and _near_institution(query_key, key)
    ]
    covered = (f"已导入账本 {only_day.isoformat()}" if only_day else
               f"已导入账本 {start} 至 {day.isoformat()}" if end == current else f"已导入账本 {_period_label(start, end)}")
    if intent.source:
        covered += " · " + SOURCES[intent.source]
    if actual is None and similar:
        ordered = tuple(orig for _, orig in sorted(similar, key=lambda pair: (len(pair[0]), pair[0]))[:6])
        return CounterpartyRead(f"{covered}：没找到与「{name[:70]}」完全相同的名称。"
                                "下列是账本里的相近名称，请选一项再核算；不会自动合并。", choices=ordered)
    if actual is None:
        tip = "没有可核对的该对方记录；这不代表银行账户未发生这笔交易。"
        if not months:
            tip = "这段范围内没有已导入并确认的流水，无法提供核算结果。"
        return CounterpartyRead(f"{covered}：未找到「{name[:70]}」的已确认{label}。{tip}",
                                facts=BillFacts("counterparty_income", flow, "empty", 0))
    party, value, cnt = actual
    other = " 账本里另有相近名称，本次未合并。" if similar else ""
    excluded = " 不含退款、内部转账、支出和已对账排除的记录。" if flow == "income" else " 只是已确认且计入统计的退款，不是收入。"
    evidence = " 部分已排除流水无法读取，完整对账拆解暂不可用。" if incomplete_evidence else ""
    answer = f"{covered}：按账本名称「{party}」核对，{cnt} 笔已确认且计入统计的{label}，合计 {yuan(value)}。{excluded}{other}{evidence}"
    for index, (record_day, record_amount) in enumerate(sorted(matching_records, reverse=True)[:12], 1):
        answer += f"\n{index}. {record_day.isoformat()}，{yuan(record_amount)}"
    if cnt > 12:
        answer += "\n上面显示最近 12 笔，完整明细可在流水页核对。"
    return CounterpartyRead(answer, chart("bar", flow, f"对方{label}合计（已导入账本）", start, end,
                                          [point("counterparty",party[:95],value)]),
                            facts=BillFacts("counterparty_income", flow, "matched", cnt, value), selected_label=party)



_TRANSFER_WORD = re.compile(r"(?:转[账帐]|汇款|汇出|跨行汇|转出)")
_INCOMING_WORD = re.compile(r"转入|汇入|给我|收款|到账|入账")
_NOT_OUTGOING = re.compile(r"退款|退回|冲正|退货|本人互转|活期互转|账户互转|余额宝|零钱通|朝朝宝|信用卡还款|自动还款")
_EXPLICIT_TRANSFER_DESCRIPTION = re.compile(
    r"^\s*(?:手机银行|网上银行|网银|跨行|同行|行内|行外|电子银行|银行|微信|支付宝)?\s*"
    r"(?:转[账帐](?:支出|转出|汇款|付款|给|至)?|汇款|汇出|转出)(?=$|[\s·:：/（(－-]|支出)"
)


def _direction(row: dict) -> str:
    description = row.get("description")
    description = normalize(description) if isinstance(description, str) else ""
    flow = row["flow_type"]
    if flow in ("income", "refund", "repayment") or _NOT_OUTGOING.search(description):
        return "ignore"
    if flow == "expense" and not _INCOMING_WORD.search(description) and _EXPLICIT_TRANSFER_DESCRIPTION.search(description):
        return "verified"
    # Transfer flow for existing imports may have lost debit/credit provenance. Never infer it
    # from the sign (persisted amounts are unsigned) or a sender/recipient name alone.
    if flow == "transfer" or (flow == "expense" and _TRANSFER_WORD.search(description)):
        return "uncertain"
    return "ignore"


def _paid_to_party(db, user_id, key, intent, month, today) -> BillRead:
    months, start, end, error = _counterparty_months(db, user_id, intent, month)
    if error:
        return BillRead(error)
    name_key = _name_key(intent.counterparty or "")
    if not name_key:
        return BillRead("请说一下要核对的收款方名称，不需要卡号或账号。")
    only_day = date.fromisoformat(intent.day) if intent.day else None
    grouped = defaultdict(list)
    ordinary_expenses = []
    for bucket in months:
        ledger = reporting.load_monthly_ledger(db, user_id, bucket, key)
        for row_id, row in ledger.included().items():
            day = ledger.days[row_id]
            if day > today or (only_day and day != only_day) or (
                    intent.source and ledger.stored[row_id].source != intent.source):
                continue
            if (party := row.get("merchant")) and isinstance(party, str) and len(party.strip()) <= 120:
                name = party.strip()
                party_key = _name_key(name)
                direction = _direction(row)
                if party_key and direction != "ignore":
                    grouped[party_key].append((direction, day, row["amount_fen"], name))
                elif (party_key == name_key and row["flow_type"] == "expense" and
                      not _NOT_OUTGOING.search(normalize(str(row.get("description") or "")))):
                    ordinary_expenses.append((day, row["amount_fen"], name))
    exact = grouped.get(name_key)
    short = 1 <= len(name_key) <= 3
    similar = [] if intent.counterparty_exact else [
        (len(k), k, matches[0][3]) for k, matches in grouped.items()
        if k != name_key and (k.startswith(name_key) if short else _near_institution(name_key, k))
    ]
    if similar and (exact is None or short):
        labels = ([exact[0][3]] if exact else []) + [x[2] for x in sorted(similar)[:6]]
        return BillRead("账本里有名称可能对应这个收款方。请选账本中的准确名称；不会按简称合并。",
                        choices=tuple(labels))
    cutoff = today.isoformat() if end == month else end
    covered = (f"已导入账本（{only_day.isoformat()}）" if only_day else
               f"已导入账本（{start} 至 {cutoff}）" if start != cutoff else f"已导入账本（{cutoff}）")
    if intent.source:
        covered += " · " + SOURCES[intent.source]
    shown_name = exact[0][3] if exact else intent.counterparty
    verified = sorted([(d, v) for direction, d, v, _ in (exact or []) if direction == "verified"],
                      reverse=True)
    uncertain = any(direction == "uncertain" for direction, *_ in (exact or []))
    if not verified:
        note = ("有同名的转账类记录，但来源未保留可靠的转出方向或转账类型，不能算作给对方付款；请在流水页打开原记录核对。"
                if uncertain else "未找到该对方已确认且能核实方向的转出；这不是银行全量流水的结论。")
        if ordinary_expenses:
            matches = sorted(ordinary_expenses, reverse=True)
            spend_total = sum(value for _, value, _ in matches)
            sample = "\n".join(f"{day.isoformat()}，{yuan(value)}" for day, value, _ in matches[:5])
            detail = f"另找到 {len(matches)} 笔同名普通支出，合计 {yuan(spend_total)}，单独列出供核对。"
            if len(matches) > 5:
                detail += "以下仅列最近 5 笔。"
            return BillRead(f"{covered}，按「{shown_name}」查转出：{note}\n{detail}\n{sample}\n"
                            "可在「全部账单」搜索该名称查看详情。", selected_label=matches[0][2])
        return BillRead(f"{covered}，按「{shown_name}」查转出：{note}",
                        facts=BillFacts("outgoing_to_party", "outgoing_transfer",
                                        "uncertain" if uncertain else "empty", 0, uncertain=uncertain),
                        selected_label=shown_name if exact else None)
    total = sum(amount for _, amount in verified)
    visible = verified[:12]
    items = "\n".join(f"{i}. {d.isoformat()}，{yuan(v)}" for i, (d, v) in enumerate(visible, 1))
    text = f"{covered}，按账本名称「{shown_name}」查到 {len(verified)} 笔可核实的转出，合计 {yuan(total)}。\n{items}"
    if len(verified) > len(visible):
        text += f"\n上面显示最近 {len(visible)} 笔，完整明细可在流水页按日期、来源核对。"
    if uncertain:
        text += "\n另有方向或类型未核实的同名记录，未纳入以上金额。"
    picture = chart("bar", "expense_amount", "已核实转出 · 逐笔金额" if len(verified) <= 12 else "已核实转出合计",
                    start, end, [point(str(i), f"{day.isoformat()} · 第 {i} 笔", value)
                                 for i, (day, value) in enumerate(verified, 1)] if len(verified) <= 12
                    else [point("transfer_total", "本轮已核实转出合计", total)])
    return BillRead(text, chart=picture, facts=BillFacts("outgoing_to_party", "outgoing_transfer", "matched",
                                          len(verified), total, uncertain=uncertain), selected_label=shown_name)


def _daily_records(db, user_id, key, intent, today) -> BillRead:
    try:
        day = date.fromisoformat(intent.day or "")
        if day > today or day.isoformat()[:7] != intent.month or intent.end_month != intent.month:
            raise ValueError()
    except ValueError:
        return BillRead("请给出一个不晚于今天的具体日期，例如 2026-11-12。")
    ledger, selected = _scope(db, user_id, key, intent.month, intent.category, intent.source)
    flows = {
        "gross_expense": ("expense",), "net_expense": ("expense", "refund"),
        "income": ("income",), "refund": ("refund",),
        "balance": ("income", "expense", "refund"), "summary": ("income", "expense", "refund"),
    }
    metric = intent.metric if intent.metric in flows else "summary"
    records = [row for row_id, row in selected if ledger.days[row_id] == day and row["flow_type"] in flows[metric]]
    labels = {"expense": "支出", "income": "收入", "refund": "退款"}
    covered = day.isoformat() + "".join(
        f" · {label}" for label in (SOURCES.get(intent.source), CATEGORY_NAMES.get(intent.category)) if label)
    if not records:
        return BillRead(f"{covered} 没有符合条件且计入统计的已确认流水。" + _warning(ledger),
                        facts=BillFacts("daily_detail", metric, "empty", 0))
    totals = reporting.compute_totals(records)
    value = getattr(totals, f"{metric}_fen") if metric != "summary" else None
    records.sort(key=lambda row: row["occurred_at"], reverse=True)
    rows = "\n".join(f"{i}. {labels[row['flow_type']]} · {str(row.get('merchant') or '未命名流水')[:54]} · {yuan(row['amount_fen'])}"
                     for i, row in enumerate(records[:12], 1))
    summary = f"{covered} 有 {len(records)} 笔符合条件且计入统计的已确认流水。"
    if value is not None:
        summary += f"{METRICS[metric]}合计 {yuan(value)}。"
    if len(records) > 12:
        summary += "下方仅显示最新 12 笔，若要锁定某条，请在流水页核对原记录。"
    # A signed net/balance total, or each day row when the requested flow is uniform. Never
    # aggregate dissimilar flow types or imply unconfirmed/absent items in a visualization.
    picture = (chart("bar", metric, "当日" + METRICS[metric], intent.month, intent.month,
                     [point(day.isoformat(), day.isoformat(), value)]) if value is not None else None)
    return BillRead(summary + "\n" + rows + _warning(ledger), chart=picture,
                    facts=BillFacts("daily_detail", metric, "matched", len(records), value))


QUERY_OPERATIONS = {
    "monthly":"aggregate", "top":"rank", "counterparty_income":"counterparty_income",
    "outgoing_to_party":"outgoing_to_party", "daily_detail":"daily_detail",
}


def query_bills(db, user_id, key, intent: Intent, *, today: date) -> BillRead:
    """Allow-listed, authenticated caller's read projection. No SQL or filters from the provider."""
    current = today.isoformat()[:7]
    if (intent.kind not in QUERY_OPERATIONS or intent.invalid or intent.alternative_period or
        intent.source not in {*SOURCES, None} or intent.category not in {*CATEGORY_NAMES, None} or
        not valid_month(intent.month, current) or not valid_month(intent.end_month, current) or
        not 0 <= month_number(intent.end_month) - month_number(intent.month) <= 2 or
        type(intent.limit) is not int or not 1 <= intent.limit <= 10 or
        intent.metric not in {*METRICS,"summary"}):
        raise ApiError("ASSISTANT_QUERY_INVALID", 422, "核对账单需要一个明确、有效的查询范围。")
    if intent.kind in ("counterparty_income", "outgoing_to_party"):
        if intent.day is not None:
            try:
                chosen = date.fromisoformat(intent.day)
                if (chosen > today or chosen.isoformat() != intent.day or
                        intent.month != intent.day[:7] or intent.month != intent.end_month or intent.cumulative):
                    raise ValueError()
            except (ValueError, TypeError):
                return BillRead("请选择一个不晚于今天的日期，再核对该对方的流水。")
    if intent.kind == "counterparty_income":
        return read_counterparty_income(db, user_id, key, intent, now=datetime.combine(today, datetime.min.time(), CST))
    if intent.kind == "outgoing_to_party":
        return _paid_to_party(db, user_id, key, intent, current, today)
    if intent.kind == "daily_detail":
        return _daily_records(db, user_id, key, intent, today)
    aggregate = []
    fn = read_ranked_amounts if intent.kind == "top" else read_monthly_metrics
    text, picture = fn(db, user_id, key, intent, aggregate)
    return BillRead(text, picture, aggregate[0] if aggregate else None)


def sync_accounts(db, user_id, key):
    return [item for item in accounts.list_accounts(db, user_id, key, include_disabled=False).items
            if item.bank_code.value == "pingan" and item.account_type.value == "debit"
            and item.card_last4 and re.fullmatch(r"\d{4}", item.card_last4)]


def matching_accounts(items, hint):
    normalized = normalize(hint).casefold()
    tail = re.search(r"(?:(?:尾号|尾数|末四位|后四位)\s*[:：]?\s*)(\d{4})(?!\d)", normalized)
    if tail:
        return [item for item in items if item.card_last4 == tail[1]]
    by_alias = [item for item in items if item.alias and normalize(item.alias).casefold() in normalized]
    if by_alias:
        return by_alias
    if re.search(r"尾号|尾数|末四位|后四位|工资卡|储蓄卡", normalized):
        return []
    return items


def account_display(account):
    return f"{account.alias[:80]} · 尾号 {account.card_last4}"


def validate_sync(db, user_id, key, intent, current, local, account_id=None):
    if not local:
        raise ApiError("LOCAL_AGENT_DISABLED", 403, "请在本机归账的同步页启动桌面采集。")
    if not valid_month(intent.month, current) or not valid_month(intent.end_month, current):
        raise ApiError("SYNC_MONTHS_INVALID", 422, "请选择当前月或过去的有效账期。")
    first = int(intent.month[:4]) * 12 + int(intent.month[5:])
    end = int(intent.end_month[:4]) * 12 + int(intent.end_month[5:])
    if not 0 <= end - first <= (0 if intent.source == "wechat" else 2):
        raise ApiError("SYNC_MONTHS_INVALID", 422, "微信只支持单月，支付宝和平安最多三个连续月。")
    if intent.source == "bank":
        found = next((item for item in sync_accounts(db, user_id, key) if item.id == account_id), None)
        if found is None:
            raise ApiError("PINGAN_ACCOUNT_INVALID", 422, "请重新选择本人已启用且有尾号的平安借记卡。")
        return found
    connector = db.scalar(select(models.SyncConnector).where(
        models.SyncConnector.user_id == user_id, models.SyncConnector.source == intent.source,
    ))
    if connector is not None and not connector.enabled:
        raise ApiError("ASSISTANT_CONNECTOR_DISABLED", 409, "此平台的连接器尚未启用，请前往同步页。")
    return None


def rule_name(source, merchant):
    name = normalize_merchant(merchant)
    if rule_suggestions.is_channel_merchant(source, name):
        raise ApiError("ASSISTANT_CHANNEL_MERCHANT", 422, "支付渠道或清算平台不能作为分类规则商户。")
    if not rule_suggestions.is_usable_rule_merchant(name):
        raise ApiError("ASSISTANT_INVALID_MERCHANT", 422, "请输入可识别的商户名称，不要包含敏感信息。")
    return name


def existing_rule(db, user_id, key, source, name):
    found = None
    rows = db.scalars(select(models.ClassificationRule).where(
        models.ClassificationRule.user_id == user_id, models.ClassificationRule.source == source,
    ).execution_options(populate_existing=True))
    for row in rows:
        try:
            payload = decrypt_json(key, row.encrypted_payload)
            if not isinstance(payload, dict) or not isinstance(payload.get("merchant_normalized"), str):
                raise ValueError
            category = ResolvedCategory(payload["category"]).value
        except (CryptoError, TypeError, ValueError, KeyError):
            raise ApiError("ASSISTANT_RULE_UNREADABLE", 503, "无法安全核对现有规则。") from None
        if payload["merchant_normalized"] == name:
            if found is not None:
                raise ApiError("ASSISTANT_RULE_CHANGED", 409, "现有同名规则不唯一，请先在规则页核对。")
            found = (row, category)
    return found


def write_confirmed_rule(db, user_id, key, intent: Intent):
    name = rule_name(intent.source, intent.merchant)
    category = ResolvedCategory(intent.category).value
    rules.lock_rule_owner(db, user_id)
    found = existing_rule(db, user_id, key, intent.source, name)
    if found is not None:
        if found[0].enabled and found[1] == category:
            db.rollback()
            return "已有相同规则，后续导入时会应用。"
        raise ApiError("ASSISTANT_RULE_CHANGED", 409, "该商户的规则已变化，请到规则页核对。")
    rules.insert_rule(db, key, user_id=user_id, source=intent.source, merchant_normalized=name, category=category)
    db.commit()
    return f"已创建{SOURCES[intent.source]}商户「{name}」的{CATEGORY_NAMES[category]}规则，仅影响后续导入。"
