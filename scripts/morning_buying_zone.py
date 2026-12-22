#!/usr/bin/env python3
"""
SIDDEGOWDA PORTFOLIO — Morning Buying Zone Update
Runs at 10:00 AM IST via GitHub Actions.

1. Checks whether today is an NSE trading day.
2. Fetches today's 10:00 AM IST market data & technical indicators for stocks in GITHUB DATA.
3. Recalculates scoring, Quality/Valuation/Timing/Total scores, Buying Zones, Price Ranges, and Final Actions.
4. Writes updated values back to GITHUB DATA worksheet in Google Sheets (preserving layout & formatting).
5. Reads updated GITHUB DATA sheet and sends Telegram update message.
6. Supports --dry-run CLI mode for testing without modifying Google Sheets or Telegram.
"""

import sys
import os
import time
import argparse
import logging
import html
from datetime import datetime, timezone, timedelta
from concurrent.futures import ThreadPoolExecutor, as_completed
import yfinance as yf

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'src')))

from config import SHEET_ID, TECH_WORKERS
from sheet_writer import get_gspread_client
from telegram_alerts import send_telegram
from github_data_builder import GITHUB_DATA_COLS, GITHUB_DATA_HEADER_NAMES, build_result_row, write_github_data
from data_fetcher import fetch_prices_batch, fetch_technicals, fetch_rev_growth, get_benchmark_context
import github_data_signals
import fund_cache
import news_engine.news_cache as news_cache

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("morning_update")

IST_TZ = timezone(timedelta(hours=5, minutes=30))

def get_timing_strings():
    """Return explicit timezone-aware (UTC, IST) ISO-formatted strings."""
    now_utc = datetime.now(timezone.utc)
    now_ist = now_utc.astimezone(IST_TZ)
    return now_utc.strftime("%Y-%m-%d %H:%M:%S UTC"), now_ist.strftime("%Y-%m-%d %H:%M:%S IST")

def log_timing(checkpoint: str):
    """Log an explicit timezone-aware checkpoint with UTC and IST timestamps."""
    utc_str, ist_str = get_timing_strings()
    log.info(f"[TIMING] {checkpoint:<26} | UTC: {utc_str} | IST: {ist_str}")

def html_escape(val):
    if val is None:
        return ""
    return html.escape(str(val))

def is_market_open():
    """
    Checks if today is a trading day by looking at weekday and NIFTY 50 data.
    Returns (is_open, current_val, change_pct)
    """
    ist = timezone(timedelta(hours=5, minutes=30))
    now_ist = datetime.now(ist)

    # 1. Weekend check
    if now_ist.weekday() >= 5:  # 5=Sat, 6=Sun
        log.info("[Morning] Weekend detected. Market closed.")
        return False, None, None

    # 2. Check NIFTY 50 data via yfinance
    try:
        nifty = yf.Ticker("^NSEI")
        df = nifty.history(period="5d")
        if df.empty:
            df = nifty.history(period="1d", interval="5m")

        if not df.empty:
            current_val = float(df['Close'].iloc[-1])
            prev_val = float(df['Close'].iloc[-2]) if len(df) >= 2 else current_val
            change_pct = ((current_val - prev_val) / prev_val) * 100 if prev_val else 0.0

            last_date = df.index[-1].date()
            if last_date == now_ist.date():
                log.info(f"[Morning] Confirmed trading day with today's NSE data ({last_date}).")
                return True, current_val, change_pct
            else:
                # If during market hours (09:15 - 15:30 IST) on a weekday, proceed even if Yahoo daily candle is slightly delayed
                market_start = now_ist.replace(hour=9, minute=15, second=0, microsecond=0)
                market_end = now_ist.replace(hour=15, minute=30, second=0, microsecond=0)
                if market_start <= now_ist <= market_end:
                    log.info(f"[Morning] Market hours detected on weekday. Using latest NIFTY 50 value {current_val:.2f}.")
                    return True, current_val, change_pct
                else:
                    log.info(f"[Morning] Latest NSE date is {last_date}, today is {now_ist.date()}. Outside active trading.")
                    return True, current_val, change_pct
        else:
            log.warning("[Morning] No data for NIFTY 50, proceeding on weekday.")
            return True, 0.0, 0.0
    except Exception as e:
        log.error(f"[Morning] Error checking market open status: {e}. Proceeding on weekday.")
        return True, 0.0, 0.0

