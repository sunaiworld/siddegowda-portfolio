import os
import sys
import json
import tempfile
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

import sector_allocation
import portfolio_builder
import smallcase_loader
from config import PORTFOLIO_COLUMNS


class TestSectorAllocationEngine(unittest.TestCase):

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.targets_path = os.path.join(self.tmpdir.name, "sector_targets.json")

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_classification_rules_etf_gold_reit_unclassified(self):
        # Gold & Silver ETFs -> Gold & Silver ETFs
        self.assertEqual(
            sector_allocation.classify_direct_holding({"symbol": "GOLDBEES", "isins": {"INF204KB17I5"}}, {}),
            ("Gold & Silver ETFs", "Gold/Silver ETF"),
        )
        self.assertEqual(
            sector_allocation.classify_direct_holding({"symbol": "SILVERBEES", "isins": {"INF204KC1402"}}, {}),
            ("Gold & Silver ETFs", "Gold/Silver ETF"),
        )
        # Broad / Factor ETFs with INF ISIN & blank sector -> Equity ETFs
        self.assertEqual(
            sector_allocation.classify_direct_holding({"symbol": "HDFCMOMENT", "isins": {"INF179KC1HV6"}}, {"sector": ""}),
            ("Equity ETFs", "Equity ETF"),
        )
        self.assertEqual(
            sector_allocation.classify_direct_holding({"symbol": "IT", "isins": {"INF174KA1GC5"}}, {"sector": ""}),
            ("Equity ETFs", "Equity ETF"),
        )
        # REIT / InvIT -> REITs & InvITs
        self.assertEqual(
            sector_allocation.classify_direct_holding({"symbol": "EMBASSY", "isins": {"INE041025011"}}, {"sector": "Real Estate"}),
            ("REITs & InvITs", "REIT / InvIT"),
        )
        self.assertEqual(
            sector_allocation.classify_direct_holding({"symbol": "INDIGRID", "isins": {"INE219X23014"}}, {"sector": "Utilities"}),
            ("REITs & InvITs", "REIT / InvIT"),
        )
        # Stock with reliable sector
        self.assertEqual(
            sector_allocation.classify_direct_holding({"symbol": "TCS", "isins": {"INE467B01029"}}, {"sector": "Technology"}),
            ("Technology", "Direct Stock"),
        )
        # Stock missing sector -> Unclassified (never guessed)
        self.assertEqual(
            sector_allocation.classify_direct_holding({"symbol": "MYSTERYCO", "isins": {"INE999A01011"}}, {"sector": ""}),
            ("Unclassified", "Direct Stock"),
        )

    def test_mf_lookthrough_excludes_unallocated_and_equity_etfs(self):
        combined_rows = [
            {"symbol": "FORTIS", "shares": 10, "invested": 5000.0, "value": 6000.0, "isins": {"INE061F01013"}, "investment_source": "SELF"},
            {"symbol": "HDFCBANK", "shares": 10, "invested": 10000.0, "value": 14000.0, "isins": {"INE040A01034"}, "investment_source": "SELF"},
            {"symbol": "GOLDBEES", "shares": 100, "invested": 5000.0, "value": 6000.0, "isins": {"INF204KB17I5"}, "investment_source": "ETF"},
            {"symbol": "NIFTYBEES", "shares": 50, "invested": 10000.0, "value": 12000.0, "isins": {"INF204KB14I2"}, "investment_source": "ETF"},
        ]
        fund_map = {
            "FORTIS": {"sector": "Healthcare", "shortName": "Fortis Healthcare Ltd"},
            "HDFCBANK": {"sector": "Financial Services", "shortName": "HDFC Bank Ltd"},
            "INFY": {"sector": "Technology", "shortName": "Infosys Ltd"},
        }
        mf_holdings = {
            "Zerodha:INF174K01LT0": {
                "fund_name": "Kotak Midcap Fund - Direct Plan",
                "isin": "INF174K01LT0",
                "broker": "Zerodha",
                "total_invested": 10000.0,
                "total_units": 100.0,
            },
            "Groww:INF999999999": {
                "fund_name": "Uncached Flexi Cap Fund",
                "isin": "INF999999999",
                "broker": "Groww",
                "total_invested": 10000.0,
                "total_units": 50.0,
            },
        }
        mf_tax_data = {
            "Zerodha:INF174K01LT0": {"current_value": 12000.0},
            "Groww:INF999999999": {"current_value": 12000.0},
        }
        mf_stocks_map = {
            "INF174K01LT0": {
                "holdings": [
                    {"clean_symbol": "FORTIS", "name": "Fortis Healthcare Ltd", "weight": 0.25},
                    {"clean_symbol": "INFY", "name": "Infosys Ltd", "weight": 0.25},
                ]
            }
        }

        res = sector_allocation.build_sector_allocation_data(
            combined_rows,
            fund_map=fund_map,
            mf_holdings=mf_holdings,
            mf_tax_data=mf_tax_data,
            mf_stocks_map=mf_stocks_map,
            targets_path=self.targets_path,
        )

        # Total dashboard value excludes Equity ETFs (12000) & MF Unallocated (18000):
        # 6000 + 14000 + 6000 + 0.50*12000 = 32000
        self.assertAlmostEqual(res["total_value"], 32000.0, places=2)
        self.assertAlmostEqual(res["total_invested"], 25000.0, places=2)

        by_sec = {r["sector"]: r for r in res["sector_rows"]}
        self.assertNotIn("Mutual Funds (Unallocated)", by_sec)
        self.assertNotIn("Equity ETFs", by_sec)
        # Healthcare = 6000 (direct FORTIS) + 0.25*12000 (MF look-through FORTIS) = 9000, 1 unique company
        self.assertAlmostEqual(by_sec["Healthcare"]["value"], 9000.0, places=2)
        self.assertEqual(by_sec["Healthcare"]["company_count"], 1)
        # Technology = 0.25*12000 (MF look-through INFY) = 3000
        self.assertAlmostEqual(by_sec["Technology"]["value"], 3000.0, places=2)
        # Gold & Silver ETFs = 6000
        self.assertAlmostEqual(by_sec["Gold & Silver ETFs"]["value"], 6000.0, places=2)
        # Financial Services = 14000
        self.assertAlmostEqual(by_sec["Financial Services"]["value"], 14000.0, places=2)

        # Sum of active dashboard sector values == total_value
        self.assertAlmostEqual(sum(r["value"] for r in res["sector_rows"]), 32000.0, places=2)
        # Detailed holdings also omit excluded categories
        detailed_sectors = {h["sector"] for h in res["detailed_holdings"]}
        self.assertNotIn("Mutual Funds (Unallocated)", detailed_sectors)
        self.assertNotIn("Equity ETFs", detailed_sectors)
        # Equal-weight default sums to 100.00%
        self.assertAlmostEqual(res["target_sum"], 100.0, places=2)
        self.assertTrue(res["target_valid"])

    def test_rebalancing_math_top5_and_target_persistence(self):
        combined_rows = [
            {"symbol": "HDFCBANK", "shares": 10, "invested": 25000.0, "value": 30000.0, "isins": {"INE040A01034"}},
            {"symbol": "TCS", "shares": 5, "invested": 10000.0, "value": 8000.0, "isins": {"INE467B01029"}},
            {"symbol": "SUNPHARMA", "shares": 10, "invested": 12000.0, "value": 15000.0, "isins": {"INE044A01036"}},
            {"symbol": "RELIANCE", "shares": 20, "invested": 40000.0, "value": 47000.0, "isins": {"INE002A01018"}},
        ]
        fund_map = {
            "HDFCBANK": {"sector": "Financial Services"},
            "TCS": {"sector": "Technology"},
            "SUNPHARMA": {"sector": "Healthcare"},
            "RELIANCE": {"sector": "Energy"},
        }
        # Total = 100,000
        # Actual: Financial Services=30%, Technology=8%, Healthcare=15%, Energy=47%
        custom_targets = {
            "Financial Services": 20.0,
            "Technology": 12.0,
            "Healthcare": 15.0,
            "Energy": 53.0,
        }

        res = sector_allocation.build_sector_allocation_data(
            combined_rows,
            fund_map=fund_map,
            mf_stocks_map={},
            sheet_targets=custom_targets,
            targets_path=self.targets_path,
        )

        by_sec = {r["sector"]: r for r in res["sector_rows"]}
        # Banking/Financial Services: 30% vs 20% -> +10%, Target=20000, Adj=-10000, Trim on Rallies (10.00%)
        self.assertAlmostEqual(by_sec["Financial Services"]["diff_pct"], 10.0, places=2)
        self.assertAlmostEqual(by_sec["Financial Services"]["target_value"], 20000.0, places=2)
        self.assertAlmostEqual(by_sec["Financial Services"]["adjustment"], -10000.0, places=2)
        self.assertEqual(by_sec["Financial Services"]["action"], "Trim on Rallies (10.00%)")

        # IT/Technology: 8% vs 12% -> -4%, Target=12000, Adj=+4000, Accumulate on Dips (4.00%)
        self.assertAlmostEqual(by_sec["Technology"]["diff_pct"], -4.0, places=2)
        self.assertAlmostEqual(by_sec["Technology"]["target_value"], 12000.0, places=2)
        self.assertAlmostEqual(by_sec["Technology"]["adjustment"], 4000.0, places=2)
        self.assertEqual(by_sec["Technology"]["action"], "Accumulate on Dips (4.00%)")

        # Healthcare: 15% vs 15% -> 0%, Adj=0, Maintain
        self.assertAlmostEqual(by_sec["Healthcare"]["diff_pct"], 0.0, places=2)
        self.assertAlmostEqual(by_sec["Healthcare"]["adjustment"], 0.0, places=2)
        self.assertEqual(by_sec["Healthcare"]["action"], "Maintain")

        # Saved to JSON automatically; verify loading without sheet_targets preserves custom targets
        res2 = sector_allocation.build_sector_allocation_data(
            combined_rows,
            fund_map=fund_map,
            mf_stocks_map={},
            sheet_targets=None,
            targets_path=self.targets_path,
        )
        by_sec2 = {r["sector"]: r for r in res2["sector_rows"]}
        self.assertAlmostEqual(by_sec2["Financial Services"]["target_pct"], 20.0, places=2)

        # Reset to Default -> restores Model Recommended % (summing to 100%)
        res_reset = sector_allocation.build_sector_allocation_data(
            combined_rows,
            fund_map=fund_map,
            mf_stocks_map={},
            reset_requested=True,
            targets_path=self.targets_path,
        )
        self.assertTrue(res_reset["did_reset"])
        self.assertAlmostEqual(res_reset["target_sum"], 100.0, places=2)
        for r in res_reset["sector_rows"]:
            self.assertAlmostEqual(r["target_pct"], r["model_rec_pct"], places=2)

    def test_concentrated_default_targets_and_tolerance_band(self):
        # Verify exact 11-sector concentrated macro-driven model sums to 100.00%
        all_11 = list(sector_allocation.DEFAULT_SECTOR_TARGETS.keys())
        defaults = sector_allocation.compute_default_targets(all_11)
        self.assertAlmostEqual(sum(defaults.values()), 100.0, places=2)
        self.assertEqual(defaults["Financial Services"], 32.0)
        self.assertEqual(defaults["Technology"], 18.0)
        self.assertEqual(defaults["Communication Services"], 0.0)

        # Verify +/-3.0% tolerance band boundary behavior
        rows = [
            {"symbol": "A", "shares": 1, "invested": 35.0, "value": 35.0, "isins": {"INE001A01001"}},  # 35% vs 32% => +3.0% (Maintain)
            {"symbol": "B", "shares": 1, "invested": 15.0, "value": 15.0, "isins": {"INE002A01001"}},  # 15% vs 18% => -3.0% (Maintain)
            {"symbol": "C", "shares": 1, "invested": 8.0, "value": 8.0, "isins": {"INE003A01001"}},    # 8% vs 12% => -4.0% (Accumulate)
            {"symbol": "D", "shares": 1, "invested": 42.0, "value": 42.0, "isins": {"INE004A01001"}},  # 42% vs 38% => +4.0% (Trim)
        ]
        fmap = {
            "A": {"sector": "Financial Services"},
            "B": {"sector": "Technology"},
            "C": {"sector": "Consumer Defensive"},
            "D": {"sector": "Healthcare"},
        }
        res = sector_allocation.build_sector_allocation_data(
            rows,
            fund_map=fmap,
            mf_stocks_map={},
            sheet_targets={"Financial Services": 32.0, "Technology": 18.0, "Consumer Defensive": 12.0, "Healthcare": 38.0},
            targets_path=self.targets_path,
        )
        by_sec = {r["sector"]: r for r in res["sector_rows"]}
        self.assertEqual(by_sec["Financial Services"]["action"], "Maintain")
        self.assertEqual(by_sec["Technology"]["action"], "Maintain")
        self.assertEqual(by_sec["Consumer Defensive"]["action"], "Accumulate on Dips (4.00%)")
        self.assertEqual(by_sec["Healthcare"]["action"], "Trim on Rallies (4.00%)")

    def test_recommended_allocation_data_driven_and_valuation_aware(self):
        # 5 sectors + 1 Unclassified: verify quality/valuation/growth drives weights (not equal weight),
        # Unclassified gets 0%, cap <= 25% enforced, and valuation-aware guidance prevents bad trades.
        combined_rows = [
            {"symbol": "TCS", "shares": 10, "invested": 30000.0, "value": 40000.0, "cmp": 4000.0, "isins": {"INE467B01029"}, "investment_source": "SELF"},
            {"symbol": "HDFCBANK", "shares": 10, "invested": 10000.0, "value": 10000.0, "cmp": 1000.0, "isins": {"INE040A01034"}, "investment_source": "SELF"},
            {"symbol": "SUNPHARMA", "shares": 10, "invested": 8000.0, "value": 5000.0, "cmp": 500.0, "isins": {"INE044A01036"}, "investment_source": "DAD"},
            {"symbol": "RELIANCE", "shares": 10, "invested": 15000.0, "value": 20000.0, "cmp": 2000.0, "isins": {"INE002A01018"}, "investment_source": "SELF"},
            {"symbol": "ITC", "shares": 50, "invested": 20000.0, "value": 20000.0, "cmp": 400.0, "isins": {"INE154A01025"}, "investment_source": "DAD"},
            {"symbol": "MYSTERY", "shares": 10, "invested": 5000.0, "value": 5000.0, "cmp": 500.0, "isins": {"INE999A01011"}, "investment_source": "SELF"},
        ]
        fund_map = {
            "TCS": {"sector": "Technology", "roe": 45.0, "roce": 50.0, "pe": 26.0, "debt_eq": 0.1, "rev_growth": 14.0, "beta": 0.8},
            "HDFCBANK": {"sector": "Financial Services", "roe": 18.0, "roa": 2.0, "pb": 1.4, "rev_growth": 18.0, "beta": 0.9},
            # Healthcare is underweight (5%) AND very expensive (PE=95 -> WAIT)
            "SUNPHARMA": {"sector": "Healthcare", "roe": 8.0, "pe": 95.0, "debt_eq": 1.8, "rev_growth": -5.0, "beta": 1.3},
            "RELIANCE": {"sector": "Energy", "roe": 12.0, "pe": 22.0, "debt_eq": 0.6, "rev_growth": 8.0, "beta": 1.0},
            "ITC": {"sector": "Consumer Defensive", "roe": 28.0, "pe": 24.0, "debt_eq": 0.0, "rev_growth": 10.0, "beta": 0.6},
            "MYSTERY": {"sector": ""},
        }
        res = sector_allocation.build_sector_allocation_data(
            combined_rows,
            fund_map=fund_map,
            mf_stocks_map={},
            targets_path=self.targets_path,
        )
        self.assertAlmostEqual(res["model_rec_sum"], 100.0, places=2)
        by_sec = {r["sector"]: r for r in res["sector_rows"]}

        # Unclassified gets 0% recommended
        self.assertEqual(by_sec["Unclassified"]["model_rec_pct"], 0.0)
        # Quality/strong sectors get higher model allocation than weak Healthcare, and all <= 25% cap
        self.assertGreater(by_sec["Financial Services"]["model_rec_pct"], by_sec["Healthcare"]["model_rec_pct"])
        for r in res["sector_rows"]:
            self.assertLessEqual(r["model_rec_pct"], 25.0)
            self.assertTrue(r["reasoning"])

        # Overweight high-quality Technology (40% actual vs <=25% rec) -> quality preservation guidance
        self.assertIn("Trim on Rallies", by_sec["Technology"]["action"])
        self.assertIn("quality", by_sec["Technology"]["guidance"].lower())

        # Underweight expensive Healthcare -> wait for pullback guidance (not blind buy)
        if "Accumulate" in by_sec["Healthcare"]["action"]:
            self.assertIn("wait", by_sec["Healthcare"]["guidance"].lower())

    def test_self_vs_dad_and_smallcase_no_double_counting(self):
        account_rows = [
            {"symbol": "TCS", "broker": "Zerodha", "account": "Self - Zerodha", "shares": 80, "cmp": 3000.0, "invested": 200000.0, "value": 240000.0, "isins": {"INE467B01029"}},
            {"symbol": "MOTHERSON", "broker": "Groww", "account": "Dad - Groww", "shares": 69, "cmp": 150.0, "invested": 9000.0, "value": 10350.0, "isins": {"INE775A01035"}},
            {"symbol": "TITAN", "broker": "Zerodha", "account": "Self - Zerodha", "shares": 9, "cmp": 3500.0, "invested": 28000.0, "value": 31500.0, "isins": {"INE280A01028"}},
        ]
        combined_rows = [
            {"symbol": "TCS", "shares": 80, "cmp": 3000.0, "invested": 200000.0, "value": 240000.0, "isins": {"INE467B01029"}, "investment_source": "SELF"},
            {"symbol": "MOTHERSON", "shares": 69, "cmp": 150.0, "invested": 9000.0, "value": 10350.0, "isins": {"INE775A01035"}, "investment_source": "DAD"},
            {"symbol": "TITAN", "shares": 9, "cmp": 3500.0, "invested": 28000.0, "value": 31500.0, "isins": {"INE280A01028"}, "investment_source": "SELF"},
        ]
        smallcase_data = {
            "constituents": [
                {"account": "Self - Zerodha", "broker": "Zerodha", "smallcase": "IT Tracker", "symbol": "TCS", "company_name": "TCS Ltd", "shares": 76.0, "snapshot_cmp": 3000.0, "weight_pct": 40.0},
                {"account": "Self - Zerodha", "broker": "Zerodha", "smallcase": "House of Tata Tracker", "symbol": "TCS", "company_name": "TCS Ltd", "shares": 4.0, "snapshot_cmp": 3000.0, "weight_pct": 10.0},
                {"account": "Self - Zerodha", "broker": "Zerodha", "smallcase": "House of Tata Tracker", "symbol": "TITAN", "company_name": "Titan Co", "shares": 3.0, "snapshot_cmp": 3500.0, "weight_pct": 12.0},
                {"account": "Dad - Groww", "broker": "Groww", "smallcase": "Auto Tracker", "symbol": "MOTHERSON", "company_name": "Motherson", "shares": 31.0, "snapshot_cmp": 150.0, "weight_pct": 5.0},
                {"account": "Dad - Groww", "broker": "Groww", "smallcase": "Electric Mobility Theme", "symbol": "MOTHERSON", "company_name": "Motherson", "shares": 38.0, "snapshot_cmp": 150.0, "weight_pct": 6.0},
                {"account": "Self - Zerodha", "broker": "Zerodha", "smallcase": "Dividend Aristocrats Model", "symbol": "KWIL", "company_name": "Kwality Walls", "shares": 8.0, "snapshot_cmp": 41.22, "weight_pct": 0.16},
            ]
        }
        fund_map = {
            "TCS": {"sector": "Technology"},
            "MOTHERSON": {"sector": "Consumer Cyclical"},
            "TITAN": {"sector": "Consumer Cyclical"},
        }
        missing_prices = [{"symbol": "ZOMATO", "account": "Self - Zerodha", "isin": "INE758T01015", "shares": 350, "invested": 35051.11}]

        res = sector_allocation.build_sector_allocation_data(
            combined_rows,
            fund_map=fund_map,
            mf_stocks_map={},
            account_rows=account_rows,
            smallcase_data=smallcase_data,
            missing_price_holdings=missing_prices,
            targets_path=self.targets_path,
        )
        # Zero double-counting: total_value == Self + Dad (KWIL snapshot-only NOT added)
        self.assertAlmostEqual(res["total_value"], 240000.0 + 10350.0 + 31500.0, places=2)
        self.assertAlmostEqual(res["self_total_value"] + res["dad_total_value"], res["total_value"], places=2)

        # Verify smallcase attribution details
        sc_by_sym = {(r["smallcase"], r["symbol"]): r for r in res["smallcase_rows"]}
        self.assertEqual(sc_by_sym[("House of Tata Tracker", "TITAN")]["direct_shares"], 6.0)
        self.assertEqual(sc_by_sym[("House of Tata Tracker", "TITAN")]["verification_status"], "Verified (Smallcase + Direct)")
        self.assertIn("Multi-Smallcase", sc_by_sym[("IT Tracker", "TCS")]["verification_status"])
        self.assertIn("Snapshot Only", sc_by_sym[("Dividend Aristocrats Model", "KWIL")]["verification_status"])
        self.assertEqual(len(res["audit"]["missing_price_holdings"]), 1)
        self.assertEqual(len(res["audit"]["smallcase_snapshot_only"]), 1)

    def test_smallcase_loader_detailed_parses_all_11_files(self):
        detailed = smallcase_loader.load_smallcase_holdings_detailed("data/imports")
        self.assertEqual(len(detailed["smallcase_summaries"]), 11)
        self.assertGreater(len(detailed["constituents"]), 90)
        accounts = {s["account"] for s in detailed["smallcase_summaries"]}
        self.assertEqual(accounts, {"Self - Zerodha", "Dad - Groww"})

    def test_equal_weight_sums_to_100_for_odd_counts(self):
        for n in (1, 3, 7, 11, 13):
            sectors = [f"Sector {i}" for i in range(n)]
            t = sector_allocation.compute_equal_weight_targets(sectors)
            self.assertAlmostEqual(sum(t.values()), 100.0, places=2)

    def test_extract_targets_from_sheet_and_reset_flag(self):
        rows = [
            ["Portfolio Scope", "Total Invested (₹)", "Total Market Value (₹)", "Total P&L (₹)", "Total P&L (%)", "Active Sectors", "Target Sum Check", "Reset Targets to Default?"],
            ["Stocks + ETFs", 100, 110, 10, 10, 2, "OK", "TRUE"],
            [],
            sector_allocation.SECTOR_TABLE_HEADERS,
            ["Mutual Funds (Unallocated)", 10, 10000, 12000, "=D5-C5", "=E5/C5", 10.0, "10.0%", 0.0, 12000, 0, "", "Maintain"],
            ["Equity ETFs", 2, 10000, 12000, "=D6-C6", "=E6/C6", 10.0, "10.0%", 0.0, 12000, 0, "", "Maintain"],
            ["Financial Services", 5, 50000, 60000, "=D7-C7", "=E7/C7", 60.0, "35.5%", 24.5, 35500, -24500, "", "Reduce (24.50%)"],
            ["Technology", 3, 40000, 40000, "=D8-C8", "=E8/C8", 40.0, "64.5", -24.5, 64500, 24500, "", "Increase (24.50%)"],
            ["TOTAL", 8, 90000, 100000, 10000, 11.1, 100.0, 100.0, 0.0, 100000, 0.0, "", "Balanced"],
        ]
        targets, reset_req = sector_allocation.extract_targets_from_sheet(rows)
        self.assertTrue(reset_req)
        self.assertEqual(targets, {"Financial Services": 35.5, "Technology": 64.5})


