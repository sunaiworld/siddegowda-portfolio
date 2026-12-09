#!/usr/bin/env python3
import os
import sys
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "scripts")))

import evening_etf_config as cfg
import evening_market_builder as builder
import evening_market_data as mdata
import evening_news_engine as news_eng
import evening_market_report as report_cli
import morning_brief as morning_cli


class TestEveningETFConfig(unittest.TestCase):
    def test_exact_20_etfs_in_10_categories(self):
        self.assertEqual(len(cfg.ETF_CATEGORIES), 10)
        all_syms = [sym for _, syms in cfg.ETF_CATEGORIES for sym in syms]
        self.assertEqual(len(all_syms), 20)
        self.assertEqual(len(set(all_syms)), 20)
        for sym in all_syms:
            self.assertIn(sym, cfg.ETF_METADATA)

    def test_snapshot_indices_complete(self):
        labels = [x["label"] for x in cfg.SNAPSHOT_INDICES]
        self.assertEqual(
            labels,
            ["Nifty 50", "Nifty Next 50", "Nifty Midcap 150", "Nifty Smallcap 250", "Bank Nifty", "India VIX"],
        )


class TestTradingSessionAndHolidays(unittest.TestCase):
    @patch("evening_market_data.fetch_nse_holidays", return_value={})
    def test_weekend_skipped(self, _mock_hol):
        sat = date(2026, 11, 28)  # Saturday
        info = mdata.detect_trading_session(target_date=sat, session=MagicMock(), allow_latest_session=False)
        self.assertFalse(info.is_today_trading_day)
        self.assertIsNone(info.trading_date)
        self.assertIn("weekend", info.reason.lower())

    @patch("evening_market_data.fetch_nse_holidays", return_value={date(2026, 12, 25): "Christmas"})
    def test_nse_holiday_skipped(self, _mock_hol):
        xmas = date(2026, 12, 25)  # Friday
        info = mdata.detect_trading_session(target_date=xmas, session=MagicMock(), allow_latest_session=False)
        self.assertFalse(info.is_today_trading_day)
        self.assertIsNone(info.trading_date)
        self.assertIn("Christmas", info.reason)

    @patch("evening_market_data._probe_ind_close_exists", return_value=False)
    @patch("evening_market_data._probe_yf_latest_nifty_date", return_value=date(2026, 11, 30))
    @patch("evening_market_data._probe_nse_all_indices_date", return_value=date(2026, 11, 30))
    @patch("evening_market_data.fetch_nse_holidays", return_value={})
    def test_unscheduled_holiday_rejects_stale_on_scheduled_run(self, *_mocks):
        tuesday = date(2026, 12, 1)
        info = mdata.detect_trading_session(target_date=tuesday, session=MagicMock(), allow_latest_session=False)
        self.assertFalse(info.is_today_trading_day)
        self.assertIsNone(info.trading_date)

    @patch("evening_market_data._probe_ind_close_exists", return_value=False)
    @patch("evening_market_data._probe_yf_latest_nifty_date", return_value=date(2026, 11, 27))
    @patch("evening_market_data._probe_nse_all_indices_date", return_value=date(2026, 11, 27))
    @patch("evening_market_data.fetch_nse_holidays", return_value={})
    def test_weekend_dry_run_resolves_latest_completed_session(self, *_mocks):
        sat = date(2026, 11, 28)
        info = mdata.detect_trading_session(target_date=sat, session=MagicMock(), allow_latest_session=True)
        self.assertFalse(info.is_today_trading_day)
        self.assertEqual(info.trading_date, date(2026, 11, 27))

    def test_next_nse_trading_day_skips_weekend_and_holiday(self):
        holidays = {date(2026, 12, 7): "Test Holiday"}
        fri = date(2026, 12, 4)
        self.assertEqual(mdata.next_nse_trading_day(fri, holidays), date(2026, 12, 8))


