"""T04 跨来源待对账（本地规则 + 月报/预算/导出联动）测试。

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

    def _impact_link(self, primary, secondary, *, relation_type="r1_same_expense", status="pending"):
        with app.state.session_factory() as db:
            link_id = str(uuid.uuid4())
            db.add(models.ReconciliationLink(
                id=link_id, user_id=self.user_id, primary_txn_id=primary, secondary_txn_id=secondary,
                pair_key="|".join(sorted((primary, secondary))), relation_type=relation_type,
                status=status, confidence=90, month_index="2026-11", version=1,
                encrypted_detail=encrypt_json(_key(), {"reason": "合成验收"}),
            ))
            db.commit()
        return link_id

    def _impact(self, link, month="2026-11", relation="r1_same_expense", version=1, client=None):
        return (client or self.client).get(f"/api/reconciliations/{link}/impact", params={
            "month": month, "expected_version": version, "relation_type": relation,
        })

    def _guarded_confirm(self, snapshot, *, token=None, relation=None, link=None):
        return self.client.post(f"/api/reconciliations/{link or snapshot['link_id']}/decision", json={
            "action": "confirm", "expected_version": snapshot["version"],
            "relation_type": relation or snapshot["relation_type"],
            "expected_preview": {"month": snapshot["month"], "token": token or snapshot["preview_token"]},
        }, headers={"X-CSRF-Token": self.csrf})

    def _impact_pair(self, primary=8000, secondary=8000, *, first_flow="expense", second_flow="expense",
                     first_month="2026-11", second_month="2026-11", relation="r1_same_expense"):
        a = self._insert_txn(source="wechat", amount_fen=primary, flow_type=first_flow,
                             occurred_at=f"{first_month}-25T08:00:00+08:00", merchant="PRIVATE-MERCHANT")
        b = self._insert_txn(source="bank", amount_fen=secondary, flow_type=second_flow,
                             occurred_at=f"{second_month}-25T08:00:00+08:00", description="PRIVATE-DESCRIPTION")
        return a, b, self._impact_link(a, b, relation_type=relation)

    def _report_totals(self, month="2026-11"):
        response = self.client.get("/api/reports/monthly", params={"month": month})
        self.assertEqual(200, response.status_code, response.text)
        return response.json()["totals"]

    def test_same_amount_alternatives_require_an_explicit_preview(self):
        purchases = [
            self._insert_txn(source="wechat", amount_fen=8000, merchant=merchant,
                             occurred_at=f"2026-11-12T09:0{minute}:00+08:00")
            for minute, merchant in ((0, "甲早餐店"), (4, "乙文具铺"))
        ]
        bank = self._insert_txn(source="bank", amount_fen=8000, merchant="财付通",
                                occurred_at="2026-11-12T09:01:00+08:00")
        self._insert_txn(source="wechat", amount_fen=4000, merchant="书店",
                         occurred_at="2026-11-13T11:00:00+08:00")
        self._insert_txn(source="bank", amount_fen=4000, merchant="财付通",
                         occurred_at="2026-11-13T11:01:00+08:00")
        csrf = {"X-CSRF-Token": self.csrf}
        scan = self.client.post("/api/reconciliations/scan", json={"month": "2026-11"}, headers=csrf)
        self.assertEqual(200, scan.status_code, scan.text)
        self.assertEqual(3, scan.json()["created_candidates"])
        options = [item for item in scan.json()["items"] if item["ambiguity_group"]]
        self.assertEqual(2, len(options))
        self.assertEqual(1, len({item["ambiguity_group"] for item in options}))
        self.assertEqual(set(purchases), {item["primary_txn"]["id"] for item in options})
        self.assertEqual({bank}, {item["secondary_txn"]["id"] for item in options})
        self.assertTrue(all(item["confidence"] >= 85 for item in options))
        alternate = next(item for item in options if item["primary_txn"]["id"] == purchases[1])
        first = next(item for item in options if item["id"] != alternate["id"])
        ordinary, = [item for item in scan.json()["items"] if item["ambiguity_group"] is None]

        for item in options:
            response = self.client.post(f"/api/reconciliations/{item['id']}/decision", json={
                "action": "confirm", "expected_version": item["version"],
            }, headers=csrf)
            self.assertEqual(409, response.status_code)
            self.assertEqual("RECONCILIATION_AMBIGUOUS", response.json()["error"]["code"])
        left = self._impact(first["id"], version=first["version"]).json()
        right_response = self._impact(alternate["id"], version=alternate["version"])
        self.assertEqual(200, right_response.status_code, right_response.text)
        right = right_response.json()
        self.assertEqual({"before_fen": 32000, "delta_fen": -8000, "after_fen": 24000}, right["net_expense"])
        self.assertEqual(32000, self._report_totals()["net_expense_fen"])
        self.assertEqual(409, self._guarded_confirm(right, token=left["preview_token"]).status_code)
        self.assertEqual(200, self._guarded_confirm(right).status_code)
        self.assertEqual(24000, self._report_totals()["net_expense_fen"])

        pending = self.client.get("/api/reconciliations?status=pending&month=2026-11").json()
        self.assertEqual([ordinary["id"]], [item["id"] for item in pending["items"]])
        self.assertEqual(1, pending["counts"]["pending"])
        self.assertEqual(409, self._guarded_confirm(left).status_code)
        confirmed = self.client.get("/api/reconciliations?status=confirmed").json()["items"]
        self.assertEqual(purchases[1], confirmed[0]["primary_txn"]["id"])
        clean = self.client.post(f"/api/reconciliations/{ordinary['id']}/decision", json={
            "action": "confirm", "expected_version": ordinary["version"],
        }, headers=csrf)
        self.assertEqual(200, clean.status_code, clean.text)
        self.assertEqual(20000, self._report_totals()["net_expense_fen"])

        revert = self.client.post(f"/api/reconciliations/{alternate['id']}/decision", json={
            "action": "revert", "expected_version": confirmed[0]["version"],
        }, headers=csrf)
        self.assertEqual(200, revert.status_code, revert.text)
        self.assertEqual(28000, self._report_totals()["net_expense_fen"])
        pending = self.client.get("/api/reconciliations?status=pending").json()["items"]
        self.assertEqual([first["id"]], [item["id"] for item in pending])

    def test_editing_amount_retires_pending_candidate_and_requires_new_preview(self):
        self._insert_txn(source="wechat", amount_fen=8000, occurred_at="2026-11-12T09:00:00+08:00")
        bank = self._insert_txn(source="bank", amount_fen=8000, merchant="财付通",
                                occurred_at="2026-11-12T09:01:00+08:00")
        headers = {"X-CSRF-Token": self.csrf}
        scan_path = "/api/reconciliations/scan"
        scan = self.client.post(scan_path, json={"month": "2026-11"}, headers=headers)
        self.assertEqual(200, scan.status_code, scan.text)
        item, = scan.json()["items"]
        link_id = item["id"]
        decision_path = f"/api/reconciliations/{link_id}/decision"
        before = self._impact(link_id)
        self.assertEqual(200, before.status_code, before.text)
        old_receipt = before.json()

        edit = self.client.patch(f"/api/transactions/{bank}", headers=headers, json={
            "expected_version": 1, "changes": {"amount_fen": 9000},
        })
        self.assertEqual(200, edit.status_code, edit.text)
        pending = self.client.get("/api/reconciliations?status=pending")
        self.assertEqual([], pending.json()["items"])
        rescan = self.client.post(scan_path, json={"month": "2026-11"}, headers=headers)
        self.assertEqual([], rescan.json()["items"])
        self.assertEqual(409, self.client.post(decision_path, json={"action": "confirm"}, headers=headers).status_code)
        self.assertEqual(409, self._impact(link_id, version=item["version"] + 1).status_code)
        self.assertEqual(409, self._guarded_confirm(old_receipt).status_code)
        self.assertEqual(17000, self._report_totals()["net_expense_fen"])

        restored = self.client.patch(f"/api/transactions/{bank}", headers=headers, json={
            "expected_version": 2, "changes": {"amount_fen": 8000},
        })
        self.assertEqual(200, restored.status_code, restored.text)
        fresh, = self.client.post(scan_path, json={"month": "2026-11"}, headers=headers).json()["items"]
        self.assertEqual(link_id, fresh["id"])
        self.assertGreater(fresh["version"], item["version"])
        self.assertEqual(409, self._guarded_confirm(old_receipt).status_code)
        fresh_impact = self._impact(link_id, version=fresh["version"])
        self.assertEqual(200, fresh_impact.status_code, fresh_impact.text)
        self.assertEqual(200, self._guarded_confirm(fresh_impact.json()).status_code)

        blocked = self.client.patch(f"/api/transactions/{bank}", headers=headers, json={
            "expected_version": 3, "changes": {"amount_fen": 9000},
        })
        self.assertEqual(409, blocked.status_code, blocked.text)
        self.assertEqual("RECONCILIATION_CONFLICT", blocked.json()["error"]["code"])
        category_only = self.client.patch(f"/api/transactions/{bank}", headers=headers, json={
            "expected_version": 3, "changes": {"category": "other"},
        })
        self.assertEqual(200, category_only.status_code, category_only.text)
        self.assertEqual(8000, self._report_totals()["net_expense_fen"])

    def test_old_candidate_with_a_preexisting_edit_is_rechecked_and_removed_on_scan(self):
        from app.crypto import decrypt_json

        self._insert_txn(source="wechat", amount_fen=8000, occurred_at="2026-11-12T09:00:00+08:00")
        bank = self._insert_txn(source="bank", amount_fen=8000, merchant="财付通",
                                occurred_at="2026-11-12T09:01:00+08:00")
        headers = {"X-CSRF-Token": self.csrf}
        scan_path = "/api/reconciliations/scan"
        item, = self.client.post(scan_path, json={"month": "2026-11"}, headers=headers).json()["items"]
        link_id = item["id"]
        with app.state.session_factory() as db:
            txn = db.get(models.Transaction, bank)
            payload = decrypt_json(_key(), txn.encrypted_payload)
            txn.encrypted_payload = encrypt_json(_key(), {**payload, "amount_fen": 9000})
            txn.version += 1
            db.commit()

        self.assertEqual(409, self._impact(link_id).status_code)
        response = self.client.post(f"/api/reconciliations/{link_id}/decision", headers=headers,
                                    json={"action": "confirm", "expected_version": item["version"]})
        self.assertEqual(409, response.status_code, response.text)
        self.assertEqual([], self.client.post(scan_path, json={"month": "2026-11"}, headers=headers).json()["items"])
        self.assertEqual(17000, self._report_totals()["net_expense_fen"])

    def test_concurrent_candidate_confirmation_and_amount_edit_cannot_both_commit(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        self._insert_txn(source="wechat", amount_fen=8000, occurred_at="2026-11-12T09:00:00+08:00")
        bank = self._insert_txn(source="bank", amount_fen=8000, merchant="财付通",
                                occurred_at="2026-11-12T09:01:00+08:00")
        headers = {"X-CSRF-Token": self.csrf}
        scan = self.client.post("/api/reconciliations/scan", json={"month": "2026-11"}, headers=headers)
        item, = scan.json()["items"]
        receipt = self._impact(item["id"]).json()
        rendezvous = Barrier(2, timeout=5)

        def confirm():
            rendezvous.wait()
            return self._guarded_confirm(receipt)

        def edit():
            rendezvous.wait()
            return self.client.patch(f"/api/transactions/{bank}", headers=headers, json={
                "expected_version": 1, "changes": {"amount_fen": 9000},
            })

        with ThreadPoolExecutor(max_workers=2) as pool:
            confirm_response = pool.submit(confirm)
            edit_response = pool.submit(edit)
            confirmed, edited = (confirm_response.result(timeout=15), edit_response.result(timeout=15))
        self.assertEqual([200, 409], sorted([confirmed.status_code, edited.status_code]))
        expected_total = 8000 if confirmed.status_code == 200 else 17000
        self.assertEqual(expected_total, self._report_totals()["net_expense_fen"])

    def test_manual_selection_checks_both_versions_and_rejects_an_occupied_pair(self):
        primary = self._insert_txn(source="wechat", amount_fen=8000, occurred_at="2026-11-12T09:00:00+08:00")
        secondary = self._insert_txn(source="bank", amount_fen=8000, merchant="财付通",
                                     occurred_at="2026-12-01T09:01:00+08:00")
        headers = {"X-CSRF-Token": self.csrf}
        path = "/api/reconciliations/manual"
        request = {
            "primary_txn_id": primary, "secondary_txn_id": secondary,
            "relation_type": "r1_same_expense", "expected_versions": {"primary": 1, "secondary": 1},
        }
        edit = self.client.patch(f"/api/transactions/{secondary}", headers=headers, json={
            "expected_version": 1, "changes": {"category": "other"},
        })
        self.assertEqual(200, edit.status_code, edit.text)
        stale = self.client.post(path, json=request, headers=headers)
        self.assertEqual(409, stale.status_code, stale.text)
        self.assertEqual("VERSION_CONFLICT", stale.json()["error"]["code"])
        self.assertEqual(8000, self._report_totals("2026-12")["net_expense_fen"])

        request["expected_versions"]["secondary"] = 2
        created = self.client.post(path, json=request, headers=headers)
        self.assertEqual(201, created.status_code, created.text)
        self.assertEqual(["2026-11", "2026-12"], created.json()["affected_months"])
        self.assertEqual(8000, self._report_totals()["net_expense_fen"])
        self.assertEqual(0, self._report_totals("2026-12")["net_expense_fen"])
        replay = self.client.post(path, json=request, headers=headers)
        self.assertEqual(409, replay.status_code, replay.text)
        self.assertEqual("RECONCILIATION_CONFLICT", replay.json()["error"]["code"])
        logs = self.client.get(f"/api/reconciliations/{created.json()['id']}/audits").json()
        self.assertEqual(["manual_linked"], [event["action"] for event in logs])

    def test_impact_r1_documented_amount_preview_only_then_official_report_and_pdf(self):
        from io import BytesIO
        from pypdf import PdfReader

        a, b, link = self._impact_pair()
        self._insert_txn(source="bank", occurred_at="2026-11-04T08:00:00+08:00", amount_fen=700)
        result = self._impact(link)
        self.assertEqual(200, result.status_code, result.text)
        self.assertIn("no-store", result.headers["cache-control"])
        snap = result.json()
        self.assertEqual({
            "link_id", "month", "relation_type", "version", "net_expense", "income", "preview_token",
        }, set(snap))
        self.assertEqual({"before_fen": 16700, "delta_fen": -8000, "after_fen": 8700}, snap["net_expense"])
        self.assertEqual({"before_fen": 0, "delta_fen": 0, "after_fen": 0}, snap["income"])
        for private in (a, b, "PRIVATE-MERCHANT", "PRIVATE-DESCRIPTION"):
            self.assertNotIn(private, result.text)
        self.assertEqual(snap, self._impact(link).json())
        self.assertEqual(16700, self._report_totals()["net_expense_fen"])
        audits = f"/api/reconciliations/{link}/audits"
        self.assertEqual([], self.client.get(audits).json())
        confirmed = self._guarded_confirm(snap)
        self.assertEqual(200, confirmed.status_code, confirmed.text)
        self.assertEqual(8700, self._report_totals()["net_expense_fen"])
        pdf = self.client.get("/api/exports/monthly.pdf", params={"month": "2026-11"})
        self.assertEqual(200, pdf.status_code, pdf.text[:200])
        pdf_text = "".join(page.extract_text() for page in PdfReader(BytesIO(pdf.content)).pages)
        self.assertIn("87.00", pdf_text)
        self.assertIn("净支出", pdf_text)
        replay = self._guarded_confirm(snap)
        self.assertEqual(409, replay.status_code, replay.text)
        self.assertEqual("RECONCILIATION_PREVIEW_STALE", replay.json()["error"]["code"])
        self.assertEqual(["confirmed"], [row["action"] for row in self.client.get(audits).json()])
        revert = self.client.post(f"/api/reconciliations/{link}/decision",
                                  headers={"X-CSRF-Token": self.csrf},
                                  json={"action": "revert", "expected_version": confirmed.json()["version"]})
        self.assertEqual(200, revert.status_code, revert.text)
        self.assertEqual(16700, self._report_totals()["net_expense_fen"])

    def test_impact_r4_income_and_real_refund_are_not_interchangeable(self):
        relation = "r4_refund_dedupe"
        for month, flow, net_delta, income_delta in (
            ("2026-11", "income", 0, -2000), ("2026-12", "refund", 2000, 0),
        ):
            with self.subTest(flow=flow):
                _, _, link = self._impact_pair(2000, 2000, first_flow="refund", second_flow=flow,
                                                first_month=month, second_month=month, relation=relation)
                before = self._report_totals(month)
                res = self._impact(link, month, relation)
                self.assertEqual(200, res.status_code, res.text)
                snap = res.json()
                for field, expected in (("net_expense", net_delta), ("income", income_delta)):
                    self.assertEqual({"before_fen": before[f"{field}_fen"], "delta_fen": expected,
                                      "after_fen": before[f"{field}_fen"] + expected}, snap[field])
                confirmation = self._guarded_confirm(snap)
                self.assertEqual(200, confirmation.status_code, confirmation.text)
                final = self._report_totals(month)
                self.assertEqual(snap["net_expense"]["after_fen"], final["net_expense_fen"])
                self.assertEqual(snap["income"]["after_fen"], final["income_fen"])

    def test_impact_cross_month_uses_the_real_side_and_rejects_unaffected_month(self):
        relation = "r3_internal_transfer"
        _, _, link = self._impact_pair(3000, 4000, second_flow="income", second_month="2026-12",
                                        relation=relation)
        nov = self._impact(link, "2026-11", relation)
        dec = self._impact(link, "2026-12", relation)
        self.assertEqual(200, nov.status_code, nov.text)
        self.assertEqual(200, dec.status_code, dec.text)
        self.assertEqual(-3000, nov.json()["net_expense"]["delta_fen"])
        self.assertEqual(0, nov.json()["income"]["delta_fen"])
        self.assertEqual(0, dec.json()["net_expense"]["delta_fen"])
        self.assertEqual(-4000, dec.json()["income"]["delta_fen"])
        bad_month = self._impact(link, "2026-10", relation)
        self.assertEqual(422, bad_month.status_code, bad_month.text)
        self.assertEqual("VALIDATION_ERROR", bad_month.json()["error"]["code"])
        res = self._guarded_confirm(dec.json())
        self.assertEqual(200, res.status_code, res.text)
        self.assertEqual(0, self._report_totals("2026-11")["net_expense_fen"])
        self.assertEqual(0, self._report_totals("2026-12")["income_fen"])
        _, _, neutral_link = self._impact_pair(199, 199, first_flow="transfer", second_flow="repayment",
                                               relation=relation)
        neutral = self._impact(neutral_link, "2026-11", relation)
        self.assertEqual(200, neutral.status_code, neutral.text)
        self.assertEqual(0, neutral.json()["net_expense"]["delta_fen"])
        self.assertEqual(0, neutral.json()["income"]["delta_fen"])

    def test_impact_tamper_drift_and_tenant_isolation_leave_pending_unmodified(self):
        a, b, link = self._impact_pair()
        res = self._impact(link)
        self.assertEqual(200, res.status_code, res.text)
        snap = res.json()
        username = f"other_{uuid.uuid4().hex[:10]}"
        _make_user(username)
        with TestClient(app) as other:
            self.assertEqual(401, self._impact(link, client=other).status_code)
            login = other.post("/api/auth/login", json={"username": username, "password": PASSWORD})
            self.assertEqual(200, login.status_code)
            self.assertEqual(404, self._impact(link, client=other).status_code)
            denied = other.post(f"/api/reconciliations/{link}/decision",
                                headers={"X-CSRF-Token": login.json()["csrf_token"]},
                                json={"action": "confirm", "relation_type": snap["relation_type"],
                                      "expected_version": snap["version"],
                                      "expected_preview": {"month": snap["month"], "token": snap["preview_token"]}})
            self.assertEqual(404, denied.status_code, denied.text)
        self.assertEqual(403, self.client.post(f"/api/reconciliations/{link}/decision",
                                              json={"action": "confirm"}).status_code)
        self.assertEqual(422, self.client.post(f"/api/reconciliations/{link}/decision",
                                              headers={"X-CSRF-Token": self.csrf},
                                              json={"action": "dismiss", "expected_preview": {
                                                  "month": snap["month"], "token": snap["preview_token"],
                                              }}).status_code)
        for opts in ({"token": "v1." + "0" * 64}, {"relation": "r3_internal_transfer"}):
            stale = self._guarded_confirm(snap, **opts)
            self.assertEqual(409, stale.status_code, stale.text)
            self.assertEqual("RECONCILIATION_PREVIEW_STALE", stale.json()["error"]["code"])
        second_link = self._impact_pair()[2]
        stale = self._guarded_confirm(snap, link=second_link)
        self.assertEqual(409, stale.status_code, stale.text)
        stale = self._guarded_confirm(snap)  # Same window, new input elsewhere in the account.
        self.assertEqual(409, stale.status_code, stale.text)
        fresh = self._impact(link).json()
        self.assertEqual(32000, fresh["net_expense"]["before_fen"])
        from app.crypto import decrypt_json
        with app.state.session_factory() as db:
            row = db.get(models.Transaction, b)
            payload = decrypt_json(_key(), row.encrypted_payload)
            row.encrypted_payload = encrypt_json(_key(), payload)
            db.commit()
        self.assertEqual(409, self._guarded_confirm(fresh).status_code)
        wrong_version = self._impact(link, version=10)
        self.assertEqual(409, wrong_version.status_code, wrong_version.text)
        self.assertEqual("RECONCILIATION_PREVIEW_STALE", wrong_version.json()["error"]["code"])
        self.assertEqual([], self.client.get(f"/api/reconciliations/{link}/audits").json())
        with app.state.session_factory() as db:
            self.assertEqual("pending", db.get(models.ReconciliationLink, link).status)

    def test_impact_overlap_deduplicates_legacy_edges_but_does_not_offer_a_conflict(self):
        p, s, link = self._impact_pair()
        _, b, first_legacy = self._impact_pair(1000, 1000)
        c = self._insert_txn(source="alipay", occurred_at="2026-11-08T12:00:00+08:00", amount_fen=1000)
        with app.state.session_factory() as db:
            db.get(models.ReconciliationLink, first_legacy).status = "confirmed"
            db.commit()
        self._impact_link(c, b, status="confirmed")  # old overlapping exclusions count once
        report = self._report_totals()
        self.assertEqual(18000, report["net_expense_fen"])
        clean = self._impact(link)
        self.assertEqual(200, clean.status_code, clean.text)
        self.assertEqual({"before_fen": 18000, "delta_fen": -8000, "after_fen": 10000}, clean.json()["net_expense"])
        conflict = self._impact(self._impact_link(p, b))
        self.assertEqual(409, conflict.status_code, conflict.text)
        self.assertEqual("RECONCILIATION_CONFLICT", conflict.json()["error"]["code"])

    def test_impact_guarded_and_legacy_manual_overlap_never_confirm_both(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        p, _, link = self._impact_pair()
        other = self._insert_txn(source="alipay", occurred_at="2026-11-25T08:00:00+08:00", amount_fen=8000)
        res = self._impact(link)
        self.assertEqual(200, res.status_code, res.text)
        snapshot = res.json()
        simultaneous = Barrier(2, timeout=5)

        def guarded():
            simultaneous.wait()
            return self._guarded_confirm(snapshot)

        def manual():
            simultaneous.wait()
            return self.client.post("/api/reconciliations/manual",
                                    headers={"X-CSRF-Token": self.csrf}, json={
                                        "primary_txn_id": p, "secondary_txn_id": other,
                                        "relation_type": "r1_same_expense",
                                    })

        with ThreadPoolExecutor(max_workers=2) as pool:
            pending = pool.submit(guarded)
            manual_pending = pool.submit(manual)
            results = (pending.result(timeout=15), manual_pending.result(timeout=15))
        statuses = tuple(reply.status_code for reply in results)
        self.assertIn(statuses, [(200, 409), (409, 201)], [reply.text for reply in results])
        rejected = next(reply for reply in results if reply.status_code == 409)
        self.assertEqual("RECONCILIATION_CONFLICT", rejected.json()["error"]["code"])
        with app.state.session_factory() as db:
            confirmed = db.scalars(select(models.ReconciliationLink).where(
                models.ReconciliationLink.user_id == self.user_id,
                models.ReconciliationLink.status == "confirmed",
            )).all()
            audits = db.scalars(select(models.ReconciliationAuditLog).where(
                models.ReconciliationAuditLog.user_id == self.user_id,
            )).all()
            self.assertEqual(1, len(confirmed))
            self.assertEqual([confirmed[0].id], [log.link_id for log in audits])
        self.assertEqual(16000, self._report_totals()["net_expense_fen"])

    def test_impact_bad_payload_before_or_after_preview_does_not_confirm(self):
        _, bank, link = self._impact_pair(second_month="2026-12")
        res = self._impact(link)
        self.assertEqual(200, res.status_code, res.text)
        snap = res.json()
        with app.state.session_factory() as db:
            db.get(models.Transaction, bank).encrypted_payload = "bad-synthetic-data"
            db.commit()
        for failure in (self._impact(link), self._guarded_confirm(snap)):
            self.assertEqual(503, failure.status_code, failure.text)
            self.assertEqual("MONTHLY_REPORT_INCOMPLETE", failure.json()["error"]["code"])
            self.assertNotIn(bank, failure.text)
            self.assertNotIn("bad-synthetic-data", failure.text)
        self.assertEqual([], self.client.get(f"/api/reconciliations/{link}/audits").json())
        with app.state.session_factory() as db:
            self.assertEqual("pending", db.get(models.ReconciliationLink, link).status)
            current = db.scalar(select(models.Transaction).where(
                models.Transaction.user_id == self.user_id, models.Transaction.month_index == "2026-11",
            ))
            current.encrypted_payload = "bad-synthetic-data"
            db.commit()
        self.assertEqual(503, self.client.get("/api/reports/monthly", params={"month": "2026-11"}).status_code)


    def test_legacy_ai_option_never_sends_transactions(self):
        account = self._create_account("pingan", "TEST-ACCOUNT-PRIVATE")
        self._insert_txn(source="wechat", occurred_at="2026-11-08T12:05:00+08:00",
                         amount_fen=3800, merchant="喜茶测试标识", description="TEST-PRIVATE")
        self._insert_txn(source="bank", occurred_at="2026-11-08T12:06:10+08:00", amount_fen=3800,
                         merchant="财付通快捷支付", description="TEST-PRIVATE-NOTE", account_id=account)
        from dataclasses import replace
        settings = replace(app.state.settings, deepseek_api_key="test-key")
        with patch.object(app.state, "settings", settings), patch(
            "urllib.request.build_opener", side_effect=AssertionError("unexpected outbound")
        ):
            res = self.client.post("/api/reconciliations/scan",
                                  headers={"X-CSRF-Token": self.csrf},
                                  json={"month": "2026-11", "use_ai": True})
        self.assertEqual(200, res.status_code, res.text)
        body = res.json()
        self.assertEqual(1, body["created_candidates"])
        self.assertEqual(0, body["ai_evaluated"])
        self.assertIn("仅在本地", body["ai_fallback_reason"])
        self.assertEqual("rule", body["items"][0]["match_source"])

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
