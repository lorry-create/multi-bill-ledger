"""健康检查、就绪探针与高可用运维指标（T07 H1/H4）。

- `GET /health`：保持既有契约 200 `{"status":"ok"}`，依赖不可用返回 503。
- `GET /ready`：就绪探测（探测数据库连通性 + 迁移版本齐全），供 Nginx/容器编排摘流。
- `GET /ops/metrics`：轻量运维遥测（实例标识、请求数、5xx 失败率、导入队列与过期租约数）。
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from .. import migrate, models
from ..contracts import Error
from ..db import as_utc, utcnow
from ..deps import get_db
from ..errors import ApiError
from ..security import constant_time_equals

router = APIRouter(tags=["health"])


class HealthOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["ok"]


class ReadyOut(BaseModel):
    status: Literal["ready"]
    instance_id: str
    db: Literal["ok"]
    migration_version: str
    worker_embedded: bool


class QueueMetricsOut(BaseModel):
    uploaded: int
    processing: int
    expired_leases: int
    pending_review: int
    failed: int
    completed: int


class OpsMetricsOut(BaseModel):
    instance_id: str
    worker_embedded: bool
    uptime_seconds: float
    requests_total: int
    requests_2xx: int
    requests_4xx: int
    requests_5xx: int
    error_rate: float
    queue: QueueMetricsOut


@router.get(
    "/health",
    response_model=HealthOut,
    responses={503: {"model": Error, "description": "依赖不可用"}},
)
def health(db: Session = Depends(get_db)) -> HealthOut:
    try:
        db.execute(text("SELECT 1"))
    except Exception as exc:
        raise ApiError("DB_UNAVAILABLE", 503, "数据库不可用") from exc
    return HealthOut(status="ok")


@router.get(
    "/ready",
    response_model=ReadyOut,
    include_in_schema=False,
    responses={503: {"model": Error, "description": "实例尚未就绪"}},
)
def ready(request: Request, db: Session = Depends(get_db)) -> ReadyOut:
    settings = request.app.state.settings
    try:
        db.execute(text("SELECT 1"))
        row = db.scalar(
            select(models.SchemaMigration).where(
                models.SchemaMigration.version == migrate.VERSION
            )
        )
    except Exception as exc:
        raise ApiError("NOT_READY", 503, "数据库或表结构尚未就绪") from exc

    # 测试环境可能通过 Base.metadata.create_all 直接建表而未写 schema_migrations，
    # 生产环境严格要求迁移版本已记录。
    if row is None and settings.is_production:
        raise ApiError(
            "MIGRATION_PENDING",
            503,
            f"数据库尚未完成迁移 {migrate.VERSION}",
        )

    return ReadyOut(
        status="ready",
        instance_id=settings.instance_id,
        db="ok",
        migration_version=row.version if row is not None else migrate.VERSION,
        worker_embedded=settings.import_worker_enabled,
    )


def require_ops_metrics_token(request: Request) -> None:
    token = request.app.state.settings.ops_metrics_token
    scheme, _, value = request.headers.get("Authorization", "").partition(" ")
    if len(token) < 32 or scheme.lower() != "bearer" or not constant_time_equals(value, token):
        raise ApiError("RESOURCE_NOT_FOUND", 404, "资源不存在")


@router.get(
    "/ops/metrics",
    dependencies=[Depends(require_ops_metrics_token)],
    response_model=OpsMetricsOut,
    include_in_schema=False,
    responses={503: {"model": Error, "description": "数据库不可用"}},
)
def ops_metrics(request: Request, response: Response, db: Session = Depends(get_db)) -> OpsMetricsOut:
    response.headers["Cache-Control"] = "private, no-store"
    settings = request.app.state.settings
    metrics_store = getattr(request.app.state, "ops_metrics", None)
    snap = (
        metrics_store.snapshot()
        if metrics_store is not None
        else {
            "uptime_seconds": 0.0,
            "requests_total": 0,
            "requests_2xx": 0,
            "requests_4xx": 0,
            "requests_5xx": 0,
            "error_rate": 0.0,
        }
    )

    try:
        counts_raw = db.execute(
            select(models.ImportBatch.status, func.count()).group_by(models.ImportBatch.status)
        ).all()
        counts = {str(status): int(cnt) for status, cnt in counts_raw}

        now = utcnow()
        proc_rows = db.scalars(
            select(models.ImportBatch).where(models.ImportBatch.status == "processing")
        ).all()
        expired_leases = sum(
            1
            for row in proc_rows
            if as_utc(row.lease_expires_at) is None or as_utc(row.lease_expires_at) <= now
        )
    except Exception as exc:
        raise ApiError("DB_UNAVAILABLE", 503, "无法读取队列指标") from exc

    return OpsMetricsOut(
        instance_id=settings.instance_id,
        worker_embedded=settings.import_worker_enabled,
        uptime_seconds=float(snap["uptime_seconds"]),
        requests_total=int(snap["requests_total"]),
        requests_2xx=int(snap["requests_2xx"]),
        requests_4xx=int(snap["requests_4xx"]),
        requests_5xx=int(snap["requests_5xx"]),
        error_rate=float(snap["error_rate"]),
        queue=QueueMetricsOut(
            uploaded=counts.get("uploaded", 0),
            processing=counts.get("processing", 0),
            expired_leases=expired_leases,
            pending_review=counts.get("pending_review", 0),
            failed=counts.get("failed", 0),
            completed=counts.get("completed", 0),
        ),
    )
