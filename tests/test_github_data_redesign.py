"""
Comprehensive tests for the redesigned 45-column GITHUB DATA system,
dual independent decision engines, data quality fixes, historical signal tracking,
morning alert integration, and strict isolation from Future Buy / other tabs.
"""

import os
import sys
import shutil
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "scripts")))

import github_data_builder
import github_data_engines as gde
import github_data_signals
import legacy_sheet_schema
import sheet_formatter
import future_buy_builder
import monthly_snapshot
from morning_buying_zone import send_telegram_morning_update


class TestGitHubDataRedesign(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    # 1. Schema & Removed Columns
    def test_schema_columns_and_removals(self):
        C = github_data_builder.GITHUB_DATA_COLS
        H = github_data_builder.GITHUB_DATA_HEADER_NAMES
        self.assertEqual(len(C), 46)
        self.assertEqual(sorted(C.values()), list(range(46)))
        self.assertEqual(len(github_data_builder.GROUP_DEFS), 7)
        self.assertEqual(C["row_num"], 0)
        self.assertEqual(C["symbol"], 1)
        self.assertEqual(C["industry"], C["archetype"] + 1)

        # Keep tight column widths comparable to Future Buy
        W = github_data_builder.GITHUB_DATA_COL_WIDTHS
        self.assertEqual(W["row_num"], 42)
        self.assertEqual(W["symbol"], 100)
        self.assertEqual(W["pe"], 45)
        self.assertEqual(W["rsi"], 45)
        self.assertTrue(all(w <= 150 for w in W.values()))

        for removed_hdr in (
            "Economic Sensitivity", "Beta", "News Summary & Digest", "News Source",
            "Strengths", "Volatility", "Total Score", "Buying Zone",
        ):
            self.assertNotIn(removed_hdr, H.values())

        for required_hdr in (
            "Symbol", "Sector", "Archetype",
            "Long-term Status", "Swing Status", "Action", "Action Reason", "Changed Today",
            "CMP", "% from 52W High", "52W Range Position %",
            "RS vs Nifty 50 (1M)", "RS vs Nifty 50 (3M)", "RS vs Sector Index (1M)",
            "% Above/Below 50 DMA", "% Above/Below 200 DMA", "Volume Ratio (5D/50D)",
            "RSI", "Base Tightness %", "Risk-Reward Ratio", "Entry / SL / Target",
            "Revenue Growth (3Y CAGR)", "ROE %", "Debt/Equity", "Quality Score",
            "PE", "Fair Value Low", "Fair Value High", "Premium/Discount to Fair Value %",
            "Market Cap", "PAT Growth CAGR", "Cash Flow Check", "News Flag", "Main Risk",
        ):
            self.assertIn(required_hdr, H.values())

    # 2. Data Quality Fixes (D/E units, N/A never zero, numeric Market Cap & Fair Value)
    def test_debt_equity_unit_normalization(self):
        # Yahoo returns debtToEquity in percentage points (20.51 -> 0.21x, 93.11 -> 0.93x)
        self.assertEqual(gde.normalize_debt_equity({"debt_eq": 20.51}, "QUALITY_GROWTH"), 0.21)
        self.assertEqual(gde.normalize_debt_equity({"debt_eq": 93.11}, "QUALITY_GROWTH"), 0.93)
        # Yahoo Fundamentals Cache dicts (carry _schema_v / shortName) divide even small values like 0.60 by 100
        self.assertEqual(gde.normalize_debt_equity({"debt_eq": 0.60, "_schema_v": 3}, "QUALITY_GROWTH"), 0.01)
        # Clean synthetic ratio without Yahoo metadata stays ratio
        self.assertEqual(gde.normalize_debt_equity({"debt_eq": 0.60}, "QUALITY_GROWTH"), 0.60)
        # Prefer exact balance-sheet ratio when present
        self.assertEqual(
            gde.normalize_debt_equity(
                {"bs_total_debt": 500.0, "stockholders_equity": 2000.0, "debt_eq": 99.0},
                "INDUSTRIAL_CAPEX",
            ),
            0.25,
        )
        # Banks/NBFCs/Insurance return None (N/A)
        self.assertIsNone(gde.normalize_debt_equity({"debt_eq": 650.0}, "FINANCIAL_BANK"))
        self.assertIsNone(gde.normalize_debt_equity({"debt_eq": 420.0}, "FINANCIAL_NBFC"))
        self.assertIsNone(gde.normalize_debt_equity({"debt_eq": 10.0}, "FINANCIAL_INSURANCE"))

    def test_missing_data_returns_na_never_silent_zero_and_numeric_types(self):
        C = github_data_builder.GITHUB_DATA_COLS
        row, _, _, _ = github_data_builder.build_result_row(
            "MISSCO", 1200.0, {"sector": "Technology", "mcap_cr": 45123.7}, {}, None
        )
        self.assertEqual(row[C["rev_growth_3y_cagr"]], "N/A")
        self.assertEqual(row[C["roe"]], "N/A")
        self.assertEqual(row[C["debt_eq"]], "N/A")
        self.assertEqual(row[C["pe"]], "N/A")
        self.assertEqual(row[C["fair_value_low"]], "N/A")
        self.assertEqual(row[C["fair_value_high"]], "N/A")
        self.assertIsInstance(row[C["mcap"]], int)
        self.assertEqual(row[C["mcap"]], 45124)

    def test_fair_value_range_does_not_assume_dcf_always_lower(self):
        with patch.object(gde, "compute_multiple_fair_value", return_value=1500.0), \
             patch.object(gde, "calculate_dcf_value", return_value={"dcf_price": 2100.0}):
            fv_l, fv_h, prem, mult_fv, dcf_fv = gde.compute_fair_value_range(
                "GROWCO", 1600.0, {}, {}, 18.0, "QUALITY_GROWTH"
            )
            self.assertEqual(fv_l, 1500.0)
            self.assertEqual(fv_h, 2100.0)
            self.assertAlmostEqual(prem, round((1600.0 - 1800.0) / 1800.0 * 100.0, 2))
            self.assertIsInstance(fv_l, float)
            self.assertIsInstance(fv_h, float)

    # 3. Independent Decision Engines + Bank / ETF Handling
    def test_long_term_statuses_and_bank_rules(self):
        # Bank with ROA >= 1.5%, ROE >= 15%, ignored D/E & OCF -> Strong
        lt_bank_att, _ = gde.evaluate_long_term_status(
            "BANK1", 800.0, {"pe": 14.0}, "FINANCIAL_BANK",
            quality_score=82, roe=16.5, roa=1.8, rev_cagr=18.0, pat_cagr=20.0,
            debt_eq_ratio=None, cf_healthy=None, prem_disc_pct=-18.0,
        )
        self.assertEqual(lt_bank_att, "Strong + Attractive")

        lt_fair, _ = gde.evaluate_long_term_status(
            "GOODCO", 1050.0, {"pe": 25.0}, "QUALITY_GROWTH",
            quality_score=72, roe=20.0, roa=10.0, rev_cagr=15.0, pat_cagr=16.0,
            debt_eq_ratio=0.2, cf_healthy=True, prem_disc_pct=5.0,
        )
        self.assertEqual(lt_fair, "Strong + Fair")

        lt_exp, _ = gde.evaluate_long_term_status(
            "EXPCO", 2500.0, {"pe": 55.0}, "CONSUMER_STAPLES",
            quality_score=78, roe=22.0, roa=12.0, rev_cagr=9.0, pat_cagr=10.0,
            debt_eq_ratio=0.1, cf_healthy=True, prem_disc_pct=60.0,
        )
        self.assertEqual(lt_exp, "Strong + Expensive")

        lt_weak, _ = gde.evaluate_long_term_status(
            "DEBTCO", 400.0, {"pe": 18.0}, "INDUSTRIAL_CAPEX",
            quality_score=40, roe=8.0, roa=2.0, rev_cagr=5.0, pat_cagr=3.0,
            debt_eq_ratio=2.2, cf_healthy=False, prem_disc_pct=-5.0,
        )
        self.assertEqual(lt_weak, "Weak")

        lt_det, _ = gde.evaluate_long_term_status(
            "SHRINKCO", 900.0, {"pe": 40.0}, "QUALITY_GROWTH",
            quality_score=45, roe=7.0, roa=3.0, rev_cagr=-12.0, pat_cagr=-25.0,
            debt_eq_ratio=0.9, cf_healthy=False, prem_disc_pct=20.0,
        )
        self.assertEqual(lt_det, "Deteriorating")

        lt_etf, _ = gde.evaluate_long_term_status(
            "NIFTYBEES", 260.0, {}, "ETF", None, None, None, None, None, None, None, None
        )
        self.assertEqual(lt_etf, "N/A")

    def test_swing_engine_all_classifications_and_independence(self):
        # 1. Potential Breakout
        st_brk, _ = gde.evaluate_swing_status(
            "BRK", 102.0,
            {"pct_above_50dma": 3.5, "pct_above_200dma": 10.0, "pct_from_52w_high": -4.0,
             "return_1w": 3.2, "return_1m": 7.0, "rsi": 62.0, "vol_ratio_5d_50d": 1.35,
             "base_tightness_pct": 8.0, "prev_20d_high": 101.0},
            rs_nifty_1m=4.5, rs_nifty_3m=6.0, rs_sector_1m=3.0,
        )
        self.assertEqual(st_brk, "Potential Breakout")

        # 2. Improving Momentum
        st_imp, _ = gde.evaluate_swing_status(
            "IMP", 104.0,
            {"pct_above_50dma": 4.2, "pct_above_200dma": 2.0, "pct_from_52w_high": -16.0,
             "return_1w": 2.5, "return_1m": 6.5, "rsi": 57.0, "vol_ratio_5d_50d": 1.10,
             "base_tightness_pct": 14.0, "prev_20d_high": 108.0},
            rs_nifty_1m=5.0, rs_nifty_3m=1.0, rs_sector_1m=2.0,
        )
        self.assertEqual(st_imp, "Improving Momentum")

        # 3. Strong Momentum
        st_str, _ = gde.evaluate_swing_status(
            "STR", 130.0,
            {"pct_above_50dma": 14.0, "pct_above_200dma": 25.0, "pct_from_52w_high": -5.0,
             "return_1w": 4.0, "return_1m": 15.0, "rsi": 66.0, "vol_ratio_5d_50d": 1.30,
             "base_tightness_pct": 22.0, "prev_20d_high": 129.0},
            rs_nifty_1m=10.0, rs_nifty_3m=18.0, rs_sector_1m=7.0,
        )
        self.assertEqual(st_str, "Strong Momentum")

        # 4. Consolidation
        st_con, _ = gde.evaluate_swing_status(
            "CON", 100.0,
            {"pct_above_50dma": 0.8, "pct_above_200dma": 5.0, "pct_from_52w_high": -15.0,
             "return_1w": -0.5, "return_1m": -1.0, "rsi": 49.0, "vol_ratio_5d_50d": 0.80,
             "base_tightness_pct": 7.5, "prev_20d_high": 105.0},
            rs_nifty_1m=-0.5, rs_nifty_3m=2.0, rs_sector_1m=-0.2,
        )
        self.assertEqual(st_con, "Consolidation")

        # 5. Weakening Momentum
        st_wk, _ = gde.evaluate_swing_status(
            "WK", 95.0,
            {"pct_above_50dma": -3.0, "pct_above_200dma": 4.0, "pct_from_52w_high": -18.0,
             "return_1w": -4.0, "return_1m": -6.0, "rsi": 39.0, "vol_ratio_5d_50d": 1.40},
            rs_nifty_1m=-4.5, rs_nifty_3m=1.0, rs_sector_1m=-2.0,
        )
        self.assertEqual(st_wk, "Weakening Momentum")

        # 6. Downtrend
        st_dn, _ = gde.evaluate_swing_status(
            "DN", 80.0,
            {"pct_above_50dma": -8.0, "pct_above_200dma": -15.0, "pct_from_52w_high": -35.0,
             "return_1w": -2.0, "return_1m": -9.0, "rsi": 33.0, "vol_ratio_5d_50d": 0.90},
            rs_nifty_1m=-7.0, rs_nifty_3m=-18.0, rs_sector_1m=-6.0,
        )
        self.assertEqual(st_dn, "Downtrend")

        # Deteriorating company still gets Watch (NOT combined into Total Score) if Strong Momentum
        act, rsn = gde.evaluate_action("QUALITY_GROWTH", "Deteriorating", "Strong Momentum", 2.5, 65.0, "None", 12.0, 40.0)
        self.assertEqual(act, "Watch")
        self.assertIn("deteriorating fundamentals", rsn.lower())

    def test_risk_reward_and_levels(self):
        # Support near 940 pulls SL slightly tighter (~6.5%) than the 7% cap
        rr, levels, entry, sl, tgt = gde.compute_swing_levels_and_rr(
            1000.0, {"support_zone": 940.0, "resistance_zone": 1220.0, "high52": 1250.0}
        )
        self.assertGreaterEqual(rr, 2.5)
        self.assertIn("E ₹1,000", levels)
        self.assertIn("SL ₹935", levels)
        self.assertIn("T ₹1,200", levels)

        # Deep support falls back to default 7% stop-loss (SL ₹930)
        rr2, levels2, _, _, _ = gde.compute_swing_levels_and_rr(
            1000.0, {"support_zone": 800.0, "resistance_zone": 1220.0, "high52": 1250.0}
        )
        self.assertAlmostEqual(rr2, 2.86, places=2)
        self.assertIn("SL ₹930", levels2)

    # 4. Daily Signal Tracking & Changed Today & Lookahead-Free Replay
    def test_signal_persistence_and_changed_today(self):
        hist_path = os.path.join(self.tmp_dir, "signals.csv")
        C = github_data_builder.GITHUB_DATA_COLS

        r1 = [""] * len(C)
        r1[C["symbol"]] = "KIMS"
        r1[C["cmp"]] = 680.0
        r1[C["archetype"]] = "Quality Growth"
        r1[C["long_term_status"]] = "Strong + Fair"
        r1[C["swing_status"]] = "Consolidation"
        r1[C["action"]] = "Watch"
        r1[C["action_reason"]] = "Consolidating"

        github_data_signals.save_daily_signals([r1], history_path=hist_path, date_str="2026-12-16")
        prev = github_data_signals.load_previous_signals(history_path=hist_path, today_str="2026-12-17")
        self.assertEqual(prev["KIMS"]["swing_status"], "Consolidation")

        self.assertEqual(
            github_data_signals.compute_changed_today("KIMS", "Strong + Fair", "Potential Breakout", "Research Now", prev),
            "Yes",
        )
        self.assertEqual(
            github_data_signals.compute_changed_today("KIMS", "Strong + Fair", "Consolidation", "Watch", prev),
            "No",
        )

        # Idempotent same-day overwrite
        r1[C["swing_status"]] = "Potential Breakout"
        r1[C["action"]] = "Research Now"
        github_data_signals.save_daily_signals([r1], history_path=hist_path, date_str="2026-12-16")
        github_data_signals.save_daily_signals([r1], history_path=hist_path, date_str="2026-12-16")
        prev_after = github_data_signals.load_previous_signals(history_path=hist_path, today_str="2026-12-17")
        self.assertEqual(prev_after["KIMS"]["action"], "Research Now")

    def test_historical_swing_replay_lookahead_free(self):
        dates = pd.bdate_range("2025-01-01", periods=250)
        # Base sideways 215 bars around 100, then realistic stepped breakout with small pullbacks (RSI ~58-68)
        base = [100.0 + np.sin(i / 8.0) * 1.5 for i in range(215)]
        rally = []
        px = 100.5
        for j in range(35):
            px += 0.65 if (j % 3 != 2) else -0.35
            rally.append(round(px, 2))
        prices = np.array(base + rally)
        ohlcv = pd.DataFrame({
            "Close": prices,
            "High": prices * 1.01,
            "Low": prices * 0.99,
            "Volume": np.array([100000.0] * 215 + [160000.0] * 35),
        }, index=dates)
        nifty = pd.DataFrame({"Close": np.array([20000.0] * 250)}, index=dates)
        recs = github_data_signals.evaluate_historical_signals("SYNTH", ohlcv, nifty, lookback_days=35)
        self.assertEqual(len(recs), 35)
        self.assertTrue(any(r["swing_status"] in ("Improving Momentum", "Strong Momentum", "Potential Breakout") for r in recs))

    # 5. Morning Buying Zone Alert Integration
    @patch("morning_buying_zone.send_telegram", return_value=True)
    def test_morning_alert_redesigned_format(self, mock_send):
        records = [
            {
                "Symbol": "KIMS", "CMP": 710.0, "Action": "Research Now",
                "Long-term Status": "Strong + Fair", "Swing Status": "Potential Breakout",
                "Risk-Reward Ratio": 2.86, "Action Reason": "Strong fundamentals + Potential Breakout",
                "Changed Today": "Yes",
            },
            {
                "Symbol": "HDFCBANK", "CMP": 871.0, "Action": "Watch",
                "Long-term Status": "Strong + Expensive", "Swing Status": "Strong Momentum",
                "Risk-Reward Ratio": 2.86, "Action Reason": "Quality business but expensive; watch dips",
                "Changed Today": "No",
            },
            {
                "Symbol": "BADCO", "CMP": 100.0, "Action": "Avoid",
                "Long-term Status": "Deteriorating", "Swing Status": "Downtrend",
                "Risk-Reward Ratio": 1.1, "Action Reason": "Deteriorating fundamentals in downtrend",
                "Changed Today": "No",
            },
        ]
        ok = send_telegram_morning_update(records, 25000.0, 0.5)
        self.assertTrue(ok)
        msg = mock_send.call_args[0][0]
        self.assertIn("MORNING GITHUB DATA SIGNAL UPDATE", msg)
        self.assertIn("RESEARCH NOW", msg)
        self.assertIn("KIMS", msg)
        self.assertIn("CHANGED TODAY", msg)
        self.assertIn("AVOID:</b> 1", msg)

    # 6. Strict Future Buy Isolation
    def test_future_buy_and_other_tabs_untouched(self):
        self.assertEqual(len(legacy_sheet_schema.LEGACY_GITHUB_DATA_COLS), 47)
        self.assertEqual(len(github_data_builder.GITHUB_DATA_COLS), 46)
        self.assertEqual(len(monthly_snapshot.GITHUB_DATA_HISTORY_HEADERS), 2 + 46)
        self.assertEqual(len(monthly_snapshot.FUTURE_BUY_HISTORY_HEADERS), 5 + 47)

        mock_sh = MagicMock()
        mock_ws = MagicMock()
        mock_ws.id = 99
        mock_sh.worksheet.return_value = mock_ws

        C_fb = legacy_sheet_schema.LEGACY_GITHUB_DATA_COLS
        fb_row = [""] * len(C_fb)
        fb_row[C_fb["symbol"]] = "KIMS"
        fb_row[C_fb["buying_zone"]] = "🟢 ACCUMULATE"
        fb_row[C_fb["action"]] = "BUY"
        fb_row[C_fb["total"]] = 78

        with patch("sheet_writer.clear_sheet_safe"), \
             patch("sheet_writer.update_sheet_safe") as mock_upd, \
             patch("sheet_writer.batch_update_safe") as mock_bat:
            future_buy_builder.write_future_buy_tab(mock_sh, [fb_row], tab_name="Future Buy")

        written = mock_upd.call_args_list[0][0][2]
        self.assertEqual(len(written[1]), 47)
        self.assertEqual(written[1][0], "Row #")
        self.assertIn("Buying Zone", written[1])
        self.assertIn("Total Score", written[1])
        reqs = mock_bat.call_args_list[-1][0][1]
        filters = [r["setBasicFilter"]["filter"]["range"]["endColumnIndex"] for r in reqs if "setBasicFilter" in r]
        self.assertEqual(filters[0], 47)

    def test_all_requested_columns_have_cell_colors(self):
        C = github_data_builder.GITHUB_DATA_COLS
        row = [""] * len(C)
        row[C["symbol"]] = "KIMS"
        row[C["long_term_status"]] = "Strong + Attractive"
        row[C["swing_status"]] = "Potential Breakout"
        row[C["action"]] = "Research Now"
        row[C["action_reason"]] = "Strong fundamentals + Potential Breakout"
        row[C["changed_today"]] = "Yes"
        row[C["cmp"]] = 700.0
        row[C["range_52w_pos_pct"]] = 82.0
        row[C["rev_growth_3y_cagr"]] = 18.0
        row[C["roe"]] = 20.0
        row[C["debt_eq"]] = 0.25
        row[C["quality_score"]] = 82
        row[C["pe"]] = 22.0
        row[C["fair_value_low"]] = 680.0
        row[C["fair_value_high"]] = 820.0
        row[C["prem_disc_fv_pct"]] = -6.67
        row[C["mcap"]] = 28000
        row[C["eps"]] = 32.0
        row[C["bv"]] = 160.0
        row[C["pb"]] = 4.38
        row[C["div_yield"]] = 0.5
        row[C["roa"]] = 8.5
        row[C["pat_growth_cagr"]] = 22.0
        row[C["cash_flow_check"]] = "Pass (FCF+)"
        row[C["main_risk"]] = "Slow growth (+1.1% rev CAGR)"

        reqs = sheet_formatter.build_github_data_format_requests(1, [row], start_row=0, tab_name="GITHUB DATA")
        colored_cols = {
            r["repeatCell"]["range"]["startColumnIndex"]
            for r in reqs
            if "repeatCell" in r
            and r["repeatCell"]["range"].get("startRowIndex") == 2
            and r["repeatCell"]["range"].get("endRowIndex") == 3
            and "backgroundColor" in r["repeatCell"]["cell"].get("userEnteredFormat", {})
        }
        expected_cols = [
            "action_reason", "range_52w_pos_pct", "rev_growth_3y_cagr", "roe",
            "debt_eq", "pe", "fair_value_low", "fair_value_high", "eps", "bv",
            "pb", "div_yield", "roa", "pat_growth_cagr", "cash_flow_check", "main_risk",
        ]
        for key in expected_cols:
            self.assertIn(C[key], colored_cols, f"Expected cell color for column '{key}'")

    def test_three_market_cap_sections_in_github_data_and_future_tabs(self):
        C_gh = github_data_builder.GITHUB_DATA_COLS
        gh_rows = []
        for sym, mcap in [("SMALL1", 1200), ("LARGE1", 80000), ("MID1", 12000), ("LARGE2", 30000)]:
            r = [""] * len(C_gh)
            r[C_gh["symbol"]] = sym
            r[C_gh["mcap"]] = mcap
            r[C_gh["long_term_status"]] = "Strong + Fair"
            r[C_gh["swing_status"]] = "Consolidation"
            r[C_gh["action"]] = "Watch"
            gh_rows.append(r)

        mock_sh = MagicMock()
        mock_ws = MagicMock()
        mock_ws.id = 77
        mock_sh.worksheet.return_value = mock_ws

        with patch("sheet_writer.clear_sheet_safe"), \
             patch("sheet_writer.update_sheet_safe") as mock_upd_gh, \
             patch("sheet_writer.batch_update_safe") as mock_bat_gh:
            github_data_builder.write_github_data(mock_sh, gh_rows, tab_name="GITHUB DATA")

        gh_written = mock_upd_gh.call_args_list[0][0][2]
        self.assertEqual([r[0] for r in gh_written[2:]], [1, 2, 3, 4, 5, 6, 7])
        gh_col1 = [r[1] for r in gh_written[2:]]
        self.assertEqual(gh_col1, [
            "LARGE CAP (≥ ₹25,000 Cr) — 2 Stocks",
            "LARGE1",
            "LARGE2",
            "MID CAP (₹5,000–24,999 Cr) — 1 Stock",
            "MID1",
            "SMALL CAP (< ₹5,000 Cr) — 1 Stock",
            "SMALL1",
        ])

        # Verify Future Buy & custom watchlist tab get identical 3 Market Cap sections + Row #
        C_fb = legacy_sheet_schema.LEGACY_GITHUB_DATA_COLS
        fb_rows = []
        for sym, mcap in [("FB_SMALL", "₹1,500 Cr"), ("FB_MID", "₹9,000 Cr"), ("FB_LARGE", "₹50,000 Cr")]:
            r = [""] * len(C_fb)
            r[C_fb["symbol"]] = sym
            r[C_fb["mcap"]] = mcap
            r[C_fb["buying_zone"]] = "🟢 ACCUMULATE"
            r[C_fb["action"]] = "BUY"
            fb_rows.append(r)

        for tab in ("Future Buy", "Watchlist"):
            with patch("sheet_writer.clear_sheet_safe"), \
                 patch("sheet_writer.update_sheet_safe") as mock_upd_fb, \
                 patch("sheet_writer.batch_update_safe"):
                future_buy_builder.write_future_buy_tab(mock_sh, fb_rows, tab_name=tab)
            fb_written = mock_upd_fb.call_args_list[0][0][2]
            self.assertEqual([r[0] for r in fb_written[2:]], [1, 2, 3, 4, 5, 6])
            fb_col1 = [r[1] for r in fb_written[2:]]
            self.assertEqual(fb_col1, [
                "LARGE CAP (≥ ₹25,000 Cr) — 1 Stock",
                "FB_LARGE",
                "MID CAP (₹5,000–24,999 Cr) — 1 Stock",
                "FB_MID",
                "SMALL CAP (< ₹5,000 Cr) — 1 Stock",
                "FB_SMALL",
            ])

        # Verify section banner rows are skipped when seeding signals from sheet
        mock_ws.get_all_values.return_value = gh_written
        seeded = github_data_signals.seed_prev_signals_from_sheet(mock_sh, tab_name="GITHUB DATA")
        self.assertEqual(set(seeded.keys()), {"LARGE1", "LARGE2", "MID1", "SMALL1"})


if __name__ == "__main__":
    unittest.main()
