"""Default local OCR and rules; optional DeepSeek advice uses only a fixed public catalog."""

from __future__ import annotations

import json
import os
import socket
import urllib.error
import urllib.request
from typing import Any, Callable

from ..contracts import (
    Category,
    ClassificationResult,
    ClassificationRule,
    ClassificationSource,
    Issue,
    ParseResult,
    FlowType,
    TransactionDraft,
)
from .base import (
    ISSUE_CATEGORY_UNCERTAIN,
    MODEL_OUTPUT_INVALID,
    MODEL_RATE_LIMITED,
    MODEL_UNAVAILABLE,
    MODEL_TIMEOUT,
    OCR_UNAVAILABLE,
    IntelligenceFailure,
    assert_one_result_per_row,
)
from .fallback import FallbackIntelligence
from .normalize import normalize_merchant
from .ocr import OcrEngine, RapidOcrEngine, extract_bill_from_image
from .resolve import resolve_missing_deterministic
from .rules import classify_by_keywords

_DEFAULT_BASE_URL = "https://api.deepseek.com"
_DEFAULT_MODEL = "deepseek-chat"
_CALL_TIMEOUT_SECONDS = 4.0

# Private bill text is compared exactly on-device. The same *entire*, fixed,
# public catalog is sent for any qualifying batch, never its matching subset,
# quantities, record IDs or draft data. Do not add health/financial topics.
_PUBLIC_TOPICS = {
    "学习用品": ("education", "shopping"),
    "厨具": ("shopping", "other"),
    "织物养护": ("shopping", "other"),
    "家居装饰": ("housing", "shopping"),
}
_CATEGORY_LABELS = {
    "education": "教育", "shopping": "购物", "housing": "居住", "other": "其他",
}
_CLASSIFY_PROMPT = (
    "为下列公开常见物品用途建议个人记账类别。只返回 JSON 对象 "
    "{\"suggestions\":{\"标签\":\"类别代码\"}}。只能选给定代码；没有合适的省略，"
    "不要输出理由、推断用户或描述交易。"
)
_CATALOG_JSON = json.dumps({"public_topics": _PUBLIC_TOPICS}, ensure_ascii=False)


# (status_code, body_dict)
HttpTransport = Callable[[str, dict[str, str], dict[str, Any], float], tuple[int, dict[str, Any]]]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

def _default_transport(
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    timeout: float,
) -> tuple[int, dict[str, Any]]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.build_opener(_NoRedirect()).open(req, timeout=timeout) as resp:
            raw = resp.read(32769)
            if len(raw) > 32768:
                raise ValueError("model response too large")
            return resp.status, json.loads(raw)
    except urllib.error.HTTPError as exc:
        # Do not retain remote error text (or any data it echoes).
        exc.close()
        return exc.code, {}
    except (TimeoutError, socket.timeout) as exc:
        raise TimeoutError("request timed out") from exc
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, (TimeoutError, socket.timeout)):
            raise TimeoutError("request timed out") from exc
        raise ConnectionError("network request failed") from exc


def _strip_json_fence(text: str) -> str:
    cleaned = (text or "").strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.split("\n", 1)[-1]
        if cleaned.endswith("```"):
            cleaned = cleaned.rsplit("```", 1)[0]
    return cleaned.strip()


def _public_topic(description: str) -> str:
    # The CSV parser may add the payment method to the private description.
    # Compare only the original product label; this never leaves the process.
    return normalize_merchant(description.partition(" · 支付方式：")[0])


