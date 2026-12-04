#!/usr/bin/env python3
"""
SIDDEGOWDA PORTFOLIO — Main Portfolio Updater
Builds and updates the Portfolio tab in Google Sheets using trade data
from data/imports/ (Zerodha and Groww imports via load_all_trades), excluding smallcases.

Applies the canonical table structure, column layout, number formatting,
and visual styling:
- Symbol, Shares, Avg Buy, CMP, Day Chg%, 1W/1M/3M/6M Return %,
  12 Months, Invested, Value, P&L, XIRR, Return %, Wt %, Stop Loss, Target, Buy More@, Signal.
- Currency and percentage number formatting.
- Canonical cell colorings: Stop Loss, Target, Buy More@, P&L, Return %, Signals, 12 Months.
- Filter, frozen headers, and subtotal row.

Usage:
  python scripts/update_portfolio_tab.py [--dry-run]
"""

import sys
import os
import json
import csv
import argparse
import logging
from datetime import datetime, date
from concurrent.futures import ThreadPoolExecutor, as_completed

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

from config import SHEET_ID, TECH_WORKERS, FUNDAMENTALS_CACHE_DAYS
from sheet_writer import get_gspread_client
from portfolio_builder import load_all_trades, compute_holdings, build_portfolio, write_portfolio
from data_fetcher import fetch_prices_batch, fetch_technicals, fetch_fundamentals
import smallcase_loader
import fund_cache
import sector_allocation

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S"
)
log = logging.getLogger("update_portfolio")


def _load_local_fund_map(symbols):
    """Load fundamentals from local snapshots + local .cache JSON, fetching missing via yfinance."""
    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    fund_map = {}

    for snap_rel in (
        os.path.join("data", "snapshots", "2026-11", "future_buy_snapshot.csv"),
        os.path.join("data", "snapshots", "2026-11", "github_data_snapshot.csv"),
    ):
        snap_path = os.path.join(repo_root, snap_rel)
        if not os.path.isfile(snap_path):
            continue
        try:
            with open(snap_path, "r", encoding="utf-8") as fp:
                for row in csv.DictReader(fp):
                    sym = str(row.get("Symbol") or "").strip().upper()
                    if not sym:
                        continue
                    entry = fund_map.setdefault(sym, {})
                    if row.get("Sector"):
                        entry["sector"] = row["Sector"].strip()
                    if row.get("Industry"):
                        entry["industry"] = row["Industry"].strip()
                    for csv_col, key in (
                        ("PE", "pe"), ("P/B", "pb"), ("ROE%", "roe"), ("ROA%", "roa"),
                        ("Debt/Equity", "debt_eq"), ("Rev Growth%", "rev_growth"), ("Beta", "beta"),
                    ):
                        val = str(row.get(csv_col) or "").replace("%", "").replace(",", "").strip()
                        if val and entry.get(key) is None:
                            try:
                                entry[key] = float(val)
                            except ValueError:
                                pass
        except Exception as e:
            log.warning(f"Could not read snapshot {snap_rel}: {e}")

    local_cache_path = os.path.join(repo_root, "data", ".cache", "fundamentals_local.json")
    local_cache = {}
    if os.path.isfile(local_cache_path):
        try:
            with open(local_cache_path, "r", encoding="utf-8") as fp:
                local_cache = json.load(fp)
        except Exception:
            local_cache = {}

    today_str = date.today().isoformat()
    for sym in symbols:
        if sym in fund_map and fund_map[sym].get("sector"):
            continue
        cached = local_cache.get(sym)
        if isinstance(cached, dict) and cached.get("data"):
            try:
                age = (date.today() - date.fromisoformat(cached.get("date", "2000-01-01"))).days
                if age < FUNDAMENTALS_CACHE_DAYS:
                    fund_map[sym] = cached["data"]
                    continue
            except ValueError:
                pass
        try:
            data = fetch_fundamentals(sym)
            if data:
                fund_map[sym] = data
                local_cache[sym] = {"date": today_str, "data": data}
        except Exception:
            pass

    try:
        os.makedirs(os.path.dirname(local_cache_path), exist_ok=True)
        with open(local_cache_path, "w", encoding="utf-8") as fp:
            json.dump(local_cache, fp, indent=2)
    except Exception:
        pass

    return fund_map


