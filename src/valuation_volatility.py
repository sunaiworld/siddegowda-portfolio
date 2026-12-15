"""
Valuation & Volatility Assessment Engine
======================================
Implements Akshat Shrivastava's Valuation & Volatility framework for Indian
(NSE/BSE) and US equities without fabricating missing estimates or relying on
generic commentary.

Outputs two concise, stock-specific assessments per symbol:
1. Valuation  — compares CMP against an analytical intrinsic-value estimate,
                trailing P/E, 3rd-party forward P/E (with earnings-reliability
                and forward-PE-trap checks), multi-year historical P/E range,
                sector multiples, ROE/ROA/ROCE, and cash-flow quality.
2. Volatility — evaluates 52-week-high drawdown, 20D/1Y realized volatility,
                domestic Beta vs Nifty 50 (or S&P 500 for US stocks), broader
                market (Nifty 500) & sector index moves (broad/sector vs
                stock-specific), support/resistance levels, fundamental
                integrity, and staggered-buying / portfolio-sizing guidance.
"""

import logging
import math

log = logging.getLogger("portfolio")

# ══════════════════════════════════════════════
# CANONICAL ASSESSMENT LABELS
# ══════════════════════════════════════════════
VALUATION_LABELS = (
    "Deeply Undervalued",
    "Undervalued",
    "Fairly Valued",
    "Overvalued",
    "Extremely Overvalued",
    "Cannot Determine",
)

VOLATILITY_LABELS = (
    "Low Volatility",
    "Moderate Volatility",
    "High Volatility",
    "Extreme Volatility",
    "Cannot Determine",
)

# Conservative sector fair-multiple anchors: (metric_type, base_multiple, label)
_SECTOR_ANCHORS = {
    "QUALITY_GROWTH":            ("pe", 25.0, "Quality Growth"),
    "CONSUMER_STAPLES":          ("pe", 35.0, "Consumer Staples"),
    "CONSUMER_DISCRETIONARY":    ("pe", 22.0, "Consumer Disc."),
    "INDUSTRIAL_CAPEX":          ("pe", 20.0, "Industrial/Capex"),
    "COMMODITY_CYCLICAL":        ("pe", 10.0, "Cyclical"),
    "FINANCIAL_BANK":            ("pb",  1.6, "Banking"),
    "FINANCIAL_NBFC":            ("pb",  1.8, "NBFC"),
    "FINANCIAL_INSURANCE":       ("pb",  2.2, "Insurance"),
    "FINANCIAL_CAPITAL_MARKETS": ("pe", 22.0, "Capital Markets"),
    "DEFAULT":                   ("pe", 20.0, "Broad Market"),
}

_ASSET_FINANCIAL_ARCHETYPES = {"FINANCIAL_BANK", "FINANCIAL_NBFC", "FINANCIAL_INSURANCE"}

_KNOWN_ETF_SYMBOLS = {
    "NIFTYBEES", "BANKBEES", "ITBEES", "GOLDBEES", "SILVERBEES", "JUNIORBEES",
    "CPSEETF", "ICICIB22", "SETFNIF50", "MON100", "MOM100", "HDFCMOMENT",
    "HDFCSML250", "MAHKTECH", "IT",
}


def _safe_float(v):
    if v is None or v == "":
        return None
    try:
        f = float(v)
        if math.isnan(f) or math.isinf(f):
            return None
        return f
    except (TypeError, ValueError):
        return None


def _clamp(v, lo, hi):
    return max(lo, min(hi, v))


def _fmt_price(val, currency="INR"):
    v = _safe_float(val)
    if v is None or v <= 0:
        return ""
    sym = "$" if str(currency).upper() == "USD" else "₹"
    if v >= 100:
        return f"{sym}{v:,.0f}"
    return f"{sym}{v:,.2f}"


