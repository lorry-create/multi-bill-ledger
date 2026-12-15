"""Watch an owned parent's input pipe without blocking unrelated Windows library imports."""

from __future__ import annotations

import os
import sys
import threading
import time
from typing import Callable


def _wait_for_parent_input() -> None:
    if sys.platform != "win32":
        # Original POSIX behavior: parent EOF or one control byte ends the helper.
        os.read(0, 1)
        return

    import ctypes
    import msvcrt
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    peek = kernel32.PeekNamedPipe
    peek.argtypes = [
        wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(wintypes.DWORD),
    ]
    peek.restype = wintypes.BOOL
    handle = msvcrt.get_osfhandle(0)
    if handle == -1:
        return
    unread = wintypes.DWORD()
    # A blocking CRT read on inherited stdin caused RapidOCR's native import to
    # hang in this process. Peek keeps EOF detection without holding that lock.
    while peek(handle, None, 0, None, ctypes.byref(unread), None):
        if unread.value:
            return
        time.sleep(0.15)
    # Closed/broken pipe or an invalid/non-pipe handle. Managed workers are only
    # started with PIPE; fail closed if a parent did not provide one.


def start_parent_guard(on_exit: Callable[[], None]) -> threading.Thread:
    def watch() -> None:
        try:
            _wait_for_parent_input()
        except (OSError, ValueError):
            pass
        finally:
            on_exit()

    thread = threading.Thread(target=watch, name="owned-parent-guard", daemon=True)
    thread.start()
    return thread
