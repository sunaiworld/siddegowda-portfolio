"""
Cross-sectional NSE 500 peer valuation, multi-multiple fair value blend,
and Margin of Safety classification.
Never invents a fair value when underlying earnings/book/EBITDA anchors are unreliable.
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


def evaluate_valuation(sym, cmp, f, ratios, nse_industry, peer_medians, median_1y_price=None):
    """
    Blends peer-anchored PE & EV/EBITDA multiples (or ROE-anchored P/B for lenders/insurers)
    to derive Fair Value, Upside %, and Margin of Safety %.
    """
    f = f or {}
    cmp_v = _sf(cmp)
    pe = _sf(f.get("pe"))
    fwd_pe = _sf(f.get("forward_pe"))
    pb = _sf(f.get("pb"))
    ev_ebitda = _sf(f.get("ev_ebitda"))
    ev_raw = _sf(f.get("ev"))
    mcap_cr = _sf(f.get("mcap_cr"))
    eps = _sf(f.get("eps"))
    bv = _sf(f.get("bv"))

    pm = (peer_medians or {}).get(nse_industry or "", {})
    peer_pe = pm.get("peer_pe")
    peer_pb = pm.get("peer_pb")
    peer_ev = pm.get("peer_ev_ebitda")

    is_fin = ratios.get("business_type") in ("FINANCIAL_LENDER", "FINANCIAL_INSURANCE")
    roe = ratios.get("roe_3y_avg") or ratios.get("roe")
    roce = ratios.get("roce_3y_avg") or ratios.get("roce") or roe or 0.0
    gr = ratios.get("pat_cagr_3y") or ratios.get("rev_cagr_3y") or 0.0

    # Modest quality adjustment (+/- 15%) around sector peer multiple
    adj = 1.0
    if roce >= 20.0 and gr >= 15.0:
        adj += 0.15
    elif roce < 10.0 or gr < 5.0:
        adj -= 0.15

    anchors = []
    if is_fin:
        if bv and bv > 0:
            target_pb = peer_pb if (peer_pb and 0.8 <= peer_pb <= 4.0) else 2.0
            if roe is not None and roe > 0:
                roe_pb = max(0.8, min(3.5, roe / 8.5))
                target_pb = 0.4 * target_pb + 0.6 * roe_pb
            anchors.append(target_pb * bv)
        if eps and eps > 0 and pe and pe > 0:
            base_fin_pe = peer_pe if (peer_pe and 8.0 <= peer_pe <= 35.0) else 16.0
            anchors.append(base_fin_pe * adj * eps)
    else:
        if eps and eps > 0:
            base_pe = min(max(peer_pe, 8.0), 55.0) if (peer_pe and peer_pe >= 8.0) else 22.0
            anchors.append(max(8.0, base_pe * adj) * eps)
        if (
            ev_ebitda and 2.0 < ev_ebitda < 95.0
            and peer_ev and peer_ev >= 4.0
            and ev_raw and ev_raw > 0
            and mcap_cr and mcap_cr > 0
            and cmp_v and cmp_v > 0
        ):
            capped_peer_ev = min(peer_ev, 38.0)
            ev_cr = ev_raw / 1e7
            net_debt_cr = ev_cr - mcap_cr
            ebitda_cr = ev_cr / ev_ebitda
            fair_mcap_cr = ebitda_cr * (capped_peer_ev * adj) - net_debt_cr
            if fair_mcap_cr > 0:
                anchors.append(cmp_v * (fair_mcap_cr / mcap_cr))

    fair_value = round(statistics.mean(anchors), 2) if anchors else None

    upside_pct = None
    margin_of_safety_pct = None
    if fair_value and fair_value > 0 and cmp_v and cmp_v > 0:
        upside_pct = round((fair_value - cmp_v) / cmp_v * 100.0, 2)
        margin_of_safety_pct = round((fair_value - cmp_v) / fair_value * 100.0, 2)

    verdict = "N/A"
    if margin_of_safety_pct is not None:
        if margin_of_safety_pct >= 12.0:
            verdict = "Undervalued"
        elif margin_of_safety_pct >= -15.0:
            verdict = "Fair"
        else:
            verdict = "Expensive"
    elif is_fin and pb is not None:
        ref_pb = peer_pb or 2.2
        verdict = "Undervalued" if pb <= ref_pb * 0.85 else ("Fair" if pb <= ref_pb * 1.15 else "Expensive")
    elif pe is not None and pe > 0 and peer_pe:
        verdict = "Undervalued" if pe <= peer_pe * 0.85 else ("Fair" if pe <= peer_pe * 1.20 else "Expensive")

    # Valuation vs stock's own 1Y price / forward earnings multiple history
    own_hist_diff_pct = None
    own_hist_val = "N/A"
    if cmp_v and cmp_v > 0 and median_1y_price and median_1y_price > 0:
        own_hist_diff_pct = round((cmp_v - median_1y_price) / median_1y_price * 100.0, 1)
        fwd_decompression = bool(pe and fwd_pe and pe > 0 and 0 < fwd_pe <= pe * 0.85)
        if own_hist_diff_pct <= -8.0 or (fwd_decompression and own_hist_diff_pct <= 5.0):
            own_hist_val = "Discount"
        elif own_hist_diff_pct >= 18.0 and not fwd_decompression:
            own_hist_val = "Premium"
        else:
            own_hist_val = "In-Line"
    elif pe and fwd_pe and pe > 0 and fwd_pe > 0:
        own_hist_val = "Discount" if fwd_pe <= pe * 0.82 else ("Premium" if fwd_pe >= pe * 1.15 else "In-Line")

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
        "margin_of_safety_pct": margin_of_safety_pct,
        "own_hist_val": own_hist_val,
        "own_hist_diff_pct": own_hist_diff_pct,
        "valuation_verdict": verdict,
    }
