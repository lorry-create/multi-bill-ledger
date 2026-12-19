import asyncio
import importlib.util
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from bill_sync_agent.collectors.pingan_playwright import PinganPlaywrightCollector, statement_range
from bill_sync_agent.desktop import system_browsers


_BANK_CALENDAR = """<!doctype html><meta charset="utf-8">
<style>
  .dates { display: flex; gap: 12px; }
  .date { position: relative; display: flex; }
  .popup { position: absolute; width: 300px; top: 28px; left: 0; background: white; z-index: 1; }
  .calendar-head { display: flex; align-items: center; justify-content: space-between; }
  .prev-arrow::before { content: '‹'; }
  .next-arrow::before { content: '›'; }
  .days { display: grid; grid-template-columns: repeat(7, 1fr); }
</style>
<main>交易明细　账号：<span>平安银行储蓄卡(8842)</span>
  <div class="dates">日期：
    <div class="date"><input id="start" value="2026-12-19" readonly><button aria-label="起始日期日历" onclick="openPicker('start')">▦</button></div>
    <div class="date"><input id="end" value="2026-12-19" readonly><button aria-label="结束日期日历" onclick="openPicker('end')">▦</button></div>
    <button onclick="applyShortcut()">上月</button>
    <button onclick="search()">查询</button>
  </div>
  <table><thead><tr><th>交易时间</th><th>交易金额</th><th>转入/转出</th></tr></thead>
  <tbody><tr><td>2026-12-19 12:00:00</td><td>2.00</td><td>转出</td></tr></tbody></table>
  <a href="#" download="statement.csv" onclick="prepareDownload(this)">下载</a>
</main>
<script>
let opens = [], searched = [], shortcuts = 0, moves = [], selected = [], downloads = 0;
const controls = id => document.getElementById(id);
const iso = d => d.toISOString().slice(0, 10);
const popup = document.createElement('div');
popup.className = 'popup';
let current, targetField;
function openPicker(id) {
  opens.push(id);
  if (window.unsupportedPicker) return;
  targetField = controls(id);
  targetField.parentElement.append(popup);
  const [year, month] = targetField.value.split('-').map(Number);
  current = new Date(Date.UTC(year, month - 1, 1));
  render();
}
function move(delta) {
  moves.push(delta);
  current.setUTCMonth(current.getUTCMonth() + delta);
  render();
}
function render() {
  const caption = `${current.getUTCFullYear()} 年 ${current.getUTCMonth() + 1} 月`;
  popup.innerHTML = targetField.id === 'start'
    ? `<div class="calendar-head"><button class="prev-arrow" onclick="move(-1)"></button>${caption}<button class="next-arrow" onclick="move(1)"></button></div>`
    : `<div class="calendar-head"><button onclick="move(-1)">‹</button><span>${caption}</span><button onclick="move(1)">›</button></div>`;
  const grid = document.createElement('div');
  grid.className = 'days';
  const offset = (current.getUTCDay() + 6) % 7;
  for (let index = 0; index < 42; index++) {
    const cell = new Date(current);
    cell.setUTCDate(index - offset + 1);
    const button = document.createElement('button');
    button.textContent = cell.getUTCDate();
    button.onclick = () => {
      targetField.value = iso(cell);
      selected.push([targetField.id, iso(cell)]);
      popup.remove();
    };
    grid.append(button);
  }
  popup.append(grid);
}
function applyShortcut() {
  shortcuts++;
  controls('start').value = '2026-11-01';
  controls('end').value = '2026-11-30';
}
function search() {
  searched.push([controls('start').value, controls('end').value]);
  if (!window.staleRows) document.querySelector('tbody td').innerText = controls('start').value + ' 12:00:00';
}
function prepareDownload(link) {
  downloads++;
  link.href = URL.createObjectURL(new Blob([`date,amount\n${controls('start').value},2.00\n`], {type: 'text/csv'}));
}
</script>"""


@unittest.skipUnless(importlib.util.find_spec("playwright") and system_browsers(),
                     "requires Playwright and a system browser")
