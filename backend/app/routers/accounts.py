"""个人银行账户路由：CRUD 与通用银行卡流水模板下载。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.orm import Session

from ..account_schemas import (
    AccountCreateInput,
    AccountItem,
    AccountList,
    AccountPatchInput,
)
from ..contracts import Error
from ..deps import AuthContext, get_db, require_csrf, require_session
from ..http_utils import content_disposition
from ..services import accounts as account_service

router = APIRouter(prefix="/api/accounts", tags=["accounts"])

_ERR = {"model": Error, "description": "统一错误结构"}


@router.get(
    "",
    response_model=AccountList,
    responses={401: _ERR},
)
def list_accounts(
    request: Request,
    include_disabled: bool = Query(default=True),
    auth: AuthContext = Depends(require_session),
    db: Session = Depends(get_db),
) -> AccountList:
    return account_service.list_accounts(
        db,
        auth.user.id,
        request.app.state.settings.data_encryption_key,
        include_disabled=include_disabled,
    )


@router.post(
    "",
    status_code=201,
    response_model=AccountItem,
    responses={401: _ERR, 403: _ERR, 422: _ERR},
)
def create_account(
    payload: AccountCreateInput,
    request: Request,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> AccountItem:
    return account_service.create_account(
        db,
        auth.user.id,
        request.app.state.settings.data_encryption_key,
        payload,
    )


@router.patch(
    "/{account_id}",
    response_model=AccountItem,
    responses={401: _ERR, 403: _ERR, 404: _ERR, 409: _ERR, 422: _ERR},
)
def patch_account(
    account_id: str,
    payload: AccountPatchInput,
    request: Request,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> AccountItem:
    return account_service.patch_account(
        db,
        auth.user.id,
        request.app.state.settings.data_encryption_key,
        account_id,
        payload,
    )


@router.delete(
    "/{account_id}",
    status_code=204,
    responses={401: _ERR, 403: _ERR, 404: _ERR},
)
def delete_account(
    account_id: str,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> Response:
    account_service.delete_account(db, auth.user.id, account_id)
    return Response(status_code=204)


@router.get(
    "/template.csv",
    response_class=Response,
    responses={
        200: {
            "description": "归账通用银行卡流水 CSV 模板",
            "content": {"text/csv": {"schema": {"type": "string", "format": "binary"}}},
        },
        401: _ERR,
    },
)
def download_bank_template(
    _auth: AuthContext = Depends(require_session),
) -> Response:
    return Response(
        content=account_service.GENERIC_BANK_CSV_TEMPLATE,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": content_disposition("归账_通用银行卡流水模板.csv")},
    )
