"""个人银行账户管理的 Pydantic 模型（/api/accounts/*）。"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field


class BankCode(str, Enum):
    pingan = "pingan"
    ccb = "ccb"
    cmb = "cmb"
    icbc = "icbc"
    boc = "boc"
    abc = "abc"
    bcm = "bcm"
    other = "other"


class AccountType(str, Enum):
    debit = "debit"
    credit = "credit"


BANK_LABELS: dict[BankCode, str] = {
    BankCode.pingan: "平安银行",
    BankCode.ccb: "建设银行",
    BankCode.cmb: "招商银行",
    BankCode.icbc: "工商银行",
    BankCode.boc: "中国银行",
    BankCode.abc: "农业银行",
    BankCode.bcm: "交通银行",
    BankCode.other: "其他银行",
}


class AccountCreateInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bank_code: BankCode
    bank_name: Optional[str] = Field(default=None, max_length=40)
    alias: str = Field(..., min_length=1, max_length=40)
    card_last4: Optional[str] = Field(default=None, pattern=r"^\d{4}$")
    account_type: AccountType = AccountType.debit


class AccountPatchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(..., ge=1)
    bank_code: Optional[BankCode] = None
    bank_name: Optional[str] = Field(default=None, max_length=40)
    alias: Optional[str] = Field(default=None, min_length=1, max_length=40)
    card_last4: Optional[str] = Field(default=None, pattern=r"^\d{4}$")
    account_type: Optional[AccountType] = None
    enabled: Optional[bool] = None


class AccountItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    version: int
    bank_code: BankCode
    bank_name: str
    alias: str
    card_last4: Optional[str] = None
    account_type: AccountType
    enabled: bool
    created_at: datetime
    updated_at: datetime


class AccountList(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[AccountItem]
