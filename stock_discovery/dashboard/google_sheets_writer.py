"""
Writes and formats the 5 independent Stock Discovery tabs in Google Sheets:
  1. Stock Dashboard
  2. Swing Scanner
  3. Long Term Scanner
  4. Stock Research
  5. Signal History

Strictly NEVER reads, clears, or writes any existing portfolio tabs
(Portfolio, GITHUB DATA, Future Buy, Dashboard, Mutual Funds, Dividends, etc.).
"""

import logging
import math

import sheet_formatter
import sheet_writer
from stock_discovery.config import DISCOVERY_TABS, MAX_DASHBOARD_ROWS, MAX_RESEARCH_ROWS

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


def _write_tab(sh, tab_name, all_data, widths, freeze_rows=1, freeze_cols=1, extra_reqs=None):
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

    num_data_rows = max(len(padded) - freeze_rows, 0)
    reqs = [{"clearBasicFilter": {"sheetId": ws.id}}]
    if freeze_rows > 0:
        reqs += sheet_formatter.get_structural_format_reqs(
            ws.id,
            num_data_rows,
            num_cols,
            widths=widths[:num_cols] if widths else None,
            freeze_rows=freeze_rows,
            freeze_cols=freeze_cols,
            header_row_idx=freeze_rows - 1,
        )
    if extra_reqs:
        reqs += extra_reqs(ws.id, padded)
    sheet_writer.batch_update_safe(sh, reqs)
    log.info(f"[sheets] Wrote '{tab_name}' ({len(padded)} rows x {num_cols} cols)")
    return ws


