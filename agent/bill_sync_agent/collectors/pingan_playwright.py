"""Visible, user-authorized download of personal Ping An debit-card statements."""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from threading import Event
from urllib.parse import urlsplit
from zipfile import BadZipFile, ZipFile

from ..desktop import browser_desktop_ready, system_browsers
from .base import CollectResult
from .statement_calendar import CALENDAR_PANEL
from .statement_period import CST as _CST, month_bounds


PINGAN_LOGIN = (
    "https://bank.pingan.com.cn/m/main/index.html?globalPabLanguage=zh_CN"
    "&renderUrl=https%3A%2F%2Febank.pingan.com.cn%2Fuc%2FucMember%2FnewLogin%2Findex.html"
)
_BANK_HOSTS = {"bank.pingan.com.cn", "ebank.pingan.com.cn", "ibank.pingan.com", "bank.pingan.com"}
_EXPORT = re.compile(r"^(?:下载(?:明细|账单|Excel)?|导出(?:明细|账单|Excel)?|Excel下载)$", re.I)
_DATE = r"(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})日?"
_RANGE = re.compile(r"(?:查询区间|查询期间|查询日期|账单范围|流水区间)\s*[:：]?\s*" + _DATE
                    + r"\s*(?:至|到|—|~|～|-)\s*" + _DATE)
_ACCOUNT = re.compile(
    r"(?m)^\s*(?:所选账户|查询账户|账户|账号|卡号|借记卡号)\s*[:：]?\s*"
    r"[^\r\n]{0,45}?(?:尾号\s*[:：]?\s*|[*＊•]{2,}\s*|(?<=卡)[（(])([0-9]{4})(?![0-9])"
)
_WEB_CARD = re.compile(r"平安(?:银行)?(?:储蓄卡|借记卡)[（(]([0-9]{4})[）)]")
_WEB_ROW_DATE = re.compile(r"(?m)^\s*(\d{4}[-/]\d{2}[-/]\d{2})\s+\d{2}:\d{2}(?::\d{2})?")
_MANUAL_DATES = "请在平安网银设置所选账期的起止日期，再点击查询。助手核对后会继续。"

# The deployed web grid places the chosen account above two calendar inputs.
# Read rendered controls and the first date column, without inspecting network
# payloads or retaining other cells in the transaction table.
_WEB_FORM = r"""(query, field) => {
    const visible = el => !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
    const iso = /^\d{4}[-/]\d{2}[-/]\d{2}$/;
    let formWithoutRows = null;
    for (let pane = query.parentElement; pane; pane = pane.parentElement) {
        const inputs = [...pane.querySelectorAll('input')].filter(el => visible(el) && iso.test(el.value.trim()));
        const dates = inputs.map(el => el.value.trim().replaceAll('/', '-'));
        if (dates.length !== 2 || !/日\s*期/.test(pane.innerText) || !/账\s*号\s*[:：]/.test(pane.innerText)) continue;
        const texts = [...pane.querySelectorAll('select')].filter(visible).map(el => el.selectedOptions[0]?.text || '');
        const table = [...pane.querySelectorAll('table, [role=table], [role=grid]')].find(el => visible(el)
            && /交易时间/.test(el.innerText) && /交易金额/.test(el.innerText) && /转入\s*[/／]\s*转出/.test(el.innerText));
        const account = pane.innerText.split('\n').filter(line => line.includes('储蓄卡') || line.includes('借记卡'));
        const rowDates = [...(table?.querySelectorAll('tr, [role=row]') || [])].filter(visible)
            .map(tr => [...tr.querySelectorAll('td, [role=cell], [role=gridcell]')].find(visible)
                ?.innerText.trim().match(/^\d{4}[-/]\d{2}[-/]\d{2}(?!\d)/)?.[0])
            .filter(Boolean).map(value => value.replaceAll('/', '-'));
        const form = {view: {dates, cards: [...texts,...account], rowDates}, inputs};
        if (table) { formWithoutRows = form; break; }
        formWithoutRows ||= form;
    }
    if (!formWithoutRows) return null;
    if (!field) return formWithoutRows.view;
    const tails = new Set(formWithoutRows.view.cards.flatMap(text =>
        [...text.matchAll(/平安(?:银行)?(?:储蓄卡|借记卡)[（(]([0-9]{4})[）)]/g)].map(match => match[1])));
    return tails.size === 1 && tails.has(field.tail) ? formWithoutRows.inputs[field.index] : null;
}"""