def _normalize_debt_eq_ratio(debt_eq_raw):
    """
    Yahoo Finance's info['debtToEquity'] is expressed in percentage points
    (e.g. 20.5 means 0.205x debt-to-equity), while some internal callers pass
    ratios (e.g. 0.4). Values > 5 are treated as percentage points and divided
    by 100 when presenting as a ratio; note that extreme >500% leverage still
    registers > 5x after conversion.
    """
    d = _safe_float(debt_eq_raw)
    if d is None:
        return None
    if d > 5.0:
        return round(d / 100.0, 2)
    return round(d, 2)


def _compute_historical_pe_stats(ni_history, shares_outstanding, fy_price_stats):
    """
    Computes verifiable multi-year historical P/E statistics from actual
    annual Net Income (tk.financials), sharesOutstanding, and split-adjusted
    FY median/min/max prices. Returns (hist_pe_min, hist_pe_median, hist_pe_max, years_used).
    """
    shares = _safe_float(shares_outstanding)
    if not shares or shares <= 0 or not isinstance(ni_history, dict) or not isinstance(fy_price_stats, dict):
        return None, None, None, 0

    medians, mins, maxs = [], [], []
    for yr_key, ni_val in ni_history.items():
        yr_str = str(yr_key)
        ni = _safe_float(ni_val)
        p_stats = fy_price_stats.get(yr_str) or fy_price_stats.get(int(yr_str) if yr_str.isdigit() else yr_str)
        if not ni or ni <= 0 or not isinstance(p_stats, dict):
            continue
        eps_yr = ni / shares
        if eps_yr <= 0:
            continue
        p_med = _safe_float(p_stats.get("median"))
        p_min = _safe_float(p_stats.get("min"))
        p_max = _safe_float(p_stats.get("max"))
        if p_med and p_med > 0:
            pe_med = p_med / eps_yr
            # Filter obvious one-off near-zero EPS distortion spikes (>200x)
            if 1.0 <= pe_med <= 200.0:
                medians.append(pe_med)
                if p_min and p_min > 0:
                    mins.append(max(1.0, p_min / eps_yr))
                if p_max and p_max > 0:
                    maxs.append(min(250.0, p_max / eps_yr))

    if len(medians) < 2:
        return None, None, None, len(medians)

    medians_sorted = sorted(medians)
    mid = len(medians_sorted) // 2
    if len(medians_sorted) % 2 == 1:
        pe_med_val = medians_sorted[mid]
    else:
        pe_med_val = (medians_sorted[mid - 1] + medians_sorted[mid]) / 2.0

    return (
        round(min(mins), 1) if mins else None,
        round(pe_med_val, 1),
        round(max(maxs), 1) if maxs else None,
        len(medians),
    )


