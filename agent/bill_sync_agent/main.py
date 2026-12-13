"""bill-sync-agent 命令行与常驻托盘入口。"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import threading

from .api_client import SyncApiClient
from .collectors.wechat_pc_uia import WeChatPcUiaCollector
from .config import load_config, save_backend_url
from .credentials import load_token, save_token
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
    args = parser.parse_args(argv)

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
    token = load_token()
    if not token:
        print(
            "[ERROR] 未找到同步令牌。请先在网页端生成令牌后运行：\n"
            "  python -m bill_sync_agent.main --bind-token mbl_sync_xxx",
            file=sys.stderr,
        )
        return 2

    client = SyncApiClient(config.backend_url, token)
    engine = SyncEngine(config, client)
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
