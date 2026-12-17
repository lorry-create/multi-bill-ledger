"""使用操作系统凭据管理器（Windows Credential Manager / keyring）安全保存同步令牌。"""

from __future__ import annotations

import os

SERVICE_NAME = "multi-bill-ledger-sync-agent"
TOKEN_ACCOUNT = "sync_bearer_token"


def _try_keyring():
    try:
        import keyring  # noqa: PLC0415

        return keyring
    except ImportError:
        return None


def save_token(token: str) -> None:
    cleaned = token.strip()
    if not cleaned:
        raise ValueError("同步令牌不能为空")
    kr = _try_keyring()
    if kr is None:
        raise RuntimeError("未安装 keyring，请先安装 keyring 或通过环境变量 MBL_SYNC_TOKEN 传入")
    kr.set_password(SERVICE_NAME, TOKEN_ACCOUNT, cleaned)


def load_token() -> str | None:
    env_val = (os.environ.get("MBL_SYNC_TOKEN") or "").strip()
    if env_val:
        return env_val
    kr = _try_keyring()
    if kr is None:
        return None
    try:
        val = kr.get_password(SERVICE_NAME, TOKEN_ACCOUNT)
        return val.strip() if val else None
    except Exception:
        return None


def clear_token() -> None:
    kr = _try_keyring()
    if kr is None:
        return
    try:
        kr.delete_password(SERVICE_NAME, TOKEN_ACCOUNT)
    except Exception:
        pass