def write_stock_dashboard(sh, trading_date, regime_info, swing_results, lt_results, improving, events_high, meta_stats):
    """Tab 1: Stock Dashboard — main executive landing page."""
    rows = []
    banner_rows = []
    hdr_rows = []

    rows.append(["PERSONAL STOCK INTELLIGENCE — STOCK DASHBOARD", f"As of: {trading_date}", f"Market Regime: {regime_info.get('regime', 'N/A')}", regime_info.get("swing_guidance", "")])
    banner_rows.append(0)

    rows.append(["Metric", "Value", "Benchmark / Detail", "Status / Notes"])
    hdr_rows.append(len(rows) - 1)
    rows.extend([
        ["Market Regime", regime_info.get("regime"), f"Nifty 50: {regime_info.get('nifty50_cmp')}", f"50 DMA: {regime_info.get('nifty50_dma50')} | 200 DMA: {regime_info.get('nifty50_dma200')}"],
        ["Nifty 50 / Nifty 500 1M", f"{regime_info.get('nifty50_1m_pct')}%" if regime_info.get("nifty50_1m_pct") is not None else "N/A", f"N500 1M: {regime_info.get('nifty500_1m_pct')}%", f"Midcap 1D: {regime_info.get('midcap150_1d_pct')}% | Smallcap 1D: {regime_info.get('smallcap250_1d_pct')}%"],
        ["NSE 500 Breadth", f"A/D {regime_info.get('ad_ratio')}", f"Adv: {regime_info.get('advances')} | Dec: {regime_info.get('declines')}", f"% > 50 EMA: {regime_info.get('pct_above_50dma')}% | % > 200 DMA: {regime_info.get('pct_above_200dma')}%"],
        ["Data Freshness & Coverage", f"Universe: {meta_stats.get('universe_count', 0)}", f"Price Valid: {meta_stats.get('price_valid_count', 0)}", f"Fundamentals Cached: {meta_stats.get('fund_cached_count', 0)} | Bhav Delivery: {meta_stats.get('delivery_count', 0)}"],
    ])

    rows.append([""])
    banner_rows.append(len(rows))
    rows.append(["SECTOR ROTATION LEADERS & LAGGARDS (1M / 3M)"])
    hdr_rows.append(len(rows))
    rows.append(["Sector Index", "1W %", "1M %", "3M %", "1M RS vs Nifty 50"])
    for sr in (regime_info.get("sector_ranking") or [])[:11]:
        rows.append([sr["sector_index"], sr["ret_1w"], sr["ret_1m"], sr["ret_3m"], sr["rs_vs_nifty50_1m"]])

    rows.append([""])
    banner_rows.append(len(rows))
    rows.append([f"TOP SWING OPPORTUNITIES (Top {MAX_DASHBOARD_ROWS})"])
    hdr_rows.append(len(rows))
    rows.append(["Symbol", "Industry", "Swing Score", "Setup", "CMP", "RS vs N500 (3M)", "Vol Ratio", "Delivery %", "Entry Zone", "Stop-Loss", "Target", "R:R"])
    top_sw = [r for r in swing_results if r["classification"] != "No Clear Setup"][:MAX_DASHBOARD_ROWS]
    for r in top_sw:
        rows.append([
            r["symbol"], r["nse_industry"], r["swing_score"], r["classification"],
            r["cmp"], r["rs_nifty500_3m"], r["vol_ratio_1d_20d"], r["deliv_pct"],
            r["entry_zone"], r["stop_loss"], r["target"], r["rr_ratio"],
        ])

    rows.append([""])
    banner_rows.append(len(rows))
    rows.append([f"TOP LONG-TERM OPPORTUNITIES (Top {MAX_DASHBOARD_ROWS})"])
    hdr_rows.append(len(rows))
    rows.append(["Symbol", "Industry", "LT Score", "Classification", "CMP", "Rev 3Y %", "PAT 3Y %", "ROCE %", "ROE %", "PE", "Peer PE", "Upside %", "Valuation", "Confidence"])
    top_lt = [r for r in lt_results if r["longterm_score"] > 0 and r["classification"] not in ("Weak / Deteriorating", "Insufficient Data")][:MAX_DASHBOARD_ROWS]
    for r in top_lt:
        rows.append([
            r["symbol"], r["nse_industry"], r["longterm_score_display"], r["classification"],
            r["cmp"], r["rev_cagr_3y"], r["pat_cagr_3y"], r["roce_3y_avg"], r["roe_3y_avg"],
            r["pe"], r["peer_pe"], r["upside_pct"], r["valuation_verdict"], r["fundamental_confidence"],
        ])

    rows.append([""])
    banner_rows.append(len(rows))
    rows.append(["APPROACHING BREAKOUTS & CONSOLIDATION WATCH"])
    hdr_rows.append(len(rows))
    rows.append(["Symbol", "Industry", "Swing Score", "Setup", "CMP", "% from 52W High", "Base Tightness %", "Vol 5D/20D"])
    for r in [x for x in swing_results if x["classification"] in ("Breakout Watch", "Consolidation")][:10]:
        rows.append([r["symbol"], r["nse_industry"], r["swing_score"], r["classification"], r["cmp"], r["pct_from_52w_high"], r["base_tightness_pct"], r["vol_ratio_5d_20d"]])

    rows.append([""])
    banner_rows.append(len(rows))
    rows.append(["STOCKS WITH IMPROVING SCORES (vs Prior Signal)"])
    hdr_rows.append(len(rows))
    rows.append(["Symbol", "Scanner", "Prev Score", "Current Score", "Delta", "Classification"])
    for imp in (improving or [])[:10]:
        rows.append([imp["symbol"], imp["scanner"], imp["prev_score"], imp["curr_score"], imp["delta"], imp["classification"]])

    rows.append([""])
    banner_rows.append(len(rows))
    rows.append(["CORPORATE EVENTS & RISK WARNINGS (Confirmed vs Inferred)"])
    hdr_rows.append(len(rows))
    rows.append(["Symbol", "Date", "Event Type", "Verification", "Severity", "Summary"])
    for ev in (events_high or [])[:20]:
        rows.append([ev["symbol"], ev["date"], ev["event_type"], ev["status"], ev["severity"], ev["summary"]])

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
        return reqs

    return _write_tab(sh, "Stock Dashboard", rows, [130, 150, 95, 165, 80, 95, 85, 85, 120, 80, 80, 65, 95, 90], freeze_rows=0, freeze_cols=1, extra_reqs=_dash_style)


