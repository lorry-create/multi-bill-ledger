"""本地 SQLite 指纹缓存，避免重复上传同一张微信支付通知卡片或同一个收件箱文件。"""

from __future__ import annotations

from contextlib import closing
import sqlite3
from datetime import datetime, timezone
from pathlib import Path


class LocalFingerprintStore:
    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(str(self._db_path))

    def _init_db(self) -> None:
        with closing(self._connect()) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS seen_events (
                    source TEXT NOT NULL,
                    event_id TEXT NOT NULL,
                    seen_at TEXT NOT NULL,
                    PRIMARY KEY (source, event_id)
                )
                """
            )
            conn.commit()

    def is_seen(self, source: str, event_id: str) -> bool:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT 1 FROM seen_events WHERE source = ? AND event_id = ?",
                (source, event_id),
            ).fetchone()
            return row is not None

    def mark_seen(self, source: str, event_ids: list[str]) -> None:
        if not event_ids:
            return
        now = datetime.now(timezone.utc).isoformat()
        with closing(self._connect()) as conn:
            conn.executemany(
                "INSERT OR IGNORE INTO seen_events (source, event_id, seen_at) VALUES (?, ?, ?)",
                [(source, eid, now) for eid in event_ids],
            )
            conn.commit()
