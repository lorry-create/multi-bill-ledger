"""官方账单 JSON API 直连路由（/api/sync/official-api/*）。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from ..api_sync_schemas import (
    OfficialApiConfigInput,
    OfficialApiConnectionList,
    OfficialApiConnectionOut,
    OfficialApiProvider,
    OfficialApiSyncRequest,
    OfficialApiSyncResponse,
    OfficialApiTestResponse,
)
from ..contracts import Error
from ..deps import AuthContext, get_db, require_csrf, require_session
from ..services import official_api_sync

router = APIRouter(prefix="/api/sync/official-api", tags=["官方账单 API 直连"])

_ERR = {"model": Error, "description": "统一错误结构"}


@router.get("/connections", response_model=OfficialApiConnectionList, responses={401: _ERR})
def list_connections(
    request: Request,
    auth: AuthContext = Depends(require_session),
    db: Session = Depends(get_db),
) -> OfficialApiConnectionList:
    return official_api_sync.list_connections(
        db, auth.user.id, request.app.state.settings
    )


@router.put(
    "/connections/{provider}",
    response_model=OfficialApiConnectionOut,
    responses={401: _ERR, 403: _ERR, 422: _ERR},
)
def put_connection(
    provider: OfficialApiProvider,
    payload: OfficialApiConfigInput,
    request: Request,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> OfficialApiConnectionOut:
    return official_api_sync.save_connection(
        db, auth.user.id, provider, payload, request.app.state.settings
    )


@router.post(
    "/connections/{provider}/test",
    response_model=OfficialApiTestResponse,
    responses={401: _ERR, 403: _ERR, 422: _ERR, 502: _ERR, 504: _ERR},
)
def test_connection(
    provider: OfficialApiProvider,
    request: Request,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> OfficialApiTestResponse:
    return official_api_sync.test_connection(
        db, auth.user.id, provider, request.app.state.settings
    )


@router.post(
    "/connections/{provider}/sync",
    response_model=OfficialApiSyncResponse,
    responses={401: _ERR, 403: _ERR, 422: _ERR, 502: _ERR, 504: _ERR},
)
def sync_connection(
    provider: OfficialApiProvider,
    request: Request,
    payload: OfficialApiSyncRequest | None = None,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> OfficialApiSyncResponse:
    return official_api_sync.sync_official_api(
        db,
        auth.user.id,
        provider,
        payload or OfficialApiSyncRequest(),
        request.app.state.settings,
        intelligence_provider=getattr(request.app.state, "intelligence_provider", None),
    )
