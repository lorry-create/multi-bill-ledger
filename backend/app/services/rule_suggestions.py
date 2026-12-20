"""从本人的已入账交易生成本地规则建议，并按精确匹配键只新增规则。"""

from __future__ import annotations

import base64
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import models
from ..contracts import (
    Category, ErrorDetails, FieldError, FlowType, ResolvedCategory, RuleSuggestionApplyInput,
    RuleSuggestionApplyResult, RuleSuggestionExclusions, RuleSuggestionItem,
    RuleSuggestionReceipt, RuleSuggestionScanResult, RuleSuggestionScope, Source,
)
from ..crypto import CryptoError, decrypt_json, encrypt_json
from ..db import utcnow
from ..errors import ApiError
from ..intelligence.normalize import normalize_merchant
from ..intelligence.rules import rule_suggestion_evidence
from .rules import insert_rule, lock_rule_owner

_SCAN_LIMIT = 5000
_CANDIDATE_LIMIT = 100
_TOKEN_PURPOSE = "classification-rule-suggestion-v1"
_TOKEN_TTL = timedelta(minutes=15)
_SOURCES = {source.value for source in Source}
_CONSUMPTION_FLOWS = {FlowType.expense.value, FlowType.refund.value}
_CHANNELS = (
    "支付宝(中国)网络技术有限公司", "支付宝(中国)", "支付宝", "财付通支付科技有限公司",
    "财付通科技有限公司", "财付通", "微信支付", "网联清算有限公司", "网联清算", "网联",
    "银联清算", "网联/银联清算", "中国银联股份有限公司", "中国银联", "银联",
    "银联商务股份有限公司", "银联商务", "快捷支付", "银联无卡", "淘宝", "美团",
)
_PLACEHOLDERS = {
    "未知商户", "未知", "无", "其他", "消费", "交易", "银行交易", "银行流水", "刷卡消费",
    "平安银行交易", "建设银行交易", "招商银行交易", "工商银行交易",
    "信用卡账单模板交易", "通用银行模板交易", "-", "--", "n/a", "/",
}
_SENSITIVE_MERCHANT = re.compile(
    r"余额|卡号|账号|账户号|手机号|身份证|姓名[:=\s]|订单号|流水号|交易号|@|://"
    r"|(?:\d[\s*-]*){6,}|[¥￥]\s*\d|\d+\.\d{2}\b|\d+\s*元"
)
_BANK_PREFIX_SEPARATOR = re.compile(r"[-:/\\|·–—_*#()\[\]{}【】\s]+")


def _channel_key(value: str) -> str:
    return "".join(char for char in value if char.isalnum())


_CHANNEL_KEYS = {_channel_key(name) for name in _CHANNELS}
RuleKey = tuple[str, str]


@dataclass
class MerchantGroup:
    row_count: int = 0
    mixed_flow: bool = False
    expenses: list[str] = field(default_factory=list)

    @property
    def eligible(self) -> bool:
        return bool(self.expenses) and not self.mixed_flow


def is_channel_merchant(source: str, merchant: str) -> bool:
    if _channel_key(merchant) in _CHANNEL_KEYS:
        return True
    if source != Source.bank.value:
        return False
    # Separators are checked independently from the exact matching key used by rules.
    first = _BANK_PREFIX_SEPARATOR.split(merchant.lstrip("([{【"), maxsplit=1)[0]
    return _channel_key(first) in _CHANNEL_KEYS


def is_usable_rule_merchant(merchant: str) -> bool:
    return (
        0 < len(merchant) <= 120
        and merchant not in _PLACEHOLDERS
        and any(char.isalpha() for char in merchant)
        and not _SENSITIVE_MERCHANT.search(merchant)
        and not any(unicodedata.category(char).startswith("C") for char in merchant)
    )


