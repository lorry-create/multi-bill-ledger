"""官方账单 JSON API 直连（支付宝开放平台 RSA2 / Plaid / Stripe）与公网托管测试。

运行（在 backend/ 目录）：
    python -m unittest tests.test_t06_official_api_sync -v
"""

from __future__ import annotations

import base64
import json
import os
import tempfile
import unittest
import urllib.parse
import uuid
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

_TMP_DIR = tempfile.mkdtemp(prefix="mbl_official_api_test_")
os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault(
    "DATABASE_URL", f"sqlite+pysqlite:///{Path(_TMP_DIR, 'official_api.db').as_posix()}"
)
os.environ.setdefault("SESSION_SECRET", "test-session-secret-not-for-production")
os.environ.setdefault("DATA_ENCRYPTION_KEY", "test-data-key-not-for-production")
os.environ.setdefault("COOKIE_SECURE", "0")

from cryptography.hazmat.primitives import hashes, serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import padding, rsa  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app import models, seed_demo  # noqa: E402
from app.db import Base  # noqa: E402
from app.main import app as site_app, create_app  # noqa: E402
from app.routers import api_sync  # noqa: E402
from app.security import hash_password  # noqa: E402
from app.services import official_api_sync  # noqa: E402
from app.services.official_api_sync import HttpRequest, HttpResponse  # noqa: E402

PASSWORD = "ApiSync@2026"
app = create_app(replace(site_app.state.settings, database_url=f"sqlite+pysqlite:///{Path(_TMP_DIR, 'legacy_fixture.db').as_posix()}"))
app.include_router(api_sync.router, include_in_schema=False)  # Legacy adapter, mock-only fixture.


