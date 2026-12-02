"""支付宝网页版月度账单自动导出采集器（Playwright 有头持久化浏览器）。

核心流程（人机协同，绝不绕过验证码/风控）：
1. 使用持久化 Chromium Profile（browser_profile_dir）打开支付宝账单中心；
2. 若检测到跳转到了登录页（auth.alipay.com），回调 on_waiting_login() 通知用户扫码登录并等待；
3. 登录成功后，自动定位目标月份并点击下载 CSV/ZIP 账单；
4. 通过 page.expect_download() 拦截下载文件，若是 ZIP 自动解压出 CSV 后返回。
"""

from __future__ import annotations

import calendar
import logging
import time
from datetime import datetime
from pathlib import Path
from typing import Callable

from ..utils.archive import extract_bill_files
from .base import CollectResult

logger = logging.getLogger("bill_sync_agent.alipay_playwright")

ALIPAY_BILL_URL = "https://mbillexprod.alipay.com/enterprise/fundAccountDetail.htm"
ALIPAY_PERSONAL_BILL_URL = "https://consumeprod.alipay.com/record/standard.htm"
_LOGIN_HOST_MARKERS = ("auth.alipay.com", "login.alipay.com", "authcenter")


def previous_month(now: datetime | None = None) -> str:
    ref = now or datetime.now()
    if ref.month == 1:
        return f"{ref.year - 1:04d}-12"
    return f"{ref.year:04d}-{ref.month - 1:02d}"


def month_date_range(target_month: str) -> tuple[str, str]:
    year_str, month_str = target_month.split("-")
    year, month = int(year_str), int(month_str)
    last_day = calendar.monthrange(year, month)[1]
    return f"{year:04d}.{month:02d}.01", f"{year:04d}.{month:02d}.{last_day:02d}"


