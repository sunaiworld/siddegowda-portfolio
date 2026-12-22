"""
Legacy 46-column schema and row builder preserved exclusively for
Future Buy, Future Buy History, Growth Screener, Dashboard Health Score,
Portfolio score_map, and History snapshot compatibility.

This isolates unrelated worksheets and modules from the GITHUB DATA
redesign so Future Buy and all other tabs remain 100% unchanged.
"""

import logging
import math

log = logging.getLogger("portfolio")

from score_engine import (
    get_archetype,
    get_archetype_risk_profile,
    compute_unified_score,
    calculate_buying_zone,
    calculate_price_range,
    classify_technical_setup,
)
from sheet_formatter import indian_cr
from valuation_volatility import evaluate_stock_framework
from dcf_engine import calculate_dcf_value

LEGACY_GITHUB_DATA_COLS = {
    # Identity, Risk Profile & Size
    "row_num": 0, "symbol": 1, "sector": 2, "industry": 3, "archetype": 4,
    "econ_sens": 5, "inv_role": 6, "mcap": 7,
    # Price Position
    "low52": 8, "cmp": 9, "high52": 10, "pct_high": 11,
    # Immediate Momentum & Risk
    "day_chg_pct": 12, "return_1w": 13, "return_1m": 14, "return_3m": 15, "return_6m": 16, "trend": 17, "technical_setup": 18,
    "rsi": 19, "vol_spike": 20, "beta": 21,
    # Valuation Metrics
    "eps": 22, "pe": 23, "bv": 24, "pb": 25, "div": 26, "fair_val": 27, "dcf": 28,
    # Financial Health & Efficiency
    "rev_growth": 29, "roe": 30, "roa": 31, "debt_eq": 32,
    # Sentiment, Qualitative Data, Valuation & Volatility
    "news_summary": 33, "news_sentiment": 34, "news_source": 35,
    "strengths": 36, "weaknesses": 37,
    "valuation_assessment": 38, "volatility_assessment": 39,
    # Automated Scoring
    "quality": 40, "valuation": 41, "timing": 42, "total": 43,
    # Final Decision (MUST stay last)
    "buying_zone": 44, "price_range": 45, "action": 46,
}

LEGACY_GITHUB_DATA_HEADER_NAMES = {
    "row_num": "Row #",
    "symbol": "Symbol", "sector": "Sector", "industry": "Industry", "archetype": "Archetype",
    "econ_sens": "Economic Sensitivity", "inv_role": "Investor Role",
    "technical_setup": "Technical Setup",
    "low52": "52W Low", "cmp": "CMP", "high52": "52W High",
    "buying_zone": "Buying Zone", "fair_val": "Fair Val", "dcf": "DCF", "price_range": "Buy/Sell Price Range",
    "action": "Final Action", "trend": "Trend",
    "day_chg_pct": "Day Chg%", "return_1w": "1W Return %", "return_1m": "1M Return %", "return_3m": "3M Return %", "return_6m": "6M Return %", "pct_high": "Buy 20% Less",
    "pe": "PE", "eps": "EPS", "bv": "Book Value", "pb": "P/B",
    "div": "Div Yield%",
    "rsi": "RSI",
    "roe": "ROE%", "roa": "ROA%", "debt_eq": "Debt/Equity",
    "rev_growth": "Rev Growth%", "beta": "Beta",
    "strengths": "Strengths", "weaknesses": "Weaknesses",
    "quality": "Quality Score", "valuation": "Valuation Score", "timing": "Timing Score", "total": "Total Score",
    "vol_spike": "Vol Spike", "mcap": "Mkt Cap Cr",
    "news_summary":   "News Summary & Digest",
    "news_sentiment": "Sentiment & Score",
    "news_source":    "News Source",
    "valuation_assessment": "Valuation",
    "volatility_assessment": "Volatility",
}

LEGACY_GITHUB_DATA_COL_WIDTHS = {
    "row_num": 42, "symbol": 100, "sector": 75, "industry": 90, "archetype": 80,
    "econ_sens": 110, "inv_role": 110,
    "technical_setup": 110,
    "low52": 60, "cmp": 65, "high52": 60,
    "buying_zone": 115, "fair_val": 70, "dcf": 75, "price_range": 150,
    "action": 90, "trend": 90,
    "day_chg_pct": 55, "return_1w": 65, "return_1m": 65, "return_3m": 65, "return_6m": 65, "pct_high": 75,
    "pe": 45, "eps": 45, "bv": 55, "pb": 45,
    "div": 50,
    "rsi": 45,
    "roe": 50, "roa": 50, "debt_eq": 55,
    "rev_growth": 55, "beta": 45,
    "strengths": 200, "weaknesses": 200,
    "quality": 55, "valuation": 60, "timing": 55, "total": 55,
    "vol_spike": 55, "mcap": 70,
    "news_summary":   65,
    "news_sentiment": 55,
    "news_source":    80,
    "valuation_assessment": 540,
    "volatility_assessment": 540,
}