def _read_window(
    db: Session, user_id: str, key: str,
) -> tuple[dict[RuleKey, MerchantGroup], RuleSuggestionScope, RuleSuggestionExclusions]:
    txn = models.Transaction
    records = db.execute(
        select(txn.source, txn.flow_type, txn.encrypted_payload)
        .where(txn.user_id == user_id, txn.status == "confirmed")
        .order_by(txn.created_at.desc(), txn.id.desc())
        .limit(_SCAN_LIMIT + 1)
    ).all()
    scope = RuleSuggestionScope(
        status="confirmed", limit=_SCAN_LIMIT, scanned_count=min(len(records), _SCAN_LIMIT),
        truncated=len(records) > _SCAN_LIMIT,
    )
    exclusions = RuleSuggestionExclusions(
        aggregator_transactions=0, aggregator_merchants=0, ineligible_transactions=0,
        existing_rule_merchants=0, ambiguous_merchants=0, unrecognized_merchants=0,
        unreadable_transactions=0,
    )
    groups: dict[RuleKey, MerchantGroup] = {}
    channel_groups: set[RuleKey] = set()
    for source, flow_type, encrypted in records[:_SCAN_LIMIT]:
        try:
            payload = decrypt_json(key, encrypted)
        except CryptoError:
            exclusions.unreadable_transactions += 1
            continue
        raw_merchant = payload.get("merchant")
        merchant = normalize_merchant(raw_merchant) if isinstance(raw_merchant, str) else ""
        merchant_key = (source, merchant)
        if source not in _SOURCES:
            exclusions.ineligible_transactions += 1
        elif is_channel_merchant(source, merchant):
            channel_groups.add(merchant_key)
            exclusions.aggregator_transactions += 1
        elif not is_usable_rule_merchant(merchant):
            exclusions.ineligible_transactions += 1
        else:
            group = groups.setdefault(merchant_key, MerchantGroup())
            group.row_count += 1
            group.mixed_flow |= flow_type not in _CONSUMPTION_FLOWS
            if flow_type == FlowType.expense.value:
                description = payload.get("description")
                group.expenses.append(description if isinstance(description, str) else "")
    exclusions.aggregator_merchants = len(channel_groups)
    exclusions.ineligible_transactions += sum(group.row_count for group in groups.values() if not group.eligible)
    return groups, scope, exclusions


def _existing_rules(db: Session, user_id: str, key: str) -> dict[RuleKey, models.ClassificationRule]:
    table = models.ClassificationRule
    result: dict[RuleKey, models.ClassificationRule] = {}
    for rule in db.scalars(select(table).where(table.user_id == user_id).order_by(table.created_at, table.id)):
        try:
            merchant = decrypt_json(key, rule.encrypted_payload).get("merchant_normalized")
            if not isinstance(merchant, str) or not merchant.strip():
                raise CryptoError("missing rule match key")
        except CryptoError:
            raise ApiError(
                "RULE_SUGGESTIONS_RULES_UNAVAILABLE", 503, "已有分类规则暂无法读取，请稍后重试",
            ) from None
        result.setdefault((rule.source, merchant), rule)
    return result


def _group_evidence(merchant: str, group: MerchantGroup) -> tuple[Counter[Category], str]:
    votes: Counter[Category] = Counter()
    reason = ""
    for description in group.expenses:
        evidence = rule_suggestion_evidence(merchant, description)
        votes.update({category for category, _, _ in evidence})
        if evidence and not reason:
            _, word, from_merchant = evidence[0]
            field_name = "商户名" if from_merchant else "账单摘要"
            reason = f"{field_name}命中「{word}」"
        if len(votes) > 1:
            break
    return votes, reason


def scan_rule_suggestions(db: Session, user_id: str, key: str, *, allow_ai: bool) -> RuleSuggestionScanResult:
    groups, scope, exclusions = _read_window(db, user_id, key)
    existing = _existing_rules(db, user_id, key)
    candidates = []
    for (source, merchant), group in groups.items():
        if not group.eligible:
            continue
        if (source, merchant) in existing:
            exclusions.existing_rule_merchants += 1
            continue
        votes, reason = _group_evidence(merchant, group)
        if not votes:
            exclusions.unrecognized_merchants += 1
        elif len(votes) > 1:
            exclusions.ambiguous_merchants += 1
        else:
            category, evidence_count = next(iter(votes.items()))
            candidates.append((-len(group.expenses), source, merchant, category, evidence_count, reason))

    expires_at = utcnow().replace(microsecond=0) + _TOKEN_TTL
    items = [RuleSuggestionItem(
        candidate_token=encrypt_json(key, {
            "purpose": _TOKEN_PURPOSE, "user_id": user_id, "source": source,
            "merchant": merchant, "expires": int(expires_at.timestamp()),
        }),
        source=Source(source), merchant_normalized=merchant, suggested_category=ResolvedCategory(category.value),
        match_count=-negative_count, evidence_count=evidence_count, reason=reason, origin="local_dictionary",
    ) for negative_count, source, merchant, category, evidence_count, reason in sorted(candidates)[:_CANDIDATE_LIMIT]]
    return RuleSuggestionScanResult(
        mode="local", ai_status="disabled" if allow_ai else "not_requested", scope=scope,
        exclusions=exclusions, candidate_limit_reached=len(candidates) > _CANDIDATE_LIMIT,
        expires_at=expires_at if items else None, items=items,
    )