def write_swing_scanner(sh, swing_results):
    """Tab 2: Swing Scanner — full NSE 500 technical rankings & trade plans."""
    headers = [
        "Symbol", "Industry", "Swing Score", "Classification", "CMP", "1D %", "1M %", "3M %",
        "RS vs N50 (1M)", "RS vs N500 (3M)", "RS vs Sector (1M)", "Sector Index",
        "% > 20 EMA", "% > 50 EMA", "% > 200 DMA", "% from 52W High", "RSI", "MACD Hist",
        "Vol 1D/20D", "Vol 5D/20D", "Delivery %", "Turnover (Cr)", "ATR %", "Base Tightness %",
        "Entry Zone", "Stop-Loss", "Target", "R:R",
        "RS Pts (25)", "Trend Pts (20)", "Vol Pts (20)", "Brk Pts (15)", "Liq Pts (10)", "Mkt/Sec (10)",
        "Confidence",
    ]
    rows = [headers]
    for r in swing_results:
        rows.append([
            r["symbol"], r["nse_industry"], r["swing_score"], r["classification"], r["cmp"],
            r["day_chg_pct"], r["return_1m"], r["return_3m"],
            r["rs_nifty50_1m"], r["rs_nifty500_3m"], r["rs_sector_1m"], r["sector_index"],
            r["pct_above_20ema"], r["pct_above_50ema"], r["pct_above_200dma"], r["pct_from_52w_high"],
            r["rsi"], r["macd_hist"],
            r["vol_ratio_1d_20d"], r["vol_ratio_5d_20d"], r["deliv_pct"], r["avg20_turnover_cr"],
            r["atr_pct"], r["base_tightness_pct"],
            r["entry_zone"], r["stop_loss"], r["target"], r["rr_ratio"],
            r["rs_score"], r["trend_score"], r["volume_score"], r["breakout_score"], r["liquidity_score"], r["mkt_sector_score"],
            r["price_confidence"],
        ])

    widths = [100, 120, 70, 140, 65, 55, 55, 55, 75, 75, 75, 115, 65, 65, 70, 75, 50, 60, 65, 65, 65, 70, 55, 70, 125, 65, 65, 55, 60, 60, 60, 60, 60, 60, 75]

    def _style(ws_id, padded):
        reqs = []
        n = len(padded) - 1
        if n > 0:
            reqs += sheet_formatter.get_currency_format_reqs(ws_id, 1, len(padded), 4, 5)
            reqs += sheet_formatter.get_currency_format_reqs(ws_id, 1, len(padded), 25, 27)
            for c_idx in (5, 6, 7, 8, 9, 10, 12, 13, 14, 15, 20, 22, 23):
                reqs += sheet_formatter.get_percentage_format_reqs(ws_id, 1, len(padded), c_idx, c_idx + 1)
            for rn, row in enumerate(padded[1:], start=1):
                sc = row[2]
                if isinstance(sc, (int, float)):
                    bg, fg = ("c6efce", "276221") if sc >= 80 else (("d9ead3", "0b8043") if sc >= 65 else (("fff2cc", "7f4f00") if sc >= 50 else ("fde9d9", "c62828")))
                    reqs.append(sheet_formatter.color_cell_req(ws_id, rn, 2, bg, fg))
                cls = str(row[3])
                if cls == "Breakout Watch":
                    reqs.append(sheet_formatter.color_cell_req(ws_id, rn, 3, "d9ead3", "0b8043"))
                elif cls == "Relative Strength Leader":
                    reqs.append(sheet_formatter.color_cell_req(ws_id, rn, 3, "c6efce", "276221"))
                elif cls in ("Pullback Opportunity", "Consolidation"):
                    reqs.append(sheet_formatter.color_cell_req(ws_id, rn, 3, "e8f0fe", "1967d2"))
        return reqs

    return _write_tab(sh, "Swing Scanner", rows, widths, freeze_rows=1, freeze_cols=1, extra_reqs=_style)


