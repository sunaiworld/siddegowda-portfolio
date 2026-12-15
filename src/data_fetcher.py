import os
import json
import time
import logging
import statistics
import threading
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
from profiler import profiler



# ══════════════════════════════════════════════
# ══════════════════════════════════════════════
# NIFTY 50 / INDIAN BENCHMARK & SECTOR INDEX CACHE
# ══════════════════════════════════════════════
_NIFTY_HISTORY = None
_INDEX_HISTORY_CACHE = {}
_INDEX_CACHE_LOCK = threading.Lock()
_BENCHMARK_CTX_CACHE = None

INDIAN_SECTOR_INDICES = {
    "^NSEBANK":           "Nifty Bank",
    "^CNXPSUBANK":        "Nifty PSU Bank",
    "NIFTY_FIN_SERVICE.NS": "Nifty Fin",
    "^CNXIT":             "Nifty IT",
    "^CNXPHARMA":         "Nifty Pharma",
    "^CNXAUTO":           "Nifty Auto",
    "^CNXFMCG":           "Nifty FMCG",
    "^CNXCONSUM":         "Nifty Consumption",
    "^CNXMETAL":          "Nifty Metal",
    "^CNXENERGY":         "Nifty Energy",
    "^CNXINFRA":          "Nifty Infra",
}

def _extract_1d_series(df, col):
    """Safely extract a 1D pandas Series from yf.download() output without collapsing 1-row DataFrames to a scalar."""
    if df is None or df.empty or col not in df:
        return pd.Series(dtype=float)
    obj = df[col]
    if isinstance(obj, pd.DataFrame):
        obj = obj.iloc[:, 0]
    return obj.dropna()


def get_index_history(index_ticker):
    """Thread-safe, once-per-run cached 1Y daily close history for an index ticker."""
    global _NIFTY_HISTORY
    with _INDEX_CACHE_LOCK:
        if index_ticker == "^NSEI" and _NIFTY_HISTORY is not None and len(_NIFTY_HISTORY) >= 50:
            return _NIFTY_HISTORY
        if index_ticker in _INDEX_HISTORY_CACHE:
            return _INDEX_HISTORY_CACHE[index_ticker]

    series = None
    try:
        profiler.increment("Yahoo requests")
        df = yf.download(index_ticker, period="1y", interval="1d", progress=False, threads=False)
        s = _extract_1d_series(df, "Close")
        if len(s) >= 2:
            series = s
    except Exception as e:
        log.warning(f"Failed to fetch index data for {index_ticker}: {e}")

    with _INDEX_CACHE_LOCK:
        _INDEX_HISTORY_CACHE[index_ticker] = series
        if index_ticker == "^NSEI" and series is not None and len(series) >= 50:
            _NIFTY_HISTORY = series
    return series

def _summarize_index_series(series, name=""):
    """Compute 1M/3M return, 52W drawdown, and 20D/1Y annualized vol for an index."""
    if series is None or len(series) < 25:
        return {}
    try:
        cmp_i = float(series.iloc[-1])
        high52_i = float(series.max())
        ret_1m = round((cmp_i / float(series.iloc[-22]) - 1) * 100, 2) if len(series) >= 22 and float(series.iloc[-22]) > 0 else None
        ret_3m = round((cmp_i / float(series.iloc[-64]) - 1) * 100, 2) if len(series) >= 64 and float(series.iloc[-64]) > 0 else None
        dd_52w = round((cmp_i - high52_i) / high52_i * 100, 2) if high52_i > 0 else None
        rets = series.pct_change().dropna()
        vol_20d = round(float(rets.tail(20).std() * math.sqrt(252) * 100), 1) if len(rets) >= 20 else None
        vol_1y = round(float(rets.std() * math.sqrt(252) * 100), 1) if len(rets) >= 30 else None
        return {
            "name": name,
            "cmp": round(cmp_i, 2),
            "ret_1m": ret_1m,
            "ret_3m": ret_3m,
            "dd_52w": dd_52w,
            "vol_20d": vol_20d,
            "vol_1y": vol_1y,
        }
    except Exception:
        return {}

