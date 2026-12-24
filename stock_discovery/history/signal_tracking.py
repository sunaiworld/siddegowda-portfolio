"""
Historical Signal Tracking & Multi-Horizon Forward Performance Evaluator (5/10/20/30/60/90 trading days).
Append-only persistence to `data/stock_discovery/signal_history.csv` (deduplicated per Date+Symbol+Scanner).
"""

import csv
import logging
import os

from stock_discovery.config import SHORTLIST_MIN_SCORE, SIGNAL_HISTORY_CSV

log = logging.getLogger("stock_discovery")

SIGNAL_FIELDS = [
    "Signal Date",
    "Symbol",
    "Scanner",
    "Classification",
    "Score",
    "Signal Price",
    "Benchmark Price (Nifty 50)",
    "Regime",
    "5D Return %",
    "10D Return %",
    "20D Return %",
    "30D Return %",
    "60D Return %",
    "90D Return %",
    "5D Excess vs N50 %",
    "20D Excess vs N50 %",
]

HORIZONS = [
    (5, "5D Return %", "5D Excess vs N50 %"),
    (10, "10D Return %", None),
    (20, "20D Return %", "20D Excess vs N50 %"),
    (30, "30D Return %", None),
    (60, "60D Return %", None),
    (90, "90D Return %", None),
]


