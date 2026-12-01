"""
evening_market_data.py - Reliable NSE & global market data fetcher for the
Daily Indian Stock Market Closing Report.

Sources & Priority:
  1. Official NSE EOD archives (ind_close_all_DDMMYYYY.csv & BhavCopy_NSE_CM)
  2. Official NSE live/closing JSON APIs (allIndices, etf, holiday-master)
  3. Yahoo Finance (yfinance) fallback & global/commodity/FX benchmarks

Strict freshness guarantee:
  Every domestic index, ETF, and stock closing price is verified against the
  target `trading_date`. Stale prior-day closes are never presented as today's
  closing prices; unavailable tickers return None (rendered as N/A).
"""
import csv
import io
import logging
import zipfile
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

import pandas as pd
import requests
import yfinance as yf

from evening_etf_config import (
    ETF_CATEGORIES,
    ETF_METADATA,
    FALLBACK_NIFTY50_SYMBOLS,
    GLOBAL_BENCHMARKS,
    SECTOR_INDICES,
    SNAPSHOT_INDICES,
)

log = logging.getLogger("evening_report")

IST = timezone(timedelta(hours=5, minutes=30))

NSE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.nseindia.com/",
}


@dataclass
class TradingSessionInfo:
    trading_date: date | None
    is_today_trading_day: bool
    reason: str
    holidays: dict


def get_nse_session():
    session = requests.Session()
    session.headers.update(NSE_HEADERS)
    return session


def _safe_float(val):
    if val is None:
        return None
    s = str(val).strip().replace(",", "")
    if not s or s in ("-", "N/A", "nan", "NaN"):
        return None
    try:
        v = float(s)
        return v if v == v else None
    except (ValueError, TypeError):
        return None


def fetch_nse_holidays(session=None, timeout=12):
    """Returns dict {date_obj: description} for NSE Capital Market (CM) holidays."""
    session = session or get_nse_session()
    holidays = {}
    try:
        resp = session.get(
            "https://www.nseindia.com/api/holiday-master?type=trading",
            timeout=timeout,
        )
        if resp.status_code != 200:
            log.warning(f"[data] holiday-master returned HTTP {resp.status_code}")
            return holidays
        data = resp.json()
        for row in data.get("CM", []):
            dt_str = (row.get("tradingDate") or "").strip()
            desc = (row.get("description") or "NSE Trading Holiday").strip()
            try:
                d = datetime.strptime(dt_str, "%d-%b-%Y").date()
                holidays[d] = desc
            except ValueError:
                continue
        log.info(f"[data] Loaded {len(holidays)} NSE CM holidays")
    except Exception as e:
        log.warning(f"[data] Failed to fetch NSE holiday master: {e}")
    return holidays


def _probe_ind_close_exists(d: date, session, timeout=10) -> bool:
    url = f"https://nsearchives.nseindia.com/content/indices/ind_close_all_{d.strftime('%d%m%Y')}.csv"
    try:
        r = session.head(url, timeout=timeout)
        if r.status_code == 200:
            return True
        if r.status_code == 405:
            r2 = session.get(url, timeout=timeout)
            return r2.status_code == 200 and len(r2.text) > 100
    except Exception:
        pass
    return False


def _probe_yf_latest_nifty_date() -> date | None:
    try:
        df = yf.Ticker("^NSEI").history(period="10d")
        if df is not None and not df.empty:
            df = df.dropna(subset=["Close"])
            if not df.empty:
                return df.index[-1].date()
    except Exception as e:
        log.warning(f"[data] Yahoo ^NSEI date probe failed: {e}")
    return None


def _probe_nse_all_indices_date(session, timeout=10) -> date | None:
    try:
        r = session.get("https://www.nseindia.com/api/allIndices", timeout=timeout)
        if r.status_code == 200:
            ts = (r.json().get("timestamp") or "").strip()
            # e.g. "01-Dec-2026 15:30"
            if ts:
                return datetime.strptime(ts.split()[0], "%d-%b-%Y").date()
    except Exception:
        pass
    return None


