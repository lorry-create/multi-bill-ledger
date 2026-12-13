"""网页端一键绑定并启停本机桌面助手（bill-sync-agent）服务。

仅在本机开发/个人桌面部署模式启用（APP_ENV != production），云端生产环境默认禁用。
用户无需再手动双击 .bat：在网页端生成令牌后直接粘贴/一键绑定，服务端校验令牌归属后，
将令牌写入系统凭据管理器并以后台守护方式拉起本机 `bill-sync-agent --daemon`。
"""

from __future__ import annotations

import atexit
import importlib.util
import logging
import os
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import models
from ..config import LOCAL_DATA_DIR, REPO_ROOT, Settings
from ..contracts import ErrorDetails, FieldError
from ..db import as_utc, utcnow
from ..errors import ApiError
from ..security import token_fingerprint
from . import sync as sync_service

logger = logging.getLogger("app.services.local_agent")

_AGENT_DIR = REPO_ROOT / "agent"
_LOG_FILE = LOCAL_DATA_DIR / "local_agent.log"
_PID_FILE = LOCAL_DATA_DIR / "local_agent.pid"
_REQUIRED_AGENT_MODULES = ("httpx", "apscheduler", "watchdog", "playwright")
_WINDOWS_AGENT_MODULES = ("uiautomation", "PIL", "rapidocr_onnxruntime")


def _missing_agent_deps() -> list[str]:
    """检查运行自动采集桌面助手所需的可选 Python 依赖是否已安装。"""
    modules = list(_REQUIRED_AGENT_MODULES)
    if os.name == "nt":
        modules.extend(_WINDOWS_AGENT_MODULES)
    return [mod for mod in modules if importlib.util.find_spec(mod) is None]


def _terminate_stale_pid_file(exclude_pid: int | None = None) -> None:
    """清理上一次后端遗留的孤儿 bill_sync_agent 进程（仅当确认为同目录助手进程时终止）。"""
    if not _PID_FILE.is_file():
        return
    try:
        pid = int(_PID_FILE.read_text(encoding="utf-8").strip())
    except Exception:
        _PID_FILE.unlink(missing_ok=True)
        return
    if pid <= 0 or pid == exclude_pid:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/F", "/T"],
                capture_output=True,
                timeout=5,
                check=False,
            )
        else:
            import signal  # noqa: PLC0415

            os.kill(pid, signal.SIGTERM)
    except Exception:
        pass
    finally:
        _PID_FILE.unlink(missing_ok=True)