def load_signal_history(csv_path=SIGNAL_HISTORY_CSV):
    if not os.path.exists(csv_path):
        return []
    with open(csv_path, "r", newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def _update_forward_returns(records, ohlcv_map, nifty50_df):
    """Fill pending 5/10/20/30/60/90D trading-day returns using actual post-signal closes."""
    n50_close = None
    n50_dates = []
    if nifty50_df is not None and not nifty50_df.empty and "Close" in nifty50_df.columns:
        n50_close = nifty50_df["Close"].dropna()
        n50_dates = [idx.strftime("%Y-%m-%d") for idx in n50_close.index]

    for rec in records:
        sym = rec.get("Symbol", "")
        sig_dt = rec.get("Signal Date", "")
        try:
            entry_px = float(rec.get("Signal Price") or 0.0)
        except (TypeError, ValueError):
            entry_px = 0.0
        if entry_px <= 0:
            continue

        df = ohlcv_map.get(sym)
        if df is None or df.empty or "Close" not in df.columns:
            continue
        close_s = df["Close"].dropna()
        dates = [idx.strftime("%Y-%m-%d") for idx in close_s.index]

        # Find bar matching or immediately following Signal Date
        start_pos = None
        for idx, d_str in enumerate(dates):
            if d_str >= sig_dt:
                start_pos = idx
                break
        if start_pos is None:
            continue

        try:
            n50_entry = float(rec.get("Benchmark Price (Nifty 50)") or 0.0)
        except (TypeError, ValueError):
            n50_entry = 0.0
        n50_start = None
        if n50_dates:
            for idx, d_str in enumerate(n50_dates):
                if d_str >= sig_dt:
                    n50_start = idx
                    break
            if n50_entry <= 0 and n50_start is not None:
                n50_entry = float(n50_close.iloc[n50_start])

        for bars, col_name, ex_col in HORIZONS:
            if start_pos + bars < len(close_s):
                fut_px = float(close_s.iloc[start_pos + bars])
                ret = round((fut_px / entry_px - 1.0) * 100.0, 2)
                rec[col_name] = f"{ret:.2f}"
                if ex_col and n50_start is not None and n50_entry > 0 and (n50_start + bars < len(n50_close)):
                    n_fut = float(n50_close.iloc[n50_start + bars])
                    n_ret = (n_fut / n50_entry - 1.0) * 100.0
                    rec[ex_col] = f"{round(ret - n_ret, 2):.2f}"
    return records


def update_signal_history(
    signal_date,
    swing_results,
    lt_results,
    regime_info,
    ohlcv_map,
    index_ohlcv_map,
    csv_path=SIGNAL_HISTORY_CSV,
    min_score=SHORTLIST_MIN_SCORE,
    max_new_per_scanner=15,
):
    """
    1. Updates pending 5/10/20/30/60/90D returns on existing signal rows.
    2. Appends newly shortlisted Swing & Long-Term candidates for `signal_date`
       without overwriting historical records.
    3. Computes score deltas vs each symbol's previous logged score.
    """
    os.makedirs(os.path.dirname(os.path.abspath(csv_path)), exist_ok=True)
    existing = load_signal_history(csv_path)
    n50_df = (index_ohlcv_map or {}).get("IDX:Nifty 50")
    existing = _update_forward_returns(existing, ohlcv_map, n50_df)

    # Previous score lookup strictly before `signal_date`
    prev_scores = {}
    for r in existing:
        if r.get("Signal Date", "") < signal_date:
            key = (r.get("Symbol", ""), r.get("Scanner", ""))
            try:
                prev_scores[key] = (r.get("Signal Date", ""), float(r.get("Score") or 0.0))
            except (TypeError, ValueError):
                pass

    n50_cmp = (regime_info or {}).get("nifty50_cmp") or ""
    regime_lbl = (regime_info or {}).get("regime", "Neutral")

    # Deduplicate same-day re-runs cleanly while keeping all prior dates intact
    kept = [r for r in existing if r.get("Signal Date") != signal_date]

    new_entries = []
    # Top shortlisted actionable Swing setups (excludes High Chasing Risk & Weak/Downtrend/Avoid)
    sw_qual = [
        r for r in (swing_results or [])
        if r["swing_score"] >= min_score
        and r.get("chasing_risk") != "High"
        and r["classification"] in ("Potential Entry", "Early Opportunity", "Watch for Breakout", "Recovery Watch")
    ][:max_new_per_scanner]
    for r in sw_qual:
        new_entries.append({
            "Signal Date": signal_date,
            "Symbol": r["symbol"],
            "Scanner": "Swing",
            "Classification": r["classification"],
            "Score": r["swing_score"],
            "Signal Price": r["cmp"],
            "Benchmark Price (Nifty 50)": n50_cmp,
            "Regime": regime_lbl,
            "5D Return %": "", "10D Return %": "", "20D Return %": "",
            "30D Return %": "", "60D Return %": "", "90D Return %": "",
            "5D Excess vs N50 %": "", "20D Excess vs N50 %": "",
        })

    # Top shortlisted Long-Term candidates (Strong + Attractive / Fair / Improving)
    lt_qual = [
        r for r in (lt_results or [])
        if (r.get("longterm_score") or 0) >= min_score
        and r["classification"] in ("Strong + Attractive", "Strong + Fair", "Improving")
        and r.get("cmp")
    ][:max_new_per_scanner]
    for r in lt_qual:
        new_entries.append({
            "Signal Date": signal_date,
            "Symbol": r["symbol"],
            "Scanner": "Long Term",
            "Classification": r["classification"],
            "Score": r["longterm_score_display"],
            "Signal Price": r["cmp"],
            "Benchmark Price (Nifty 50)": n50_cmp,
            "Regime": regime_lbl,
            "5D Return %": "", "10D Return %": "", "20D Return %": "",
            "30D Return %": "", "60D Return %": "", "90D Return %": "",
            "5D Excess vs N50 %": "", "20D Excess vs N50 %": "",
        })

    combined = kept + new_entries
    combined.sort(key=lambda r: (r.get("Signal Date", ""), r.get("Scanner", ""), r.get("Symbol", "")), reverse=True)

    with open(csv_path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=SIGNAL_FIELDS)
        w.writeheader()
        w.writerows([{k: r.get(k, "") for k in SIGNAL_FIELDS} for r in combined])

    # Identify stocks with meaningfully improving Swing scores vs last logged appearance
    improving = []
    for r in (swing_results or []):
        prev = prev_scores.get((r["symbol"], "Swing"))
        if prev and (r["swing_score"] - prev[1]) >= 5.0:
            improving.append({
                "symbol": r["symbol"],
                "scanner": "Swing",
                "prev_score": prev[1],
                "curr_score": r["swing_score"],
                "delta": round(r["swing_score"] - prev[1], 1),
                "classification": r["classification"],
            })
    improving.sort(key=lambda x: -x["delta"])
    return combined, improving
