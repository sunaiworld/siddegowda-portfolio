"""
Validated OHLCV + NSE Delivery Data store backed by SQLite (`ohlcv_cache.sqlite`).

Source Hierarchy:
  1. NSE official daily security archive (`sec_bhavdata_full_DDMMYYYY.csv`) -> EOD OHLCV + Delivery Qty & %
  2. NSE official index close archive (`ind_close_all_DDMMYYYY.csv`)
  3. Yahoo Finance (`yfinance` with `auto_adjust=True`) for 2Y historical backfill, corporate-action adjustments, and backup
"""

import csv
import datetime
import io
import logging
import math
import os
import sqlite3
import time

import numpy as np
import pandas as pd
import requests
import yfinance as yf

from stock_discovery.config import (
    BENCHMARK_INDICES,
    OHLCV_BACKFILL_PERIOD,
    OHLCV_DB_PATH,
    SECTOR_INDEX_MAP,
    YF_DOWNLOAD_CHUNK_SIZE,
)

log = logging.getLogger("stock_discovery")

NSE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "*/*",
    "Referer": "https://www.nseindia.com/",
}


def _sf(v):
    if v is None:
        return None
    s = str(v).strip().replace(",", "")
    if not s or s in ("-", "N/A", "nan", "NaN", "None"):
        return None
    try:
        x = float(s)
        return None if (math.isnan(x) or math.isinf(x)) else x
    except (ValueError, TypeError):
        return None


