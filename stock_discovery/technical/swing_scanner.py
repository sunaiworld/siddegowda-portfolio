"""
Swing Trading Scanner: classifies setups into
  - Breakout Watch
  - Pullback Opportunity
  - Consolidation
  - Relative Strength Leader
  - No Clear Setup
and computes Entry Zone, Stop-Loss, Potential Target, and Reward-to-Risk Ratio.
Never generates automatic buy orders.
"""

from stock_discovery.scoring.swing_score import compute_swing_score
from stock_discovery.technical.indicators import compute_indicators
from stock_discovery.technical.relative_strength import compute_relative_strength


def classify_swing_setup(ind, rs, swing_score):
    """Deterministic setup classification based strictly on observed indicators & RS."""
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
    rs50_1m = rs.get("rs_nifty50_1m")
    rs500_3m = rs.get("rs_nifty500_3m")

    if not cmp_v or p50 is None or rsi is None:
        return "No Clear Setup"

    # 1. Breakout Watch: near 20D/52W high from tight range with volume support
    if (
        p50 > -1.0
        and (p200 is None or p200 > 0)
        and (prev_20h is not None and cmp_v >= prev_20h * 0.985)
        and (pct52 is not None and pct52 >= -15.0)
        and (bt is None or bt <= 16.0)
        and ((vr1 is not None and vr1 >= 1.25) or (vr5 is not None and vr5 >= 1.15))
        and 50.0 <= rsi <= 76.0
    ):
        return "Breakout Watch"

    # 2. Relative Strength Leader: sustained trend above DMAs + strong 1M & 3M outperformance
    if (
        p50 > 0
        and (p200 is None or p200 > 0)
        and (rs50_1m is not None and rs50_1m >= 5.0)
        and (rs500_3m is not None and rs500_3m >= 8.0)
        and swing_score >= 65.0
    ):
        return "Relative Strength Leader"

    # 3. Pullback Opportunity: primary uptrend (> 200DMA) pulling back toward 20EMA/50EMA
    if (
        (p200 is not None and p200 > 2.0)
        and ((p20 is not None and -4.0 <= p20 <= 2.0) or (-4.0 <= p50 <= 3.0))
        and 40.0 <= rsi <= 58.0
        and (rs500_3m is None or rs500_3m >= 0.0)
    ):
        return "Pullback Opportunity"

    # 4. Consolidation: tight base holding near highs/DMAs without breakdown
    if (
        (p200 is None or p200 >= -3.0)
        and -3.0 <= p50 <= 6.0
        and (bt is not None and bt <= 12.0)
        and 42.0 <= rsi <= 64.0
    ):
        return "Consolidation"

    return "No Clear Setup"


def compute_swing_trade_plan(ind):
    """Computes Entry Zone, Stop-Loss, Potential Target, and Reward-to-Risk Ratio."""
    cmp_v = ind.get("cmp")
    if not cmp_v or cmp_v <= 0:
        return {"entry_zone": "N/A", "stop_loss": None, "target": None, "rr_ratio": None}

    atr = ind.get("atr14")
    ema20 = ind.get("ema20")
    ema50 = ind.get("ema50")

    entry_low = round(min(cmp_v * 0.99, ema20 if ema20 and ema20 < cmp_v else cmp_v * 0.985), 2)
    entry_high = round(cmp_v * 1.01, 2)
    entry_zone = f"₹{entry_low:,.0f}–₹{entry_high:,.0f}"

    # Stop loss: tighter of 2x ATR below CMP or 7% max risk (snapped above deeper support)
    atr_sl = (cmp_v - 2.0 * atr) if atr else (cmp_v * 0.93)
    sl_candidates = [cmp_v * 0.93, atr_sl]
    if ema50 and cmp_v * 0.92 <= ema50 < cmp_v * 0.97:
        sl_candidates.append(ema50 * 0.99)
    stop_loss = round(max(cmp_v * 0.91, min(cmp_v * 0.975, max(sl_candidates))), 2)

    risk = cmp_v - stop_loss
    target_20 = cmp_v * 1.20
    target_rr = cmp_v + max(risk * 2.8, cmp_v * 0.16)
    target = round(max(target_20, target_rr), 2)
    rr_ratio = round((target - cmp_v) / risk, 2) if risk > 0 else None

    return {
        "entry_zone": entry_zone,
        "stop_loss": stop_loss,
        "target": target,
        "rr_ratio": rr_ratio,
    }


def scan_swing_universe(universe_records, ohlcv_map, index_ohlcv_map, regime_info, price_val_map):
    """Runs independent swing scan across NSE 500 symbols. Returns sorted candidate list."""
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
        score, breakdown = compute_swing_score(ind, rs, regime_info)
        classification = classify_swing_setup(ind, rs, score)
        plan = compute_swing_trade_plan(ind)

        results.append({
            "symbol": sym,
            "company": rec.get("Company Name", ""),
            "nse_industry": rec.get("Industry", ""),
            "swing_score": score,
            "classification": classification,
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

    results.sort(key=lambda r: (r["swing_score"], r.get("rs_nifty500_3m") or -999.0), reverse=True)
    return results
