"""
Independent Swing Scoring & Entry Timing Engine:
  1. Momentum Score (0-100): Pure trend, RS, volume, breakout, liquidity, and market/sector strength.
     Components sum transparently (25 + 20 + 20 + 15 + 10 + 10 = 100) without double-counting.
  2. Chasing Risk (Low / Medium / High): Volatility-aware overextension detector.
  3. Entry Timing Score (0-100): Evaluates whether current CMP offers a sensible, low-chasing entry.
  4. Swing Score (0-100): Overall Swing Opportunity Score weighting Entry Timing > Momentum + R:R,
     with explicit caps when Chasing Risk is High or trend is broken.
"""

from stock_discovery.config import ENTRY_TIMING_WEIGHTS, SWING_OPPORTUNITY_WEIGHTS


def _clip(v, lo, hi):
    return max(lo, min(hi, v))


def compute_momentum_score(ind, rs, regime_info):
    """Returns `(momentum_score_0_100, component_breakdown_dict)`."""
    # 1. Relative Strength (0..25)
    rs_pts = 0.0
    rs_n50_1m = rs.get("rs_nifty50_1m")
    rs_n500_3m = rs.get("rs_nifty500_3m")
    rs_sec_1m = rs.get("rs_sector_1m")

    if rs_n50_1m is not None:
        rs_pts += _clip((rs_n50_1m + 2.0) / 12.0 * 10.0, 0.0, 10.0)
    if rs_n500_3m is not None:
        rs_pts += _clip((rs_n500_3m + 3.0) / 18.0 * 10.0, 0.0, 10.0)
    if rs_sec_1m is not None:
        rs_pts += _clip((rs_sec_1m + 1.0) / 8.0 * 5.0, 0.0, 5.0)

    # 2. Price Trend (0..20) — pure trend strength (extension handled in Entry Timing)
    trend_pts = 0.0
    p20 = ind.get("pct_above_20ema")
    p50 = ind.get("pct_above_50ema")
    p200 = ind.get("pct_above_200dma")
    rsi = ind.get("rsi")
    macd_hist = ind.get("macd_hist")
    if p200 is not None and p200 > 0:
        trend_pts += 6.0
    if p50 is not None and p50 > 0:
        trend_pts += 5.0
    if p20 is not None and p20 > 0:
        trend_pts += 3.0
    if ind.get("ema50_slope_up"):
        trend_pts += 2.0
    if macd_hist is not None and macd_hist > 0:
        trend_pts += 2.0
    if rsi is not None and rsi >= 52.0:
        trend_pts += 2.0

    # 3. Volume Confirmation (0..20)
    vol_pts = 0.0
    vr1 = ind.get("vol_ratio_1d_20d")
    vr5 = ind.get("vol_ratio_5d_20d")
    deliv = ind.get("deliv_pct")
    if vr1 is not None:
        if vr1 >= 2.0:
            vol_pts += 10.0
        elif vr1 >= 1.4:
            vol_pts += 7.5
        elif vr1 >= 1.0:
            vol_pts += 4.5
    if vr5 is not None:
        if vr5 >= 1.4:
            vol_pts += 5.0
        elif vr5 >= 1.1:
            vol_pts += 3.0
    if deliv is not None:
        if deliv >= 55.0:
            vol_pts += 5.0
        elif deliv >= 40.0:
            vol_pts += 3.5
        elif deliv >= 25.0:
            vol_pts += 1.5
    elif vr5 is not None and vr5 >= 1.2:
        vol_pts += 2.0

    # 4. Breakout Structure (0..15)
    brk_pts = 0.0
    cmp_v = ind.get("cmp") or 0.0
    prev_20h = ind.get("prev_20d_high")
    bt = ind.get("base_tightness_pct")
    pct52 = ind.get("pct_from_52w_high")
    if prev_20h and cmp_v >= prev_20h * 0.99:
        brk_pts += 6.0
    elif prev_20h and cmp_v >= prev_20h * 0.96:
        brk_pts += 3.5
    if bt is not None:
        if bt <= 10.0:
            brk_pts += 5.0
        elif bt <= 16.0:
            brk_pts += 3.0
    if pct52 is not None:
        if pct52 >= -8.0:
            brk_pts += 4.0
        elif pct52 >= -18.0:
            brk_pts += 2.0

    # 5. Liquidity (0..10)
    liq_pts = 0.0
    avg_to = ind.get("avg20_turnover_cr")
    if avg_to is not None:
        if avg_to >= 50.0:
            liq_pts = 10.0
        elif avg_to >= 20.0:
            liq_pts = 8.0
        elif avg_to >= 8.0:
            liq_pts = 6.0
        elif avg_to >= 3.0:
            liq_pts = 4.0
        else:
            liq_pts = 1.5

    # 6. Market & Sector Strength (0..10)
    ms_pts = 0.0
    regime = (regime_info or {}).get("regime", "Neutral")
    if regime == "Bullish":
        ms_pts += 5.0
    elif regime == "Neutral":
        ms_pts += 3.0
    else:
        ms_pts += 1.0

    sec_name = rs.get("sector_index")
    sec_rank = {s["sector_index"]: s for s in (regime_info or {}).get("sector_ranking", [])}
    sec_entry = sec_rank.get(sec_name, {})
    sec_rs = sec_entry.get("rs_vs_nifty50_1m")
    if sec_rs is not None:
        if sec_rs > 2.0:
            ms_pts += 5.0
        elif sec_rs >= 0.0:
            ms_pts += 3.5
        else:
            ms_pts += 1.0
    else:
        ms_pts += 2.5

    total = round(_clip(rs_pts + trend_pts + vol_pts + brk_pts + liq_pts + ms_pts, 0.0, 100.0), 1)
    breakdown = {
        "rs_pts": round(rs_pts, 1),
        "trend_pts": round(trend_pts, 1),
        "vol_pts": round(vol_pts, 1),
        "brk_pts": round(brk_pts, 1),
        "liq_pts": round(liq_pts, 1),
        "mkt_sec_pts": round(ms_pts, 1),
    }
    return total, breakdown