def _assess_earnings_reliability(archetype, f, rev_gr):
    """
    Evaluates earnings quality, cash-flow backing, and forward-estimate
    credibility (Akshat's forward-P/E trap detector).
    Returns (reliability_tier, pat_cagr_pct, notes_list, fwd_trap_flag).
    """
    ni_hist = f.get("ni_history") or {}
    rev_hist = f.get("rev_history") or {}
    earnings_gr = _safe_float(f.get("earnings_growth"))
    eff_rev_gr = _safe_float(rev_gr)
    if eff_rev_gr is None:
        eff_rev_gr = _safe_float(f.get("yf_rev_growth"))

    pe = _safe_float(f.get("pe"))
    fwd_pe = _safe_float(f.get("forward_pe"))
    ocf = _safe_float(f.get("ocf"))
    fcf = _safe_float(f.get("fcf"))
    roa = _safe_float(f.get("roa"))
    roe = _safe_float(f.get("roe"))
    analyst_cnt = _safe_float(f.get("analyst_count"))

    notes = []
    score = 0  # positive -> reliable, negative -> unreliable

    # 1. Multi-year Net Income stability & CAGR
    pat_cagr = None
    pat_drops = 0
    if isinstance(ni_hist, dict) and len(ni_hist) >= 2:
        ordered = sorted(
            ((str(k), _safe_float(v)) for k, v in ni_hist.items() if _safe_float(v) is not None),
            key=lambda x: x[0],
        )
        vals = [v for _, v in ordered]
        if len(vals) >= 2:
            for i in range(1, len(vals)):
                if vals[i] < vals[i - 1] * 0.95:
                    pat_drops += 1
            if vals[0] > 0 and vals[-1] > 0 and len(vals) >= 3:
                years = len(vals) - 1
                pat_cagr = round(((vals[-1] / vals[0]) ** (1.0 / years) - 1.0) * 100.0, 1)
            if pat_drops == 0 and vals[-1] > vals[0]:
                score += 2
            elif pat_drops >= 2 or (vals[-1] < max(vals) * 0.75):
                score -= 2
                notes.append("patchy multi-yr PAT")

    # 2. Recent earnings & revenue trajectory
    if earnings_gr is not None:
        if earnings_gr >= 12:
            score += 1
        elif earnings_gr <= -15:
            score -= 2
            notes.append(f"earnings {earnings_gr:+.0f}% YoY")
        elif earnings_gr < 0:
            score -= 1

    if eff_rev_gr is not None:
        if eff_rev_gr >= 10:
            score += 1
        elif eff_rev_gr < 0:
            score -= 1
            notes.append(f"rev {eff_rev_gr:+.1f}% YoY")

    # 3. Cash-flow / capital-efficiency backing
    if archetype in _ASSET_FINANCIAL_ARCHETYPES:
        if roa is not None:
            if roa >= 1.3:
                score += 1
            elif roa < 0.8:
                score -= 2
                notes.append(f"weak ROA {roa:.2f}%")
        if roe is not None and roe < 10:
            score -= 1
    else:
        if ocf is not None and ocf <= 0:
            score -= 2
            notes.append("negative OCF")
        elif fcf is not None and fcf > 0 and ocf is not None and ocf > 0:
            score += 1

    # 4. Forward-P/E trap detection: low forward P/E assuming a big earnings rebound
    #    while trailing earnings or revenue are shrinking
    fwd_trap = False
    if pe and fwd_pe and pe > 0 and fwd_pe > 0 and fwd_pe < pe * 0.82:
        if (earnings_gr is not None and earnings_gr < -5.0) or (eff_rev_gr is not None and eff_rev_gr < 0) or pat_drops >= 2:
            fwd_trap = True
            notes.insert(0, "low Fwd PE assumes unverified rebound")

    if fwd_pe and analyst_cnt is not None and analyst_cnt < 3:
        notes.append(f"thin coverage ({int(analyst_cnt)} analyst{'s' if analyst_cnt != 1 else ''})")

    if score >= 2 and not fwd_trap:
        tier = "High"
    elif score <= -2 or fwd_trap:
        tier = "Low"
    else:
        tier = "Moderate"

    return tier, pat_cagr, notes, fwd_trap


