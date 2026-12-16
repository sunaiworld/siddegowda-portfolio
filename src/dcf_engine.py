"""
Intrinsic DCF Valuation Engine (INR Per Share)
==============================================
Computes a consistent, company-specific Discounted Cash Flow (DCF) intrinsic
value per share in INR for equities in GITHUB DATA and watchlists.

Two-Track Methodology:
1. Operating Companies (Track A — 10-Year Two-Stage FCFF Model):
   Used for non-financial operating businesses (QUALITY_GROWTH, CONSUMER_STAPLES,
   CONSUMER_DISCRETIONARY, INDUSTRIAL_CAPEX, COMMODITY_CYCLICAL, DEFAULT) and
   asset-light fee-based capital-market firms (e.g. CAMS, CDSL, HDFCAMC) with
   positive operating cash flow and low financial leverage.
   - Base revenue, normalized operating margin (blended latest + multi-year median),
     and effective tax rate from annual income statements.
   - Company-specific Stage-1 revenue growth (historical CAGR + recent YoY + earnings
     growth, subject to sector/archetype bounds), fading linearly over Years 6-10 to
     an India-anchored terminal growth rate.
   - Reinvestment driven by company ROIC (NOPAT / Invested Capital) and historical net
     capex intensity ((|Capex| - D&A) / NOPAT), reverting toward competitive terminal
     ROIC in perpetuity.
   - Discounted at company-specific WACC (India 10Y risk-free 7.0% + Blume-adjusted
     domestic Nifty Beta * 5.5% ERP for cost of equity; interest-expense/debt cost
     of debt after tax).
   - Enterprise Value + Cash & ST Investments - Total Debt - Minority Interest,
     divided by shares outstanding -> INR per share.

2. Financial Institutions (Track B — 10-Year Excess Return / Residual Income DCF):
   Used for Banks (FINANCIAL_BANK), NBFCs (FINANCIAL_NBFC), Insurance
   (FINANCIAL_INSURANCE), and leveraged/margin-lending brokerages
   (FINANCIAL_CAPITAL_MARKETS with Debt/Equity > 0.5 or OCF <= 0).
   Standard FCFF fails for lenders/insurers because deposits/debt are raw
   operating capital and loan-book expansion creates negative operating cash flow.
   - Starts from Book Value per Share (BVPS).
   - Projects 10-year Return on Equity (ROE) vs domestic CAPM Cost of Equity (Ke),
     compounding Book Value via retention (1 - payout ratio) and fading toward
     sustainable terminal ROE and perpetuity growth.
   - Intrinsic Value = BVPS_0 + PV(Excess Equity Returns 1..10) + PV(Terminal Excess Return).

Guardrails:
- Returns "N/A" for ETFs, non-INR securities, missing share counts, negative
  normalized operating margins/ROE, missing financial history, or negative
  implied equity value. Never copies Fair Val and never invents a price.
"""

import logging
import math
import statistics

log = logging.getLogger("portfolio")

RF_INDIA = 0.070   # ~7.0% Indian 10Y G-Sec yield
ERP_INDIA = 0.055  # ~5.5% India equity risk premium

_DEFAULT_BETA = {
    "CONSUMER_STAPLES":          0.75,
    "FINANCIAL_INSURANCE":       0.85,
    "QUALITY_GROWTH":            0.95,
    "FINANCIAL_BANK":            1.00,
    "CONSUMER_DISCRETIONARY":    1.05,
    "INDUSTRIAL_CAPEX":          1.10,
    "FINANCIAL_NBFC":            1.15,
    "FINANCIAL_CAPITAL_MARKETS": 1.15,
    "COMMODITY_CYCLICAL":        1.25,
    "DEFAULT":                   1.00,
}

_TERMINAL_GROWTH = {
    "QUALITY_GROWTH":            0.055,
    "CONSUMER_STAPLES":          0.055,
    "FINANCIAL_NBFC":            0.055,
    "CONSUMER_DISCRETIONARY":    0.050,
    "INDUSTRIAL_CAPEX":          0.050,
    "FINANCIAL_CAPITAL_MARKETS": 0.050,
    "FINANCIAL_BANK":            0.050,
    "FINANCIAL_INSURANCE":       0.050,
    "COMMODITY_CYCLICAL":        0.040,
    "DEFAULT":                   0.050,
}

