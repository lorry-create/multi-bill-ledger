"""跨来源待对账（T04）双层识别引擎：确定性规则召回 + DeepSeek 语义复核。

设计原则（对应《归账后续开发计划》3.2 节与项目脱敏纪律）：
1. 规则层硬约束：
   - 仅同币种、绝对金额完全一致的跨来源/跨账户交易才生成候选；金额接近绝不强行合并（R2）。
   - 时间窗口严格区分 `datetime`（精确到秒）与 `date`（仅入账日）两种精度，防止仅日期记录被误判。
   - 覆盖 R1（平台消费 ↔ 银行卡扣款）、R3（内部转账/信用卡还款）、R4（跨来源同一笔退款去重）。
2. 大模型层（DeepSeek）：
   - 仅传脱敏后的最小字段（来源、时间与精度、金额分、收支方向、商户、摘要、账户类型），绝不传卡号、单号与用户信息。
   - 未配置 `DEEPSEEK_API_KEY`、网络失败或超时（20s）时自动无感降级回纯规则，如实标注来源，绝不伪造 `deepseek`。
"""

from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Callable

from .deepseek import (
    _CALL_TIMEOUT_SECONDS,
    _DEFAULT_BASE_URL,
    _DEFAULT_MODEL,
    HttpTransport,
    _default_transport,
    _strip_json_fence,
)

logger = logging.getLogger("app.intelligence.reconciler")

_PLATFORM_SOURCES = {"wechat", "alipay"}

_WECHAT_CHANNEL_CUES = (
    "财付通",
    "微信支付",
    "微信零钱",
    "微信",
    "tenpay",
    "wechat",
    "wxpay",
)
_ALIPAY_CHANNEL_CUES = (
    "支付宝",
    "蚂蚁",
    "花呗",
    "余额宝",
    "alipay",
)
_GENERIC_PAY_CHANNEL_CUES = (
    "网联",
    "银联",
    "快捷支付",
    "快捷消费",
    "代扣",
    "消费",
    "pos",
    "扫码",
    "网上支付",
    "无卡支付",
)
_TRANSFER_CUES = (
    "转账",
    "转入",
    "转出",
    "提现",
    "充值",
    "零钱通",
    "零钱充值",
    "余额宝",
    "还款",
    "信用卡",
    "自转",
    "本人",
    "跨行",
    "他行",
    "网银",
    "手机银行",
)
_REFUND_CUES = ("退款", "冲正", "退货", "返还", "退回", "撤销")
_WALLET_ONLY_CUES = ("零钱", "零钱通", "余额宝", "账户余额")
_BANK_BRAND_CUES = (
    ("招商", "招行", "cmb"),
    ("工商", "工行", "icbc"),
    ("建设", "建行", "ccb"),
    ("农业", "农行", "abc"),
    ("中国银行", "中行", "boc"),
    ("交通", "交行", "bcm"),
    ("平安", "pingan"),
    ("浦发", "spdb"),
    ("中信", "citic"),
    ("兴业", "cib"),
    ("民生", "cmbc"),
    ("广发", "cgb"),
    ("光大", "ceb"),
)
_LAST4_RE = re.compile(r"(?:尾号|\(|（)(\d{4})(?:\)|）)?")


def _extract_payment_channel(text: str) -> tuple[str, str | None, str | None]:
    """从平台摘要/备注提取支付方式：(通道类型, 银行族名, 4位卡尾号)。"""
    lower = (text or "").lower()
    if not lower.strip():
        return "unknown", None, None

    bank_family: str | None = None
    for aliases in _BANK_BRAND_CUES:
        if any(alias in lower for alias in aliases):
            bank_family = aliases[0]
            break

    last4_m = _LAST4_RE.search(text or "")
    last4 = last4_m.group(1) if last4_m else None

    if bank_family or last4 or "信用卡" in lower or "储蓄卡" in lower or "借记卡" in lower:
        return "bank_card", bank_family, last4

    if any(cue in lower for cue in _WALLET_ONLY_CUES) and "银行" not in lower and "卡" not in lower:
        return "wallet_only", None, None

    return "unknown", None, None