def assess_chasing_risk(ind, rs=None, current_rr=None):
    """
    Volatility-aware Chasing Risk evaluation: `Low` | `Medium` | `High`.
    Uses ATR-normalized EMA extension rather than penalizing multi-month winners arbitrarily.
    """
    p20 = ind.get("pct_above_20ema")
    p50 = ind.get("pct_above_50ema")
    atr = ind.get("atr_pct") or 2.2
    rsi = ind.get("rsi")
    bt = ind.get("base_tightness_pct")
    r1m = ind.get("return_1m")
    r3m = ind.get("return_3m")

    high_flags = []
    med_flags = []

    ema20_hi_thresh = max(7.0, round(2.9 * atr, 2))
    if p20 is not None:
        if p20 >= ema20_hi_thresh:
            high_flags.append(f"+{p20:.1f}% > 20 EMA")
        elif p20 >= 4.5:
            med_flags.append(f"+{p20:.1f}% > 20 EMA")

    if p50 is not None:
        if p50 >= 15.0:
            high_flags.append(f"+{p50:.1f}% > 50 EMA")
        elif p50 >= 9.5:
            med_flags.append(f"+{p50:.1f}% > 50 EMA")

    if rsi is not None:
        if rsi >= 74.0:
            high_flags.append(f"RSI {rsi:.0f}")
        elif rsi >= 68.0:
            med_flags.append(f"RSI {rsi:.0f}")

    if r3m is not None and r3m >= 28.0 and (p20 is not None and p20 >= 5.0) and (bt is None or bt > 15.0):
        high_flags.append(f"3M +{r3m:.0f}% w/o tight base")
    elif r1m is not None and r1m >= 15.0 and (bt is None or bt > 13.0):
        med_flags.append(f"1M +{r1m:.0f}% loose range")

    if current_rr is not None and current_rr < 1.3 and (p20 is not None and p20 > 3.0):
        high_flags.append(f"Poor R:R {current_rr:.2f}")

    if high_flags or len(med_flags) >= 3:
        return "High", (high_flags or med_flags)
    if med_flags:
        return "Medium", med_flags
    return "Low", []


