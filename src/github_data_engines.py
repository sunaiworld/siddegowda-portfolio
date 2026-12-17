"""
GITHUB DATA Independent Decision Engines & Deterministic Calculations
=====================================================================
Implements two strictly independent decision engines for GITHUB DATA:
  1. Long-term Investment Engine (fundamental quality + fair value range)
  2. Swing Trading Engine (relative strength + DMAs + volume + RSI + base tightness)
Plus the Action synthesis layer (Research Now / Watch / Ignore / Avoid) and
verified data-quality fixes (Debt/Equity units, CAGR growth, cash-flow checks,
fair-value range without assuming DCF is always lower, and Risk-Reward).

All thresholds are centralized in GITHUB_DATA_THRESHOLDS for easy tuning.
This module affects ONLY GITHUB DATA and never alters Future Buy or other tabs.
"""

import logging
import math
import statistics

from dcf_engine import calculate_dcf_value
from valuation_volatility import (
    _SECTOR_ANCHORS,
    _assess_earnings_reliability,
    _compute_historical_pe_stats,
    _select_benchmark_pair,
)

log = logging.getLogger("portfolio")


# ══════════════════════════════════════════════
# CENTRALIZED CONFIGURABLE THRESHOLDS
# ══════════════════════════════════════════════
GITHUB_DATA_THRESHOLDS = {
    # Valuation classification based on Premium/Discount to Fair Value Mid %
    # (negative = discount / cheap; positive = premium / expensive)
    "valuation": {
        "attractive_max_prem_pct": -15.0,   # <= -15% discount -> Attractive
        "fair_max_prem_pct": 15.0,          # -15% < prem <= +15% -> Fair; > +15% -> Expensive
        "hist_pe_cap_multiplier": 1.35,     # cap historical median PE vs sector anchor
    },

    # Archetype-specific fundamental thresholds for Long-term Status & Quality Score
    # Each entry defines: min_roe, min_roa (optional), max_debt_eq (None if ignored),
    # strong_roe, strong_growth, min_quality_score
    "archetypes": {
        "FINANCIAL_BANK": {
            "display": "Bank (Financial)",
            "ignore_debt_eq": True,
            "ignore_cash_flow": True,
            "min_roe": 9.0,
            "strong_roe": 15.0,
            "min_roa": 0.80,
            "strong_roa": 1.50,
            "strong_growth": 12.0,
            "max_debt_eq": None,
            "min_quality_score": 50.0,
        },
        "FINANCIAL_NBFC": {
            "display": "NBFC (Financial)",
            "ignore_debt_eq": True,
            "ignore_cash_flow": True,
            "min_roe": 11.0,
            "strong_roe": 18.0,
            "min_roa": 1.20,
            "strong_roa": 2.50,
            "strong_growth": 15.0,
            "max_debt_eq": None,
            "min_quality_score": 50.0,
        },
        "FINANCIAL_INSURANCE": {
            "display": "Insurance (Financial)",
            "ignore_debt_eq": True,
            "ignore_cash_flow": True,
            "min_roe": 10.0,
            "strong_roe": 16.0,
            "min_roa": 0.30,
            "strong_roa": 1.50,
            "strong_growth": 12.0,
            "max_debt_eq": None,
            "min_quality_score": 50.0,
        },
        "FINANCIAL_CAPITAL_MARKETS": {
            "display": "Capital Markets (Financial)",
            "ignore_debt_eq": False,
            "ignore_cash_flow": False,
            "min_roe": 14.0,
            "strong_roe": 22.0,
            "min_roa": 5.0,
            "strong_roa": 12.0,
            "strong_growth": 15.0,
            "max_debt_eq": 1.5,
            "min_quality_score": 52.0,
        },
        "QUALITY_GROWTH": {
            "display": "Quality Growth",
            "ignore_debt_eq": False,
            "ignore_cash_flow": False,
            "min_roe": 12.0,
            "strong_roe": 20.0,
            "min_roa": 5.0,
            "strong_roa": 12.0,
            "strong_growth": 12.0,
            "max_debt_eq": 1.0,
            "min_quality_score": 50.0,
        },
        "CONSUMER_STAPLES": {
            "display": "Consumer Staples (Defensive)",
            "ignore_debt_eq": False,
            "ignore_cash_flow": False,
            "min_roe": 15.0,
            "strong_roe": 25.0,
            "min_roa": 6.0,
            "strong_roa": 14.0,
            "strong_growth": 8.0,
            "max_debt_eq": 0.8,
            "min_quality_score": 50.0,
        },
        "CONSUMER_DISCRETIONARY": {
            "display": "Consumer Disc. (Cyclical)",
            "ignore_debt_eq": False,
            "ignore_cash_flow": False,
            "min_roe": 12.0,
            "strong_roe": 18.0,
            "min_roa": 4.0,
            "strong_roa": 10.0,
            "strong_growth": 12.0,
            "max_debt_eq": 1.2,
            "min_quality_score": 50.0,
        },
        "INDUSTRIAL_CAPEX": {
            "display": "Industrial Capex (Cyclical)",
            "ignore_debt_eq": False,
            "ignore_cash_flow": False,
            "min_roe": 10.0,
            "strong_roe": 16.0,
            "min_roa": 3.5,
            "strong_roa": 8.0,
            "strong_growth": 12.0,
            "max_debt_eq": 1.5,
            "min_quality_score": 50.0,
        },
        "COMMODITY_CYCLICAL": {
            "display": "Commodity Cyclical",
            "ignore_debt_eq": False,
            "ignore_cash_flow": False,
            "min_roe": 10.0,
            "strong_roe": 18.0,
            "min_roa": 4.0,
            "strong_roa": 10.0,
            "strong_growth": 10.0,
            "max_debt_eq": 1.5,
            "min_quality_score": 50.0,
        },
        "ETF": {
            "display": "ETF (Index / Allocation)",
            "ignore_debt_eq": True,
            "ignore_cash_flow": True,
            "min_roe": None,
            "strong_roe": None,
            "min_roa": None,
            "strong_roa": None,
            "strong_growth": None,
            "max_debt_eq": None,
            "min_quality_score": None,
        },
        "DEFAULT": {
            "display": "General Equity",
            "ignore_debt_eq": False,
            "ignore_cash_flow": False,
            "min_roe": 10.0,
            "strong_roe": 18.0,
            "min_roa": 4.0,
            "strong_roa": 10.0,
            "strong_growth": 10.0,
            "max_debt_eq": 1.2,
            "min_quality_score": 50.0,
        },
    },

    # Deterioration triggers
    "deteriorating": {
        "pat_cagr_severe": -10.0,
        "earnings_yoy_severe": -10.0,
        "ni_drop_from_peak_ratio": 0.70,   # latest NI < 70% of 4Y peak with negative rev growth
        "min_roe_floor": 6.0,
        "min_bank_roa_floor": 0.60,
    },

    # Swing Trading Engine thresholds (all returns/RS in whole-number %)
    "swing": {
        "default_sl_pct": 0.07,
        "default_target_pct": 0.20,
        "min_rr_research": 2.0,
        "breakout_max_tightness_pct": 11.5,
        "breakout_min_52w_pct": -15.0,
        "breakout_min_vol_ratio": 1.10,
        "breakout_rsi_min": 45.0,
        "breakout_rsi_max": 72.0,
        "improving_min_rs_1m": 1.0,
        "improving_max_50dma_pct": 10.0,
        "improving_min_vol_ratio": 0.85,
        "improving_rsi_min": 45.0,
        "improving_rsi_max": 68.0,
        "strong_min_rs_1m": 2.0,
        "strong_min_rs_3m": 3.0,
        "strong_min_52w_pct": -12.0,
        "strong_rsi_min": 50.0,
        "strong_rsi_max": 78.0,
        "consolidation_max_50dma_abs_pct": 5.5,
        "consolidation_max_tightness_pct": 15.0,
        "overbought_rsi": 78.0,
    },
}


