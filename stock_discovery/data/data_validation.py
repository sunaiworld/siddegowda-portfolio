"""
Data validation & freshness scoring layer for NSE 500 stocks.

Checks price continuity, missing bars, staleness, split discontinuities,
delivery data availability, and fundamental completeness before scoring.
"""

import datetime
import math

from stock_discovery.config import FUNDAMENTALS_TTL_DAYS, MIN_BARS_BASIC_TECHNICAL, MIN_BARS_FULL_TECHNICAL


def validate_price_data(sym, ohlcv_df, target_date_str=None):
    """
    Validates OHLCV DataFrame for `sym`.
    Returns dict:
      valid (bool), bar_count (int), latest_date (str), stale_days (int|None),
      has_delivery (bool), anomalies (list[str]), price_confidence ('High'|'Medium'|'Low').
    """
    flags = []
    if ohlcv_df is None or ohlcv_df.empty or "Close" not in ohlcv_df.columns:
        return {
            "valid": False,
            "bar_count": 0,
            "latest_date": None,
            "stale_days": None,
            "has_delivery": False,
            "anomalies": ["Missing OHLCV history"],
            "price_confidence": "Low",
        }

    close = ohlcv_df["Close"].dropna()
    bar_count = len(close)
    if bar_count < MIN_BARS_BASIC_TECHNICAL:
        flags.append(f"Short history ({bar_count} bars)")
    if (close <= 0).any():
        flags.append("Non-positive close price present")

    # Single-day jump anomaly check (> 45% absolute daily jump might indicate unadjusted split)
    pct_diff = close.pct_change().dropna().abs()
    if not pct_diff.empty and float(pct_diff.max()) > 0.45:
        flags.append(f"Extreme 1D move ({float(pct_diff.max())*100:.0f}% — verify split/bonus)")

    latest_ts = close.index[-1]
    latest_date = latest_ts.strftime("%Y-%m-%d") if hasattr(latest_ts, "strftime") else str(latest_ts)[:10]

    stale_days = None
    if target_date_str:
        try:
            d_ref = datetime.date.fromisoformat(target_date_str)
            d_lat = datetime.date.fromisoformat(latest_date)
            stale_days = (d_ref - d_lat).days
            if stale_days > 4:
                flags.append(f"Stale price ({stale_days}d behind {target_date_str})")
        except Exception:
            pass

    has_delivery = False
    if "DelivPct" in ohlcv_df.columns:
        deliv = ohlcv_df["DelivPct"].dropna()
        has_delivery = len(deliv) > 0 and not math.isnan(float(deliv.iloc[-1]))

    valid = (bar_count >= MIN_BARS_BASIC_TECHNICAL) and not (close <= 0).any()
    if valid and bar_count >= MIN_BARS_FULL_TECHNICAL and (stale_days is None or stale_days <= 4):
        conf = "High" if has_delivery else "Medium"
    elif valid:
        conf = "Medium"
    else:
        conf = "Low"

    return {
        "valid": valid,
        "bar_count": bar_count,
        "latest_date": latest_date,
        "stale_days": stale_days,
        "has_delivery": has_delivery,
        "anomalies": flags,
        "price_confidence": conf,
    }


def validate_fundamental_data(sym, f, today_str=None):
    """
    Validates fundamental payload for `sym`. Never invents missing fields.
    Returns dict:
      has_fundamentals (bool), coverage_pct (float), reporting_period (str),
      fetched_date (str), is_stale (bool), missing_fields (list[str]),
      fundamental_confidence ('High'|'Medium'|'Low').
    """
    f = f or {}
    if not f:
        return {
            "has_fundamentals": False,
            "coverage_pct": 0.0,
            "reporting_period": "N/A",
            "fetched_date": "N/A",
            "is_stale": True,
            "missing_fields": ["All fundamental fields missing"],
            "fundamental_confidence": "Low",
        }

    key_checks = [
        ("mcap_cr", "Market Cap"),
        ("pe", "PE"),
        ("pb", "P/B"),
        ("roe", "ROE"),
        ("rev_history", "Revenue History"),
        ("ni_history", "PAT History"),
        ("ocf_history", "OCF History"),
    ]
    missing = []
    present = 0
    for key, label in key_checks:
        val = f.get(key)
        ok = bool(val) if isinstance(val, dict) else (val is not None)
        if ok:
            present += 1
        else:
            missing.append(label)

    coverage_pct = round(present / len(key_checks) * 100.0, 1)
    rep_period = str(f.get("reporting_period") or "").strip() or "N/A"
    fetched_date = str(f.get("fetched_date") or "").strip() or "N/A"

    is_stale = False
    if fetched_date != "N/A":
        try:
            ref_d = datetime.date.fromisoformat(today_str) if today_str else datetime.date.today()
            f_d = datetime.date.fromisoformat(fetched_date)
            is_stale = (ref_d - f_d).days > FUNDAMENTALS_TTL_DAYS
        except Exception:
            is_stale = True
    else:
        is_stale = True

    if coverage_pct >= 80.0 and not is_stale:
        conf = "High"
    elif coverage_pct >= 50.0:
        conf = "Medium"
    else:
        conf = "Low"

    return {
        "has_fundamentals": present >= 3,
        "coverage_pct": coverage_pct,
        "reporting_period": rep_period,
        "fetched_date": fetched_date,
        "is_stale": is_stale,
        "missing_fields": missing,
        "fundamental_confidence": conf,
    }
