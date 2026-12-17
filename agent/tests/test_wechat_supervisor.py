"""Hard timeout and parent-only kill tested with fresh Python processes, never UI."""

from __future__ import annotations

import ctypes
import importlib.util
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from httpx import ConnectError

from bill_sync_agent import wechat_supervisor as supervisor
from bill_sync_agent.config import AgentConfig
from bill_sync_agent.scheduler import SyncEngine


class WechatSupervisorTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.steps = []

    def _run(self, mode):
        marker = self.root / "owned.pid"
        child = r"""
import json,os,sys,time
from pathlib import Path
mode,raw,window,ocr,search,check_bill=sys.argv[1:]
root=Path(raw)
(root/"owned.pid").write_text(str(os.getpid()))
def emit(**data): print("GUIZHANG_WECHAT "+json.dumps(data),flush=True)
if mode=="init": time.sleep(20)
emit(stage="untrusted diagnostic: not to be published")
emit(stage=window)
if mode=="window": time.sleep(20)
emit(stage=ocr)
if mode=="ocr": time.sleep(20)
emit(stage=search)
if mode=="search": time.sleep(20)
emit(stage=check_bill)
emit(stage="正在自动保存微信账单 XLSX 文件…")
if mode=="total":
    while True: time.sleep(1)
(root/"synthetic.xlsx").write_bytes(b"synthetic")
emit(file="synthetic.xlsx")
time.sleep(20)
"""
        cmd = [sys._base_executable, "-I", "-B", "-u", "-X", "utf8", "-c", child,
               mode, str(self.root), supervisor.WINDOW, supervisor.OCR, supervisor.SEARCH, supervisor.CHECK_BILL]
        start = time.monotonic()
        # The real interpreter can take longer than a simulated phase under Windows CI load.
        limits = {stage: 0.8 for stage in supervisor._LIMITS}
        limits[supervisor.INIT] = 3.0
        result = supervisor.collect_wechat_bounded(
            "2026-11", self.root, status=self.steps.append,
            cancelled=lambda: False, total_seconds=4.5,
            phase_limits=limits,
            command=cmd,
        )
        self.assertLess(time.monotonic() - start, 7)
        pid = int(marker.read_text())
        if sys.platform == "win32":
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.OpenProcess.restype = ctypes.c_void_p
            handle = kernel.OpenProcess(0x00100000, False, pid)
            if handle:
                try:
                    self.assertEqual(0, kernel.WaitForSingleObject(ctypes.c_void_p(handle), 0))
                finally:
                    kernel.CloseHandle(ctypes.c_void_p(handle))
            else:
                self.assertEqual(87, ctypes.get_last_error())  # Own PID no longer exists.
        else:
            with self.assertRaises(ProcessLookupError):
                os.kill(pid, 0)
        return result

    def test_each_timeout_returns_and_ends_real_child(self):
        for mode, code, stage in (
            ("init", "WECHAT_INIT_TIMEOUT", supervisor.INIT),
            ("window", "WECHAT_WINDOW_TIMEOUT", supervisor.WINDOW),
            ("ocr", "WECHAT_OCR_INIT_TIMEOUT", supervisor.OCR),
            ("search", "WECHAT_SEARCH_TIMEOUT", supervisor.SEARCH),
            ("total", "WECHAT_COLLECT_TIMEOUT", "正在自动保存微信账单 XLSX 文件…"),
        ):
            with self.subTest(mode=mode):
                self.steps.clear()
                self.assertEqual(code, self._run(mode).error_code)
                self.assertEqual(stage, self.steps[-1])

    def test_success_stops_child_and_preserves_only_its_staged_file(self):
        result = self._run("success")
        self.assertIsNone(result.error_code)
        self.assertEqual([self.root / "synthetic.xlsx"], result.files)
        self.assertEqual(b"synthetic", result.files[0].read_bytes())
        self.assertEqual(supervisor.INIT, self.steps[0])
        self.assertIn(supervisor.WINDOW, self.steps)
        self.assertIn(supervisor.CHECK_BILL, self.steps)
        self.assertNotIn("untrusted diagnostic: not to be published", self.steps)

    def test_real_worker_startup_without_any_window_or_account(self):
        cmd = supervisor._worker_command("2026-11", self.root)
        # Same real executable, isolated site-packages and checkout; run only a safe import probe.
        cmd[cmd.index("-c") + 1] = (
            "import site,sys; site.addsitedir(sys.argv.pop(1)); sys.path.insert(0,sys.argv.pop(1)); "
            "import bill_sync_agent.wechat_worker; print('worker entry import OK')"
        )
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=15, check=True)
        self.assertEqual("worker entry import OK", result.stdout.strip())

    def test_progress_transport_failure_does_not_suppress_terminal_result(self):
        config = AgentConfig("http://127.0.0.1:8765", self.root, self.root/"inbox",
                             self.root/"profile", self.root/"downloads", self.root/"cache.db")
        config.ensure_dirs()
        api = Mock()
        observed = []

        def update(job_id, **kwargs):
            self.assertEqual("synthetic-timeout", job_id)
            observed.append(kwargs)
            if kwargs["status"] == "running":
                raise ConnectError("simulated local network failure")

        def fake_collector(month, path, *, status, cancelled):
            status(supervisor.INIT)
            status(supervisor.WINDOW)
            return supervisor._error(month, "WECHAT_WINDOW_TIMEOUT", "synthetic")

        api.update_run.side_effect = update
        engine = SyncEngine(config, api, requested_only=True)
        with patch("bill_sync_agent.scheduler.collect_wechat_bounded", side_effect=fake_collector):
            engine._run_pending_tasks([{
                "source": "wechat", "run_id": "synthetic-timeout", "target_month": "2026-11",
                "auto_confirm": False,
            }])
        self.assertEqual(["running", "running", "failed"], [call["status"] for call in observed])
        self.assertEqual("WECHAT_WINDOW_TIMEOUT", observed[-1]["error_code"])
        self.assertTrue(engine._sync_lock.acquire(blocking=False))
        engine._sync_lock.release()
        self.assertEqual([], list(config.download_dir.iterdir()))

    @unittest.skipUnless(
        sys.platform == "win32" and all(importlib.util.find_spec(name) is not None for name in
                                       ("uiautomation", "comtypes", "PIL", "rapidocr_onnxruntime")),
        "requires Windows plus real desktop dependencies",
    )
    def test_real_native_boot_uses_parent_pipe_until_it_closes(self):
        self.assertIsNone(supervisor.check_wechat_native())
