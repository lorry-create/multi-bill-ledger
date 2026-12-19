"""T03 银行卡流水与个人账户端到端测试：账户 CRUD、平安/建行/招行/工行/通用模板、加密 PDF 内存解密与筛选。"""

from __future__ import annotations

import dataclasses
import io
import os
import tempfile
import unittest
import uuid
from pathlib import Path
from zipfile import ZipFile

_TMP_DIR = tempfile.mkdtemp(prefix="mbl_bank_test_")
os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault(
    "DATABASE_URL",
    f"sqlite+pysqlite:///{Path(_TMP_DIR, 'default_bank.db').as_posix()}",
)
os.environ.setdefault("SESSION_SECRET", "test-bank-session-secret-not-for-prod")
os.environ.setdefault("DATA_ENCRYPTION_KEY", "test-bank-data-key-not-for-prod")
os.environ.setdefault("COOKIE_SECURE", "0")

from fastapi.testclient import TestClient  # noqa: E402
from openpyxl import Workbook  # noqa: E402
from pypdf import PdfReader, PdfWriter  # noqa: E402
from reportlab.lib import colors  # noqa: E402
from reportlab.lib.pagesizes import A4  # noqa: E402
from reportlab.pdfbase import pdfmetrics  # noqa: E402
from reportlab.pdfbase.ttfonts import TTFont  # noqa: E402
from reportlab.platypus import Paragraph, SimpleDocTemplate, Table, TableStyle  # noqa: E402
from reportlab.lib.styles import getSampleStyleSheet  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app import models  # noqa: E402
from app.config import load_settings  # noqa: E402
from app.db import Base  # noqa: E402
from app.intelligence.bank_parser import parse_bank_rows  # noqa: E402
from app.intelligence.factory import build_intelligence  # noqa: E402
from app.intelligence.tables import load_table  # noqa: E402
from app.main import create_app  # noqa: E402
from app.security import hash_password  # noqa: E402
from app.services.worker import ImportWorker  # noqa: E402

PASSWORD = "bank-pass-2026"

PINGAN_CSV = """平安银行个人账户交易明细清单
户名:张三,卡号:6221****8848,币种:RMB
序号,交易时间,交易金额,账户余额,对方户名,摘要,交易地点,交易流水号
1,2026-11-10 09:05:12,+12000.00,22000.00,某某科技有限公司,代发工资,深圳,PA20261110001
2,2026-11-11 12:20:30,-38.50,21961.50,星巴克咖啡,快捷支付-财付通,深圳,PA20261111002
3,2026-11-12,+15.00,21976.50,美团外卖,消费退款,线上,PA20261112003
合计,,11976.50,,,,,
""".encode("utf-8-sig")

CCB_CSV = """中国建设银行个人活期账户交易明细
账号:6217****1234
交易日期,交易时间,支取金额,存入金额,账户余额,对方户名,摘要,交易流水号
20261105,,45.00,,10000.00,滴滴出行,银联无卡快捷,CCB001
20261106,08:15:00,,500.00,10500.00,李四,跨行转入,CCB002
""".encode("gb18030")

ICBC_CSV = """中国工商银行借记卡历史明细
交易日期,摘要,交易场所,借方发生额,贷方发生额,余额,对方户名
2026-11-08,快捷支付,支付宝,128.80,,8871.20,淘宝网
2026-11-09,信用卡还款,手机银行,2000.00,,6871.20,工商银行信用卡
""".encode("utf-8-sig")


