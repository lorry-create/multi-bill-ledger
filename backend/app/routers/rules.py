"""个人分类规则。

闭环第五环的两个接口：列出本人规则、改类别或停用/启用。
`patchRule` 是 docs/08 A07 的最后一步——没有它，用户能"记住商户"却永远停不掉，
反馈闭环就是假闭合。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.orm import Session

from ..contracts import (
    ClassificationRule, Error, ErrorDetails, FieldError, RuleInput, RuleList, RulePatch,
    RuleSuggestionApplyInput, RuleSuggestionApplyResult, RuleSuggestionScanInput, RuleSuggestionScanResult,
)
from ..deps import AuthContext, get_db, require_csrf, require_session
from ..errors import ApiError
from ..services import rule_suggestions as suggestion_service
from ..services import rules as rule_service

router = APIRouter(prefix="/api/classification-rules", tags=["个人规则页"])

_ERR = {"model": Error, "description": "统一错误结构"}
_NO_STORE = {"headers": {"Cache-Control": {"schema": {"type": "string", "const": "no-store"}}}}


@router.get("", response_model=RuleList, responses={401: _ERR})
def list_rules(
    request: Request,
    auth: AuthContext = Depends(require_session),
    db: Session = Depends(get_db),
) -> RuleList:
    return rule_service.list_rules(
        db, auth.user.id, request.app.state.settings.data_encryption_key
    )


@router.post(
    "",
    response_model=ClassificationRule,
    responses={401: _ERR, 403: _ERR, 422: _ERR},
)
def create_rule(
    payload: RuleInput,
    request: Request,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> ClassificationRule:
    return rule_service.create_rule(
        db,
        request.app.state.settings.data_encryption_key,
        user_id=auth.user.id,
        payload=payload,
    )


@router.post(
    "/suggestions/scan",
    operation_id="scanRuleSuggestions",
    response_model=RuleSuggestionScanResult,
    responses={200: _NO_STORE, 401: _ERR, 403: _ERR, 422: _ERR, 503: _ERR},
)
def scan_rule_suggestions(
    payload: RuleSuggestionScanInput,
    request: Request,
    response: Response,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> RuleSuggestionScanResult:
    if payload.mode is None:
        message = "模式必须为 local 或 allow_ai"
        raise ApiError("VALIDATION_ERROR", 422, message, ErrorDetails(fields=[FieldError(
            field="mode", row_id=None, code="RULE_SUGGESTION_MODE_INVALID", message=message,
        )]))
    response.headers["Cache-Control"] = "no-store"
    return suggestion_service.scan_rule_suggestions(
        db, auth.user.id, request.app.state.settings.data_encryption_key, allow_ai=payload.mode == "allow_ai",
    )


@router.post(
    "/suggestions/apply",
    operation_id="applyRuleSuggestions",
    response_model=RuleSuggestionApplyResult,
    responses={200: _NO_STORE, 401: _ERR, 403: _ERR, 404: _ERR, 409: _ERR, 422: _ERR, 503: _ERR},
)
def apply_rule_suggestions(
    payload: RuleSuggestionApplyInput,
    request: Request,
    response: Response,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> RuleSuggestionApplyResult:
    response.headers["Cache-Control"] = "no-store"
    return suggestion_service.apply_rule_suggestions(
        db, auth.user.id, request.app.state.settings.data_encryption_key, payload,
    )


@router.patch(
    "/{id}",
    response_model=ClassificationRule,
    responses={401: _ERR, 403: _ERR, 404: _ERR, 409: _ERR, 422: _ERR},
)
def patch_rule(
    id: str,
    payload: RulePatch,
    request: Request,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> ClassificationRule:
    return rule_service.patch_rule(
        db,
        request.app.state.settings.data_encryption_key,
        user_id=auth.user.id,
        rule_id=id,
        payload=payload,
    )


@router.delete("/{id}", status_code=204, response_class=Response,
               responses={401: _ERR, 403: _ERR, 404: _ERR, 409: _ERR, 422: _ERR})
def delete_rule(
    id: str,
    expected_version: int = Query(ge=1),
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> Response:
    rule_service.delete_rule(db, user_id=auth.user.id, rule_id=id, expected_version=expected_version)
    return Response(status_code=204)
