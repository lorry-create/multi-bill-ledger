"""官方账单 JSON API 直连服务（非截图 / 非文件）。

支持三条官方开放接口：
1. 支付宝开放平台 `alipay.data.bill.accountlog.query`（RSA2 SHA256WithRSA 签名 + JSON 响应）
2. Plaid Open Banking `/transactions/sync`（Sandbox 自动换取 access_token + 游标增量同步借记卡/信用卡 JSON）
3. Stripe REST v1 `/v1/balance_transactions`（Bearer Test Key + Request-Id 追踪 + 结构化 JSON）
"""

from __future__ import annotations

import base64
import calendar
import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Callable

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import models
from ..api_sync_schemas import (
    OfficialApiConfigInput,
    OfficialApiConnectionList,
    OfficialApiConnectionOut,
    OfficialApiProvider,
    OfficialApiSampleRecord,
    OfficialApiSyncRequest,
    OfficialApiSyncResponse,
    OfficialApiTestResponse,
)
from ..config import Settings
from ..contracts import (
    Category,
    ClassificationSource,
    ErrorDetails,
    FlowType,
    IngestionMethod,
    Issue,
    Source,
    TransactionDraft,
)
from ..crypto import CryptoError, decrypt_json, encrypt_bytes, encrypt_json
from ..db import as_utc, utcnow
from ..errors import ApiError
from ..intelligence.base import (
    ISSUE_INVALID_TIME,
    ISSUE_TIME_MISSING,
    IntelligenceFailure,
    IntelligenceProvider,
    assert_one_result_per_row,
)
from ..intelligence.factory import build_intelligence
from ..sync_schemas import SyncRunStatus, SyncTriggerType
from . import accounts as accounts_service
from . import imports as imports_service
from . import sync as sync_service

logger = logging.getLogger("app.services.official_api_sync")

CST = timezone(timedelta(hours=8))

FEASIBILITY_NOTE = (
    "微信支付个人账单未开放个人 OAuth/APIv3 拉取接口（仅商户号可按商户维度下载对账单），"
    "个人端通过 PC 微信 RPA 与邮箱/目录监听闭环；支付宝开放平台支持沙箱/应用 RSA2 签名调用 "
    "alipay.data.bill.accountlog.query 获取 JSON 账务明细；银行卡通道采用国际通用的 Plaid Open Banking "
    "标准接口与 Stripe REST API 演示真实 JSON 直连与跨源信用卡去重。"
)


@dataclass(frozen=True)
class HttpRequest:
    method: str
    url: str
    headers: dict[str, str]
    body: bytes | None = None
    timeout: float = 15.0


@dataclass(frozen=True)
class HttpResponse:
    status_code: int
    headers: dict[str, str]
    body: bytes


HttpTransport = Callable[[HttpRequest], HttpResponse]


def _default_http_transport(req: HttpRequest) -> HttpResponse:
    request = urllib.request.Request(
        req.url,
        data=req.body,
        headers=req.headers,
        method=req.method,
    )
    try:
        with urllib.request.urlopen(request, timeout=req.timeout) as resp:
            return HttpResponse(
                status_code=int(getattr(resp, "status", 200)),
                headers={k.lower(): v for k, v in resp.headers.items()},
                body=resp.read(),
            )
    except urllib.error.HTTPError as exc:
        return HttpResponse(
            status_code=int(exc.code),
            headers={k.lower(): v for k, v in exc.headers.items()} if exc.headers else {},
            body=exc.read(),
        )
    except urllib.error.URLError as exc:
        raise ApiError(
            "OFFICIAL_API_UNREACHABLE",
            502,
            f"无法连接官方 API 网关：{exc.reason}",
            ErrorDetails(),
        ) from exc
    except TimeoutError as exc:
        raise ApiError(
            "OFFICIAL_API_TIMEOUT",
            504,
            "官方 API 网关请求超时，请稍后重试",
            ErrorDetails(),
        ) from exc


@dataclass(frozen=True)
class _ProviderMeta:
    provider: OfficialApiProvider
    title: str
    subtitle: str
    source: Source
    protocol: str
    setup_url: str
    setup_steps: tuple[str, ...]


_PROVIDER_META: dict[OfficialApiProvider, _ProviderMeta] = {
    "alipay_openapi": _ProviderMeta(
        provider="alipay_openapi",
        title="支付宝开放平台（沙箱 / 应用账务 API）",
        subtitle="调用官方 alipay.data.bill.accountlog.query（RSA2 签名），直接获取结构化 JSON 账务明细",
        source=Source.alipay,
        protocol="RSA2 OpenAPI JSON",
        setup_url="https://open.alipay.com/develop/sandbox/app",
        setup_steps=(
            "登录支付宝开放平台 → 研发服务 → 沙箱应用（2 分钟免费开通）",
            "复制沙箱 AppID 与系统生成的 RSA2 应用私钥（PKCS8）",
            "填入下方表单并点击「测试连通」，即可直接拉取 JSON 账单明细",
        ),
    ),
    "plaid_sandbox": _ProviderMeta(
        provider="plaid_sandbox",
        title="Plaid Open Banking（银行/信用卡 JSON API）",
        subtitle="自动换取沙箱 access_token 并通过 /transactions/sync 增量拉取借记卡与信用卡 JSON 流水",
        source=Source.bank,
        protocol="Plaid Open Banking JSON",
        setup_url="https://dashboard.plaid.com/signup",
        setup_steps=(
            "免费注册 Plaid Developer 账号，无需绑卡即可获得 Sandbox client_id 与 secret",
            "填入 client_id 与 sandbox secret 后点击「测试连通」或「一键拉取」",
            "系统自动调用 /sandbox/public_token/create 建卡并增量同步信用卡/储蓄卡流水",
        ),
    ),
    "stripe_api": _ProviderMeta(
        provider="stripe_api",
        title="Stripe Test Mode（REST 资金流水 API）",
        subtitle="使用 Bearer sk_test_... 直连 /v1/balance_transactions，记录官方 Request-Id 凭证",
        source=Source.bank,
        protocol="Stripe REST v1 JSON",
        setup_url="https://dashboard.stripe.com/register",
        setup_steps=(
            "登录 Stripe Dashboard → 开启右上角 Test mode（测试模式）",
            "进入 Developers → API keys 复制 Secret key（sk_test_...）",
            "填入下方密钥即可一键拉取测试模式收款、退款与手续费 JSON 流水",
        ),
    ),
}

