from __future__ import annotations

import unittest
from unittest.mock import Mock

from bill_sync_agent.collectors.alipay_playwright import (
    _click_verified_download,
    _matches_period,
    month_date_range,
)


class AlipayPeriodTest(unittest.TestCase):
    def test_export_requires_the_queried_full_month(self) -> None:
        start, end = month_date_range("2026-11")
        result = "/record/statisticAdvanced.json?dateRange=customDate&beginDate=2026.11.01&endDate=2026.11.30"
        default_week = "/record/statisticAdvanced.json?dateRange=sevenDays&beginDate=2026.11.29&endDate=2026.12.05"
        self.assertTrue(_matches_period(result, start, end))
        self.assertFalse(_matches_period(default_week, start, end))
        self.assertFalse(_matches_period(None, start, end))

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