_TOKEN_RE = re.compile(r"[\u4e00-\u9fff]{2,}|[a-z0-9]{3,}", re.IGNORECASE)
_STOP_TOKENS = {
    "微信支付",
    "支付宝",
    "财付通",
    "银联",
    "网联",
    "快捷支付",
    "商户消费",
    "消费",
    "支出",
    "收入",
    "人民币",
    "有限",
    "公司",
    "中国",
    "银行",
}

_VALID_RELATIONS = {"r1_same_expense", "r3_internal_transfer", "r4_refund_dedupe"}


@dataclass(frozen=True)
class TxnView:
    id: str
    source: str
    account_id: str | None
    account_label: str | None
    account_type: str | None
    occurred_at: datetime
    occurred_at_str: str
    time_precision: str  # "datetime" | "date"
    amount_fen: int
    currency: str
    flow_type: str
    merchant: str
    description: str
    category: str
    month_index: str


@dataclass
class ReconciliationCandidate:
    primary: TxnView
    secondary: TxnView
    relation_type: str  # r1_same_expense | r3_internal_transfer | r4_refund_dedupe
    confidence: int
    match_source: str = "rule"  # rule | deepseek
    rule_reason: str = ""
    ai_reason: str | None = None
    reason: str = ""
    signals: list[str] = field(default_factory=list)

    @property
    def pair_key(self) -> str:
        return canonical_pair_key(self.primary.id, self.secondary.id)


def canonical_pair_key(txn_a: str, txn_b: str) -> str:
    return f"{txn_a}:{txn_b}" if txn_a < txn_b else f"{txn_b}:{txn_a}"


def _combined_text(txn: TxnView) -> str:
    return f"{txn.merchant} {txn.description}".strip().lower()


def _has_any(text: str, keywords: tuple[str, ...]) -> list[str]:
    lower = text.lower()
    return [kw for kw in keywords if kw.lower() in lower]


def _extract_tokens(text: str) -> set[str]:
    tokens = set()
    for match in _TOKEN_RE.findall(text.lower()):
        if match not in _STOP_TOKENS:
            tokens.add(match)
    return tokens


def _shared_merchant_tokens(a: TxnView, b: TxnView) -> list[str]:
    ta = _extract_tokens(f"{a.merchant} {a.description}")
    tb = _extract_tokens(f"{b.merchant} {b.description}")
    if not ta or not tb:
        return []
    hits: set[str] = set()
    for x in ta:
        for y in tb:
            if x == y or (len(x) >= 2 and x in y) or (len(y) >= 2 and y in x):
                hits.add(x if len(x) <= len(y) else y)
    return sorted(hits)[:3]


def _time_relation(
    a: TxnView,
    b: TxnView,
    *,
    max_dt_minutes: float,
    max_date_days: int,
) -> tuple[bool, str, float]:
    """根据两条记录的时间精度判断是否落在窗口内，返回 (是否命中, 中文时间描述, 近似分钟差)。"""
    if a.time_precision == "date" or b.time_precision == "date":
        day_diff = abs((a.occurred_at.date() - b.occurred_at.date()).days)
        if day_diff > max_date_days:
            return False, "", float(day_diff * 1440)
        desc = "同一天记账（含日期精度记录）" if day_diff == 0 else f"相差 {day_diff} 天（含日期精度记录）"
        return True, desc, float(day_diff * 1440)

    delta_seconds = abs((a.occurred_at - b.occurred_at).total_seconds())
    delta_minutes = delta_seconds / 60.0
    if delta_minutes > max_dt_minutes:
        return False, "", delta_minutes

    if delta_seconds < 60:
        desc = f"时间差 {int(delta_seconds)} 秒"
    elif delta_minutes < 60:
        desc = f"时间差 {int(round(delta_minutes))} 分钟"
    else:
        desc = f"时间差 {delta_minutes / 60.0:.1f} 小时"
    return True, desc, delta_minutes


