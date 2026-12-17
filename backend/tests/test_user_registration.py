"""Account registration and recovery tests using an isolated database."""
import dataclasses
import os
import tempfile
import unittest
import uuid
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault("SESSION_SECRET", "account-access-test-only")
os.environ.setdefault("DATA_ENCRYPTION_KEY", "account-access-key-test-only")
_DEFAULT_DIR = tempfile.mkdtemp(prefix="ledger_registration_test_")
os.environ.setdefault("DATABASE_URL", "sqlite+pysqlite:///" + (Path(_DEFAULT_DIR) / "default.db").as_posix())

from fastapi.testclient import TestClient
from sqlalchemy import select
from app import models
from app.config import load_settings
from app.crypto import decrypt_json
from app.db import Base, utcnow
from app.main import create_app
from app.security import hash_password, verify_password


class AccountAccessTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        settings = dataclasses.replace(load_settings(), import_worker_enabled=False,
            database_url="sqlite+pysqlite:///" + (Path(self.temp.name) / "test.db").as_posix(),
            intelligence_provider="fallback-rules", cookie_secure=False)
        self.app = create_app(settings)
        Base.metadata.create_all(self.app.state.engine)
        self.client = TestClient(self.app)
        self.key = settings.data_encryption_key
        self.password = "CorrectPassword123"

    def tearDown(self):
        self.client.close()
        self.app.state.engine.dispose()
        self.temp.cleanup()

    def payload(self, purpose="register", username="new_user"):
        answers = []
        with patch("app.routers.account_access.captcha_image",
                   side_effect=lambda answer: answers.append(answer) or "data:image/png;base64,TEST"):
            response = self.client.get("/api/auth/captcha", params={"purpose": purpose})
        self.assertEqual(200, response.status_code, response.text)
        self.assertEqual("no-store", response.headers["cache-control"])
        return {"username": username, "phone": "13800138000", "password": self.password,
                "confirm_password": self.password, "captcha_id": response.json()["captcha_id"],
                "captcha": answers[0].lower()}

    def test_registration_login_reset_and_session_revocation(self):
        data = self.payload()
        self.assertEqual(201, self.client.post("/api/auth/register", json=data).status_code)
        with self.app.state.session_factory() as db:
            user = db.scalar(select(models.User))
            identity = db.get(models.UserIdentity, user.id)
            self.assertNotEqual(data["username"], user.username)
            self.assertNotIn(data["phone"], identity.encrypted_identity)
            self.assertNotIn(data["username"], identity.encrypted_identity)
            self.assertEqual(data["username"], decrypt_json(self.key, identity.encrypted_identity)["username"])
            self.assertTrue(verify_password(self.password, user.password_hash))
            self.assertNotEqual(self.password, user.password_hash)
            user_id = user.id
        login = self.client.post("/api/auth/login", json={"username":data["username"], "password":self.password})
        self.assertEqual(200, login.status_code)
        self.assertEqual(data["username"], self.client.get("/api/auth/me").json()["user"]["username"])
        token = self.client.post("/api/sync/tokens", json={"name":"test"}, headers={"X-CSRF-Token":login.json()["csrf_token"]})
        self.assertEqual(201, token.status_code)
        bad = self.payload("reset")
        bad["phone"] = "13900139000"
        self.assertEqual(400, self.client.post("/api/auth/reset-password",json=bad).status_code)
        self.assertEqual(200, self.client.get("/api/auth/me").status_code)
        recovery = self.payload("reset")
        recovery["password"] = recovery["confirm_password"] = "Replacement456"
        self.assertEqual(200, self.client.post("/api/auth/reset-password",json=recovery).status_code)
        self.assertEqual(401, self.client.get("/api/auth/me").status_code)
        self.assertEqual(401, self.client.post("/api/auth/login", json={"username":data["username"],"password":self.password}).status_code)
        self.assertEqual(200, self.client.post("/api/auth/login", json={"username":data["username"],"password":"Replacement456"}).status_code)
        with self.app.state.session_factory() as db:
            self.assertTrue(verify_password("Replacement456",db.get(models.User,user_id).password_hash))
            self.assertIsNotNone(db.get(models.SyncToken,token.json()["id"]).revoked_at)

    def test_captcha_reuse_expiration_and_purpose(self):
        data = self.payload()
        wrong = dict(data, captcha="00000")
        self.assertEqual(422, self.client.post("/api/auth/register",json=wrong).status_code)
        self.assertEqual(422, self.client.post("/api/auth/register",json=data).status_code)
        expired = self.payload(username="expired_user")
        with self.app.state.session_factory() as db:
            db.get(models.AuthCaptcha,expired["captcha_id"]).expires_at=utcnow()-timedelta(seconds=1)
            db.commit()
        self.assertEqual(422,self.client.post("/api/auth/register",json=expired).status_code)
        cross = self.payload("reset",username="purpose_user")
        self.assertEqual(422,self.client.post("/api/auth/register",json=cross).status_code)
        mismatch = self.payload(username="mismatch_user")
        mismatch["confirm_password"]="Different123"
        self.assertEqual(422,self.client.post("/api/auth/register",json=mismatch).status_code)

    def test_duplicate_and_legacy_account(self):
        self.assertEqual(201,self.client.post("/api/auth/register",json=self.payload()).status_code)
        self.assertEqual(409,self.client.post("/api/auth/register",json=self.payload()).status_code)
        with self.app.state.session_factory() as db:
            db.add(models.User(id=str(uuid.uuid4()),username="demo_legacy",password_hash=hash_password(self.password)))
            db.commit()
        self.assertEqual(409,self.client.post("/api/auth/register",json=self.payload(username="demo_legacy")).status_code)
        self.assertEqual(200,self.client.post("/api/auth/login",json={"username":"demo_legacy","password":self.password}).status_code)
        self.assertEqual("demo_legacy",self.client.get("/api/auth/me").json()["user"]["username"])
        self.assertEqual(400,self.client.post("/api/auth/reset-password",json=self.payload("reset","demo_legacy")).status_code)

    def test_account_reset_attempt_limit(self):
        for i in range(6):
            response=self.client.post("/api/auth/reset-password",json=self.payload("reset","missing_user"))
            self.assertEqual(429 if i==5 else 400,response.status_code)
