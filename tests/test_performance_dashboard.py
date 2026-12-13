import os
import sys
import unittest
from datetime import date, datetime
from unittest.mock import MagicMock

import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import father_sold_analysis as fsa
import performance_dashboard as pdash
import portfolio_analytics


class TestPerformanceDashboard(unittest.TestCase):

    def test_dividend_loaders_real_files_reconcile(self):
        s_div = pdash.load_sunai_equity_dividends()
        f_div = pdash.load_dad_equity_dividends()

        self.assertEqual(s_div["count"], 982)
        self.assertAlmostEqual(s_div["total_gross"], 338745.30, places=2)
        self.assertIsNone(s_div["total_net"])

        self.assertEqual(f_div["count"], 219)
        self.assertAlmostEqual(f_div["total_gross"], 71869.05, places=2)
        self.assertIsNone(f_div["total_net"])

    def test_no_double_counting_partial_sale_and_benchmark_math(self):
        # Buy 100 shares @ 100 on 2024-01-01 (cost 10,000)
        # Sell 40 shares @ 150 on 2025-01-01 (proceeds 6,000 -> +2,000 realised)
        # Open = 60 shares, valued at CMP = 120 on 2026-01-01 (7,200 -> +1,200 unrealised)
        orders = [
            {
                "order_id": "1", "symbol": "ALPHA", "raw_symbol": "ALPHA", "stock_name": "Alpha",
                "series": "EQ", "action": "BUY", "qty": 100.0, "value": 10000.0,
                "dt": datetime(2024, 1, 1), "date": date(2024, 1, 1), "date_iso": "2024-01-01", "source": "t",
            },
            {
                "order_id": "2", "symbol": "ALPHA", "raw_symbol": "ALPHA", "stock_name": "Alpha",
                "series": "EQ", "action": "SELL", "qty": 40.0, "value": 6000.0,
                "dt": datetime(2025, 1, 1), "date": date(2025, 1, 1), "date_iso": "2025-01-01", "source": "t",
            },
            # Also hold SILVERBEES (must be excluded from Equity ledger!)
            {
                "order_id": "3", "symbol": "SILVERBEES", "raw_symbol": "SILVERBEES", "stock_name": "Silver",
                "series": "EQ", "action": "BUY", "qty": 10.0, "value": 1000.0,
                "dt": datetime(2025, 1, 1), "date": date(2025, 1, 1), "date_iso": "2025-01-01", "source": "t",
            },
        ]
        sold_res = fsa.analyze_sold_orders(orders)
        # Verify SILVERBEES not in equity ledger
        ledger = pdash._build_equity_ledger(orders, exclude_symbols=pdash.NON_INDIAN_EQUITY_ETFS)
        self.assertEqual(set(ledger["open_holdings"].keys()), {"ALPHA"})
        self.assertAlmostEqual(ledger["open_holdings"]["ALPHA"]["qty"], 60.0)
        self.assertAlmostEqual(ledger["open_holdings"]["ALPHA"]["cost"], 6000.0)

        # Synthetic constant +10% p.a. index on 365-day calendar
        idx = pd.Series({
            date(2024, 1, 1): 100.0,
            date(2025, 1, 1): 110.0,
            date(2026, 1, 1): 121.0,
        })
        ref = {
            "yf": {"^NSEI": idx},
            "tri": {"Nifty 50": idx},
            "derived_inr": {},
            "valuation_date": date(2026, 1, 1),
        }
        acct = pdash._analyze_account_performance(
            account_label="Test",
            orders=orders,
            sold_analysis=sold_res,
            div_data={"records": [{"symbol": "ALPHA", "date": date(2025, 7, 1), "amount": 500.0}], "by_symbol": {"ALPHA": 500.0}},
            prices={"ALPHA": 120.0, "SILVERBEES": 110.0},
            ref_data=ref,
            val_date=date(2026, 1, 1),
            history_notes=["Test note"],
        )
        # Open: -6000 on 2024-01-01, +7200 on 2026-01-01 (731 days / 365) -> ~9.52%
        self.assertAlmostEqual(acct["sold_pnl"], 2000.0)
        self.assertAlmostEqual(acct["open_pnl"], 1200.0)
        self.assertAlmostEqual(acct["overall_pnl"], 3200.0)
        self.assertAlmostEqual(acct["overall_pnl_with_div"], 3700.0)
        self.assertGreater(acct["overall_div_xirr"], acct["overall_xirr"])

        nifty_b = next(b for b in acct["benchmarks"] if b["name"] == "Nifty 50")
        self.assertAlmostEqual(nifty_b["tri_xirr"] * 100, 10.0, places=1)
        mid_b = next(b for b in acct["benchmarks"] if b["name"] == "Nifty Midcap 150")
        # Missing series must stay None (never estimated)
        self.assertIsNone(mid_b["tri_xirr"])

        # Tracked ETFs: SILVERBEES held, GOLDBEES & MON100 Not Held
        etf_map = {e["symbol"]: e for e in acct["etfs"]}
        self.assertTrue(etf_map["SILVERBEES"]["held"])
        self.assertAlmostEqual(etf_map["SILVERBEES"]["unrealised_pnl"], 100.0)
        self.assertFalse(etf_map["GOLDBEES"]["held"])
        self.assertFalse(etf_map["MON100"]["held"])

    def test_mon100_currency_fx_decomposition(self):
        orders = [
            {
                "order_id": "1", "symbol": "MON100", "raw_symbol": "MON100", "stock_name": "MON100",
                "series": "EQ", "action": "BUY", "qty": 10.0, "value": 8000.0,
                "dt": datetime(2025, 1, 1), "date": date(2025, 1, 1), "date_iso": "2025-01-01", "source": "t",
            }
        ]
        # FX weakens from 80 to 88 (+10% USD tailwind); NDX stays flat 100->110 (+10% USD return) -> ~+21% INR return
        fx = pd.Series({date(2025, 1, 1): 80.0, date(2026, 1, 1): 88.0})
        ndx_usd = pd.Series({date(2025, 1, 1): 100.0, date(2026, 1, 1): 110.0})
        ndx_inr = fx * ndx_usd
        ref = {
            "yf": {"^NDX": ndx_usd},
            "derived_inr": {"FX": fx, "^NDX": ndx_inr},
        }
        etfs = {
            e["symbol"]: e for e in pdash._compute_etf_section(
                orders, {}, [], {"MON100": 968.0}, ref, date(2026, 1, 1)
            )
        }
        m = etfs["MON100"]
        self.assertTrue(m["held"])
        self.assertAlmostEqual(m["xirr"] * 100, 21.0, places=1)
        self.assertAlmostEqual(m["bench_xirr"] * 100, 21.0, places=1)
        self.assertIn("FX tailwind", m["notes"])
        self.assertIn("^NDX USD XIRR 10.00%", m["notes"])

    def test_real_ledgers_and_dashboard_rendering(self):
        s_orders = fsa.load_sunai_stock_orders()
        f_orders = fsa.load_father_stock_orders()
        s_ledger = pdash._build_equity_ledger(s_orders, exclude_symbols=pdash.NON_INDIAN_EQUITY_ETFS)
        f_ledger = pdash._build_equity_ledger(f_orders, exclude_symbols=pdash.NON_INDIAN_EQUITY_ETFS)

        # Confirm commodity/international ETFs are excluded from Indian equity ledger
        for ex in pdash.NON_INDIAN_EQUITY_ETFS:
            self.assertNotIn(ex, s_ledger["open_holdings"])
            self.assertNotIn(ex, f_ledger["open_holdings"])

        # Confirm corporate mergers resolved cleanly so EQUITAS & MINDTREE are not orphaned
        self.assertNotIn("EQUITAS", s_ledger["open_holdings"])
        self.assertNotIn("MINDTREE", s_ledger["open_holdings"])
        self.assertIn("LTM", s_ledger["open_holdings"])

        # Render onto mocked Dashboard tab without error
        mock_ws = MagicMock()
        mock_ws.id = 999
        mock_sh = MagicMock()
        mock_sh.worksheet.return_value = mock_ws
        mock_sh.fetch_sheet_metadata.return_value = {"sheets": []}

        minimal_dash = {
            "portfolio_value": 100000.0, "invested_value": 90000.0, "total_pnl": 10000.0,
            "return_pct": 11.11, "portfolio_beta": 0.85, "portfolio_xirr": 12.0,
            "div_income": 1000.0, "sector_alloc": [["IT", 100000.0, 100.0]],
            "positions": [["TCS", 100000.0, 100.0, ""]], "num_holdings": 1, "top5_weight": 100.0,
        }
        dummy_prices = {s: 100.0 for s in (set(s_ledger["open_holdings"]) | set(f_ledger["open_holdings"]) | {"SILVERBEES", "GOLDBEES", "MON100"})}
        dummy_idx = pd.Series({date(2022, 1, 1): 100.0, date(2026, 12, 11): 150.0})
        dummy_ref = {
            "yf": {b["price_ticker"]: dummy_idx for b in pdash.BENCHMARK_SPECS} | {"^NDX": dummy_idx},
            "tri": {b["name"]: dummy_idx for b in pdash.BENCHMARK_SPECS},
            "derived_inr": {"FX": pd.Series({date(2022, 1, 1): 80.0, date(2026, 12, 11): 90.0}), "SI=F": dummy_idx, "GC=F": dummy_idx, "^NDX": dummy_idx * 85.0},
            "valuation_date": date(2026, 12, 11),
        }
        perf = pdash.compute_sunai_and_dad_performance(prices=dummy_prices, ref_data=dummy_ref)
        portfolio_analytics.write_dashboard_tab(mock_sh, minimal_dash, perf_dashboard=perf)
        mock_ws.update.assert_called_once()
        written_rows = mock_ws.update.call_args[0][1]
        flat = "\n".join(str(c) for r in written_rows for c in r)
        self.assertIn("SUNAI – ZERODHA INVESTMENT PERFORMANCE DASHBOARD", flat)
        self.assertIn("DAD – GROWW INVESTMENT PERFORMANCE DASHBOARD", flat)
        self.assertIn("Not Held", flat)


if __name__ == "__main__":
    unittest.main()