def get_benchmark_context(include_us=False):
    """
    Fetches and caches Indian market (Nifty 50, Nifty 500) and NSE sector index
    summaries once per pipeline run. Optionally fetches S&P 500 / Nasdaq only
    when US-listed stocks are present.
    """
    global _BENCHMARK_CTX_CACHE
    with _INDEX_CACHE_LOCK:
        if _BENCHMARK_CTX_CACHE is not None and (not include_us or "SP500" in _BENCHMARK_CTX_CACHE):
            return _BENCHMARK_CTX_CACHE

    ctx = {
        "NIFTY50": _summarize_index_series(get_index_history("^NSEI"), "Nifty 50"),
        "NIFTY500": _summarize_index_series(get_index_history("^CRSLDX"), "Nifty 500"),
        "SECTOR_INDICES": {},
    }
    for idx_sym, idx_name in INDIAN_SECTOR_INDICES.items():
        snap = _summarize_index_series(get_index_history(idx_sym), idx_name)
        if snap:
            ctx["SECTOR_INDICES"][idx_sym] = snap

    if include_us:
        ctx["SP500"] = _summarize_index_series(get_index_history("^GSPC"), "S&P 500")
        ctx["NASDAQ"] = _summarize_index_series(get_index_history("^IXIC"), "Nasdaq")

    with _INDEX_CACHE_LOCK:
        _BENCHMARK_CTX_CACHE = ctx
    return ctx

def get_nifty_history():
    """Fetch and cache 1Y daily close history for NIFTY 50 (^NSEI)."""
    return get_index_history("^NSEI")

def compute_nifty_beta(stock_closes, nifty_closes):
    """
    Computes domestic Beta against NIFTY 50 using daily returns:
    Beta = Cov(R_stock, R_nifty) / Var(R_nifty)
    """
    try:
        if stock_closes is None or nifty_closes is None:
            return None
        s_ret = stock_closes.pct_change().dropna()
        n_ret = nifty_closes.pct_change().dropna()
        common = s_ret.index.intersection(n_ret.index)
        if len(common) < 30:
            return None
        s = s_ret.loc[common]
        n = n_ret.loc[common]
        cov = np.cov(s, n)[0][1]
        var_n = np.var(n, ddof=1)
        if var_n > 0:
            return round(float(cov / var_n), 2)
    except Exception as e:
        log.debug(f"compute_nifty_beta failed: {e}")
    return None