def assess_valuation(sym, cmp, f, tech=None, rev_gr=None, archetype="DEFAULT", portfolio_ctx=None):
    """
    Produces the Valuation column assessment and structured metadata.

    Returns dict:
        {
            "label": <one of VALUATION_LABELS>,
            "text": "<Label> - <concise stock-specific explanation>",
            "intrinsic_value": float | None,
            "mos_pct": float | None,
            "reliability": "High" | "Moderate" | "Low" | None,
            "fwd_trap": bool,
            "hist_pe_median": float | None,
        }
    """
    f = f or {}
    tech = tech or {}
    cmp_v = _safe_float(cmp)
    currency = f.get("currency", "INR")

    if not cmp_v or cmp_v <= 0:
        return {
            "label": "Cannot Determine",
            "text": "Cannot Determine - Insufficient Data: Current market price unavailable.",
            "intrinsic_value": None, "mos_pct": None, "reliability": None,
            "fwd_trap": False, "hist_pe_median": None,
        }

    is_etf = (
        archetype == "ETF"
        or sym.upper() in _KNOWN_ETF_SYMBOLS
        or "BEES" in sym.upper()
        or sym.upper().endswith("ETF")
        or (not f.get("sector") and not f.get("eps") and not f.get("bv") and f.get("pe") is not None)
    )
    if is_etf:
        return {
            "label": "Cannot Determine",
            "text": "Cannot Determine - Insufficient Data: ETF/index basket without single-company earnings or intrinsic value.",
            "intrinsic_value": None, "mos_pct": None, "reliability": None,
            "fwd_trap": False, "hist_pe_median": None,
        }

    pe = _safe_float(f.get("pe"))
    fwd_pe = _safe_float(f.get("forward_pe"))
    eps = _safe_float(f.get("eps"))
    fwd_eps = _safe_float(f.get("forward_eps"))
    bv = _safe_float(f.get("bv"))
    pb = _safe_float(f.get("pb"))
    roe = _safe_float(f.get("roe"))
    roce = _safe_float(f.get("roce"))
    roa = _safe_float(f.get("roa"))
    debt_ratio = _normalize_debt_eq_ratio(f.get("debt_eq"))
    eff_rev_gr = _safe_float(rev_gr) if _safe_float(rev_gr) is not None else _safe_float(f.get("yf_rev_growth"))
    earnings_gr = _safe_float(f.get("earnings_growth"))

    if (eps is None or eps <= 0) and pe and pe > 0:
        eps = round(cmp_v / pe, 2)
    if (bv is None or bv <= 0) and pb and pb > 0:
        bv = round(cmp_v / pb, 2)

    reliability, pat_cagr, rel_notes, fwd_trap = _assess_earnings_reliability(archetype, f, eff_rev_gr)
    hist_pe_min, hist_pe_med, hist_pe_max, hist_yrs = _compute_historical_pe_stats(
        f.get("ni_history"), f.get("shares_outstanding"), tech.get("fy_price_stats")
    )

    anchor_metric, sector_mult, sector_label = _SECTOR_ANCHORS.get(archetype, _SECTOR_ANCHORS["DEFAULT"])

    intrinsic_val = None
    method_tag = ""

    # ── 1. Intrinsic value estimation ──────────────────────────────────────────
    if anchor_metric == "pb" and bv and bv > 0:
        # ROE & ROA-justified P/B blended with sector anchor and earnings cross-check
        if roe is not None and roe > 0:
            roe_div = 7.5 if (roa is not None and roa >= 1.4) else 9.5
            roe_pb = _clamp(roe / roe_div, 0.8, 3.5)
            fair_pb = 0.30 * sector_mult + 0.70 * roe_pb
        else:
            fair_pb = sector_mult
        if roa is not None and roa >= 1.5:
            fair_pb = max(fair_pb, 1.8)
        if reliability == "Low":
            fair_pb *= 0.85
        pb_intrinsic = fair_pb * bv

        # Cross-check with normalized earnings multiple (Bank/NBFC PE ~18-22x)
        fin_fair_pe = 19.0 if archetype == "FINANCIAL_BANK" else 21.0
        if hist_pe_med:
            fin_fair_pe = 0.5 * fin_fair_pe + 0.5 * min(hist_pe_med, fin_fair_pe * 1.40)
        if eps and eps > 0:
            if fwd_eps and fwd_eps > 0 and reliability in ("High", "Moderate") and not fwd_trap:
                e_base = 0.55 * eps + 0.45 * min(fwd_eps, eps * 1.25)
            else:
                e_base = eps
            pe_intrinsic = fin_fair_pe * e_base
            intrinsic_val = 0.35 * pb_intrinsic + 0.65 * pe_intrinsic
        else:
            intrinsic_val = pb_intrinsic
        method_tag = f"P/B {pb:.1f}x (fair {fair_pb:.1f}x), PE {pe:.1f}x" if (pb and pe) else (f"P/B {pb:.1f}x vs fair {fair_pb:.1f}x" if pb else f"fair {fair_pb:.1f}x BV")
    elif eps and eps > 0:
        # Cap historical median PE so bubble peaks never inflate intrinsic value
        if hist_pe_med:
            base_pe = 0.45 * sector_mult + 0.55 * min(hist_pe_med, sector_mult * 1.65)
        else:
            base_pe = sector_mult

        # Bounded quality & compounding modifier (Akshat: consistent 15%+ profit
        # compounders with high ROE/ROCE deserve modest multiple expansion; weak/levered get penalized)
        adj = 1.0
        growth_ref = max([g for g in (pat_cagr, earnings_gr, eff_rev_gr) if g is not None], default=0.0)
        if reliability == "High" and ((roe or 0) >= 18 or (roce or 0) >= 18) and growth_ref >= 15:
            adj += 0.20 if growth_ref >= 25 else 0.14
        elif reliability in ("High", "Moderate") and growth_ref >= 18 and (roe or 0) >= 15:
            adj += 0.10
        elif reliability == "Low":
            adj -= 0.15
        if debt_ratio is not None and debt_ratio > 1.5 and archetype not in _ASSET_FINANCIAL_ARCHETYPES:
            adj -= 0.10

        fair_pe = max(6.0, base_pe * adj)

        # Conservative earnings base: never blindly extrapolate aggressive forward EPS
        if fwd_eps and fwd_eps > 0 and reliability in ("High", "Moderate") and not fwd_trap:
            capped_fwd_eps = min(fwd_eps, eps * 1.25)
            earnings_base = 0.55 * eps + 0.45 * capped_fwd_eps
        else:
            earnings_base = eps

        intrinsic_val = fair_pe * earnings_base
        method_tag = f"PE {pe:.1f}x" if pe else f"fair {fair_pe:.1f}x EPS"
    elif bv and bv > 0 and _safe_float(f.get("ocf")) and _safe_float(f.get("ocf")) > 0:
        # Fallback for temporary EPS dip with positive operating cash flow & book
        fair_pb = 1.2
        intrinsic_val = fair_pb * bv
        method_tag = f"P/B {pb:.1f}x (EPS neg/missing)" if pb else "BV basis"
    else:
        reason = "Negative/missing EPS" if (eps is None or eps <= 0) else "Missing PE/PB/EPS"
        return {
            "label": "Cannot Determine",
            "text": f"Cannot Determine - Insufficient Data: {reason}; unable to estimate reliable intrinsic value.",
            "intrinsic_value": None, "mos_pct": None, "reliability": reliability,
            "fwd_trap": fwd_trap, "hist_pe_median": hist_pe_med,
        }

    mos_pct = round((intrinsic_val - cmp_v) / intrinsic_val * 100.0, 1)

    # ── 2. Classification with earnings-trap safeguards ────────────────────────
    if mos_pct >= 25.0:
        if reliability == "Low" or fwd_trap:
            label = "Undervalued" if mos_pct >= 35.0 else "Fairly Valued"
            rel_notes.append("discount reflects earnings risk")
        else:
            label = "Deeply Undervalued"
    elif mos_pct >= 10.0:
        if reliability == "Low" and (earnings_gr is not None and earnings_gr < -15.0):
            label = "Fairly Valued"
        else:
            label = "Undervalued"
    elif mos_pct >= -10.0:
        label = "Fairly Valued"
    elif mos_pct >= -35.0:
        label = "Overvalued"
    else:
        label = "Extremely Overvalued"

    # ── 3. Concise, single-line stock-specific explanation (fits at font size 7) ─
    parts = [f"{_fmt_price(cmp_v, currency)} vs est. ~{_fmt_price(intrinsic_val, currency)} ({mos_pct:+.0f}% MoS)"]

    mult_bits = [method_tag.replace(" vs fair ", "/fair ").replace(" (fair ", " (f.")]
    if fwd_pe and fwd_pe > 0:
        mult_bits.append(f"Fwd {fwd_pe:.1f}x")
    if hist_pe_med:
        mult_bits.append(f"{hist_yrs}Y med {hist_pe_med:.1f}x")
    parts.append(", ".join(mult_bits))

    qual_bits = []
    if pat_cagr is not None:
        qual_bits.append(f"PAT {pat_cagr:+.0f}%")
    elif earnings_gr is not None:
        qual_bits.append(f"Earn {earnings_gr:+.0f}%")
    if roe is not None:
        qual_bits.append(f"ROE {roe:.0f}%")
    if rel_notes:
        short_notes = [
            n.replace("low Fwd PE assumes unverified rebound", "low Fwd PE unverified")
             .replace("patchy multi-yr PAT", "patchy PAT")
             .replace("discount reflects earnings risk", "earn. risk")
            for n in list(dict.fromkeys(rel_notes))[:2]
        ]
        qual_bits.append("; ".join(short_notes))
    else:
        qual_bits.append(f"{reliability} rel.")
    parts.append(", ".join(qual_bits))

    text = f"{label} - {' | '.join(parts)}"
    return {
        "label": label,
        "text": text,
        "intrinsic_value": round(intrinsic_val, 2),
        "mos_pct": mos_pct,
        "reliability": reliability,
        "fwd_trap": fwd_trap,
        "hist_pe_median": hist_pe_med,
    }