class TestETFWatchlistAndStaleGuard(unittest.TestCase):
    @patch("evening_market_data._yf_batch_closes_on_date", return_value={})
    @patch("evening_market_data.fetch_nse_etf_snapshot", return_value={})
    def test_etf_watchlist_all_20_directions_and_na(self, _mock_nse, _mock_yf):
        td = date(2026, 12, 1)
        bhav = {
            "BANKBEES": {"close": 666.79, "pct": 0.52, "source": "NSE Bhavcopy"},
            "AUTOBEES": {"close": 292.45, "pct": -0.70, "source": "NSE Bhavcopy"},
            "ITBEES": {"close": 37.10, "pct": 0.0, "source": "NSE Bhavcopy"},
            "SILVERBEES": {"close": 145.79, "pct": 0.64, "source": "NSE Bhavcopy"},
            "MON100": {"close": 303.31, "pct": -0.96, "source": "NSE Bhavcopy"},
            # ICICIPHARM omitted -> should render N/A cleanly
        }
        idx_closes = {
            "nifty bank": {"pct": -0.96},
            "nifty auto": {"pct": -1.96},
            "nifty it": {"pct": -0.45},
        }
        global_data = {
            "SILVER": {"label": "Comex Silver", "pct": 0.95},
            "NDX": {"label": "Nasdaq 100", "pct": 1.43},
            "USDINR": {"label": "USD/INR", "pct": -0.54},
        }
        grouped = mdata.fetch_etf_watchlist(td, bhav, idx_closes, global_data, session=MagicMock())
        flat = {item["symbol"]: item for g in grouped for item in g["items"]}
        self.assertEqual(len(flat), 20)
        self.assertEqual(flat["BANKBEES"]["direction"], "up")
        self.assertIn("diverged", flat["BANKBEES"]["note"])
        self.assertEqual(flat["AUTOBEES"]["direction"], "down")
        self.assertEqual(flat["ITBEES"]["direction"], "flat")
        self.assertEqual(flat["ICICIPHARM"]["direction"], "na")
        self.assertFalse(flat["ICICIPHARM"]["available"])
        self.assertIn("Silver +0.95%", flat["SILVERBEES"]["note"])
        self.assertIn("FX -0.54%", flat["MON100"]["note"])
        self.assertIn("US prev", flat["MON100"]["note"])


class TestNewsPrecisionAndDeduplication(unittest.TestCase):
    def test_no_false_positive_company_matches(self):
        sym_to_name = {
            "SUPREMEIND": "Supreme Industries Ltd.",
            "INDIANB": "Indian Bank",
            "ABSLAMC": "Aditya Birla Sun Life AMC Ltd.",
            "ABCAPITAL": "Aditya Birla Capital Ltd.",
            "TATASTEEL": "Tata Steel Ltd.",
        }
        s1, _ = news_eng._detect_company_from_title("Supreme Court upholds NHAI ruling", sym_to_name)
        self.assertIsNone(s1)

        s2, _ = news_eng._detect_company_from_title("Indian bonds inch up ahead of RBI meet", sym_to_name)
        self.assertIsNone(s2)

        s3, _ = news_eng._detect_company_from_title("Aditya Birla Capital reports AI-led cost savings", sym_to_name)
        self.assertEqual(s3, "ABCAPITAL")

        s4, _ = news_eng._detect_company_from_title("Tata Steel scraps Rs 28,000 crore asset sale", sym_to_name)
        self.assertEqual(s4, "TATASTEEL")

    def test_sector_reason_uses_word_boundaries_and_india_filter(self):
        sectors = [
            {"label": "Auto", "keywords": ("auto sales", "automobile", "maruti")},
            {"label": "Media", "keywords": ("nifty media", "zee entertainment")},
        ]
        rss = [
            {"title": "Devyani International files merger application with NCLT"},
            {"title": "Donald Trump media group sells bitcoins"},
            {"title": "M&M shares tank after Nov auto sales disappoint"},
        ]
        reasons = news_eng.extract_sector_reasons(sectors, rss)
        self.assertIn("Auto", reasons)
        self.assertIn("auto sales", reasons["Auto"].lower())
        self.assertNotIn("Media", reasons)

    def test_duplicate_title_detection(self):
        seen = [news_eng._title_tokens("Tata Steel scraps Rs 28,000 crore APL Apollo deal")]
        self.assertTrue(
            news_eng._is_duplicate_title(
                "Tata Steel drops sale of biz to APL Apollo Tubes, trims stake buy",
                seen,
            )
        )


