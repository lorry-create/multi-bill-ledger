import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from bill_sync_agent.collectors.pingan_playwright import (
    _WebQuery,
    _bank_url,
    _download_suffix,
    statement_range,
    verified_statement,
)


class PinganStatementVerificationTests(unittest.TestCase):
    def test_past_full_month_and_current_month_to_today(self):
        today = date(2024, 3, 9)
        self.assertEqual((date(2024, 2, 1), date(2024, 2, 29)), statement_range("2024-02", today))
        self.assertEqual((date(2024, 3, 1), today), statement_range("2024-03", today))
        with self.assertRaises(ValueError):
            statement_range("2024-04", today)

    def test_official_result_must_echo_the_account_and_query_period(self):
        dates = (date(2024, 11, 1), date(2024, 11, 30))
        result = "交易明细\n账号：平安借记卡(8842)\n查询区间：2024年11月1日至2024年11月30日\n交易金额"
        self.assertTrue(verified_statement(result, "8842", dates))
        self.assertFalse(verified_statement(result, "1234", dates))
        self.assertFalse(verified_statement(result.replace("查询区间", "起止日期"), "8842", dates))
        self.assertFalse(verified_statement(result.replace("11月30日", "11月29日"), "8842", dates))
        self.assertFalse(verified_statement(result + "\n账号：****1234", "8842", dates))

    def test_only_explicit_official_https_hosts_are_accepted(self):
        self.assertTrue(_bank_url("https://ebank.pingan.com.cn/statement/file"))
        self.assertTrue(_bank_url("blob:https://ebank.pingan.com.cn/abc"))
        self.assertFalse(_bank_url("https://ebank.pingan.com.cn.example.test/file"))
        self.assertFalse(_bank_url("http://ebank.pingan.com.cn/file"))
        self.assertFalse(_bank_url("https://ebank.pingan.com.cn:invalid/file"))

    def test_two_calendar_values_are_checked_against_actual_result_dates(self):
        dates = (date(2026, 11, 1), date(2026, 11, 30))
        values = ("2026-11-01", "2026-11-30")
        self.assertTrue(_WebQuery(values, ("2026-11-29", "2026-11-30")).matches(dates))
        self.assertFalse(_WebQuery(values, ()).matches(dates))
        self.assertFalse(_WebQuery(values, ("2026-12-01",)).matches(dates))
        self.assertFalse(_WebQuery(("2026-11-02", values[1]), ("2026-11-29",)).matches(dates))

    def test_recognize_xlsx_when_bank_download_has_no_extension(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "statement.download"
            with ZipFile(path, "w") as archive:
                archive.writestr("[Content_Types].xml", "")
                archive.writestr("xl/workbook.xml", "")
            self.assertEqual(".xlsx", _download_suffix(path, "f5e0a91d"))
            with ZipFile(path, "w") as archive:
                archive.writestr("photo.jpg", "")
            self.assertIsNone(_download_suffix(path, "f5e0a91d"))
