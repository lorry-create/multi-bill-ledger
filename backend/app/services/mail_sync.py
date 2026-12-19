"""邮箱账单自动取件服务（IMAP SSL -> 内存解压/解密 -> 自动创建导入批次）。

安全纪律：
1. 邮箱地址与 IMAP 授权码经 `data_encryption_key` AES-GCM 加密落库，绝不明文返回授权码；
2. 账单压缩包/PDF 密码（`file_password`）仅在本次请求的 RAM 中使用，绝不写库、不打日志；
3. 仅读取命中微信/支付宝/银行账单关键字的邮件附件（.csv / .xlsx / .zip / .pdf），不下载其他邮件正文。
"""

from __future__ import annotations

import email
import imaplib
import logging
import os
import uuid
from datetime import datetime, timedelta, timezone
from email.header import decode_header
from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import models
from ..config import Settings
from ..contracts import ErrorDetails, FieldError, IngestionMethod, Source
from ..crypto import CryptoError, decrypt_json, encrypt_json, file_digest
from ..db import utcnow
from ..errors import ApiError
from ..intelligence.bank_parser import decrypt_pdf_in_memory
from ..sync_schemas import SyncRunStatus, SyncTriggerType
from ..mail_sync_schemas import (
    MailFetchedItem,
    MailFetchRequest,
    MailFetchResponse,
    MailProvider,
    MailProviderPreset,
    MailSyncConfigInput,
    MailSyncConfigOut,
)
from . import accounts as accounts_service
from . import imports as imports_service

logger = logging.getLogger("app.services.mail_sync")

MAIL_PRESETS: tuple[MailProviderPreset, ...] = (
    MailProviderPreset(
        code="qq",
        label="QQ 邮箱",
        imap_host="imap.qq.com",
        imap_port=993,
        hint="在 QQ 邮箱网页版 → 设置 → 账户 → 开启 POP3/IMAP 获取 16 位授权码",
    ),
    MailProviderPreset(
        code="163",
        label="网易 163 邮箱",
        imap_host="imap.163.com",
        imap_port=993,
        hint="在 163 邮箱网页版 → 设置 → POP3/SMTP/IMAP → 开启 IMAP 并新增授权密码",
    ),
    MailProviderPreset(
        code="126",
        label="网易 126 邮箱",
        imap_host="imap.126.com",
        imap_port=993,
        hint="在 126 邮箱网页版 → 设置 → POP3/SMTP/IMAP → 开启 IMAP 获取授权密码",
    ),
    MailProviderPreset(
        code="gmail",
        label="Gmail",
        imap_host="imap.gmail.com",
        imap_port=993,
        hint="需在 Google 账号开启两步验证后生成 16 位「应用专用密码」",
    ),
    MailProviderPreset(
        code="outlook",
        label="Outlook / Hotmail",
        imap_host="outlook.office365.com",
        imap_port=993,
        hint="注意：微软个人版 Outlook 已逐步停用普通密码 IMAP，若登录失败建议改用 QQ / 163 / 126 邮箱",
    ),
    MailProviderPreset(
        code="custom",
        label="自定义 IMAP 邮箱",
        imap_host="",
        imap_port=993,
        hint="填写你的邮件服务商提供的 IMAP SSL 服务器地址与端口（通常 993）",
    ),
)

_PRESET_MAP = {p.code: p for p in MAIL_PRESETS}
_SUPPORTED_ATTACHMENT_SUFFIXES = {".csv", ".xlsx", ".zip", ".pdf"}

_WECHAT_HINTS = ("微信支付", "wechat", "weixin", "tenpay", "微信账单")
_ALIPAY_HINTS = ("支付宝", "alipay", "蚂蚁", "service@mail.alipay.com")
_BANK_HINTS = (
    "平安银行",
    "建设银行",
    "招商银行",
    "工商银行",
    "中国银行",
    "农业银行",
    "交通银行",
    "pingan",
    "ccb",
    "cmb",
    "icbc",
    "信用卡账单",
    "电子对账单",
    "交易流水",
)
_GENERIC_BILL_HINTS = ("账单", "流水", "明细", "对账单", "statement", "bill")