class StaticBrandTests(unittest.TestCase):
    def test_brand_svg_type_ignores_windows_association_and_missing_files_are_404(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch("app.main.REPO_ROOT", Path(tmp)):
            dist = Path(tmp) / "web" / "dist"
            (dist / "brands").mkdir(parents=True)
            (dist / "index.html").write_text("<html></html>", encoding="utf-8")
            svg = b'<svg xmlns="http://www.w3.org/2000/svg"/>'
            for name in ("wechat", "alipay"):
                (dist / "brands" / f"{name}.svg").write_bytes(svg)
            client = TestClient(create_app(replace(app.state.settings, serve_web_dist=True, import_worker_enabled=False)))
            with patch("starlette.responses.guess_type", return_value=("image/svg", None)):
                for name in ("wechat", "alipay"):
                    res = client.get(f"/brands/{name}.svg")
                    self.assertEqual(200, res.status_code)
                    self.assertEqual("image/svg+xml", res.headers["content-type"])
                    self.assertEqual(svg, res.content)
            self.assertEqual(404, client.get("/brands/missing.svg").status_code)
            self.assertEqual(200, client.get("/sync").status_code)


class OfficialApiSyncTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        Base.metadata.create_all(app.state.engine)
        cls._private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls._private_pem = cls._private_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        ).decode("utf-8")
        cls._public_key = cls._private_key.public_key()

    def setUp(self) -> None:
        with app.state.session_factory() as db:
            for model in (
                models.SyncRun,
                models.ImportBatch,
                models.Transaction,
                models.ApiBillConnection,
                models.Account,
                models.User,
            ):
                db.query(model).delete()
            db.commit()

    def _create_user_and_login(self, username: str) -> tuple[TestClient, str, str]:
        with app.state.session_factory() as db:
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
        client = TestClient(app)
        resp = client.post(
            "/api/auth/login",
            json={"username": username, "password": PASSWORD},
        )
        self.assertEqual(resp.status_code, 200, resp.text)
        csrf = resp.json()["csrf_token"]
        return client, csrf, uid

    def test_unconfigured_returns_422_and_env_default_works(self) -> None:
        client, csrf, _uid = self._create_user_and_login("api_unconf")
        res = client.get("/api/sync/official-api/connections")
        self.assertEqual(res.status_code, 200, res.text)
        items = {item["provider"]: item for item in res.json()["items"]}
        self.assertFalse(items["alipay_openapi"]["configured"])
        self.assertFalse(items["plaid_sandbox"]["configured"])
        self.assertFalse(items["stripe_api"]["configured"])

        sync_res = client.post(
            "/api/sync/official-api/connections/stripe_api/sync",
            headers={"X-CSRF-Token": csrf},
            json={},
        )
        self.assertEqual(sync_res.status_code, 422, sync_res.text)
        self.assertEqual(sync_res.json()["error"]["code"], "API_CREDENTIALS_REQUIRED")

        orig_settings = app.state.settings
        app.state.settings = replace(orig_settings, stripe_secret_key="sk_test_env_preset_1234")
        try:
            res2 = client.get("/api/sync/official-api/connections")
            items2 = {item["provider"]: item for item in res2.json()["items"]}
            self.assertTrue(items2["stripe_api"]["configured"])
            self.assertTrue(items2["stripe_api"]["uses_env_default"])
            self.assertNotIn("sk_test_env_preset_1234", res2.text)
        finally:
            app.state.settings = orig_settings

    def test_alipay_rsa2_signing_sync_and_idempotency(self) -> None:
        client, csrf, uid = self._create_user_and_login("api_alipay")
        put_res = client.put(
            "/api/sync/official-api/connections/alipay_openapi",
            headers={"X-CSRF-Token": csrf},
            json={
                "app_id": "9021000140000099",
                "private_key": self._private_pem,
            },
        )
        self.assertEqual(put_res.status_code, 200, put_res.text)
        self.assertTrue(put_res.json()["configured"])
        self.assertNotIn("PRIVATE KEY", put_res.text)

        # 验证数据库中没有明文私钥
        with app.state.session_factory() as db:
            row = db.scalar(
                select(models.ApiBillConnection).where(
                    models.ApiBillConnection.user_id == uid,
                    models.ApiBillConnection.provider == "alipay_openapi",
                )
            )
            self.assertIsNotNone(row)
            self.assertNotIn("PRIVATE KEY", row.encrypted_credentials)

        captured_params: list[dict[str, str]] = []

        def fake_transport(req: HttpRequest) -> HttpResponse:
            parsed = dict(urllib.parse.parse_qsl(req.body.decode("utf-8")))
            captured_params.append(parsed)
            # 用公钥真实验证 RSA2 签名
            sign = parsed["sign"]
            unsigned = "&".join(
                f"{k}={v}" for k, v in sorted(parsed.items()) if k != "sign" and v != ""
            )
            self._public_key.verify(
                base64.b64decode(sign),
                unsigned.encode("utf-8"),
                padding.PKCS1v15(),
                hashes.SHA256(),
            )
            payload = {
                "alipay_data_bill_accountlog_query_response": {
                    "code": "10000",
                    "msg": "Success",
                    "detail_list": [
                        {
                            "account_log_id": "202612010001",
                            "trans_dt": "2026-12-01 12:30:00",
                            "trans_amount": "-36.50",
                            "direction": "支出",
                            "type": "交易",
                            "other_account": "星巴克咖啡",
                            "trans_memo": "拿铁",
                        },
                        {
                            "account_log_id": "202612020002",
                            "trans_dt": "2026-12-02 09:00:00",
                            "trans_amount": "15.00",
                            "direction": "收入",
                            "type": "交易退款",
                            "other_account": "瑞幸咖啡",
                            "trans_memo": "退款",
                        },
                    ],
                }
            }
            return HttpResponse(
                status_code=200,
                headers={"alipay-trace-id": "trace-alipay-001"},
                body=json.dumps(payload).encode("utf-8"),
            )

        with patch.object(official_api_sync, "_default_http_transport", side_effect=fake_transport):
            sync1 = client.post(
                "/api/sync/official-api/connections/alipay_openapi/sync",
                headers={"X-CSRF-Token": csrf},
                json={"target_month": "2026-12"},
            )
            self.assertEqual(sync1.status_code, 200, sync1.text)
            body1 = sync1.json()
            self.assertEqual(body1["trace_id"], "trace-alipay-001")
            self.assertEqual(body1["fetched_count"], 2)
            self.assertEqual(body1["imported_count"], 2)
            self.assertEqual(body1["skipped_duplicate_count"], 0)
            self.assertEqual(captured_params[0]["sign_type"], "RSA2")

            # 第二次同步完全幂等跳过
            sync2 = client.post(
                "/api/sync/official-api/connections/alipay_openapi/sync",
                headers={"X-CSRF-Token": csrf},
                json={"target_month": "2026-12"},
            )
            self.assertEqual(sync2.status_code, 200, sync2.text)
            body2 = sync2.json()
            self.assertEqual(body2["imported_count"], 0)
            self.assertEqual(body2["skipped_duplicate_count"], 2)

        runs = client.get("/api/sync/runs?source=alipay")
        self.assertEqual(runs.status_code, 200)
        self.assertEqual(len(runs.json()["items"]), 2)

    def test_plaid_sandbox_auto_token_cursor_and_credit_card(self) -> None:
        client, csrf, _uid = self._create_user_and_login("api_plaid")
        acct = client.post(
            "/api/accounts",
            headers={"X-CSRF-Token": csrf},
            json={
                "bank_code": "cmb",
                "alias": "招行双币卡",
                "card_last4": "8899",
                "account_type": "credit",
            },
        )
        self.assertEqual(acct.status_code, 201, acct.text)
        account_id = acct.json()["id"]

        put_res = client.put(
            "/api/sync/official-api/connections/plaid_sandbox",
            headers={"X-CSRF-Token": csrf},
            json={"client_id": "plaid_cid_123", "secret": "plaid_sec_456"},
        )
        self.assertEqual(put_res.status_code, 200, put_res.text)

        calls: list[str] = []

        def fake_plaid(req: HttpRequest) -> HttpResponse:
            path = urllib.parse.urlparse(req.url).path
            calls.append(path)
            if path == "/sandbox/public_token/create":
                return HttpResponse(200, {}, json.dumps({"public_token": "public-sandbox-1"}).encode())
            if path == "/item/public_token/exchange":
                return HttpResponse(
                    200, {}, json.dumps({"access_token": "access-sandbox-xyz", "request_id": "req-ex"}).encode()
                )
            if path == "/accounts/get":
                return HttpResponse(
                    200,
                    {},
                    json.dumps(
                        {
                            "accounts": [{"account_id": "acc_cc", "name": "Plaid Credit Card", "mask": "3333"}],
                            "request_id": "req-acct",
                        }
                    ).encode(),
                )
            if path == "/transactions/sync":
                body = json.loads(req.body.decode("utf-8"))
                if body.get("cursor") == "cur-1":
                    return HttpResponse(
                        200,
                        {},
                        json.dumps({"added": [], "next_cursor": "cur-1", "request_id": "req-sync-2"}).encode(),
                    )
                return HttpResponse(
                    200,
                    {},
                    json.dumps(
                        {
                            "added": [
                                {
                                    "transaction_id": "plaid_tx_1",
                                    "account_id": "acc_cc",
                                    "date": "2026-12-03",
                                    "amount": 10.0,
                                    "iso_currency_code": "USD",
                                    "merchant_name": "Starbucks",
                                    "personal_finance_category": {"primary": "FOOD_AND_DRINK"},
                                }
                            ],
                            "next_cursor": "cur-1",
                            "request_id": "req-sync-1",
                        }
                    ).encode(),
                )
            raise AssertionError(f"Unexpected path: {path}")

        with patch.object(official_api_sync, "_default_http_transport", side_effect=fake_plaid):
            res1 = client.post(
                "/api/sync/official-api/connections/plaid_sandbox/sync",
                headers={"X-CSRF-Token": csrf},
                json={"account_id": account_id},
            )
            self.assertEqual(res1.status_code, 200, res1.text)
            self.assertEqual(res1.json()["trace_id"], "req-sync-1")
            self.assertEqual(res1.json()["imported_count"], 1)
            self.assertEqual(res1.json()["sample_records"][0]["amount_fen"], 7200)

            # 第二次同步不再调 /sandbox/public_token/create，而是使用持久化游标 cur-1
            calls.clear()
            res2 = client.post(
                "/api/sync/official-api/connections/plaid_sandbox/sync",
                headers={"X-CSRF-Token": csrf},
                json={"account_id": account_id},
            )
            self.assertEqual(res2.status_code, 200, res2.text)
            self.assertNotIn("/sandbox/public_token/create", calls)
            self.assertEqual(res2.json()["fetched_count"], 0)

    def test_stripe_test_sync_and_cross_user_isolation(self) -> None:
        client_a, csrf_a, _uid_a = self._create_user_and_login("api_stripe_a")
        client_b, csrf_b, _uid_b = self._create_user_and_login("api_stripe_b")

        client_a.put(
            "/api/sync/official-api/connections/stripe_api",
            headers={"X-CSRF-Token": csrf_a},
            json={"secret": "sk_test_secret_user_a"},
        )

        # 用户 B 看不到用户 A 的配置
        b_list = client_b.get("/api/sync/official-api/connections")
        b_stripe = next(i for i in b_list.json()["items"] if i["provider"] == "stripe_api")
        self.assertFalse(b_stripe["configured"])

        def fake_stripe(req: HttpRequest) -> HttpResponse:
            self.assertEqual(req.headers.get("Authorization"), "Bearer sk_test_secret_user_a")
            path = urllib.parse.urlparse(req.url).path
            if path == "/v1/balance":
                return HttpResponse(
                    200,
                    {"request-id": "req_stripe_bal_1"},
                    json.dumps({"available": [{"amount": 1000, "currency": "usd"}]}).encode(),
                )
            if path == "/v1/balance_transactions":
                return HttpResponse(
                    200,
                    {"request-id": "req_stripe_tx_1"},
                    json.dumps(
                        {
                            "data": [
                                {
                                    "id": "txn_123456",
                                    "amount": 2500,
                                    "currency": "cny",
                                    "type": "charge",
                                    "created": 1764662400,
                                    "description": "订单收款",
                                },
                                {
                                    "id": "txn_123457",
                                    "amount": -500,
                                    "currency": "cny",
                                    "type": "refund",
                                    "created": 1764662500,
                                    "description": "部分退款",
                                },
                            ]
                        }
                    ).encode(),
                )
            raise AssertionError(path)

        with patch.object(official_api_sync, "_default_http_transport", side_effect=fake_stripe):
            test_res = client_a.post(
                "/api/sync/official-api/connections/stripe_api/test",
                headers={"X-CSRF-Token": csrf_a},
            )
            self.assertEqual(test_res.status_code, 200, test_res.text)
            self.assertEqual(test_res.json()["trace_id"], "req_stripe_bal_1")

            sync_res = client_a.post(
                "/api/sync/official-api/connections/stripe_api/sync",
                headers={"X-CSRF-Token": csrf_a},
                json={},
            )
            self.assertEqual(sync_res.status_code, 200, sync_res.text)
            self.assertEqual(sync_res.json()["trace_id"], "req_stripe_tx_1")
            self.assertEqual(sync_res.json()["imported_count"], 2)

    def test_missing_or_invalid_api_time_stays_unset(self) -> None:
        for value, code in ((None, "TIME_MISSING"), ("   ", "TIME_MISSING"), ("2026-02-30", "INVALID_TIME")):
            with self.subTest(value=value):
                alipay = official_api_sync._parse_alipay_records(
                    {"detail_list": [{"trans_amount": "-5.00", "trans_dt": value}]}
                )
                plaid = official_api_sync._parse_plaid_records(
                    {"added": [{"amount": 5, "date": value}]}, {}, 7.2
                )
                stripe = official_api_sync._parse_stripe_records(
                    {"data": [{"amount": 500, "created": value}]}, 7.2
                )
                for rows in (alipay, plaid, stripe):
                    self.assertEqual(len(rows), 1)
                    self.assertIsNone(rows[0].occurred_at)
                    self.assertEqual(rows[0].issues[0].code, code)
                    self.assertEqual(rows[0].issues[0].row_id, rows[0].row_id)
                    self.assertEqual(rows[0].issues[0].field, "occurred_at")

        for value in (0, -1, True, 1764662400.5, 1764662400000):
            with self.subTest(created=value):
                draft, = official_api_sync._parse_stripe_records(
                    {"data": [{"amount": 500, "created": value}]}, 7.2
                )
                self.assertIsNone(draft.occurred_at)
                self.assertEqual(draft.issues[0].code, "INVALID_TIME")

    def test_mixed_api_times_require_review_before_confirmation(self) -> None:
        client, csrf, uid = self._create_user_and_login("api_time_review")
        headers = {"X-CSRF-Token": csrf}
        endpoint = "/api/sync/official-api/connections/stripe_api"
        saved = client.put(endpoint, headers=headers, json={"secret": "sk_test_time_review"})
        self.assertEqual(saved.status_code, 200, saved.text)
        payload = {"data": [
            {"id": "txn_ok", "amount": 500, "currency": "cny", "created": 1764662400},
            {"id": "txn_missing", "amount": 600, "currency": "cny"},
            {"id": "txn_invalid", "amount": 700, "currency": "cny", "created": "bad-date"},
        ]}
        reply = HttpResponse(200, {}, json.dumps(payload).encode())
        with patch.object(official_api_sync, "_default_http_transport", return_value=reply):
            sync = client.post(f"{endpoint}/sync", headers=headers, json={})
        self.assertEqual(sync.status_code, 200, sync.text)
        result = sync.json()
        self.assertEqual(result["status"], "needs_review")
        self.assertEqual(result["needs_review_count"], 3)
        self.assertEqual(result["imported_count"], 0)
        self.assertEqual(result["sample_records"][1]["occurred_at"], "")
        with app.state.session_factory() as db:
            self.assertIsNone(db.scalar(select(models.Transaction.id).where(models.Transaction.user_id == uid)))

        url = f"/api/imports/{result['batch_id']}"
        preview = client.get(url)
        self.assertEqual(preview.status_code, 200, preview.text)
        batch = preview.json()
        self.assertEqual(batch["status"], "pending_review")
        rows = batch["rows"]
        self.assertTrue(rows[0]["occurred_at"].endswith("+08:00"))
        for row, code in zip(rows[1:], ("TIME_MISSING", "INVALID_TIME"), strict=True):
            self.assertIsNone(row["occurred_at"])
            issue = next(i for i in row["issues"] if i["field"] == "occurred_at")
            self.assertEqual(issue["code"], code)
            self.assertIn(issue, batch["issues"])

        fields = ("source_transaction_id", "occurred_at", "amount_fen", "currency",
                  "flow_type", "merchant", "description", "category")
        confirm = {
            "request_id": str(uuid.uuid4()),
            "expected_version": batch["version"],
            "rows": [
                {"row_id": row["row_id"], "transaction": {k: row[k] for k in fields}}
                for row in rows
            ],
        }
        rejected = client.post(f"{url}/confirm", headers=headers, json=confirm)
        self.assertEqual(rejected.status_code, 422, rejected.text)
        for i in (1, 2):
            confirm["rows"][i]["transaction"]["occurred_at"] = f"2025-12-0{i}T10:00:00+08:00"
        accepted = client.post(f"{url}/confirm", headers=headers, json=confirm)
        self.assertEqual(accepted.status_code, 200, accepted.text)
        self.assertEqual(accepted.json()["created_count"], 3)
        replay = client.post(f"{url}/confirm", headers=headers, json=confirm)
        self.assertEqual(replay.status_code, 200, replay.text)
        self.assertEqual(replay.json(), accepted.json())

    def test_seed_demo_if_missing_and_spa_fallback(self) -> None:
        from app.config import REPO_ROOT  # noqa: PLC0415

        _client, _csrf, _uid = self._create_user_and_login("demo_existing")
        with patch.object(seed_demo, "load_settings", return_value=app.state.settings):
            rc = seed_demo.main(
                ["--username", "demo_existing", "--password", "Any@1234", "--if-missing"]
            )
        self.assertEqual(rc, 0)

        with patch.dict(os.environ, {"SERVE_WEB_DIST": "1"}):
            dist_app = create_app(
                replace(app.state.settings, serve_web_dist=True, import_worker_enabled=False)
            )
            dist_client = TestClient(dist_app)
            api_404 = dist_client.get("/api/nonexistent-route")
            self.assertEqual(api_404.status_code, 404)
            if (REPO_ROOT / "web" / "dist" / "index.html").is_file():
                spa_res = dist_client.get("/sync")
                self.assertEqual(spa_res.status_code, 200)
                self.assertIn("<html", spa_res.text.lower())


if __name__ == "__main__":
    unittest.main()
