"""
100-point Technical Swing Score:
  - Relative strength        (25)
  - Price trend              (20)
  - Volume confirmation      (20)
  - Breakout structure       (15)
  - Liquidity                (10)
  - Market & sector strength (10)
"""


def _clip(v, lo, hi):
    return max(lo, min(hi, v))


def compute_swing_score(ind, rs, regime_info):
    """Returns `(total_score_0_100, component_breakdown_dict)`."""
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

    # 2. Price Trend (0..20)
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
    if rsi is not None and 50.0 <= rsi <= 72.0:
        trend_pts += 2.0
    elif rsi is not None and rsi > 78.0:
        trend_pts = max(0.0, trend_pts - 3.0)  # Extended exhaustion penalty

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
        # Without delivery data, allocate conservative partial weight only on sustained volume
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

    # 5. Liquidity (0..10) — avg20 daily turnover in INR Crores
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
