"""自动同步路由：Web 管理侧（令牌/连接器/任务）+ 本地 Agent 通信侧（心跳/上报/文件与流水投递）。"""

from __future__ import annotations

import os
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, Header, Query, Request, Response, UploadFile
from pydantic import UUID4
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
from ..errors import ApiError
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
    SyncHistoryCleanupResult,
    SyncMonthlyRunCreateInput,
    SyncMonthlyRunGroup,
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
    if not _is_local_session(request):
        return LocalAgentStatusOut(available=False, running=False, message="请在本机运行 start_all.bat 并通过本机地址打开。")
    data = local_agent_service.local_agent_manager.status(
        request.app.state.settings, auth.user.id
    )
    return LocalAgentStatusOut.model_validate(data)


def _is_local_session(request: Request) -> bool:
    settings = request.app.state.settings
    if settings.app_env == "test" and request.url.hostname == "testserver":
        return True
    loopback = {"127.0.0.1", "localhost", "::1"}
    return bool(not settings.is_production and request.client
                and request.client.host in loopback and request.url.hostname in loopback)


def _resolve_local_backend_url(request: Request) -> str:
    if not _is_local_session(request):
        raise ApiError("LOCAL_AGENT_DISABLED", 403, "只有本机回环地址可以启动和管理桌面助手。")
    # 设备令牌仅交给当前服务，不从前端传来的 Host 推导任意目标。
    server = request.scope.get("server")
    port = server[1] if server and server[1] else None
    if request.app.state.settings.app_env == "portable" or port in {None, 5173, 5174}:
        port = int(os.environ.get("APP_PORT") or 8000)
    return f"http://127.0.0.1:{port}"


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
    _resolve_local_backend_url(request)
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
    _resolve_local_backend_url(request)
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
    if payload.source == Source.bank and not _is_local_session(request):
        raise ApiError("LOCAL_AGENT_DISABLED", 403, "平安银行流水采集须从本机打开归账。")
    return sync_service.create_run(
        db, auth.user.id, payload, request.app.state.settings.data_encryption_key
    )


@router.post("/monthly-runs", status_code=202, response_model=SyncMonthlyRunGroup,
             responses={401: _ERR, 403: _ERR, 409: _ERR, 422: _ERR})
def create_monthly_sync_runs(
    payload: SyncMonthlyRunCreateInput, request: Request,
    auth: AuthContext = Depends(require_csrf), db: Session = Depends(get_db),
) -> SyncMonthlyRunGroup:
    if payload.source == Source.bank and not _is_local_session(request):
        raise ApiError("LOCAL_AGENT_DISABLED", 403, "平安银行流水采集须从本机打开归账。")
    return sync_service.create_monthly_runs(db, auth.user.id, payload, request.app.state.settings.data_encryption_key)


@router.get("/monthly-runs/{request_id}", response_model=SyncMonthlyRunGroup, responses={401: _ERR, 404: _ERR})
def get_monthly_sync_runs(
    request_id: UUID4, request: Request,
    auth: AuthContext = Depends(require_session), db: Session = Depends(get_db),
) -> SyncMonthlyRunGroup:
    return sync_service.get_monthly_runs(db, auth.user.id, str(request_id), request.app.state.settings.data_encryption_key)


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


@router.delete("/runs/failed", response_model=SyncHistoryCleanupResult, responses={401: _ERR, 403: _ERR})
def clear_failed_sync_history(
    source: Optional[Source] = Query(default=None),
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> SyncHistoryCleanupResult:
    deleted = sync_service.delete_failed_history(db, auth.user.id, source=source)
    return SyncHistoryCleanupResult(deleted_count=deleted)


@router.delete("/runs/{run_id}", status_code=204, responses={401: _ERR, 403: _ERR, 404: _ERR, 409: _ERR})
def delete_sync_history_run(
    run_id: str,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> Response:
    sync_service.delete_failed_history(db, auth.user.id, run_id=run_id)
    return Response(status_code=204)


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
    if payload.can_collect_pingan and not _is_local_session(request):
        payload = payload.model_copy(update={"can_collect_pingan": False})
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
    target_end_month: Optional[str] = Form(default=None),
    run_id: Optional[str] = Form(default=None),
    auto_confirm: Optional[bool] = Form(default=None),
    account_last4: Optional[str] = Form(default=None, max_length=4),
    file: UploadFile = File(...),
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    auth: SyncAuthContext = Depends(require_sync_token),
    db: Session = Depends(get_db),
) -> AgentFileIngestResult:
    if source == Source.bank and not _is_local_session(request):
        raise ApiError("LOCAL_AGENT_DISABLED", 403, "平安银行流水采集须从本机投递。")
    return sync_service.agent_ingest_file(
        db,
        auth,
        source=source,
        target_month=target_month,
        target_end_month=target_end_month,
        account_last4=account_last4,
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
