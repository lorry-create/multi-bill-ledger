"""T02 导入中心端到端测试：上传 → 轮询 → 重试 → 确认入账。

覆盖的是**契约与业务规则**，不是"当前实现碰巧返回什么"：
- 401/403/413/415/422/404/409 的边界，逐条对应 docs/19 第八节的可勾验收清单；
- 状态机走到 `pending_review` 才允许确认；
- 确认的幂等（同 ID 同体重放 / 同 ID 异体 409 / 已完成新 ID 409）、乐观锁、去重；
- 重复上传同一份账单不会二次入账。

运行（在 backend/ 目录）：
    python -m unittest tests.test_imports_api -v

上传上限和密钥仅在本测试应用生效，允许与同步测试按任意顺序执行。
"""

from __future__ import annotations

import os
import tempfile
import time
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

TMP_DIR = tempfile.mkdtemp(prefix="mbl_imports_test_")
with patch.dict(os.environ, {
    "APP_ENV": "test",
    "DATABASE_URL": f"sqlite+pysqlite:///{Path(TMP_DIR, 'imports.db').as_posix()}",
    "SESSION_SECRET": "test-session-secret-not-for-production",
    "DATA_ENCRYPTION_KEY": "test-data-key-not-for-production",
    "COOKIE_SECURE": "0",
    "UPLOAD_MAX_FILE_BYTES": str(512 * 1024),
    "UPLOAD_MAX_IMAGE_BYTES": str(128 * 1024),
    "IMPORT_WORKER_POLL_SECONDS": "0.02",
    "IMPORT_WORKER_ENABLED": "1",
    "DEEPSEEK_API_KEY": "",
}):
    from app.config import load_settings
    from app.main import create_app

    app = create_app(load_settings())

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import func, select  # noqa: E402

from app import models  # noqa: E402
from app.contracts import CONTRACT_VERSION  # noqa: E402
from app.crypto import decrypt_json, encrypt_json  # noqa: E402
from app.db import Base, utcnow  # noqa: E402
from app.security import hash_password  # noqa: E402
from app.services import imports as imports_service  # noqa: E402

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "real_format_samples"
WECHAT_SAMPLE = (FIXTURES / "wechat_export_sample.csv").read_bytes()
WECHAT_NAME = "wechat_export_sample.csv"

OTHER = "import_other"
PASSWORD = "import-pass-2026"

# 契约里 Batch.rows 的字段，用来构造确认请求（TransactionInput 是它的子集）
_TXN_FIELDS = (
    "source_transaction_id",
    "occurred_at",
    "amount_fen",
    "currency",
    "flow_type",
    "merchant",
    "description",
    "category",
)


def _make_user(username: str) -> None:
    factory = app.state.session_factory
    db = factory()
    try:
        if db.scalar(select(models.User).where(models.User.username == username)) is None:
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


class ImportApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        Base.metadata.create_all(app.state.engine)
        _make_user(OTHER)

    def setUp(self) -> None:
        # 每个用例独立账号：用例之间共享库，同一份账单会被反复确认，
        # 不隔离的话第二个用例开始所有行都是 duplicate，断言全部失真
        self.username = f"import_{uuid.uuid4().hex[:12]}"
        _make_user(self.username)
        # 用 with 进入：lifespan 才会启动批次执行器（后台 worker）
        self.client = TestClient(app)
        self.client.__enter__()
        self.csrf = self._login(self.username)

    def tearDown(self) -> None:
        self.client.__exit__(None, None, None)

    # ---------------------------------------------------------------- 工具

    def _login(self, username: str) -> str:
        response = self.client.post(
            "/api/auth/login", json={"username": username, "password": PASSWORD}
        )
        self.assertEqual(200, response.status_code, response.text)
        return response.json()["csrf_token"]

    def _upload(self, data: bytes = WECHAT_SAMPLE, name: str = WECHAT_NAME,
                source: str = "wechat", method: str = "file", csrf: str | None = None):
        return self.client.post(
            "/api/imports",
            data={"source": source, "ingestion_method": method},
            files={"file": (name, data, "application/octet-stream")},
            headers={"X-CSRF-Token": csrf or self.csrf},
        )

    def _upload_ok(self, **kwargs) -> dict:
        response = self._upload(**kwargs)
        self.assertEqual(202, response.status_code, response.text)
        return response.json()

    def _wait_status(self, batch_id: str, wanted: set[str], timeout: float = 15.0) -> dict:
        deadline = time.monotonic() + timeout
        batch = {}
        while time.monotonic() < deadline:
            response = self.client.get(f"/api/imports/{batch_id}")
            self.assertEqual(200, response.status_code, response.text)
            batch = response.json()
            if batch["status"] in wanted:
                return batch
            time.sleep(0.02)
        self.fail(f"批次 {batch_id} 在 {timeout}s 内没有到达 {wanted}，当前 {batch.get('status')}")

    def _pending_batch(self, **kwargs) -> dict:
        created = self._upload_ok(**kwargs)
        return self._wait_status(created["id"], {"pending_review", "failed"})

    def _confirm_payload(self, batch: dict, *, request_id: str | None = None,
                         expected_version: int | None = None, allow_suspected: bool = False,
                         limit: int | None = None) -> dict:
        rows = batch["rows"] if limit is None else batch["rows"][:limit]
        return {
            "request_id": request_id or str(uuid.uuid4()),
            "expected_version": batch["version"] if expected_version is None else expected_version,
            "rows": [
                {
                    "row_id": draft["row_id"],
                    "transaction": {field: draft[field] for field in _TXN_FIELDS},
                    "allow_suspected_duplicate": allow_suspected,
                }
                for draft in rows
            ],
        }

    def _confirm(self, batch_id: str, payload: dict, csrf: str | None = None):
        return self.client.post(
            f"/api/imports/{batch_id}/confirm",
            json=payload,
            headers={"X-CSRF-Token": csrf or self.csrf},
        )

    def _batch_row(self, batch_id: str) -> models.ImportBatch:
        db = app.state.session_factory()
        try:
            return db.get(models.ImportBatch, batch_id)
        finally:
            db.close()

    def _txn_count(self, username: str | None = None) -> int:
        username = username or self.username
        db = app.state.session_factory()
        try:
            user = db.scalar(select(models.User).where(models.User.username == username))
            return db.scalar(
                select(func.count())
                .select_from(models.Transaction)
                .where(models.Transaction.user_id == user.id)
            )
        finally:
            db.close()

    # ---------------------------------------------------------------- 认证

    def test_read_endpoints_require_session(self) -> None:
        anonymous = TestClient(app)
        for path in ("/api/imports/whatever", "/api/imports/whatever/original"):
            response = anonymous.get(path)
            self.assertEqual(401, response.status_code, path)
            self.assertIn("error", response.json())
        anonymous.close()

    def test_confirm_requires_csrf(self) -> None:
        batch = self._pending_batch()
        payload = self._confirm_payload(batch)
        response = self.client.post(
            f"/api/imports/{batch['id']}/confirm", json=payload
        )
        self.assertEqual(403, response.status_code)
        self.assertEqual("CSRF_INVALID", response.json()["error"]["code"])

    # ---------------------------------------------------------------- 上传校验

    def test_upload_returns_202_with_location_and_retry_after(self) -> None:
        response = self._upload()
        self.assertEqual(202, response.status_code, response.text)
        self.assertEqual(CONTRACT_VERSION, response.headers.get("X-Contract-Version"))
        batch = response.json()
        self.assertEqual(f"/api/imports/{batch['id']}", response.headers.get("location"))
        self.assertEqual("1", response.headers.get("retry-after"))
        # 上传只建批次：不同步返回草稿，也不自动入账
        self.assertIn(batch["status"], {"uploaded", "processing"})
        self.assertEqual([], batch["rows"])
        self.assertIsNone(batch["progress"]["total"])
        self.assertEqual(WECHAT_NAME, batch["file_name"])
        self.assertEqual(1, batch["version"])

    def test_upload_rejects_oversize(self) -> None:
        # 上限被环境变量压到 512KiB；多 1KiB 就该 413，而不是读满内存再报错
        response = self._upload(data=b"a,b\n" + b"x" * (513 * 1024), name="big.csv")
        self.assertEqual(413, response.status_code, response.text)
        self.assertEqual("UPLOAD_TOO_LARGE", response.json()["error"]["code"])

    def test_upload_rejects_unsupported_extension(self) -> None:
        response = self._upload(data=b"%PDF-1.7 fake", name="bill.pdf")
        self.assertEqual(415, response.status_code, response.text)
        self.assertEqual("UNSUPPORTED_MEDIA_TYPE", response.json()["error"]["code"])

    def test_upload_rejects_binary_renamed_as_csv(self) -> None:
        """扩展名骗人：真正的 PDF 改名 .csv，要靠魔数拦住。"""
        response = self._upload(data=b"%PDF-1.7\n\x00\x01\x02binary", name="bill.csv")
        self.assertEqual(415, response.status_code, response.text)

    def test_upload_rejects_empty_file(self) -> None:
        response = self._upload(data=b"", name="empty.csv")
        self.assertEqual(422, response.status_code, response.text)
        body = response.json()["error"]
        self.assertEqual("VALIDATION_ERROR", body["code"])
        self.assertEqual("EMPTY_FILE", body["details"]["fields"][0]["code"])

    def test_upload_rejects_image_when_method_is_file(self) -> None:
        png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
        response = self._upload(data=png, name="shot.png")
        self.assertEqual(415, response.status_code, response.text)

    def test_upload_rejects_invalid_source(self) -> None:
        response = self._upload(source="paypal")
        self.assertEqual(422, response.status_code, response.text)
        self.assertEqual("VALIDATION_ERROR", response.json()["error"]["code"])

    # ---------------------------------------------------------------- 处理与读取

    def test_batch_reaches_pending_review_with_drafts(self) -> None:
        batch = self._pending_batch()
        self.assertEqual("pending_review", batch["status"], batch.get("issues"))
        self.assertEqual(6, len(batch["rows"]))
        self.assertEqual(6, batch["progress"]["current"])
        self.assertEqual(6, batch["progress"]["total"])
        self.assertGreaterEqual(batch["version"], 2)

        by_merchant = {row["merchant"]: row for row in batch["rows"]}
        self.assertEqual("dining", by_merchant["星巴克咖啡"]["category"])
        self.assertEqual("transport", by_merchant["滴滴出行"]["category"])
        self.assertEqual("shopping", by_merchant["京东商城"]["category"])
        # 分类来源必须说实话：纯规则就是 general_rule，不许冒充 deepseek
        self.assertEqual(
            "general_rule", by_merchant["星巴克咖啡"]["classification_source"]
        )
        self.assertEqual(3500, by_merchant["星巴克咖啡"]["amount_fen"])
        # 收入 + 红包 → other，不能算成工资
        self.assertEqual("other", by_merchant["好友转入"]["category"])
        self.assertEqual("unique", by_merchant["星巴克咖啡"]["duplicate_status"])

    def test_batch_is_scoped_to_owner(self) -> None:
        batch = self._pending_batch()
        other_client = TestClient(app)
        other_client.__enter__()
        try:
            other_client.post(
                "/api/auth/login", json={"username": OTHER, "password": PASSWORD}
            )
            for path in (
                f"/api/imports/{batch['id']}",
                f"/api/imports/{batch['id']}/original",
            ):
                response = other_client.get(path)
                # 别人的资源一律 404，403 会泄露"这个 ID 存在"
                self.assertEqual(404, response.status_code, path)
                self.assertEqual("RESOURCE_NOT_FOUND", response.json()["error"]["code"])
        finally:
            other_client.__exit__(None, None, None)

    def test_original_returns_same_bytes(self) -> None:
        batch = self._pending_batch()
        response = self.client.get(f"/api/imports/{batch['id']}/original")
        self.assertEqual(200, response.status_code)
        self.assertEqual(WECHAT_SAMPLE, response.content)
        disposition = response.headers.get("content-disposition", "")
        self.assertIn("attachment", disposition)
        self.assertIn("filename*=UTF-8''", disposition)

    def test_unparsable_file_fails_with_intelligence_code(self) -> None:
        """不是账单的 CSV：整体失败，但必须给出可判断的 code，不能只报 500。"""
        created = self._upload_ok(data="a,b\n1,2\n".encode("utf-8"), name="junk.csv")
        batch = self._wait_status(created["id"], {"failed", "pending_review"})
        self.assertEqual("failed", batch["status"])
        codes = {issue["code"] for issue in batch["issues"]}
        self.assertIn("UNSUPPORTED_TEMPLATE", codes)
        self.assertEqual([], batch["rows"])

    # ---------------------------------------------------------------- 重试

    def test_retry_requires_version_and_keeps_batch_unchanged(self) -> None:
        batch = self._pending_batch()
        response = self.client.post(
            f"/api/imports/{batch['id']}/retry",
            json={},
            headers={"X-CSRF-Token": self.csrf},
        )
        self.assertEqual(422, response.status_code, response.text)
        error = response.json()["error"]
        self.assertEqual("VALIDATION_ERROR", error["code"])
        self.assertIn("expected_version", [field["field"] for field in error["details"]["fields"]])
        current = self.client.get(f"/api/imports/{batch['id']}").json()
        self.assertEqual(batch["version"], current["version"])
        self.assertEqual(batch["status"], current["status"])

    def test_retry_rejects_non_failed_batch(self) -> None:
        batch = self._pending_batch()
        response = self.client.post(
            f"/api/imports/{batch['id']}/retry",
            json={"expected_version": batch["version"]},
            headers={"X-CSRF-Token": self.csrf},
        )
        self.assertEqual(409, response.status_code, response.text)
        self.assertEqual("BATCH_STATE_CONFLICT", response.json()["error"]["code"])

    def test_retry_checks_version_then_requeues(self) -> None:
        created = self._upload_ok(data="a,b\n1,2\n".encode("utf-8"), name="junk.csv")
        batch = self._wait_status(created["id"], {"failed"})
        stale = self._retry(batch["id"], batch["version"] + 5)
        self.assertEqual("VERSION_CONFLICT", stale.json()["error"]["code"])
        self.assertEqual(batch["version"], stale.json()["error"]["details"]["current_version"])

        accepted = self._retry(batch["id"], batch["version"])
        self.assertEqual(202, accepted.status_code, accepted.text)
        self.assertEqual(f"/api/imports/{batch['id']}", accepted.headers.get("location"))
        self.assertIn(accepted.json()["status"], {"uploaded", "processing"})
        # 重试后版本必须递增，旧页面的版本号立刻失效
        self.assertGreater(accepted.json()["version"], batch["version"])

        again = self._wait_status(batch["id"], {"failed", "pending_review"})
        self.assertEqual("failed", again["status"])

    def _retry(self, batch_id: str, expected_version: int):
        return self.client.post(
            f"/api/imports/{batch_id}/retry",
            json={"expected_version": expected_version},
            headers={"X-CSRF-Token": self.csrf},
        )

    # ---------------------------------------------------------------- 确认入账

    def test_confirm_creates_transactions_once(self) -> None:
        before = self._txn_count()
        batch = self._pending_batch()
        payload = self._confirm_payload(batch)
        response = self._confirm(batch["id"], payload)
        self.assertEqual(200, response.status_code, response.text)
        result = response.json()
        self.assertEqual(batch["id"], result["batch_id"])
        self.assertEqual(6, result["created_count"])
        self.assertEqual(0, result["duplicate_count"])
        self.assertEqual(0, result["ignored_count"])
        self.assertEqual(6, len(result["transaction_ids"]))
        self.assertEqual(before + 6, self._txn_count())

        completed = self.client.get(f"/api/imports/{batch['id']}").json()
        self.assertEqual("completed", completed["status"])
        self.assertGreater(completed["version"], batch["version"])

        db = app.state.session_factory()
        try:
            user = db.scalar(
                select(models.User).where(models.User.username == self.username)
            )
            row = db.scalar(
                select(models.Transaction).where(
                    models.Transaction.id == result["transaction_ids"][0]
                )
            )
            self.assertEqual(user.id, row.user_id)
            self.assertEqual("confirmed", row.status)
            self.assertEqual("2026-11", row.month_index)
            self.assertEqual("wechat", row.source)
            # 金额与商户只在加密区；表上只留月份/类别/流向这类必要索引列
            payload_json = decrypt_json(
                "test-data-key-not-for-production", row.encrypted_payload
            )
            self.assertEqual(3500, payload_json["amount_fen"])
            self.assertEqual("星巴克咖啡", payload_json["merchant"])
            columns = set(row.__table__.columns.keys())
            self.assertNotIn("amount_fen", columns)
            self.assertNotIn("merchant", columns)
        finally:
            db.close()

    def test_confirm_replay_returns_same_result(self) -> None:
        batch = self._pending_batch()
        payload = self._confirm_payload(batch)
        first = self._confirm(batch["id"], payload)
        self.assertEqual(200, first.status_code)
        after_first = self._txn_count()

        replay = self._confirm(batch["id"], payload)
        self.assertEqual(200, replay.status_code, replay.text)
        self.assertEqual(first.json(), replay.json())
        self.assertEqual(after_first, self._txn_count(), "重放不得重复入账")

    def _confirm_in_parallel(self, batch_id: str, first: dict, second: dict):
        rendezvous = Barrier(2, timeout=5)
        load = imports_service.load_owned

        def read_same_batch(*args):
            batch = load(*args)
            rendezvous.wait()
            return batch

        with patch.object(imports_service, "load_owned", side_effect=read_same_batch):
            with ThreadPoolExecutor(max_workers=2) as pool:
                requests = [pool.submit(self._confirm, batch_id, body) for body in (first, second)]
                return [request.result(timeout=15) for request in requests]

    def test_concurrent_confirms_allow_only_one_distinct_selection(self) -> None:
        batch = self._pending_batch()
        first = self._confirm_payload(batch, limit=1)
        second = self._confirm_payload(batch, limit=2)
        second["rows"] = second["rows"][1:]
        responses = self._confirm_in_parallel(batch["id"], first, second)
        self.assertEqual([200, 409], sorted(reply.status_code for reply in responses))
        winner, = [i for i, reply in enumerate(responses) if reply.status_code == 200]
        self.assertEqual("BATCH_STATE_CONFLICT", responses[1 - winner].json()["error"]["code"])
        self.assertEqual(1, self._txn_count())
        replay = self._confirm(batch["id"], [first, second][winner])
        self.assertEqual(responses[winner].json(), replay.json())
        self.assertEqual(1, self._txn_count())

    def test_concurrent_replay_returns_the_same_receipt(self) -> None:
        batch = self._pending_batch()
        payload = self._confirm_payload(batch, limit=1)
        first, second = self._confirm_in_parallel(batch["id"], payload, payload)
        self.assertEqual([200, 200], [first.status_code, second.status_code])
        self.assertEqual(first.json(), second.json())
        self.assertEqual(1, self._txn_count())

    def test_failed_confirm_rolls_back_rows_and_allows_original_request_to_retry(self) -> None:
        batch = self._pending_batch()
        payload = self._confirm_payload(batch, limit=2)
        with patch("app.services.sync.record_browser_confirmation", side_effect=RuntimeError("synthetic failure")):
            with self.assertRaisesRegex(RuntimeError, "synthetic failure"):
                self._confirm(batch["id"], payload)
        pending = self._batch_row(batch["id"])
        self.assertEqual(0, self._txn_count())
        self.assertEqual("pending_review", pending.status)
        self.assertIsNone(pending.confirmation_request_id)
        response = self._confirm(batch["id"], payload)
        self.assertEqual(200, response.status_code, response.text)
        self.assertEqual(2, response.json()["created_count"])

    def test_no_order_id_keeps_distinct_purchases_and_matches_exact_file_rows(self) -> None:
        data = (
            "微信支付账单明细\n"
            "交易时间,交易类型,交易对方,商品,收/支,金额(元),支付方式,当前状态,交易单号\n"
            "2026-11-06 12:05:00,商户消费,合成小店,采购,支出,80.00,银行卡,支付成功,\n"
            "2026-11-06 12:35:00,商户消费,合成小店,采购,支出,80.00,银行卡,支付成功,\n"
        ).encode("utf-8-sig")
        batch = self._pending_batch(data=data, name="two-no-order-id.csv")
        self.assertEqual(["unique", "unique"], [row["duplicate_status"] for row in batch["rows"]])
        self.assertTrue(all(row["source_transaction_id"] is None for row in batch["rows"]))
        response = self._confirm(batch["id"], self._confirm_payload(batch))
        self.assertEqual(200, response.status_code, response.text)
        self.assertEqual((2, 0), (response.json()["created_count"], response.json()["duplicate_count"]))

        reupload = self._pending_batch(data=data, name="renamed-no-order-id.csv")
        self.assertEqual(["duplicate", "duplicate"], [row["duplicate_status"] for row in reupload["rows"]])
        response = self._confirm(reupload["id"], self._confirm_payload(reupload))
        self.assertEqual(200, response.status_code, response.text)
        self.assertEqual((0, 2), (response.json()["created_count"], response.json()["duplicate_count"]))
        report = self.client.get("/api/reports/monthly", params={"month": "2026-11"})
        self.assertEqual(16000, report.json()["totals"]["net_expense_fen"])

        old_draft = self._pending_batch(data=data, name="old-draft-no-order-id.csv")
        self.assertEqual(["duplicate", "duplicate"], [row["duplicate_status"] for row in old_draft["rows"]])
        with app.state.session_factory() as db:
            records = db.scalars(select(models.Transaction).where(
                models.Transaction.import_batch_id == batch["id"]
            )).all()
            for record in records:
                # Simulate legacy ledger rows without a same-document row identity.
                record.dedupe_digest = uuid.uuid4().hex
            db.commit()
        reread = self.client.get(f"/api/imports/{old_draft['id']}").json()
        self.assertEqual(["suspected", "suspected"], [row["duplicate_status"] for row in reread["rows"]])
        self.assertEqual(422, self._confirm(old_draft["id"], self._confirm_payload(old_draft)).status_code)

        another_file = self._pending_batch(data=data + b"\n", name="similar-no-order-id.csv")
        self.assertEqual(["suspected", "suspected"], [row["duplicate_status"] for row in another_file["rows"]])
        denied = self._confirm(another_file["id"], self._confirm_payload(another_file, limit=1))
        self.assertEqual(422, denied.status_code)
        allowed = self._confirm(
            another_file["id"], self._confirm_payload(another_file, limit=1, allow_suspected=True)
        )
        self.assertEqual(200, allowed.status_code, allowed.text)
        self.assertEqual(1, allowed.json()["created_count"])

    def test_confirm_same_request_id_different_body_conflicts(self) -> None:
        batch = self._pending_batch()
        payload = self._confirm_payload(batch)
        self.assertEqual(200, self._confirm(batch["id"], payload).status_code)

        changed = self._confirm_payload(batch, request_id=payload["request_id"])
        changed["rows"][0]["transaction"]["amount_fen"] = 1
        response = self._confirm(batch["id"], changed)
        self.assertEqual(409, response.status_code, response.text)
        self.assertEqual("IDEMPOTENCY_CONFLICT", response.json()["error"]["code"])

    def test_confirm_completed_batch_with_new_request_conflicts(self) -> None:
        batch = self._pending_batch()
        self.assertEqual(200, self._confirm(batch["id"], self._confirm_payload(batch)).status_code)
        response = self._confirm(batch["id"], self._confirm_payload(batch))
        self.assertEqual(409, response.status_code, response.text)
        self.assertEqual("BATCH_STATE_CONFLICT", response.json()["error"]["code"])

    def test_confirm_version_conflict_returns_current_version(self) -> None:
        batch = self._pending_batch()
        payload = self._confirm_payload(batch, expected_version=batch["version"] + 3)
        response = self._confirm(batch["id"], payload)
        self.assertEqual(409, response.status_code, response.text)
        body = response.json()["error"]
        self.assertEqual("VERSION_CONFLICT", body["code"])
        self.assertEqual(batch["version"], body["details"]["current_version"])

    def test_confirm_unknown_row_is_rejected(self) -> None:
        batch = self._pending_batch()
        payload = self._confirm_payload(batch, limit=1)
        payload["rows"][0]["row_id"] = "row_not_in_this_batch"
        response = self._confirm(batch["id"], payload)
        self.assertEqual(422, response.status_code, response.text)
        body = response.json()["error"]
        self.assertEqual("VALIDATION_ERROR", body["code"])
        self.assertEqual("UNKNOWN_ROW", body["details"]["fields"][0]["code"])

    def test_confirm_partial_selection_counts_ignored(self) -> None:
        batch = self._pending_batch()
        payload = self._confirm_payload(batch, limit=2)
        response = self._confirm(batch["id"], payload)
        self.assertEqual(200, response.status_code, response.text)
        self.assertEqual(2, response.json()["created_count"])
        self.assertEqual(4, response.json()["ignored_count"])

    def test_confirm_rejects_time_without_timezone(self) -> None:
        batch = self._pending_batch()
        payload = self._confirm_payload(batch, limit=1)
        payload["rows"][0]["transaction"]["occurred_at"] = "2026-11-01T09:05:12"
        response = self._confirm(batch["id"], payload)
        self.assertEqual(422, response.status_code, response.text)
        codes = {f["code"] for f in response.json()["error"]["details"]["fields"]}
        self.assertIn("TIME_WITHOUT_TIMEZONE", codes)

    def test_confirm_expired_batch_conflicts(self) -> None:
        batch = self._pending_batch()
        db = app.state.session_factory()
        try:
            record = db.get(models.ImportBatch, batch["id"])
            record.expires_at = utcnow() - timedelta(minutes=1)
            db.commit()
        finally:
            db.close()

        response = self._confirm(batch["id"], self._confirm_payload(batch))
        self.assertEqual(409, response.status_code, response.text)
        self.assertEqual("BATCH_STATE_CONFLICT", response.json()["error"]["code"])

    def test_suspected_duplicate_requires_explicit_allow(self) -> None:
        """疑似重复必须用户显式选择，不能静默入账也不能静默丢弃。

        用白盒方式把某行改成 suspected：真实来源是 D 的解析器（同订单部分退款
        这类无法区分事件的情况），后端的行为必须一致。
        """
        batch = self._pending_batch()
        key = "test-data-key-not-for-production"
        db = app.state.session_factory()
        try:
            record = db.get(models.ImportBatch, batch["id"])
            stored = decrypt_json(key, record.encrypted_rows)
            stored["rows"][0]["duplicate_status"] = "suspected"
            record.encrypted_rows = encrypt_json(key, stored)
            record.version += 1
            db.commit()
        finally:
            db.close()

        refreshed = self.client.get(f"/api/imports/{batch['id']}").json()
        payload = self._confirm_payload(refreshed, limit=1)
        denied = self._confirm(batch["id"], payload)
        self.assertEqual(422, denied.status_code, denied.text)
        codes = {f["code"] for f in denied.json()["error"]["details"]["fields"]}
        self.assertIn("SUSPECTED_DUPLICATE_NOT_ALLOWED", codes)

        allowed = self._confirm_payload(refreshed, limit=1, allow_suspected=True)
        accepted = self._confirm(batch["id"], allowed)
        self.assertEqual(200, accepted.status_code, accepted.text)
        self.assertEqual(1, accepted.json()["created_count"])

    def test_reupload_marks_rows_duplicate(self) -> None:
        first = self._pending_batch()
        self.assertEqual(200, self._confirm(first["id"], self._confirm_payload(first)).status_code)
        before = self._txn_count()

        second = self._pending_batch()
        self.assertEqual("pending_review", second["status"], second.get("issues"))
        statuses = [row["duplicate_status"] for row in second["rows"]]
        self.assertEqual(["duplicate"] * 6, statuses, "重传同一份账单必须整批标重复")

        response = self._confirm(second["id"], self._confirm_payload(second, limit=3))
        self.assertEqual(200, response.status_code, response.text)
        self.assertEqual(0, response.json()["created_count"])
        self.assertEqual(3, response.json()["duplicate_count"])
        self.assertEqual(before, self._txn_count(), "重复行不得二次入账")

    def test_more_than_500_rows_fails_during_processing(self) -> None:
        header = (
            "微信支付账单明细,,,,\n"
            "----------------------,,,,\n"
            "交易时间,交易类型,交易对方,商品,收/支,金额(元),支付方式,当前状态,交易单号,商户单号,备注\n"
        )
        lines = [
            f"2026-11-01 09:{i // 60:02d}:{i % 60:02d},商户消费,测试店{i},早餐,支出,¥5.00,零钱,支付成功,ORD500_{i},, "
            for i in range(501)
        ]
        batch = self._pending_batch(data=(header + "\n".join(lines)).encode("utf-8-sig"))
        self.assertEqual("failed", batch["status"])
        codes = {issue["code"] for issue in batch["issues"]}
        self.assertIn("TOO_MANY_ROWS", codes)

    @staticmethod
    def _render_bill_image(
        rows: list[tuple[str, str, str]], status_time: str = "09:41"
    ):
        from PIL import Image, ImageDraw, ImageFont

        font_lg = ImageFont.load_default(size=24)
        font_sm = ImageFont.load_default(size=16)
        img = Image.new("RGB", (450, 900), (245, 245, 245))
        draw = ImageDraw.Draw(img)
        draw.rectangle([0, 0, 450, 50], fill=(235, 235, 235))
        draw.text((20, 14), status_time, fill=(30, 30, 30), font=font_sm)
        draw.rectangle([0, 60, 450, 140], fill=(255, 255, 255))
        draw.text((20, 86), "WeChat Bills", fill=(0, 0, 0), font=font_lg)
        y = 160
        for idx, (merchant, amount, dt_text) in enumerate(rows):
            draw.rectangle([0, y, 450, y + 130], fill=(255, 255, 255))
            color = (80, 160, 90) if idx % 2 == 0 else (220, 140, 40)
            draw.ellipse([20, y + 25, 70, y + 75], fill=color)
            draw.text((90, y + 20), merchant, fill=(20, 20, 20), font=font_lg)
            draw.text((90, y + 62), dt_text, fill=(130, 130, 130), font=font_sm)
            draw.text((330, y + 22), amount, fill=(20, 20, 20), font=font_lg)
            y += 140
        return img

    def test_reupload_same_file_returns_duplicate_match_and_live_count(self) -> None:
        first = self._pending_batch(data=WECHAT_SAMPLE, name="first_wechat.csv")
        self.assertNotIn("duplicate_match", first)

        # 第一批还在 pending_review 时重传完全相同文件，立刻给出原批次提示
        second = self._upload_ok(data=WECHAT_SAMPLE, name="wechat_copy.csv")
        self.assertIn("duplicate_match", second)
        self.assertEqual(first["id"], second["duplicate_match"]["batch_id"])
        self.assertEqual("exact_file", second["duplicate_match"]["match_type"])
        self.assertEqual("pending_review", second["duplicate_match"]["status"])
        self.assertEqual(0, second["duplicate_match"]["created_count"])
        self.assertIn(
            "DUPLICATE_FILE_UPLOADED", [i["code"] for i in second["issues"]]
        )

        # 确认第一批入账后，再去查第二批，状态与已入账笔数必须实时反映为 6 笔
        confirm_res = self._confirm(first["id"], self._confirm_payload(first))
        self.assertEqual(200, confirm_res.status_code, confirm_res.text)
        waited = self._wait_status(second["id"], {"pending_review", "failed"})
        self.assertEqual("pending_review", waited["status"])
        self.assertEqual("completed", waited["duplicate_match"]["status"])
        self.assertEqual(6, waited["duplicate_match"]["created_count"])
        self.assertIn(
            "DUPLICATE_FILE_UPLOADED", [i["code"] for i in waited["issues"]]
        )

    def test_similar_recompressed_screenshot_triggers_similar_image_while_distinct_bill_does_not(
        self,
    ) -> None:
        import io

        img_a = self._render_bill_image(
            [
                ("Starbucks Coffee #102", "-38.50", "05-01 12:30"),
                ("Didi Express 88412", "-24.00", "05-01 18:15"),
                ("Meituan Takeout Order", "-45.80", "05-02 11:45"),
                ("FamilyMart Store", "-12.30", "05-02 20:10"),
            ],
            status_time="09:41",
        )
        buf_a = io.BytesIO()
        img_a.save(buf_a, format="PNG")
        first = self._upload_ok(
            data=buf_a.getvalue(), name="bill_a.png", method="screenshot"
        )
        self.assertNotIn("duplicate_match", first)
        # 等待测试环境下 fallback worker 落盘后再置为 pending_review（模拟真实 OCR 识别完成，避免竞态转为 failed）
        self._wait_status(first["id"], {"pending_review", "failed"})
        db = app.state.session_factory()
        try:
            rec = db.get(models.ImportBatch, first["id"])
            rec.status = "pending_review"
            db.commit()
        finally:
            db.close()

        # 微信转发/二次压缩 + 尺寸缩放成 JPEG，应检出 similar_image
        buf_jpg = io.BytesIO()
        img_a.resize((360, 720)).save(buf_jpg, format="JPEG", quality=55)
        similar = self._upload_ok(
            data=buf_jpg.getvalue(), name="bill_a_wechat.jpg", method="screenshot"
        )
        self.assertIn("duplicate_match", similar)
        self.assertEqual(first["id"], similar["duplicate_match"]["batch_id"])
        self.assertEqual("similar_image", similar["duplicate_match"]["match_type"])
        self.assertIn(
            "SIMILAR_IMAGE_UPLOADED", [i["code"] for i in similar["issues"]]
        )

        # 完全不同内容的新账单截图不得误报为相似截图
        img_b = self._render_bill_image(
            [
                ("Apple Store Pudong", "-6999.00", "05-03 10:12"),
                ("JD Express Courier", "-88.00", "05-03 14:00"),
                ("Metro Card Topup", "-100.00", "05-04 08:20"),
                ("KFC Breakfast Set", "-29.50", "05-04 09:05"),
            ],
            status_time="09:41",
        )
        buf_b = io.BytesIO()
        img_b.save(buf_b, format="PNG")
        distinct = self._upload_ok(
            data=buf_b.getvalue(), name="bill_b.png", method="screenshot"
        )
        self.assertNotIn("duplicate_match", distinct)
        self.assertNotIn(
            "SIMILAR_IMAGE_UPLOADED", [i["code"] for i in distinct["issues"]]
        )

    def test_legacy_batch_lazy_backfill_detects_reupload(self) -> None:
        import io

        img = self._render_bill_image(
            [
                ("Starbucks Coffee #102", "-38.50", "05-01 12:30"),
                ("Didi Express 88412", "-24.00", "05-01 18:15"),
            ]
        )
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        raw = buf.getvalue()
        legacy = self._upload_ok(data=raw, name="legacy.png", method="screenshot")
        self._wait_status(legacy["id"], {"pending_review", "failed"})

        # 模拟 Scheme B 上线前旧已入账批次：status=completed 且 encrypted_filename 仅有 name 与 media_type
        db = app.state.session_factory()
        try:
            rec = db.get(models.ImportBatch, legacy["id"])
            rec.status = "completed"
            rec.encrypted_filename = encrypt_json(
                app.state.settings.data_encryption_key,
                {"name": "legacy.png", "media_type": "image/png"},
            )
            db.commit()
        finally:
            db.close()

        reup = self._upload_ok(data=raw, name="legacy_again.png", method="screenshot")
        self.assertIn("duplicate_match", reup)
        self.assertEqual(legacy["id"], reup["duplicate_match"]["batch_id"])
        self.assertEqual("exact_file", reup["duplicate_match"]["match_type"])

    def test_tolerant_duplicate_marks_cross_format_and_precheck_api(self) -> None:
        from app.contracts import TransactionDraft
        from app.services.imports import mark_duplicates

        # 1) 先用带源单号的 CSV 入账星巴克咖啡
        csv_batch = self._pending_batch(data=WECHAT_SAMPLE, name="wechat.csv")
        self.assertEqual(
            200,
            self._confirm(csv_batch["id"], self._confirm_payload(csv_batch)).status_code,
        )
        target_row = next(
            r for r in csv_batch["rows"] if "星巴克" in r["merchant"]
        )

        # 2) 用 mark_duplicates 测试跨形式（无单号、略短商户名、不同备注）命中 suspected
        db = app.state.session_factory()
        try:
            issues_out: list = []
            probe_draft = TransactionDraft(
                source_transaction_id=None,
                occurred_at=target_row["occurred_at"],
                amount_fen=target_row["amount_fen"],
                currency="CNY",
                flow_type=target_row["flow_type"],
                merchant="星巴克",
                description="截图识别备注不同",
                category="dining",
                row_id="row_cross_1",
                classification_source="general_rule",
                classification_reason="测试",
                duplicate_status="unique",
                issues=[],
            )
            marked = mark_duplicates(
                db,
                user_id=self._batch_row(csv_batch["id"]).user_id,
                source="wechat",
                drafts=[probe_draft],
                key=app.state.settings.data_encryption_key,
                issues=issues_out,
            )
            self.assertEqual("suspected", marked[0].duplicate_status)
            self.assertEqual("DUPLICATE_SUSPECTED", marked[0].issues[0].code)
        finally:
            db.close()

        # 3) 构造待确认批次：初始因缺少 occurred_at 而标 unique，用户编辑填回日期后触发 check-duplicates
        second = self._pending_batch(data=WECHAT_SAMPLE, name="shot_like.csv")
        edit_row = dict(second["rows"][0])
        matched_orig = next(
            r for r in csv_batch["rows"] if r["merchant"] == edit_row["merchant"]
        )
        db = app.state.session_factory()
        try:
            rec = db.get(models.ImportBatch, second["id"])
            stored = decrypt_json(
                app.state.settings.data_encryption_key, rec.encrypted_rows
            )
            stored["rows"][0]["source_transaction_id"] = None
            stored["rows"][0]["occurred_at"] = None
            stored["rows"][0]["duplicate_status"] = "unique"
            stored["rows"][0]["issues"] = []
            stored["rows"][0]["description"] = "手动修改备注"
            rec.encrypted_rows = encrypt_json(
                app.state.settings.data_encryption_key, stored
            )
            db.commit()
        finally:
            db.close()

        # 版本冲突 409
        conflict = self.client.post(
            f"/api/imports/{second['id']}/check-duplicates",
            json={
                "expected_version": second["version"] + 99,
                "rows": [
                    {
                        "row_id": edit_row["row_id"],
                        "source_transaction_id": None,
                        "occurred_at": matched_orig["occurred_at"],
                        "amount_fen": matched_orig["amount_fen"],
                        "flow_type": matched_orig["flow_type"],
                        "merchant": matched_orig["merchant"],
                        "description": "手动修改备注",
                    }
                ],
            },
            headers={"X-CSRF-Token": self.csrf},
        )
        self.assertEqual(409, conflict.status_code, conflict.text)

        # 实时预检：用户填写日期后命中 suspected，且返回 X-Contract-Version 与脱敏命中摘要，version 不变
        precheck = self.client.post(
            f"/api/imports/{second['id']}/check-duplicates",
            json={
                "expected_version": second["version"],
                "rows": [
                    {
                        "row_id": edit_row["row_id"],
                        "source_transaction_id": None,
                        "occurred_at": matched_orig["occurred_at"],
                        "amount_fen": matched_orig["amount_fen"],
                        "flow_type": matched_orig["flow_type"],
                        "merchant": matched_orig["merchant"],
                        "description": "手动修改备注",
                    }
                ],
            },
            headers={"X-CSRF-Token": self.csrf},
        )
        self.assertEqual(200, precheck.status_code, precheck.text)
        self.assertEqual(CONTRACT_VERSION, precheck.headers.get("X-Contract-Version"))
        body = precheck.json()
        self.assertEqual(second["version"], body["version"])
        self.assertEqual("suspected", body["rows"][0]["duplicate_status"])
        self.assertIn(matched_orig["merchant"], body["rows"][0]["matched_summary"])

        # 若跳过前端弹窗直接 confirm 且未传 allow_suspected_duplicate，后端同样 422 兜底拦截
        blocked_payload = {
            "request_id": str(uuid.uuid4()),
            "expected_version": second["version"],
            "rows": [
                {
                    "row_id": edit_row["row_id"],
                    "transaction": {
                        "source_transaction_id": None,
                        "occurred_at": matched_orig["occurred_at"],
                        "amount_fen": matched_orig["amount_fen"],
                        "currency": "CNY",
                        "flow_type": matched_orig["flow_type"],
                        "merchant": matched_orig["merchant"],
                        "description": "手动修改备注",
                        "category": matched_orig["category"],
                    },
                    "allow_suspected_duplicate": False,
                }
            ],
        }
        blocked = self._confirm(second["id"], blocked_payload)
        self.assertEqual(422, blocked.status_code, blocked.text)
        codes = [f["code"] for f in blocked.json()["error"]["details"]["fields"]]
        self.assertIn("SUSPECTED_DUPLICATE_NOT_ALLOWED", codes)

        # 显式确认 allow_suspected_duplicate=True 后方可入账
        allowed_payload = {
            **blocked_payload,
            "request_id": str(uuid.uuid4()),
            "rows": [
                {
                    **blocked_payload["rows"][0],
                    "allow_suspected_duplicate": True,
                }
            ],
        }
        ok = self._confirm(second["id"], allowed_payload)
        self.assertEqual(200, ok.status_code, ok.text)
        self.assertEqual(1, ok.json()["created_count"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