class PinganCalendarBrowserTests(unittest.IsolatedAsyncioTestCase):
    async def _run(self, month, tail, *, end_month=None, manual=False, stale=False, timeout=12):
        from playwright.async_api import async_playwright

        stages = []
        fixed_now = datetime(2026, 12, 19, 12, 0)
        with TemporaryDirectory() as directory:
            async with async_playwright() as play:
                browser = await play.chromium.launch(executable_path=str(system_browsers()[0]), headless=True)
                try:
                    context = await browser.new_context(accept_downloads=True)
                    if manual:
                        await context.add_init_script("window.unsupportedPicker = true;")
                    if stale:
                        await context.add_init_script("window.staleRows = true;")

                    await context.route("**/*", lambda route: route.fulfill(
                        body=_BANK_CALENDAR, content_type="text/html; charset=utf-8",
                    ))
                    manual_stage = asyncio.Event()

                    def on_waiting(message):
                        stages.append(message)
                        if message.startswith("请在平安网银设置"):
                            manual_stage.set()

                    with patch("bill_sync_agent.collectors.pingan_playwright.datetime") as clock:
                        clock.now.return_value = fixed_now
                        task = asyncio.create_task(PinganPlaywrightCollector()._receive(
                            context, month, tail, statement_range(month, fixed_now.date(), end_month=end_month), Path(directory),
                            Event(), on_waiting, timeout=timeout,
                        ))
                        if manual:
                            await asyncio.wait_for(manual_stage.wait(), timeout=5)
                            await context.pages[0].evaluate("""() => {
                                controls('start').value = '2026-10-01';
                                controls('end').value = '2026-10-31';
                                search();
                            }""")
                        result = await task
                    state = await context.pages[0].evaluate("({ opens, searched, shortcuts, moves, selected, downloads })")
                    downloaded = [path.read_text(encoding="utf-8") for path in result.files]
                finally:
                    await browser.close()
        return result, state, stages, downloaded

    async def test_readonly_calendars_select_both_october_boundaries_and_download(self):
        result, state, stages, files = await self._run("2026-10", "8842")
        self.assertIsNone(result.error_code, (stages, state))
        self.assertEqual(["start", "end"], state["opens"])
        self.assertEqual([-1, -1, -1, -1], state["moves"])
        self.assertEqual([["start", "2026-10-01"], ["end", "2026-10-31"]], state["selected"])
        self.assertEqual([["2026-10-01", "2026-10-31"]], state["searched"])
        self.assertEqual(0, state["shortcuts"])
        self.assertEqual(["date,amount\n2026-10-01,2.00\n"], files)

    async def test_previous_month_still_uses_the_bank_shortcut(self):
        result, state, stages, files = await self._run("2026-11", "8842")
        self.assertIsNone(result.error_code, (stages, state))
        self.assertEqual(1, state["shortcuts"])
        self.assertEqual([], state["opens"])
        self.assertEqual([["2026-11-01", "2026-11-30"]], state["searched"])
        self.assertEqual(1, len(files))

    async def test_cross_month_range_uses_both_calendars_and_downloads_once(self):
        result, state, stages, files = await self._run("2026-09", "8842", end_month="2026-11")
        self.assertIsNone(result.error_code, (stages, state))
        self.assertEqual([["start", "2026-09-01"], ["end", "2026-11-30"]], state["selected"])
        self.assertEqual([["2026-09-01", "2026-11-30"]], state["searched"])
        self.assertEqual(0, state["shortcuts"])
        self.assertEqual(1, state["downloads"])
        self.assertEqual(1, len(files))

    async def test_unsupported_calendar_prompts_then_resumes_manual_date_selection(self):
        result, state, stages, files = await self._run("2026-10", "8842", manual=True)
        self.assertIsNone(result.error_code, (stages, state))
        self.assertTrue(any(stage.startswith("请在平安网银设置") for stage in stages))
        self.assertGreaterEqual(len(state["searched"]), 1)
        self.assertTrue(all(bounds == ["2026-10-01", "2026-10-31"] for bounds in state["searched"]))
        self.assertEqual(1, len(files))

    async def test_wrong_card_does_not_change_dates_query_or_download(self):
        result, state, _, files = await self._run("2026-10", "7654", timeout=1.5)
        self.assertEqual("PINGAN_RESULT_NOT_VERIFIED", result.error_code)
        self.assertEqual([], state["opens"])
        self.assertEqual([], state["searched"])
        self.assertEqual([], files)
        self.assertEqual(0, state["downloads"])

    async def test_result_from_the_wrong_month_is_not_downloaded(self):
        result, state, _, files = await self._run("2026-10", "8842", stale=True, timeout=4)
        self.assertEqual("PINGAN_RESULT_NOT_VERIFIED", result.error_code)
        self.assertEqual([["2026-10-01", "2026-10-31"]], state["searched"])
        self.assertEqual([], files)
        self.assertEqual(0, state["downloads"])