def _select_benchmark_pair(sym, archetype, f, benchmark_ctx):
    """
    Selects the appropriate market and sector benchmark snapshots for a stock:
    - Indian stocks -> Nifty 50 / Nifty 500 + NSE Sector Index
    - US-listed stocks -> S&P 500 + Nasdaq
    """
    benchmark_ctx = benchmark_ctx or {}
    currency = str((f or {}).get("currency", "INR")).upper()
    if currency == "USD":
        mkt = benchmark_ctx.get("SP500") or {}
        sec = benchmark_ctx.get("NASDAQ") or {}
        return ("S&P 500", mkt), ("Nasdaq", sec)

    mkt = benchmark_ctx.get("NIFTY500") or benchmark_ctx.get("NIFTY50") or {}
    mkt_name = "Nifty 500" if benchmark_ctx.get("NIFTY500") else "Nifty 50"

    sec_map = benchmark_ctx.get("SECTOR_INDICES") or {}
    sector_str = str((f or {}).get("sector", "")).lower()
    industry_str = str((f or {}).get("industry", "")).lower()

    idx_ticker = None
    if archetype == "FINANCIAL_BANK":
        idx_ticker = "^CNXPSUBANK" if sym.upper() in ("SBIN", "BANKBARODA", "CANBK", "PNB", "BANKINDIA", "UNIONBANK") else "^NSEBANK"
    elif archetype in ("FINANCIAL_NBFC", "FINANCIAL_INSURANCE", "FINANCIAL_CAPITAL_MARKETS"):
        idx_ticker = "NIFTY_FIN_SERVICE.NS"
    elif "software" in industry_str or "information technology" in industry_str or "technology" in sector_str:
        idx_ticker = "^CNXIT"
    elif "pharma" in industry_str or "drug" in industry_str or "biotech" in industry_str or "healthcare" in sector_str or "medical" in industry_str or "diagnostics" in industry_str:
        idx_ticker = "^CNXPHARMA"
    elif "auto" in industry_str:
        idx_ticker = "^CNXAUTO"
    elif archetype == "CONSUMER_STAPLES":
        idx_ticker = "^CNXFMCG"
    elif archetype == "CONSUMER_DISCRETIONARY":
        idx_ticker = "^CNXCONSUM"
    elif any(w in industry_str for w in ("steel", "aluminum", "copper", "metal", "mining")):
        idx_ticker = "^CNXMETAL"
    elif any(w in industry_str or w in sector_str for w in ("oil", "gas", "energy", "power", "utilities")):
        idx_ticker = "^CNXENERGY"
    elif archetype == "INDUSTRIAL_CAPEX":
        idx_ticker = "^CNXINFRA"

    sec_snap = sec_map.get(idx_ticker) if idx_ticker else None
    sec_name = (sec_snap or {}).get("name") or (idx_ticker or "Sector")
    return (mkt_name, mkt), (sec_name, sec_snap or {})