# ══════════════════════════════════════════════
# SAFE HELPERS & DATA NORMALIZATION
# ══════════════════════════════════════════════
def safe_float(v):
    if v is None or v == "" or v == "N/A":
        return None
    try:
        f = float(str(v).replace("%", "").replace(",", "").replace("₹", "").replace(" Cr", "").strip())
        if math.isnan(f) or math.isinf(f):
            return None
        return f
    except (TypeError, ValueError):
        return None


def get_archetype_display(archetype):
    rules = GITHUB_DATA_THRESHOLDS["archetypes"].get(archetype, GITHUB_DATA_THRESHOLDS["archetypes"]["DEFAULT"])
    return rules["display"]


def normalize_debt_equity(f, archetype):
    """
    Returns Debt/Equity as a clean multiple (e.g. 0.21 for 21%), or None ('N/A')
    for banks, NBFCs, and insurers where Debt/Equity is not meaningful.

    Fixes the legacy Yahoo Finance percentage-point unit bug (where 20.51% was
    misread as 20.51x Debt/Equity).
    """
    if archetype in ("FINANCIAL_BANK", "FINANCIAL_NBFC", "FINANCIAL_INSURANCE", "ETF"):
        return None

    f = f or {}
    # 1. Most reliable: direct balance sheet computation when available
    bs_debt = safe_float(f.get("bs_total_debt"))
    if bs_debt is None:
        bs_debt = safe_float(f.get("total_debt"))
    eq = safe_float(f.get("stockholders_equity"))
    if bs_debt is not None and eq is not None and eq > 0:
        return round(max(0.0, bs_debt) / eq, 2)

    # 2. Fallback to yfinance debt_eq (which Yahoo returns in percentage points)
    raw_de = safe_float(f.get("debt_eq"))
    if raw_de is None:
        return None

    # Yahoo Fundamentals Cache entries always carry _schema_v or shortName/sector;
    # Yahoo info['debtToEquity'] is expressed in percentage points (20.51 -> 0.21x).
    if f.get("_schema_v") is not None or f.get("shortName") is not None:
        return round(max(0.0, raw_de) / 100.0, 2)

    # Synthetic/unit-test dicts without Yahoo metadata: values > 5 are percentage points
    if raw_de > 5.0:
        return round(raw_de / 100.0, 2)
    return round(max(0.0, raw_de), 2)


def compute_cagr_from_history(hist_dict, max_span_years=3, fallback_yoy=None):
    """
    Computes multi-year CAGR % from an annual history dict ({'2023': v, ...}).
    Uses up to `max_span_years` (4 data points = 3Y CAGR). Falls back to
    single-period YoY or `fallback_yoy` only if multi-year history is absent.
    Returns float (whole-number %) or None.
    """
    if isinstance(hist_dict, dict) and len(hist_dict) >= 2:
        pts = []
        for k, v in hist_dict.items():
            try:
                yr = int(str(k))
                fv = safe_float(v)
                if fv is not None:
                    pts.append((yr, fv))
            except (TypeError, ValueError):
                continue
        pts.sort(key=lambda x: x[0])
        if len(pts) >= 2:
            # Prefer up to max_span_years span (e.g., 2023 -> 2026 = 3 years)
            end_yr, end_val = pts[-1]
            start_idx = max(0, len(pts) - 1 - max_span_years)
            start_yr, start_val = pts[start_idx]
            span = end_yr - start_yr
            if span >= 1 and start_val > 0 and end_val > 0:
                cagr = ((end_val / start_val) ** (1.0 / span) - 1.0) * 100.0
                return round(cagr, 2)
            # If latest or earliest turned negative, try direct 1Y drop/change if positive base
            if len(pts) >= 2 and pts[-2][1] > 0:
                yoy = ((end_val / pts[-2][1]) - 1.0) * 100.0
                return round(yoy, 2)

    fb = safe_float(fallback_yoy)
    if fb is not None:
        return round(fb, 2)
    return None


