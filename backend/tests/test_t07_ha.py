"""T07 高可用与容灾测试（H1 实例就绪与遥测 / H2 Worker 租约与 claim_version 围栏 / H3 加密备份恢复）。

运行（在 backend/ 目录）：
    python -m unittest tests.test_t07_ha -v
"""

from __future__ import annotations

import os
import secrets
import sys
import tempfile
import unittest
import uuid
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

_TMP_DIR = tempfile.mkdtemp(prefix="mbl_ha_test_")
os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault(
    "DATABASE_URL", f"sqlite+pysqlite:///{Path(_TMP_DIR, 'ha_test.db').as_posix()}"
)
os.environ.setdefault("SESSION_SECRET", "test-session-secret-not-for-production")
os.environ.setdefault("DATA_ENCRYPTION_KEY", "test-data-key-not-for-production")
os.environ.setdefault("COOKIE_SECURE", "0")

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from fastapi.testclient import TestClient  # noqa: E402
from ha_backup_restore import (  # noqa: E402
    create_encrypted_backup,
    restore_encrypted_backup,
    verify_standby_consistency,
)
from sqlalchemy import select, update  # noqa: E402

from app import models  # noqa: E402
from app.crypto import CryptoError, encrypt_bytes, encrypt_json  # noqa: E402
from app.db import Base, build_engine, build_session_factory, utcnow  # noqa: E402
from app.intelligence.fallback import FallbackIntelligence  # noqa: E402
from app.main import app  # noqa: E402
from app.security import hash_password  # noqa: E402
from app.services import imports as imports_service  # noqa: E402
from app.services.worker import ImportWorker  # noqa: E402

_WECHAT_CSV = (
    "\ufeff微信支付账单明细,,,,,,,,,,\n"
    "微信昵称：[ha],,,,,,,,,,\n"
    "起始时间：[2026-11-01 00:00:00] 终止时间：[2026-11-30 23:59:59],,,,,,,,,,\n"
    "导出类型：[全部],,,,,,,,,,\n"
    "导出时间：[2026-12-01 10:00:00],,,,,,,,,,\n"
    "共1笔记录,,,,,,,,,,\n"
    "----------------------微信支付账单明细列表--------------------,,,,,,,,,,\n"
    "交易时间,交易类型,交易对方,商品,收/支,金额(元),支付方式,当前状态,交易单号\n"
    "2026-11-10 12:05:00,商户消费,瑞幸咖啡,拿铁,支出,¥18.00,零钱,支付成功,HA-TEST-001\n"
    "----------------------以上是全部记录--------------------,,,,,,,,,,\n"
).encode("utf-8")


class HaProbesAndWorkerLeaseTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        Base.metadata.create_all(app.state.engine)

    def _create_user_and_batch(self) -> tuple[str, str]:
        db = app.state.session_factory()
        key = app.state.settings.data_encryption_key
        uid = str(uuid.uuid4())
        bid = str(uuid.uuid4())
        try:
            db.add(
                models.User(
                    id=uid,
                    username=f"ha_{uid[:8]}",
                    password_hash=hash_password("HaPass@2026"),
                    is_active=True,
                )
            )
            db.flush()
            db.add(
                models.ImportBatch(
                    id=bid,
                    user_id=uid,
                    source="wechat",
                    ingestion_method="file",
                    status=imports_service.STATUS_UPLOADED,
                    version=1,
                    claim_version=0,
                    encrypted_filename=encrypt_json(
                        key, {"name": "ha_lease.csv", "media_type": "text/csv"}
                    ),
                    encrypted_original=encrypt_bytes(key, _WECHAT_CSV),
                )
            )
            db.commit()
        finally:
            db.close()
        return uid, bid

    def test_h1_h4_health_ready_instance_header_and_metrics(self) -> None:
        client = TestClient(app)
        health = client.get("/health")
        self.assertEqual(200, health.status_code)
        self.assertEqual({"status": "ok"}, health.json())
        self.assertTrue(health.headers.get("x-instance-id"))

        ready = client.get("/ready")
        self.assertEqual(200, ready.status_code, ready.text)
        body = ready.json()
        self.assertEqual("ready", body["status"])
        self.assertEqual("ok", body["db"])
        self.assertEqual(app.state.settings.instance_id, body["instance_id"])

        token = secrets.token_urlsafe(32)
        with patch.object(app.state, "settings", replace(app.state.settings, ops_metrics_token=token)):
            metrics = client.get("/ops/metrics", headers={"Authorization": f"Bearer {token}"})
        self.assertEqual(200, metrics.status_code, metrics.text)
        m = metrics.json()
        self.assertGreaterEqual(m["requests_total"], 2)
        self.assertIn("expired_leases", m["queue"])

    def test_h2_active_lease_is_protected_and_expired_lease_fences_stale_worker(self) -> None:
        _, batch_id = self._create_user_and_batch()
        provider = FallbackIntelligence()
        w1 = ImportWorker(app.state.session_factory, provider, app.state.settings, worker_id="w-1")
        w2 = ImportWorker(app.state.session_factory, provider, app.state.settings, worker_id="w-2")

        # 1) w1 原子认领批次，claim_version=1
        claimed = w1._claim_next()
        self.assertIsNotNone(claimed)
        assert claimed is not None
        self.assertEqual((batch_id, 1), claimed)

        # 2) 租约未过期时，w2 绝不能抢占或破坏 w1 的活跃批次
        self.assertIsNone(w2._claim_next())
        self.assertTrue(w1.renew_lease(batch_id, 1))
        self.assertFalse(w2.renew_lease(batch_id, 1))
        self.assertFalse(w1.renew_lease(batch_id, 999))

        # 3) 模拟 w1 宕机导致租约过期 -> w2 接管并递增 claim_version=2
        db = app.state.session_factory()
        try:
            db.execute(
                update(models.ImportBatch)
                .where(models.ImportBatch.id == batch_id)
                .values(lease_expires_at=utcnow() - timedelta(seconds=30))
            )
            db.commit()
        finally:
            db.close()

        self.assertGreaterEqual(w2.count_expired_leases(), 1)
        self.assertTrue(w2.tick())

        # 4) 验证批次已由 w2 转为 pending_review（claim_version=2），且旧 w1 带着 claim_version=1 无法覆盖
        db = app.state.session_factory()
        try:
            batch = db.get(models.ImportBatch, batch_id)
            assert batch is not None
            self.assertEqual(imports_service.STATUS_PENDING_REVIEW, batch.status)
            self.assertEqual(2, batch.claim_version)
            self.assertIsNone(batch.lease_owner)

            stale_ok = imports_service.process_batch(
                db, batch, provider, app.state.settings, expected_claim_version=1
            )
            self.assertFalse(stale_ok)
            stale_fail = imports_service.mark_failed(
                db,
                batch,
                "STALE",
                "旧持有者延迟失败写入",
                app.state.settings.data_encryption_key,
                expected_claim_version=1,
            )
            self.assertFalse(stale_fail)
            db.refresh(batch)
            self.assertEqual(imports_service.STATUS_PENDING_REVIEW, batch.status)
        finally:
            db.close()

    def test_h3_encrypted_backup_restore_and_wrong_key_rejected(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="mbl_bak_test_"))
        src_db = tmp / "src.db"
        dst_db = tmp / "dst.db"
        bak_file = tmp / "snap.enc"
        src_url = f"sqlite+pysqlite:///{src_db.as_posix()}"
        dst_url = f"sqlite+pysqlite:///{dst_db.as_posix()}"
        data_key = secrets.token_hex(32)
        backup_key = secrets.token_hex(32)
        wrong_key = secrets.token_hex(32)

        engine = build_engine(src_url)
        Base.metadata.create_all(engine)
        factory = build_session_factory(engine)
        db = factory()
        try:
            uid = str(uuid.uuid4())
            db.add(
                models.User(
                    id=uid,
                    username="bak_user",
                    password_hash=hash_password("Bak@2026"),
                    is_active=True,
                )
            )
            db.flush()
            db.add(
                models.ImportBatch(
                    id=str(uuid.uuid4()),
                    user_id=uid,
                    source="wechat",
                    ingestion_method="file",
                    status="confirmed",
                    version=2,
                    claim_version=1,
                    encrypted_filename=encrypt_json(
                        data_key, {"name": "orig.csv", "media_type": "text/csv"}
                    ),
                    encrypted_original=encrypt_bytes(data_key, _WECHAT_CSV),
                )
            )
            db.commit()
        finally:
            db.close()
            engine.dispose()

        bak = create_encrypted_backup(src_url, bak_file, backup_key)
        self.assertTrue(bak.output_path.is_file())
        self.assertGreater(bak.encrypted_bytes, 0)

        # 错误恢复密钥必须拒绝解密
        with self.assertRaises(CryptoError):
            restore_encrypted_backup(bak_file, dst_url, wrong_key)

        res = restore_encrypted_backup(bak_file, dst_url, backup_key)
        self.assertTrue(res.sha256_verified)
        ok, src_snap, dst_snap = verify_standby_consistency(
            src_url, dst_url, data_key, username="bak_user", month="2026-11"
        )
        self.assertTrue(ok, (src_snap, dst_snap))
        self.assertEqual(1, dst_snap["originals_decrypted_ok"])


if __name__ == "__main__":
    unittest.main()
