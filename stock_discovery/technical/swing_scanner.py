"""
Swing Trading Scanner:
Separates trend strength (`Momentum Score`) from entry quality (`Entry Timing Score`, `Chasing Risk`)
to classify setups into:
  - Potential Entry
  - Early Opportunity
  - Watch for Pullback
  - Watch for Breakout
  - Recovery Watch
  - Weak Momentum
  - Downtrend
  - Avoid

Computes structure-based Entry Zone, Stop-Loss, Target, R:R, and concise Action / Reason.
"""

from stock_discovery.scoring.swing_score import (
    assess_chasing_risk,
    compute_entry_timing_score,
    compute_momentum_score,
    compute_swing_opportunity_score,
)
from stock_discovery.technical.indicators import compute_indicators
from stock_discovery.technical.relative_strength import compute_relative_strength


def _compute_structural_risk_reward(ind):
    """
    Evaluate actual technical support (20D low / 20 EMA / 50 EMA / ATR) and overhead supply/target
    at CURRENT CMP without artificially forcing an unrealistic 20% or 2.8x floor.
    """
    cmp_v = ind.get("cmp")
    if not cmp_v or cmp_v <= 0:
        return {"stop_loss": None, "target": None, "rr_ratio": None, "support": None, "resistance": None}

    atr = ind.get("atr14") or (cmp_v * 0.022)
    ema20 = ind.get("ema20")
    ema50 = ind.get("ema50")
    sup20 = ind.get("sup_20d")
    res20 = ind.get("prev_20d_high")
    res60 = ind.get("res_60d")
    high52 = ind.get("high52")

    # Identify nearest reliable structural support below CMP
    sup_candidates = []
    if sup20 and sup20 < cmp_v * 0.99:
        sup_candidates.append(sup20 * 0.995)
    if ema20 and ema20 < cmp_v * 0.99:
        sup_candidates.append(ema20 - 0.5 * atr)
    if ema50 and cmp_v * 0.88 <= ema50 < cmp_v * 0.985:
        sup_candidates.append(ema50 * 0.99)

    atr_stop = cmp_v - max(1.8 * atr, cmp_v * 0.03)
    raw_sl = max(sup_candidates) if sup_candidates else atr_stop
    # Cap max stop loss at 8% below CMP, min 2.5% risk
    stop_loss = round(max(cmp_v * 0.92, min(cmp_v * 0.975, min(raw_sl, atr_stop))), 2)
    risk = cmp_v - stop_loss

    # Identify realistic technical target (overhead resistance or base-measured ATR move)
    base_height = max((res20 - sup20), 2.0 * atr) if (res20 and sup20 and res20 > sup20) else (2.5 * atr)
    measured_target = (res20 or cmp_v) + 1.0 * base_height
    atr_target = cmp_v + 3.5 * atr

    overhead = [lvl for lvl in (res60, high52) if lvl and lvl > cmp_v * 1.04]
    if overhead:
        nearest_res = min(overhead)
        raw_target = max(nearest_res, min(measured_target, atr_target))
    else:
        raw_target = max(measured_target, atr_target)

    # Discount target upside if already stretched well above 20 EMA (mean-reversion headwind)
    p20 = ind.get("pct_above_20ema") or 0.0
    if p20 > 6.5:
        raw_target = min(raw_target, cmp_v * 1.12)

    target = round(min(cmp_v * 1.28, max(cmp_v * 1.03, raw_target)), 2)
    rr_ratio = round((target - cmp_v) / risk, 2) if risk > 0 else None
    return {
        "stop_loss": stop_loss,
        "target": target,
        "rr_ratio": rr_ratio,
        "support": round(max(sup_candidates), 2) if sup_candidates else round(atr_stop, 2),
        "resistance": round(min(overhead), 2) if overhead else (round(res20, 2) if res20 else None),
    }


