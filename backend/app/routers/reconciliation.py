"""跨来源待对账（T04）API 路由。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.orm import Session

from ..contracts import Error
from ..deps import AuthContext, get_db, require_csrf, require_session
from ..reconciliation_schemas import (
    ReconciliationAuditItem,
    ReconciliationDecisionRequest,
    ReconciliationImpact,
    ReconciliationItem,
    ReconciliationListResponse,
    ReconciliationManualLinkRequest,
    ReconciliationRelationType,
    ReconciliationScanRequest,
    ReconciliationScanResponse,
    ReconciliationStatus,
)
from ..services import reconciliation as reconciliation_service
from ..services import reconciliation_impact

router = APIRouter(prefix="/api/reconciliations", tags=["跨来源待对账"])

_ERR = {"model": Error, "description": "统一错误结构"}
_MONTH_PATTERN = r"^\d{4}-(0[1-9]|1[0-2])$"


@router.get(
    "",
    response_model=ReconciliationListResponse,
    responses={401: _ERR},
)
def list_reconciliations(
    request: Request,
    status: ReconciliationStatus | None = Query(None, description="按状态筛选"),
    month: str | None = Query(None, pattern=_MONTH_PATTERN, description="按月份 YYYY-MM 筛选"),
    relation_type: ReconciliationRelationType | None = Query(None, description="按对账场景 R1/R3/R4 筛选"),
    auth: AuthContext = Depends(require_session),
    db: Session = Depends(get_db),
) -> ReconciliationListResponse:
    settings = request.app.state.settings
    return reconciliation_service.list_reconciliations(
        db,
        auth.user.id,
        settings.data_encryption_key,
        status=status,
        month=month,
        relation_type=relation_type,
        settings=settings,
    )


@router.post(
    "/scan",
    response_model=ReconciliationScanResponse,
    responses={401: _ERR, 403: _ERR, 422: _ERR},
)
def scan_reconciliations(
    request: Request,
    payload: ReconciliationScanRequest | None = None,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> ReconciliationScanResponse:
    settings = request.app.state.settings
    body = payload or ReconciliationScanRequest()
    return reconciliation_service.scan_reconciliations(
        db,
        auth.user.id,
        settings.data_encryption_key,
        month=body.month,
        use_ai=body.use_ai,
        settings=settings,
    )


@router.get(
    "/{link_id}/impact",
    response_model=ReconciliationImpact,
    responses={401: _ERR, 404: _ERR, 409: _ERR, 422: _ERR, 503: _ERR},
)
def preview_reconciliation_impact(
    link_id: str,
    request: Request,
    response: Response,
    month: str = Query(pattern=_MONTH_PATTERN),
    expected_version: int = Query(ge=1),
    relation_type: ReconciliationRelationType = Query(),
    auth: AuthContext = Depends(require_session),
    db: Session = Depends(get_db),
) -> ReconciliationImpact:
    response.headers["Cache-Control"] = "private, no-store"
    return reconciliation_impact.preview_reconciliation_impact(
        db, auth.user.id, request.app.state.settings.data_encryption_key, link_id,
        month=month, expected_version=expected_version, relation_type=relation_type,
    )


@router.post(
    "/{link_id}/decision",
    response_model=ReconciliationItem,
    responses={401: _ERR, 403: _ERR, 404: _ERR, 409: _ERR, 422: _ERR, 503: _ERR},
)
def decide_reconciliation(
    link_id: str,
    payload: ReconciliationDecisionRequest,
    request: Request,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> ReconciliationItem:
    settings = request.app.state.settings
    return reconciliation_service.decide_reconciliation(
        db,
        auth.user.id,
        settings.data_encryption_key,
        link_id,
        payload,
    )


@router.post(
    "/manual",
    response_model=ReconciliationItem,
    status_code=201,
    responses={401: _ERR, 403: _ERR, 404: _ERR, 409: _ERR, 422: _ERR},
)
def create_manual_link(
    payload: ReconciliationManualLinkRequest,
    request: Request,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> ReconciliationItem:
    settings = request.app.state.settings
    return reconciliation_service.create_manual_link(
        db,
        auth.user.id,
        settings.data_encryption_key,
        payload,
    )


@router.get(
    "/{link_id}/audits",
    response_model=list[ReconciliationAuditItem],
    responses={401: _ERR, 404: _ERR},
)
def list_audit_logs(
    link_id: str,
    request: Request,
    auth: AuthContext = Depends(require_session),
    db: Session = Depends(get_db),
) -> list[ReconciliationAuditItem]:
    settings = request.app.state.settings
    return reconciliation_service.list_audit_logs(
        db,
        auth.user.id,
        settings.data_encryption_key,
        link_id,
    )
