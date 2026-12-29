"""
Stock Discovery Engine Orchestrator (`stock_discovery/main.py`).
Operates completely independently of the existing portfolio pipeline.
"""

import argparse
import logging
import os
import sys

_PKG_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(_PKG_DIR)
_SRC_DIR = os.path.join(_REPO_ROOT, "src")
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

import sheet_writer

from stock_discovery.config import (
    BENCHMARK_INDICES,
    FUNDAMENTALS_DB_PATH,
    MAX_FUNDAMENTALS_REFRESH_PER_RUN,
    OHLCV_DB_PATH,
    SECTOR_INDEX_MAP,
)
from stock_discovery.dashboard.google_sheets_writer import write_all_discovery_tabs
from stock_discovery.dashboard.telegram_notifier import send_discovery_alert
from stock_discovery.data.data_validation import validate_fundamental_data, validate_price_data
from stock_discovery.data.events_monitor import collect_events_and_risks
from stock_discovery.data.financial_data import fetch_nse_corporate_announcements, load_all_fundamentals, refresh_fundamentals_incremental
from stock_discovery.data.market_regime import analyze_market_regime
from stock_discovery.data.price_data import load_bulk_ohlcv, resolve_latest_nse_trading_date, sync_ohlcv_and_benchmarks
from stock_discovery.fundamental.longterm_scanner import scan_longterm_universe
from stock_discovery.history.backtester import run_swing_backtest
from stock_discovery.history.signal_tracking import update_signal_history
from stock_discovery.technical.indicators import compute_indicators
from stock_discovery.technical.swing_scanner import scan_swing_universe
from stock_discovery.universe.nifty500 import refresh_nifty500_universe

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("stock_discovery")