def compute_entry_timing_score(ind, rs=None, current_rr=None, chasing_risk="Low"):
    """
    Evaluates whether current CMP offers a low-risk, well-timed entry (0-100):
      - Moving-average support proximity (30)
      - RSI anti-overbought headroom     (20)
      - Base tightness, ATR & vol dryup  (20)
      - Structural Risk-Reward ratio     (20)
      - Trend context & overhead room    (10)
    """
    p20 = ind.get("pct_above_20ema")
    p50 = ind.get("pct_above_50ema")
    p200 = ind.get("pct_above_200dma")
    rsi = ind.get("rsi")
    bt = ind.get("base_tightness_pct")
    atr = ind.get("atr_pct")
    dn_vr = ind.get("down_vol_ratio")
    pct52 = ind.get("pct_from_52w_high")

    # 1. Moving average proximity (0..30)
    ma_pts = 0.0
    if p20 is not None:
        if -2.5 <= p20 <= 3.5:
            ma_pts += 18.0
        elif -5.0 <= p20 < -2.5:
            ma_pts += 13.0
        elif 3.5 < p20 <= 5.5:
            ma_pts += 11.0
        elif 5.5 < p20 <= 8.0:
            ma_pts += 5.0
        else:
            ma_pts += 1.0  # Deep breakdown or hyper-extended
    if p50 is not None:
        if -1.5 <= p50 <= 6.5:
            ma_pts += 12.0
        elif -5.0 <= p50 < -1.5:
            ma_pts += 7.0
        elif 6.5 < p50 <= 11.0:
            ma_pts += 7.0
        elif 11.0 < p50 <= 16.0:
            ma_pts += 3.0
        else:
            ma_pts += 0.5

    # 2. RSI & overbought headroom (0..20)
    rsi_pts = 0.0
    if rsi is not None:
        if 47.0 <= rsi <= 62.0:
            rsi_pts = 20.0
        elif 41.0 <= rsi < 47.0 or 62.0 < rsi <= 67.0:
            rsi_pts = 14.0
        elif 67.0 < rsi <= 72.0:
            rsi_pts = 7.0
        elif 34.0 <= rsi < 41.0:
            rsi_pts = 8.0
        else:
            rsi_pts = 2.0

    # 3. Base tightness, volatility & selling volume dry-up (0..20)
    base_pts = 0.0
    if bt is not None:
        if bt <= 9.0:
            base_pts += 10.0
        elif bt <= 13.5:
            base_pts += 7.0
        elif bt <= 18.0:
            base_pts += 4.0
        else:
            base_pts += 1.0
    if atr is not None:
        if atr <= 2.6:
            base_pts += 5.0
        elif atr <= 3.8:
            base_pts += 3.0
        elif atr <= 5.0:
            base_pts += 1.5
    if dn_vr is not None:
        if dn_vr <= 0.85:
            base_pts += 5.0
        elif dn_vr <= 1.05:
            base_pts += 3.0
        else:
            base_pts += 1.0
    elif ind.get("vol_ratio_1d_20d") is not None and ind["vol_ratio_1d_20d"] >= 1.25 and (bt is None or bt <= 14.0):
        base_pts += 3.5

    # 4. Structural Risk-Reward Ratio (0..20)
    rr_pts = 0.0
    if current_rr is not None:
        if current_rr >= 2.6:
            rr_pts = 20.0
        elif current_rr >= 2.0:
            rr_pts = 16.0
        elif current_rr >= 1.6:
            rr_pts = 11.0
        elif current_rr >= 1.3:
            rr_pts = 6.0

    # 5. Trend & 52W room context (0..10)
    room_pts = 0.0
    if p200 is not None:
        if 0.0 <= p200 <= 25.0:
            room_pts += 6.0
        elif 25.0 < p200 <= 40.0:
            room_pts += 3.5
        elif -8.0 <= p200 < 0.0:
            room_pts += 3.0
        else:
            room_pts += 1.0
    else:
        room_pts += 3.0
    if pct52 is not None:
        if -18.0 <= pct52 <= -2.0:
            room_pts += 4.0
        elif pct52 > -2.0:
            room_pts += 2.0
        elif -30.0 <= pct52 < -18.0:
            room_pts += 2.5

    w_sum = sum(ENTRY_TIMING_WEIGHTS.values()) or 100.0
    raw = (ma_pts + rsi_pts + base_pts + rr_pts + room_pts) * (100.0 / w_sum)
    if chasing_risk == "High":
        raw = min(raw, 48.0)
    return round(_clip(raw, 0.0, 100.0), 1)


def compute_swing_opportunity_score(momentum_score, entry_timing_score, current_rr, chasing_risk, ind):
    """
    Combines Entry Timing (45%), Momentum (40%), and Risk-Reward quality (15%).
    Guards:
      - Extended chasing risk == High -> capped <= 58.0
      - Sluggish momentum (< 58.0) -> capped <= 64.0 (prevents weak laggards from scoring 80+)
      - Very weak momentum (< 45.0) -> capped <= 50.0
      - Structural downtrend (< 50 & 200 DMA) -> capped <= 45.0
    """
    rr_norm = _clip(((current_rr or 0.0) - 0.8) / 1.7 * 100.0, 0.0, 100.0) if current_rr is not None else 0.0
    w_et = SWING_OPPORTUNITY_WEIGHTS["entry_timing"]
    w_mom = SWING_OPPORTUNITY_WEIGHTS["momentum"]
    w_rr = SWING_OPPORTUNITY_WEIGHTS["risk_reward"]

    opp = (entry_timing_score * w_et) + (momentum_score * w_mom) + (rr_norm * w_rr)

    if chasing_risk == "High":
        opp = min(opp, 58.0)
    elif chasing_risk == "Medium" and entry_timing_score < 55.0:
        opp = min(opp, 70.0)

    if momentum_score < 45.0:
        opp = min(opp, 50.0)
    elif momentum_score < 58.0:
        opp = min(opp, 64.0)

    p50 = ind.get("pct_above_50ema")
    p200 = ind.get("pct_above_200dma")
    if p50 is not None and p50 < -3.0 and p200 is not None and p200 < -3.0:
        opp = min(opp, 45.0)

    return round(_clip(opp, 0.0, 100.0), 1)


def compute_swing_score(ind, rs, regime_info, current_rr=None):
    """
    Backwards-compatible entry point returning `(swing_opportunity_score, full_breakdown)`.
    """
    mom_score, breakdown = compute_momentum_score(ind, rs, regime_info)
    chasing_risk, risk_flags = assess_chasing_risk(ind, rs, current_rr=current_rr)
    et_score = compute_entry_timing_score(ind, rs, current_rr=current_rr, chasing_risk=chasing_risk)
    opp_score = compute_swing_opportunity_score(mom_score, et_score, current_rr, chasing_risk, ind)
    breakdown.update({
        "momentum_score": mom_score,
        "entry_timing_score": et_score,
        "chasing_risk": chasing_risk,
        "chasing_reasons": risk_flags,
    })
    return opp_score, breakdown