def _decision_guidance(val_label, vol_label, reliability, portfolio_ctx=None):
    """
    Applies Akshat Shrivastava's Valuation × Volatility matrix plus portfolio
    position-sizing & staggered-buying principles.
    """
    pctx = portfolio_ctx or {}
    pos_wt = _safe_float(pctx.get("position_wt_pct"))
    sec_wt = _safe_float(pctx.get("sector_wt_pct"))

    # Position/sector concentration guardrail
    cap_note = ""
    if pos_wt is not None and pos_wt >= 5.0:
        cap_note = f"Held {pos_wt:.1f}% (>=5% cap); don't over-size"
    elif sec_wt is not None and sec_wt > 20.0:
        cap_note = f"Sec {sec_wt:.1f}% OW; selective"

    if val_label == "Cannot Determine":
        return cap_note or "Monitor price; avoid sizing up"

    if val_label == "Deeply Undervalued" and vol_label == "Extreme Volatility":
        return "Investigate fundamental/earnings catalyst first"

    if val_label in ("Deeply Undervalued", "Undervalued"):
        if vol_label in ("High Volatility", "Extreme Volatility"):
            base = "Stagger buys in tranches after thesis check"
        else:
            base = "Attractive staggered accumulation"
        return f"{base} ({cap_note})" if cap_note else base

    if val_label == "Fairly Valued":
        if vol_label in ("High Volatility", "Extreme Volatility"):
            return "Wait for calmer base near support"
        return cap_note or "Hold/monitor; buy on dips"

    # Overvalued or Extremely Overvalued
    if vol_label in ("High Volatility", "Extreme Volatility"):
        return "Avoid fresh buying; assess downside"
    return "Avoid chasing; trim if overweight"


