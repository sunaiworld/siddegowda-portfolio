import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

import valuation_volatility as vv
import github_data_builder
import future_buy_builder
import sheet_formatter
import monthly_snapshot


class TestValuationFramework(unittest.TestCase):

    def _indian_benchmarks(self):
        return {
            "NIFTY50": {"name": "Nifty 50", "ret_1m": -2.5, "ret_3m": -4.0, "dd_52w": -7.5, "vol_20d": 15.0, "vol_1y": 14.0},
            "NIFTY500": {"name": "Nifty 500", "ret_1m": -3.2, "ret_3m": -5.5, "dd_52w": -9.0, "vol_20d": 16.0, "vol_1y": 15.0},
            "SECTOR_INDICES": {
                "^CNXIT": {"name": "Nifty IT", "ret_1m": -6.0, "ret_3m": -8.0, "dd_52w": -14.0, "vol_20d": 21.0, "vol_1y": 19.0},
                "^NSEBANK": {"name": "Nifty Bank", "ret_1m": -1.5, "ret_3m": 2.0, "dd_52w": -4.0, "vol_20d": 14.0, "vol_1y": 14.0},
            },
        }

    def test_undervalued_quality_compounder(self):
        f = {
            "sector": "Technology", "industry": "Information Technology Services", "currency": "INR",
            "pe": 18.4, "forward_pe": 16.4, "eps": 142.6, "forward_eps": 160.6,
            "roe": 45.0, "roce": 50.0, "ocf": 529e9, "fcf": 394e9, "debt_eq": 9.8,
            "earnings_growth": 15.0, "yf_rev_growth": 11.2, "analyst_count": 35,
            "shares_outstanding": 3.61e9,
            "ni_history": {"2023": 421e9, "2024": 459e9, "2025": 485e9, "2026": 492e9},
        }
        tech = {
            "fy_price_stats": {
                "2023": {"median": 2900, "min": 2600, "max": 3300},
                "2024": {"median": 3150, "min": 2800, "max": 3850},
                "2025": {"median": 3800, "min": 3300, "max": 4200},
                "2026": {"median": 3050, "min": 2300, "max": 3450},
            },
            "vol_1y": 21.0, "vol_20d": 19.0, "vol_ratio": 0.9, "beta_nifty": 0.65,
            "pct_high": -18.0, "max_dd_1y": -20.0, "return_1m": -4.0,
            "support_zone": 2450.0, "resistance_zone": 2850.0,
        }
        res = vv.assess_valuation("TCS", 2630.0, f, tech=tech, rev_gr=11.2, archetype="QUALITY_GROWTH")
        self.assertIn(res["label"], ("Undervalued", "Deeply Undervalued"))
        self.assertIn("PE 18.4x", res["text"])
        self.assertIn("Fwd 16.4x", res["text"])
        self.assertIsNotNone(res["hist_pe_median"])
        self.assertGreater(res["mos_pct"], 10.0)

    def test_forward_pe_trap_flagged_when_earnings_contracting(self):
        # Optically low forward PE (12x vs trailing 18x), but earnings and revenue shrinking
        f = {
            "sector": "Industrials", "industry": "Building Products", "currency": "INR",
            "pe": 18.0, "forward_pe": 12.0, "eps": 100.0, "forward_eps": 150.0,
            "roe": 12.0, "ocf": -50.0, "fcf": -100.0, "debt_eq": 80.0,
            "earnings_growth": -25.0, "yf_rev_growth": -8.0, "analyst_count": 2,
            "ni_history": {"2023": 140, "2024": 125, "2025": 95},
        }
        res = vv.assess_valuation("TRAPCO", 1800.0, f, tech={}, rev_gr=-8.0, archetype="INDUSTRIAL_CAPEX")
        self.assertTrue(res["fwd_trap"])
        self.assertEqual(res["reliability"], "Low")
        self.assertIn("unverified", res["text"].lower())

    def test_extremely_overvalued_stock(self):
        f = {
            "sector": "Basic Materials", "industry": "Specialty Chemicals", "currency": "INR",
            "pe": 58.0, "forward_pe": 48.0, "eps": 21.4, "forward_eps": 25.0,
            "roe": 14.0, "ocf": 100.0, "fcf": 50.0, "earnings_growth": 5.0,
        }
        res = vv.assess_valuation("ASTRAL", 1250.0, f, tech={}, rev_gr=4.0, archetype="INDUSTRIAL_CAPEX")
        self.assertEqual(res["label"], "Extremely Overvalued")
        self.assertLess(res["mos_pct"], -35.0)

    def test_bank_pb_roe_valuation(self):
        f = {
            "sector": "Financial Services", "industry": "Banks - Regional", "currency": "INR",
            "pe": 19.1, "forward_pe": 14.3, "eps": 45.8, "forward_eps": 61.3, "bv": 394.8, "pb": 2.21,
            "roe": 16.5, "roa": 1.66, "earnings_growth": 21.0, "analyst_count": 40,
        }
        res = vv.assess_valuation("HDFCBANK", 874.0, f, tech={}, rev_gr=18.0, archetype="FINANCIAL_BANK")
        self.assertIn(res["label"], ("Fairly Valued", "Undervalued"))
        self.assertIn("P/B", res["text"])

    def test_etf_and_missing_eps_return_cannot_determine(self):
        etf_res = vv.assess_valuation("NIFTYBEES", 260.0, {}, archetype="ETF")
        self.assertEqual(etf_res["label"], "Cannot Determine")
        self.assertIn("Insufficient Data", etf_res["text"])

        loss_res = vv.assess_valuation("LOSSCO", 100.0, {"pe": None, "eps": -5.0, "bv": None}, archetype="QUALITY_GROWTH")
        self.assertEqual(loss_res["label"], "Cannot Determine")
        self.assertIn("Insufficient Data", loss_res["text"])