_CALENDAR_TRIGGER = r"""input => {
    const field = input.getBoundingClientRect();
    for (let pane = input.parentElement; pane && pane !== document.body; pane = pane.parentElement) {
        const triggers = [...pane.querySelectorAll('button,a,[role=button],[onclick],img,svg,span,i,label')].filter(el => {
            if (el.contains(input) || !el.getClientRects().length) return false;
            const rect = el.getBoundingClientRect();
            if (!rect.width || rect.width > 48 || rect.height > 48 || rect.top >= field.bottom || rect.bottom <= field.top
                || rect.left < field.right - 42 || rect.right > field.right + 42) return false;
            const hint = [el.id, el.getAttribute('class'), el.getAttribute('title'), el.getAttribute('aria-label')].join(' ');
            return /日历|日期|calendar|date/i.test(hint) || el.matches('button,[role=button],img,svg')
                || getComputedStyle(el).cursor === 'pointer';
        });
        const buttons = triggers.filter(el => !triggers.some(parent => parent !== el && parent.contains(el)));
        if (buttons.length) return buttons.length === 1 ? buttons[0] : null;
    }
    return null;
}"""


@dataclass(frozen=True)
class _WebQuery:
    values: tuple[str, str]
    row_dates: tuple[str, ...]

    def matches(self, dates: tuple[date, date]) -> bool:
        first, last = (day.isoformat() for day in dates)
        return self.values == (first, last) and bool(self.row_dates) and all(
            first <= value <= last for value in self.row_dates
        )


def _bank_url(value: str) -> bool:
    try:
        url = urlsplit(value.removeprefix("blob:"))
        return url.scheme == "https" and url.hostname in _BANK_HOSTS and url.port in (None, 443)
    except ValueError:
        return False


def statement_range(month: str, today: date | None = None, *, end_month: str | None = None) -> tuple[date, date]:
    return month_bounds(month, end_month, today)


def verified_statement(text: str, tail: str, dates: tuple[date, date]) -> bool:
    """Require a specific query summary and masked account on the same results view."""
    if "交易明细" not in text or not any(label in text for label in ("交易金额", "发生额", "支出金额")):
        return False
    if set(_ACCOUNT.findall(text)) != {tail}:
        return False
    bounds = set()
    for match in _RANGE.findall(text):
        try:
            bounds.add((date(*map(int, match[:3])), date(*map(int, match[3:]))))
        except ValueError:
            return False
    return bounds == {dates}


async def _apply_query(frame, text: str, tail: str, dates: tuple[date, date]) -> bool:
    """Use only the unambiguous, labeled date fields on an identified card's inquiry page."""
    if "交易明细" not in text or set(_ACCOUNT.findall(text)) != {tail}:
        return False
    start = frame.get_by_label(re.compile(r"^(?:开始|起始)日期$"))
    end = frame.get_by_label(re.compile(r"^(?:结束|终止|截止)日期$"))
    query = frame.get_by_role("button", name="查询", exact=True)
    for control in (start, end, query):
        if await control.count() != 1 or not await control.is_visible() or not await control.is_enabled():
            return False
    if await start.get_attribute("type") != "date" or await end.get_attribute("type") != "date":
        return False
    first, last = (day.isoformat() for day in dates)
    await start.fill(first, timeout=800)
    await end.fill(last, timeout=800)
    if await start.input_value() != first or await end.input_value() != last:
        return False
    await query.click(timeout=800)
    return True


async def _unique_exact(frame, label: str):
    controls = frame.get_by_role("button", name=label, exact=True).or_(
        frame.get_by_role("link", name=label, exact=True)
    )
    visible = [control for control in await controls.all() if await control.is_visible()]
    if not visible:
        visible = [control for control in await frame.get_by_text(label, exact=True).all() if await control.is_visible()]
    return visible[0] if len(visible) == 1 and await visible[0].is_enabled() else None


def _rendered_row_dates(text: str) -> tuple[str, ...]:
    """Fallback for the bank's text-rendered grid, restricted to its statement section."""
    _, marker, result = text.partition("交易时间")
    if not marker or "交易金额" not in result or not re.search(r"转入\s*[/／]\s*转出", result):
        return ()
    table_text = re.split(r"(?m)^\s*下载\s*$", result, maxsplit=1)[0]
    return tuple(day.replace("/", "-") for day in _WEB_ROW_DATE.findall(table_text))


async def _read_web_query(query, tail: str, text: str) -> _WebQuery | None:
    view = await query.evaluate(_WEB_FORM, timeout=700)
    if not view or {number for text in view["cards"] for number in _WEB_CARD.findall(text)} != {tail}:
        return None
    return _WebQuery(
        tuple(view["dates"]), tuple(view["rowDates"]) or _rendered_row_dates(text),
    )


