"""
github_data_signals.py — Daily signal persistence, Changed Today detection,
and lookahead-free historical swing validation for GITHUB DATA.

Strictly scoped to GITHUB DATA: never touches Future Buy or any other sheet tab.
Persists snapshots to `data/snapshots/github_data_signals_history.csv`, which
`.github/workflows/daily_update.yml` automatically commits on each run.
"""

import csv
import datetime
import logging
import os

from github_data_engines import safe_float

log = logging.getLogger(__name__)

_SRC_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(_SRC_DIR)
SIGNAL_HISTORY_PATH = os.path.join(_REPO_ROOT, "data", "snapshots", "github_data_signals_history.csv")

SIGNAL_HISTORY_FIELDS = [
    "Date",
    "Symbol",
    "CMP",
    "Archetype",
    "Long-term Status",
    "Swing Status",
    "Action",
    "Action Reason",
    "Quality Score",
    "Premium/Discount %",
    "RS vs Nifty 50 (1M)",
    "RS vs Nifty 50 (3M)",
    "Risk-Reward Ratio",
]


def _ist_today_str():
    ist = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
    return datetime.datetime.now(ist).strftime("%Y-%m-%d")


def load_previous_signals(history_path=SIGNAL_HISTORY_PATH, today_str=None):
    """
    Loads the most recent signal snapshot strictly before `today_str`.
    Returns dict: {symbol: {"date": str, "lt_status": str, "swing_status": str, "action": str}}.
    Returns {} if the history file does not exist or has no prior date.
    """
    if not history_path or not os.path.exists(history_path):
        return {}
    ref_date = today_str or _ist_today_str()

    rows_by_date = {}
    try:
        with open(history_path, "r", newline="", encoding="utf-8") as fh:
            reader = csv.DictReader(fh)
            for rec in reader:
                d = str(rec.get("Date") or "").strip()
                sym = str(rec.get("Symbol") or "").strip().upper()
                if not d or not sym or d >= ref_date:
                    continue
                rows_by_date.setdefault(d, {})[sym] = {
                    "date": d,
                    "lt_status": str(rec.get("Long-term Status") or "").strip(),
                    "swing_status": str(rec.get("Swing Status") or "").strip(),
                    "action": str(rec.get("Action") or "").strip(),
                }
    except Exception as e:
        log.warning(f"Failed loading previous GITHUB DATA signals from {history_path}: {e}")
        return {}

    if not rows_by_date:
        return {}
    latest_prev_date = max(rows_by_date.keys())
    return rows_by_date[latest_prev_date]


def seed_prev_signals_from_sheet(sh, tab_name="GITHUB DATA"):
    """
    Optional header-aware fallback when local signal CSV has no prior date yet:
    reads existing GITHUB DATA sheet values (read-only) so first local migration
    can still detect changes against the current live sheet state.
    Never modifies any tab.
    """
    try:
        ws = sh.worksheet(tab_name)
        all_vals = ws.get_all_values()
        if len(all_vals) < 3:
            return {}
        headers = [str(h).strip() for h in all_vals[1]]
        col_idx = {h: i for i, h in enumerate(headers)}
        if "Symbol" not in col_idx:
            return {}
        sym_i = col_idx["Symbol"]
        lt_i = col_idx.get("Long-term Status")
        sw_i = col_idx.get("Swing Status")
        act_i = col_idx.get("Action")
        if lt_i is None and sw_i is None and act_i is None:
            return {}

        from sheet_formatter import is_mcap_section_row
        prev = {}
        for row in all_vals[2:]:
            if len(row) <= sym_i or is_mcap_section_row(row):
                continue
            sym = str(row[sym_i]).strip().upper()
            if not sym:
                continue
            prev[sym] = {
                "date": "sheet_prev",
                "lt_status": str(row[lt_i]).strip() if lt_i is not None and len(row) > lt_i else "",
                "swing_status": str(row[sw_i]).strip() if sw_i is not None and len(row) > sw_i else "",
                "action": str(row[act_i]).strip() if act_i is not None and len(row) > act_i else "",
            }
        return prev
    except Exception as e:
        log.debug(f"seed_prev_signals_from_sheet skipped: {e}")
        return {}