def classify_swing_setup(
    ind,
    rs,
    swing_score,
    momentum_score=None,
    entry_timing_score=None,
    chasing_risk="Low",
    rr_ratio=None,
    severe_fund_deterioration=False,
):
    """
    Transparent, structure-driven classification matching PART A (8 actionable states).
    Backwards compatible when optional scoring args are omitted.
    """
    cmp_v = ind.get("cmp") or 0.0
    p20 = ind.get("pct_above_20ema")
    p50 = ind.get("pct_above_50ema")
    p200 = ind.get("pct_above_200dma")
    rsi = ind.get("rsi")
    bt = ind.get("base_tightness_pct")
    pct52 = ind.get("pct_from_52w_high")
    prev_20h = ind.get("prev_20d_high")
    vr1 = ind.get("vol_ratio_1d_20d")
    vr5 = ind.get("vol_ratio_5d_20d")
    macd_hist = ind.get("macd_hist")
    atr = ind.get("atr_pct")
    r6m = ind.get("return_6m")
    rs50_1m = rs.get("rs_nifty50_1m")
    rs500_3m = rs.get("rs_nifty500_3m")

    if not cmp_v or p50 is None or rsi is None:
        return "Avoid"

    mom = momentum_score if momentum_score is not None else swing_score
    et = entry_timing_score if entry_timing_score is not None else swing_score

    # 1. Downtrend: clear structural decline below 50 EMA & 200 DMA
    if (
        p50 < -3.0
        and (p200 is not None and p200 < -3.0)
        and (rs500_3m is None or rs500_3m < 0.0)
        and (macd_hist is None or macd_hist <= 0.0)
    ):
        return "Downtrend"

    # 2. Avoid: severe risk-reward mismatch on chasing, excessive volatility, or deteriorating breakdown
    if (atr is not None and atr > 6.5) or (severe_fund_deterioration and p50 < 0):
        return "Avoid"
    if chasing_risk == "High" and (rr_ratio is not None and rr_ratio < 1.2) and mom < 65.0:
        return "Avoid"

    # 3. Watch for Pullback: strong underlying trend, but CMP is overextended / High chasing risk
    if mom >= 65.0 and p50 > 0 and (p200 is None or p200 > -2.0) and (chasing_risk == "High" or et < 54.0):
        return "Watch for Pullback"

    # 4. Potential Entry: strong momentum + attractive entry timing + Low chasing risk + favorable R:R
    if (
        mom >= 60.0
        and et >= 66.0
        and chasing_risk == "Low"
        and (rr_ratio is None or rr_ratio >= 1.75)
        and p50 >= -2.5
        and (p200 is None or p200 > -1.0)
    ):
        return "Potential Entry"

    # 5. Watch for Breakout: tight consolidation holding near 20D/52W resistance, not extended
    if (
        (bt is not None and bt <= 14.0)
        and (prev_20h is not None and cmp_v >= prev_20h * 0.93)
        and p50 >= -2.0
        and (p200 is None or p200 >= -2.0)
        and chasing_risk != "High"
        and (rs500_3m is None or rs500_3m >= -2.0)
        and (vr1 is None or vr1 < 2.2)
    ):
        return "Watch for Breakout"

    # 6. Recovery Watch: substantial prior decline, now stabilizing near/above 50 EMA with improving RS & intact fundamentals
    if (
        ((pct52 is not None and pct52 <= -18.0) or (r6m is not None and r6m <= -12.0))
        and (p20 is not None and p20 >= -2.0)
        and (p50 >= -2.5 or ((rs50_1m is not None and rs50_1m >= 3.0) and (bt is not None and bt <= 14.0)))
        and (macd_hist is not None and macd_hist > 0.0)
        and (rs50_1m is not None and rs50_1m > 0.0)
        and 42.0 <= rsi <= 65.0
        and not severe_fund_deterioration
    ):
        return "Recovery Watch"

    # 7. Early Opportunity: improving momentum & sensible entry
    if (
        mom >= 50.0
        and et >= 58.0
        and chasing_risk != "High"
        and ((macd_hist is not None and macd_hist > 0.0) or (rs50_1m is not None and rs50_1m >= 1.5) or ind.get("ema50_slope_up"))
        and (rr_ratio is None or rr_ratio >= 1.45)
    ):
        return "Early Opportunity"

    return "Weak Momentum"