def _make_cmb_xlsx() -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.append(["招商银行一卡通交易明细"])
    ws.append(["记账日期", "交易时间", "支出金额(借)", "收入金额(贷)", "联机余额", "交易摘要", "对手信息"])
    ws.append(["2026-11-18", "18:30:00", "68.00", "", "5432.00", "快捷支付", "海底捞火锅"])
    ws.append(["2026-11-19", "", "", "8800.00", "14232.00", "代发工资", "创新科技公司"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _make_encrypted_pingan_pdf(password: str | None = "123456") -> bytes:
    """用 reportlab 构造真实的表格版银行 PDF 流水，并可选用 pypdf 加密。"""
    font_name = "Helvetica"
    for candidate in (
        Path(r"C:\Windows\Fonts\simhei.ttf"),
        Path(r"C:\Windows\Fonts\msyh.ttf"),
        Path("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"),
    ):
        if candidate.exists():
            try:
                kwargs = {"subfontIndex": 0} if candidate.suffix.lower() == ".ttc" else {}
                pdfmetrics.registerFont(TTFont("BankTestCJK", str(candidate), **kwargs))
                font_name = "BankTestCJK"
                break
            except Exception:
                continue

    raw_buf = io.BytesIO()
    doc = SimpleDocTemplate(raw_buf, pagesize=A4)
    styles = getSampleStyleSheet()
    styles["Normal"].fontName = font_name
    table_data = [
        ["交易日期", "交易金额", "账户余额", "对方户名", "摘要", "交易流水号"],
        ["2026-11-20 11:30:00", "-42.00", "19958.00", "麦当劳", "快捷支付", "PAPDF001"],
        ["2026-11-21", "+3000.00", "22958.00", "奖金发放", "年终奖", "PAPDF002"],
    ]
    tbl = Table(table_data, colWidths=[115, 70, 70, 80, 80, 80])
    tbl.setStyle(
        TableStyle(
            [
                ("FONTNAME", (0, 0), (-1, -1), font_name),
                ("FONTSIZE", (0, 0), (-1, -1), 9),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
            ]
        )
    )
    doc.build([Paragraph("平安银行个人账户交易明细清单", styles["Normal"]), tbl])
    raw_bytes = raw_buf.getvalue()

    if not password:
        return raw_bytes
    reader = PdfReader(io.BytesIO(raw_bytes))
    writer = PdfWriter()
    for page in reader.pages:
        writer.add_page(page)
    writer.encrypt(password)
    enc_buf = io.BytesIO()
    writer.write(enc_buf)
    return enc_buf.getvalue()


class BankParserUnitTest(unittest.TestCase):
    def test_pingan_web_xlsx_reads_all_columns_and_uses_explicit_transfer_direction(self) -> None:
        book = Workbook()
        sheet = book.active
        sheet.append(["合成平安个人账户流水"])
        sheet.append(["交易时间", "付款方姓名", "付款方账号", "收款方姓名", "收款方账号",
                      "交易类型", "交易金额", "账户余额", "摘要", "备注", "交易流水号"])
        sheet.append(["2026-11-01 12:15:00", "本人", "卡一", "合成商户", "卡二",
                      "转出", "39.98", "90.02", "消费", "", "test-out"])
        sheet.append(["2026-11-02 12:15:00", "合成工资方", "卡三", "本人", "卡一",
                      "转入", "200.00", "290.02", "工资", "", "test-in"])
        raw = io.BytesIO()
        book.save(raw)
        book.close()
        exported = io.BytesIO()
        with ZipFile(raw) as source, ZipFile(exported, "w") as target:
            for name in source.namelist():
                payload = source.read(name)
                if name == "xl/worksheets/sheet1.xml":
                    self.assertIn(b'A1:K4', payload)
                    payload = payload.replace(b'A1:K4', b'A1:A4', 1)
                target.writestr(name, payload)
        result = parse_bank_rows(load_table(exported.getvalue(), "pingan-web.xlsx"))
        self.assertEqual(
            [("expense", 3998, "合成商户"), ("income", 20000, "合成工资方")],
            [(row.flow_type.value, row.amount_fen, row.merchant) for row in result.rows],
        )

    def test_parse_pingan_csv_signed_and_precision(self) -> None:
        rows = load_table(PINGAN_CSV, "pingan_202611.csv")
        result = parse_bank_rows(rows)
        self.assertEqual(3, len(result.rows))
        self.assertEqual(1200000, result.rows[0].amount_fen)
        self.assertEqual("income", result.rows[0].flow_type.value)
        self.assertEqual("datetime", result.rows[0].time_precision)

        self.assertEqual(3850, result.rows[1].amount_fen)
        self.assertEqual("expense", result.rows[1].flow_type.value)
        self.assertEqual("星巴克咖啡", result.rows[1].merchant)

        # 退款 + 仅日期精度
        self.assertEqual(1500, result.rows[2].amount_fen)
        self.assertEqual("refund", result.rows[2].flow_type.value)
        self.assertEqual("date", result.rows[2].time_precision)

    def test_parse_ccb_gb18030_and_icbc(self) -> None:
        ccb = parse_bank_rows(load_table(CCB_CSV, "ccb.csv"))
        self.assertEqual(2, len(ccb.rows))
        self.assertEqual((4500, "expense", "date"), (ccb.rows[0].amount_fen, ccb.rows[0].flow_type.value, ccb.rows[0].time_precision))
        self.assertEqual((50000, "income", "datetime"), (ccb.rows[1].amount_fen, ccb.rows[1].flow_type.value, ccb.rows[1].time_precision))

        icbc = parse_bank_rows(load_table(ICBC_CSV, "icbc.csv"))
        self.assertEqual(2, len(icbc.rows))
        self.assertEqual("expense", icbc.rows[0].flow_type.value)
        self.assertEqual("repayment", icbc.rows[1].flow_type.value)


class BankAccountAndImportApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        base = load_settings()
        cls.settings = dataclasses.replace(
            base,
            database_url=f"sqlite+pysqlite:///{Path(_TMP_DIR, 'bank_api.db').as_posix()}",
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
        cls._ensure_user("bank_user_a")
        cls._ensure_user("bank_user_b")

    @classmethod
    def _ensure_user(cls, username: str) -> None:
        db = cls.app.state.session_factory()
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

    def _login(self, username: str) -> tuple[TestClient, str]:
        client = TestClient(self.app)
        resp = client.post(
            "/api/auth/login", json={"username": username, "password": PASSWORD}
        )
        self.assertEqual(200, resp.status_code, resp.text)
        return client, resp.json()["csrf_token"]

    def test_account_crud_isolation_and_template(self) -> None:
        client_a, csrf_a = self._login("bank_user_a")
        client_b, csrf_b = self._login("bank_user_b")
        try:
            created = client_a.post(
                "/api/accounts",
                json={
                    "bank_code": "pingan",
                    "alias": "平安工资卡",
                    "card_last4": "8848",
                    "account_type": "debit",
                },
                headers={"X-CSRF-Token": csrf_a},
            )
            self.assertEqual(201, created.status_code, created.text)
            acc = created.json()
            self.assertEqual("平安银行", acc["bank_name"])
            self.assertEqual("8848", acc["card_last4"])

            # 跨用户隔离
            self.assertEqual(
                404,
                client_b.patch(
                    f"/api/accounts/{acc['id']}",
                    json={"expected_version": 1, "alias": "偷改"},
                    headers={"X-CSRF-Token": csrf_b},
                ).status_code,
            )

            # 更新与乐观锁冲突
            upd = client_a.patch(
                f"/api/accounts/{acc['id']}",
                json={"expected_version": 1, "alias": "平安主力卡"},
                headers={"X-CSRF-Token": csrf_a},
            )
            self.assertEqual(200, upd.status_code)
            self.assertEqual(2, upd.json()["version"])

            stale = client_a.patch(
                f"/api/accounts/{acc['id']}",
                json={"expected_version": 1, "alias": "旧版本"},
                headers={"X-CSRF-Token": csrf_a},
            )
            self.assertEqual(409, stale.status_code)

            # 通用模板下载
            tpl = client_a.get("/api/accounts/template.csv")
            self.assertEqual(200, tpl.status_code)
            self.assertIn("交易日期", tpl.content.decode("utf-8-sig"))

            # 删除
            self.assertEqual(
                204,
                client_a.delete(
                    f"/api/accounts/{acc['id']}", headers={"X-CSRF-Token": csrf_a}
                ).status_code,
            )
        finally:
            client_a.close()
            client_b.close()

    def test_bank_xlsx_and_encrypted_pdf_import_with_account_filter(self) -> None:
        client, csrf = self._login("bank_user_a")
        try:
            acc_pingan = client.post(
                "/api/accounts",
                json={"bank_code": "pingan", "alias": "平安卡", "card_last4": "6688"},
                headers={"X-CSRF-Token": csrf},
            ).json()
            acc_cmb = client.post(
                "/api/accounts",
                json={"bank_code": "cmb", "alias": "招行卡", "card_last4": "9900"},
                headers={"X-CSRF-Token": csrf},
            ).json()

            # 1) 加密 PDF 缺密码 -> 422 PDF_PASSWORD_REQUIRED
            enc_pdf = _make_encrypted_pingan_pdf("123456")
            no_pwd = client.post(
                "/api/imports",
                data={"source": "bank", "ingestion_method": "file", "account_id": acc_pingan["id"]},
                files={"file": ("pingan_202611.pdf", enc_pdf, "application/pdf")},
                headers={"X-CSRF-Token": csrf},
            )
            self.assertEqual(422, no_pwd.status_code, no_pwd.text)
            self.assertEqual("PDF_PASSWORD_REQUIRED", no_pwd.json()["error"]["code"])

            # 2) 加密 PDF 错密码 -> 422 PDF_PASSWORD_INVALID
            bad_pwd = client.post(
                "/api/imports",
                data={
                    "source": "bank",
                    "ingestion_method": "file",
                    "account_id": acc_pingan["id"],
                    "file_password": "wrong",
                },
                files={"file": ("pingan_202611.pdf", enc_pdf, "application/pdf")},
                headers={"X-CSRF-Token": csrf},
            )
            self.assertEqual(422, bad_pwd.status_code, bad_pwd.text)
            self.assertEqual("PDF_PASSWORD_INVALID", bad_pwd.json()["error"]["code"])

            # 3) 微信来源上传 PDF 仍然 415 拒绝（保持旧契约边界）
            wechat_pdf = client.post(
                "/api/imports",
                data={"source": "wechat", "ingestion_method": "file"},
                files={"file": ("wechat.pdf", enc_pdf, "application/pdf")},
                headers={"X-CSRF-Token": csrf},
            )
            self.assertEqual(415, wechat_pdf.status_code)

            # 4) 加密 PDF 正确密码 -> 202 + 解析 + 确认入账
            ok_pdf = client.post(
                "/api/imports",
                data={
                    "source": "bank",
                    "ingestion_method": "file",
                    "account_id": acc_pingan["id"],
                    "file_password": "123456",
                },
                files={"file": ("pingan_202611.pdf", enc_pdf, "application/pdf")},
                headers={"X-CSRF-Token": csrf},
            )
            self.assertEqual(202, ok_pdf.status_code, ok_pdf.text)
            pdf_batch_id = ok_pdf.json()["id"]
            self.assertEqual(acc_pingan["id"], ok_pdf.json()["account_id"])
            self.assertTrue(self.worker.tick())

            pdf_batch = client.get(f"/api/imports/{pdf_batch_id}").json()
            self.assertEqual("pending_review", pdf_batch["status"], pdf_batch)
            self.assertEqual(2, len(pdf_batch["rows"]))
            self.assertEqual("datetime", pdf_batch["rows"][0]["time_precision"])
            self.assertEqual("date", pdf_batch["rows"][1]["time_precision"])

            confirm_rows = [
                {
                    "row_id": r["row_id"],
                    "transaction": {
                        "source_transaction_id": r["source_transaction_id"],
                        "occurred_at": r["occurred_at"],
                        "amount_fen": r["amount_fen"],
                        "currency": "CNY",
                        "flow_type": r["flow_type"],
                        "merchant": r["merchant"],
                        "description": r["description"],
                        "category": r["category"],
                    },
                    "allow_suspected_duplicate": False,
                }
                for r in pdf_batch["rows"]
            ]
            c_pdf = client.post(
                f"/api/imports/{pdf_batch_id}/confirm",
                json={
                    "request_id": str(uuid.uuid4()),
                    "expected_version": pdf_batch["version"],
                    "rows": confirm_rows,
                },
                headers={"X-CSRF-Token": csrf},
            )
            self.assertEqual(200, c_pdf.status_code, c_pdf.text)
            self.assertEqual(2, c_pdf.json()["created_count"])

            # 5) 招行 XLSX 导入并绑定到 acc_cmb
            cmb_resp = client.post(
                "/api/imports",
                data={"source": "bank", "ingestion_method": "file", "account_id": acc_cmb["id"]},
                files={
                    "file": (
                        "cmb_202611.xlsx",
                        _make_cmb_xlsx(),
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    )
                },
                headers={"X-CSRF-Token": csrf},
            )
            self.assertEqual(202, cmb_resp.status_code, cmb_resp.text)
            self.assertTrue(self.worker.tick())
            cmb_batch = client.get(f"/api/imports/{cmb_resp.json()['id']}").json()
            self.assertEqual(2, len(cmb_batch["rows"]))
            cmb_confirm = client.post(
                f"/api/imports/{cmb_batch['id']}/confirm",
                json={
                    "request_id": str(uuid.uuid4()),
                    "expected_version": cmb_batch["version"],
                    "rows": [
                        {
                            "row_id": r["row_id"],
                            "transaction": {
                                "source_transaction_id": r["source_transaction_id"],
                                "occurred_at": r["occurred_at"],
                                "amount_fen": r["amount_fen"],
                                "currency": "CNY",
                                "flow_type": r["flow_type"],
                                "merchant": r["merchant"],
                                "description": r["description"],
                                "category": r["category"],
                            },
                            "allow_suspected_duplicate": False,
                        }
                        for r in cmb_batch["rows"]
                    ],
                },
                headers={"X-CSRF-Token": csrf},
            )
            self.assertEqual(200, cmb_confirm.status_code, cmb_confirm.text)

            # 6) 按 account_id 精准筛选账单与 CSV 导出
            only_pingan = client.get(f"/api/transactions?source=bank&account_id={acc_pingan['id']}").json()
            self.assertEqual(2, only_pingan["total"])
            self.assertTrue(all(it["account_id"] == acc_pingan["id"] for it in only_pingan["items"]))

            only_cmb = client.get(f"/api/transactions?account_id={acc_cmb['id']}").json()
            self.assertEqual(2, only_cmb["total"])
            self.assertEqual("海底捞火锅", only_cmb["items"][1]["merchant"])

            csv_exp = client.get(f"/api/exports/transactions.csv?account_id={acc_pingan['id']}")
            self.assertEqual(200, csv_exp.status_code)
            csv_lines = [ln for ln in csv_exp.content.decode("utf-8-sig").splitlines() if ln.strip()]
            self.assertEqual(3, len(csv_lines))  # 1 表头 + 2 条平安记录
        finally:
            client.close()


if __name__ == "__main__":
    unittest.main()