def _evaluate_pair(a: TxnView, b: TxnView) -> ReconciliationCandidate | None:
    """对同币种、同金额的一对交易进行 R1 / R3 / R4 规则评分。"""
    # 必须跨来源，或银行卡跨不同账户（避免同一来源同一账户两笔普通消费被误配）
    if a.source == b.source:
        if a.source != "bank":
            return None
        if not a.account_id or not b.account_id or a.account_id == b.account_id:
            return None

    # ---- R4：跨来源退款去重（平台 refund ↔ 银行卡 income/refund）----
    if (a.source in _PLATFORM_SOURCES and b.source == "bank") or (
        b.source in _PLATFORM_SOURCES and a.source == "bank"
    ):
        plat, bank = (a, b) if a.source in _PLATFORM_SOURCES else (b, a)
        if plat.flow_type == "refund" and bank.flow_type in ("income", "refund"):
            ok, time_desc, delta_min = _time_relation(
                plat, bank, max_dt_minutes=72 * 60, max_date_days=3
            )
            if ok:
                signals = ["同金额精确匹配", time_desc]
                score = 72
                bank_text = _combined_text(bank)
                channel_cues = (
                    _WECHAT_CHANNEL_CUES if plat.source == "wechat" else _ALIPAY_CHANNEL_CUES
                )
                ch_hits = _has_any(bank_text, channel_cues)
                ref_hits = _has_any(bank_text, _REFUND_CUES)
                shared = _shared_merchant_tokens(plat, bank)
                if ch_hits:
                    score += 12
                    signals.append(f"银行摘要含通道线索：{ch_hits[0]}")
                if ref_hits:
                    score += 10
                    signals.append(f"银行摘要含退款特征：{ref_hits[0]}")
                if shared:
                    score += 6
                    signals.append(f"商户关键词重合：{shared[0]}")
                if delta_min <= 60:
                    score += 5
                score = min(98, score)
                reason = (
                    f"检测到跨来源同金额退款（¥{plat.amount_fen / 100:.2f}），{time_desc}；"
                    f"确认关联后仅保留平台侧退款并冲减发生月净支出，银行卡入账不重复计入。"
                )
                return ReconciliationCandidate(
                    primary=plat,
                    secondary=bank,
                    relation_type="r4_refund_dedupe",
                    confidence=score,
                    match_source="rule",
                    rule_reason=reason,
                    reason=reason,
                    signals=signals,
                )

    # ---- R1：平台消费 ↔ 银行卡扣款 ----
    if (a.source in _PLATFORM_SOURCES and b.source == "bank") or (
        b.source in _PLATFORM_SOURCES and a.source == "bank"
    ):
        plat, bank = (a, b) if a.source in _PLATFORM_SOURCES else (b, a)
        if plat.flow_type == "expense" and bank.flow_type == "expense":
            plat_text = _combined_text(plat)
            bank_text = _combined_text(bank)
            ch_kind, plat_bank_fam, plat_last4 = _extract_payment_channel(plat_text)
            if ch_kind == "wallet_only":
                return None

            _, bank_acct_fam, bank_acct_last4 = _extract_payment_channel(bank_text)
            if plat_last4 and bank_acct_last4 and plat_last4 != bank_acct_last4:
                return None
            if plat_bank_fam and bank_acct_fam and plat_bank_fam != bank_acct_fam:
                return None

            channel_matched = bool(
                (plat_last4 and bank_acct_last4 and plat_last4 == bank_acct_last4)
                or (plat_bank_fam and bank_acct_fam and plat_bank_fam == bank_acct_fam)
            )
            ok, time_desc, delta_min = _time_relation(
                plat,
                bank,
                max_dt_minutes=48 * 60 if (channel_matched or bank.account_type == "credit") else 120,
                max_date_days=3 if (channel_matched or bank.account_type == "credit") else 2,
            )
            if ok:
                channel_cues = (
                    _WECHAT_CHANNEL_CUES if plat.source == "wechat" else _ALIPAY_CHANNEL_CUES
                )
                ch_hits = _has_any(bank_text, channel_cues)
                generic_hits = _has_any(bank_text, _GENERIC_PAY_CHANNEL_CUES)
                shared = _shared_merchant_tokens(plat, bank)

                # 若两条都是精确时间且相差 >30 分钟，且既无通道线索、也无银行卡/尾号匹配、也无商户重合，不误召回
                both_dt = plat.time_precision == "datetime" and bank.time_precision == "datetime"
                if (
                    both_dt
                    and delta_min > 30
                    and not ch_hits
                    and not generic_hits
                    and not shared
                    and not channel_matched
                ):
                    return None

                signals = ["同金额精确匹配", time_desc]
                score = 66
                if both_dt and delta_min <= 5:
                    score += 14
                elif both_dt and delta_min <= 30:
                    score += 8
                elif plat.time_precision == "date" or bank.time_precision == "date":
                    if plat.occurred_at.date() == bank.occurred_at.date():
                        score += 6

                if ch_hits:
                    score += 15
                    signals.append(f"银行摘要命中支付通道：{ch_hits[0]}")
                elif generic_hits:
                    score += 7
                    signals.append(f"银行摘要命中快捷/清算特征：{generic_hits[0]}")

                if channel_matched:
                    score += 12
                    card_hint = f"{plat_bank_fam or ''}{'(' + plat_last4 + ')' if plat_last4 else ''}"
                    signals.append(f"平台支付方式命中同一银行卡：{card_hint}")

                if shared:
                    score += 10
                    signals.append(f"商户名称重合：{shared[0]}")

                score = min(99, score)
                plat_label = "微信支付" if plat.source == "wechat" else "支付宝"
                bank_name = bank.account_label or "银行卡"
                reason = (
                    f"{plat_label}消费与{bank_name}扣款金额完全一致（¥{plat.amount_fen / 100:.2f}），"
                    f"{time_desc}；确认关联后保留平台消费分类，月报与预算仅计入一次支出。"
                )
                return ReconciliationCandidate(
                    primary=plat,
                    secondary=bank,
                    relation_type="r1_same_expense",
                    confidence=score,
                    match_source="rule",
                    rule_reason=reason,
                    reason=reason,
                    signals=signals,
                )

    # ---- R3：内部转账 / 零钱充值提现 / 信用卡还款 ----
    opposite_flows = {a.flow_type, b.flow_type} == {"expense", "income"}
    has_transfer_flow = "transfer" in (a.flow_type, b.flow_type) or "repayment" in (a.flow_type, b.flow_type)
    if opposite_flows or has_transfer_flow:
        ok, time_desc, delta_min = _time_relation(
            a, b, max_dt_minutes=24 * 60, max_date_days=2
        )
        if ok:
            text_a = _combined_text(a)
            text_b = _combined_text(b)
            hits_a = _has_any(text_a, _TRANSFER_CUES)
            hits_b = _has_any(text_b, _TRANSFER_CUES)
            credit_cue = (a.account_type == "credit" or b.account_type == "credit") and opposite_flows
            both_dt = a.time_precision == "datetime" and b.time_precision == "datetime"

            # 需要具备转账/还款/提现特征，或双方为同日精确时间 <= 15 分钟的一出一入
            if not (hits_a or hits_b or has_transfer_flow or credit_cue or (both_dt and delta_min <= 15)):
                return None

            signals = ["同金额一出一入", time_desc]
            score = 68
            if hits_a or hits_b:
                cue_sample = (hits_a + hits_b)[0]
                score += 14
                signals.append(f"摘要命中内部划转/还款线索：{cue_sample}")
            if credit_cue:
                score += 10
                signals.append("涉及本人信用卡账户还款")
            if both_dt and delta_min <= 15:
                score += 8
            if has_transfer_flow:
                score += 8
            score = min(97, score)

            # 主从顺序：优先将转出方（expense/transfer）作为 primary
            if a.flow_type == "income" and b.flow_type != "income":
                primary, secondary = b, a
            else:
                primary, secondary = a, b

            reason = (
                f"检测到跨账户同金额一出一入（¥{primary.amount_fen / 100:.2f}），{time_desc}，"
                f"疑似本人内部转账、零钱充提或信用卡还款；确认后双方均不计入月度收支统计。"
            )
            return ReconciliationCandidate(
                primary=primary,
                secondary=secondary,
                relation_type="r3_internal_transfer",
                confidence=score,
                match_source="rule",
                rule_reason=reason,
                reason=reason,
                signals=signals,
            )

    return None


