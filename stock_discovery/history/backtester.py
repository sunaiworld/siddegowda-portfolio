"""
Lookahead-Free Historical Backtesting Engine for Stock Discovery.

Evaluates historical Swing signals on slices strictly <= `eval_date`:
  - Opportunity Score Buckets: Score 80+, Score 65-79, < 65 baseline
  - Performance by Classification (`Potential Entry`, `Early Opportunity`, `Watch for Breakout`,
    `Recovery Watch`, `Watch for Pullback`, `Weak Momentum`, `Downtrend`)
  - Performance by Market Regime (`Bullish`, `Neutral`, `Bearish`)
  - Horizons: 10D (~2W), 20D (~4W), 40D (~8W) net of 0.35% round-trip cost
  - Benchmark excess return vs Nifty 50 / Nifty 500, MAE, MFE, Stop-Loss Hit Rate %, Target Hit Rate %
"""

import json
import os
import statistics

from stock_discovery.config import BACKTEST_REPORT_JSON, BACKTEST_ROUNDTRIP_COST_PCT
from stock_discovery.data.market_regime import analyze_market_regime
from stock_discovery.scoring.swing_score import (
    assess_chasing_risk,
    compute_entry_timing_score,
    compute_momentum_score,
    compute_swing_opportunity_score,
)
from stock_discovery.technical.indicators import compute_indicators
from stock_discovery.technical.relative_strength import compute_relative_strength
from stock_discovery.technical.swing_scanner import _compute_structural_risk_reward, classify_swing_setup
from stock_discovery.universe.nifty500 import load_point_in_time_universe


def _bucket_stats(trades, cost_pct=BACKTEST_ROUNDTRIP_COST_PCT):
    if not trades:
        return {
            "count": 0,
            "avg_10d_net_pct": None,
            "avg_20d_net_pct": None,
            "avg_40d_net_pct": None,
            "median_20d_net_pct": None,
            "avg_20d_excess_n50_pct": None,
            "avg_20d_excess_n500_pct": None,
            "hit_rate_20d_pct": None,
            "false_positive_rate_pct": None,
            "avg_mae_20d_pct": None,
            "avg_mfe_20d_pct": None,
            "sl_hit_rate_20d_pct": None,
            "target_hit_rate_20d_pct": None,
        }

    def _mean(vals):
        v = [x for x in vals if x is not None]
        return round(statistics.mean(v), 2) if v else None

    net_10 = [t["ret_10d"] - cost_pct for t in trades if t["ret_10d"] is not None]
    net_20 = [t["ret_20d"] - cost_pct for t in trades if t["ret_20d"] is not None]
    net_40 = [t["ret_40d"] - cost_pct for t in trades if t["ret_40d"] is not None]
    ex_n50 = [t["ex_n50_20d"] - cost_pct for t in trades if t["ex_n50_20d"] is not None]
    ex_n500 = [t["ex_n500_20d"] - cost_pct for t in trades if t["ex_n500_20d"] is not None]
    maes = [t["mae_20d"] for t in trades if t["mae_20d"] is not None]
    mfes = [t["mfe_20d"] for t in trades if t["mfe_20d"] is not None]
    sl_eval = [t for t in trades if t.get("sl_hit") is not None]

    hits = sum(1 for x in net_20 if x > 0)
    fp = sum(1 for x in net_20 if x < -5.0)
    sl_hits = sum(1 for t in sl_eval if t["sl_hit"])
    tgt_hits = sum(1 for t in sl_eval if t["target_hit"])
    return {
        "count": len(trades),
        "avg_10d_net_pct": _mean(net_10),
        "avg_20d_net_pct": _mean(net_20),
        "avg_40d_net_pct": _mean(net_40),
        "median_20d_net_pct": round(statistics.median(net_20), 2) if net_20 else None,
        "avg_20d_excess_n50_pct": _mean(ex_n50),
        "avg_20d_excess_n500_pct": _mean(ex_n500),
        "hit_rate_20d_pct": round(hits / len(net_20) * 100.0, 1) if net_20 else None,
        "false_positive_rate_pct": round(fp / len(net_20) * 100.0, 1) if net_20 else None,
        "avg_mae_20d_pct": _mean(maes),
        "avg_mfe_20d_pct": _mean(mfes),
        "sl_hit_rate_20d_pct": round(sl_hits / len(sl_eval) * 100.0, 1) if sl_eval else None,
        "target_hit_rate_20d_pct": round(tgt_hits / len(sl_eval) * 100.0, 1) if sl_eval else None,
    }