ImapFactory = Callable[[str, int, float], Any]


def _default_imap_factory(host: str, port: int, timeout: float) -> imaplib.IMAP4_SSL:
    return imaplib.IMAP4_SSL(host, port, timeout=timeout)


def _mask_email(addr: str) -> str:
    clean = (addr or "").strip()
    if "@" not in clean:
        return clean[:2] + "***" if clean else ""
    local, _, domain = clean.partition("@")
    if len(local) <= 2:
        masked_local = local[:1] + "***"
    else:
        masked_local = local[:2] + "***" + local[-1:]
    return f"{masked_local}@{domain}"


def _decode_mime_header(raw: str | None) -> str:
    if not raw:
        return ""
    parts: list[str] = []
    for chunk, charset in decode_header(raw):
        if isinstance(chunk, bytes):
            enc = (charset or "utf-8").lower()
            if enc in ("unknown-8bit", "x-unknown", "gb2312"):
                enc = "gb18030"
            try:
                parts.append(chunk.decode(enc, errors="replace"))
            except LookupError:
                parts.append(chunk.decode("utf-8", errors="replace"))
        else:
            parts.append(str(chunk))
    return "".join(parts).strip()


def _detect_source(subject: str, sender: str, filename: str) -> Source | None:
    haystack = f"{subject} {sender} {filename}".lower()
    if any(k in haystack for k in _WECHAT_HINTS):
        return Source.wechat
    if any(k in haystack for k in _ALIPAY_HINTS):
        return Source.alipay
    if any(k in haystack for k in _BANK_HINTS):
        return Source.bank
    # 若文件名是 .pdf 且带“账单/流水”，归类银行流水
    if filename.lower().endswith(".pdf") and any(k in haystack for k in _GENERIC_BILL_HINTS):
        return Source.bank
    return None


def _read_credentials(row: models.MailSyncConfig | None, key: str) -> tuple[str, str]:
    if row is None or not row.encrypted_credentials:
        return "", ""
    try:
        data = decrypt_json(key, row.encrypted_credentials)
        return str(data.get("email") or ""), str(data.get("auth_code") or "")
    except CryptoError:
        return "", ""


def get_mail_config(db: Session, user_id: str, key: str) -> MailSyncConfigOut:
    row = db.get(models.MailSyncConfig, user_id)
    if row is None:
        return MailSyncConfigOut(configured=False, presets=list(MAIL_PRESETS))
    email_addr, auth_code = _read_credentials(row, key)
    provider: MailProvider = row.provider if row.provider in _PRESET_MAP else "custom"  # type: ignore[assignment]
    return MailSyncConfigOut(
        configured=bool(email_addr and auth_code),
        provider=provider,
        imap_host=row.imap_host,
        imap_port=row.imap_port,
        folder=row.folder,
        enabled=row.enabled,
        email_masked=_mask_email(email_addr),
        has_auth_code=bool(auth_code),
        last_checked_at=row.last_checked_at,
        presets=list(MAIL_PRESETS),
    )