def evaluate_cash_flow(f, archetype):
    """
    Evaluates earnings-to-cash conversion and Free Cash Flow quality.
    Returns (status_label, is_healthy_bool_or_none).
    """
    if archetype == "ETF":
        return "N/A", None
    if archetype in ("FINANCIAL_BANK", "FINANCIAL_NBFC", "FINANCIAL_INSURANCE"):
        return "N/A (Financial)", None

    f = f or {}
    ocf_hist = f.get("ocf_history") or {}
    fcf_hist = f.get("fcf_history") or {}
    ni_hist = f.get("ni_history") or {}

    ocf_vals = [safe_float(v) for _, v in sorted(ocf_hist.items())] if isinstance(ocf_hist, dict) else []
    ocf_vals = [v for v in ocf_vals if v is not None]
    fcf_vals = [safe_float(v) for _, v in sorted(fcf_hist.items())] if isinstance(fcf_hist, dict) else []
    fcf_vals = [v for v in fcf_vals if v is not None]

    latest_ocf = ocf_vals[-1] if ocf_vals else safe_float(f.get("ocf"))
    latest_fcf = fcf_vals[-1] if fcf_vals else safe_float(f.get("fcf"))

    # Leveraged / working-capital brokerages in Capital Markets
    if archetype == "FINANCIAL_CAPITAL_MARKETS" and latest_ocf is not None and latest_ocf < 0:
        de = normalize_debt_equity(f, archetype)
        if de is not None and de > 0.5:
            return "N/A (Brokerage)", None

    if latest_ocf is None and latest_fcf is None:
        return "N/A", None

    # Compute CFO/PAT ratio when annual histories overlap
    cfo_pat_ratio = None
    if isinstance(ocf_hist, dict) and isinstance(ni_hist, dict):
        common_yrs = sorted(set(ocf_hist.keys()) & set(ni_hist.keys()))
        if common_yrs:
            sum_ocf = sum(safe_float(ocf_hist[y]) or 0.0 for y in common_yrs[-3:])
            sum_ni = sum(safe_float(ni_hist[y]) or 0.0 for y in common_yrs[-3:])
            if sum_ni > 0:
                cfo_pat_ratio = sum_ocf / sum_ni

    if latest_ocf is not None and latest_ocf <= 0:
        # Check if 1-year dip vs structural negative OCF
        pos_yrs = sum(1 for v in ocf_vals[-3:] if v > 0) if ocf_vals else 0
        if pos_yrs >= 2 and (cfo_pat_ratio is None or cfo_pat_ratio >= 0.6):
            return "Watch (1Y Neg CFO)", True
        return "Weak (Neg CFO)", False

    if cfo_pat_ratio is not None and cfo_pat_ratio < 0.50:
        return f"Weak (CFO/PAT {cfo_pat_ratio:.1f}x)", False

    if latest_fcf is not None and latest_fcf > 0:
        return "Pass (FCF+)", True

    if latest_ocf is not None and latest_ocf > 0:
        if cfo_pat_ratio is not None:
            return f"Pass (CFO {cfo_pat_ratio:.1f}x)", True
        return "Pass (CFO+)", True

    return "N/A", None


def compute_quality_score(f, archetype, rev_cagr, pat_cagr, debt_eq_ratio, cf_healthy):
    """
    Deterministic 0-100 Business Quality Score built on verified inputs.
    Scales proportionally over available metrics (returns None if <50% weight
    is available or if archetype is ETF). Never replaces missing metrics with 0.
    """
    if archetype == "ETF":
        return None

    f = f or {}
    rules = GITHUB_DATA_THRESHOLDS["archetypes"].get(archetype, GITHUB_DATA_THRESHOLDS["archetypes"]["DEFAULT"])
    roe = safe_float(f.get("roe"))
    roa = safe_float(f.get("roa"))

    earned = 0.0
    max_possible = 0.0

    # 1. Profitability (35 pts)
    if archetype == "FINANCIAL_BANK":
        if roa is not None:
            max_possible += 20.0
            if roa >= rules["strong_roa"]:
                earned += 20.0
            elif roa >= 1.15:
                earned += 14.0
            elif roa >= rules["min_roa"]:
                earned += 8.0
            elif roa >= 0.50:
                earned += 3.0
        if roe is not None:
            max_possible += 15.0
            if roe >= rules["strong_roe"]:
                earned += 15.0
            elif roe >= 12.0:
                earned += 11.0
            elif roe >= rules["min_roe"]:
                earned += 7.0
            elif roe >= 6.0:
                earned += 3.0
    else:
        roe_weight = 35.0 if roa is None else 25.0
        if roe is not None:
            max_possible += roe_weight
            s_roe = rules["strong_roe"]
            m_roe = rules["min_roe"]
            if roe >= s_roe:
                earned += roe_weight
            elif roe >= (s_roe + m_roe) / 2.0:
                earned += roe_weight * 0.75
            elif roe >= m_roe:
                earned += roe_weight * 0.50
            elif roe >= 6.0:
                earned += roe_weight * 0.20
        if roa is not None:
            max_possible += 10.0
            if roa >= rules["strong_roa"]:
                earned += 10.0
            elif roa >= (rules["strong_roa"] + rules["min_roa"]) / 2.0:
                earned += 7.0
            elif roa >= rules["min_roa"]:
                earned += 4.0

    # 2. Multi-year Growth Consistency (30 pts: 15 Rev + 15 PAT)
    sg = rules["strong_growth"]
    for g_val in (rev_cagr, pat_cagr):
        if g_val is not None:
            max_possible += 15.0
            if g_val >= sg:
                earned += 15.0
            elif g_val >= sg * 0.65:
                earned += 11.0
            elif g_val >= sg * 0.30:
                earned += 7.0
            elif g_val >= 0.0:
                earned += 3.0

    # 3. Balance Sheet & Cash Flow / Stability (35 pts)
    if not rules["ignore_debt_eq"] and debt_eq_ratio is not None:
        max_possible += 15.0
        max_de = rules["max_debt_eq"]
        if debt_eq_ratio <= 0.25:
            earned += 15.0
        elif debt_eq_ratio <= max_de * 0.6:
            earned += 11.0
        elif debt_eq_ratio <= max_de:
            earned += 6.0
        elif debt_eq_ratio <= max_de * 1.5:
            earned += 2.0

    if not rules["ignore_cash_flow"] and cf_healthy is not None:
        max_possible += 20.0
        if cf_healthy:
            # Distinguish FCF+ vs OCF+
            fcf = safe_float(f.get("fcf"))
            earned += 20.0 if (fcf is not None and fcf > 0) else 15.0
    elif rules["ignore_cash_flow"]:
        # For Banks/NBFCs/Insurance: use multi-year Net Income stability (20 pts)
        ni_hist = f.get("ni_history") or {}
        if isinstance(ni_hist, dict) and len(ni_hist) >= 2:
            max_possible += 20.0
            vals = [safe_float(v) for _, v in sorted(ni_hist.items())]
            vals = [v for v in vals if v is not None]
            if len(vals) >= 2:
                drops = sum(1 for i in range(1, len(vals)) if vals[i] < vals[i - 1] * 0.90)
                if drops == 0 and vals[-1] > vals[0]:
                    earned += 20.0
                elif drops == 0:
                    earned += 14.0
                elif drops == 1:
                    earned += 9.0

    if max_possible < 40.0:
        return None
    return int(round((earned / max_possible) * 100.0))


