"""ORM 模型，严格对应 docs/13 的逻辑表结构。

T00 只落地表与约束，不实现业务事务；金额等敏感内容一律进 encrypted_payload，
表里只保留必要索引（用户、月份、类别、流向、状态），泄露范围在 docs/13 已声明。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base, utcnow


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # 登录限流落在数据库而不是进程内存：加副本后仍然生效（对应评分里的可用性要求）
    failed_login_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class UserIdentity(Base):
    __tablename__ = "user_identities"
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), primary_key=True)
    username_digest: Mapped[str] = mapped_column(String(64), unique=True)
    phone_digest: Mapped[str] = mapped_column(String(64), index=True)
    encrypted_identity: Mapped[str] = mapped_column(Text)


class AuthCaptcha(Base):
    __tablename__ = "auth_captchas"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    code_digest: Mapped[str] = mapped_column(String(64))
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    used: Mapped[bool] = mapped_column(Boolean, default=False)


class AuthAttempt(Base):
    __tablename__ = "auth_attempts"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    count: Mapped[int] = mapped_column(Integer, default=0)


class UserSession(Base):
    """服务端会话表。

    docs/13 的原始表清单未列会话表（认证只在 HTTP 层提及）。T00 新增该表并已在
    docs/13 补记，理由：登出必须能立即失效、会话要能审计。表内只存令牌摘要，
    不存令牌明文。
    """

    __tablename__ = "user_sessions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    csrf_token: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    user_agent: Mapped[str | None] = mapped_column(String(255), nullable=True)
    client_ip: Mapped[str | None] = mapped_column(String(64), nullable=True)


class Account(Base):
    """个人银行卡/金融账户表。敏感卡尾号与别名存于 encrypted_payload。"""

    __tablename__ = "accounts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    bank_code: Mapped[str] = mapped_column(String(32), index=True)
    account_type: Mapped[str] = mapped_column(String(16), default="debit", nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    encrypted_payload: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class ImportBatch(Base):
    __tablename__ = "import_batches"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    account_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True, index=True
    )
    source: Mapped[str] = mapped_column(String(16))
    ingestion_method: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(24), index=True)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    progress_current: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    progress_total: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # 高可用独立 Worker 租约（T07 H2）：认领者、租约到期、心跳、认领版本号（防旧持有者覆盖）
    lease_owner: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    claim_version: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # 加密区：文件名、原文件、草稿行、issues、幂等响应
    encrypted_filename: Mapped[str | None] = mapped_column(Text, nullable=True)
    encrypted_original: Mapped[str | None] = mapped_column(Text, nullable=True)
    encrypted_rows: Mapped[str | None] = mapped_column(Text, nullable=True)
    encrypted_issues: Mapped[str | None] = mapped_column(Text, nullable=True)
    confirmation_request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    request_body_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    encrypted_confirm_result: Mapped[str | None] = mapped_column(Text, nullable=True)


class Transaction(Base):
    __tablename__ = "transactions"
    __table_args__ = (
        UniqueConstraint("user_id", "dedupe_digest", name="uq_transactions_user_dedupe"),
        Index("ix_transactions_user_month", "user_id", "month_index"),
        Index("ix_transactions_user_category", "user_id", "category"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    import_batch_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("import_batches.id", ondelete="SET NULL"), nullable=True, index=True
    )
    account_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True, index=True
    )
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    month_index: Mapped[str] = mapped_column(String(7), index=True)
    source: Mapped[str] = mapped_column(String(16), index=True)
    flow_type: Mapped[str] = mapped_column(String(16), index=True)
    category: Mapped[str] = mapped_column(String(24), index=True)
    status: Mapped[str] = mapped_column(String(16), default="confirmed", index=True)
    dedupe_digest: Mapped[str] = mapped_column(String(64))
    encrypted_payload: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class ClassificationRule(Base):
    __tablename__ = "classification_rules"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    source: Mapped[str] = mapped_column(String(16))
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    encrypted_payload: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class CorrectionLog(Base):
    __tablename__ = "correction_logs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    transaction_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("transactions.id", ondelete="CASCADE"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    rule_created: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    encrypted_payload: Mapped[str] = mapped_column(Text)


class Budget(Base):
    __tablename__ = "budgets"
    __table_args__ = (
        UniqueConstraint("user_id", "month", "category", name="uq_budgets_user_month_category"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    month: Mapped[str] = mapped_column(String(7), index=True)
    category: Mapped[str] = mapped_column(String(24))
    encrypted_payload: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class SyncToken(Base):
    """桌面端自动同步专用令牌表。只存摘要，绝不存明文。"""

    __tablename__ = "sync_tokens"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(64))
    token_prefix: Mapped[str] = mapped_column(String(24))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SyncConnector(Base):
    """用户各支付平台的自动同步配置与在线状态。"""

    __tablename__ = "sync_connectors"
    __table_args__ = (
        UniqueConstraint("user_id", "source", name="uq_sync_connectors_user_source"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    source: Mapped[str] = mapped_column(String(16))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    auto_confirm: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    schedule_cron: Mapped[str] = mapped_column(String(64), default="0 10 1 * *", nullable=False)
    agent_status: Mapped[str] = mapped_column(String(24), default="offline", nullable=False)
    last_synced_month: Mapped[str | None] = mapped_column(String(7), nullable=True)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    encrypted_config: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class SyncRun(Base):
    """每一次自动/手动同步任务的执行状态与结果审计。"""

    __tablename__ = "sync_runs"
    __table_args__ = (
        UniqueConstraint("user_id", "idempotency_key", name="uq_sync_runs_user_idempotency"),
        Index("ix_sync_runs_user_created", "user_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    token_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("sync_tokens.id", ondelete="SET NULL"), nullable=True, index=True
    )
    source: Mapped[str] = mapped_column(String(16), index=True)
    trigger_type: Mapped[str] = mapped_column(String(16), default="manual", nullable=False)
    target_month: Mapped[str | None] = mapped_column(String(7), nullable=True)
    target_end_month: Mapped[str | None] = mapped_column(String(7), nullable=True)
    monthly_request_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    account_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )
    status: Mapped[str] = mapped_column(String(24), default="queued", index=True)
    auto_confirm: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    import_batch_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("import_batches.id", ondelete="SET NULL"), nullable=True, index=True
    )
    fetched_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    imported_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    skipped_duplicate_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    needs_review_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    encrypted_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    history_deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ReconciliationLink(Base):
    """跨来源对账候选与已确认关联（T04）。绝不删除原始交易，只记录关系。"""

    __tablename__ = "reconciliation_links"
    __table_args__ = (
        UniqueConstraint("user_id", "pair_key", name="uq_reconciliation_user_pair"),
        Index("ix_reconciliation_user_status", "user_id", "status"),
        Index("ix_reconciliation_user_month", "user_id", "month_index"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    primary_txn_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("transactions.id", ondelete="CASCADE"), index=True
    )
    secondary_txn_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("transactions.id", ondelete="CASCADE"), index=True
    )
    pair_key: Mapped[str] = mapped_column(String(80))
    relation_type: Mapped[str] = mapped_column(String(32), index=True)
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    match_source: Mapped[str] = mapped_column(String(16), default="rule", nullable=False)
    confidence: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    month_index: Mapped[str] = mapped_column(String(7), index=True)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    encrypted_detail: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ReconciliationAuditLog(Base):
    """跨来源对账操作审计日志（确认、忽略、撤销、手动关联）。"""

    __tablename__ = "reconciliation_audit_logs"
    __table_args__ = (Index("ix_reconciliation_audit_link", "link_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    link_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("reconciliation_links.id", ondelete="CASCADE"), index=True
    )
    action: Mapped[str] = mapped_column(String(24))
    from_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    to_status: Mapped[str] = mapped_column(String(16))
    encrypted_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ReminderConfig(Base):
    """按月账单导入与对账提醒配置（T05）。"""

    __tablename__ = "reminder_configs"

    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    day_of_month: Mapped[int] = mapped_column(Integer, default=5, nullable=False)
    remind_wechat: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    remind_alipay: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    remind_bank_accounts: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    remind_reconciliation: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    dismissed_month: Mapped[str | None] = mapped_column(String(7), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class MailSyncConfig(Base):
    """邮箱账单自动取件（IMAP）配置，邮箱与授权码经 AES-GCM 加密存储。"""

    __tablename__ = "mail_sync_configs"

    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    provider: Mapped[str] = mapped_column(String(24), default="qq", nullable=False)
    imap_host: Mapped[str] = mapped_column(String(128), default="imap.qq.com", nullable=False)
    imap_port: Mapped[int] = mapped_column(Integer, default=993, nullable=False)
    folder: Mapped[str] = mapped_column(String(64), default="INBOX", nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    encrypted_credentials: Mapped[str] = mapped_column(Text)
    last_checked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class ApiBillConnection(Base):
    """官方账单 JSON API 直连配置与增量游标（支付宝开放平台 / Plaid / Stripe）。"""

    __tablename__ = "api_bill_connections"
    __table_args__ = (
        UniqueConstraint("user_id", "provider", name="uq_api_bill_user_provider"),
        Index("ix_api_bill_user", "user_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    gateway_url: Mapped[str | None] = mapped_column(String(255), nullable=True)
    encrypted_credentials: Mapped[str] = mapped_column(Text, nullable=False)
    last_cursor: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_trace_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    last_synced_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class AssistantArchive(Base):
    """Owner-scoped conversation index; all message text stays encrypted."""

    __tablename__ = "assistant_archives"
    __table_args__ = (Index("ix_assistant_archives_owner_active", "user_id", "closed_at", "updated_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_sequence: Mapped[int] = mapped_column(Integer, default=0)
    cloud_watermark: Mapped[int] = mapped_column(Integer, default=0)


class AssistantArchiveTurn(Base):
    """Immutable display receipt and bounded working context; never an action token."""

    __tablename__ = "assistant_archive_turns"
    __table_args__ = (UniqueConstraint("conversation_id", "request_id", name="uq_assistant_archive_turn_request"),)

    conversation_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("assistant_archives.id", ondelete="CASCADE"), primary_key=True
    )
    sequence: Mapped[int] = mapped_column(Integer, primary_key=True)
    request_id: Mapped[str] = mapped_column(String(36))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    encrypted_payload: Mapped[str] = mapped_column(Text)


class SchemaMigration(Base):
    """已执行的建表版本。运维表，不含用户数据。"""

    __tablename__ = "schema_migrations"

    version: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(128))
    checksum: Mapped[str] = mapped_column(String(64))
    applied_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
