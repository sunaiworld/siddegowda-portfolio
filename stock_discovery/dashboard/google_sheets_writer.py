"""
Writes and formats the 4 independent Stock Discovery tabs in Google Sheets:
  1. Stock Dashboard
  2. Swing Scanner
  3. Long Term Scanner
  4. Signal History

Strictly NEVER reads, clears, or writes any existing portfolio tabs
(Portfolio, GITHUB DATA, Future Buy, Dashboard, Mutual Funds, Dividends, etc.).
"""

import logging
import math

import sheet_formatter
import sheet_writer
from stock_discovery.config import DISCOVERY_TABS, MAX_DASHBOARD_ROWS
from stock_discovery.dashboard import sheet_colors

log = logging.getLogger("stock_discovery")


def _clean_cell(v):
    if v is None:
        return "N/A"
    if isinstance(v, float):
        if math.isnan(v) or math.isinf(v):
            return "N/A"
        return round(v, 2)
    return v


def _clean_table(rows):
    return [[_clean_cell(c) for c in row] for row in rows]


def _common_table_reqs(ws_id, num_total_rows, num_cols, curr_cols=(), pct_cols=(), num_pats=(), clip_cols=()):
    """Shared number, currency, percentage, clip, row-height, and AutoFilter formatting."""
    reqs = []
    if num_total_rows > 1:
        for c in curr_cols:
            reqs += sheet_formatter.get_currency_format_reqs(ws_id, 1, num_total_rows, c, c + 1)
        for c in pct_cols:
            reqs += sheet_formatter.get_percentage_format_reqs(ws_id, 1, num_total_rows, c, c + 1)
        for c, pat in num_pats:
            reqs += sheet_formatter.get_number_format_reqs(ws_id, 1, num_total_rows, c, c + 1, pattern=pat)
        for c in clip_cols:
            reqs.append({
                "repeatCell": {
                    "range": {"sheetId": ws_id, "startRowIndex": 1, "endRowIndex": num_total_rows, "startColumnIndex": c, "endColumnIndex": c + 1},
                    "cell": {"userEnteredFormat": {"wrapStrategy": "CLIP", "verticalAlignment": "MIDDLE"}},
                    "fields": "userEnteredFormat.wrapStrategy,userEnteredFormat.verticalAlignment",
                }
            })
        reqs.append({
            "updateDimensionProperties": {
                "range": {"sheetId": ws_id, "dimension": "ROWS", "startIndex": 1, "endIndex": num_total_rows},
                "properties": {"pixelSize": 21},
                "fields": "pixelSize",
            }
        })
    reqs.append({
        "setBasicFilter": {
            "filter": {
                "range": {"sheetId": ws_id, "startRowIndex": 0, "endRowIndex": num_total_rows, "startColumnIndex": 0, "endColumnIndex": num_cols}
            }
        }
    })
    return reqs


def _write_tab(sh, tab_name, all_data, widths, freeze_rows=1, freeze_cols=1, extra_reqs=None, full_color_grid=False):
    assert tab_name in DISCOVERY_TABS, f"Refusing unauthorized tab write: {tab_name}"
    num_cols = max((len(r) for r in all_data), default=1)
    padded = [list(r) + [""] * (num_cols - len(r)) for r in _clean_table(all_data)]

    try:
        ws = sh.worksheet(tab_name)
    except Exception:
        ws = sh.add_worksheet(tab_name, rows=max(len(padded) + 20, 60), cols=max(num_cols, 10))

    sheet_writer.clear_sheet_safe(ws)
    sheet_writer.batch_update_safe(sh, sheet_formatter.clear_all_formatting_reqs(ws.id))
    sheet_writer.update_sheet_safe(ws, "A1", padded, value_input_option="USER_ENTERED")

    # Pass 0 to get_structural_format_reqs when full_color_grid=True so we don't emit
    # 500 redundant zebra repeatCell requests (updateCells colors 100% of data cells).
    struct_rows = 0 if full_color_grid else max(len(padded) - freeze_rows, 0)
    reqs = [{"clearBasicFilter": {"sheetId": ws.id}}]
    if freeze_rows > 0:
        reqs += sheet_formatter.get_structural_format_reqs(
            ws.id,
            struct_rows,
            num_cols,
            widths=widths[:num_cols] if widths else None,
            freeze_rows=freeze_rows,
            freeze_cols=freeze_cols,
            header_row_idx=freeze_rows - 1,
        )
    elif widths:
        reqs += [{
            "updateDimensionProperties": {
                "range": {"sheetId": ws.id, "dimension": "COLUMNS", "startIndex": i, "endIndex": i + 1},
                "properties": {"pixelSize": w},
                "fields": "pixelSize",
            }
        } for i, w in enumerate(widths[:num_cols])]

    if extra_reqs:
        reqs += extra_reqs(ws.id, padded)
    sheet_writer.batch_update_safe(sh, reqs)
    log.info(f"[sheets] Wrote '{tab_name}' ({len(padded)} rows x {num_cols} cols)")
    return ws


