"""网页只启动本机按需采集助手，不开启常驻目录监控、定时采集或写入凭据管理器。"""

from __future__ import annotations

import atexit
import hashlib
import importlib.util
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

_AGENT_DIR = REPO_ROOT / "agent"
_MANIFEST = _AGENT_DIR / "requirements-direct.txt"
_REQUIRED_AGENT_MODULES = ("httpx", "playwright", "pyzipper")
_WINDOWS_AGENT_MODULES = ("uiautomation", "comtypes", "PIL", "rapidocr_onnxruntime", "openpyxl")


def _missing_agent_deps() -> list[str]:
    modules = _REQUIRED_AGENT_MODULES + (_WINDOWS_AGENT_MODULES if os.name == "nt" else ())
    return [mod for mod in modules if importlib.util.find_spec(mod) is None]


def _desktop_checks() -> tuple[bool, bool]:
    # 非桌面部署不需要安装 agent 包。本机预检和采集器共用一份检查，不开启任何支付页面。
    spec = importlib.util.spec_from_file_location(
        "_ledger_desktop", _AGENT_DIR / "bill_sync_agent" / "desktop.py",
    )
    if spec is None or spec.loader is None:
        return False, False
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.windows_desktop_ready(), module.browser_ready()


def _agent_env(user_id: str, backend_url: str, token: str) -> dict[str, str]:
    # 只传 Windows 启动所需环境。数据库密钥、支付服务配置、其他账号的浏览器档案不共享。
    allowed = {
        "SYSTEMROOT", "WINDIR", "COMSPEC", "PATH", "PATHEXT", "TEMP", "TMP",
        "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "HOMEDRIVE",
        "HOMEPATH", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROCESSOR_ARCHITECTURE",
        "PLAYWRIGHT_BROWSERS_PATH",
    }
    root = Path(os.environ.get("MBL_WEB_AGENT_ROOT") or LOCAL_DATA_DIR / "desktop")
    folder = root / hashlib.sha256(user_id.encode()).hexdigest()[:24]
    return {k: v for k, v in os.environ.items() if k.upper() in allowed} | {
        "MBL_SYNC_TOKEN": token, "MBL_BACKEND_URL": backend_url, "MBL_WEB_URL": backend_url,
        "MBL_AGENT_DATA_DIR": str(folder), "MBL_INBOX_DIR": str(folder / "inbox"),
        "PYTHONUTF8": "1", "PYTHONNOUSERSITE": "1", "PYTHONUNBUFFERED": "1",
    }


