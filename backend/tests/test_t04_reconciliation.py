"""T04 跨来源待对账（规则召回 + DeepSeek 语义复核 + 月报/预算/导出联动）测试。

运行（在 backend/ 目录）：
    python -m unittest tests.test_t04_reconciliation -v
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
import uuid
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

_TMP_DIR = tempfile.mkdtemp(prefix="mbl_reconcile_test_")
os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault(
    "DATABASE_URL", f"sqlite+pysqlite:///{Path(_TMP_DIR, 'reconcile.db').as_posix()}"
)
os.environ.setdefault("SESSION_SECRET", "test-session-secret-not-for-production")
os.environ.setdefault("DATA_ENCRYPTION_KEY", "test-data-key-not-for-production")
os.environ.setdefault("COOKIE_SECURE", "0")

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app import models  # noqa: E402
from app.crypto import encrypt_json  # noqa: E402
from app.db import Base  # noqa: E402
from app.intelligence.reconciler import (  # noqa: E402
    ReconciliationCandidate,
    TxnView,
    find_reconciliation_candidates,
    verify_candidates_with_deepseek,
)
from app.main import app  # noqa: E402
from app.security import hash_password  # noqa: E402
from app.services.dedupe import month_index  # noqa: E402

PASSWORD = "Reconcile@2026"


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


class ReconcilerUnitTest(unittest.TestCase):
    """纯算法与 DeepSeek 脱敏复核单元测试。"""

    def _view(
        self,
        *,
        txn_id: str,
        source: str,
        occurred_at: str,
        amount_fen: int,
        flow_type: str = "expense",
        merchant: str = "瑞幸咖啡",
        description: str = "",
        time_precision: str = "datetime",
        account_id: str | None = None,
        account_type: str | None = None,
    ) -> TxnView:
        dt = datetime.fromisoformat(occurred_at)
        return TxnView(
            id=txn_id,
            source=source,
            account_id=account_id,
            account_label="平安储蓄卡 · 8842" if source == "bank" else None,
            account_type=account_type,
            occurred_at=dt,
            occurred_at_str=occurred_at,
            time_precision=time_precision,
            amount_fen=amount_fen,
            currency="CNY",
            flow_type=flow_type,
            merchant=merchant,
            description=description,
            category="dining",
            month_index=occurred_at[:7],
        )

    def test_r2_near_amount_is_never_merged(self) -> None:
        """R2：金额接近（差 1 分）绝不生成候选。"""
        txns = [
            self._view(
                txn_id="t1",
                source="wechat",
                occurred_at="2026-11-10T12:00:00+08:00",
                amount_fen=3500,
                merchant="星巴克",
            ),
            self._view(
                txn_id="t2",
                source="bank",
                occurred_at="2026-11-10T12:01:00+08:00",
                amount_fen=3501,
                merchant="财付通快捷支付",
                account_id="acc-1",
            ),
        ]
        self.assertEqual([], find_reconciliation_candidates(txns))

    def test_date_precision_matches_next_day_posting(self) -> None:
        """银行卡仅含日期精度（date）时，能匹配前一晚 23:55 的微信消费。"""
        txns = [
            self._view(
                txn_id="t1",
                source="wechat",
                occurred_at="2026-11-10T23:55:00+08:00",
                amount_fen=4200,
                merchant="美团外卖",
            ),
            self._view(
                txn_id="t2",
                source="bank",
                occurred_at="2026-11-11T00:00:00+08:00",
                time_precision="date",
                amount_fen=4200,
                merchant="财付通-消费",
                account_id="acc-1",
            ),
        ]
        cands = find_reconciliation_candidates(txns)
        self.assertEqual(1, len(cands))
        self.assertEqual("r1_same_expense", cands[0].relation_type)
        self.assertEqual("t1", cands[0].primary.id)
        self.assertEqual("t2", cands[0].secondary.id)

    def test_deepseek_verification_desensitizes_and_handles_verdicts(self) -> None:
        """DeepSeek 语义复核：严格脱敏、支持确认与 unrelated 提示、异常自动降级。"""
        txns = [
            self._view(
                txn_id="t1",
                source="wechat",
                occurred_at="2026-11-12T09:10:00+08:00",
                amount_fen=1800,
                merchant="瑞幸咖啡",
            ),
            self._view(
                txn_id="t2",
                source="bank",
                occurred_at="2026-11-12T09:11:30+08:00",
                amount_fen=1800,
                merchant="网联清算-财付通",
                account_id="acc-1",
            ),
        ]
        cands = find_reconciliation_candidates(txns)
        self.assertEqual(1, len(cands))

        captured_payloads: list[dict] = []

        def fake_transport(_url, _headers, payload, _timeout):
            captured_payloads.append(payload)
            return 200, {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "results": [
                                        {
                                            "candidate_id": "0",
                                            "verdict": "r1_same_expense",
                                            "confidence": 96,
                                            "reason": "微信消费后90秒内银行卡通过财付通同额扣款，确认为同笔消费。",
                                        }
                                    ]
                                },
                                ensure_ascii=False,
                            )
                        }
                    }
                ]
            }

        evaluated, fallback = verify_candidates_with_deepseek(
            cands, api_key="sk-test", transport=fake_transport
        )
        self.assertEqual(1, evaluated)
        self.assertIsNone(fallback)
        self.assertEqual("deepseek", cands[0].match_source)
        self.assertEqual(96, cands[0].confidence)
        self.assertIn("财付通同额扣款", cands[0].reason)

        # 验证脱敏：发送给大模型的载荷绝不包含交易 ID 或账号 ID
        sent_text = json.dumps(captured_payloads[0], ensure_ascii=False)
        self.assertNotIn("acc-1", sent_text)
        self.assertNotIn("source_transaction_id", sent_text)

        # 超时降级测试：绝不伪造 deepseek
        cands2 = find_reconciliation_candidates(txns)

        def timeout_transport(_url, _headers, _payload, _timeout):
            raise TimeoutError("mock timeout")

        ev2, fb2 = verify_candidates_with_deepseek(
            cands2, api_key="sk-test", transport=timeout_transport
        )
        self.assertEqual(0, ev2)
        self.assertIsNotNone(fb2)
        self.assertEqual("rule", cands2[0].match_source)


class ReconciliationApiTest(unittest.TestCase):
    """端到端对账 API 与月报/预算/流水/导出联动测试。"""

    @classmethod
    def setUpClass(cls) -> None:
        Base.metadata.create_all(app.state.engine)

    def setUp(self) -> None:
        self.username = f"rec_{uuid.uuid4().hex[:10]}"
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

    def _create_account(self, bank_code: str, alias: str, account_type: str = "debit") -> str:
        res = self.client.post(
            "/api/accounts",
            json={
                "bank_code": bank_code,
                "alias": alias,
                "card_last4": "8842" if account_type == "debit" else "6619",
                "account_type": account_type,
            },
            headers={"X-CSRF-Token": self.csrf},
        )
        self.assertEqual(201, res.status_code, res.text)
        return res.json()["id"]

    def _insert_txn(
        self,
        *,
        source: str,
        occurred_at: str,
        amount_fen: int,
        flow_type: str = "expense",
        category: str = "dining",
        merchant: str = "测试商户",
        description: str = "",
        account_id: str | None = None,
        time_precision: str | None = None,
        user_id: str | None = None,
    ) -> str:
        tid = str(uuid.uuid4())
        payload: dict = {
            "source_transaction_id": f"TX-{uuid.uuid4().hex[:10]}",
            "occurred_at": occurred_at,
            "amount_fen": amount_fen,
            "currency": "CNY",
            "flow_type": flow_type,
            "merchant": merchant,
            "description": description,
            "category": category,
            "classification_source": "general_rule",
            "classification_reason": "测试数据",
            "ingestion_method": "file",
        }
        if time_precision:
            payload["time_precision"] = time_precision
        db = app.state.session_factory()
        try:
            db.add(
                models.Transaction(
                    id=tid,
                    user_id=user_id or self.user_id,
                    account_id=account_id,
                    version=1,
                    month_index=month_index(datetime.fromisoformat(occurred_at)),
                    source=source,
                    flow_type=flow_type,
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

    def test_r1_confirm_recalculates_report_budget_csv_and_revert_restores(self) -> None:
        """R1 闭环：确认后月报/预算仅计一次、CSV 标注对账状态且支持口径筛选、撤销立即恢复。"""
        acc_id = self._create_account("pingan", "平安工资卡")
        # 微信餐饮消费 38.00 + 银行卡财付通扣款 38.00 + 银行卡独立直消 50.00（R2）
        wx_id = self._insert_txn(
            source="wechat",
            occurred_at="2026-11-08T12:05:00+08:00",
            amount_fen=3800,
            category="dining",
            merchant="喜茶门店",
        )
        bank_dup_id = self._insert_txn(
            source="bank",
            occurred_at="2026-11-08T12:06:10+08:00",
            amount_fen=3800,
            category="other",
            merchant="财付通快捷支付",
            description="消费扣款",
            account_id=acc_id,
        )
        self._insert_txn(
            source="bank",
            occurred_at="2026-11-09T18:00:00+08:00",
            amount_fen=5000,
            category="shopping",
            merchant="盒马鲜生POS",
            account_id=acc_id,
        )
        # 设置餐饮预算 100.00
        bud = self.client.put(
            "/api/budgets",
            json={"month": "2026-11", "category": "dining", "amount_fen": 10000},
            headers={"X-CSRF-Token": self.csrf},
        )
        self.assertEqual(200, bud.status_code, bud.text)

        # 确认前月报：毛支出 = 3800 + 3800 + 5000 = 12600
        before_rep = self.client.get("/api/reports/monthly", params={"month": "2026-11"}).json()
        self.assertEqual(12600, before_rep["totals"]["gross_expense_fen"])

        # 扫描待对账（关闭外部 AI 以走规则路径）
        scan = self.client.post(
            "/api/reconciliations/scan",
            json={"month": "2026-11", "use_ai": False},
            headers={"X-CSRF-Token": self.csrf},
        )
        self.assertEqual(200, scan.status_code, scan.text)
        body = scan.json()
        self.assertEqual(1, body["created_candidates"])
        self.assertEqual(1, len(body["items"]))
        item = body["items"][0]
        self.assertEqual("r1_same_expense", item["relation_type"])
        self.assertEqual(wx_id, item["primary_txn"]["id"])
        self.assertEqual(bank_dup_id, item["secondary_txn"]["id"])

        # 确认关联
        confirmed = self.client.post(
            f"/api/reconciliations/{item['id']}/decision",
            json={"action": "confirm", "expected_version": item["version"]},
            headers={"X-CSRF-Token": self.csrf},
        )
        self.assertEqual(200, confirmed.status_code, confirmed.text)
        c_item = confirmed.json()
        self.assertEqual("confirmed", c_item["status"])
        self.assertEqual([bank_dup_id], c_item["excluded_txn_ids"])

        # 确认后月报：毛支出 = 3800（微信餐饮）+ 5000（银行直消）= 8800；餐饮预算占用 3800
        after_rep = self.client.get("/api/reports/monthly", params={"month": "2026-11"}).json()
        self.assertEqual(8800, after_rep["totals"]["gross_expense_fen"])
        self.assertEqual(8800, after_rep["totals"]["net_expense_fen"])
        dining_budget = next(b for b in after_rep["budgets"] if b["category"] == "dining")
        self.assertEqual(3800, dining_budget["spent_fen"])

        # 流水列表：默认 3 条（含对账标签），exclude_reconciled=true 时仅 2 条
        all_list = self.client.get("/api/transactions").json()
        self.assertEqual(3, all_list["total"])
        by_id = {t["id"]: t for t in all_list["items"]}
        self.assertEqual("r1_primary", by_id[wx_id]["reconciliation_status"])
        self.assertFalse(by_id[wx_id]["excluded_from_stats"])
        self.assertEqual("r1_excluded", by_id[bank_dup_id]["reconciliation_status"])
        self.assertTrue(by_id[bank_dup_id]["excluded_from_stats"])

        stat_list = self.client.get(
            "/api/transactions", params={"exclude_reconciled": "true"}
        ).json()
        self.assertEqual(2, stat_list["total"])
        self.assertNotIn(bank_dup_id, [t["id"] for t in stat_list["items"]])

        # CSV 导出：默认 3 行并带 reconciliation_status 列；exclude_reconciled=true 时 2 行
        csv_all = self.client.get("/api/exports/transactions.csv").content.decode("utf-8-sig")
        lines_all = csv_all.strip().split("\r\n")
        self.assertEqual(4, len(lines_all))
        self.assertIn("reconciliation_status", lines_all[0])
        self.assertIn("r1_excluded", csv_all)

        csv_stat = self.client.get(
            "/api/exports/transactions.csv", params={"exclude_reconciled": "true"}
        ).content.decode("utf-8-sig")
        self.assertEqual(3, len(csv_stat.strip().split("\r\n")))

        # 乐观锁校验：用旧 version 操作必须 409
        stale = self.client.post(
            f"/api/reconciliations/{item['id']}/decision",
            json={"action": "revert", "expected_version": 1},
            headers={"X-CSRF-Token": self.csrf},
        )
        self.assertEqual(409, stale.status_code, stale.text)

        # 撤销关联：月报立刻还原回 12600
        reverted = self.client.post(
            f"/api/reconciliations/{item['id']}/decision",
            json={"action": "revert", "expected_version": c_item["version"], "note": "核对有误撤销"},
            headers={"X-CSRF-Token": self.csrf},
        )
        self.assertEqual(200, reverted.status_code, reverted.text)
        restored_rep = self.client.get("/api/reports/monthly", params={"month": "2026-11"}).json()
        self.assertEqual(12600, restored_rep["totals"]["gross_expense_fen"])

        # 审计日志保留完整轨迹（created -> confirmed -> reverted）
        audits = self.client.get(f"/api/reconciliations/{item['id']}/audits").json()
        actions = [a["action"] for a in audits]
        self.assertEqual(["reverted", "confirmed", "created"], actions)
        self.assertEqual("核对有误撤销", audits[0]["note"])

    def test_r3_internal_transfer_and_r4_cross_month_refund(self) -> None:
        """R3 内部转账/还款双方不计收支；R4 跨来源退款仅平台冲减，银行入账不计收入。"""
        debit_id = self._create_account("ccb", "建行储蓄卡", "debit")
        credit_id = self._create_account("cmb", "招行信用卡", "credit")

        # R3：储蓄卡还信用卡 5000.00
        self._insert_txn(
            source="bank",
            occurred_at="2026-11-15T10:00:00+08:00",
            amount_fen=500000,
            flow_type="expense",
            category="other",
            merchant="招行信用卡还款",
            account_id=debit_id,
        )
        self._insert_txn(
            source="bank",
            occurred_at="2026-11-15T10:02:00+08:00",
            amount_fen=500000,
            flow_type="income",
            category="other",
            merchant="手机银行还款入账",
            account_id=credit_id,
        )

        # R4：10 月买衣服 200.00，11 月退货：微信退款 200.00 + 银行卡退回入账 200.00
        self._insert_txn(
            source="wechat",
            occurred_at="2026-10-28T20:00:00+08:00",
            amount_fen=20000,
            flow_type="expense",
            category="shopping",
            merchant="优衣库",
        )
        self._insert_txn(
            source="wechat",
            occurred_at="2026-11-02T14:00:00+08:00",
            amount_fen=20000,
            flow_type="refund",
            category="shopping",
            merchant="优衣库退款",
        )
        self._insert_txn(
            source="bank",
            occurred_at="2026-11-03T00:00:00+08:00",
            time_precision="date",
            amount_fen=20000,
            flow_type="income",
            category="other",
            merchant="财付通消费退款",
            account_id=debit_id,
        )

        scan = self.client.post(
            "/api/reconciliations/scan",
            json={"month": "2026-11", "use_ai": False},
            headers={"X-CSRF-Token": self.csrf},
        ).json()
        by_rel = {item["relation_type"]: item for item in scan["items"]}
        self.assertIn("r3_internal_transfer", by_rel)
        self.assertIn("r4_refund_dedupe", by_rel)

        # 确认 R3 和 R4
        for rel in ("r3_internal_transfer", "r4_refund_dedupe"):
            cand = by_rel[rel]
            res = self.client.post(
                f"/api/reconciliations/{cand['id']}/decision",
                json={"action": "confirm", "expected_version": cand["version"]},
                headers={"X-CSRF-Token": self.csrf},
            )
            self.assertEqual(200, res.status_code, res.text)

        # 核对 11 月月报：收入 0（还款和银行退款入账均已排除）、毛支出 0、退款 20000（记在实际退款月 11 月）
        nov_rep = self.client.get("/api/reports/monthly", params={"month": "2026-11"}).json()
        self.assertEqual(0, nov_rep["totals"]["income_fen"])
        self.assertEqual(0, nov_rep["totals"]["gross_expense_fen"])
        self.assertEqual(20000, nov_rep["totals"]["refund_fen"])
        self.assertEqual(-20000, nov_rep["totals"]["net_expense_fen"])

        # 10 月原消费不受影响，仍为 20000
        oct_rep = self.client.get("/api/reports/monthly", params={"month": "2026-10"}).json()
        self.assertEqual(20000, oct_rep["totals"]["gross_expense_fen"])

    def test_dismiss_prevents_rescan_spam_and_cross_user_isolated(self) -> None:
        """保留独立后重新扫描不重复弹出；其他用户访问返回 404；支持手动关联。"""
        acc_id = self._create_account("icbc", "工行卡")
        t1 = self._insert_txn(
            source="alipay",
            occurred_at="2026-11-20T08:00:00+08:00",
            amount_fen=1500,
            merchant="早餐店",
        )
        t2 = self._insert_txn(
            source="bank",
            occurred_at="2026-11-20T08:01:00+08:00",
            amount_fen=1500,
            merchant="支付宝快捷支付",
            account_id=acc_id,
        )
        scan1 = self.client.post(
            "/api/reconciliations/scan",
            json={"use_ai": False},
            headers={"X-CSRF-Token": self.csrf},
        ).json()
        self.assertEqual(1, len(scan1["items"]))
        link_id = scan1["items"][0]["id"]

        # 标记保留独立
        dismissed = self.client.post(
            f"/api/reconciliations/{link_id}/decision",
            json={"action": "dismiss"},
            headers={"X-CSRF-Token": self.csrf},
        )
        self.assertEqual(200, dismissed.status_code, dismissed.text)

        # 再次扫描：不再生成待确认候选
        scan2 = self.client.post(
            "/api/reconciliations/scan",
            json={"use_ai": False},
            headers={"X-CSRF-Token": self.csrf},
        ).json()
        self.assertEqual(0, scan2["created_candidates"])
        self.assertEqual(0, len(scan2["items"]))

        # 手动关联仍可覆盖为 confirmed
        manual = self.client.post(
            "/api/reconciliations/manual",
            json={
                "primary_txn_id": t1,
                "secondary_txn_id": t2,
                "relation_type": "r1_same_expense",
                "note": "人工复核确认同笔",
            },
            headers={"X-CSRF-Token": self.csrf},
        )
        self.assertEqual(201, manual.status_code, manual.text)
        self.assertEqual("confirmed", manual.json()["status"])
        self.assertEqual("manual", manual.json()["match_source"])

        # 换另一个用户访问该 link_id 必须返回 404
        other_name = f"other_{uuid.uuid4().hex[:8]}"
        _make_user(other_name)
        other_client = TestClient(app)
        with other_client:
            other_csrf = other_client.post(
                "/api/auth/login", json={"username": other_name, "password": PASSWORD}
            ).json()["csrf_token"]
            res = other_client.post(
                f"/api/reconciliations/{link_id}/decision",
                json={"action": "revert"},
                headers={"X-CSRF-Token": other_csrf},
            )
            self.assertEqual(404, res.status_code, res.text)

    def test_credit_card_three_source_dedup_repayment_and_cross_month(self) -> None:
        """赛题B核心：微信/支付宝同绑一张信用卡 + 银行信用卡账单三源去重、零钱防误召回、repayment R3 与跨月筛选。"""
        cmb_credit_id = self.client.post(
            "/api/accounts",
            json={"bank_code": "cmb", "alias": "招商信用卡", "account_type": "credit", "card_last4": "8848"},
            headers={"X-CSRF-Token": self.csrf},
        ).json()["id"]
        icbc_debit_id = self._create_account("icbc", "工商储蓄卡", "debit")

        # 1) 同一天同一金额：微信走零钱、支付宝走招行信用卡(8848)、招行信用卡(8848) T+3 记账
        wx_wallet_id = self._insert_txn(
            source="wechat",
            occurred_at="2026-10-31T12:00:00+08:00",
            amount_fen=6800,
            flow_type="expense",
            merchant="星巴克",
            description="咖啡 · 支付方式：零钱",
            category="dining",
        )
        ali_card_id = self._insert_txn(
            source="alipay",
            occurred_at="2026-10-31T18:00:00+08:00",
            amount_fen=6800,
            flow_type="expense",
            merchant="星巴克",
            description="拿铁 · 支付方式：招商银行信用卡(8848)",
            category="dining",
        )
        cmb_card_id = self._insert_txn(
            source="bank",
            account_id=cmb_credit_id,
            occurred_at="2026-11-02T00:00:00+08:00",
            time_precision="date",
            amount_fen=6800,
            flow_type="expense",
            merchant="支付宝-星巴克",
            description="快捷消费",
            category="other",
        )
        # 2) 储蓄卡 repayment 还信用卡（R3 必能召回）
        repay_out_id = self._insert_txn(
            source="bank",
            account_id=icbc_debit_id,
            occurred_at="2026-11-10T09:00:00+08:00",
            amount_fen=100000,
            flow_type="repayment",
            merchant="招商银行信用卡",
            description="信用卡自动还款",
            category="other",
        )
        repay_in_id = self._insert_txn(
            source="bank",
            account_id=cmb_credit_id,
            occurred_at="2026-11-10T09:05:00+08:00",
            amount_fen=100000,
            flow_type="income",
            merchant="掌上生活还款",
            description="信用卡还款入账",
            category="other",
        )

        scan = self.client.post(
            "/api/reconciliations/scan",
            json={"use_ai": False},
            headers={"X-CSRF-Token": self.csrf},
        )
        self.assertEqual(200, scan.status_code, scan.text)
        items = scan.json()["items"]

        # 微信零钱不能误配信用卡，只能召回 支付宝(8848)+招行(8848) 与 还款R3
        r1_items = [i for i in items if i["relation_type"] == "r1_same_expense"]
        self.assertEqual(1, len(r1_items))
        self.assertEqual({ali_card_id, cmb_card_id}, {r1_items[0]["primary_txn"]["id"], r1_items[0]["secondary_txn"]["id"]})
        self.assertNotIn(wx_wallet_id, {r1_items[0]["primary_txn"]["id"], r1_items[0]["secondary_txn"]["id"]})

        r3_items = [i for i in items if i["relation_type"] == "r3_internal_transfer"]
        self.assertEqual(1, len(r3_items))
        self.assertEqual({repay_out_id, repay_in_id}, {r3_items[0]["primary_txn"]["id"], r3_items[0]["secondary_txn"]["id"]})

        # 确认 R1 后，10-31 消费 & 11-02 信用卡入账，在 2026-11 月视图下也能查到
        decided = self.client.post(
            f"/api/reconciliations/{r1_items[0]['id']}/decision",
            json={"action": "confirm", "expected_version": r1_items[0]["version"]},
            headers={"X-CSRF-Token": self.csrf},
        )
        self.assertEqual(200, decided.status_code, decided.text)
        nov_links = self.client.get("/api/reconciliations?status=confirmed&month=2026-11").json()["items"]
        self.assertEqual(1, len(nov_links))

        # 编辑已对账交易的分类，响应必须保留 reconciliation_info
        patched = self.client.patch(
            f"/api/transactions/{ali_card_id}",
            json={"expected_version": 1, "changes": {"category": "other"}},
            headers={"X-CSRF-Token": self.csrf},
        )
        self.assertEqual(200, patched.status_code, patched.text)
        self.assertEqual("r1_primary", patched.json()["reconciliation_status"])


if __name__ == "__main__":
    unittest.main()
