import os
import sys
import unittest
from unittest.mock import MagicMock, patch
import pandas as pd

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

import dcf_engine
import data_fetcher
import github_data_builder
import sheet_formatter
import score_engine


class TestDCFEngine(unittest.TestCase):

    def test_operating_company_fcff_dcf_and_distinct_from_fair_val(self):
        """Non-financial operating company uses 2-stage FCFF DCF in INR and differs from Fair Val."""
        f = {
            "sector": "Technology",
            "industry": "Information Technology Services",
            "currency": "INR",
            "shares_outstanding": 3_600_000_000,
            "mcap_cr": 900_000,
            "eps": 140.0,
            "pe": 18.0,
            "bv": 320.0,
            "pb": 7.8,
            "roe": 45.0,
            "eff_tax_rate": 0.25,
            "interest_expense": 1_000_000_000.0,
            "bs_total_debt": 100_000_000_000.0,
            "bs_cash": 400_000_000_000.0,
            "stockholders_equity": 1_000_000_000_000.0,
            "invested_capital": 1_050_000_000_000.0,
            "rev_history": {
                "2023": 2_250_000_000_000.0,
                "2024": 2_400_000_000_000.0,
                "2025": 2_550_000_000_000.0,
                "2026": 2_700_000_000_000.0,
            },
            "ebit_history": {
                "2023": 540_000_000_000.0,
                "2024": 590_000_000_000.0,
                "2025": 620_000_000_000.0,
                "2026": 670_000_000_000.0,
            },
            "capex_history": {"2024": 27e9, "2025": 39e9, "2026": 41e9},
            "da_history": {"2024": 50e9, "2025": 52e9, "2026": 55e9},
            "ocf": 520_000_000_000.0,
            "earnings_growth": 10.0,
        }
        tech = {"beta_nifty": 0.80}
        res = dcf_engine.calculate_dcf_value(
            "TCS", 2500.0, f=f, tech=tech, rev_gr=5.88, archetype="QUALITY_GROWTH"
        )
        self.assertEqual(res["method"], "FCFF DCF")
        self.assertIsNotNone(res["dcf_price"])
        self.assertGreater(res["dcf_price"], 1500.0)
        self.assertLess(res["dcf_price"], 3000.0)
        self.assertEqual(res["dcf_display"], res["dcf_price"])

        _, fair_val_str = score_engine.calculate_price_range(
            "QUALITY_GROWTH", {"eps": 140.0, "pe": 18.0, "cmp": 2500.0}
        )
        # Fair Val is 25 * 140 = ₹3,500; DCF must not copy Fair Val
        self.assertEqual(fair_val_str, "₹3,500")
        self.assertNotAlmostEqual(res["dcf_price"], 3500.0, delta=50.0)

    def test_bank_and_nbfc_use_excess_return_dcf_not_fcff(self):
        """Banks and NBFCs must use Excess Return DCF rather than FCFF."""
        bank_f = {
            "sector": "Financial Services",
            "industry": "Banks - Regional",
            "currency": "INR",
            "shares_outstanding": 15_000_000_000,
            "bv": 400.0,
            "roe": 15.5,
            "payout_ratio": 20.0,
            "bs_total_debt": 6_000_000_000_000.0,  # Bank deposits/borrowings must not penalize EV
            "ocf": -4_000_000_000_000.0,
            "ni_history": {"2024": 600e9, "2025": 670e9, "2026": 720e9},
            "stockholders_equity": 6_000_000_000_000.0,
        }
        res_bank = dcf_engine.calculate_dcf_value(
            "HDFCBANK", 880.0, f=bank_f, tech={"beta_nifty": 1.0}, rev_gr=5.2, archetype="FINANCIAL_BANK"
        )
        self.assertEqual(res_bank["method"], "Excess Return DCF")
        self.assertIsNotNone(res_bank["dcf_price"])
        # Positive spread (ROE 15.5% > Ke ~12.5%) implies DCF > Book Value (₹400)
        self.assertGreater(res_bank["dcf_price"], 400.0)

        nbfc_f = {
            "sector": "Financial Services",
            "industry": "Credit Services",
            "currency": "INR",
            "shares_outstanding": 6_300_000_000,
            "bv": 200.0,
            "roe": 19.0,
            "payout_ratio": 15.0,
            "bs_total_debt": 3_500_000_000_000.0,
            "ocf": -650_000_000_000.0,
            "stockholders_equity": 1_260_000_000_000.0,
        }
        res_nbfc = dcf_engine.calculate_dcf_value(
            "BAJFINANCE", 1080.0, f=nbfc_f, tech={"beta_nifty": 1.1}, rev_gr=19.7, archetype="FINANCIAL_NBFC"
        )
        self.assertEqual(res_nbfc["method"], "Excess Return DCF")
        self.assertIsNotNone(res_nbfc["dcf_price"])
        self.assertGreater(res_nbfc["dcf_price"], 200.0)

    def test_leveraged_brokerage_uses_excess_return_while_fee_amc_uses_fcff(self):
        """Margin-lending brokerages with negative OCF route to Excess Return; asset-light AMCs use FCFF."""
        broker_f = {
            "currency": "INR", "shares_outstanding": 90_000_000, "bv": 600.0, "roe": 18.0,
            "stockholders_equity": 6_000e7, "bs_total_debt": 7_900e7, "ocf": -4_100e7,
        }
        res_broker = dcf_engine.calculate_dcf_value(
            "ANGELONE", 390.0, f=broker_f, tech={"beta_nifty": 1.2}, archetype="FINANCIAL_CAPITAL_MARKETS"
        )
        self.assertEqual(res_broker["method"], "Excess Return DCF")
        self.assertIsNotNone(res_broker["dcf_price"])

        amc_f = {
            "currency": "INR", "shares_outstanding": 248_000_000, "mcap_cr": 18_000,
            "stockholders_equity": 1_300e7, "bs_total_debt": 60e7, "bs_cash": 850e7,
            "invested_capital": 1_300e7, "ocf": 580e7, "eff_tax_rate": 0.25,
            "rev_history": {"2025": 1_420e7, "2026": 1_516e7},
            "ebit_history": {"2025": 574e7, "2026": 592e7},
        }
        res_amc = dcf_engine.calculate_dcf_value(
            "CAMS", 740.0, f=amc_f, tech={"beta_nifty": 0.9}, archetype="FINANCIAL_CAPITAL_MARKETS"
        )
        self.assertEqual(res_amc["method"], "FCFF DCF")
        self.assertIsNotNone(res_amc["dcf_price"])

    def test_etf_missing_data_and_negative_margins_return_na(self):
        """ETFs, missing financials, negative margins, and non-INR currencies return N/A."""
        self.assertEqual(dcf_engine.calculate_dcf_value("BANKBEES", 650.0, archetype="ETF")["dcf_display"], "N/A")
        self.assertEqual(dcf_engine.calculate_dcf_value("NODATA", 100.0, f={}, archetype="QUALITY_GROWTH")["dcf_display"], "N/A")
        neg_f = {
            "currency": "INR", "shares_outstanding": 100_000_000,
            "rev_history": {"2025": 100e7, "2026": 110e7},
            "ebit_history": {"2025": -20e7, "2026": -15e7},
        }
        self.assertEqual(dcf_engine.calculate_dcf_value("LOSSCO", 50.0, f=neg_f, archetype="QUALITY_GROWTH")["dcf_display"], "N/A")
        usd_f = {"currency": "USD", "shares_outstanding": 100_000_000}
        self.assertEqual(dcf_engine.calculate_dcf_value("USSTOCK", 100.0, f=usd_f, archetype="QUALITY_GROWTH")["dcf_display"], "N/A")


