"""
Sector-aware fundamental ratio engine.
Explicitly avoids applying industrial ratios (Debt/Equity, Interest Coverage, CFO/PAT)
blindly to Banks, NBFCs, or Insurance companies. Never invents missing values.
"""

import math
import statistics


def _sf(v):
    if v is None:
        return None
    try:
        x = float(v)
        return None if (math.isnan(x) or math.isinf(x)) else x
    except (ValueError, TypeError):
        return None


def classify_business_type(f, nse_industry=""):
    """Classify into FINANCIAL_LENDER | FINANCIAL_INSURANCE | NON_FINANCIAL."""
    txt = f"{f.get('sector','')} {f.get('industry','')} {nse_industry}".lower()
    if "insurance" in txt:
        return "FINANCIAL_INSURANCE"
    if any(k in txt for k in ("bank", "nbfc", "non banking financial", "housing finance", "microfinance", "credit services")):
        return "FINANCIAL_LENDER"
    if "financial" in str(nse_industry or "").lower() and not any(
        k in txt for k in ("exchange", "asset management", "amc", "ratings", "broking", "broker", "wealth", "capital markets", "fintech", "depository", "clearing")
    ):
        return "FINANCIAL_LENDER"
    return "NON_FINANCIAL"


def _compute_cagr(hist_dict, max_years=3, min_years=2):
    if not isinstance(hist_dict, dict) or len(hist_dict) < 2:
        return None
    pts = []
    for k, v in hist_dict.items():
        try:
            yr = int(str(k)[:4])
            val = _sf(v)
            if val is not None:
                pts.append((yr, val))
        except Exception:
            continue
    pts.sort(key=lambda x: x[0])
    if len(pts) < 2:
        return None
    # Restrict window up to max_years intervals (e.g. 4 data pts = 3Y CAGR)
    sub = pts[-(max_years + 1):]
    if len(sub) < 2:
        return None
    y0, v0 = sub[0]
    y1, v1 = sub[-1]
    span = y1 - y0
    if span < min_years or v0 <= 0 or v1 <= 0:
        if len(pts) >= 2 and span == 1 and pts[-2][1] > 0 and min_years == 1:
            return round(((pts[-1][1] / pts[-2][1]) - 1.0) * 100.0, 2)
        return None
    return round(((v1 / v0) ** (1.0 / span) - 1.0) * 100.0, 2)