def run_discovery_pipeline(
    dry_run=False,
    skip_sheets=False,
    skip_telegram=False,
    max_fund_refresh=MAX_FUNDAMENTALS_REFRESH_PER_RUN,
    limit=None,
    run_backtest=False,
):
    # 1. Load NSE 500 constituents
    td = resolve_latest_nse_trading_date()
    td_str = td.isoformat()
    universe, univ_meta = refresh_nifty500_universe(as_of_date=td_str)
    if limit and int(limit) > 0:
        universe = universe[:int(limit)]
    symbols = [r["Symbol"] for r in universe]
    log.info(f"[1/8] Universe loaded: {len(symbols)} stocks (source={univ_meta['source']}, date={td_str})")

    # 2. Sync OHLCV + NSE Bhavcopy Delivery + Indices
    sync_stats = sync_ohlcv_and_benchmarks(symbols, trading_date=td, db_path=OHLCV_DB_PATH)
    log.info(f"[2/8] OHLCV synced: {sync_stats}")

    idx_keys = [f"IDX:{cfg['nse_name']}" for cfg in BENCHMARK_INDICES.values()] + [
        f"IDX:{nse_name}" for nse_name, _ in SECTOR_INDEX_MAP.values()
    ]
    idx_keys = list(dict.fromkeys(idx_keys))
    ohlcv_map = load_bulk_ohlcv(symbols, db_path=OHLCV_DB_PATH)
    index_ohlcv_map = load_bulk_ohlcv(idx_keys, db_path=OHLCV_DB_PATH)

    # 3. Validate OHLCV & compute indicators
    price_val_map = {}
    indicators_by_sym = {}
    cmp_map = {}
    delivery_count = 0
    for sym in symbols:
        df = ohlcv_map.get(sym)
        pv = validate_price_data(sym, df, target_date_str=td_str)
        price_val_map[sym] = pv
        if pv.get("has_delivery"):
            delivery_count += 1
        if pv.get("valid"):
            ind = compute_indicators(df)
            if ind:
                indicators_by_sym[sym] = ind
                cmp_map[sym] = ind.get("cmp")

    # 4. Market Regime & Sector Rotation
    regime_info = analyze_market_regime(index_ohlcv_map, indicators_by_sym)
    log.info(f"[3/8] Market Regime: {regime_info['regime']} | Nifty50={regime_info['nifty50_cmp']} | >50EMA={regime_info['pct_above_50dma']}%")

    # 5. Swing Scanner (load cached fundamentals early for Recovery Watch fundamental-deterioration guard)
    cached_fmap = load_all_fundamentals(db_path=FUNDAMENTALS_DB_PATH)
    fund_det_map = {}
    for s, cf in cached_fmap.items():
        yg = cf.get("yf_earn_growth")
        if yg is not None and yg <= -20.0:
            fund_det_map[s] = True
    swing_results = scan_swing_universe(
        universe, ohlcv_map, index_ohlcv_map, regime_info, price_val_map, fund_deterioration_map=fund_det_map
    )
    prio_syms = [r["symbol"] for r in swing_results[:120]]
    log.info(f"[4/8] Swing Scanner: {len(swing_results)} evaluated | Top={swing_results[0]['symbol']} (Opp={swing_results[0]['swing_score']}, Mom={swing_results[0]['momentum_score']}, ET={swing_results[0]['entry_timing_score']})" if swing_results else "[4/8] Swing Scanner: 0 evaluated")

    # 6. Incremental Fundamentals & Long-Term Scanner (100-pt fundamental model)
    eff_refresh = None if (max_fund_refresh is not None and int(max_fund_refresh) < 0) else max_fund_refresh
    fund_map, fund_stats = refresh_fundamentals_incremental(
        symbols, priority_symbols=prio_syms, max_refresh=eff_refresh, db_path=FUNDAMENTALS_DB_PATH
    )
    fund_val_map = {s: validate_fundamental_data(s, fund_map.get(s), today_str=td_str) for s in symbols}
    lt_results = scan_longterm_universe(
        universe, fund_map, cmp_map, fund_val_map, indicators_by_sym=indicators_by_sym
    )
    mcap_map = {r["symbol"]: r.get("mcap_cr") for r in lt_results}
    for sr in swing_results:
        if sr.get("mcap_cr") is None:
            sr["mcap_cr"] = mcap_map.get(sr["symbol"])
    log.info(f"[5/8] Long-Term Scanner: {len(lt_results)} scored (cached={fund_stats['cached_available']}/{len(symbols)})")

    # 7. Corporate Events & Risk Monitor
    nse_ann = fetch_nse_corporate_announcements()
    events_by_sym, events_high = collect_events_and_risks(symbols, nse_ann, lt_results)

    # 8. Signal History + Optional Backtest
    signal_records, improving = update_signal_history(td_str, swing_results, lt_results, regime_info, ohlcv_map, index_ohlcv_map)

    bt_summary = None
    if run_backtest:
        bt_summary = run_swing_backtest(universe, ohlcv_map, index_ohlcv_map)
        log.info(f"[6/8] Backtest complete: 80+={bt_summary.get('score_80_plus')}, 65-79={bt_summary.get('score_65_79')}")

    meta_stats = {
        "universe_count": len(symbols),
        "price_valid_count": sum(1 for v in price_val_map.values() if v.get("valid")),
        "fund_cached_count": fund_stats["cached_available"],
        "delivery_count": delivery_count,
    }

    if not dry_run and not skip_sheets:
        gc = sheet_writer.get_gspread_client()
        sh = gc.open_by_key(os.environ["SHEET_ID"])
        write_all_discovery_tabs(
            sh, td_str, regime_info, swing_results, lt_results, improving, events_by_sym, events_high, signal_records, meta_stats
        )
        log.info("[7/8] Updated 5 Stock Discovery Google Sheets tabs")
    else:
        log.info("[7/8] Skipped Google Sheets write (--dry-run / --skip-sheets)")

    if not dry_run and not skip_telegram:
        send_discovery_alert(td_str, regime_info, swing_results, lt_results, improving, events_high)
        log.info("[8/8] Sent Stock Discovery Telegram summary")
    else:
        log.info("[8/8] Skipped Telegram alert (--dry-run / --skip-telegram)")

    return {
        "trading_date": td_str,
        "meta_stats": meta_stats,
        "regime_info": regime_info,
        "swing_top": swing_results[:10],
        "lt_top": lt_results[:10],
        "events_high_count": len(events_high),
        "signals_logged": len(signal_records),
        "backtest": bt_summary,
    }


def main():
    parser = argparse.ArgumentParser(description="NSE 500 Personal Stock Discovery Engine")
    parser.add_argument("--dry-run", action="store_true", help="Run scanners without modifying Google Sheets or sending Telegram")
    parser.add_argument("--skip-sheets", action="store_true", help="Skip Google Sheets write")
    parser.add_argument("--skip-telegram", action="store_true", help="Skip Telegram alert")
    parser.add_argument("--max-fund-refresh", type=int, default=MAX_FUNDAMENTALS_REFRESH_PER_RUN, help="Max symbols to refresh fundamentals per run (-1 for all)")
    parser.add_argument("--limit", type=int, default=None, help="Limit universe size for smoke tests")
    parser.add_argument("--backtest", action="store_true", help="Run walk-forward historical backtest")
    args = parser.parse_args()

    res = run_discovery_pipeline(
        dry_run=args.dry_run,
        skip_sheets=args.skip_sheets,
        skip_telegram=args.skip_telegram,
        max_fund_refresh=args.max_fund_refresh,
        limit=args.limit,
        run_backtest=args.backtest,
    )
    log.info(f"Finished Stock Discovery for {res['trading_date']} | SwingTop={len(res['swing_top'])} | LTTop={len(res['lt_top'])}")


if __name__ == "__main__":
    main()
