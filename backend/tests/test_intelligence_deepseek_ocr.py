"""T01 / T04 / T06 智能模块（DeepSeek 分类 + 离线 RapidOCR 截图解析）测试。

设计约束：
- 全程离线可运行（使用 FakeTransport 与 FakeOcrEngine），不消耗外部 API 配额。
- 同时包含基于本地真实 RapidOCR 的端到端合成截图识别验证（在存在中文字体时运行）。

运行（在 backend/ 目录）：
    python -m unittest tests.test_intelligence_deepseek_ocr -v
"""

from __future__ import annotations

import io
import json
import os
import tempfile
import time
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

_TMP_DIR = tempfile.mkdtemp(prefix="mbl_d_test_")
os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault(
    "DATABASE_URL", f"sqlite+pysqlite:///{Path(_TMP_DIR, 'test.db').as_posix()}"
)
os.environ.setdefault("SESSION_SECRET", "test-session-secret-not-for-production")
os.environ.setdefault("DATA_ENCRYPTION_KEY", "test-data-key-not-for-production")
os.environ.setdefault("COOKIE_SECURE", "0")

from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image, ImageDraw, ImageFont  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app import models  # noqa: E402
from app.contracts import (  # noqa: E402
    BatchStatus,
    Category,
    ClassificationRule,
    ClassificationSource,
    FlowType,
    Issue,
    Source,
    TransactionDraft,
)
from app.db import Base  # noqa: E402
from app.intelligence import (  # noqa: E402
    INVALID_FILE,
    ISSUE_CATEGORY_UNCERTAIN,
    ISSUE_FLOW_TYPE_UNKNOWN,
    ISSUE_MERCHANT_MISSING,
    ISSUE_ROWS_SKIPPED,
    ISSUE_TIME_MISSING,
    MODEL_OUTPUT_INVALID,
    MODEL_TIMEOUT,
    OCR_FIELD_MISSING,
    OCR_UNAVAILABLE,
    DeepSeekIntelligence,
    IntelligenceFailure,
    IntelligenceProvider,
    build_intelligence,
    normalize_merchant,
    resolve_missing_deterministic,
)
from app.intelligence.ocr import OcrLine  # noqa: E402
from app.main import app, create_app  # noqa: E402
from app.security import hash_password  # noqa: E402

CST = timezone(timedelta(hours=8))


def _draft(
    row_id: str,
    merchant: str,
    description: str = "",
    flow: FlowType | None = FlowType.expense,
    order_id: str | None = "ORD-SECRET-123",
) -> TransactionDraft:
    return TransactionDraft(
        source_transaction_id=order_id,
        occurred_at=datetime(2026, 11, 10, 12, 0, tzinfo=CST),
        amount_fen=2550,
        currency="CNY",
        flow_type=flow,
        merchant=merchant,
        description=description,
        category=Category.pending,
        row_id=row_id,
        classification_source=ClassificationSource.pending,
        classification_reason="待分类",
        duplicate_status="unique",
        issues=[],
    )


class _FakeOcrEngine:
    def __init__(self, lines: list[OcrLine] | Exception) -> None:
        self._lines = lines

    def extract(self, data: bytes) -> list[OcrLine]:
        if isinstance(self._lines, Exception):
            raise self._lines
        return list(self._lines)


def _line(text: str, y: float, x: float = 20.0) -> OcrLine:
    return OcrLine(text=text, x_min=x, y_center=y, height=20.0, confidence=0.98)


def _png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (120, 80), "white").save(buf, format="PNG")
    return buf.getvalue()


def _wait_for_review(client: TestClient, batch_id: str) -> dict:
    """通过真实 worker 完成识别，避免手动处理和后台线程竞争同一批次。"""
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        response = client.get(f"/api/imports/{batch_id}")
        if response.status_code != 200:
            raise AssertionError(response.text)
        batch = response.json()
        if batch["status"] == BatchStatus.pending_review.value:
            return batch
        if batch["status"] == BatchStatus.failed.value:
            raise AssertionError(f"批次处理失败：{batch.get('issues')}")
        time.sleep(0.01)
    raise AssertionError("批次未在期限内进入待确认状态")