def _is_small_cap(sym, row_mcap=None, mcap_by_sym=None):
    mcap = row_mcap if row_mcap is not None else (mcap_by_sym or {}).get(sym)
    return sheet_formatter.get_mcap_category(mcap) == "Small Cap"


def write_stock_dashboard(sh, trading_date, regime_info, swing_results, lt_results, improving, events_high, meta_stats, mcap_by_sym=None, signal_records=None):
    """Tab 1: Stock Dashboard — 30-60 second Daily Priority List, Regime/Sector Intelligence & Signal Performance."""
    from stock_discovery.history.signal_tracking import summarize_signal_performance

    rows = []
    banner_rows = []
    hdr_rows = []
    spans = {}

    caution_lbl = regime_info.get("regime_caution", "Moderate")
    rows.append(["PERSONAL STOCK INTELLIGENCE — 60s DAILY PRIORITY LIST", f"As of: {trading_date}", f"Regime: {regime_info.get('regime', 'N/A')} (Caution: {caution_lbl})", regime_info.get("swing_guidance", "")])
    banner_rows.append(0)

    hdr_rows.append(len(rows))
    rows.append(["Metric", "Value", "Benchmark / Detail", "Status / Notes"])
    s_reg = len(rows)
    rows.extend([
        ["Market Regime", regime_info.get("regime"), f"Nifty 50: {regime_info.get('nifty50_cmp')} (Caution: {caution_lbl})", f"50 DMA: {regime_info.get('nifty50_dma50')} | 200 DMA: {regime_info.get('nifty50_dma200')}"],
        ["Nifty 50 / Nifty 500 1M", f"{regime_info.get('nifty50_1m_pct')}%" if regime_info.get("nifty50_1m_pct") is not None else "N/A", f"N500 1M: {regime_info.get('nifty500_1m_pct')}%", f"Midcap 1D: {regime_info.get('midcap150_1d_pct')}% | Smallcap 1D: {regime_info.get('smallcap250_1d_pct')}%"],
        ["NSE 500 Breadth", f"A/D {regime_info.get('ad_ratio')}", f"Adv: {regime_info.get('advances')} | Dec: {regime_info.get('declines')}", f"% > 50 EMA: {regime_info.get('pct_above_50dma')}% | % > 200 DMA: {regime_info.get('pct_above_200dma')}%"],
        ["Data Freshness & Coverage", f"Universe: {meta_stats.get('universe_count', 0)}", f"Price Valid: {meta_stats.get('price_valid_count', 0)}", f"Fundamentals Cached: {meta_stats.get('fund_cached_count', 0)} | Bhav Delivery: {meta_stats.get('delivery_count', 0)}"],
    ])
    spans["regime"] = (s_reg, len(rows))

    rows.append([""])
    banner_rows.append(len(rows))
    rows.append(["SECTOR ROTATION INTELLIGENCE (Leading / Improving / Weakening)"])
    hdr_rows.append(len(rows))
    rows.append(["Sector Index", "Sector Trend", "1W %", "1M %", "3M %", "1M RS vs Nifty 50"])
    s_sec = len(rows)
    for sr in (regime_info.get("sector_ranking") or [])[:11]:
        rows.append([sr["sector_index"], sr.get("sector_trend", "Stable"), sr["ret_1w"], sr["ret_1m"], sr["ret_3m"], sr["rs_vs_nifty50_1m"]])
    spans["sector"] = (s_sec, len(rows))

    rows.append([""])
    banner_rows.append(len(rows))
    rows.append(["DAILY PRIORITY LIST — SWING (Top Research Candidates Ranked by Opportunity Quality — Not Auto-Buy)"])
    hdr_rows.append(len(rows))
    rows.append(["Rank", "Symbol", "Industry", "Classification", "Swing Score", "Momentum Score", "Entry Timing Score", "Chasing Risk", "RS Trend", "Entry Zone", "Stop-Loss", "Target", "R:R", "Action / Reason"])
    s_sw = len(rows)
    top_sw = [
        r for r in swing_results
        if r["classification"] in ("Potential Entry", "Early Opportunity", "Watch for Breakout", "Recovery Watch")
        and r.get("chasing_risk") != "High"
        and not _is_small_cap(r["symbol"], r.get("mcap_cr"), mcap_by_sym)
    ][:10]
    for rank, r in enumerate(top_sw, start=1):
        rows.append([
            rank, r["symbol"], r["nse_industry"], r["classification"],
            r["swing_score"], r["momentum_score"], r["entry_timing_score"],
            r["chasing_risk"], r.get("rs_trend", "N/A"),
            r["entry_zone"], r["stop_loss"], r["target"], r["rr_ratio"], r["action_reason"],
        ])
    spans["swing"] = (s_sw, len(rows))

    rows.append([""])
    banner_rows.append(len(rows))
    rows.append(["DAILY PRIORITY LIST — LONG TERM (Top Quality + Valuation Candidates for Fundamental Research)"])
    hdr_rows.append(len(rows))
    rows.append(["Rank", "Symbol", "Industry", "LT Score", "Classification", "Business Health", "Earnings Quality", "Margin of Safety %", "Valuation", "Own Hist Val", "LT Entry", "LT Opportunity"])
    s_lt = len(rows)
    top_lt = [
        r for r in lt_results
        if (r.get("longterm_score") or 0) > 0
        and r["classification"] in ("Strong + Attractive", "Improving", "Strong + Fair")
        and not _is_small_cap(r["symbol"], r.get("mcap_cr"), mcap_by_sym)
    ][:10]
    for rank, r in enumerate(top_lt, start=1):
        rows.append([
            rank, r["symbol"], r["nse_industry"], r["longterm_score_display"], r["classification"],
            r.get("business_health", "N/A"), r.get("earnings_quality", "N/A"),
            r.get("margin_of_safety_pct"), r["valuation_verdict"],
            r.get("own_hist_val", "N/A"), r.get("lt_entry", "N/A"), r.get("lt_opportunity", ""),
        ])
    spans["longterm"] = (s_lt, len(rows))

    rows.append([""])
    banner_rows.append(len(rows))
    rows.append(["WATCHLIST — BREAKOUTS, EXTENDED LEADERS & EARLY RS WEAKNESS"])
    hdr_rows.append(len(rows))
    rows.append(["Symbol", "Industry", "Swing Score", "Setup", "RS Trend", "CMP", "Base Tightness %", "Action / Reason"])
    s_brk = len(rows)
    brk_rows = [
        x for x in swing_results
        if (x["classification"] in ("Watch for Breakout", "Watch for Pullback") or x.get("rs_trend") == "Deteriorating")
        and not _is_small_cap(x["symbol"], x.get("mcap_cr"), mcap_by_sym)
    ][:12]
    for r in brk_rows:
        rows.append([r["symbol"], r["nse_industry"], r["swing_score"], r["classification"], r.get("rs_trend", "N/A"), r["cmp"], r["base_tightness_pct"], r.get("action_reason", "")])
    spans["breakouts"] = (s_brk, len(rows))

    rows.append([""])
    banner_rows.append(len(rows))
    rows.append(["STOCKS WITH IMPROVING SCORES (vs Prior Signal)"])
    hdr_rows.append(len(rows))
    rows.append(["Symbol", "Scanner", "Prev Score", "Current Score", "Delta", "Classification"])
    s_imp = len(rows)
    imp_rows = [imp for imp in (improving or []) if not _is_small_cap(imp.get("symbol"), None, mcap_by_sym)][:10]
    for imp in imp_rows:
        rows.append([imp["symbol"], imp["scanner"], imp["prev_score"], imp["curr_score"], imp["delta"], imp["classification"]])
    spans["improving"] = (s_imp, len(rows))

    rows.append([""])
    banner_rows.append(len(rows))
    rows.append(["SIGNAL PERFORMANCE EVALUATION (By Classification & Market Regime)"])
    hdr_rows.append(len(rows))
    rows.append(["Dimension", "Group", "Signals", "10D %", "20D %", "40D %", "20D Ex N50 %", "20D Ex N500 %", "MAE %", "MFE %", "SL Hit %", "Target Hit %"])
    s_perf = len(rows)
    perf = summarize_signal_performance(signal_records or [])
    for lbl, st in perf.get("by_classification", {}).items():
        rows.append(["Classification", lbl, st["count"], st["avg_10d_pct"], st["avg_20d_pct"], st["avg_40d_pct"], st["avg_ex_n50_20d_pct"], st["avg_ex_n500_20d_pct"], st["avg_mae_20d_pct"], st["avg_mfe_20d_pct"], st["sl_hit_rate_pct"], st["target_hit_rate_pct"]])
    for lbl, st in perf.get("by_regime", {}).items():
        rows.append(["Market Regime", lbl, st["count"], st["avg_10d_pct"], st["avg_20d_pct"], st["avg_40d_pct"], st["avg_ex_n50_20d_pct"], st["avg_ex_n500_20d_pct"], st["avg_mae_20d_pct"], st["avg_mfe_20d_pct"], st["sl_hit_rate_pct"], st["target_hit_rate_pct"]])
    spans["perf"] = (s_perf, len(rows))

    rows.append([""])
    banner_rows.append(len(rows))
    rows.append(["CORPORATE EVENTS & RISK WARNINGS (Confirmed vs Inferred)"])
    hdr_rows.append(len(rows))
    rows.append(["Symbol", "Date", "Event Type", "Verification", "Severity", "Summary"])
    s_ev = len(rows)
    ev_rows = [ev for ev in (events_high or []) if not _is_small_cap(ev.get("symbol"), None, mcap_by_sym)][:20]
    for ev in ev_rows:
        rows.append([ev["symbol"], ev["date"], ev["event_type"], ev["status"], ev["severity"], ev["summary"]])
    spans["events"] = (s_ev, len(rows))

    def _dash_style(ws_id, padded):
        reqs = []
        nc = len(padded[0])
        for br in banner_rows:
            reqs.append({
                "repeatCell": {
                    "range": {"sheetId": ws_id, "startRowIndex": br, "endRowIndex": br + 1, "startColumnIndex": 0, "endColumnIndex": nc},
                    "cell": {"userEnteredFormat": {"backgroundColor": sheet_formatter.hex_rgb("1f4e78"), "textFormat": {"foregroundColor": sheet_formatter.hex_rgb("ffffff"), "bold": True, "fontSize": 9}}},
                    "fields": "userEnteredFormat",
                }
            })
        for hr in hdr_rows:
            reqs.append({
                "repeatCell": {
                    "range": {"sheetId": ws_id, "startRowIndex": hr, "endRowIndex": hr + 1, "startColumnIndex": 0, "endColumnIndex": nc},
                    "cell": {"userEnteredFormat": {"backgroundColor": sheet_formatter.hex_rgb("0d1b2a"), "textFormat": {"foregroundColor": sheet_formatter.hex_rgb("ffffff"), "bold": True, "fontSize": 8}}},
                    "fields": "userEnteredFormat",
                }
            })
        reqs += sheet_colors.build_dashboard_color_reqs(ws_id, padded, spans)
        return reqs

    return _write_tab(sh, "Stock Dashboard", rows, [120, 120, 125, 145, 75, 85, 85, 85, 95, 125, 80, 80, 65, 220], freeze_rows=0, freeze_cols=1, extra_reqs=_dash_style)