class TestRevGrowthFix(unittest.TestCase):

    def test_fetch_rev_growth_uses_operating_revenue_and_sorts_dates(self):
        """When Total Revenue is absent (Yahoo NSE schema), Operating Revenue is used and sorted newest-first."""
        dates = [pd.Timestamp("2025-03-31"), pd.Timestamp("2026-03-31")]  # deliberately unsorted
        df = pd.DataFrame(
            {"2025": [1000.0], "2026": [1250.0]},
            index=["Operating Revenue"],
        )
        df.columns = dates

        mock_tk = MagicMock()
        mock_tk.financials = df
        mock_tk.quarterly_financials = pd.DataFrame()
        mock_tk.info = {}

        with patch("data_fetcher.yf.Ticker", return_value=mock_tk):
            rg = data_fetcher.fetch_rev_growth("TESTCO")
        self.assertEqual(rg, 25.0)

    def test_fetch_rev_growth_quarterly_yoy_fallback(self):
        """Falls back to comparable same-quarter YoY when annual statement has < 2 years."""
        q_dates = [pd.Timestamp("2026-09-30"), pd.Timestamp("2026-06-30"), pd.Timestamp("2025-09-30")]
        qdf = pd.DataFrame([[550.0, 500.0, 500.0]], index=["Operating Revenue"], columns=q_dates)

        mock_tk = MagicMock()
        mock_tk.financials = pd.DataFrame()
        mock_tk.quarterly_financials = qdf
        mock_tk.info = {}

        with patch("data_fetcher.yf.Ticker", return_value=mock_tk):
            rg = data_fetcher.fetch_rev_growth("NEWIPO")
        self.assertEqual(rg, 10.0)

    def test_build_result_row_preserves_zero_and_uses_na_when_unavailable(self):
        """0.0% Rev Growth must not become N/A; missing Rev Growth or Fair Value displays N/A."""
        C = github_data_builder.GITHUB_DATA_COLS
        f = {"sector": "Technology", "industry": "Software", "currency": "INR"}
        tech = {"rsi": 50.0, "trend": "Neutral"}

        row_zero, _, _, _ = github_data_builder.build_result_row("ZEROCO", 100.0, f, tech, 0.0)
        self.assertEqual(row_zero[C["rev_growth_3y_cagr"]], 0.0)

        row_na, _, _, _ = github_data_builder.build_result_row("NOGROWTH", 100.0, f, tech, None)
        self.assertEqual(row_na[C["rev_growth_3y_cagr"]], "N/A")
        self.assertEqual(row_na[C["fair_value_low"]], "N/A")
        self.assertEqual(row_na[C["fair_value_high"]], "N/A")


