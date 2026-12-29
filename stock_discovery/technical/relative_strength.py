"""
Relative strength computations against Nifty 50, Nifty 500, and Sector Indices,
plus deterministic Relative-Strength Trend (`Improving` | `Stable` | `Deteriorating`).
"""

from stock_discovery.config import SECTOR_INDEX_MAP


def _idx_ret(df, bars):
    if df is None or df.empty or "Close" not in df.columns:
        return None
    s = df["Close"].dropna()
    if len(s) <= bars:
        return None
    p0 = float(s.iloc[-(bars + 1)])
    p1 = float(s.iloc[-1])
    if p0 <= 0:
        return None
    return (p1 / p0 - 1.0) * 100.0


def classify_rs_trend(rs_n50_2w, rs_n50_1m, rs_n500_1m, rs_n500_3m):
    """
    Assess whether relative strength vs benchmarks is Improving, Stable, or Deteriorating
    by comparing shorter-window excess return pace (2W / 1M) against medium-term pace (1M / 3M).
    """
    if rs_n50_1m is None and rs_n500_3m is None:
        return "N/A"

    acc_signals = 0
    weak_signals = 0

    if rs_n50_2w is not None and rs_n50_1m is not None:
        half_1m_pace = rs_n50_1m / 2.0
        if rs_n50_2w >= half_1m_pace + 0.75 and rs_n50_2w > 0:
            acc_signals += 1
        elif rs_n50_2w <= half_1m_pace - 0.75 and rs_n50_2w < 0:
            weak_signals += 1

    if rs_n500_1m is not None and rs_n500_3m is not None:
        monthly_3m_pace = rs_n500_3m / 3.0
        if rs_n500_1m >= monthly_3m_pace + 1.25 and rs_n500_1m > 0:
            acc_signals += 1
        elif rs_n500_1m <= monthly_3m_pace - 1.5 and rs_n500_1m < 0:
            weak_signals += 1

    # Turnaround acceleration from weak 3M base OR sharp rollover from prior 3M strength
    if rs_n500_3m is not None and rs_n50_1m is not None:
        if rs_n500_3m < 0 and rs_n50_1m >= 2.0 and (rs_n50_2w is None or rs_n50_2w >= 1.0):
            acc_signals += 1
        if rs_n500_3m >= 4.0 and rs_n50_1m <= -1.5 and (rs_n50_2w is None or rs_n50_2w < 0):
            weak_signals += 2

    if weak_signals > acc_signals and weak_signals >= 1:
        return "Deteriorating"
    if acc_signals > weak_signals and acc_signals >= 1:
        return "Improving"
    return "Stable"


def compute_relative_strength(ind, nse_industry, index_ohlcv_map):
    """
    Computes excess returns (Stock % - Benchmark %) over 2W (10D), 1M (21D), and 3M (63D)
    against Nifty 50, Nifty 500, and mapped Sector Index, plus `rs_trend`.
    """
    r2w = ind.get("return_2w")
    r1m = ind.get("return_1m")
    r3m = ind.get("return_3m")

    n50_df = index_ohlcv_map.get("IDX:Nifty 50")
    n500_df = index_ohlcv_map.get("IDX:Nifty 500")

    n50_2w = _idx_ret(n50_df, 10)
    n50_1m = _idx_ret(n50_df, 21)
    n50_3m = _idx_ret(n50_df, 63)
    n500_2w = _idx_ret(n500_df, 10)
    n500_1m = _idx_ret(n500_df, 21)
    n500_3m = _idx_ret(n500_df, 63)

    rs_n50_2w = round(r2w - n50_2w, 2) if (r2w is not None and n50_2w is not None) else None
    rs_n50_1m = round(r1m - n50_1m, 2) if (r1m is not None and n50_1m is not None) else None
    rs_n50_3m = round(r3m - n50_3m, 2) if (r3m is not None and n50_3m is not None) else None
    rs_n500_2w = round(r2w - n500_2w, 2) if (r2w is not None and n500_2w is not None) else None
    rs_n500_1m = round(r1m - n500_1m, 2) if (r1m is not None and n500_1m is not None) else None
    rs_n500_3m = round(r3m - n500_3m, 2) if (r3m is not None and n500_3m is not None) else None

    sec_name, _ = SECTOR_INDEX_MAP.get(nse_industry or "", ("Nifty 500", None))
    sec_cand = index_ohlcv_map.get(f"IDX:{sec_name}")
    sec_df = sec_cand if (sec_cand is not None and not sec_cand.empty) else n500_df
    sec_1m = _idx_ret(sec_df, 21)
    sec_3m = _idx_ret(sec_df, 63)

    rs_sec_1m = round(r1m - sec_1m, 2) if (r1m is not None and sec_1m is not None) else None
    rs_sec_3m = round(r3m - sec_3m, 2) if (r3m is not None and sec_3m is not None) else None
    rs_trend = classify_rs_trend(rs_n50_2w, rs_n50_1m, rs_n500_1m, rs_n500_3m)

    return {
        "sector_index": sec_name,
        "rs_nifty50_2w": rs_n50_2w,
        "rs_nifty50_1m": rs_n50_1m,
        "rs_nifty50_3m": rs_n50_3m,
        "rs_nifty500_2w": rs_n500_2w,
        "rs_nifty500_1m": rs_n500_1m,
        "rs_nifty500_3m": rs_n500_3m,
        "rs_sector_1m": rs_sec_1m,
        "rs_sector_3m": rs_sec_3m,
        "rs_trend": rs_trend,
        "outperforming_sector": bool(rs_sec_1m is not None and rs_sec_1m > 0),
    }