def _group_large_mid_only(rows, mcap_col_idx, num_cols, row_num_col_idx=0, label_col_idx=1):
    """
    Groups stock rows into Large Cap (>= ₹25,000 Cr) and Mid Cap (₹5,000–24,999 Cr)
    sections only — Small Cap (< ₹5,000 Cr) stocks and banner are intentionally excluded.
    Appends `OTHER / ETF (Market Cap N/A)` only if uncached rows exist.
    Assigns sequential 1..N integers to `row[row_num_col_idx]` for 1-click sort restore.
    """
    if not rows:
        return []
    large, mid, other = [], [], []
    for r in rows:
        raw_mcap = r[mcap_col_idx] if (mcap_col_idx is not None and len(r) > mcap_col_idx) else None
        cat = sheet_formatter.get_mcap_category(raw_mcap)
        if cat == "Large Cap":
            large.append(list(r))
        elif cat == "Mid Cap":
            mid.append(list(r))
        elif cat == "Small Cap":
            continue
        else:
            other.append(list(r))

    def _banner(title, count):
        b = [""] * num_cols
        unit = "Stock" if count == 1 else "Stocks"
        lbl_col = label_col_idx if (label_col_idx is not None and 0 <= label_col_idx < num_cols) else 0
        b[lbl_col] = f"{title} — {count} {unit}"
        return b

    grouped = []
    grouped.append(_banner("LARGE CAP (≥ ₹25,000 Cr)", len(large)))
    grouped.extend(large)
    grouped.append(_banner("MID CAP (₹5,000–24,999 Cr)", len(mid)))
    grouped.extend(mid)
    if other:
        grouped.append(_banner("OTHER / ETF (Market Cap N/A)", len(other)))
        grouped.extend(other)

    if row_num_col_idx is not None:
        for idx, r in enumerate(grouped, start=1):
            if len(r) > row_num_col_idx:
                r[row_num_col_idx] = idx
    return grouped