class LocalAgentManager:
    """进程内单例管理器，负责本机 bill-sync-agent 子进程生命周期。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._log_fh: Any = None
        self._owner_user_id: str | None = None
        self._token_prefix: str | None = None
        self._started_at: datetime | None = None

    def _is_running_unlocked(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def _close_log_unlocked(self) -> None:
        if self._log_fh is not None:
            try:
                self._log_fh.close()
            except Exception:
                pass
            self._log_fh = None

    def _stop_unlocked(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=5)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
        self._proc = None
        self._owner_user_id = None
        self._started_at = None
        self._close_log_unlocked()
        _terminate_stale_pid_file()

    def status(self, settings: Settings, user_id: str) -> dict[str, Any]:
        available = (not settings.is_production) and _AGENT_DIR.is_dir()
        with self._lock:
            running = self._is_running_unlocked() and self._owner_user_id == user_id
            pid = self._proc.pid if running and self._proc is not None else None
            prefix = self._token_prefix if running else None
            started_at = self._started_at if running else None

        tail: list[str] = []
        if _LOG_FILE.is_file():
            try:
                lines = _LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()
                tail = lines[-12:]
            except OSError:
                tail = []

        return {
            "available": available,
            "running": running,
            "pid": pid,
            "token_prefix": prefix,
            "started_at": started_at,
            "missing_deps": _missing_agent_deps() if available else [],
            "log_tail": tail,
        }

    def install_deps(self, settings: Settings, user_id: str) -> dict[str, Any]:
        """在本地开发环境一键安装 agent 自动采集所需依赖（不创建令牌）。"""
        if settings.is_production:
            raise ApiError("LOCAL_AGENT_DISABLED", 403, "生产环境不支持在线安装本机依赖", ErrorDetails())
        if not _AGENT_DIR.is_dir():
            raise ApiError("AGENT_NOT_FOUND", 422, "未找到本地 agent/ 目录", ErrorDetails())

        target_spec = f"{_AGENT_DIR}[windows]" if os.name == "nt" else str(_AGENT_DIR)
        LOCAL_DATA_DIR.mkdir(parents=True, exist_ok=True)
        proc = subprocess.run(
            [sys.executable, "-m", "pip", "install", "-e", target_spec],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=300,
        )
        log_content = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
        try:
            _LOG_FILE.write_text(log_content[-8000:], encoding="utf-8")
        except OSError:
            pass

        if proc.returncode != 0:
            raise ApiError(
                "LOCAL_AGENT_INSTALL_FAILED",
                500,
                f"安装桌面助手依赖失败：{log_content.strip()[-300:]}",
                ErrorDetails(),
            )
        st = self.status(settings, user_id)
        st["message"] = "自动采集助手依赖安装完成"
        return st

    def bind_and_start(
        self,
        db: Session,
        settings: Settings,
        *,
        user_id: str,
        plain_token: str | None = None,
        auto_create_token: bool = False,
        token_name: str = "本机网页一键助手",
        backend_url: str = "http://127.0.0.1:8000",
        spawn_process: bool = True,
    ) -> dict[str, Any]:
        if settings.is_production:
            raise ApiError(
                "LOCAL_AGENT_DISABLED",
                403,
                "生产环境不支持从服务端直接拉起本机桌面助手，请在本机运行 bill-sync-agent",
                ErrorDetails(),
            )
        if not _AGENT_DIR.is_dir():
            raise ApiError(
                "AGENT_NOT_FOUND",
                422,
                "未找到本地 agent/ 目录，无法启动桌面同步助手",
                ErrorDetails(),
            )
        if spawn_process:
            missing_deps = _missing_agent_deps()
            if missing_deps:
                raise ApiError(
                    "LOCAL_AGENT_DEPS_MISSING",
                    422,
                    (
                        f"缺少桌面助手可选依赖：{', '.join(missing_deps)}。"
                        "主同步功能（网页目录监听与邮箱拉取）无需安装；"
                        "如需使用实验性桌面助手，请先运行：pip install -e ./agent"
                    ),
                    ErrorDetails(),
                )

        token_str = (plain_token or "").strip()
        created_token_prefix: str | None = None
        newly_created_token_id: str | None = None

        if auto_create_token and not token_str:
            clean_name = token_name.strip() or "本机网页一键助手"
            old_tokens = db.scalars(
                select(models.SyncToken).where(
                    models.SyncToken.user_id == user_id,
                    models.SyncToken.name == clean_name,
                    models.SyncToken.revoked_at.is_(None),
                )
            ).all()
            if old_tokens:
                now = utcnow()
                for old in old_tokens:
                    old.revoked_at = now
                db.commit()

            created = sync_service.create_token(
                db, user_id, clean_name, expires_in_days=90
            )
            token_str = created.plain_token
            created_token_prefix = created.token_prefix
            newly_created_token_id = created.id
        else:
            if not token_str:
                raise ApiError(
                    "VALIDATION_ERROR",
                    422,
                    "请粘贴设备令牌（mbl_sync_...），或选择一键自动生成并启动",
                    ErrorDetails(
                        fields=[
                            FieldError(
                                field="plain_token",
                                row_id=None,
                                code="TOKEN_REQUIRED",
                                message="设备令牌不能为空",
                            )
                        ]
                    ),
                )
            digest = token_fingerprint(token_str)
            row = db.scalar(
                select(models.SyncToken).where(
                    models.SyncToken.user_id == user_id,
                    models.SyncToken.token_hash == digest,
                )
            )
            if row is None:
                raise ApiError(
                    "VALIDATION_ERROR",
                    422,
                    "令牌无效或不属于当前登录账号，请核对后重新粘贴",
                    ErrorDetails(
                        fields=[
                            FieldError(
                                field="plain_token",
                                row_id=None,
                                code="TOKEN_INVALID",
                                message="无效的设备令牌",
                            )
                        ]
                    ),
                )
            if row.revoked_at is not None:
                raise ApiError(
                    "VALIDATION_ERROR",
                    422,
                    "该设备令牌已被撤销，请重新生成新令牌后再绑定",
                    ErrorDetails(
                        fields=[
                            FieldError(
                                field="plain_token",
                                row_id=None,
                                code="TOKEN_REVOKED",
                                message="该设备令牌已被撤销",
                            )
                        ]
                    ),
                )
            if row.expires_at is not None and as_utc(row.expires_at) <= utcnow():
                raise ApiError(
                    "VALIDATION_ERROR",
                    422,
                    "该设备令牌已过期，请重新生成新令牌后再绑定",
                    ErrorDetails(
                        fields=[
                            FieldError(
                                field="plain_token",
                                row_id=None,
                                code="TOKEN_EXPIRED",
                                message="该设备令牌已过期",
                            )
                        ]
                    ),
                )
            created_token_prefix = row.token_prefix

        # 尽量同步写入操作系统凭据管理器（失败时不阻塞环境变量启动）
        try:
            import keyring  # noqa: PLC0415

            keyring.set_password("multi-bill-ledger-sync-agent", "sync_bearer_token", token_str)
        except Exception:
            logger.debug("跳过写入 keyring，将通过进程受控环境变量启动本地助手")

        if not spawn_process:
            return {
                "available": True,
                "running": False,
                "pid": None,
                "token_prefix": created_token_prefix,
                "started_at": None,
                "log_tail": [],
                "message": "令牌校验与凭据写入成功",
            }

        with self._lock:
            self._stop_unlocked()
            LOCAL_DATA_DIR.mkdir(parents=True, exist_ok=True)
            self._log_fh = open(_LOG_FILE, "wb")

            env = os.environ.copy()
            env["MBL_SYNC_TOKEN"] = token_str
            env["MBL_BACKEND_URL"] = backend_url.rstrip("/")
            env["PYTHONUNBUFFERED"] = "1"
            existing_pp = env.get("PYTHONPATH", "").strip()
            env["PYTHONPATH"] = (
                f"{_AGENT_DIR}{os.pathsep}{existing_pp}" if existing_pp else str(_AGENT_DIR)
            )

            creationflags = 0
            if os.name == "nt":
                creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

            self._proc = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "bill_sync_agent.main",
                    "--backend-url",
                    backend_url.rstrip("/"),
                    "--daemon",
                ],
                cwd=str(_AGENT_DIR),
                env=env,
                stdout=self._log_fh,
                stderr=subprocess.STDOUT,
                creationflags=creationflags,
            )
            self._owner_user_id = user_id
            self._token_prefix = created_token_prefix
            self._started_at = utcnow()
            pid = self._proc.pid
            try:
                _PID_FILE.write_text(str(pid), encoding="utf-8")
            except OSError:
                pass

        # 短暂等待确认进程没有秒退
        time.sleep(0.8)
        with self._lock:
            if not self._is_running_unlocked():
                self._close_log_unlocked()
                if newly_created_token_id is not None:
                    row = db.get(models.SyncToken, newly_created_token_id)
                    if row is not None and row.revoked_at is None:
                        row.revoked_at = utcnow()
                        db.commit()
                err_tail = ""
                if _LOG_FILE.is_file():
                    err_tail = _LOG_FILE.read_text(encoding="utf-8", errors="replace")[-300:]
                raise ApiError(
                    "LOCAL_AGENT_START_FAILED",
                    500,
                    f"本机桌面助手启动失败，请检查 agent 依赖：{err_tail}",
                    ErrorDetails(),
                )

        st = self.status(settings, user_id)
        st["message"] = f"本机桌面助手已自动绑定（{created_token_prefix}...）并在后台启动（PID {pid}）"
        return st

    def stop(self, settings: Settings, user_id: str) -> dict[str, Any]:
        if settings.is_production:
            raise ApiError("LOCAL_AGENT_DISABLED", 403, "生产环境不支持该操作", ErrorDetails())
        with self._lock:
            if self._owner_user_id in (None, user_id):
                self._stop_unlocked()
        st = self.status(settings, user_id)
        st["message"] = "本机桌面助手已停止"
        return st


local_agent_manager = LocalAgentManager()
atexit.register(local_agent_manager._stop_unlocked)
