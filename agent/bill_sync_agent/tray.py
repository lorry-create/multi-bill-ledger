"""Windows 系统托盘图标封装（未安装 pystray/pillow 时自动降级为控制台常驻）。"""

from __future__ import annotations

import logging
import threading
import webbrowser

from .config import AgentConfig
from .scheduler import SyncEngine

logger = logging.getLogger("bill_sync_agent.tray")


def _build_icon_image():
    from PIL import Image, ImageDraw  # noqa: PLC0415

    img = Image.new("RGBA", (64, 64), (24, 98, 72, 255))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((8, 8, 56, 56), radius=12, fill=(32, 138, 102, 255))
    draw.rectangle((18, 22, 46, 28), fill=(255, 255, 255, 255))
    draw.rectangle((18, 34, 38, 40), fill=(255, 255, 255, 220))
    return img


def run_tray(engine: SyncEngine, config: AgentConfig) -> None:
    try:
        import pystray  # noqa: PLC0415
        from pystray import MenuItem as Item  # noqa: PLC0415
    except ImportError:
        logger.info("未安装 pystray，改为控制台常驻运行（按 Ctrl+C 退出）")
        engine.start()
        try:
            threading.Event().wait()
        except KeyboardInterrupt:
            pass
        finally:
            engine.stop()
        return

    def _run_async(fn) -> None:  # noqa: ANN001
        threading.Thread(target=fn, daemon=True).start()

    def _on_exit(icon, _item) -> None:  # noqa: ANN001
        engine.stop()
        icon.stop()

    menu = pystray.Menu(
        Item("立即同步支付宝上月账单", lambda: _run_async(engine.run_alipay_sync)),
        Item("立即同步 PC 微信支付卡片", lambda: _run_async(engine.run_wechat_sync)),
        Item("打开账本网页", lambda: webbrowser.open(config.web_url)),
        Item("退出自动同步", _on_exit),
    )

    engine.start()
    icon = pystray.Icon(
        "multi-bill-ledger-sync",
        _build_icon_image(),
        "multi-bill-ledger 自动同步助手",
        menu,
    )
    try:
        icon.run()
    finally:
        engine.stop()