# ══════════════════════════════════════════════
# TECHNICAL INDICATORS
# ══════════════════════════════════════════════
def fetch_technicals(sym, retries=3):
    ticker = sym if (sym.endswith(".NS") or sym.endswith(".BO")) else f"{sym}.NS"
    for attempt in range(retries):
        try:
            profiler.increment("Yahoo requests")
            df = yf.download(
                ticker, period="5y", interval="1d",
                progress=False, threads=False
            )
            if df is None or df.empty or "Close" not in df:
                return {}

            close_full = _extract_1d_series(df, "Close")
            high_full = _extract_1d_series(df, "High")
            if high_full.empty:
                high_full = close_full
            low_full = _extract_1d_series(df, "Low")
            if low_full.empty:
                low_full = close_full
            vol_full = _extract_1d_series(df, "Volume")

            # Multi-year Indian FY price stats (Apr..Mar -> FY ending year)
            # computed from the same single 5Y download for Historical P/E range.
            fy_price_stats = {}
            try:
                if len(close_full) >= 60:
                    fy_labels = close_full.index.map(lambda d: str(d.year + 1 if d.month >= 4 else d.year))
                    for fy_yr, grp in close_full.groupby(fy_labels):
                        if len(grp) >= 60:
                            fy_price_stats[fy_yr] = {
                                "median": round(float(grp.median()), 2),
                                "min": round(float(grp.min()), 2),
                                "max": round(float(grp.max()), 2),
                            }
            except Exception:
                fy_price_stats = {}

            close  = close_full.tail(252)
            high   = high_full.tail(252)
            low    = low_full.tail(252)
            volume = vol_full.tail(252) if not vol_full.empty else vol_full
            if len(close) < 2:
                return {}

            delta    = close.diff()
            gain     = delta.clip(lower=0)
            loss     = -delta.clip(upper=0)
            avg_gain = gain.rolling(14).mean()
            avg_loss = loss.rolling(14).mean()
            rs       = avg_gain / avg_loss
            rsi      = round(float(100 - (100 / (1 + rs.iloc[-1]))), 1) if (len(close) >= 14 and not pd.isna(rs.iloc[-1])) else ""

            sma50  = round(float(close.rolling(50).mean().iloc[-1]), 2) if len(close) >= 50 else None
            sma200 = round(float(close.rolling(200).mean().iloc[-1]), 2) if len(close) >= 200 else None
            ema20  = round(float(close.ewm(span=20).mean().iloc[-1]), 2) if len(close) >= 20 else None
            cmp    = round(float(close.iloc[-1]), 2)

            vol_today = float(volume.iloc[-1]) if len(volume) >= 1 else 0.0
            vol_avg20 = float(volume.rolling(20).mean().iloc[-1]) if len(volume) >= 20 else 0.0
            vol_spike = round(vol_today / vol_avg20, 2) if vol_avg20 > 0 else 1.0

            if sma200 and sma50:
                if   cmp > sma50 > sma200: trend = "Strong Uptrend"
                elif cmp > sma200:          trend = "Uptrend"
                elif cmp < sma50 < sma200: trend = "Strong Downtrend"
                elif cmp < sma200:          trend = "Downtrend"
                else:                       trend = "Sideways"
            elif sma50:
                trend = "Uptrend" if cmp > sma50 else "Downtrend"
            else:
                trend = "Neutral"

            cross = ""
            if sma200 and len(close) >= 200:
                prev_sma50  = float(close.rolling(50).mean().iloc[-2])
                prev_sma200 = float(close.rolling(200).mean().iloc[-2])
                if sma50 > sma200 and prev_sma50 <= prev_sma200:
                    cross = "Golden Cross"
                elif sma50 < sma200 and prev_sma50 >= prev_sma200:
                    cross = "Death Cross"

            # Day change % (numeric float)
            prev_close = round(float(close.iloc[-2]), 2) if len(close) >= 2 else None
            day_chg_pct = round((cmp - prev_close) / prev_close * 100, 2) if (prev_close and prev_close > 0) else ""

            # 1W Return % (numeric float, approx 5 trading sessions ago)
            return_1w = ""
            if len(close) >= 6:
                p5 = float(close.iloc[-6])
                if p5 > 0:
                    return_1w = round((cmp / p5 - 1) * 100, 2)

            # 1M Return % (numeric float, approx 21 trading sessions ago)
            return_1m = ""
            if len(close) >= 22:
                p21 = float(close.iloc[-22])
                if p21 > 0:
                    return_1m = round((cmp / p21 - 1) * 100, 2)

            # 3M Return % (numeric float, approx 63 trading sessions ago)
            return_3m = ""
            if len(close) >= 64:
                p63 = float(close.iloc[-64])
                if p63 > 0:
                    return_3m = round((cmp / p63 - 1) * 100, 2)

            # 6M Return % (numeric float, approx 126 trading sessions ago)
            return_6m = ""
            if len(close) >= 127:
                p126 = float(close.iloc[-127])
                if p126 > 0:
                    return_6m = round((cmp / p126 - 1) * 100, 2)

            # 12 Months Return % (numeric float, approx 252 trading sessions ago, or start of 1y history)
            return_12m = ""
            if len(close) >= 200:
                p_start = float(close.iloc[-252]) if len(close) >= 252 else float(close.iloc[0])
                if p_start > 0:
                    return_12m = round((cmp / p_start - 1) * 100, 2)

            # 52W High & Buy 20% Less (% from 52W high)
            high52 = round(float(high.max()), 2) if not high.empty else None
            low52_tech = round(float(low.min()), 2) if not low.empty else None
            pct_high = round((cmp - high52) / high52 * 100, 2) if (high52 and high52 > 0) else ""

            # Domestic Beta vs NIFTY 50
            nifty_history = get_nifty_history()
            beta_nifty = compute_nifty_beta(close, nifty_history) if nifty_history is not None else None

            # Realized volatility, drawdown & support/resistance from 1Y OHLCV
            rets_1y = close.pct_change().dropna()
            vol_20d = round(float(rets_1y.tail(20).std() * math.sqrt(252) * 100), 1) if len(rets_1y) >= 20 else None
            vol_60d = round(float(rets_1y.tail(60).std() * math.sqrt(252) * 100), 1) if len(rets_1y) >= 60 else None
            vol_1y = round(float(rets_1y.std() * math.sqrt(252) * 100), 1) if len(rets_1y) >= 30 else None
            vol_ratio = round(vol_20d / vol_1y, 2) if (vol_20d is not None and vol_1y and vol_1y > 0) else None

            max_dd_1y = None
            if len(close) >= 20:
                roll_max = close.cummax()
                dd_series = (close - roll_max) / roll_max * 100.0
                max_dd_1y = round(float(dd_series.min()), 1)

            atr_pct = None
            try:
                if len(close) >= 15 and len(high) >= 15 and len(low) >= 15:
                    prev_c = close.shift(1)
                    tr = pd.concat([
                        (high - low),
                        (high - prev_c).abs(),
                        (low - prev_c).abs()
                    ], axis=1).max(axis=1)
                    atr14 = float(tr.rolling(14).mean().iloc[-1])
                    if cmp > 0 and not pd.isna(atr14):
                        atr_pct = round(atr14 / cmp * 100.0, 2)
            except Exception:
                atr_pct = None

            # Meaningful Support / Resistance from SMAs & 60D/52W swing levels
            low_60d = round(float(low.tail(60).min()), 2) if len(low) >= 60 else None
            high_60d = round(float(high.tail(60).max()), 2) if len(high) >= 60 else None
            supp_candidates = [v for v in (sma200, sma50, low_60d, low52_tech) if v and v < cmp * 0.99]
            res_candidates = [v for v in (sma50, sma200, high_60d, high52) if v and v > cmp * 1.01]
            support_zone = round(max(supp_candidates), 2) if supp_candidates else low52_tech
            resistance_zone = round(min(res_candidates), 2) if res_candidates else high52

            return {
                "rsi": rsi, "sma50": sma50 or "",
                "sma200": sma200 or "", "ema20": ema20 or "",
                "vol_spike": vol_spike, "trend": trend,
                "cross": cross, "cmp_tech": cmp,
                "high52": high52,
                "pct_high": pct_high,
                "day_chg_pct": day_chg_pct,
                "return_1w": return_1w,
                "return_1m": return_1m,
                "return_3m": return_3m,
                "return_6m": return_6m,
                "return_12m": return_12m,
                "beta_nifty": beta_nifty,
                "vol_20d": vol_20d,
                "vol_60d": vol_60d,
                "vol_1y": vol_1y,
                "vol_ratio": vol_ratio,
                "max_dd_1y": max_dd_1y,
                "atr_pct": atr_pct,
                "support_zone": support_zone,
                "resistance_zone": resistance_zone,
                "fy_price_stats": fy_price_stats,
            }
        except Exception as e:
            if "429" in str(e) or "Too Many" in str(e):
                wait = (attempt + 1) * 15
                log.warning(f"  Rate limited technicals {sym}, waiting {wait}s")
                time.sleep(wait)
            else:
                log.warning(f"  technicals failed {sym}: {e}")
                return {}
    return {}

       
