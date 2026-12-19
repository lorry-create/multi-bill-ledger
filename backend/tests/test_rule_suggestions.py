"""本地分类规则建议的 HTTP 鉴权、扫描边界和采纳事务。"""

from __future__ import annotations

import dataclasses
import os
import tempfile
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault("DATABASE_URL", "sqlite+pysqlite:///:memory:")
os.environ.setdefault("SESSION_SECRET", "rule-suggestions-test-session")
os.environ.setdefault("DATA_ENCRYPTION_KEY", "rule-suggestions-test-data")

from app import models
from app.config import load_settings
from app.crypto import encrypt_json
from app.db import Base, utcnow
from app.main import create_app
from app.security import hash_password

SCAN = "/api/classification-rules/suggestions/scan"
APPLY = "/api/classification-rules/suggestions/apply"
RULES = "/api/classification-rules"
PASSWORD = "rule-suggestions-test-password"


class RuleSuggestionApiTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = self.enterContext(tempfile.TemporaryDirectory(prefix="rule-suggestions-"))
        settings = dataclasses.replace(
            load_settings(), database_url=f"sqlite+pysqlite:///{Path(directory, 'test.db').as_posix()}",
            intelligence_provider="fallback-rules", cookie_secure=False, import_worker_enabled=False,
        )
        self.key = settings.data_encryption_key
        self.app = create_app(settings)
        self.addCleanup(self.app.state.engine.dispose)
        Base.metadata.create_all(self.app.state.engine)
        self.factory = self.app.state.session_factory
        with self.factory.begin() as db:
            db.add_all(models.User(id=user, username=user, password_hash=hash_password(PASSWORD))
                       for user in ("suggest_a", "suggest_b"))
        self.client, self.csrf = self._login("suggest_a")

    def _login(self, username: str) -> tuple[TestClient, dict[str, str]]:
        client = TestClient(self.app)
        self.addCleanup(client.close)
        response = client.post("/api/auth/login", json={"username": username, "password": PASSWORD})
        self.assertEqual(response.status_code, 200, response.text)
        return client, {"X-CSRF-Token": response.json()["csrf_token"]}

    def _add_transaction(
        self, merchant: str, *, user: str = "suggest_a", source: str = "bank", flow: str = "expense",
        description: str = "", status: str = "confirmed", unreadable: bool = False,
    ) -> str:
        transaction_id = str(uuid.uuid4())
        stored = {
            "merchant": merchant, "description": description, "amount_fen": 850,
            "category": "pending", "flow_type": flow,
        }
        with self.factory.begin() as db:
            db.add(models.Transaction(
                id=transaction_id, user_id=user, source=source, flow_type=flow, category="pending",
                month_index="2024-01", status=status, dedupe_digest=transaction_id,
                encrypted_payload="corrupt" if unreadable else encrypt_json(self.key, stored),
            ))
        return transaction_id

    def _create_rule(self, merchant: str, *, enabled: bool, category: str = "dining") -> dict:
        response = self.client.post(RULES, headers=self.csrf, json={
            "source": "bank", "merchant": merchant, "category": category, "enabled": enabled,
        })
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def _scan(self, **body) -> dict:
        response = self.client.post(SCAN, headers=self.csrf, json=body)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        return response.json()

    def _apply(self, *items: dict):
        return self.client.post(APPLY, headers=self.csrf, json={"items": items})

    @staticmethod
    def _selection(item: dict, category: str = "shopping") -> dict:
        return {"candidate_token": item["candidate_token"], "category": category}

    def test_both_interfaces_require_session_and_csrf(self) -> None:
        with TestClient(self.app) as anonymous:
            for path, body in ((SCAN, {}), (APPLY, {"items": [{"candidate_token": "bad", "category": "dining"}]})):
                self.assertEqual(401, anonymous.post(path, json=body).status_code)
                self.assertEqual(403, self.client.post(path, json=body).status_code)
        self.assertEqual(422, self.client.post(SCAN, headers=self.csrf, json={"mode": None}).status_code)

    def test_scan_only_reads_confirmed_owned_transactions_and_never_calls_ai(self) -> None:
        with self.factory.begin() as db:
            db.add(models.ImportBatch(
                id=str(uuid.uuid4()), user_id="suggest_a", source="bank", ingestion_method="file",
                status="pending_review", encrypted_rows=encrypt_json(self.key, {"rows": [{"merchant": "待核对咖啡"}]}),
            ))
        self._add_transaction("排队阶段咖啡", status="pending_review")
        self._add_transaction("仅乙账号咖啡", user="suggest_b")
        empty = self._scan()
        self.assertEqual(([], None, 0), (empty["items"], empty["expires_at"], empty["scope"]["scanned_count"]))
        self._add_transaction("瑞幸咖啡")
        with patch("app.intelligence.deepseek.DeepSeekIntelligence._request_public_catalog", side_effect=AssertionError):
            response = self._scan(mode="allow_ai")
        self.assertEqual(("local", "disabled", 1), (response["mode"], response["ai_status"], response["scope"]["scanned_count"]))
        self.assertEqual(["瑞幸咖啡"], [item["merchant_normalized"] for item in response["items"]])

    def test_channels_wrappers_and_sensitive_keys_are_filtered_and_dictionary_matches(self) -> None:
        for channel in ("支付宝（中国）网络技术有限公司", "财付通", "网联/银联清算", "支付宝-瑞幸咖啡",
                        "财付通：某咖啡店", "支付宝（瑞幸咖啡）", "【财付通】某咖啡店"):
            self._add_transaction(channel, description="咖啡 · 余额 1154.86")
        self._add_transaction("瑞幸咖啡", description="支付方式：支付宝 · 余额 1154.86")
        self._add_transaction("瑞幸咖啡", flow="refund")
        self._add_transaction("瑞幸咖啡", source="wechat")
        self._add_transaction("西街小店", description="咖啡 · 余额 1154.86 · 订单号 998877665544")
        self._add_transaction("市区地铁")
        self._add_transaction("咖啡 账号 123456789")
        self._add_transaction("同屋咖啡", description="咖啡 · 地铁")
        self._add_transaction("兼营咖啡")
        self._add_transaction("兼营咖啡", flow="income")
        response = self._scan()
        self.assertEqual(7, response["exclusions"]["aggregator_transactions"])
        self.assertEqual(7, response["exclusions"]["aggregator_merchants"])
        self.assertEqual(1, response["exclusions"]["ambiguous_merchants"])
        self.assertEqual(3, response["exclusions"]["ineligible_transactions"])
        actual = {(item["source"], item["merchant_normalized"]): (item["suggested_category"], item["match_count"])
                  for item in response["items"]}
        self.assertEqual({("bank", "瑞幸咖啡"): ("dining", 1), ("wechat", "瑞幸咖啡"): ("dining", 1),
                          ("bank", "西街小店"): ("dining", 1), ("bank", "市区地铁"): ("transport", 1)}, actual)
        self.assertNotIn("1154.86", str(response))
        self.assertNotIn("998877665544", str(response))
        self.assertEqual([], self.client.get(RULES).json()["items"])

    def test_active_and_disabled_rules_are_skipped_without_overwriting(self) -> None:
        self._add_transaction("瑞幸咖啡")
        self._add_transaction("市区地铁")
        preview = self._scan()["items"]
        active = self._create_rule("瑞幸咖啡", enabled=True)
        disabled = self._create_rule("市区地铁", enabled=False, category="transport")
        preview_response = self._scan()
        self.assertEqual([], preview_response["items"])
        self.assertEqual(2, preview_response["exclusions"]["existing_rule_merchants"])
        response = self._apply(*(self._selection(item) for item in preview))
        self.assertEqual(200, response.status_code, response.text)
        self.assertEqual(2, response.json()["already_exists_count"])
        self.assertCountEqual([active, disabled], self.client.get(RULES).json()["items"])

    def test_token_expiry_tampering_and_cross_account(self) -> None:
        self._add_transaction("瑞幸咖啡")
        item = self._selection(self._scan()["items"][0])
        other, csrf = self._login("suggest_b")
        response = other.post(APPLY, headers=csrf, json={"items": [item]})
        self.assertEqual((404, "RULE_SUGGESTION_NOT_FOUND"), (response.status_code, response.json()["error"]["code"]))
        original = item["candidate_token"]
        changed_char = "A" if original[3] != "A" else "B"
        for invalid in (original + "!", original[:3] + changed_char + original[4:]):
            response = self._apply(item | {"candidate_token": invalid})
            self.assertEqual((404, "RULE_SUGGESTION_NOT_FOUND"), (response.status_code, response.json()["error"]["code"]))
        with patch("app.services.rule_suggestions.utcnow", return_value=utcnow() + timedelta(minutes=16)):
            response = self._apply(item)
        self.assertEqual((409, "RULE_SUGGESTION_EXPIRED"), (response.status_code, response.json()["error"]["code"]))
        self.assertEqual([], other.get(RULES).json()["items"])
        self.assertEqual([], self.client.get(RULES).json()["items"])

    def test_edit_category_bulk_apply_retry_and_duplicate_input_are_idempotent(self) -> None:
        transaction_id = self._add_transaction("瑞幸咖啡")
        self._add_transaction("市区地铁")
        self._add_transaction("希岸酒店")
        with self.factory() as db:
            original = db.get(models.Transaction, transaction_id).encrypted_payload
        preview = {item["merchant_normalized"]: item for item in self._scan()["items"]}
        coffee = self._selection(preview["瑞幸咖啡"], "shopping")
        metro = self._selection(preview["市区地铁"], "transport")
        accepted = self._apply(coffee, metro, coffee)
        self.assertEqual(200, accepted.status_code, accepted.text)
        self.assertEqual(accepted.headers["Cache-Control"], "no-store")
        self.assertEqual(["created", "created", "duplicate_request"], [item["outcome"] for item in accepted.json()["items"]])
        replay = self._apply(coffee, metro, coffee).json()
        self.assertEqual((0, 2, 1), (replay["created_count"], replay["already_exists_count"], replay["duplicate_request_count"]))
        stored = self.client.get(RULES).json()["items"]
        self.assertEqual({"瑞幸咖啡": "shopping", "市区地铁": "transport"}, {item["merchant_normalized"]: item["category"] for item in stored})
        self.assertTrue(all(item["version"] == 1 for item in stored))
        with self.factory() as db:
            self.assertEqual(original, db.get(models.Transaction, transaction_id).encrypted_payload)

    def test_stale_candidate_and_conflicting_edits_reject_the_whole_batch(self) -> None:
        self._add_transaction("瑞幸咖啡")
        metro_id = self._add_transaction("市区地铁")
        preview = {item["merchant_normalized"]: item for item in self._scan()["items"]}
        coffee = self._selection(preview["瑞幸咖啡"])
        metro = self._selection(preview["市区地铁"])
        self.assertEqual(422, self._apply(coffee, coffee | {"category": "transport"}).status_code)
        self.assertEqual(422, self._apply(coffee | {"category": "pending"}).status_code)
        with self.factory.begin() as db:
            db.get(models.Transaction, metro_id).status = "void"
        response = self._apply(coffee, metro)
        self.assertEqual((409, "RULE_SUGGESTION_STALE"), (response.status_code, response.json()["error"]["code"]))
        self.assertEqual([], self.client.get(RULES).json()["items"])

    def test_same_owner_concurrent_adoption_inserts_once_and_other_owner_keeps_rule(self) -> None:
        self._add_transaction("瑞幸咖啡")
        self._add_transaction("瑞幸咖啡", user="suggest_b")
        other, csrf_other = self._login("suggest_b")
        response = other.post(RULES, headers=csrf_other, json={"source": "bank", "merchant": "瑞幸咖啡", "category": "dining"})
        self.assertEqual(200, response.status_code, response.text)
        item = self._selection(self._scan()["items"][0])
        same_owner, csrf_same = self._login("suggest_a")
        with ThreadPoolExecutor(max_workers=2) as pool:
            requests = [pool.submit(client.post, APPLY, headers=headers, json={"items": [item]})
                        for client, headers in ((self.client, self.csrf), (same_owner, csrf_same))]
            responses = [future.result() for future in requests]
        self.assertEqual([200, 200], [response.status_code for response in responses])
        self.assertEqual([0, 1], sorted(response.json()["created_count"] for response in responses))
        self.assertEqual(["shopping"], [rule["category"] for rule in self.client.get(RULES).json()["items"]])
        self.assertEqual(["dining"], [rule["category"] for rule in other.get(RULES).json()["items"]])

    def test_scan_is_bounded_and_protects_against_unreadable_existing_rules(self) -> None:
        self._add_transaction("最早地铁")
        self._add_transaction("咖啡", unreadable=True)
        self._add_transaction("最近瑞幸")
        self._add_transaction("近来地铁")
        with patch("app.services.rule_suggestions._SCAN_LIMIT", 3), patch("app.services.rule_suggestions._CANDIDATE_LIMIT", 1):
            result = self._scan()
        self.assertEqual((3, True), (result["scope"]["scanned_count"], result["scope"]["truncated"]))
        self.assertTrue(result["candidate_limit_reached"])
        self.assertEqual(1, result["exclusions"]["unreadable_transactions"])
        candidate = self._selection(result["items"][0])
        with self.factory.begin() as db:
            db.add(models.ClassificationRule(id=str(uuid.uuid4()), user_id="suggest_a", source="bank", encrypted_payload="corrupt"))
        self.assertEqual(503, self.client.post(SCAN, headers=self.csrf, json={}).status_code)
        self.assertEqual(503, self._apply(candidate).status_code)
