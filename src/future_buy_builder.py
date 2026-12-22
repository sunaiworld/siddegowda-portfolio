import os
import json
import time
import logging
import statistics
import requests
import math
from datetime import datetime, date, timezone
from concurrent.futures import ThreadPoolExecutor, as_completed
import numpy as np
import pandas as pd
import yfinance as yf
import gspread
from google.oauth2.service_account import Credentials
import fund_cache

import portfolio_analytics

from news_engine.sources import google_news_rss
from news_engine import classifier

log = logging.getLogger("portfolio")

from config import *
from sheet_formatter import *
from legacy_sheet_schema import (
    build_legacy_result_row,
    LEGACY_GITHUB_DATA_COLS,
    LEGACY_GITHUB_DATA_HEADER_NAMES,
    LEGACY_GITHUB_DATA_COL_WIDTHS,
    LEGACY_GROUP_DEFS,
    clean_row,
)
from score_engine import *
from data_fetcher import fetch_prices_batch, fetch_technicals, fetch_rev_growth, get_benchmark_context



# ══════════════════════════════════════════════
# WATCHLIST PROCESSING (Future Buy, and any future
# watchlist added to WATCHLISTS). Market-data only —
# no qty, no buy price, no purchase date, no XIRR/SL/
# target alerts. Duplicate symbols vs Portfolio/GITHUB
# DATA are independent here and never touch holdings
# or portfolio-value calculations.
# ══════════════════════════════════════════════
def process_watchlist_tab(sh, tab_name, symbols, nc_cache=None, shared_prices=None, shared_fund=None, shared_tech=None, shared_rev=None, sector_weights=None, portfolio_value=None, benchmark_ctx=None, holding_weights=None):
    if not symbols:
        log.warning(f"{tab_name}: no symbols configured, skipping")
        return []

    shared_prices = shared_prices or {}
    shared_fund = shared_fund or {}
    shared_tech = shared_tech or {}
    shared_rev = shared_rev or {}

    missing_syms = [s for s in symbols if s not in shared_prices]
    prices = shared_prices.copy()
    if missing_syms:
        log.info(f"{tab_name}: fetching prices for {len(missing_syms)} new symbols...")
        prices.update(fetch_prices_batch(missing_syms))

    wl_cache = fund_cache.load_cache(sh)
    
    missing_fund = [s for s in symbols if s not in shared_fund]
    fund_map = shared_fund.copy()
    if missing_fund:
        log.info(f"{tab_name}: fetching fundamentals for {len(missing_fund)} new symbols...")
        def _fetch_fund(sym):
            return sym, fund_cache.get_or_fetch_fundamentals(sym, wl_cache, max_age_days=FUNDAMENTALS_CACHE_DAYS)
        with ThreadPoolExecutor(max_workers=TECH_WORKERS) as ex:
            futures = {ex.submit(_fetch_fund, sym): sym for sym in missing_fund}
            for fut in as_completed(futures):
                sym = futures[fut]
                try:
                    _, data = fut.result()
                    fund_map[sym] = data
                except Exception as e:
                    fund_map[sym] = {}
        fund_cache.save_cache(sh, wl_cache)

    missing_tech = [s for s in symbols if s not in shared_tech]
    tech_map = shared_tech.copy()
    rev_map = shared_rev.copy()
    if missing_tech:
        log.info(f"{tab_name}: fetching tech/growth for {len(missing_tech)} new symbols...")
        def _fetch_tech(sym):
            return sym, fetch_technicals(sym), fetch_rev_growth(sym)
        with ThreadPoolExecutor(max_workers=TECH_WORKERS) as ex:
            futures = {ex.submit(_fetch_tech, sym): sym for sym in missing_tech}
            for fut in as_completed(futures):
                sym = futures[fut]
                try:
                    _, tech, rev_gr = fut.result()
                    tech_map[sym] = tech
                    rev_map[sym] = rev_gr
                    if tech.get("beta_nifty") is not None:
                        fund_map.setdefault(sym, {})["beta"] = tech["beta_nifty"]
                except Exception as e:
                    log.warning(f"  tech/growth failed {sym}: {e}")
                    tech_map[sym] = {}
                    rev_map[sym] = None

    if benchmark_ctx is None:
        benchmark_ctx = get_benchmark_context()

    rows = []
    for sym in symbols:
        cmp = prices.get(sym)
        if not cmp:
            log.warning(f"  SKIP {sym} ({tab_name}) — no price")
            continue

        f = fund_map.get(sym, {})
        tech = tech_map.get(sym, {})
        rev_gr = rev_map.get(sym)

        nd = (nc_cache or {}).get(sym.upper(), {})
        sec_name = f.get("sector") or ""
        p_ctx = {
            "position_wt_pct": (holding_weights or {}).get(sym),
            "sector_wt_pct": (sector_weights or {}).get(sec_name) if sec_name else None,
        }

        row, archetype, tot_sc, final_action = build_legacy_result_row(
            sym, cmp, f, tech, rev_gr, xirr_val="", news_data=nd if nd else None,
            benchmark_ctx=benchmark_ctx, portfolio_ctx=p_ctx,
        )
        rows.append(row)
        news_tag = f" | News:{nd.get('sentiment','')}" if nd.get('sentiment') else ""
        log.info(f"  {sym:12} | {archetype:25} | Total:{tot_sc:3} | {final_action}{news_tag}")

    # Opportunity-first ordering: sort by Buying Zone priority, then Total Score descending
    ZONE_RANK = {
        "🟢🟢 ADD AGGRESSIVELY": 1,
        "🟢 ACCUMULATE": 2,
        "🟡 SMALL BUY": 3,
        "❌ WAIT": 4,
        "🔎 INVESTIGATE": 5,
    }
    C_MAP = LEGACY_GITHUB_DATA_COLS
    def _watchlist_sort_key(r):
        zone_str = str(r[C_MAP["buying_zone"]]).strip() if len(r) > C_MAP["buying_zone"] else ""
        z_rank = ZONE_RANK.get(zone_str, 9)
        tot_val = 0.0
        if len(r) > C_MAP["total"] and r[C_MAP["total"]] != "":
            try:
                tot_val = float(r[C_MAP["total"]])
            except:
                pass
        return (z_rank, -tot_val)

    rows.sort(key=_watchlist_sort_key)

    write_future_buy_tab(sh, rows, tab_name=tab_name, sector_weights=sector_weights, portfolio_value=portfolio_value)
    return rows