LEGACY_GROUP_DEFS = [
    ("row_num",      "mcap",                  "Group 1: Identity, Risk Profile & Size"),
    ("low52",        "pct_high",              "Group 2: Price Position (Where is it right now?)"),
    ("day_chg_pct",  "beta",                  "Group 3: Immediate Momentum & Risk (Short-term action)"),
    ("eps",          "dcf",                   "Group 4: Valuation (Is the price justified?)"),
    ("rev_growth",   "debt_eq",               "Group 5: Financial Health & Efficiency (Business quality)"),
    ("news_summary", "volatility_assessment", "Group 6: Sentiment, SWOT, Valuation & Volatility"),
    ("quality",      "total",                 "Group 7: Automated Scoring (System's composite ratings)"),
    ("buying_zone",  "action",                "Group 8: Final Decision (Actionable output - MUST be last)"),
]


def _resolve_rev_growth(sym, rev_gr, f):
    """Resolve comparable YoY Rev Growth % from direct fetch or cached rev_history/yf_rev_growth."""
    if rev_gr is not None:
        try:
            v = float(rev_gr)
            if not (math.isnan(v) or math.isinf(v)):
                return round(v, 2)
        except (TypeError, ValueError):
            pass

    rev_hist = (f or {}).get("rev_history") or {}
    if isinstance(rev_hist, dict) and len(rev_hist) >= 2:
        yr_vals = []
        for k, v in rev_hist.items():
            try:
                yr_vals.append((int(str(k)), float(v)))
            except (TypeError, ValueError):
                continue
        yr_vals.sort(key=lambda x: x[0], reverse=True)
        for i in range(len(yr_vals) - 1):
            y0, r0 = yr_vals[i]
            y1, r1 = yr_vals[i + 1]
            if (y0 - y1) == 1 and r1 > 0:
                return round(((r0 / r1) - 1.0) * 100.0, 2)

    yf_rg = (f or {}).get("yf_rev_growth")
    if yf_rg is not None:
        try:
            v = float(yf_rg)
            if not (math.isnan(v) or math.isinf(v)):
                return round(v, 2)
        except (TypeError, ValueError):
            pass

    return None


def clean_row(row):
    return [("" if isinstance(v, float) and (math.isnan(v) or math.isinf(v)) else v) for v in row]