# ══════════════════════════════════════════════
# VALUATION RANGE & PREMIUM/DISCOUNT %
# ══════════════════════════════════════════════
def compute_multiple_fair_value(sym, cmp, f, tech, rev_cagr, archetype):
    """
    Transparent, conservative multiple-based fair value in INR per share.
    Uses archetype fair multiples blended with capped historical median PE
    (for non-lenders) or ROE-justified P/B + PE cross-check (for financials).
    Returns float or None.
    """
    if archetype == "ETF":
        return None
    cmp_v = safe_float(cmp)
    f = f or {}
    tech = tech or {}

    pe = safe_float(f.get("pe"))
    eps = safe_float(f.get("eps"))
    fwd_eps = safe_float(f.get("forward_eps"))
    bv = safe_float(f.get("bv"))
    pb = safe_float(f.get("pb"))
    roe = safe_float(f.get("roe"))
    roce = safe_float(f.get("roce"))
    roa = safe_float(f.get("roa"))
    debt_ratio = normalize_debt_equity(f, archetype)
    earnings_gr = safe_float(f.get("earnings_growth"))

    if (eps is None or eps <= 0) and pe and pe > 0 and cmp_v and cmp_v > 0:
        eps = round(cmp_v / pe, 2)
    if (bv is None or bv <= 0) and pb and pb > 0 and cmp_v and cmp_v > 0:
        bv = round(cmp_v / pb, 2)

    reliability, pat_cagr, _, fwd_trap = _assess_earnings_reliability(archetype, f, rev_cagr)
    _, hist_pe_med, _, _ = _compute_historical_pe_stats(
        f.get("ni_history"), f.get("shares_outstanding"), tech.get("fy_price_stats")
    )

    anchor_metric, sector_mult, _ = _SECTOR_ANCHORS.get(archetype, _SECTOR_ANCHORS["DEFAULT"])
    cap_mult = GITHUB_DATA_THRESHOLDS["valuation"]["hist_pe_cap_multiplier"]

    if anchor_metric == "pb" and bv and bv > 0:
        if roe is not None and roe > 0:
            roe_div = 7.5 if (roa is not None and roa >= 1.4) else 9.5
            roe_pb = max(0.8, min(3.5, roe / roe_div))
            fair_pb = 0.30 * sector_mult + 0.70 * roe_pb
        else:
            fair_pb = sector_mult
        if roa is not None and roa >= 1.5:
            fair_pb = max(fair_pb, 1.8)
        if reliability == "Low":
            fair_pb *= 0.85
        pb_intrinsic = fair_pb * bv

        fin_fair_pe = 19.0 if archetype == "FINANCIAL_BANK" else 21.0
        if hist_pe_med:
            fin_fair_pe = 0.5 * fin_fair_pe + 0.5 * min(hist_pe_med, fin_fair_pe * 1.25)
        if eps and eps > 0:
            if fwd_eps and fwd_eps > 0 and reliability in ("High", "Moderate") and not fwd_trap:
                e_base = 0.65 * eps + 0.35 * min(fwd_eps, eps * 1.20)
            else:
                e_base = eps
            pe_intrinsic = fin_fair_pe * e_base
            return round(0.45 * pb_intrinsic + 0.55 * pe_intrinsic, 2)
        return round(pb_intrinsic, 2)

    if eps and eps > 0:
        if hist_pe_med:
            base_pe = 0.50 * sector_mult + 0.50 * min(hist_pe_med, sector_mult * cap_mult)
        else:
            base_pe = sector_mult

        adj = 1.0
        growth_ref = max([g for g in (pat_cagr, earnings_gr, rev_cagr) if g is not None], default=0.0)
        if reliability == "High" and ((roe or 0) >= 18 or (roce or 0) >= 18) and growth_ref >= 15:
            adj += 0.15 if growth_ref >= 25 else 0.10
        elif reliability in ("High", "Moderate") and growth_ref >= 15 and (roe or 0) >= 15:
            adj += 0.08
        elif reliability == "Low":
            adj -= 0.15
        if debt_ratio is not None and debt_ratio > 1.5:
            adj -= 0.10

        fair_pe = max(6.0, base_pe * adj)
        if fwd_eps and fwd_eps > 0 and reliability in ("High", "Moderate") and not fwd_trap:
            e_base = 0.65 * eps + 0.35 * min(fwd_eps, eps * 1.20)
        else:
            e_base = eps
        return round(fair_pe * e_base, 2)

    return None