def _connect(db_path=OHLCV_DB_PATH):
    os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS ohlcv_daily (
            symbol TEXT NOT NULL,
            trade_date TEXT NOT NULL,
            open REAL,
            high REAL,
            low REAL,
            close REAL,
            volume REAL,
            turnover_lacs REAL,
            deliv_qty REAL,
            deliv_pct REAL,
            source TEXT,
            PRIMARY KEY (symbol, trade_date)
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_ohlcv_sym_dt ON ohlcv_daily (symbol, trade_date)")
    return conn


def resolve_latest_nse_trading_date(max_lookback_days=7, session=None):
    """Find the latest completed NSE trading date checking weekday NSE archives."""
    sess = session or requests.Session()
    sess.headers.update(NSE_HEADERS)
    ist = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
    now_ist = datetime.datetime.now(ist)
    cur = now_ist.date()

    # Before ~17:45 IST, check today if available else fall back cleanly to prior session
    for _ in range(max_lookback_days):
        if cur.weekday() >= 5:
            cur -= datetime.timedelta(days=1)
            continue
        url = f"https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{cur.strftime('%d%m%Y')}.csv"
        try:
            r = sess.head(url, timeout=8)
            if r.status_code == 200:
                return cur
        except Exception:
            pass
        # Fallback probe on ind_close_all
        idx_url = f"https://nsearchives.nseindia.com/content/indices/ind_close_all_{cur.strftime('%d%m%Y')}.csv"
        try:
            r2 = sess.head(idx_url, timeout=8)
            if r2.status_code == 200:
                return cur
        except Exception:
            pass
        cur -= datetime.timedelta(days=1)

    # Fallback to most recent weekday
    cur = now_ist.date()
    while cur.weekday() >= 5:
        cur -= datetime.timedelta(days=1)
    return cur


def fetch_nse_sec_bhavdata_full(trading_date, session=None):
    """
    Fetch full NSE equity bhavcopy + delivery stats for `trading_date`.
    Returns dict {SYMBOL: {date, prev_close, open, high, low, close, volume, turnover_lacs, deliv_qty, deliv_pct}}.
    """
    sess = session or requests.Session()
    sess.headers.update(NSE_HEADERS)
    url = f"https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{trading_date.strftime('%d%m%Y')}.csv"
    out = {}
    try:
        r = sess.get(url, timeout=25)
        if r.status_code != 200 or "SYMBOL" not in r.text:
            log.warning(f"[price_data] sec_bhavdata_full unavailable for {trading_date} (HTTP {r.status_code})")
            return out
        reader = csv.DictReader(io.StringIO(r.text))
        for raw_row in reader:
            row = {str(k).strip(): str(v).strip() for k, v in raw_row.items() if k is not None}
            srs = row.get("SERIES", "").upper()
            if srs not in ("EQ", "BE"):
                continue
            sym = row.get("SYMBOL", "").upper()
            if not sym:
                continue
            if sym in out and srs != "EQ":
                continue
            cls = _sf(row.get("CLOSE_PRICE"))
            if cls is None or cls <= 0:
                continue
            out[sym] = {
                "date": trading_date.isoformat(),
                "prev_close": _sf(row.get("PREV_CLOSE")),
                "open": _sf(row.get("OPEN_PRICE")) or cls,
                "high": _sf(row.get("HIGH_PRICE")) or cls,
                "low": _sf(row.get("LOW_PRICE")) or cls,
                "close": cls,
                "volume": _sf(row.get("TTL_TRD_QNTY")) or 0.0,
                "turnover_lacs": _sf(row.get("TURNOVER_LACS")),
                "deliv_qty": _sf(row.get("DELIV_QTY")),
                "deliv_pct": _sf(row.get("DELIV_PER")),
            }
        log.info(f"[price_data] Loaded {len(out)} NSE securities + delivery data for {trading_date}")
    except Exception as e:
        log.warning(f"[price_data] Error fetching sec_bhavdata_full {trading_date}: {e}")
    return out


def fetch_nse_index_closes(trading_date, session=None):
    """Fetch official NSE index closes (`ind_close_all_DDMMYYYY.csv`)."""
    sess = session or requests.Session()
    sess.headers.update(NSE_HEADERS)
    url = f"https://nsearchives.nseindia.com/content/indices/ind_close_all_{trading_date.strftime('%d%m%Y')}.csv"
    out = {}
    try:
        r = sess.get(url, timeout=15)
        if r.status_code != 200 or "Index Name" not in r.text:
            return out
        for row in csv.DictReader(io.StringIO(r.text)):
            name = (row.get("Index Name") or "").strip()
            dt_str = (row.get("Index Date") or "").strip()
            try:
                row_dt = datetime.datetime.strptime(dt_str, "%d-%m-%Y").date()
            except ValueError:
                continue
            if row_dt != trading_date:
                continue
            cls = _sf(row.get("Closing Index Value"))
            pct = _sf(row.get("Change(%)"))
            if name and cls is not None:
                out[name] = {
                    "date": trading_date.isoformat(),
                    "open": _sf(row.get("Open Index Value")) or cls,
                    "high": _sf(row.get("High Index Value")) or cls,
                    "low": _sf(row.get("Low Index Value")) or cls,
                    "close": cls,
                    "pct": pct,
                    "volume": _sf(row.get("Volume")) or 0.0,
                }
    except Exception as e:
        log.warning(f"[price_data] Index close fetch failed for {trading_date}: {e}")
    return out


def _download_yf_ohlcv_chunks(yf_tickers, period=OHLCV_BACKFILL_PERIOD, chunk_size=YF_DOWNLOAD_CHUNK_SIZE):
    """Batch download split-adjusted daily OHLCV from Yahoo Finance."""
    results = {}
    if not yf_tickers:
        return results
    for start in range(0, len(yf_tickers), chunk_size):
        batch = yf_tickers[start:start + chunk_size]
        try:
            df = yf.download(
                batch if len(batch) > 1 else batch[0],
                period=period,
                interval="1d",
                auto_adjust=True,
                group_by="ticker" if len(batch) > 1 else "column",
                progress=False,
                threads=False,
            )
            if df is None or df.empty:
                continue
            if len(batch) == 1:
                t = batch[0]
                sub = df.dropna(subset=["Close"]) if "Close" in df.columns else pd.DataFrame()
                if not sub.empty:
                    results[t] = sub
            else:
                for t in batch:
                    if t in df.columns.get_level_values(0):
                        sub = df[t].dropna(subset=["Close"])
                        if not sub.empty:
                            results[t] = sub
        except Exception as e:
            log.warning(f"[price_data] yfinance batch chunk failed ({batch[:3]}...): {e}")
        if start + chunk_size < len(yf_tickers):
            time.sleep(1.0)
    return results


def _upsert_yf_df(conn, symbol_key, df):
    if df is None or df.empty or "Close" not in df.columns:
        return 0
    rows = []
    for idx, r in df.iterrows():
        dt_str = idx.strftime("%Y-%m-%d") if hasattr(idx, "strftime") else str(idx)[:10]
        cls = _sf(r.get("Close"))
        if cls is None or cls <= 0:
            continue
        rows.append((
            symbol_key,
            dt_str,
            _sf(r.get("Open")) or cls,
            _sf(r.get("High")) or cls,
            _sf(r.get("Low")) or cls,
            cls,
            _sf(r.get("Volume")) or 0.0,
            None,
            None,
            None,
            "yfinance",
        ))
    if not rows:
        return 0
    conn.executemany(
        """
        INSERT INTO ohlcv_daily
            (symbol, trade_date, open, high, low, close, volume, turnover_lacs, deliv_qty, deliv_pct, source)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(symbol, trade_date) DO UPDATE SET
            open=excluded.open,
            high=excluded.high,
            low=excluded.low,
            close=excluded.close,
            volume=CASE WHEN excluded.volume > 0 THEN excluded.volume ELSE ohlcv_daily.volume END,
            source=CASE WHEN ohlcv_daily.deliv_qty IS NOT NULL THEN ohlcv_daily.source ELSE excluded.source END
        """,
        rows,
    )
    return len(rows)


def sync_ohlcv_and_benchmarks(
    symbols,
    trading_date=None,
    db_path=OHLCV_DB_PATH,
    min_bars_for_cached=250,
    backfill_period=OHLCV_BACKFILL_PERIOD,
):
    """
    Syncs OHLCV history + today's NSE sec_bhavdata_full delivery data for `symbols`
    and benchmark/sector indices into SQLite.
    Returns summary dict with counts & latest trading_date.
    """
    td = trading_date or resolve_latest_nse_trading_date()
    td_str = td.isoformat()
    conn = _connect(db_path)

    # 1. Identify equity symbols needing historical backfill (< min_bars_for_cached or stale > 5 days)
    cur = conn.execute("SELECT symbol, COUNT(*), MAX(trade_date) FROM ohlcv_daily GROUP BY symbol")
    counts = {row[0]: (row[1], row[2]) for row in cur.fetchall()}

    need_backfill = []
    for sym in symbols:
        cnt, max_dt = counts.get(sym, (0, None))
        if cnt < min_bars_for_cached:
            need_backfill.append(sym)
        elif max_dt and (td - datetime.date.fromisoformat(max_dt)).days > 6:
            need_backfill.append(sym)

    # Also ensure benchmarks & sector indices have history
    idx_tickers = {}
    for cfg in BENCHMARK_INDICES.values():
        if cfg.get("yf"):
            idx_tickers[cfg["nse_name"]] = cfg["yf"]
    for nse_name, yf_sym in SECTOR_INDEX_MAP.values():
        if yf_sym:
            idx_tickers[nse_name] = yf_sym

    idx_need_backfill = {}
    for nse_name, yf_sym in idx_tickers.items():
        key = f"IDX:{nse_name}"
        cnt, max_dt = counts.get(key, (0, None))
        if cnt < min_bars_for_cached or (max_dt and (td - datetime.date.fromisoformat(max_dt)).days > 6):
            idx_need_backfill[key] = yf_sym

    # 2. Fetch NSE Bhavcopy + Delivery and Index Closes first
    bhav = fetch_nse_sec_bhavdata_full(td)
    nse_idx = fetch_nse_index_closes(td)

    # Check corporate action split/bonus discontinuity against cached prior close
    if bhav:
        for sym in symbols:
            if sym in need_backfill or sym not in bhav:
                continue
            nse_prev = bhav[sym].get("prev_close")
            if not nse_prev or nse_prev <= 0:
                continue
            row = conn.execute(
                "SELECT close FROM ohlcv_daily WHERE symbol=? AND trade_date<? ORDER BY trade_date DESC LIMIT 1",
                (sym, td_str),
            ).fetchone()
            if row and row[0] and row[0] > 0:
                if abs(row[0] / nse_prev - 1.0) > 0.15:
                    log.info(f"[price_data] Detected corporate action/split jump on {sym}; re-backfilling adjusted history")
                    conn.execute("DELETE FROM ohlcv_daily WHERE symbol=?", (sym,))
                    need_backfill.append(sym)

    # 3. Backfill equities + indices missing history
    if need_backfill:
        log.info(f"[price_data] Backfilling {len(need_backfill)} symbols via yfinance ({backfill_period})")
        yf_map = {f"{s}.NS": s for s in need_backfill}
        dl = _download_yf_ohlcv_chunks(list(yf_map.keys()), period=backfill_period)
        for yf_t, s in yf_map.items():
            if yf_t in dl:
                _upsert_yf_df(conn, s, dl[yf_t])

    if idx_need_backfill:
        dl_idx = _download_yf_ohlcv_chunks(list(idx_need_backfill.values()), period=backfill_period)
        for key, yf_t in idx_need_backfill.items():
            if yf_t in dl_idx:
                _upsert_yf_df(conn, key, dl_idx[yf_t])

    # 4. Upsert authoritative NSE sec_bhavdata_full delivery + EOD prices
    bhav_upserts = 0
    if bhav:
        b_rows = []
        for sym in symbols:
            b = bhav.get(sym)
            if not b:
                continue
            b_rows.append((
                sym, b["date"], b["open"], b["high"], b["low"], b["close"],
                b["volume"], b["turnover_lacs"], b["deliv_qty"], b["deliv_pct"], "nse_sec_bhavdata",
            ))
        if b_rows:
            conn.executemany(
                """
                INSERT INTO ohlcv_daily
                    (symbol, trade_date, open, high, low, close, volume, turnover_lacs, deliv_qty, deliv_pct, source)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol, trade_date) DO UPDATE SET
                    open=excluded.open,
                    high=excluded.high,
                    low=excluded.low,
                    close=excluded.close,
                    volume=excluded.volume,
                    turnover_lacs=excluded.turnover_lacs,
                    deliv_qty=excluded.deliv_qty,
                    deliv_pct=excluded.deliv_pct,
                    source=excluded.source
                """,
                b_rows,
            )
            bhav_upserts = len(b_rows)

    # 5. Upsert NSE official index closes (including Midcap 150 / Smallcap 250)
    if nse_idx:
        idx_rows = []
        for nse_name, info in nse_idx.items():
            idx_rows.append((
                f"IDX:{nse_name}", info["date"], info["open"], info["high"],
                info["low"], info["close"], info["volume"], None, None, None, "nse_ind_close",
            ))
        conn.executemany(
            """
            INSERT INTO ohlcv_daily
                (symbol, trade_date, open, high, low, close, volume, turnover_lacs, deliv_qty, deliv_pct, source)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(symbol, trade_date) DO UPDATE SET
                open=excluded.open, high=excluded.high, low=excluded.low,
                close=excluded.close, source=excluded.source
            """,
            idx_rows,
        )

    conn.commit()
    conn.close()
    return {
        "trading_date": td_str,
        "backfilled_symbols": len(need_backfill),
        "nse_bhav_upserts": bhav_upserts,
        "nse_indices_loaded": len(nse_idx),
    }


def load_symbol_ohlcv(symbol_key, db_path=OHLCV_DB_PATH, limit_bars=550):
    """Load cached OHLCV DataFrame sorted chronologically for a stock or IDX:<name>."""
    if not os.path.exists(db_path):
        return pd.DataFrame()
    conn = _connect(db_path)
    q = """
        SELECT trade_date, open, high, low, close, volume, turnover_lacs, deliv_qty, deliv_pct, source
        FROM ohlcv_daily
        WHERE symbol = ?
        ORDER BY trade_date DESC
        LIMIT ?
    """
    df = pd.read_sql_query(q, conn, params=(symbol_key, int(limit_bars)))
    conn.close()
    if df.empty:
        return df
    df["trade_date"] = pd.to_datetime(df["trade_date"])
    df = df.sort_values("trade_date").set_index("trade_date")
    df.rename(
        columns={
            "open": "Open",
            "high": "High",
            "low": "Low",
            "close": "Close",
            "volume": "Volume",
            "turnover_lacs": "TurnoverLacs",
            "deliv_qty": "DelivQty",
            "deliv_pct": "DelivPct",
            "source": "Source",
        },
        inplace=True,
    )
    return df


def load_bulk_ohlcv(symbol_keys, db_path=OHLCV_DB_PATH, limit_bars=550):
    """Bulk load OHLCV DataFrames for multiple symbols using one SQLite connection."""
    out = {}
    if not symbol_keys or not os.path.exists(db_path):
        return out
    conn = _connect(db_path)
    q = """
        SELECT trade_date, open, high, low, close, volume, turnover_lacs, deliv_qty, deliv_pct, source
        FROM ohlcv_daily
        WHERE symbol = ?
        ORDER BY trade_date DESC
        LIMIT ?
    """
    for s in symbol_keys:
        df = pd.read_sql_query(q, conn, params=(s, int(limit_bars)))
        if not df.empty:
            df["trade_date"] = pd.to_datetime(df["trade_date"])
            df = df.sort_values("trade_date").set_index("trade_date")
            df.rename(
                columns={
                    "open": "Open",
                    "high": "High",
                    "low": "Low",
                    "close": "Close",
                    "volume": "Volume",
                    "turnover_lacs": "TurnoverLacs",
                    "deliv_qty": "DelivQty",
                    "deliv_pct": "DelivPct",
                    "source": "Source",
                },
                inplace=True,
            )
        out[s] = df
    conn.close()
    return out
