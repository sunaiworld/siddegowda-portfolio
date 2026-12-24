"""
100-point Pure Business Quality & Durability Long-Term Score:
  - Revenue & earnings growth  (25)
  - ROCE / ROE consistency     (25)
  - Cash flow quality          (20)
  - Balance sheet strength     (15)
  - Management & governance    (10)
  - Industry growth prospects  (5)

Valuation is strictly evaluated separately (`Margin of Safety %`, `Valuation`, `LT Opportunity`)
so cheap mediocre/deteriorating traps never inflate business quality and expensive compounders
still keep their earned quality score.
"""


def _clip(v, lo, hi):
    return max(lo, min(hi, v))


def compute_longterm_score(ratios, val, nse_industry, sector_growth_map):
    """Returns `(quality_score_0_100_or_None, breakdown_dict)`."""
    is_fin = ratios.get("business_type") in ("FINANCIAL_LENDER", "FINANCIAL_INSURANCE")
    earned = 0.0
    max_avail = 0.0

    # 1. Revenue & Earnings Growth + Consistency (max 25)
    g_pts = 0.0
    g_max = 0.0
    rev_g = ratios.get("rev_cagr_3y")
    pat_g = ratios.get("pat_cagr_3y")
    ebitda_g = ratios.get("ebitda_cagr_3y")
    pat_1y = ratios.get("pat_1y_yoy")
    if rev_g is not None:
        g_max += 9.0
        g_pts += _clip((rev_g - 2.0) / 16.0 * 9.0, 0.0, 9.0)
    if pat_g is not None:
        g_max += 9.0
        g_pts += _clip((pat_g - 2.0) / 18.0 * 9.0, 0.0, 9.0)
    if ebitda_g is not None and not is_fin:
        g_max += 4.0
        g_pts += _clip((ebitda_g - 2.0) / 16.0 * 4.0, 0.0, 4.0)
    elif pat_1y is not None:
        g_max += 4.0
        g_pts += _clip((pat_1y - 2.0) / 18.0 * 4.0, 0.0, 4.0)
    if ratios.get("rev_growth_yrs", 0) or ratios.get("pat_growth_yrs", 0):
        g_max += 3.0
        g_pts += _clip((ratios.get("rev_growth_yrs", 0) >= 2) * 1.5 + (ratios.get("pat_growth_yrs", 0) >= 2) * 1.5, 0.0, 3.0)
    if g_max > 0:
        g_norm = (g_pts / g_max) * 25.0
        earned += g_norm
        max_avail += 25.0
    else:
        g_norm = 0.0

    # 2. ROCE / ROE Consistency (max 25)
    r_pts = 0.0
    r_max = 0.0
    roe = ratios.get("roe_3y_avg") or ratios.get("roe")
    roce = ratios.get("roce_3y_avg") or ratios.get("roce")
    roa = ratios.get("roa")
    if is_fin:
        if roe is not None:
            r_max += 15.0
            r_pts += _clip((roe - 6.0) / 12.0 * 15.0, 0.0, 15.0)
        if roa is not None:
            r_max += 10.0
            r_pts += _clip((roa - 0.5) / 1.5 * 10.0, 0.0, 10.0)
    else:
        if roce is not None:
            r_max += 12.5
            r_pts += _clip((roce - 8.0) / 16.0 * 12.5, 0.0, 12.5)
        if roe is not None:
            r_max += 12.5
            r_pts += _clip((roe - 8.0) / 14.0 * 12.5, 0.0, 12.5)
    if r_max > 0:
        r_norm = (r_pts / r_max) * 25.0
        earned += r_norm
        max_avail += 25.0
    else:
        r_norm = 0.0

    # 3. Cash Flow Quality (max 20)
    cf_pts = 0.0
    cf_max = 0.0
    if is_fin:
        if roa is not None and roe is not None:
            cf_max = 20.0
            cf_pts = _clip(((roa >= 1.2) * 11.0 + (ratios.get("roe_consistent_yrs", 0) >= 2) * 9.0), 0.0, 20.0)
    else:
        cfo_pat = ratios.get("cfo_pat_ratio")
        fcf_pos = ratios.get("fcf_positive")
        if cfo_pat is not None:
            cf_max += 12.0
            cf_pts += 12.0 if cfo_pat >= 0.85 else (8.0 if cfo_pat >= 0.6 else (3.0 if cfo_pat >= 0.35 else 0.0))
        if fcf_pos is not None:
            cf_max += 8.0
            cf_pts += 8.0 if (fcf_pos and ratios.get("fcf_pos_yrs", 0) >= 2) else (5.0 if fcf_pos else 1.0)
    cf_norm = (cf_pts / cf_max) * 20.0 if cf_max > 0 else 0.0
    if cf_max > 0:
        earned += cf_norm
        max_avail += 20.0

    # 4. Balance Sheet Strength & Debt Trend (max 15)
    bs_pts = 0.0
    bs_max = 0.0
    if is_fin:
        if roa is not None:
            bs_max = 15.0
            bs_pts = 15.0 if roa >= 1.6 else (11.0 if roa >= 1.1 else (6.0 if roa >= 0.7 else 2.0))
    else:
        de = ratios.get("debt_eq")
        ic = ratios.get("interest_coverage")
        d_tr = ratios.get("debt_trend")
        if de is not None:
            bs_max += 9.0
            bs_pts += 9.0 if de <= 0.25 else (7.0 if de <= 0.6 else (4.0 if de <= 1.2 else 1.0))
        if ic is not None:
            bs_max += 6.0
            bs_pts += 6.0 if ic >= 6.0 else (4.5 if ic >= 3.0 else (2.0 if ic >= 1.5 else 0.0))
        if d_tr is not None and bs_max > 0 and d_tr > 40.0 and (de or 0) > 0.5:
            bs_pts = max(0.0, bs_pts - 2.0)
    bs_norm = (bs_pts / bs_max) * 15.0 if bs_max > 0 else 0.0
    if bs_max > 0:
        earned += bs_norm
        max_avail += 15.0

    # 5. Management & Governance (max 10)
    gov_pts = 0.0
    gov_max = 0.0
    prom = ratios.get("promoter_holding_pct")
    inst = ratios.get("institutional_holding_pct")
    if prom is not None:
        gov_max += 6.0
        gov_pts += 6.0 if prom >= 45.0 else (4.5 if prom >= 25.0 else 3.0)
    if inst is not None:
        gov_max += 4.0
        gov_pts += 4.0 if inst >= 20.0 else (2.5 if inst >= 10.0 else 1.5)
    gov_norm = (gov_pts / gov_max) * 10.0 if gov_max > 0 else 0.0
    if gov_max > 0:
        earned += gov_norm
        max_avail += 10.0

    # 6. Industry Growth Prospects (max 5)
    sec_gr = (sector_growth_map or {}).get(nse_industry or "")
    ind_norm = 0.0
    if sec_gr is not None:
        max_avail += 5.0
        ind_norm = _clip((sec_gr - 2.0) / 14.0 * 5.0, 0.0, 5.0)
        earned += ind_norm

    if max_avail < 40.0:
        return None, {
            "growth_pts": None, "roce_roe_pts": None, "cf_pts": None,
            "bs_pts": None, "gov_pts": None, "ind_pts": None,
        }

    total_score = round(_clip((earned / max_avail) * 100.0, 0.0, 100.0), 1)
    return total_score, {
        "growth_pts": round(g_norm, 1),
        "roce_roe_pts": round(r_norm, 1),
        "cf_pts": round(cf_norm, 1),
        "bs_pts": round(bs_norm, 1),
        "gov_pts": round(gov_norm, 1),
        "ind_pts": round(ind_norm, 1),
    }