def detect_trading_session(
    target_date: date | None = None,
    session=None,
    allow_latest_session: bool = False,
) -> TradingSessionInfo:
    """
    Determine whether `target_date` (default: today IST) is a completed NSE
    trading day, or find the latest completed trading session if
    `allow_latest_session=True`.
    """
    session = session or get_nse_session()
    today_ist = target_date or datetime.now(IST).date()
    holidays = fetch_nse_holidays(session)

    # Check explicit non-trading days first
    if today_ist.weekday() >= 5:
        reason = f"{today_ist.strftime('%A')} (weekend)"
        if not allow_latest_session:
            return TradingSessionInfo(None, False, reason, holidays)
    elif today_ist in holidays:
        reason = f"NSE Holiday: {holidays[today_ist]}"
        if not allow_latest_session:
            return TradingSessionInfo(None, False, reason, holidays)

    # Verify actual market data exists for today_ist (catches unscheduled holidays)
    nse_date = _probe_nse_all_indices_date(session)
    yf_date = _probe_yf_latest_nifty_date()

    # If target_date is today (or specified explicitly), check if trading data exists for it
    if today_ist.weekday() < 5 and today_ist not in holidays:
        if nse_date == today_ist or yf_date == today_ist or _probe_ind_close_exists(today_ist, session):
            return TradingSessionInfo(today_ist, True, "Confirmed NSE trading session", holidays)

        # Target date was a weekday not in holiday list, yet no market data for it
        if not allow_latest_session:
            latest = nse_date or yf_date
            return TradingSessionInfo(
                None,
                False,
                f"No NSE closing data for {today_ist} (latest available: {latest}). Likely unscheduled holiday or data delay.",
                holidays,
            )

    # allow_latest_session=True: return latest completed trading date <= today_ist
    candidates = [d for d in (nse_date, yf_date) if d is not None and d <= today_ist]
    if candidates:
        best = max(candidates)
        return TradingSessionInfo(best, False, f"Using latest completed trading session {best}", holidays)

    # Walk backwards up to 10 days checking ind_close_all
    cur = today_ist
    for _ in range(10):
        if cur.weekday() < 5 and cur not in holidays and _probe_ind_close_exists(cur, session):
            return TradingSessionInfo(cur, False, f"Using latest archived trading session {cur}", holidays)
        cur -= timedelta(days=1)

    return TradingSessionInfo(None, False, "Could not determine any recent NSE trading session", holidays)


def next_nse_trading_day(from_date: date, holidays: dict) -> date:
    cur = from_date + timedelta(days=1)
    for _ in range(15):
        if cur.weekday() < 5 and cur not in holidays:
            return cur
        cur += timedelta(days=1)
    return from_date + timedelta(days=1)


# ══════════════════════════════════════════════════════════════════════════════
# INDICES FETCHING
# ══════════════════════════════════════════════════════════════════════════════

def _yf_close_on_date(ticker: str, trading_date: date):
    """
    Returns (close, prev_close, pct_change) ONLY if Yahoo has a bar matching
    `trading_date`. Never returns stale prior-day bars as today's close.
    """
    try:
        tk = yf.Ticker(ticker)
        df = tk.history(period="10d")
        if df is not None and not df.empty:
            df = df.dropna(subset=["Close"])
            # Filter bars up to trading_date
            bars = [(idx.date(), float(row["Close"])) for idx, row in df.iterrows() if idx.date() <= trading_date]
            if bars and bars[-1][0] == trading_date:
                cls = bars[-1][1]
                prev = bars[-2][1] if len(bars) >= 2 else None
                if prev and prev > 0:
                    pct = (cls - prev) / prev * 100.0
                    return round(cls, 2), round(prev, 2), round(pct, 2)
                # Try fast_info / info previousClose if Yahoo only returned 1 bar
                info = tk.info or {}
                prev_info = _safe_float(info.get("previousClose") or info.get("regularMarketPreviousClose"))
                if prev_info and prev_info > 0:
                    pct = (cls - prev_info) / prev_info * 100.0
                    return round(cls, 2), round(prev_info, 2), round(pct, 2)
                return round(cls, 2), None, None
    except Exception as e:
        log.debug(f"[data] Yahoo index fetch failed for {ticker}: {e}")
    return None, None, None