def write_longterm_scanner(sh, lt_results):
    """Tab 3: Long Term Scanner — NSE 500 fundamental rankings & peer valuation."""
    headers = [
        "Symbol", "Industry", "Business Type", "LT Score", "Classification", "Mkt Cap Cr", "CMP",
        "Rev 3Y CAGR %", "Rev 5Y CAGR %", "EBITDA 3Y %", "PAT 3Y CAGR %", "PAT 1Y YoY %", "Earn Accel %",
        "ROCE 3Y %", "ROE 3Y %", "ROA %", "OPM %", "OPM Delta", "CFO/PAT", "FCF Positive",
        "Debt/Eq", "Int Cov", "PE", "Peer PE", "P/B", "Peer P/B", "EV/EBITDA",
        "Fair Value", "Upside %", "Valuation", "Promoter %", "Inst %",
        "Reporting Period", "Fund Coverage %", "Confidence",
    ]
    rows = [headers]
    for r in lt_results:
        rows.append([
            r["symbol"], r["nse_industry"], r["business_type"], r["longterm_score_display"],
            r["classification"], r["mcap_cr"], r["cmp"],
            r["rev_cagr_3y"], r["rev_cagr_5y"], r["ebitda_cagr_3y"], r["pat_cagr_3y"], r["pat_1y_yoy"], r["earnings_accel"],
            r["roce_3y_avg"], r["roe_3y_avg"], r["roa"], r["opm_pct"], r["opm_delta_pct"],
            r["cfo_pat_ratio"], ("Yes" if r["fcf_positive"] is True else ("No" if r["fcf_positive"] is False else "N/A")),
            r["debt_eq"], r["interest_coverage"], r["pe"], r["peer_pe"], r["pb"], r["peer_pb"], r["ev_ebitda"],
            r["fair_value"], r["upside_pct"], r["valuation_verdict"], r["promoter_holding_pct"], r["institutional_holding_pct"],
            r["reporting_period"], r["coverage_pct"], r["fundamental_confidence"],
        ])

    widths = [100, 120, 105, 65, 145, 75, 65, 65, 65, 65, 65, 65, 65, 65, 65, 55, 55, 60, 60, 65, 55, 55, 50, 55, 45, 55, 60, 70, 65, 85, 65, 60, 90, 70, 75]

    def _style(ws_id, padded):
        reqs = []
        if len(padded) > 1:
            reqs += sheet_formatter.get_currency_format_reqs(ws_id, 1, len(padded), 6, 7)
            reqs += sheet_formatter.get_currency_format_reqs(ws_id, 1, len(padded), 27, 28)
            for rn, row in enumerate(padded[1:], start=1):
                sc = row[3]
                if isinstance(sc, (int, float)):
                    bg, fg = ("c6efce", "276221") if sc >= 75 else (("d9ead3", "0b8043") if sc >= 62 else (("fff2cc", "7f4f00") if sc >= 48 else ("fde9d9", "c62828")))
                    reqs.append(sheet_formatter.color_cell_req(ws_id, rn, 3, bg, fg))
                vv = str(row[29])
                if vv == "Undervalued":
                    reqs.append(sheet_formatter.color_cell_req(ws_id, rn, 29, "d9ead3", "0b8043"))
                elif vv == "Expensive":
                    reqs.append(sheet_formatter.color_cell_req(ws_id, rn, 29, "fde9d9", "c62828"))
        return reqs

    return _write_tab(sh, "Long Term Scanner", rows, widths, freeze_rows=1, freeze_cols=1, extra_reqs=_style)