def write_swing_scanner(sh, swing_results, mcap_by_sym=None):
    """Tab 2: Swing Scanner — 41 cols (adds RS Trend alongside Momentum, Entry Timing, Chasing Risk & Action / Reason)."""
    headers = [
        "Row #", "Symbol", "Industry", "Mkt Cap Cr", "Swing Score",
        "Momentum Score", "Entry Timing Score", "Chasing Risk", "RS Trend", "Classification", "Action / Reason",
        "1D %", "1M %", "3M %", "RS vs N50 (1M)", "RS vs N500 (3M)", "RS vs Sector (1M)", "Sector Index",
        "% > 20 EMA", "% > 50 EMA", "% > 200 DMA", "% from 52W High", "RSI", "MACD Hist",
        "Vol 1D/20D", "Vol 5D/20D", "Delivery %", "Turnover (Cr)", "ATR %", "Base Tightness %",
        "CMP", "Entry Zone", "Stop-Loss", "Target", "R:R",
        "RS Pts (25)", "Trend Pts (20)", "Vol Pts (20)", "Brk Pts (15)", "Liq Pts (10)", "Mkt/Sec (10)",
    ]
    mcap_map = mcap_by_sym or {}
    raw_rows = []
    for r in swing_results:
        mcap_v = r.get("mcap_cr")
        if mcap_v is None:
            mcap_v = mcap_map.get(r["symbol"])
        raw_rows.append([
            "", r["symbol"], r["nse_industry"], mcap_v, r["swing_score"],
            r.get("momentum_score"), r.get("entry_timing_score"), r.get("chasing_risk"), r.get("rs_trend", "N/A"), r["classification"], r.get("action_reason", ""),
            r["day_chg_pct"], r["return_1m"], r["return_3m"],
            r["rs_nifty50_1m"], r["rs_nifty500_3m"], r["rs_sector_1m"], r["sector_index"],
            r["pct_above_20ema"], r["pct_above_50ema"], r["pct_above_200dma"], r["pct_from_52w_high"],
            r["rsi"], r["macd_hist"],
            r["vol_ratio_1d_20d"], r["vol_ratio_5d_20d"], r["deliv_pct"], r["avg20_turnover_cr"],
            r["atr_pct"], r["base_tightness_pct"],
            r["cmp"], r["entry_zone"], r["stop_loss"], r["target"], r["rr_ratio"],
            r["rs_score"], r["trend_score"], r["volume_score"], r["breakout_score"], r["liquidity_score"], r["mkt_sector_score"],
        ])

    grouped_rows = _group_large_mid_only(
        raw_rows, mcap_col_idx=3, num_cols=len(headers), row_num_col_idx=0, label_col_idx=1
    )
    rows = [headers] + grouped_rows
    widths = [
        48, 105, 120, 75, 70, 75, 75, 75, 85, 130, 220,
        55, 55, 55, 75, 75, 75, 115, 65, 65, 70, 75, 50, 60,
        65, 65, 65, 70, 55, 70, 65, 135, 65, 65, 55,
        60, 60, 60, 60, 60, 60,
    ]

    def _style(ws_id, padded):
        reqs = _common_table_reqs(
            ws_id, len(padded), len(headers),
            curr_cols=(30, 32, 33),
            pct_cols=(11, 12, 13, 14, 15, 16, 18, 19, 20, 21, 26, 28, 29),
            num_pats=((0, "0"), (3, "#,##0"), (4, "0.0"), (5, "0.0"), (6, "0.0"), (22, "0.0"), (23, "0.00"), (24, "0.00"), (25, "0.00"), (27, "#,##0.0"), (34, "0.00"), (35, "0.0"), (36, "0.0"), (37, "0.0"), (38, "0.0"), (39, "0.0"), (40, "0.0")),
            clip_cols=(2, 10, 17, 31),
        )
        if len(padded) > 1:
            reqs.append({
                "repeatCell": {
                    "range": {"sheetId": ws_id, "startRowIndex": 1, "endRowIndex": len(padded), "startColumnIndex": 0, "endColumnIndex": 1},
                    "cell": {"userEnteredFormat": {"horizontalAlignment": "CENTER"}},
                    "fields": "userEnteredFormat.horizontalAlignment",
                }
            })
        style_rows = sheet_colors.style_swing_scanner_rows(padded[1:])
        reqs += sheet_colors.build_update_cells_reqs(ws_id, 1, style_rows)
        reqs += sheet_formatter.build_mcap_section_banner_reqs(ws_id, padded[1:], data_start_idx=1, num_cols=len(headers), row_num_col_idx=0)
        return reqs

    return _write_tab(sh, "Swing Scanner", rows, widths, freeze_rows=1, freeze_cols=2, extra_reqs=_style, full_color_grid=True)


