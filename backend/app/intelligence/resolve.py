"""交互式缺失字段补充；用户说明与草稿只在本机确定性处理。"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any

from ..contracts import (
    Category,
    ClassificationSource,
    FlowType,
    Issue,
    TransactionDraft,
)
from .base import (
    ISSUE_CATEGORY_UNCERTAIN,
    ISSUE_FLOW_TYPE_UNKNOWN,
    ISSUE_INVALID_TIME,
    ISSUE_TIME_MISSING,
)

CST = timezone(timedelta(hours=8))

_MISSING_YEAR_HINT_RE = re.compile(r"截图时间缺少具体年份[（(]([^）)]+)[）)]")
_STANDALONE_YEAR_RE = re.compile(
    r"^(?:全部|所有|都是|均为|统一|按|默认)?\s*(20\d{2})\s*年?(?:度|吧|哦|哈|的)?\s*[。.!！]?$"
)
_FULL_DT_RE = re.compile(
    r"(20\d{2})\s*[年/\-.]\s*(\d{1,2})\s*[月/\-.]\s*(\d{1,2})\s*日?"
    r"(?:[T\s]*(\d{1,2}):(\d{1,2})(?::(\d{1,2}))?)?"
)
_PARTIAL_MD_RE = re.compile(
    r"(\d{1,2})\s*[月/\-.]\s*(\d{1,2})\s*日?"
    r"(?:\s*(\d{1,2}):(\d{1,2})(?::(\d{1,2}))?)?"
)
_YEAR_RE = re.compile(r"(?<!\d)(20\d{2})(?!\d)\s*年?")
_CLAUSE_SPLIT_RE = re.compile(r"[,，;；。\n]+")

_CATEGORY_ALIASES: tuple[tuple[Category, tuple[str, ...]], ...] = (
    (Category.dining, ("餐饮", "美食", "吃饭", "外卖", "零食", "coffee", "dining")),
    (Category.transport, ("交通", "出行", "打车", "地铁", "公交", "高铁", "加油", "transport")),
    (Category.shopping, ("购物", "网购", "日用", "百货", "淘宝", "京东", "shopping")),
    (Category.salary, ("工资", "薪资", "奖金", "薪水", "salary")),
    (Category.housing, ("居住", "住房", "房租", "水电", "物业", "宽带", "话费", "housing")),
    (Category.entertainment, ("娱乐", "电影", "游戏", "会员", "影音", "旅游", "entertainment")),
    (Category.health, ("医疗", "医药", "看病", "挂号", "体检", "医院", "health")),
    (Category.education, ("教育", "学习", "课程", "学费", "书籍", "考试", "education")),
    (Category.other, ("其他", "其它", "杂项", "人情", "红包", "other")),
)

_FLOW_ALIASES: tuple[tuple[FlowType, tuple[str, ...]], ...] = (
    (FlowType.income, ("收入", "收款", "income")),
    (FlowType.expense, ("支出", "消费", "付款", "expense")),
    (FlowType.refund, ("退款", "退货", "refund")),
    (FlowType.transfer, ("转账", "内部转账", "transfer")),
    (FlowType.repayment, ("还款", "信用卡还款", "repayment")),
)

def extract_missing_year_hint(issues: list[Issue]) -> str | None:
    """从 TIME_MISSING 提示文本中提取缺少具体年份的局部月日时间。"""
    for issue in issues:
        if issue.code != ISSUE_TIME_MISSING:
            continue
        matched = _MISSING_YEAR_HINT_RE.search(issue.message or "")
        if matched:
            hint = matched.group(1).strip()
            if hint:
                return hint
    return None


def _build_cst_datetime(
    year: int,
    month: int,
    day: int,
    hour: int = 0,
    minute: int = 0,
    second: int = 0,
) -> datetime | None:
    if not (2000 <= year <= 2100):
        return None
    try:
        return datetime(year, month, day, hour, minute, second, tzinfo=CST)
    except ValueError:
        return None


def combine_year_with_partial_datetime(raw_partial: str, year: int) -> datetime | None:
    """将用户确认的年份与截图识别的局部月日时间拼接为带时区 datetime。"""
    text = (raw_partial or "").strip()
    if not text:
        return None

    full_match = _FULL_DT_RE.search(text)
    if full_match and int(full_match.group(1)) == year:
        return _build_cst_datetime(
            int(full_match.group(1)),
            int(full_match.group(2)),
            int(full_match.group(3)),
            int(full_match.group(4) or 0),
            int(full_match.group(5) or 0),
            int(full_match.group(6) or 0),
        )

    matched = _PARTIAL_MD_RE.search(text)
    if not matched:
        return None
    return _build_cst_datetime(
        year,
        int(matched.group(1)),
        int(matched.group(2)),
        int(matched.group(3) or 0),
        int(matched.group(4) or 0),
        int(matched.group(5) or 0),
    )


def parse_resolved_datetime(raw: Any) -> datetime | None:
    """解析补全后的完整日期时间字符串并统一转为 Asia/Shanghai (+08:00)。"""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None

    iso_candidate = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        parsed = datetime.fromisoformat(iso_candidate)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=CST)
        else:
            parsed = parsed.astimezone(CST)
        if 2000 <= parsed.year <= 2100:
            return parsed
        return None
    except ValueError:
        pass

    matched = _FULL_DT_RE.fullmatch(text)
    if not matched:
        return None
    return _build_cst_datetime(
        int(matched.group(1)),
        int(matched.group(2)),
        int(matched.group(3)),
        int(matched.group(4) or 0),
        int(matched.group(5) or 0),
        int(matched.group(6) or 0),
    )


def is_simple_year_only(default_year: int | None, instruction: str | None) -> int | None:
    """判断用户输入是否等价于纯单一确认年份（无复杂多行自然语言约束）。"""
    text = (instruction or "").strip()
    if not text:
        return default_year
    matched = _STANDALONE_YEAR_RE.match(text)
    if not matched:
        return None
    parsed_year = int(matched.group(1))
    if not (2000 <= parsed_year <= 2100):
        return None
    if default_year is not None and default_year != parsed_year:
        return None
    return parsed_year


def _parse_category_value(raw: Any) -> Category | None:
    if not isinstance(raw, str):
        return None
    val = raw.strip().lower()
    for member in Category:
        if member != Category.pending and val == member.value:
            return member
    return None


def _parse_flow_type_value(raw: Any) -> FlowType | None:
    if not isinstance(raw, str):
        return None
    val = raw.strip().lower()
    for member in FlowType:
        if val == member.value:
            return member
    return None


def apply_draft_updates(
    drafts: list[TransactionDraft],
    updates: dict[str, dict[str, Any]],
) -> list[TransactionDraft]:
    """将经过校验的字段更新合入草稿列表，并清除对应已解决的 issue。"""
    resolved: list[TransactionDraft] = []
    for draft in drafts:
        patch = updates.get(draft.row_id)
        if not patch:
            resolved.append(draft)
            continue

        new_fields: dict[str, Any] = {}
        issues = list(draft.issues)

        new_dt = patch.get("occurred_at")
        if isinstance(new_dt, datetime):
            if new_dt.tzinfo is None:
                new_dt = new_dt.replace(tzinfo=CST)
            new_fields["occurred_at"] = new_dt.astimezone(CST)
            issues = [
                item
                for item in issues
                if item.code not in (ISSUE_TIME_MISSING, ISSUE_INVALID_TIME)
                and item.field != "occurred_at"
            ]

        new_cat = patch.get("category")
        if isinstance(new_cat, Category) and new_cat != Category.pending:
            new_fields["category"] = new_cat
            source = patch.get("classification_source")
            if isinstance(source, ClassificationSource):
                new_fields["classification_source"] = source
            reason = str(patch.get("classification_reason") or "").strip()
            if reason:
                new_fields["classification_reason"] = reason
            issues = [
                item
                for item in issues
                if item.code != ISSUE_CATEGORY_UNCERTAIN and item.field != "category"
            ]

        new_flow = patch.get("flow_type")
        if isinstance(new_flow, FlowType):
            new_fields["flow_type"] = new_flow
            issues = [
                item
                for item in issues
                if item.code != ISSUE_FLOW_TYPE_UNKNOWN and item.field != "flow_type"
            ]

        new_fields["issues"] = issues
        resolved.append(draft.model_copy(update=new_fields))
    return resolved


def _extract_clause_indices(clause: str, total: int, unassigned: list[int]) -> list[int]:
    """从单条中文子句解析目标行索引（0-based）。"""
    matched_front = re.search(r"前\s*(\d+)\s*[笔条行]", clause)
    if matched_front:
        count = min(total, max(0, int(matched_front.group(1))))
        return list(range(count))

    matched_back = re.search(r"(?:后|最后)\s*(\d+)\s*[笔条行]", clause)
    if matched_back:
        count = min(total, max(0, int(matched_back.group(1))))
        return list(range(max(0, total - count), total))

    if "最后一" in clause and total > 0:
        return [total - 1]

    matched_range = re.search(r"第?\s*(\d+)\s*[-~至到]\s*第?\s*(\d+)\s*[笔条行]?", clause)
    if matched_range:
        start = max(1, int(matched_range.group(1)))
        end = min(total, int(matched_range.group(2)))
        if start <= end:
            return [idx - 1 for idx in range(start, end + 1)]

    explicit_nums = re.findall(r"第\s*(\d+)", clause)
    if explicit_nums:
        return [int(n) - 1 for n in explicit_nums if 1 <= int(n) <= total]

    if any(word in clause for word in ("其余", "剩下", "剩余", "其他几笔", "其它几笔")):
        return list(unassigned)

    if any(word in clause for word in ("全部", "所有", "都是", "均为", "统一")):
        return list(range(total))

    return []


def _extract_clause_category(clause: str) -> Category | None:
    if not any(
        cue in clause for cue in ("归", "属于", "算", "分类", "类别", "改成", "改为", "设为")
    ):
        return None
    lowered = clause.lower()
    for category, aliases in _CATEGORY_ALIASES:
        if any(alias in lowered for alias in aliases):
            return category
    return None


def _extract_clause_flow(clause: str) -> FlowType | None:
    if not any(cue in clause for cue in ("方向", "流向", "收支", "改成", "改为", "设为", "归为")):
        return None
    lowered = clause.lower()
    for flow, aliases in _FLOW_ALIASES:
        if any(alias in lowered for alias in aliases):
            return flow
    return None


def resolve_missing_deterministic(
    drafts: list[TransactionDraft],
    *,
    default_year: int | None = None,
    instruction: str | None = None,
) -> list[TransactionDraft]:
    """无需联网模型的确定性补全：支持 default_year 与常见中文按行指令。"""
    total = len(drafts)
    updates: dict[str, dict[str, Any]] = {}
    touched_indices: set[int] = set()

    text = (instruction or "").strip()
    if text:
        simple_year = is_simple_year_only(default_year, text)
        if simple_year is not None:
            default_year = simple_year
        else:
            clauses = [c.strip() for c in _CLAUSE_SPLIT_RE.split(text) if c.strip()]
            for clause in clauses:
                unassigned = [i for i in range(total) if i not in touched_indices]
                target_indices = _extract_clause_indices(clause, total, unassigned)
                if not target_indices and len(clauses) == 1:
                    yr_only = _YEAR_RE.search(clause)
                    if yr_only:
                        target_indices = list(range(total))

                if not target_indices:
                    continue

                full_match = _FULL_DT_RE.search(clause)
                year_match = _YEAR_RE.search(clause)
                clause_year = int(full_match.group(1)) if full_match else (
                    int(year_match.group(1)) if year_match else default_year
                )
                partial_match = None if full_match else _PARTIAL_MD_RE.search(clause)
                clause_cat = _extract_clause_category(clause)
                clause_flow = _extract_clause_flow(clause)

                for idx in target_indices:
                    draft = drafts[idx]
                    patch = updates.setdefault(draft.row_id, {})
                    touched_indices.add(idx)

                    if full_match:
                        dt = _build_cst_datetime(
                            int(full_match.group(1)),
                            int(full_match.group(2)),
                            int(full_match.group(3)),
                            int(full_match.group(4) or 0),
                            int(full_match.group(5) or 0),
                            int(full_match.group(6) or 0),
                        )
                        if dt is not None:
                            patch["occurred_at"] = dt
                    elif partial_match and clause_year is not None:
                        dt = _build_cst_datetime(
                            clause_year,
                            int(partial_match.group(1)),
                            int(partial_match.group(2)),
                            int(partial_match.group(3) or 0),
                            int(partial_match.group(4) or 0),
                            int(partial_match.group(5) or 0),
                        )
                        if dt is not None:
                            patch["occurred_at"] = dt
                    elif clause_year is not None and draft.occurred_at is None:
                        hint = extract_missing_year_hint(draft.issues)
                        if hint:
                            dt = combine_year_with_partial_datetime(hint, clause_year)
                            if dt is not None:
                                patch["occurred_at"] = dt

                    if clause_cat is not None:
                        patch["category"] = clause_cat
                        patch["classification_source"] = ClassificationSource.manual
                        patch["classification_reason"] = "用户补充说明指定分类"
                    if clause_flow is not None:
                        patch["flow_type"] = clause_flow

    if default_year is not None:
        for draft in drafts:
            existing_patch = updates.get(draft.row_id, {})
            if draft.occurred_at is None and "occurred_at" not in existing_patch:
                hint = extract_missing_year_hint(draft.issues)
                if hint:
                    dt = combine_year_with_partial_datetime(hint, default_year)
                    if dt is not None:
                        updates.setdefault(draft.row_id, {})["occurred_at"] = dt

    return apply_draft_updates(drafts, updates)


__all__ = [
    "apply_draft_updates",
    "combine_year_with_partial_datetime",
    "extract_missing_year_hint",
    "is_simple_year_only",
    "parse_resolved_datetime",
    "resolve_missing_deterministic",
]