_PROVIDER_ORDER: tuple[OfficialApiProvider, ...] = (
    "alipay_openapi",
    "plaid_sandbox",
    "stripe_api",
)


def _mask_secret(value: str, *, keep_head: int = 6, keep_tail: int = 4) -> str:
    clean = (value or "").strip()
    if not clean:
        return ""
    if len(clean) <= keep_head + keep_tail:
        return clean[:2] + "***"
    return f"{clean[:keep_head]}***{clean[-keep_tail:]}"


def _plaid_gateway(env: str) -> str:
    clean = (env or "sandbox").strip().lower()
    if clean == "production":
        return "https://production.plaid.com"
    if clean == "development":
        return "https://development.plaid.com"
    return "https://sandbox.plaid.com"


def _default_gateway(provider: OfficialApiProvider, settings: Settings) -> str:
    if provider == "alipay_openapi":
        return settings.alipay_openapi_gateway or "https://openapi-sandbox.dl.alipaydev.com/gateway.do"
    if provider == "plaid_sandbox":
        return _plaid_gateway(settings.plaid_env)
    return (settings.stripe_api_base or "https://api.stripe.com").rstrip("/")


def _env_credentials(provider: OfficialApiProvider, settings: Settings) -> dict[str, str]:
    if provider == "alipay_openapi":
        if settings.alipay_openapi_app_id and settings.alipay_openapi_private_key:
            return {
                "app_id": settings.alipay_openapi_app_id,
                "private_key": settings.alipay_openapi_private_key,
            }
        return {}
    if provider == "plaid_sandbox":
        if settings.plaid_client_id and settings.plaid_secret:
            return {
                "client_id": settings.plaid_client_id,
                "secret": settings.plaid_secret,
            }
        return {}
    if settings.stripe_secret_key:
        return {"secret": settings.stripe_secret_key}
    return {}


def _read_row_credentials(row: models.ApiBillConnection | None, key: str) -> dict[str, Any]:
    if row is None or not row.encrypted_credentials:
        return {}
    try:
        data = decrypt_json(key, row.encrypted_credentials)
        return data if isinstance(data, dict) else {}
    except CryptoError:
        return {}


def _resolve_runtime_config(
    db: Session,
    user_id: str,
    provider: OfficialApiProvider,
    settings: Settings,
) -> tuple[models.ApiBillConnection | None, dict[str, Any], str, bool, bool]:
    """返回 (row, creds, gateway_url, uses_env_default, enabled)。"""
    row = db.scalar(
        select(models.ApiBillConnection).where(
            models.ApiBillConnection.user_id == user_id,
            models.ApiBillConnection.provider == provider,
        )
    )
    user_creds = _read_row_credentials(row, settings.data_encryption_key)
    env_creds = _env_credentials(provider, settings)
    default_gw = _default_gateway(provider, settings)

    if _has_required_creds(provider, user_creds):
        gw = (row.gateway_url if row and row.gateway_url else default_gw).strip()
        return row, user_creds, gw, False, bool(row.enabled if row else True)

    if env_creds:
        merged = dict(env_creds)
        if user_creds.get("access_token"):
            merged["access_token"] = user_creds["access_token"]
        gw = (row.gateway_url if row and row.gateway_url else default_gw).strip()
        return row, merged, gw, True, bool(row.enabled if row else True)

    gw = (row.gateway_url if row and row.gateway_url else default_gw).strip()
    return row, user_creds, gw, False, bool(row.enabled if row else True)


def _has_required_creds(provider: OfficialApiProvider, creds: dict[str, Any]) -> bool:
    if provider == "alipay_openapi":
        return bool(str(creds.get("app_id") or "").strip() and str(creds.get("private_key") or "").strip())
    if provider == "plaid_sandbox":
        return bool(str(creds.get("client_id") or "").strip() and str(creds.get("secret") or "").strip())
    return bool(str(creds.get("secret") or "").strip())


def _credential_summary(provider: OfficialApiProvider, creds: dict[str, Any], uses_env: bool) -> str:
    if not _has_required_creds(provider, creds):
        return "尚未配置凭证"
    suffix = "（环境变量预置）" if uses_env else "（已加密保存）"
    if provider == "alipay_openapi":
        return f"AppID {_mask_secret(str(creds.get('app_id', '')), keep_head=4, keep_tail=4)} {suffix}"
    if provider == "plaid_sandbox":
        has_token = " · 已绑卡" if creds.get("access_token") else ""
        return f"Client {_mask_secret(str(creds.get('client_id', '')), keep_head=4, keep_tail=4)}{has_token} {suffix}"
    return f"Key {_mask_secret(str(creds.get('secret', '')), keep_head=7, keep_tail=4)} {suffix}"


def _to_connection_out(
    provider: OfficialApiProvider,
    row: models.ApiBillConnection | None,
    creds: dict[str, Any],
    gateway_url: str,
    uses_env: bool,
    enabled: bool,
) -> OfficialApiConnectionOut:
    meta = _PROVIDER_META[provider]
    return OfficialApiConnectionOut(
        provider=provider,
        title=meta.title,
        subtitle=meta.subtitle,
        source=meta.source,
        protocol=meta.protocol,
        configured=_has_required_creds(provider, creds),
        uses_env_default=uses_env,
        enabled=enabled,
        gateway_url=gateway_url,
        credential_summary=_credential_summary(provider, creds, uses_env),
        has_cursor=bool(row and row.last_cursor),
        last_trace_id=row.last_trace_id if row else None,
        last_synced_at=as_utc(row.last_synced_at) if row else None,
        setup_url=meta.setup_url,
        setup_steps=list(meta.setup_steps),
    )


