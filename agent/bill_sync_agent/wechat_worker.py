"""The phone/desktop provider UI stays local. The worker receives no sync token."""

from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

from .parent_guard import start_parent_guard
from .wechat_supervisor import FILTER_MONTH, INIT, OCR, STAGES, _PREFIX


def _emit(**event) -> None:
    print(_PREFIX + json.dumps(event, ensure_ascii=False), flush=True)


def _check_native() -> int:
    """Exercise the genuine COM and OCR binaries without touching any real window."""
    start_parent_guard(lambda: os._exit(0))
    try:
        _emit(stage=INIT)
        from PIL import Image, ImageDraw, ImageFont

        from .collectors.wechat_bill_file_downloader import _load_components, run_rapidocr_on_image

        auto, _image_grab, rapid_ocr = _load_components()
        _emit(stage=OCR)
        with auto.UIAutomationInitializerInThread():
            engine = rapid_ocr()
            image = Image.new("RGB", (420, 96), "white")
            ImageDraw.Draw(image).text((12, 8), "2026-11-30", fill="black",
                                       font=ImageFont.load_default(size=38))
            boxes, _, _ = run_rapidocr_on_image(image, engine=engine)
        if not any(re.sub(r"\D", "", box.text) == "20261130" for box in boxes):
            _emit(error="WECHAT_NATIVE_OCR_CHECK_FAILED")
            return 1
        _emit(native_ok=True)
        # Parent must now close stdin so the same guard proves it handles EOF.
        while True:
            time.sleep(0.15)
    except Exception:
        _emit(error="WECHAT_NATIVE_CHECK_FAILED")
        return 1


def main() -> int:
    if sys.argv[1:] == ["--check-native"]:
        return _check_native()
    month, location = sys.argv[1:]
    if not re.fullmatch(r"\d{4}-(?:0[1-9]|1[0-2])", month):
        return 2
    # Parent disappeared. Do not touch a desktop from an orphan.
    start_parent_guard(lambda: os._exit(1))
    try:
        from .collectors.wechat_bill_file_downloader import WeChatBillFileDownloader
        from .collectors.wechat_month import MonthError, prepare_month_file

        def stage(message: str) -> None:
            if message in STAGES:
                _emit(stage=message)

        root = Path(location)
        result = WeChatBillFileDownloader(
            download_dir=root, system_downloads_dir=root, allow_month_extract=True,
        ).download_latest_bill(target_month=month, on_status=stage)
        if result.error_code:
            _emit(error=result.error_code, message=result.error_message)
        elif result.files:
            stage(FILTER_MONTH)
            try:
                selected = prepare_month_file(result.files[0], month)
            except MonthError as exc:
                _emit(error=exc.code)
            except Exception:
                _emit(error="WECHAT_MONTH_READ_FAILED")
            else:
                _emit(file=selected.name)
        return 0
    except Exception:
        # Exceptions from native libraries can include paths or window names.
        _emit(error="WECHAT_COLLECTOR_FAILED", message="微信采集组件异常退出，请重试或使用文件导入。")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