def write_longterm_scanner(sh, lt_results):
    """Tab 3: Long Term Scanner — 42 cols (Quality vs Valuation + Own Hist Val & LT Entry attractiveness)."""
    headers = [
        "Row #", "Symbol", "Industry", "Business Type", "LT Score", "Classification",
        "Earnings Quality", "Growth Consistency", "Business Health", "LT Opportunity",
        "Mkt Cap Cr", "Rev 3Y CAGR %", "Rev 5Y CAGR %", "EBITDA 3Y %", "PAT 3Y CAGR %", "PAT 1Y YoY %", "Earn Accel %",
        "ROCE 3Y %", "ROE 3Y %", "ROA %", "OPM %", "OPM Delta", "CFO/PAT", "FCF Positive",
        "Debt/Eq", "Int Cov", "PE", "Peer PE", "P/B", "Peer P/B", "EV/EBITDA",
        "CMP", "Fair Value", "Upside %", "Margin of Safety %", "Valuation", "Own Hist Val", "LT Entry",
        "Promoter %", "Inst %", "Reporting Period", "Fund Coverage %",
    ]
    raw_rows = []
    for r in lt_results:
        raw_rows.append([
            "", r["symbol"], r["nse_industry"], r["business_type"], r["longterm_score_display"], r["classification"],
            r.get("earnings_quality", "N/A"), r.get("growth_consistency", "N/A"), r.get("business_health", "N/A"), r.get("lt_opportunity", ""),
            r["mcap_cr"], r["rev_cagr_3y"], r["rev_cagr_5y"], r["ebitda_cagr_3y"], r["pat_cagr_3y"], r["pat_1y_yoy"], r["earnings_accel"],
            r["roce_3y_avg"], r["roe_3y_avg"], r["roa"], r["opm_pct"], r["opm_delta_pct"],
            r["cfo_pat_ratio"], ("Yes" if r["fcf_positive"] is True else ("No" if r["fcf_positive"] is False else "N/A")),
            r["debt_eq"], r["interest_coverage"], r["pe"], r["peer_pe"], r["pb"], r["peer_pb"], r["ev_ebitda"],
            r["cmp"], r["fair_value"], r["upside_pct"], r.get("margin_of_safety_pct"), r["valuation_verdict"],
            r.get("own_hist_val", "N/A"), r.get("lt_entry", "N/A"),
            r["promoter_holding_pct"], r["institutional_holding_pct"], r["reporting_period"], r["coverage_pct"],
        ])

    grouped_rows = _group_large_mid_only(
        raw_rows, mcap_col_idx=10, num_cols=len(headers), row_num_col_idx=0, label_col_idx=1
    )
    rows = [headers] + grouped_rows
    widths = [
        48, 105, 120, 105, 65, 130, 85, 90, 85, 220,
        75, 65, 65, 65, 65, 65, 65, 65, 65, 55, 55, 60, 60, 65,
        55, 55, 50, 55, 45, 55, 60, 65, 70, 65, 75, 85, 80, 80, 65, 60, 90, 70,
    ]

    def _style(ws_id, padded):
        reqs = _common_table_reqs(
            ws_id, len(padded), len(headers),
            curr_cols=(31, 32),
            pct_cols=(11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 33, 34, 38, 39, 41),
            num_pats=((0, "0"), (4, "0.0"), (10, "#,##0"), (22, "0.00"), (24, "0.00"), (25, "0.0"), (26, "0.0"), (27, "0.0"), (28, "0.00"), (29, "0.00"), (30, "0.0")),
            clip_cols=(2, 9),
        )
        if len(padded) > 1:
            reqs.append({
                "repeatCell": {
                    "range": {"sheetId": ws_id, "startRowIndex": 1, "endRowIndex": len(padded), "startColumnIndex": 0, "endColumnIndex": 1},
                    "cell": {"userEnteredFormat": {"horizontalAlignment": "CENTER"}},
                    "fields": "userEnteredFormat.horizontalAlignment",
                }
            })
        style_rows = sheet_colors.style_longterm_scanner_rows(padded[1:])
        reqs += sheet_colors.build_update_cells_reqs(ws_id, 1, style_rows)
        reqs += sheet_formatter.build_mcap_section_banner_reqs(ws_id, padded[1:], data_start_idx=1, num_cols=len(headers), row_num_col_idx=0)
        return reqs

    return _write_tab(sh, "Long Term Scanner", rows, widths, freeze_rows=1, freeze_cols=2, extra_reqs=_style, full_color_grid=True)


