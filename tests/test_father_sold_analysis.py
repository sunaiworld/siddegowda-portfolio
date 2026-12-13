import os
import sys
import unittest
from datetime import date

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

import father_sold_analysis as fsa


class TestFatherSoldAnalysis(unittest.TestCase):

    def test_lump_sum_single_buy_single_sell_cagr_equals_xirr(self):
        orders = [
            {
                "order_id": "1",
                "symbol": "TESTCO",
                "stock_name": "TEST CO LTD",
                "action": "BUY",
                "qty": 10.0,
                "value": 10000.0,
                "dt": date(2025, 1, 1),
                "date": date(2025, 1, 1),
                "date_iso": "2025-01-01",
                "source": "mock.xlsx",
            },
            {
                "order_id": "2",
                "symbol": "TESTCO",
                "stock_name": "TEST CO LTD",
                "action": "SELL",
                "qty": 10.0,
                "value": 12000.0,
                "dt": date(2026, 1, 1),
                "date": date(2026, 1, 1),
                "date_iso": "2026-01-01",
                "source": "mock.xlsx",
            },
        ]
        res = fsa.analyze_father_sold_stocks(orders=orders)
        self.assertEqual(len(res["rows"]), 1)
        row = res["rows"][0]
        self.assertEqual(row["qty_sold"], 10.0)
        self.assertEqual(row["rem_qty"], 0.0)
        self.assertEqual(row["purchase_cost"], 10000.0)
        self.assertEqual(row["sale_value"], 12000.0)
        self.assertEqual(row["realised_pnl"], 2000.0)
        self.assertEqual(row["holding_days"], 365)
        self.assertTrue(row["is_lump_sum"])
        self.assertAlmostEqual(row["xirr"], 0.20, places=5)
        self.assertAlmostEqual(row["cagr"], 0.20, places=5)

    def test_partial_sell_multi_lot_fifo_and_no_cagr(self):
        orders = [
            {
                "order_id": "1",
                "symbol": "PARTCO",
                "stock_name": "PART CO LTD",
                "action": "BUY",
                "qty": 10.0,
                "value": 1000.0,
                "dt": date(2024, 1, 1),
                "date": date(2024, 1, 1),
                "date_iso": "2024-01-01",
                "source": "mock.xlsx",
            },
            {
                "order_id": "2",
                "symbol": "PARTCO",
                "stock_name": "PART CO LTD",
                "action": "BUY",
                "qty": 10.0,
                "value": 1200.0,
                "dt": date(2024, 7, 1),
                "date": date(2024, 7, 1),
                "date_iso": "2024-07-01",
                "source": "mock.xlsx",
            },
            {
                "order_id": "3",
                "symbol": "PARTCO",
                "stock_name": "PART CO LTD",
                "action": "SELL",
                "qty": 15.0,
                "value": 2250.0,
                "dt": date(2025, 1, 1),
                "date": date(2025, 1, 1),
                "date_iso": "2025-01-01",
                "source": "mock.xlsx",
            },
        ]
        res = fsa.analyze_father_sold_stocks(orders=orders)
        row = res["rows"][0]
        self.assertEqual(row["qty_sold"], 15.0)
        self.assertEqual(row["rem_qty"], 5.0)
        # FIFO consumes 10 @ 100 (1000) + 5 @ 120 (600) = 1600
        self.assertEqual(row["purchase_cost"], 1600.0)
        self.assertEqual(row["realised_pnl"], 650.0)
        self.assertFalse(row["is_lump_sum"])
        self.assertIsNone(row["cagr"])
        self.assertIsNotNone(row["xirr"])

    def test_portfolio_xirr_is_cashflow_based_not_simple_average(self):
        # Stock A: 100,000 for 365 days -> +10% (10,000 profit)
        # Stock B: 1,000 for 365 days -> +100% (1,000 profit)
        # Simple avg = 55%, cashflow XIRR = (111,000 / 101,000) - 1 = 9.901%
        orders = [
            {"order_id": "1", "symbol": "BIG", "stock_name": "BIG", "action": "BUY", "qty": 100.0, "value": 100000.0, "dt": date(2025, 1, 1), "date": date(2025, 1, 1), "date_iso": "2025-01-01", "source": "m"},
            {"order_id": "2", "symbol": "BIG", "stock_name": "BIG", "action": "SELL", "qty": 100.0, "value": 110000.0, "dt": date(2026, 1, 1), "date": date(2026, 1, 1), "date_iso": "2026-01-01", "source": "m"},
            {"order_id": "3", "symbol": "TINY", "stock_name": "TINY", "action": "BUY", "qty": 10.0, "value": 1000.0, "dt": date(2025, 1, 1), "date": date(2025, 1, 1), "date_iso": "2025-01-01", "source": "m"},
            {"order_id": "4", "symbol": "TINY", "stock_name": "TINY", "action": "SELL", "qty": 10.0, "value": 2000.0, "dt": date(2026, 1, 1), "date": date(2026, 1, 1), "date_iso": "2026-01-01", "source": "m"},
        ]
        res = fsa.analyze_father_sold_stocks(orders=orders)
        self.assertAlmostEqual(res["summary"]["overall_xirr"], 11000.0 / 101000.0, places=5)

    def test_real_groww_data_reconciliation(self):
        res = fsa.analyze_father_sold_stocks()
        rows = res["rows"]
        summary = res["summary"]
        unmatched = res["unmatched_sells"]

        self.assertEqual(summary["stocks_count"], 63)
        self.assertEqual(len(rows), 63)
        self.assertEqual(len(unmatched), 5)
        self.assertAlmostEqual(summary["total_purchase_cost"], 1854548.52, places=2)
        self.assertAlmostEqual(summary["total_sale_value"], 2290379.05, places=2)
        self.assertAlmostEqual(summary["net_realised_pnl"], 435830.53, places=2)
        self.assertAlmostEqual(summary["overall_xirr"] * 100, 24.23, places=1)

        # Verify BAJFINANCE 10x (2:1 split + 4:1 bonus) reconciliation
        baj = next(r for r in rows if r["symbol"] == "BAJFINANCE")
        self.assertEqual(baj["qty_sold"], 105.0)
        self.assertEqual(baj["rem_qty"], 260.0)
        self.assertGreater(baj["realised_pnl"], 38000.0)

        # Verify highest & lowest XIRR
        self.assertEqual(summary["highest_xirr"]["symbol"], "LALPATHLAB")
        self.assertEqual(summary["lowest_xirr"]["symbol"], "GPPL")

        # Verify sheet rows + formatting generation
        all_data = []
        meta = fsa.append_father_sold_section(all_data, 22)
        self.assertGreater(len(all_data), 75)
        reqs = fsa.get_father_sold_format_reqs(12345, meta, 22)
        self.assertGreater(len(reqs), 50)
        # Ensure no merge crosses frozen col 0 -> 1
        for r in reqs:
            if "mergeCells" in r:
                rng = r["mergeCells"]["range"]
                self.assertFalse(rng["startColumnIndex"] < 1 < rng["endColumnIndex"])

    def test_real_zerodha_sunai_data_reconciliation(self):
        orders = fsa.load_sunai_stock_orders()
        # Ensure MF tradebook files are excluded
        self.assertTrue(all("-MF_" not in o["source"] for o in orders))
        self.assertGreater(len(orders), 3000)

        res = fsa.analyze_sunai_sold_stocks(orders=orders)
        rows = res["rows"]
        summary = res["summary"]
        unmatched = res["unmatched_sells"]

        self.assertEqual(summary["stocks_count"], 238)
        self.assertEqual(len(rows), 238)
        pure = [u for u in unmatched if u.get("is_pure")]
        partial = [u for u in unmatched if not u.get("is_pure")]
        self.assertEqual(len(pure), 7)
        self.assertEqual(len(partial), 38)

        self.assertAlmostEqual(summary["total_purchase_cost"], 6931162.03, places=2)
        self.assertAlmostEqual(summary["total_sale_value"], 8265507.43, places=2)
        self.assertAlmostEqual(summary["net_realised_pnl"], 1334345.40, places=2)
        self.assertAlmostEqual(summary["overall_xirr"] * 100, 13.21, places=1)

        # Verify same-ISIN renames & bonus reconciliations
        by_sym = {r["symbol"]: r for r in rows}
        self.assertEqual(by_sym["ETERNAL"]["qty_sold"], 725.0)
        self.assertEqual(by_sym["ETERNAL"]["rem_qty"], 0.0)
        self.assertEqual(by_sym["TMPV"]["qty_sold"], 169.0)
        self.assertEqual(by_sym["TMPV"]["rem_qty"], 0.0)
        self.assertEqual(by_sym["TIMETECHNO"]["rem_qty"], 0.0)
        self.assertEqual(by_sym["MAHSEAMLES"]["rem_qty"], 0.0)
        self.assertGreater(by_sym["PIDILITIND"]["realised_pnl"], 20000.0)
        self.assertNotIn(".NS,", by_sym["EMBASSY"]["stock_name"])
        self.assertNotIn(".NS,", by_sym["INDIGRID"]["stock_name"])

        self.assertEqual(summary["highest_xirr"]["symbol"], "OIL")
        self.assertEqual(summary["lowest_xirr"]["symbol"], "DREAMFOLKS")

        # Verify sheet rows + formatting generation
        all_data = []
        meta = fsa.append_sunai_sold_section(all_data, 22)
        self.assertEqual(all_data[meta["banner_rows"][0]][0], "Zerodha (Sunai) Sold Stocks – Performance Analysis")
        self.assertGreater(len(all_data), 255)
        reqs = fsa.get_father_sold_format_reqs(12345, [meta], 22)
        self.assertGreater(len(reqs), 200)
        for r in reqs:
            if "mergeCells" in r:
                rng = r["mergeCells"]["range"]
                self.assertFalse(rng["startColumnIndex"] < 1 < rng["endColumnIndex"])


if __name__ == "__main__":
    unittest.main()