class LocalAgentManager:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._owner_user_id: str | None = None
        self._token_prefix: str | None = None
        self._started_at: datetime | None = None

    def _is_running_unlocked(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def _stop_unlocked(self) -> None:
        # 仅操作当前实例实际创建的子进程；不依赖可能已被系统复用的 PID 文件。
        if self._proc is not None:
            if self._proc.stdin:
                self._proc.stdin.close()
            try:
                self._proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._proc.terminate()
                self._proc.wait(timeout=5)
        self._proc = None
        self._owner_user_id = None
        self._token_prefix = None
        self._started_at = None

    def status(self, settings: Settings, user_id: str) -> dict[str, Any]:
        available = not settings.is_production and _MANIFEST.is_file() and (
            _AGENT_DIR / "bill_sync_agent" / "desktop.py"
        ).is_file()
        desktop, browser = _desktop_checks() if available else (False, False)
        with self._lock:
            running = self._is_running_unlocked() and self._owner_user_id == user_id
            pid = self._proc.pid if running and self._proc is not None else None
            prefix = self._token_prefix if running else None
            started_at = self._started_at if running else None
        return {
            "available": available,
            "desktop_ready": desktop, "browser_ready": browser,
            "running": running, "pid": pid, "token_prefix": prefix, "started_at": started_at,
            "missing_deps": _missing_agent_deps() if available else [],
            "log_tail": [],
            "message": None if desktop else "请在本机解锁 Windows 桌面，并从 start_all.bat 启动归账。",
        }

    def install_deps(self, settings: Settings, user_id: str) -> dict[str, Any]:
        if settings.is_production or sys.prefix == sys.base_prefix:
            raise ApiError("LOCAL_AGENT_DISABLED", 403, "只允许在项目虚拟环境内安装，请双击 start_all.bat。")
        if not _MANIFEST.is_file():
            raise ApiError("AGENT_NOT_FOUND", 422, "缺少 agent/requirements-direct.txt，请获取完整项目。")
        if not _desktop_checks()[0]:
            raise ApiError("LOCAL_AGENT_DESKTOP_UNAVAILABLE", 422, "请先解锁本机 Windows 桌面。")
        try:
            subprocess.run(
                [sys.executable, "-I", "-m", "pip", "--disable-pip-version-check", "install", "-r", str(_MANIFEST)],
                cwd=_AGENT_DIR, check=True, timeout=300, capture_output=True,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise ApiError("LOCAL_AGENT_INSTALL_FAILED", 500, "依赖安装未完成，请检查网络后重启 start_all.bat。") from exc
        importlib.invalidate_caches()
        st = self.status(settings, user_id)
        if st["missing_deps"]:
            raise ApiError("LOCAL_AGENT_DEPS_MISSING", 422, "依赖不完整，请使用 start_all.bat 重新安装。")
        st["message"] = "桌面直采依赖已就绪"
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
            raise ApiError("LOCAL_AGENT_DISABLED", 403, "生产环境不能启动访客电脑上的助手。")
        if not _MANIFEST.is_file():
            raise ApiError("AGENT_NOT_FOUND", 422, "未找到本地助手代码，请使用完整项目。")
        if spawn_process:
            if missing := _missing_agent_deps():
                raise ApiError(
                    "LOCAL_AGENT_DEPS_MISSING", 422,
                    f"缺少直采依赖：{', '.join(missing)}。请在同步页安装或重新运行 start_all.bat。",
                )
            if not _desktop_checks()[0]:
                raise ApiError("LOCAL_AGENT_DESKTOP_UNAVAILABLE", 422, "请在已解锁的本机 Windows 桌面启动归账。")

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

        if not spawn_process:
            return {
                "available": True, "running": False, "pid": None, "token_prefix": created_token_prefix,
                "started_at": None, "log_tail": [], "message": "令牌校验成功",
            }

        with self._lock:
            self._stop_unlocked()
            try:
                self._proc = subprocess.Popen(
                    [sys.executable, "-m", "bill_sync_agent.main", "--daemon", "--requested-only"],
                    cwd=_AGENT_DIR,
                    env=_agent_env(user_id, backend_url.rstrip("/"), token_str),
                    stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except OSError:
                self._proc = None
            if self._proc is not None:
                time.sleep(0.8)
            if not self._is_running_unlocked():
                self._stop_unlocked()
                if newly_created_token_id is not None:
                    row = db.get(models.SyncToken, newly_created_token_id)
                    if row is not None and row.revoked_at is None:
                        row.revoked_at = utcnow()
                        db.commit()
                raise ApiError("LOCAL_AGENT_START_FAILED", 500, "助手启动失败，请检查桌面会话和依赖后重试。")
            self._owner_user_id = user_id
            self._token_prefix = created_token_prefix
            self._started_at = utcnow()
        st = self.status(settings, user_id)
        st["message"] = "本机助手已启动，仅处理网页发起的任务"
        return st

    def stop(self, settings: Settings, user_id: str) -> dict[str, Any]:
        if settings.is_production:
            raise ApiError("LOCAL_AGENT_DISABLED", 403, "生产环境不支持该操作。")
        with self._lock:
            if self._owner_user_id in (None, user_id):
                self._stop_unlocked()
        st = self.status(settings, user_id)
        st["message"] = "本机桌面助手已停止"
        return st


local_agent_manager = LocalAgentManager()
atexit.register(local_agent_manager._stop_unlocked)