def fetch_index_closes(trading_date: date, session=None) -> dict:
    """
    Returns dict keyed by lowercase NSE index name -> {name, close, prev_close, pct, date, source}.
    Combines NSE ind_close_all CSV -> NSE allIndices -> Yahoo Finance fallback.
    """
    session = session or get_nse_session()
    indices = {}

    # 1. Primary: Official NSE ind_close_all_DDMMYYYY.csv
    csv_url = f"https://nsearchives.nseindia.com/content/indices/ind_close_all_{trading_date.strftime('%d%m%Y')}.csv"
    try:
        r = session.get(csv_url, timeout=12)
        if r.status_code == 200 and "Index Name" in r.text:
            for row in csv.DictReader(io.StringIO(r.text)):
                name = (row.get("Index Name") or "").strip()
                dt_str = (row.get("Index Date") or "").strip()
                try:
                    row_dt = datetime.strptime(dt_str, "%d-%m-%Y").date()
                except ValueError:
                    continue
                if row_dt != trading_date:
                    continue
                cls = _safe_float(row.get("Closing Index Value"))
                pct = _safe_float(row.get("Change(%)"))
                pts = _safe_float(row.get("Points Change"))
                prev = (cls - pts) if (cls is not None and pts is not None) else None
                if name and cls is not None:
                    indices[name.lower()] = {
                        "name": name,
                        "close": round(cls, 2),
                        "prev_close": round(prev, 2) if prev is not None else None,
                        "pct": round(pct, 2) if pct is not None else None,
                        "date": trading_date,
                        "source": "NSE ind_close_all",
                    }
            log.info(f"[data] Loaded {len(indices)} indices from NSE ind_close_all ({trading_date})")
    except Exception as e:
        log.warning(f"[data] NSE ind_close_all failed: {e}")

    # 2. Secondary: NSE /api/allIndices (verify timestamp matches trading_date)
    if len(indices) < 10:
        try:
            r = session.get("https://www.nseindia.com/api/allIndices", timeout=12)
            if r.status_code == 200:
                payload = r.json()
                ts = (payload.get("timestamp") or "").strip()
                ts_date = datetime.strptime(ts.split()[0], "%d-%b-%Y").date() if ts else None
                if ts_date == trading_date:
                    for row in payload.get("data", []):
                        name = (row.get("index") or "").strip()
                        if not name or name.lower() in indices:
                            continue
                        cls = _safe_float(row.get("last"))
                        prev = _safe_float(row.get("previousClose"))
                        pct = _safe_float(row.get("percentChange"))
                        if cls is not None:
                            indices[name.lower()] = {
                                "name": name,
                                "close": round(cls, 2),
                                "prev_close": round(prev, 2) if prev is not None else None,
                                "pct": round(pct, 2) if pct is not None else None,
                                "date": trading_date,
                                "source": "NSE allIndices",
                            }
                    log.info(f"[data] Enriched indices from NSE allIndices -> total {len(indices)}")
        except Exception as e:
            log.warning(f"[data] NSE allIndices failed: {e}")

    # 3. Tertiary: Yahoo Finance fallback for any missing snapshot, sector, or ETF benchmark index
    needed = []
    for item in SNAPSHOT_INDICES + SECTOR_INDICES:
        needed.append((item["nse_name"], item.get("yf_symbol")))
    for meta in ETF_METADATA.values():
        if meta.get("index_nse") and meta.get("index_yf"):
            needed.append((meta["index_nse"], meta["index_yf"]))

    seen_nse = set()
    for nse_name, yf_sym in needed:
        key = nse_name.lower()
        if key in indices or key in seen_nse or not yf_sym:
            continue
        seen_nse.add(key)
        cls, prev, pct = _yf_close_on_date(yf_sym, trading_date)
        if cls is not None:
            indices[key] = {
                "name": nse_name,
                "close": cls,
                "prev_close": prev,
                "pct": pct,
                "date": trading_date,
                "source": f"Yahoo ({yf_sym})",
            }

    return indices


# ══════════════════════════════════════════════════════════════════════════════
# BHAVCOPY & ETF DATA
# ══════════════════════════════════════════════════════════════════════════════