class TestPortfolioTabIntegration(unittest.TestCase):

    def test_write_portfolio_includes_all_7_sections_and_charts_and_read_symbols_safe(self):
        mock_sh = MagicMock()
        mock_ws = MagicMock()
        mock_ws.id = 42
        mock_ws.get_all_values.return_value = []
        mock_sh.worksheet.return_value = mock_ws
        mock_sh.fetch_sheet_metadata.return_value = {
            "sheets": [{
                "properties": {"sheetId": 42},
                "conditionalFormats": [{"ranges": []}],
                "charts": [{"chartId": 999}],
            }]
        }

        combined = [
            {
                "symbol": "HDFCBANK", "shares": 10.0, "avg_buy": 1500.0, "cmp": 1700.0,
                "invested": 15000.0, "value": 17000.0, "pnl": 2000.0, "not_gt_5pct": 50.0,
                "xirr": 12.0, "return_pct": 13.33, "wt_pct": 50.0, "mcap_cr": 1200000.0,
                "sl_price": 1395.0, "target": 1800.0, "buy_more": 1350.0, "signal": "HOLD",
                "isins": {"INE040A01034"}, "investment_source": "SELF",
            },
            {
                "symbol": "TCS", "shares": 5.0, "avg_buy": 3200.0, "cmp": 3400.0,
                "invested": 16000.0, "value": 17000.0, "pnl": 1000.0, "not_gt_5pct": 50.0,
                "xirr": 10.0, "return_pct": 6.25, "wt_pct": 50.0, "mcap_cr": 1400000.0,
                "sl_price": 2976.0, "target": 3840.0, "buy_more": 2880.0, "signal": "HOLD",
                "isins": {"INE467B01029"}, "investment_source": "SELF",
            },
        ]
        fund_map = {
            "HDFCBANK": {"sector": "Financial Services"},
            "TCS": {"sector": "Technology"},
        }
        portfolio_dict = {"combined": combined, "groww": [], "zerodha": [], "portfolio_xirr": 11.0}

        captured_updates = []
        captured_reqs = []

        with tempfile.TemporaryDirectory() as tmpdir, \
             patch.object(sector_allocation, "SECTOR_TARGETS_FILE", os.path.join(tmpdir, "targets.json")), \
             patch("sheet_writer.clear_sheet_safe"), \
             patch("sheet_writer.update_sheet_safe", side_effect=lambda ws, cell, data, **kw: captured_updates.append((data, kw))), \
             patch("sheet_writer.batch_update_safe", side_effect=lambda sh, reqs: captured_reqs.extend(reqs)):
            portfolio_builder.write_portfolio(
                mock_sh, portfolio_dict, tab_name="Portfolio", fund_map=fund_map
            )

        self.assertEqual(len(captured_updates), 1)
        all_data, kw = captured_updates[0]
        self.assertEqual(kw.get("value_input_option"), "USER_ENTERED")
        self.assertEqual(all_data[0], PORTFOLIO_COLUMNS)

        flat_text = "\n".join(" ".join(str(c) for c in row) for row in all_data)
        self.assertIn("RECOMMENDED PORTFOLIO ALLOCATION & SECTOR REBALANCING DASHBOARD", flat_text)
        self.assertIn("Account View:", flat_text)
        self.assertIn("Total Market Value (₹)", flat_text)
        self.assertIn("TOP 5 OVERWEIGHT SECTORS", flat_text)
        self.assertIn("TOP 5 UNDERWEIGHT SECTORS", flat_text)
        self.assertIn("SELF (ZERODHA) VS DAD (GROWW) SECTOR ALLOCATION COMPARISON", flat_text)
        self.assertNotIn("SECTOR DRILL-DOWN", flat_text)
        self.assertNotIn("DETAILED HOLDINGS BY SECTOR", flat_text)
        self.assertNotIn("SMALLCASE STOCK EXPOSURE & OVERLAP MAPPING", flat_text)
        self.assertIn('"Trim on Rallies ("&TEXT(I', flat_text)
        self.assertIn('"Accumulate on Dips ("&TEXT(ABS(I', flat_text)

        cf_terms = [
            r["addConditionalFormatRule"]["rule"]["booleanRule"]["condition"].get("values", [{}])[0].get("userEnteredValue")
            for r in captured_reqs
            if "addConditionalFormatRule" in r and "booleanRule" in r["addConditionalFormatRule"]["rule"]
        ]
        self.assertIn("Trim", cf_terms)
        self.assertIn("Accumulate", cf_terms)
        self.assertIn("Maintain", cf_terms)

        # Old chart deleted and 2 new charts (Donut + Grouped Bar) created
        del_objs = [r["deleteEmbeddedObject"]["objectId"] for r in captured_reqs if "deleteEmbeddedObject" in r]
        self.assertEqual(del_objs, [999])
        add_charts = [r["addChart"]["chart"]["spec"] for r in captured_reqs if "addChart" in r]
        self.assertEqual(len(add_charts), 2)
        self.assertIn("pieChart", add_charts[0])
        self.assertEqual(add_charts[0]["pieChart"]["pieHole"], 0.45)
        self.assertIn("basicChart", add_charts[1])
        self.assertEqual(add_charts[1]["basicChart"]["chartType"], "BAR")
        # Verify domain and series startRowIndex match when headerCount == 1
        dom_src = add_charts[1]["basicChart"]["domains"][0]["domain"]["sourceRange"]["sources"][0]
        ser_src = add_charts[1]["basicChart"]["series"][0]["series"]["sourceRange"]["sources"][0]
        self.assertEqual(dom_src["startRowIndex"], ser_src["startRowIndex"])
        self.assertEqual(dom_src["endRowIndex"], ser_src["endRowIndex"])

        # Verify read_symbols(sh) stops at COMBINED TOTAL and ignores sector/holdings rows below
        mock_ws.get_all_values.return_value = all_data
        syms = portfolio_builder.read_symbols(mock_sh)
        self.assertEqual(syms, ["HDFCBANK", "TCS"])


if __name__ == "__main__":
    unittest.main()