def _test_imap_login(
    host: str,
    port: int,
    email_addr: str,
    auth_code: str,
    folder: str,
    *,
    imap_factory: ImapFactory | None = None,
) -> None:
    factory = imap_factory or _default_imap_factory
    conn = None
    try:
        conn = factory(host, port, 15.0)
        conn.login(email_addr, auth_code)
        # 163/126 邮箱要求可选 IMAP ID 声明，不支持时忽略
        try:
            conn.xatom("ID", '("name" "MultiBillLedger" "version" "2.0")')
        except Exception:
            pass
        status, _ = conn.select(folder, readonly=True)
        if status != "OK":
            raise ApiError(
                "MAIL_FOLDER_INVALID",
                422,
                f"无法打开邮箱文件夹 {folder}，请检查文件夹名称（默认 INBOX）",
                ErrorDetails(),
            )
    except ApiError:
        raise
    except Exception as exc:
        raise ApiError(
            "MAIL_AUTH_FAILED",
            422,
            f"IMAP 连接或授权登录失败，请检查邮箱地址、授权码及 IMAP 开关（{type(exc).__name__}）",
            ErrorDetails(),
        ) from exc
    finally:
        if conn is not None:
            try:
                conn.logout()
            except Exception:
                pass


def save_mail_config(
    db: Session,
    user_id: str,
    key: str,
    payload: MailSyncConfigInput,
    *,
    imap_factory: ImapFactory | None = None,
) -> MailSyncConfigOut:
    preset = _PRESET_MAP.get(payload.provider)
    host = (payload.imap_host or (preset.imap_host if preset else "")).strip()
    if not host:
        raise ApiError(
            "VALIDATION_ERROR",
            422,
            "请填写有效的 IMAP 服务器地址",
            ErrorDetails(
                fields=[
                    FieldError(
                        field="imap_host",
                        row_id=None,
                        code="IMAP_HOST_REQUIRED",
                        message="IMAP 服务器地址不能为空",
                    )
                ]
            ),
        )

    existing = db.get(models.MailSyncConfig, user_id)
    _prev_email, prev_code = _read_credentials(existing, key)
    auth_code = (payload.auth_code or "").strip() or prev_code
    if not auth_code:
        raise ApiError(
            "VALIDATION_ERROR",
            422,
            "首次配置邮箱请填写 IMAP 授权码",
            ErrorDetails(
                fields=[
                    FieldError(
                        field="auth_code",
                        row_id=None,
                        code="AUTH_CODE_REQUIRED",
                        message="首次保存必须填写 IMAP 授权码",
                    )
                ]
            ),
        )

    email_addr = payload.email_address.strip()
    if payload.test_connection:
        _test_imap_login(
            host, payload.imap_port, email_addr, auth_code, payload.folder, imap_factory=imap_factory
        )

    encrypted = encrypt_json(key, {"email": email_addr, "auth_code": auth_code})
    if existing is None:
        existing = models.MailSyncConfig(
            user_id=user_id,
            provider=payload.provider,
            imap_host=host,
            imap_port=payload.imap_port,
            folder=payload.folder.strip() or "INBOX",
            enabled=payload.enabled,
            encrypted_credentials=encrypted,
        )
        db.add(existing)
    else:
        existing.provider = payload.provider
        existing.imap_host = host
        existing.imap_port = payload.imap_port
        existing.folder = payload.folder.strip() or "INBOX"
        existing.enabled = payload.enabled
        existing.encrypted_credentials = encrypted
        existing.updated_at = utcnow()
    db.commit()
    return get_mail_config(db, user_id, key)


