import unittest
from unittest.mock import MagicMock, patch
import sys
import os

# Add src to sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

import github_data_builder
import future_buy_builder
import sheet_writer
from sheet_writer import FormattingWriteError
import sheet_formatter


class TestResilienceAndErrors(unittest.TestCase):

    def setUp(self):
        self.mock_sh = MagicMock()
        self.mock_ws = MagicMock()
        self.mock_ws.id = 101
        self.mock_sh.worksheet.return_value = self.mock_ws

    @patch("sheet_writer.time.sleep", return_value=None)
    def test_write_github_data_normal_execution(self, mock_sleep):
        C = github_data_builder.GITHUB_DATA_COLS
        sample_row = [""] * len(C)
        sample_row[C["symbol"]] = "INFY"
        sample_row[C["long_term_status"]] = "Strong + Attractive"
        sample_row[C["swing_status"]] = "Potential Breakout"
        sample_row[C["action"]] = "Research Now"

        with patch("sheet_writer.clear_sheet_safe") as mock_clear,              patch("sheet_writer.batch_update_safe") as mock_batch,              patch("sheet_writer.update_sheet_safe") as mock_update:
            ws = github_data_builder.write_github_data(self.mock_sh, [sample_row], tab_name="GITHUB DATA")
            self.assertEqual(ws, self.mock_ws)
            self.assertTrue(mock_clear.called)
            self.assertTrue(mock_update.called)
            self.assertTrue(mock_batch.called)

    @patch("sheet_writer.time.sleep", return_value=None)
    def test_write_future_buy_tab_normal_execution(self, mock_sleep):
        from legacy_sheet_schema import LEGACY_GITHUB_DATA_COLS
        C = LEGACY_GITHUB_DATA_COLS
        sample_row = [""] * len(C)
        sample_row[C["symbol"]] = "TCS"
        sample_row[C["action"]] = "BUY"
        sample_row[C["buying_zone"]] = "🟢 ACCUMULATE"

        with patch("sheet_writer.clear_sheet_safe") as mock_clear,              patch("sheet_writer.batch_update_safe") as mock_batch,              patch("sheet_writer.update_sheet_safe") as mock_update:
            ws = future_buy_builder.write_future_buy_tab(
                self.mock_sh, [sample_row], tab_name="Future Buy",
                sector_weights={"Technology": 12.0}, portfolio_value=10000000
            )
            self.assertEqual(ws, self.mock_ws)
            self.assertTrue(mock_clear.called)
            self.assertTrue(mock_update.called)
            self.assertTrue(mock_batch.called)

    @patch("sheet_writer.time.sleep", return_value=None)
    def test_write_github_data_clear_failure_raises_explicitly(self, mock_sleep):
        C = github_data_builder.GITHUB_DATA_COLS
        sample_row = [""] * len(C)
        sample_row[C["symbol"]] = "RELIANCE"

        with patch("sheet_writer.clear_sheet_safe", side_effect=Exception("API clear error 503")),              self.assertLogs("portfolio", level="ERROR") as cm:
            with self.assertRaises(Exception) as ctx:
                github_data_builder.write_github_data(self.mock_sh, [sample_row], tab_name="GITHUB DATA")
            self.assertIn("API clear error 503", str(ctx.exception))
            # Verify log contains watchlist, tab, stage, and exception details
            log_output = " ".join(cm.output)
            self.assertIn("stage='clear worksheet'", log_output)
            self.assertIn("tab='GITHUB DATA'", log_output)

    @patch("sheet_writer.time.sleep", return_value=None)
    def test_write_future_buy_formatting_failure_raises_explicitly(self, mock_sleep):
        from legacy_sheet_schema import LEGACY_GITHUB_DATA_COLS
        C = LEGACY_GITHUB_DATA_COLS
        sample_row = [""] * len(C)
        sample_row[C["symbol"]] = "HDFCBANK"

        def batch_side_effect(sh, reqs):
            # Fail only on the large formatting batch, not clear_all_formatting_reqs
            if len(reqs) > 5:
                raise FormattingWriteError("Formatting failed after retries")
            return None

        with patch("sheet_writer.clear_sheet_safe"), \
             patch("sheet_writer.update_sheet_safe"), \
             patch("sheet_writer.batch_update_safe", side_effect=batch_side_effect), \
             self.assertLogs("portfolio", level="ERROR") as cm:
            with self.assertRaises(FormattingWriteError) as ctx:
                future_buy_builder.write_future_buy_tab(
                    self.mock_sh, [sample_row], tab_name="Future Buy"
                )
            self.assertIn("Formatting failed after retries", str(ctx.exception))
            log_output = " ".join(cm.output)
            self.assertIn("stage='apply formatting'", log_output)
            self.assertIn("tab='Future Buy'", log_output)

    @patch("sheet_writer.time.sleep", return_value=None)
    def test_process_all_watchlists_raises_on_failure(self, mock_sleep):
        with patch("future_buy_builder.process_watchlist_tab", side_effect=Exception("Watchlist Sheets quota 429")),              self.assertLogs("portfolio", level="ERROR") as cm:
            with self.assertRaises(Exception) as ctx:
                future_buy_builder.process_all_watchlists(self.mock_sh)
            self.assertIn("Watchlist Sheets quota 429", str(ctx.exception))
            log_output = " ".join(cm.output)
            self.assertIn("[process_all_watchlists]", log_output)
            self.assertIn("FAILED", log_output)

    def test_centralized_color_constants_integrity(self):
        # Verify color constants are defined in sheet_formatter with exact hex values
        self.assertIn("STRONG BUY", sheet_formatter.GITHUB_DATA_ACTION_COLORS)
        self.assertEqual(sheet_formatter.GITHUB_DATA_ACTION_COLORS["STRONG BUY"], ("c6efce", "276221"))
        self.assertIn("🟢🟢 ADD AGGRESSIVELY", sheet_formatter.GITHUB_DATA_BUYING_ZONE_COLORS)
        self.assertEqual(sheet_formatter.GITHUB_DATA_BUYING_ZONE_COLORS["🟢🟢 ADD AGGRESSIVELY"], ("c6efce", "276221"))
        self.assertIn("🟢🟢 ADD AGGRESSIVELY", sheet_formatter.GITHUB_DATA_PRICE_RANGE_LIGHT_COLORS)
        self.assertEqual(sheet_formatter.GITHUB_DATA_PRICE_RANGE_LIGHT_COLORS["🟢🟢 ADD AGGRESSIVELY"], ("c8f5dc", "0b5e2a"))


    def test_identical_cell_formatting_between_github_data_and_future_buy(self):
        """
        Verify Future Buy continues using the untouched legacy 46-column formatter
        while GITHUB DATA uses the redesigned 45-column formatter independently.
        """
        from legacy_sheet_schema import LEGACY_GITHUB_DATA_COLS
        C_fb = LEGACY_GITHUB_DATA_COLS
        fb_rows = []
        for i in range(5):
            r = [""] * len(C_fb)
            r[C_fb["symbol"]] = f"SYM{i}"
            r[C_fb["mcap"]] = "₹50,000 Cr"
            r[C_fb["day_chg_pct"]] = 2.5
            r[C_fb["return_1w"]] = -1.2
            r[C_fb["return_1m"]] = 5.0
            r[C_fb["trend"]] = "Uptrend"
            r[C_fb["technical_setup"]] = "🟢 Tight Base"
            r[C_fb["rsi"]] = 45
            r[C_fb["pe"]] = 22.5
            r[C_fb["eps"]] = 100.0
            r[C_fb["roe"]] = 18.0
            r[C_fb["action"]] = "BUY"
            r[C_fb["buying_zone"]] = "🟢 ACCUMULATE"
            fb_rows.append(r)

        C_gh = github_data_builder.GITHUB_DATA_COLS
        gh_rows = []
        for i in range(5):
            r = [""] * len(C_gh)
            r[C_gh["symbol"]] = f"SYM{i}"
            r[C_gh["mcap"]] = 50000
            r[C_gh["day_chg_pct"]] = 2.5
            r[C_gh["return_1w"]] = -1.2
            r[C_gh["return_1m"]] = 5.0
            r[C_gh["long_term_status"]] = "Strong + Attractive"
            r[C_gh["swing_status"]] = "Improving Momentum"
            r[C_gh["action"]] = "Research Now"
            r[C_gh["changed_today"]] = "Yes"
            gh_rows.append(r)

        gh_reqs, fb_reqs = [], []
        with patch("sheet_writer.clear_sheet_safe"), \
             patch("sheet_writer.update_sheet_safe"), \
             patch("sheet_writer.batch_update_safe", side_effect=lambda sh, r: gh_reqs.extend(r)):
            github_data_builder.write_github_data(self.mock_sh, gh_rows, tab_name="GITHUB DATA")

        with patch("sheet_writer.clear_sheet_safe"), \
             patch("sheet_writer.update_sheet_safe"), \
             patch("sheet_writer.batch_update_safe", side_effect=lambda sh, r: fb_reqs.extend(r)):
            future_buy_builder.write_future_buy_tab(self.mock_sh, fb_rows, tab_name="Future Buy")

        self.assertTrue(any("setBasicFilter" in r for r in gh_reqs))
        self.assertTrue(any("setBasicFilter" in r for r in fb_reqs))
        # Verify Future Buy wrote 47 cols (incl. Row #) while GITHUB DATA wrote 46 cols (incl. Row #)
        fb_filter = [r["setBasicFilter"]["filter"]["range"]["endColumnIndex"] for r in fb_reqs if "setBasicFilter" in r][0]
        gh_filter = [r["setBasicFilter"]["filter"]["range"]["endColumnIndex"] for r in gh_reqs if "setBasicFilter" in r][0]
        self.assertEqual(fb_filter, 47)
        self.assertEqual(gh_filter, 46)

    def test_no_merge_crosses_frozen_columns(self):
        from legacy_sheet_schema import LEGACY_GITHUB_DATA_COLS
        C_gh = github_data_builder.GITHUB_DATA_COLS
        gh_sample = [[""] * len(C_gh) for _ in range(15)]
        for i, r in enumerate(gh_sample):
            r[C_gh["symbol"]] = f"SYM{i}"

        C_fb = LEGACY_GITHUB_DATA_COLS
        fb_sample = [[""] * len(C_fb) for _ in range(15)]
        for i, r in enumerate(fb_sample):
            r[C_fb["symbol"]] = f"SYM{i}"

        for builder_fn, tab_name, sample_rows in [
            (github_data_builder.write_github_data, "GITHUB DATA", gh_sample),
            (future_buy_builder.write_future_buy_tab, "Future Buy", fb_sample),
        ]:
            captured = []
            with patch("sheet_writer.clear_sheet_safe"), \
                 patch("sheet_writer.update_sheet_safe"), \
                 patch("sheet_writer.batch_update_safe", side_effect=lambda sh, r: captured.extend(r)):
                builder_fn(self.mock_sh, sample_rows, tab_name=tab_name)

            # Find frozen columns
            frozen_cols = 0
            for req in captured:
                if "updateSheetProperties" in req:
                    gp = req["updateSheetProperties"].get("properties", {}).get("gridProperties", {})
                    frozen_cols = gp.get("frozenColumnCount", 0)

            # Assert no merge spans startColumnIndex < frozen_cols < endColumnIndex
            for req in captured:
                if "mergeCells" in req:
                    rng = req["mergeCells"]["range"]
                    c_start = rng.get("startColumnIndex", 0)
                    c_end = rng.get("endColumnIndex", 0)
                    self.assertFalse(
                        c_start < frozen_cols < c_end,
                        f"In tab '{tab_name}', mergeCells range {rng} spans across frozenColumnCount={frozen_cols}!"
                    )


if __name__ == "__main__":
    unittest.main()
