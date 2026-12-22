"""
github_data_builder.py — Redesigned 45-column GITHUB DATA table builder & writer.

Strict scope:
  - Applies ONLY to the GITHUB DATA worksheet.
  - Future Buy and all other tabs use `legacy_sheet_schema` and are never altered.
  - Separates Long-term Status and Swing Status into two independent engines,
    computes Action / Action Reason / Changed Today, stores all numeric/percentage
    metrics in clean numeric formats, and outputs 'N/A' instead of silent 0s.
"""

import logging
import math

import sheet_writer
from sheet_formatter import clear_all_formatting_reqs, build_github_data_format_requests, group_rows_by_mcap_tier
from score_engine import get_archetype
from github_data_engines import (
    safe_float,
    get_archetype_display,
    normalize_debt_equity,
    compute_cagr_from_history,
    evaluate_cash_flow,
    compute_quality_score,
    compute_fair_value_range,
    compute_relative_strength,
    compute_swing_levels_and_rr,
    evaluate_long_term_status,
    evaluate_swing_status,
    extract_news_flag,
    derive_main_risk,
    evaluate_action,
)
from github_data_signals import compute_changed_today

log = logging.getLogger("portfolio")


# ══════════════════════════════════════════════
# REDESIGNED GITHUB DATA SCHEMA (45 COLUMNS, 7 GROUPS)
# ══════════════════════════════════════════════
GITHUB_DATA_COLS = {
    # 1. Stock Identification (0..4)
    "row_num": 0,
    "symbol": 1,
    "sector": 2,
    "archetype": 3,
    "industry": 4,
    # 2. Decision Summary (5..9)
    "long_term_status": 5,
    "swing_status": 6,
    "action": 7,
    "action_reason": 8,
    "changed_today": 9,
    # 3. Market Overview (10..16)
    "cmp": 10,
    "pct_from_52w_high": 11,
    "range_52w_pos_pct": 12,
    "return_1w": 13,
    "return_1m": 14,
    "return_3m": 15,
    "return_6m": 16,
    # 4. Momentum & Swing Analysis (17..26)
    "rs_nifty_1m": 17,
    "rs_nifty_3m": 18,
    "rs_sector_1m": 19,
    "pct_above_50dma": 20,
    "pct_above_200dma": 21,
    "vol_ratio_5d_50d": 22,
    "rsi": 23,
    "base_tightness_pct": 24,
    "risk_reward_ratio": 25,
    "swing_levels": 26,
    # 5. Business Quality (27..30)
    "rev_growth_3y_cagr": 27,
    "roe": 28,
    "debt_eq": 29,
    "quality_score": 30,
    # 6. Valuation (31..34)
    "pe": 31,
    "fair_value_low": 32,
    "fair_value_high": 33,
    "prem_disc_fv_pct": 34,
    # 7. Optional Research Information (35..45)
    "mcap": 35,
    "eps": 36,
    "bv": 37,
    "pb": 38,
    "div_yield": 39,
    "roa": 40,
    "pat_growth_cagr": 41,
    "cash_flow_check": 42,
    "news_flag": 43,
    "day_chg_pct": 44,
    "main_risk": 45,
}