def _find_cjk_font() -> str | None:
    candidates = (
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\simhei.ttf",
        r"C:\Windows\Fonts\simsun.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    )
    for path in candidates:
        if Path(path).is_file():
            return path
    return None


class ProviderLoadingTest(unittest.TestCase):
    def test_factory_loads_deepseek_intelligence(self) -> None:
        provider = build_intelligence("app.intelligence.deepseek:DeepSeekIntelligence")
        self.assertEqual(provider.name, "deepseek")
        self.assertIsInstance(provider, IntelligenceProvider)


class OcrParsingTest(unittest.TestCase):
    def test_detail_screenshot_extracts_all_fields(self) -> None:
        ocr = _FakeOcrEngine(
            [
                _line("账单详情", 20),
                _line("星巴克咖啡", 60),
                _line("-38.50", 100),
                _line("当前状态", 140, 20),
                _line("支付成功", 140, 140),
                _line("商品", 180, 20),
                _line("拿铁大杯", 180, 140),
                _line("支付时间", 220, 20),
                _line("2026-11-08 09:15:30", 220, 140),
                _line("交易单号", 260, 20),
                _line("4200001234567890123456789012", 260, 140),
            ]
        )
        provider = DeepSeekIntelligence(api_key="", ocr_engine=ocr)
        parsed = provider.recognize_bill_image(_png_bytes(), "image/png", "wechat")
        self.assertEqual(len(parsed.rows), 1)
        row = parsed.rows[0]
        self.assertEqual(row.amount_fen, 3850)
        self.assertEqual(row.flow_type, FlowType.expense)
        self.assertEqual(row.merchant, "星巴克咖啡")
        self.assertEqual(row.description, "拿铁大杯")
        self.assertEqual(row.source_transaction_id, "4200001234567890123456789012")
        self.assertEqual(row.occurred_at, datetime(2026, 11, 8, 9, 15, 30, tzinfo=CST))
        self.assertEqual(row.issues, [])

        # 同图再次识别，row_id 必须稳定可复现
        parsed_again = provider.recognize_bill_image(_png_bytes(), "image/png", "wechat")
        self.assertEqual(parsed_again.rows[0].row_id, row.row_id)

    def test_missing_year_never_guessed(self) -> None:
        """docs/02 & 05：截图时间缺年份不得默补当前年，必须置 None 并给 TIME_MISSING。"""
        ocr = _FakeOcrEngine(
            [
                _line("账单详情", 20),
                _line("美团外卖", 60),
                _line("-24.00", 100),
                _line("支付时间 11-08 12:30", 140),
            ]
        )
        provider = DeepSeekIntelligence(api_key="", ocr_engine=ocr)
        parsed = provider.recognize_bill_image(_png_bytes(), "image/png", "alipay")
        self.assertEqual(len(parsed.rows), 1)
        row = parsed.rows[0]
        self.assertIsNone(row.occurred_at)
        self.assertIn(ISSUE_TIME_MISSING, [i.code for i in row.issues])

    def test_multi_row_list_screenshot(self) -> None:
        ocr = _FakeOcrEngine(
            [
                _line("全部账单", 20),
                _line("瑞幸咖啡", 70, 20),
                _line("-19.90", 70, 220),
                _line("2026-11-09 08:40", 95, 20),
                _line("某公司报销转入", 150, 20),
                _line("+120.00", 150, 220),
                _line("11月09日 18:10", 175, 20),
            ]
        )
        provider = DeepSeekIntelligence(api_key="", ocr_engine=ocr)
        parsed = provider.recognize_bill_image(_png_bytes(), "image/png", "wechat")
        self.assertEqual(len(parsed.rows), 2)
        first, second = parsed.rows
        self.assertEqual(first.amount_fen, 1990)
        self.assertEqual(first.flow_type, FlowType.expense)
        self.assertEqual(first.occurred_at, datetime(2026, 11, 9, 8, 40, tzinfo=CST))
        self.assertEqual(second.amount_fen, 12000)
        self.assertEqual(second.flow_type, FlowType.income)
        self.assertIsNone(second.occurred_at)
        self.assertIn(ISSUE_TIME_MISSING, [i.code for i in second.issues])

    def test_missing_flow_and_merchant_mark_issues(self) -> None:
        ocr = _FakeOcrEngine(
            [
                _line("账单详情", 20),
                _line("¥45.00", 80),
                _line("付款时间 2026-11-10 10:00", 120),
            ]
        )
        provider = DeepSeekIntelligence(api_key="", ocr_engine=ocr)
        parsed = provider.recognize_bill_image(_png_bytes(), "image/png", "alipay")
        codes = [i.code for i in parsed.rows[0].issues]
        self.assertIn(ISSUE_FLOW_TYPE_UNKNOWN, codes)
        self.assertIn(ISSUE_MERCHANT_MISSING, codes)

    def test_void_transaction_skipped_with_issue(self) -> None:
        ocr = _FakeOcrEngine(
            [
                _line("账单详情", 20),
                _line("测试商户", 60),
                _line("-88.00", 100),
                _line("当前状态 交易关闭", 140),
            ]
        )
        provider = DeepSeekIntelligence(api_key="", ocr_engine=ocr)
        parsed = provider.recognize_bill_image(_png_bytes(), "image/png", "alipay")
        self.assertEqual(parsed.rows, [])
        self.assertEqual([i.code for i in parsed.issues], [ISSUE_ROWS_SKIPPED])

    def test_corrupted_and_blank_images_fail_safely(self) -> None:
        provider = DeepSeekIntelligence(api_key="")
        with self.assertRaises(IntelligenceFailure) as bad_ctx:
            provider.recognize_bill_image(b"not-an-image", "image/png", "wechat")
        self.assertEqual(bad_ctx.exception.code, INVALID_FILE)

        blank_provider = DeepSeekIntelligence(api_key="", ocr_engine=_FakeOcrEngine([]))
        with self.assertRaises(IntelligenceFailure) as blank_ctx:
            blank_provider.recognize_bill_image(_png_bytes(), "image/png", "wechat")
        self.assertEqual(blank_ctx.exception.code, OCR_FIELD_MISSING)

        down_provider = DeepSeekIntelligence(
            api_key="",
            ocr_engine=_FakeOcrEngine(IntelligenceFailure(OCR_UNAVAILABLE, "engine down")),
        )
        with self.assertRaises(IntelligenceFailure) as down_ctx:
            down_provider.recognize_bill_image(_png_bytes(), "image/png", "wechat")
        self.assertEqual(down_ctx.exception.code, OCR_UNAVAILABLE)

    def test_real_rapidocr_synthetic_screenshot(self) -> None:
        """真实调用本地 RapidOCR 对合成账单截图做像素级识别。"""
        font_path = _find_cjk_font()
        if font_path is None:
            self.skipTest("当前环境无可用中文字体，跳过像素级中文渲染测试")

        img = Image.new("RGB", (760, 480), "white")
        draw = ImageDraw.Draw(img)
        font_title = ImageFont.truetype(font_path, 28)
        font_body = ImageFont.truetype(font_path, 24)
        lines = [
            "账单详情",
            "星巴克咖啡",
            "-35.00",
            "当前状态 支付成功",
            "商品 拿铁咖啡",
            "支付时间 2026-11-10 09:15:00",
            "交易单号 4200009988776655",
        ]
        y = 30
        for idx, text in enumerate(lines):
            draw.text((40, y), text, fill="black", font=font_title if idx < 3 else font_body)
            y += 58
        buf = io.BytesIO()
        img.save(buf, format="PNG")

        provider = DeepSeekIntelligence(api_key="")
        parsed = provider.recognize_bill_image(buf.getvalue(), "image/png", "wechat")
        self.assertEqual(len(parsed.rows), 1)
        row = parsed.rows[0]
        self.assertEqual(row.amount_fen, 3500)
        self.assertEqual(row.flow_type, FlowType.expense)
        self.assertEqual(row.occurred_at, datetime(2026, 11, 10, 9, 15, 0, tzinfo=CST))


class DeepSeekClassificationTest(unittest.TestCase):
    def test_default_never_calls_network_even_with_key(self):
        with patch.dict(os.environ, {"AI_PRIVATE_CLASSIFICATION_ENABLED": "0"}):
            provider = DeepSeekIntelligence(
                api_key="test-key", transport=lambda *args: self.fail("unexpected outbound request")
            )
            result = provider.classify_transactions(
                [_draft("private-row", "姓名测试-敏感标记", "学习用品")], [], use_llm=True
            )[0]
        self.assertEqual(Category.pending, result.category)
        self.assertEqual(ClassificationSource.pending, result.classification_source)
        self.assertIn("本地规则未命中", result.classification_reason)

    def test_rules_first_constant_public_dictionary_and_nonbinding_advice(self):
        captures = []
        def transport(url, headers, payload, timeout):
            captures.append(json.dumps(payload, ensure_ascii=False))
            self.assertLessEqual(timeout, 4)
            return 200, {"choices": [{"message": {"content": json.dumps({
                "suggestions": {"学习用品": "education", "厨具": "shopping",
                                "织物养护": "BAD_MODEL_SECRET", "隐私标记": "health"},
            }, ensure_ascii=False)}}]}

        provider = DeepSeekIntelligence(api_key="test-key", private_classification_enabled=True, transport=transport)
        rules = [ClassificationRule(id="rule-1", version=1, source=Source.wechat,
                                    merchant_normalized="记住商户", category=Category.transport, enabled=True)]
        rows = [
            _draft("ROW-PRIVATE-01", "姓名代号PRIVATE", "学习用品"),
            _draft("ROW-PRIVATE-02", "瑞幸咖啡", "学习用品"),
            _draft("ROW-PRIVATE-03", "记住商户", "学习用品"),
            _draft("ROW-PRIVATE-04", "机构PRIVATE", "手机13800138000备注PRIVATE"),
            _draft("ROW-PRIVATE-05", "机构PRIVATE", "织物养护"),
        ]
        out = provider.classify_transactions(rows, rules, use_llm=True)
        self.assertEqual([r.row_id for r in rows], [r.row_id for r in out])
        self.assertEqual(ClassificationSource.pending, out[0].classification_source)
        self.assertEqual(Category.pending, out[0].category)
        self.assertIn("脱敏 AI 建议「教育」", out[0].classification_reason)
        self.assertNotIn("BAD_MODEL_SECRET", out[4].classification_reason)
        self.assertEqual(ClassificationSource.general_rule, out[1].classification_source)
        self.assertEqual(ClassificationSource.user_rule, out[2].classification_source)
        self.assertNotIn("AI 建议", out[3].classification_reason)
        second = provider.classify_transactions([_draft("different", "another", "厨具")], [], use_llm=True)
        self.assertIn("脱敏 AI 建议「购物」", second[0].classification_reason)
        self.assertEqual(2, len(captures))
        self.assertEqual(captures[0], captures[1])  # no match, count, or transaction dependency
        for sentinel in ("PRIVATE", "13800138000", "ORD-SECRET-123", "2550", "2026-11-10", "row_id"):
            self.assertNotIn(sentinel, captures[0])

    def test_unknown_text_alone_does_not_trigger_outbound(self):
        provider = DeepSeekIntelligence(
            api_key="test-key", private_classification_enabled=True,
            transport=lambda *args: self.fail("private-only text must not trigger a request"),
        )
        row = provider.classify_transactions(
            [_draft("r", "未知商户", "学习用品-姓名隐私备注")], [], use_llm=True
        )[0]
        self.assertEqual(Category.pending, row.category)

    def test_limit_timeout_and_offline_are_visible_and_not_success(self):
        for failure, expected in [
            (429, "MODEL_RATE_LIMITED"),
            (TimeoutError(), MODEL_TIMEOUT),
            (ConnectionError("不得回显的网络标记"), "MODEL_UNAVAILABLE"),
        ]:
            with self.subTest(expected=expected):
                attempts = []
                def transport(*args):
                    attempts.append(args)
                    if isinstance(failure, Exception):
                        raise failure
                    return failure, {}
                provider = DeepSeekIntelligence(
                    api_key="test-key", private_classification_enabled=True, transport=transport
                )
                out = provider.classify_transactions(
                    [_draft("r", "未知商户", "学习用品"), _draft("control", "瑞幸")],
                    [], use_llm=True,
                )
                self.assertEqual(1, len(attempts))
                self.assertEqual(Category.pending, out[0].category)
                self.assertEqual(ClassificationSource.pending, out[0].classification_source)
                self.assertEqual(expected, out[0].issues[0].code)
                self.assertIn("转人工确认", out[0].classification_reason)
                self.assertNotIn("网络标记", out[0].classification_reason)
                self.assertEqual(Category.dining, out[1].category)

    def test_key_and_enabled_do_not_send_ocr_text(self):
        ocr = _FakeOcrEngine([
            _line("账单详情", 20), _line("瑞幸咖啡", 60), _line("-18.00", 100),
            _line("支付时间 2026-11-11 14:20:00", 140), _line("交易单号 OCR-PRIVATE-00", 180),
            _line("附言 PRIVATE-OCR-NOTE 手机13800138000", 220),
        ])
        provider = DeepSeekIntelligence(
            api_key="test-key", private_classification_enabled=True, ocr_engine=ocr,
            transport=lambda *args: self.fail("OCR text must stay local"),
        )
        parsed = provider.recognize_bill_image(_png_bytes(), "image/png", "wechat")
        self.assertEqual(parsed.rows[0].amount_fen, 1800)

class ScreenshotImportApiFlowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        Base.metadata.create_all(app.state.engine)
        factory = app.state.session_factory
        with factory() as db:
            if not db.scalar(select(models.User).where(models.User.username == "ocr_tester")):
                db.add(
                    models.User(
                        id=str(uuid.uuid4()),
                        username="ocr_tester",
                        password_hash=hash_password("OcrPass@2026"),
                        is_active=True,
                    )
                )
                db.commit()

    @patch("app.main.build_intelligence")
    def test_screenshot_upload_process_and_confirm(self, provider_factory) -> None:
        fake_ocr = _FakeOcrEngine(
            [
                _line("账单详情", 20),
                _line("瑞幸咖啡", 60),
                _line("-18.00", 100),
                _line("支付时间 2026-11-11 14:20:00", 140),
                _line("交易单号 wx_ocr_20261111_01", 180),
            ]
        )
        provider_factory.return_value = DeepSeekIntelligence(api_key="", ocr_engine=fake_ocr)
        with TestClient(app) as client:
            login = client.post(
                "/api/auth/login",
                json={"username": "ocr_tester", "password": "OcrPass@2026"},
            )
            self.assertEqual(login.status_code, 200)
            csrf = login.json()["csrf_token"]

            resp = client.post(
                "/api/imports",
                headers={"X-CSRF-Token": csrf},
                data={"source": "wechat", "ingestion_method": "screenshot"},
                files={"file": ("shot.png", _png_bytes(), "image/png")},
            )
            self.assertEqual(resp.status_code, 202)
            batch_id = resp.json()["id"]

            body = _wait_for_review(client, batch_id)
            self.assertEqual(body["status"], BatchStatus.pending_review.value)
            self.assertEqual(len(body["rows"]), 1)
            row = body["rows"][0]
            self.assertEqual(row["amount_fen"], 1800)
            self.assertEqual(row["category"], "dining")
            self.assertEqual(row["classification_source"], "general_rule")

            orig = client.get(f"/api/imports/{batch_id}/original")
            self.assertEqual(orig.status_code, 200)
            self.assertEqual(orig.headers["content-type"], "image/png")

            confirm = client.post(
                f"/api/imports/{batch_id}/confirm",
                headers={"X-CSRF-Token": csrf},
                json={
                    "request_id": "req-ocr-confirm-1",
                    "expected_version": body["version"],
                    "rows": [
                        {
                            "row_id": row["row_id"],
                            "allow_suspected_duplicate": False,
                            "transaction": {
                                "source_transaction_id": row["source_transaction_id"],
                                "occurred_at": row["occurred_at"],
                                "amount_fen": row["amount_fen"],
                                "currency": "CNY",
                                "flow_type": row["flow_type"],
                                "merchant": row["merchant"],
                                "description": row["description"],
                                "category": row["category"],
                            },
                        }
                    ],
                },
            )
            self.assertEqual(confirm.status_code, 200, confirm.text)
            self.assertEqual(confirm.json()["created_count"], 1)


    def test_file_intake_optional_advice_and_downgrades_through_worker(self):
        from dataclasses import replace
        from tests.test_rules_and_exports import _wechat_csv
        for attempt, outcome in enumerate(("disabled", "ok", "limit", "timeout", "offline")):
            with self.subTest(outcome=outcome):
                captures = []
                def transport(_url, _headers, payload, _timeout):
                    captures.append(json.dumps(payload, ensure_ascii=False))
                    if outcome == "limit":
                        return 429, {}
                    if outcome == "timeout":
                        raise TimeoutError
                    if outcome == "offline":
                        raise ConnectionError("EXTERNAL-PRIVATE-MARKER")
                    return 200, {"choices": [{"message": {"content":
                        json.dumps({"suggestions": {"学习用品": "education"}}, ensure_ascii=False)}}]}

                config = replace(app.state.settings, deepseek_api_key="test-key")
                provider = DeepSeekIntelligence(
                    api_key="test-key", private_classification_enabled=outcome != "disabled", transport=transport
                )
                data = _wechat_csv([
                    (f"2026-10-{10+attempt} 10:19:38", "MERCHANT-PRIVATE-CHECK", f"ORDER-PRIVATE-{attempt}"),
                    (f"2026-10-{10+attempt} 10:20:31", "瑞幸咖啡", f"ORDER-CONTROL-{attempt}"),
                ]).replace("测试商品".encode(), "学习用品".encode())
                with patch("app.main.build_intelligence", return_value=provider), TestClient(create_app(config)) as client:
                    login = client.post(
                        "/api/auth/login", json={"username": "ocr_tester", "password": "OcrPass@2026"}
                    )
                    self.assertEqual(200, login.status_code, login.text)
                    uploaded = client.post(
                        "/api/imports",
                        headers={"X-CSRF-Token": login.json()["csrf_token"]},
                        data={"source": "wechat", "ingestion_method": "file"},
                        files={"file": ("wechat.csv", data, "text/csv")},
                    )
                    self.assertEqual(202, uploaded.status_code, uploaded.text)
                    batch = _wait_for_review(client, uploaded.json()["id"])
                self.assertEqual("pending_review", batch["status"])
                self.assertEqual(2, len(batch["rows"]))
                first, control = batch["rows"]
                self.assertEqual("pending", first["category"])
                self.assertEqual("pending", first["classification_source"])
                self.assertEqual("general_rule", control["classification_source"])
                reason = first["classification_reason"]
                self.assertNotIn("EXTERNAL-PRIVATE-MARKER", reason)
                term = {"disabled": "本地规则", "ok": "脱敏 AI 建议「教育」",
                        "limit": "限流", "timeout": "超时", "offline": "不可用"}[outcome]
                self.assertIn(term, reason)
                self.assertEqual(0 if outcome == "disabled" else 1, len(captures))
                if captures:
                    for sentinel in ("MERCHANT-PRIVATE", "ORDER-PRIVATE", "10:19:38", "3500", "row_id"):
                        self.assertNotIn(sentinel, captures[0])


class ResolveMissingFieldsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        Base.metadata.create_all(app.state.engine)
        factory = app.state.session_factory
        with factory() as db:
            for uname in ("resolve_user", "resolve_other"):
                if not db.scalar(select(models.User).where(models.User.username == uname)):
                    db.add(
                        models.User(
                            id=str(uuid.uuid4()),
                            username=uname,
                            password_hash=hash_password("ResolvePass@2026"),
                            is_active=True,
                        )
                    )
            db.commit()

    def test_missing_fields_stay_local_even_when_ai_enabled(self) -> None:
        drafts = [
            TransactionDraft(
                source_transaction_id=None,
                occurred_at=None,
                amount_fen=98057,
                currency="CNY",
                flow_type=FlowType.expense,
                merchant="医院 13800138000",
                description="",
                category=Category.health,
                row_id="row_m1",
                classification_source=ClassificationSource.deepseek,
                classification_reason="医疗消费",
                duplicate_status="unique",
                issues=[
                    Issue(
                        row_id="row_m1",
                        field="occurred_at",
                        code=ISSUE_TIME_MISSING,
                        message="截图时间缺少具体年份（11月6日16:53），请手动补全完整日期",
                    )
                ],
            ),
            TransactionDraft(
                source_transaction_id=None,
                occurred_at=None,
                amount_fen=22000,
                currency="CNY",
                flow_type=FlowType.transfer,
                merchant="刘家铭",
                description="",
                category=Category.pending,
                row_id="row_m2",
                classification_source=ClassificationSource.pending,
                classification_reason="待用户确认",
                duplicate_status="unique",
                issues=[
                    Issue(
                        row_id="row_m2",
                        field="occurred_at",
                        code=ISSUE_TIME_MISSING,
                        message="截图时间缺少具体年份（11月6日17:08），请手动补全完整日期",
                    ),
                    Issue(
                        row_id="row_m2",
                        field="category",
                        code=ISSUE_CATEGORY_UNCERTAIN,
                        message="无法自动判断类别，请手动选择",
                    ),
                ],
            ),
            TransactionDraft(
                source_transaction_id=None,
                occurred_at=None,
                amount_fen=2560,
                currency="CNY",
                flow_type=FlowType.expense,
                merchant="水电服务",
                description="",
                category=Category.housing,
                row_id="row_m3",
                classification_source=ClassificationSource.general_rule,
                classification_reason="命中居住规则",
                duplicate_status="unique",
                issues=[
                    Issue(
                        row_id="row_m3",
                        field="occurred_at",
                        code=ISSUE_TIME_MISSING,
                        message="截图中未识别到交易时间，请手动补全",
                    )
                ],
            ),
        ]

        # 纯年份快捷补全：前两笔有局部日期的补齐，第3笔无月日信息不编造
        year_only = resolve_missing_deterministic(drafts, default_year=2026)
        self.assertEqual(year_only[0].occurred_at, datetime(2026, 11, 6, 16, 53, tzinfo=CST))
        self.assertEqual(year_only[1].occurred_at, datetime(2026, 11, 6, 17, 8, tzinfo=CST))
        self.assertIsNone(year_only[2].occurred_at)
        self.assertEqual(year_only[0].issues, [])
        self.assertEqual([i.code for i in year_only[1].issues], [ISSUE_CATEGORY_UNCERTAIN])

        provider = DeepSeekIntelligence(
            api_key="test-key", private_classification_enabled=True,
            transport=lambda *args: self.fail("user instructions must stay local"),
        )
        resolved = provider.resolve_missing_fields(
            drafts,
            default_year=2026,
            instruction="前2笔是2026年，第3笔是2026年11月1日 12:00，第2笔归类为其他；敏感标记13800138000",
        )
        self.assertEqual(resolved[2].occurred_at, datetime(2026, 11, 1, 12, 0, tzinfo=CST))
        self.assertEqual(resolved[1].category, Category.other)
        self.assertEqual(resolved[1].classification_source, ClassificationSource.manual)
        self.assertTrue(all(not r.issues for r in resolved))

    @patch("app.main.build_intelligence")
    def test_resolve_missing_api_flow_and_duplicate_recheck(self, provider_factory) -> None:
        ocr_lines: list[OcrLine] = []
        provider_factory.return_value = DeepSeekIntelligence(
            api_key="", ocr_engine=_FakeOcrEngine(ocr_lines)
        )
        prev_provider = getattr(app.state, "intelligence_provider", None)
        try:
            with TestClient(app) as client:
                login = client.post(
                    "/api/auth/login",
                    json={"username": "resolve_user", "password": "ResolvePass@2026"},
                )
                self.assertEqual(login.status_code, 200)
                csrf = login.json()["csrf_token"]

                # 先入账一笔 2026-11-06 16:53 医疗 ¥980.57（后续补充年份后应命中判重）
                ocr_lines.extend(
                    [
                        _line("微信支付账单", 10),
                        _line("医疗", 50, 20),
                        _line("-980.57", 50, 120),
                        _line("北京中医药大学深圳医院", 70, 20),
                        _line("11月6日 16:53", 70, 120),
                        _line("转账", 120, 20),
                        _line("-220.00", 120, 120),
                        _line("刘家铭", 140, 20),
                        _line("11月6日 17:08", 140, 120),
                        _line("餐饮", 190, 20),
                        _line("-31.90", 190, 120),
                        _line("塔斯汀中国汉堡", 210, 20),
                    ]
                )

                up1 = client.post(
                    "/api/imports",
                    headers={"X-CSRF-Token": csrf},
                    data={"source": "wechat", "ingestion_method": "screenshot"},
                    files={"file": ("shot1.png", _png_bytes(), "image/png")},
                )
                self.assertEqual(up1.status_code, 202)
                batch1_id = up1.json()["id"]

                # 先用快捷年份补全前2笔（第3笔无时间留空）
                r_detail = _wait_for_review(client, batch1_id)
                self.assertTrue(any(i["code"] == ISSUE_TIME_MISSING for i in r_detail["issues"]))

                # 缺 CSRF 403 / 空参数 422 / 版本冲突 409
                no_csrf = client.post(
                    f"/api/imports/{batch1_id}/resolve-missing",
                    json={"expected_version": r_detail["version"], "default_year": 2026},
                )
                self.assertEqual(no_csrf.status_code, 403)

                bad_empty = client.post(
                    f"/api/imports/{batch1_id}/resolve-missing",
                    headers={"X-CSRF-Token": csrf},
                    json={"expected_version": r_detail["version"], "default_year": None, "instruction": "   "},
                )
                self.assertEqual(bad_empty.status_code, 422)

                stale = client.post(
                    f"/api/imports/{batch1_id}/resolve-missing",
                    headers={"X-CSRF-Token": csrf},
                    json={"expected_version": 999, "default_year": 2026},
                )
                self.assertEqual(stale.status_code, 409)
                self.assertEqual(stale.json()["error"]["code"], "VERSION_CONFLICT")

                # 有 Key 且全局开启可选建议，补全文本仍必须独立于模型/网络。
                app.state.intelligence_provider = DeepSeekIntelligence(
                    api_key="test-key", private_classification_enabled=True,
                    transport=lambda *args: self.fail("must not send private notes"),
                )
                resolved_resp = client.post(
                    f"/api/imports/{batch1_id}/resolve-missing",
                    headers={"X-CSRF-Token": csrf},
                    json={
                        "expected_version": r_detail["version"],
                        "default_year": 2026,
                        "instruction": "前2笔是2026年，第3笔是2026年11月1日 12:00，第2笔归为其他",
                    },
                )
                self.assertEqual(resolved_resp.status_code, 200)
                b1_after = resolved_resp.json()
                self.assertEqual(b1_after["version"], r_detail["version"] + 1)
                self.assertTrue(all(r["occurred_at"] for r in b1_after["rows"]))
                self.assertEqual(b1_after["rows"][1]["category"], "other")
                self.assertEqual(b1_after["rows"][1]["classification_source"], "manual")

                # 确认第一笔入账
                first = b1_after["rows"][0]
                confirm = client.post(
                    f"/api/imports/{batch1_id}/confirm",
                    headers={"X-CSRF-Token": csrf},
                    json={
                        "request_id": "req-resolve-confirm-1",
                        "expected_version": b1_after["version"],
                        "rows": [
                            {
                                "row_id": first["row_id"],
                                "allow_suspected_duplicate": False,
                                "transaction": {
                                    "source_transaction_id": first["source_transaction_id"],
                                    "occurred_at": first["occurred_at"],
                                    "amount_fen": first["amount_fen"],
                                    "currency": "CNY",
                                    "flow_type": first["flow_type"],
                                    "merchant": first["merchant"],
                                    "description": first["description"],
                                    "category": first["category"],
                                },
                            }
                        ],
                    },
                )
                self.assertEqual(confirm.status_code, 200, confirm.text)
                self.assertEqual(confirm.json()["created_count"], 1)

                # 对已完成批次再调 resolve-missing 应返回 409 BATCH_STATE_CONFLICT
                done_conflict = client.post(
                    f"/api/imports/{batch1_id}/resolve-missing",
                    headers={"X-CSRF-Token": csrf},
                    json={"expected_version": b1_after["version"] + 1, "default_year": 2026},
                )
                self.assertEqual(done_conflict.status_code, 409)

                # 再传同一份无年份截图：刚上传识别时第1笔因缺年份为 unique，
                # 补全年份 2026 后重跑判重应自动检出第1笔为 duplicate！
                up2 = client.post(
                    "/api/imports",
                    headers={"X-CSRF-Token": csrf},
                    data={"source": "wechat", "ingestion_method": "screenshot"},
                    files={"file": ("shot2.png", _png_bytes(), "image/png")},
                )
                self.assertEqual(up2.status_code, 202)
                batch2_id = up2.json()["id"]
                b2_before = _wait_for_review(client, batch2_id)
                self.assertEqual(b2_before["rows"][0]["duplicate_status"], "unique")

                b2_after_resp = client.post(
                    f"/api/imports/{batch2_id}/resolve-missing",
                    headers={"X-CSRF-Token": csrf},
                    json={"expected_version": b2_before["version"], "default_year": 2026},
                )
                self.assertEqual(b2_after_resp.status_code, 200)
                b2_after = b2_after_resp.json()
                self.assertEqual(b2_after["rows"][0]["duplicate_status"], "duplicate")
                self.assertTrue(
                    any(i["code"] == "DUPLICATE_EXISTING" for i in b2_after["rows"][0]["issues"])
                )
                self.assertEqual(b2_after["rows"][1]["duplicate_status"], "unique")

                # 越权访问其他用户批次应返回 404
                with TestClient(app) as other_client:
                    other_login = other_client.post(
                        "/api/auth/login",
                        json={"username": "resolve_other", "password": "ResolvePass@2026"},
                    )
                    other_csrf = other_login.json()["csrf_token"]
                    not_owned = other_client.post(
                        f"/api/imports/{batch2_id}/resolve-missing",
                        headers={"X-CSRF-Token": other_csrf},
                        json={"expected_version": b2_after["version"], "default_year": 2026},
                    )
                    self.assertEqual(not_owned.status_code, 404)
        finally:
            app.state.intelligence_provider = prev_provider


if __name__ == "__main__":
    unittest.main()