_GROWTH_BOUNDS = {
    "COMMODITY_CYCLICAL":        (-0.03, 0.12),
    "CONSUMER_STAPLES":          (0.02,  0.14),
    "INDUSTRIAL_CAPEX":          (-0.02, 0.20),
    "CONSUMER_DISCRETIONARY":    (-0.02, 0.20),
    "QUALITY_GROWTH":            (-0.02, 0.20),
    "FINANCIAL_CAPITAL_MARKETS": (-0.02, 0.18),
    "DEFAULT":                   (-0.02, 0.18),
}

_KNOWN_ETF_SYMBOLS = {
    "NIFTYBEES", "BANKBEES", "ITBEES", "GOLDBEES", "SILVERBEES", "JUNIORBEES",
    "CPSEETF", "ICICIB22", "SETFNIF50", "MON100", "MOM100", "HDFCMOMENT",
    "HDFCSML250", "MAHKTECH", "IT",
}


def _sf(v):
    if v is None or v == "":
        return None
    try:
        val = float(v)
        if math.isnan(val) or math.isinf(val):
            return None
        return val
    except (TypeError, ValueError):
        return None


def _clamp(v, lo, hi):
    return max(lo, min(hi, v))


def _na(reason, method="N/A"):
    return {
        "dcf_price": None,
        "dcf_display": "N/A",
        "method": method,
        "wacc_pct": None,
        "ke_pct": None,
        "growth_pct": None,
        "terminal_growth_pct": None,
        "reason": reason,
    }


def _resolve_shares(cmp_v, f):
    sh = _sf(f.get("shares_outstanding"))
    if sh and sh > 0:
        return sh
    mcap_cr = _sf(f.get("mcap_cr"))
    if mcap_cr and mcap_cr > 0 and cmp_v and cmp_v > 0:
        return (mcap_cr * 10_000_000.0) / cmp_v
    return None


def _compute_cost_of_equity(archetype, f, tech):
    raw_beta = _sf((tech or {}).get("beta_nifty"))
    if raw_beta is None or raw_beta <= 0:
        fb = _sf(f.get("beta"))
        if fb is not None and 0.30 <= fb <= 2.50:
            raw_beta = fb
        else:
            raw_beta = _DEFAULT_BETA.get(archetype, 1.00)
    adj_beta = _clamp(0.67 * raw_beta + 0.33 * 1.0, 0.65, 1.55)
    return RF_INDIA + adj_beta * ERP_INDIA


def _sorted_year_items(hist_dict):
    if not isinstance(hist_dict, dict):
        return []
    out = []
    for k, v in hist_dict.items():
        fv = _sf(v)
        if fv is not None:
            out.append((str(k), fv))
    out.sort(key=lambda x: x[0])
    return out


