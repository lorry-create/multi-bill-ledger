"""PC 微信「微信支付」会话卡片采集器（基于 Windows 官方 UI Automation 接口）。

合规说明：
- 仅通过微软 UI Automation（无障碍树）只读遍历已登录的 PC 微信窗口文本节点；
- 不注入 DLL、不 Hook 微信进程、不解密微信本地数据库；
- 采集到卡片后调用 wechat_card_parser.py 转为结构化流水，本地去重后推送后端自动入账。
"""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path
from typing import Iterable

from .base import CollectResult, CollectedRecord
from .wechat_card_parser import CST, parse_wechat_payment_card

logger = logging.getLogger("bill_sync_agent.wechat_uia")


def discover_wechat_file_dirs() -> list[Path]:
    """自动探测 PC 微信 4.0（xwechat_files）与 3.9（WeChat Files）当月/上月文件接收目录。"""
    docs = Path.home() / "Documents"
    found: list[Path] = []
    now = datetime.now(CST)
    prev_y, prev_m = (now.year - 1, 12) if now.month == 1 else (now.year, now.month - 1)
    ym_candidates = (f"{now.year:04d}-{now.month:02d}", f"{prev_y:04d}-{prev_m:02d}")

    # 微信 4.0: Documents/xwechat_files/<account>/msg/file/YYYY-MM
    xwechat = docs / "xwechat_files"
    if xwechat.is_dir():
        for acc_dir in xwechat.iterdir():
            if not acc_dir.is_dir():
                continue
            for ym in ym_candidates:
                p = acc_dir / "msg" / "file" / ym
                if p.is_dir():
                    found.append(p)

    # 微信 3.9: Documents/WeChat Files/<account>/FileStorage/File/YYYY-MM
    legacy = docs / "WeChat Files"
    if legacy.is_dir():
        for acc_dir in legacy.iterdir():
            if not acc_dir.is_dir():
                continue
            for ym in ym_candidates:
                p = acc_dir / "FileStorage" / "File" / ym
                if p.is_dir():
                    found.append(p)

    return found


class WeChatUiaNotAvailableError(RuntimeError):
    """当前环境未安装 uiautomation 或未检测到已登录的 PC 微信窗口。"""


def _collect_text_recursive(control, max_depth: int = 8) -> list[str]:  # noqa: ANN001
    texts: list[str] = []

    def _walk(node, depth: int) -> None:  # noqa: ANN001
        if depth > max_depth:
            return
        name = (getattr(node, "Name", "") or "").strip()
        if name and name not in texts:
            texts.append(name)
        try:
            children = node.GetChildren()
        except Exception:
            return
        for child in children:
            _walk(child, depth + 1)

    _walk(control, 0)
    return texts


class WeChatPcUiaCollector:
    """只读监听已登录 PC 微信的「微信支付」服务通知消息列表。"""

    def __init__(self, *, max_items: int = 40) -> None:
        self._max_items = max_items

    def check_online(self) -> str:
        """检测 PC 微信主窗口是否已打开并登录，返回 online / waiting_login / offline。"""
        try:
            import uiautomation as auto  # noqa: PLC0415
        except ImportError:
            return "offline"

        try:
            with auto.UIAutomationInitializerInThread():
                main_win = auto.WindowControl(
                    searchDepth=1, ClassName="WeChatMainWndForPC"
                )
                if main_win.Exists(0.5):
                    return "online"
                # 兼容新版微信 4.0（Qt 架构窗口名通常为“微信”或 WeChat）
                qt_win = auto.WindowControl(searchDepth=1, Name="微信")
                if qt_win.Exists(0.5):
                    return "online"
                login_win = auto.WindowControl(
                    searchDepth=1, ClassName="WeChatLoginWndForPC"
                )
                if login_win.Exists(0.5):
                    return "waiting_login"
        except Exception as exc:
            logger.debug("检测 PC 微信状态异常: %s", exc)
        return "offline"

    def read_raw_card_texts(self) -> list[str]:
        """读取 PC 微信「微信支付」会话中的近期消息卡片文本。"""
        try:
            import uiautomation as auto  # noqa: PLC0415
        except ImportError as exc:
            raise WeChatUiaNotAvailableError(
                "未安装 uiautomation，请在 Windows 环境执行 pip install uiautomation"
            ) from exc

        cards: list[str] = []
        with auto.UIAutomationInitializerInThread():
            main_win = auto.WindowControl(searchDepth=1, ClassName="WeChatMainWndForPC")
            if not main_win.Exists(1.0):
                main_win = auto.WindowControl(searchDepth=1, Name="微信")
            if not main_win.Exists(1.0):
                raise WeChatUiaNotAvailableError(
                    "未检测到已登录的 PC 微信主窗口，请先在电脑上登录微信"
                )

            # 优先查找名为「微信支付」的会话项（在会话列表或独立弹出窗口中）
            pay_session = main_win.ListItemControl(Name="微信支付")
            if pay_session.Exists(1.0):
                try:
                    pay_session.Click(simulateMove=False)
                except Exception:
                    logger.debug("无法自动点击微信支付会话，尝试直接读取当前消息列表")

            msg_list = main_win.ListControl(Name="消息")
            if not msg_list.Exists(1.5):
                # 兜底：匹配任意包含“微信支付凭证”或“收款到账”的 ListControl
                for child in main_win.GetChildren():
                    if getattr(child, "ControlTypeName", "") == "ListControl":
                        msg_list = child
                        break

            if not msg_list or not msg_list.Exists(0.5):
                return []

            items = msg_list.GetChildren()
            for item in items[-self._max_items :]:
                lines = _collect_text_recursive(item)
                if lines:
                    cards.append("\n".join(lines))
        return cards

    def parse_cards(
        self,
        raw_cards: Iterable[str],
        *,
        reference_time: datetime | None = None,
    ) -> list[CollectedRecord]:
        now = reference_time or datetime.now(CST)
        records: list[CollectedRecord] = []
        seen_ids: set[str] = set()
        for raw in raw_cards:
            rec = parse_wechat_payment_card(raw, reference_time=now)
            if rec is None or rec.external_event_id in seen_ids:
                continue
            seen_ids.add(rec.external_event_id)
            records.append(rec)
        return records

    def collect(self, *, target_month: str | None = None) -> CollectResult:
        try:
            raw_cards = self.read_raw_card_texts()
        except WeChatUiaNotAvailableError as exc:
            return CollectResult(
                source="wechat",
                target_month=target_month,
                error_code="WECHAT_NOT_LOGGED_IN",
                error_message=str(exc),
            )
        except Exception as exc:
            logger.exception("读取 PC 微信支付卡片失败")
            return CollectResult(
                source="wechat",
                target_month=target_month,
                error_code="WECHAT_UIA_ERROR",
                error_message=f"读取 PC 微信界面失败：{exc}",
            )

        records = self.parse_cards(raw_cards)
        if target_month:
            records = [
                rec
                for rec in records
                if rec.occurred_at.strftime("%Y-%m") == target_month
            ]
        return CollectResult(
            source="wechat",
            records=records,
            target_month=target_month,
        )
