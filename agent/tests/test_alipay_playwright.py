from __future__ import annotations

import importlib.util
import unittest
from unittest.mock import Mock

from bill_sync_agent.collectors.alipay_playwright import (
    _apply_period,
    _click_verified_download,
    _has_verified_period,
    _matches_period,
    month_date_range,
)
from bill_sync_agent.desktop import system_browsers


class AlipayPeriodTest(unittest.TestCase):
    def test_export_requires_the_queried_full_month(self) -> None:
        start, end = month_date_range("2026-11")
        result = "/record/statisticAdvanced.json?dateRange=customDate&beginDate=2026.11.01&endDate=2026.11.30"
        default_week = "/record/statisticAdvanced.json?dateRange=sevenDays&beginDate=2026.11.29&endDate=2026.12.05"
        self.assertTrue(_matches_period(result, start, end))
        self.assertFalse(_matches_period(default_week, start, end))
        self.assertFalse(_matches_period(None, start, end))
        self.assertFalse(_matches_period(result + "&endDate=", start, end))
        self.assertTrue(_matches_period(result.replace(".", "-"), start, end))

    @unittest.skipUnless(importlib.util.find_spec("playwright") and system_browsers(),
                         "requires Playwright and a system browser")
    def test_merchant_period_controls_in_offline_browser(self) -> None:
        from playwright.sync_api import sync_playwright

        # 全部请求由测试接管，不访问支付宝，也不加载用户浏览器配置。
        html = """
        <div>交易时间
          <button onclick="document.querySelector('ul').hidden=false"><span>最近一周</span></button>
          <ul hidden><li onclick="openDates()">自定义时间段</li></ul>
        </div>
        <div id="dates" hidden><input readonly name="beginDate"><input type="date" name="endDate"></div>
        <input type="submit" value="搜 索" onclick="queryPeriod()">
        <a href="/record/statisticAdvanced.json?dateRange=sevenDays">统计金额</a>
        <script>
          function openDates(){document.querySelector('#dates').hidden=false}
          function queryPeriod(){
            document.querySelector('a').href='/record/statisticAdvanced.json?beginDate='+
              document.querySelector('[name=beginDate]').value+'&endDate='+document.querySelector('[name=endDate]').value
          }
        </script>
        """
        native = """<select onchange="openDates()"><option>最近一周</option>
                    <option value="custom">自定义</option></select>"""
        start, end = month_date_range("2024-02")
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=str(system_browsers()[0]), headless=True)
            page = browser.new_page()
            page.route("**/*", lambda route: route.fulfill(content_type="text/html; charset=utf-8", body=html))
            for mode in ("menu", "native"):
                with self.subTest(mode=mode):
                    page.goto("https://consumeprod.alipay.com/record/advanced.htm")
                    if mode == "native":
                        page.locator("div").first.evaluate("(el, markup) => el.innerHTML=markup", native)
                    self.assertFalse(_has_verified_period(page, start, end))
                    _apply_period(page, start, end)
                    self.assertTrue(_has_verified_period(page, start, end))
                    self.assertFalse(_has_verified_period(page, start, "2024.02.28"))
            browser.close()

    def test_download_button_requires_matching_period_and_completed_verification(self) -> None:
        page, frame, button = Mock(), Mock(), Mock()
        frame.url = "https://consumeprod.alipay.com/record/download.htm?beginDate=2026.11.01&endDate=2026.11.30"
        page.frames = [frame]
        frame.get_by_role.return_value = button
        button.count.return_value = 1
        button.is_visible.return_value = True
        button.is_enabled.return_value = False
        self.assertFalse(_click_verified_download(page, "2026.11.01", "2026.11.30"))
        button.is_enabled.return_value = True
        self.assertFalse(_click_verified_download(page, "2026.11.29", "2026.12.05"))
        button.click.assert_not_called()
        self.assertTrue(_click_verified_download(page, "2026.11.01", "2026.11.30"))
        button.click.assert_called_once()
