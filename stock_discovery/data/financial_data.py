"""
Incremental fundamental financial data store & fetcher (`fundamentals_cache.sqlite`)
plus NSE corporate announcement fetcher.

Source Hierarchy:
  1. NSE Corporate Announcements API (when reachable with cookie session)
  2. Yahoo Finance statements (`tk.info`, `tk.financials`, `tk.balance_sheet`, `tk.cashflow`)
     cached incrementally in SQLite to prevent 429 limits across 500 stocks.

Never fabricates missing metrics (stores None/N/A with explicit reporting_period & source).
"""

from concurrent.futures import ThreadPoolExecutor, as_completed
import datetime
import json
import logging
import math
import os
import sqlite3
import time

import requests
import yfinance as yf

from stock_discovery.config import (
    DEFAULT_WORKERS,
    FUNDAMENTALS_DB_PATH,
    FUNDAMENTALS_TTL_DAYS,
    MAX_FUNDAMENTALS_REFRESH_PER_RUN,
)

log = logging.getLogger("stock_discovery")


def _sf(v):
    if v is None:
        return None
    try:
        x = float(v)
        return None if (math.isnan(x) or math.isinf(x)) else x
    except (ValueError, TypeError):
        return None


def _connect_fund_db(db_path=FUNDAMENTALS_DB_PATH):
    os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS fundamentals_cache (
            symbol TEXT PRIMARY KEY,
            fetched_date TEXT,
            reporting_period TEXT,
            data_source TEXT,
            payload_json TEXT
        )
        """
    )
    return conn


def _extract_year_dict(df, row_names, fx=1.0):
    if df is None or df.empty:
        return {}
    matched = None
    for name in row_names:
        if name in df.index:
            matched = name
            break
    if not matched:
        return {}
    out = {}
    for col, val in df.loc[matched].dropna().items():
        v = _sf(val)
        if v is not None:
            yr = str(col.year) if hasattr(col, "year") else str(col)[:4]
            out[yr] = v * fx
    return out


def fetch_symbol_fundamentals(sym):
    """
    Fetch verified Yahoo Finance fundamentals & multi-year statement histories for `sym`.
    Returns normalized dict with explicit `reporting_period`, `fetched_date`, `data_source`.
    """
    ticker = sym if (sym.endswith(".NS") or sym.endswith(".BO")) else f"{sym}.NS"
    for attempt in range(2):
        try:
            tk = yf.Ticker(ticker)
            info = tk.info or {}
            if not info or len(info) < 3:
                return {}

            trading_curr = str(info.get("currency") or "INR").upper()
            fin_curr = str(info.get("financialCurrency") or trading_curr).upper()
            stmt_fx = 1.0
            if fin_curr != trading_curr and trading_curr == "INR" and fin_curr == "USD":
                # Fetch INR/USD exchange rate cleanly via yfinance if statements are USD-denominated
                try:
                    fx_df = yf.Ticker("INR=X").history(period="5d")
                    if fx_df is not None and not fx_df.empty:
                        stmt_fx = float(fx_df["Close"].iloc[-1])
                except Exception:
                    stmt_fx = 85.0

            fin = tk.financials
            bs = tk.balance_sheet
            cf = tk.cashflow

            # Verify whether Yahoo already converted statement rows to INR
            shares = _sf(info.get("sharesOutstanding"))
            t_eps = _sf(info.get("trailingEps"))
            if stmt_fx > 1.0 and fin is not None and not fin.empty and "Net Income" in fin.index and shares and t_eps:
                ni_s = fin.loc["Net Income"].dropna()
                if not ni_s.empty and abs(float(ni_s.iloc[0])) > 0:
                    ni_ps = float(ni_s.iloc[0]) / shares
                    if ni_ps != 0 and abs(t_eps / ni_ps) <= 10.0:
                        stmt_fx = 1.0

            rev_hist = _extract_year_dict(fin, ("Total Revenue", "Operating Revenue"), fx=stmt_fx)
            ebitda_hist = _extract_year_dict(fin, ("EBITDA", "Normalized EBITDA"), fx=stmt_fx)
            ebit_hist = _extract_year_dict(fin, ("Operating Income", "EBIT"), fx=stmt_fx)
            ni_hist = _extract_year_dict(fin, ("Net Income",), fx=stmt_fx)
            int_exp_hist = _extract_year_dict(fin, ("Interest Expense", "Interest Expense Non Operating"), fx=stmt_fx)

            ocf_hist = _extract_year_dict(cf, ("Operating Cash Flow", "Total Cash From Operating Activities"), fx=stmt_fx)
            capex_hist = _extract_year_dict(cf, ("Capital Expenditure",), fx=stmt_fx)
            fcf_hist = _extract_year_dict(cf, ("Free Cash Flow",), fx=stmt_fx)

            eq_hist = _extract_year_dict(bs, ("Stockholders Equity", "Common Stock Equity", "Total Equity Gross Minority Interest"), fx=stmt_fx)
            debt_hist = _extract_year_dict(bs, ("Total Debt", "Long Term Debt And Capital Lease Obligation"), fx=stmt_fx)
            assets_hist = _extract_year_dict(bs, ("Total Assets",), fx=stmt_fx)
            curr_liab_hist = _extract_year_dict(bs, ("Current Liabilities",), fx=stmt_fx)
            cash_hist = _extract_year_dict(bs, ("Cash And Cash Equivalents",), fx=stmt_fx)

            # Determine authoritative reporting period from statements or mostRecentQuarter
            rep_dates = []
            for df_s in (fin, bs, cf):
                if df_s is not None and not df_s.empty:
                    for col in df_s.columns:
                        rep_dates.append(col.strftime("%Y-%m-%d") if hasattr(col, "strftime") else str(col)[:10])
            mrq = info.get("mostRecentQuarter")
            if isinstance(mrq, (int, float)) and mrq > 0:
                rep_dates.append(datetime.datetime.fromtimestamp(mrq, tz=datetime.timezone.utc).strftime("%Y-%m-%d"))
            reporting_period = max(rep_dates) if rep_dates else ""

            mcap = _sf(info.get("marketCap"))
            mcap_cr = round(mcap / 1e7, 2) if mcap and mcap > 0 else None

            # Normalize Yahoo debtToEquity (percentage points -> ratio) or compute from balance sheet
            debt_eq_ratio = None
            if debt_hist and eq_hist:
                common_eq_yrs = sorted(set(debt_hist.keys()) & set(eq_hist.keys()))
                if common_eq_yrs:
                    ly = common_eq_yrs[-1]
                    if eq_hist[ly] > 0:
                        debt_eq_ratio = round(max(0.0, debt_hist[ly]) / eq_hist[ly], 2)
            if debt_eq_ratio is None:
                raw_de = _sf(info.get("debtToEquity"))
                if raw_de is not None:
                    debt_eq_ratio = round(max(0.0, raw_de) / 100.0, 2)

            roe_pct = round(_sf(info.get("returnOnEquity")) * 100.0, 2) if _sf(info.get("returnOnEquity")) is not None else None
            roa_pct = round(_sf(info.get("returnOnAssets")) * 100.0, 2) if _sf(info.get("returnOnAssets")) is not None else None

            div_rate = _sf(info.get("dividendRate"))
            ref_px = _sf(info.get("currentPrice") or info.get("regularMarketPrice") or info.get("previousClose"))
            div_yield = round(div_rate / ref_px * 100.0, 2) if (div_rate and ref_px and ref_px > 0) else None

            today_str = datetime.date.today().isoformat()
            return {
                "symbol": sym,
                "shortName": info.get("shortName") or "",
                "sector": info.get("sector") or "",
                "industry": info.get("industry") or "",
                "mcap_cr": mcap_cr,
                "pe": _sf(info.get("trailingPE")),
                "forward_pe": _sf(info.get("forwardPE")),
                "pb": _sf(info.get("priceToBook")),
                "ev_ebitda": _sf(info.get("enterpriseToEbitda")),
                "ev": _sf(info.get("enterpriseValue")),
                "eps": _sf(info.get("trailingEps")),
                "forward_eps": _sf(info.get("forwardEps")),
                "bv": _sf(info.get("bookValue")),
                "div_yield": div_yield,
                "roe": roe_pct,
                "roa": roa_pct,
                "debt_eq": debt_eq_ratio,
                "profit_margins": round(_sf(info.get("profitMargins")) * 100.0, 2) if _sf(info.get("profitMargins")) is not None else None,
                "operating_margins": round(_sf(info.get("operatingMargins")) * 100.0, 2) if _sf(info.get("operatingMargins")) is not None else None,
                "yf_rev_growth": round(_sf(info.get("revenueGrowth")) * 100.0, 2) if _sf(info.get("revenueGrowth")) is not None else None,
                "yf_earn_growth": round(_sf(info.get("earningsGrowth")) * 100.0, 2) if _sf(info.get("earningsGrowth")) is not None else None,
                "held_pct_insiders": round(_sf(info.get("heldPercentInsiders")) * 100.0, 2) if _sf(info.get("heldPercentInsiders")) is not None else None,
                "held_pct_institutions": round(_sf(info.get("heldPercentInstitutions")) * 100.0, 2) if _sf(info.get("heldPercentInstitutions")) is not None else None,
                "rev_history": rev_hist,
                "ebitda_history": ebitda_hist,
                "ebit_history": ebit_hist,
                "ni_history": ni_hist,
                "interest_expense_history": int_exp_hist,
                "ocf_history": ocf_hist,
                "capex_history": capex_hist,
                "fcf_history": fcf_hist,
                "equity_history": eq_hist,
                "debt_history": debt_hist,
                "assets_history": assets_hist,
                "curr_liab_history": curr_liab_hist,
                "cash_history": cash_hist,
                "reporting_period": reporting_period,
                "fetched_date": today_str,
                "data_source": "yfinance",
            }
        except Exception as e:
            err_s = str(e)
            if "429" in err_s or "Too Many" in err_s:
                time.sleep((attempt + 1) * 4)
            else:
                log.debug(f"[financial_data] {sym} failed: {e}")
                return {}
    return {}


def load_all_fundamentals(db_path=FUNDAMENTALS_DB_PATH):
    """Loads all cached fundamentals `{sym: payload_dict}` from SQLite."""
    if not os.path.exists(db_path):
        return {}
    conn = _connect_fund_db(db_path)
    cur = conn.execute("SELECT symbol, fetched_date, reporting_period, data_source, payload_json FROM fundamentals_cache")
    out = {}
    for sym, f_dt, rep_dt, src, raw_json in cur.fetchall():
        try:
            d = json.loads(raw_json)
            d.setdefault("fetched_date", f_dt)
            d.setdefault("reporting_period", rep_dt)
            d.setdefault("data_source", src)
            out[sym] = d
        except Exception:
            continue
    conn.close()
    return out


def refresh_fundamentals_incremental(
    symbols,
    priority_symbols=None,
    max_refresh=MAX_FUNDAMENTALS_REFRESH_PER_RUN,
    ttl_days=FUNDAMENTALS_TTL_DAYS,
    db_path=FUNDAMENTALS_DB_PATH,
    workers=DEFAULT_WORKERS,
):
    """
    Incrementally refreshes missing or stale (> `ttl_days`) fundamentals capped at
    `max_refresh` per run to avoid Yahoo rate limits across 500 symbols.
    Returns `(fund_map, refresh_stats)`.
    """
    today = datetime.date.today()
    cached = load_all_fundamentals(db_path)
    prio_set = list(priority_symbols or [])

    missing = [s for s in symbols if s not in cached]
    stale = []
    for s in symbols:
        if s in cached:
            f_dt_str = str(cached[s].get("fetched_date") or "")
            try:
                age = (today - datetime.date.fromisoformat(f_dt_str)).days
            except Exception:
                age = 999
            if age > ttl_days:
                stale.append((age, s))
    stale.sort(key=lambda x: -x[0])

    # Prioritized queue: priority missing -> missing -> priority stale -> oldest stale
    queue = []
    seen = set()
    for s in prio_set:
        if s in missing and s not in seen:
            queue.append(s)
            seen.add(s)
    for s in missing:
        if s not in seen:
            queue.append(s)
            seen.add(s)
    stale_syms = [s for _, s in stale]
    for s in prio_set:
        if s in stale_syms and s not in seen:
            queue.append(s)
            seen.add(s)
    for s in stale_syms:
        if s not in seen:
            queue.append(s)
            seen.add(s)

    to_fetch = queue[:max(0, int(max_refresh))] if max_refresh is not None else queue
    refreshed_ok = 0
    if to_fetch:
        log.info(f"[financial_data] Refreshing {len(to_fetch)}/{len(queue)} stale/missing fundamentals...")
        conn = _connect_fund_db(db_path)
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futs = {ex.submit(fetch_symbol_fundamentals, s): s for s in to_fetch}
            for fut in as_completed(futs):
                s = futs[fut]
                try:
                    data = fut.result()
                except Exception:
                    data = {}
                if data:
                    cached[s] = data
                    refreshed_ok += 1
                    conn.execute(
                        """
                        INSERT INTO fundamentals_cache (symbol, fetched_date, reporting_period, data_source, payload_json)
                        VALUES (?, ?, ?, ?, ?)
                        ON CONFLICT(symbol) DO UPDATE SET
                            fetched_date=excluded.fetched_date,
                            reporting_period=excluded.reporting_period,
                            data_source=excluded.data_source,
                            payload_json=excluded.payload_json
                        """,
                        (
                            s,
                            data.get("fetched_date", today.isoformat()),
                            data.get("reporting_period", ""),
                            data.get("data_source", "yfinance"),
                            json.dumps(data),
                        ),
                    )
        conn.commit()
        conn.close()

    return cached, {
        "total_universe": len(symbols),
        "cached_available": sum(1 for s in symbols if s in cached),
        "missing_remaining": sum(1 for s in symbols if s not in cached),
        "attempted": len(to_fetch),
        "refreshed": refreshed_ok,
    }


def fetch_nse_corporate_announcements(timeout=15):
    """
    Fetches official NSE equity corporate announcements if accessible.
    Returns dict `{SYMBOL: [ {date, subject, desc, attachment} ]}` or empty dict if WAF-blocked.
    """
    sess = requests.Session()
    sess.headers.update({
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        ),
        "Accept": "application/json, text/plain, */*",
        "Referer": "https://www.nseindia.com/",
    })
    out = {}
    try:
        sess.get("https://www.nseindia.com/", timeout=10)
        r = sess.get("https://www.nseindia.com/api/corporate-announcements?index=equities", timeout=timeout)
        if r.status_code != 200:
            log.warning(f"[financial_data] NSE corporate-announcements HTTP {r.status_code}")
            return out
        items = r.json()
        if not isinstance(items, list):
            return out
        for it in items:
            sym = str(it.get("symbol") or "").strip().upper()
            if not sym:
                continue
            out.setdefault(sym, []).append({
                "date": str(it.get("an_dt") or "").strip(),
                "subject": str(it.get("desc") or "").strip(),
                "detail": str(it.get("attchmntText") or "").strip(),
                "attachment": str(it.get("attchmntFile") or "").strip(),
                "source": "NSE Corporate Announcements (Confirmed)",
            })
        log.info(f"[financial_data] Loaded NSE announcements for {len(out)} symbols")
    except Exception as e:
        log.warning(f"[financial_data] NSE corporate announcements skipped: {e}")
    return out
