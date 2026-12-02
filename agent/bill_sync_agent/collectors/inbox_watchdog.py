"""本地收件箱目录监听（兜底通道）：放入 CSV/XLSX/ZIP 账单即自动识别平台并入账。"""

from __future__ import annotations

import hashlib
import logging
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable

from ..utils.archive import detect_bill_source, extract_bill_files
from ..utils.fingerprint import LocalFingerprintStore

logger = logging.getLogger("bill_sync_agent.inbox_watchdog")

_SUPPORTED_SUFFIXES = {".csv", ".xlsx", ".zip"}


class InboxWatcher:
    """监听本地目录的新账单文件，兼容 watchdog 与纯轮询模式。"""

    def __init__(
        self,
        inbox_dir: Path,
        store: LocalFingerprintStore,
        on_bill_file: Callable[[str, Path], None],
        *,
        poll_seconds: float = 3.0,
    ) -> None:
        self._inbox_dir = inbox_dir
        self._store = store
        self._on_bill_file = on_bill_file
        self._poll_seconds = poll_seconds
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def scan_once(self) -> int:
        """扫描一次目录，处理未见过的新账单文件，返回处理数量。"""
        if not self._inbox_dir.exists():
            return 0
        handled = 0
        for path in sorted(self._inbox_dir.iterdir()):
            if not path.is_file() or path.suffix.lower() not in _SUPPORTED_SUFFIXES:
                continue
            try:
                raw = path.read_bytes()
            except OSError:
                continue
            if not raw:
                continue
            fid = "inbox_" + hashlib.sha256(raw).hexdigest()[:24]
            if self._store.is_seen("inbox", fid):
                continue

            try:
                if path.suffix.lower() == ".zip":
                    with tempfile.TemporaryDirectory(prefix="mbl_inbox_") as tmp:
                        bill_files = extract_bill_files(path, Path(tmp))
                        for bill in bill_files:
                            src = detect_bill_source(bill)
                            if src:
                                self._on_bill_file(src, bill)
                                handled += 1
                else:
                    src = detect_bill_source(path)
                    if src:
                        self._on_bill_file(src, path)
                        handled += 1
                self._store.mark_seen("inbox", [fid])
            except Exception as exc:
                logger.warning("处理收件箱文件 %s 失败: %s", path.name, exc)
        return handled

    def start(self) -> None:
        self._inbox_dir.mkdir(parents=True, exist_ok=True)
        self._thread = threading.Thread(
            target=self._loop, name="inbox-watcher", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=3)
            self._thread = None

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.scan_once()
            except Exception:
                logger.exception("收件箱目录扫描异常")
            self._stop.wait(self._poll_seconds)
