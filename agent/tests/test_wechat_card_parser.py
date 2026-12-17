"""bill-sync-agent 单元测试：微信卡片解析、压缩包识别、本地指纹缓存与目录监听。"""

from __future__ import annotations

import sys
import tempfile
import unittest
import zipfile
from datetime import datetime
from pathlib import Path

AGENT_ROOT = Path(__file__).resolve().parents[1]
if str(AGENT_ROOT) not in sys.path:
    sys.path.insert(0, str(AGENT_ROOT))

from bill_sync_agent.collectors.inbox_watchdog import InboxWatcher  # noqa: E402
from bill_sync_agent.collectors.wechat_card_parser import (  # noqa: E402
    CST,
    parse_wechat_payment_card,
)
from bill_sync_agent.utils.archive import detect_bill_source, extract_bill_files  # noqa: E402
from bill_sync_agent.utils.fingerprint import LocalFingerprintStore  # noqa: E402


class WeChatCardParserTest(unittest.TestCase):
    def setUp(self) -> None:
        self.ref = datetime(2026, 11, 23, 18, 0, 0, tzinfo=CST)

    def test_parse_expense_card(self) -> None:
        card = """
        微信支付凭证
        付款金额
        ￥38.50
        收款方 星巴克中国
        支付方式 招商银行信用卡(1234)
        2026-11-23 12:05:11
        """
        rec = parse_wechat_payment_card(card, reference_time=self.ref)
        self.assertIsNotNone(rec)
        assert rec is not None
        self.assertEqual("expense", rec.flow_type)
        self.assertEqual(3850, rec.amount_fen)
        self.assertEqual("星巴克中国", rec.merchant)
        self.assertIn("招商银行信用卡", rec.description)
        self.assertEqual(2026, rec.occurred_at.year)
        self.assertEqual(12, rec.occurred_at.hour)

    def test_parse_income_card(self) -> None:
        card = """
        二维码收款到账通知
        收款金额 ¥1,200.00
        付款方 李四
        11月22日 09:15
        """
        rec = parse_wechat_payment_card(card, reference_time=self.ref)
        self.assertIsNotNone(rec)
        assert rec is not None
        self.assertEqual("income", rec.flow_type)
        self.assertEqual(120000, rec.amount_fen)
        self.assertEqual("李四", rec.merchant)
        self.assertEqual(11, rec.occurred_at.month)
        self.assertEqual(22, rec.occurred_at.day)

    def test_parse_refund_card(self) -> None:
        card = """
        退款到账通知
        退款金额 ￥56.80
        退款商户 美团外卖
        退款方式 退回零钱
        """
        rec = parse_wechat_payment_card(card, reference_time=self.ref)
        self.assertIsNotNone(rec)
        assert rec is not None
        self.assertEqual("refund", rec.flow_type)
        self.assertEqual(5680, rec.amount_fen)
        self.assertEqual("美团外卖", rec.merchant)

    def test_ignore_non_bill_notifications(self) -> None:
        pwd_msg = "微信支付账单下载\n你的账单文件解压密码为 123456，请妥善保管"
        self.assertIsNone(parse_wechat_payment_card(pwd_msg, reference_time=self.ref))

        summary_msg = "记账日报\n昨日共消费 ￥128.00"
        self.assertIsNone(parse_wechat_payment_card(summary_msg, reference_time=self.ref))

    def test_cross_year_month_day_adjustment(self) -> None:
        jan_ref = datetime(2027, 1, 2, 10, 0, 0, tzinfo=CST)
        card = "微信支付凭证\n￥19.90\n收款方 便利蜂\n12月31日 23:40"
        rec = parse_wechat_payment_card(card, reference_time=jan_ref)
        self.assertIsNotNone(rec)
        assert rec is not None
        self.assertEqual(2026, rec.occurred_at.year)
        self.assertEqual(12, rec.occurred_at.month)


class ArchiveAndInboxTest(unittest.TestCase):
    def test_extract_zip_and_detect_source(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            zpath = root / "alipay_202610.zip"
            with zipfile.ZipFile(zpath, "w") as zf:
                zf.writestr(
                    "alipay_record_202610.csv",
                    "支付宝交易记录明细查询\n交易号,商品说明,收/支,金额\n".encode("utf-8-sig"),
                )
            extracted = extract_bill_files(zpath, root / "out")
            self.assertEqual(1, len(extracted))
            self.assertEqual("alipay", detect_bill_source(extracted[0]))

    def test_inbox_watcher_scans_once_and_dedupes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inbox = root / "inbox"
            inbox.mkdir()
            (inbox / "wechat_202611.csv").write_text(
                "微信支付账单明细\n交易时间,交易类型,交易对方,商品,收/支,金额(元)\n",
                encoding="utf-8-sig",
            )
            store = LocalFingerprintStore(root / "state.db")
            captured: list[tuple[str, str]] = []
            watcher = InboxWatcher(
                inbox,
                store,
                on_bill_file=lambda src, p: captured.append((src, p.name)),
            )
            self.assertEqual(1, watcher.scan_once())
            self.assertEqual([("wechat", "wechat_202611.csv")], captured)
            # 第二次扫描应跳过已处理文件
            self.assertEqual(0, watcher.scan_once())


if __name__ == "__main__":
    unittest.main()