def find_reconciliation_candidates(
    txns: list[TxnView],
    *,
    excluded_txn_ids: set[str] | None = None,
    ignored_pair_keys: set[str] | None = None,
) -> list[ReconciliationCandidate]:
    """按 (currency, amount_fen) 精确分桶，生成所有跨来源待对账候选。"""
    excluded = excluded_txn_ids or set()
    ignored = ignored_pair_keys or set()

    buckets: dict[tuple[str, int], list[TxnView]] = {}
    for txn in txns:
        if txn.id in excluded or txn.amount_fen <= 0:
            continue
        key = (txn.currency.upper(), txn.amount_fen)
        buckets.setdefault(key, []).append(txn)

    candidates: list[ReconciliationCandidate] = []
    seen_pairs: set[str] = set()

    for group in buckets.values():
        if len(group) < 2:
            continue
        group_sorted = sorted(group, key=lambda item: (item.occurred_at, item.id))
        n = len(group_sorted)
        for i in range(n):
            for j in range(i + 1, n):
                a = group_sorted[i]
                b = group_sorted[j]
                pk = canonical_pair_key(a.id, b.id)
                if pk in ignored or pk in seen_pairs:
                    continue
                cand = _evaluate_pair(a, b)
                if cand is not None:
                    seen_pairs.add(pk)
                    candidates.append(cand)

    candidates.sort(
        key=lambda c: (
            -c.confidence,
            abs((c.primary.occurred_at - c.secondary.occurred_at).total_seconds()),
            c.primary.occurred_at_str,
        )
    )
    # 1 对 1 最优贪心匹配：同一笔交易不重复挂入多组交叉候选，防止交叉确认冲突
    chosen: list[ReconciliationCandidate] = []
    used_txn_ids: set[str] = set()
    for cand in candidates:
        if cand.primary.id in used_txn_ids or cand.secondary.id in used_txn_ids:
            continue
        used_txn_ids.add(cand.primary.id)
        used_txn_ids.add(cand.secondary.id)
        chosen.append(cand)
    return chosen


