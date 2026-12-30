"""
10-Factor Investment Decision Engine aligned with Akshat Shrivastava's principles.

Explicitly separates:
  - Verified Akshat principles (reference rules)
  - Independent market data (inputs)
  - Decision classification & transparent reasoning (AI evaluation)

NEVER auto-classifies a stock as a buy based on a single indicator.
"""

from __future__ import annotations

from typing import Any


def _num(val: Any) -> float | None:
    if val is None or val == "" or val == "N/A":
        return None
    try:
        f = float(val)
        return None if (f != f) else f  # NaN guard
    except (TypeError, ValueError):
        return None


def evaluate_investment(item: dict[str, Any], market_regime: str = "Neutral / Consolidating") -> dict[str, Any]:
    """
    Evaluate a stock or ETF across the 10 required research dimensions.

    Returns dict with:
      - classification (one of the 7 exact DECISION_CLASSES)
      - score (0-100 composite research attractiveness, None if insufficient data)
      - factors (dict of 10 concise assessments)
      - reasoning (transparent summary explaining BOTH positives and risks)
      - style_fit ("Long-Term Investing" | "Swing Trading" | "Both" | "Wait / Watch")
    """
    pe = _num(item.get("current_pe"))
    fwd_pe = _num(item.get("forward_pe"))
    hist_pe = _num(item.get("historical_pe"))
    peg = _num(item.get("peg"))
    if peg is None and fwd_pe is not None:
        eg = _num(item.get("earnings_growth_pct"))
        if eg is not None and eg > 0:
            peg = round(fwd_pe / eg, 2)
    eg = _num(item.get("earnings_growth_pct"))
    rev_g = _num(item.get("revenue_growth_pct"))
    roe = _num(item.get("roe_pct"))
    roce = _num(item.get("roce_pct"))
    dte = _num(item.get("debt_to_equity"))
    fcf = _num(item.get("free_cash_flow"))
    cmp_val = _num(item.get("cmp"))
    rsi = _num(item.get("rsi_14"))
    pct_from_high = _num(item.get("pct_from_52w_high"))
    pct_vs_200dma = _num(item.get("pct_vs_200dma"))
    rr = _num(item.get("risk_reward"))
    geo = (item.get("geo") or "India").strip()
    sector = (item.get("sector") or "").strip()
    consolidation = (item.get("consolidation_status") or "").strip()
    is_financial = "financial" in sector.lower() or "bank" in sector.lower()

    # Check data sufficiency first
    core_present = sum(x is not None for x in (cmp_val, pe, rev_g, roe, pct_from_high))
    if core_present < 2 or cmp_val is None:
        return {
            "classification": "Avoid / Insufficient Data",
            "score": None,
            "style_fit": "Insufficient Data",
            "factors": {
                "1_valuation": "Insufficient data",
                "2_fundamentals": "Insufficient data",
                "3_growth_vs_val": "Insufficient data",
                "4_consolidation": "Insufficient data",
                "5_market_regime": market_regime,
                "6_fx_inflation": "USD hedge" if geo == "US" else "INR depreciation & inflation risk",
                "7_downside": "Cannot estimate reliably",
                "8_lt_return": "Cannot estimate reliably",
                "9_style_fit": "None until verified",
                "10_akshat_match": "Missing financial inputs",
            },
            "reasoning": "Core valuation/fundamental inputs missing — never act on incomplete data.",
        }

    positives: list[str] = []
    warnings: list[str] = []
    score = 50.0

    # 1. Valuation attractiveness (context-aware: forward PE vs trailing, vs historical PE, not one universal threshold!)
    val_label = "Fair / Mixed"
    effective_pe = fwd_pe if (fwd_pe is not None and fwd_pe > 0) else pe
    if effective_pe is not None and effective_pe > 0:
        if hist_pe and hist_pe > 0:
            ratio = effective_pe / hist_pe
            if ratio <= 0.80:
                score += 14
                val_label = f"Discounted ({effective_pe:.1f} vs hist {hist_pe:.1f})"
                positives.append(f"Trading {round((1-ratio)*100)}% below historical PE")
            elif ratio <= 1.05:
                score += 6
                val_label = f"Reasonable ({effective_pe:.1f} vs hist {hist_pe:.1f})"
            elif ratio <= 1.25:
                score -= 8
                val_label = f"Mildly Rich ({effective_pe:.1f} vs hist {hist_pe:.1f})"
                warnings.append("Valuation above historical median")
            else:
                score -= 18
                val_label = f"Overvalued ({effective_pe:.1f} vs hist {hist_pe:.1f})"
                warnings.append("Significantly above historical PE")
        else:
            if peg is not None and 0 < peg <= 1.2:
                score += 10
                val_label = f"Growth-supported (PE {effective_pe:.1f}, PEG {peg:.2f})"
                positives.append(f"PEG {peg:.2f} supports valuation")
            elif peg is not None and peg > 2.2:
                score -= 12
                val_label = f"Rich vs growth (PE {effective_pe:.1f}, PEG {peg:.2f})"
                warnings.append(f"Elevated PEG ({peg:.2f})")
            elif effective_pe >= 55 and (eg is None or eg < 20):
                score -= 14
                val_label = f"High PE ({effective_pe:.1f}) without matching growth"
                warnings.append("High PE without 20%+ earnings growth")
            elif effective_pe <= 22:
                score += 8
                val_label = f"Moderate PE ({effective_pe:.1f})"
            else:
                val_label = f"Context-dependent PE ({effective_pe:.1f})"
    elif pe is not None and pe <= 0:
        score -= 20
        val_label = "Loss-making / negative PE"
        warnings.append("Negative earnings — speculative risk")

    # 2. Business quality / fundamentals
    fund_flags = []
    fund_strong = 0
    if roe is not None:
        if roe >= 18:
            score += 8
            fund_strong += 1
            fund_flags.append(f"ROE {roe:.1f}%")
        elif roe >= 12:
            score += 3
            fund_flags.append(f"ROE {roe:.1f}%")
        elif roe < 8:
            score -= 8
            warnings.append(f"Low ROE ({roe:.1f}%)")
    if roce is not None:
        if roce >= 20:
            score += 5
            fund_strong += 1
            fund_flags.append(f"ROCE {roce:.1f}%")
        elif roce < 10 and not is_financial:
            score -= 5
    if dte is not None and not is_financial:
        if dte > 1.5:
            score -= 10
            warnings.append(f"High debt/equity ({dte:.2f}x)")
        elif dte <= 0.5:
            score += 4
            fund_strong += 1
    if fcf is not None:
        if fcf > 0:
            score += 4
            fund_strong += 1
        elif not is_financial:
            score -= 6
            warnings.append("Negative free cash flow")
    if rev_g is not None and rev_g >= 12:
        score += 5
        fund_strong += 1
        positives.append(f"Solid revenue growth ({rev_g:.1f}%)")
    elif rev_g is not None and rev_g < 0:
        score -= 10
        warnings.append(f"Contracting revenue ({rev_g:.1f}%)")

    fund_label = (
        f"Strong ({', '.join(fund_flags[:2]) or 'quality metrics'})"
        if fund_strong >= 3
        else (f"Mixed ({', '.join(fund_flags[:2])})" if fund_flags else "Moderate / incomplete")
    )

    # 3. Earnings growth vs valuation
    if peg is not None and peg > 0:
        if peg <= 1.25:
            g_label = f"Attractive PEG {peg:.2f} (growth justifies PE)"
            positives.append(g_label)
        elif peg <= 2.0:
            g_label = f"Fair PEG {peg:.2f}"
        else:
            g_label = f"Stretched PEG {peg:.2f}"
            warnings.append(g_label)
    elif eg is not None:
        g_label = f"Earnings growth {eg:.1f}% (no forward PEG)"
    else:
        g_label = "Earnings growth data unavailable"

    # 4. Consolidation vs extended
    if pct_from_high is not None and pct_vs_200dma is not None:
        if pct_from_high <= -15 and (rsi is not None and rsi <= 45):
            score += 7
            cons_label = f"Pullback/Oversold ({pct_from_high:.1f}% from 52W high, RSI {rsi:.0f})"
            positives.append("Meaningful pullback from highs")
        elif -18 <= pct_from_high <= -5 and abs(pct_vs_200dma) <= 10:
            score += 5
            cons_label = f"Consolidating near 200DMA ({pct_from_high:.1f}% off high)"
            positives.append("Healthy consolidation zone")
        elif pct_vs_200dma > 22 and (rsi is not None and rsi >= 68):
            score -= 10
            cons_label = f"Extended (+{pct_vs_200dma:.1f}% vs 200DMA, RSI {rsi:.0f})"
            warnings.append("Excessively extended above 200DMA — avoid chasing")
        else:
            cons_label = consolidation or f"{pct_from_high:.1f}% off 52W high"
    else:
        cons_label = consolidation or "Price structure data limited"

    # 5. Market regime context
    if "bear" in market_regime.lower() or "correction" in market_regime.lower():
        regime_label = f"{market_regime} — stagger entries in dips"
    else:
        regime_label = market_regime

    # 6. Currency & inflation exposure
    if geo == "US":
        fx_label = "USD earner — natural hedge against INR depreciation & India inflation"
        score += 3
    elif "information technology" in sector.lower():
        fx_label = "INR stock with USD export revenues (partial currency hedge)"
    else:
        fx_label = "INR domestic — must beat ~5.5-9% inflation + ~4% INR depreciation hurdle"

    # 7. Downside risk
    high_risk_flags = len([w for w in warnings if any(k in w.lower() for k in ("loss", "high debt", "contracting", "negative free cash", "significantly above"))])
    if high_risk_flags >= 2:
        downside_label = "Elevated (multiple fundamental/valuation flags)"
    elif pct_vs_200dma is not None and pct_vs_200dma > 20:
        downside_label = "Mean-reversion pullback risk (15-25%)"
    elif is_financial:
        downside_label = "Credit-cycle & NIM compression risk"
    else:
        downside_label = "Moderate (sector/valuation-dependent)"

    # 8. Expected long-term return framing (heuristic range, not a guarantee)
    if effective_pe is not None and eg is not None and eg > 0:
        base_ret = min(22.0, max(6.0, eg * 0.85))
        if hist_pe and hist_pe > 0 and effective_pe > hist_pe * 1.2:
            base_ret -= 3.5
            lt_label = f"Compressed by high PE (est. ~{base_ret:.0f}% nominal before tax)"
        elif hist_pe and hist_pe > 0 and effective_pe < hist_pe * 0.85:
            base_ret += 2.0
            lt_label = f"Supported by earnings + re-rating (est. ~{min(24.0, base_ret):.0f}%)"
        else:
            lt_label = f"Tracks earnings growth (est. ~{base_ret:.0f}% nominal)"
    else:
        lt_label = "Dependent on future earnings durability"

    # 9. Style fit (strictly separating Long-Term vs Swing)
    lt_ok = fund_strong >= 2 and (rev_g is None or rev_g >= 0) and (effective_pe is None or effective_pe > 0)
    swing_ok = (rsi is not None and rsi <= 48) and (rr is not None and rr >= 1.8)
    if lt_ok and swing_ok:
        style_fit = "Both (Core LT + Swing Zone)"
    elif lt_ok:
        style_fit = "Long-Term Investing"
    elif swing_ok:
        style_fit = "Swing Trading Only"
    else:
        style_fit = "Wait / Watch"

    # 10. Akshat principle alignment
    if geo == "US" and fund_strong >= 2:
        match_label = "Matches USD hedge + high-ROCE global compounder thesis"
    elif fund_strong >= 3 and pct_from_high is not None and pct_from_high <= -15:
        match_label = "Matches 'buy quality businesses during panic/dips' principle"
    elif pct_vs_200dma is not None and pct_vs_200dma > 20:
        match_label = "Matches warning: avoid chasing extended rallies"
    else:
        match_label = "Check against peer PE, cash flow & cycle stage"

    score = max(0.0, min(100.0, round(score, 1)))

    # Strict multi-factor classification (never relies on 1 metric alone!)
    if high_risk_flags >= 2 or (pe is not None and pe <= 0):
        classification = "High Risk"
    elif ("Overvalued" in val_label) or (peg is not None and peg > 2.4) or (
        effective_pe is not None and effective_pe > 60 and (eg is None or eg < 18)
    ):
        classification = "Overvalued"
    elif pct_vs_200dma is not None and pct_vs_200dma > 20 and (rsi is not None and rsi >= 65):
        classification = "Wait for Consolidation"
    elif score >= 70 and fund_strong >= 3 and (len(warnings) <= 1):
        classification = "Strong Research Candidate"
    elif score >= 60 and ("Discounted" in val_label or "Growth-supported" in val_label or (pct_from_high is not None and pct_from_high <= -18)):
        classification = "Attractive Valuation"
    elif score >= 45:
        classification = "Watchlist"
    else:
        classification = "High Risk"

    parts = []
    if positives:
        parts.append("Strengths: " + "; ".join(positives[:3]))
    if warnings:
        parts.append("Risks: " + "; ".join(warnings[:3]))
    reasoning = " | ".join(parts) if parts else "Balanced profile — verify latest quarterly earnings & moat."

    return {
        "classification": classification,
        "score": score,
        "style_fit": style_fit,
        "factors": {
            "1_valuation": val_label,
            "2_fundamentals": fund_label,
            "3_growth_vs_val": g_label,
            "4_consolidation": cons_label,
            "5_market_regime": regime_label,
            "6_fx_inflation": fx_label,
            "7_downside": downside_label,
            "8_lt_return": lt_label,
            "9_style_fit": style_fit,
            "10_akshat_match": match_label,
        },
        "reasoning": reasoning,
    }
