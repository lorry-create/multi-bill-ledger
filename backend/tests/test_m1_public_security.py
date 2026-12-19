"""Defensive M1 checks against real ASGI routes with an isolated synthetic ledger."""

from __future__ import annotations

import os
import secrets
import tempfile
import unittest
import uuid
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import select

from app import models
from app.config import load_settings
from app.crypto import CryptoError, decrypt_bytes, decrypt_json
from app.db import Base
from app.intelligence.fallback import FallbackIntelligence
from app.security import hash_password
from app.services.worker import ImportWorker


PASSWORD = "FixturePass@2026"
MONTH = "2026-11"
MERCHANT_A = "m1-private-merchant-a"
MERCHANT_B = "m1-private-merchant-b"
RAW_A = "m1-private-order-a"
RAW_B = "m1-private-order-b"
FILENAME_A = "微信支付账单明细_m1_a.csv"
FILENAME_B = "微信支付账单明细_m1_b.csv"
OPS = "/ops/metrics"


def sample(merchant: str, record: str, amount: str) -> bytes:
    return (
        "\ufeff微信支付账单明细,,,,,,,,,,\n"
        "微信昵称：[synthetic],,,,,,,,,,\n"
        "起始时间：[2026-11-01 00:00:00] 终止时间：[2026-11-30 23:59:59],,,,,,,,,,\n"
        "导出类型：[全部],,,,,,,,,,\n"
        "导出时间：[2026-12-01 10:00:00],,,,,,,,,,\n"
        "共1笔记录,,,,,,,,,,\n"
        "----------------------微信支付账单明细列表--------------------,,,,,,,,,,\n"
        "交易时间,交易类型,交易对方,商品,收/支,金额(元),支付方式,当前状态,交易单号\n"
        f"2026-11-10 12:05:00,商户消费,{merchant},合成凭证,支出,¥{amount},零钱,支付成功,{record}\n"
        "----------------------以上是全部记录--------------------,,,,,,,,,,\n"
    ).encode("utf-8")


class PublicSecurityTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="mbl_m1_public_security_")
        self.addCleanup(tmp.cleanup)
        self.database = Path(tmp.name, "synthetic.db")
        env = {
            "APP_ENV": "test",
            "DATABASE_URL": f"sqlite+pysqlite:///{self.database.as_posix()}",
            "SESSION_SECRET": secrets.token_urlsafe(48),
            "DATA_ENCRYPTION_KEY": secrets.token_hex(32),
            "COOKIE_SECURE": "0",
            "IMPORT_WORKER_ENABLED": "0",
            "OPS_METRICS_TOKEN": "",
        }
        with patch.dict(os.environ, env, clear=True):
            # Importing main constructs an unused default app. Ensure even that is isolated.
            from app.main import create_app

            self.settings = replace(
                load_settings(),
                app_env="production",
                intelligence_provider="fallback-rules",
                stripe_secret_key="fixture-preset-not-a-real-credential",
            )
        self.app = create_app(self.settings)
        self.addCleanup(self.app.state.engine.dispose)
        Base.metadata.create_all(self.app.state.engine)
        provider = FallbackIntelligence()
        self.app.state.intelligence_provider = provider
        self.worker = ImportWorker(self.app.state.session_factory, provider, self.settings)
        self.user_a, self.user_b = str(uuid.uuid4()), str(uuid.uuid4())
        with self.app.state.session_factory() as db:
            for uid, name in ((self.user_a, "security_a"), (self.user_b, "security_b")):
                db.add(models.User(id=uid, username=name, password_hash=hash_password(PASSWORD), is_active=True))
            db.commit()
        self.a, self.ha = self._login("security_a")
        self.b, self.hb = self._login("security_b")
        self.anonymous = TestClient(self.app)
        self.addCleanup(self.anonymous.close)

    def _login(self, username: str) -> tuple[TestClient, dict[str, str]]:
        client = TestClient(self.app)
        self.addCleanup(client.close)
        result = client.post("/api/auth/login", json={"username": username, "password": PASSWORD})
        self.assertEqual(result.status_code, 200, result.text)
        return client, {"X-CSRF-Token": result.json()["csrf_token"]}

    def _upload(self, client: TestClient, headers: dict[str, str], name: str, contents: bytes) -> dict:
        response = client.post(
            "/api/sync/browser/ingest-file", headers=headers,
            data={"source": "wechat"}, files={"file": (name, contents, "text/csv")},
        )
        self.assertEqual(response.status_code, 202, response.text)
        return response.json()

    def _confirm_body(self, batch: dict) -> dict:
        fields = ("source_transaction_id", "occurred_at", "amount_fen", "currency",
                  "flow_type", "merchant", "description", "category")
        self.assertEqual(len(batch["rows"]), 1, batch)
        row = batch["rows"][0]
        return {
            "request_id": str(uuid.uuid4()),
            "expected_version": batch["version"],
            "rows": [{"row_id": row["row_id"], "transaction": {k: row[k] for k in fields}}],
        }

    def test_public_legacy_routes_cannot_reach_provider_or_store_connections(self) -> None:
        path = "/api/sync/official-api/connections"
        self.assertEqual(self.anonymous.get(path).status_code, 404)
        with patch("app.services.official_api_sync._default_http_transport", autospec=True) as transport:
            for method, suffix, body in (
                ("GET", "", None),
                ("PUT", "/stripe_api", {"secret": "synthetic-only"}),
                ("POST", "/stripe_api/test", None),
                ("POST", "/stripe_api/sync", {}),
            ):
                response = self.a.request(method, path + suffix, headers=self.ha, json=body)
                self.assertEqual(response.status_code, 404, response.text)
            transport.assert_not_called()
        with self.app.state.session_factory() as db:
            self.assertIsNone(db.scalar(select(models.ApiBillConnection.id)))

    def test_production_imap_routes_do_not_connect_or_read_config(self) -> None:
        with patch("app.services.mail_sync._default_imap_factory", autospec=True) as connect:
            for method, path, body in (
                ("GET", "/config", None),
                ("PUT", "/config", {"provider": "qq", "email_address": "synthetic@example.invalid"}),
                ("POST", "/fetch", {}),
            ):
                response = self.a.request(method, "/api/sync/mail" + path, headers=self.ha, json=body)
                self.assertEqual(response.status_code, 404, response.text)
            connect.assert_not_called()
        self.assertFalse(self.a.get("/api/sync/local-agent/status").json()["available"])

    def test_ops_default_closed_and_independent_of_member_sessions(self) -> None:
        self.assertEqual(self.anonymous.get("/health").status_code, 200)
        self.assertEqual(self.anonymous.get(OPS).status_code, 404)
        self.assertEqual(self.a.get(OPS, headers=self.ha).status_code, 404)
        with patch.object(self.app.state, "settings", replace(self.settings, ops_metrics_token="too-short")):
            self.assertEqual(self.a.get(OPS, headers={"Authorization": "Bearer too-short"}).status_code, 404)
        token = secrets.token_urlsafe(32)
        with patch.object(self.app.state, "settings", replace(self.settings, ops_metrics_token=token)):
            self.assertEqual(self.b.get(OPS, headers=self.hb).status_code, 404)
            self.assertEqual(self.a.get(OPS, headers={"Authorization": "Bearer wrong"}).status_code, 404)
            result = self.anonymous.get(OPS, headers={"Authorization": f"Bearer {token}"})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.headers["cache-control"], "private, no-store")
        self.assertIn("queue", result.json())

    def test_two_accounts_browser_and_agent_keep_originals_runs_and_writes_owned(self) -> None:
        original_a = sample(MERCHANT_A, RAW_A, "18.00")
        result = self._upload(self.a, self.ha, FILENAME_A, original_a)
        batch_url = f"/api/imports/{result['batch_id']}"
        run_url = result["poll_url"]
        self.assertTrue(self.worker.tick())
        own_original = self.a.get(f"{batch_url}/original")
        self.assertEqual(own_original.status_code, 200, own_original.text)
        self.assertEqual(own_original.content, original_a)
        self.assertIn("no-store", own_original.headers["cache-control"])
        for url in (batch_url, batch_url + "/original", run_url):
            with self.subTest(url=url):
                self.assertEqual(self.b.get(url).status_code, 404)
                self.assertEqual(self.anonymous.get(url).status_code, 401)
        confirm = self._confirm_body(self.a.get(batch_url).json())
        self.assertEqual(self.b.post(f"{batch_url}/confirm", headers=self.hb, json=confirm).status_code, 404)
        self.assertEqual(self.a.get(batch_url).json()["status"], "pending_review")
        accepted = self.a.post(f"{batch_url}/confirm", headers=self.ha, json=confirm)
        self.assertEqual(accepted.status_code, 200, accepted.text)
        self.assertEqual(accepted.json()["created_count"], 1)

        def device(client: TestClient, headers: dict[str, str]) -> dict[str, str]:
            issued = client.post("/api/sync/tokens", headers=headers, json={"name": "synthetic-device"})
            self.assertEqual(issued.status_code, 201, issued.text)
            return {"Authorization": "Bearer " + issued.json()["plain_token"]}

        auth_a, auth_b = device(self.a, self.ha), device(self.b, self.hb)
        agent_run_url = run_url.replace("/api/sync/", "/api/sync/agent/", 1)
        self.assertEqual(self.anonymous.get(agent_run_url, headers=auth_a).status_code, 200)
        self.assertEqual(self.anonymous.get(agent_run_url, headers=auth_b).status_code, 404)
        self.assertEqual(
            self.anonymous.patch(agent_run_url, headers=auth_b, json={"status": "failed"}).status_code, 404,
        )
        self.assertEqual(self.anonymous.get(f"{batch_url}/original", headers=auth_a).status_code, 401)

    def test_two_accounts_reports_rules_budgets_exports_and_ciphertext(self) -> None:
        for client, headers, filename, marker, record, amount in (
            (self.a, self.ha, FILENAME_A, MERCHANT_A, RAW_A, "18.00"),
            (self.b, self.hb, FILENAME_B, MERCHANT_B, RAW_B, "39.20"),
        ):
            original = sample(marker, record, amount)
            result = self._upload(client, headers, filename, original)
            self.assertTrue(self.worker.tick())
            url = f"/api/imports/{result['batch_id']}"
            preview = client.get(url)
            self.assertEqual(preview.status_code, 200, preview.text)
            confirm = client.post(f"{url}/confirm", headers=headers, json=self._confirm_body(preview.json()))
            self.assertEqual(confirm.status_code, 200, confirm.text)

        a_row, = self.a.get("/api/transactions").json()["items"]
        b_row, = self.b.get("/api/transactions").json()["items"]
        self.assertEqual((a_row["merchant"], b_row["merchant"]), (MERCHANT_A, MERCHANT_B))
        txn_url = f"/api/transactions/{a_row['id']}"
        change = {"expected_version": a_row["version"], "changes": {"category": "transport"}, "remember_rule": True}
        self.assertEqual(self.b.patch(txn_url, headers=self.hb, json=change).status_code, 404)
        self.assertEqual(self.a.patch(txn_url, headers=self.ha, json=change).status_code, 200)
        rules_url = "/api/classification-rules"
        a_rules, b_rules = self.a.get(rules_url), self.b.get(rules_url)
        self.assertEqual(a_rules.status_code, 200, a_rules.text)
        self.assertEqual(b_rules.status_code, 200, b_rules.text)
        a_rule, = a_rules.json()["items"]
        self.assertEqual(b_rules.json()["items"], [])
        self.assertEqual(self.b.patch(f"{rules_url}/{a_rule['id']}", headers=self.hb, json={
            "expected_version": a_rule["version"], "enabled": False,
        }).status_code, 404)

        budget = self.a.put("/api/budgets", headers=self.ha, json={
            "month": MONTH, "category": "transport", "amount_fen": 5100,
        })
        self.assertEqual(budget.status_code, 200, budget.text)
        for client, expected, own, other in (
            (self.a, 1800, MERCHANT_A, MERCHANT_B), (self.b, 3920, MERCHANT_B, MERCHANT_A),
        ):
            report = client.get("/api/reports/monthly", params={"month": MONTH})
            self.assertEqual(report.status_code, 200, report.text)
            self.assertEqual(report.json()["totals"]["gross_expense_fen"], expected)
            self.assertEqual(len(report.json()["budgets"]), int(client is self.a))
            exports = client.get("/api/exports/transactions.csv")
            self.assertEqual(exports.status_code, 200, exports.text)
            csv = exports.content.decode("utf-8-sig")
            self.assertIn(own, csv)
            self.assertNotIn(other, csv)

        with self.app.state.session_factory() as db:
            a_record = db.get(models.Transaction, a_row["id"])
            a_batch = db.get(models.ImportBatch, a_row["import_batch_id"])
            self.assertEqual(a_record.user_id, self.user_a)
            self.assertEqual(a_batch.user_id, self.user_a)
            self.assertTrue(a_record.encrypted_payload.startswith("v1."))
            self.assertTrue(a_batch.encrypted_original.startswith("v1."))
            self.assertTrue(a_batch.encrypted_filename.startswith("v1."))
            key = self.settings.data_encryption_key
            self.assertEqual(decrypt_json(key, a_record.encrypted_payload)["merchant"], MERCHANT_A)
            self.assertEqual(decrypt_bytes(key, a_batch.encrypted_original), sample(MERCHANT_A, RAW_A, "18.00"))
            with self.assertRaises(CryptoError):
                decrypt_json(secrets.token_hex(32), a_record.encrypted_payload)
            with self.assertRaises(CryptoError):
                decrypt_bytes(secrets.token_hex(32), a_batch.encrypted_original)
        with self.app.state.engine.connect() as conn:
            conn.exec_driver_sql("PRAGMA wal_checkpoint(TRUNCATE)")
        database_bytes = self.database.read_bytes()
        for marker in (MERCHANT_A, MERCHANT_B, RAW_A, RAW_B, FILENAME_A, FILENAME_B):
            self.assertNotIn(marker.encode("utf-8"), database_bytes)


if __name__ == "__main__":
    unittest.main()
