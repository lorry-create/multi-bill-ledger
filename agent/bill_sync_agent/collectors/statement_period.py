"""Calendar-month bounds shared by the read-only statement collectors."""

import calendar
from datetime import date, datetime, timedelta, timezone

CST = timezone(timedelta(hours=8))


def month_bounds(start_month: str, end_month: str | None = None, today: date | None = None) -> tuple[date, date]:
    today = today or datetime.now(CST).date()
    first = date.fromisoformat(f"{start_month}-01")
    last_month = date.fromisoformat(f"{end_month or start_month}-01")
    span = (last_month.year - first.year) * 12 + last_month.month - first.month + 1
    if not 1 <= span <= 3 or last_month > today:
        raise ValueError("invalid statement period")
    last = last_month.replace(day=calendar.monthrange(last_month.year, last_month.month)[1])
    return first, min(last, today)
