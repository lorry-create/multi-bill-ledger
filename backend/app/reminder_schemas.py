"""按月账单导入与对账提醒（T05）请求与响应模型。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class ReminderConfigOut(BaseModel):
    enabled: bool = True
    day_of_month: int = Field(default=5, ge=1, le=28)
    remind_wechat: bool = True
    remind_alipay: bool = True
    remind_bank_accounts: bool = True
    remind_reconciliation: bool = True
    dismissed_month: str | None = None


class ReminderConfigPatch(BaseModel):
    enabled: bool | None = None
    day_of_month: int | None = Field(default=None, ge=1, le=28)
    remind_wechat: bool | None = None
    remind_alipay: bool | None = None
    remind_bank_accounts: bool | None = None
    remind_reconciliation: bool | None = None
    dismissed_month: str | None = Field(
        default=None,
        description="传 YYYY-MM 忽略该月提醒，传空串 '' 取消忽略",
    )


class SourceCoverageItem(BaseModel):
    key: str
    label: str
    source: Literal["wechat", "alipay", "bank"]
    account_id: str | None = None
    account_type: Literal["debit", "credit"] | None = None
    transaction_count: int = 0
    pending_batch_count: int = 0
    status: Literal["complete", "pending_batch", "missing"] = Field(
        description="兼容状态 complete 表示本月该来源已有确认记录，不证明覆盖完整账期。"
    )
    action_route: str


class ReminderActionItem(BaseModel):
    id: str
    kind: Literal[
        "missing_source",
        "missing_account",
        "pending_batch",
        "pending_reconciliation",
        "uncategorized_txns",
    ]
    severity: Literal["info", "warning"]
    title: str
    detail: str
    action_label: str
    action_route: str


class MonthlyReminderResponse(BaseModel):
    target_month: str
    reference_date: str
    is_due: bool
    dismissed: bool
    all_complete: bool = Field(description="当前核查清单没有待办，不代表整月账单完整。")
    pending_reconciliation_count: int = 0
    uncategorized_count: int = 0
    config: ReminderConfigOut
    coverage: list[SourceCoverageItem] = Field(default_factory=list)
    items: list[ReminderActionItem] = Field(default_factory=list)
