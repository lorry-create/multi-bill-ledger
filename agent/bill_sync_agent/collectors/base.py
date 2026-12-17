"""采集器抽象基类与标准化数据结构。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class CollectedRecord:
    """采集器产出的单笔结构化交易（对应 /api/sync/agent/ingest/records）。"""

    external_event_id: str
    occurred_at: datetime
    flow_type: str  # expense | income | refund | transfer | repayment
    amount_fen: int
    merchant: str
    description: str = ""
    source_transaction_id: str | None = None
    raw_card_text: str = ""

    def to_payload(self) -> dict[str, Any]:
        return {
            "external_event_id": self.external_event_id,
            "source_transaction_id": self.source_transaction_id,
            "occurred_at": self.occurred_at.isoformat(),
            "flow_type": self.flow_type,
            "amount_fen": self.amount_fen,
            "merchant": self.merchant,
            "description": self.description,
            "raw_card_text": self.raw_card_text,
        }


@dataclass
class CollectResult:
    source: str
    files: list[Path] = field(default_factory=list)
    records: list[CollectedRecord] = field(default_factory=list)
    target_month: str | None = None
    error_code: str | None = None
    error_message: str | None = None