def compute_changed_today(symbol, lt_status, swing_status, action, prev_signals):
    """
    Returns 'Yes' if any of Long-term Status, Swing Status, or Action changed
    compared to `prev_signals`, or 'No' otherwise.
    On initial baseline run (`prev_signals` empty), returns 'No'.
    """
    if not prev_signals:
        return "No"
    sym_u = str(symbol or "").strip().upper()
    prev = prev_signals.get(sym_u)
    if not prev:
        return "Yes"
    curr_tuple = (
        str(lt_status or "").strip(),
        str(swing_status or "").strip(),
        str(action or "").strip(),
    )
    prev_tuple = (
        str(prev.get("lt_status") or "").strip(),
        str(prev.get("swing_status") or "").strip(),
        str(prev.get("action") or "").strip(),
    )
    return "Yes" if curr_tuple != prev_tuple else "No"


def save_daily_signals(results, history_path=SIGNAL_HISTORY_PATH, date_str=None):
    """
    Appends or idempotently updates `date_str` rows in `history_path`.
    Safe across repeated runs on the same day (replaces existing rows for `date_str`).
    """
    from github_data_builder import GITHUB_DATA_COLS as C

    run_date = date_str or _ist_today_str()
    os.makedirs(os.path.dirname(os.path.abspath(history_path)), exist_ok=True)

    existing_rows = []
    if os.path.exists(history_path):
        try:
            with open(history_path, "r", newline="", encoding="utf-8") as fh:
                reader = csv.DictReader(fh)
                for rec in reader:
                    if str(rec.get("Date") or "").strip() != run_date:
                        existing_rows.append({k: rec.get(k, "") for k in SIGNAL_HISTORY_FIELDS})
        except Exception as e:
            log.warning(f"Could not read existing signal history ({history_path}): {e}")

    new_rows = []
    for row in results or []:
        def _get(key):
            idx = C.get(key)
            if idx is None or len(row) <= idx:
                return ""
            val = row[idx]
            return "" if val is None else val

        sym = str(_get("symbol")).strip().upper()
        if not sym:
            continue
        new_rows.append({
            "Date": run_date,
            "Symbol": sym,
            "CMP": _get("cmp"),
            "Archetype": _get("archetype"),
            "Long-term Status": _get("long_term_status"),
            "Swing Status": _get("swing_status"),
            "Action": _get("action"),
            "Action Reason": _get("action_reason"),
            "Quality Score": _get("quality_score"),
            "Premium/Discount %": _get("prem_disc_fv_pct"),
            "RS vs Nifty 50 (1M)": _get("rs_nifty_1m"),
            "RS vs Nifty 50 (3M)": _get("rs_nifty_3m"),
            "Risk-Reward Ratio": _get("risk_reward_ratio"),
        })

    combined = existing_rows + new_rows
    combined.sort(key=lambda r: (str(r.get("Date") or ""), str(r.get("Symbol") or "")))

    with open(history_path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=SIGNAL_HISTORY_FIELDS)
        writer.writeheader()
        writer.writerows(combined)

    log.info(f"Saved {len(new_rows)} daily GITHUB DATA signal snapshots for {run_date} -> {history_path}")
    return len(new_rows)


