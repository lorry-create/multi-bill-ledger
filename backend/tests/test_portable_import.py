"""仅使用合成导出文件：纯浏览器收单，不依赖 agent/ 或第三方账户。"""

from __future__ import annotations

import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pyzipper
from fastapi.testclient import TestClient
from sqlalchemy import func, select

# app.main 的模块级应用也只能指向隔离的测试配置。
# TestClient 的路由与建表可能分属不同线程，不能使用连接级 :memory: 数据库。
_APP_DIR = tempfile.TemporaryDirectory(prefix="portable_app_", ignore_cleanup_errors=True)
_APP_DATABASE = "sqlite+pysqlite:///" + (Path(_APP_DIR.name) / "default.db").as_posix()
with patch.dict(os.environ, APP_ENV="test", DATABASE_URL=_APP_DATABASE,
                SESSION_SECRET="test-only-session", DATA_ENCRYPTION_KEY="test-only-encryption"):
    from app import models
    from app.config import load_settings
    from app.db import Base
    from app.intelligence.factory import build_intelligence
    from app.main import create_app
    from app.routers.account_access import captcha_image
    from app.services.worker import ImportWorker

SAMPLES = Path(__file__).resolve().parents[2] / "fixtures" / "real_format_samples"
NAMES = {"wechat": "微信支付账单明细_演示.csv", "alipay": "alipay_record_demo.csv"}
URL = "/api/sync/browser/ingest-file"


class PortableImportTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with patch.dict(os.environ, {
            "APP_ENV": "portable", "IMPORT_WORKER_ENABLED": "0",
            "DATABASE_URL": "sqlite+pysqlite:///" + (Path(tmp.name) / "test.db").as_posix(),
            "SESSION_SECRET": "test-only-session", "DATA_ENCRYPTION_KEY": "test-only-encryption",
            "INTELLIGENCE_PROVIDER": "fallback-rules",
        }, clear=True), patch("app.config.Path.is_file", side_effect=AssertionError(".env lookup")):
            settings = load_settings()
        self.assertFalse(settings.allow_test_doubles)
        self.assertFalse(settings.deepseek_api_key or settings.alipay_openapi_private_key)
        self.app = create_app(settings)
        self.addCleanup(self.app.state.engine.dispose)
        Base.metadata.create_all(self.app.state.engine)
        provider = build_intelligence("fallback-rules")
        self.app.state.intelligence_provider = provider
        self.worker = ImportWorker(self.app.state.session_factory, provider, settings)

    def register(self, number):
        client = TestClient(self.app)
        self.addCleanup(client.close)
        # 测试中记录图片渲染器收到的合成字符，注册仍走一次性校验与真实登录流程。
        with patch("app.routers.account_access.captcha_image", wraps=captcha_image) as draw:
            captcha = client.get("/api/auth/captcha?purpose=register")
        self.assertEqual(200, captcha.status_code)
        credentials = {"username": f"demo_{number}", "password": "TestOnly2026"}
        result = client.post("/api/auth/register", json={
            **credentials, "phone": f"1380000000{number}", "confirm_password": credentials["password"],
            "captcha_id": captcha.json()["captcha_id"], "captcha": draw.call_args.args[0],
        })
        self.assertEqual(201, result.status_code, result.text)
        login = client.post("/api/auth/login", json=credentials)
        self.assertEqual(200, login.status_code, login.text)
        client.headers["X-CSRF-Token"] = login.json()["csrf_token"]
        return client

    def upload(self, client, source, name, content, password=None):
        data = {"source": source}
        if password is not None:
            data["file_password"] = password
        return client.post(URL, data=data, files={"file": (name, content)})

    def count(self, model):
        with self.app.state.session_factory() as db:
            return db.scalar(select(func.count()).select_from(model))

    def test_two_sources_require_review_even_with_auto_confirm_enabled(self):
        client = self.register(1)
        for source, name in NAMES.items():
            with self.subTest(source=source):
                config = client.patch(f"/api/sync/connectors/{source}",
                                      json={"enabled": True, "auto_confirm": True})
                self.assertEqual(200, config.status_code, config.text)
                self.assertTrue(config.json()["auto_confirm"])
                content = (SAMPLES / f"{source}_export_sample.csv").read_bytes()
                sent = self.upload(client, source, name, content)
                self.assertEqual(202, sent.status_code, sent.text)
                accepted = sent.json()
                self.assertTrue(self.worker.tick())
                run = client.get(accepted["poll_url"]).json()
                self.assertEqual("needs_review", run["status"], run)
                self.assertEqual(6, run["needs_review_count"])
                self.assertEqual(0, run["imported_count"])
                batch = client.get(f"/api/imports/{accepted['batch_id']}").json()
                self.assertEqual("pending_review", batch["status"])
                self.assertEqual(6, len(batch["rows"]))
                retry = self.upload(client, source, name.replace(".csv", "_2.csv"), content)
                self.assertEqual(202, retry.status_code)
                self.assertEqual(accepted["run_id"], retry.json()["run_id"])
                self.assertEqual(accepted["batch_id"], retry.json()["batch_id"])
        self.assertEqual(2, self.count(models.ImportBatch))
        self.assertEqual(2, self.count(models.SyncRun))
        self.assertEqual(0, self.count(models.Transaction))

    def test_password_retry_deduplicates_unpacked_bytes_only_for_owner(self):
        owner, other = self.register(1), self.register(2)
        for source, name in NAMES.items():
            with self.subTest(source=source):
                content = (SAMPLES / f"{source}_export_sample.csv").read_bytes()
                archive = io.BytesIO()
                with pyzipper.AESZipFile(archive, "w", encryption=pyzipper.WZ_AES) as zf:
                    zf.setpassword(b"123456")
                    zf.writestr(name, content)
                before = self.count(models.SyncRun)
                args = (owner, source, name.replace(".csv", ".zip"), archive.getvalue())
                for password, code in ((None, "ZIP_PASSWORD_REQUIRED"), ("000000", "ZIP_PASSWORD_INVALID")):
                    denied = self.upload(*args, password)
                    self.assertEqual(422, denied.status_code, denied.text)
                    self.assertEqual(code, denied.json()["error"]["details"]["fields"][0]["code"])
                    self.assertEqual(before, self.count(models.SyncRun))
                    self.assertEqual(before, self.count(models.ImportBatch))
                result = self.upload(*args, "123456")
                self.assertEqual(202, result.status_code, result.text)
                accepted = result.json()
                plain = self.upload(owner, source, name, content).json()
                self.assertEqual(accepted["batch_id"], plain["batch_id"])
                second = self.upload(other, source, name, content).json()
                self.assertNotEqual(accepted["batch_id"], second["batch_id"])
                self.assertNotEqual(accepted["run_id"], second["run_id"])
                self.assertEqual(404, other.get(accepted["poll_url"]).status_code)
                self.assertEqual(404, other.get(f"/api/imports/{accepted['batch_id']}").status_code)
                self.assertTrue(self.worker.tick())
                self.assertTrue(self.worker.tick())
                self.assertEqual("needs_review", owner.get(accepted["poll_url"]).json()["status"])
                self.assertEqual("needs_review", other.get(second["poll_url"]).json()["status"])
        self.assertEqual(4, self.count(models.ImportBatch))
        self.assertEqual(0, self.count(models.Transaction))

    def test_requires_session_and_csrf_before_upload(self):
        client = TestClient(self.app)
        self.addCleanup(client.close)
        data = ("wechat", NAMES["wechat"], (SAMPLES / "wechat_export_sample.csv").read_bytes())
        self.assertEqual(401, self.upload(client, *data).status_code)
        client = self.register(1)
        del client.headers["X-CSRF-Token"]
        self.assertEqual(403, self.upload(client, *data).status_code)
        self.assertEqual(0, self.count(models.ImportBatch))
        self.assertEqual(0, self.count(models.SyncRun))

    def test_desktop_prerequisites_checked_before_binding(self):
        from app.services import local_agent

        client = self.register(1)
        endpoint = "/api/sync/local-agent"
        with patch("app.routers.sync._is_local_session", return_value=True), \
                patch.object(local_agent, "_desktop_checks", return_value=(False, True)), \
                patch.object(local_agent, "_missing_agent_deps", return_value=[]):
            status = client.get(endpoint + "/status").json()
            self.assertTrue(status["available"])
            self.assertFalse(status["desktop_ready"])
            self.assertTrue(status["browser_ready"])
            result = client.post(endpoint + "/bind", json={"auto_create_token": True})
            self.assertEqual(422, result.status_code)
            self.assertEqual("LOCAL_AGENT_DESKTOP_UNAVAILABLE", result.json()["error"]["code"])
        self.assertEqual(0, self.count(models.SyncToken))

    def test_manual_jobs_override_old_auto_confirm_on_claim_and_ingest(self):
        client = self.register(1)
        issued = client.post("/api/sync/tokens", json={"name": "synthetic-direct"})
        auth = {"Authorization": "Bearer " + issued.json()["plain_token"]}
        for source, name in NAMES.items():
            with self.subTest(source=source):
                config = client.patch(f"/api/sync/connectors/{source}",
                                      json={"enabled": True, "auto_confirm": True})
                self.assertTrue(config.json()["auto_confirm"])
                queued = client.post("/api/sync/runs", json={
                    "source": source, "target_month": "2026-11", "require_review": True,
                })
                self.assertEqual(202, queued.status_code, queued.text)
                job = queued.json()["id"]
                claimed = client.post("/api/sync/agent/heartbeat", headers=auth, json={})
                self.assertEqual(200, claimed.status_code, claimed.text)
                task, = claimed.json()["pending_runs"]
                self.assertEqual(job, task["run_id"])
                self.assertFalse(task["auto_confirm"])
                response = client.post(
                    "/api/sync/agent/ingest/file",
                    headers={**auth, "Idempotency-Key": "synthetic-" + source},
                    data={"source": source, "target_month": "2026-11", "run_id": job,
                          "auto_confirm": "true"},  # 旧版助手提议自动入账也要保留本次核对
                    files={"file": (name, (SAMPLES / f"{source}_export_sample.csv").read_bytes())},
                )
                self.assertEqual(202, response.status_code, response.text)
                self.assertTrue(self.worker.tick())
                run = client.get(f"/api/sync/runs/{job}").json()
                self.assertEqual("needs_review", run["status"], run)
                self.assertEqual(6, run["needs_review_count"])
                self.assertEqual(0, run["imported_count"])
        self.assertEqual(0, self.count(models.Transaction))

    def test_desktop_claims_at_most_one_and_running_heartbeat_keeps_other_queued(self):
        client = self.register(1)
        token = client.post("/api/sync/tokens", json={"name": "synthetic-busy-agent"}).json()
        headers = {"Authorization": "Bearer " + token["plain_token"]}
        pending = "/api/sync/agent/heartbeat"
        jobs = {}
        for source in NAMES:
            response = client.post("/api/sync/runs", json={
                "source": source, "target_month": "2026-11", "require_review": True,
            })
            self.assertEqual(202, response.status_code, response.text)
            jobs[source] = response.json()["id"]
        first = client.post(pending, json={"claim_limit": 1}, headers=headers)
        self.assertEqual(200, first.status_code, first.text)
        self.assertEqual([jobs["wechat"]], [j["run_id"] for j in first.json()["pending_runs"]])
        for _ in range(2):
            heartbeat = client.post(pending, json={"claim_limit": 0}, headers=headers)
            self.assertEqual([], heartbeat.json()["pending_runs"])
        self.assertTrue(client.get("/api/sync/connectors").json()["agent_online"])
        self.assertEqual("queued", client.get(f"/api/sync/runs/{jobs['alipay']}").json()["status"])

        url = f"/api/sync/agent/runs/{jobs['wechat']}"
        result = client.patch(url, json={
            "status": "failed", "error_code": "WECHAT_WINDOW_TIMEOUT", "message": "查找电脑版微信窗口超时。",
        }, headers=headers)
        self.assertEqual(200, result.status_code, result.text)
        self.assertEqual(409, client.patch(url, json={"status": "running"}, headers=headers).status_code)
        self.assertEqual("WECHAT_WINDOW_TIMEOUT", client.get(f"/api/sync/runs/{jobs['wechat']}").json()["error_code"])
        next_claim = client.post(pending, json={"claim_limit": 1}, headers=headers)
        self.assertEqual([jobs["alipay"]], [j["run_id"] for j in next_claim.json()["pending_runs"]])
        self.assertEqual(0, self.count(models.ImportBatch))
