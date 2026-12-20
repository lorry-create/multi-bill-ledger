"""FastAPI 应用入口。

启动：
    cd backend
    python -m app.migrate          # 建表
    python -m app.seed_demo ...    # 可选：导入合成演示数据
    python -m uvicorn app.main:app --reload --port 8000

已实现接口：契约 18 个操作全部落地（auth 4、imports 6、transactions 2、rules 2、
reports 1、budgets 1、exports 2）。
其余接口由 T05/T08 按契约补齐。后端自己导出的 /openapi.json 反映"已实现部分"，
不是权威契约；权威仍是 contracts/openapi.json，两边不一致时必须先改文档再改代码。
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .config import REPO_ROOT, Settings, load_settings
from .contracts import CONTRACT_VERSION
from .db import build_engine, build_session_factory
from .errors import register_error_handlers
from .intelligence.factory import build_intelligence
from .middleware import ContractVersionMiddleware, OpsMetrics
from .routers import (
    accounts,
    auth,
    budgets,
    exports,
    health,
    mail_sync,
    reconciliation,
    reminders,
    reports,
    rules,
    sync,
    transactions,
)
from .routers import imports as imports_api
from .services.worker import ImportWorker

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger("app.main")

_METHODS = {"get", "post", "put", "patch", "delete", "head", "options"}


def strip_unreachable_422(schema: dict) -> dict:
    """摘掉"不可能发生"的 422 声明。

    FastAPI 只要看到路径参数就无条件往 OpenAPI 里加 422（Pydantic 校验失败）。
    但 `GET /api/imports/{id}` 这种端点唯一的入参是**纯字符串**路径段——它
    永远不会校验失败，422 这个分支在服务端不存在。契约（contracts/openapi.json）
    也没有声明它，多出来会让生成的客户端多一个永不触发的错误分支，
    tools/check_implemented_contract.py 也会判不一致。

    规则收紧到"无请求体、无 query/header/cookie 参数、路径参数全为裸 string"
    才摘，带请求体或有约束的端点（createImport / confirmImport）的 422 保留。
    """
    for methods in schema.get("paths", {}).values():
        for method, operation in methods.items():
            if method not in _METHODS or "requestBody" in operation:
                continue
            params = operation.get("parameters", [])
            if any(param.get("in") in {"query", "header", "cookie"} for param in params):
                continue
            path_params = [param for param in params if param.get("in") == "path"]
            plain_strings = all(
                param.get("schema", {}).get("type") == "string"
                and set(param.get("schema", {})) <= {"type", "title"}
                for param in path_params
            )
            if plain_strings:
                operation.get("responses", {}).pop("422", None)
    return schema


def normalize_error_schema(schema: dict) -> dict:
    """把 422 的文档结构改成统一 Error。

    `register_error_handlers` 已经把 `RequestValidationError` 转成
    `{"error": {"code": "VALIDATION_ERROR", ...}}`，但 FastAPI 生成的 OpenAPI
    仍在按默认的 `{"detail": [...]}` 描述 422。文档和实现不一致时，前端照文档
    解析只会拿到 `undefined`——而 422 恰恰是表单页最高频的分支。
    """
    for methods in schema.get("paths", {}).values():
        for method, operation in methods.items():
            if method not in _METHODS:
                continue
            response = operation.get("responses", {}).get("422")
            if not response:
                continue
            response["content"] = {
                "application/json": {"schema": {"$ref": "#/components/schemas/Error"}}
            }
    return schema


def create_app(settings: Settings | None = None) -> FastAPI:
    from .assistant.sessions import AssistantService
    from .routers import assistant

    settings = settings or load_settings()
    engine = build_engine(settings.database_url)
    session_factory = build_session_factory(engine)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async def prune_assistant():
            while True:
                await asyncio.sleep(60)
                await asyncio.to_thread(app.state.assistant.sweep)
        logger.info(
            "启动 env=%s db=%s cookie_secure=%s",
            settings.app_env,
            "sqlite" if settings.is_sqlite else "postgresql",
            settings.cookie_secure,
        )
        worker: ImportWorker | None = None
        if settings.import_worker_enabled:
            # 取不到实现就在这里失败（factory 不自动降级），别等到用户上传完才发现
            provider = build_intelligence(settings.intelligence_provider)
            app.state.intelligence_provider = provider
            worker = ImportWorker(session_factory, provider, settings)
            worker.start()
        app.state.import_worker = worker
        reaper = asyncio.create_task(prune_assistant())
        try:
            yield
        finally:
            reaper.cancel()
            await asyncio.gather(reaper, return_exceptions=True)
            if worker is not None:
                worker.stop()
            app.state.intelligence_provider = None
            engine.dispose()

    app = FastAPI(
        title="multi-bill-ledger",
        version=CONTRACT_VERSION,
        description="多平台个人账单智能整理与月度分析系统（赛题 B）",
        lifespan=lifespan,
    )

    ops_metrics = OpsMetrics()
    app.state.settings = settings
    app.state.engine = engine
    app.state.session_factory = session_factory
    app.state.intelligence_provider = None
    app.state.assistant = AssistantService(session_factory, settings)
    app.state.ops_metrics = ops_metrics

    register_error_handlers(app)
    app.add_middleware(
        ContractVersionMiddleware,
        version=CONTRACT_VERSION,
        instance_id=settings.instance_id,
        metrics=ops_metrics,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.cors_origins),
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "X-CSRF-Token", "Authorization", "Idempotency-Key"],
        # 不给 expose，浏览器里的 JS 读不到这个响应头
        expose_headers=["X-Contract-Version", "X-Instance-Id", "Location", "Retry-After"],
    )

    app.include_router(health.router)
    app.include_router(auth.router)
    from .routers import account_access
    app.include_router(account_access.router, include_in_schema=False)
    app.include_router(imports_api.router)
    app.include_router(transactions.router)
    app.include_router(reports.router)
    app.include_router(budgets.router)
    app.include_router(rules.router)
    app.include_router(exports.router)
    app.include_router(assistant.router)
    # 以下为 v2.0 扩展能力（T01–T05/T07），独立于 v0.2.0 赛题核心 OpenAPI 契约（contracts/openapi.json）
    app.include_router(sync.router, include_in_schema=False)
    # 高级出站连接不能仅靠 UI 隐藏。生产不装载 IMAP；旧官方 API 只在测试夹具注册。
    if not settings.is_production:
        app.include_router(mail_sync.router, include_in_schema=False)
    app.include_router(accounts.router, include_in_schema=False)
    app.include_router(reconciliation.router, include_in_schema=False)
    app.include_router(reminders.router, include_in_schema=False)

    # 可选单端口前端静态托管（SERVE_WEB_DIST=1 且 web/dist 已构建时启用，用于轻量公网/PaaS 预览）
    dist_dir = (REPO_ROOT / "web" / "dist").resolve()
    index_html = dist_dir / "index.html"
    if settings.serve_web_dist and index_html.is_file():
        assets_dir = dist_dir / "assets"
        if assets_dir.is_dir():
            app.mount(
                "/assets",
                StaticFiles(directory=str(assets_dir)),
                name="web-assets",
            )

        @app.get("/{full_path:path}", include_in_schema=False)
        def serve_spa(full_path: str):
            clean = (full_path or "").lstrip("/")
            if clean == "api" or clean.startswith("api/") or clean in {
                "health",
                "ready",
                "openapi.json",
                "docs",
                "redoc",
            } or clean.startswith("ops/"):
                raise HTTPException(status_code=404, detail="Not Found")
            if clean:
                candidate = (dist_dir / clean).resolve()
                try:
                    candidate.relative_to(dist_dir)
                except ValueError:
                    raise HTTPException(status_code=404, detail="Not Found")
                if candidate.is_file():
                    # Windows 的 .svg 注册表关联可能覆盖 Python 内置的标准类型。
                    media_type = "image/svg+xml" if candidate.suffix.lower() == ".svg" else None
                    return FileResponse(str(candidate), media_type=media_type)
                if clean.startswith("brands/"):
                    raise HTTPException(status_code=404, detail="Not Found")
            return FileResponse(str(index_html))

    # 后端的 /openapi.json 是"已实现部分"的自描述，得和权威契约对得上
    _original_openapi = app.openapi

    def _openapi() -> dict:
        return strip_unreachable_422(normalize_error_schema(_original_openapi()))

    app.openapi = _openapi

    return app


app = create_app()


if __name__ == "__main__":  # pragma: no cover
    import uvicorn

    uvicorn.run("app.main:app", host="127.0.0.1", port=8000, reload=True)