def compute_fair_value_range(sym, cmp, f, tech, rev_cagr, archetype):
    """
    Combines transparent multiple-based valuation and DCF valuation into a
    proper (Fair Value Low, Fair Value High, Premium/Discount %) range.
    Never assumes DCF must always be the lower valuation.
    """
    if archetype == "ETF":
        return None, None, None, None, None

    mult_fv = compute_multiple_fair_value(sym, cmp, f, tech, rev_cagr, archetype)
    dcf_res = calculate_dcf_value(sym, cmp, f=f, tech=tech, rev_gr=rev_cagr, archetype=archetype)
    dcf_fv = safe_float(dcf_res.get("dcf_price"))

    vals = [v for v in (mult_fv, dcf_fv) if v is not None and v > 0]
    if not vals:
        return None, None, None, mult_fv, dcf_fv

    fv_low = round(min(vals), 2)
    fv_high = round(max(vals), 2)
    fv_mid = (fv_low + fv_high) / 2.0

    cmp_v = safe_float(cmp)
    prem_disc_pct = None
    if cmp_v and cmp_v > 0 and fv_mid > 0:
        prem_disc_pct = round(((cmp_v - fv_mid) / fv_mid) * 100.0, 2)

    return fv_low, fv_high, prem_disc_pct, mult_fv, dcf_fv


# ══════════════════════════════════════════════
# RELATIVE STRENGTH & SWING RISK-REWARD
# ══════════════════════════════════════════════
def compute_relative_strength(sym, archetype, f, tech, benchmark_ctx):
    """
    Computes numeric Relative Strength (Stock Return - Index Return, in % pts):
      - RS vs Nifty 50 (1M)
      - RS vs Nifty 50 (3M)
      - RS vs Sector Index (1M)
    Returns (rs_nifty_1m, rs_nifty_3m, rs_sector_1m). Missing inputs -> None.
    """
    tech = tech or {}
    bctx = benchmark_ctx or {}

    r1m = safe_float(tech.get("return_1m"))
    r3m = safe_float(tech.get("return_3m"))

    n50 = bctx.get("NIFTY50") or {}
    n50_1m = safe_float(n50.get("ret_1m"))
    n50_3m = safe_float(n50.get("ret_3m"))

    rs_nifty_1m = round(r1m - n50_1m, 2) if (r1m is not None and n50_1m is not None) else None
    rs_nifty_3m = round(r3m - n50_3m, 2) if (r3m is not None and n50_3m is not None) else None

    rs_sector_1m = None
    if archetype != "ETF" and r1m is not None:
        _, (_, sec_snap) = _select_benchmark_pair(sym, archetype, f or {}, bctx)
        sec_1m = safe_float((sec_snap or {}).get("ret_1m"))
        if sec_1m is not None:
            rs_sector_1m = round(r1m - sec_1m, 2)

    return rs_nifty_1m, rs_nifty_3m, rs_sector_1m


def compute_swing_levels_and_rr(cmp, tech, sl_pct=None, target_pct=None):
    """
    Computes meaningful swing Entry, Stop-Loss, Target, and Risk-Reward Ratio
    anchored to the user's ~7% SL and ~20% Target references plus structural
    support/resistance levels.
    Returns (rr_ratio, levels_str, entry, stop_loss, target).
    """
    cmp_v = safe_float(cmp)
    if not cmp_v or cmp_v <= 0:
        return None, "N/A", None, None, None

    sw = GITHUB_DATA_THRESHOLDS["swing"]
    sl_p = sl_pct if sl_pct is not None else sw["default_sl_pct"]
    tgt_p = target_pct if target_pct is not None else sw["default_target_pct"]

    tech = tech or {}
    supp = safe_float(tech.get("support_zone"))
    res = safe_float(tech.get("resistance_zone"))
    pct_52h = safe_float(tech.get("pct_from_52w_high"))
    pct_200 = safe_float(tech.get("pct_above_200dma"))

    entry = round(cmp_v, 2)
    default_sl = cmp_v * (1.0 - sl_p)
    # Use structural support just below it if within [3.5%, 7.5%] risk
    if supp and (cmp_v * 0.925) <= supp <= (cmp_v * 0.965):
        stop_loss = round(supp * 0.995, 2)
    else:
        stop_loss = round(default_sl, 2)

    default_tgt = cmp_v * (1.0 + tgt_p)
    # If stock is below 200DMA or capped by nearby major resistance (5%..19% overhead), respect resistance
    if (pct_200 is not None and pct_200 < 0) and res and (cmp_v * 1.05) <= res < default_tgt:
        target = round(res, 2)
    elif (pct_52h is not None and pct_52h < -18.0) and res and (cmp_v * 1.08) <= res < default_tgt:
        target = round(res, 2)
    else:
        target = round(default_tgt, 2)

    risk = entry - stop_loss
    reward = target - entry
    rr_ratio = round(reward / risk, 2) if (risk > 0 and reward > 0) else None

    def _p(x):
        return f"₹{x:,.0f}" if x >= 100 else f"₹{x:,.2f}"

    levels_str = f"E {_p(entry)} | SL {_p(stop_loss)} | T {_p(target)}"
    return rr_ratio, levels_str, entry, stop_loss, target