class DeepSeekIntelligence:
    """结合离线 OCR、规则引擎与 DeepSeek API 的完整智能模块实现。"""

    name = "deepseek"

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        timeout_seconds: float = _CALL_TIMEOUT_SECONDS,
        private_classification_enabled: bool | None = None,
        ocr_engine: OcrEngine | None = None,
        transport: HttpTransport | None = None,
    ) -> None:
        self.api_key = (
            os.environ.get("DEEPSEEK_API_KEY", "") if api_key is None else api_key
        ).strip()
        raw_url = (
            os.environ.get("DEEPSEEK_BASE_URL", _DEFAULT_BASE_URL)
            if base_url is None
            else base_url
        ).strip()
        self.base_url = (raw_url or _DEFAULT_BASE_URL).rstrip("/")
        raw_model = (
            os.environ.get("DEEPSEEK_MODEL", _DEFAULT_MODEL) if model is None else model
        ).strip()
        self.model = raw_model or _DEFAULT_MODEL
        self.timeout_seconds = max(0.1, min(_CALL_TIMEOUT_SECONDS, timeout_seconds))
        self.private_classification_enabled = (
            os.environ.get("AI_PRIVATE_CLASSIFICATION_ENABLED", "").strip().lower() in {"1", "true", "yes", "on"}
            if private_classification_enabled is None else private_classification_enabled
        )
        self._fallback = FallbackIntelligence()
        self._ocr_engine: OcrEngine = ocr_engine or RapidOcrEngine()
        self._transport: HttpTransport = transport or _default_transport

    # ---- 文件解析（T01） ----

    def parse_bill_file(self, data: bytes, filename: str, source: str) -> ParseResult:
        return self._fallback.parse_bill_file(data, filename, source)

    # ---- 截图识别（T06） ----

    def recognize_bill_image(
        self, data: bytes, mime_type: str, source: str
    ) -> ParseResult:
        if mime_type and mime_type not in ("image/png", "image/jpeg"):
            raise IntelligenceFailure(OCR_UNAVAILABLE, f"不支持的截图格式：{mime_type}")
        return extract_bill_from_image(data, source, ocr_engine=self._ocr_engine)

    # ---- 商户标准化 ----

    def normalize_merchant(self, raw: str) -> str:
        return normalize_merchant(raw)

    # ---- 三层分类（T04） ----

    def classify_transactions(
        self,
        rows: list[TransactionDraft],
        rules: list[ClassificationRule],
        use_llm: bool = False,
    ) -> list[ClassificationResult]:
        """Use local rules first; privacy mode can only advise on unresolved rows."""
        by_merchant: dict[str, ClassificationRule] = {}
        for rule in rules:
            if rule.enabled and rule.source is not None:
                by_merchant.setdefault(rule.merchant_normalized, rule)

        resolved: dict[str, ClassificationResult] = {}
        unmatched: list[TransactionDraft] = []

        for row in rows:
            hit = by_merchant.get(normalize_merchant(row.merchant))
            if hit is not None:
                resolved[row.row_id] = ClassificationResult(
                    row_id=row.row_id,
                    category=hit.category,
                    classification_source=ClassificationSource.user_rule,
                    classification_reason=f"命中本人规则（{hit.merchant_normalized}）",
                    issues=[],
                )
                continue

            matched = classify_by_keywords(row.merchant, row.description, row.flow_type)
            if matched is not None:
                category, reason = matched
                resolved[row.row_id] = ClassificationResult(
                    row_id=row.row_id,
                    category=category,
                    classification_source=ClassificationSource.general_rule,
                    classification_reason=reason,
                    issues=[],
                )
                continue

            unmatched.append(row)

        if unmatched:
            eligible = {
                row.row_id: topic
                for row in unmatched
                if row.flow_type is FlowType.expense
                and (topic := _public_topic(row.description)) in _PUBLIC_TOPICS
            }
            suggested: dict[str, str] = {}
            privacy_error: IntelligenceFailure | None = None
            if eligible and use_llm and self.api_key and self.private_classification_enabled:
                try:
                    suggested = self._request_public_catalog()
                except IntelligenceFailure as exc:
                    privacy_error = exc
            for row in unmatched:
                topic = eligible.get(row.row_id)
                category = suggested.get(topic) if topic else None
                if category:
                    reason = f"脱敏 AI 建议「{_CATEGORY_LABELS[category]}」，请核对后手动选择；尚未应用。"
                    code = ISSUE_CATEGORY_UNCERTAIN
                elif privacy_error and topic:
                    reason = privacy_error.message
                    code = privacy_error.code
                else:
                    reason = "本地规则未命中，待人工确认。"
                    code = ISSUE_CATEGORY_UNCERTAIN
                resolved[row.row_id] = self._pending_result(
                    row.row_id, code=code, reason=reason, issue_message=reason
                )

        ordered = [resolved[row.row_id] for row in rows]
        assert_one_result_per_row(rows, ordered)
        return ordered

    def _request_public_catalog(self) -> dict[str, str]:
        # The outbound API accepts no caller-provided prompt or records.
        if not (self.private_classification_enabled and self.api_key):
            return {}
        if not self.base_url.startswith("https://"):
            raise IntelligenceFailure(MODEL_OUTPUT_INVALID, "脱敏 AI 需要 HTTPS，已转人工确认。")
        payload = {
            "model": self.model,
            "temperature": 0,
            "max_tokens": 350,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": _CLASSIFY_PROMPT},
                {"role": "user", "content": _CATALOG_JSON},
            ],
        }
        try:
            suffix = "" if self.base_url.endswith("/v1") else "/v1"
            status, body = self._transport(
                f"{self.base_url}{suffix}/chat/completions",
                {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
                payload, self.timeout_seconds,
            )
            if status == 429:
                raise IntelligenceFailure(MODEL_RATE_LIMITED)
            if status in {408, 504}:
                raise IntelligenceFailure(MODEL_TIMEOUT, "脱敏 AI 服务超时，已转人工确认。")
            if status != 200:
                raise IntelligenceFailure(MODEL_UNAVAILABLE)
            raw = body["choices"][0]["message"]["content"]
            if not isinstance(raw, str) or len(raw) > 4096:
                raise ValueError
            data = json.loads(_strip_json_fence(raw))
            items = data["suggestions"]
            if not isinstance(items, dict):
                raise ValueError
            # Unknown topics, wrong category codes, or model prose never get stored/rendered.
            return {
                topic: value for topic, value in items.items()
                if topic in _PUBLIC_TOPICS and isinstance(value, str) and value in _PUBLIC_TOPICS[topic]
            }
        except IntelligenceFailure:
            raise
        except TimeoutError as exc:
            raise IntelligenceFailure(MODEL_TIMEOUT, "脱敏 AI 服务超时，已转人工确认。") from exc
        except (ConnectionError, OSError) as exc:
            raise IntelligenceFailure(MODEL_UNAVAILABLE) from exc
        except Exception as exc:
            raise IntelligenceFailure(MODEL_OUTPUT_INVALID, "脱敏 AI 返回结果无效，已转人工确认。") from exc

    @staticmethod
    def _pending_result(
        row_id: str, *, code: str, reason: str, issue_message: str
    ) -> ClassificationResult:
        return ClassificationResult(
            row_id=row_id,
            category=Category.pending,
            classification_source=ClassificationSource.pending,
            classification_reason=reason[:120],
            issues=[
                Issue(
                    row_id=row_id,
                    field="category",
                    code=code,
                    message=issue_message,
                )
            ],
        )

    def resolve_missing_fields(
        self,
        rows: list[TransactionDraft],
        *,
        default_year: int | None = None,
        instruction: str | None = None,
    ) -> list[TransactionDraft]:
        """Supplement missing fields locally; never send user notes or records."""
        return resolve_missing_deterministic(
            rows, default_year=default_year, instruction=instruction
        )