def write_signal_history(sh, signal_records):
    """Tab 4: Signal History — append-only log with 5/10/20/30/40/60/90D outcomes, MAE/MFE & SL/Target."""
    from stock_discovery.history.signal_tracking import SIGNAL_FIELDS

    rows = [SIGNAL_FIELDS]
    for rec in signal_records:
        rows.append([rec.get(f, "") for f in SIGNAL_FIELDS])

    widths = [
        88, 98, 76, 138, 55, 65, 68, 72, 72, 70, 70, 88, 88, 72,
        62, 62, 62, 62, 62, 62, 62, 75, 75, 75, 75, 78, 78, 78, 75, 75, 105,
    ]

    def _style(ws_id, padded):
        reqs = _common_table_reqs(
            ws_id, len(padded), len(SIGNAL_FIELDS),
            curr_cols=(8, 9, 10),
            pct_cols=tuple(range(14, 30)),
            num_pats=((4, "0.0"), (5, "0.0"), (6, "0.0"), (11, "#,##0.0"), (12, "#,##0.0")),
        )
        style_rows = sheet_colors.style_signal_history_rows(padded[1:])
        reqs += sheet_colors.build_update_cells_reqs(ws_id, 1, style_rows)
        return reqs

    return _write_tab(sh, "Signal History", rows, widths, freeze_rows=1, freeze_cols=2, extra_reqs=_style, full_color_grid=True)


def write_all_discovery_tabs(
    sh, trading_date, regime_info, swing_results, lt_results, improving, events_by_sym, events_high, signal_records, meta_stats
):
    """Writes the 4 Stock Discovery tabs (removing deprecated Stock Research if present) without touching portfolio tabs."""
    mcap_by_sym = {r["symbol"]: r.get("mcap_cr") for r in (lt_results or [])}
    write_stock_dashboard(sh, trading_date, regime_info, swing_results, lt_results, improving, events_high, meta_stats, mcap_by_sym=mcap_by_sym, signal_records=signal_records)
    write_swing_scanner(sh, swing_results, mcap_by_sym=mcap_by_sym)
    write_longterm_scanner(sh, lt_results)
    write_signal_history(sh, signal_records)
    try:
        ws_old = sh.worksheet("Stock Research")
        sh.del_worksheet(ws_old)
        log.info("[sheets] Removed deprecated 'Stock Research' tab")
    except Exception:
        pass