# ══════════════════════════════════════════════
# INDEPENDENT ENGINE 1: LONG-TERM STATUS
# ══════════════════════════════════════════════
def evaluate_long_term_status(
    sym, cmp, f, archetype, quality_score, roe, roa,
    rev_cagr, pat_cagr, debt_eq_ratio, cf_healthy, prem_disc_pct
):
    """
    Independent Long-term Investment Engine.
    Strictly returns one of:
      - 'Strong + Attractive'
      - 'Strong + Fair'
      - 'Strong + Expensive'
      - 'Weak'
      - 'Deteriorating'
      - 'N/A' (for ETFs or missing fundamentals)
    Never uses Swing/Technical momentum signals.
    """
    if archetype == "ETF":
        return "N/A", "Index / asset-allocation ETF"

    f = f or {}
    rules = GITHUB_DATA_THRESHOLDS["archetypes"].get(archetype, GITHUB_DATA_THRESHOLDS["archetypes"]["DEFAULT"])
    det = GITHUB_DATA_THRESHOLDS["deteriorating"]
    val_cfg = GITHUB_DATA_THRESHOLDS["valuation"]

    earnings_gr = safe_float(f.get("earnings_growth"))
    yf_rev_gr = safe_float(f.get("yf_rev_growth"))
    ni_hist = f.get("ni_history") or {}

    if roe is None and roa is None and quality_score is None:
        return "N/A", "Insufficient fundamental data"

    # 1. Deteriorating check (highest priority)
    ni_vals = [safe_float(v) for _, v in sorted(ni_hist.items())] if isinstance(ni_hist, dict) else []
    ni_vals = [v for v in ni_vals if v is not None]
    peak_drop = bool(
        len(ni_vals) >= 3 and max(ni_vals) > 0
        and ni_vals[-1] < max(ni_vals) * det["ni_drop_from_peak_ratio"]
        and ((rev_cagr is not None and rev_cagr < 0) or (yf_rev_gr is not None and yf_rev_gr < -5.0))
    )
    severe_pat_drop = bool(
        pat_cagr is not None and pat_cagr <= det["pat_cagr_severe"]
        and ((earnings_gr is not None and earnings_gr <= det["earnings_yoy_severe"]) or (len(ni_vals) >= 2 and ni_vals[-1] < ni_vals[-2]))
    )
    # Also catch severe multi-year earnings collapse even if YoY bounces off a low base
    multi_yr_collapse = bool(
        pat_cagr is not None and pat_cagr <= -20.0
        and (roe is not None and roe < 10.0)
    )
    neg_cf_with_drop = bool(
        not rules["ignore_cash_flow"] and cf_healthy is False
        and ((earnings_gr is not None and earnings_gr < 0) or (pat_cagr is not None and pat_cagr < 0))
    )
    floor_breach = bool(
        (roe is not None and roe < det["min_roe_floor"] and (earnings_gr is None or earnings_gr < 0))
        or (archetype == "FINANCIAL_BANK" and roa is not None and roa < det["min_bank_roa_floor"])
    )

    if severe_pat_drop or multi_yr_collapse or peak_drop or neg_cf_with_drop or floor_breach:
        return "Deteriorating", "Declining profits/cash flow or sub-floor profitability"

    # 2. Weak business check
    weak_reasons = []
    if quality_score is not None and quality_score < rules["min_quality_score"]:
        weak_reasons.append(f"Quality {quality_score}/100")
    if roe is not None and rules["min_roe"] is not None and roe < rules["min_roe"]:
        weak_reasons.append(f"ROE {roe:.1f}%")
    if archetype in ("FINANCIAL_BANK", "FINANCIAL_NBFC") and roa is not None and rules["min_roa"] is not None and roa < rules["min_roa"]:
        weak_reasons.append(f"ROA {roa:.2f}%")
    if not rules["ignore_debt_eq"] and debt_eq_ratio is not None and rules["max_debt_eq"] is not None and debt_eq_ratio > rules["max_debt_eq"]:
        weak_reasons.append(f"Debt/Eq {debt_eq_ratio:.2f}x")
    if not rules["ignore_cash_flow"] and cf_healthy is False:
        weak_reasons.append("Weak CFO")

    if weak_reasons:
        return "Weak", "; ".join(weak_reasons)

    # 3. Strong business -> Valuation tier from Premium/Discount %
    if prem_disc_pct is not None:
        if prem_disc_pct <= val_cfg["attractive_max_prem_pct"]:
            return "Strong + Attractive", f"{prem_disc_pct:+.1f}% vs fair value"
        elif prem_disc_pct <= val_cfg["fair_max_prem_pct"]:
            return "Strong + Fair", f"{prem_disc_pct:+.1f}% vs fair value"
        else:
            return "Strong + Expensive", f"{prem_disc_pct:+.1f}% vs fair value"

    # Fallback if fair value range unavailable: conservative PE check
    pe = safe_float(f.get("pe"))
    if pe is not None and pe > 0:
        anchor_m, anchor_v, _ = _SECTOR_ANCHORS.get(archetype, _SECTOR_ANCHORS["DEFAULT"])
        if anchor_m == "pe":
            if pe <= anchor_v * 0.85:
                return "Strong + Attractive", f"PE {pe:.1f}x vs sector {anchor_v:.0f}x"
            elif pe <= anchor_v * 1.15:
                return "Strong + Fair", f"PE {pe:.1f}x vs sector {anchor_v:.0f}x"
            return "Strong + Expensive", f"PE {pe:.1f}x vs sector {anchor_v:.0f}x"

    return "Strong + Fair", "Strong fundamentals; fair value range N/A"


