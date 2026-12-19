"""支付宝网页版月度账单自动导出采集器（Playwright 有头持久化浏览器）。

核心流程（人机协同，绝不绕过验证码/风控）：
1. 使用持久化 Chromium Profile（browser_profile_dir）打开支付宝账单中心；
2. 若检测到跳转到了登录页（auth.alipay.com），回调 on_waiting_login() 通知用户扫码登录并等待；
3. 登录成功后，自动定位目标月份并点击下载 CSV/ZIP 账单；
4. 通过 page.expect_download() 拦截下载文件，若是 ZIP 自动解压出 CSV 后返回。
"""

from __future__ import annotations

import logging
import re
import time
from datetime import date, datetime
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, urlsplit

from ..desktop import browser_desktop_ready, system_browsers
from ..utils.archive import extract_bill_files
from .base import CollectResult
from .statement_calendar import CALENDAR_PANEL
from .statement_period import CST as _CST, month_bounds

logger = logging.getLogger("bill_sync_agent.alipay_playwright")

ALIPAY_BILL_URL = "https://mbillexprod.alipay.com/enterprise/fundAccountDetail.htm"
ALIPAY_PERSONAL_BILL_URL = "https://consumeprod.alipay.com/record/standard.htm"
_LOGIN_HOST_MARKERS = ("auth.alipay.com", "login.alipay.com", "authcenter")
_RECENT_PERIOD = re.compile(r"^(最近一周|最近一个月|最近三个月|近一周|近一个月|近三个月|今天|昨天|本月|上月|上个月|自定义.*|指定时间)$")
_CUSTOM_PERIOD = re.compile(r"^\s*(自\s*定\s*义(?:\s*[时日]\s*[间期](?:段|范围)?)?|指定时间|指定日期|其他时间)\s*$")


def previous_month(now: datetime | None = None) -> str:
    ref = now or datetime.now(_CST)
    if ref.month == 1:
        return f"{ref.year - 1:04d}-12"
    return f"{ref.year:04d}-{ref.month - 1:02d}"


def month_date_range(target_month: str, today: date | None = None, *, end_month: str | None = None) -> tuple[str, str]:
    first, last = month_bounds(target_month, end_month, today)
    return first.strftime("%Y.%m.%d"), last.strftime("%Y.%m.%d")


def _matches_period(href: str | None, start: str, end: str) -> bool:
    params = parse_qs(urlsplit(href or "").query, keep_blank_values=True)
    return all(
        params.get(key) in ([date], [date.replace(".", "-")], [date.replace(".", "/")])
        for key, date in (("beginDate", start), ("endDate", end))
    )


def _on_records_page(page) -> bool:  # noqa: ANN001
    url = urlsplit(page.url)
    return url.scheme == "https" and url.hostname == "consumeprod.alipay.com" and url.path.startswith("/record/")


def _has_verified_period(page, start: str, end: str) -> bool:  # noqa: ANN001
    # 支付宝查询结果里的统计入口携带服务端实际应用的账期。
    if not _on_records_page(page):
        return False
    stats = page.locator("a:visible").filter(has_text=re.compile(r"^\s*统计\s*金额\s*$"))
    return stats.count() == 1 and _matches_period(stats.get_attribute("href", timeout=1500), start, end)


def _choose_custom_period(page) -> bool:  # noqa: ANN001
    # 标准版和商户版分别使用原生下拉框或自绘菜单。只操作明确的日期选项。
    native = page.locator("select:visible").filter(has=page.locator("option").filter(has_text=_CUSTOM_PERIOD))
    if native.count() == 1:
        option = native.locator("option").filter(has_text=_CUSTOM_PERIOD)
        if option.count() == 1:
            native.select_option(index=option.evaluate("el => el.index"), timeout=3000)
            return True
    menu = page.get_by_text(_RECENT_PERIOD).and_(page.locator(":visible"))
    if menu.count() != 1:
        return False
    menu.click(timeout=3000)
    custom = page.get_by_text(_CUSTOM_PERIOD).and_(page.locator(":visible"))
    custom.first.wait_for(state="visible", timeout=3000)
    if custom.count() != 1:
        return False
    custom.click(timeout=3000)
    return True