def fetch_bhavcopy(trading_date: date, session=None) -> dict:
    """
    Downloads official NSE CM Bhavcopy for `trading_date`.
    Returns {symbol: {close, prev_close, pct, volume, turnover, date, name, series}}.
    """
    session = session or get_nse_session()
    dt_str = trading_date.strftime("%Y%m%d")
    url = f"https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_{dt_str}_F_0000.csv.zip"
    out = {}
    try:
        r = session.get(url, timeout=20)
        if r.status_code != 200:
            log.warning(f"[data] Bhavcopy HTTP {r.status_code} for {dt_str}")
            return out
        zf = zipfile.ZipFile(io.BytesIO(r.content))
        csv_name = zf.namelist()[0]
        with zf.open(csv_name) as f:
            reader = csv.DictReader(io.TextIOWrapper(f, encoding="utf-8"))
            for row in reader:
                trad_dt = (row.get("TradDt") or "").strip()
                if trad_dt != trading_date.strftime("%Y-%m-%d"):
                    continue
                sym = (row.get("TckrSymb") or "").strip().upper()
                srs = (row.get("SctySrs") or "").strip().upper()
                if not sym:
                    continue
                # Prefer EQ/ETF/BE; avoid overwriting EQ with odd-lot series
                if sym in out and srs not in ("EQ", "ETF"):
                    continue
                cls = _safe_float(row.get("ClsPric"))
                prv = _safe_float(row.get("PrvsClsgPric"))
                vol = _safe_float(row.get("TtlTradgVol")) or 0.0
                val = _safe_float(row.get("TtlTrfVal")) or 0.0
                if cls is None:
                    continue
                pct = ((cls - prv) / prv * 100.0) if (prv and prv > 0) else None
                out[sym] = {
                    "symbol": sym,
                    "series": srs,
                    "name": (row.get("FinInstrmNm") or "").strip(),
                    "close": round(cls, 2),
                    "prev_close": round(prv, 2) if prv is not None else None,
                    "pct": round(pct, 2) if pct is not None else None,
                    "volume": int(vol),
                    "turnover": float(val),
                    "date": trading_date,
                    "source": "NSE Bhavcopy",
                }
        log.info(f"[data] Loaded {len(out)} symbols from NSE Bhavcopy ({trading_date})")
    except Exception as e:
        log.warning(f"[data] Bhavcopy fetch failed: {e}")
    return out


def fetch_nse_etf_snapshot(trading_date: date, session=None) -> dict:
    """Secondary ETF source via NSE /api/etf (timestamp verified against trading_date)."""
    session = session or get_nse_session()
    out = {}
    try:
        r = session.get("https://www.nseindia.com/api/etf", timeout=12)
        if r.status_code != 200:
            return out
        payload = r.json()
        ts = (payload.get("timestamp") or "").strip()
        ts_date = datetime.strptime(ts.split()[0], "%d-%b-%Y").date() if ts else None
        if ts_date != trading_date:
            log.warning(f"[data] NSE /api/etf date {ts_date} != {trading_date}, ignoring")
            return out
        for row in payload.get("data", []):
            sym = (row.get("symbol") or "").strip().upper()
            ltp = _safe_float(row.get("ltP"))
            per = _safe_float(row.get("per"))
            nav = _safe_float(row.get("nav"))
            if sym and ltp is not None:
                out[sym] = {
                    "symbol": sym,
                    "close": round(ltp, 2),
                    "pct": round(per, 2) if per is not None else None,
                    "nav": round(nav, 2) if nav is not None else None,
                    "assets": (row.get("assets") or "").strip(),
                    "date": trading_date,
                    "source": "NSE /api/etf",
                }
        log.info(f"[data] Loaded {len(out)} ETFs from NSE /api/etf")
    except Exception as e:
        log.warning(f"[data] NSE /api/etf failed: {e}")
    return out