def compute_swing_trade_plan(ind, classification=None, levels=None):
    """
    Build Entry Zone, Stop-Loss, Target, and R:R strictly from technical structure.
    Returns `WAIT` / `None` rather than misleading price levels when no valid setup exists.
    """
    cmp_v = ind.get("cmp")
    if not cmp_v or cmp_v <= 0:
        return {"entry_zone": "N/A", "stop_loss": None, "target": None, "rr_ratio": None}

    lvl = levels or _compute_structural_risk_reward(ind)
    if classification in ("Downtrend", "Weak Momentum", "Avoid"):
        return {"entry_zone": "WAIT", "stop_loss": None, "target": None, "rr_ratio": None}

    atr = ind.get("atr14") or (cmp_v * 0.022)
    ema20 = ind.get("ema20")
    sup20 = ind.get("sup_20d")

    if classification == "Watch for Pullback":
        anchor = ema20 if (ema20 and ema20 < cmp_v) else (sup20 or cmp_v * 0.94)
        e_lo = round(anchor * 0.99, 0)
        e_hi = round(min(cmp_v * 0.97, anchor + 0.5 * atr), 0)
        if e_hi < e_lo:
            e_hi = round(anchor * 1.01, 0)
        return {
            "entry_zone": f"WAIT (PB ₹{e_lo:,.0f}–₹{e_hi:,.0f})",
            "stop_loss": lvl["stop_loss"],
            "target": lvl["target"],
            "rr_ratio": lvl["rr_ratio"],
        }

    # Actionable setup (Potential Entry, Early Opportunity, Watch for Breakout, Recovery Watch)
    base_low = min(cmp_v * 0.99, ema20 if (ema20 and cmp_v * 0.95 <= ema20 < cmp_v) else cmp_v * 0.985)
    entry_low = round(base_low, 0)
    if classification == "Watch for Breakout" and ind.get("prev_20d_high"):
        brk_lvl = ind["prev_20d_high"]
        entry_high = round(max(cmp_v * 1.01, brk_lvl * 1.01), 0)
    else:
        entry_high = round(cmp_v * 1.01, 0)

    return {
        "entry_zone": f"₹{entry_low:,.0f}–₹{entry_high:,.0f}",
        "stop_loss": lvl["stop_loss"],
        "target": lvl["target"],
        "rr_ratio": lvl["rr_ratio"],
    }


def build_swing_action_reason(classification, ind, rs, chasing_risk, rr_ratio):
    """Short, office-hour-friendly Action + Reason tag with RS Trend & early weakness alerts."""
    p20 = ind.get("pct_above_20ema")
    p50 = ind.get("pct_above_50ema")
    bt = ind.get("base_tightness_pct")
    rsi = ind.get("rsi")
    rs3m = rs.get("rs_nifty500_3m")
    rs_trend = rs.get("rs_trend", "Stable")

    if classification == "Potential Entry":
        loc = f"+{p20:.1f}% > 20EMA" if (p20 is not None and p20 >= 0) else "at 20EMA support"
        rr_txt = f", R:R {rr_ratio:.1f}" if rr_ratio else ""
        rs_tag = ", RS improving" if rs_trend == "Improving" else (" [RS fading]" if rs_trend == "Deteriorating" else "")
        return f"BUY SETUP – Strong trend ({loc}){rr_txt}{rs_tag}"
    if classification == "Early Opportunity":
        if rs_trend == "Deteriorating":
            return f"WATCH – Early RS weakness (RSI {rsi:.0f})"
        return f"RESEARCH – Momentum improving, {rs_trend.lower()} RS (RSI {rsi:.0f})"
    if classification == "Watch for Pullback":
        ext = f"+{p20:.1f}% > 20EMA" if p20 is not None else f"+{p50:.1f}% > 50EMA"
        if rs_trend == "Deteriorating":
            return f"WATCH – Extended ({ext}) & RS losing pace"
        return f"WATCH – Strong trend, extended ({ext})"
    if classification == "Watch for Breakout":
        bt_txt = f"{bt:.1f}% base" if bt is not None else "tight base"
        return f"MONITOR – Tight {bt_txt}, near breakout ({rs_trend} RS)"
    if classification == "Recovery Watch":
        return f"WATCH – Stabilizing above 20EMA, 1M RS {rs.get('rs_nifty50_1m', 0):+.1f}%"
    if classification == "Downtrend":
        return f"AVOID – Below 50/200 DMA (RS 3M {rs3m}%)"
    if classification == "Avoid":
        return f"AVOID – Unfavorable R:R / {chasing_risk} risk"
    if rs_trend == "Deteriorating":
        return f"AVOID – Losing momentum, RS deteriorating ({rs3m}%)"
    return "WAIT – Weak/unaligned momentum"


