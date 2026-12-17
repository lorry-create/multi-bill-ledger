"""高可用批次后台执行器（T07 H2：独立 Worker + 租约 + 心跳 + claim_version 校验）。

改造要点（对照《归账后续开发计划》表 4 H2 与 5.1 故障演练标准）：
1. **原子认领与租约**：同时支持多 Worker 并行运行。优先认领 `uploaded` 批次；
   无新批次时，仅接管 `status='processing'` 且 `lease_expires_at <= now` 的过期租约，
   **绝不在启动时误杀其他 Worker 正在处理的活跃批次**。
2. **心跳续租**：认领后后台定时续租（更新 `heartbeat_at` 与 `lease_expires_at`），
   仅在 `claim_version` 与 `lease_owner` 匹配时才允许续租。
3. **认领版本围栏（claim_version fencing）**：每次认领 `claim_version + 1`；
   写回草稿或失败态时强制校验 `WHERE claim_version = claimed_version`。若旧持有者
   假死恢复后试图写回，因版本已过期被拒绝，保证最终只产生一份有效草稿。
4. **独立进程解耦**：API 实例可设 `IMPORT_WORKER_ENABLED=0` 关闭内置线程，由独立
   `python -m app.worker_main` 进程池专门消费任务。
"""

from __future__ import annotations

import logging
import threading
from datetime import timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from .. import models
from ..config import Settings
from ..db import as_utc, utcnow
from ..intelligence.base import IntelligenceProvider
from . import imports, sync as sync_service

logger = logging.getLogger("app.import_worker")

# 空闲多少轮巡检一次超过整体批次期限（默认 300s）的滞留批次
_SWEEP_EVERY_IDLE_TICKS = 20


