"""Windows 桌面通知封装（优先使用 winotify，未安装时优雅降级到日志输出）。"""

from __future__ import annotations

import logging

logger = logging.getLogger("bill_sync_agent.notifier")

APP_ID = "multi-bill-ledger 自动同步"


def notify(title: str, message: str, *, launch_url: str | None = None) -> None:
    logger.info("[通知] %s - %s", title, message)
    try:
        from winotify import Notification  # noqa: PLC0415

        toast = Notification(app_id=APP_ID, title=title, msg=message)
        if launch_url:
            toast.add_actions(label="打开账本查看", launch=launch_url)
        toast.show()
    except Exception:
        # 非 Windows 或未安装 winotify 时不影响主流程
        pass