# ══════════════════════════════════════════════
# INDEPENDENT ENGINE 2: SWING TRADING STATUS
# ══════════════════════════════════════════════
def evaluate_swing_status(sym, cmp, tech, rs_nifty_1m, rs_nifty_3m, rs_sector_1m):
    """
    Independent Swing Trading Engine (pure price/volume/RS/MA/RSI).
    Never uses fundamental quality or valuation.
    Returns one of the exact 7 statuses:
      - 'Strong Momentum'
      - 'Improving Momentum'
      - 'Potential Breakout'
      - 'Consolidation'
      - 'Weakening Momentum'
      - 'Downtrend'
      - 'No Clear Opportunity'
    """
    cmp_v = safe_float(cmp)
    tech = tech or {}
    sw = GITHUB_DATA_THRESHOLDS["swing"]

    pct_50 = safe_float(tech.get("pct_above_50dma"))
    pct_200 = safe_float(tech.get("pct_above_200dma"))
    pct_52h = safe_float(tech.get("pct_from_52w_high"))
    ret_1w = safe_float(tech.get("return_1w"))
    ret_1m = safe_float(tech.get("return_1m"))
    rsi = safe_float(tech.get("rsi"))
    vr = safe_float(tech.get("vol_ratio_5d_50d"))
    bt = safe_float(tech.get("base_tightness_pct"))
    prev_20d_high = safe_float(tech.get("prev_20d_high"))
    sma50_slope = tech.get("sma50_slope_positive")

    if not cmp_v or pct_50 is None or rsi is None:
        return "No Clear Opportunity", "Insufficient technical history"

    # 1. Downtrend: price below both key DMAs or below 200DMA with negative RS
    if pct_200 is not None and pct_200 < 0 and pct_50 < 0:
        return "Downtrend", f"Below 50DMA ({pct_50:+.1f}%) & 200DMA ({pct_200:+.1f}%)"
    if pct_200 is not None and pct_200 < -2.0 and (rs_nifty_1m is not None and rs_nifty_1m < -3.0) and (rs_nifty_3m is not None and rs_nifty_3m < -5.0):
        return "Downtrend", f"Below 200DMA & lagging Nifty ({rs_nifty_1m:+.1f}%)"

    # 2. Weakening Momentum: rolling over below 50DMA, heavy distribution, or blow-off exhaustion
    if rsi >= sw["overbought_rsi"] and (ret_1w is not None and ret_1w < 0):
        return "Weakening Momentum", f"Overbought reversal (RSI {rsi:.0f})"
    if pct_50 < -1.5 and (rs_nifty_1m is not None and rs_nifty_1m < 0):
        return "Weakening Momentum", f"Below 50DMA ({pct_50:+.1f}%) & negative 1M RS"
    if (ret_1w is not None and ret_1w <= -3.5) and (vr is not None and vr >= 1.20) and (rs_nifty_1m is not None and rs_nifty_1m < 0):
        return "Weakening Momentum", f"High-volume pullback ({ret_1w:+.1f}% 1W)"

    # 3. Potential Breakout: tight base near highs / 20D high breakout with volume support
    above_or_near_200 = (pct_200 is None or pct_200 >= -2.0)
    near_or_above_50 = (pct_50 >= -2.0)
    near_52w_high = (pct_52h is not None and pct_52h >= sw["breakout_min_52w_pct"])
    tight_base = (bt is not None and bt <= sw["breakout_max_tightness_pct"])
    near_20d_breakout = (prev_20d_high is not None and cmp_v >= prev_20d_high * 0.985)
    vol_ok = (vr is None or vr >= sw["breakout_min_vol_ratio"])
    rs_pos = (rs_nifty_1m is None or rs_nifty_1m > 0)

    if (
        above_or_near_200
        and near_or_above_50
        and near_52w_high
        and tight_base
        and near_20d_breakout
        and vol_ok
        and rs_pos
        and sw["breakout_rsi_min"] <= rsi <= sw["breakout_rsi_max"]
    ):
        return "Potential Breakout", f"Tight {bt:.1f}% base near 20D/52W high"

    # 4. Improving Momentum: early strength turn above 50DMA + positive 1M RS + constructive volume
    if (
        0.0 < pct_50 <= sw["improving_max_50dma_pct"]
        and (rs_nifty_1m is not None and rs_nifty_1m >= sw["improving_min_rs_1m"])
        and ((ret_1w is not None and ret_1w > 0) or (ret_1m is not None and ret_1m > 2.0))
        and (vr is None or vr >= sw["improving_min_vol_ratio"])
        and sw["improving_rsi_min"] <= rsi <= sw["improving_rsi_max"]
        and (pct_200 is None or pct_200 >= -5.0 or sma50_slope is True)
    ):
        return "Improving Momentum", f"Above 50DMA ({pct_50:+.1f}%), RS1M {rs_nifty_1m:+.1f}%"

    # 5. Strong Momentum: established leader above both DMAs with 1M & 3M outperformance
    if (
        pct_50 > 0
        and (pct_200 is None or pct_200 > 0)
        and (rs_nifty_1m is not None and rs_nifty_1m >= sw["strong_min_rs_1m"])
        and (rs_nifty_3m is not None and rs_nifty_3m >= sw["strong_min_rs_3m"])
        and (pct_52h is None or pct_52h >= sw["strong_min_52w_pct"])
        and sw["strong_rsi_min"] <= rsi <= sw["strong_rsi_max"]
    ):
        return "Strong Momentum", f"RS1M {rs_nifty_1m:+.1f}%, RS3M {rs_nifty_3m:+.1f}%"

    # 6. Consolidation: sideways base holding near/above 50DMA/200DMA without breaking down
    if (
        (pct_200 is None or pct_200 >= -5.0)
        and abs(pct_50) <= sw["consolidation_max_50dma_abs_pct"]
        and 38.0 <= rsi <= 62.0
        and (bt is None or bt <= sw["consolidation_max_tightness_pct"])
    ):
        return "Consolidation", f"Sideways near 50DMA ({pct_50:+.1f}%), RSI {rsi:.0f}"

    return "No Clear Opportunity", "Mixed trend / no clean setup"


# ══════════════════════════════════════════════
# ACTION ENGINE & CONCISE RESEARCH FLAGS
# ══════════════════════════════════════════════
def extract_news_flag(news_data):
    """
    Replaces noisy article-title dumps with a concise event flag only when
    meaningful bullish/bearish keywords fire. Returns 'None' otherwise.
    """
    nd = news_data or {}
    sentiment = str(nd.get("sentiment", "") or "").strip()
    reason = str(nd.get("reason", "") or "").strip()
    bull = safe_float(nd.get("bullish_score")) or 0.0
    bear = safe_float(nd.get("bearish_score")) or 0.0

    if bear >= 2.0 or (sentiment == "Bearish" and bear >= 1.0):
        # Extract the bearish keywords fragment if present
        detail = reason.split("bearish signals:")[-1].split(";")[0].strip() if "bearish signals:" in reason else "bearish news"
        return f"Bearish: {detail[:40]}"
    if bull >= 2.0 or (sentiment == "Bullish" and bull >= 2.0):
        detail = reason.split("bullish signals:")[-1].split(";")[0].strip() if "bullish signals:" in reason else "bullish news"
        return f"Bullish: {detail[:40]}"
    return "None"