def _compute_swing_opportunity_quality(swing_score, classification, chasing_risk, rs, ind, sector_trend, regime):
    """
    Ranks Swing setups by overall Opportunity Quality (not just raw score):
    favors actionable low-chasing setups with Improving RS and Leading/Improving sectors,
    and applies regime caution in Bearish markets without suppressing strong setups.
    """
    tier_bonus = {
        "Potential Entry": 8.0,
        "Watch for Breakout": 6.0,
        "Early Opportunity": 4.0,
        "Recovery Watch": 1.0,
        "Watch for Pullback": -12.0,
        "Weak Momentum": -22.0,
        "Downtrend": -30.0,
        "Avoid": -35.0,
    }.get(classification, 0.0)

    rs_trend = rs.get("rs_trend", "Stable")
    rs_bonus = 6.0 if rs_trend == "Improving" else (1.0 if rs_trend == "Stable" else -10.0)
    sec_bonus = 4.0 if sector_trend == "Leading" else (3.0 if sector_trend == "Improving" else (-4.0 if sector_trend == "Weakening" else 0.0))
    out_sec_bonus = 3.0 if rs.get("outperforming_sector") else 0.0

    regime_adj = 0.0
    if regime == "Bearish":
        if chasing_risk == "Low" and rs_trend == "Improving":
            regime_adj = 4.0
        elif chasing_risk != "Low":
            regime_adj = -7.0
    elif regime == "Neutral" and chasing_risk == "Medium":
        regime_adj = -2.0

    return round(swing_score + tier_bonus + rs_bonus + sec_bonus + out_sec_bonus + regime_adj, 2)


def scan_swing_universe(
    universe_records,
    ohlcv_map,
    index_ohlcv_map,
    regime_info,
    price_val_map,
    fund_deterioration_map=None,
):
    """Runs independent swing scan across NSE 500 symbols. Returns Opportunity-Quality sorted list."""
    det_map = fund_deterioration_map or {}
    sec_trend_map = {
        s["sector_index"]: s.get("sector_trend", "Stable")
        for s in (regime_info or {}).get("sector_ranking", [])
    }
    regime_lbl = (regime_info or {}).get("regime", "Neutral")
    results = []
    for rec in universe_records:
        sym = rec["Symbol"]
        df = ohlcv_map.get(sym)
        pv = price_val_map.get(sym, {})
        if not pv.get("valid"):
            continue
        ind = compute_indicators(df)
        if not ind:
            continue

        rs = compute_relative_strength(ind, rec.get("Industry"), index_ohlcv_map)
        levels = _compute_structural_risk_reward(ind)
        current_rr = levels["rr_ratio"]

        mom_score, breakdown = compute_momentum_score(ind, rs, regime_info)
        chasing_risk, _ = assess_chasing_risk(ind, rs, current_rr=current_rr)
        entry_timing = compute_entry_timing_score(ind, rs, current_rr=current_rr, chasing_risk=chasing_risk)
        swing_score = compute_swing_opportunity_score(mom_score, entry_timing, current_rr, chasing_risk, ind)

        classification = classify_swing_setup(
            ind,
            rs,
            swing_score,
            momentum_score=mom_score,
            entry_timing_score=entry_timing,
            chasing_risk=chasing_risk,
            rr_ratio=current_rr,
            severe_fund_deterioration=bool(det_map.get(sym, False)),
        )
        plan = compute_swing_trade_plan(ind, classification=classification, levels=levels)
        action_reason = build_swing_action_reason(classification, ind, rs, chasing_risk, plan.get("rr_ratio"))
        sec_trend = sec_trend_map.get(rs.get("sector_index"), "Stable")
        opp_quality = _compute_swing_opportunity_quality(
            swing_score, classification, chasing_risk, rs, ind, sec_trend, regime_lbl
        )

        results.append({
            "symbol": sym,
            "company": rec.get("Company Name", ""),
            "nse_industry": rec.get("Industry", ""),
            "swing_score": swing_score,
            "opportunity_quality": opp_quality,
            "momentum_score": mom_score,
            "entry_timing_score": entry_timing,
            "chasing_risk": chasing_risk,
            "classification": classification,
            "sector_trend": sec_trend,
            "action_reason": action_reason,
            "rs_score": breakdown["rs_pts"],
            "trend_score": breakdown["trend_pts"],
            "volume_score": breakdown["vol_pts"],
            "breakout_score": breakdown["brk_pts"],
            "liquidity_score": breakdown["liq_pts"],
            "mkt_sector_score": breakdown["mkt_sec_pts"],
            **ind,
            **rs,
            **plan,
            "price_confidence": pv.get("price_confidence", "Low"),
            "validation_flags": pv.get("anomalies", []),
        })

    results.sort(
        key=lambda r: (r["opportunity_quality"], r["swing_score"], r["entry_timing_score"]),
        reverse=True,
    )
    return results
