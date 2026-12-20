"""HTTP 中间件：契约版本头 + 实例标识头 + 轻量请求遥测（T07 H1/H4）。

对应 docs/11 第 12 行：「所有成功和失败响应带 X-Contract-Version」，
同时附加 `X-Instance-Id` 便于负载均衡与故障演练观测流量落点。
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send


@dataclass
class OpsMetrics:
    """进程内轻量请求计数器，供 /ops/metrics 读取。"""

    started_at: float = field(default_factory=time.monotonic)
    requests_total: int = 0
    requests_2xx: int = 0
    requests_4xx: int = 0
    requests_5xx: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def record(self, status_code: int) -> None:
        with self._lock:
            self.requests_total += 1
            if 200 <= status_code < 400:
                self.requests_2xx += 1
            elif 400 <= status_code < 500:
                self.requests_4xx += 1
            elif status_code >= 500:
                self.requests_5xx += 1

    def snapshot(self) -> dict[str, int | float]:
        with self._lock:
            total = self.requests_total
            err5 = self.requests_5xx
            rate = round(err5 / total, 4) if total > 0 else 0.0
            return {
                "uptime_seconds": round(time.monotonic() - self.started_at, 1),
                "requests_total": total,
                "requests_2xx": self.requests_2xx,
                "requests_4xx": self.requests_4xx,
                "requests_5xx": err5,
                "error_rate": rate,
            }


class ContractVersionMiddleware:
    """给每个 HTTP 响应注入 X-Contract-Version、X-Instance-Id 并记录状态码统计。

    使用纯 ASGI 实现以兼容 StreamingResponse（CSV/PDF 导出）。
    """

    def __init__(
        self,
        app: ASGIApp,
        version: str,
        *,
        instance_id: str = "api-local",
        metrics: OpsMetrics | None = None,
    ) -> None:
        self.app = app
        self.version = version
        self.instance_id = instance_id
        self.metrics = metrics

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                if "x-contract-version" not in headers:
                    headers["X-Contract-Version"] = self.version
                if "x-instance-id" not in headers:
                    headers["X-Instance-Id"] = self.instance_id
                if scope["path"].startswith("/api/assistant/"):
                    headers["Cache-Control"] = "private, no-store"
                if self.metrics is not None:
                    self.metrics.record(int(message.get("status", 200)))
            await send(message)

        await self.app(scope, receive, send_with_headers)
