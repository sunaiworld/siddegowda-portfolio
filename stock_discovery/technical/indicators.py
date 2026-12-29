"""
Pure technical indicator calculations on validated OHLCV + NSE delivery history.
Covers 20/50 EMA, 200 DMA, RSI(14), MACD, ATR, 20D/52W ranges, volume & delivery stats.
"""

import math
import pandas as pd


def _f(v):
    if v is None:
        return None
    try:
        x = float(v)
        return None if (math.isnan(x) or math.isinf(x)) else x
    except (ValueError, TypeError):
        return None


def compute_indicators(ohlcv_df):
    """Compute technical indicators from chronologically sorted OHLCV DataFrame."""
    if ohlcv_df is None or ohlcv_df.empty or "Close" not in ohlcv_df.columns:
        return {}

    close = ohlcv_df["Close"].dropna()
    n = len(close)
    if n < 20:
        return {}

    high = ohlcv_df["High"].reindex(close.index).fillna(close) if "High" in ohlcv_df.columns else close
    low = ohlcv_df["Low"].reindex(close.index).fillna(close) if "Low" in ohlcv_df.columns else close
    vol = ohlcv_df["Volume"].reindex(close.index).fillna(0.0) if "Volume" in ohlcv_df.columns else pd.Series(0.0, index=close.index)

    cmp_v = float(close.iloc[-1])
    prev_c = float(close.iloc[-2]) if n >= 2 else None
    day_chg = round((cmp_v - prev_c) / prev_c * 100.0, 2) if (prev_c and prev_c > 0) else None

    def _ret(bars):
        if n <= bars:
            return None
        p0 = float(close.iloc[-(bars + 1)])
        return round((cmp_v / p0 - 1.0) * 100.0, 2) if p0 > 0 else None

    ret_1w = _ret(5)
    ret_2w = _ret(10)
    ret_1m = _ret(21)
    ret_3m = _ret(63)
    ret_6m = _ret(126)

    # EMAs & DMA
    ema20_s = close.ewm(span=20, adjust=False).mean()
    ema50_s = close.ewm(span=50, adjust=False).mean() if n >= 50 else None
    dma200_s = close.rolling(200).mean() if n >= 200 else None

    ema20 = round(float(ema20_s.iloc[-1]), 2)
    ema50 = round(float(ema50_s.iloc[-1]), 2) if ema50_s is not None and not pd.isna(ema50_s.iloc[-1]) else None
    dma200 = round(float(dma200_s.iloc[-1]), 2) if dma200_s is not None and not pd.isna(dma200_s.iloc[-1]) else None

    pct_above_20ema = round((cmp_v - ema20) / ema20 * 100.0, 2) if ema20 > 0 else None
    pct_above_50ema = round((cmp_v - ema50) / ema50 * 100.0, 2) if (ema50 and ema50 > 0) else None
    pct_above_200dma = round((cmp_v - dma200) / dma200 * 100.0, 2) if (dma200 and dma200 > 0) else None

    ema50_slope_up = None
    if ema50_s is not None and n >= 60 and not pd.isna(ema50_s.iloc[-11]):
        ema50_slope_up = bool(float(ema50_s.iloc[-1]) > float(ema50_s.iloc[-11]))

    # Wilder RSI(14)
    delta = close.diff()
    gain = delta.clip(lower=0.0).ewm(alpha=1 / 14, adjust=False).mean()
    loss = (-delta.clip(upper=0.0)).ewm(alpha=1 / 14, adjust=False).mean()
    rsi = None
    if n >= 14:
        ag = float(gain.iloc[-1])
        al = float(loss.iloc[-1])
        if al == 0:
            rsi = 100.0 if ag > 0 else 50.0
        else:
            rs = ag / al
            rsi = round(100.0 - (100.0 / (1.0 + rs)), 2)

    # MACD (12, 26, 9)
    macd_line = close.ewm(span=12, adjust=False).mean() - close.ewm(span=26, adjust=False).mean()
    macd_sig = macd_line.ewm(span=9, adjust=False).mean()
    macd_val = round(float(macd_line.iloc[-1]), 2) if n >= 26 else None
    macd_sig_val = round(float(macd_sig.iloc[-1]), 2) if n >= 26 else None
    macd_hist = round(macd_val - macd_sig_val, 2) if (macd_val is not None and macd_sig_val is not None) else None

    # ATR(14) & ATR%
    prev_s = close.shift(1)
    tr = pd.concat([(high - low), (high - prev_s).abs(), (low - prev_s).abs()], axis=1).max(axis=1)
    atr14 = _f(tr.rolling(14).mean().iloc[-1]) if n >= 15 else None
    atr_pct = round(atr14 / cmp_v * 100.0, 2) if (atr14 is not None and cmp_v > 0) else None

    # Volume confirmation vs 20-day average
    vol_today = float(vol.iloc[-1])
    vol_avg20 = float(vol.tail(21).iloc[:-1].mean()) if n >= 21 else float(vol.mean())
    vol_5d = float(vol.tail(5).mean())
    vol_ratio_1d_20d = round(vol_today / vol_avg20, 2) if vol_avg20 > 0 else None
    vol_ratio_5d_20d = round(vol_5d / vol_avg20, 2) if vol_avg20 > 0 else None

    # Turnover (Cr)
    turnover_cr = None
    if "TurnoverLacs" in ohlcv_df.columns:
        tl = _f(ohlcv_df["TurnoverLacs"].iloc[-1])
        if tl is not None:
            turnover_cr = round(tl / 100.0, 2)
    if turnover_cr is None and vol_today > 0 and cmp_v > 0:
        turnover_cr = round((vol_today * cmp_v) / 1e7, 2)
    avg20_turnover_cr = round((vol_avg20 * cmp_v) / 1e7, 2) if (vol_avg20 > 0 and cmp_v > 0) else turnover_cr

    # NSE Delivery Quantity & Delivery % (real data only; None if unavailable)
    deliv_qty = _f(ohlcv_df["DelivQty"].iloc[-1]) if "DelivQty" in ohlcv_df.columns else None
    deliv_pct = _f(ohlcv_df["DelivPct"].iloc[-1]) if "DelivPct" in ohlcv_df.columns else None

    # 20D consolidation tightness & breakout proximity
    win_252 = close.tail(min(n, 252))
    high52 = round(float(high.tail(min(n, 252)).max()), 2)
    low52 = round(float(low.tail(min(n, 252)).min()), 2)
    median_1y_price = round(float(win_252.median()), 2) if not win_252.empty else None
    pct_from_52w_high = round((cmp_v - high52) / high52 * 100.0, 2) if high52 > 0 else None

    h20 = float(high.tail(20).max())
    l20 = float(low.tail(20).min())
    base_tightness_pct = round((h20 - l20) / l20 * 100.0, 2) if l20 > 0 else None
    prev_20d_high = round(float(high.iloc[-21:-1].max()), 2) if n >= 21 else round(h20, 2)
    sup_20d = round(l20, 2)
    prev_60d_low = round(float(low.tail(min(n, 60)).min()), 2)
    res_60d = round(float(high.iloc[-min(n, 61):-1].max()), 2) if n >= 22 else prev_20d_high
    pullback_from_20d_high_pct = round((cmp_v - h20) / h20 * 100.0, 2) if h20 > 0 else None

    # Down-day vs Up-day volume ratio over trailing 15 sessions (checks selling pressure drying up)
    down_vol_ratio = None
    if n >= 16 and vol_avg20 > 0:
        tail_c = close.tail(16).diff().iloc[1:]
        tail_v = vol.tail(15)
        dn_vols = tail_v[tail_c < 0]
        if len(dn_vols) >= 2:
            down_vol_ratio = round(float(dn_vols.mean()) / vol_avg20, 2)

    return {
        "cmp": round(cmp_v, 2),
        "day_chg_pct": day_chg,
        "return_1w": ret_1w,
        "return_2w": ret_2w,
        "return_1m": ret_1m,
        "return_3m": ret_3m,
        "return_6m": ret_6m,
        "ema20": ema20,
        "ema50": ema50,
        "dma200": dma200,
        "pct_above_20ema": pct_above_20ema,
        "pct_above_50ema": pct_above_50ema,
        "pct_above_200dma": pct_above_200dma,
        "ema50_slope_up": ema50_slope_up,
        "rsi": rsi,
        "macd": macd_val,
        "macd_signal": macd_sig_val,
        "macd_hist": macd_hist,
        "atr14": round(atr14, 2) if atr14 is not None else None,
        "atr_pct": atr_pct,
        "vol_ratio_1d_20d": vol_ratio_1d_20d,
        "vol_ratio_5d_20d": vol_ratio_5d_20d,
        "down_vol_ratio": down_vol_ratio,
        "turnover_cr": turnover_cr,
        "avg20_turnover_cr": avg20_turnover_cr,
        "deliv_qty": deliv_qty,
        "deliv_pct": deliv_pct,
        "high52": high52,
        "low52": low52,
        "median_1y_price": median_1y_price,
        "pct_from_52w_high": pct_from_52w_high,
        "pullback_from_20d_high_pct": pullback_from_20d_high_pct,
        "base_tightness_pct": base_tightness_pct,
        "prev_20d_high": prev_20d_high,
        "sup_20d": sup_20d,
        "res_60d": res_60d,
        "prev_60d_low": prev_60d_low,
        "latest_bar_date": win_252.index[-1].strftime("%Y-%m-%d") if hasattr(win_252.index[-1], "strftime") else str(win_252.index[-1])[:10],
    }