GITHUB_DATA_HEADER_NAMES = {
    "row_num": "Row #",
    "symbol": "Symbol",
    "sector": "Sector",
    "archetype": "Archetype",
    "long_term_status": "Long-term Status",
    "swing_status": "Swing Status",
    "action": "Action",
    "action_reason": "Action Reason",
    "changed_today": "Changed Today",
    "cmp": "CMP",
    "pct_from_52w_high": "% from 52W High",
    "range_52w_pos_pct": "52W Range Position %",
    "return_1w": "1W Return %",
    "return_1m": "1M Return %",
    "return_3m": "3M Return %",
    "return_6m": "6M Return %",
    "rs_nifty_1m": "RS vs Nifty 50 (1M)",
    "rs_nifty_3m": "RS vs Nifty 50 (3M)",
    "rs_sector_1m": "RS vs Sector Index (1M)",
    "pct_above_50dma": "% Above/Below 50 DMA",
    "pct_above_200dma": "% Above/Below 200 DMA",
    "vol_ratio_5d_50d": "Volume Ratio (5D/50D)",
    "rsi": "RSI",
    "base_tightness_pct": "Base Tightness %",
    "risk_reward_ratio": "Risk-Reward Ratio",
    "swing_levels": "Entry / SL / Target",
    "rev_growth_3y_cagr": "Revenue Growth (3Y CAGR)",
    "roe": "ROE %",
    "debt_eq": "Debt/Equity",
    "quality_score": "Quality Score",
    "pe": "PE",
    "fair_value_low": "Fair Value Low",
    "fair_value_high": "Fair Value High",
    "prem_disc_fv_pct": "Premium/Discount to Fair Value %",
    "industry": "Industry",
    "mcap": "Market Cap",
    "eps": "EPS",
    "bv": "Book Value",
    "pb": "P/B",
    "div_yield": "Dividend Yield",
    "roa": "ROA",
    "pat_growth_cagr": "PAT Growth CAGR",
    "cash_flow_check": "Cash Flow Check",
    "news_flag": "News Flag",
    "day_chg_pct": "Day Change %",
    "main_risk": "Main Risk",
}

GITHUB_DATA_COL_WIDTHS = {
    "row_num": 42,
    "symbol": 100,
    "sector": 75,
    "archetype": 85,
    "industry": 90,
    "long_term_status": 110,
    "swing_status": 115,
    "action": 85,
    "action_reason": 140,
    "changed_today": 65,
    "cmp": 65,
    "pct_from_52w_high": 75,
    "range_52w_pos_pct": 75,
    "return_1w": 65,
    "return_1m": 65,
    "return_3m": 65,
    "return_6m": 65,
    "rs_nifty_1m": 70,
    "rs_nifty_3m": 70,
    "rs_sector_1m": 75,
    "pct_above_50dma": 70,
    "pct_above_200dma": 70,
    "vol_ratio_5d_50d": 70,
    "rsi": 45,
    "base_tightness_pct": 65,
    "risk_reward_ratio": 65,
    "swing_levels": 145,
    "rev_growth_3y_cagr": 70,
    "roe": 50,
    "debt_eq": 55,
    "quality_score": 60,
    "pe": 45,
    "fair_value_low": 70,
    "fair_value_high": 70,
    "prem_disc_fv_pct": 75,
    "mcap": 75,
    "eps": 45,
    "bv": 55,
    "pb": 45,
    "div_yield": 50,
    "roa": 50,
    "pat_growth_cagr": 70,
    "cash_flow_check": 95,
    "news_flag": 85,
    "day_chg_pct": 55,
    "main_risk": 140,
}

GROUP_DEFS = [
    ("row_num",            "industry",         "1. STOCK IDENTIFICATION"),
    ("long_term_status",   "changed_today",    "2. DECISION SUMMARY"),
    ("cmp",                "return_6m",        "3. MARKET OVERVIEW"),
    ("rs_nifty_1m",        "swing_levels",     "4. MOMENTUM & SWING ANALYSIS"),
    ("rev_growth_3y_cagr", "quality_score",    "5. BUSINESS QUALITY"),
    ("pe",                 "prem_disc_fv_pct", "6. VALUATION"),
    ("mcap",               "main_risk",        "7. OPTIONAL RESEARCH INFORMATION"),
]


def _na(val, digits=2):
    """Return rounded numeric value when present, or explicit 'N/A' (never silent 0)."""
    v = safe_float(val)
    if v is None:
        return "N/A"
    return round(v, digits)


def _na_int(val):
    v = safe_float(val)
    if v is None:
        return "N/A"
    return int(round(v))


