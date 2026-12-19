"""自动同步接口的 Pydantic 模型定义（/api/sync/*）。

遵循主契约规范：
- 金额统一使用整数分 `amount_fen: StrictInt`
- 未知请求字段一律拒绝（`extra="forbid"`）
- 平台沿用 `Source`（alipay / wechat），流向沿用 `FlowType`
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Optional

from pydantic import UUID4, BaseModel, ConfigDict, Field, StrictInt

from .contracts import FlowType, Source


class SyncConnectorStatus(str, Enum):
    online = "online"
    offline = "offline"
    waiting_login = "waiting_login"


class SyncTriggerType(str, Enum):
    manual = "manual"
    schedule = "schedule"
    realtime = "realtime"


class SyncRunStatus(str, Enum):
    queued = "queued"
    waiting_login = "waiting_login"
    running = "running"
    completed = "completed"
    needs_review = "needs_review"
    failed = "failed"


class SyncTokenCreateInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=64)
    expires_in_days: Optional[int] = Field(default=None, ge=1, le=365)


class SyncTokenItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    token_prefix: str
    created_at: datetime
    expires_at: Optional[datetime] = None
    last_seen_at: Optional[datetime] = None
    revoked_at: Optional[datetime] = None
    expired: bool = False
    online: bool = False


class SyncTokenCreated(SyncTokenItem):
    plain_token: str


class SyncTokenList(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[SyncTokenItem]


class SyncConnectorItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: Source
    enabled: bool
    auto_confirm: bool
    schedule_cron: str
    agent_status: SyncConnectorStatus
    last_synced_month: Optional[str] = None
    last_synced_at: Optional[datetime] = None


class SyncConnectorList(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent_online: bool
    agent_last_seen_at: Optional[datetime] = None
    items: list[SyncConnectorItem]


class SyncConnectorPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: Optional[bool] = None
    auto_confirm: Optional[bool] = None
    schedule_cron: Optional[str] = Field(default=None, min_length=5, max_length=64)


class SyncRunCreateInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: Source
    require_review: bool = False
    target_month: Optional[str] = Field(default=None, pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    account_id: Optional[str] = Field(default=None, min_length=1, max_length=36)


class SyncMonthlyRunCreateInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: UUID4
    source: Source
    start_month: str = Field(pattern=r"^[0-9]{4}-(0[1-9]|1[0-2])$")
    end_month: str = Field(pattern=r"^[0-9]{4}-(0[1-9]|1[0-2])$")
    account_id: Optional[str] = Field(default=None, min_length=1, max_length=36)


class SyncRunItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    source: Source
    trigger_type: SyncTriggerType
    browser_upload: bool = False
    target_month: Optional[str] = None
    target_end_month: Optional[str] = None
    monthly_request_id: Optional[str] = None
    account_id: Optional[str] = None
    status: SyncRunStatus
    import_batch_id: Optional[str] = None
    fetched_count: int = 0
    imported_count: int = 0
    skipped_duplicate_count: int = 0
    needs_review_count: int = 0
    error_code: Optional[str] = None
    message: Optional[str] = None
    created_at: datetime
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    can_delete: bool = False


class SyncRunList(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[SyncRunItem]
    deletable_failure_count: int


class SyncMonthlyRunGroup(BaseModel):
    request_id: str
    items: list[SyncRunItem]


class SyncHistoryCleanupResult(BaseModel):
    deleted_count: int


class AgentConnectorReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: SyncConnectorStatus


class AgentHeartbeatInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent_version: str = Field(default="0.1.0", max_length=32)
    hostname: str = Field(default="", max_length=128)
    connectors: dict[Source, AgentConnectorReport] = Field(default_factory=dict)
    claim_limit: int = Field(default=10, ge=0, le=10)
    can_collect_pingan: bool = False
    can_collect_month_range: bool = False


class AgentPendingRun(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    source: Source
    target_month: Optional[str] = None
    target_end_month: Optional[str] = None
    auto_confirm: bool = True
    account_last4: Optional[str] = None


class AgentConnectorConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool
    auto_confirm: bool
    schedule_cron: str


class AgentHeartbeatOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    server_time: datetime
    pending_runs: list[AgentPendingRun]
    connector_configs: dict[Source, AgentConnectorConfig]


class AgentRunUpdateInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: SyncRunStatus
    error_code: Optional[str] = Field(default=None, max_length=64)
    message: Optional[str] = Field(default=None, max_length=500)


class AgentFileIngestResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    batch_id: str
    batch_status: str
    run_status: SyncRunStatus
    poll_url: str


class AgentRecordItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    external_event_id: str = Field(..., min_length=1, max_length=128)
    source_transaction_id: Optional[str] = Field(default=None, max_length=128)
    occurred_at: datetime
    flow_type: FlowType
    amount_fen: StrictInt = Field(..., ge=1)
    merchant: str = Field(..., min_length=1, max_length=120)
    description: str = Field(default="", max_length=300)
    raw_card_text: str = Field(default="", max_length=2000)


class AgentRecordsIngestInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: Source
    trigger_type: SyncTriggerType = SyncTriggerType.realtime
    target_month: Optional[str] = Field(default=None, pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    run_id: Optional[str] = None
    auto_confirm: Optional[bool] = None
    records: list[AgentRecordItem] = Field(..., min_length=1, max_length=500)


class AgentRecordsIngestResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    batch_id: Optional[str] = None
    status: SyncRunStatus
    fetched_count: int
    imported_count: int
    skipped_duplicate_count: int
    needs_review_count: int


class LocalAgentBindInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plain_token: Optional[str] = Field(default=None, max_length=256)
    auto_create_token: bool = False
    token_name: str = Field(default="本机网页一键助手", min_length=1, max_length=64)


class LocalAgentStatusOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    available: bool
    desktop_ready: bool | None = None
    browser_ready: bool | None = None
    running: bool
    pid: Optional[int] = None
    token_prefix: Optional[str] = None
    started_at: Optional[datetime] = None
    missing_deps: list[str] = Field(default_factory=list)
    log_tail: list[str] = Field(default_factory=list)
    message: Optional[str] = None
