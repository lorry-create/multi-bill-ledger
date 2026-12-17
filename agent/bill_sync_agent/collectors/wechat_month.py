"""仅在本机直采的临时目录内处理微信跨月文件，上传前剔除其他月份。"""

from __future__ import annotations

import calendar
import csv
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

_CST = timezone(timedelta(hours=8))
_RANGE = re.compile(r"(起始时间|终止时间)\s*[:：]\s*[\[［]?\s*(\d{4}[-/]\d{1,2}[-/]\d{1,2})(?!\d)")


class MonthError(ValueError):
    def __init__(self, code: str = "WECHAT_BILL_PERIOD_MISMATCH"):
        super().__init__(code)
        self.code = code


def month_bounds(start: date, end: date, month: str, today: date) -> tuple[date, date] | None:
    """历史月份须完整覆盖，当月允许截止至申请日。"""
    first = date.fromisoformat(month + "-01")
    last = first.replace(day=calendar.monthrange(first.year, first.month)[1])
    if start > first or end < first or end > today:
        return None
    if end < last and first != today.replace(day=1):
        return None
    return first, min(last, end)


def _day(raw: str) -> date:
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw.replace("/", "-"), fmt).date()
        except ValueError:
            continue
    raise MonthError()


def prepare_month_file(path: Path, month: str, *, today: date | None = None) -> Path:
    """校验文件声明及每行日期。单月保留原件，跨月生成带来源说明的独立 CSV。"""
    from openpyxl import load_workbook

    if path.suffix.lower() != ".xlsx":
        raise MonthError()
    book = load_workbook(path, read_only=True, data_only=True)
    try:
        rows = (["" if v is None else str(v).strip() for v in row]
                for row in book.active.iter_rows(values_only=True))
        preamble = []
        for i, header in enumerate(rows):
            if i >= 40:
                raise MonthError()
            if header.count("交易时间") == 1 and "交易单号" in header:
                break
            preamble.append(" ".join(header))
        else:
            raise MonthError()
        bounds = _RANGE.findall("\n".join(preamble))
        if [label for label, _ in bounds] != ["起始时间", "终止时间"]:
            raise MonthError()
        start, end = (_day(raw) for _, raw in bounds)
        selected = month_bounds(start, end, month, today or datetime.now(_CST).date())
        if selected is None:
            raise MonthError()
        first, last = selected
        column = header.index("交易时间")
        include = []
        for row in rows:
            if not any(row) or (sum(bool(cell) for cell in row) == 1 and "以上是全部记录" in "".join(row)):
                continue
            occurred = _day(row[column])
            if not start <= occurred <= end:
                raise MonthError()
            if first <= occurred <= last:
                include.append(row)
        if not include:
            raise MonthError("WECHAT_MONTH_EMPTY")
        if selected == (start, end):
            return path
        output = path.with_name(f"微信支付账单明细_按月提取_{month}.csv")
        with output.open("x", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(["微信支付账单明细（归账从跨月文件按交易时间提取）"])
            writer.writerow([f"起始时间：[{first}] 终止时间：[{last}]"])
            writer.writerow(header)
            writer.writerows(include)
        return output
    finally:
        book.close()