def list_connections(
    db: Session, user_id: str, settings: Settings
) -> OfficialApiConnectionList:
    items: list[OfficialApiConnectionOut] = []
    for provider in _PROVIDER_ORDER:
        row, creds, gw, uses_env, enabled = _resolve_runtime_config(
            db, user_id, provider, settings
        )
        items.append(_to_connection_out(provider, row, creds, gw, uses_env, enabled))
    return OfficialApiConnectionList(items=items, feasibility_note=FEASIBILITY_NOTE)


def save_connection(
    db: Session,
    user_id: str,
    provider: OfficialApiProvider,
    payload: OfficialApiConfigInput,
    settings: Settings,
) -> OfficialApiConnectionOut:
    row = db.scalar(
        select(models.ApiBillConnection).where(
            models.ApiBillConnection.user_id == user_id,
            models.ApiBillConnection.provider == provider,
        )
    )
    if payload.clear_user_override:
        if row is not None:
            db.delete(row)
            db.commit()
        row2, creds, gw, uses_env, enabled = _resolve_runtime_config(
            db, user_id, provider, settings
        )
        return _to_connection_out(provider, row2, creds, gw, uses_env, enabled)

    prev = _read_row_credentials(row, settings.data_encryption_key)
    updated: dict[str, Any] = dict(prev)

    if provider == "alipay_openapi":
        app_id = (payload.app_id or "").strip() or str(prev.get("app_id") or "")
        private_key = (payload.private_key or "").strip() or str(prev.get("private_key") or "")
        if not app_id or not private_key:
            raise ApiError(
                "API_CREDENTIALS_REQUIRED",
                422,
                "请填写支付宝开放平台 AppID 与 RSA2 应用私钥",
                ErrorDetails(),
            )
        _normalize_rsa_pem(private_key)
        updated = {"app_id": app_id, "private_key": private_key}
    elif provider == "plaid_sandbox":
        client_id = (payload.client_id or "").strip() or str(prev.get("client_id") or "")
        secret = (payload.secret or "").strip() or str(prev.get("secret") or "")
        if not client_id or not secret:
            raise ApiError(
                "API_CREDENTIALS_REQUIRED",
                422,
                "请填写 Plaid client_id 与 secret",
                ErrorDetails(),
            )
        updated = {"client_id": client_id, "secret": secret}
        if payload.access_token and payload.access_token.strip():
            updated["access_token"] = payload.access_token.strip()
        elif prev.get("access_token"):
            updated["access_token"] = prev["access_token"]
    else:
        secret = (payload.secret or "").strip() or str(prev.get("secret") or "")
        if not secret:
            raise ApiError(
                "API_CREDENTIALS_REQUIRED",
                422,
                "请填写 Stripe Secret Key（如 sk_test_...）",
                ErrorDetails(),
            )
        updated = {"secret": secret}

    gw = (payload.gateway_url or "").strip() or None
    enc = encrypt_json(settings.data_encryption_key, updated)
    now = utcnow()
    if row is None:
        row = models.ApiBillConnection(
            id=str(uuid.uuid4()),
            user_id=user_id,
            provider=provider,
            enabled=payload.enabled,
            gateway_url=gw,
            encrypted_credentials=enc,
            created_at=now,
            updated_at=now,
        )
        db.add(row)
    else:
        row.enabled = payload.enabled
        row.gateway_url = gw
        row.encrypted_credentials = enc
        row.updated_at = now
    db.commit()
    row, creds, resolved_gw, uses_env, enabled = _resolve_runtime_config(
        db, user_id, provider, settings
    )
    return _to_connection_out(provider, row, creds, resolved_gw, uses_env, enabled)


# ---------------------------------------------------------------- 支付宝 RSA2 与网关


def _normalize_rsa_pem(raw_key: str) -> bytes:
    cleaned = (raw_key or "").replace("\\n", "\n").strip()
    if not cleaned:
        raise ApiError("API_KEY_INVALID", 422, "RSA2 应用私钥不能为空", ErrorDetails())
    if "-----BEGIN " not in cleaned:
        compact = "".join(cleaned.split())
        lines = [compact[i : i + 64] for i in range(0, len(compact), 64)]
        cleaned = (
            "-----BEGIN PRIVATE KEY-----\n"
            + "\n".join(lines)
            + "\n-----END PRIVATE KEY-----"
        )
    pem_bytes = cleaned.encode("utf-8")
    try:
        serialization.load_pem_private_key(pem_bytes, password=None)
    except Exception as exc:
        raise ApiError(
            "API_KEY_INVALID",
            422,
            f"RSA2 应用私钥格式无效，请粘贴完整的 PKCS8/PKCS1 PEM 私钥（{type(exc).__name__}）",
            ErrorDetails(),
        ) from exc
    return pem_bytes


def sign_alipay_rsa2(params: dict[str, str], private_key_raw: str) -> str:
    """按支付宝开放平台 RSA2 规范对请求参数签名。"""
    pem_bytes = _normalize_rsa_pem(private_key_raw)
    private_key = serialization.load_pem_private_key(pem_bytes, password=None)
    items = sorted((k, v) for k, v in params.items() if v is not None and v != "" and k != "sign")
    unsigned = "&".join(f"{k}={v}" for k, v in items)
    signature = private_key.sign(
        unsigned.encode("utf-8"),
        padding.PKCS1v15(),
        hashes.SHA256(),
    )
    return base64.b64encode(signature).decode("ascii")


