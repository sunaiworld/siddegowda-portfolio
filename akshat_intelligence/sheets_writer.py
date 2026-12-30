"""
Google Sheets builder & formatter for the 10-tab "Akshat Shrivastava" spreadsheet.

Strictly ONLY writes to the dedicated Akshat Shrivastava spreadsheet ID.
Never touches the existing portfolio tracking spreadsheet.

Builds rich live Google Sheets formulas for:
  - Investment Dashboard KPIs (COUNTIF, COUNTA, MAX, INDEX/MATCH)
  - Valuation Framework (PEG, Margin of Safety, Valuation Status)
  - Currency & Inflation Calculator (USD->INR, real CAGR, post-tax real returns, 10/12/15/20% matrix)
  - Swing Trading Framework (Risk/Reward ratio)
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from typing import Any

from akshat_intelligence.config import (
    CONFIDENCE_LEVELS,
    DECISION_CLASSES,
    DEFAULT_MACRO,
    PRINCIPLE_CATEGORIES,
    TABS,
)
from akshat_intelligence.decision_engine import evaluate_investment

log = logging.getLogger("akshat_intelligence")


def _cell(v: Any) -> Any:
    if v is None:
        return ""
    if isinstance(v, float) and (v != v):
        return ""
    return v


def _fmt_num(v: Any, digits: int = 2) -> Any:
    if v is None or v == "":
        return ""
    try:
        f = float(v)
        return round(f, digits)
    except (TypeError, ValueError):
        return v


def _pct_dec(v: Any) -> Any:
    """Convert percentage (e.g. 12.5) to Google Sheets decimal (0.125) for 0.0% formatting."""
    if v is None or v == "":
        return ""
    try:
        return round(float(v) / 100.0, 4)
    except (TypeError, ValueError):
        return ""


def build_video_library_rows(videos: list[dict[str, Any]]) -> list[list[Any]]:
    header = [
        "Video Date",
        "Video Title",
        "Video URL",
        "Main Topic",
        "Stocks Discussed",
        "ETFs Discussed",
        "Key Takeaways",
        "Important Numbers",
        "Transcript Status",
        "Analysis Status",
    ]
    rows = [header]
    for v in sorted(videos, key=lambda x: x.get("date", ""), reverse=True):
        url = v.get("url", "")
        url_cell = f'=HYPERLINK("{url}", "{url}")' if url.startswith("http") else url
        rows.append([
            v.get("date", ""),
            v.get("title", ""),
            url_cell,
            v.get("main_topic", ""),
            v.get("stocks_discussed", ""),
            v.get("etfs_discussed", ""),
            v.get("key_takeaways", ""),
            v.get("important_numbers", ""),
            v.get("transcript_status", ""),
            v.get("analysis_status", ""),
        ])
    return rows


def build_principles_rows(principles: list[dict[str, Any]]) -> list[list[Any]]:
    header = [
        "Category",
        "Investment Principle",
        "Explanation",
        "Akshat's Actual Statement",
        "AI Interpretation",
        "Practical Application",
        "Conditions",
        "Source Video",
        "Confidence",
    ]
    rows = [header]
    for p in principles:
        url = p.get("source_url", "")
        label = p.get("source_label", url)
        src_cell = f'=HYPERLINK("{url}", "{label}")' if url.startswith("http") else label
        rows.append([
            p.get("category", ""),
            p.get("principle", ""),
            p.get("explanation", ""),
            p.get("akshat_statement", ""),
            p.get("ai_interpretation", ""),
            p.get("practical_application", ""),
            p.get("conditions", ""),
            src_cell,
            p.get("confidence", "Medium"),
        ])
    return rows


def build_valuation_rows(snapshot: dict[str, Any]) -> list[list[Any]]:
    header = [
        "Stock",
        "Sector",
        "CMP",
        "Current PE",
        "Historical PE",
        "Industry PE",
        "Forward PE",
        "Earnings Growth %",
        "PEG (Formula)",
        "Intrinsic Value",
        "Margin of Safety %",
        "Valuation Status",
        "Decision Class (AI)",
        "Akshat Reference",
        "Source",
    ]
    rows = [header]
    regime = snapshot.get("market_regime", "Neutral / Consolidating")
    for idx, st in enumerate(snapshot.get("stocks", []), start=2):
        ev = evaluate_investment(st, market_regime=regime)
        cur_pe = _fmt_num(st.get("current_pe"))
        fwd_pe = _fmt_num(st.get("forward_pe"))
        hist_pe = _fmt_num(st.get("historical_pe"))  # Intentionally blank unless independently verified
        ind_pe = _fmt_num(st.get("industry_pe"))
        eg_dec = _pct_dec(st.get("earnings_growth_pct"))
        # Intrinsic value left blank unless analyst/DCF verified (never invented!)
        iv = _fmt_num(st.get("target_mean_price")) if st.get("target_mean_price") else ""
        # Live formulas referencing current row
        peg_formula = f'=IF(AND(ISNUMBER(G{idx}),ISNUMBER(H{idx}),H{idx}>0),ROUND(G{idx}/(H{idx}*100),2),IF(AND(ISNUMBER(D{idx}),ISNUMBER(H{idx}),H{idx}>0),ROUND(D{idx}/(H{idx}*100),2),"N/A"))'
        mos_formula = f'=IF(AND(ISNUMBER(J{idx}),ISNUMBER(C{idx}),J{idx}>0),ROUND((J{idx}-C{idx})/J{idx},4),"N/A")'
        val_status_formula = (
            f'=IF(NOT(ISNUMBER(C{idx})),"Insufficient Data",'
            f'IF(AND(ISNUMBER(D{idx}),D{idx}<=0),"Negative Earnings / Risk",'
            f'IF(AND(ISNUMBER(E{idx}),ISNUMBER(G{idx}),E{idx}>0),'
            f'IF(G{idx}<E{idx}*0.8,"Discounted vs Hist PE",IF(G{idx}>E{idx}*1.2,"Overvalued vs Hist PE","Fair vs Hist PE")),'
            f'IF(AND(ISNUMBER(I{idx}),I{idx}>0),'
            f'IF(I{idx}<=1.2,"Attractive PEG",IF(I{idx}<=2.0,"Fair / Growth-Priced","Rich vs Growth")),'
            f'IF(ISNUMBER(D{idx}),IF(D{idx}<=20,"Moderate PE",IF(D{idx}<=40,"Context-Dependent","High PE — Check Growth")),"Insufficient Data")))))'
        )
        src_note = "yfinance (live trailing/fwd PE, consensus target proxy — verify DCF)" if iv != "" else "yfinance (live market data; Hist/Industry PE & DCF blank until verified)"
        rows.append([
            f"{st['name']} ({st['symbol']})",
            st.get("sector", ""),
            _fmt_num(st.get("cmp")),
            cur_pe,
            hist_pe,
            ind_pe,
            fwd_pe,
            eg_dec,
            peg_formula,
            iv,
            mos_formula,
            val_status_formula,
            ev["classification"],
            st.get("ref", ""),
            src_note,
        ])
    return rows


def build_calculator_rows(snapshot: dict[str, Any]) -> list[list[Any]]:
    fx = snapshot.get("fx", {})
    live_usdinr = fx.get("usdinr", 86.0)
    live_fx_1y = fx.get("usdinr_1y_chg_pct")
    live_fx_5y = fx.get("usdinr_5y_cagr_pct")
    ind_5y = snapshot.get("benchmarks", {}).get("India", {}).get("cagr_5y_pct")
    us_5y = snapshot.get("benchmarks", {}).get("US", {}).get("cagr_5y_pct")
    ndx_5y = snapshot.get("benchmarks", {}).get("Nasdaq100", {}).get("cagr_5y_pct")

    m = DEFAULT_MACRO
    rows: list[list[Any]] = [
        ["CURRENCY & INFLATION-ADJUSTED REAL RETURN CALCULATOR", "", "", "", "", "", "", ""],
        ["Blue/Cream cells in Section A are editable assumptions. All outputs in Sections B & C are 100% formula-driven.", "", "", "", "", "", "", ""],
        ["", "", "", "", "", "", "", ""],
        # Row 4
        ["SECTION A — EDITABLE ASSUMPTIONS & LIVE FX REFERENCE", "Value", "Units / Note", "", "LIVE MARKET BENCHMARKS (yfinance)", "Value", "Note", ""],
        ["Initial Capital (INR)", m["initial_capital_inr"], "₹ (Illustrative base)", "", "Live USD/INR Spot Rate", _fmt_num(live_usdinr), "INR per 1 USD", ""],
        ["Investment Horizon (Years)", m["investment_horizon_yrs"], "Years", "", "USD/INR 1Y Depreciation", _pct_dec(live_fx_1y) if live_fx_1y is not None else "", "Actual trailing 1Y", ""],
        ["Assumed INR Depreciation vs USD / yr", m["inr_depreciation_pct"] / 100.0, "%/yr (Editable; historical ~3.5-4.5%)", "", "USD/INR 5Y CAGR Depreciation", _pct_dec(live_fx_5y) if live_fx_5y is not None else "", "Actual trailing 5Y", ""],
        ["India Official CPI Inflation / yr", m["india_inflation_pct"] / 100.0, "%/yr (Official baseline)", "", "Nifty 50 Trailing 5Y CAGR (INR)", _pct_dec(ind_5y) if ind_5y is not None else "", "Price index only", ""],
        ["India Lifestyle / Segmental Inflation / yr", m["india_lifestyle_inflation_pct"] / 100.0, "%/yr (Akshat stresses 8-10% real-world)", "", "S&P 500 Trailing 5Y CAGR (USD)", _pct_dec(us_5y) if us_5y is not None else "", "Price index only", ""],
        ["US CPI Inflation / yr", m["us_inflation_pct"] / 100.0, "%/yr", "", "Nasdaq 100 Trailing 5Y CAGR (USD)", _pct_dec(ndx_5y) if ndx_5y is not None else "", "Price index only", ""],
        ["Indian Equity LTCG Tax Rate", m["india_ltcg_tax_pct"] / 100.0, "Verify current slab/law", "", "India vs US Equity Spread (INR terms)", "=IF(AND(ISNUMBER(F8),ISNUMBER(F9),ISNUMBER(B7)),((1+F9)*(1+B7)-1)-F8,\"\")", "S&P500(INR) minus Nifty50", ""],
        ["US Equity LTCG Tax Rate (Indian Resident)", m["us_equity_ltcg_india_pct"] / 100.0, "Verify current tax law", "", "FX Tailwind on USD Assets (10Y)", "=(1+B7)^B6-1", "Cumulative INR gain from USD", ""],
        # Row 13
        ["", "", "", "", "", "", "", ""],
        ["SECTION B — INDIA vs US EQUITY COMPARISON (SAME CURRENCY & PURCHASING POWER)", "", "", "", "", "", "", ""],
        ["Metric", "Indian Equity (12% INR)", "US S&P 500 (10.5% USD)", "US Nasdaq 100 (15% USD)", "Indian FD (7.0% Pre-Tax)", "Gold (9.0% INR)", "Formula / Methodology", ""],
        ["Assumed Nominal CAGR (Base Currency)", 0.12, 0.105, 0.15, 0.07, 0.09, "Editable base-currency assumption", ""],
        ["Assumed Tax Rate on Gains", "=B11", "=B12", "=B12", 0.30, "=B11", "FD taxed at 30% slab example", ""],
        ["Nominal CAGR Converted to INR", "=B16", "=(1+C16)*(1+$B$7)-1", "=(1+D16)*(1+$B$7)-1", "=E16", "=F16", "(1+USD_CAGR)*(1+INR_Depr)-1", ""],
        ["Nominal CAGR Converted to USD", "=(1+B16)/(1+$B$7)-1", "=C16", "=D16", "=(1+E16)/(1+$B$7)-1", "=(1+F16)/(1+$B$7)-1", "(1+INR_CAGR)/(1+INR_Depr)-1", ""],
        ["Gross Value After Horizon (INR)", "=$B$5*(1+B18)^$B$6", "=$B$5*(1+C18)^$B$6", "=$B$5*(1+D18)^$B$6", "=$B$5*(1+E18)^$B$6", "=$B$5*(1+F18)^$B$6", "Capital × (1 + INR_CAGR)^Years", ""],
        ["Post-Tax Nominal Value (INR)", "=$B$5+(B20-$B$5)*(1-B17)", "=$B$5+(C20-$B$5)*(1-C17)", "=$B$5+(D20-$B$5)*(1-D17)", "=$B$5*(1+E18*(1-E17))^$B$6", "=$B$5+(F20-$B$5)*(1-F17)", "FD taxed annually; equity at exit", ""],
        ["Post-Tax Nominal CAGR (INR)", "=(B21/$B$5)^(1/$B$6)-1", "=(C21/$B$5)^(1/$B$6)-1", "=(D21/$B$5)^(1/$B$6)-1", "=(E21/$B$5)^(1/$B$6)-1", "=(F21/$B$5)^(1/$B$6)-1", "Annualized post-tax INR return", ""],
        ["Real CAGR vs Official India CPI (5.5%)", "=(1+B22)/(1+$B$8)-1", "=(1+C22)/(1+$B$8)-1", "=(1+D22)/(1+$B$8)-1", "=(1+E22)/(1+$B$8)-1", "=(1+F22)/(1+$B$8)-1", "Fisher eq: (1+PostTax)/(1+CPI)-1", ""],
        ["Real CAGR vs Lifestyle Inflation (9.0%)", "=(1+B22)/(1+$B$9)-1", "=(1+C22)/(1+$B$9)-1", "=(1+D22)/(1+$B$9)-1", "=(1+E22)/(1+$B$9)-1", "=(1+F22)/(1+$B$9)-1", "True lifestyle purchasing power", ""],
        ["Real CAGR in USD Terms (vs US CPI)", "=((1+B22)/(1+$B$7))/(1+$B$10)-1", "=((1+C22)/(1+$B$7))/(1+$B$10)-1", "=((1+D22)/(1+$B$7))/(1+$B$10)-1", "=((1+E22)/(1+$B$7))/(1+$B$10)-1", "=((1+F22)/(1+$B$7))/(1+$B$10)-1", "Global wealth purchasing power", ""],
        ["Real Purchasing Power Value (INR Today)", "=B21/((1+$B$9)^$B$6)", "=C21/((1+$B$9)^$B$6)", "=D21/((1+$B$9)^$B$6)", "=E21/((1+$B$9)^$B$6)", "=F21/((1+$B$9)^$B$6)", "Discounted at Lifestyle Inflation", ""],
        # Row 27
        ["", "", "", "", "", "", "", ""],
        ["SECTION C — DOES 10%, 12%, 15% OR 20% NOMINAL CAGR ACTUALLY CREATE WEALTH? (INR EQUITY)", "", "", "", "", "", "", ""],
        ["Nominal INR CAGR", "Gross Value (INR)", "Post-Tax Value (INR)", "Post-Tax CAGR", "Real CAGR (CPI 5.5%)", "Real CAGR (Lifestyle 9%)", "Real USD CAGR (vs US CPI)", "Real Multiple (Lifestyle)"],
        [0.10, "=$B$5*(1+A30)^$B$6", "=$B$5+(B30-$B$5)*(1-$B$11)", "=(C30/$B$5)^(1/$B$6)-1", "=(1+D30)/(1+$B$8)-1", "=(1+D30)/(1+$B$9)-1", "=((1+D30)/(1+$B$7))/(1+$B$10)-1", "=(C30/((1+$B$9)^$B$6))/$B$5"],
        [0.12, "=$B$5*(1+A31)^$B$6", "=$B$5+(B31-$B$5)*(1-$B$11)", "=(C31/$B$5)^(1/$B$6)-1", "=(1+D31)/(1+$B$8)-1", "=(1+D31)/(1+$B$9)-1", "=((1+D31)/(1+$B$7))/(1+$B$10)-1", "=(C31/((1+$B$9)^$B$6))/$B$5"],
        [0.15, "=$B$5*(1+A32)^$B$6", "=$B$5+(B32-$B$5)*(1-$B$11)", "=(C32/$B$5)^(1/$B$6)-1", "=(1+D32)/(1+$B$8)-1", "=(1+D32)/(1+$B$9)-1", "=((1+D32)/(1+$B$7))/(1+$B$10)-1", "=(C32/((1+$B$9)^$B$6))/$B$5"],
        [0.20, "=$B$5*(1+A33)^$B$6", "=$B$5+(B33-$B$5)*(1-$B$11)", "=(C33/$B$5)^(1/$B$6)-1", "=(1+D33)/(1+$B$8)-1", "=(1+D33)/(1+$B$9)-1", "=((1+D33)/(1+$B$7))/(1+$B$10)-1", "=(C33/((1+$B$9)^$B$6))/$B$5"],
        ["", "", "", "", "", "", "", ""],
        ["KEY VERIFIED TAKEAWAY (Akshat Shrivastava):", "At 10% nominal INR return, after ~12.5% LTCG tax & ~9% segmental inflation (which includes ~4-5% INR depreciation), real wealth growth is near 0%. To genuinely compound global wealth, Akshat emphasizes earning 15-20%+ alpha or owning USD/hard assets. Sources: 9DqxRtsjK7M, oIAQsjJEwj8, KT67fdnqGpg, zWU3bTHd0t4.", "", "", "", "", "", ""],
        ["NOTE ON TAX & INFLATION ASSUMPTIONS:", "Defaults reflect illustrative assumptions as of Dec 2026. Update cells B5:B12 whenever tax laws, inflation, or FX rates change.", "", "", "", "", "", ""],
    ]
    return rows


def build_longterm_rows(snapshot: dict[str, Any]) -> list[list[Any]]:
    header = [
        "Stock",
        "Sector",
        "Revenue Growth %",
        "Profit Growth %",
        "ROE %",
        "ROCE %",
        "Debt / Equity",
        "Free Cash Flow (Cr/$10M)",
        "Current PE",
        "Historical PE",
        "Growth Outlook",
        "Valuation",
        "Consolidation Status",
        "Risk",
        "Decision Class (AI)",
        "Investment Thesis",
        "Source Reference",
    ]
    rows = [header]
    regime = snapshot.get("market_regime", "Neutral / Consolidating")
    for st in snapshot.get("stocks", []):
        ev = evaluate_investment(st, market_regime=regime)
        eg = st.get("earnings_growth_pct")
        outlook = (
            "Strong (20%+)" if (eg is not None and eg >= 20)
            else ("Healthy (10-20%)" if (eg is not None and eg >= 10)
            else ("Moderate (0-10%)" if (eg is not None and eg >= 0)
            else ("Slowdown / Negative" if eg is not None else "Verify quarterly")))
        )
        rows.append([
            f"{st['name']} ({st['symbol']})",
            st.get("sector", ""),
            _pct_dec(st.get("revenue_growth_pct")),
            _pct_dec(st.get("earnings_growth_pct")),
            _pct_dec(st.get("roe_pct")),
            _pct_dec(st.get("roce_pct")) if st.get("roce_pct") is not None else "N/A",
            _fmt_num(st.get("debt_to_equity")),
            _fmt_num(st.get("free_cash_flow"), 1),
            _fmt_num(st.get("current_pe")),
            _fmt_num(st.get("historical_pe")),
            outlook,
            ev["factors"]["1_valuation"],
            st.get("consolidation_status", ""),
            ev["factors"]["7_downside"],
            ev["classification"],
            ev["reasoning"],
            st.get("ref", ""),
        ])
    return rows


def build_swing_rows(snapshot: dict[str, Any]) -> list[list[Any]]:
    header = [
        "Stock",
        "CMP",
        "Trend",
        "Consolidation",
        "RSI (14)",
        "Rel. Strength 3M %",
        "Vol Ratio (5D/20D)",
        "Support",
        "Resistance",
        "Entry Zone",
        "Stop Loss",
        "Target",
        "Risk / Reward (Formula)",
        "Setup Quality",
        "Source Reference",
    ]
    rows = [header]
    # Include both tracked stocks and key swing ETFs (Nifty 50, Nifty IT, Nasdaq 100, Gold)
    swing_items = list(snapshot.get("stocks", [])) + [
        e for e in snapshot.get("etfs", [])
        if e.get("symbol") in ("NIFTYBEES.NS", "ITBEES.NS", "QQQ", "GOLDBEES.NS")
    ]
    for idx, st in enumerate(swing_items, start=2):
        rr_formula = f'=IF(AND(ISNUMBER(B{idx}),ISNUMBER(K{idx}),ISNUMBER(L{idx}),B{idx}>K{idx}),ROUND((L{idx}-B{idx})/(B{idx}-K{idx}),2),"N/A")'
        rows.append([
            f"{st['name']} ({st['symbol']})",
            _fmt_num(st.get("cmp")),
            st.get("trend", ""),
            st.get("consolidation_status", ""),
            _fmt_num(st.get("rsi_14"), 1),
            _pct_dec(st.get("rel_strength_3m")),
            _fmt_num(st.get("vol_ratio"), 2),
            _fmt_num(st.get("support")),
            _fmt_num(st.get("resistance")),
            st.get("entry_zone", ""),
            _fmt_num(st.get("stop_loss")),
            _fmt_num(st.get("target")),
            rr_formula,
            st.get("setup_quality", ""),
            st.get("ref", "") + " | Independent technical levels (yfinance)",
        ])
    return rows


def build_etf_rows(snapshot: dict[str, Any]) -> list[list[Any]]:
    header = [
        "ETF",
        "Index",
        "Geography",
        "CMP",
        "Current Valuation (PE)",
        "Expense Ratio %",
        "Tracking Difference",
        "Currency Exposure",
        "1Y Return %",
        "3Y CAGR %",
        "5Y CAGR %",
        "Real 5Y CAGR % (Est.)",
        "Risks",
        "Investment Thesis",
        "Akshat Reference",
    ]
    rows = [header]
    for idx, e in enumerate(snapshot.get("etfs", []), start=2):
        geo = e.get("geo", "India")
        is_us = geo == "US"
        # Formula for inflation-adjusted 5Y return referencing Calculator tab!
        infl_ref = "'Currency and Inflation Calculator'!$B$10" if is_us else "'Currency and Inflation Calculator'!$B$8"
        real_formula = f'=IF(ISNUMBER(K{idx}),ROUND((1+K{idx})/(1+{infl_ref})-1,4),"N/A")'
        risks = (
            "USD/INR FX risk + LRS/TCS & tax rules; AI/tech concentration" if "US" in geo and ("Tech" in e.get("index", "") or "Nasdaq" in e.get("index", "") or "Semi" in e.get("index", ""))
            else ("Higher drawdown volatility & valuation cycles" if ("Midcap" in e.get("index", "") or "Smallcap" in e.get("index", ""))
            else ("No cash flow yield; USD/DXY & rate-cut sensitivity; steep pullbacks" if ("Gold" in e.get("index", "") or "Silver" in e.get("index", ""))
            else "INR depreciation drag vs USD; market valuation & FII flow cycles"))
        )
        thesis = (
            "Core USD tech/AI growth engine (Akshat compares ~18% QQQ vs ~9% Nifty in USD)." if "Nasdaq" in e.get("index", "")
            else ("Core diversified USD equity compounder (~10-11% 100Y USD average)." if "S&P 500" in e.get("index", "") and "Tech" not in e.get("index", "")
            else ("Beginner-friendly low-cost Nifty 50 index core & dip swing vehicle." if e.get("symbol") == "NIFTYBEES.NS"
            else ("Macro hedge against INR depreciation & liquidity debasement; avoid chasing spikes." if "Gold" in e.get("index", "")
            else "Track valuation & consolidation vs earnings growth before staggered entry.")))
        )
        rows.append([
            f"{e['name']} ({e['symbol']})",
            e.get("index", ""),
            geo,
            _fmt_num(e.get("cmp")),
            _fmt_num(e.get("current_pe")) if e.get("current_pe") else "N/A",
            _pct_dec(e.get("expense")) if e.get("expense") is not None else "",
            e.get("tracking_diff", ""),
            e.get("fx_exposure", ""),
            _pct_dec(e.get("ret_1y_pct")),
            _pct_dec(e.get("cagr_3y_pct")),
            _pct_dec(e.get("cagr_5y_pct")),
            real_formula,
            risks,
            thesis,
            e.get("ref", ""),
        ])
    return rows


def build_market_insights_rows(insights: list[dict[str, Any]]) -> list[list[Any]]:
    header = [
        "Date",
        "Topic",
        "His View",
        "Supporting Argument",
        "Expected Impact",
        "Time Horizon",
        "Source Video",
        "Follow-up Observation",
    ]
    rows = [header]
    for item in sorted(insights, key=lambda x: x.get("date", ""), reverse=True):
        url = item.get("source_url", "")
        label = item.get("source_label", url)
        src_cell = f'=HYPERLINK("{url}", "{label}")' if url.startswith("http") else label
        rows.append([
            item.get("date", ""),
            item.get("topic", ""),
            item.get("his_view", ""),
            item.get("supporting_argument", ""),
            item.get("expected_impact", ""),
            item.get("time_horizon", ""),
            src_cell,
            item.get("follow_up", ""),
        ])
    return rows


def build_research_updates_rows(updates: list[dict[str, Any]]) -> list[list[Any]]:
    header = [
        "Timestamp (UTC)",
        "Update Type",
        "Summary",
        "Details",
        "Status",
        "Source Reference",
    ]
    rows = [header]
    for u in updates:
        rows.append([
            u.get("timestamp", u.get("date", "")),
            u.get("type", ""),
            u.get("summary", ""),
            u.get("details", ""),
            u.get("status", ""),
            u.get("source_ref", ""),
        ])
    return rows


def build_dashboard_rows(state: dict[str, Any]) -> list[list[Any]]:
    snapshot = state.get("market_snapshot", {})
    meta = state.get("meta", {})
    decisions = state.get("decision_log", [])
    fx = snapshot.get("fx", {})
    regime = snapshot.get("market_regime", "Neutral / Consolidating")
    now_str = meta.get("last_run_utc") or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    strong = [d["name"] for d in decisions if d.get("classification") == "Strong Research Candidate"]
    attr = [d["name"] for d in decisions if d.get("classification") == "Attractive Valuation"]
    overval = [d["name"] for d in decisions if d.get("classification") in ("Overvalued", "Wait for Consolidation")]
    risky = [d["name"] for d in decisions if d.get("classification") == "High Risk"]

    rows: list[list[Any]] = [
        ["AKSHAT SHRIVASTAVA — INVESTMENT INTELLIGENCE DASHBOARD", "", "", "", "", ""],
        ["Reference: YouTube @AkshatZayn | Zero-Paid-API Automated Research System | Last Updated: " + now_str, "", "", "", "", ""],
        ["DATA SEPARATION LEGEND:   [A] Verified Akshat View (direct transcript quote)   |   [B] AI Interpretation & Framework   |   [C] Independent Market Data (yfinance)", "", "", "", "", ""],
        ["", "", "", "", "", ""],
        # Row 5: KPI Row 1 headers
        ["TOTAL VIDEOS TRACKED", "TRANSCRIPTS ANALYSED", "PRINCIPLES EXTRACTED", "LATEST VIDEO DATE", "UNAVAILABLE TRANSCRIPTS", "MARKET REGIME [C]"],
        # Row 6: Formula-driven KPIs!
        [
            "=COUNTA('Video Library'!B2:B500)",
            "=COUNTIF('Video Library'!I2:I500,\"Available*\")",
            "=COUNTA('Investment Principles'!B2:B500)",
            "=MAX('Video Library'!A2:A500)",
            "=COUNTIF('Video Library'!I2:I500,\"Unavailable*\")",
            regime,
        ],
        # Row 7: KPI Row 2 headers
        ["USD / INR SPOT [C]", "NIFTY 50 CMP [C]", "S&P 500 CMP [C]", "NASDAQ 100 CMP [C]", "STOCKS EVALUATED [C]", "ETFs TRACKED [C]"],
        # Row 8
        [
            _fmt_num(fx.get("usdinr")),
            _fmt_num(snapshot.get("benchmarks", {}).get("India", {}).get("cmp")),
            _fmt_num(snapshot.get("benchmarks", {}).get("US", {}).get("cmp")),
            _fmt_num(snapshot.get("benchmarks", {}).get("Nasdaq100", {}).get("cmp")),
            "=COUNTA('Valuation Framework'!A2:A200)",
            "=COUNTA('ETF Research'!A2:A100)",
        ],
        ["", "", "", "", "", ""],
        # Row 10: Most Discussed Themes
        ["SECTION 1 — MOST DISCUSSED INVESTMENT THEMES (FORMULA COUNTS)", "Video Count", "Key Takeaway Summary [A = Verified Akshat View]", "", "", ""],
        ["Valuation & PE", "=COUNTIF('Video Library'!D2:D500,\"*Valuation*\")+COUNTIF('Video Library'!D2:D500,\"*PE*\")", "PE standalone is meaningless — compare Forward PE vs Historical PE, peer ROCE, market cap, cash-flow predictability & growth.", "", "", ""],
        ["Market Cycles & Consolidation", "=COUNTIF('Video Library'!D2:D500,\"*Cycle*\")+COUNTIF('Video Library'!D2:D500,\"*Crash*\")+COUNTIF('Video Library'!D2:D500,\"*Correction*\")", "Keep 20-25% cash buffer when valuations sit in top quartile; deploy in panic/dips rather than sitting 100% in cash.", "", "", ""],
        ["INR vs USD & FX", "=COUNTIF('Video Library'!D2:D500,\"*INR*\")+COUNTIF('Video Library'!D2:D500,\"*Currency*\")", "Never compare INR Nifty returns to USD S&P/Nasdaq returns directly; convert both to the same currency before judging alpha.", "", "", ""],
        ["ETFs & Global Investing", "=COUNTIF('Video Library'!D2:D500,\"*ETF*\")+COUNTIF('Video Library'!D2:D500,\"*Global*\")+COUNTIF('Video Library'!D2:D500,\"*Mutual*\")", "Compare QQQ (~18% USD avg) vs Nifty 50 (~9% USD avg); beware bloated active MF AUMs; diversify across India + US + hard assets.", "", "", ""],
        ["Inflation & Real Returns", "=COUNTIF('Video Library'!D2:D500,\"*Inflation*\")+COUNTIF('Video Library'!D2:D500,\"*Real*\")", "Segmental/lifestyle inflation (~8-10%) + taxes erase FD & 10% nominal returns; real wealth needs 15-20%+ alpha or USD/hard assets.", "", "", ""],
        ["Swing Trading & Rotation", "=COUNTIF('Video Library'!D2:D500,\"*Swing*\")+COUNTIF('Video Library'!D2:D500,\"*Rotation*\")", "Separate from LT investing: buy Nifty 50 / blue chips at support or <200DMA with explicit exit targets, 0% exit load & capital rotation.", "", "", ""],
        ["AI & Technology", "=COUNTIF('Video Library'!D2:D500,\"*AI*\")+COUNTIF('Video Library'!D2:D500,\"*Tech*\")", "Distinguish profitable AI hyperscalers from speculative build-out rallies; Indian IT faces AI disruption vs operating cash-flow floor.", "", "", ""],
        ["", "", "", "", "", ""],
        # Row 19: Key Insights split A vs B
        ["SECTION 2 — VERIFIED AKSHAT VIEWS [A] vs AI INTERPRETATIONS [B]", "", "", "", "", ""],
        ["Dimension", "Akshat's Verified Position [A] (Latest 2025-2026 Transcripts)", "", "AI Critical Interpretation & Nuance [B]", "", "Source"],
        ["2027 Market Outlook", "Nifty 50 year-end range 26,500–29,000 (+4% to +14%); QQQ avg ~18% USD CAGR vs Nifty ~9% USD. Maintain 3-5 yr view on quality stocks.", "", "Treat index targets as scenario bands, not guarantees. Use QQQ/S&P volatility for staggered accumulation rather than lump-sum chasing.", "", '=HYPERLINK("https://www.youtube.com/watch?v=qckNXVLtmjc","qckNXVLtmjc")'],
        ["US vs India Valuations", "Oct 2026: Nifty 50 fwd PE (~21x) > S&P 500; Nov 2026 dip: S&P fwd PE dropped to 16.7-18x, Nasdaq ~21x — shifted aggressively bullish on US/AI.", "", "Valuation shifts quickly during 15-20% drawdowns. Always track live Forward PE & EPS revisions in the Valuation Framework tab.", "", '=HYPERLINK("https://www.youtube.com/watch?v=R_GPXyQPyp8","R_GPXyQPyp8")'],
        ["Cash & Crash Prep", "Recommend 20-25% cash/T-bill buffer (max 30%) in rich markets; pushes back against sitting 100% cash waiting for a crash ('world of 0 recessions').", "", "Structured rebalancing beats binary market timing. Holding >30% cash risks permanent inflation/opportunity-cost drag during liquidity cycles.", "", '=HYPERLINK("https://www.youtube.com/watch?v=GB9rg0Kgvpc","GB9rg0Kgvpc")'],
        ["Portfolio Allocation", "Recent personal snapshot (Dec 2026): ~60% equities (heavily US/AI), ~20% real estate, ~20% cash/bonds; also cited 33-33-33 geo framework.", "", "An NRI/high-net-worth UAE-based allocation differs from a salaried Indian resident (LRS/TCS, tax, income currency). Adapt weights to your goals.", "", '=HYPERLINK("https://www.youtube.com/watch?v=yGYaeIb_59g","yGYaeIb_59g")'],
        ["Long-Term vs Mid-Term", "Advocates active profit-booking & 'capital rotation' in sideways markets instead of blind buy-and-forget SIPs in overvalued mid/smallcaps.", "", "Frequent rotation triggers Indian LTCG/STCG taxes & whipsaw risk. Reserve rotation for extreme valuation bands (not routine noise).", "", '=HYPERLINK("https://www.youtube.com/watch?v=G_D5Q7QVFIs","G_D5Q7QVFIs")'],
        ["Swing Trading Rules", "Prefer Nifty 50/index funds (0% exit load, low expense) or quality blue chips below 200DMA; clear entry, explicit exit target (e.g. +11% / channel top).", "", "Akshat rarely prescribes rigid stop-loss % formulas; pair his channel/200DMA setups with explicit stop-loss & R:R >= 1.8 in Swing tab.", "", '=HYPERLINK("https://www.youtube.com/watch?v=xot1f3SwA2E","xot1f3SwA2E")'],
        ["", "", "", "", "", ""],
        # Row 28: Decision Engine Snapshot
        ["SECTION 3 — LIVE DECISION ENGINE SNAPSHOT [B + C]  (Independent Market Data evaluated via Akshat's 10-Factor Rules)", "", "", "", "", ""],
        ["Classification Bucket", "Count (Formula)", "Current Tickers / Companies", "", "", "Research Action"],
        ["Strong Research Candidate", "=COUNTIF('Valuation Framework'!M2:M200,\"Strong Research Candidate\")", ", ".join(strong[:8]) if strong else "None currently meeting all quality + valuation gates", "", "", "Deep-dive quarterly earnings & moat"],
        ["Attractive Valuation", "=COUNTIF('Valuation Framework'!M2:M200,\"Attractive Valuation\")", ", ".join(attr[:8]) if attr else "None flagged discounted today", "", "", "Verify why cheap vs structural risk"],
        ["Watchlist", "=COUNTIF('Valuation Framework'!M2:M200,\"Watchlist\")", "=COUNTIF('Valuation Framework'!M2:M200,\"Watchlist\") & \" stock(s) — see Valuation Framework\"", "", "", "Wait for clearer PE or pullback"],
        ["Wait for Consolidation / Overvalued", "=COUNTIF('Valuation Framework'!M2:M200,\"Wait for Consolidation\")+COUNTIF('Valuation Framework'!M2:M200,\"Overvalued\")", ", ".join(overval[:8]) if overval else "None currently extended/overvalued", "", "", "Do not chase rallies; track 200DMA"],
        ["High Risk", "=COUNTIF('Valuation Framework'!M2:M200,\"High Risk\")", ", ".join(risky[:8]) if risky else "None flagged high-risk today", "", "", "Check debt, FCF, negative EPS"],
        ["Avoid / Insufficient Data", "=COUNTIF('Valuation Framework'!M2:M200,\"Avoid / Insufficient Data\")", "=COUNTIF('Valuation Framework'!M2:M200,\"Avoid / Insufficient Data\") & \" stock(s) missing core inputs\"", "", "", "Verify filings before analyzing"],
        ["", "", "", "", "", ""],
        # Row 37: Key Warnings
        ["SECTION 4 — IMPORTANT WARNINGS & EVOLVING VIEWS (HISTORY PRESERVED)", "", "", "", "", ""],
        ["Warning / Risk Area", "Details & Historical Evolution", "", "", "", "Source / Tab"],
        ["Never Blind-SIP Overvalued Segments", "Repeatedly warns against unhinged SIPs into bloated small/midcap funds or 100+ PE hype stocks (e.g., Nykaa 1200+ PE, Zomato 125 PE mentions).", "", "", "", "Q2CcDsfzEiw, 1Z9clwZ1wMs"],
        ["Gold Peak Drawdown Warning", "Oct 2025: Warned gold could fall 20%+, waited for dip. Dec 2026: Observed gold fell ~35-40% from Jan 2026 peak. Track macro/DXY before buying.", "", "", "", "bAMBrS6Rx2k -> yGYaeIb_59g"],
        ["Indian IT View Evolution", "2023: Swing-traded Nifty IT. Apr 2025: Exited all Indian IT (AI disruption). Jul 2026: Re-examined TCS post-40% drop for strong OCF floor.", "", "", "", "Market Insights tab"],
        ["Currency Blindness Risk", "Ignoring ~4-5%/yr INR depreciation overstates domestic equity & FD returns vs global peers. Check 'Currency and Inflation Calculator' tab.", "", "", "", "9DqxRtsjK7M, zWU3bTHd0t4"],
        ["Unavailable Transcripts Transparency", "2 curated videos (uGkBAgKRpDA, gZqZmVtDXoI) returned VideoUnplayable (likely members-only) and are explicitly marked Unavailable — never fabricated.", "", "", "", "Video Library tab"],
        ["", "", "", "", "", ""],
        ["SECTION 5 — RECENTLY UPDATED RESEARCH (LINKED TO RESEARCH UPDATES TAB)", "", "", "", "", ""],
        ["Latest Log Entry 1:", "='Research Updates'!A2 & \" | \" & 'Research Updates'!B2 & \" — \" & 'Research Updates'!C2", "", "", "", "='Research Updates'!E2"],
        ["Latest Log Entry 2:", "='Research Updates'!A3 & \" | \" & 'Research Updates'!B3 & \" — \" & 'Research Updates'!C3", "", "", "", "='Research Updates'!E3"],
        ["Latest Log Entry 3:", "='Research Updates'!A4 & \" | \" & 'Research Updates'!B4 & \" — \" & 'Research Updates'!C4", "", "", "", "='Research Updates'!E4"],
        ["", "", "", "", "", ""],
        ["DISCLAIMER:", "Educational research & decision-support dashboard only — NOT personalized SEBI/SEC investment advice. Verify taxes, filings & live prices independently.", "", "", "", ""],
    ]
    return rows


def build_all_tab_data(state: dict[str, Any]) -> dict[str, list[list[Any]]]:
    return {
        "Investment Dashboard": build_dashboard_rows(state),
        "Video Library": build_video_library_rows(state.get("videos", [])),
        "Investment Principles": build_principles_rows(state.get("principles", [])),
        "Valuation Framework": build_valuation_rows(state.get("market_snapshot", {})),
        "Currency and Inflation Calculator": build_calculator_rows(state.get("market_snapshot", {})),
        "Long-Term Stock Analysis": build_longterm_rows(state.get("market_snapshot", {})),
        "Swing Trading Framework": build_swing_rows(state.get("market_snapshot", {})),
        "ETF Research": build_etf_rows(state.get("market_snapshot", {})),
        "Market Insights": build_market_insights_rows(state.get("market_insights", [])),
        "Research Updates": build_research_updates_rows(state.get("research_updates", [])),
    }


def push_all_tabs(spreadsheet_id: str, state: dict[str, Any]) -> None:
    """Push all 10 tabs + formatting via gspread using GOOGLE_CREDENTIALS_JSON env var (for GitHub Actions)."""
    import gspread
    from google.oauth2.service_account import Credentials

    creds_json = os.environ.get("GOOGLE_CREDENTIALS_JSON", "")
    if not creds_json:
        raise RuntimeError(
            "GOOGLE_CREDENTIALS_JSON env var is not set. "
            "Use GitHub Actions or export payloads for the gsheets CLI."
        )
    scopes = [
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/drive",
    ]
    creds = Credentials.from_service_account_info(json.loads(creds_json), scopes=scopes)
    gc = gspread.authorize(creds)
    sh = gc.open_by_key(spreadsheet_id)

    tab_data = build_all_tab_data(state)
    existing = {ws.title: ws for ws in sh.worksheets()}

    for tab_name in TABS:
        rows = tab_data[tab_name]
        ncols = max((len(r) for r in rows), default=1)
        padded = [list(r) + [""] * (ncols - len(r)) for r in rows]
        if tab_name in existing:
            ws = existing[tab_name]
        else:
            ws = sh.add_worksheet(tab_name, rows=max(len(padded) + 20, 60), cols=max(ncols, 10))
        ws.clear()
        ws.update(range_name="A1", values=padded, value_input_option="USER_ENTERED")
        log.info("Updated tab '%s' (%d rows x %d cols)", tab_name, len(padded), ncols)