def normalize_zone(z):
    s = str(z or "").upper().strip()
    if "ADD AGGRESSIVELY" in s:
        return "🟢🟢 ADD AGGRESSIVELY"
    if "INVESTIGATE" in s:
        return "🔎 INVESTIGATE WHY"
    if "ACCUMULATE" in s:
        return "🟢 ACCUMULATE"
    if "SMALL BUY" in s:
        return "🟠 SMALL BUY"
    if "WAIT" in s:
        return "❌ WAIT"
    return None

def send_telegram_morning_update(records, nifty_val, nifty_pct):
    ist = timezone(timedelta(hours=5, minutes=30))
    now_str = datetime.now(ist).strftime("%d-%b-%Y | %I:%M %p IST")

    nifty_v_str = f"{nifty_val:,.2f}" if isinstance(nifty_val, (int, float)) and nifty_val > 0 else "N/A"
    sign = "+" if (isinstance(nifty_pct, (int, float)) and nifty_pct >= 0) else ""
    nifty_p_str = f"({sign}{nifty_pct:.2f}%)" if isinstance(nifty_pct, (int, float)) else ""

    # Redesigned GITHUB DATA alert mode
    is_redesigned = any(
        ("Long-term Status" in r or "Swing Status" in r or r.get("Action") in ("Research Now", "Watch", "Ignore", "Avoid"))
        for r in (records or [])
    )
    if is_redesigned:
        research_now = [r for r in records if r.get("Action") == "Research Now"]
        watch_list = [r for r in records if r.get("Action") == "Watch"]
        changed_list = [r for r in records if str(r.get("Changed Today", "")).strip() == "Yes"]
        avoid_count = sum(1 for r in records if r.get("Action") == "Avoid")
        ignore_count = sum(1 for r in records if r.get("Action") == "Ignore")

        msg = "📊 <b>MORNING GITHUB DATA SIGNAL UPDATE</b>\n"
        msg += f"<i>{now_str}</i>\n"
        msg += f"<b>NIFTY 50:</b> {nifty_v_str} {nifty_p_str}\n"
        msg += "━━━━━━━━━━━━━━━━━━━━\n\n"
        msg += f"<b>🔍 RESEARCH NOW ({len(research_now)})</b> | <b>👀 WATCH ({len(watch_list)})</b> | <b>⚡ CHANGED ({len(changed_list)})</b>\n\n"

        if research_now:
            msg += "<b>🔍 RESEARCH NOW</b>\n"
            for s in research_now[:10]:
                sym = html_escape(s.get("Symbol", "?"))
                cmp = html_escape(s.get("CMP", "N/A"))
                lt = html_escape(s.get("Long-term Status", "N/A"))
                sw = html_escape(s.get("Swing Status", "N/A"))
                rr = html_escape(s.get("Risk-Reward Ratio", "N/A"))
                rsn = html_escape(s.get("Action Reason", ""))
                chg = " ⚡" if s.get("Changed Today") == "Yes" else ""
                msg += f"  • <b>{sym}</b>{chg}: CMP ₹{cmp} | LT: {lt} | Swing: {sw} | RR: {rr} ({rsn})\n"
            if len(research_now) > 10:
                msg += f"  <i>...and {len(research_now) - 10} more</i>\n"
            msg += "\n"

        if watch_list:
            msg += "<b>👀 WATCH</b>\n"
            for s in watch_list[:8]:
                sym = html_escape(s.get("Symbol", "?"))
                cmp = html_escape(s.get("CMP", "N/A"))
                sw = html_escape(s.get("Swing Status", "N/A"))
                rsn = html_escape(s.get("Action Reason", ""))
                msg += f"  • <b>{sym}</b>: CMP ₹{cmp} | {sw} ({rsn})\n"
            if len(watch_list) > 8:
                msg += f"  <i>...and {len(watch_list) - 8} more</i>\n"
            msg += "\n"

        if changed_list:
            msg += "<b>⚡ CHANGED TODAY</b>\n"
            for s in changed_list[:8]:
                sym = html_escape(s.get("Symbol", "?"))
                act = html_escape(s.get("Action", ""))
                lt = html_escape(s.get("Long-term Status", ""))
                sw = html_escape(s.get("Swing Status", ""))
                msg += f"  • <b>{sym}</b> → {act} (LT: {lt} | Swing: {sw})\n"
            msg += "\n"

        msg += f"<b>🚫 AVOID:</b> {avoid_count} | <b>➖ IGNORE:</b> {ignore_count}\n"
        msg += "\n━━━━━━━━━━━━━━━━━━━━\n"
        msg += "⚠️ <i>Decision-support screen. Review fundamentals and Entry/SL/Target before acting.</i>"

        log.info(f"[Morning] Sending Telegram update ({len(msg)} characters)")
        success = send_telegram(msg)
        if success:
            log.info("[Morning] Telegram update sent successfully!")
        else:
            log.error("[Morning] Failed to send telegram update.")
        return success

    categories = {
        "🟢🟢 ADD AGGRESSIVELY": [],
        "🔎 INVESTIGATE WHY": [],
        "🟢 ACCUMULATE": [],
        "🟠 SMALL BUY": [],
        "❌ WAIT": []
    }

    for row in records:
        norm = normalize_zone(row.get("Buying Zone", ""))
        if norm in categories:
            categories[norm].append(row)

    # Sort opportunities within each category by Total Score descending
    for cat in categories:
        categories[cat].sort(
            key=lambda x: float(x.get("Total Score", 0)) if str(x.get("Total Score", "")).replace(".", "").replace("-", "").isdigit() else 0,
            reverse=True
        )

    msg = f"📊 <b>MORNING BUYING ZONE UPDATE</b>\n"
    msg += f"<i>{now_str}</i>\n"
    msg += f"<b>NIFTY 50:</b> {nifty_v_str} {nifty_p_str}\n"
    msg += "━━━━━━━━━━━━━━━━━━━━\n\n"

    # Display Top Opportunities
    render_categories = [
        ("🟢🟢 ADD AGGRESSIVELY", categories["🟢🟢 ADD AGGRESSIVELY"], 8),
        ("🔎 INVESTIGATE WHY", categories["🔎 INVESTIGATE WHY"], 6),
        ("🟢 ACCUMULATE", categories["🟢 ACCUMULATE"], 6),
        ("🟠 SMALL BUY", categories["🟠 SMALL BUY"], 6),
    ]

    total_opps = sum(len(stocks) for _, stocks, _ in render_categories)
    msg += f"<b>🔥 TODAY'S OPPORTUNITIES ({total_opps} stocks)</b>\n\n"

    for cat_name, stocks, max_show in render_categories:
        if not stocks:
            continue
        msg += f"<b>{cat_name} ({len(stocks)})</b>\n"
        for s in stocks[:max_show]:
            sym = html_escape(s.get("Symbol", "?"))
            cmp = html_escape(s.get("CMP", 0))
            score = html_escape(s.get("Total Score", "-"))
            action = html_escape(s.get("Final Action", "-"))
            price_rng = html_escape(s.get("Buy/Sell Price Range", ""))
            rng_str = f" | Zone: {price_rng}" if price_rng else ""
            msg += f"  • <b>{sym}</b>: CMP ₹{cmp} (Score {score}){rng_str} → {action}\n"
        if len(stocks) > max_show:
            msg += f"  <i>...and {len(stocks) - max_show} more</i>\n"
        msg += "\n"

    # Wait summary
    wait_count = len(categories["❌ WAIT"])
    msg += f"<b>❌ WAIT / EXPENSIVE:</b> {wait_count} stocks\n"
    msg += "\n━━━━━━━━━━━━━━━━━━━━\n"
    msg += "⚠️ <i>Screening and decision-support signals. Review portfolio fit before entering.</i>"

    log.info(f"[Morning] Sending Telegram update ({len(msg)} characters)")
    success = send_telegram(msg)
    if success:
        log.info("[Morning] Telegram update sent successfully!")
    else:
        log.error("[Morning] Failed to send telegram update.")
    return success