def compute_fundamental_ratios(f, nse_industry=""):
    """Compute verified multi-year ratios & cash-flow/margin/acceleration diagnostics."""
    f = f or {}
    biz_type = classify_business_type(f, nse_industry)
    is_fin = biz_type in ("FINANCIAL_LENDER", "FINANCIAL_INSURANCE")

    rev_hist = f.get("rev_history") or {}
    ebitda_hist = f.get("ebitda_history") or {}
    ebit_hist = f.get("ebit_history") or {}
    ni_hist = f.get("ni_history") or {}
    ocf_hist = f.get("ocf_history") or {}
    fcf_hist = f.get("fcf_history") or {}
    eq_hist = f.get("equity_history") or {}
    debt_hist = f.get("debt_history") or {}
    assets_hist = f.get("assets_history") or {}
    curr_liab_hist = f.get("curr_liab_history") or {}
    cash_hist = f.get("cash_history") or {}
    int_hist = f.get("interest_expense_history") or {}

    rev_cagr_3y = _compute_cagr(rev_hist, max_years=3, min_years=1)
    rev_cagr_5y = _compute_cagr(rev_hist, max_years=5, min_years=4)
    ebitda_cagr_3y = _compute_cagr(ebitda_hist, max_years=3, min_years=1) if not is_fin else None
    pat_cagr_3y = _compute_cagr(ni_hist, max_years=3, min_years=1)

    # Latest 1Y PAT YoY growth + earnings acceleration vs 3Y CAGR
    pat_1y_yoy = None
    ni_pts = sorted((int(k), float(v)) for k, v in ni_hist.items() if _sf(v) is not None) if isinstance(ni_hist, dict) else []
    if len(ni_pts) >= 2 and ni_pts[-2][1] > 0:
        pat_1y_yoy = round((ni_pts[-1][1] / ni_pts[-2][1] - 1.0) * 100.0, 2)
    earnings_accel = (
        round(pat_1y_yoy - pat_cagr_3y, 2)
        if (pat_1y_yoy is not None and pat_cagr_3y is not None)
        else None
    )

    # Multi-year ROE & ROCE
    roe_vals = []
    if isinstance(ni_hist, dict) and isinstance(eq_hist, dict):
        for yr in sorted(set(ni_hist.keys()) & set(eq_hist.keys())):
            eq_v = _sf(eq_hist[yr])
            ni_v = _sf(ni_hist[yr])
            if eq_v and eq_v > 0 and ni_v is not None:
                roe_vals.append((ni_v / eq_v) * 100.0)
    roe_latest = _sf(f.get("roe"))
    if roe_latest is None and roe_vals:
        roe_latest = round(roe_vals[-1], 2)
    roe_3y_avg = round(statistics.mean(roe_vals[-3:]), 2) if roe_vals else roe_latest
    roe_consistent_yrs = sum(1 for v in roe_vals[-4:] if v >= 15.0)

    roce_vals = []
    if not is_fin and isinstance(ebit_hist, dict):
        for yr in sorted(ebit_hist.keys()):
            eb_v = _sf(ebit_hist[yr])
            ta_v = _sf(assets_hist.get(yr))
            cl_v = _sf(curr_liab_hist.get(yr))
            cap_emp = (ta_v - cl_v) if (ta_v is not None and cl_v is not None) else None
            if cap_emp is None or cap_emp <= 0:
                eq_v = _sf(eq_hist.get(yr))
                d_v = _sf(debt_hist.get(yr)) or 0.0
                c_v = _sf(cash_hist.get(yr)) or 0.0
                if eq_v is not None:
                    cap_emp = eq_v + d_v - c_v
            if eb_v is not None and cap_emp and cap_emp > 0:
                roce_vals.append((eb_v / cap_emp) * 100.0)
    roce_latest = round(roce_vals[-1], 2) if roce_vals else None
    roce_3y_avg = round(statistics.mean(roce_vals[-3:]), 2) if roce_vals else None

    # Operating margin expansion / contraction (bps / % pts across available years)
    opm_delta_pct = None
    if not is_fin and isinstance(ebit_hist, dict) and isinstance(rev_hist, dict):
        common_m = sorted(yr for yr in (set(ebit_hist.keys()) & set(rev_hist.keys())) if (_sf(rev_hist[yr]) or 0) > 0)
        if len(common_m) >= 2:
            opm0 = (float(ebit_hist[common_m[0]]) / float(rev_hist[common_m[0]])) * 100.0
            opm1 = (float(ebit_hist[common_m[-1]]) / float(rev_hist[common_m[-1]])) * 100.0
            opm_delta_pct = round(opm1 - opm0, 2)

    # Cash Flow Quality (Non-financials)
    cfo_pat_ratio = None
    fcf_pos_yrs = 0
    latest_ocf = None
    latest_fcf = None
    if not is_fin:
        if isinstance(ocf_hist, dict) and ocf_hist:
            ocf_sorted = sorted(ocf_hist.items())
            latest_ocf = _sf(ocf_sorted[-1][1])
            if isinstance(ni_hist, dict):
                cy = sorted(set(ocf_hist.keys()) & set(ni_hist.keys()))[-3:]
                s_ocf = sum(_sf(ocf_hist[y]) or 0.0 for y in cy)
                s_ni = sum(_sf(ni_hist[y]) or 0.0 for y in cy)
                if s_ni > 0:
                    cfo_pat_ratio = round(s_ocf / s_ni, 2)
        if isinstance(fcf_hist, dict) and fcf_hist:
            fcf_vals = [_sf(v) for _, v in sorted(fcf_hist.items()) if _sf(v) is not None]
            if fcf_vals:
                latest_fcf = fcf_vals[-1]
                fcf_pos_yrs = sum(1 for v in fcf_vals[-3:] if v > 0)

    # Balance Sheet, Debt Trend & Interest Coverage (Non-financials)
    debt_eq = None if is_fin else _sf(f.get("debt_eq"))
    debt_trend = None
    if not is_fin and isinstance(debt_hist, dict) and len(debt_hist) >= 2:
        d_pts = sorted((int(str(k)[:4]), _sf(v)) for k, v in debt_hist.items() if _sf(v) is not None)
        if len(d_pts) >= 2 and d_pts[0][1] > 0:
            debt_trend = round((d_pts[-1][1] / d_pts[0][1] - 1.0) * 100.0, 1)

    interest_coverage = None
    if not is_fin and isinstance(ebit_hist, dict) and isinstance(int_hist, dict):
        cy_i = sorted(set(ebit_hist.keys()) & set(int_hist.keys()))
        if cy_i:
            ly = cy_i[-1]
            ie = _sf(int_hist[ly])
            eb = _sf(ebit_hist[ly])
            if eb is not None and ie is not None and abs(ie) > 0:
                interest_coverage = round(eb / abs(ie), 2)

    # Multi-year consistency counts (how many of last 3-4 years showed positive rev/PAT growth)
    rev_pts = sorted((int(str(k)[:4]), _sf(v)) for k, v in rev_hist.items() if _sf(v) is not None) if isinstance(rev_hist, dict) else []
    rev_growth_yrs = sum(1 for i in range(1, len(rev_pts)) if rev_pts[i][1] > rev_pts[i - 1][1]) if len(rev_pts) >= 2 else 0
    pat_growth_yrs = sum(1 for i in range(1, len(ni_pts)) if ni_pts[i][1] > ni_pts[i - 1][1]) if len(ni_pts) >= 2 else 0

    return {
        "business_type": biz_type,
        "rev_cagr_3y": rev_cagr_3y if rev_cagr_3y is not None else _sf(f.get("yf_rev_growth")),
        "rev_cagr_5y": rev_cagr_5y,
        "ebitda_cagr_3y": ebitda_cagr_3y,
        "pat_cagr_3y": pat_cagr_3y,
        "pat_1y_yoy": pat_1y_yoy if pat_1y_yoy is not None else _sf(f.get("yf_earn_growth")),
        "earnings_accel": earnings_accel,
        "rev_growth_yrs": rev_growth_yrs,
        "pat_growth_yrs": pat_growth_yrs,
        "roe": roe_latest,
        "roe_3y_avg": roe_3y_avg,
        "roe_consistent_yrs": roe_consistent_yrs,
        "roce": roce_latest,
        "roce_3y_avg": roce_3y_avg,
        "roa": _sf(f.get("roa")),
        "opm_pct": _sf(f.get("operating_margins")),
        "opm_delta_pct": opm_delta_pct,
        "cfo_pat_ratio": cfo_pat_ratio,
        "fcf_positive": (latest_fcf > 0) if latest_fcf is not None else None,
        "fcf_pos_yrs": fcf_pos_yrs,
        "debt_eq": debt_eq,
        "debt_trend": debt_trend,
        "interest_coverage": interest_coverage,
        "promoter_holding_pct": _sf(f.get("held_pct_insiders")),
        "institutional_holding_pct": _sf(f.get("held_pct_institutions")),
    }
