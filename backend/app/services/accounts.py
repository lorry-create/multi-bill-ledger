"""个人银行账户服务：增删改查、归属校验与通用银行流水模板导出。"""

from __future__ import annotations

import logging
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import models
from ..account_schemas import (
    BANK_LABELS,
    AccountCreateInput,
    AccountItem,
    AccountList,
    AccountPatchInput,
    AccountType,
    BankCode,
)
from ..contracts import ErrorDetails, FieldError
from ..crypto import CryptoError, decrypt_json, encrypt_json
from ..db import as_utc, utcnow
from ..errors import ApiError

logger = logging.getLogger("app.services.accounts")

GENERIC_BANK_CSV_TEMPLATE = (
    "\ufeff"
    "交易日期,交易时间,收/支,交易金额,对方户名,摘要,交易流水号,账户余额,备注\n"
    "2026-11-15,09:30:00,收入,12000.00,某某科技有限公司,代发工资,BK202611150001,25600.00,11月薪资\n"
    "2026-11-16,12:18:45,支出,38.50,星巴克咖啡,快捷支付-消费,BK202611160002,25561.50,午餐咖啡\n"
).encode("utf-8")


def _not_found() -> ApiError:
    return ApiError("RESOURCE_NOT_FOUND", 404, "银行账户不存在", ErrorDetails())


def _unprocessable(field: str, code: str, message: str) -> ApiError:
    return ApiError(
        "VALIDATION_ERROR",
        422,
        message,
        ErrorDetails(
            fields=[FieldError(field=field, row_id=None, code=code, message=message)]
        ),
    )


def _to_item(row: models.Account, key: str) -> AccountItem | None:
    try:
        payload = decrypt_json(key, row.encrypted_payload)
    except CryptoError:
        logger.warning("账户 %s 载荷解密失败，已跳过", row.id)
        return None
    bank_code = BankCode(row.bank_code)
    return AccountItem(
        id=row.id,
        version=row.version,
        bank_code=bank_code,
        bank_name=str(payload.get("bank_name") or BANK_LABELS[bank_code]),
        alias=str(payload.get("alias") or BANK_LABELS[bank_code]),
        card_last4=payload.get("card_last4"),
        account_type=AccountType(row.account_type),
        enabled=bool(row.enabled),
        created_at=as_utc(row.created_at),
        updated_at=as_utc(row.updated_at),
    )


def load_owned_account(db: Session, user_id: str, account_id: str) -> models.Account:
    row = db.get(models.Account, account_id)
    if row is None or row.user_id != user_id:
        raise _not_found()
    return row


def list_accounts(
    db: Session, user_id: str, key: str, *, include_disabled: bool = True
) -> AccountList:
    stmt = select(models.Account).where(models.Account.user_id == user_id)
    if not include_disabled:
        stmt = stmt.where(models.Account.enabled.is_(True))
    stmt = stmt.order_by(models.Account.created_at.desc())
    items: list[AccountItem] = []
    for row in db.scalars(stmt).all():
        item = _to_item(row, key)
        if item is not None:
            items.append(item)
    return AccountList(items=items)


def create_account(
    db: Session, user_id: str, key: str, payload: AccountCreateInput
) -> AccountItem:
    alias = payload.alias.strip()
    if not alias:
        raise _unprocessable("alias", "ALIAS_REQUIRED", "请输入账户别名")
    bank_name = (payload.bank_name or "").strip() or BANK_LABELS[payload.bank_code]
    now = utcnow()
    row = models.Account(
        id=str(uuid.uuid4()),
        user_id=user_id,
        bank_code=payload.bank_code.value,
        account_type=payload.account_type.value,
        enabled=True,
        version=1,
        encrypted_payload=encrypt_json(
            key,
            {
                "bank_name": bank_name,
                "alias": alias,
                "card_last4": payload.card_last4,
            },
        ),
        created_at=now,
        updated_at=now,
    )
    db.add(row)
    db.commit()
    item = _to_item(row, key)
    assert item is not None
    return item


def patch_account(
    db: Session,
    user_id: str,
    key: str,
    account_id: str,
    payload: AccountPatchInput,
) -> AccountItem:
    row = load_owned_account(db, user_id, account_id)
    if payload.expected_version != row.version:
        raise ApiError(
            "VERSION_CONFLICT",
            409,
            "银行账户已被其他操作修改，请刷新后重试",
            ErrorDetails(current_version=row.version),
        )

    fields_set = payload.model_fields_set - {"expected_version"}
    if not fields_set:
        raise _unprocessable("alias", "ACCOUNT_PATCH_EMPTY", "请至少修改一个字段")

    try:
        stored = decrypt_json(key, row.encrypted_payload)
    except CryptoError:
        stored = {}

    if "bank_code" in fields_set and payload.bank_code is not None:
        row.bank_code = payload.bank_code.value
        if "bank_name" not in fields_set:
            stored["bank_name"] = BANK_LABELS[payload.bank_code]
    if "bank_name" in fields_set:
        stored["bank_name"] = (
            (payload.bank_name or "").strip()
            or BANK_LABELS[BankCode(row.bank_code)]
        )
    if "alias" in fields_set:
        cleaned_alias = (payload.alias or "").strip()
        if not cleaned_alias:
            raise _unprocessable("alias", "ALIAS_REQUIRED", "账户别名不能为空")
        stored["alias"] = cleaned_alias
    if "card_last4" in fields_set:
        stored["card_last4"] = payload.card_last4
    if "account_type" in fields_set and payload.account_type is not None:
        row.account_type = payload.account_type.value
    if "enabled" in fields_set and payload.enabled is not None:
        row.enabled = payload.enabled

    row.encrypted_payload = encrypt_json(key, stored)
    row.version += 1
    row.updated_at = utcnow()
    db.commit()
    item = _to_item(row, key)
    assert item is not None
    return item


def delete_account(db: Session, user_id: str, account_id: str) -> None:
    row = load_owned_account(db, user_id, account_id)
    db.delete(row)
    db.commit()
