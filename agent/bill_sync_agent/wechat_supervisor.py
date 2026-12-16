"""Bound interactive Windows collection to one disposable process per requested job."""

from __future__ import annotations

import json
import os
import queue
import re
import subprocess
import sys
import sysconfig
import threading
import time
from pathlib import Path
from typing import Callable

from .collectors.base import CollectResult

INIT = "正在检查 Windows 桌面并初始化微信采集组件…"
WINDOW = "正在查找已登录的电脑版微信窗口…"
OCR = "正在初始化微信账单识别组件…"
SEARCH = "正在搜索「微信支付」服务号…"
FOREGROUND = "请在 60 秒内点击任务栏的微信图标，打开「微信支付」聊天。助手确认后会自动继续，无需再次提交。"
OPEN_CHAT = "请在电脑微信打开「微信支付」聊天窗口，助手会自动继续。"
CHECK_BILL = "已打开「微信支付」，正在核对账单流水文件的账期…"
FIND_DETAIL = "已看到文件卡片，正在定位下方的「查看详情」…"
HISTORY = "当前画面未能确认所选账期，正在查找其他账单卡片…"
FILTER_MONTH = "正在本机核对文件日期，仅提取所选月份的交易…"
UPLOAD = "已保存微信账单，正在上传归账…"
STAGES = {
    INIT, WINDOW, OCR, SEARCH, FOREGROUND, OPEN_CHAT, CHECK_BILL, UPLOAD,
    "正在定位 PC 微信「微信支付」账单流水文件卡片…",
    "请将电脑版微信切到前台，助手确认窗口后继续。",
    FIND_DETAIL, HISTORY, FILTER_MONTH,
    "已定位「账单流水文件 → 查看详情」，正在点击下载…",
    "正在自动保存微信账单 XLSX 文件…",
}
_LIMITS = {INIT: 45.0, WINDOW: 30.0, OCR: 45.0, SEARCH: 45.0, OPEN_CHAT: 75.0, FOREGROUND: 75.0}
_TIMEOUT_CODES = {
    FOREGROUND: ("WECHAT_FOREGROUND_TIMEOUT", "等待微信切到前台超时。点击获取后请切回微信支付会话。"),
    OPEN_CHAT: ("WECHAT_PAY_CHAT_NOT_FOUND", "未能确认微信支付会话。请从微信聊天列表打开「微信支付」后重试。"),
    SEARCH: ("WECHAT_SEARCH_TIMEOUT", "查找微信支付会话超时。请先在电脑版微信打开「微信支付」再重试。"),
    INIT: ("WECHAT_INIT_TIMEOUT", "微信采集组件初始化超时。请保持 Windows 已解锁后重试。"),
    WINDOW: ("WECHAT_WINDOW_TIMEOUT", "查找电脑版微信窗口超时。打开并登录微信、保持窗口可见后重试。"),
    OCR: ("WECHAT_OCR_INIT_TIMEOUT", "微信账单识别组件初始化超时。请重试，或使用文件导入。"),
}
_PREFIX = "GUIZHANG_WECHAT "
_ALLOWED_ENV = {
    "SYSTEMROOT", "WINDIR", "COMSPEC", "PATH", "PATHEXT", "TEMP", "TMP",
    "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA",
    "HOMEDRIVE", "HOMEPATH", "PROGRAMFILES", "PROGRAMFILES(X86)",
    "PROCESSOR_ARCHITECTURE",
}


def _error(month: str, code: str, message: str) -> CollectResult:
    return CollectResult(source="wechat", target_month=month, error_code=code, error_message=message)


def _worker_command(month: str, destination: Path) -> list[str]:
    # Run the real interpreter, not the Windows venv shim. This makes kill/wait
    # refer to the process actually touching UIA, not just a Windows launch stub.
    bootstrap = (
        "import runpy,site,sys; "
        "site.addsitedir(sys.argv.pop(1)); sys.path.insert(0,sys.argv.pop(1)); "
        "runpy.run_module('bill_sync_agent.wechat_worker',run_name='__main__')"
    )
    return [
        sys._base_executable, "-I", "-S", "-B", "-u", "-X", "utf8", "-c", bootstrap,
        sysconfig.get_path("purelib"), str(Path(__file__).resolve().parents[1]),
        month, str(destination),
    ]


def _finish(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.kill()
    proc.wait(timeout=3)
    if proc.stdin:
        proc.stdin.close()
    if proc.stdout:
        proc.stdout.close()


def _spawn_worker(command: list[str]) -> subprocess.Popen:
    return subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        encoding="utf-8", errors="replace",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        env={k: v for k, v in os.environ.items() if k.upper() in _ALLOWED_ENV},
    )