def build_result_row(
    sym,
    cmp,
    f,
    tech,
    rev_gr,
    xirr_val="",
    news_data=None,
    benchmark_ctx=None,
    portfolio_ctx=None,
    prev_signals=None,
):
    """
    Build one 45-column row for the redesigned GITHUB DATA sheet.
    Returns `(row, archetype, quality_score_or_0, action)` to preserve caller tuple shape.
    """
    f = f or {}
    tech = tech or {}

    sector_raw = str(f.get("sector") or "").strip()
    industry_raw = str(f.get("industry") or "").strip()
    archetype = get_archetype(sector_raw, industry_raw, sym)
    archetype_display = get_archetype_display(archetype)
    is_etf = (archetype == "ETF")

    sector_out = "ETF / Index" if is_etf and not sector_raw else (sector_raw or "N/A")
    industry_out = "Exchange Traded Fund" if is_etf and not industry_raw else (industry_raw or "N/A")

    cmp_v = safe_float(cmp) or safe_float(tech.get("cmp"))

    # 52W calculations from technicals first, falling back to fundamentals high52/low52
    high52_v = safe_float(tech.get("high52_tech")) or safe_float(f.get("high52"))
    low52_v = safe_float(tech.get("low52_tech")) or safe_float(f.get("low52"))

    pct_from_52h = safe_float(tech.get("pct_from_52w_high"))
    if pct_from_52h is None and cmp_v and high52_v and high52_v > 0:
        pct_from_52h = round((cmp_v - high52_v) / high52_v * 100.0, 2)

    range_52_pos = safe_float(tech.get("range_52w_pos_pct"))
    if range_52_pos is None and cmp_v and high52_v and low52_v and high52_v > low52_v:
        range_52_pos = round(max(0.0, min(100.0, (cmp_v - low52_v) / (high52_v - low52_v) * 100.0)), 2)

    # Returns & technicals
    day_chg = safe_float(tech.get("day_chg_pct"))
    ret_1w = safe_float(tech.get("return_1w"))
    ret_1m = safe_float(tech.get("return_1m"))
    ret_3m = safe_float(tech.get("return_3m"))
    ret_6m = safe_float(tech.get("return_6m"))
    pct_50dma = safe_float(tech.get("pct_above_50dma"))
    pct_200dma = safe_float(tech.get("pct_above_200dma"))
    vol_ratio = safe_float(tech.get("vol_ratio_5d_50d"))
    rsi_v = safe_float(tech.get("rsi"))
    base_tight = safe_float(tech.get("base_tightness_pct"))

    # Relative strength vs Nifty 50 and Sector Index
    rs_nifty_1m, rs_nifty_3m, rs_sector_1m = compute_relative_strength(
        sym, archetype, f, tech, benchmark_ctx
    )

    # Swing levels & Risk-Reward (~7% SL, ~20% target)
    rr_ratio, swing_levels_str, _entry, _sl, _tgt = compute_swing_levels_and_rr(cmp_v, tech)

    # Fundamentals (strictly N/A for ETFs where corporate financials don't apply)
    if is_etf:
        mcap_v = safe_float(f.get("mcap_cr"))
        pe_v = safe_float(f.get("pe"))
        div_v = safe_float(f.get("div"))
        eps_v = bv_v = pb_v = roe_v = roa_v = debt_ratio = None
        rev_cagr = pat_cagr = None
        cf_label, cf_healthy = "N/A (ETF)", None
        quality_score = None
        fv_low = fv_high = prem_disc_pct = None
    else:
        mcap_v = safe_float(f.get("mcap_cr"))
        if mcap_v is not None and mcap_v <= 0:
            mcap_v = None
        pe_v = safe_float(f.get("pe"))
        eps_v = safe_float(f.get("eps"))
        bv_v = safe_float(f.get("bv"))
        pb_v = safe_float(f.get("pb"))
        div_v = safe_float(f.get("div"))
        roe_v = safe_float(f.get("roe"))
        roa_v = safe_float(f.get("roa"))
        debt_ratio = normalize_debt_equity(f, archetype)

        rev_fallback = rev_gr if rev_gr is not None else safe_float(f.get("yf_rev_growth"))
        rev_cagr = compute_cagr_from_history(f.get("rev_history"), max_span_years=3, fallback_yoy=rev_fallback)
        pat_cagr = compute_cagr_from_history(f.get("ni_history"), max_span_years=3, fallback_yoy=f.get("earnings_growth"))

        cf_label, cf_healthy = evaluate_cash_flow(f, archetype)
        quality_score = compute_quality_score(f, archetype, rev_cagr, pat_cagr, debt_ratio, cf_healthy)
        fv_low, fv_high, prem_disc_pct, _mult_fv, _dcf_fv = compute_fair_value_range(
            sym, cmp_v, f, tech, rev_cagr, archetype
        )

    # Independent Engine 1: Long-term Status
    lt_status, lt_reason = evaluate_long_term_status(
        sym, cmp_v, f, archetype, quality_score, roe_v, roa_v,
        rev_cagr, pat_cagr, debt_ratio, cf_healthy, prem_disc_pct,
    )

    # Independent Engine 2: Swing Status
    swing_status, swing_reason = evaluate_swing_status(
        sym, cmp_v, tech, rs_nifty_1m, rs_nifty_3m, rs_sector_1m
    )

    # News Flag & Main Risk
    news_flag = extract_news_flag(news_data)
    main_risk = derive_main_risk(
        archetype, roe_v, roa_v, rev_cagr, pat_cagr, debt_ratio,
        cf_healthy, prem_disc_pct, tech, news_flag,
    )

    # Action Engine & Changed Today
    action, action_reason = evaluate_action(
        archetype, lt_status, swing_status, rr_ratio, rsi_v, news_flag,
        rs_nifty_1m, prem_disc_pct,
    )
    if not action_reason:
        action_reason = swing_reason or lt_reason or "No clear catalyst"
    changed_today = compute_changed_today(sym, lt_status, swing_status, action, prev_signals or {})

    # Populate row in exact GITHUB_DATA_COLS order (45 columns)
    row = [""] * len(GITHUB_DATA_COLS)
    C = GITHUB_DATA_COLS

    # 1. Stock Identification
    row[C["symbol"]] = sym
    row[C["sector"]] = sector_out
    row[C["archetype"]] = archetype_display

    # 2. Decision Summary
    row[C["long_term_status"]] = lt_status
    row[C["swing_status"]] = swing_status
    row[C["action"]] = action
    row[C["action_reason"]] = action_reason
    row[C["changed_today"]] = changed_today

    # 3. Market Overview
    row[C["cmp"]] = _na(cmp_v)
    row[C["pct_from_52w_high"]] = _na(pct_from_52h)
    row[C["range_52w_pos_pct"]] = _na(range_52_pos)
    row[C["return_1w"]] = _na(ret_1w)
    row[C["return_1m"]] = _na(ret_1m)
    row[C["return_3m"]] = _na(ret_3m)
    row[C["return_6m"]] = _na(ret_6m)

    # 4. Momentum & Swing Analysis
    row[C["rs_nifty_1m"]] = _na(rs_nifty_1m)
    row[C["rs_nifty_3m"]] = _na(rs_nifty_3m)
    row[C["rs_sector_1m"]] = _na(rs_sector_1m)
    row[C["pct_above_50dma"]] = _na(pct_50dma)
    row[C["pct_above_200dma"]] = _na(pct_200dma)
    row[C["vol_ratio_5d_50d"]] = _na(vol_ratio)
    row[C["rsi"]] = _na(rsi_v)
    row[C["base_tightness_pct"]] = _na(base_tight)
    row[C["risk_reward_ratio"]] = _na(rr_ratio)
    row[C["swing_levels"]] = swing_levels_str

    # 5. Business Quality
    row[C["rev_growth_3y_cagr"]] = _na(rev_cagr)
    row[C["roe"]] = _na(roe_v)
    row[C["debt_eq"]] = "N/A" if (archetype in ("FINANCIAL_BANK", "FINANCIAL_NBFC", "FINANCIAL_INSURANCE") and debt_ratio is None) else _na(debt_ratio)
    row[C["quality_score"]] = _na_int(quality_score)

    # 6. Valuation
    row[C["pe"]] = _na(pe_v)
    row[C["fair_value_low"]] = _na(fv_low)
    row[C["fair_value_high"]] = _na(fv_high)
    row[C["prem_disc_fv_pct"]] = _na(prem_disc_pct)

    # 7. Optional Research Information
    row[C["industry"]] = industry_out
    row[C["mcap"]] = _na_int(mcap_v)
    row[C["eps"]] = _na(eps_v)
    row[C["bv"]] = _na(bv_v)
    row[C["pb"]] = _na(pb_v)
    row[C["div_yield"]] = _na(div_v)
    row[C["roa"]] = _na(roa_v)
    row[C["pat_growth_cagr"]] = _na(pat_cagr)
    row[C["cash_flow_check"]] = cf_label
    row[C["news_flag"]] = news_flag
    row[C["day_chg_pct"]] = _na(day_chg)
    row[C["main_risk"]] = main_risk

    return row, archetype, (quality_score if quality_score is not None else 0), action


