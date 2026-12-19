"""跨来源待对账（T04）请求与响应模型。"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

ReconciliationRelationType = Literal[
    "r1_same_expense",
    "r3_internal_transfer",
    "r4_refund_dedupe",
]

ReconciliationStatus = Literal["pending", "confirmed", "dismissed", "reverted"]
ReconciliationMatchSource = Literal["rule", "deepseek", "manual"]


class ReconciliationTxnSummary(BaseModel):
    id: str
    source: str
    account_id: str | None = None
    account_label: str | None = None
    occurred_at: str
    time_precision: str = "datetime"
    amount_fen: int
    currency: str = "CNY"
    flow_type: str
    merchant: str
    description: str = ""
    category: str
    month_index: str


class ReconciliationItem(BaseModel):
    id: str
    relation_type: ReconciliationRelationType
    status: ReconciliationStatus
    match_source: ReconciliationMatchSource
    confidence: int = Field(ge=0, le=100)
    reason: str
    rule_reason: str = ""
    ai_reason: str | None = None
    signals: list[str] = Field(default_factory=list)
    version: int
    month_index: str
    affected_months: list[str] = Field(default_factory=list)
    excluded_txn_ids: list[str] = Field(default_factory=list)
    primary_txn: ReconciliationTxnSummary
    secondary_txn: ReconciliationTxnSummary
    created_at: datetime
    updated_at: datetime
    decided_at: datetime | None = None
    ambiguity_group: str | None = None


class ReconciliationCounts(BaseModel):
    pending: int = 0
    confirmed: int = 0
    dismissed: int = 0
    reverted: int = 0


class ReconciliationListResponse(BaseModel):
    items: list[ReconciliationItem] = Field(default_factory=list)
    counts: ReconciliationCounts = Field(default_factory=ReconciliationCounts)
    ai_enabled: bool = False
    ai_model: str | None = None


class ReconciliationScanRequest(BaseModel):
    month: str | None = Field(
        default=None,
        pattern=r"^\d{4}-(0[1-9]|1[0-2])$",
        description="可选：限定扫描该月及相邻边界日的交易，空则扫描全部已确认交易",
    )
    use_ai: bool = Field(
        default=False,
        description="兼容旧客户端；对账始终使用本地规则，True 不会发送账单。",
    )


class ReconciliationScanResponse(BaseModel):
    scanned_transactions: int
    created_candidates: int
    updated_candidates: int
    ai_evaluated: int
    ai_fallback_reason: str | None = None
    items: list[ReconciliationItem] = Field(default_factory=list)
    counts: ReconciliationCounts = Field(default_factory=ReconciliationCounts)


class ReconciliationImpactMetric(BaseModel):
    before_fen: int
    delta_fen: int
    after_fen: int


class ReconciliationImpact(BaseModel):
    link_id: str
    month: str
    relation_type: ReconciliationRelationType
    version: int
    net_expense: ReconciliationImpactMetric
    income: ReconciliationImpactMetric
    preview_token: str


class ExpectedReconciliationPreview(BaseModel):
    model_config = ConfigDict(extra="forbid")

    month: str = Field(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    token: str = Field(pattern=r"^v1\.[0-9a-f]{64}$")


class ReconciliationDecisionRequest(BaseModel):
    action: Literal["confirm", "dismiss", "revert"]
    relation_type: ReconciliationRelationType | None = None
    expected_version: int | None = Field(default=None, ge=1)
    note: str | None = Field(default=None, max_length=200)
    expected_preview: ExpectedReconciliationPreview | None = None

    @model_validator(mode="after")
    def require_preview_context(self):
        if self.expected_preview is not None and (
            self.action != "confirm" or self.expected_version is None or self.relation_type is None
        ):
            raise ValueError("使用影响预览确认时须同时提交确认动作、原版本及对账类型")
        return self


class ExpectedManualTransactionVersions(BaseModel):
    primary: int = Field(ge=1)
    secondary: int = Field(ge=1)


class ReconciliationManualLinkRequest(BaseModel):
    primary_txn_id: str
    secondary_txn_id: str
    relation_type: ReconciliationRelationType
    note: str | None = Field(default=None, max_length=200)
    expected_versions: ExpectedManualTransactionVersions | None = None


class ReconciliationAuditItem(BaseModel):
    id: str
    link_id: str
    action: str
    from_status: str | None = None
    to_status: str
    note: str | None = None
    created_at: datetime