# ══════════════════════════════════════════════
# FETCH FUNDAMENTALS
# ══════════════════════════════════════════════
def fetch_fundamentals(sym, retries=3):
    for attempt in range(retries):
        try:
            profiler.increment("Yahoo requests")
            tk   = yf.Ticker(sym + ".NS")
            info = tk.info
            if not info or (
                not info.get("regularMarketPrice")
                and not info.get("currentPrice")
                and not info.get("previousClose")
                and not info.get("shortName")
            ):
                if attempt < retries - 1:
                    time.sleep((attempt + 1) * 3)
                    continue
                return {}
            mcap_raw = info.get("marketCap", 0) or 0
            mcap_cr  = round(mcap_raw / 10_000_000, 0) if mcap_raw else None
            ebit = info.get("ebit", 0) or 0
            ta_  = info.get("totalAssets", 0) or 0
            tl   = info.get("totalCurrentLiabilities", 0) or 0
            roce = round(ebit / (ta_ - tl) * 100, 2) if (ta_ - tl) > 0 else None
            roa  = round(info.get("returnOnAssets", 0) * 100, 2) if info.get("returnOnAssets") else None

            # ── Dividend yield — computed directly, not trusted from yfinance ──
            # yfinance's info["dividendYield"] has flip-flopped between fraction
            # (0.0403) and percent (4.03) scale across library/Yahoo-backend
            # versions, and isn't guaranteed consistent across all tickers even
            # within one version. Trusting it silently produces wrong yields
            # whenever that scale shifts again. dividendRate (absolute Rs/share)
            # has no such ambiguity, so we derive yield ourselves from it and
            # the reference price — immune to any future change on Yahoo's side.
            div_rate_raw = info.get("dividendRate")
            ref_price = (
                info.get("currentPrice")
                or info.get("regularMarketPrice")
                or info.get("previousClose")
            )
            div_yield_pct = (
                round(div_rate_raw / ref_price * 100, 2)
                if (div_rate_raw and ref_price)
                else None
            )

            # Multi-year annual financials for earnings reliability & historical P/E
            ni_history, op_inc_history, rev_history = {}, {}, {}
            is_etf_sym = (
                info.get("quoteType") == "ETF"
                or "BEES" in sym.upper()
                or sym.upper().endswith("ETF")
                or sym.upper() in ("ICICIB22", "CPSEETF", "SETFNIF50", "GOLDBEES", "NIFTYBEES")
            )
            if not is_etf_sym:
                try:
                    fin = tk.financials
                    if fin is not None and not fin.empty:
                        if "Net Income" in fin.index:
                            for dt_col, val in fin.loc["Net Income"].dropna().items():
                                ni_history[str(dt_col.year)] = float(val)
                        if "Operating Income" in fin.index:
                            for dt_col, val in fin.loc["Operating Income"].dropna().items():
                                op_inc_history[str(dt_col.year)] = float(val)
                        rev_key = "Total Revenue" if "Total Revenue" in fin.index else ("Operating Revenue" if "Operating Revenue" in fin.index else None)
                        if rev_key:
                            for dt_col, val in fin.loc[rev_key].dropna().items():
                                rev_history[str(dt_col.year)] = float(val)
                except Exception as fin_e:
                    log.debug(f"financials extract failed {sym}: {fin_e}")

            peg_raw = info.get("pegRatio") or info.get("trailingPegRatio")

            return {
                "shortName": info.get("shortName", ""),
                "sector":   info.get("sector", ""),
                "industry": info.get("industry", ""),
                "currency": info.get("currency", "INR"),
                "high52":   info.get("fiftyTwoWeekHigh") or None,
                "low52":    info.get("fiftyTwoWeekLow")  or None,
                "mcap_cr":  mcap_cr,
                "pe":       round(info.get("trailingPE", 0), 2)         if info.get("trailingPE")     else None,
                "forward_pe": round(info.get("forwardPE", 0), 2)        if info.get("forwardPE")      else None,
                "eps":      round(info.get("trailingEps", 0), 2)        if info.get("trailingEps")    else None,
                "forward_eps": round(info.get("forwardEps", 0), 2)      if info.get("forwardEps")     else None,
                "peg_ratio": round(peg_raw, 2)                          if peg_raw                    else None,
                "bv":       round(info.get("bookValue", 0), 2)          if info.get("bookValue")      else None,
                "pb":       round(info.get("priceToBook", 0), 2)        if info.get("priceToBook")    else None,
                "div":      div_yield_pct,
                "roe":      round(info.get("returnOnEquity", 0) * 100, 2)if info.get("returnOnEquity")else None,
                "roa":      roa,
                "roce":     roce,
                "debt_eq":  round(info.get("debtToEquity", 0), 2)      if info.get("debtToEquity")  else None,
                "beta":     round(info.get("beta", 0), 2)               if info.get("beta")          else None,
                "payout_ratio": round(info.get("payoutRatio", 0) * 100, 2) if info.get("payoutRatio") else None,
                "div_yield_5y": round(info.get("fiveYearAvgDividendYield", 0), 2) if info.get("fiveYearAvgDividendYield") else None,
                "div_rate": div_rate_raw or None,
                "fcf": info.get("freeCashflow") or None,
                "ocf": info.get("operatingCashflow") or None,
                "earnings_growth": round(info.get("earningsGrowth", 0) * 100, 2) if info.get("earningsGrowth") is not None else None,
                "yf_rev_growth": round(info.get("revenueGrowth", 0) * 100, 2) if info.get("revenueGrowth") is not None else None,
                "target_mean_price": round(info.get("targetMeanPrice", 0), 2) if info.get("targetMeanPrice") else None,
                "analyst_count": info.get("numberOfAnalystOpinions") or None,
                "shares_outstanding": info.get("sharesOutstanding") or None,
                "total_debt": info.get("totalDebt") or None,
                "total_cash": info.get("totalCash") or None,
                "profit_margins": round(info.get("profitMargins", 0) * 100, 2) if info.get("profitMargins") is not None else None,
                "operating_margins": round(info.get("operatingMargins", 0) * 100, 2) if info.get("operatingMargins") is not None else None,
                "ni_history": ni_history,
                "op_inc_history": op_inc_history,
                "rev_history": rev_history,
                "_schema_v": 2,
            }
        except Exception as e:
            err_s = str(e)
            if "429" in err_s or "Too Many" in err_s or "401" in err_s or "Crumb" in err_s:
                wait = (attempt + 1) * 10
                log.warning(f"  Rate/crumb limited {sym}, waiting {wait}s")
                time.sleep(wait)
            else:
                log.warning(f"  fundamentals failed {sym}: {e}")
                return {}
    return {}


