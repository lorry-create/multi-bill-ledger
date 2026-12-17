"""纯函数：解析 PC 微信「微信支付」服务通知卡片文本为标准化交易记录。

支持的典型微信支付通知类型：
1. 微信支付凭证 / 扣费凭证 / 自动扣费通知 -> expense
2. 收款到账通知 / 二维码收款到账通知 / 赞赏到账通知 -> income
3. 退款到账通知 / 微信支付退款通知 -> refund
4. 零钱通转入/转出、信用卡还款 -> transfer / repayment
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from .base import CollectedRecord

CST = timezone(timedelta(hours=8))

# 金额匹配：支持 ￥38.50 / ¥1,200.00 / 38.50元
_AMOUNT_RE = re.compile(r"(?:[￥¥]\s*|金额[:：\s]*)([0-9][0-9,]*(?:\.[0-9]{1,2})?)\s*元?")
# 时间匹配：2026-11-23 12:05:11 / 2026年11月23日 12:05 / 11月23日 12:05
_FULL_TIME_RE = re.compile(
    r"(20\d{2})[-/年](\d{1,2})[-/月](\d{1,2})日?\s+(\d{1,2}):(\d{2})(?::(\d{2}))?"
)
_MD_TIME_RE = re.compile(r"(\d{1,2})[-/月](\d{1,2})日?\s+(\d{1,2}):(\d{2})(?::(\d{2}))?")
_HM_ONLY_RE = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*$")

_MERCHANT_KEYS = (
    "收款方",
    "付款商家",
    "消费商户",
    "商户名称",
    "商品",
    "扣费项目",
    "收款商户",
    "退款商户",
    "对方账户",
    "付款方",
    "来源",
)
_METHOD_KEYS = ("支付方式", "扣款方式", "退款方式", "收款方式", "入账方式")
_ORDER_KEYS = ("交易单号", "商户单号", "订单号")


def _parse_amount_fen(text: str) -> int | None:
    # 优先匹配带货币符号的行，其次匹配“金额”标签行
    for line in text.splitlines():
        if "￥" in line or "¥" in line or "金额" in line:
            match = _AMOUNT_RE.search(line)
            if match:
                val = _to_fen(match.group(1))
                if val is not None:
                    return val
    match = _AMOUNT_RE.search(text)
    if match:
        return _to_fen(match.group(1))
    return None


def _to_fen(raw: str) -> int | None:
    try:
        dec = Decimal(raw.replace(",", "").strip())
    except InvalidOperation:
        return None
    fen = int((dec * 100).quantize(Decimal("1")))
    return fen if fen >= 1 else None


def _detect_flow_type(text: str) -> tuple[str, str] | None:
    """根据卡片标题识别交易方向与卡片类型说明。无法识别为账单卡片时返回 None。"""
    head = "\n".join(text.splitlines()[:4])
    if any(kw in head for kw in ("退款", "退回")):
        return "refund", "微信支付退款通知"
    if any(kw in head for kw in ("信用卡还款", "还款成功", "还款通知")):
        return "repayment", "微信信用卡还款"
    if any(kw in head for kw in ("零钱通", "转入成功", "转出成功", "提现到账", "零钱提现")):
        return "transfer", "微信零钱/零钱通流转"
    if any(kw in head for kw in ("收款到账", "收款通知", "赞赏到账", "转账收款", "已收款")):
        return "income", "微信收款到账通知"
    if any(
        kw in head
        for kw in (
            "微信支付凭证",
            "支付成功",
            "扣费凭证",
            "扣费成功",
            "自动扣费",
            "消费通知",
            "付款金额",
            "微信支付",
        )
    ):
        return "expense", "微信支付凭证"
    return None


def _extract_kv(lines: list[str], keys: tuple[str, ...]) -> str | None:
    for idx, line in enumerate(lines):
        stripped = line.strip()
        for key in keys:
            if stripped.startswith(key):
                rest = stripped[len(key) :].lstrip(" :：")
                if rest:
                    return rest
                if idx + 1 < len(lines):
                    nxt = lines[idx + 1].strip()
                    if nxt and not any(nxt.startswith(k) for k in keys):
                        return nxt
    return None


def _parse_occurred_at(
    text: str,
    *,
    reference_time: datetime | None = None,
) -> datetime:
    ref = reference_time or datetime.now(CST)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=CST)

    m = _FULL_TIME_RE.search(text)
    if m:
        year, month, day, hour, minute, sec = m.groups()
        return datetime(
            int(year),
            int(month),
            int(day),
            int(hour),
            int(minute),
            int(sec or 0),
            tzinfo=CST,
        )

    m2 = _MD_TIME_RE.search(text)
    if m2:
        month, day, hour, minute, sec = m2.groups()
        candidate = datetime(
            ref.year,
            int(month),
            int(day),
            int(hour),
            int(minute),
            int(sec or 0),
            tzinfo=CST,
        )
        # 跨年修正（例如 1 月读到去年 12 月的卡片）
        if candidate > ref + timedelta(days=2):
            candidate = candidate.replace(year=ref.year - 1)
        return candidate

    for line in text.splitlines():
        m3 = _HM_ONLY_RE.match(line)
        if m3:
            hour, minute = m3.groups()
            return ref.replace(hour=int(hour), minute=int(minute), second=0, microsecond=0)

    return ref.replace(second=0, microsecond=0)


def parse_wechat_payment_card(
    card_text: str,
    *,
    reference_time: datetime | None = None,
) -> CollectedRecord | None:
    """解析单张 PC 微信「微信支付」消息卡片文本。

    不是有效交易卡片（如系统公告、优惠券提醒、密码通知）时返回 None。
    """
    cleaned = "\n".join(line.strip() for line in (card_text or "").splitlines() if line.strip())
    if not cleaned:
        return None
    # 排除账单解压密码消息、营销广告与记账日报汇总
    if any(
        ignore in cleaned
        for ignore in ("解压密码", "账单下载", "记账日报", "月度账单已生成", "支付安全提醒")
    ):
        return None

    flow_info = _detect_flow_type(cleaned)
    if flow_info is None:
        return None
    flow_type, title_desc = flow_info

    amount_fen = _parse_amount_fen(cleaned)
    if amount_fen is None:
        return None

    lines = cleaned.splitlines()
    merchant = _extract_kv(lines, _MERCHANT_KEYS)
    if not merchant:
        if flow_type == "income":
            merchant = "微信收款"
        elif flow_type == "refund":
            merchant = "微信支付退款"
        elif flow_type == "repayment":
            merchant = "信用卡还款"
        elif flow_type == "transfer":
            merchant = "微信零钱通"
        else:
            merchant = "微信商户"

    pay_method = _extract_kv(lines, _METHOD_KEYS)
    order_id = _extract_kv(lines, _ORDER_KEYS)
    occurred_at = _parse_occurred_at(cleaned, reference_time=reference_time)

    desc_parts = [title_desc]
    if pay_method:
        desc_parts.append(pay_method)
    description = " · ".join(desc_parts)

    sig_raw = "|".join(
        [
            flow_type,
            occurred_at.strftime("%Y%m%d%H%M"),
            str(amount_fen),
            merchant,
            order_id or "",
        ]
    )
    event_id = "wxcard_" + hashlib.sha256(sig_raw.encode("utf-8")).hexdigest()[:24]

    return CollectedRecord(
        external_event_id=event_id,
        source_transaction_id=order_id,
        occurred_at=occurred_at,
        flow_type=flow_type,
        amount_fen=amount_fen,
        merchant=merchant[:120],
        description=description[:300],
        raw_card_text=cleaned[:2000],
    )