def derive_main_risk(
    archetype, roe, roa, rev_cagr, pat_cagr, debt_eq_ratio,
    cf_healthy, prem_disc_pct, tech, news_flag
):
    """Returns a single concise primary risk (replaces verbose Weaknesses list)."""
    if archetype == "ETF":
        pct_200 = safe_float((tech or {}).get("pct_above_200dma"))
        if pct_200 is not None and pct_200 < 0:
            return f"Below 200DMA ({pct_200:+.1f}%)"
        return "Market/index tracking risk"

    risks = []
    if news_flag and news_flag.startswith("Bearish"):
        risks.append(news_flag)
    if pat_cagr is not None and pat_cagr < -10.0:
        risks.append(f"PAT shrinking ({pat_cagr:+.1f}% CAGR)")
    elif rev_cagr is not None and rev_cagr < 3.0:
        risks.append(f"Slow growth ({rev_cagr:+.1f}% rev CAGR)")

    if archetype not in ("FINANCIAL_BANK", "FINANCIAL_NBFC", "FINANCIAL_INSURANCE"):
        if cf_healthy is False:
            risks.append("Weak cash flow conversion")
        if debt_eq_ratio is not None and debt_eq_ratio > 1.2:
            risks.append(f"Elevated debt ({debt_eq_ratio:.2f}x)")

    rules = GITHUB_DATA_THRESHOLDS["archetypes"].get(archetype, GITHUB_DATA_THRESHOLDS["archetypes"]["DEFAULT"])
    if roe is not None and rules["min_roe"] is not None and roe < rules["min_roe"]:
        risks.append(f"Low ROE ({roe:.1f}%)")
    if archetype == "FINANCIAL_BANK" and roa is not None and rules["min_roa"] is not None and roa < rules["min_roa"]:
        risks.append(f"Low ROA ({roa:.2f}%)")

    if prem_disc_pct is not None and prem_disc_pct > 35.0:
        risks.append(f"Rich valuation ({prem_disc_pct:+.0f}% prem)")

    rsi = safe_float((tech or {}).get("rsi"))
    pct_200 = safe_float((tech or {}).get("pct_above_200dma"))
    if rsi is not None and rsi >= 75.0:
        risks.append(f"Overbought (RSI {rsi:.0f})")
    elif pct_200 is not None and pct_200 < -5.0:
        risks.append(f"Below 200DMA ({pct_200:+.1f}%)")

    return "; ".join(risks[:2]) if risks else "No major red flags"


def evaluate_action(
    archetype, lt_status, swing_status, risk_reward, rsi,
    news_flag, rs_nifty_1m, prem_disc_pct
):
    """
    Synthesizes independent Long-term Status and Swing Status into a
    4-tier attention prompt:
      - 'Research Now'
      - 'Watch'
      - 'Ignore'
      - 'Avoid'
    plus a concise <= 10-word Action Reason.
    Business quality never overrides a Downtrend; momentum never upgrades
    a Weak/Deteriorating business into a long-term hold.
    """
    rr_ok = (risk_reward is None or risk_reward >= GITHUB_DATA_THRESHOLDS["swing"]["min_rr_research"])
    rsi_not_extended = (rsi is None or rsi <= 72.0)
    bearish_news = bool(news_flag and news_flag.startswith("Bearish"))

    # ETFs: decision driven by trend/momentum
    if archetype == "ETF":
        if swing_status in ("Potential Breakout", "Improving Momentum"):
            return "Research Now", f"ETF {swing_status.lower()}"
        if swing_status in ("Strong Momentum", "Consolidation"):
            return "Watch", f"ETF in {swing_status.lower()}"
        return "Ignore", f"ETF {swing_status.lower()}"

    # Deteriorating fundamentals
    if lt_status == "Deteriorating":
        if swing_status in ("Strong Momentum", "Potential Breakout", "Improving Momentum") and rr_ok:
            return "Watch", f"Swing {swing_status.lower()} only; deteriorating fundamentals"
        return "Avoid", "Deteriorating fundamentals; stay clear"

    # Weak fundamentals
    if lt_status == "Weak":
        if swing_status in ("Potential Breakout", "Improving Momentum") and rr_ok and rsi_not_extended and not bearish_news:
            return "Watch", f"Swing {swing_status.lower()} setup; weak fundamentals"
        if swing_status in ("Downtrend", "Weakening Momentum", "No Clear Opportunity"):
            return "Avoid", "Weak fundamentals and weak price trend"
        return "Ignore", "Weak fundamentals; no high-conviction edge"

    # Strong + Attractive
    if lt_status == "Strong + Attractive":
        if swing_status == "Downtrend":
            return "Watch", "Attractive value; wait for downtrend reversal"
        if swing_status == "Weakening Momentum":
            return "Watch", "Attractive value; wait for momentum to stabilize"
        if bearish_news:
            return "Watch", "Attractive value; check bearish news flag"
        return "Research Now", f"Strong + attractive ({swing_status.lower()})"

    # Strong + Fair
    if lt_status == "Strong + Fair":
        if swing_status in ("Potential Breakout", "Improving Momentum") and rr_ok and rsi_not_extended:
            return "Research Now", f"Strong + fair with {swing_status.lower()}"
        if swing_status == "Strong Momentum" and rr_ok and rsi_not_extended:
            return "Research Now", "Quality leader in strong momentum"
        if swing_status == "Strong Momentum" and not rsi_not_extended:
            return "Watch", "Strong + fair; extended RSI, watch pullback"
        if swing_status in ("Consolidation", "Weakening Momentum"):
            return "Watch", "Strong + fair; wait for momentum turn"
        if swing_status == "Downtrend":
            return "Ignore", "Fair value in downtrend; wait for base"
        return "Watch", "Strong + fair; monitor for setup"

    # Strong + Expensive
    if lt_status == "Strong + Expensive":
        if swing_status in ("Potential Breakout", "Improving Momentum") and rr_ok and rsi_not_extended:
            return "Research Now", f"Swing {swing_status.lower()} (expensive for LT)"
        if swing_status in ("Strong Momentum", "Consolidation"):
            return "Watch", "Quality business but expensive; watch dips"
        return "Ignore", "Expensive valuation and weak trend"

    # Fallback when LT status is N/A
    if swing_status in ("Potential Breakout", "Improving Momentum") and rr_ok and rsi_not_extended:
        return "Research Now", f"{swing_status}; fundamentals N/A"
    if swing_status in ("Strong Momentum", "Consolidation"):
        return "Watch", f"{swing_status}; fundamentals N/A"
    return "Ignore", "Insufficient data / no clear setup"
