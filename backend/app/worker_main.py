"""独立后台 Worker 进程入口（T07 H2）。

高可用部署中，API 容器设置 `IMPORT_WORKER_ENABLED=0`，只负责无状态 HTTP 请求；
由一个或多个独立 Worker 容器运行本模块，竞争认领待解析批次并通过租约与心跳实现故障接管：

    cd backend
    python -m app.worker_main
"""

from __future__ import annotations

import logging
import signal
import sys
import threading

from .config import load_settings
from .db import build_engine, build_session_factory
from .intelligence.factory import build_intelligence
from .services.worker import ImportWorker

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger("app.worker_main")


def main() -> int:
    settings = load_settings()
    engine = build_engine(settings.database_url)
    session_factory = build_session_factory(engine)
    provider = build_intelligence(settings.intelligence_provider)

    worker = ImportWorker(session_factory, provider, settings)
    stop_event = threading.Event()

    def _handle_signal(signum: int, _frame) -> None:  # noqa: ANN001
        logger.info("收到退出信号 %s，正在优雅停止 Worker %s…", signum, worker.worker_id)
        stop_event.set()

    signal.signal(signal.SIGINT, _handle_signal)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_signal)

    worker.start()
    try:
        while not stop_event.wait(1.0):
            pass
    finally:
        worker.stop()
        engine.dispose()
        logger.info("Worker %s 已安全退出", worker.worker_id)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