def _calculate_excess_return_dcf(sym, cmp_v, shares, f, ke, archetype):
    """Track B: 10-year Excess Return (Residual Income) model for financial institutions."""
    bv = _sf(f.get("bv"))
    eq = _sf(f.get("stockholders_equity"))
    bvps = bv if (bv and bv > 0) else (eq / shares if (eq and eq > 0 and shares > 0) else None)
    if not bvps or bvps <= 0:
        return _na("Missing or non-positive book value per share", method="Excess Return DCF")

    roe_pct = _sf(f.get("roe"))
    ni_items = _sorted_year_items(f.get("ni_history"))
    roe_samples = []
    if roe_pct is not None:
        roe_samples.append(roe_pct / 100.0)
    if eq and eq > 0 and ni_items:
        for _, ni_v in ni_items[-3:]:
            roe_samples.append(ni_v / eq)

    if not roe_samples:
        return _na("Missing ROE / earnings data for financial institution", method="Excess Return DCF")

    if roe_pct is not None and len(roe_samples) >= 2:
        roe0 = 0.65 * (roe_pct / 100.0) + 0.35 * statistics.median(roe_samples)
    else:
        roe0 = roe_samples[0]

    if roe0 <= 0:
        return _na(f"Non-positive normalized ROE ({roe0 * 100:.1f}%)", method="Excess Return DCF")

    roe0 = _clamp(roe0, 0.005, 0.35)

    payout_pct = _sf(f.get("payout_ratio"))
    if payout_pct is not None:
        payout = _clamp(payout_pct / 100.0, 0.0, 0.60)
    else:
        div_rate = _sf(f.get("div_rate"))
        eps = _sf(f.get("eps"))
        if div_rate is not None and eps and eps > 0:
            payout = _clamp(div_rate / eps, 0.0, 0.60)
        else:
            payout = 0.20

    retention = 1.0 - payout
    # Do not force negative-spread capital compounding when ROE < Ke
    g_bv = _clamp(roe0 * retention, 0.0 if roe0 < ke else 0.04, 0.20)
    g_inf_base = min(_TERMINAL_GROWTH.get(archetype, 0.050), ke - 0.030)
    roe_term = _clamp(0.50 * roe0 + 0.50 * (ke + 0.020), 0.06, 0.22)
    g_inf = min(g_inf_base, max(0.0, roe_term * retention))

    bv_t = bvps
    pv_er = 0.0
    for t in range(1, 11):
        if t <= 5:
            roe_t = roe0
            g_t = g_bv
        else:
            frac = (t - 5) / 5.0
            roe_t = roe0 + (roe_term - roe0) * frac
            g_t = g_bv + (g_inf - g_bv) * frac
        er_t = bv_t * (roe_t - ke)
        pv_er += er_t / ((1.0 + ke) ** t)
        bv_t = bv_t * (1.0 + g_t)

    tv_er = (bv_t * (roe_term - ke)) / (ke - g_inf)
    dcf_ps = bvps + pv_er + tv_er / ((1.0 + ke) ** 10)
    if dcf_ps <= 0 or math.isnan(dcf_ps) or math.isinf(dcf_ps):
        return _na("Implied Excess Return equity value is non-positive", method="Excess Return DCF")

    dcf_rounded = round(dcf_ps, 2)
    return {
        "dcf_price": dcf_rounded,
        "dcf_display": dcf_rounded,
        "method": "Excess Return DCF",
        "wacc_pct": None,
        "ke_pct": round(ke * 100.0, 2),
        "growth_pct": round(g_bv * 100.0, 2),
        "terminal_growth_pct": round(g_inf * 100.0, 2),
        "reason": "",
    }


