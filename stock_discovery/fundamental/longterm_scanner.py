"""
Long-Term Investment Scanner separating pure Business Quality from Valuation:
Adds Earnings Quality, Growth Consistency, Business Health, Margin of Safety %,
and LT Opportunity, classifying candidates cleanly into:
  - Strong + Attractive
  - Strong + Fair
  - Strong + Expensive
  - Improving
  - Deteriorating
  - Weak
"""

import statistics

from stock_discovery.fundamental.financial_ratios import compute_fundamental_ratios
from stock_discovery.fundamental.valuation import compute_sector_peer_medians, evaluate_valuation
from stock_discovery.scoring.longterm_score import compute_longterm_score


def assess_earnings_quality(ratios):
    is_fin = ratios.get("business_type") in ("FINANCIAL_LENDER", "FINANCIAL_INSURANCE")
    if is_fin:
        roa = ratios.get("roa")
        yrs = ratios.get("roe_consistent_yrs", 0)
        if roa is None:
            return "N/A"
        if roa >= 1.5 and yrs >= 2:
            return "Strong"
        if roa >= 1.0:
            return "Good"
        if roa >= 0.6:
            return "Moderate"
        return "Weak"

    cfo_pat = ratios.get("cfo_pat_ratio")
    fcf_pos = ratios.get("fcf_positive")
    fcf_yrs = ratios.get("fcf_pos_yrs", 0)
    if cfo_pat is None and fcf_pos is None:
        return "N/A"
    if (cfo_pat is not None and cfo_pat >= 0.90) and fcf_pos is True and fcf_yrs >= 2:
        return "Strong"
    if (cfo_pat is not None and cfo_pat >= 0.70) and (fcf_pos is not False):
        return "Good"
    if (cfo_pat is not None and cfo_pat >= 0.45) or fcf_pos is True:
        return "Moderate"
    return "Weak"


def assess_growth_consistency(ratios):
    rev_g = ratios.get("rev_cagr_3y")
    pat_g = ratios.get("pat_cagr_3y")
    pat_1y = ratios.get("pat_1y_yoy")
    accel = ratios.get("earnings_accel")
    rev_yrs = ratios.get("rev_growth_yrs", 0)
    pat_yrs = ratios.get("pat_growth_yrs", 0)

    if rev_g is None and pat_g is None and pat_1y is None:
        return "N/A"
    if (pat_1y is not None and pat_1y <= -15.0) or (pat_g is not None and pat_g <= -10.0):
        return "Declining"
    if accel is not None and accel >= 8.0 and (pat_1y is not None and pat_1y >= 12.0):
        return "Accelerating"
    if (rev_g is not None and rev_g >= 10.0) and (pat_g is not None and pat_g >= 12.0) and (rev_yrs >= 2 or pat_yrs >= 2):
        return "Consistent"
    if (rev_g is not None and rev_g >= 5.0) or (pat_g is not None and pat_g >= 5.0):
        return "Moderate"
    return "Slowing"


def assess_business_health(ratios):
    is_fin = ratios.get("business_type") in ("FINANCIAL_LENDER", "FINANCIAL_INSURANCE")
    opm_d = ratios.get("opm_delta_pct")
    if is_fin:
        roa = ratios.get("roa")
        roe = ratios.get("roe_3y_avg") or ratios.get("roe")
        if roa is None and roe is None:
            return "N/A"
        if (roa or 0) >= 1.5 and (roe or 0) >= 15.0:
            return "Fortress"
        if (roa or 0) >= 1.0 and (roe or 0) >= 11.0:
            return "Healthy"
        if (roa or 0) >= 0.6:
            return "Moderate"
        return "Weak"

    de = ratios.get("debt_eq")
    ic = ratios.get("interest_coverage")
    if de is None and ic is None:
        return "N/A"
    if (de is None or de <= 0.25) and (ic is None or ic >= 6.0) and (opm_d is None or opm_d > -3.0):
        return "Fortress"
    if (de is None or de <= 0.60) and (ic is None or ic >= 3.0):
        return "Healthy"
    if (de is not None and de > 1.2) or (ic is not None and ic < 1.5):
        return "Leveraged" if (de or 0) > 1.2 else "Weak"
    return "Moderate"