def get_last_morning_date(sh):
    try:
        ws = sh.worksheet("Bot State")
        val = ws.acell("B1").value
        return str(val).strip() if val else ""
    except Exception as e:
        log.warning(f"[Morning] Could not read Bot State B1: {e}")
        return ""

def set_last_morning_date(sh, date_str, retries=3):
    """
    Records today's completion date in 'Bot State' tab (cell B1).
    Returns True on success, False if all retries fail.
    """
    for attempt in range(retries):
        try:
            try:
                ws = sh.worksheet("Bot State")
            except Exception:
                ws = sh.add_worksheet("Bot State", rows=2, cols=4)
            ws.update_acell("B1", date_str)
            log.info(f"[Morning] Bot State B1 marked as completed for date {date_str}")
            return True
        except Exception as e:
            wait = (attempt + 1) * 5
            log.warning(f"[Morning] Attempt {attempt + 1}/{retries} to update Bot State B1 failed: {e}. Retrying in {wait}s...")
            time.sleep(wait)
    log.error(f"[Morning] Failed to update Bot State B1 after {retries} attempts.")
    return False

def main():
    parser = argparse.ArgumentParser(description="Morning Buying Zone Update")
    parser.add_argument("--dry-run", action="store_true", help="Perform dry-run without modifying Google Sheets or sending Telegram")
    parser.add_argument("--force", action="store_true", help="Force update even if already sent today")
    args = parser.parse_args()

    log_timing("workflow start")
    log.info("[Morning] Starting market update")

    # 1. Check market open status
    is_open, nifty_val, nifty_pct = is_market_open()
    if not is_open:
        if not args.dry_run:
            log.info("[Morning] Market is not open or it's a holiday. Aborting update.")
            log_timing("workflow completed (holiday/closed)")
            return
        else:
            log.info("[Morning] Market check: Closed/Holiday, but proceeding because --dry-run is enabled.")
            if nifty_val is None:
                nifty_val, nifty_pct = 0.0, 0.0
    else:
        log.info("[Morning] Trading day confirmed")

    log.info("[Morning] Connecting to Google Sheets...")
    try:
        client = get_gspread_client()
        sh = client.open_by_key(SHEET_ID) if SHEET_ID else client.open("siddegowda-portfolio")
        ws = sh.worksheet("GITHUB DATA")
        all_vals = ws.get_all_values()
    except Exception as e:
        log.error(f"[Morning] Failed to connect or read GITHUB DATA sheet: {e}")
        sys.exit(1)

    # 2. Daily idempotency & Morning Window check
    ist = timezone(timedelta(hours=5, minutes=30))
    now_ist = datetime.now(ist)
    today_ist_str = now_ist.strftime("%Y-%m-%d")

    # Safeguard against heavily delayed GitHub Actions runners:
    # Morning Buying Zone is designed for the morning market window (09:15 - 13:00 IST).
    # Cutoff is 13:00 IST (07:30 UTC). If execution is delayed past 13:00 IST (which can
    # happen with GitHub Actions free-tier scheduler delays of up to 14+ hours on busy days),
    # the run exits cleanly with code 0 (success/skip) rather than 1 (error), because
    # the delay is caused by the external scheduler environment — not a code or data problem.
    # This prevents false-positive red failures in the GitHub Actions UI for runs that are
    # structurally impossible to complete on time due to the environment.
    # Use --force to override for manual reruns.
    if not args.dry_run and not args.force:
        earliest_time = now_ist.replace(hour=9, minute=30, second=0, microsecond=0)
        if now_ist < earliest_time:
            log.warning(
                f"[Morning] Current time is {now_ist.strftime('%I:%M %p IST')}. "
                f"NSE trading has not opened / morning trades not established (window starts 09:30 IST). "
                f"Skipping gracefully so later cron or backup can execute during market hours."
            )
            log_timing("workflow skipped (pre-market window)")
            sys.exit(0)

        cutoff_time = now_ist.replace(hour=13, minute=0, second=0, microsecond=0)
        if now_ist >= cutoff_time:
            log.warning(
                f"[Morning] Current time is {now_ist.strftime('%I:%M %p IST')}. "
                f"Morning window (before 13:00 IST) has expired — GitHub Actions scheduler "
                f"queued this run {round((now_ist - cutoff_time).total_seconds() / 3600, 1)}h "
                f"after the cutoff. Skipping gracefully (exit 0). "
                f"Use --force to send outside the morning window."
            )
            log_timing("workflow skipped (expired morning window — scheduler delay)")
            sys.exit(0)  # Graceful skip: environment delay is not a code error

        last_date = get_last_morning_date(sh)
        if last_date == today_ist_str:
            log.info(f"[Morning] Today's morning update ({today_ist_str}) has already been delivered. Skipping duplicate run.")
            log_timing("workflow completed (already delivered today)")
            return

    if len(all_vals) <= 2:
        log.error("[Morning] GITHUB DATA sheet is empty or missing data rows.")
        sys.exit(1)

    # Extract symbols and baseline rows from GITHUB DATA (mapped by header name so schema changes stay aligned)
    C = GITHUB_DATA_COLS
    sheet_hdrs = all_vals[1] if len(all_vals) > 1 else []
    hdr_to_key = {v: k for k, v in GITHUB_DATA_HEADER_NAMES.items()}
    data_rows = all_vals[2:]
    symbols = []
    prev_row_map = {}
    from sheet_formatter import is_mcap_section_row
    sym_col_idx = sheet_hdrs.index("Symbol") if "Symbol" in sheet_hdrs else C["symbol"]
    for r in data_rows:
        if not r or len(r) <= sym_col_idx or not str(r[sym_col_idx]).strip() or is_mcap_section_row(r):
            continue
        sym = str(r[sym_col_idx]).strip().upper()
        symbols.append(sym)
        if sheet_hdrs:
            aligned = [""] * len(C)
            for src_idx, h_name in enumerate(sheet_hdrs):
                key = hdr_to_key.get(str(h_name).strip())
                if key in C and src_idx < len(r):
                    aligned[C[key]] = r[src_idx]
            prev_row_map[sym] = aligned
        else:
            prev_row_map[sym] = r

    total_symbols = len(symbols)
    log.info(f"[Morning] Found {total_symbols} stock(s) in GITHUB DATA")

    # Sync latest portfolio holdings and symbols so new stocks are never missed
    try:
        from portfolio_builder import read_symbols as read_port_symbols, compute_holdings, load_all_trades
        port_symbols = read_port_symbols(sh)
        for s in port_symbols:
            s_clean = s.strip().upper()
            if s_clean and s_clean not in symbols:
                symbols.append(s_clean)
                log.info(f"[Morning] Synced portfolio stock: {s_clean}")

        # Also include any open positions from broker trades
        raw_held = compute_holdings(load_all_trades())
        for h in raw_held.values():
            s_clean = h.get("symbol", "").strip().upper()
            if s_clean and s_clean not in symbols:
                symbols.append(s_clean)
                log.info(f"[Morning] Synced holding stock from tradebook: {s_clean}")
        log.info(f"[Morning] Total symbols after syncing Portfolio & holdings: {len(symbols)}")
    except Exception as e:
        log.warning(f"[Morning] Could not sync latest portfolio holdings symbols: {e}")

    log_timing("data-fetch start")
    log.info("[Morning] Fetching market data")

    # ---------------------------------------------------------------------------
    # CMP DATA SOURCE NOTE:
    # Daily 1d Yahoo data (via fetch_prices_batch / fetch_technicals) is used
    # for full compatibility with the existing portfolio pipeline architecture.
    # Yahoo Finance market data may be delayed (typically ~15 minutes).
    # The CMP value represents the latest available Yahoo market price at
    # workflow execution time (approx 10:00 AM IST), not guaranteed real-time NSE tick data.
    # ---------------------------------------------------------------------------

    # Batch price download
    prices = fetch_prices_batch(symbols)

    # Load cached fundamentals and news
    try:
        fc_cache = fund_cache.load_cache(sh)
    except Exception as e:
        log.warning(f"[Morning] Could not load fund_cache: {e}")
        fc_cache = {}

    try:
        nc_cache, _, _ = news_cache.load(sh)
    except Exception as e:
        log.warning(f"[Morning] Could not load news_cache: {e}")
        nc_cache = {}

    # Parallel technicals & growth fetch
    tech_map, rev_map = {}, {}
    def _fetch_tech_and_growth(sym):
        return sym, fetch_technicals(sym), fetch_rev_growth(sym)

    with ThreadPoolExecutor(max_workers=TECH_WORKERS) as ex:
        futures = {ex.submit(_fetch_tech_and_growth, sym): sym for sym in symbols}
        for fut in as_completed(futures):
            sym = futures[fut]
            try:
                _, tech, rev_gr = fut.result()
            except Exception as e:
                log.warning(f"[Morning] Failed tech/growth for {sym}: {e}")
                tech, rev_gr = {}, None
            tech_map[sym] = tech
            rev_map[sym] = rev_gr

    log_timing("data-fetch end")
    log_timing("calculation start")
    log.info("[Morning] Recalculating GITHUB DATA signals")

    updated_rows = []
    changes = []
    processed_count = 0
    benchmark_ctx = get_benchmark_context()
    prev_signals = github_data_signals.load_previous_signals()
    if not prev_signals:
        prev_signals = {
            s: {
                "date": "sheet_prev",
                "lt_status": str(r[C["long_term_status"]]).strip() if C["long_term_status"] < len(r) else "",
                "swing_status": str(r[C["swing_status"]]).strip() if C["swing_status"] < len(r) else "",
                "action": str(r[C["action"]]).strip() if C["action"] < len(r) else "",
            }
            for s, r in prev_row_map.items()
            if (C["long_term_status"] < len(r) and str(r[C["long_term_status"]]).strip())
        }

    for sym in symbols:
        processed_count += 1
        cmp = prices.get(sym)
        prev_raw = prev_row_map.get(sym, [""] * len(C))

        if cmp is None or not (isinstance(cmp, (int, float)) and cmp > 0):
            log.warning(f"[Morning] Stock {sym} market price unavailable. Preserving previous values.")
            updated_rows.append(prev_raw)
            continue

        f = fund_cache.get_or_fetch_fundamentals(sym, fc_cache, max_age_days=7)
        tech = tech_map.get(sym, {})
        rev_gr = rev_map.get(sym)
        nd = nc_cache.get(sym.upper(), {})

        try:
            new_row, archetype, q_score, final_action = build_result_row(
                sym, cmp, f, tech, rev_gr, xirr_val="", news_data=nd,
                benchmark_ctx=benchmark_ctx, prev_signals=prev_signals,
            )

            # Preserve existing News Flag if today's fetch returned 'None'
            nf_idx = C["news_flag"]
            if (
                nf_idx < len(new_row)
                and new_row[nf_idx] == "None"
                and nf_idx < len(prev_raw)
                and str(prev_raw[nf_idx]).strip() not in ("", "None")
            ):
                new_row[nf_idx] = prev_raw[nf_idx]

            updated_rows.append(new_row)

            prev_cmp = prev_raw[C["cmp"]] if C["cmp"] < len(prev_raw) else ""
            prev_lt = prev_raw[C["long_term_status"]] if C["long_term_status"] < len(prev_raw) else ""
            prev_sw = prev_raw[C["swing_status"]] if C["swing_status"] < len(prev_raw) else ""
            prev_act = prev_raw[C["action"]] if C["action"] < len(prev_raw) else ""

            new_lt = new_row[C["long_term_status"]]
            new_sw = new_row[C["swing_status"]]
            new_act = new_row[C["action"]]

            if (
                str(prev_lt) != str(new_lt)
                or str(prev_sw) != str(new_sw)
                or str(prev_act) != str(new_act)
                or str(prev_cmp) != str(round(cmp, 2))
            ):
                changes.append({
                    "symbol": sym,
                    "old_cmp": prev_cmp, "new_cmp": round(cmp, 2),
                    "old_lt": prev_lt, "new_lt": new_lt,
                    "old_sw": prev_sw, "new_sw": new_sw,
                    "old_action": prev_act, "new_action": new_act,
                })
        except Exception as e:
            log.error(f"[Morning] Error recalculating {sym}: {e}. Preserving previous values.")
            updated_rows.append(prev_raw)

    log_timing("calculation end")
    log.info(f"[Morning] Stocks processed: {processed_count}/{total_symbols}")

    if args.dry_run:
        log.info("[Morning] DRY-RUN MODE RESULTS:")
        log.info(f"[Morning] Total stocks evaluated: {len(updated_rows)}")
        log.info(f"[Morning] Total stocks with changes: {len(changes)}")
        for ch in changes:
            log.info(
                f"[Morning] CHANGE | {ch['symbol']:<10} | CMP: {ch['old_cmp']} -> {ch['new_cmp']} | "
                f"LT: '{ch['old_lt']}' -> '{ch['new_lt']}' | Swing: '{ch['old_sw']}' -> '{ch['new_sw']}' | "
                f"Action: '{ch['old_action']}' -> '{ch['new_action']}'"
            )
        log.info("[Morning] DRY-RUN completed. No Google Sheet or Telegram modifications were made.")
        log_timing("workflow completed (dry-run)")
        return

    # 1. Write updated values back to Google Sheet FIRST with retries
    # A run is considered "completed" ONLY after GITHUB DATA is successfully updated in Google Sheets.
    log_timing("Google Sheets write start")
    log.info("[Morning] Updating GITHUB DATA in Google Sheets")
    sheet_write_success = False
    for attempt in range(3):
        try:
            write_github_data(sh, updated_rows, tab_name="GITHUB DATA")
            try:
                github_data_signals.save_daily_signals(updated_rows)
            except Exception as _sig_err:
                log.warning(f"[Morning] Could not save daily signals snapshot: {_sig_err}")
            log.info("[Morning] Google Sheet update successful")
            sheet_write_success = True
            break
        except Exception as e:
            wait = (attempt + 1) * 15
            log.warning(f"[Morning] Google Sheet update attempt {attempt + 1}/3 failed: {e}. Retrying in {wait}s...")
            time.sleep(wait)

    if not sheet_write_success:
        log.error("[Morning] Failed to update Google Sheets after 3 attempts. Exiting with error.")
        # Note: B1 is NOT set, so backup cron schedules can safely retry the update.
        sys.exit(1)
    log_timing("Google Sheets write completed")

    # 2. Build records array directly from updated_rows in memory and send Telegram alert
    log.info("[Morning] Preparing Morning Buying Zone summary from computed memory rows")
    records = []
    headers = [GITHUB_DATA_HEADER_NAMES.get(k, k) for k in GITHUB_DATA_COLS.keys()]
    for r in updated_rows:
        records.append({headers[i]: r[i] for i in range(min(len(r), len(headers)))})

    log_timing("Telegram send start")
    telegram_success = send_telegram_morning_update(records, nifty_val, nifty_pct)
    if not telegram_success:
        log.warning("[Morning] Telegram update delivery failed! Continuing because Google Sheet was already updated.")
    log_timing("Telegram send completed")

    # 3. Mark today's update as delivered in Bot State (cell B1) ONLY AFTER Sheet update succeeded
    state_saved = set_last_morning_date(sh, today_ist_str)
    if not state_saved:
        log.error("[Morning] Critical: Failed to record completion state in Bot State B1. Exiting with error so backup can retry.")
        sys.exit(1)

    log_timing("workflow completed")
    log.info("[Morning] Completed successfully")

if __name__ == "__main__":
    main()
