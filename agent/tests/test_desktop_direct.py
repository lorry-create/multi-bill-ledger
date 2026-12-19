"""Desktop preflight, click-only scope and visible Alipay flow, without a real UI or network."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from bill_sync_agent import desktop
from bill_sync_agent.collectors import alipay_playwright as ali
from bill_sync_agent.collectors.base import CollectResult
from bill_sync_agent.collectors.wechat_bill_file_downloader import _has_interactive_desktop
from bill_sync_agent.config import AgentConfig
from bill_sync_agent.scheduler import SyncEngine


class DesktopDirectTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_no_display_does_not_pretend_windows_is_interactive(self):
        with patch.object(sys, "platform", "linux"), patch.dict(os.environ, {}, clear=True):
            self.assertFalse(_has_interactive_desktop())
            self.assertFalse(desktop.browser_desktop_ready())
            with patch("shutil.which", side_effect=lambda name: str(self.root / "chromium")
                       if name == "chromium" else None):
                (self.root / "chromium").touch()
                self.assertEqual([self.root / "chromium"], desktop.system_browsers())

    def test_click_mode_does_not_scan_or_schedule(self):
        config = AgentConfig("http://127.0.0.1:8765", self.root, self.root / "inbox",
                             self.root / "profile", self.root / "dl", self.root / "state.db")
        with patch("bill_sync_agent.scheduler.discover_wechat_file_dirs") as discover:
            engine = SyncEngine(config, MagicMock(), requested_only=True)
            discover.assert_not_called()
        with patch.object(engine._inbox, "start") as inbox, \
                patch.object(engine, "_start_scheduler") as scheduler, \
                patch.object(engine, "_heartbeat_loop") as heartbeat:
            engine.start()
            engine.stop()
        inbox.assert_not_called()
        scheduler.assert_not_called()
        heartbeat.assert_called_once()

    def test_pingan_reports_automatic_calendar_steps_as_running(self):
        config = AgentConfig("http://127.0.0.1:8765", self.root, self.root / "inbox",
                             self.root / "profile", self.root / "dl", self.root / "state.db")
        api = MagicMock()
        engine = SyncEngine(config, api, requested_only=True)

        def collect(**kwargs):
            report = kwargs["on_waiting"]
            report("请在平安官方网银完成登录与身份验证。")
            report("正在设置网银起止日期。")
            report("请在平安网银设置所选账期的起止日期，再点击查询。助手核对后会继续。")
            return CollectResult(source="bank", error_code="PINGAN_CANCELLED")

        with patch("bill_sync_agent.scheduler.PinganPlaywrightCollector") as collector:
            collector.return_value.collect.side_effect = collect
            engine.run_pingan_sync(target_month="2026-10", run_id="synthetic-run", account_last4="8842")
        self.assertEqual(["waiting_login", "running", "waiting_login", "failed"],
                         [item.kwargs["status"] for item in api.update_run.call_args_list])
        api.ingest_file.assert_not_called()

    def test_visible_alipay_login_and_download_only_with_a_browser(self):
        collector = ali.AlipayPlaywrightCollector(profile_dir=self.root / "profile",
                                                   download_dir=self.root / "dl")
        api = MagicMock()
        api.TimeoutError = TimeoutError
        pw = api.sync_playwright.return_value.__enter__.return_value
        pw.chromium.executable_path = str(self.root / "not-installed")
        launch = pw.chromium.launch_persistent_context
        page = MagicMock()
        launch.return_value.pages = [page]
        page.url = "https://auth.alipay.com/login"
        # Simulate the human completing the prompt, not an automatic login.
        page.wait_for_timeout.side_effect = lambda _: setattr(page, "url", ali.ALIPAY_PERSONAL_BILL_URL)
        download_event = page.expect_download.return_value.__enter__.return_value
        download_event.is_done.return_value = True
        download_event.value.failure.return_value = None
        download_event.value.suggested_filename = "alipay_record_demo.csv"
        download_event.value.save_as.side_effect = lambda dest: Path(dest).write_bytes(b"synthetic")
        fake = self.root / "Microsoft/Edge/Application/msedge.exe"
        fake.parent.mkdir(parents=True)
        messages = []
        with patch.dict(sys.modules, {"playwright": MagicMock(), "playwright.sync_api": api}), \
                patch.object(ali, "browser_desktop_ready", return_value=True), \
                patch.object(sys, "platform", "win32"), \
                patch.dict(os.environ, {"PROGRAMFILES": str(self.root)}, clear=True), \
                patch.object(ali, "_apply_period"), patch.object(ali, "_has_verified_period", return_value=True):
            missing = collector.collect(target_month="2026-11")
            self.assertEqual("ALIPAY_BROWSER_MISSING", missing.error_code)
            launch.assert_not_called()
            fake.touch()
            result = collector.collect(target_month="2026-11", on_waiting_login=messages.append)
            download_event.value.failure.return_value = "canceled"
            failed = collector.collect(target_month="2026-11")
            self.assertEqual("ALIPAY_DOWNLOAD_INCOMPLETE", failed.error_code)
            download_event.value.save_as.assert_called_once()
        self.assertIsNone(result.error_code, result.error_message)
        self.assertEqual(str(fake), launch.call_args.kwargs["executable_path"])
        self.assertFalse(launch.call_args.kwargs["headless"])
        self.assertEqual(str(self.root / "profile"), launch.call_args.kwargs["user_data_dir"])
        self.assertIn("扫码登录", messages[0])
        self.assertEqual(b"synthetic", result.files[0].read_bytes())
        self.assertEqual(2, launch.return_value.close.call_count)

    def test_range_task_calls_each_collector_and_uploads_once(self):
        config = AgentConfig("http://127.0.0.1:8765", self.root, self.root / "inbox",
                             self.root / "profile", self.root / "dl", self.root / "state.db")
        file = self.root / "synthetic.csv"
        for source in ("alipay", "bank"):
            with self.subTest(source=source):
                api = MagicMock()
                api.ingest_file.return_value = {"run_id": "one-run"}
                api.wait_for_run.return_value = {"status": "needs_review"}
                engine = SyncEngine(config, api, requested_only=True)
                result = CollectResult(source=source, files=[file])
                with patch.object(engine._alipay, "collect", return_value=result) as alipay, \
                        patch("bill_sync_agent.scheduler.PinganPlaywrightCollector") as pingan, \
                        patch("bill_sync_agent.scheduler.notify"):
                    bank = pingan.return_value.collect
                    bank.return_value = result
                    engine._run_pending_tasks([{
                        "run_id": "one-run", "source": source, "target_month": "2024-11",
                        "target_end_month": "2025-01", "auto_confirm": False, "account_last4": "8842",
                    }])
                    active, unused = (alipay, bank) if source == "alipay" else (bank, alipay)
                    active.assert_called_once()
                    unused.assert_not_called()
                    self.assertEqual("2025-01", active.call_args.kwargs["end_month"])
                expected = dict(source=source, file_path=file, run_id="one-run", auto_confirm=False,
                                target_month="2024-11", target_end_month="2025-01")
                if source == "bank":
                    expected["account_last4"] = "8842"
                api.ingest_file.assert_called_once_with(**expected)
                api.wait_for_run.assert_called_once_with("one-run", timeout=60.0)
