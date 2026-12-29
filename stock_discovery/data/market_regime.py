"""
Market Regime and Sector Rotation Analyzer across Nifty benchmarks & NSE 500 breadth.

Classifies overall market regime as: Bullish | Neutral | Bearish
Outputs sector rankings & breadth metrics (% > 50 DMA, % > 200 DMA, A/D ratio).
Note: Used solely for swing context and risk warnings — never distorts fundamental scores.
"""

from stock_discovery.config import SECTOR_INDEX_MAP


def _ret_pct(close_s, lookback):
    if close_s is None or len(close_s) <= lookback:
        return None
    p0 = float(close_s.iloc[-(lookback + 1)])
    p1 = float(close_s.iloc[-1])
    if p0 <= 0:
        return None
    return round((p1 / p0 - 1.0) * 100.0, 2)


def analyze_market_regime(index_ohlcv_map, indicators_by_sym):
    """
    Computes Market Regime & Sector Rotation snapshot from benchmark OHLCVs
    (`IDX:Nifty 50`, `IDX:Nifty 500`, sector indices) and computed NSE 500 indicators.
    """
    n50_df = index_ohlcv_map.get("IDX:Nifty 50")
    n500_df = index_ohlcv_map.get("IDX:Nifty 500")
    mid_df = index_ohlcv_map.get("IDX:Nifty Midcap 150")
    sml_df = index_ohlcv_map.get("IDX:Nifty Smallcap 250")

    n50_close = n50_df["Close"].dropna() if (n50_df is not None and not n50_df.empty) else None
    n50_cmp = round(float(n50_close.iloc[-1]), 2) if n50_close is not None and len(n50_close) > 0 else None
    n50_dma50 = round(float(n50_close.rolling(50).mean().iloc[-1]), 2) if n50_close is not None and len(n50_close) >= 50 else None
    n50_dma200 = round(float(n50_close.rolling(200).mean().iloc[-1]), 2) if n50_close is not None and len(n50_close) >= 200 else None
    n50_1d = _ret_pct(n50_close, 1)
    n50_1m = _ret_pct(n50_close, 21)
    n50_3m = _ret_pct(n50_close, 63)

    n500_close = n500_df["Close"].dropna() if (n500_df is not None and not n500_df.empty) else None
    n500_1m = _ret_pct(n500_close, 21)
    n500_3m = _ret_pct(n500_close, 63)

    def _idx_1d(df):
        if df is None or df.empty or "Close" not in df.columns:
            return None
        s = df["Close"].dropna()
        return _ret_pct(s, 1)

    mid_1d = _idx_1d(mid_df)
    sml_1d = _idx_1d(sml_df)

    # Universe breadth across NSE 500
    adv, dec, above_50, above_200, valid_50, valid_200 = 0, 0, 0, 0, 0, 0
    for ind in (indicators_by_sym or {}).values():
        d1 = ind.get("day_chg_pct")
        if d1 is not None:
            if d1 > 0:
                adv += 1
            elif d1 < 0:
                dec += 1
        p50 = ind.get("pct_above_50ema")
        if p50 is not None:
            valid_50 += 1
            if p50 > 0:
                above_50 += 1
        p200 = ind.get("pct_above_200dma")
        if p200 is not None:
            valid_200 += 1
            if p200 > 0:
                above_200 += 1

    pct_above_50 = round(above_50 / valid_50 * 100.0, 1) if valid_50 > 0 else None
    pct_above_200 = round(above_200 / valid_200 * 100.0, 1) if valid_200 > 0 else None
    ad_ratio = round(adv / dec, 2) if dec > 0 else (float(adv) if adv > 0 else None)

    # Sector performance & rotation
    seen_sec = {}
    for _, (nse_name, _) in SECTOR_INDEX_MAP.items():
        if nse_name in seen_sec:
            continue
        sdf = index_ohlcv_map.get(f"IDX:{nse_name}")
        sc = sdf["Close"].dropna() if (sdf is not None and not sdf.empty) else None
        r1w = _ret_pct(sc, 5)
        r1m = _ret_pct(sc, 21)
        r3m = _ret_pct(sc, 63)
        rs_vs_n50_1m = round(r1m - n50_1m, 2) if (r1m is not None and n50_1m is not None) else None
        rs_vs_n50_3m = round(r3m - n50_3m, 2) if (r3m is not None and n50_3m is not None) else None
        if rs_vs_n50_1m is not None and rs_vs_n50_1m >= 2.0 and (r1w is None or r1w >= -0.5):
            sec_trend = "Leading"
        elif rs_vs_n50_1m is not None and (
            (rs_vs_n50_1m > 0 and (rs_vs_n50_3m is None or rs_vs_n50_1m > rs_vs_n50_3m / 3.0))
            or ((r1w or 0) > 1.0 and rs_vs_n50_1m > -1.0)
        ):
            sec_trend = "Improving"
        elif rs_vs_n50_1m is not None and rs_vs_n50_1m <= -1.5 and (r1w is None or r1w < 0.5):
            sec_trend = "Weakening"
        else:
            sec_trend = "Stable"
        seen_sec[nse_name] = {
            "sector_index": nse_name,
            "ret_1w": r1w,
            "ret_1m": r1m,
            "ret_3m": r3m,
            "rs_vs_nifty50_1m": rs_vs_n50_1m,
            "rs_vs_nifty50_3m": rs_vs_n50_3m,
            "sector_trend": sec_trend,
        }
    sector_ranking = sorted(
        seen_sec.values(),
        key=lambda x: (x["ret_1m"] if x["ret_1m"] is not None else -999.0),
        reverse=True,
    )

    # Regime classification scoring (deterministic)
    bull_pts = 0
    checks = 0
    if n50_cmp is not None and n50_dma50 is not None:
        checks += 1
        if n50_cmp > n50_dma50:
            bull_pts += 1
    if n50_cmp is not None and n50_dma200 is not None:
        checks += 1
        if n50_cmp > n50_dma200:
            bull_pts += 1
    if pct_above_50 is not None:
        checks += 1
        if pct_above_50 >= 55.0:
            bull_pts += 1
        elif pct_above_50 < 35.0:
            bull_pts -= 1
    if pct_above_200 is not None:
        checks += 1
        if pct_above_200 >= 55.0:
            bull_pts += 1
        elif pct_above_200 < 35.0:
            bull_pts -= 1
    if n50_1m is not None:
        checks += 1
        if n50_1m > 1.0:
            bull_pts += 1
        elif n50_1m < -2.0:
            bull_pts -= 1

    if bull_pts >= 3:
        regime = "Bullish"
        regime_caution = "Normal"
        min_actionable_score = 62.0
        swing_guidance = "Trend-following & breakouts favored; normal risk sizing."
    elif bull_pts <= 0 and checks >= 3:
        regime = "Bearish"
        regime_caution = "High"
        min_actionable_score = 72.0
        swing_guidance = "Caution: prioritize Low chasing risk, Improving RS, & strong sectors; keep tight stops."
    else:
        regime = "Neutral"
        regime_caution = "Moderate"
        min_actionable_score = 66.0
        swing_guidance = "Selective stock-picking in Leading/Improving sectors & pullbacks."

    return {
        "regime": regime,
        "regime_caution": regime_caution,
        "min_actionable_score": min_actionable_score,
        "swing_guidance": swing_guidance,
        "nifty50_cmp": n50_cmp,
        "nifty50_dma50": n50_dma50,
        "nifty50_dma200": n50_dma200,
        "nifty50_1d_pct": n50_1d,
        "nifty50_1m_pct": n50_1m,
        "nifty50_3m_pct": n50_3m,
        "nifty500_1m_pct": n500_1m,
        "nifty500_3m_pct": n500_3m,
        "midcap150_1d_pct": mid_1d,
        "smallcap250_1d_pct": sml_1d,
        "advances": adv,
        "declines": dec,
        "ad_ratio": ad_ratio,
        "pct_above_50dma": pct_above_50,
        "pct_above_200dma": pct_above_200,
        "sector_ranking": sector_ranking,
    }