class ImportWorker:
    """支持多副本租约与心跳的批次执行器。可嵌入 API 或由 worker_main 独立运行。"""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        provider: IntelligenceProvider,
        settings: Settings,
        *,
        worker_id: str | None = None,
    ) -> None:
        self._factory = session_factory
        self._provider = provider
        self._settings = settings
        self._key = settings.data_encryption_key
        self.worker_id = (worker_id or settings.worker_id).strip() or "worker-default"
        self._lease_seconds = max(5, int(settings.worker_lease_seconds))
        self._heartbeat_seconds = max(
            1.0, min(float(settings.worker_heartbeat_seconds), self._lease_seconds / 2.0)
        )
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._idle_ticks = 0

    # ---- 生命周期 ----

    def start(self) -> None:
        # HA 纪律：启动时绝不把所有 processing 标失败（避免多副本重启误杀同伴）。
        # 过期租约将在 tick() 中自动被健康 Worker 原子接管。
        self._thread = threading.Thread(
            target=self._loop, name=f"import-worker-{self.worker_id}", daemon=True
        )
        self._thread.start()
        logger.info(
            "批次执行器已启动 worker_id=%s provider=%s poll=%.1fs lease=%ds",
            self.worker_id,
            getattr(self._provider, "name", "unknown"),
            self._settings.import_worker_poll_seconds,
            self._lease_seconds,
        )

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    # ---- 主循环 ----

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                worked = self.tick()
            except Exception:
                logger.exception("批次执行器本轮出错，下轮继续")
                worked = False

            if worked:
                self._idle_ticks = 0
                continue

            self._idle_ticks += 1
            if self._idle_ticks % _SWEEP_EVERY_IDLE_TICKS == 0:
                try:
                    self.sweep()
                except Exception:
                    logger.exception("滞留批次巡检失败")
            self._stop.wait(self._settings.import_worker_poll_seconds)

    def tick(self) -> bool:
        """原子认领并处理一个批次（新上传或过期租约）。无待处理批次时返回 False。"""
        claimed = self._claim_next()
        if claimed is None:
            return False
        batch_id, claim_version = claimed

        hb_stop = threading.Event()
        hb_thread = threading.Thread(
            target=self._heartbeat_loop,
            args=(batch_id, claim_version, hb_stop),
            name=f"lease-hb-{batch_id[:8]}",
            daemon=True,
        )
        hb_thread.start()

        db = self._factory()
        try:
            batch = db.get(models.ImportBatch, batch_id)
            if batch is None:
                return True
            committed = imports.process_batch(
                db,
                batch,
                self._provider,
                self._settings,
                expected_claim_version=claim_version,
            )
            if committed:
                sync_service.finalize_sync_batch(db, batch, self._settings)
            else:
                logger.warning(
                    "批次 %s 写回被放弃：worker=%s 持有的 claim_version=%s 已被新持有者接管",
                    batch_id,
                    self.worker_id,
                    claim_version,
                )
        except Exception:
            logger.exception("处理批次 %s 失败", batch_id)
            db.rollback()
            try:
                batch = db.get(models.ImportBatch, batch_id)
                if batch is not None and batch.status in (
                    imports.STATUS_PROCESSING,
                    imports.STATUS_UPLOADED,
                ):
                    committed = imports.mark_failed(
                        db,
                        batch,
                        "INTERNAL_ERROR",
                        "服务内部错误导致处理中断，请点击重试",
                        self._key,
                        expected_claim_version=claim_version,
                    )
                    if committed:
                        sync_service.finalize_sync_batch(db, batch, self._settings)
            except Exception:
                logger.exception("写回批次 %s 的失败状态也失败了", batch_id)
        finally:
            hb_stop.set()
            hb_thread.join(timeout=2)
            db.close()
        return True

    # ---- 原子认领与心跳续租 ----

    def _claim_next(self) -> tuple[str, int] | None:
        """原子认领一个 uploaded 批次或一个租约已过期的 processing 批次。"""
        db = self._factory()
        try:
            now = utcnow()
            is_pg = db.bind is not None and db.bind.dialect.name == "postgresql"

            # 1) 优先认领新上传的 uploaded 批次
            uploaded_stmt = (
                select(models.ImportBatch)
                .where(models.ImportBatch.status == imports.STATUS_UPLOADED)
                .order_by(models.ImportBatch.created_at)
                .limit(1)
            )
            if is_pg:
                uploaded_stmt = uploaded_stmt.with_for_update(skip_locked=True)
            candidate = db.scalar(uploaded_stmt)
            expected_status = imports.STATUS_UPLOADED

            # 2) 无新上传时，检查是否存在租约已过期的 processing 批次（仅恢复过期租约）
            if candidate is None:
                proc_stmt = (
                    select(models.ImportBatch)
                    .where(models.ImportBatch.status == imports.STATUS_PROCESSING)
                    .order_by(models.ImportBatch.created_at)
                )
                if is_pg:
                    proc_stmt = proc_stmt.with_for_update(skip_locked=True)
                for row in db.scalars(proc_stmt).all():
                    exp = as_utc(row.lease_expires_at)
                    if exp is None or exp <= now:
                        candidate = row
                        expected_status = imports.STATUS_PROCESSING
                        break

            if candidate is None:
                return None

            prev_claim = int(candidate.claim_version or 0)
            next_claim = prev_claim + 1
            lease_expires = now + timedelta(seconds=self._lease_seconds)

            # 原子条件 UPDATE：以 status + claim_version 双重校验防止并发重复认领
            claimed_rows = db.execute(
                update(models.ImportBatch)
                .where(
                    models.ImportBatch.id == candidate.id,
                    models.ImportBatch.status == expected_status,
                    models.ImportBatch.claim_version == prev_claim,
                )
                .values(
                    status=imports.STATUS_PROCESSING,
                    started_at=candidate.started_at or now,
                    lease_owner=self.worker_id,
                    heartbeat_at=now,
                    lease_expires_at=lease_expires,
                    claim_version=next_claim,
                    updated_at=now,
                    version=models.ImportBatch.version + 1,
                )
            ).rowcount
            db.commit()
            if claimed_rows == 1:
                if expected_status == imports.STATUS_PROCESSING:
                    logger.warning(
                        "接管过期租约批次 %s：worker=%s claim_version=%s→%s",
                        candidate.id,
                        self.worker_id,
                        prev_claim,
                        next_claim,
                    )
                return candidate.id, next_claim
            return None
        finally:
            db.close()

    def renew_lease(self, batch_id: str, claim_version: int) -> bool:
        """为当前仍由本 Worker 持有的批次续租。被接管时返回 False。"""
        now = utcnow()
        lease_expires = now + timedelta(seconds=self._lease_seconds)
        db = self._factory()
        try:
            updated = db.execute(
                update(models.ImportBatch)
                .where(
                    models.ImportBatch.id == batch_id,
                    models.ImportBatch.status == imports.STATUS_PROCESSING,
                    models.ImportBatch.claim_version == claim_version,
                    models.ImportBatch.lease_owner == self.worker_id,
                )
                .values(
                    heartbeat_at=now,
                    lease_expires_at=lease_expires,
                    updated_at=now,
                )
            ).rowcount
            db.commit()
            return updated == 1
        finally:
            db.close()

    def _heartbeat_loop(
        self, batch_id: str, claim_version: int, stop_event: threading.Event
    ) -> None:
        while not stop_event.wait(self._heartbeat_seconds):
            try:
                if not self.renew_lease(batch_id, claim_version):
                    return
            except Exception:
                logger.exception("批次 %s 心跳续租失败", batch_id)

    # ---- 巡检 ----

    def count_expired_leases(self) -> int:
        """统计当前租约已过期但仍停留在 processing 的批次数。"""
        now = utcnow()
        db = self._factory()
        try:
            rows = db.scalars(
                select(models.ImportBatch).where(
                    models.ImportBatch.status == imports.STATUS_PROCESSING
                )
            ).all()
            return sum(
                1
                for row in rows
                if as_utc(row.lease_expires_at) is None or as_utc(row.lease_expires_at) <= now
            )
        finally:
            db.close()

    def sweep(self) -> int:
        """把超过整体批次期限（默认 300s）仍未完成的批次转成 failed。"""
        deadline = timedelta(seconds=self._settings.batch_deadline_seconds)
        now = utcnow()
        db = self._factory()
        try:
            rows = db.scalars(
                select(models.ImportBatch).where(
                    models.ImportBatch.status.in_(
                        [imports.STATUS_PROCESSING, imports.STATUS_UPLOADED]
                    )
                )
            ).all()
            expired = [
                batch
                for batch in rows
                # A retry is queued with a new updated_at and no started_at until claimed.
                if (as_utc(batch.started_at) or as_utc(batch.updated_at)) < now - deadline
            ]
            for batch in expired:
                imports.mark_failed(
                    db,
                    batch,
                    imports.BATCH_TIMEOUT,
                    "批次处理超时，请点击重试",
                    self._key,
                )
            if expired:
                db.commit()
                logger.warning("巡检：%s 个批次超时转 failed", len(expired))
            return len(expired)
        finally:
            db.close()
