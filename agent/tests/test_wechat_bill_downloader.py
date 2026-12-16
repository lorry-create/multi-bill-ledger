"""PC 微信 4.0「账单流水文件 → 查看详情 → 保存 → 上传入账」自动化流程测试。"""

from __future__ import annotations

import io
import os
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import MagicMock, patch

from openpyxl import Workbook

AGENT_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = AGENT_DIR.parent
BACKEND_DIR = REPO_ROOT / "backend"
for p in (str(AGENT_DIR), str(BACKEND_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from bill_sync_agent.collectors.wechat_bill_file_downloader import (  # noqa: E402
    OcrBox,
    WeChatBillFileDownloader,
    _ChatFrame,
    _WechatNavigationInterrupted,
    _replace_filename,
    locate_bill_file_detail_button,
    locate_wechat_pay_chat,
    locate_wechat_pay_search_result,
)
from bill_sync_agent.scheduler import SyncEngine  # noqa: E402


def _sample_wechat_xlsx() -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.append(["微信支付账单明细"])
    ws.append(["微信昵称：[ljy]"])
    ws.append(["起始时间：[2026-11-02 00:00:00] 终止时间：[2026-12-02 15:16:07]"])
    ws.append(["----------------------微信支付账单明细列表--------------------"])
    ws.append(
        ["交易时间", "交易类型", "交易对方", "商品", "收/支", "金额(元)", "支付方式", "当前状态", "交易单号"]
    )
    ws.append(["2026-12-01 20:46:31", "商户消费", "回味炒粉大运店", "炒粉", "支出", 10, "零钱通", "支付成功", "WX-DL-001"])
    ws.append(["2026-11-30 09:53:47", "商户消费", "深圳市龙岗区人民医院", "门诊", "支出", 1242.83, "零钱通", "支付成功", "WX-DL-002"])
    ws.append(["2026-11-18 13:02:01", "转账-退款", "/", "转账备注:定金", "收入", 100, "零钱通", "已全额退款", "WX-DL-003"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


class WeChatBillDownloaderTest(unittest.TestCase):
    def test_main_window_is_selected_from_wechat_processes_only(self) -> None:
        browser, main, pay, auto = MagicMock(), MagicMock(), MagicMock(), MagicMock()
        browser.Name = main.Name = "微信"
        pay.Name = "微信支付"
        browser.ProcessId, main.ProcessId, pay.ProcessId = 2, 8, 8
        auto.GetProcesses.return_value = [MagicMock(exeName="Weixin.exe", pid=8)]
        auto.GetRootControl.return_value.GetChildren.return_value = [browser, pay, main]
        downloader = WeChatBillFileDownloader(download_dir=Path("unused"))
        self.assertIs(main, downloader._find_wechat_window(auto))

    def test_waits_for_verified_foreground_before_searching(self) -> None:
        main, auto = MagicMock(), MagicMock()
        main.NativeWindowHandle = 9
        auto.GetForegroundWindow.side_effect = [5, 5, 9, 9]
        auto.WindowControl.return_value.Exists.return_value = False
        capture = MagicMock()
        capture.return_value.is_wechat_pay.return_value = False
        capture.return_value.is_web_search.return_value = False
        status = MagicMock()
        downloader = WeChatBillFileDownloader(download_dir=Path("unused"))
        with (
            patch.object(downloader, "_read_active_pay_view", return_value=None),
            patch.object(downloader, "_open_wechat_pay", return_value=("window", "frame")) as open_pay,
            patch("bill_sync_agent.collectors.wechat_bill_file_downloader.time.sleep"),
        ):
            self.assertEqual(("window", "frame"), downloader._select_payment_view(auto, main, capture, status))
        self.assertIn("点击任务栏的微信图标", status.call_args_list[0].args[0])
        capture.assert_called_once_with(main, detached=False)
        open_pay.assert_called_once()

    def test_wait_accepts_manual_switch_to_detached_payment_chat(self) -> None:
        main, auto, popup = MagicMock(), MagicMock(), MagicMock()
        main.NativeWindowHandle, popup.NativeWindowHandle = 8, 9
        main.ProcessId = popup.ProcessId = 20
        popup.Name = "微信支付"
        auto.WindowControl.return_value.Exists.return_value = False
        auto.GetForegroundWindow.side_effect = [5, 9, 9]
        auto.ControlFromHandle.return_value = popup
        frame = _ChatFrame((0, 0, 800, 800), [OcrBox("微信支付", 20, 32, 100, 62)], b"", True)
        capture = MagicMock(return_value=frame)
        downloader = WeChatBillFileDownloader(download_dir=Path("unused"))
        with (
            patch.object(downloader, "_read_active_pay_view", return_value=None),
            patch("bill_sync_agent.collectors.wechat_bill_file_downloader.time.sleep"),
        ):
            self.assertEqual((popup, frame), downloader._select_payment_view(auto, main, capture, None))
        capture.assert_called_once_with(popup, detached=True)
        auto.SendKeys.assert_not_called()

    def test_no_focus_is_distinct_from_interrupted_navigation(self) -> None:
        main, auto, capture = MagicMock(), MagicMock(), MagicMock()
        main.NativeWindowHandle = 9
        auto.GetForegroundWindow.return_value = 0
        auto.WindowControl.return_value.Exists.return_value = False
        downloader = WeChatBillFileDownloader(download_dir=Path("unused"))
        with (
            patch("bill_sync_agent.collectors.wechat_bill_file_downloader.time.sleep"),
            patch("bill_sync_agent.collectors.wechat_bill_file_downloader.time.monotonic", side_effect=[0, 61]),
            self.assertRaises(_WechatNavigationInterrupted) as raised,
        ):
            downloader._select_payment_view(auto, main, capture, None)
        self.assertEqual("WECHAT_FOREGROUND_TIMEOUT", raised.exception.code)
        capture.assert_not_called()
        auto.SendKeys.assert_not_called()

    def test_reuses_open_chat_after_browser_yields_focus(self) -> None:
        main, auto = MagicMock(), MagicMock()
        main.NativeWindowHandle, main.ProcessId = 9, 11
        auto.GetForegroundWindow.return_value = 5
        auto.ControlFromHandle.return_value.ProcessId = 42
        auto.WindowControl.return_value.Exists.return_value = False
        main.SetActive.side_effect = lambda: setattr(auto.GetForegroundWindow, "return_value", 9)
        frame = _ChatFrame((0, 0, 1000, 800), [OcrBox("微信支付", 330, 40, 410, 68)], b"", False)
        capture, status = MagicMock(return_value=frame), MagicMock()
        downloader = WeChatBillFileDownloader(download_dir=Path("unused"))
        with (
            patch.object(downloader, "_open_wechat_pay") as search,
            patch("bill_sync_agent.collectors.wechat_bill_file_downloader.time.sleep"),
        ):
            self.assertEqual((main, frame), downloader._select_payment_view(auto, main, capture, status))
        capture.assert_called_once_with(main, detached=False)
        search.assert_not_called()
        auto.SendKeys.assert_not_called()
        status.assert_not_called()

    def test_search_page_is_not_a_payment_chat_and_can_recover_without_clicks(self) -> None:
        from bill_sync_agent.wechat_supervisor import OPEN_CHAT

        main, auto = MagicMock(), MagicMock()
        main.NativeWindowHandle = auto.GetForegroundWindow.return_value = 9
        main.Name = "微信"
        auto.WindowControl.return_value.Exists.return_value = False
        bounds = (0, 0, 1440, 800)
        web = _ChatFrame(bounds, [OcrBox("微信支付", 310, 30, 380, 60),
                                  OcrBox("AI搜索", 314, 80, 365, 96)], b"", False)
        self.assertFalse(web.is_wechat_pay())
        chat = _ChatFrame(bounds, [OcrBox("微信支付", 410, 42, 486, 64)], b"", False)
        capture, status = MagicMock(side_effect=[web, web, chat]), MagicMock()
        downloader = WeChatBillFileDownloader(download_dir=Path("unused"))
        with patch("bill_sync_agent.collectors.wechat_bill_file_downloader.time.sleep"):
            self.assertEqual((main, chat), downloader._select_payment_view(auto, main, capture, status))
        status.assert_called_once_with(OPEN_CHAT)
        auto.Click.assert_not_called()
        auto.SendKeys.assert_not_called()

    def test_does_not_capture_unrelated_search_window_from_same_process(self) -> None:
        main, other, auto, capture = MagicMock(), MagicMock(), MagicMock(), MagicMock()
        main.NativeWindowHandle, auto.GetForegroundWindow.return_value = 8, 9
        main.ProcessId = other.ProcessId = 20
        other.Name = "搜一搜"
        auto.ControlFromHandle.return_value = other
        downloader = WeChatBillFileDownloader(download_dir=Path("unused"))
        self.assertIsNone(downloader._read_active_pay_view(auto, main, capture))
        capture.assert_not_called()

    def test_prefers_visible_local_chat_to_search(self) -> None:
        main, auto = MagicMock(), MagicMock()
        main.Name, main.NativeWindowHandle = "微信", 9
        auto.GetForegroundWindow.return_value = 9
        auto.WindowControl.return_value.Exists.return_value = False
        bounds = (0, 0, 1024, 800)
        initial = _ChatFrame(bounds, [OcrBox("搜索", 80, 40, 120, 65),
                                      OcrBox("微信支付", 110, 230, 190, 260)], b"", False)
        chat = _ChatFrame(bounds, [OcrBox("微信支付", 330, 44, 420, 66)], b"", False)
        capture = MagicMock(side_effect=[initial, initial, chat])
        downloader = WeChatBillFileDownloader(download_dir=Path("unused"))
        with patch("bill_sync_agent.collectors.wechat_bill_file_downloader.time.sleep"):
            self.assertEqual((main, chat), downloader._select_payment_view(auto, main, capture, None))
        auto.Click.assert_called_once_with(150, 245)
        auto.SendKeys.assert_not_called()

    def test_dropdown_ocr_keeps_full_window_coordinates(self) -> None:
        window, grab = MagicMock(), MagicMock()
        rect = window.BoundingRectangle
        rect.left, rect.top, rect.right, rect.bottom = -1000, 50, 0, 1050
        boxes = [OcrBox("微信支付", 80, 40, 180, 60), OcrBox("服务号", 100, 200, 170, 220),
                 OcrBox("微信支付", 160, 290, 240, 310)]
        with patch("bill_sync_agent.collectors.wechat_bill_file_downloader.run_rapidocr_on_image",
                   return_value=(boxes, 420, 670)):
            frame = WeChatBillFileDownloader._capture_chat(window, grab, None, detached=False, search_only=True)
        grab.grab.assert_called_once_with(bbox=(-1000, 50, -580, 720), all_screens=True)
        hit = locate_wechat_pay_search_result(frame.boxes, frame.width, frame.height)
        self.assertEqual((-800, 350), frame.position(hit))

    def test_existing_wechat_pay_popup_is_reused(self) -> None:
        main, auto, popup = MagicMock(), MagicMock(), MagicMock()
        main.ProcessId = popup.ProcessId = 20
        popup.NativeWindowHandle = auto.GetForegroundWindow.return_value = 9
        auto.WindowControl.return_value = popup
        frame = MagicMock()
        capture = MagicMock(return_value=frame)
        downloader = WeChatBillFileDownloader(download_dir=Path("unused"))
        with (
            patch.object(downloader, "_read_active_pay_view", return_value=None),
            patch.object(downloader, "_open_wechat_pay") as open_pay,
            patch("bill_sync_agent.collectors.wechat_bill_file_downloader.time.sleep"),
        ):
            self.assertEqual((popup, frame), downloader._select_payment_view(auto, main, capture, None))
        popup.SetActive.assert_called_once()
        capture.assert_called_once_with(popup, detached=True)
        open_pay.assert_not_called()

    def test_ocr_locators_distinguish_sidebar_header_and_latest_card(self) -> None:
        """基于真实微信 4.0（1024x833）布局坐标，验证精准定位左侧「微信支付」与最新「查看详情」。"""
        boxes = [
            # 顶栏标题（不应被当成左侧会话项）
            OcrBox("微信支付", 237, 41, 295, 62),
            # 左侧会话列表项（应命中）
            OcrBox("微信支付", 106, 522, 162, 540),
            # 较早的旧卡片（不应被优先点击）
            OcrBox("账单流水文件", 465, 140, 559, 160),
            OcrBox("查看详情", 465, 290, 522, 308),
            # 最靠下的最新账单流水文件卡片（应命中该卡片的查看详情，而非重新申请）
            OcrBox("账单流水文件", 465, 493, 559, 513),
            OcrBox("你申请的账单流水文件已生成，请查阅", 466, 516, 690, 536),
            OcrBox("查看详情", 465, 693, 522, 711),
            OcrBox("重新申请", 465, 734, 522, 752),
        ]
        pay_xy = locate_wechat_pay_chat(boxes, 1024, 833)
        self.assertEqual((134, 531), pay_xy)

        detail_xy = locate_bill_file_detail_button(boxes, 1024, 833)
        self.assertEqual((494, 702), detail_xy)

    @staticmethod
    def _month_card(top: int, start: str, end: str) -> list[OcrBox]:
        return [
            OcrBox("账单流水文件", 195, top, 325, top + 24),
            OcrBox("申请时间", 195, top + 32, 280, top + 53),
            OcrBox("2025年12月2日 00:11", 300, top + 32, 518, top + 53),
            OcrBox("账单范围", 195, top + 64, 280, top + 86),
            OcrBox(start, 300, top + 64, 514, top + 86),
            OcrBox(end, 300, top + 90, 514, top + 113),
            OcrBox("备注", 195, top + 124, 256, top + 143),
            OcrBox("查看详情", 195, top + 175, 279, top + 197),
        ]

    def test_period_lookup_uses_coverage_and_keeps_card_boundaries(self) -> None:
        november = self._month_card(135, "2025年11月1日 00:00:00至", "2025年11月30日 23:59:59")
        december = self._month_card(450, "2025-12-01 00:00:00 至", "2025-12-31 23:59:59")
        self.assertEqual((237, 321), locate_bill_file_detail_button(
            november + december, 897, 959, detached=True, target_month="2025-11",
        ))
        self.assertEqual((237, 636), locate_bill_file_detail_button(
            november + december, 897, 959, detached=True, target_month="2025-12",
        ))
        for boxes in (
            november[:-1] + december,
            self._month_card(135, "2025年11月1日 至", "2025年12月1日"),
            self._month_card(135, "2025年11月2日 至", "2025年11月30日"),
            [box for box in november if "账单范围" not in box.text],
        ):
            self.assertIsNone(locate_bill_file_detail_button(
                boxes, 897, 959, detached=True, target_month="2025-11",
            ))

    def test_scroll_skips_newer_nonmatching_card(self) -> None:
        window, auto = MagicMock(), MagicMock()
        window.NativeWindowHandle = auto.GetForegroundWindow.return_value = 9
        bounds = (600, 160, 1497, 1119)
        heading = OcrBox("微信支付", 24, 67, 110, 97)
        newer = _ChatFrame(bounds, [heading, *self._month_card(
            450, "2025年12月1日至", "2025年12月31日",
        )], b"newer", True)
        older = _ChatFrame(bounds, [heading, *self._month_card(
            135, "2025年11月1日至", "2025年11月30日",
        )], b"older", True)
        downloader = WeChatBillFileDownloader(download_dir=Path("unused"))
        with patch("bill_sync_agent.collectors.wechat_bill_file_downloader.time.sleep"):
            point = downloader._find_latest_visible_bill(
                auto, window, newer, MagicMock(side_effect=[newer, newer, older]),
                None, target_month="2025-11",
            )
        self.assertEqual((837, 481), point)
        auto.WheelUp.assert_called_once()
        auto.reset_mock()
        capture = MagicMock()
        self.assertEqual(point, downloader._find_latest_visible_bill(
            auto, window, older, capture, None, target_month="2025-11",
        ))
        auto.WheelDown.assert_not_called()
        auto.WheelUp.assert_not_called()
        capture.assert_not_called()

    def test_clipped_cross_month_card_reveals_detail_before_history(self) -> None:
        window, auto = MagicMock(), MagicMock()
        window.NativeWindowHandle = auto.GetForegroundWindow.return_value = 9
        heading = OcrBox("微信支付", 24, 42, 127, 75)
        def snapshot(top, clipped):
            boxes = self._month_card(top, "2024年9月16日00:00:00至2024年12", "月16日10:52:45")
            # 模拟日期框比同一行的标签略高，且结束日期在窄窗口中折行。
            boxes[4] = OcrBox(boxes[4].text, 300, top + 61, 514, top + 83)
            return _ChatFrame((0, 0, 897, 959), [heading, *(boxes[:-1] if clipped else boxes)], b"", True)
        downloader = WeChatBillFileDownloader(download_dir=Path("unused"), allow_month_extract=True)
        capture, status = MagicMock(return_value=snapshot(490, False)), MagicMock()
        with patch("bill_sync_agent.collectors.wechat_bill_file_downloader.time.sleep"):
            point = downloader._find_latest_visible_bill(
                auto, window, snapshot(800, True), capture, status, target_month="2024-11",
            )
        self.assertEqual((237, 676), point)
        self.assertIn("已看到文件卡片", status.call_args.args[0])
        auto.WheelDown.assert_called_once_with(wheelTimes=1, waitTime=0)
        auto.WheelUp.assert_not_called()

    def test_cross_month_file_only_exports_target_dates(self) -> None:
        from datetime import date
        from bill_sync_agent.collectors.wechat_month import MonthError, month_bounds, prepare_month_file

        today = date(2026, 12, 16)
        self.assertEqual((date(2026, 12, 1), today),
                         month_bounds(date(2026, 9, 16), today, "2026-12", today))
        self.assertIsNone(month_bounds(date(2026, 9, 16), today, "2026-09", today))
        self.assertIsNone(month_bounds(date(2026, 9, 16), date(2026, 11, 25), "2026-11", today))
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source.xlsx"
            original = _sample_wechat_xlsx()
            source.write_bytes(original)
            result = prepare_month_file(source, "2026-12", today=today)
            text = result.read_text(encoding="utf-8-sig")
            self.assertIn("WX-DL-001", text)
            self.assertNotIn("WX-DL-002", text)
            self.assertNotIn("WX-DL-003", text)
            self.assertNotIn("微信昵称", text)
            self.assertIn("起始时间：[2026-12-01] 终止时间：[2026-12-02]", text)
            self.assertEqual(original, source.read_bytes())
            with self.assertRaises(MonthError):
                prepare_month_file(source, "2026-11", today=today)

    def test_monthly_sync_reports_missing_or_logged_out_without_fallback(self) -> None:
        engine = SyncEngine.__new__(SyncEngine)
        engine._api = MagicMock()
        engine._wechat = MagicMock()
        for code in ("WECHAT_BILL_PERIOD_NOT_FOUND", "WECHAT_NOT_LOGGED_IN", "WECHAT_AUTO_DEPS_MISSING"):
            with self.subTest(code=code):
                engine.run_wechat_bill_download_sync = MagicMock(
                    return_value={"status": "failed", "error_code": code, "message": "请重试"},
                )
                engine._api.reset_mock()
                result = engine.run_wechat_sync(target_month="2025-11", run_id="test", trigger_type="manual")
                self.assertEqual(code, result["error_code"])
                engine._api.update_run.assert_called_once_with(
                    "test", status="failed", error_code=code, message="请重试",
                )
                engine._wechat.collect.assert_not_called()

    def test_search_selects_only_service_account_then_opens_popup(self) -> None:
        main_boxes = [OcrBox("搜索", 120, 65, 190, 98)]
        search_boxes = [
            OcrBox("微信支付", 140, 70, 230, 97),
            OcrBox("微信支付", 150, 160, 240, 190),
            OcrBox("服务号", 120, 420, 185, 452),
            OcrBox("微信支付", 192, 490, 280, 530),
            OcrBox("聊天记录", 120, 680, 196, 714),
            OcrBox("微信支付", 194, 744, 283, 773),
        ]
        self.assertIsNone(locate_wechat_pay_search_result(search_boxes[:2], 1670, 1391))
        self.assertIsNone(locate_wechat_pay_search_result(
            search_boxes[:3] + search_boxes[4:], 1670, 1391,
        ))
        self.assertEqual((236, 510), locate_wechat_pay_search_result(search_boxes, 1670, 1391))

        main, popup, auto = MagicMock(), MagicMock(), MagicMock()
        main.NativeWindowHandle, popup.NativeWindowHandle = 8, 9
        popup.Name = "微信支付"
        main.ProcessId = popup.ProcessId = 20
        main.EditControl.return_value.Exists.return_value = False
        auto.GetForegroundWindow.return_value = 8
        auto.ControlFromHandle.return_value = popup

        main_bounds = (10, 20, 1680, 1411)
        popup_frame = _ChatFrame(
            (600, 160, 1497, 1119), [OcrBox("微信支付", 24, 67, 110, 97)], b"popup", True,
        )

        def click(x, y):
            if (x, y) == (246, 530):
                auto.GetForegroundWindow.return_value = 9

        auto.Click.side_effect = click
        capture = MagicMock(side_effect=[_ChatFrame(main_bounds, search_boxes, b"search", False), popup_frame])
        downloader = WeChatBillFileDownloader(download_dir=Path("unused"))
        initial = _ChatFrame(main_bounds, main_boxes, b"main", False)
        with patch("bill_sync_agent.collectors.wechat_bill_file_downloader.time.sleep"):
            window, frame = downloader._open_wechat_pay(auto, main, initial, capture)
        auto.SendKeys.assert_called_once_with("{Ctrl}a微信支付")
        self.assertEqual((246, 530), auto.Click.call_args.args)
        self.assertTrue(capture.call_args_list[0].kwargs["search_only"])
        self.assertIs(window, popup)
        self.assertIs(frame, popup_frame)

    def test_dark_theme_q_search_placeholder_and_missing_service_header(self) -> None:
        """验证深色模式下 'Q搜索' 占位符及暗灰 '服务号' 未被 OCR 识别时仍能精准选中微信支付。"""
        dark_main_boxes = [OcrBox("Q搜索", 82, 49, 136, 70)]
        dark_dropdown_boxes = [
            OcrBox("微信支付", 100, 49, 162, 69),
            OcrBox("微信支付", 135, 131, 203, 155),
            OcrBox("最近使用过的小程序", 95, 186, 207, 203),
            OcrBox("聊天记录", 87, 356, 143, 374),
        ]
        self.assertEqual((169, 143), locate_wechat_pay_search_result(dark_dropdown_boxes, 1024, 813))

        main, popup, auto = MagicMock(), MagicMock(), MagicMock()
        main.NativeWindowHandle, popup.NativeWindowHandle = 8, 9
        popup.Name = "微信支付"
        main.ProcessId = popup.ProcessId = 20
        main.EditControl.return_value.Exists.return_value = False
        auto.GetForegroundWindow.return_value = 8
        auto.ControlFromHandle.return_value = popup

        main_bounds = (0, 0, 1024, 813)
        popup_frame = _ChatFrame(
            (100, 100, 900, 750), [OcrBox("微信支付", 24, 67, 110, 97)], b"popup", True,
        )

        def click(x, y):
            if (x, y) == (169, 143):
                auto.GetForegroundWindow.return_value = 9

        auto.Click.side_effect = click
        capture = MagicMock(side_effect=[_ChatFrame(main_bounds, dark_dropdown_boxes, b"search", False), popup_frame])
        downloader = WeChatBillFileDownloader(download_dir=Path("unused"))
        initial = _ChatFrame(main_bounds, dark_main_boxes, b"main", False)
        with patch("bill_sync_agent.collectors.wechat_bill_file_downloader.time.sleep"):
            window, frame = downloader._open_wechat_pay(auto, main, initial, capture)
        auto.SendKeys.assert_called_once_with("{Ctrl}a微信支付")
        self.assertEqual((169, 143), auto.Click.call_args.args)
        self.assertIs(window, popup)
        self.assertIs(frame, popup_frame)

    def test_heartbeat_401_revoked_stops_engine_immediately(self) -> None:
        """验证收到 401 SYNC_TOKEN_REVOKED 时心跳循环立即熔断退出，不再死循环刷日志。"""
        from bill_sync_agent.api_client import SyncApiError
        from bill_sync_agent.config import AgentConfig
        from bill_sync_agent.scheduler import SyncEngine

        with tempfile.TemporaryDirectory(prefix="mbl_401_test_") as tmp:
            cfg = AgentConfig(
                backend_url="http://127.0.0.1:8000",
                data_dir=Path(tmp),
                inbox_dir=Path(tmp) / "inbox",
                browser_profile_dir=Path(tmp) / "profile",
                download_dir=Path(tmp) / "dl",
                cache_db_path=Path(tmp) / "state.db",
                heartbeat_interval_seconds=1,
            )
            api = MagicMock()
            api.heartbeat.side_effect = SyncApiError(401, "SYNC_TOKEN_REVOKED", "令牌已吊销")
            engine = SyncEngine(cfg, api)
            engine._heartbeat_loop()
            self.assertTrue(engine.fatal_stop_event.is_set())
            self.assertEqual(1, api.heartbeat.call_count)

    def test_history_scan_starts_from_bottom_and_finds_latest_bill(self) -> None:
        window, auto = MagicMock(), MagicMock()
        window.NativeWindowHandle = auto.GetForegroundWindow.return_value = 9
        bounds = (600, 160, 1497, 1119)
        heading = OcrBox("微信支付", 24, 67, 110, 97)
        older_position = _ChatFrame(bounds, [
            heading, OcrBox("账单流水文件", 194, 245, 325, 269),
            OcrBox("查看详情", 195, 565, 279, 590),
        ], b"older-position", True)
        daily = _ChatFrame(bounds, [
            heading, OcrBox("记账日报", 190, 440, 300, 470),
            OcrBox("查看明细", 195, 565, 279, 590),
        ], b"daily", True)
        new_bill = _ChatFrame(bounds, [
            heading, OcrBox("账单流水文件", 195, 219, 325, 251),
            OcrBox("查看详情", 193, 550, 280, 580),
            OcrBox("重新申请", 193, 616, 280, 641),
        ], b"latest", True)
        capture = MagicMock(side_effect=[daily, daily, daily, new_bill])
        downloader = WeChatBillFileDownloader(download_dir=Path("unused"))
        status = MagicMock()
        with patch("bill_sync_agent.collectors.wechat_bill_file_downloader.time.sleep"):
            result = downloader._find_latest_visible_bill(auto, window, older_position, capture, status)
        self.assertEqual((836, 725), result)
        self.assertEqual(3, auto.WheelDown.call_count)
        auto.WheelUp.assert_called_once_with(wheelTimes=3, waitTime=0)
        status.assert_called_once()

        capture = MagicMock(return_value=daily)
        auto.reset_mock()
        with patch("bill_sync_agent.collectors.wechat_bill_file_downloader.time.sleep"):
            self.assertIsNone(downloader._find_latest_visible_bill(auto, window, daily, capture, None))
        self.assertEqual(2, auto.WheelUp.call_count)
        auto.reset_mock()
        auto.GetForegroundWindow.return_value = 99
        with self.assertRaises(_WechatNavigationInterrupted):
            downloader._find_latest_visible_bill(auto, window, daily, capture, None)
        auto.WheelDown.assert_not_called()

    @unittest.skipUnless(sys.platform == "win32", "仅测试 Windows 原生文件名输入框")
    def test_native_filename_replacement_in_hidden_edit(self) -> None:
        import ctypes
        import uiautomation as auto

        # 只使用本进程创建的隐藏控件，不切换前台窗口或读取剪贴板。
        user = ctypes.WinDLL("user32", use_last_error=True)
        create = user.CreateWindowExW
        create.restype = ctypes.c_void_p
        parent = create(0, "STATIC", "", 0, 0, 0, 400, 60, None, None, None, None)
        self.assertTrue(parent)
        self.addCleanup(user.DestroyWindow, ctypes.c_void_p(parent))
        edit = create(0, "EDIT", "旧值.xlsx", 0x40000080, 0, 0, 320, 30,
                      ctypes.c_void_p(parent), None, None, None)
        self.assertTrue(edit)
        pattern = MagicMock()
        type(pattern).Value = property(lambda _: auto.GetEditText(edit))
        dlg = MagicMock(NativeWindowHandle=parent)
        control = MagicMock(NativeWindowHandle=edit, ClassName="Edit")
        target = Path("D:/模拟目录/测试 (1)/wechat-run-abc/微信支付账单流水文件(20240101-20240131).xlsx")
        for _ in range(2):
            self.assertTrue(_replace_filename(auto, dlg, control, pattern, target))
            self.assertEqual(str(target), auto.GetEditText(edit))
        pattern.SetValue.assert_not_called()

    def test_save_dialog_rejects_unrelated_foreground(self) -> None:
        auto = MagicMock()
        dlg = auto.ControlFromHandle.return_value
        dlg.ClassName, dlg.Name = "#32770", "打开"
        downloader = WeChatBillFileDownloader(download_dir=Path("unused"))
        self.assertIsNone(downloader._find_save_dialog(auto))
        dlg.Name = "另存为"
        self.assertIs(downloader._find_save_dialog(auto), dlg)

    def test_complete_save_dialog_writes_and_returns_xlsx(self) -> None:
        """验证接管 Windows 另存为对话框后重定向路径、点击保存并返回落盘 XLSX。"""
        with tempfile.TemporaryDirectory(prefix="mbl_wx_dl_") as tmp:
            root = Path(tmp)
            dl_dir = root / "agent_downloads"
            sys_dl = root / "Downloads"
            sys_dl.mkdir()

            downloader = WeChatBillFileDownloader(
                download_dir=dl_dir, system_downloads_dir=sys_dl
            )

            expected_name = "微信支付账单流水文件(20261102-20261202)_20261202151607"
            state = {"value": expected_name}

            vp = MagicMock()
            type(vp).Value = property(lambda _self: state["value"])
            vp.SetValue.side_effect = lambda v: state.__setitem__("value", v)

            edit_ctrl = MagicMock()
            edit_ctrl.Exists.return_value = True
            edit_ctrl.GetValuePattern.return_value = vp

            save_btn = MagicMock()
            save_btn.Exists.return_value = True

            def _do_save(*_a, **_kw):
                out_path = Path(state["value"])
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_bytes(_sample_wechat_xlsx())

            save_btn.Click.side_effect = _do_save

            dlg = MagicMock()
            dlg.NativeWindowHandle = 7
            dlg.EditControl.return_value = edit_ctrl
            dlg.ButtonControl.return_value = save_btn

            auto = MagicMock()
            auto.GetForegroundWindow.return_value = 7

            saved = downloader._complete_save_dialog(auto, dlg, before_downloads={})
            self.assertIsNotNone(saved)
            assert saved is not None
            self.assertTrue(saved.is_file())
            self.assertEqual(f"{expected_name}.xlsx", saved.name)
            self.assertEqual(dl_dir, saved.parent)

            original = saved.read_bytes()
            state["value"] = expected_name
            saved_again = downloader._complete_save_dialog(auto, dlg, before_downloads={})
            self.assertIsNotNone(saved_again)
            self.assertNotEqual(saved, saved_again)
            self.assertEqual(original, saved.read_bytes())

            state["value"] = expected_name
            edit_ctrl.NativeWindowHandle = 0
            edit_ctrl.HasKeyboardFocus = True
            # 模拟只会追加字符的输入框。旧版先发按键再写值，会产生两段路径。
            def append_or_clear(value):
                state["value"] = state["value"] + value if value else ""
            vp.SetValue.side_effect = append_or_clear
            vp.SetValue.reset_mock()
            scoped = downloader._complete_save_dialog(auto, dlg, before_downloads={}, controlled_only=True)
            self.assertIsNotNone(scoped)
            self.assertEqual(dl_dir, scoped.parent)
            self.assertEqual([("",), (str(scoped),)], [call.args for call in vp.SetValue.call_args_list])
            auto.SendKeys.assert_not_called()

            state["value"] = expected_name
            save_btn.Click.reset_mock()
            vp.SetValue.side_effect = lambda value: None
            self.assertIsNone(downloader._complete_save_dialog(
                auto, dlg, before_downloads={}, controlled_only=True,
            ))
            save_btn.Click.assert_not_called()

            vp.SetValue.side_effect = append_or_clear
            save_btn.Click.side_effect = None
            with patch("bill_sync_agent.collectors.wechat_bill_file_downloader._wait_file_stable", return_value=False):
                with self.assertRaises(_WechatNavigationInterrupted) as failure:
                    downloader._complete_save_dialog(auto, dlg, before_downloads={}, controlled_only=True)
            save_btn.Click.assert_called_once()
            self.assertEqual("WECHAT_FILE_SAVE_FAILED", failure.exception.code)

            state["value"] = expected_name
            edit_ctrl.HasKeyboardFocus = False
            save_btn.Click.reset_mock()
            self.assertIsNone(downloader._complete_save_dialog(
                auto, dlg, before_downloads={}, controlled_only=True,
            ))
            save_btn.Click.assert_not_called()

    def test_end_to_end_downloaded_wechat_xlsx_to_live_backend_ingest(self) -> None:
        """端到端联调：模拟下载落盘的微信 2026 XLSX -> 经设备令牌上传到后端 -> Worker 解析入账。"""
        tmp_db = Path(tempfile.mkdtemp(prefix="mbl_wx_e2e_")) / "e2e.db"
        os.environ["APP_ENV"] = "test"
        os.environ["DATABASE_URL"] = f"sqlite+pysqlite:///{tmp_db.as_posix()}"
        os.environ["SESSION_SECRET"] = "test-session-secret-not-for-production"
        os.environ["DATA_ENCRYPTION_KEY"] = "test-data-key-not-for-production"
        os.environ["COOKIE_SECURE"] = "0"

        from fastapi.testclient import TestClient  # noqa: PLC0415
        from app import models  # noqa: PLC0415
        from app.config import load_settings  # noqa: PLC0415
        from app.db import Base  # noqa: PLC0415
        from app.intelligence.fallback import FallbackIntelligence  # noqa: PLC0415
        from app.main import create_app  # noqa: PLC0415
        from app.security import hash_password  # noqa: PLC0415
        from app.services.worker import ImportWorker  # noqa: PLC0415

        test_app = create_app(load_settings())
        Base.metadata.create_all(test_app.state.engine)
        worker = ImportWorker(
            test_app.state.session_factory,
            FallbackIntelligence(),
            test_app.state.settings,
            worker_id="wx-e2e-worker",
        )

        db = test_app.state.session_factory()
        try:
            db.add(
                models.User(
                    id=str(uuid.uuid4()),
                    username="wx_e2e_user",
                    password_hash=hash_password("WxE2e@2026"),
                    is_active=True,
                )
            )
            db.commit()
        finally:
            db.close()

        client = TestClient(test_app)
        csrf = client.post(
            "/api/auth/login", json={"username": "wx_e2e_user", "password": "WxE2e@2026"}
        ).json()["csrf_token"]

        # 1) 生成设备令牌
        tok = client.post(
            "/api/sync/tokens",
            json={"name": "PC 微信 4.0 助手", "expires_in_days": 30},
            headers={"X-CSRF-Token": csrf},
        )
        self.assertEqual(201, tok.status_code, tok.text)
        bearer = tok.json()["plain_token"]

        # 2) Agent 将下载落盘的微信 XLSX 推给 /api/sync/agent/ingest/file
        ingest = client.post(
            "/api/sync/agent/ingest/file",
            data={"source": "wechat", "target_month": "2026-11", "auto_confirm": "true"},
            files={
                "file": (
                    "微信支付账单流水文件(20261102-20261202)_20261202151607.xlsx",
                    _sample_wechat_xlsx(),
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
            headers={
                "Authorization": f"Bearer {bearer}",
                "Idempotency-Key": f"wx-e2e-{uuid.uuid4().hex[:12]}",
            },
        )
        self.assertEqual(202, ingest.status_code, ingest.text)
        run_id = ingest.json()["run_id"]

        # 3) Worker 处理批次并触发自动入账/待核对
        self.assertTrue(worker.tick())
        run_info = client.get(
            f"/api/sync/agent/runs/{run_id}",
            headers={
                "Authorization": f"Bearer {bearer}",
                "Idempotency-Key": f"wx-e2e-{uuid.uuid4().hex[:12]}",
            },
        ).json()
        self.assertIn(run_info["status"], ("completed", "needs_review"), run_info)
        self.assertEqual(3, run_info["fetched_count"])


if __name__ == "__main__":
    unittest.main()