class AlipayPlaywrightCollector:
    def __init__(
        self,
        *,
        profile_dir: Path,
        download_dir: Path,
        login_timeout_seconds: int = 180,
    ) -> None:
        self._profile_dir = profile_dir
        self._download_dir = download_dir
        self._login_timeout = login_timeout_seconds

    def _is_login_url(self, url: str) -> bool:
        lower = (url or "").lower()
        return any(marker in lower for marker in _LOGIN_HOST_MARKERS)

    def collect(
        self,
        *,
        target_month: str | None = None,
        on_waiting_login: Callable[[str], None] | None = None,
    ) -> CollectResult:
        month = target_month or previous_month()
        start_str, end_str = month_date_range(month)

        try:
            from playwright.sync_api import TimeoutError as PwTimeout  # noqa: PLC0415
            from playwright.sync_api import sync_playwright  # noqa: PLC0415
        except ImportError:
            return CollectResult(
                source="alipay",
                target_month=month,
                error_code="PLAYWRIGHT_NOT_INSTALLED",
                error_message="未安装 playwright，请执行 pip install playwright && playwright install chromium",
            )

        self._profile_dir.mkdir(parents=True, exist_ok=True)
        run_download_dir = self._download_dir / f"alipay_{month}_{int(time.time())}"
        run_download_dir.mkdir(parents=True, exist_ok=True)

        downloaded_files: list[Path] = []
        try:
            with sync_playwright() as p:
                launch_kwargs = dict(
                    user_data_dir=str(self._profile_dir),
                    headless=False,
                    accept_downloads=True,
                    downloads_path=str(run_download_dir),
                    viewport={"width": 1280, "height": 860},
                )
                context = None
                last_launch_err: Exception | None = None
                for channel in (None, "msedge", "chrome"):
                    try:
                        opts = dict(launch_kwargs)
                        if channel is not None:
                            opts["channel"] = channel
                        context = p.chromium.launch_persistent_context(**opts)
                        if channel is not None:
                            logger.info("已使用本机浏览器 channel=%s 启动支付宝采集窗口", channel)
                        break
                    except Exception as exc:
                        last_launch_err = exc
                        continue
                if context is None:
                    raise last_launch_err or RuntimeError("无法启动 Chromium/Edge/Chrome 浏览器")
                try:
                    page = context.pages[0] if context.pages else context.new_page()
                    page.goto(ALIPAY_PERSONAL_BILL_URL, wait_until="domcontentloaded", timeout=30000)

                    # 若跳转至登录页，等待用户本人扫码登录
                    if self._is_login_url(page.url):
                        msg = f"请在弹出的浏览器窗口中扫码登录支付宝，登录成功后将自动导出 {month} 账单"
                        logger.info(msg)
                        if on_waiting_login is not None:
                            on_waiting_login(msg)
                        deadline = time.monotonic() + self._login_timeout
                        while self._is_login_url(page.url):
                            if time.monotonic() >= deadline:
                                return CollectResult(
                                    source="alipay",
                                    target_month=month,
                                    error_code="ALIPAY_LOGIN_TIMEOUT",
                                    error_message="等待支付宝扫码登录超时，请重试同步",
                                )
                            page.wait_for_timeout(1000)

                    # 确保停留在标准账单页
                    if "consumeprod.alipay.com" not in page.url:
                        page.goto(ALIPAY_PERSONAL_BILL_URL, wait_until="domcontentloaded", timeout=30000)
                    page.wait_for_timeout(1500)

                    # 尝试填写起止日期并点击搜索（兼容页面改版：找不到输入框时不强崩，允许用户在窗口协助点下载）
                    try:
                        begin_input = page.locator("#beginDate, input[name='beginDate']").first
                        end_input = page.locator("#endDate, input[name='endDate']").first
                        if begin_input.count() > 0 and end_input.count() > 0:
                            begin_input.fill(start_str)
                            end_input.fill(end_str)
                            search_btn = page.locator(
                                "#J-set-query-form, button:has-text('搜索'), a:has-text('搜索')"
                            ).first
                            if search_btn.count() > 0:
                                search_btn.click()
                                page.wait_for_timeout(2000)
                    except Exception as exc:
                        logger.warning("自动填写支付宝日期范围未命中标准选择器: %s", exc)

                    # 监听下载事件并尝试点击「下载查询结果 / Excel / CSV」
                    download_btn = page.locator(
                        "a:has-text('下载查询结果'), a:has-text('Excel'), a:has-text('CSV'), a:has-text('下载账单')"
                    ).first

                    with page.expect_download(timeout=self._login_timeout * 1000) as dl_info:
                        if download_btn.count() > 0:
                            download_btn.click()
                        else:
                            if on_waiting_login is not None:
                                on_waiting_login(
                                    f"支付宝页面结构已更新，请在窗口中手动点击下载 {month} 账单（程序会自动接管入账）"
                                )
                    download = dl_info.value
                    saved_path = run_download_dir / (
                        download.suggested_filename or f"alipay_{month}.csv"
                    )
                    download.save_as(str(saved_path))
                    downloaded_files = extract_bill_files(saved_path, run_download_dir)
                finally:
                    context.close()
        except PwTimeout:
            return CollectResult(
                source="alipay",
                target_month=month,
                error_code="ALIPAY_DOWNLOAD_TIMEOUT",
                error_message="等待支付宝账单下载超时，请确认已完成二次验证或重试",
            )
        except Exception as exc:
            logger.exception("支付宝自动导出失败")
            return CollectResult(
                source="alipay",
                target_month=month,
                error_code="ALIPAY_EXPORT_FAILED",
                error_message=f"支付宝自动导出异常：{exc}",
            )

        if not downloaded_files:
            return CollectResult(
                source="alipay",
                target_month=month,
                error_code="ALIPAY_EMPTY_ARCHIVE",
                error_message="下载的账单文件中未找到有效的 CSV 或 XLSX 文件",
            )
        return CollectResult(
            source="alipay",
            files=downloaded_files,
            target_month=month,
        )
