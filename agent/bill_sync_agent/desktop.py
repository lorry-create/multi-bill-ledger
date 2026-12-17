"""Shared, read-only checks for an interactive desktop and local browser binaries."""

from __future__ import annotations

import ctypes
import os
import shutil
import sys
from functools import lru_cache
from pathlib import Path


def windows_desktop_ready() -> bool:
    """Only the unlocked Windows desktop of this process, never a service session."""
    if sys.platform != "win32":
        return False
    try:
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        session = wintypes.DWORD()
        if not kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(session)) or not session.value:
            return False
        user32.OpenInputDesktop.restype = wintypes.HANDLE
        user32.GetThreadDesktop.restype = wintypes.HANDLE
        desktop = user32.OpenInputDesktop(0, False, 0x0001)  # DESKTOP_READOBJECTS
        if not desktop:
            return False
        try:
            def name(handle):
                buf = ctypes.create_unicode_buffer(256)
                size = wintypes.DWORD()
                ok = user32.GetUserObjectInformationW(
                    wintypes.HANDLE(handle), 2, buf, ctypes.sizeof(buf), ctypes.byref(size)
                )
                return buf.value.lower() if ok else ""

            thread = user32.GetThreadDesktop(kernel32.GetCurrentThreadId())
            return bool(thread and name(thread) == name(desktop) == "default")
        finally:
            user32.CloseDesktop(wintypes.HANDLE(desktop))
    except (AttributeError, OSError, ValueError):
        return False


def browser_desktop_ready() -> bool:
    if sys.platform == "win32":
        return windows_desktop_ready()
    if sys.platform.startswith("linux"):
        return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    return sys.platform == "darwin"


def system_browsers() -> list[Path]:
    """Use known installations only; never open an existing browser profile."""
    candidates = []
    if sys.platform == "win32":
        for relative in ("Microsoft/Edge/Application/msedge.exe", "Google/Chrome/Application/chrome.exe",
                         "Chromium/Application/chrome.exe"):
            for name in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
                if root := os.environ.get(name):
                    candidates.append(Path(root) / relative)
    elif sys.platform == "darwin":
        for name in ("Google Chrome", "Microsoft Edge", "Chromium"):
            candidates.append(Path("/Applications") / f"{name}.app/Contents/MacOS/{name}")
    else:
        for name in ("chromium", "chromium-browser", "google-chrome", "microsoft-edge"):
            if executable := shutil.which(name):
                candidates.append(Path(executable))
    return [path for path in dict.fromkeys(candidates) if path.is_file()]


@lru_cache(maxsize=1)
def _managed_path() -> Path:
    # Asking the Playwright driver for its expected binary does not launch the browser.
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        return Path(pw.chromium.executable_path)


def browser_ready() -> bool:
    if system_browsers():
        return True
    try:
        return _managed_path().is_file()
    except Exception:
        return False
