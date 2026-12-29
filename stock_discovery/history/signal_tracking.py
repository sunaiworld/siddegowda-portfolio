"""
Historical Signal Tracking & Multi-Horizon Forward Performance Evaluator (5/10/20/30/40/60/90 trading days).
Append-only persistence to `data/stock_discovery/signal_history.csv` (deduplicated per Date+Symbol+Scanner).
Tracks:
  - Full signal metadata (Classification, Scores, Chasing Risk, Stop-Loss, Target, Nifty 50/500 benchmarks, Regime)
  - Excess returns vs Nifty 50 & Nifty 500 across 10D, 20D, 40D (plus 5/30/60/90D)
  - Max Adverse Excursion (`Max Adverse % (20D)`), Max Favorable Excursion (`Max Favorable % (20D)`)
  - Chronological Stop-Loss vs Target outcome (`SL/Target Outcome (20D)`)
  - Aggregated performance summary by Classification and by Market Regime
"""

import csv
import logging
import os
import statistics

from stock_discovery.config import SHORTLIST_MIN_SCORE, SIGNAL_HISTORY_CSV

log = logging.getLogger("stock_discovery")

SIGNAL_FIELDS = [
    "Signal Date",
    "Symbol",
    "Scanner",
    "Classification",
    "Score",
    "Momentum Score",
    "Entry Timing Score",
    "Chasing Risk",
    "Signal Price",
    "Stop-Loss",
    "Target",
    "Benchmark Price (Nifty 50)",
    "Benchmark (Nifty 500)",
    "Regime",
    "5D Return %",
    "10D Return %",
    "20D Return %",
    "30D Return %",
    "40D Return %",
    "60D Return %",
    "90D Return %",
    "5D Excess vs N50 %",
    "10D Excess vs N50 %",
    "20D Excess vs N50 %",
    "40D Excess vs N50 %",
    "10D Excess vs N500 %",
    "20D Excess vs N500 %",
    "40D Excess vs N500 %",
    "Max Adverse % (20D)",
    "Max Favorable % (20D)",
    "SL/Target Outcome (20D)",
]

HORIZONS = [
    (5, "5D Return %", "5D Excess vs N50 %", None),
    (10, "10D Return %", "10D Excess vs N50 %", "10D Excess vs N500 %"),
    (20, "20D Return %", "20D Excess vs N50 %", "20D Excess vs N500 %"),
    (30, "30D Return %", None, None),
    (40, "40D Return %", "40D Excess vs N50 %", "40D Excess vs N500 %"),
    (60, "60D Return %", None, None),
    (90, "90D Return %", None, None),
]


def _sf(v):
    try:
        s = str(v or "").strip()
        if not s or s.upper() == "N/A":
            return None
        return float(s)
    except (TypeError, ValueError):
        return None