def _read_candidate(token: str, user_id: str, key: str) -> RuleKey:
    unavailable = ApiError("RULE_SUGGESTION_NOT_FOUND", 404, "规则建议不可用，请重新生成")
    try:
        prefix, encoded = token.split(".", 1)
        canonical = base64.urlsafe_b64encode(base64.urlsafe_b64decode(encoded)).decode("ascii")
        if prefix != "v1" or encoded != canonical:
            raise unavailable
        payload = decrypt_json(key, token)
    except (CryptoError, ValueError):
        raise unavailable from None
    source, merchant, expires = payload.get("source"), payload.get("merchant"), payload.get("expires")
    if (payload.get("purpose") != _TOKEN_PURPOSE or payload.get("user_id") != user_id
        or not isinstance(source, str) or source not in _SOURCES
        or not isinstance(merchant, str) or not is_usable_rule_merchant(merchant)
        or normalize_merchant(merchant) != merchant or type(expires) is not int):
        raise unavailable
    if expires <= utcnow().timestamp():
        raise ApiError("RULE_SUGGESTION_EXPIRED", 409, "规则建议已过期，请重新生成")
    return source, merchant


def apply_rule_suggestions(
    db: Session, user_id: str, key: str, payload: RuleSuggestionApplyInput,
) -> RuleSuggestionApplyResult:
    keys: list[RuleKey] = []
    selections: dict[RuleKey, ResolvedCategory] = {}
    for index, item in enumerate(payload.items):
        merchant_key = _read_candidate(item.candidate_token, user_id, key)
        keys.append(merchant_key)
        if selections.setdefault(merchant_key, item.category) != item.category:
            message = "同一平台的同一商户只能采纳一个类别"
            raise ApiError("VALIDATION_ERROR", 422, message, ErrorDetails(fields=[FieldError(
                field=f"items[{index}].category", row_id=None, code="RULE_SUGGESTION_CATEGORY_CONFLICT", message=message,
            )]))

    groups, _, _ = _read_window(db, user_id, key)
    eligible = {
        merchant_key for merchant_key in selections
        if (group := groups.get(merchant_key)) and group.eligible
        and len(_group_evidence(merchant_key[1], group)[0]) == 1
    }
    lock_rule_owner(db, user_id)
    existing = _existing_rules(db, user_id, key)
    if any(merchant_key not in eligible and merchant_key not in existing for merchant_key in selections):
        raise ApiError("RULE_SUGGESTION_STALE", 409, "部分规则建议已不符合条件，请重新生成")

    receipts = []
    outcomes: Counter[str] = Counter()
    seen: set[RuleKey] = set()
    for index, merchant_key in enumerate(keys):
        outcome: Literal["created", "already_exists", "duplicate_request"]
        rule = existing.get(merchant_key)
        if rule is None:
            source, merchant = merchant_key
            rule = insert_rule(db, key, user_id=user_id, source=source, merchant_normalized=merchant,
                               category=selections[merchant_key].value)
            existing[merchant_key] = rule
            outcome = "created"
        else:
            outcome = "duplicate_request" if merchant_key in seen else "already_exists"
        seen.add(merchant_key)
        outcomes[outcome] += 1
        receipts.append(RuleSuggestionReceipt(index=index, outcome=outcome, rule_id=rule.id))
    db.commit()
    return RuleSuggestionApplyResult(
        created_count=outcomes["created"], already_exists_count=outcomes["already_exists"],
        duplicate_request_count=outcomes["duplicate_request"], items=receipts,
    )