def evaluate_historical_signals(sym, ohlcv_df, nifty_df, sector_df=None, lookback_days=252):
    """
    Replays the redesigned Swing Trading Engine strictly day-by-day over real OHLCV
    history (no lookahead bias) for backtesting and historical validation.

    Args:
        sym: Ticker symbol string.
        ohlcv_df: DataFrame with Close, High, Low, Volume indexed by trading date.
        nifty_df: DataFrame with Nifty 50 Close indexed by trading date.
        sector_df: Optional DataFrame with Sector Index Close indexed by trading date.
        lookback_days: Number of most recent trading sessions to evaluate.

    Returns:
        List of dicts containing Date, Close, Swing Status, RS metrics, and realized
        forward returns (20D close %, 40D max high %, 40D min low %) computed strictly
        from subsequent observed bars (None if fewer than 20/40 bars remain).
    """
    from data_fetcher import compute_technicals_from_ohlcv
    from github_data_engines import evaluate_swing_status

    if ohlcv_df is None or len(ohlcv_df) < 210 or "Close" not in ohlcv_df.columns:
        return []

    close_s = ohlcv_df["Close"].dropna()
    high_s = ohlcv_df["High"].reindex(close_s.index) if "High" in ohlcv_df.columns else close_s
    low_s = ohlcv_df["Low"].reindex(close_s.index) if "Low" in ohlcv_df.columns else close_s
    vol_s = ohlcv_df["Volume"].reindex(close_s.index) if "Volume" in ohlcv_df.columns else None

    nifty_close = nifty_df["Close"].dropna() if (nifty_df is not None and "Close" in nifty_df.columns) else None
    sec_close = sector_df["Close"].dropna() if (sector_df is not None and "Close" in sector_df.columns) else None

    start_pos = max(205, len(close_s) - int(lookback_days))
    records = []

    for pos in range(start_pos, len(close_s)):
        dt = close_s.index[pos]
        dt_str = dt.strftime("%Y-%m-%d") if hasattr(dt, "strftime") else str(dt)[:10]

        c_win = close_s.iloc[:pos + 1]
        h_win = high_s.iloc[:pos + 1]
        l_win = low_s.iloc[:pos + 1]
        v_win = vol_s.iloc[:pos + 1] if vol_s is not None else None

        n_win = nifty_close[nifty_close.index <= dt] if nifty_close is not None else None
        tech = compute_technicals_from_ohlcv(c_win, h_win, l_win, v_win, nifty_history=n_win)

        cmp_v = safe_float(c_win.iloc[-1])
        ret_1m = safe_float(tech.get("return_1m"))
        ret_3m = safe_float(tech.get("return_3m"))

        rs_n1 = None
        rs_n3 = None
        if n_win is not None:
            if ret_1m is not None and len(n_win) >= 22:
                n0_1m = safe_float(n_win.iloc[-22])
                n1_1m = safe_float(n_win.iloc[-1])
                if n0_1m and n0_1m > 0 and n1_1m is not None:
                    rs_n1 = round(ret_1m - ((n1_1m / n0_1m - 1.0) * 100.0), 2)
            if ret_3m is not None and len(n_win) >= 64:
                n0_3m = safe_float(n_win.iloc[-64])
                n1_3m = safe_float(n_win.iloc[-1])
                if n0_3m and n0_3m > 0 and n1_3m is not None:
                    rs_n3 = round(ret_3m - ((n1_3m / n0_3m - 1.0) * 100.0), 2)
        rs_s1 = None
        if sec_close is not None and ret_1m is not None:
            s_win = sec_close[sec_close.index <= dt]
            if len(s_win) >= 22:
                s0 = safe_float(s_win.iloc[-22])
                s1 = safe_float(s_win.iloc[-1])
                if s0 and s0 > 0 and s1 is not None:
                    rs_s1 = round(ret_1m - ((s1 / s0 - 1.0) * 100.0), 2)

        swing_status, swing_reason = evaluate_swing_status(sym, cmp_v, tech, rs_n1, rs_n3, rs_s1)

        fwd_20d_pct = None
        fwd_40d_max_pct = None
        fwd_40d_min_pct = None
        if cmp_v and cmp_v > 0:
            if pos + 20 < len(close_s):
                c20 = safe_float(close_s.iloc[pos + 20])
                if c20 is not None:
                    fwd_20d_pct = round((c20 / cmp_v - 1.0) * 100.0, 2)
            fwd_end = min(len(close_s), pos + 41)
            if fwd_end > pos + 5:
                h_max = safe_float(high_s.iloc[pos + 1:fwd_end].max())
                l_min = safe_float(low_s.iloc[pos + 1:fwd_end].min())
                if h_max is not None:
                    fwd_40d_max_pct = round((h_max / cmp_v - 1.0) * 100.0, 2)
                if l_min is not None:
                    fwd_40d_min_pct = round((l_min / cmp_v - 1.0) * 100.0, 2)

        records.append({
            "date": dt_str,
            "symbol": sym,
            "close": round(cmp_v, 2) if cmp_v is not None else None,
            "swing_status": swing_status,
            "swing_reason": swing_reason,
            "rs_nifty_1m": rs_n1,
            "rs_nifty_3m": rs_n3,
            "rs_sector_1m": rs_s1,
            "pct_above_50dma": tech.get("pct_above_50dma"),
            "pct_above_200dma": tech.get("pct_above_200dma"),
            "vol_ratio_5d_50d": tech.get("vol_ratio_5d_50d"),
            "rsi": tech.get("rsi"),
            "fwd_20d_pct": fwd_20d_pct,
            "fwd_40d_max_pct": fwd_40d_max_pct,
            "fwd_40d_min_pct": fwd_40d_min_pct,
        })

    return records