# ------------------------------------------------------------------ DeepSeek 语义复核

_RECONCILE_SYSTEM_PROMPT = (
    "你是个人财务账单跨来源对账专家。给定若干组金额一致的跨来源交易候选对，"
    "请结合支付通道规律、商户语义、时间差与时间精度（datetime 精确到秒，date 仅有入账日），"
    "研判每一对属于以下哪一种关系：\n"
    "- r1_same_expense：同一笔消费（例如微信/支付宝消费触发银行卡快捷扣款/财付通/网联扣款），月报应只计一次支出；\n"
    "- r3_internal_transfer：本人账户间内部转账、微信/支付宝零钱充值提现、或储蓄卡给信用卡还款，不计入收支；\n"
    "- r4_refund_dedupe：同一笔消费退款在支付平台与银行卡两边都出现记录，只保留平台退款不重复计入；\n"
    "- unrelated：看起来是两笔独立交易（例如只是恰好同日同金额，但商户与通道明显矛盾），应保留独立。\n\n"
    "请严格只输出一个 JSON 对象，不要包含 Markdown 代码块之外的多余解释，格式如下：\n"
    '{"results": [{"candidate_id": "0", "verdict": "r1_same_expense", "confidence": 92, '
    '"reason": "30-80字简明中文理由，说明时间、通道与商户语义依据"}]}'
)


def _desensitized_txn(txn: TxnView) -> dict[str, Any]:
    """严格脱敏：仅发最小语义字段，绝不发卡号、交易单号、姓名等敏感信息。"""
    return {
        "source": txn.source,
        "account_type": txn.account_type or "",
        "occurred_at": txn.occurred_at_str[:19],
        "time_precision": txn.time_precision,
        "amount_yuan": f"{txn.amount_fen / 100:.2f}",
        "currency": txn.currency,
        "flow_type": txn.flow_type,
        "merchant": txn.merchant[:60],
        "description": txn.description[:80],
        "category": txn.category,
    }