class TestReportFormattingAndIdempotency(unittest.TestCase):
    def test_format_closing_report_has_all_7_sections_and_20_etfs(self):
        td = date(2026, 12, 1)
        etf_groups = []
        for cat, syms in cfg.ETF_CATEGORIES:
            etf_groups.append({
                "category": cat,
                "items": [
                    {
                        "symbol": s,
                        "category": cat,
                        "close": None if s == "ICICIPHARM" else 100.0,
                        "pct": None if s == "ICICIPHARM" else 0.5,
                        "direction": "na" if s == "ICICIPHARM" else "up",
                        "underlying_label": "Index",
                        "underlying_pct": 0.4,
                        "note": "renamed to HEALTHIETF" if s == "ICICIPHARM" else "Index +0.40%",
                        "available": s != "ICICIPHARM",
                    }
                    for s in syms
                ],
            })

        payload = {
            "trading_date": td,
            "index_closes": {
                "nifty 50": {"close": 25893.25, "pct": -0.98},
                "nifty next 50": {"close": 73801.10, "pct": -0.24},
                "nifty midcap 150": {"close": 22945.15, "pct": -0.40},
                "nifty smallcap 250": {"close": 18098.95, "pct": 0.87},
                "nifty bank": {"close": 64168.05, "pct": -0.96},
                "india vix": {"close": 15.77, "pct": -2.37},
            },
            "global_data": {},
            "etf_groups": etf_groups,
            "movers_by_seg": {
                "large": {"advances": 16, "declines": 32, "gainers": [{"symbol": "TMPV", "pct": 3.5, "reason": "Sales up"}], "losers": [{"symbol": "BAJAJ-AUTO", "pct": -3.0, "reason": None}]},
                "mid": {"advances": 62, "declines": 88, "gainers": [], "losers": []},
                "small": {"advances": 166, "declines": 83, "gainers": [], "losers": []},
            },
            "sector_perf": [
                {"label": "Media", "pct": 0.70, "keywords": ()},
                {"label": "Auto", "pct": -1.96, "keywords": ()},
            ],
            "sector_reasons": {"Auto": "Nov auto sales disappoint"},
            "company_news": [
                {
                    "symbol": "TATASTEEL",
                    "company": "Tata Steel Ltd.",
                    "what_happened": "Scraps asset sale deal",
                    "why_it_matters": "Reshapes capital allocation",
                    "impact": "Negative",
                    "source": "Livemint",
                    "link": "https://www.livemint.com/example",
                }
            ],
            "watchlist": [{"label": "PATELENG: Fund Raising (02-Dec)", "source": "NSE Calendar"}],
        }

        msg = builder.format_closing_report(payload)
        for header in (
            "INDIAN MARKET CLOSING REPORT",
            "01-Dec-2026",
            "1. MARKET SNAPSHOT",
            "2. LARGE / MID / SMALL CAP",
            "3. SECTOR PERFORMANCE",
            "4. MY ETF WATCHLIST",
            "5. IMPORTANT COMPANY NEWS",
            "6. OVERALL MARKET VIEW",
            "7. TOMORROW'S WATCHLIST",
        ):
            self.assertIn(header, msg)

        for _, syms in cfg.ETF_CATEGORIES:
            for s in syms:
                self.assertIn(s, msg)

    def test_bot_state_b3_idempotency_helpers(self):
        mock_ws = MagicMock()
        mock_ws.acell.return_value.value = "2026-12-01"
        mock_sh = MagicMock()
        mock_sh.worksheet.return_value = mock_ws

        self.assertEqual(report_cli.get_last_report_date(mock_sh), "2026-12-01")
        mock_ws.acell.assert_called_with("B3")

        self.assertTrue(report_cli.set_last_report_date(mock_sh, "2026-12-02"))
        mock_ws.update_acell.assert_called_with("B3", "2026-12-02")

    def test_bot_state_b3_resizes_undersized_sheet(self):
        mock_ws = MagicMock()
        mock_ws.row_count = 2
        mock_ws.col_count = 4
        mock_sh = MagicMock()
        mock_sh.worksheet.return_value = mock_ws

        self.assertTrue(report_cli.set_last_report_date(mock_sh, "2026-12-09"))
        mock_ws.resize.assert_called_once_with(rows=4, cols=4)
        mock_ws.update_acell.assert_called_with("B3", "2026-12-09")

    def test_workflows_morning_and_evening_configured(self):
        root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        with open(os.path.join(root, ".github", "workflows", "morning_brief.yml"), encoding="utf-8") as f:
            morning_yml = f.read()
        self.assertIn("\n  schedule:", morning_yml)
        self.assertIn("30 2 * * *", morning_yml)
        self.assertIn("scripts/morning_brief.py", morning_yml)

        with open(os.path.join(root, ".github", "workflows", "evening_market_report.yml"), encoding="utf-8") as f:
            evening_yml = f.read()
        self.assertIn("0 13 * * 1-5", evening_yml)
        self.assertIn("scripts/evening_market_report.py", evening_yml)

    def test_evening_report_daytime_skips_and_overnight_catchup_delivers(self):
        ist = timezone(timedelta(hours=5, minutes=30))
        daytime_dt = datetime(2026, 12, 9, 14, 0, tzinfo=ist)
        with patch("evening_market_report.datetime") as mock_dt, \
             patch("evening_market_report.get_gspread_client") as mock_gs, \
             patch("sys.argv", ["evening_market_report.py"]):
            mock_dt.now.return_value = daytime_dt
            report_cli.main()
            mock_gs.assert_not_called()

        overnight_dt = datetime(2026, 12, 9, 5, 30, tzinfo=ist)
        mock_ws = MagicMock()
        mock_ws.row_count = 4
        mock_ws.col_count = 4
        mock_ws.acell.return_value.value = "2026-12-07"
        mock_sh = MagicMock()
        mock_sh.worksheet.return_value = mock_ws
        sess = mdata.TradingSessionInfo(date(2026, 12, 8), False, "Latest completed session", {})

        with patch("evening_market_report.datetime") as mock_dt, \
             patch("evening_market_report.get_gspread_client") as mock_gs, \
             patch("evening_market_report.builder.build_closing_report", return_value=(sess, "<b>Report</b>")) as mock_build, \
             patch("evening_market_report.send_telegram", return_value=True) as mock_tg, \
             patch("sys.argv", ["evening_market_report.py"]):
            mock_dt.now.return_value = overnight_dt
            mock_gs.return_value.open_by_key.return_value = mock_sh
            mock_gs.return_value.open.return_value = mock_sh
            report_cli.main()
            mock_build.assert_called_once_with(target_date=None, allow_latest_session=True)
            mock_tg.assert_called_once_with("<b>Report</b>")
            mock_ws.update_acell.assert_called_with("B3", "2026-12-08")

    def test_morning_brief_window_guards_skip_outside_morning(self):
        ist = timezone(timedelta(hours=5, minutes=30))
        for hour in (3, 14):
            dt = datetime(2026, 12, 9, hour, 30, tzinfo=ist)
            with patch("morning_brief.datetime") as mock_dt, \
                 patch("morning_brief.get_gspread_client") as mock_gs, \
                 patch("sys.argv", ["morning_brief.py"]):
                mock_dt.now.return_value = dt
                morning_cli.main()
                mock_gs.assert_not_called()


if __name__ == "__main__":
    unittest.main()