def _read_events(proc: subprocess.Popen) -> tuple[queue.SimpleQueue, threading.Thread]:
    events: queue.SimpleQueue[dict | None] = queue.SimpleQueue()

    def reader() -> None:
        try:
            for line in iter(proc.stdout.readline, ""):
                if not line.startswith(_PREFIX) or len(line) > 4096:
                    continue
                try:
                    obj = json.loads(line[len(_PREFIX):])
                except ValueError:
                    continue
                if isinstance(obj, dict):
                    events.put(obj)
        finally:
            events.put(None)

    thread = threading.Thread(target=reader, name="wechat-worker-output", daemon=True)
    thread.start()
    return events, thread


def check_wechat_native(timeout: float = 65) -> str | None:
    # Deliberately use the same staged interpreter, cwd, env and stdio as collection.
    cmd = _worker_command("2026-11", Path.cwd())
    cmd[-2:] = ["--check-native"]
    try:
        proc = _spawn_worker(cmd)
    except OSError:
        return "WECHAT_COLLECTOR_FAILED"
    events, thread = _read_events(proc)
    deadline = time.monotonic() + timeout
    phase = INIT
    try:
        while (remaining := deadline - time.monotonic()) > 0:
            try:
                item = events.get(timeout=remaining)
            except queue.Empty:
                break
            if item is None:
                return "WECHAT_NATIVE_CHECK_FAILED"
            if item.get("stage") == OCR:
                phase = OCR
            if item.get("error") in {"WECHAT_NATIVE_CHECK_FAILED", "WECHAT_NATIVE_OCR_CHECK_FAILED"}:
                return item["error"]
            if item.get("native_ok") is True:
                proc.stdin.close()
                try:
                    stopped = proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    return "WECHAT_PARENT_GUARD_EXIT_FAILED"
                return None if stopped == 0 else "WECHAT_PARENT_GUARD_EXIT_FAILED"
        return _TIMEOUT_CODES[phase][0]
    finally:
        _finish(proc)
        thread.join(timeout=1)


def collect_wechat_bounded(
    month: str, destination: Path, *, status: Callable[[str], None],
    cancelled: Callable[[], bool], total_seconds: float = 210,
    phase_limits: dict[str, float] | None = None, command: list[str] | None = None,
) -> CollectResult:
    phase_limits = _LIMITS if phase_limits is None else phase_limits
    started = time.monotonic()
    deadline = started + total_seconds
    stage, stage_deadline = INIT, started + phase_limits.get(INIT, total_seconds)
    status(INIT)
    try:
        proc = _spawn_worker(command if command is not None else _worker_command(month, destination))
    except OSError:
        return _error(month, "WECHAT_COLLECTOR_FAILED", "无法启动本机微信采集组件。请重新运行 start_all.bat。")
    events, thread = _read_events(proc)
    try:
        while True:
            if cancelled():
                return _error(month, "WECHAT_COLLECT_CANCELLED", "本机助手已经停止，本次微信采集已取消。")
            time_left = min(deadline, stage_deadline) - time.monotonic()
            if time_left <= 0:
                code, message = _TIMEOUT_CODES.get(stage, (
                    "WECHAT_COLLECT_TIMEOUT", "微信账单采集超时。保持微信窗口可见后重试，或使用文件导入。",
                ))
                return _error(month, code, message)
            try:
                item = events.get(timeout=min(time_left, 0.15))
            except queue.Empty:
                continue
            if item is None:
                break
            if (msg := item.get("stage")) and isinstance(msg, str) and msg in STAGES:
                if msg != stage:
                    stage = msg
                    stage_deadline = time.monotonic() + phase_limits[msg] if msg in phase_limits else deadline
                    status(msg)
                continue
            if (code := item.get("error")) and isinstance(code, str) and re.fullmatch(r"[A-Z_]{3,64}", code):
                message = item.get("message")
                return _error(month, code, message if isinstance(message, str) else "微信采集未完成。")
            if isinstance(item.get("file"), str):
                p = (destination / item["file"]).resolve()
                if p.parent == destination.resolve() and p.suffix.lower() in {".csv", ".xlsx", ".zip"} and p.is_file():
                    return CollectResult(source="wechat", target_month=month, files=[p])
                break
        return _error(month, "WECHAT_COLLECTOR_FAILED", "微信采集组件异常退出，未上传文件。请重试或使用文件导入。")
    finally:
        _finish(proc)
        thread.join(timeout=1)