class TestColumnOrderAndWidths(unittest.TestCase):

    def test_column_order_dcf_and_valuation_volatility_positions(self):
        C = github_data_builder.GITHUB_DATA_COLS
        self.assertEqual(len(C), 46)
        self.assertEqual(sorted(C.values()), list(range(46)))

        # Removed noisy / duplicate columns must be absent from GITHUB DATA
        for removed_key in (
            "econ_sens", "beta", "news_summary", "news_source",
            "strengths", "volatility_assessment", "total", "buying_zone", "dcf",
        ):
            self.assertNotIn(removed_key, C)

        # Fair Value range & Prem/Disc % grouped under Valuation
        self.assertEqual(C["fair_value_high"], C["fair_value_low"] + 1)
        self.assertEqual(C["prem_disc_fv_pct"], C["fair_value_high"] + 1)
        self.assertEqual(github_data_builder.GITHUB_DATA_HEADER_NAMES["long_term_status"], "Long-term Status")
        self.assertEqual(github_data_builder.GITHUB_DATA_HEADER_NAMES["swing_status"], "Swing Status")
        self.assertEqual(github_data_builder.GITHUB_DATA_HEADER_NAMES["action"], "Action")

        # Future Buy continues using legacy 47-column schema (incl. Row #)
        from legacy_sheet_schema import LEGACY_GITHUB_DATA_COLS
        self.assertEqual(len(LEGACY_GITHUB_DATA_COLS), 47)

    def test_news_column_widths_reduced_and_full_data_preserved_with_clip(self):
        news_data = {
            "reason": "bullish signals: earnings beat, margin expansion",
            "sentiment": "Bullish",
            "bullish_score": 8,
            "source": "ET",
        }
        row, _, _, _ = github_data_builder.build_result_row(
            "TCS", 2500.0, {"sector": "Technology", "currency": "INR"}, {}, 5.0, news_data=news_data
        )
        C = github_data_builder.GITHUB_DATA_COLS
        self.assertTrue(row[C["news_flag"]].startswith("Bullish:"))

        reqs = sheet_formatter.build_github_data_format_requests(1, [row], start_row=0, tab_name="GITHUB DATA")
        clip_cols = {
            r["repeatCell"]["range"]["startColumnIndex"]
            for r in reqs
            if "repeatCell" in r
            and r["repeatCell"].get("cell", {}).get("userEnteredFormat", {}).get("wrapStrategy") == "CLIP"
        }
        self.assertEqual(
            clip_cols,
            {
                C["sector"], C["archetype"], C["industry"],
                C["action_reason"], C["swing_levels"], C["cash_flow_check"], C["news_flag"], C["main_risk"],
            },
        )


if __name__ == "__main__":
    unittest.main()
