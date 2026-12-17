"""微信/支付宝加密 ZIP 直传、邮箱 IMAP 自动取件与本机 Downloads 白名单监听测试。

运行（在 backend/ 目录）：
    python -m unittest tests.test_t08_zip_and_mail_sync -v
"""

from __future__ import annotations

import io
import os
import sys
import tempfile
import unittest
import uuid
from email.message import EmailMessage
from pathlib import Path
from unittest.mock import patch

import pyzipper
from openpyxl import Workbook

_TMP_DIR = tempfile.mkdtemp(prefix="mbl_zip_mail_test_")
os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault(
    "DATABASE_URL", f"sqlite+pysqlite:///{Path(_TMP_DIR, 'zip_mail.db').as_posix()}"
)
os.environ.setdefault("SESSION_SECRET", "test-session-secret-not-for-production")
os.environ.setdefault("DATA_ENCRYPTION_KEY", "test-data-key-not-for-production")
os.environ.setdefault("COOKIE_SECURE", "0")

REPO_ROOT = Path(__file__).resolve().parents[2]
AGENT_DIR = REPO_ROOT / "agent"
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app import models  # noqa: E402
from app.db import Base  # noqa: E402
from app.intelligence.fallback import FallbackIntelligence  # noqa: E402
from app.main import app  # noqa: E402
from app.security import hash_password  # noqa: E402
from app.services import mail_sync as mail_sync_service  # noqa: E402
from app.services.worker import ImportWorker  # noqa: E402

PASSWORD = "ZipMail@2026"

_REAL_WECHAT_2026_CSV = """微信支付账单明细,,,,,,,,,,
微信昵称：[ljy],,,,,,,,,,
起始时间：[2026-11-02 00:00:00] 终止时间：[2026-12-02 15:16:07],,,,,,,,,,
导出类型：[全部账单],,,,,,,,,,
导出时间：[2026-12-02 15:16:07],,,,,,,,,,
共3笔记录,,,,,,,,,,
----------------------微信支付账单明细列表--------------------,,,,,,,,,,
交易时间,交易类型,交易对方,商品,收/支,金额(元),支付方式,当前状态,交易单号,商户单号,备注
2026-12-01 20:46:31,商户消费,回味炒粉大运店,消费10.00元,支出,10,零钱通,支付成功,4500000656202612019151678761,20261201CC,/
2026-11-30 09:53:47,商户消费,深圳市龙岗区人民医院,门诊缴费,支出,1242.83,零钱通,支付成功,4200003227202611304018201784,2026113009,/
2026-11-18 13:02:01,转账-退款,/,转账备注:定金,收入,100,零钱通,已全额退款,132100005020104202611180012156454682742,,/
""".encode("utf-8-sig")


def _make_encrypted_zip(inner_name: str, inner_bytes: bytes, password: str) -> bytes:
    buf = io.BytesIO()
    with pyzipper.AESZipFile(
        buf, "w", compression=pyzipper.ZIP_DEFLATED, encryption=pyzipper.WZ_AES
    ) as zf:
        zf.setpassword(password.encode("utf-8"))
        zf.writestr(inner_name, inner_bytes)
    return buf.getvalue()


