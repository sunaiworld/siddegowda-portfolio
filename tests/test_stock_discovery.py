"""
Comprehensive unit, validation, backtest, and isolation tests for `stock_discovery/`.
Ensures all 7 phases work deterministically and zero existing portfolio tabs/files are modified.
"""

import csv
import os
import shutil
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import numpy as np
import pandas as pd

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)
sys.path.insert(0, os.path.join(REPO_ROOT, "src"))

from stock_discovery.config import DISCOVERY_TABS, LONGTERM_WEIGHTS, SWING_WEIGHTS
from stock_discovery.dashboard.google_sheets_writer import write_all_discovery_tabs
from stock_discovery.dashboard.telegram_notifier import build_discovery_telegram_message
from stock_discovery.data.data_validation import validate_fundamental_data, validate_price_data
from stock_discovery.data.events_monitor import collect_events_and_risks
from stock_discovery.data.market_regime import analyze_market_regime
from stock_discovery.fundamental.financial_ratios import classify_business_type, compute_fundamental_ratios
from stock_discovery.fundamental.longterm_scanner import classify_longterm_candidate, scan_longterm_universe
from stock_discovery.fundamental.valuation import compute_sector_peer_medians, evaluate_valuation
from stock_discovery.history.backtester import run_swing_backtest
from stock_discovery.history.signal_tracking import update_signal_history
from stock_discovery.scoring.swing_score import compute_swing_score
from stock_discovery.technical.indicators import compute_indicators
from stock_discovery.technical.relative_strength import compute_relative_strength
from stock_discovery.technical.swing_scanner import classify_swing_setup, compute_swing_trade_plan, scan_swing_universe
from stock_discovery.universe.nifty500 import load_point_in_time_universe, parse_nifty500_csv, refresh_nifty500_universe


class MockWS:
    def __init__(self, title):
        self.title = title
        self.id = abs(hash(title)) % 10000
        self.data = []

    def clear(self):
        self.data = []

    def update(self, *args, **kwargs):
        if len(args) >= 2 and isinstance(args[1], list):
            self.data = args[1]
        elif "values" in kwargs:
            self.data = kwargs["values"]


class MockSH:
    def __init__(self):
        self.sheets = {
            "Portfolio": MockWS("Portfolio"),
            "GITHUB DATA": MockWS("GITHUB DATA"),
            "Future Buy": MockWS("Future Buy"),
        }
        self.sheets["Portfolio"].data = [["KEEP_PORTFOLIO"]]
        self.sheets["GITHUB DATA"].data = [["KEEP_GITHUB_DATA"]]
        self.sheets["Future Buy"].data = [["KEEP_FUTURE_BUY"]]

    def worksheet(self, title):
        if title not in self.sheets:
            raise Exception(f"Missing {title}")
        return self.sheets[title]

    def add_worksheet(self, title, rows=100, cols=20):
        ws = MockWS(title)
        self.sheets[title] = ws
        return ws

    def del_worksheet(self, ws):
        self.sheets.pop(ws.title, None)


