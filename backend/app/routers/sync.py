"""自动同步路由：Web 管理侧（令牌/连接器/任务）+ 本地 Agent 通信侧（心跳/上报/文件与流水投递）。"""

from __future__ import annotations

import os
from typing import Optional
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, File, Form, Header, Query, Request, Response, UploadFile
from sqlalchemy.orm import Session

from ..contracts import Error, Source
from ..deps import (
    AuthContext,
    SyncAuthContext,
    get_db,
    require_csrf,
    require_session,
    require_sync_token,
)
from ..intelligence import build_intelligence
from ..services import local_agent as local_agent_service
from ..services import sync as sync_service
from ..sync_schemas import (
    AgentFileIngestResult,
    AgentHeartbeatInput,
    AgentHeartbeatOutput,
    AgentRecordsIngestInput,
    AgentRecordsIngestResult,
    AgentRunUpdateInput,
    LocalAgentBindInput,
    LocalAgentStatusOut,
    SyncConnectorItem,
    SyncConnectorList,
    SyncConnectorPatch,
    SyncRunCreateInput,
    SyncRunItem,
    SyncRunList,
    SyncRunStatus,
    SyncTokenCreateInput,
    SyncTokenCreated,
    SyncTokenList,
)

router = APIRouter(prefix="/api/sync", tags=["sync"])

_ERR = {"model": Error, "description": "统一错误结构"}


# ---------------------------------------------------------------- Web 管理侧


