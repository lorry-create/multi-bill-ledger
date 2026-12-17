"""本地 Agent 配置加载与目录初始化。"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path


def default_data_dir() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share")
    return base / "MultiBillSyncAgent"


def default_inbox_dir() -> Path:
    return Path.home() / "Documents" / "MultiBillInbox"


@dataclass(frozen=True)
class AgentConfig:
    backend_url: str
    data_dir: Path
    inbox_dir: Path
    browser_profile_dir: Path
    download_dir: Path
    cache_db_path: Path
    heartbeat_interval_seconds: int = 5
    wechat_poll_seconds: int = 300
    alipay_login_timeout_seconds: int = 180
    web_url: str = "http://127.0.0.1:5173"

    def ensure_dirs(self) -> None:
        for path in (
            self.data_dir,
            self.inbox_dir,
            self.browser_profile_dir,
            self.download_dir,
        ):
            path.mkdir(parents=True, exist_ok=True)


def _config_file(data_dir: Path) -> Path:
    return data_dir / "config.json"


def save_backend_url(backend_url: str, data_dir: Path | None = None) -> None:
    root = data_dir or default_data_dir()
    root.mkdir(parents=True, exist_ok=True)
    cfg_path = _config_file(root)
    payload: dict[str, object] = {}
    if cfg_path.exists():
        try:
            payload = json.loads(cfg_path.read_text(encoding="utf-8"))
        except Exception:
            payload = {}
    payload["backend_url"] = backend_url.rstrip("/")
    cfg_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def load_config(
    *,
    backend_url: str | None = None,
    data_dir: Path | None = None,
) -> AgentConfig:
    root = data_dir or Path(os.environ.get("MBL_AGENT_DATA_DIR") or default_data_dir())
    saved: dict[str, object] = {}
    cfg_path = _config_file(root)
    if cfg_path.exists():
        try:
            saved = json.loads(cfg_path.read_text(encoding="utf-8"))
        except Exception:
            saved = {}

    resolved_backend = (
        backend_url
        or os.environ.get("MBL_BACKEND_URL")
        or str(saved.get("backend_url") or "http://127.0.0.1:8000")
    ).rstrip("/")
    resolved_web = (
        os.environ.get("MBL_WEB_URL")
        or str(saved.get("web_url") or "http://127.0.0.1:5173")
    ).rstrip("/")
    inbox = Path(os.environ.get("MBL_INBOX_DIR") or default_inbox_dir())

    cfg = AgentConfig(
        backend_url=resolved_backend,
        data_dir=root,
        inbox_dir=inbox,
        browser_profile_dir=root / "chromium_profile",
        download_dir=root / "downloads",
        cache_db_path=root / "agent_state.db",
        heartbeat_interval_seconds=int(os.environ.get("MBL_HEARTBEAT_SECONDS", "5")),
        wechat_poll_seconds=int(os.environ.get("MBL_WECHAT_POLL_SECONDS", "300")),
        alipay_login_timeout_seconds=int(
            os.environ.get("MBL_ALIPAY_LOGIN_TIMEOUT", "180")
        ),
        web_url=resolved_web,
    )
    cfg.ensure_dirs()
    return cfg
