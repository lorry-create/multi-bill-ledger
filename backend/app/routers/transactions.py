"""账单列表与纠错。

字段全部来自契约 `listTransactions` / `patchTransaction`，不自己加字段：
前端按 `contracts/openapi.json` 生成的类型写页面，这里多一个少一个都会对不上。

两个易错点写在这里，省得以后翻代码：
- 日期参数是**上海自然日**且两端包含，转换与比较统一交给 `services.dedupe.day_key`；
- 写接口用 `require_csrf`，读接口用 `require_session`，与其余模块保持一致。
"""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from ..contracts import (
    Category,
    Error,
    FlowType,
    Source,
    Transaction,
    TransactionKeywordSearch,
    TransactionPage,
    TransactionPatch,
)
from ..deps import AuthContext, get_db, require_csrf, require_session
from ..services import transactions as txn_service

router = APIRouter(prefix="/api/transactions", tags=["账单页"])

# 非 2xx 一律是统一 Error 结构。不显式声明，生成的 SDK 里就没有这些错误分支，
# 前端只能按 status code 猜——那等于契约白写。
_ERR = {"model": Error, "description": "统一错误结构"}

_OPTIONAL_TXN_KEYS = (
    "account_id",
    "time_precision",
    "reconciliation_status",
    "reconciliation_relation_type",
    "reconciliation_link_id",
    "excluded_from_stats",
    "remember_rule_result",
)


def _strip_optional_none(item: dict) -> dict:
    """保留必填可空字段（如 source_transaction_id=null），仅省略未设置的扩展字段。"""
    for key in _OPTIONAL_TXN_KEYS:
        if item.get(key) is None:
            item.pop(key, None)
    if isinstance(item.get("remember_rule_result"), dict):
        item["remember_rule_result"] = {
            k: v for k, v in item["remember_rule_result"].items() if v is not None
        }
    return item


def transaction_search_filters(
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    category: Category | None = Query(default=None),
    source: Source | None = Query(default=None),
    account_id: str | None = Query(default=None),
    flow_type: FlowType | None = Query(default=None),
    exclude_reconciled: bool = Query(default=False),
) -> dict:
    return dict(date_from=date_from, date_to=date_to, category=category, source=source, account_id=account_id,
                flow_type=flow_type, exclude_reconciled=exclude_reconciled)


def _page_response(page: TransactionPage, *, private: bool = False) -> JSONResponse:
    data = page.model_dump(mode="json")
    data["items"] = [_strip_optional_none(item) for item in data["items"]]
    return JSONResponse(data, headers={"Cache-Control": "private, no-store"} if private else None)


@router.get("", response_model=TransactionPage, responses={401: _ERR, 422: _ERR})
def list_transactions(
    request: Request,
    date_from: date | None = Query(default=None, description="包含该上海自然日"),
    date_to: date | None = Query(default=None, description="包含该上海自然日"),
    category: Category | None = Query(default=None),
    source: Source | None = Query(default=None),
    account_id: str | None = Query(default=None, description="可选：按个人银行账户 ID 筛选"),
    flow_type: FlowType | None = Query(default=None),
    exclude_reconciled: bool = Query(
        default=False,
        description="可选：是否按统计口径剔除已确认对账中的重复扣款或内部转账记录",
    ),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=100),
    auth: AuthContext = Depends(require_session),
    db: Session = Depends(get_db),
) -> JSONResponse:
    page_model = txn_service.list_transactions(
        db,
        auth.user.id,
        request.app.state.settings.data_encryption_key,
        date_from=date_from,
        date_to=date_to,
        category=category,
        source=source,
        account_id=account_id,
        flow_type=flow_type,
        exclude_reconciled=exclude_reconciled,
        page=page,
        page_size=page_size,
    )
    return _page_response(page_model)


@router.post("/search", response_model=TransactionPage, responses={401: _ERR, 403: _ERR, 422: _ERR})
def search_transactions(
    body: TransactionKeywordSearch,
    request: Request,
    filters: dict = Depends(transaction_search_filters),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=100),
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> JSONResponse:
    result = txn_service.list_transactions(
        db, auth.user.id, request.app.state.settings.data_encryption_key,
        keyword=body.keyword, page=page, page_size=page_size, **filters,
    )
    return _page_response(result, private=True)


@router.patch(
    "/{id}",
    response_model=Transaction,
    responses={401: _ERR, 403: _ERR, 404: _ERR, 409: _ERR, 422: _ERR},
)
def patch_transaction(
    id: str,
    payload: TransactionPatch,
    request: Request,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> JSONResponse:
    model = txn_service.patch_transaction(
        db,
        request.app.state.settings.data_encryption_key,
        user_id=auth.user.id,
        transaction_id=id,
        patch=payload,
    )
    return JSONResponse(content=_strip_optional_none(model.model_dump(mode="json")))