def classify_longterm_candidate(
    ratios, val, lt_score, eq=None, gc=None, bh=None
):
    """Deterministic classification matching PART B (6 explicit categories)."""
    if lt_score is None:
        return "Insufficient Data"

    eq = eq or assess_earnings_quality(ratios)
    gc = gc or assess_growth_consistency(ratios)
    bh = bh or assess_business_health(ratios)

    rev_g = ratios.get("rev_cagr_3y")
    pat_g = ratios.get("pat_cagr_3y")
    pat_1y = ratios.get("pat_1y_yoy")
    accel = ratios.get("earnings_accel")
    opm_d = ratios.get("opm_delta_pct")
    verdict = val.get("valuation_verdict")
    mos = val.get("margin_of_safety_pct")

    # 1. Deteriorating: earnings shrinking sharply or severe margin + cash-flow breakdown
    if (
        (pat_1y is not None and pat_1y <= -15.0)
        or (pat_g is not None and pat_g <= -10.0)
        or (opm_d is not None and opm_d <= -4.0 and eq == "Weak")
    ):
        return "Deteriorating"

    # Quality gate so low-PE traps with Weak cash conversion or stagnant sales don't rank as Strong
    strong_business = (
        lt_score >= 66.0
        and eq != "Weak"
        and bh not in ("Weak", "Leveraged")
        and (rev_g is None or rev_g >= 7.0)
    )

    if strong_business:
        if verdict == "Undervalued" or (mos is not None and mos >= 12.0):
            return "Strong + Attractive"
        if verdict == "Expensive" or (mos is not None and mos < -15.0):
            return "Strong + Expensive"
        return "Strong + Fair"

    # 2. Improving: fundamentals turning up cleanly
    if (
        lt_score >= 54.0
        and eq != "Weak"
        and (
            (accel is not None and accel >= 6.0 and (pat_1y is not None and pat_1y >= 10.0))
            or (opm_d is not None and opm_d >= 1.5 and (pat_1y is None or pat_1y >= 8.0))
        )
    ):
        return "Improving"

    return "Weak"


def build_lt_opportunity_note(classification, eq, gc, val):
    mos = val.get("margin_of_safety_pct")
    mos_txt = f"{mos:+.0f}% MoS" if mos is not None else val.get("valuation_verdict", "N/A")
    if classification == "Strong + Attractive":
        return f"RESEARCH – Strong quality ({eq} CF), {mos_txt}"
    if classification == "Strong + Fair":
        return f"ACCUMULATE/HOLD – Quality business at fair price ({mos_txt})"
    if classification == "Strong + Expensive":
        return f"WATCH – Quality business, stretched valuation ({mos_txt})"
    if classification == "Improving":
        return f"MONITOR – Growth/margins improving ({gc}, {mos_txt})"
    if classification == "Deteriorating":
        return "AVOID – Earnings or cash conversion deteriorating"
    if classification == "Insufficient Data":
        return "WAIT – Incomplete financial history"
    return "IGNORE – Weak quality/growth metrics"


def scan_longterm_universe(universe_records, fund_map, cmp_map, fund_val_map):
    """Runs independent long-term scan across NSE 500 symbols. Returns sorted candidate list."""
    peer_medians = compute_sector_peer_medians(universe_records, fund_map)

    sec_rev_buckets = {}
    ratios_by_sym = {}
    for rec in universe_records:
        sym = rec["Symbol"]
        f = fund_map.get(sym) or {}
        if not f:
            continue
        r = compute_fundamental_ratios(f, rec.get("Industry", ""))
        ratios_by_sym[sym] = r
        rg = r.get("rev_cagr_3y")
        if rg is not None and -50.0 <= rg <= 100.0:
            sec_rev_buckets.setdefault(rec.get("Industry") or "Other", []).append(rg)

    sector_growth_map = {
        ind: round(statistics.median(vals), 2)
        for ind, vals in sec_rev_buckets.items()
        if vals
    }

    results = []
    for rec in universe_records:
        sym = rec["Symbol"]
        f = fund_map.get(sym) or {}
        fv = fund_val_map.get(sym, {})
        if not f or not fv.get("has_fundamentals"):
            continue

        r = ratios_by_sym.get(sym) or compute_fundamental_ratios(f, rec.get("Industry", ""))
        cmp_v = cmp_map.get(sym)
        val = evaluate_valuation(sym, cmp_v, f, r, rec.get("Industry", ""), peer_medians)
        lt_score, breakdown = compute_longterm_score(r, val, rec.get("Industry", ""), sector_growth_map)

        eq = assess_earnings_quality(r)
        gc = assess_growth_consistency(r)
        bh = assess_business_health(r)
        classification = classify_longterm_candidate(r, val, lt_score, eq=eq, gc=gc, bh=bh)
        lt_opp = build_lt_opportunity_note(classification, eq, gc, val)

        results.append({
            "symbol": sym,
            "company": rec.get("Company Name", ""),
            "nse_industry": rec.get("Industry", ""),
            "mcap_cr": f.get("mcap_cr"),
            "cmp": cmp_v,
            "longterm_score": lt_score if lt_score is not None else -1.0,
            "longterm_score_display": lt_score,
            "classification": classification,
            "earnings_quality": eq,
            "growth_consistency": gc,
            "business_health": bh,
            "lt_opportunity": lt_opp,
            **r,
            **val,
            **breakdown,
            "reporting_period": fv.get("reporting_period", "N/A"),
            "fetched_date": fv.get("fetched_date", "N/A"),
            "coverage_pct": fv.get("coverage_pct", 0.0),
            "fundamental_confidence": fv.get("fundamental_confidence", "Low"),
        })

    results.sort(
        key=lambda x: (
            x["longterm_score"],
            x.get("margin_of_safety_pct") if x.get("margin_of_safety_pct") is not None else -999.0,
        ),
        reverse=True,
    )
    return results