def _select_calendar_date(page, field, day: str) -> bool | None:  # noqa: ANN001
    from playwright.sync_api import TimeoutError

    target = date.fromisoformat(day.replace(".", "-"))
    month_index = target.year * 12 + target.month - 1
    args = {"target": month_index, "day": target.day, "expected": None}
    field.click(timeout=2500)
    try:
        panel = page.wait_for_function(CALENDAR_PANEL, arg=args, timeout=850)
    except TimeoutError:
        return None

    deadline = time.monotonic() + 15
    while True:
        try:
            current = panel.evaluate("panel => panel.monthIndex")
            if not _on_records_page(page) or time.monotonic() >= deadline or abs(current - month_index) > 36:
                return False
            control = panel.get_property("control")
            try:
                button = control.as_element()
                if button is None:
                    return False
                button.click(timeout=800)
            finally:
                control.dispose()
        finally:
            panel.dispose()
        if current == month_index:
            return True
        args["expected"] = current + (1 if current < month_index else -1)
        panel = page.wait_for_function(CALENDAR_PANEL, arg=args, timeout=850)


def _normalized_date(value: str) -> str:
    return value.strip().replace("-", ".").replace("/", ".")


def _apply_period(page, start: str, end: str) -> None:  # noqa: ANN001
    if not _on_records_page(page) or _has_verified_period(page, start, end):
        return
    begin = page.locator("input:is(#beginDate,[name=beginDate],#J-beginDate,#J-beginTime,[name=startDate]):visible")
    finish = page.locator("input:is(#endDate,[name=endDate],#J-endDate,#J-endTime):visible")
    if not begin.count() or not finish.count():
        if _choose_custom_period(page):
            begin.first.wait_for(state="visible", timeout=5000)
            finish.first.wait_for(state="visible", timeout=5000)

    if begin.count() != 1 or finish.count() != 1:
        return
    fields = ((begin, start), (finish, end))
    current_end = _normalized_date(finish.input_value(timeout=2000))
    if current_end and current_end < start:
        fields = fields[::-1]
    for field, day in fields:
        if _normalized_date(field.input_value(timeout=2000)) == day:
            continue
        value = day.replace(".", "-") if field.get_attribute("type") == "date" else day
        if field.get_attribute("readonly") is None:
            field.fill(value, timeout=5000)
            field.blur(timeout=2000)
        elif (picked := _select_calendar_date(page, field, day)) is None:
            if not _on_records_page(page):
                return
            # Some layouts expose only readonly fields. Use their existing search flow.
            field.evaluate("""(input, value) => {
                input.value = value;
                for (const type of ['input','change']) input.dispatchEvent(new Event(type, {bubbles:true}));
            }""", value)
        elif not picked:
            return
    if any(_normalized_date(field.input_value(timeout=2000)) != day for field, day in fields):
        return
    search = page.locator("#J-set-query-form:visible:not(form)")
    if not search.count():
        search = page.get_by_role("button", name=re.compile(r"^(搜\s*索|查\s*询)$"))
    if search.count() == 1 and _on_records_page(page):
        search.click(timeout=5000)