@router.post(
    "/tokens",
    status_code=201,
    response_model=SyncTokenCreated,
    responses={401: _ERR, 403: _ERR, 422: _ERR},
)
def create_sync_token(
    payload: SyncTokenCreateInput,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> SyncTokenCreated:
    return sync_service.create_token(
        db,
        auth.user.id,
        payload.name,
        expires_in_days=payload.expires_in_days,
    )


@router.get(
    "/tokens",
    response_model=SyncTokenList,
    responses={401: _ERR},
)
def list_sync_tokens(
    auth: AuthContext = Depends(require_session),
    db: Session = Depends(get_db),
) -> SyncTokenList:
    return sync_service.list_tokens(db, auth.user.id)


@router.delete(
    "/tokens/{token_id}",
    status_code=204,
    responses={401: _ERR, 403: _ERR, 404: _ERR},
)
def revoke_sync_token(
    token_id: str,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> Response:
    sync_service.revoke_token(db, auth.user.id, token_id)
    return Response(status_code=204)


@router.get(
    "/local-agent/status",
    response_model=LocalAgentStatusOut,
    responses={401: _ERR},
)
def get_local_agent_status(
    request: Request,
    auth: AuthContext = Depends(require_session),
) -> LocalAgentStatusOut:
    data = local_agent_service.local_agent_manager.status(
        request.app.state.settings, auth.user.id
    )
    return LocalAgentStatusOut.model_validate(data)


def _resolve_local_backend_url(request: Request) -> str:
    raw = str(request.base_url).rstrip("/")
    parsed = urlparse(raw)
    if parsed.hostname in {"127.0.0.1", "localhost"} and parsed.port in {5173, 5174}:
        port = os.environ.get("APP_PORT", "8000").strip() or "8000"
        return f"http://127.0.0.1:{port}"
    return raw


@router.post(
    "/local-agent/bind",
    response_model=LocalAgentStatusOut,
    responses={401: _ERR, 403: _ERR, 422: _ERR, 500: _ERR},
)
def bind_and_start_local_agent(
    payload: LocalAgentBindInput,
    request: Request,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> LocalAgentStatusOut:
    base_url = _resolve_local_backend_url(request)
    data = local_agent_service.local_agent_manager.bind_and_start(
        db,
        request.app.state.settings,
        user_id=auth.user.id,
        plain_token=payload.plain_token,
        auto_create_token=payload.auto_create_token,
        token_name=payload.token_name,
        backend_url=base_url,
    )
    return LocalAgentStatusOut.model_validate(data)


@router.post(
    "/local-agent/install-deps",
    response_model=LocalAgentStatusOut,
    responses={401: _ERR, 403: _ERR, 422: _ERR, 500: _ERR},
)
def install_local_agent_deps(
    request: Request,
    auth: AuthContext = Depends(require_csrf),
) -> LocalAgentStatusOut:
    data = local_agent_service.local_agent_manager.install_deps(
        request.app.state.settings, auth.user.id
    )
    return LocalAgentStatusOut.model_validate(data)


@router.post(
    "/local-agent/stop",
    response_model=LocalAgentStatusOut,
    responses={401: _ERR, 403: _ERR},
)
def stop_local_agent(
    request: Request,
    auth: AuthContext = Depends(require_csrf),
) -> LocalAgentStatusOut:
    data = local_agent_service.local_agent_manager.stop(
        request.app.state.settings, auth.user.id
    )
    return LocalAgentStatusOut.model_validate(data)


@router.get(
    "/connectors",
    response_model=SyncConnectorList,
    responses={401: _ERR},
)
def list_sync_connectors(
    auth: AuthContext = Depends(require_session),
    db: Session = Depends(get_db),
) -> SyncConnectorList:
    return sync_service.list_connectors(db, auth.user.id)


@router.patch(
    "/connectors/{source}",
    response_model=SyncConnectorItem,
    responses={401: _ERR, 403: _ERR, 422: _ERR},
)
def patch_sync_connector(
    source: Source,
    payload: SyncConnectorPatch,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> SyncConnectorItem:
    return sync_service.patch_connector(db, auth.user.id, source, payload)


@router.post(
    "/runs",
    status_code=202,
    response_model=SyncRunItem,
    responses={401: _ERR, 403: _ERR, 409: _ERR, 422: _ERR},
)
def create_sync_run(
    payload: SyncRunCreateInput,
    request: Request,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> SyncRunItem:
    return sync_service.create_run(
        db, auth.user.id, payload, request.app.state.settings.data_encryption_key
    )


@router.get(
    "/runs",
    response_model=SyncRunList,
    responses={401: _ERR},
)
def list_sync_runs(
    request: Request,
    source: Optional[Source] = Query(default=None),
    status: Optional[SyncRunStatus] = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    auth: AuthContext = Depends(require_session),
    db: Session = Depends(get_db),
) -> SyncRunList:
    return sync_service.list_runs(
        db,
        auth.user.id,
        request.app.state.settings.data_encryption_key,
        source=source,
        status=status,
        limit=limit,
    )


@router.get(
    "/runs/{run_id}",
    response_model=SyncRunItem,
    responses={401: _ERR, 404: _ERR},
)
def get_sync_run(
    run_id: str,
    request: Request,
    auth: AuthContext = Depends(require_session),
    db: Session = Depends(get_db),
) -> SyncRunItem:
    return sync_service.get_run(
        db, auth.user.id, run_id, request.app.state.settings.data_encryption_key
    )


@router.post(
    "/browser/ingest-file",
    status_code=202,
    response_model=AgentFileIngestResult,
    responses={401: _ERR, 403: _ERR, 413: _ERR, 415: _ERR, 422: _ERR},
)
def browser_ingest_file(
    request: Request,
    source: Source = Form(...),
    file: UploadFile = File(...),
    file_password: Optional[str] = Form(default=None),
    account_id: Optional[str] = Form(default=None),
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> AgentFileIngestResult:
    return sync_service.browser_ingest_file(
        db,
        user_id=auth.user.id,
        source=source,
        filename=file.filename,
        file_stream=file.file,
        file_password=file_password,
        account_id=account_id,
        settings=request.app.state.settings,
    )


# ---------------------------------------------------------------- 本地 Agent 通信侧


@router.post(
    "/agent/heartbeat",
    response_model=AgentHeartbeatOutput,
    responses={401: _ERR, 422: _ERR},
)
def agent_heartbeat(
    payload: AgentHeartbeatInput,
    request: Request,
    auth: SyncAuthContext = Depends(require_sync_token),
    db: Session = Depends(get_db),
) -> AgentHeartbeatOutput:
    return sync_service.agent_heartbeat(
        db, auth, payload, request.app.state.settings.data_encryption_key
    )


@router.patch(
    "/agent/runs/{run_id}",
    response_model=SyncRunItem,
    responses={401: _ERR, 404: _ERR, 422: _ERR},
)
def agent_update_run(
    run_id: str,
    payload: AgentRunUpdateInput,
    request: Request,
    auth: SyncAuthContext = Depends(require_sync_token),
    db: Session = Depends(get_db),
) -> SyncRunItem:
    return sync_service.agent_update_run(
        db, auth, run_id, payload, request.app.state.settings.data_encryption_key
    )


@router.get(
    "/agent/runs/{run_id}",
    response_model=SyncRunItem,
    responses={401: _ERR, 404: _ERR},
)
def agent_get_run(
    run_id: str,
    request: Request,
    auth: SyncAuthContext = Depends(require_sync_token),
    db: Session = Depends(get_db),
) -> SyncRunItem:
    return sync_service.get_run(
        db, auth.user.id, run_id, request.app.state.settings.data_encryption_key
    )


@router.post(
    "/agent/ingest/file",
    status_code=202,
    response_model=AgentFileIngestResult,
    responses={401: _ERR, 404: _ERR, 413: _ERR, 415: _ERR, 422: _ERR},
)
def agent_ingest_file(
    request: Request,
    source: Source = Form(...),
    target_month: Optional[str] = Form(default=None),
    run_id: Optional[str] = Form(default=None),
    auto_confirm: Optional[bool] = Form(default=None),
    file: UploadFile = File(...),
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    auth: SyncAuthContext = Depends(require_sync_token),
    db: Session = Depends(get_db),
) -> AgentFileIngestResult:
    return sync_service.agent_ingest_file(
        db,
        auth,
        source=source,
        target_month=target_month,
        run_id=run_id,
        auto_confirm=auto_confirm,
        idempotency_key=idempotency_key,
        filename=file.filename,
        file_stream=file.file,
        settings=request.app.state.settings,
    )


@router.post(
    "/agent/ingest/records",
    response_model=AgentRecordsIngestResult,
    responses={401: _ERR, 404: _ERR, 422: _ERR},
)
def agent_ingest_records(
    payload: AgentRecordsIngestInput,
    request: Request,
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    auth: SyncAuthContext = Depends(require_sync_token),
    db: Session = Depends(get_db),
) -> AgentRecordsIngestResult:
    settings = request.app.state.settings
    provider = request.app.state.intelligence_provider
    if provider is None:
        provider = build_intelligence(settings.intelligence_provider)
    return sync_service.agent_ingest_records(
        db,
        auth,
        payload,
        idempotency_key=idempotency_key,
        provider=provider,
        settings=settings,
    )
