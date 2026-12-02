"""T05 定期提醒与信用卡账单模板测试。

运行（在 backend/ 目录）：
    python -m unittest tests.test_t05_reminders -v
"""

from __future__ import annotations

import os
import tempfile
import unittest
import uuid
from datetime import datetime
from pathlib import Path

_TMP_DIR = tempfile.mkdtemp(prefix="mbl_t05_test_")
os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault(
    "DATABASE_URL", f"sqlite+pysqlite:///{Path(_TMP_DIR, 't05.db').as_posix()}"
)
os.environ.setdefault("SESSION_SECRET", "test-session-secret-not-for-production")
os.environ.setdefault("DATA_ENCRYPTION_KEY", "test-data-key-not-for-production")
os.environ.setdefault("COOKIE_SECURE", "0")

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app import models  # noqa: E402
from app.contracts import FlowType  # noqa: E402
from app.crypto import encrypt_json  # noqa: E402
from app.db import Base  # noqa: E402
from app.intelligence.bank_parser import parse_bank_rows  # noqa: E402
from app.main import app  # noqa: E402
from app.security import hash_password  # noqa: E402
from app.services.dedupe import month_index  # noqa: E402

PASSWORD = "Reminder@2026"


def _key() -> str:
    return app.state.settings.data_encryption_key


def _make_user(username: str) -> str:
    db = app.state.session_factory()
    try:
        existing = db.scalar(select(models.User).where(models.User.username == username))
        if existing is not None:
            return existing.id
        uid = str(uuid.uuid4())
        db.add(
            models.User(
                id=uid,
                username=username,
                password_hash=hash_password(PASSWORD),
                is_active=True,
            )
        )
        db.commit()
        return uid
    finally:
        db.close()


class CreditCardParserTest(unittest.TestCase):
    """T05 信用卡账单适配：正数为消费、负数为退款或还款。"""

    def test_credit_card_signed_amount_inversion(self) -> None:
        rows = [
            ["招商银行信用卡本期账单消费明细", "", "", "", ""],
            ["交易日", "记账日", "交易摘要", "人民币金额", "卡号末四位"],
            ["2026-11-05", "2026-11-06", "星巴克上海门店", "42.50", "6619"],
            ["2026-11-08", "2026-11-09", "优衣库消费退款", "-199.00", "6619"],
            ["2026-11-15", "2026-11-15", "自动还款入账", "-2000.00", "6619"],
        ]
        result = parse_bank_rows(rows)
        self.assertEqual(3, len(result.rows), result.issues)
        by_merchant = {r.merchant: r for r in result.rows}

        coffee = by_merchant["星巴克上海门店"]
        self.assertEqual(4250, coffee.amount_fen)
        self.assertEqual(FlowType.expense, coffee.flow_type)
        self.assertEqual("date", coffee.time_precision)

        refund = by_merchant["优衣库消费退款"]
        self.assertEqual(19900, refund.amount_fen)
        self.assertEqual(FlowType.refund, refund.flow_type)

        repay = by_merchant["自动还款入账"]
        self.assertEqual(200000, repay.amount_fen)
        self.assertEqual(FlowType.repayment, repay.flow_type)


class MonthlyRemindersApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        Base.metadata.create_all(app.state.engine)

    def setUp(self) -> None:
        self.username = f"rem_{uuid.uuid4().hex[:10]}"
        self.user_id = _make_user(self.username)
        self.client = TestClient(app)
        self.client.__enter__()
        resp = self.client.post(
            "/api/auth/login", json={"username": self.username, "password": PASSWORD}
        )
        self.assertEqual(200, resp.status_code, resp.text)
        self.csrf = resp.json()["csrf_token"]

    def tearDown(self) -> None:
        self.client.__exit__(None, None, None)

    def _insert_txn(
        self,
        *,
        source: str,
        occurred_at: str,
        amount_fen: int,
        category: str = "dining",
        account_id: str | None = None,
    ) -> str:
        tid = str(uuid.uuid4())
        payload = {
            "source_transaction_id": f"R-{uuid.uuid4().hex[:8]}",
            "occurred_at": occurred_at,
            "amount_fen": amount_fen,
            "currency": "CNY",
            "flow_type": "expense",
            "merchant": "测试商户",
            "description": "",
            "category": category,
            "classification_source": "general_rule",
            "classification_reason": "测试",
            "ingestion_method": "file",
        }
        db = app.state.session_factory()
        try:
            db.add(
                models.Transaction(
                    id=tid,
                    user_id=self.user_id,
                    account_id=account_id,
                    version=1,
                    month_index=month_index(datetime.fromisoformat(occurred_at)),
                    source=source,
                    flow_type="expense",
                    category=category,
                    status="confirmed",
                    dedupe_digest=uuid.uuid4().hex,
                    encrypted_payload=encrypt_json(_key(), payload),
                )
            )
            db.commit()
        finally:
            db.close()
        return tid

    def test_monthly_reminders_coverage_and_config_lifecycle(self) -> None:
        # 1) 创建一张信用卡账户
        acc = self.client.post(
            "/api/accounts",
            json={
                "bank_code": "cmb",
                "alias": "招行信用卡",
                "card_last4": "6619",
                "account_type": "credit",
            },
            headers={"X-CSRF-Token": self.csrf},
        )
        self.assertEqual(201, acc.status_code, acc.text)
        acc_id = acc.json()["id"]

        # 2) 未导入任何账单时：应提示微信、支付宝和招行信用卡 3 项缺失
        res0 = self.client.get("/api/reminders/monthly", params={"month": "2026-11"})
        self.assertEqual(200, res0.status_code, res0.text)
        body0 = res0.json()
        self.assertEqual("2026-11", body0["target_month"])
        self.assertFalse(body0["all_complete"])
        self.assertEqual(3, len(body0["coverage"]))
        self.assertTrue(all(c["status"] == "missing" for c in body0["coverage"]))

        # 3) 导入微信（待分类）、支付宝、招行信用卡后：缺失清零，仅剩待分类提醒
        self._insert_txn(
            source="wechat",
            occurred_at="2026-11-05T10:00:00+08:00",
            amount_fen=2000,
            category="pending",
        )
        self._insert_txn(
            source="alipay",
            occurred_at="2026-11-06T10:00:00+08:00",
            amount_fen=3000,
            category="shopping",
        )
        self._insert_txn(
            source="bank",
            occurred_at="2026-11-07T10:00:00+08:00",
            amount_fen=4250,
            category="dining",
            account_id=acc_id,
        )

        res1 = self.client.get("/api/reminders/monthly", params={"month": "2026-11"}).json()
        self.assertTrue(all(c["status"] == "complete" for c in res1["coverage"]))
        self.assertEqual(1, res1["uncategorized_count"])
        self.assertEqual(["uncategorized_txns"], [i["kind"] for i in res1["items"]])

        # 4) 更新提醒配置：调整提醒日并忽略 2026-11，校验 CSRF 与非法月份拦截
        bad_csrf = self.client.put(
            "/api/reminders/config",
            json={"day_of_month": 8},
            headers={"X-CSRF-Token": "wrong"},
        )
        self.assertEqual(403, bad_csrf.status_code)

        bad_month = self.client.put(
            "/api/reminders/config",
            json={"dismissed_month": "2026-13"},
            headers={"X-CSRF-Token": self.csrf},
        )
        self.assertEqual(422, bad_month.status_code)

        cfg = self.client.put(
            "/api/reminders/config",
            json={"day_of_month": 8, "dismissed_month": "2026-11"},
            headers={"X-CSRF-Token": self.csrf},
        )
        self.assertEqual(200, cfg.status_code, cfg.text)
        self.assertEqual(8, cfg.json()["day_of_month"])
        self.assertEqual("2026-11", cfg.json()["dismissed_month"])

        res2 = self.client.get("/api/reminders/monthly", params={"month": "2026-11"}).json()
        self.assertTrue(res2["dismissed"])


if __name__ == "__main__":
    unittest.main()