def clean_row(row):
    return [("" if isinstance(v, float) and (math.isnan(v) or math.isinf(v)) else v) for v in row]


def write_github_data(sh, rows, tab_name="GITHUB DATA"):
    C = GITHUB_DATA_COLS
    num_cols = len(C)

    headers = [""] * num_cols
    for key, idx in C.items():
        headers[idx] = GITHUB_DATA_HEADER_NAMES.get(key, key)

    FROZEN_COLS = 2
    group_ranges = [(C[sk], C[ek], label) for sk, ek, label in GROUP_DEFS]
    group_row = [""] * num_cols
    for start_col, end_col, label in group_ranges:
        label_col = FROZEN_COLS if (start_col < FROZEN_COLS <= end_col) else start_col
        group_row[label_col] = label

    display_rows = group_rows_by_mcap_tier(
        [clean_row(r) for r in (rows or [])], C["mcap"], num_cols,
        row_num_col_idx=C["row_num"], label_col_idx=C["symbol"],
    )
    all_data = [group_row, headers] + display_rows

    try:
        ws = sh.worksheet(tab_name)
    except Exception:
        ws = sh.add_worksheet(tab_name, rows=len(all_data) + 20, cols=num_cols)

    try:
        sheet_writer.clear_sheet_safe(ws)
    except Exception as e:
        log.error(f"[write_github_data] tab='{tab_name}' stage='clear worksheet' failed ({type(e).__name__}): {e}")
        raise

    try:
        sheet_writer.batch_update_safe(sh, clear_all_formatting_reqs(ws.id))
    except Exception as e:
        log.error(f"[write_github_data] tab='{tab_name}' stage='clear formatting' failed ({type(e).__name__}): {e}")
        raise

    try:
        sheet_writer.update_sheet_safe(ws, "A1", all_data, value_input_option="USER_ENTERED")
    except Exception as e:
        log.error(f"[write_github_data] tab='{tab_name}' stage='write row data + headers' failed ({type(e).__name__}): {e}.")
        raise

    clear_filter_req = {"clearBasicFilter": {"sheetId": ws.id}}
    reqs = [clear_filter_req] + build_github_data_format_requests(
        ws.id, display_rows, start_row=0, freeze_rows=2, freeze_cols=2, tab_name=tab_name
    )

    try:
        sheet_writer.batch_update_safe(sh, reqs)
    except Exception as e:
        log.error(f"[write_github_data] tab='{tab_name}' stage='apply formatting' failed ({type(e).__name__}): {e}.")
        raise

    log.info(f"{tab_name} tab written and formatted ({len(rows)} rows)")
    return ws