def _yf_batch_closes_on_date(symbols: list[str], trading_date: date, suffix: str = ".NS") -> dict:
    """Batch-downloads Yahoo closes and keeps ONLY bars whose date == trading_date."""
    out = {}
    if not symbols:
        return out
    tickers = [f"{s}{suffix}" for s in symbols]
    chunk_size = 60
    for i in range(0, len(tickers), chunk_size):
        batch_t = tickers[i:i + chunk_size]
        batch_s = symbols[i:i + chunk_size]
        try:
            df = yf.download(
                tickers=" ".join(batch_t),
                period="10d",
                interval="1d",
                group_by="ticker",
                auto_adjust=False,
                progress=False,
                threads=False,
            )
            if df is None or df.empty:
                continue
            for sym, tkr in zip(batch_s, batch_t):
                try:
                    sub = df[tkr] if len(batch_t) > 1 and tkr in df else df
                    if "Close" not in sub:
                        continue
                    closes = sub["Close"].dropna()
                    vols = sub["Volume"].dropna() if "Volume" in sub else pd.Series(dtype=float)
                    bars = [(idx.date(), float(v)) for idx, v in closes.items() if idx.date() <= trading_date]
                    if not bars or bars[-1][0] != trading_date:
                        continue
                    cls = bars[-1][1]
                    prv = bars[-2][1] if len(bars) >= 2 else None
                    pct = ((cls - prv) / prv * 100.0) if (prv and prv > 0) else None
                    vol = float(vols.iloc[-1]) if not vols.empty else 0.0
                    out[sym] = {
                        "symbol": sym,
                        "close": round(cls, 2),
                        "prev_close": round(prv, 2) if prv is not None else None,
                        "pct": round(pct, 2) if pct is not None else None,
                        "volume": int(vol),
                        "turnover": float(cls * vol),
                        "date": trading_date,
                        "source": "Yahoo Finance",
                    }
                except Exception:
                    continue
        except Exception as e:
            log.warning(f"[data] Yahoo batch download failed: {e}")
    return out


# ══════════════════════════════════════════════════════════════════════════════
# GLOBAL BENCHMARKS, COMMODITIES & FX
# ══════════════════════════════════════════════════════════════════════════════

def fetch_global_benchmarks(target_date: date) -> dict:
    """
    Fetches global indices (Nasdaq 100, S&P 500, NYSE FANG+, Hang Seng, Hang Seng Tech),
    Comex Gold & Silver, and USD/INR up to `target_date`.
    Records actual observation date to preserve trading-hour transparency.
    """
    out = {}
    for key, cfg in GLOBAL_BENCHMARKS.items():
        for tkr in cfg["tickers"]:
            try:
                tk = yf.Ticker(tkr)
                df = tk.history(period="10d")
                if df is None or df.empty:
                    continue
                df = df.dropna(subset=["Close"])
                bars = [(idx.date(), float(row["Close"])) for idx, row in df.iterrows() if idx.date() <= target_date]
                if not bars:
                    continue
                cls = bars[-1][1]
                obs_date = bars[-1][0]
                prv = bars[-2][1] if len(bars) >= 2 else None
                if prv and prv > 0:
                    pct = (cls - prv) / prv * 100.0
                else:
                    info = tk.info or {}
                    prv_info = _safe_float(info.get("previousClose") or info.get("regularMarketPreviousClose"))
                    pct = ((cls - prv_info) / prv_info * 100.0) if (prv_info and prv_info > 0) else None
                out[key] = {
                    "label": cfg["label"],
                    "ticker": tkr,
                    "close": round(cls, 2),
                    "pct": round(pct, 2) if pct is not None else None,
                    "date": obs_date,
                    "session": cfg["session"],
                }
                break
            except Exception as e:
                log.debug(f"[data] Global benchmark {tkr} failed: {e}")
    log.info(f"[data] Loaded {len(out)}/{len(GLOBAL_BENCHMARKS)} global/commodity/FX benchmarks")
    return out


# ══════════════════════════════════════════════════════════════════════════════
# ETF WATCHLIST ASSEMBLY
# ══════════════════════════════════════════════════════════════════════════════

def _build_etf_driver_note(sym: str, meta: dict, etf_pct, idx_pct, global_data: dict) -> str:
    kind = meta["kind"]
    if kind == "domestic":
        idx_lbl = meta["index_label"]
        if idx_pct is not None and etf_pct is not None:
            diff = etf_pct - idx_pct
            if abs(diff) >= 0.75:
                return f"{idx_lbl} {idx_pct:+.2f}% (ETF diverged)"
            return f"{idx_lbl} {idx_pct:+.2f}%"
        if idx_pct is not None:
            return f"{idx_lbl} {idx_pct:+.2f}%"
        return idx_lbl

    fx = global_data.get("USDINR")
    fx_txt = f", FX {fx['pct']:+.2f}%" if (fx and fx.get("pct") is not None) else ""

    if kind == "commodity":
        g = global_data.get(meta.get("global_key", ""))
        cname = meta.get("commodity_name", "Commodity")
        if g and g.get("pct") is not None:
            return f"{cname} {g['pct']:+.2f}%{fx_txt}"
        return f"Domestic {cname.lower()}{fx_txt}"

    if kind == "international":
        g = global_data.get(meta.get("global_key", ""))
        tz_note = "US prev" if meta.get("session_tz") == "US" else "HK"
        if g and g.get("pct") is not None:
            return f"{meta['index_label']} {g['pct']:+.2f}% ({tz_note}){fx_txt}"
        return f"{meta['index_label']} ({tz_note}){fx_txt}"

    return ""