class TestStockDiscovery(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_weights_sum_to_100(self):
        self.assertEqual(sum(SWING_WEIGHTS.values()), 100.0)
        self.assertEqual(sum(LONGTERM_WEIGHTS.values()), 100.0)

    def test_nifty500_universe_filtering_migrations_and_diffs(self):
        csv_text = (
            "Company Name,Industry,Symbol,Series,ISIN Code\n"
            "Zomato Ltd,Consumer Services,ZOMATO,EQ,INE758T01015\n"
            "Tata Consultancy Services,Information Technology,TCS,EQ,INE467B01029\n"
            "Suspended Co,Chemicals,SUSPCO,BZ,INE000A01010\n"
            "Bad Row,Services,DUMMY TEST,EQ,INE111A01010\n"
        )
        recs = parse_nifty500_csv(csv_text, as_of_date="2026-12-22")
        syms = [r["Symbol"] for r in recs]
        self.assertEqual(syms, ["ETERNAL", "TCS"])

        # Diff tracking
        cur_csv = os.path.join(self.tmp, "cur.csv")
        hist_csv = os.path.join(self.tmp, "hist.csv")
        chg_csv = os.path.join(self.tmp, "chg.csv")
        with open(cur_csv, "w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=["Symbol", "Company Name", "Industry", "Series", "ISIN Code", "Last Updated"])
            w.writeheader()
            w.writerow({"Symbol": "OLDCO", "Company Name": "Old", "Industry": "IT", "Series": "EQ", "ISIN Code": "INE001A01011", "Last Updated": "2026-11-01"})

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        # Build 460 valid rows so threshold passes
        bulk_lines = ["Company Name,Industry,Symbol,Series,ISIN Code"] + [
            f"Co {i},Information Technology,SYM{i:03d},EQ,INE{i:03d}A01011" for i in range(460)
        ]
        mock_resp.text = "\n".join(bulk_lines)
        mock_sess = MagicMock()
        mock_sess.get.return_value = mock_resp

        recs2, meta = refresh_nifty500_universe(
            as_of_date="2026-12-22",
            current_csv=cur_csv,
            history_csv=hist_csv,
            changes_csv=chg_csv,
            session=mock_sess,
        )
        self.assertEqual(len(recs2), 460)
        self.assertIn("OLDCO", meta["removed"])
        self.assertIn("SYM000", meta["added"])

        pit_recs, is_pit, pit_dt = load_point_in_time_universe("2026-12-25", history_csv=hist_csv, fallback_csv=cur_csv)
        self.assertTrue(is_pit)
        self.assertEqual(pit_dt, "2026-12-22")
        self.assertEqual(len(pit_recs), 460)

    def test_validation_never_invents_missing_data(self):
        pv_empty = validate_price_data("EMPTY", pd.DataFrame())
        self.assertFalse(pv_empty["valid"])
        self.assertEqual(pv_empty["price_confidence"], "Low")

        fv_missing = validate_fundamental_data("PARTIAL", {"pe": 20.0, "mcap_cr": 15000})
        self.assertFalse(fv_missing["has_fundamentals"])
        self.assertEqual(fv_missing["reporting_period"], "N/A")
        self.assertIn("ROE", fv_missing["missing_fields"])

    def test_swing_scanner_indicators_regime_and_backtest(self):
        dates = pd.bdate_range("2025-01-01", periods=260)
        base = [100.0 + np.sin(i / 6.0) * 1.5 for i in range(215)]
        rally = []
        px = 101.0
        for j in range(45):
            px += 0.9 if (j % 4 != 3) else -0.35
            rally.append(round(px, 2))
        prices = np.array(base + rally)
        vol = np.array([100000.0] * 255 + [220000.0] * 5)

        leader_df = pd.DataFrame({
            "Open": prices * 0.995,
            "High": prices * 1.01,
            "Low": prices * 0.99,
            "Close": prices,
            "Volume": vol,
            "TurnoverLacs": vol * prices / 1e5,
            "DelivPct": np.array([58.0] * 260),
        }, index=dates)

        flat_px = np.array([20000.0] * 260)
        n50_df = pd.DataFrame({"Close": flat_px, "High": flat_px, "Low": flat_px, "Volume": np.zeros(260)}, index=dates)
        idx_map = {"IDX:Nifty 50": n50_df, "IDX:Nifty 500": n50_df, "IDX:Nifty IT": n50_df}
        ohlcv_map = {"LEADER": leader_df}
        universe = [{"Symbol": "LEADER", "Company Name": "Leader Co", "Industry": "Information Technology"}]

        ind = compute_indicators(leader_df)
        self.assertGreater(ind["cmp"], ind["dma200"])
        self.assertEqual(ind["deliv_pct"], 58.0)

        regime = analyze_market_regime(idx_map, {"LEADER": ind})
        self.assertIn(regime["regime"], ("Bullish", "Neutral", "Bearish"))

        pv_map = {"LEADER": validate_price_data("LEADER", leader_df, target_date_str=dates[-1].strftime("%Y-%m-%d"))}
        sw = scan_swing_universe(universe, ohlcv_map, idx_map, regime, pv_map)
        self.assertEqual(len(sw), 1)
        self.assertGreaterEqual(sw[0]["swing_score"], 65.0)
        self.assertIn(sw[0]["classification"], ("Breakout Watch", "Relative Strength Leader", "Pullback Opportunity", "Consolidation"))
        self.assertGreater(sw[0]["rr_ratio"], 2.0)

        bt = run_swing_backtest(universe, ohlcv_map, idx_map, step_days=10, min_history_bars=210, report_path=os.path.join(self.tmp, "bt.json"))
        self.assertGreater(bt["eval_dates_count"], 1)
        self.assertIn("score_80_plus", bt)
        self.assertIn("longterm_backtest_limitation", bt)

    def test_longterm_bank_vs_nonfinancial_and_events(self):
        bank_f = {
            "sector": "Financial Services",
            "industry": "Banks - Regional",
            "mcap_cr": 120000.0,
            "pe": 14.0,
            "pb": 2.1,
            "eps": 60.0,
            "bv": 400.0,
            "roe": 17.5,
            "roa": 1.8,
            "debt_eq": 8.5,
            "rev_history": {"2023": 1000, "2024": 1200, "2025": 1450},
            "ni_history": {"2023": 200, "2024": 250, "2025": 310},
            "equity_history": {"2023": 1300, "2024": 1500, "2025": 1750},
            "reporting_period": "2026-09-30",
            "fetched_date": "2026-12-22",
        }
        r_bank = compute_fundamental_ratios(bank_f, "Financial Services")
        self.assertEqual(r_bank["business_type"], "FINANCIAL_LENDER")
        self.assertIsNone(r_bank["debt_eq"])

        lt = scan_longterm_universe(
            [{"Symbol": "GOOD_BANK", "Company Name": "Good Bank", "Industry": "Financial Services"}],
            {"GOOD_BANK": bank_f},
            {"GOOD_BANK": 840.0},
            {"GOOD_BANK": validate_fundamental_data("GOOD_BANK", bank_f, "2026-12-22")},
        )
        self.assertEqual(len(lt), 1)
        self.assertGreaterEqual(lt[0]["longterm_score"], 65.0)

        evs, high_evs = collect_events_and_risks(
            ["GOOD_BANK", "RISKY"],
            {"RISKY": [{"date": "2026-12-22", "subject": "Resignation of Statutory Auditor", "detail": ""}]},
            lt,
        )
        self.assertEqual(evs["RISKY"][0]["status"], "Confirmed (NSE)")
        self.assertEqual(evs["RISKY"][0]["severity"], "HIGH")

    def test_sheets_writer_and_telegram_preserve_existing_tabs(self):
        sh = MockSH()
        sig_csv = os.path.join(self.tmp, "sig.csv")
        dates = pd.bdate_range("2026-08-01", periods=30)
        df = pd.DataFrame({"Close": np.linspace(100, 120, 30)}, index=dates)
        regime = {
            "regime": "Bullish", "swing_guidance": "Follow trend", "nifty50_cmp": 24500,
            "nifty50_dma50": 24000, "nifty50_dma200": 23500, "nifty50_1m_pct": 2.5,
            "nifty500_1m_pct": 2.8, "midcap150_1d_pct": 0.6, "smallcap250_1d_pct": 0.8,
            "ad_ratio": 1.6, "advances": 310, "declines": 190, "pct_above_50dma": 62.0,
            "pct_above_200dma": 68.0, "sector_ranking": [{"sector_index": "Nifty IT", "ret_1w": 1.5, "ret_1m": 4.2, "ret_3m": 8.5, "rs_vs_nifty50_1m": 1.7}],
        }
        sw = [{
            "symbol": "TCS", "company": "TCS Ltd", "nse_industry": "Information Technology",
            "swing_score": 82.0, "classification": "Breakout Watch", "cmp": 3900.0,
            "day_chg_pct": 1.8, "return_1m": 6.5, "return_3m": 14.0,
            "rs_nifty50_1m": 4.0, "rs_nifty500_3m": 10.5, "rs_sector_1m": 2.3, "sector_index": "Nifty IT",
            "pct_above_20ema": 2.1, "pct_above_50ema": 4.5, "pct_above_200dma": 10.2, "pct_from_52w_high": -3.0,
            "rsi": 62.0, "macd_hist": 12.0, "vol_ratio_1d_20d": 1.6, "vol_ratio_5d_20d": 1.3,
            "deliv_pct": 56.0, "avg20_turnover_cr": 450.0, "atr_pct": 1.6, "base_tightness_pct": 7.5,
            "entry_zone": "₹3,860–₹3,939", "stop_loss": 3740.0, "target": 4680.0, "rr_ratio": 4.88,
            "rs_score": 20.0, "trend_score": 18.0, "volume_score": 16.0, "breakout_score": 12.0, "liquidity_score": 10.0, "mkt_sector_score": 6.0,
            "price_confidence": "High",
        }]
        lt = [{
            "symbol": "TCS", "company": "TCS Ltd", "nse_industry": "Information Technology",
            "business_type": "NON_FINANCIAL", "longterm_score": 78.0, "longterm_score_display": 78.0,
            "classification": "Quality Compounders", "mcap_cr": 1400000.0, "cmp": 3900.0,
            "rev_cagr_3y": 11.5, "rev_cagr_5y": None, "ebitda_cagr_3y": 12.0, "pat_cagr_3y": 13.0, "pat_1y_yoy": 14.0,
            "earnings_accel": 1.0, "roce_3y_avg": 45.0, "roe_3y_avg": 42.0, "roa": 25.0, "opm_pct": 25.0, "opm_delta_pct": 1.0,
            "cfo_pat_ratio": 1.05, "fcf_positive": True, "debt_eq": 0.05, "interest_coverage": 40.0,
            "pe": 28.0, "peer_pe": 30.0, "pb": 12.0, "peer_pb": 10.0, "ev_ebitda": 20.0,
            "fair_value": 4250.0, "upside_pct": 9.0, "valuation_verdict": "Fair",
            "promoter_holding_pct": 72.0, "institutional_holding_pct": 20.0,
            "reporting_period": "2026-09-30", "coverage_pct": 100.0, "fundamental_confidence": "High",
        }]

        sig_recs, improving = update_signal_history("2026-08-10", sw, lt, regime, {"TCS": df}, {"IDX:Nifty 50": df}, csv_path=sig_csv)
        self.assertGreaterEqual(len(sig_recs), 2)

        # Include one Small Cap candidate to confirm Small Cap stocks/banner are excluded from Dashboard, Swing & LT Scanners
        sw_with_small = sw + [{**sw[0], "symbol": "TINYCAP", "mcap_cr": 2000.0}]
        lt_with_small = lt + [{**lt[0], "symbol": "TINYCAP", "mcap_cr": 2000.0}]
        imp_with_small = list(improving or []) + [{"symbol": "TINYCAP", "scanner": "Swing", "prev_score": 60, "curr_score": 82, "delta": 22, "classification": "Breakout Watch"}]
        ev_with_small = [
            {"symbol": "TCS", "date": "2026-12-22", "event_type": "Results", "status": "Confirmed (NSE)", "severity": "LOW", "summary": "Quarterly results"},
            {"symbol": "TINYCAP", "date": "2026-12-22", "event_type": "Audit", "status": "Confirmed (NSE)", "severity": "HIGH", "summary": "Small cap alert"},
        ]

        # Pre-seed deprecated Stock Research to confirm cleanup works without touching portfolio tabs
        sh.add_worksheet("Stock Research")

        with patch("sheet_writer.batch_update_safe") as mock_batch:
            write_all_discovery_tabs(
                sh, "2026-12-22", regime, sw_with_small, lt_with_small, imp_with_small, {}, ev_with_small, sig_recs,
                {"universe_count": 500, "price_valid_count": 495, "fund_cached_count": 100, "delivery_count": 495},
            )

        dash_syms = [r[0] for r in sh.sheets["Stock Dashboard"].data if r]
        self.assertNotIn("TINYCAP", dash_syms)

        for tab in DISCOVERY_TABS:
            self.assertIn(tab, sh.sheets)
        self.assertNotIn("Stock Research", sh.sheets)
        # Verify every remaining new tab emits updateCells coloring covering every single column
        all_reqs = [req for call in mock_batch.call_args_list for req in call[0][1]]
        update_cells_reqs = [r["updateCells"] for r in all_reqs if "updateCells" in r]
        expected_col_widths_by_ws = {
            sh.sheets["Swing Scanner"].id: 36,
            sh.sheets["Long Term Scanner"].id: 35,
            sh.sheets["Signal History"].id: 16,
        }
        seen_widths = {}
        for uc in update_cells_reqs:
            sid = uc["range"]["sheetId"]
            for row_obj in uc["rows"]:
                seen_widths[sid] = max(seen_widths.get(sid, 0), len(row_obj["values"]))
                for cell in row_obj["values"]:
                    self.assertIn("backgroundColor", cell["userEnteredFormat"])
                    self.assertIn("foregroundColor", cell["userEnteredFormat"]["textFormat"])
        for sid, exp_w in expected_col_widths_by_ws.items():
            self.assertEqual(seen_widths.get(sid), exp_w)
        # Stock Dashboard also receives updateCells across its sub-tables
        self.assertGreater(seen_widths.get(sh.sheets["Stock Dashboard"].id, 0), 0)

        # Verify Large/Mid Cap banners only (no Small Cap, no Confidence), CMP ordering, and Row #
        sw_hdr = sh.sheets["Swing Scanner"].data[0]
        self.assertEqual(sw_hdr.index("CMP") + 1, sw_hdr.index("Entry Zone"))
        self.assertNotIn("Confidence", sw_hdr)

        lt_hdr = sh.sheets["Long Term Scanner"].data[0]
        self.assertEqual(lt_hdr.index("CMP") + 1, lt_hdr.index("Fair Value"))
        self.assertNotIn("Confidence", lt_hdr)

        for tab_name in ("Swing Scanner", "Long Term Scanner"):
            tdata = sh.sheets[tab_name].data
            self.assertEqual(tdata[0][0], "Row #")
            banners = [r[1] for r in tdata[1:] if str(r[1]).startswith(("LARGE CAP", "MID CAP", "SMALL CAP"))]
            self.assertEqual(len(banners), 2, f"Expected only Large & Mid Cap banners in {tab_name}, got {banners}")
            self.assertNotIn("TINYCAP", [r[1] for r in tdata[1:]])
            self.assertEqual([r[0] for r in tdata[1:]], list(range(1, len(tdata))))

        # Existing tabs completely untouched
        self.assertEqual(sh.sheets["Portfolio"].data, [["KEEP_PORTFOLIO"]])
        self.assertEqual(sh.sheets["GITHUB DATA"].data, [["KEEP_GITHUB_DATA"]])
        self.assertEqual(sh.sheets["Future Buy"].data, [["KEEP_FUTURE_BUY"]])

        tg = build_discovery_telegram_message("2026-12-22", regime, sw, lt, improving, [])
        self.assertIn("NSE 500 STOCK DISCOVERY", tg)
        self.assertIn("TCS", tg)


if __name__ == "__main__":
    unittest.main()