def _click_verified_download(page, start: str, end: str) -> bool:  # noqa: ANN001
    for frame in page.frames:
        url = urlsplit(frame.url)
        if (
            url.scheme != "https" or url.hostname != "consumeprod.alipay.com"
            or url.path != "/record/download.htm"
            or not _matches_period(frame.url, start, end)
        ):
            continue
        button = frame.get_by_role("button", name="点击下载", exact=True)
        if button.count() == 1 and button.is_visible() and button.is_enabled():
            button.click(timeout=5000)
            return True
    return False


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
        end_month: str | None = None,
        on_waiting_login: Callable[[str], None] | None = None,
    ) -> CollectResult:
        month = target_month or previous_month()
        try:
            start_str, end_str = month_date_range(month, end_month=end_month)
        except ValueError:
            return CollectResult(source="alipay", target_month=month, error_code="SYNC_MONTHS_INVALID")
        period = f"{month} 至 {end_month}" if end_month and end_month != month else month
        if not browser_desktop_ready():
            return CollectResult(
                source="alipay", target_month=month, error_code="NON_INTERACTIVE_SESSION",
                error_message="当前没有可见桌面，请在本机解锁会话后启动归账，在弹出的官方窗口本人扫码。",
            )

        try:
            from playwright.sync_api import TimeoutError as PwTimeout  # noqa: PLC0415
            from playwright.sync_api import sync_playwright  # noqa: PLC0415
        except ImportError:
            return CollectResult(
                source="alipay",
                target_month=month,
                error_code="PLAYWRIGHT_NOT_INSTALLED",
                error_message="请在同步页安装直采依赖，或重新运行 start_all.bat。",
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
                managed = Path(p.chromium.executable_path)
                candidates = ([managed] if managed.is_file() else []) + system_browsers()
                if not candidates:
                    return CollectResult(
                        source="alipay", target_month=month, error_code="ALIPAY_BROWSER_MISSING",
                        error_message="未找到可见浏览器。请安装 Edge/Chrome，或运行 start_all.bat --install-browser。",
                    )
                for executable in candidates:
                    try:
                        context = p.chromium.launch_persistent_context(
                            executable_path=str(executable), **launch_kwargs,
                        )
                        break
                    except Exception as exc:
                        logger.warning("可见浏览器未启动：%s (%s)", executable.name, type(exc).__name__)
                if context is None:
                    return CollectResult(
                        source="alipay", target_month=month, error_code="ALIPAY_BROWSER_LAUNCH_FAILED",
                        error_message="浏览器无法启动，请关闭归账专用支付窗口、解锁桌面后重试，或运行 start_all.bat --install-browser。",
                    )
                try:
                    page = context.pages[0] if context.pages else context.new_page()
                    page.goto(ALIPAY_PERSONAL_BILL_URL, wait_until="domcontentloaded", timeout=30000)

                    # 若跳转至登录页，等待用户本人扫码登录
                    if self._is_login_url(page.url):
                        msg = f"请在弹出的浏览器窗口中扫码登录支付宝，登录成功后将自动导出 {period} 账单"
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
                    if not _on_records_page(page):
                        page.goto(ALIPAY_PERSONAL_BILL_URL, wait_until="domcontentloaded", timeout=30000)
                    page.wait_for_timeout(1500)

                    # 默认页面通常显示最近一周；验证所选日期后才能点击导出。
                    try:
                        _apply_period(page, start_str, end_str)
                    except PwTimeout:
                        logger.info("等待支付宝账期控件超时，将等待用户完成日期查询")
                    for _ in range(5):
                        if _has_verified_period(page, start_str, end_str):
                            break
                        page.wait_for_timeout(400)
                    if not _has_verified_period(page, start_str, end_str):
                        msg = f"请在支付宝交易记录中点「交易时间」→「自定义」，选择 {start_str} 至 {end_str} 后点「搜索」。"
                        if on_waiting_login:
                            on_waiting_login(msg)
                        deadline = time.monotonic() + self._login_timeout
                        while not _has_verified_period(page, start_str, end_str):
                            if time.monotonic() >= deadline:
                                return CollectResult(
                                    source="alipay", target_month=month,
                                    error_code="ALIPAY_PERIOD_NOT_VERIFIED", error_message="未能确认支付宝实际查询账期，未导出账单",
                                )
                            page.wait_for_timeout(800)

                    download_btn = page.locator("a:visible,button:visible").filter(has_text=re.compile(r"^\s*Excel\s*格式\s*$", re.I))
                    download_ready = True
                    try:
                        download_btn.first.wait_for(state="visible", timeout=10000)
                    except PwTimeout:
                        download_ready = False
                    if not _has_verified_period(page, start_str, end_str):
                        return CollectResult(
                            source="alipay", target_month=month,
                            error_code="ALIPAY_PERIOD_NOT_VERIFIED", error_message="下载前交易记录日期已变化，请重新获取账单",
                        )
                    with page.expect_download(timeout=self._login_timeout * 1000) as dl_info:
                        download_ready = download_ready and download_btn.count() == 1
                        if download_ready:
                            download_btn.click(timeout=5000)
                        if on_waiting_login:
                            on_waiting_login(
                                f"已核对 {period} 账期。若支付宝弹出下载验证二维码，请扫码确认。"
                                if download_ready else
                                f"已核对 {period} 账期。若页面有 Excel 格式下载入口，请点击它继续。"
                            )
                        while not dl_info.is_done():
                            if _click_verified_download(page, start_str, end_str):
                                break
                            page.wait_for_timeout(400)
                    download = dl_info.value
                    if download.failure() is not None:
                        return CollectResult(
                            source="alipay", target_month=month, error_code="ALIPAY_DOWNLOAD_INCOMPLETE",
                            error_message="已开始下载，但浏览器未完成保存。请检查浏览器下载记录。",
                        )
                    if not _has_verified_period(page, start_str, end_str):
                        return CollectResult(
                            source="alipay", target_month=month,
                            error_code="ALIPAY_PERIOD_NOT_VERIFIED", error_message="下载时交易记录日期与目标账期不符，请重新获取账单",
                        )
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
            logger.warning("支付宝自动导出失败：%s", type(exc).__name__)
            return CollectResult(
                source="alipay",
                target_month=month,
                error_code="ALIPAY_EXPORT_FAILED",
                error_message="支付宝导出未完成，请确认官方交易记录页可访问、账户允许导出，并在验证后重试。",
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