def assess_volatility(
    sym, cmp, f=None, tech=None, archetype="DEFAULT",
    benchmark_ctx=None, valuation_result=None, portfolio_ctx=None
):
    """
    Produces the Volatility column assessment and structured metadata.

    Returns dict:
        {
            "label": <one of VOLATILITY_LABELS>,
            "text": "<Label> - <concise stock-specific explanation + strategy>",
            "vol_1y": float | None,
            "beta": float | None,
        }
    """
    f = f or {}
    tech = tech or {}
    val_res = valuation_result or {}
    cmp_v = _safe_float(cmp)
    currency = f.get("currency", "INR")

    vol_1y = _safe_float(tech.get("vol_1y"))
    vol_20d = _safe_float(tech.get("vol_20d"))
    vol_ratio = _safe_float(tech.get("vol_ratio"))
    beta = _safe_float(tech.get("beta_nifty"))
    if beta is None:
        beta = _safe_float(f.get("beta"))
    dd_52w = _safe_float(tech.get("pct_high"))
    max_dd_1y = _safe_float(tech.get("max_dd_1y"))
    ret_1m = _safe_float(tech.get("return_1m"))
    ret_3m = _safe_float(tech.get("return_3m"))
    support = _safe_float(tech.get("support_zone"))
    resistance = _safe_float(tech.get("resistance_zone"))

    if not cmp_v or vol_1y is None:
        return {
            "label": "Cannot Determine",
            "text": "Cannot Determine - Insufficient Data: Fewer than 30 trading sessions of price history.",
            "vol_1y": None, "beta": beta,
        }

    # ── 1. Volatility regime classification ────────────────────────────────────
    if (
        vol_1y >= 45.0
        or (vol_20d is not None and vol_20d >= 50.0)
        or (max_dd_1y is not None and max_dd_1y <= -38.0)
        or (dd_52w is not None and dd_52w <= -35.0 and (vol_1y >= 35.0 or (beta is not None and beta >= 1.4)))
    ):
        vol_label = "Extreme Volatility"
    elif (
        vol_1y >= 32.0
        or (vol_20d is not None and vol_20d >= 36.0)
        or (beta is not None and beta >= 1.25)
        or (vol_ratio is not None and vol_ratio >= 1.35 and (vol_20d or 0) >= 26.0)
        or (dd_52w is not None and dd_52w <= -22.0)
    ):
        vol_label = "High Volatility"
    elif (
        vol_1y >= 22.0
        or (beta is not None and beta >= 0.90)
        or (dd_52w is not None and dd_52w <= -12.0)
    ):
        vol_label = "Moderate Volatility"
    else:
        vol_label = "Low Volatility"

    # ── 2. Market & sector attribution ─────────────────────────────────────────
    (mkt_name, mkt_snap), (sec_name, sec_snap) = _select_benchmark_pair(sym, archetype, f, benchmark_ctx)
    mkt_1m = _safe_float(mkt_snap.get("ret_1m"))
    mkt_dd = _safe_float(mkt_snap.get("dd_52w"))
    sec_1m = _safe_float(sec_snap.get("ret_1m"))
    sec_dd = _safe_float(sec_snap.get("dd_52w"))

    attrib = ""
    if dd_52w is not None and dd_52w <= -15.0:
        if mkt_dd is not None and mkt_dd <= -8.0 and (ret_1m is None or mkt_1m is None or (ret_1m - mkt_1m) >= -6.0):
            attrib = f"broad market weak ({mkt_name} {mkt_dd:+.0f}% off high)"
        elif sec_dd is not None and sec_dd <= -10.0 and (ret_1m is None or sec_1m is None or (ret_1m - sec_1m) >= -6.0):
            attrib = f"sector-driven ({sec_name} {sec_dd:+.0f}% off high)"
        else:
            bench_note = f" vs {sec_name} {sec_1m:+.1f}% 1M" if sec_1m is not None else ""
            attrib = f"stock-specific pullback{bench_note}"
    elif vol_ratio is not None and vol_ratio >= 1.35:
        attrib = f"20D vol {vol_20d:.0f}% elevated vs 1Y {vol_1y:.0f}%"
    elif mkt_1m is not None:
        attrib = f"in line with {mkt_name} ({mkt_1m:+.1f}% 1M)"

    # ── 3. Concise single-line explanation + Akshat decision strategy ─────────
    stats_bits = []
    if dd_52w is not None:
        stats_bits.append(f"{dd_52w:+.0f}% 52W hi")
    stats_bits.append(f"Vol {vol_1y:.0f}%")
    if beta is not None:
        stats_bits.append(f"Beta {beta:.2f}")

    levels_bits = []
    if support:
        levels_bits.append(f"Supp {_fmt_price(support, currency)}")
    if resistance:
        levels_bits.append(f"Res {_fmt_price(resistance, currency)}")

    guidance = _decision_guidance(
        val_res.get("label", "Cannot Determine"),
        vol_label,
        val_res.get("reliability"),
        portfolio_ctx=portfolio_ctx,
    )

    body_parts = [", ".join(stats_bits)]
    if attrib:
        body_parts.append(attrib.replace("broad market weak", "mkt weak").replace("stock-specific pullback", "stock-specific"))
    if levels_bits:
        body_parts.append("/".join(levels_bits))
    body_parts.append(guidance)

    return {
        "label": vol_label,
        "text": f"{vol_label} - {' | '.join(body_parts)}",
        "vol_1y": vol_1y,
        "beta": beta,
    }


def evaluate_stock_framework(
    sym, cmp, f=None, tech=None, rev_gr=None, archetype="DEFAULT",
    benchmark_ctx=None, portfolio_ctx=None
):
    """Convenience entry point returning (valuation_text, volatility_text, details_dict)."""
    val_res = assess_valuation(
        sym, cmp, f=f, tech=tech, rev_gr=rev_gr, archetype=archetype, portfolio_ctx=portfolio_ctx
    )
    vol_res = assess_volatility(
        sym, cmp, f=f, tech=tech, archetype=archetype,
        benchmark_ctx=benchmark_ctx, valuation_result=val_res, portfolio_ctx=portfolio_ctx
    )
    return val_res["text"], vol_res["text"], {"valuation": val_res, "volatility": vol_res}