def update_portfolio(dry_run=False, exclude_smallcases=False, reset_targets=False):
    log.info("Loading main portfolio trades from data/imports/...")
    trades = load_all_trades()
    if not trades:
        log.warning("No trades found in data/imports/. Aborting.")
        return False

    holdings = compute_holdings(trades)
    log.info(f"Computed {len(holdings)} active holdings across {len(trades)} raw trade rows.")

    if exclude_smallcases:
        sc_map, sc_symbols = smallcase_loader.load_all_smallcases()
        symbols = [
            h["symbol"] for h in holdings.values()
            if h.get("symbol") and h.get("qty", 0) > 0 and smallcase_loader.normalize_symbol(h["symbol"]) not in sc_symbols
        ]
        log.info(f"Identified {len(symbols)} non-smallcase symbols for portfolio.")
    else:
        symbols = [h["symbol"] for h in holdings.values() if h.get("symbol") and h.get("qty", 0) > 0]
        log.info(f"Identified {len(symbols)} total active symbols for portfolio.")
    symbols = sorted(list(set(symbols)))

    log.info(f"Fetching current market prices for {len(symbols)} symbols...")
    prices = fetch_prices_batch(symbols)

    log.info(f"Fetching technical indicators for momentum columns ({TECH_WORKERS} workers)...")
    tech_map = {}
    with ThreadPoolExecutor(max_workers=TECH_WORKERS) as ex:
        futures = {ex.submit(fetch_technicals, sym): sym for sym in symbols}
        for fut in as_completed(futures):
            sym = futures[fut]
            try:
                tech_map[sym] = fut.result()
            except Exception as e:
                log.warning(f"  Failed technicals for {sym}: {e}")
                tech_map[sym] = {}

    log.info("Building Portfolio rows and metrics...")
    portfolio_dict = build_portfolio(prices, tech_map=tech_map, trades=trades, exclude_smallcases=exclude_smallcases)
    combined_rows = portfolio_dict.get("combined", [])

    tot_inv = sum(r["invested"] for r in combined_rows)
    tot_val = sum(r["value"] for r in combined_rows)
    tot_pnl = round(tot_val - tot_inv, 2)
    tot_ret = round((tot_pnl / tot_inv) * 100, 2) if tot_inv else 0.0

    log.info(f"Portfolio Summary: {len(combined_rows)} holdings | Invested: ₹{tot_inv:,.2f} | Value: ₹{tot_val:,.2f} | P&L: ₹{tot_pnl:,.2f} ({tot_ret:.2f}%)")

    mf_holdings, mf_tax_data = sector_allocation.load_mf_portfolio_data()
    smallcase_data = smallcase_loader.load_smallcase_holdings_detailed()
    price_ts_str = datetime.now().strftime("%Y-%m-%d %H:%M IST")

    if dry_run:
        print("\n=== DRY RUN: PORTFOLIO ROWS ===")
        header = f"{'Symbol':<14} {'Shares':>8} {'Avg Buy':>10} {'CMP':>10} {'12 Months':>11} {'Invested':>12} {'Value':>12} {'P&L':>10} {'XIRR':>9} {'Return %':>9} {'Exit Target':<20} {'Signal':<12}"
        print(header)
        print("-" * len(header))
        for r in combined_rows:
            m12_str = f"{r.get('return_12m', '')}%" if r.get('return_12m', '') != "" else ""
            xirr_str = f"{r.get('xirr', '')}%" if r.get('xirr', '') != "" else ""
            print(f"{r['symbol']:<14} {r['shares']:>8.1f} {r['avg_buy']:>10.2f} {r['cmp']:>10.2f} {m12_str:>11} {r['invested']:>12.2f} {r['value']:>12.2f} {r['pnl']:>10.2f} {xirr_str:>9} {r['return_pct']:>8.2f}% {r.get('suggested_exit_target','').replace(chr(10),' | '):<20} {r.get('signal',''):<12}")
        print("-" * len(header))
        tot_xirr_str = f"{portfolio_dict.get('portfolio_xirr', '')}%" if portfolio_dict.get('portfolio_xirr') is not None else ""
        print(f"{'TOTAL':<14} {'':>8} {'':>10} {'':>10} {'':>11} {tot_inv:>12.2f} {tot_val:>12.2f} {tot_pnl:>10.2f} {tot_xirr_str:>9} {tot_ret:>8.2f}%\n")

        local_fund_map = _load_local_fund_map(symbols)
        sec_data = sector_allocation.build_sector_allocation_data(
            combined_rows,
            fund_map=local_fund_map,
            mf_holdings=mf_holdings,
            mf_tax_data=mf_tax_data,
            reset_requested=reset_targets,
            account_rows=portfolio_dict.get("account_rows"),
            smallcase_data=smallcase_data,
            tech_map=tech_map,
            missing_price_holdings=portfolio_dict.get("missing_price_holdings"),
            price_timestamp=price_ts_str,
        )
        print("=== DRY RUN: RECOMMENDED PORTFOLIO ALLOCATION & REBALANCING ===")
        print(f"Scope: {sec_data['scope_label']} | Refresh: {sec_data['refresh_timestamp']}")
        print(
            f"Combined: ₹{sec_data['total_value']:,.2f} | "
            f"Self (Zerodha): ₹{sec_data['self_total_value']:,.2f} | "
            f"Dad (Groww): ₹{sec_data['dad_total_value']:,.2f} | "
            f"Target Sum: {sec_data['target_sum']:.2f}%"
        )
        for sr in sec_data["sector_rows"]:
            print(
                f"{sr['sector']:<26} | Co:{sr['company_count']:>3} | Val: ₹{sr['value']:>12,.2f} | "
                f"Cur:{sr['actual_pct']:>5.2f}% | Rec:{sr['target_pct']:>5.2f}% | Diff:{sr['diff_pct']:>+6.2f}% | "
                f"Adj: ₹{sr['adjustment']:>+11,.2f} | {sr['action']:<8} | {sr['guidance']}"
            )
        audit = sec_data.get("audit", {})
        if audit.get("missing_price_holdings"):
            print("\n=== DATA AUDIT: HOLDINGS WITH MISSING LIVE NSE PRICE ===")
            for mp in audit["missing_price_holdings"]:
                print(f"  {mp['account']} | {mp['symbol']} ({mp['isin']}) | Qty: {mp['shares']} | Cost: ₹{mp['invested']:,.2f}")
        if audit.get("smallcase_snapshot_only"):
            print("\n=== DATA AUDIT: SMALLCASE DEMERGER / SNAPSHOT-ONLY ===")
            for sc in audit["smallcase_snapshot_only"]:
                print(f"  {sc['account']} | {sc['smallcase']} | {sc['symbol']} | Snapshot Qty: {sc['shares']}")
        log.info("Dry-run complete. No Google Sheets updates made.")
        return True

    log.info("Connecting to Google Sheets...")
    client = get_gspread_client()
    sh = client.open_by_key(SHEET_ID) if SHEET_ID else client.open("siddegowda-portfolio")

    fund_map = {}
    try:
        fc_cache = fund_cache.load_cache(sh)
        fund_map = {sym: data for sym, (_, data) in fc_cache.items() if data}
        fc_updated = False
        for sym in symbols:
            if sym not in fund_map or not fund_map.get(sym):
                fdata = fund_cache.get_or_fetch_fundamentals(sym, fc_cache, max_age_days=FUNDAMENTALS_CACHE_DAYS)
                if fdata:
                    fund_map[sym] = fdata
                    fc_updated = True
        if fc_updated:
            fund_cache.save_cache(sh, fc_cache)
    except Exception as e:
        log.warning(f"Could not load Fundamentals Cache: {e}")

    log.info("Writing Portfolio worksheet...")
    write_portfolio(
        sh,
        portfolio_dict,
        tab_name="Portfolio",
        fund_map=fund_map,
        mf_holdings=mf_holdings,
        mf_tax_data=mf_tax_data,
        reset_targets=reset_targets,
        smallcase_data=smallcase_data,
        tech_map=tech_map,
        price_timestamp=price_ts_str,
    )
    log.info("✓ Portfolio tab successfully updated!")
    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Update Portfolio tab in Google Sheets")
    parser.add_argument("--dry-run", action="store_true", help="Print calculated rows without writing to Google Sheets")
    parser.add_argument("--exclude-smallcases", action="store_true", help="Exclude smallcase stocks from Portfolio tab")
    parser.add_argument("--reset-targets", action="store_true", help="Reset sector target allocations to Model Recommended %")
    args = parser.parse_args()

    success = update_portfolio(
        dry_run=args.dry_run,
        exclude_smallcases=args.exclude_smallcases,
        reset_targets=args.reset_targets,
    )
    sys.exit(0 if success else 1)
