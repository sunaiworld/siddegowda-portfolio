"""
Live public market data fetcher using yfinance (100% free, no API key).

Pulls independent financial statements, valuation multiples, price history,
technical indicators (RSI, SMA50/200, support/resistance, consolidation),
relative strength, USD/INR FX, and ETF benchmarks.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

import numpy as np
import pandas as pd
import yfinance as yf

from akshat_intelligence.config import TRACKED_ETFS, TRACKED_STOCKS

log = logging.getLogger("akshat_intelligence")


def _safe_float(v: Any, scale: float = 1.0, digits: int = 2) -> float | None:
    if v is None:
        return None
    try:
        f = float(v)
        if np.isnan(f) or np.isinf(f):
            return None
        return round(f * scale, digits)
    except (TypeError, ValueError):
        return None


def _compute_rsi(close: pd.Series, period: int = 14) -> float | None:
    if close is None or len(close) < period + 2:
        return None
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    last_loss = float(loss.iloc[-1])
    last_gain = float(gain.iloc[-1])
    if last_loss == 0:
        return 100.0
    rs = last_gain / last_loss
    return round(100.0 - (100.0 / (1.0 + rs)), 1)


def _cagr(close: pd.Series, years: int) -> float | None:
    if close is None or len(close) < 20:
        return None
    trading_days = int(years * 252)
    if len(close) < int(trading_days * 0.85):
        return None
    start_idx = max(0, len(close) - trading_days)
    start_val = float(close.iloc[start_idx])
    end_val = float(close.iloc[-1])
    actual_yrs = max(0.5, (len(close) - 1 - start_idx) / 252.0)
    if start_val <= 0 or end_val <= 0:
        return None
    return round(((end_val / start_val) ** (1.0 / actual_yrs) - 1.0) * 100.0, 2)


def _analyze_technicals(hist: pd.DataFrame, bench_ret_3m: float | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {
        "cmp": None,
        "sma50": None,
        "sma200": None,
        "pct_vs_200dma": None,
        "high_52w": None,
        "low_52w": None,
        "pct_from_52w_high": None,
        "rsi_14": None,
        "ret_3m_pct": None,
        "ret_1y_pct": None,
        "cagr_3y_pct": None,
        "cagr_5y_pct": None,
        "rel_strength_3m": None,
        "vol_ratio": None,
        "support": None,
        "resistance": None,
        "trend": "Unknown",
        "consolidation_status": "Unknown",
        "entry_zone": "",
        "stop_loss": None,
        "target": None,
        "risk_reward": None,
        "setup_quality": "Wait / Insufficient Data",
    }
    if hist is None or hist.empty or "Close" not in hist.columns:
        return out

    close = hist["Close"].dropna()
    if len(close) < 20:
        return out

    cmp_val = float(close.iloc[-1])
    out["cmp"] = round(cmp_val, 2)

    sma50 = float(close.rolling(50).mean().iloc[-1]) if len(close) >= 50 else None
    sma200 = float(close.rolling(200).mean().iloc[-1]) if len(close) >= 200 else None
    out["sma50"] = round(sma50, 2) if sma50 is not None else None
    out["sma200"] = round(sma200, 2) if sma200 is not None else None
    if sma200 and sma200 > 0:
        out["pct_vs_200dma"] = round((cmp_val / sma200 - 1.0) * 100.0, 2)

    last_252 = close.tail(252)
    h52 = float(last_252.max())
    l52 = float(last_252.min())
    out["high_52w"] = round(h52, 2)
    out["low_52w"] = round(l52, 2)
    out["pct_from_52w_high"] = round((cmp_val / h52 - 1.0) * 100.0, 2) if h52 > 0 else None

    rsi = _compute_rsi(close, 14)
    out["rsi_14"] = rsi

    if len(close) >= 64:
        r3m = (cmp_val / float(close.iloc[-63]) - 1.0) * 100.0
        out["ret_3m_pct"] = round(r3m, 2)
        if bench_ret_3m is not None:
            out["rel_strength_3m"] = round(r3m - bench_ret_3m, 2)
    if len(close) >= 252:
        out["ret_1y_pct"] = round((cmp_val / float(close.iloc[-252]) - 1.0) * 100.0, 2)
    out["cagr_3y_pct"] = _cagr(close, 3)
    out["cagr_5y_pct"] = _cagr(close, 5)

    # Volume vs 20-day average
    if "Volume" in hist.columns:
        vol = hist["Volume"].dropna()
        if len(vol) >= 25 and float(vol.tail(20).mean()) > 0:
            out["vol_ratio"] = round(float(vol.tail(5).mean()) / float(vol.tail(20).mean()), 2)

    # Support & Resistance (60-session pivot zone)
    win = hist.tail(60)
    sup = float(win["Low"].quantile(0.12)) if "Low" in win.columns else float(close.tail(60).min())
    res = float(win["High"].quantile(0.90)) if "High" in win.columns else float(close.tail(60).max())
    sup = min(sup, cmp_val * 0.97)
    res = max(res, h52 * 0.98 if h52 > cmp_val * 1.04 else cmp_val * 1.12)
    out["support"] = round(sup, 2)
    out["resistance"] = round(res, 2)

    # Trend classification
    if sma50 and sma200:
        if cmp_val > sma50 > sma200:
            out["trend"] = "Uptrend"
        elif cmp_val < sma50 < sma200:
            out["trend"] = "Downtrend"
        elif cmp_val > sma200 and cmp_val <= sma50:
            out["trend"] = "Pullback in Uptrend"
        else:
            out["trend"] = "Sideways / Base"
    elif sma50:
        out["trend"] = "Above 50DMA" if cmp_val > sma50 else "Below 50DMA"

    # Consolidation status (range of last 60 days)
    r60_pct = ((float(close.tail(60).max()) / float(close.tail(60).min())) - 1.0) * 100.0 if len(close) >= 60 else 0.0
    if out["pct_vs_200dma"] is not None and out["pct_vs_200dma"] > 20:
        out["consolidation_status"] = "Extended (Avoid Chasing)"
    elif out["pct_from_52w_high"] is not None and out["pct_from_52w_high"] <= -20:
        out["consolidation_status"] = "Deep Correction (Check Fundamentals)"
    elif r60_pct <= 14:
        out["consolidation_status"] = "Tight Consolidation"
    elif -15 <= (out["pct_from_52w_high"] or 0) <= -5:
        out["consolidation_status"] = "Healthy Pullback / Base"
    else:
        out["consolidation_status"] = "Trending / Normal"

    # Swing levels (independent of long-term view)
    entry_low = round(sup * 1.00, 2)
    entry_high = round(min(cmp_val * 1.01, sup * 1.04), 2) if cmp_val > sup * 1.05 else round(cmp_val, 2)
    sl = round(sup * 0.96, 2)
    tgt = round(res, 2)
    risk = max(0.01, cmp_val - sl)
    reward = max(0.0, tgt - cmp_val)
    rr = round(reward / risk, 2) if risk > 0 else None

    out["entry_zone"] = f"{entry_low:,.1f} - {entry_high:,.1f}"
    out["stop_loss"] = sl
    out["target"] = tgt
    out["risk_reward"] = rr

    if rr is not None and rr >= 2.2 and rsi is not None and 30 <= rsi <= 52 and out["consolidation_status"] in ("Tight Consolidation", "Healthy Pullback / Base", "Deep Correction (Check Fundamentals)"):
        out["setup_quality"] = "High (Mean-Reversion / Base)"
    elif rr is not None and rr >= 1.8 and rsi is not None and rsi <= 60:
        out["setup_quality"] = "Moderate (Watch Support)"
    elif out["consolidation_status"] == "Extended (Avoid Chasing)":
        out["setup_quality"] = "Avoid (Extended)"
    else:
        out["setup_quality"] = "Low / Wait"

    return out


def fetch_market_snapshot(include_fundamentals: bool = True) -> dict[str, Any]:
    """Fetch live USD/INR, benchmark indices, tracked stocks, and tracked ETFs."""
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    snapshot: dict[str, Any] = {
        "updated_at": ts,
        "fx": {},
        "benchmarks": {},
        "stocks": [],
        "etfs": [],
        "market_regime": "Neutral / Consolidating",
    }

    # 1. FX & Benchmark 3M returns
    bench_3m: dict[str, float | None] = {"India": None, "US": None}
    for key, sym in [("USDINR", "INR=X"), ("India", "^NSEI"), ("US", "^GSPC"), ("Nasdaq100", "^NDX")]:
        try:
            h = yf.Ticker(sym).history(period="5y", auto_adjust=True)
            if h is not None and not h.empty:
                close = h["Close"].dropna()
                last = round(float(close.iloc[-1]), 2)
                y1 = round((last / float(close.iloc[-252]) - 1.0) * 100.0, 2) if len(close) >= 252 else None
                cagr5 = _cagr(close, 5)
                if key == "USDINR":
                    snapshot["fx"]["usdinr"] = last
                    snapshot["fx"]["usdinr_1y_chg_pct"] = y1
                    snapshot["fx"]["usdinr_5y_cagr_pct"] = cagr5
                else:
                    tech = _analyze_technicals(h)
                    snapshot["benchmarks"][key] = {"symbol": sym, **tech}
                    if key in ("India", "US"):
                        bench_3m[key] = tech.get("ret_3m_pct")
        except Exception as exc:
            log.warning("Benchmark fetch failed for %s (%s): %s", key, sym, exc)

    # Derive simple regime from Nifty 50 vs 200DMA
    n50 = snapshot["benchmarks"].get("India", {})
    n_vs200 = n50.get("pct_vs_200dma")
    n_hi = n50.get("pct_from_52w_high")
    if n_vs200 is not None and n_hi is not None:
        if n_hi <= -12:
            snapshot["market_regime"] = "Correction / Accumulation Watch"
        elif n_vs200 >= 5 and n_hi > -6:
            snapshot["market_regime"] = "Bullish / Near Highs"
        else:
            snapshot["market_regime"] = "Sideways / Consolidating"

    # 2. Tracked Stocks
    for item in TRACKED_STOCKS:
        sym = item["symbol"]
        rec: dict[str, Any] = dict(item)
        try:
            t = yf.Ticker(sym)
            h = t.history(period="2y", auto_adjust=True)
            b3m = bench_3m.get("US" if item["geo"] == "US" else "India")
            rec.update(_analyze_technicals(h, bench_ret_3m=b3m))
            if include_fundamentals:
                info = t.info or {}
                rec["current_pe"] = _safe_float(info.get("trailingPE"))
                rec["forward_pe"] = _safe_float(info.get("forwardPE"))
                rec["pb_ratio"] = _safe_float(info.get("priceToBook"))
                rec["earnings_growth_pct"] = _safe_float(info.get("earningsGrowth"), scale=100.0)
                if rec["earnings_growth_pct"] is None:
                    rec["earnings_growth_pct"] = _safe_float(info.get("earningsQuarterlyGrowth"), scale=100.0)
                rec["revenue_growth_pct"] = _safe_float(info.get("revenueGrowth"), scale=100.0)
                rec["roe_pct"] = _safe_float(info.get("returnOnEquity"), scale=100.0)
                rec["roa_pct"] = _safe_float(info.get("returnOnAssets"), scale=100.0)
                # yfinance debtToEquity is reported as percentage (e.g. 45.2 means 0.45x)
                raw_dte = _safe_float(info.get("debtToEquity"))
                rec["debt_to_equity"] = round(raw_dte / 100.0, 2) if raw_dte is not None else None
                rec["free_cash_flow"] = _safe_float(info.get("freeCashflow"), scale=1e-7, digits=1)  # in Cr for INR, 10M for USD
                rec["currency"] = info.get("currency", "USD" if item["geo"] == "US" else "INR")
                rec["market_cap"] = _safe_float(info.get("marketCap"))
                rec["target_mean_price"] = _safe_float(info.get("targetMeanPrice"))
                rec["dividend_yield_pct"] = _safe_float(info.get("dividendYield"), scale=100.0) if (info.get("dividendYield") or 0) < 0.25 else _safe_float(info.get("dividendYield"))
                rec["roce_pct"] = None  # Not directly provided reliably by yfinance; leave transparent N/A
                # PEG only if forward PE and positive earnings growth exist
                if rec["forward_pe"] and rec["earnings_growth_pct"] and rec["earnings_growth_pct"] > 0:
                    rec["peg"] = round(rec["forward_pe"] / rec["earnings_growth_pct"], 2)
                else:
                    rec["peg"] = _safe_float(info.get("trailingPegRatio"))
            snapshot["stocks"].append(rec)
        except Exception as exc:
            log.warning("Stock fetch failed for %s: %s", sym, exc)
            rec["fetch_error"] = str(exc)
            snapshot["stocks"].append(rec)

    # 3. Tracked ETFs & Indices
    for item in TRACKED_ETFS:
        sym = item["symbol"]
        rec = dict(item)
        try:
            t = yf.Ticker(sym)
            h = t.history(period="5y", auto_adjust=True)
            b3m = bench_3m.get("US" if "US" in item["geo"] else "India")
            rec.update(_analyze_technicals(h, bench_ret_3m=b3m))
            if include_fundamentals and not sym.startswith("^"):
                info = t.info or {}
                rec["current_pe"] = _safe_float(info.get("trailingPE"))
                rec["currency"] = info.get("currency", "USD" if item["geo"] == "US" else "INR")
            else:
                rec["current_pe"] = None
            snapshot["etfs"].append(rec)
        except Exception as exc:
            log.warning("ETF fetch failed for %s: %s", sym, exc)
            rec["fetch_error"] = str(exc)
            snapshot["etfs"].append(rec)

    log.info(
        "Market snapshot fetched: %d stocks, %d ETFs, USD/INR=%s, Regime=%s",
        len(snapshot["stocks"]),
        len(snapshot["etfs"]),
        snapshot["fx"].get("usdinr"),
        snapshot["market_regime"],
    )
    return snapshot
