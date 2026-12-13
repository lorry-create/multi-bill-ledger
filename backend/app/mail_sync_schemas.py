"""邮箱账单自动取件（IMAP）请求与响应模型。"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

MailProvider = Literal["qq", "163", "126", "gmail", "outlook", "custom"]


class MailProviderPreset(BaseModel):
    code: MailProvider
    label: str
    imap_host: str
    imap_port: int
    hint: str


class MailSyncConfigOut(BaseModel):
    configured: bool = False
    provider: MailProvider = "qq"
    imap_host: str = "imap.qq.com"
    imap_port: int = 993
    folder: str = "INBOX"
    enabled: bool = True
    email_masked: str = ""
    has_auth_code: bool = False
    last_checked_at: datetime | None = None
    presets: list[MailProviderPreset] = Field(default_factory=list)


class MailSyncConfigInput(BaseModel):
    provider: MailProvider = "qq"
    imap_host: str | None = Field(default=None, max_length=128)
    imap_port: int = Field(default=993, ge=1, le=65535)
    folder: str = Field(default="INBOX", min_length=1, max_length=64)
    enabled: bool = True
    email_address: str = Field(min_length=3, max_length=160)
    auth_code: str | None = Field(
        default=None,
        max_length=160,
        description="邮箱 IMAP 授权码；更新配置时留空表示沿用已加密保存的授权码",
    )
    test_connection: bool = Field(
        default=False,
        description="是否在保存前实测 IMAP 登录连通性",
    )


class MailFetchRequest(BaseModel):
    lookback_days: int = Field(default=30, ge=1, le=365)
    source_filter: Literal["all", "wechat", "alipay", "bank"] = "all"
    file_password: str | None = Field(
        default=None,
        max_length=64,
        description="可选：微信/支付宝 ZIP 6位解压码或银行 PDF 密码，仅内存中解密不落库",
    )
    account_id: str | None = None
    max_emails: int = Field(default=50, ge=1, le=100)


class MailFetchedItem(BaseModel):
    email_subject: str
    email_from: str
    email_date: str = ""
    file_name: str
    detected_source: Literal["wechat", "alipay", "bank"]
    status: Literal["imported", "needs_password", "skipped", "error"]
    batch_id: str | None = None
    message: str


class MailFetchResponse(BaseModel):
    scanned_emails: int
    matched_attachments: int
    imported_count: int
    skipped_count: int = 0
    needs_password_count: int
    items: list[MailFetchedItem] = Field(default_factory=list)
