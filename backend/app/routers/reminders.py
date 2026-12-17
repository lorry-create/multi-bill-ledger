"""按月账单导入与对账提醒 API（T05）。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from ..contracts import Error
from ..deps import AuthContext, get_db, require_csrf, require_session
from ..reminder_schemas import (
    MonthlyReminderResponse,
    ReminderConfigOut,
    ReminderConfigPatch,
)
from ..services import reminders as reminder_service

router = APIRouter(prefix="/api/reminders", tags=["定期提醒"])

_ERR = {"model": Error, "description": "统一错误结构"}
_MONTH_PATTERN = r"^\d{4}-(0[1-9]|1[0-2])$"


@router.get(
    "/monthly",
    response_model=MonthlyReminderResponse,
    responses={401: _ERR, 422: _ERR},
)
def get_monthly_reminders(
    request: Request,
    month: str | None = Query(
        default=None,
        pattern=_MONTH_PATTERN,
        description="可选：指定核查月份 YYYY-MM，默认检查上个自然月",
    ),
    auth: AuthContext = Depends(require_session),
    db: Session = Depends(get_db),
) -> MonthlyReminderResponse:
    settings = request.app.state.settings
    return reminder_service.build_monthly_reminders(
        db,
        auth.user.id,
        settings.data_encryption_key,
        month=month,
    )


@router.put(
    "/config",
    response_model=ReminderConfigOut,
    responses={401: _ERR, 403: _ERR, 422: _ERR},
)
def put_reminder_config(
    payload: ReminderConfigPatch,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> ReminderConfigOut:
    return reminder_service.update_reminder_config(db, auth.user.id, payload)
