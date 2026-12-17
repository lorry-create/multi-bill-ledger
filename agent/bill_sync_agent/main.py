"""bill-sync-agent 命令行与常驻托盘入口。"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import logging
import sys

from .api_client import SyncApiClient
from .collectors.wechat_pc_uia import WeChatPcUiaCollector
from .config import load_config, save_backend_url
from .credentials import load_token, save_token
from .parent_guard import start_parent_guard
from .scheduler import SyncEngine
from .tray import run_tray

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger("bill_sync_agent.main")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="multi-bill-ledger 本地桌面自动同步助手"
    )
    parser.add_argument("--backend-url", help="后端地址，例如 http://127.0.0.1:8000")
    parser.add_argument("--bind-token", help="绑定桌面同步令牌（存入 Windows 凭据管理器）")
    parser.add_argument(
        "--sync-now",
        choices=["alipay", "wechat"],
        help="立即执行一次指定平台同步并退出",
    )
    parser.add_argument("--month", help="目标月份 YYYY-MM（可选，支付宝默认上个月）")
    parser.add_argument(
        "--daemon",
        action="store_true",
        help="无托盘控制台常驻模式（适合后台服务或调试）",
    )
    parser.add_argument(
        "--test-wechat-uia",
        action="store_true",
        help="只读测试本机 PC 微信「微信支付」卡片解析并打印 JSON（不上传）",
    )
    parser.add_argument(
        "--scan-inbox-now",
        action="store_true",
        help="立即扫描收件箱、系统 Downloads 与 PC 微信文件接收目录中的官方账单并自动上传",
    )
    parser.add_argument(
        "--download-wechat-bill",
        action="store_true",
        help="自动操作本机 PC 微信点击「微信支付 → 账单流水文件 → 查看详情 → 保存」并上传归账",
    )
    parser.add_argument("--requested-only", action="store_true", help="只处理网页版发起的任务，不监控目录或执行定时同步")
    parser.add_argument("--check-direct", action="store_true", help="仅检查桌面依赖，不打开客户端、不读取个人资料")
    args = parser.parse_args(argv)

    if args.check_direct:
        from .desktop import browser_ready, windows_desktop_ready

        # 这里只检测组件并运行合成图像，不枚举窗口、不截屏、不碰凭据。
        missing = [name for name in ("playwright", "uiautomation", "comtypes", "PIL",
                                     "rapidocr_onnxruntime", "pyzipper", "openpyxl")
                   if importlib.util.find_spec(name) is None]
        print(f"DIRECT CHECK desktop_ready={windows_desktop_ready()} "
              f"browser_ready={browser_ready()} missing={missing}")
        if missing:
            return 1
        if sys.platform == "win32":
            from .wechat_supervisor import check_wechat_native

            failure = check_wechat_native()
            if failure:
                print(f"WECHAT NATIVE CHECK FAILED: {failure}", file=sys.stderr)
                return 1
            print("WECHAT NATIVE CHECK OK: UIA COM, RapidOCR synthetic image, parent pipe EOF")
        return 0
    if args.requested_only and not args.daemon:
        parser.error("--requested-only 需要 --daemon")

    if args.test_wechat_uia:
        collector = WeChatPcUiaCollector()
        print("PC 微信状态:", collector.check_online())
        result = collector.collect(target_month=args.month)
        if result.error_code:
            print(f"[FAIL] {result.error_code}: {result.error_message}", file=sys.stderr)
            return 1
        print(
            json.dumps(
                [rec.to_payload() for rec in result.records],
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    if args.bind_token:
        if args.backend_url:
            save_backend_url(args.backend_url)
        save_token(args.bind_token)
        print("[OK] 桌面同步令牌已安全写入系统凭据管理器")
        return 0

    config = load_config(backend_url=args.backend_url)
    # 网页托管进程不碰系统凭据；令牌不传给 Playwright 浏览器子进程。
    token = os.environ.pop("MBL_SYNC_TOKEN", None) if args.requested_only else load_token()
    if not token:
        print(
            "[ERROR] 未找到同步令牌。请先在网页端生成令牌后运行：\n"
            "  python -m bill_sync_agent.main --bind-token mbl_sync_xxx",
            file=sys.stderr,
        )
        return 2

    client = SyncApiClient(config.backend_url, token)
    engine = SyncEngine(config, client, requested_only=args.requested_only)
    try:
        if args.scan_inbox_now:
            count = engine._inbox.scan_once()
            print(json.dumps({"uploaded_bill_files": count}, ensure_ascii=False))
            return 0
        if args.download_wechat_bill:
            res = engine.run_wechat_bill_download_sync(target_month=args.month)
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0 if res.get("status") in {"completed", "needs_review"} else 1
        if args.sync_now == "alipay":
            res = engine.run_alipay_sync(target_month=args.month)
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0 if res.get("status") in {"completed", "needs_review"} else 1
        if args.sync_now == "wechat":
            res = engine.run_wechat_sync(target_month=args.month, trigger_type="manual")
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0 if res.get("status") in {"completed", "needs_review"} else 1

        if args.daemon:
            if args.requested_only:
                # Web 后端持有管道写端；终端意外关闭时也不留下孤立进程。
                start_parent_guard(engine.fatal_stop_event.set)
            engine.start()
            try:
                engine.fatal_stop_event.wait()
            except KeyboardInterrupt:
                pass
            finally:
                engine.stop()
            return 0

        run_tray(engine, config)
        return 0
    finally:
        client.close()


if __name__ == "__main__":
    raise SystemExit(main())