def build_legacy_result_row(sym, cmp, f, tech, rev_gr, xirr_val="", news_data=None, benchmark_ctx=None, portfolio_ctx=None):
    """Build the legacy 46-column row used by Future Buy and non-GITHUB DATA consumers."""
    sector   = f.get("sector", "")
    industry = f.get("industry", "")
    high52   = f.get("high52")
    low52    = f.get("low52")
    mcap_cr  = f.get("mcap_cr")

    archetype = get_archetype(sym, sector, industry)
    econ_sens, inv_role = get_archetype_risk_profile(archetype)

    pct_high         = round((cmp - high52) / high52 * 100, 2) if high52 else ""
    pct_high_display = f"{pct_high}%" if pct_high != "" else ""
    mcap_fmt         = indian_cr(mcap_cr) if mcap_cr else ""

    rsi         = tech.get("rsi", "")
    sma200      = tech.get("sma200", "")
    vol_spike   = tech.get("vol_spike", "")
    trend       = tech.get("trend", "")
    cross       = tech.get("cross", "")
    day_chg_pct = tech.get("day_chg_pct", "")
    return_1w   = tech.get("return_1w", "")
    return_1m   = tech.get("return_1m", "")
    return_3m   = tech.get("return_3m", "")
    return_6m   = tech.get("return_6m", "")

    _nd = news_data or {}
    _bull = _nd.get("bullish_score", "")
    _bear = _nd.get("bearish_score", "")
    try:
        _bull = float(_bull) if _bull != "" else None
    except (TypeError, ValueError):
        _bull = None
    try:
        _bear = float(_bear) if _bear != "" else None
    except (TypeError, ValueError):
        _bear = None

    eff_rev_gr = _resolve_rev_growth(sym, rev_gr, f)

    metrics = {
        "roe":                f.get("roe"),
        "roa":                f.get("roa"),
        "roce":               f.get("roce"),
        "rev_growth":         eff_rev_gr,
        "debt_eq":            f.get("debt_eq"),
        "pe":                 f.get("pe"),
        "pb":                 f.get("pb"),
        "div":                f.get("div"),
        "rsi":                rsi if rsi != "" else None,
        "sma200":             sma200 if sma200 != "" else None,
        "cmp":                cmp,
        "vol_spike":          vol_spike if vol_spike != "" else None,
        "cross":              cross,
        "news_sentiment":     _nd.get("sentiment", ""),
        "news_bullish_score": _bull,
        "news_bearish_score": _bear,
    }

    q_sc, v_sc, t_sc, tot_sc, final_action, strengths, weaknesses = compute_unified_score(
        sym, archetype, metrics
    )

    buying_zone = calculate_buying_zone(q_sc, v_sc, tot_sc, metrics)

    price_range_metrics = dict(metrics)
    price_range_metrics["eps"] = f.get("eps")
    price_range_metrics["bv"]  = f.get("bv")
    price_range_metrics["cmp"] = cmp
    price_range, fair_val = calculate_price_range(archetype, price_range_metrics)

    strengths_str   = " | ".join(strengths)
    weaknesses_str  = " | ".join(weaknesses)
    technical_setup = classify_technical_setup(tech, cmp)

    C = LEGACY_GITHUB_DATA_COLS
    row = [""] * len(C)
    row[C["symbol"]]         = sym
    row[C["sector"]]         = sector
    row[C["industry"]]       = industry
    row[C["archetype"]]      = archetype
    row[C["econ_sens"]]      = econ_sens
    row[C["inv_role"]]       = inv_role
    row[C["technical_setup"]]= technical_setup
    row[C["low52"]]          = low52 or ""
    row[C["cmp"]]            = round(cmp, 2) if cmp else ""
    row[C["high52"]]         = high52 or ""
    row[C["buying_zone"]]    = buying_zone
    row[C["fair_val"]]       = fair_val
    dcf_res = calculate_dcf_value(
        sym, cmp, f=f, tech=tech, rev_gr=eff_rev_gr, archetype=archetype
    )
    row[C["dcf"]]            = dcf_res["dcf_display"]
    row[C["price_range"]]    = price_range
    row[C["action"]]         = final_action
    row[C["trend"]]          = trend
    row[C["day_chg_pct"]]    = day_chg_pct
    row[C["return_1w"]]      = return_1w
    row[C["return_1m"]]      = return_1m
    row[C["return_3m"]]      = return_3m
    row[C["return_6m"]]      = return_6m
    row[C["pct_high"]]       = pct_high_display
    row[C["pe"]]             = f.get("pe") or ""
    row[C["eps"]]            = f.get("eps") or ""
    row[C["bv"]]             = f.get("bv") or ""
    row[C["pb"]]             = f.get("pb") or ""
    row[C["div"]]            = f.get("div") or ""
    row[C["rsi"]]            = rsi
    row[C["roe"]]            = f.get("roe") or ""
    row[C["roa"]]            = f.get("roa") or ""
    row[C["debt_eq"]]        = f.get("debt_eq") if f.get("debt_eq") is not None else ""
    row[C["rev_growth"]]     = eff_rev_gr if eff_rev_gr is not None else "N/A"
    row[C["beta"]]           = tech.get("beta_nifty") if tech.get("beta_nifty") is not None else (f.get("beta") or "")
    row[C["strengths"]]      = strengths_str
    row[C["weaknesses"]]     = weaknesses_str
    row[C["quality"]]        = q_sc
    row[C["valuation"]]      = v_sc
    row[C["timing"]]         = t_sc
    row[C["total"]]          = tot_sc
    row[C["vol_spike"]]      = vol_spike
    row[C["mcap"]]           = mcap_fmt

    nd = news_data or {}
    digest = nd.get("digest", "") or ""
    reason = nd.get("reason", "") or ""
    if digest and reason and reason not in digest:
        summary_full = f"{digest} ({reason})"
    else:
        summary_full = digest or reason or ""

    sentiment = nd.get("sentiment", "") or ""
    bull_sc = nd.get("bullish_score")
    bear_sc = nd.get("bearish_score")
    if sentiment == "Bullish" and bull_sc is not None:
        sent_str = f"{sentiment} ({int(bull_sc)}/10)"
    elif sentiment == "Bearish" and bear_sc is not None:
        sent_str = f"{sentiment} ({int(bear_sc)}/10)"
    elif sentiment:
        sent_str = sentiment
    else:
        sent_str = ""

    row[C["news_summary"]]   = summary_full
    row[C["news_sentiment"]] = sent_str
    row[C["news_source"]]    = nd.get("source", "")

    val_text, vol_text, _ = evaluate_stock_framework(
        sym, cmp, f=f, tech=tech, rev_gr=eff_rev_gr, archetype=archetype,
        benchmark_ctx=benchmark_ctx, portfolio_ctx=portfolio_ctx,
    )
    row[C["valuation_assessment"]]  = val_text
    row[C["volatility_assessment"]] = vol_text

    return row, archetype, tot_sc, final_action