def fetch_etf_watchlist(
    trading_date: date,
    bhavcopy: dict,
    index_closes: dict,
    global_data: dict,
    session=None,
) -> list[dict]:
    """
    Assembles all 20 ETFs grouped by category.
    Uses Bhavcopy -> NSE /api/etf -> Yahoo Finance (strictly verified to trading_date).
    """
    session = session or get_nse_session()
    all_syms = [sym for _, syms in ETF_CATEGORIES for sym in syms]

    missing_syms = [s for s in all_syms if s not in bhavcopy]
    nse_etfs = {}
    yf_etfs = {}
    if missing_syms:
        nse_etfs = fetch_nse_etf_snapshot(trading_date, session)
        still_missing = [
            s for s in missing_syms
            if s not in nse_etfs and not ETF_METADATA[s].get("unavailable_note")
        ]
        if still_missing:
            yf_etfs = _yf_batch_closes_on_date(still_missing, trading_date, suffix=".NS")

    grouped = []
    for category, syms in ETF_CATEGORIES:
        items = []
        for sym in syms:
            meta = ETF_METADATA[sym]
            row = bhavcopy.get(sym) or nse_etfs.get(sym) or yf_etfs.get(sym)

            idx_pct = None
            if meta.get("index_nse"):
                idx_info = index_closes.get(meta["index_nse"].lower())
                if idx_info:
                    idx_pct = idx_info.get("pct")

            if row and row.get("close") is not None:
                cls = row["close"]
                pct = row.get("pct")
                if pct is None:
                    direction = "flat"
                elif pct > 0:
                    direction = "up"
                elif pct < 0:
                    direction = "down"
                else:
                    direction = "flat"
                note = _build_etf_driver_note(sym, meta, pct, idx_pct, global_data)
                items.append({
                    "symbol": sym,
                    "category": category,
                    "close": cls,
                    "pct": pct,
                    "direction": direction,
                    "underlying_label": meta["index_label"],
                    "underlying_pct": idx_pct,
                    "note": note,
                    "source": row.get("source"),
                    "available": True,
                })
            else:
                unavail_note = meta.get("unavailable_note") or "No verified NSE trade/close on date"
                items.append({
                    "symbol": sym,
                    "category": category,
                    "close": None,
                    "pct": None,
                    "direction": "na",
                    "underlying_label": meta["index_label"],
                    "underlying_pct": idx_pct,
                    "note": unavail_note,
                    "source": None,
                    "available": False,
                })
        grouped.append({"category": category, "items": items})
    return grouped


# ══════════════════════════════════════════════════════════════════════════════
# CAP SEGMENTS & MOVERS (LARGE / MID / SMALL)
# ══════════════════════════════════════════════════════════════════════════════

def fetch_cap_constituents(session=None) -> dict:
    """
    Fetches constituent lists for Nifty 50, Nifty Midcap 150, and Nifty Smallcap 250.
    Returns {
        "large": {sym: {name, industry}},
        "mid": {sym: {name, industry}},
        "small": {sym: {name, industry}},
        "sym_to_cap": {sym: "Large"|"Mid"|"Small"},
        "sym_to_name": {sym: name},
    }
    """
    session = session or get_nse_session()
    urls = {
        "large": "https://nsearchives.nseindia.com/content/indices/ind_nifty50list.csv",
        "mid": "https://nsearchives.nseindia.com/content/indices/ind_niftymidcap150list.csv",
        "small": "https://nsearchives.nseindia.com/content/indices/ind_niftysmallcap250list.csv",
    }
    result = {"large": {}, "mid": {}, "small": {}, "sym_to_cap": {}, "sym_to_name": {}}
    cap_labels = {"large": "Large", "mid": "Mid", "small": "Small"}

    for seg, url in urls.items():
        try:
            r = session.get(url, timeout=12)
            if r.status_code == 200 and "Symbol" in r.text:
                for row in csv.DictReader(io.StringIO(r.text)):
                    sym = (row.get("Symbol") or "").strip().upper()
                    name = (row.get("Company Name") or sym).strip()
                    ind = (row.get("Industry") or "").strip()
                    if sym:
                        result[seg][sym] = {"name": name, "industry": ind}
                        result["sym_to_cap"].setdefault(sym, cap_labels[seg])
                        result["sym_to_name"].setdefault(sym, name)
        except Exception as e:
            log.warning(f"[data] Constituent fetch failed for {seg}: {e}")

    if not result["large"]:
        log.warning("[data] Using fallback Nifty 50 constituent list")
        for sym in FALLBACK_NIFTY50_SYMBOLS:
            result["large"][sym] = {"name": sym, "industry": ""}
            result["sym_to_cap"][sym] = "Large"
            result["sym_to_name"][sym] = sym

    log.info(
        f"[data] Constituents loaded: Large={len(result['large'])}, "
        f"Mid={len(result['mid'])}, Small={len(result['small'])}"
    )
    return result