class TestVolatilityAndDecisionFramework(unittest.TestCase):

    def _indian_benchmarks(self):
        return {
            "NIFTY50": {"name": "Nifty 50", "ret_1m": -2.0, "ret_3m": -4.0, "dd_52w": -9.0, "vol_20d": 15.0, "vol_1y": 14.0},
            "NIFTY500": {"name": "Nifty 500", "ret_1m": -3.5, "ret_3m": -5.5, "dd_52w": -10.5, "vol_20d": 16.0, "vol_1y": 15.0},
            "SECTOR_INDICES": {
                "^CNXIT": {"name": "Nifty IT", "ret_1m": -7.0, "ret_3m": -10.0, "dd_52w": -16.0, "vol_20d": 22.0, "vol_1y": 20.0},
            },
        }

    def test_indian_stock_uses_indian_benchmarks_not_qqq(self):
        f = {"sector": "Technology", "industry": "Software - Infrastructure", "currency": "INR"}
        tech = {
            "vol_1y": 28.0, "vol_20d": 30.0, "vol_ratio": 1.07, "beta_nifty": 1.05,
            "pct_high": -19.0, "max_dd_1y": -22.0, "return_1m": -5.0,
            "support_zone": 1400.0, "resistance_zone": 1700.0,
        }
        val_res = {"label": "Undervalued", "reliability": "High"}
        res = vv.assess_volatility(
            "INFY", 1500.0, f=f, tech=tech, archetype="QUALITY_GROWTH",
            benchmark_ctx=self._indian_benchmarks(), valuation_result=val_res
        )
        self.assertEqual(res["label"], "Moderate Volatility")
        self.assertNotIn("QQQ", res["text"])
        self.assertTrue("Nifty" in res["text"])
        self.assertIn("Attractive staggered accumulation", res["text"])

    def test_deeply_undervalued_extreme_volatility_triggers_investigate(self):
        f = {"sector": "Financial Services", "industry": "Credit Services", "currency": "INR"}
        tech = {
            "vol_1y": 48.0, "vol_20d": 54.0, "vol_ratio": 1.13, "beta_nifty": 1.45,
            "pct_high": -41.0, "max_dd_1y": -43.0, "return_1m": -15.0,
            "support_zone": 2300.0, "resistance_zone": 2900.0,
        }
        val_res = {"label": "Deeply Undervalued", "reliability": "Moderate"}
        res = vv.assess_volatility(
            "TESTNBFC", 2450.0, f=f, tech=tech, archetype="FINANCIAL_NBFC",
            benchmark_ctx=self._indian_benchmarks(), valuation_result=val_res
        )
        self.assertEqual(res["label"], "Extreme Volatility")
        self.assertIn("Investigate fundamental/earnings catalyst", res["text"])

    def test_portfolio_concentration_guardrail_respected(self):
        f = {"sector": "Technology", "industry": "Software", "currency": "INR"}
        tech = {"vol_1y": 19.0, "vol_20d": 18.0, "vol_ratio": 0.95, "beta_nifty": 0.8, "pct_high": -10.0, "max_dd_1y": -12.0}
        val_res = {"label": "Undervalued", "reliability": "High"}
        res = vv.assess_volatility(
            "TCS", 2630.0, f=f, tech=tech, archetype="QUALITY_GROWTH",
            benchmark_ctx=self._indian_benchmarks(), valuation_result=val_res,
            portfolio_ctx={"position_wt_pct": 6.2, "sector_wt_pct": 18.0}
        )
        self.assertEqual(res["label"], "Low Volatility")
        self.assertIn(">=5% cap", res["text"])

    def test_us_stock_uses_us_benchmarks(self):
        bctx = {
            "SP500": {"name": "S&P 500", "ret_1m": -3.0, "dd_52w": -8.5},
            "NASDAQ": {"name": "Nasdaq", "ret_1m": -5.0, "dd_52w": -12.0},
        }
        f = {"sector": "Technology", "industry": "Semiconductors", "currency": "USD"}
        tech = {"vol_1y": 38.0, "vol_20d": 40.0, "vol_ratio": 1.05, "beta_nifty": 1.5, "pct_high": -18.0, "max_dd_1y": -24.0, "return_1m": -4.0}
        val_res = {"label": "Fairly Valued", "reliability": "High"}
        res = vv.assess_volatility(
            "NVDA", 120.0, f=f, tech=tech, archetype="QUALITY_GROWTH",
            benchmark_ctx=bctx, valuation_result=val_res
        )
        self.assertEqual(res["label"], "High Volatility")
        self.assertIn("S&P 500", res["text"])

    def test_insufficient_price_history_returns_cannot_determine(self):
        res = vv.assess_volatility("NEWIPO", 100.0, f={}, tech={"vol_1y": None})
        self.assertEqual(res["label"], "Cannot Determine")
        self.assertIn("Insufficient Data", res["text"])

    def test_build_result_row_and_snapshot_alignment(self):
        f = {
            "sector": "Technology", "industry": "Software", "currency": "INR",
            "pe": 22.0, "forward_pe": 19.5, "eps": 100.0, "forward_eps": 112.0,
            "roe": 25.0, "ocf": 1000.0, "fcf": 800.0, "high52": 2500.0, "low52": 1800.0,
            "mcap_cr": 150000,
        }
        tech = {
            "rsi": 45.0, "sma50": 2150.0, "sma200": 2100.0, "ema20": 2180.0,
            "vol_spike": 1.1, "trend": "Uptrend", "day_chg_pct": 0.5,
            "return_1w": 1.2, "return_1m": -2.0, "return_3m": 3.0, "return_6m": 8.0,
            "beta_nifty": 0.85, "vol_1y": 20.0, "vol_20d": 18.0, "vol_ratio": 0.9,
            "pct_high": -12.0, "max_dd_1y": -14.0, "support_zone": 2100.0, "resistance_zone": 2350.0,
        }
        row, _, _, _ = github_data_builder.build_result_row(
            "TESTIT", 2200.0, f, tech, 14.0, benchmark_ctx=self._indian_benchmarks()
        )
        C = github_data_builder.GITHUB_DATA_COLS
        self.assertEqual(len(row), 46)
        self.assertEqual(C["dcf"], C["fair_val"] + 1)
        self.assertEqual(C["valuation_assessment"], C["weaknesses"] + 1)
        self.assertEqual(C["volatility_assessment"], C["weaknesses"] + 2)
        self.assertTrue(row[C["valuation_assessment"]].startswith(("Undervalued", "Deeply Undervalued", "Fairly Valued")))
        self.assertTrue(row[C["volatility_assessment"]].startswith(("Low Volatility", "Moderate Volatility")))
        self.assertEqual(len(monthly_snapshot.GITHUB_DATA_HISTORY_HEADERS), 2 + 46)
        self.assertEqual(len(monthly_snapshot.FUTURE_BUY_HISTORY_HEADERS), 5 + 46)

        reqs = sheet_formatter.build_github_data_format_requests(1, [row], start_row=0, tab_name="GITHUB DATA")
        val_col = C["valuation_assessment"]
        vol_col = C["volatility_assessment"]
        news_sum_col = C["news_summary"]
        news_sent_col = C["news_sentiment"]
        val_color_reqs = [
            r for r in reqs if "repeatCell" in r
            and r["repeatCell"]["range"].get("startColumnIndex") == val_col
            and r["repeatCell"]["range"].get("endColumnIndex") == val_col + 1
            and "fontSize" in r["repeatCell"]["cell"].get("userEnteredFormat", {}).get("textFormat", {})
        ]
        self.assertTrue(len(val_color_reqs) == 1)
        self.assertEqual(val_color_reqs[0]["repeatCell"]["cell"]["userEnteredFormat"]["textFormat"]["fontSize"], 7)
        clip_reqs = [
            r for r in reqs if "repeatCell" in r
            and r["repeatCell"]["range"].get("startColumnIndex") in (news_sum_col, news_sent_col, val_col, vol_col)
            and r["repeatCell"]["cell"].get("userEnteredFormat", {}).get("wrapStrategy") == "CLIP"
        ]
        self.assertEqual(len(clip_reqs), 4)
        row_height_reqs = [
            r for r in reqs if "updateDimensionProperties" in r
            and r["updateDimensionProperties"]["range"].get("dimension") == "ROWS"
            and r["updateDimensionProperties"]["range"].get("startIndex") == 2
        ]
        self.assertEqual(row_height_reqs[0]["updateDimensionProperties"]["properties"]["pixelSize"], 21)


if __name__ == "__main__":
    unittest.main()