def run_swing_backtest(
    universe_records,
    ohlcv_map,
    index_ohlcv_map,
    step_days=10,
    min_history_bars=210,
    report_path=BACKTEST_REPORT_JSON,
):
    """
    Runs a deterministic, zero-lookahead walk-forward swing backtest across
    all available OHLCV trading sessions (2W/4W/8W horizons, MAE/MFE, SL/Target hits).
    """
    n50_df = index_ohlcv_map.get("IDX:Nifty 50")
    n500_df = index_ohlcv_map.get("IDX:Nifty 500")
    if n50_df is None or len(n50_df) < min_history_bars + 25:
        return {"error": "Insufficient Nifty 50 history for backtest"}

    n50_dates = list(n50_df.index)
    sample_positions = list(range(min_history_bars, len(n50_dates) - 21, max(1, int(step_days))))
    if not sample_positions:
        return {"error": "No evaluation dates within available lookback window"}

    ind_map = {r["Symbol"]: r.get("Industry", "") for r in universe_records}

    bucket_80_plus = []
    bucket_65_79 = []
    bucket_below_65 = []
    by_classification = {}
    by_regime = {}
    pit_used_dates = 0
    fallback_dates = 0

    for pos in sample_positions:
        eval_ts = n50_dates[pos]
        eval_dt_str = eval_ts.strftime("%Y-%m-%d")
        pit_recs, is_pit, _ = load_point_in_time_universe(eval_dt_str)
        if is_pit:
            pit_used_dates += 1
            active_syms = [r["Symbol"] for r in pit_recs]
        else:
            fallback_dates += 1
            active_syms = [r["Symbol"] for r in universe_records]

        idx_slice = {
            k: df.loc[df.index <= eval_ts]
            for k, df in index_ohlcv_map.items()
            if df is not None and not df.empty
        }

        n50_sub = idx_slice.get("IDX:Nifty 50")
        n500_sub = idx_slice.get("IDX:Nifty 500")
        n50_entry = float(n50_sub["Close"].iloc[-1])
        n50_20d_fut = float(n50_df["Close"].iloc[pos + 20])
        n50_ret_20d = (n50_20d_fut / n50_entry - 1.0) * 100.0

        n500_ret_20d = None
        if n500_df is not None and len(n500_df) > pos + 20 and n500_sub is not None and not n500_sub.empty:
            n500_entry = float(n500_sub["Close"].iloc[-1])
            n500_fut_df = n500_df.loc[n500_df.index > eval_ts]
            if len(n500_fut_df) >= 20 and n500_entry > 0:
                n500_ret_20d = (float(n500_fut_df["Close"].iloc[19]) / n500_entry - 1.0) * 100.0

        eval_inds = {}
        day_rows = []
        for sym in active_syms:
            df = ohlcv_map.get(sym)
            if df is None or df.empty:
                continue
            df_past = df.loc[df.index <= eval_ts]
            if len(df_past) < min_history_bars:
                continue
            ind = compute_indicators(df_past)
            if not ind or not ind.get("cmp"):
                continue
            eval_inds[sym] = ind
            day_rows.append((sym, ind, df))

        regime_info = analyze_market_regime(idx_slice, eval_inds)
        regime_lbl = regime_info.get("regime", "Neutral")

        for sym, ind, df_full in day_rows:
            rs = compute_relative_strength(ind, ind_map.get(sym, ""), idx_slice)
            lvl = _compute_structural_risk_reward(ind)
            crr = lvl["rr_ratio"]
            mom, _ = compute_momentum_score(ind, rs, regime_info)
            crisk, _ = assess_chasing_risk(ind, rs, current_rr=crr)
            et = compute_entry_timing_score(ind, rs, current_rr=crr, chasing_risk=crisk)
            score = compute_swing_opportunity_score(mom, et, crr, crisk, ind)
            setup = classify_swing_setup(
                ind, rs, score, momentum_score=mom, entry_timing_score=et, chasing_risk=crisk, rr_ratio=crr
            )

            df_fut = df_full.loc[df_full.index > eval_ts]
            if len(df_fut) < 20:
                continue
            entry_px = ind["cmp"]
            c10 = float(df_fut["Close"].iloc[9])
            c20 = float(df_fut["Close"].iloc[19])
            c40 = float(df_fut["Close"].iloc[39]) if len(df_fut) >= 40 else None
            lows_20 = df_fut["Low"].iloc[:20]
            highs_20 = df_fut["High"].iloc[:20]
            mae_20d = round((float(lows_20.min()) / entry_px - 1.0) * 100.0, 2)
            mfe_20d = round((float(highs_20.max()) / entry_px - 1.0) * 100.0, 2)

            sl_v = lvl.get("stop_loss")
            tgt_v = lvl.get("target")
            sl_hit = tgt_hit = None
            if sl_v and tgt_v:
                sl_hit = False
                tgt_hit = False
                for lo, hi in zip(lows_20, highs_20):
                    if float(lo) <= sl_v:
                        sl_hit = True
                        break
                    if float(hi) >= tgt_v:
                        tgt_hit = True
                        break

            rec = {
                "date": eval_dt_str,
                "symbol": sym,
                "score": score,
                "setup": setup,
                "regime": regime_lbl,
                "ret_10d": round((c10 / entry_px - 1.0) * 100.0, 2),
                "ret_20d": round((c20 / entry_px - 1.0) * 100.0, 2),
                "ret_40d": round((c40 / entry_px - 1.0) * 100.0, 2) if c40 is not None else None,
                "ex_n50_20d": round(((c20 / entry_px - 1.0) * 100.0) - n50_ret_20d, 2),
                "ex_n500_20d": round(((c20 / entry_px - 1.0) * 100.0) - n500_ret_20d, 2) if n500_ret_20d is not None else None,
                "mae_20d": mae_20d,
                "mfe_20d": mfe_20d,
                "sl_hit": sl_hit,
                "target_hit": tgt_hit,
            }
            if score >= 80.0:
                bucket_80_plus.append(rec)
            elif score >= 65.0:
                bucket_65_79.append(rec)
            else:
                bucket_below_65.append(rec)

            by_classification.setdefault(setup, []).append(rec)
            if score >= 65.0:
                by_regime.setdefault(regime_lbl, []).append(rec)

    fn_count = sum(1 for t in bucket_below_65 if (t["ret_20d"] or 0.0) >= 15.0)
    fn_rate = round(fn_count / len(bucket_below_65) * 100.0, 1) if bucket_below_65 else None

    summary = {
        "eval_dates_count": len(sample_positions),
        "window_start": n50_dates[sample_positions[0]].strftime("%Y-%m-%d"),
        "window_end": n50_dates[sample_positions[-1]].strftime("%Y-%m-%d"),
        "roundtrip_cost_pct": BACKTEST_ROUNDTRIP_COST_PCT,
        "point_in_time_dates": pit_used_dates,
        "current_constituent_fallback_dates": fallback_dates,
        "score_80_plus": _bucket_stats(bucket_80_plus),
        "score_65_79": _bucket_stats(bucket_65_79),
        "score_below_65_baseline": _bucket_stats(bucket_below_65),
        "by_classification": {k: _bucket_stats(v) for k, v in sorted(by_classification.items())},
        "by_regime": {k: _bucket_stats(v) for k, v in sorted(by_regime.items())},
        "false_negative_15pct_count": fn_count,
        "false_negative_15pct_rate_pct": fn_rate,
        "longterm_backtest_limitation": (
            "6M/12M historical Long-Term fundamental backtest cannot be cleanly simulated prior to Day 1 "
            "because free Yahoo Finance lacks historical point-in-time balance-sheet snapshots and NSE "
            "historical constituent archives; daily fundamentals_cache.sqlite and signal_history.csv "
            "accumulate point-in-time ground truth going forward for 6M/12M verification."
        ),
    }
    if report_path:
        os.makedirs(os.path.dirname(os.path.abspath(report_path)), exist_ok=True)
        with open(report_path, "w", encoding="utf-8") as fh:
            json.dump(summary, fh, indent=2)
    return summary