def compute_segment_movers(trading_date: date, constituents: dict, bhavcopy: dict) -> dict:
    """
    Computes top gainers, losers, and breadth for Large (Nifty 50), Mid (Midcap 150),
    and Small (Smallcap 250). Falls back to Yahoo batch download for Large Cap if
    Bhavcopy is unavailable.
    """
    price_map = dict(bhavcopy) if bhavcopy else {}

    # If Bhavcopy unavailable, fallback to Yahoo batch for Large Cap (and Mid/Small if small enough)
    if not price_map:
        all_missing = list(constituents["large"].keys())
        if len(constituents["mid"]) <= 160:
            all_missing.extend(list(constituents["mid"].keys()))
        if len(constituents["small"]) <= 260:
            all_missing.extend(list(constituents["small"].keys()))
        if all_missing:
            log.info(f"[data] Bhavcopy empty; fetching {len(all_missing)} constituent closes via Yahoo")
            price_map = _yf_batch_closes_on_date(all_missing, trading_date, suffix=".NS")

    # Thresholds to avoid listing random tiny moves
    thresholds = {
        "large": {"min_pct": 1.25, "min_turnover": 5e7},    # >=1.25% & >=₹5 Cr
        "mid": {"min_pct": 3.0, "min_turnover": 1.5e8},     # >=3.0% & >=₹15 Cr
        "small": {"min_pct": 4.0, "min_turnover": 1e8},     # >=4.0% & >=₹10 Cr
    }

    movers = {}
    for seg in ("large", "mid", "small"):
        syms = constituents[seg]
        cfg = thresholds[seg]
        rows = []
        adv, dec, unch = 0, 0, 0
        for sym, meta in syms.items():
            p = price_map.get(sym)
            if not p or p.get("pct") is None:
                continue
            pct = p["pct"]
            if pct > 0:
                adv += 1
            elif pct < 0:
                dec += 1
            else:
                unch += 1

            turnover = p.get("turnover", 0.0)
            rows.append({
                "symbol": sym,
                "name": meta.get("name") or sym,
                "industry": meta.get("industry") or "",
                "close": p["close"],
                "pct": pct,
                "turnover": turnover,
                "reason": None,
                "impact": "Positive" if pct > 0 else ("Negative" if pct < 0 else "Neutral"),
            })

        # Filter notable movers (prefer above min_pct & min_turnover, relax if too few)
        def _select(items, positive: bool):
            pool = [x for x in items if (x["pct"] > 0 if positive else x["pct"] < 0)]
            strong = [
                x for x in pool
                if abs(x["pct"]) >= cfg["min_pct"]
                and (x["turnover"] >= cfg["min_turnover"] or x["turnover"] == 0)
            ]
            chosen = strong if strong else [x for x in pool if abs(x["pct"]) >= cfg["min_pct"]]
            if not chosen:
                chosen = pool
            chosen.sort(key=lambda x: abs(x["pct"]), reverse=True)
            return chosen[:5]

        movers[seg] = {
            "advances": adv,
            "declines": dec,
            "unchanged": unch,
            "total": adv + dec + unch,
            "gainers": _select(rows, True),
            "losers": _select(rows, False),
            "all_rows": rows,
        }
    return movers