def verify_candidates_with_deepseek(
    candidates: list[ReconciliationCandidate],
    *,
    api_key: str | None = None,
    base_url: str | None = None,
    model: str | None = None,
    timeout_seconds: float = _CALL_TIMEOUT_SECONDS,
    batch_size: int = 10,
    transport: HttpTransport | None = None,
) -> tuple[int, str | None]:
    """用 DeepSeek 对规则召回的候选对做语义复核，原地更新候选字段。

    返回 (成功由 AI 研判的候选条数, 降级原因或 None)。
    """
    if not candidates:
        return 0, None

    key = (os.environ.get("DEEPSEEK_API_KEY", "") if api_key is None else api_key).strip()
    if not key:
        return 0, "未配置 DEEPSEEK_API_KEY，已自动使用本地规则引擎完成匹配"

    resolved_url = (
        (os.environ.get("DEEPSEEK_BASE_URL", _DEFAULT_BASE_URL) if base_url is None else base_url)
        .strip()
        .rstrip("/")
        or _DEFAULT_BASE_URL
    )
    resolved_model = (
        (os.environ.get("DEEPSEEK_MODEL", _DEFAULT_MODEL) if model is None else model).strip()
        or _DEFAULT_MODEL
    )
    http_call = transport or _default_transport
    endpoint = f"{resolved_url}/chat/completions"
    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }

    evaluated = 0
    fallback_reason: str | None = None

    for start in range(0, len(candidates), max(1, batch_size)):
        chunk = candidates[start : start + max(1, batch_size)]
        user_items = [
            {
                "candidate_id": str(idx),
                "rule_relation_type": cand.relation_type,
                "rule_confidence": cand.confidence,
                "primary": _desensitized_txn(cand.primary),
                "secondary": _desensitized_txn(cand.secondary),
            }
            for idx, cand in enumerate(chunk)
        ]
        payload = {
            "model": resolved_model,
            "temperature": 0.1,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": _RECONCILE_SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": json.dumps({"candidates": user_items}, ensure_ascii=False),
                },
            ],
        }

        parsed_results: list[dict[str, Any]] | None = None
        last_err: str | None = None
        for _attempt in range(2):
            try:
                status, body = http_call(endpoint, headers, payload, timeout_seconds)
                if status != 200:
                    last_err = f"DeepSeek API 返回状态码 {status}"
                    continue
                content = (
                    body.get("choices", [{}])[0]
                    .get("message", {})
                    .get("content", "")
                )
                data = json.loads(_strip_json_fence(content))
                raw_list = data.get("results")
                if isinstance(raw_list, list):
                    parsed_results = raw_list
                    break
                last_err = "DeepSeek 返回结构缺少 results 列表"
            except TimeoutError:
                last_err = "DeepSeek 复核超时，已自动回退规则结果"
            except (ConnectionError, ValueError, KeyError, IndexError, TypeError) as exc:
                last_err = f"DeepSeek 复核不可用（{type(exc).__name__}），已自动回退规则结果"

        if parsed_results is None:
            fallback_reason = last_err or "DeepSeek 复核失败，已保留规则匹配结果"
            logger.warning("reconciler deepseek fallback: %s", fallback_reason)
            continue

        by_id: dict[str, dict[str, Any]] = {}
        for item in parsed_results:
            if isinstance(item, dict) and item.get("candidate_id") is not None:
                by_id[str(item["candidate_id"])] = item

        for idx, cand in enumerate(chunk):
            res = by_id.get(str(idx))
            if not res:
                continue
            verdict = str(res.get("verdict") or "").strip()
            ai_reason = str(res.get("reason") or "").strip()
            try:
                ai_conf = int(res.get("confidence", cand.confidence))
            except (TypeError, ValueError):
                ai_conf = cand.confidence
            ai_conf = max(0, min(100, ai_conf))

            if verdict in _VALID_RELATIONS:
                cand.relation_type = verdict
                cand.confidence = ai_conf
                cand.match_source = "deepseek"
                cand.ai_reason = ai_reason or cand.rule_reason
                cand.reason = cand.ai_reason
                if "DeepSeek AI 语义复核通过" not in cand.signals:
                    cand.signals.append("DeepSeek AI 语义复核通过")
                evaluated += 1
            elif verdict == "unrelated":
                # AI 认为更像两笔独立交易：不直接删掉，而是显著压低置信度并附上 AI 提示，交给用户保留独立
                cand.confidence = min(cand.confidence, max(15, 100 - ai_conf))
                cand.match_source = "deepseek"
                warn = ai_reason or "AI 判断两笔交易语义差异较大，建议保留为独立消费。"
                cand.ai_reason = f"[AI 建议保留独立] {warn}"
                cand.reason = cand.ai_reason
                if "DeepSeek AI 提示可能无关" not in cand.signals:
                    cand.signals.append("DeepSeek AI 提示可能无关")
                evaluated += 1

    return evaluated, fallback_reason
