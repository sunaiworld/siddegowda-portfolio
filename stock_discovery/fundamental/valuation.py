"""
Cross-sectional NSE 500 peer valuation, fair value cross-check, and valuation grading.
Uses peer medians across the NSE 500 sector group + multiple/DCF fair value range.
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


def compute_sector_peer_medians(universe_records, fund_map):
    """Compute cross-sectional median PE, P/B, and EV/EBITDA per NSE Industry."""
    buckets = {}
    for rec in universe_records:
        sym = rec["Symbol"]
        ind_name = rec.get("Industry") or "Other"
        f = fund_map.get(sym) or {}
        if not f:
            continue
        b = buckets.setdefault(ind_name, {"pe": [], "pb": [], "ev_ebitda": []})
        pe = _sf(f.get("pe"))
        pb = _sf(f.get("pb"))
        ev_eb = _sf(f.get("ev_ebitda"))
        if pe and 2.0 < pe < 120.0:
            b["pe"].append(pe)
        if pb and 0.2 < pb < 40.0:
            b["pb"].append(pb)
        if ev_eb and 2.0 < ev_eb < 60.0:
            b["ev_ebitda"].append(ev_eb)

    medians = {}
    for ind_name, vals in buckets.items():
        medians[ind_name] = {
            "peer_pe": round(statistics.median(vals["pe"]), 2) if vals["pe"] else None,
            "peer_pb": round(statistics.median(vals["pb"]), 2) if vals["pb"] else None,
            "peer_ev_ebitda": round(statistics.median(vals["ev_ebitda"]), 2) if vals["ev_ebitda"] else None,
            "peer_count": max(len(vals["pe"]), len(vals["pb"])),
        }
    return medians


def evaluate_valuation(sym, cmp, f, ratios, nse_industry, peer_medians):
    """
    Evaluates PE/PB vs NSE 500 sector peer medians, EV/EBITDA, and conservative
    EPS/BV fair value estimate. Returns valuation metrics dict.
    """
    f = f or {}
    cmp_v = _sf(cmp)
    pe = _sf(f.get("pe"))
    fwd_pe = _sf(f.get("forward_pe"))
    pb = _sf(f.get("pb"))
    ev_ebitda = _sf(f.get("ev_ebitda"))
    eps = _sf(f.get("eps"))
    bv = _sf(f.get("bv"))

    pm = (peer_medians or {}).get(nse_industry or "", {})
    peer_pe = pm.get("peer_pe")
    peer_pb = pm.get("peer_pb")
    peer_ev = pm.get("peer_ev_ebitda")

    is_fin = ratios.get("business_type") in ("FINANCIAL_LENDER", "FINANCIAL_INSURANCE")
    roe = ratios.get("roe_3y_avg") or ratios.get("roe")

    fair_value = None
    if is_fin and bv and bv > 0:
        target_pb = peer_pb if (peer_pb and 0.8 <= peer_pb <= 4.0) else 2.0
        if roe is not None and roe > 0:
            roe_pb = max(0.8, min(3.5, roe / 8.5))
            target_pb = 0.4 * target_pb + 0.6 * roe_pb
        fair_value = round(target_pb * bv, 2)
    elif eps and eps > 0:
        base_pe = peer_pe if (peer_pe and 8.0 <= peer_pe <= 45.0) else 22.0
        roce = ratios.get("roce_3y_avg") or ratios.get("roce") or roe or 0.0
        gr = ratios.get("pat_cagr_3y") or ratios.get("rev_cagr_3y") or 0.0
        adj = 1.0
        if roce >= 20.0 and gr >= 15.0:
            adj += 0.15
        elif roce < 10.0 or gr < 5.0:
            adj -= 0.15
        fair_value = round(max(8.0, base_pe * adj) * eps, 2)

    upside_pct = None
    if fair_value and cmp_v and cmp_v > 0:
        upside_pct = round((fair_value - cmp_v) / cmp_v * 100.0, 2)

    # Valuation verdict
    verdict = "N/A"
    if is_fin and pb is not None:
        ref_pb = peer_pb or 2.2
        if upside_pct is not None:
            verdict = "Undervalued" if upside_pct >= 12.0 else ("Fair" if upside_pct >= -12.0 else "Expensive")
        else:
            verdict = "Undervalued" if pb <= ref_pb * 0.85 else ("Fair" if pb <= ref_pb * 1.15 else "Expensive")
    elif pe is not None and pe > 0:
        if upside_pct is not None:
            verdict = "Undervalued" if upside_pct >= 15.0 else ("Fair" if upside_pct >= -15.0 else "Expensive")
        elif peer_pe:
            verdict = "Undervalued" if pe <= peer_pe * 0.85 else ("Fair" if pe <= peer_pe * 1.2 else "Expensive")

    return {
        "pe": round(pe, 2) if pe is not None else None,
        "forward_pe": round(fwd_pe, 2) if fwd_pe is not None else None,
        "pb": round(pb, 2) if pb is not None else None,
        "ev_ebitda": round(ev_ebitda, 2) if (ev_ebitda is not None and not is_fin) else None,
        "peer_pe": peer_pe,
        "peer_pb": peer_pb,
        "peer_ev_ebitda": peer_ev if not is_fin else None,
        "fair_value": fair_value,
        "upside_pct": upside_pct,
        "valuation_verdict": verdict,
    }