def _month_bounds(target_month: str | None) -> tuple[str, str]:
    now = datetime.now(CST)
    if target_month:
        year, month = (int(p) for p in target_month.split("-"))
        last_day = calendar.monthrange(year, month)[1]
        start = datetime(year, month, 1, 0, 0, 0, tzinfo=CST)
        end = datetime(year, month, last_day, 23, 59, 59, tzinfo=CST)
        return start.strftime("%Y-%m-%d %H:%M:%S"), end.strftime("%Y-%m-%d %H:%M:%S")
    end = now
    start = (end - timedelta(days=29)).replace(hour=0, minute=0, second=0, microsecond=0)
    return start.strftime("%Y-%m-%d %H:%M:%S"), end.strftime("%Y-%m-%d %H:%M:%S")


def _call_alipay_accountlog(
    gateway_url: str,
    creds: dict[str, Any],
    *,
    target_month: str | None,
    limit: int,
    transport: HttpTransport,
) -> tuple[dict[str, Any], str | None]:
    start_time, end_time = _month_bounds(target_month)
    biz_content = json.dumps(
        {
            "start_time": start_time,
            "end_time": end_time,
            "page_no": "1",
            "page_size": str(min(limit, 200)),
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )
    params: dict[str, str] = {
        "app_id": str(creds["app_id"]).strip(),
        "method": "alipay.data.bill.accountlog.query",
        "format": "JSON",
        "charset": "utf-8",
        "sign_type": "RSA2",
        "timestamp": datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S"),
        "version": "1.0",
        "biz_content": biz_content,
    }
    params["sign"] = sign_alipay_rsa2(params, str(creds["private_key"]))
    encoded = urllib.parse.urlencode(params).encode("utf-8")
    resp = transport(
        HttpRequest(
            method="POST",
            url=gateway_url,
            headers={"Content-Type": "application/x-www-form-urlencoded; charset=utf-8"},
            body=encoded,
        )
    )
    if resp.status_code >= 400:
        raise ApiError(
            "OFFICIAL_API_ERROR",
            502,
            f"支付宝开放平台网关返回 HTTP {resp.status_code}",
            ErrorDetails(),
        )
    try:
        data = json.loads(resp.body.decode("utf-8"))
    except Exception as exc:
        raise ApiError("OFFICIAL_API_ERROR", 502, "支付宝开放平台返回了非 JSON 响应", ErrorDetails()) from exc

    body = data.get("alipay_data_bill_accountlog_query_response") or {}
    trace_id = (
        resp.headers.get("alipay-trace-id")
        or resp.headers.get("x-trace-id")
        or body.get("trace_id")
    )
    code = str(body.get("code") or "")
    sub_code = str(body.get("sub_code") or "")
    if code != "10000":
        # 沙箱账期内无流水时部分环境返回 40004 + ACQ.NO_RECORD / NO_BILL
        if "NO_RECORD" in sub_code or "NO_DATA" in sub_code or "NOT_EXIST" in sub_code:
            return {"detail_list": [], "raw": data}, trace_id
        detail = body.get("sub_msg") or body.get("msg") or code or "未知错误"
        raise ApiError(
            "OFFICIAL_API_ERROR",
            502,
            f"支付宝开放平台拒绝请求（{sub_code or code}）：{detail}",
            ErrorDetails(),
        )
    return data, trace_id


def _parse_yuan_fen(raw: Any) -> int:
    try:
        dec = Decimal(str(raw).strip())
    except (InvalidOperation, ValueError):
        return 0
    return int(abs((dec * 100).quantize(Decimal("1"))))


def _official_time(
    provider: OfficialApiProvider, raw: Any, row_id: str
) -> tuple[datetime | None, list[Issue]]:
    """原始时间缺失或无效时保留草稿，不能用同步时刻替代交易时间。"""
    value = "" if raw is None else str(raw).strip()
    try:
        if provider == "alipay_openapi":
            return datetime.strptime(value, "%Y-%m-%d %H:%M:%S").replace(tzinfo=CST), []
        if provider == "plaid_sandbox":
            return datetime.strptime(value, "%Y-%m-%d").replace(hour=12, tzinfo=CST), []
        # Stripe 的 created 为 Unix 秒；不要把布尔值、小数或毫秒值截成有效时间。
        if not value.isascii() or not value.isdigit() or int(value) <= 0:
            raise ValueError("Invalid Stripe timestamp")
        return datetime.fromtimestamp(int(value), tz=CST), []
    except (ValueError, OverflowError, OSError):
        return None, [
            Issue(
                row_id=row_id,
                field="occurred_at",
                code=ISSUE_INVALID_TIME if value else ISSUE_TIME_MISSING,
                message="交易时间无法识别，请核对后补齐" if value else "交易时间缺失，请核对后补齐",
            )
        ]


def _parse_alipay_records(data: dict[str, Any]) -> list[TransactionDraft]:
    body = data.get("alipay_data_bill_accountlog_query_response") or data
    details = body.get("detail_list") or []
    drafts: list[TransactionDraft] = []
    for idx, item in enumerate(details, start=1):
        if not isinstance(item, dict):
            continue
        raw_amount = str(item.get("trans_amount") or "0").strip()
        amount_fen = _parse_yuan_fen(raw_amount)
        if amount_fen <= 0:
            continue
        direction = str(item.get("direction") or "").strip()
        biz_type = str(item.get("type") or "").strip()
        is_refund = "退款" in biz_type
        if is_refund:
            flow = FlowType.refund
        elif direction == "收入" or (not direction and not raw_amount.startswith("-")):
            flow = FlowType.income
        elif direction == "转账":
            flow = FlowType.transfer
        else:
            flow = FlowType.expense

        row_id = f"alipay-api-{idx}"
        occ, time_issues = _official_time("alipay_openapi", item.get("trans_dt"), row_id)

        tx_id = str(item.get("account_log_id") or item.get("alipay_order_no") or "").strip() or None
        merchant = str(item.get("other_account") or item.get("merchant_order_no") or biz_type or "支付宝开放平台交易").strip()[:500]
        memo = str(item.get("trans_memo") or "").strip()
        desc_parts = [p for p in (biz_type, memo, "[支付宝开放平台 API]") if p]
        drafts.append(
            TransactionDraft(
                row_id=row_id,
                source_transaction_id=tx_id,
                occurred_at=occ,
                amount_fen=amount_fen,
                currency="CNY",
                flow_type=flow,
                merchant=merchant or "支付宝交易",
                description=" · ".join(desc_parts)[:2000],
                category=Category.pending,
                classification_source=ClassificationSource.pending,
                classification_reason="",
                duplicate_status="unique",
                issues=time_issues,
                time_precision="datetime",
            )
        )
    return drafts


# ---------------------------------------------------------------- Plaid Open Banking


def _plaid_post(
    gateway_url: str,
    path: str,
    payload: dict[str, Any],
    transport: HttpTransport,
) -> dict[str, Any]:
    url = f"{gateway_url.rstrip('/')}{path}"
    resp = transport(
        HttpRequest(
            method="POST",
            url=url,
            headers={"Content-Type": "application/json"},
            body=json.dumps(payload).encode("utf-8"),
        )
    )
    try:
        data = json.loads(resp.body.decode("utf-8"))
    except Exception as exc:
        raise ApiError("OFFICIAL_API_ERROR", 502, f"Plaid {path} 返回非 JSON 响应", ErrorDetails()) from exc
    if resp.status_code >= 400:
        err_code = data.get("error_code") or resp.status_code
        err_msg = data.get("error_message") or "Plaid 请求失败"
        raise ApiError(
            "OFFICIAL_API_ERROR",
            502,
            f"Plaid API 错误（{err_code}）：{err_msg}",
            ErrorDetails(),
        )
    return data


def _ensure_plaid_access_token(
    gateway_url: str,
    creds: dict[str, Any],
    transport: HttpTransport,
) -> tuple[str, bool, str | None]:
    existing = str(creds.get("access_token") or "").strip()
    if existing:
        return existing, False, None
    if "sandbox" not in gateway_url.lower():
        raise ApiError(
            "API_CREDENTIALS_REQUIRED",
            422,
            "非沙箱环境请先提供已授权的 Plaid access_token",
            ErrorDetails(),
        )
    pub = _plaid_post(
        gateway_url,
        "/sandbox/public_token/create",
        {
            "client_id": creds["client_id"],
            "secret": creds["secret"],
            "institution_id": "ins_109508",
            "initial_products": ["transactions"],
        },
        transport,
    )
    exchanged = _plaid_post(
        gateway_url,
        "/item/public_token/exchange",
        {
            "client_id": creds["client_id"],
            "secret": creds["secret"],
            "public_token": pub["public_token"],
        },
        transport,
    )
    return str(exchanged["access_token"]), True, exchanged.get("request_id")


def _parse_plaid_records(
    sync_data: dict[str, Any],
    accounts_map: dict[str, str],
    fx_usd_to_cny: float,
) -> list[TransactionDraft]:
    added = sync_data.get("added") or []
    drafts: list[TransactionDraft] = []
    for idx, item in enumerate(added, start=1):
        if not isinstance(item, dict):
            continue
        raw_amount = float(item.get("amount") or 0)
        if raw_amount == 0:
            continue
        ccy = str(item.get("iso_currency_code") or "USD").upper()
        abs_amt = abs(raw_amount)
        if ccy == "CNY":
            amount_fen = max(1, round(abs_amt * 100))
        else:
            amount_fen = max(1, round(abs_amt * fx_usd_to_cny * 100))

        name = str(item.get("merchant_name") or item.get("name") or "Plaid 银行交易").strip()
        pfc = item.get("personal_finance_category") or {}
        primary_cat = str(pfc.get("primary") or "").upper()
        if "LOAN_PAYMENTS" in primary_cat or "CREDIT CARD" in name.upper():
            flow = FlowType.repayment if raw_amount > 0 else FlowType.income
        elif raw_amount > 0:
            flow = FlowType.expense
        else:
            flow = FlowType.income

        row_id = f"plaid-api-{idx}"
        occ, time_issues = _official_time("plaid_sandbox", item.get("date"), row_id)

        acct_label = accounts_map.get(str(item.get("account_id") or ""), "Bank Account")
        tx_id = str(item.get("transaction_id") or "").strip()
        src_id = f"plaid:{tx_id}" if tx_id else None
        desc = f"[Plaid Open Banking API · {acct_label}"
        if ccy != "CNY":
            desc += f" · 原币种 {ccy} {abs_amt:.2f}"
        desc += "]"

        drafts.append(
            TransactionDraft(
                row_id=row_id,
                source_transaction_id=src_id,
                occurred_at=occ,
                amount_fen=amount_fen,
                currency="CNY",
                flow_type=flow,
                merchant=name[:500],
                description=desc[:2000],
                category=Category.pending,
                classification_source=ClassificationSource.pending,
                classification_reason="",
                duplicate_status="unique",
                issues=time_issues,
                time_precision="date",
            )
        )
    return drafts


# ---------------------------------------------------------------- Stripe REST API


def _stripe_get(
    gateway_url: str,
    path: str,
    secret_key: str,
    transport: HttpTransport,
) -> tuple[dict[str, Any], str | None]:
    url = f"{gateway_url.rstrip('/')}{path}"
    resp = transport(
        HttpRequest(
            method="GET",
            url=url,
            headers={"Authorization": f"Bearer {secret_key}"},
        )
    )
    trace_id = resp.headers.get("request-id")
    try:
        data = json.loads(resp.body.decode("utf-8"))
    except Exception as exc:
        raise ApiError("OFFICIAL_API_ERROR", 502, f"Stripe {path} 返回非 JSON 响应", ErrorDetails()) from exc
    if resp.status_code >= 400:
        err = data.get("error") or {}
        msg = err.get("message") or f"HTTP {resp.status_code}"
        raise ApiError(
            "OFFICIAL_API_ERROR",
            502,
            f"Stripe API 拒绝请求：{msg}",
            ErrorDetails(),
        )
    return data, trace_id


def _parse_stripe_records(data: dict[str, Any], fx_usd_to_cny: float) -> list[TransactionDraft]:
    rows = data.get("data") or []
    drafts: list[TransactionDraft] = []
    for idx, item in enumerate(rows, start=1):
        if not isinstance(item, dict):
            continue
        raw_minor = int(item.get("amount") or 0)
        if raw_minor == 0:
            continue
        ccy = str(item.get("currency") or "usd").lower()
        abs_minor = abs(raw_minor)
        if ccy == "cny":
            amount_fen = max(1, abs_minor)
        else:
            amount_fen = max(1, round(abs_minor * fx_usd_to_cny))

        tx_type = str(item.get("type") or "charge").lower()
        if tx_type == "refund":
            flow = FlowType.refund
        elif tx_type in {"payout", "transfer"}:
            flow = FlowType.transfer
        elif raw_minor > 0 and tx_type in {"charge", "payment"}:
            flow = FlowType.income
        else:
            flow = FlowType.expense

        row_id = f"stripe-api-{idx}"
        occ, time_issues = _official_time("stripe_api", item.get("created"), row_id)
        tx_id = str(item.get("id") or "").strip() or None
        raw_desc = str(item.get("description") or "").strip()
        merchant = raw_desc or f"Stripe {tx_type}"
        desc = f"[Stripe REST API · {tx_type}"
        if ccy != "cny":
            desc += f" · 原币种 {ccy.upper()} {abs_minor / 100:.2f}"
        desc += "]"

        drafts.append(
            TransactionDraft(
                row_id=row_id,
                source_transaction_id=tx_id,
                occurred_at=occ,
                amount_fen=amount_fen,
                currency="CNY",
                flow_type=flow,
                merchant=merchant[:500],
                description=desc[:2000],
                category=Category.pending,
                classification_source=ClassificationSource.pending,
                classification_reason="",
                duplicate_status="unique",
                issues=time_issues,
                time_precision="datetime",
            )
        )
    return drafts


# ---------------------------------------------------------------- 连通性测试与同步入账


def test_connection(
    db: Session,
    user_id: str,
    provider: OfficialApiProvider,
    settings: Settings,
    *,
    http_transport: HttpTransport | None = None,
) -> OfficialApiTestResponse:
    transport = http_transport or _default_http_transport
    row, creds, gateway_url, _uses_env, _enabled = _resolve_runtime_config(
        db, user_id, provider, settings
    )
    if not _has_required_creds(provider, creds):
        raise ApiError(
            "API_CREDENTIALS_REQUIRED",
            422,
            f"尚未配置 {_PROVIDER_META[provider].title} 凭证，请先填写或配置环境变量",
            ErrorDetails(),
        )

    t0 = time.monotonic()
    trace_id: str | None = None
    if provider == "alipay_openapi":
        _data, trace_id = _call_alipay_accountlog(
            gateway_url, creds, target_month=None, limit=1, transport=transport
        )
        msg = "支付宝开放平台 RSA2 签名与网关连通成功"
    elif provider == "plaid_sandbox":
        access_token, token_created, req_id = _ensure_plaid_access_token(
            gateway_url, creds, transport
        )
        acct_resp = _plaid_post(
            gateway_url,
            "/accounts/get",
            {
                "client_id": creds["client_id"],
                "secret": creds["secret"],
                "access_token": access_token,
            },
            transport,
        )
        trace_id = acct_resp.get("request_id") or req_id
        if token_created:
            _persist_connection_state(
                db,
                user_id,
                provider,
                row,
                gateway_url,
                {**creds, "access_token": access_token},
                settings.data_encryption_key,
                trace_id=trace_id,
            )
            db.commit()
        count = len(acct_resp.get("accounts") or [])
        msg = f"Plaid Open Banking 连通成功，检测到 {count} 个沙箱银行/信用卡账户"
    else:
        bal, trace_id = _stripe_get(
            gateway_url, "/v1/balance", str(creds["secret"]), transport
        )
        avail = bal.get("available") or []
        msg = f"Stripe REST API 连通成功（{len(avail)} 个可用币种余额）"

    latency_ms = max(1, int((time.monotonic() - t0) * 1000))
    return OfficialApiTestResponse(
        provider=provider,
        ok=True,
        gateway_url=gateway_url,
        trace_id=trace_id,
        latency_ms=latency_ms,
        message=msg,
    )


def _persist_connection_state(
    db: Session,
    user_id: str,
    provider: OfficialApiProvider,
    row: models.ApiBillConnection | None,
    gateway_url: str,
    creds: dict[str, Any],
    encryption_key: str,
    *,
    cursor: str | None = None,
    trace_id: str | None = None,
    synced_at: datetime | None = None,
) -> models.ApiBillConnection:
    now = utcnow()
    enc = encrypt_json(encryption_key, creds)
    if row is None:
        row = models.ApiBillConnection(
            id=str(uuid.uuid4()),
            user_id=user_id,
            provider=provider,
            enabled=True,
            gateway_url=gateway_url,
            encrypted_credentials=enc,
            last_cursor=cursor,
            last_trace_id=trace_id,
            last_synced_at=synced_at,
            created_at=now,
            updated_at=now,
        )
        db.add(row)
        db.flush()
    else:
        row.encrypted_credentials = enc
        if cursor is not None:
            row.last_cursor = cursor
        if trace_id is not None:
            row.last_trace_id = trace_id
        if synced_at is not None:
            row.last_synced_at = synced_at
        row.updated_at = now
    return row


def sync_official_api(
    db: Session,
    user_id: str,
    provider: OfficialApiProvider,
    req: OfficialApiSyncRequest,
    settings: Settings,
    *,
    intelligence_provider: IntelligenceProvider | None = None,
    http_transport: HttpTransport | None = None,
) -> OfficialApiSyncResponse:
    transport = http_transport or _default_http_transport
    meta = _PROVIDER_META[provider]
    row, creds, gateway_url, _uses_env, enabled = _resolve_runtime_config(
        db, user_id, provider, settings
    )
    if not _has_required_creds(provider, creds):
        raise ApiError(
            "API_CREDENTIALS_REQUIRED",
            422,
            f"尚未配置 {meta.title} 凭证，请先填写或配置环境变量",
            ErrorDetails(),
        )
    if not enabled:
        raise ApiError(
            "API_PROVIDER_DISABLED",
            422,
            f"{meta.title} 已被停用，请先启用后再同步",
            ErrorDetails(),
        )

    clean_account_id = (req.account_id or "").strip() or None
    if clean_account_id is not None:
        accounts_service.load_owned_account(db, user_id, clean_account_id)

    trace_id: str | None = None
    next_cursor: str | None = None
    updated_creds = dict(creds)
    raw_evidence_obj: dict[str, Any] = {}

    if provider == "alipay_openapi":
        raw_json, trace_id = _call_alipay_accountlog(
            gateway_url,
            creds,
            target_month=req.target_month,
            limit=req.limit,
            transport=transport,
        )
        drafts = _parse_alipay_records(raw_json)
        raw_evidence_obj = {"provider": provider, "gateway_url": gateway_url, "trace_id": trace_id, "payload": raw_json}
    elif provider == "plaid_sandbox":
        access_token, _created, _ex_req = _ensure_plaid_access_token(
            gateway_url, creds, transport
        )
        updated_creds["access_token"] = access_token
        acct_resp = _plaid_post(
            gateway_url,
            "/accounts/get",
            {
                "client_id": creds["client_id"],
                "secret": creds["secret"],
                "access_token": access_token,
            },
            transport,
        )
        accounts_map: dict[str, str] = {}
        for acct in acct_resp.get("accounts") or []:
            aid = str(acct.get("account_id") or "")
            aname = str(acct.get("name") or acct.get("official_name") or "Bank")
            mask = str(acct.get("mask") or "").strip()
            accounts_map[aid] = f"{aname}(尾号{mask})" if mask else aname

        cursor_in = None if req.reset_cursor else (row.last_cursor if row else None)
        sync_body: dict[str, Any] = {
            "client_id": creds["client_id"],
            "secret": creds["secret"],
            "access_token": access_token,
            "count": min(req.limit, 100),
        }
        if cursor_in:
            sync_body["cursor"] = cursor_in
        sync_resp = _plaid_post(gateway_url, "/transactions/sync", sync_body, transport)
        trace_id = sync_resp.get("request_id") or acct_resp.get("request_id")
        next_cursor = sync_resp.get("next_cursor")
        drafts = _parse_plaid_records(sync_resp, accounts_map, settings.fx_usd_to_cny)
        raw_evidence_obj = {"provider": provider, "gateway_url": gateway_url, "trace_id": trace_id, "payload": sync_resp}
    else:
        qs = f"?limit={min(req.limit, 100)}"
        if req.target_month:
            y, m = (int(p) for p in req.target_month.split("-"))
            last_day = calendar.monthrange(y, m)[1]
            gte = int(datetime(y, m, 1, 0, 0, 0, tzinfo=CST).timestamp())
            lte = int(datetime(y, m, last_day, 23, 59, 59, tzinfo=CST).timestamp())
            qs += f"&created[gte]={gte}&created[lte]={lte}"
        stripe_json, trace_id = _stripe_get(
            gateway_url, f"/v1/balance_transactions{qs}", str(creds["secret"]), transport
        )
        drafts = _parse_stripe_records(stripe_json, settings.fx_usd_to_cny)
        raw_evidence_obj = {"provider": provider, "gateway_url": gateway_url, "trace_id": trace_id, "payload": stripe_json}

    drafts = drafts[: imports_service.MAX_DRAFT_ROWS]
    key = settings.data_encryption_key
    now = utcnow()
    run_id = str(uuid.uuid4())
    idem = f"official-api:{provider}:{run_id}"

    if not drafts:
        run = models.SyncRun(
            id=run_id,
            user_id=user_id,
            source=meta.source.value,
            trigger_type=SyncTriggerType.manual.value,
            target_month=req.target_month,
            status=SyncRunStatus.completed.value,
            auto_confirm=True,
            fetched_count=0,
            imported_count=0,
            skipped_duplicate_count=0,
            needs_review_count=0,
            idempotency_key=idem,
            created_at=now,
            started_at=now,
            finished_at=now,
            encrypted_detail=sync_service._encode_detail(
                key, None, f"{meta.title} 已连通，本次账期暂无新增流水"
            ),
        )
        db.add(run)
        _persist_connection_state(
            db,
            user_id,
            provider,
            row,
            gateway_url,
            updated_creds,
            key,
            cursor=next_cursor,
            trace_id=trace_id,
            synced_at=now,
        )
        db.commit()
        return OfficialApiSyncResponse(
            provider=provider,
            source=meta.source,
            gateway_url=gateway_url,
            trace_id=trace_id,
            run_id=run.id,
            batch_id=None,
            status=run.status,
            fetched_count=0,
            imported_count=0,
            skipped_duplicate_count=0,
            needs_review_count=0,
            sample_records=[],
            message="官方 API 连通正常，本次账期暂无新增 JSON 交易流水",
        )

    issues: list[Issue] = [issue for draft in drafts for issue in draft.issues]
    intel = intelligence_provider or build_intelligence("fallback-rules")
    rules = imports_service.load_rules(db, user_id, meta.source.value, key)
    try:
        use_llm = bool(settings.deepseek_api_key and intel.name != "fallback-rules")
        results = intel.classify_transactions(drafts, rules, use_llm=use_llm)
        assert_one_result_per_row(drafts, results)
    except IntelligenceFailure as exc:
        issues.append(Issue(row_id=None, field="category", code=exc.code, message=exc.message))
    else:
        by_row = {res.row_id: res for res in results}
        drafts = [
            draft.model_copy(
                update={
                    "category": by_row[draft.row_id].category,
                    "classification_source": by_row[draft.row_id].classification_source,
                    "classification_reason": by_row[draft.row_id].classification_reason,
                    # 官方 JSON 流水结构完整，仅类别待选（field == "category"）不阻塞自动入账
                    "issues": list(draft.issues)
                    + [
                        issue
                        for issue in by_row[draft.row_id].issues
                        if issue.field != "category"
                    ],
                }
            )
            for draft in drafts
        ]
        for res in results:
            issues.extend(res.issues)

    drafts = imports_service.mark_duplicates(
        db,
        user_id=user_id,
        source=meta.source.value,
        drafts=drafts,
        key=key,
        issues=issues,
    )

    raw_bytes = json.dumps(raw_evidence_obj, ensure_ascii=False).encode("utf-8")
    batch_name = f"{provider}_{now.strftime('%Y%m%d_%H%M%S')}.json"
    batch = models.ImportBatch(
        id=str(uuid.uuid4()),
        user_id=user_id,
        account_id=clean_account_id if meta.source is Source.bank else None,
        source=meta.source.value,
        ingestion_method=IngestionMethod.file.value,
        status=imports_service.STATUS_PENDING_REVIEW,
        version=1,
        progress_current=len(drafts),
        progress_total=len(drafts),
        created_at=now,
        updated_at=now,
        started_at=now,
        expires_at=now + timedelta(hours=settings.batch_draft_ttl_hours),
        encrypted_filename=encrypt_json(
            key,
            {
                "name": batch_name,
                "media_type": "application/json",
                "file_digest": None,
                "visual_fp": None,
                "duplicate_match": None,
            },
        ),
        encrypted_original=encrypt_bytes(key, raw_bytes),
        encrypted_rows=encrypt_json(
            key,
            {
                "rows": [draft.model_dump(mode="json") for draft in drafts],
                "issues": [issue.model_dump(mode="json") for issue in issues],
            },
        ),
        encrypted_issues=None,
    )
    db.add(batch)
    db.flush()

    run = models.SyncRun(
        id=run_id,
        user_id=user_id,
        source=meta.source.value,
        trigger_type=SyncTriggerType.manual.value,
        target_month=req.target_month,
        status=SyncRunStatus.running.value,
        auto_confirm=True,
        idempotency_key=idem,
        import_batch_id=batch.id,
        fetched_count=len(drafts),
        created_at=now,
        started_at=now,
    )
    db.add(run)

    allowed, clean, exact_dups, reason = sync_service._can_auto_confirm_drafts(
        drafts,
        has_duplicate_file=False,
        auto_confirm=True,
    )

    if not allowed:
        run.status = SyncRunStatus.needs_review.value
        run.needs_review_count = len(drafts)
        run.finished_at = now
        run.encrypted_detail = sync_service._encode_detail(key, "NEEDS_REVIEW", reason)
        msg = f"已从 {meta.title} 拉取 {len(drafts)} 笔 JSON 流水，其中部分待人工核对"
    elif not clean:
        batch.status = imports_service.STATUS_COMPLETED
        batch.version += 1
        batch.updated_at = now
        run.status = SyncRunStatus.completed.value
        run.imported_count = 0
        run.skipped_duplicate_count = len(exact_dups)
        run.needs_review_count = 0
        run.finished_at = now
        run.encrypted_detail = sync_service._encode_detail(
            key, None, f"{meta.title}：{len(exact_dups)} 笔 JSON 流水均已入账，本次自动跳过"
        )
        msg = f"已拉取 {len(drafts)} 笔 JSON 流水，均已存在（跳过重复 {len(exact_dups)} 笔）"
    else:
        db.commit()
        confirm_payload = sync_service._build_confirm_input(batch, clean)
        result = imports_service.confirm_batch(db, batch, confirm_payload, settings)
        run.status = SyncRunStatus.completed.value
        run.imported_count = result.created_count
        run.skipped_duplicate_count = result.duplicate_count + len(exact_dups)
        run.needs_review_count = 0
        run.finished_at = utcnow()
        run.encrypted_detail = sync_service._encode_detail(
            key,
            None,
            f"{meta.title} JSON 直连入账完成：新增 {result.created_count} 笔，跳过重复 {run.skipped_duplicate_count} 笔",
        )
        if meta.source in (Source.alipay, Source.wechat):
            sync_service._update_connector_cursor(
                db, user_id, meta.source.value, req.target_month, drafts
            )
        msg = f"官方 JSON API 直连入账成功：拉取 {len(drafts)} 笔，新增 {result.created_count} 笔，跳过重复 {run.skipped_duplicate_count} 笔"

    _persist_connection_state(
        db,
        user_id,
        provider,
        row,
        gateway_url,
        updated_creds,
        key,
        cursor=next_cursor,
        trace_id=trace_id,
        synced_at=utcnow(),
    )
    db.commit()

    samples = [
        OfficialApiSampleRecord(
            source_transaction_id=d.source_transaction_id,
            occurred_at=d.occurred_at.isoformat() if d.occurred_at else "",
            amount_fen=d.amount_fen or 0,
            flow_type=d.flow_type or FlowType.expense,
            merchant=d.merchant,
            category=d.category,
            duplicate_status=d.duplicate_status,
        )
        for d in drafts[:5]
    ]

    return OfficialApiSyncResponse(
        provider=provider,
        source=meta.source,
        gateway_url=gateway_url,
        trace_id=trace_id,
        run_id=run.id,
        batch_id=batch.id,
        status=run.status,
        fetched_count=run.fetched_count,
        imported_count=run.imported_count,
        skipped_duplicate_count=run.skipped_duplicate_count,
        needs_review_count=run.needs_review_count,
        sample_records=samples,
        message=msg,
    )