def _make_wechat_xlsx_bytes() -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.append(["微信支付账单明细"])
    ws.append(["微信昵称：[ljy]"])
    ws.append(["----------------------微信支付账单明细列表--------------------"])
    ws.append(["交易时间", "交易类型", "交易对方", "商品", "收/支", "金额(元)", "支付方式", "当前状态", "交易单号"])
    ws.append(["2026-12-01 20:46:31", "商户消费", "回味炒粉大运店", "炒粉", "支出", 10, "零钱通", "支付成功", "WX-XLSX-001"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _make_email_bytes(subject: str, sender: str, attachment_name: str, attachment_bytes: bytes) -> bytes:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = "demo@qq.com"
    msg["Date"] = "Wed, 02 Dec 2026 15:16:07 +0800"
    msg.set_content("请查收附件账单")
    msg.add_attachment(
        attachment_bytes,
        maintype="application",
        subtype="octet-stream",
        filename=attachment_name,
    )
    return msg.as_bytes()


class _FakeImap:
    def __init__(self, messages: dict[bytes, bytes]) -> None:
        self._messages = messages
        self.logged_in = False

    def login(self, user: str, pwd: str):
        if pwd != "valid-auth-code":
            raise RuntimeError("invalid auth code")
        self.logged_in = True
        return "OK", [b"Logged in"]

    def xatom(self, *_args):
        return "OK", []

    def select(self, folder: str, readonly: bool = True):
        return ("OK", [b"2"]) if folder == "INBOX" else ("NO", [])

    def search(self, _charset, _criteria):
        ids = b" ".join(self._messages.keys())
        return "OK", [ids]

    def fetch(self, msg_id: bytes, _spec: str):
        return "OK", [(b"1 (RFC822)", self._messages[msg_id])]

    def logout(self):
        return "BYE", []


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


class ZipAndMailSyncApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        Base.metadata.create_all(app.state.engine)
        cls.worker = ImportWorker(
            app.state.session_factory,
            FallbackIntelligence(),
            app.state.settings,
            worker_id="zip-mail-test-worker",
        )

    def setUp(self) -> None:
        while self.worker.tick():
            pass
        self.username = f"zm_{uuid.uuid4().hex[:10]}"
        _make_user(self.username)
        self.client = TestClient(app)
        resp = self.client.post(
            "/api/auth/login", json={"username": self.username, "password": PASSWORD}
        )
        self.assertEqual(200, resp.status_code, resp.text)
        self.csrf = resp.json()["csrf_token"]

    def test_encrypted_wechat_zip_direct_upload(self) -> None:
        zip_bytes = _make_encrypted_zip(
            "微信支付账单(20261102-20261202).csv", _REAL_WECHAT_2026_CSV, "654321"
        )

        # 1) 不传密码 -> 422 ZIP_PASSWORD_REQUIRED
        r_no_pwd = self.client.post(
            "/api/imports",
            data={"source": "wechat", "ingestion_method": "file"},
            files={"file": ("微信支付账单.zip", zip_bytes, "application/zip")},
            headers={"X-CSRF-Token": self.csrf},
        )
        self.assertEqual(422, r_no_pwd.status_code, r_no_pwd.text)
        self.assertEqual(
            "ZIP_PASSWORD_REQUIRED",
            r_no_pwd.json()["error"]["details"]["fields"][0]["code"],
        )

        # 2) 错密码 -> 422 ZIP_PASSWORD_INVALID
        r_bad_pwd = self.client.post(
            "/api/imports",
            data={
                "source": "wechat",
                "ingestion_method": "file",
                "file_password": "000000",
            },
            files={"file": ("微信支付账单.zip", zip_bytes, "application/zip")},
            headers={"X-CSRF-Token": self.csrf},
        )
        self.assertEqual(422, r_bad_pwd.status_code, r_bad_pwd.text)
        self.assertEqual(
            "ZIP_PASSWORD_INVALID",
            r_bad_pwd.json()["error"]["details"]["fields"][0]["code"],
        )

        # 3) 正确密码 -> 202 并由 Worker 解析出全部 3 笔记录
        r_ok = self.client.post(
            "/api/imports",
            data={
                "source": "wechat",
                "ingestion_method": "file",
                "file_password": "654321",
            },
            files={"file": ("微信支付账单.zip", zip_bytes, "application/zip")},
            headers={"X-CSRF-Token": self.csrf},
        )
        self.assertEqual(202, r_ok.status_code, r_ok.text)
        batch_id = r_ok.json()["id"]
        self.assertTrue(self.worker.tick())

        detail = self.client.get(f"/api/imports/{batch_id}").json()
        self.assertEqual("pending_review", detail["status"], detail.get("issues"))
        self.assertEqual(3, len(detail["rows"]))
        amounts = sorted(r["amount_fen"] for r in detail["rows"])
        self.assertEqual([1000, 10000, 124283], amounts)

    def test_mail_imap_config_and_encrypted_zip_fetch(self) -> None:
        zip_bytes = _make_encrypted_zip(
            "微信支付账单(20261102-20261202).csv", _REAL_WECHAT_2026_CSV, "654321"
        )
        wx_email = _make_email_bytes(
            "微信支付-账单流水文件",
            "微信支付 <wechatpay@tencent.com>",
            "微信支付账单(20261102-20261202).zip",
            zip_bytes,
        )
        other_email = _make_email_bytes(
            "每周科技新闻简报",
            "news@example.com",
            "newsletter.csv",
            b"a,b\n1,2\n",
        )
        fake_imap_factory = lambda _h, _p, _t: _FakeImap({b"1": other_email, b"2": wx_email})

        with patch.object(mail_sync_service, "_default_imap_factory", fake_imap_factory):
            # 1) 保存配置并测试连通性
            saved = self.client.put(
                "/api/sync/mail/config",
                json={
                    "provider": "qq",
                    "email_address": "rrylmm0@qq.com",
                    "auth_code": "valid-auth-code",
                    "test_connection": True,
                },
                headers={"X-CSRF-Token": self.csrf},
            )
            self.assertEqual(200, saved.status_code, saved.text)
            cfg = saved.json()
            self.assertTrue(cfg["configured"])
            self.assertTrue(cfg["has_auth_code"])
            self.assertNotIn("valid-auth-code", saved.text)
            self.assertEqual("rr***0@qq.com", cfg["email_masked"])

            # 2) 不带解压密码拉取 -> 提示 needs_password，不误导入非账单邮件
            f1 = self.client.post(
                "/api/sync/mail/fetch",
                json={"lookback_days": 30, "source_filter": "all"},
                headers={"X-CSRF-Token": self.csrf},
            )
            self.assertEqual(200, f1.status_code, f1.text)
            b1 = f1.json()
            self.assertEqual(2, b1["scanned_emails"])
            self.assertEqual(1, b1["matched_attachments"])
            self.assertEqual(0, b1["imported_count"])
            self.assertEqual(1, b1["needs_password_count"])
            self.assertEqual("needs_password", b1["items"][0]["status"])

            # 3) 带上 6 位解压密码拉取 -> 内存中解密并自动建批
            f2 = self.client.post(
                "/api/sync/mail/fetch",
                json={
                    "lookback_days": 30,
                    "source_filter": "wechat",
                    "file_password": "654321",
                },
                headers={"X-CSRF-Token": self.csrf},
            )
            self.assertEqual(200, f2.status_code, f2.text)
            b2 = f2.json()
            self.assertEqual(1, b2["imported_count"])
            batch_id = b2["items"][0]["batch_id"]
            self.assertIsNotNone(batch_id)

            self.assertTrue(self.worker.tick())
            detail = self.client.get(f"/api/imports/{batch_id}").json()
            self.assertEqual("pending_review", detail["status"])
            self.assertEqual(3, len(detail["rows"]))

    def test_agent_shared_downloads_whitelist_picks_only_official_wechat_xlsx(self) -> None:
        from bill_sync_agent.collectors.inbox_watchdog import InboxWatcher
        from bill_sync_agent.utils.fingerprint import LocalFingerprintStore

        with tempfile.TemporaryDirectory(prefix="mbl_dl_test_") as tmp:
            root = Path(tmp)
            inbox = root / "inbox"
            downloads = root / "Downloads"
            inbox.mkdir()
            downloads.mkdir()

            # 放入 3 个文件：仅官方微信账单 XLSX 应被抓走，自己导出的和普通工作表必须忽略
            wx_file = downloads / "微信支付账单流水文件(20261102-20261202)_20261202151607.xlsx"
            wx_file.write_bytes(_make_wechat_xlsx_bytes())
            (downloads / "账单导出 (1).xlsx").write_bytes(_make_wechat_xlsx_bytes())
            (downloads / "法规文件库_导出.xlsx").write_bytes(_make_wechat_xlsx_bytes())

            store = LocalFingerprintStore(root / "state.db")
            captured: list[tuple[str, str]] = []
            watcher = InboxWatcher(
                inbox,
                store,
                on_bill_file=lambda src, p: captured.append((src, p.name)),
                shared_watch_dirs=[downloads],
            )
            count = watcher.scan_once()
            self.assertEqual(1, count)
            self.assertEqual([("wechat", wx_file.name)], captured)
            # 二次扫描必须幂等不重复上传
            self.assertEqual(0, watcher.scan_once())

    def test_browser_ingest_encrypted_wechat_zip_and_bank_csv(self) -> None:
        zip_bytes = _make_encrypted_zip(
            "微信支付账单(20261102-20261202).csv", _REAL_WECHAT_2026_CSV, "654321"
        )
        # 1) 不传密码 -> 422 ZIP_PASSWORD_REQUIRED，且不产生 SyncRun
        r1 = self.client.post(
            "/api/sync/browser/ingest-file",
            data={"source": "wechat"},
            files={"file": ("微信支付账单(20261102-20261202).zip", zip_bytes, "application/zip")},
            headers={"X-CSRF-Token": self.csrf},
        )
        self.assertEqual(422, r1.status_code, r1.text)
        self.assertEqual("ZIP_PASSWORD_REQUIRED", r1.json()["error"]["details"]["fields"][0]["code"])

        # 2) 错误密码 -> 422 ZIP_PASSWORD_INVALID
        r2 = self.client.post(
            "/api/sync/browser/ingest-file",
            data={"source": "wechat", "file_password": "999999"},
            files={"file": ("微信支付账单(20261102-20261202).zip", zip_bytes, "application/zip")},
            headers={"X-CSRF-Token": self.csrf},
        )
        self.assertEqual(422, r2.status_code, r2.text)
        self.assertEqual("ZIP_PASSWORD_INVALID", r2.json()["error"]["details"]["fields"][0]["code"])

        # 3) 正确密码 -> 202 入库并可被 Worker 解析
        r3 = self.client.post(
            "/api/sync/browser/ingest-file",
            data={"source": "wechat", "file_password": "654321"},
            files={"file": ("微信支付账单(20261102-20261202).zip", zip_bytes, "application/zip")},
            headers={"X-CSRF-Token": self.csrf},
        )
        self.assertEqual(202, r3.status_code, r3.text)
        self.assertTrue(self.worker.tick())
        detail = self.client.get(f"/api/imports/{r3.json()['batch_id']}").json()
        self.assertEqual(3, len(detail["rows"]))

        # 4) 银行 CSV + account_id
        acc_resp = self.client.post(
            "/api/accounts",
            json={"bank_code": "cmb", "alias": "招行储蓄卡", "account_type": "debit", "card_last4": "8899"},
            headers={"X-CSRF-Token": self.csrf},
        )
        self.assertEqual(201, acc_resp.status_code, acc_resp.text)
        bank_csv = "交易日期,摘要,支出金额,收入金额\n2026-12-01,咖啡店,35.00,\n".encode("utf-8-sig")
        r_bank = self.client.post(
            "/api/sync/browser/ingest-file",
            data={"source": "bank", "account_id": acc_resp.json()["id"]},
            files={"file": ("招商银行交易流水.csv", bank_csv, "text/csv")},
            headers={"X-CSRF-Token": self.csrf},
        )
        self.assertEqual(202, r_bank.status_code, r_bank.text)
        self.assertTrue(self.worker.tick())

    def test_mail_imap_fetch_deduplicates_and_creates_sync_run(self) -> None:
        zip_bytes = _make_encrypted_zip(
            "微信支付账单(20261102-20261202).csv", _REAL_WECHAT_2026_CSV, "654321"
        )
        wx_email = _make_email_bytes(
            "微信支付-账单流水文件",
            "微信支付 <wechatpay@tencent.com>",
            "微信支付账单(20261102-20261202).zip",
            zip_bytes,
        )
        fake_imap_factory = lambda _h, _p, _t: _FakeImap({b"1": wx_email})

        with patch.object(mail_sync_service, "_default_imap_factory", fake_imap_factory):
            self.client.put(
                "/api/sync/mail/config",
                json={
                    "provider": "qq",
                    "email_address": "rrylmm0@qq.com",
                    "auth_code": "valid-auth-code",
                    "test_connection": False,
                },
                headers={"X-CSRF-Token": self.csrf},
            )
            f1 = self.client.post(
                "/api/sync/mail/fetch",
                json={"lookback_days": 30, "source_filter": "wechat", "file_password": "654321"},
                headers={"X-CSRF-Token": self.csrf},
            )
            self.assertEqual(200, f1.status_code, f1.text)
            self.assertEqual(1, f1.json()["imported_count"])
            self.assertEqual(0, f1.json()["skipped_count"])

            # 二次拉取同一封邮件必须幂等跳过
            f2 = self.client.post(
                "/api/sync/mail/fetch",
                json={"lookback_days": 30, "source_filter": "wechat", "file_password": "654321"},
                headers={"X-CSRF-Token": self.csrf},
            )
            self.assertEqual(200, f2.status_code, f2.text)
            self.assertEqual(0, f2.json()["imported_count"])
            self.assertEqual(1, f2.json()["skipped_count"])
            self.assertEqual("skipped", f2.json()["items"][0]["status"])

            # 验证已写入 SyncRun 统一历史
            runs = self.client.get("/api/sync/runs?source=wechat").json()["items"]
            self.assertTrue(any(r["import_batch_id"] == f1.json()["items"][0]["batch_id"] for r in runs))
        while self.worker.tick():
            pass

    def test_local_agent_missing_deps_does_not_leak_tokens(self) -> None:
        from app.services import local_agent as local_agent_service

        before = len(self.client.get("/api/sync/tokens").json()["items"])
        with patch.object(local_agent_service, "_missing_agent_deps", return_value=["httpx"]):
            resp = self.client.post(
                "/api/sync/local-agent/bind",
                json={"auto_create_token": True, "token_name": "测试不应泄露"},
                headers={"X-CSRF-Token": self.csrf},
            )
        self.assertEqual(422, resp.status_code, resp.text)
        self.assertEqual("LOCAL_AGENT_DEPS_MISSING", resp.json()["error"]["code"])
        after = len(self.client.get("/api/sync/tokens").json()["items"])
        self.assertEqual(before, after)

    def test_local_agent_status_missing_deps_and_token_dedupe(self) -> None:
        from app.services import local_agent as local_agent_service

        with patch.object(local_agent_service, "_missing_agent_deps", return_value=["playwright"]):
            st = self.client.get("/api/sync/local-agent/status")
            self.assertEqual(200, st.status_code, st.text)
            self.assertEqual(["playwright"], st.json()["missing_deps"])

        db = app.state.session_factory()
        try:
            uid = _make_user(self.username)
            local_agent_service.local_agent_manager.bind_and_start(
                db,
                app.state.settings,
                user_id=uid,
                auto_create_token=True,
                token_name="自动采集同名令牌",
                spawn_process=False,
            )
            local_agent_service.local_agent_manager.bind_and_start(
                db,
                app.state.settings,
                user_id=uid,
                auto_create_token=True,
                token_name="自动采集同名令牌",
                spawn_process=False,
            )
        finally:
            db.close()

        tokens = self.client.get("/api/sync/tokens").json()["items"]
        active_same_name = [
            t for t in tokens if t["name"] == "自动采集同名令牌" and t["revoked_at"] is None
        ]
        self.assertEqual(1, len(active_same_name))


if __name__ == "__main__":
    unittest.main()