async def _pick_calendar_date(frame, field, target: date, stop: Event) -> bool:
    from playwright.async_api import TimeoutError

    month_index = target.year * 12 + target.month - 1
    args = {"target": month_index, "day": target.day, "expected": None}
    await field.click(timeout=800)
    try:
        panel = await frame.wait_for_function(CALENDAR_PANEL, arg=args, timeout=700)
    except TimeoutError:
        trigger = await field.evaluate_handle(_CALENDAR_TRIGGER)
        try:
            button = trigger.as_element()
            if button is None:
                return False
            await button.click(timeout=800)
        finally:
            await trigger.dispose()
        panel = await frame.wait_for_function(CALENDAR_PANEL, arg=args, timeout=1000)

    deadline = time.monotonic() + 15
    while True:
        try:
            current = await panel.evaluate("panel => panel.monthIndex")
            if stop.is_set() or not _bank_url(frame.url) or time.monotonic() >= deadline or abs(current - month_index) > 36:
                return False
            control = (await panel.get_property("control")).as_element()
            try:
                if control is None:
                    return False
                await control.click(timeout=800)
            finally:
                if control is not None:
                    await control.dispose()
        finally:
            await panel.dispose()
        if current == month_index:
            return True
        args["expected"] = current + (1 if current < month_index else -1)
        panel = await frame.wait_for_function(CALENDAR_PANEL, arg=args, timeout=850)


async def _set_custom_range(frame, query, tail: str, web: _WebQuery, dates: tuple[date, date], stop: Event) -> bool:
    order = (1, 0) if web.values[1] < dates[0].isoformat() else (0, 1)
    for index in order:
        if stop.is_set():
            return False
        handle = await query.evaluate_handle(_WEB_FORM, {"tail": tail, "index": index}, timeout=700)
        try:
            field = handle.as_element()
            if field is None:
                return False
            target = dates[index].isoformat()
            existing = (await field.input_value(timeout=800)).strip()
            if existing.replace("/", "-") == target:
                continue
            if await field.is_editable():
                await field.fill(target.replace("-", "/") if "/" in existing else target, timeout=800)
                await field.press("Tab", timeout=800)
                if (await field.input_value(timeout=800)).strip().replace("/", "-") == target:
                    continue
            if not await _pick_calendar_date(frame, field, dates[index], stop):
                return False
        finally:
            await handle.dispose()
    updated = await _read_web_query(query, tail, "")
    return updated is not None and updated.values == tuple(day.isoformat() for day in dates)


async def _download_control(frame):
    controls = frame.get_by_role("button", name=_EXPORT).or_(frame.get_by_role("link", name=_EXPORT))
    visible = [control for control in await controls.all() if await control.is_visible()]
    if not visible:
        # The real grid footer can implement 下载 as a text control without an href or ARIA role.
        item = await _unique_exact(frame, "下载")
        return item
    return visible[0] if len(visible) == 1 and await visible[0].is_enabled() else None


async def _confirm_template(frame) -> bool:
    """Accept only the observed statement-template dialog, never a verification prompt."""
    title = await _unique_exact(frame, "选择导出模板")
    template = await _unique_exact(frame, "模板1")
    button = await _unique_exact(frame, "确认下载")
    if title is None or template is None or button is None:
        return False
    same_dialog = await button.evaluate(r"""button => {
        for (let pane = button.parentElement; pane && pane !== document.body; pane = pane.parentElement) {
            const text = pane.innerText || '';
            if (!text.includes('选择导出模板') || !/模板\s*1/.test(text) || !/模板\s*2/.test(text)
                || !text.includes('字段样式示例')) continue;
            return ['交易时间', '交易类型', '交易金额'].every(label => text.includes(label));
        }
        return false;
    }""", timeout=800)
    if not same_dialog:
        return False
    await template.click(timeout=1000)
    confirm = await _unique_exact(frame, "确认下载")
    if confirm is None:
        return False
    await confirm.click(timeout=1500)
    return True


async def _set_previous_month(frame, dates: tuple[date, date]) -> bool:
    last_day = datetime.now(_CST).date().replace(day=1) - timedelta(days=1)
    if dates != (last_day.replace(day=1), last_day):
        return False
    shortcut = await _unique_exact(frame, "上月")
    if shortcut is None:
        return False
    await shortcut.click(timeout=1000)
    return True


