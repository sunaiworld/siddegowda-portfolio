#!/usr/bin/env python3
"""
SIDDEGOWDA PORTFOLIO - Daily Indian Stock Market Closing Report
Runs at 06:30 PM IST (18:30 IST) on NSE trading days via GitHub Actions.

1. Checks execution window (18:00 - 22:30 IST) on scheduled runs.
2. Skips weekends, NSE trading holidays, and unscheduled closures.
3. Skips if today's trading-date report was already delivered (Bot State!B3).
4. Builds the 7-section market closing & ETF report (src/evening_market_builder.py).
5. Sends to Telegram via src/telegram_alerts.py.
6. Records trading_date in Bot State!B3 ONLY after Telegram succeeds.

Flags:
  --dry-run         Build and print the report; no Telegram, no Google Sheet write
  --force           Bypass window check, holiday guard (uses latest session), and idempotency
  --latest-session  Use latest completed NSE trading session (useful on weekends/holidays)
  --date YYYY-MM-DD Target a specific date for testing/verification
"""
import argparse
import logging
import os
import sys
import time
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

import evening_market_builder as builder
from config import SHEET_ID
from sheet_writer import get_gspread_client
from telegram_alerts import send_telegram

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("evening_report")

IST = timezone(timedelta(hours=5, minutes=30))
STATE_TAB = "Bot State"
STATE_CELL = "B3"
EARLIEST_HOUR_IST = 18
CUTOFF_HOUR_IST = 22
CUTOFF_MINUTE_IST = 30


def get_last_report_date(sh) -> str:
    try:
        val = sh.worksheet(STATE_TAB).acell(STATE_CELL).value
        return str(val).strip() if val else ""
    except Exception as e:
        log.warning(f"[evening] Could not read {STATE_TAB}!{STATE_CELL}: {e}")
        return ""


def set_last_report_date(sh, date_str: str, retries: int = 3) -> bool:
    for attempt in range(retries):
        try:
            try:
                ws = sh.worksheet(STATE_TAB)
            except Exception:
                ws = sh.add_worksheet(STATE_TAB, rows=4, cols=4)
            ws.update_acell(STATE_CELL, date_str)
            log.info(f"[evening] {STATE_TAB}!{STATE_CELL} set to {date_str}")
            return True
        except Exception as e:
            wait = (attempt + 1) * 5
            log.warning(f"[evening] State write {attempt + 1}/{retries} failed: {e}. Retrying in {wait}s")
            time.sleep(wait)
    return False


def main():
    parser = argparse.ArgumentParser(description="Daily Indian Stock Market Closing Report")
    parser.add_argument("--dry-run", action="store_true", help="Build and print only (no Telegram, no sheet write)")
    parser.add_argument("--force", action="store_true", help="Bypass idempotency marker and time window")
    parser.add_argument("--latest-session", action="store_true", help="Use latest completed NSE trading session")
    parser.add_argument("--date", type=str, default="", help="Target date YYYY-MM-DD")
    args = parser.parse_args()

    now_ist = datetime.now(IST)
    log.info(f"[evening] Start at {now_ist.strftime('%Y-%m-%d %H:%M:%S IST')}")

    target_date = None
    if args.date:
        try:
            target_date = datetime.strptime(args.date.strip(), "%Y-%m-%d").date()
        except ValueError:
            log.error(f"[evening] Invalid --date '{args.date}'. Expected YYYY-MM-DD.")
            sys.exit(1)

    if not args.dry_run and not args.force:
        earliest = now_ist.replace(hour=EARLIEST_HOUR_IST, minute=0, second=0, microsecond=0)
        cutoff = now_ist.replace(hour=CUTOFF_HOUR_IST, minute=CUTOFF_MINUTE_IST, second=0, microsecond=0)
        if now_ist < earliest:
            log.warning(
                f"[evening] Current time {now_ist.strftime('%I:%M %p IST')} is before market-close report window "
                f"({EARLIEST_HOUR_IST}:00 IST). Skipping gracefully."
            )
            return
        if now_ist >= cutoff:
            log.warning(
                f"[evening] Current time {now_ist.strftime('%I:%M %p IST')} is past {CUTOFF_HOUR_IST}:{CUTOFF_MINUTE_IST:02d} IST "
                f"cutoff (scheduler delay). Skipping gracefully. Use --force to override."
            )
            return

    sh = None
    if not args.dry_run:
        try:
            client = get_gspread_client()
            sh = client.open_by_key(SHEET_ID) if SHEET_ID else client.open("siddegowda-portfolio")
        except Exception as e:
            log.error(f"[evening] Could not open Google Sheet for Bot State idempotency: {e}")
            sys.exit(1)

    allow_latest = bool(args.dry_run or args.latest_session or args.force)
    try:
        sess_info, message = builder.build_closing_report(
            target_date=target_date,
            allow_latest_session=allow_latest,
        )
    except Exception:
        log.exception("[evening] Failed to build closing report")
        sys.exit(1)

    if not sess_info.trading_date or message is None:
        log.info(f"[evening] Non-trading day / no session ({sess_info.reason}). Skipping cleanly.")
        return

    if not args.dry_run and not args.force and not args.latest_session and not sess_info.is_today_trading_day:
        log.info(f"[evening] Today is not an active NSE trading day ({sess_info.reason}). Skipping.")
        return

    trading_date_str = sess_info.trading_date.strftime("%Y-%m-%d")

    if not args.dry_run and not args.force:
        last_sent = get_last_report_date(sh)
        if last_sent == trading_date_str:
            log.info(f"[evening] Report for {trading_date_str} already delivered ({STATE_TAB}!{STATE_CELL}). Skipping duplicate.")
            return

    if args.dry_run:
        log.info(f"[evening] DRY RUN ({len(message)} chars, trading_date={trading_date_str}) — nothing sent, nothing written")
        try:
            print("\n" + message + "\n")
        except UnicodeEncodeError:
            print("\n" + message.encode("ascii", "replace").decode("ascii") + "\n")
        return

    if not send_telegram(message):
        log.error("[evening] Telegram send failed. Marker NOT set so backup run can retry.")
        sys.exit(1)

    if not set_last_report_date(sh, trading_date_str):
        log.error("[evening] Report sent, but failed to save marker in Bot State!B3.")
        sys.exit(1)

    log.info(f"[evening] Completed successfully for trading date {trading_date_str}")


if __name__ == "__main__":
    main()