def _calculate_fcff_dcf(sym, cmp_v, shares, f, ke, rev_gr, archetype):
    """Track A: 10-year Two-Stage FCFF DCF model for operating companies."""
    rev_items = _sorted_year_items(f.get("rev_history"))
    ebit_items = _sorted_year_items(f.get("ebit_history"))
    if not ebit_items:
        ebit_items = _sorted_year_items(f.get("op_inc_history"))

    rev_map = {yr: val for yr, val in rev_items if val > 0}
    ebit_map = dict(ebit_items)
    common_yrs = sorted(set(rev_map.keys()) & set(ebit_map.keys()))

    if common_yrs:
        r0 = rev_map[common_yrs[-1]]
        margins = [ebit_map[y] / rev_map[y] for y in common_yrs]
        m_latest = margins[-1]
        m_med = statistics.median(margins)
        m_start = 0.65 * m_latest + 0.35 * m_med
        m_target = m_med
    elif rev_items and rev_items[-1][1] > 0 and _sf(f.get("operating_margins")) is not None:
        r0 = rev_items[-1][1]
        op_m = _sf(f.get("operating_margins")) / 100.0
        m_start = op_m
        m_target = op_m
    else:
        return _na("Insufficient annual revenue/operating income history", method="FCFF DCF")

    if r0 <= 0:
        return _na("Non-positive base revenue", method="FCFF DCF")
    if m_start <= 0 and m_target <= 0:
        return _na("Negative normalized operating margin", method="FCFF DCF")

    m_start = max(m_start, 0.005)
    m_target = max(m_target, 0.005)

    # Effective tax rate
    tax_r = _sf(f.get("eff_tax_rate"))
    if tax_r is None:
        tax_r = 0.2517
    tax_r = _clamp(tax_r, 0.15, 0.35)

    # Company-specific Stage-1 revenue growth
    growth_signals = []
    if len(rev_items) >= 2 and rev_items[0][1] > 0 and rev_items[-1][1] > 0:
        n_yrs = len(rev_items) - 1
        cagr = (rev_items[-1][1] / rev_items[0][1]) ** (1.0 / n_yrs) - 1.0
        growth_signals.append((cagr, 0.45))

    eff_rev_gr = _sf(rev_gr)
    if eff_rev_gr is None:
        eff_rev_gr = _sf(f.get("yf_rev_growth"))
    if eff_rev_gr is not None:
        growth_signals.append((eff_rev_gr / 100.0, 0.35))

    earn_gr = _sf(f.get("earnings_growth"))
    if earn_gr is not None:
        growth_signals.append((_clamp(earn_gr / 100.0, -0.10, 0.25), 0.20))

    if growth_signals:
        wt_sum = sum(w for _, w in growth_signals)
        g_raw = sum(g * w for g, w in growth_signals) / wt_sum
    else:
        g_raw = 0.08

    lo_g, hi_g = _GROWTH_BOUNDS.get(archetype, _GROWTH_BOUNDS["DEFAULT"])
    g_init = _clamp(g_raw, lo_g, hi_g)

    # WACC: Equity Market Cap + Debt
    debt = _sf(f.get("bs_total_debt"))
    if debt is None:
        debt = _sf(f.get("total_debt")) or 0.0
    debt = max(0.0, debt)

    cash = _sf(f.get("bs_cash"))
    if cash is None:
        cash = _sf(f.get("total_cash")) or 0.0
    cash = max(0.0, cash)

    minority = max(0.0, _sf(f.get("minority_interest")) or 0.0)

    int_exp = _sf(f.get("interest_expense")) or 0.0
    kd_pre = _clamp(abs(int_exp) / debt, 0.065, 0.140) if (debt > 0 and int_exp > 0) else 0.085
    kd_after = kd_pre * (1.0 - tax_r)

    mcap = cmp_v * shares if (cmp_v and cmp_v > 0) else ((_sf(f.get("mcap_cr")) or 0.0) * 10_000_000.0)
    if mcap <= 0:
        return _na("Missing market capitalization for WACC weighting", method="FCFF DCF")

    total_cap = mcap + debt
    wacc = _clamp((mcap / total_cap) * ke + (debt / total_cap) * kd_after, 0.090, 0.160)
    g_inf = min(_TERMINAL_GROWTH.get(archetype, 0.050), wacc - 0.030)

    # Invested Capital & ROIC
    ic = _sf(f.get("invested_capital"))
    if ic is None:
        eq = _sf(f.get("stockholders_equity"))
        if eq is not None:
            ic = eq + debt - cash
    nopat0 = r0 * m_start * (1.0 - tax_r)
    if ic is not None:
        ic_eff = max(ic, r0 * 0.15)
        roic = _clamp(nopat0 / ic_eff, 0.06, 0.55)
    else:
        roe_pct = _sf(f.get("roe"))
        roic = _clamp(roe_pct / 100.0, 0.08, 0.45) if roe_pct else 0.15

    # Historical net capex reinvestment ratio when available
    capex_map = dict(_sorted_year_items(f.get("capex_history")))
    da_map = dict(_sorted_year_items(f.get("da_history")))
    reinv_hist = None
    if capex_map and da_map and nopat0 > 0:
        ratios = []
        for yr in sorted(set(capex_map.keys()) & set(da_map.keys()))[-3:]:
            net_capex = abs(capex_map[yr]) - da_map[yr]
            ratios.append(_clamp(net_capex / nopat0, 0.0, 0.85))
        if ratios:
            reinv_hist = statistics.median(ratios)

    rev_t = r0
    nopat_t = nopat0
    pv_fcff = 0.0
    for t in range(1, 11):
        if t <= 5:
            g_t = g_init
            m_t = m_start + (m_target - m_start) * (t / 5.0)
        else:
            frac = (t - 5) / 5.0
            g_t = g_init + (g_inf - g_init) * frac
            m_t = m_target
        rev_t = rev_t * (1.0 + g_t)
        nopat_t = rev_t * m_t * (1.0 - tax_r)
        reinv_growth = _clamp(max(g_t, 0.0) / roic, 0.05, 0.80)
        reinv_t = (0.70 * reinv_growth + 0.30 * reinv_hist) if reinv_hist is not None else reinv_growth
        fcff_t = nopat_t * (1.0 - reinv_t)
        pv_fcff += fcff_t / ((1.0 + wacc) ** t)

    # Competitive ROIC fade in terminal perpetuity
    roic_term = _clamp(0.50 * roic + 0.50 * max(wacc + 0.030, 0.140), wacc + 0.015, 0.300)
    reinv_term = g_inf / roic_term
    fcff_term = nopat_t * (1.0 + g_inf) * (1.0 - reinv_term)
    tv = fcff_term / (wacc - g_inf)

    ev = pv_fcff + tv / ((1.0 + wacc) ** 10)
    equity_val = ev + cash - debt - minority
    if equity_val <= 0 or math.isnan(equity_val) or math.isinf(equity_val):
        return _na("Implied FCFF equity value is non-positive (debt exceeds EV)", method="FCFF DCF")

    dcf_ps = round(equity_val / shares, 2)
    return {
        "dcf_price": dcf_ps,
        "dcf_display": dcf_ps,
        "method": "FCFF DCF",
        "wacc_pct": round(wacc * 100.0, 2),
        "ke_pct": round(ke * 100.0, 2),
        "growth_pct": round(g_init * 100.0, 2),
        "terminal_growth_pct": round(g_inf * 100.0, 2),
        "reason": "",
    }