def write_stock_research(sh, swing_results, lt_results, events_by_sym):
    """Tab 4: Stock Research — integrated deep-dive on top shortlisted NSE 500 stocks."""
    sw_map = {r["symbol"]: r for r in swing_results}
    lt_map = {r["symbol"]: r for r in lt_results}

    # Combine top swing & top long-term candidates
    combined_syms = []
    seen = set()
    for r in swing_results[:45]:
        if r["symbol"] not in seen:
            combined_syms.append(r["symbol"])
            seen.add(r["symbol"])
    for r in lt_results[:45]:
        if r["symbol"] not in seen and (r.get("longterm_score") or 0) > 0:
            combined_syms.append(r["symbol"])
            seen.add(r["symbol"])
    combined_syms = combined_syms[:MAX_RESEARCH_ROWS]

    headers = [
        "Symbol", "Company", "Industry", "Mkt Cap Cr", "CMP",
        "Swing Score", "Swing Setup", "LT Score", "LT Classification",
        "RS vs N500 (3M)", "Delivery %", "Entry Zone", "Stop-Loss", "Target", "R:R",
        "Rev 3Y %", "PAT 3Y %", "ROCE %", "ROE %", "Debt/Eq", "CFO/PAT",
        "PE", "Peer PE", "Fair Value", "Upside %", "Valuation",
        "Recent Events & Warnings", "Reporting Period", "Price Conf", "Fund Conf",
    ]
    rows = [headers]
    for sym in combined_syms:
        sw = sw_map.get(sym, {})
        lt = lt_map.get(sym, {})
        evs = events_by_sym.get(sym, [])
        ev_str = " | ".join(f"[{e['status']}] {e['event_type']}: {e['summary']}" for e in evs[:2]) if evs else "None"
        rows.append([
            sym, lt.get("company") or sw.get("company", ""), lt.get("nse_industry") or sw.get("nse_industry", ""),
            lt.get("mcap_cr"), sw.get("cmp") or lt.get("cmp"),
            sw.get("swing_score"), sw.get("classification", "N/A"),
            lt.get("longterm_score_display"), lt.get("classification", "N/A"),
            sw.get("rs_nifty500_3m"), sw.get("deliv_pct"), sw.get("entry_zone"), sw.get("stop_loss"), sw.get("target"), sw.get("rr_ratio"),
            lt.get("rev_cagr_3y"), lt.get("pat_cagr_3y"), lt.get("roce_3y_avg"), lt.get("roe_3y_avg"), lt.get("debt_eq"), lt.get("cfo_pat_ratio"),
            lt.get("pe"), lt.get("peer_pe"), lt.get("fair_value"), lt.get("upside_pct"), lt.get("valuation_verdict", "N/A"),
            ev_str, lt.get("reporting_period", "N/A"), sw.get("price_confidence", "N/A"), lt.get("fundamental_confidence", "N/A"),
        ])

    widths = [100, 150, 120, 75, 65, 65, 130, 65, 140, 75, 65, 120, 65, 65, 55, 60, 60, 60, 60, 55, 60, 50, 55, 70, 65, 85, 220, 90, 70, 70]
    return _write_tab(sh, "Stock Research", rows, widths, freeze_rows=1, freeze_cols=1)


def write_signal_history(sh, signal_records):
    """Tab 5: Signal History — append-only log with 5/10/20/30/60/90D outcomes."""
    from stock_discovery.history.signal_tracking import SIGNAL_FIELDS

    rows = [SIGNAL_FIELDS]
    for rec in signal_records:
        rows.append([rec.get(f, "") for f in SIGNAL_FIELDS])

    widths = [90, 100, 80, 145, 65, 75, 95, 75, 70, 70, 70, 70, 70, 70, 85, 85]
    return _write_tab(sh, "Signal History", rows, widths, freeze_rows=1, freeze_cols=2)


def write_all_discovery_tabs(
    sh, trading_date, regime_info, swing_results, lt_results, improving, events_by_sym, events_high, signal_records, meta_stats
):
    """Writes all 5 Stock Discovery tabs and leaves every existing portfolio tab untouched."""
    write_stock_dashboard(sh, trading_date, regime_info, swing_results, lt_results, improving, events_high, meta_stats)
    write_swing_scanner(sh, swing_results)
    write_longterm_scanner(sh, lt_results)
    write_stock_research(sh, swing_results, lt_results, events_by_sym)
    write_signal_history(sh, signal_records)
