"""邮箱账单自动取件（IMAP）API 路由。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from ..contracts import Error
from ..deps import AuthContext, get_db, require_csrf, require_session
from ..errors import ApiError
from ..mail_sync_schemas import (
    MailFetchRequest,
    MailFetchResponse,
    MailSyncConfigInput,
    MailSyncConfigOut,
)
from ..services import mail_sync as mail_sync_service
from .sync import _is_local_session


def require_local_mail(request: Request) -> None:
    if not _is_local_session(request):
        raise ApiError("RESOURCE_NOT_FOUND", 404, "资源不存在")


router = APIRouter(
    prefix="/api/sync/mail",
    tags=["邮箱账单自动取件"],
    dependencies=[Depends(require_local_mail)],
)

_ERR = {"model": Error, "description": "统一错误结构"}


@router.get("/config", response_model=MailSyncConfigOut, responses={401: _ERR})
def get_mail_config(
    request: Request,
    auth: AuthContext = Depends(require_session),
    db: Session = Depends(get_db),
) -> MailSyncConfigOut:
    return mail_sync_service.get_mail_config(
        db, auth.user.id, request.app.state.settings.data_encryption_key
    )


@router.put(
    "/config",
    response_model=MailSyncConfigOut,
    responses={401: _ERR, 403: _ERR, 422: _ERR},
)
def put_mail_config(
    payload: MailSyncConfigInput,
    request: Request,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> MailSyncConfigOut:
    return mail_sync_service.save_mail_config(
        db,
        auth.user.id,
        request.app.state.settings.data_encryption_key,
        payload,
    )


@router.post(
    "/fetch",
    response_model=MailFetchResponse,
    responses={401: _ERR, 403: _ERR, 422: _ERR, 502: _ERR},
)
def fetch_mail_bills(
    request: Request,
    payload: MailFetchRequest | None = None,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> MailFetchResponse:
    return mail_sync_service.fetch_bills_from_mail(
        db,
        auth.user.id,
        request.app.state.settings,
        payload or MailFetchRequest(),
    )
