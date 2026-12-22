"""
Authoritative NSE 500 constituent loader, validator, diff tracker, and
point-in-time historical constituent logger.
"""

import csv
import datetime
import io
import logging
import os

import requests

from stock_discovery.config import (
    DATA_DIR,
    EXCLUDED_SERIES,
    NIFTY500_CHANGES_CSV,
    NIFTY500_CURRENT_CSV,
    NIFTY500_HISTORY_CSV,
    NIFTY500_URLS,
    SYMBOL_MIGRATIONS,
)

log = logging.getLogger("stock_discovery")

NSE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/csv,application/xhtml+xml,*/*",
    "Referer": "https://www.nseindia.com/",
}

CONSTITUENT_FIELDS = ["Symbol", "Company Name", "Industry", "Series", "ISIN Code", "Last Updated"]
HISTORY_FIELDS = ["Date", "Symbol", "Company Name", "Industry", "Series", "ISIN Code"]
CHANGE_FIELDS = ["Date", "Change Type", "Symbol", "Company Name", "Industry", "ISIN Code"]


def _clean_symbol(raw_sym):
    s = str(raw_sym or "").strip().upper()
    if not s or " " in s or s.startswith("DUMMY"):
        return ""
    return SYMBOL_MIGRATIONS.get(s, s)


def parse_nifty500_csv(csv_text, as_of_date=None):
    """Parse NSE ind_nifty500list.csv text, filtering invalid/unsuitable series."""
    as_of = as_of_date or datetime.date.today().isoformat()
    seen = set()
    records = []
    reader = csv.DictReader(io.StringIO(csv_text or ""))
    for row in reader:
        sym = _clean_symbol(row.get("Symbol"))
        series = str(row.get("Series") or "EQ").strip().upper()
        isin = str(row.get("ISIN Code") or "").strip().upper()
        if not sym or sym in seen:
            continue
        if series in EXCLUDED_SERIES:
            continue
        if not isin.startswith("INE") and not isin.startswith("IN"):
            # Skip malformed rows if ISIN column present and invalid
            if isin:
                continue
        seen.add(sym)
        records.append({
            "Symbol": sym,
            "Company Name": str(row.get("Company Name") or "").strip(),
            "Industry": str(row.get("Industry") or "").strip(),
            "Series": series or "EQ",
            "ISIN Code": isin,
            "Last Updated": as_of,
        })
    records.sort(key=lambda r: r["Symbol"])
    return records


def load_cached_universe(current_csv=NIFTY500_CURRENT_CSV):
    if not os.path.exists(current_csv):
        return []
    with open(current_csv, "r", newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def load_point_in_time_universe(as_of_date, history_csv=NIFTY500_HISTORY_CSV, fallback_csv=NIFTY500_CURRENT_CSV):
    """
    Returns constituent list on the closest snapshot date <= `as_of_date`.
    If no snapshot <= `as_of_date` exists (pre-system dates), returns `fallback_csv`
    with `is_point_in_time=False` flag so callers explicitly note survivorship caveat.
    """
    if os.path.exists(history_csv):
        by_date = {}
        with open(history_csv, "r", newline="", encoding="utf-8") as fh:
            for rec in csv.DictReader(fh):
                d = str(rec.get("Date") or "").strip()
                if d and d <= as_of_date:
                    by_date.setdefault(d, []).append(rec)
        if by_date:
            best_date = max(by_date.keys())
            return by_date[best_date], True, best_date

    return load_cached_universe(fallback_csv), False, None


def refresh_nifty500_universe(
    as_of_date=None,
    current_csv=NIFTY500_CURRENT_CSV,
    history_csv=NIFTY500_HISTORY_CSV,
    changes_csv=NIFTY500_CHANGES_CSV,
    session=None,
    force_remote=True,
):
    """
    Fetches authoritative NSE 500 constituent CSV, validates rows, tracks additions
    and removals against previous cached list, and snapshots daily/monthly history.
    Returns (records, meta_dict).
    """
    as_of = as_of_date or datetime.date.today().isoformat()
    os.makedirs(os.path.dirname(os.path.abspath(current_csv)), exist_ok=True)
    prev_records = load_cached_universe(current_csv)

    records = []
    source_used = "cache"
    if force_remote:
        sess = session or requests.Session()
        sess.headers.update(NSE_HEADERS)
        for url in NIFTY500_URLS:
            try:
                resp = sess.get(url, timeout=15)
                if resp.status_code == 200 and "Symbol" in resp.text:
                    parsed = parse_nifty500_csv(resp.text, as_of_date=as_of)
                    if len(parsed) >= 450:
                        records = parsed
                        source_used = url
                        break
            except Exception as e:
                log.warning(f"[universe] Failed {url}: {e}")

    if not records:
        if prev_records:
            records = prev_records
            source_used = "cached_fallback"
            log.warning(f"[universe] Using cached Nifty 500 fallback ({len(records)} stocks)")
        else:
            raise RuntimeError("Could not fetch NSE 500 constituents and no cached fallback exists.")

    # Track additions and removals cleanly
    prev_map = {r["Symbol"]: r for r in prev_records}
    curr_map = {r["Symbol"]: r for r in records}
    added_syms = sorted(set(curr_map.keys()) - set(prev_map.keys())) if prev_map else []
    removed_syms = sorted(set(prev_map.keys()) - set(curr_map.keys())) if prev_map else []

    if added_syms or removed_syms:
        change_rows = []
        for s in added_syms:
            r = curr_map[s]
            change_rows.append({
                "Date": as_of,
                "Change Type": "ADDED",
                "Symbol": s,
                "Company Name": r.get("Company Name", ""),
                "Industry": r.get("Industry", ""),
                "ISIN Code": r.get("ISIN Code", ""),
            })
        for s in removed_syms:
            r = prev_map[s]
            change_rows.append({
                "Date": as_of,
                "Change Type": "REMOVED",
                "Symbol": s,
                "Company Name": r.get("Company Name", ""),
                "Industry": r.get("Industry", ""),
                "ISIN Code": r.get("ISIN Code", ""),
            })
        write_hdr = not os.path.exists(changes_csv)
        with open(changes_csv, "a", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=CHANGE_FIELDS)
            if write_hdr:
                w.writeheader()
            w.writerows(change_rows)
        log.info(f"[universe] Nifty 500 changes on {as_of}: +{len(added_syms)} / -{len(removed_syms)}")

    # Persist current CSV
    with open(current_csv, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=CONSTITUENT_FIELDS)
        w.writeheader()
        w.writerows([{k: r.get(k, "") for k in CONSTITUENT_FIELDS} for r in records])

    # Snapshot into nifty500_history.csv (monthly + whenever constituents change, or first run)
    existing_dates = set()
    existing_hist = []
    if os.path.exists(history_csv):
        with open(history_csv, "r", newline="", encoding="utf-8") as fh:
            for rec in csv.DictReader(fh):
                existing_hist.append(rec)
                existing_dates.add(rec.get("Date", ""))

    month_prefix = as_of[:7]
    has_month_snap = any(d.startswith(month_prefix) for d in existing_dates)
    if (not has_month_snap or added_syms or removed_syms) and (as_of not in existing_dates):
        new_hist = [
            {
                "Date": as_of,
                "Symbol": r["Symbol"],
                "Company Name": r.get("Company Name", ""),
                "Industry": r.get("Industry", ""),
                "Series": r.get("Series", "EQ"),
                "ISIN Code": r.get("ISIN Code", ""),
            }
            for r in records
        ]
        combined = existing_hist + new_hist
        with open(history_csv, "w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=HISTORY_FIELDS)
            w.writeheader()
            w.writerows([{k: row.get(k, "") for k in HISTORY_FIELDS} for row in combined])

    return records, {
        "as_of": as_of,
        "count": len(records),
        "source": source_used,
        "added": added_syms,
        "removed": removed_syms,
    }
