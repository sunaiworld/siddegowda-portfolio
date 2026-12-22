"""
Long-Term Investment Scanner classifying qualifying candidates into:
  - Quality Compounders
  - Improving Businesses
  - Undervalued Quality Companies
  - Earnings Acceleration
  - Watchlist / Weak
"""

import statistics

from stock_discovery.fundamental.financial_ratios import compute_fundamental_ratios
from stock_discovery.fundamental.valuation import compute_sector_peer_medians, evaluate_valuation
from stock_discovery.scoring.longterm_score import compute_longterm_score


def classify_longterm_candidate(ratios, val, lt_score):
    """Deterministic classification for long-term opportunities."""
    if lt_score is None:
        return "Insufficient Data"

    is_fin = ratios.get("business_type") in ("FINANCIAL_LENDER", "FINANCIAL_INSURANCE")
    rev_g = ratios.get("rev_cagr_3y")
    pat_g = ratios.get("pat_cagr_3y")
    pat_1y = ratios.get("pat_1y_yoy")
    accel = ratios.get("earnings_accel")
    roce = ratios.get("roce_3y_avg") or ratios.get("roce")
    roe = ratios.get("roe_3y_avg") or ratios.get("roe")
    opm_d = ratios.get("opm_delta_pct")
    de = ratios.get("debt_eq")
    verdict = val.get("valuation_verdict")
    upside = val.get("upside_pct")

    strong_returns = (
        (roe is not None and roe >= 16.0)
        and (is_fin or (roce is not None and roce >= 16.0))
    )
    solid_balance = is_fin or (de is None or de <= 0.8)

    if lt_score < 45.0 or (pat_g is not None and pat_g < -10.0):
        return "Weak / Deteriorating"

    # 1. Undervalued Quality Companies
    if (
        lt_score >= 65.0
        and strong_returns
        and solid_balance
        and (verdict == "Undervalued" or (upside is not None and upside >= 15.0))
    ):
        return "Undervalued Quality Companies"

    # 2. Quality Compounders
    if (
        lt_score >= 70.0
        and strong_returns
        and solid_balance
        and (rev_g is not None and rev_g >= 10.0)
        and (pat_g is not None and pat_g >= 12.0)
    ):
        return "Quality Compounders"

    # 3. Earnings Acceleration
    if (
        lt_score >= 60.0
        and (accel is not None and accel >= 8.0)
        and (pat_1y is not None and pat_1y >= 18.0)
    ):
        return "Earnings Acceleration"

    # 4. Improving Businesses
    if (
        lt_score >= 58.0
        and ((opm_d is not None and opm_d >= 1.5) or (pat_1y is not None and pat_1y >= 15.0))
    ):
        return "Improving Businesses"

    return "Quality Watch" if lt_score >= 60.0 else "Moderate / Neutral"


def scan_longterm_universe(universe_records, fund_map, cmp_map, fund_val_map):
    """Runs independent long-term scan across NSE 500 symbols. Returns sorted candidate list."""
    peer_medians = compute_sector_peer_medians(universe_records, fund_map)

    # Sector growth map for Industry Prospects (5 pts)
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
        classification = classify_longterm_candidate(r, val, lt_score)

        results.append({
            "symbol": sym,
            "company": rec.get("Company Name", ""),
            "nse_industry": rec.get("Industry", ""),
            "mcap_cr": f.get("mcap_cr"),
            "cmp": cmp_v,
            "longterm_score": lt_score if lt_score is not None else -1.0,
            "longterm_score_display": lt_score,
            "classification": classification,
            **r,
            **val,
            **breakdown,
            "reporting_period": fv.get("reporting_period", "N/A"),
            "fetched_date": fv.get("fetched_date", "N/A"),
            "coverage_pct": fv.get("coverage_pct", 0.0),
            "fundamental_confidence": fv.get("fundamental_confidence", "Low"),
        })

    results.sort(
        key=lambda x: (x["longterm_score"], x.get("upside_pct") if x.get("upside_pct") is not None else -999.0),
        reverse=True,
    )
    return results
