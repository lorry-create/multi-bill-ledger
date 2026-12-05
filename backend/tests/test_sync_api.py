"""自动同步后端全链路测试：令牌、连接器、心跳认领、支付宝文件自动入账、微信卡片采集入账与安全降级。"""

from __future__ import annotations

import dataclasses
import os
import sys
import tempfile
import unittest
import uuid
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

# 仅在其它测试模块未设置测试环境时补默认值，避免污染同进程 unittest discover 的其它用例
_TMP_DIR = tempfile.mkdtemp(prefix="mbl_sync_test_")
os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault(
    "DATABASE_URL",
    f"sqlite+pysqlite:///{Path(_TMP_DIR, 'default_app.db').as_posix()}",
)
os.environ.setdefault("SESSION_SECRET", "test-sync-session-secret-not-for-prod")
os.environ.setdefault("DATA_ENCRYPTION_KEY", "test-sync-data-key-not-for-prod")
os.environ.setdefault("COOKIE_SECURE", "0")

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app import models  # noqa: E402
from app.config import load_settings  # noqa: E402
from app.db import Base, utcnow  # noqa: E402
from app.intelligence.factory import build_intelligence  # noqa: E402
from app.main import create_app  # noqa: E402
from app.security import hash_password  # noqa: E402
from app.services.worker import ImportWorker  # noqa: E402

AGENT_ROOT = Path(__file__).resolve().parents[2] / "agent"
if str(AGENT_ROOT) not in sys.path:
    sys.path.insert(0, str(AGENT_ROOT))
from bill_sync_agent.api_client import SyncApiClient  # noqa: E402
from bill_sync_agent.collectors.wechat_card_parser import parse_wechat_payment_card  # noqa: E402

PASSWORD = "sync-pass-2026"

ALIPAY_SAMPLE_CSV = """支付宝交易记录明细查询
账号:[test@example.com]
起始日期:[2026-10-01 00:00:00]    终止日期:[2026-10-31 23:59:59]
---------------------------------交易记录明细列表------------------------------------
交易号 ,商家订单号 ,交易创建时间 ,付款时间 ,最近修改时间 ,交易来源地 ,类型 ,交易对方 ,商品名称 ,金额（元） ,收/支 ,交易状态 ,服务费（元） ,成功退款（元） ,备注 ,资金状态 ,
202610120001 ,M001 ,2026-10-12 08:30:00 ,2026-10-12 08:30:05 ,2026-10-12 08:30:05 ,其他 ,即时到账交易 ,瑞幸咖啡 ,生椰拿铁 ,18.00 ,支出 ,交易成功 ,0.00 ,0.00 , ,已支出 ,
202610150002 ,M002 ,2026-10-15 19:12:00 ,2026-10-15 19:12:10 ,2026-10-15 19:12:10 ,其他 ,即时到账交易 ,滴滴出行 ,快车行程 ,32.50 ,支出 ,交易成功 ,0.00 ,0.00 , ,已支出 ,
------------------------------------------------------------------------------------
""".encode("utf-8-sig")


class SyncApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        base_settings = load_settings()
        cls.settings = dataclasses.replace(
            base_settings,
            database_url=f"sqlite+pysqlite:///{Path(_TMP_DIR, 'sync_test.db').as_posix()}",
            import_worker_enabled=False,
            intelligence_provider="fallback-rules",
            cookie_secure=False,
        )
        cls.app = create_app(cls.settings)
        Base.metadata.create_all(cls.app.state.engine)
        cls.provider = build_intelligence("fallback-rules")
        cls.app.state.intelligence_provider = cls.provider
        cls.worker = ImportWorker(
            cls.app.state.session_factory, cls.provider, cls.settings
        )
        cls._ensure_user("sync_user_a")
        cls._ensure_user("sync_user_b")
        cls._ensure_user("browser_user_a")
        cls._ensure_user("browser_user_b")

    @classmethod
    def _ensure_user(cls, username: str) -> None:
        db = cls.app.state.session_factory()
        try:
            existing = db.scalar(
                select(models.User).where(models.User.username == username)
            )
            if existing is None:
                db.add(
                    models.User(
                        id=str(uuid.uuid4()),
                        username=username,
                        password_hash=hash_password(PASSWORD),
                        is_active=True,
                    )
                )
                db.commit()
        finally:
            db.close()

    def _login(self, username: str) -> tuple[TestClient, str]:
        client = TestClient(self.app)
        resp = client.post(
            "/api/auth/login", json={"username": username, "password": PASSWORD}
        )
        self.assertEqual(200, resp.status_code, resp.text)
        csrf = resp.json()["csrf_token"]
        return client, csrf

    def _create_token(self, client: TestClient, csrf: str, name: str = "WinPC") -> dict:
        resp = client.post(
            "/api/sync/tokens",
            json={"name": name},
            headers={"X-CSRF-Token": csrf},
        )
        self.assertEqual(201, resp.status_code, resp.text)
        return resp.json()

    def _confirm_first_draft(self, client: TestClient, csrf: str, batch_id: str) -> None:
        batch_path = f"/api/imports/{batch_id}"
        batch = client.get(batch_path).json()
        self.assertEqual("pending_review", batch["status"])
        draft = batch["rows"][0]
        fields = (
            "source_transaction_id", "occurred_at", "amount_fen", "currency",
            "flow_type", "merchant", "description", "category",
        )
        confirm = client.post(
            f"{batch_path}/confirm",
            json={
                "request_id": str(uuid.uuid4()),
                "expected_version": batch["version"],
                "rows": [{"row_id": draft["row_id"], "transaction": {k: draft[k] for k in fields}}],
            },
            headers={"X-CSRF-Token": csrf},
        )
        self.assertEqual(200, confirm.status_code, confirm.text)

    def test_browser_ingest_deduplicates_and_leaves_confirmation_to_user(self) -> None:
        path = "/api/sync/browser/ingest-file"
        fixtures = Path(__file__).resolve().parents[2] / "fixtures" / "real_format_samples"
        samples = (
            ("alipay", "alipay_record_oct.csv", ALIPAY_SAMPLE_CSV),
            ("wechat", "微信支付账单明细_十一月.csv", (fixtures / "wechat_export_sample.csv").read_bytes()),
        )
        client, csrf = self._login("browser_user_a")
        try:
            for source, filename, content in samples:
                with self.subTest(source=source):
                    def upload(name: str):
                        return client.post(
                            path,
                            data={"source": source},
                            files={"file": (name, content, "text/csv")},
                            headers={"X-CSRF-Token": csrf},
                        )

                    response = upload(filename)
                    self.assertEqual(202, response.status_code, response.text)
                    accepted = response.json()
                    retry = upload(filename.replace(".csv", "_copy.csv"))
                    self.assertEqual(202, retry.status_code, retry.text)
                    self.assertEqual(accepted, retry.json())
                    self.assertTrue(self.worker.tick())
                    run = client.get(accepted["poll_url"]).json()
                    self.assertEqual("needs_review", run["status"], run)
                    self.assertEqual("realtime", run["trigger_type"])
                    self.assertTrue(run["browser_upload"])
                    self.assertEqual(0, client.get(f"/api/transactions?source={source}").json()["total"])

                    self._confirm_first_draft(client, csrf, accepted["batch_id"])
                    history = client.get(accepted["poll_url"]).json()
                    self.assertEqual("completed", history["status"])
                    self.assertEqual(1, history["imported_count"])
                    self.assertEqual(accepted["batch_id"], upload(filename).json()["batch_id"])
        finally:
            client.close()

    def test_browser_ingest_checks_session_csrf_and_platform_filename(self) -> None:
        path = "/api/sync/browser/ingest-file"
        data = {"source": "alipay"}
        files = {"file": ("alipay_record_test.csv", ALIPAY_SAMPLE_CSV.replace(b"M001", b"QA01"), "text/csv")}
        with TestClient(self.app) as anonymous:
            self.assertEqual(401, anonymous.post(path, data=data, files=files).status_code)
            self.app.state.intelligence_provider = self.provider
        client_a, csrf_a = self._login("browser_user_a")
        client_b, csrf_b = self._login("browser_user_b")
        try:
            self.assertEqual(403, client_a.post(path, data=data, files=files).status_code)
            headers_a = {"X-CSRF-Token": csrf_a}
            headers_b = {"X-CSRF-Token": csrf_b}
            rejected = client_a.post(path, data={"source": "wechat"}, files=files, headers=headers_a)
            self.assertEqual(415, rejected.status_code)
            self.assertEqual("BROWSER_BILL_UNSUPPORTED", rejected.json()["error"]["code"])
            a = client_a.post(path, data=data, files=files, headers=headers_a)
            b = client_b.post(path, data=data, files=files, headers=headers_b)
            self.assertEqual(202, a.status_code, a.text)
            self.assertEqual(202, b.status_code, b.text)
            self.assertNotEqual(a.json()["batch_id"], b.json()["batch_id"])
            self.assertEqual(404, client_b.get(a.json()["poll_url"]).status_code)
            self.assertTrue(self.worker.tick())
            self.assertTrue(self.worker.tick())
        finally:
            client_a.close()
            client_b.close()

    def test_wechat_file_watch_and_manual_sync_share_review_batch(self) -> None:
        client, csrf = self._login("sync_user_a")
        try:
            token = self._create_token(client, csrf)["plain_token"]
            auth = {"Authorization": f"Bearer {token}"}
            fixture = Path(__file__).resolve().parents[2] / "fixtures/real_format_samples/wechat_export_sample.csv"
            file = {"file": ("微信支付账单明细.csv", fixture.read_bytes(), "text/csv")}
            ingest_path = "/api/sync/agent/ingest/file"
            watched = client.post(
                ingest_path, data={"source": "wechat", "auto_confirm": "false"},
                files=file, headers={**auth, "Idempotency-Key": "wechat-watch"},
            )
            self.assertEqual(202, watched.status_code, watched.text)
            queued = client.post(
                "/api/sync/runs", json={"source": "wechat", "target_month": "2026-11"},
                headers={"X-CSRF-Token": csrf},
            )
            self.assertEqual(202, queued.status_code, queued.text)
            manual_id = queued.json()["id"]
            synced = client.post(
                ingest_path, files=file,
                data={"source": "wechat", "target_month": "2026-11", "run_id": manual_id},
                headers={**auth, "Idempotency-Key": "wechat-manual"},
            )
            self.assertEqual(202, synced.status_code, synced.text)
            self.assertEqual(manual_id, synced.json()["run_id"])
            self.assertEqual(watched.json()["batch_id"], synced.json()["batch_id"])
            self.assertTrue(self.worker.tick())
            manual = client.get(f"/api/sync/runs/{manual_id}").json()
            self.assertEqual("needs_review", manual["status"], manual)
            self.assertEqual(0, manual["imported_count"])
            self.assertIn("复用原批次", manual["message"])

            self._confirm_first_draft(client, csrf, watched.json()["batch_id"])
            original_id = watched.json()["run_id"]
            original = client.get(f"/api/sync/runs/{original_id}").json()
            self.assertEqual("completed", original["status"], original)
            self.assertEqual(1, original["imported_count"])
            self.assertEqual(0, original["needs_review_count"])
            self.assertIsNone(original["error_code"])
            manual = client.get(f"/api/sync/runs/{manual_id}").json()
            self.assertEqual("completed", manual["status"], manual)
            self.assertEqual(0, manual["imported_count"])
            self.assertEqual(0, manual["needs_review_count"])
            self.assertIn("复用原批次", manual["message"])

            completed = client.get("/api/sync/runs?source=wechat&status=completed").json()
            self.assertTrue({original_id, manual_id} <= {run["id"] for run in completed["items"]})
            pending = client.get("/api/sync/runs?source=wechat&status=needs_review").json()
            self.assertTrue({original_id, manual_id}.isdisjoint(run["id"] for run in pending["items"]))
            replay = client.post(
                ingest_path, data={"source": "wechat", "auto_confirm": "false"},
                files=file, headers={**auth, "Idempotency-Key": "wechat-watch"},
            )
            self.assertEqual(202, replay.status_code, replay.text)
            self.assertEqual("completed", replay.json()["run_status"])
        finally:
            client.close()

    def test_wechat_monthly_sync_rejects_other_months_before_batch_creation(self) -> None:
        self._ensure_user("period_test_user")
        client, csrf = self._login("period_test_user")
        self.addCleanup(client.close)
        token = self._create_token(client, csrf)["plain_token"]
        agent = SyncApiClient("http://testserver", token, client=client)
        fixture = Path(__file__).resolve().parents[2] / "fixtures/real_format_samples/wechat_export_sample.csv"
        content = fixture.read_bytes()
        created = client.post("/api/sync/runs", json={"source": "wechat", "target_month": "2026-11"},
                              headers={"X-CSRF-Token": csrf})
        self.assertEqual(202, created.status_code)
        run_id = created.json()["id"]
        self.assertIn(run_id, [run["run_id"] for run in agent.heartbeat()["pending_runs"]])

        def ingest(body, month=None):
            data = {"source": "wechat", "run_id": run_id, "auto_confirm": "false"}
            if month:
                data["target_month"] = month
            return client.post(
                "/api/sync/agent/ingest/file", data=data,
                files={"file": ("微信支付账单明细.csv", body, "text/csv")},
                headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "wechat-month-test"},
            )

        for body, month in (
            (content, "2026-12"),
            (content.replace(b"2026-11-", b"2026-10-"), None),
            (content.replace(b"2026-11-01 09:05:12", b"2026-12-01 09:05:12"), None),
            (content.replace(b"2026-11-30 23:59:59", b"2026-12-01 23:59:59"), None),
        ):
            rejected = ingest(body, month)
            self.assertEqual(422, rejected.status_code, rejected.text)
            self.assertEqual("WECHAT_BILL_PERIOD_MISMATCH", rejected.json()["error"]["code"])
        with self.app.state.session_factory() as db:
            run = db.get(models.SyncRun, run_id)
            self.assertIsNone(run.import_batch_id)
            self.assertFalse(db.scalar(select(models.ImportBatch).where(models.ImportBatch.user_id == run.user_id)))

        records = client.post("/api/sync/agent/ingest/records", json={
            "source": "wechat", "run_id": run_id,
            "records": [{"external_event_id": "one", "occurred_at": "2026-11-12T12:00:00+08:00",
                         "flow_type": "expense", "amount_fen": 100, "merchant": "合成测试"}],
        }, headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "wechat-card-fallback"})
        self.assertEqual(422, records.status_code, records.text)
        self.assertEqual("WECHAT_BILL_FILE_REQUIRED", records.json()["error"]["code"])

        accepted = ingest(content)
        self.assertEqual(202, accepted.status_code, accepted.text)
        self.assertEqual(accepted.json()["batch_id"], ingest(content).json()["batch_id"])
        with patch("app.services.sync.utcnow", return_value=utcnow() + timedelta(minutes=16)):
            self.assertEqual("running", agent.get_run(run_id)["status"])
        self.assertTrue(self.worker.tick())
        finished = agent.get_run(run_id)
        self.assertEqual("needs_review", finished["status"], finished)
        self.assertEqual("2026-11", finished["target_month"])

    def test_waiting_login_expires_and_same_month_can_be_retried(self) -> None:
        self._ensure_user("timeout_test_user")
        client, csrf = self._login("timeout_test_user")
        self.addCleanup(client.close)
        token = self._create_token(client, csrf)["plain_token"]
        agent = SyncApiClient("http://testserver", token, client=client)
        path = "/api/sync/runs"
        payload = {"source": "wechat", "target_month": "2026-10"}
        csrf_header = {"X-CSRF-Token": csrf}
        auth = {"Authorization": f"Bearer {token}"}
        now = utcnow()
        with patch("app.services.sync.utcnow", return_value=now):
            first = client.post(path, json=payload, headers=csrf_header).json()
            run_id = first["id"]
            agent.heartbeat()
            waiting = agent.update_run(run_id, status="waiting_login")
            self.assertEqual("waiting_login", waiting["status"])
        with patch("app.services.sync.utcnow", return_value=now + timedelta(minutes=14)):
            self.assertEqual("waiting_login", agent.get_run(run_id)["status"])
            self.assertEqual(409, client.post(path, json=payload, headers=csrf_header).status_code)
        with patch("app.services.sync.utcnow", return_value=now + timedelta(minutes=15)):
            runs = client.get(f"{path}?source=wechat&status=failed").json()["items"]
            self.assertEqual(run_id, runs[0]["id"])
            self.assertEqual("SYNC_RUN_TIMEOUT", runs[0]["error_code"])
            self.assertIsNotNone(runs[0]["finished_at"])
            for response in (
                client.patch(f"/api/sync/agent/runs/{run_id}", json={"status": "completed"}, headers=auth),
                client.post("/api/sync/agent/ingest/file",
                            data={"source": "wechat", "run_id": run_id},
                            files={"file": ("bill.csv", b"ignored", "text/csv")},
                            headers={**auth, "Idempotency-Key": "late-file-test"}),
            ):
                self.assertEqual(409, response.status_code, response.text)
                self.assertEqual("SYNC_RUN_NOT_ACTIVE", response.json()["error"]["code"])
            retry = client.post(path, json=payload, headers=csrf_header)
            self.assertEqual(202, retry.status_code, retry.text)
            self.assertNotEqual(run_id, retry.json()["id"])
            self.assertEqual(payload["target_month"], retry.json()["target_month"])
            self.assertEqual("failed", agent.get_run(run_id)["status"])

    def test_token_lifecycle_and_revocation(self) -> None:
        client, csrf = self._login("sync_user_a")
        try:
            created = self._create_token(client, csrf, "测试电脑")
            plain = created["plain_token"]
            self.assertTrue(plain.startswith("mbl_sync_"))

            # 列表不返回明文
            listed = client.get("/api/sync/tokens")
            self.assertEqual(200, listed.status_code)
            matched = [i for i in listed.json()["items"] if i["id"] == created["id"]]
            self.assertEqual(1, len(matched))
            self.assertNotIn("plain_token", matched[0])

            # 有效 Token 心跳成功
            hb = client.post(
                "/api/sync/agent/heartbeat",
                json={"agent_version": "0.1.0", "hostname": "PC-A", "connectors": {"wechat": {"status": "online"}}},
                headers={"Authorization": f"Bearer {plain}"},
            )
            self.assertEqual(200, hb.status_code, hb.text)

            # 吊销后立刻返回 401 SYNC_TOKEN_REVOKED
            rev = client.delete(
                f"/api/sync/tokens/{created['id']}",
                headers={"X-CSRF-Token": csrf},
            )
            self.assertEqual(204, rev.status_code)

            hb_after = client.post(
                "/api/sync/agent/heartbeat",
                json={"agent_version": "0.1.0"},
                headers={"Authorization": f"Bearer {plain}"},
            )
            self.assertEqual(401, hb_after.status_code)
            self.assertEqual("SYNC_TOKEN_REVOKED", hb_after.json()["error"]["code"])

            # 带有效期的令牌过期后返回 401 SYNC_TOKEN_EXPIRED
            exp_resp = client.post(
                "/api/sync/tokens",
                json={"name": "短期设备", "expires_in_days": 30},
                headers={"X-CSRF-Token": csrf},
            )
            self.assertEqual(201, exp_resp.status_code, exp_resp.text)
            exp_tok = exp_resp.json()
            self.assertIsNotNone(exp_tok["expires_at"])
            self.assertFalse(exp_tok["expired"])

            db = self.app.state.session_factory()
            try:
                from datetime import timedelta
                from app.db import utcnow

                row = db.get(models.SyncToken, exp_tok["id"])
                assert row is not None
                row.expires_at = utcnow() - timedelta(minutes=1)
                db.commit()
            finally:
                db.close()

            hb_expired = client.post(
                "/api/sync/agent/heartbeat",
                json={"agent_version": "0.1.0"},
                headers={"Authorization": f"Bearer {exp_tok['plain_token']}"},
            )
            self.assertEqual(401, hb_expired.status_code)
            self.assertEqual("SYNC_TOKEN_EXPIRED", hb_expired.json()["error"]["code"])
        finally:
            client.close()

    def test_connectors_and_manual_run_heartbeat_flow(self) -> None:
        client, csrf = self._login("sync_user_a")
        try:
            tok = self._create_token(client, csrf, "PC-Flow")["plain_token"]

            conns = client.get("/api/sync/connectors")
            self.assertEqual(200, conns.status_code)
            sources = {item["source"] for item in conns.json()["items"]}
            self.assertEqual({"alipay", "wechat"}, sources)

            patched = client.patch(
                "/api/sync/connectors/alipay",
                json={"auto_confirm": True, "schedule_cron": "0 9 1 * *"},
                headers={"X-CSRF-Token": csrf},
            )
            self.assertEqual(200, patched.status_code)
            self.assertEqual("0 9 1 * *", patched.json()["schedule_cron"])

            # 前端发起一次手动同步
            run_resp = client.post(
                "/api/sync/runs",
                json={"source": "alipay", "target_month": "2026-09"},
                headers={"X-CSRF-Token": csrf},
            )
            self.assertEqual(202, run_resp.status_code, run_resp.text)
            run_id = run_resp.json()["id"]
            self.assertEqual("queued", run_resp.json()["status"])

            # 同平台同月份重复发起返回 409
            dup_run = client.post(
                "/api/sync/runs",
                json={"source": "alipay", "target_month": "2026-09"},
                headers={"X-CSRF-Token": csrf},
            )
            self.assertEqual(409, dup_run.status_code)
            self.assertEqual("SYNC_RUN_IN_PROGRESS", dup_run.json()["error"]["code"])

            # Agent 心跳认领任务
            hb = client.post(
                "/api/sync/agent/heartbeat",
                json={"agent_version": "0.1.0", "connectors": {"alipay": {"status": "online"}}},
                headers={"Authorization": f"Bearer {tok}"},
            )
            self.assertEqual(200, hb.status_code)
            pending = hb.json()["pending_runs"]
            self.assertTrue(any(p["run_id"] == run_id for p in pending))

            # Agent 上报等待扫码登录
            upd = client.patch(
                f"/api/sync/agent/runs/{run_id}",
                json={"status": "waiting_login", "message": "请在弹出窗口扫码"},
                headers={"Authorization": f"Bearer {tok}"},
            )
            self.assertEqual(200, upd.status_code)
            self.assertEqual("waiting_login", upd.json()["status"])

            # 结束该任务，避免影响后续测试
            done = client.patch(
                f"/api/sync/agent/runs/{run_id}",
                json={"status": "failed", "error_code": "USER_CANCELLED", "message": "取消"},
                headers={"Authorization": f"Bearer {tok}"},
            )
            self.assertEqual(200, done.status_code)
            self.assertEqual("failed", done.json()["status"])
        finally:
            client.close()

    def test_alipay_file_auto_ingest_and_safe_auto_confirm(self) -> None:
        client, csrf = self._login("sync_user_a")
        try:
            tok = self._create_token(client, csrf, "PC-Alipay")["plain_token"]
            idem = f"alipay-file-{uuid.uuid4()}"

            resp = client.post(
                "/api/sync/agent/ingest/file",
                data={"source": "alipay", "target_month": "2026-10", "auto_confirm": "true"},
                files={"file": ("alipay_record_202610.csv", ALIPAY_SAMPLE_CSV, "text/csv")},
                headers={
                    "Authorization": f"Bearer {tok}",
                    "Idempotency-Key": idem,
                },
            )
            self.assertEqual(202, resp.status_code, resp.text)
            body = resp.json()
            run_id = body["run_id"]
            batch_id = body["batch_id"]

            # 幂等重放应返回同一个 run_id 与 batch_id
            replay = client.post(
                "/api/sync/agent/ingest/file",
                data={"source": "alipay", "target_month": "2026-10", "auto_confirm": "true"},
                files={"file": ("alipay_record_202610.csv", ALIPAY_SAMPLE_CSV, "text/csv")},
                headers={
                    "Authorization": f"Bearer {tok}",
                    "Idempotency-Key": idem,
                },
            )
            self.assertEqual(202, replay.status_code)
            self.assertEqual(run_id, replay.json()["run_id"])
            self.assertEqual(batch_id, replay.json()["batch_id"])

            # 驱动 ImportWorker 处理并触发 Safe Auto-Confirm
            self.assertTrue(self.worker.tick())

            run_info = client.get(f"/api/sync/runs/{run_id}")
            self.assertEqual(200, run_info.status_code)
            run_data = run_info.json()
            self.assertEqual("completed", run_data["status"], run_data)
            self.assertEqual(2, run_data["imported_count"])
            self.assertEqual(0, run_data["needs_review_count"])

            # 交易表已自动入账且可被报表/流水列表查到
            txns = client.get("/api/transactions?month=2026-10&source=alipay")
            self.assertEqual(200, txns.status_code)
            self.assertEqual(2, len(txns.json()["items"]))

            # 用新 Idempotency-Key 重复上传完全相同的账单文件 -> 触发重复文件预警，安全降级为 needs_review
            resp_dup = client.post(
                "/api/sync/agent/ingest/file",
                data={"source": "alipay", "target_month": "2026-10", "auto_confirm": "true"},
                files={"file": ("alipay_record_202610.csv", ALIPAY_SAMPLE_CSV, "text/csv")},
                headers={
                    "Authorization": f"Bearer {tok}",
                    "Idempotency-Key": f"alipay-dup-{uuid.uuid4()}",
                },
            )
            self.assertEqual(202, resp_dup.status_code)
            dup_run_id = resp_dup.json()["run_id"]
            self.assertTrue(self.worker.tick())

            dup_info = client.get(f"/api/sync/runs/{dup_run_id}").json()
            self.assertEqual("needs_review", dup_info["status"], dup_info)
        finally:
            client.close()

    def test_wechat_records_auto_ingest_dedupe_and_isolation(self) -> None:
        client_a, csrf_a = self._login("sync_user_a")
        client_b, _csrf_b = self._login("sync_user_b")
        try:
            tok_a = self._create_token(client_a, csrf_a, "PC-WeChat")["plain_token"]

            records_payload = {
                "source": "wechat",
                "trigger_type": "realtime",
                "target_month": "2026-11",
                "auto_confirm": True,
                "records": [
                    {
                        "external_event_id": "wxcard_001",
                        "occurred_at": "2026-11-23T12:05:00+08:00",
                        "flow_type": "expense",
                        "amount_fen": 3850,
                        "merchant": "星巴克咖啡",
                        "description": "微信支付凭证 · 零钱",
                        "raw_card_text": "微信支付凭证\n付款金额 ￥38.50\n收款方 星巴克咖啡",
                    },
                    {
                        "external_event_id": "wxcard_002",
                        "occurred_at": "2026-11-23T14:20:00+08:00",
                        "flow_type": "income",
                        "amount_fen": 12000,
                        "merchant": "张三",
                        "description": "微信收款到账通知",
                        "raw_card_text": "收款到账通知\n收款金额 ￥120.00\n付款方 张三",
                    },
                ],
            }

            first = client_a.post(
                "/api/sync/agent/ingest/records",
                json=records_payload,
                headers={
                    "Authorization": f"Bearer {tok_a}",
                    "Idempotency-Key": "wx-batch-1",
                },
            )
            self.assertEqual(200, first.status_code, first.text)
            first_data = first.json()
            self.assertEqual("completed", first_data["status"])
            self.assertEqual(2, first_data["imported_count"])
            self.assertEqual(0, first_data["skipped_duplicate_count"])

            # 幂等重放
            replay = client_a.post(
                "/api/sync/agent/ingest/records",
                json=records_payload,
                headers={
                    "Authorization": f"Bearer {tok_a}",
                    "Idempotency-Key": "wx-batch-1",
                },
            )
            self.assertEqual(200, replay.status_code)
            self.assertEqual(first_data["run_id"], replay.json()["run_id"])

            # 新 Idempotency-Key 重复推送相同卡片 -> 精确去重全部跳过
            second = client_a.post(
                "/api/sync/agent/ingest/records",
                json=records_payload,
                headers={
                    "Authorization": f"Bearer {tok_a}",
                    "Idempotency-Key": "wx-batch-2",
                },
            )
            self.assertEqual(200, second.status_code, second.text)
            self.assertEqual("completed", second.json()["status"])
            self.assertEqual(0, second.json()["imported_count"])
            self.assertEqual(2, second.json()["skipped_duplicate_count"])

            # 跨用户隔离：user_b 无法读取 user_a 的 sync_run
            forbidden = client_b.get(f"/api/sync/runs/{first_data['run_id']}")
            self.assertEqual(404, forbidden.status_code)
        finally:
            client_a.close()
            client_b.close()

    def test_agent_client_end_to_end_with_wechat_card_parser(self) -> None:
        """端到端测试：模拟 PC 微信支付卡片 -> wechat_card_parser -> SyncApiClient -> 后端自动入账。"""
        client_b, csrf_b = self._login("sync_user_b")
        try:
            tok = self._create_token(client_b, csrf_b, "Agent-E2E")["plain_token"]
            agent_api = SyncApiClient("http://testserver", tok, client=client_b)

            hb = agent_api.heartbeat({"alipay": "online", "wechat": "online"})
            self.assertIn("connector_configs", hb)

            raw_card = "微信支付凭证\n付款金额 ￥26.00\n收款方 麦当劳\n支付方式 零钱\n2026-11-23 18:10:00"
            parsed = parse_wechat_payment_card(raw_card)
            self.assertIsNotNone(parsed)
            assert parsed is not None

            ingested = agent_api.ingest_records(
                source="wechat",
                records=[parsed.to_payload()],
                target_month="2026-11",
                auto_confirm=True,
            )
            self.assertEqual("completed", ingested["status"])
            self.assertEqual(1, ingested["imported_count"])

            txns = client_b.get("/api/transactions?month=2026-11&source=wechat")
            self.assertEqual(200, txns.status_code)
            items = txns.json()["items"]
            self.assertEqual(1, len(items))
            self.assertEqual(2600, items[0]["amount_fen"])
            self.assertEqual("麦当劳", items[0]["merchant"])
        finally:
            client_b.close()


if __name__ == "__main__":
    unittest.main()
