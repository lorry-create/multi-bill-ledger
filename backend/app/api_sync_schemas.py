"""官方账单 JSON API 直连的 Pydantic 模型（/api/sync/official-api/*）。"""

from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, StrictInt

from .contracts import Category, FlowType, Source

OfficialApiProvider = Literal["alipay_openapi", "plaid_sandbox", "stripe_api"]


class OfficialApiConnectionOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: OfficialApiProvider
    title: str
    subtitle: str
    source: Source
    protocol: str
    configured: bool
    uses_env_default: bool
    enabled: bool
    gateway_url: str
    credential_summary: str
    has_cursor: bool = False
    last_trace_id: Optional[str] = None
    last_synced_at: Optional[datetime] = None
    setup_url: str
    setup_steps: list[str]


class OfficialApiConnectionList(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[OfficialApiConnectionOut]
    feasibility_note: str


class OfficialApiConfigInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    gateway_url: Optional[str] = Field(default=None, max_length=255)
    app_id: Optional[str] = Field(default=None, max_length=128)
    private_key: Optional[str] = Field(default=None, max_length=8192)
    client_id: Optional[str] = Field(default=None, max_length=128)
    secret: Optional[str] = Field(default=None, max_length=256)
    access_token: Optional[str] = Field(default=None, max_length=256)
    clear_user_override: bool = False


class OfficialApiTestResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: OfficialApiProvider
    ok: bool
    gateway_url: str
    trace_id: Optional[str] = None
    latency_ms: int
    message: str


class OfficialApiSyncRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_month: Optional[str] = Field(
        default=None, pattern=r"^\d{4}-(0[1-9]|1[0-2])$"
    )
    account_id: Optional[str] = Field(default=None, max_length=36)
    limit: int = Field(default=50, ge=1, le=200)
    reset_cursor: bool = False


class OfficialApiSampleRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_transaction_id: Optional[str] = None
    occurred_at: str
    amount_fen: StrictInt
    flow_type: FlowType
    merchant: str
    category: Category
    duplicate_status: str


class OfficialApiSyncResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: OfficialApiProvider
    source: Source
    gateway_url: str
    trace_id: Optional[str] = None
    run_id: str
    batch_id: Optional[str] = None
    status: str
    fetched_count: int
    imported_count: int
    skipped_duplicate_count: int
    needs_review_count: int
    sample_records: list[OfficialApiSampleRecord]
    message: str