def fetch_rev_growth(sym):
    try:
        profiler.increment("Yahoo requests")
        fin = yf.Ticker(sym + ".NS").financials
        if fin is not None and not fin.empty and "Total Revenue" in fin.index:
            rv = fin.loc["Total Revenue"].dropna()
            if len(rv) >= 2:
                return round((rv.iloc[0] - rv.iloc[1]) / abs(rv.iloc[1]) * 100, 2)
    except Exception as e:
        log.debug(f"fetch_rev_growth failed for {sym}: {e}")
    return None


# ══════════════════════════════════════════════
# BATCH PRICE FETCH
# ══════════════════════════════════════════════
def fetch_prices_batch(symbols):
    prices  = {}
    ns_syms = [s + ".NS" for s in symbols]
    for i in range(0, len(ns_syms), BATCH_SIZE):
        batch      = ns_syms[i:i + BATCH_SIZE]
        batch_orig = symbols[i:i + BATCH_SIZE]
        batch_str  = " ".join(batch)
        for attempt in range(3):
            try:
                profiler.increment("Yahoo requests")
                df = yf.download(
                    tickers=batch_str, period="5d", interval="1d",
                    group_by="ticker", auto_adjust=True,
                    progress=False, threads=False
                )
                for sym, ns in zip(batch_orig, batch):
                    try:
                        if ns in df:
                            close = df[ns]["Close"].dropna().iloc[-1]
                        elif "Close" in df:
                            close = df["Close"].dropna().iloc[-1]
                        else:
                            close = None
                        prices[sym] = round(float(close), 2) if close is not None else None
                    except Exception:
                        prices[sym] = None
                log.info(f"Batch {i // BATCH_SIZE + 1}: {len(batch)} prices fetched")
                break
            except Exception as e:
                if "429" in str(e) or "Too Many" in str(e):
                    wait = (attempt + 1) * 20
                    log.warning(f"Batch rate limited, waiting {wait}s")
                    time.sleep(wait)
                else:
                    log.warning(f"Batch failed: {e}")
                    for sym in batch_orig: prices[sym] = None
                    break
        time.sleep(SLEEP_BATCH)
    return prices