def load_signal_history(csv_path=SIGNAL_HISTORY_CSV):
    if not os.path.exists(csv_path):
        return []
    with open(csv_path, "r", newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def _update_forward_returns(records, ohlcv_map, nifty50_df, nifty500_df=None):
    """Fill pending forward returns, N50/N500 excess returns, MAE, MFE, and SL/Target hits."""
    n50_close, n50_dates = None, []
    if nifty50_df is not None and not nifty50_df.empty and "Close" in nifty50_df.columns:
        n50_close = nifty50_df["Close"].dropna()
        n50_dates = [idx.strftime("%Y-%m-%d") for idx in n50_close.index]

    n500_close, n500_dates = None, []
    if nifty500_df is not None and not nifty500_df.empty and "Close" in nifty500_df.columns:
        n500_close = nifty500_df["Close"].dropna()
        n500_dates = [idx.strftime("%Y-%m-%d") for idx in n500_close.index]

    def _find_start(dates, sig_dt):
        for idx, d_str in enumerate(dates):
            if d_str >= sig_dt:
                return idx
        return None

    for rec in records:
        sym = rec.get("Symbol", "")
        sig_dt = rec.get("Signal Date", "")
        entry_px = _sf(rec.get("Signal Price"))
        if not entry_px or entry_px <= 0:
            continue

        df = ohlcv_map.get(sym)
        if df is None or df.empty or "Close" not in df.columns:
            continue
        close_s = df["Close"].dropna()
        dates = [idx.strftime("%Y-%m-%d") for idx in close_s.index]
        start_pos = _find_start(dates, sig_dt)
        if start_pos is None:
            continue

        n50_start = _find_start(n50_dates, sig_dt) if n50_dates else None
        n50_entry = _sf(rec.get("Benchmark Price (Nifty 50)"))
        if (not n50_entry or n50_entry <= 0) and n50_start is not None:
            n50_entry = float(n50_close.iloc[n50_start])

        n500_start = _find_start(n500_dates, sig_dt) if n500_dates else None
        n500_entry = _sf(rec.get("Benchmark (Nifty 500)"))
        if (not n500_entry or n500_entry <= 0) and n500_start is not None:
            n500_entry = float(n500_close.iloc[n500_start])
            rec["Benchmark (Nifty 500)"] = round(n500_entry, 2)

        for bars, col_name, ex50_col, ex500_col in HORIZONS:
            if start_pos + bars < len(close_s):
                fut_px = float(close_s.iloc[start_pos + bars])
                ret = round((fut_px / entry_px - 1.0) * 100.0, 2)
                rec[col_name] = f"{ret:.2f}"
                if ex50_col and n50_start is not None and n50_entry and n50_entry > 0 and (n50_start + bars < len(n50_close)):
                    n_ret = (float(n50_close.iloc[n50_start + bars]) / n50_entry - 1.0) * 100.0
                    rec[ex50_col] = f"{round(ret - n_ret, 2):.2f}"
                if ex500_col and n500_start is not None and n500_entry and n500_entry > 0 and (n500_start + bars < len(n500_close)):
                    n500_ret = (float(n500_close.iloc[n500_start + bars]) / n500_entry - 1.0) * 100.0
                    rec[ex500_col] = f"{round(ret - n500_ret, 2):.2f}"

        # 20D MAE / MFE & Chronological Stop-Loss vs Target tracking
        fut_slice = df.iloc[start_pos + 1 : start_pos + 21]
        if not fut_slice.empty:
            lows = fut_slice["Low"] if "Low" in fut_slice.columns else fut_slice["Close"]
            highs = fut_slice["High"] if "High" in fut_slice.columns else fut_slice["Close"]
            min_low = float(lows.min())
            max_high = float(highs.max())
            rec["Max Adverse % (20D)"] = f"{round((min_low / entry_px - 1.0) * 100.0, 2):.2f}"
            rec["Max Favorable % (20D)"] = f"{round((max_high / entry_px - 1.0) * 100.0, 2):.2f}"

            sl_v = _sf(rec.get("Stop-Loss"))
            tgt_v = _sf(rec.get("Target"))
            if sl_v and tgt_v:
                outcome = "Open" if len(fut_slice) < 20 else "Expired"
                for lo, hi in zip(lows, highs):
                    if float(lo) <= sl_v:
                        outcome = "Stop-Loss Hit"
                        break
                    if float(hi) >= tgt_v:
                        outcome = "Target Hit"
                        break
                rec["SL/Target Outcome (20D)"] = outcome
    return records


def summarize_signal_performance(records):
    """Aggregate realized Signal History metrics by Classification and Market Regime."""
    def _agg(rows):
        r10 = [_sf(r.get("10D Return %")) for r in rows]
        r20 = [_sf(r.get("20D Return %")) for r in rows]
        r40 = [_sf(r.get("40D Return %")) for r in rows]
        ex50 = [_sf(r.get("20D Excess vs N50 %")) for r in rows]
        ex500 = [_sf(r.get("20D Excess vs N500 %")) for r in rows]
        maes = [_sf(r.get("Max Adverse % (20D)")) for r in rows]
        mfes = [_sf(r.get("Max Favorable % (20D)")) for r in rows]

        r10 = [x for x in r10 if x is not None]
        r20 = [x for x in r20 if x is not None]
        r40 = [x for x in r40 if x is not None]
        ex50 = [x for x in ex50 if x is not None]
        ex500 = [x for x in ex500 if x is not None]
        maes = [x for x in maes if x is not None]
        mfes = [x for x in mfes if x is not None]

        outs = [str(r.get("SL/Target Outcome (20D)") or "") for r in rows if str(r.get("SL/Target Outcome (20D)") or "") in ("Target Hit", "Stop-Loss Hit", "Expired")]
        sl_rate = round(sum(1 for o in outs if o == "Stop-Loss Hit") / len(outs) * 100.0, 1) if outs else None
        tgt_rate = round(sum(1 for o in outs if o == "Target Hit") / len(outs) * 100.0, 1) if outs else None

        return {
            "count": len(rows),
            "avg_10d_pct": round(statistics.mean(r10), 2) if r10 else None,
            "avg_20d_pct": round(statistics.mean(r20), 2) if r20 else None,
            "avg_40d_pct": round(statistics.mean(r40), 2) if r40 else None,
            "avg_ex_n50_20d_pct": round(statistics.mean(ex50), 2) if ex50 else None,
            "avg_ex_n500_20d_pct": round(statistics.mean(ex500), 2) if ex500 else None,
            "avg_mae_20d_pct": round(statistics.mean(maes), 2) if maes else None,
            "avg_mfe_20d_pct": round(statistics.mean(mfes), 2) if mfes else None,
            "sl_hit_rate_pct": sl_rate,
            "target_hit_rate_pct": tgt_rate,
        }

    by_cls = {}
    by_reg = {}
    for rec in records or []:
        cls = rec.get("Classification") or "Unknown"
        reg = rec.get("Regime") or "Neutral"
        by_cls.setdefault(cls, []).append(rec)
        by_reg.setdefault(reg, []).append(rec)

    return {
        "by_classification": {k: _agg(v) for k, v in sorted(by_cls.items())},
        "by_regime": {k: _agg(v) for k, v in sorted(by_reg.items())},
    }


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
    1. Updates pending 5/10/20/30/40/60/90D returns, MAE/MFE, and SL/Target hits without
       overwriting prior signal rows.
    2. Appends newly shortlisted Swing & Long-Term candidates for `signal_date`.
    3. Computes score deltas vs previous logged signals.
    """
    os.makedirs(os.path.dirname(os.path.abspath(csv_path)), exist_ok=True)
    existing = load_signal_history(csv_path)
    n50_df = (index_ohlcv_map or {}).get("IDX:Nifty 50")
    n500_df = (index_ohlcv_map or {}).get("IDX:Nifty 500")
    existing = _update_forward_returns(existing, ohlcv_map, n50_df, nifty500_df=n500_df)

    prev_scores = {}
    for r in existing:
        if r.get("Signal Date", "") < signal_date:
            key = (r.get("Symbol", ""), r.get("Scanner", ""))
            v = _sf(r.get("Score"))
            if v is not None:
                prev_scores[key] = (r.get("Signal Date", ""), v)

    n50_cmp = (regime_info or {}).get("nifty50_cmp") or ""
    n500_cmp = ""
    if n500_df is not None and not n500_df.empty and "Close" in n500_df.columns:
        n500_cmp = round(float(n500_df["Close"].dropna().iloc[-1]), 2)
    regime_lbl = (regime_info or {}).get("regime", "Neutral")

    kept = [r for r in existing if r.get("Signal Date") != signal_date]

    def _blank_outcomes():
        return {f: "" for f in SIGNAL_FIELDS[14:]}

    new_entries = []
    sw_qual = [
        r for r in (swing_results or [])
        if r["swing_score"] >= min_score
        and r.get("chasing_risk") != "High"
        and r["classification"] in ("Potential Entry", "Early Opportunity", "Watch for Breakout", "Recovery Watch")
    ][:max_new_per_scanner]
    for r in sw_qual:
        rec = {
            "Signal Date": signal_date,
            "Symbol": r["symbol"],
            "Scanner": "Swing",
            "Classification": r["classification"],
            "Score": r["swing_score"],
            "Momentum Score": r.get("momentum_score", ""),
            "Entry Timing Score": r.get("entry_timing_score", ""),
            "Chasing Risk": r.get("chasing_risk", ""),
            "Signal Price": r["cmp"],
            "Stop-Loss": r.get("stop_loss") if r.get("stop_loss") is not None else "",
            "Target": r.get("target") if r.get("target") is not None else "",
            "Benchmark Price (Nifty 50)": n50_cmp,
            "Benchmark (Nifty 500)": n500_cmp,
            "Regime": regime_lbl,
        }
        rec.update(_blank_outcomes())
        new_entries.append(rec)

    lt_qual = [
        r for r in (lt_results or [])
        if (r.get("longterm_score") or 0) >= min_score
        and r["classification"] in ("Strong + Attractive", "Strong + Fair", "Improving")
        and r.get("cmp")
    ][:max_new_per_scanner]
    for r in lt_qual:
        rec = {
            "Signal Date": signal_date,
            "Symbol": r["symbol"],
            "Scanner": "Long Term",
            "Classification": r["classification"],
            "Score": r["longterm_score_display"],
            "Momentum Score": "",
            "Entry Timing Score": r.get("lt_entry", ""),
            "Chasing Risk": "",
            "Signal Price": r["cmp"],
            "Stop-Loss": "",
            "Target": r.get("fair_value") if r.get("fair_value") is not None else "",
            "Benchmark Price (Nifty 50)": n50_cmp,
            "Benchmark (Nifty 500)": n500_cmp,
            "Regime": regime_lbl,
        }
        rec.update(_blank_outcomes())
        new_entries.append(rec)

    combined = kept + new_entries
    combined.sort(key=lambda r: (r.get("Signal Date", ""), r.get("Scanner", ""), r.get("Symbol", "")), reverse=True)

    with open(csv_path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=SIGNAL_FIELDS)
        w.writeheader()
        w.writerows([{k: r.get(k, "") for k in SIGNAL_FIELDS} for r in combined])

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