async def _navigate_detail(frame, text: str, attempted: set[str], on_stage) -> None:
    """Follow the two observed read-only menus, only after the bank shows a signed-in page."""
    if "交易明细" in text:
        label, note = "交易明细", "正在打开交易明细。"
    elif "安全退出" in text:
        label, note = "账户", "已登录，正在打开账户菜单。"
    else:
        return
    if label in attempted:
        return
    item = await _unique_exact(frame, label)
    if item is not None:
        attempted.add(label)
        await item.click(timeout=1100)
        on_stage(note)


def _download_suffix(path: Path, suggested: str) -> str | None:
    with path.open("rb") as stream:
        marker = stream.read(4)
    if marker == b"PK\x03\x04":
        try:
            with ZipFile(path) as book:
                if {"[Content_Types].xml", "xl/workbook.xml"} <= set(book.namelist()):
                    return ".xlsx"
        except BadZipFile:
            return None
    if not marker.startswith((b"PK", b"%PDF", b"\xd0\xcf\x11\xe0")) and Path(suggested).suffix.lower() == ".csv":
        return ".csv"
    return None


class PinganPlaywrightCollector:
    def collect(self, *, month: str, account_last4: str, directory: Path, stop: Event, on_waiting,
                end_month: str | None = None) -> CollectResult:
        if not browser_desktop_ready():
            return self._failure(month, "NON_INTERACTIVE_SESSION")
        if not re.fullmatch(r"[0-9]{4}", account_last4 or ""):
            return self._failure(month, "PINGAN_ACCOUNT_INVALID")
        try:
            dates = statement_range(month, end_month=end_month)
        except ValueError:
            return self._failure(month, "PINGAN_PERIOD_INVALID")
        return asyncio.run(self._collect(month, account_last4, dates, directory, stop, on_waiting))

    @staticmethod
    def _failure(month: str, code: str) -> CollectResult:
        return CollectResult(source="bank", target_month=month, error_code=code)

    async def _collect(self, month, tail, dates, directory, stop, on_waiting):
        from playwright.async_api import Error, async_playwright

        async with async_playwright() as play:
            bundled = Path(play.chromium.executable_path)
            candidates = ([bundled] if bundled.is_file() else []) + system_browsers()
            if not candidates:
                return self._failure(month, "PINGAN_BROWSER_MISSING")
            browser = None
            for executable in dict.fromkeys(candidates):
                try:
                    browser = await play.chromium.launch(executable_path=str(executable), headless=False)
                    break
                except Error:
                    continue
            if browser is None:
                return self._failure(month, "PINGAN_BROWSER_FAILED")
            try:
                context = await browser.new_context(accept_downloads=True)
                return await self._receive(context, month, tail, dates, directory, stop, on_waiting)
            except Error:
                return self._failure(month, "PINGAN_WINDOW_CLOSED" if not browser.is_connected() else "PINGAN_BROWSER_FAILED")
            finally:
                if browser.is_connected():
                    await browser.close()

    async def _receive(self, context, month, tail, dates, directory, stop, on_waiting, *, timeout=240):
        from playwright.async_api import Error

        downloads = asyncio.Queue()
        verified_pages = set()
        def watch(page):
            page.on("download", lambda item: downloads.put_nowait(
                (item, page in verified_pages and _bank_url(page.url))
            ))

        context.on("page", watch)
        page = await context.new_page()
        await page.goto(PINGAN_LOGIN, wait_until="domcontentloaded", timeout=30000)
        on_waiting("请在平安官方网银完成登录与身份验证。")
        deadline = time.monotonic() + timeout
        auto_clicked = False
        template_confirmed = False
        export_frame = None
        export_url = None
        legacy_queried = False
        nav_attempts: set[str] = set()
        shortcut_checked = False
        shortcut_attempted = False
        custom_attempted = False
        manual_hint = False
        query_start: float | None = None
        before_rows: tuple[str, ...] = ()
        verified_once = False
        unverified_download = False
        while time.monotonic() < deadline and not stop.is_set():
            if not context.pages:
                return self._failure(month, "PINGAN_WINDOW_CLOSED")
            verified_pages.clear()
            if export_frame is not None and not export_frame.is_detached() and export_frame.url == export_url:
                # The statement was verified before the first click. The sample
                # data shown inside the template dialog is outside that result grid.
                verified_pages.add(export_frame.page)
                if not template_confirmed:
                    try:
                        template_confirmed = await _confirm_template(export_frame)
                        if template_confirmed:
                            on_waiting("已选择模板 1 并自动确认下载。")
                    except Error:
                        template_confirmed = True  # A late or detached confirmation is not replayed.
            for current in context.pages:
                if not _bank_url(current.url):
                    continue
                for frame in current.frames:
                    if not _bank_url(frame.url):
                        continue
                    try:
                        lines = await frame.locator("body").inner_text(timeout=300)
                    except Error:
                        continue
                    verified = verified_statement(lines, tail, dates)
                    try:
                        query = await _unique_exact(frame, "查询") if "交易明细" in lines else None
                        web = await _read_web_query(query, tail, lines) if query is not None else None
                        target_values = tuple(day.isoformat() for day in dates)
                        if web is not None:
                            if query_start is None and web.values != target_values:
                                if not shortcut_checked:
                                    shortcut_checked = True
                                    before_rows = web.row_dates
                                    shortcut_attempted = await _set_previous_month(frame, dates)
                                    if shortcut_attempted:
                                        on_waiting("已选择上月，正在核对起止日期。")
                                        continue
                                if not custom_attempted:
                                    custom_attempted = True
                                    on_waiting("正在设置网银起止日期。")
                                    try:
                                        if await _set_custom_range(frame, query, tail, web, dates, stop):
                                            continue
                                    except Error:
                                        pass  # An unsupported or redrawn calendar can be operated by the user.
                                if not manual_hint and not stop.is_set():
                                    manual_hint = True
                                    on_waiting(_MANUAL_DATES)
                            if query_start is None and web.values == target_values:
                                # A shortcut can itself refresh the grid; otherwise submit the read-only query.
                                if not shortcut_attempted or web.row_dates == before_rows or not web.matches(dates):
                                    before_rows = web.row_dates
                                    query_start = time.monotonic()
                                    try:
                                        await query.click(timeout=1200)
                                    except Error:
                                        if not web.matches(dates):
                                            continue
                                else:
                                    query_start = time.monotonic()
                                on_waiting("已触发网银查询，等待所选月的交易明细。")
                            if query_start is not None and web.matches(dates):
                                verified = web.row_dates != before_rows or time.monotonic() - query_start >= 1.5
                        elif not verified and not legacy_queried:
                            if query is None:
                                await _navigate_detail(frame, lines, nav_attempts, on_waiting)
                            legacy_queried = await _apply_query(frame, lines, tail, dates)
                            if query is not None and not legacy_queried and not manual_hint and "交易时间" in lines:
                                manual_hint = True
                                on_waiting("请在平安网银核对所选银行卡和账期，再点击查询。")
                    except Error:
                        # Navigation and grid redraw can detach controls between observations.
                        continue
                    if not verified:
                        continue
                    if not verified_once:
                        on_waiting("已核对网银结果中的卡片、日期区间和交易日期。")
                    verified_once = True
                    verified_pages.add(current)
                    if auto_clicked:
                        continue
                    button = await _download_control(frame)
                    if button is not None:
                        auto_clicked = True
                        export_frame, export_url = frame, frame.url
                        try:
                            await button.click(timeout=1200)
                            on_waiting("已自动点击网银下载，正在接收文件。")
                        except Error:
                            pass  # Keep watching for a user-authorized download.
            try:
                download, verified = await asyncio.wait_for(downloads.get(), timeout=0.4)
            except asyncio.TimeoutError:
                continue
            if not verified or not _bank_url(download.url):
                unverified_download = True
                continue
            pending = directory / "statement.download"
            try:
                await asyncio.wait_for(download.save_as(pending), timeout=30)
            except (asyncio.TimeoutError, Error):
                return self._failure(month, "PINGAN_DOWNLOAD_FAILED")
            if stop.is_set():
                return self._failure(month, "PINGAN_CANCELLED")
            if not pending.is_file() or not 0 < pending.stat().st_size <= 10 * 1024 * 1024:
                return self._failure(month, "PINGAN_DOWNLOAD_FAILED")
            suffix = _download_suffix(pending, download.suggested_filename)
            if suffix is None:
                return self._failure(month, "PINGAN_FILE_UNSUPPORTED")
            path = pending.rename(directory / f"平安银行流水_{month}{suffix}")
            return CollectResult(source="bank", target_month=month, files=[path])
        if stop.is_set():
            return self._failure(month, "PINGAN_CANCELLED")
        if unverified_download or not verified_once:
            return self._failure(month, "PINGAN_RESULT_NOT_VERIFIED")
        return self._failure(month, "PINGAN_DOWNLOAD_TIMEOUT")