def write_future_buy_tab(sh, rows, tab_name="Future Buy", sector_weights=None, portfolio_value=None):
    """
    Writes the Future Buy watchlist tab with the complete watchlist ordered
    opportunity-first with full GITHUB DATA styling and group headers.
    """
    from sheet_writer import clear_sheet_safe, update_sheet_safe, batch_update_safe

    C = LEGACY_GITHUB_DATA_COLS
    num_cols = len(C)

    FROZEN_COLS = 2
    headers = [""] * num_cols
    widths  = [70] * num_cols
    for key, idx in C.items():
        headers[idx] = LEGACY_GITHUB_DATA_HEADER_NAMES.get(key, key)
        widths[idx]  = LEGACY_GITHUB_DATA_COL_WIDTHS.get(key, 70)

    group_ranges = [(C[sk], C[ek], label) for sk, ek, label in LEGACY_GROUP_DEFS]
    group_row = [""] * num_cols
    for start_col, end_col, label in group_ranges:
        label_col = FROZEN_COLS if (start_col < FROZEN_COLS <= end_col) else start_col
        group_row[label_col] = label

    watchlist_rows = group_rows_by_mcap_tier(
        [clean_row(r) for r in (rows or [])], C["mcap"], num_cols,
        row_num_col_idx=C["row_num"], label_col_idx=C["symbol"],
    )

    all_data = [group_row, headers] + watchlist_rows

    try:
        ws = sh.worksheet(tab_name)
    except Exception:
        ws = sh.add_worksheet(tab_name, rows=len(all_data) + 20, cols=num_cols)

    import sheet_writer

    try:
        sheet_writer.clear_sheet_safe(ws)
    except Exception as e:
        log.error(f"[write_future_buy_tab] watchlist='{tab_name}' tab='{tab_name}' stage='clear worksheet' failed ({type(e).__name__}): {e}")
        raise

    try:
        sheet_writer.batch_update_safe(sh, clear_all_formatting_reqs(ws.id))
    except Exception as e:
        log.error(f"[write_future_buy_tab] watchlist='{tab_name}' tab='{tab_name}' stage='clear formatting' failed ({type(e).__name__}): {e}")
        raise

    try:
        sheet_writer.update_sheet_safe(ws, "A1", all_data, value_input_option="USER_ENTERED")
    except Exception as e:
        log.error(f"[write_future_buy_tab] watchlist='{tab_name}' tab='{tab_name}' stage='write row data + headers' failed ({type(e).__name__}): {e}. "
                  f"Worksheet was already cleared — '{tab_name}' has no data/formatting until the next successful run.")
        raise

    reqs = [{"clearBasicFilter": {"sheetId": ws.id}}]
    reqs += build_legacy_github_data_format_requests(
        ws.id, watchlist_rows, start_row=0, freeze_rows=2, freeze_cols=2, tab_name=tab_name
    )

    try:
        sheet_writer.batch_update_safe(sh, reqs)
    except Exception as e:
        log.error(f"[write_future_buy_tab] watchlist='{tab_name}' tab='{tab_name}' stage='apply formatting' "
                  f"failed ({type(e).__name__}): {e}. Row data was written but '{tab_name}' may be "
                  f"partially/un-styled until the next successful run.")
        raise

    log.info(f"{tab_name} tab written and formatted ({len(rows)} rows)")
    return ws


def process_all_watchlists(sh, nc_cache=None, shared_prices=None, shared_fund=None, shared_tech=None, shared_rev=None, sector_weights=None, portfolio_value=None, benchmark_ctx=None, holding_weights=None):
    all_rows = {}
    for tab_name, symbols in WATCHLISTS.items():
        try:
            rows = process_watchlist_tab(
                sh, tab_name, symbols, nc_cache=nc_cache,
                shared_prices=shared_prices, shared_fund=shared_fund,
                shared_tech=shared_tech, shared_rev=shared_rev,
                sector_weights=sector_weights, portfolio_value=portfolio_value,
                benchmark_ctx=benchmark_ctx, holding_weights=holding_weights
            )
            all_rows[tab_name] = rows
        except Exception as e:
            log.error(
                f"[process_all_watchlists] watchlist='{tab_name}' tab='{tab_name}' FAILED "
                f"({type(e).__name__}): {e}. Worksheet was modified or cleared — '{tab_name}' may be in a partial/failed state.",
                exc_info=True,
            )
            raise
    return all_rows