def calculate_dcf_value(sym, cmp, f=None, tech=None, rev_gr=None, archetype="DEFAULT"):
    """
    Calculate DCF-based intrinsic value per share in INR for `sym`.

    Returns dict:
        {
            "dcf_price": float | None,
            "dcf_display": float | "N/A",
            "method": "FCFF DCF" | "Excess Return DCF" | "N/A",
            "wacc_pct": float | None,
            "ke_pct": float | None,
            "growth_pct": float | None,
            "terminal_growth_pct": float | None,
            "reason": str,
        }
    """
    f = f or {}
    tech = tech or {}
    sym_u = str(sym or "").strip().upper()
    cmp_v = _sf(cmp)

    is_etf = (
        archetype == "ETF"
        or sym_u in _KNOWN_ETF_SYMBOLS
        or "BEES" in sym_u
        or sym_u.endswith("ETF")
    )
    if is_etf:
        return _na("ETF / index basket without company cash flows")

    currency = str(f.get("currency") or "INR").strip().upper()
    if currency != "INR":
        return _na(f"Trading currency {currency} is not INR")

    shares = _resolve_shares(cmp_v, f)
    if not shares or shares <= 0:
        return _na("Shares outstanding unavailable")

    ke = _compute_cost_of_equity(archetype, f, tech)

    # Financial institutions use Excess Return (Residual Income) Equity DCF;
    # fee-based asset-light capital market firms (e.g. CAMS, CDSL) use FCFF unless leveraged/neg-OCF.
    eq = _sf(f.get("stockholders_equity"))
    debt = _sf(f.get("bs_total_debt"))
    if debt is None:
        debt = _sf(f.get("total_debt")) or 0.0
    ocf = _sf(f.get("ocf"))
    if ocf is None:
        ocf_items = _sorted_year_items(f.get("ocf_history"))
        ocf = ocf_items[-1][1] if ocf_items else None

    is_fin_institution = archetype in ("FINANCIAL_BANK", "FINANCIAL_NBFC", "FINANCIAL_INSURANCE")
    is_leveraged_cap_mkt = (
        archetype == "FINANCIAL_CAPITAL_MARKETS"
        and ((eq and eq > 0 and debt / eq > 0.50) or (ocf is not None and ocf <= 0))
    )

    if is_fin_institution or is_leveraged_cap_mkt:
        return _calculate_excess_return_dcf(sym_u, cmp_v, shares, f, ke, archetype)
    return _calculate_fcff_dcf(sym_u, cmp_v, shares, f, ke, rev_gr, archetype)