def fetch_bills_from_mail(
    db: Session,
    user_id: str,
    settings: Settings,
    req: MailFetchRequest,
    *,
    imap_factory: ImapFactory | None = None,
) -> MailFetchResponse:
    if settings.is_production:
        raise ApiError("RESOURCE_NOT_FOUND", 404, "资源不存在")
    key = settings.data_encryption_key
    row = db.get(models.MailSyncConfig, user_id)
    email_addr, auth_code = _read_credentials(row, key)
    if row is None or not email_addr or not auth_code:
        raise ApiError(
            "MAIL_NOT_CONFIGURED",
            422,
            "尚未配置邮箱 IMAP 授权信息，请先保存邮箱与授权码",
            ErrorDetails(),
        )

    clean_account_id = (req.account_id or "").strip() or None
    if clean_account_id is not None:
        accounts_service.load_owned_account(db, user_id, clean_account_id)

    factory = imap_factory or _default_imap_factory
    conn = None
    items: list[MailFetchedItem] = []
    scanned = 0
    matched = 0
    imported = 0
    skipped = 0
    needs_pwd = 0

    try:
        conn = factory(row.imap_host, row.imap_port, 20.0)
        conn.login(email_addr, auth_code)
        try:
            conn.xatom("ID", '("name" "MultiBillLedger" "version" "2.0")')
        except Exception:
            pass
        status, _ = conn.select(row.folder, readonly=True)
        if status != "OK":
            raise ApiError("MAIL_FOLDER_INVALID", 422, f"无法打开邮箱文件夹 {row.folder}", ErrorDetails())

        since_date = (datetime.now(timezone.utc) - timedelta(days=req.lookback_days)).strftime(
            "%d-%b-%Y"
        )
        st_search, msg_nums = conn.search(None, f'(SINCE "{since_date}")')
        if st_search != "OK" or not msg_nums or not msg_nums[0]:
            row.last_checked_at = utcnow()
            db.commit()
            return MailFetchResponse(
                scanned_emails=0,
                matched_attachments=0,
                imported_count=0,
                needs_password_count=0,
                items=[],
            )

        uid_list = msg_nums[0].split()[-req.max_emails :]
        uid_list.reverse()  # 最新邮件优先

        for msg_id in uid_list:
            scanned += 1
            st_fetch, fetched = conn.fetch(msg_id, "(RFC822)")
            if st_fetch != "OK" or not fetched:
                continue
            raw_email = None
            for part in fetched:
                if isinstance(part, tuple) and len(part) >= 2 and isinstance(part[1], (bytes, bytearray)):
                    raw_email = bytes(part[1])
                    break
            if not raw_email:
                continue

            msg = email.message_from_bytes(raw_email)
            subject = _decode_mime_header(msg.get("Subject"))
            sender = _decode_mime_header(msg.get("From"))
            date_str = str(msg.get("Date") or "")

            for part in msg.walk():
                if part.get_content_maintype() == "multipart":
                    continue
                raw_filename = part.get_filename()
                if not raw_filename:
                    continue
                filename = imports_service.sanitize_filename(_decode_mime_header(raw_filename))
                suffix = os.path.splitext(filename)[1].lower()
                if suffix not in _SUPPORTED_ATTACHMENT_SUFFIXES:
                    continue

                detected = _detect_source(subject, sender, filename)
                if detected is None:
                    continue
                if req.source_filter != "all" and detected.value != req.source_filter:
                    continue
                # 微信/支付宝不接受裸 PDF（只收 CSV/XLSX/ZIP）
                if suffix == ".pdf" and detected is not Source.bank:
                    continue

                payload_bytes = part.get_payload(decode=True)
                if not payload_bytes:
                    continue
                matched += 1

                try:
                    target = imports_service.resolve_target(
                        IngestionMethod.file, filename, settings, source=detected
                    )
                    imports_service.check_content(target, payload_bytes)
                    final_target = target
                    final_bytes = payload_bytes

                    if target.media_type == "application/zip":
                        final_target, final_bytes = imports_service.unpack_zip_in_memory(
                            payload_bytes,
                            req.file_password,
                            source=detected,
                            settings=settings,
                        )
                    if final_target.media_type == "application/pdf":
                        final_bytes = decrypt_pdf_in_memory(final_bytes, req.file_password)

                    idem = f"mail:{user_id}:{detected.value}:{file_digest(settings.data_encryption_key, final_bytes)}"
                    existing_run = db.scalar(
                        select(models.SyncRun).where(
                            models.SyncRun.user_id == user_id,
                            models.SyncRun.idempotency_key == idem,
                            models.SyncRun.status != SyncRunStatus.failed.value,
                        )
                    )
                    if existing_run is not None:
                        skipped += 1
                        items.append(
                            MailFetchedItem(
                                email_subject=subject or filename,
                                email_from=sender,
                                email_date=date_str,
                                file_name=final_target.file_name,
                                detected_source=detected.value,  # type: ignore[arg-type]
                                status="skipped",
                                batch_id=existing_run.import_batch_id,
                                message="相同账单附件已导入，已自动跳过",
                            )
                        )
                        continue

                    now = utcnow()
                    batch = imports_service.create_batch(
                        db,
                        user_id=user_id,
                        source=detected,
                        method=IngestionMethod.file,
                        target=final_target,
                        data=final_bytes,
                        settings=settings,
                        account_id=clean_account_id if detected is Source.bank else None,
                        commit=False,
                    )
                    run = models.SyncRun(
                        id=str(uuid.uuid4()),
                        user_id=user_id,
                        source=detected.value,
                        trigger_type=SyncTriggerType.manual.value,
                        status=SyncRunStatus.running.value,
                        auto_confirm=False,
                        idempotency_key=idem,
                        import_batch_id=batch.id,
                        created_at=now,
                        started_at=now,
                    )
                    db.add(run)
                    try:
                        db.commit()
                    except IntegrityError:
                        db.rollback()
                        existing_run = db.scalar(
                            select(models.SyncRun).where(
                                models.SyncRun.user_id == user_id,
                                models.SyncRun.idempotency_key == idem,
                            )
                        )
                        if existing_run is None:
                            raise
                        skipped += 1
                        items.append(
                            MailFetchedItem(
                                email_subject=subject or filename,
                                email_from=sender,
                                email_date=date_str,
                                file_name=final_target.file_name,
                                detected_source=detected.value,  # type: ignore[arg-type]
                                status="skipped",
                                batch_id=existing_run.import_batch_id,
                                message="相同账单附件已导入，已自动跳过",
                            )
                        )
                        continue

                    imported += 1
                    items.append(
                        MailFetchedItem(
                            email_subject=subject or filename,
                            email_from=sender,
                            email_date=date_str,
                            file_name=final_target.file_name,
                            detected_source=detected.value,  # type: ignore[arg-type]
                            status="imported",
                            batch_id=batch.id,
                            message="已拉取并创建导入批次，正在后台解析",
                        )
                    )
                except ApiError as exc:
                    field_codes = {f.code for f in (exc.details.fields or [])}
                    if field_codes & {
                        "ZIP_PASSWORD_REQUIRED",
                        "ZIP_PASSWORD_INVALID",
                        "PDF_PASSWORD_REQUIRED",
                        "PDF_PASSWORD_INVALID",
                    }:
                        needs_pwd += 1
                        items.append(
                            MailFetchedItem(
                                email_subject=subject or filename,
                                email_from=sender,
                                email_date=date_str,
                                file_name=filename,
                                detected_source=detected.value,  # type: ignore[arg-type]
                                status="needs_password",
                                message=exc.message,
                            )
                        )
                    else:
                        items.append(
                            MailFetchedItem(
                                email_subject=subject or filename,
                                email_from=sender,
                                email_date=date_str,
                                file_name=filename,
                                detected_source=detected.value,  # type: ignore[arg-type]
                                status="error",
                                message=exc.message,
                            )
                        )
    except ApiError:
        raise
    except Exception as exc:
        raise ApiError(
            "MAIL_FETCH_FAILED",
            502,
            f"连接邮箱服务器失败，请检查网络、IMAP 设置与授权码（{type(exc).__name__}）",
            ErrorDetails(),
        ) from exc
    finally:
        if conn is not None:
            try:
                conn.logout()
            except Exception:
                pass

    row.last_checked_at = utcnow()
    db.commit()

    return MailFetchResponse(
        scanned_emails=scanned,
        matched_attachments=matched,
        imported_count=imported,
        skipped_count=skipped,
        needs_password_count=needs_pwd,
        items=items,
    )
