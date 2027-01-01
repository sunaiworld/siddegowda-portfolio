"""
Compact, screen-fit Google Sheets builder for the "Akshat Shrivastava" spreadsheet.

Redesigned to match the clean SiddeGowda Investment style:
  - 6 compact core tabs + 1 Multi-Expert Tips tab = 7 clean tabs (down from 11)
  - Minimal horizontal scrolling (every tab ~980-1,160 px wide)
  - ALL YouTube links normalized to direct HTTP-200 `https://www.youtube.com/watch?v=<ID>&t=<int>`
    with clean ASCII `@ MM:SS` labels (no trailing `s`, no `▶`, no `youtu.be` 303 redirect)
  - Full historical audit data preserved untouched inside data/akshat_intelligence/*.json
"""

from __future__ import annotations

import json
import logging
import os
import re
from datetime import datetime, timezone
from typing import Any

from akshat_intelligence.config import DEFAULT_MACRO, TABS
from akshat_intelligence.decision_engine import evaluate_investment

log = logging.getLogger("akshat_intelligence")


def _fmt_num(v: Any, digits: int = 2) -> Any:
    if v is None or v == "":
        return ""
    try:
        f = float(v)
        if f != f:
            return ""
        return round(f, digits)
    except (TypeError, ValueError):
        return v


def _pct_dec(v: Any) -> Any:
    if v is None or v == "":
        return ""
    try:
        return round(float(v) / 100.0, 4)
    except (TypeError, ValueError):
        return ""


def normalize_youtube_url(url: str) -> tuple[str, str]:
    """
    Return (canonical_url, ts_label) with direct HTTP-200 YouTube watch URL:
      - `https://www.youtube.com/watch?v=<ID>&t=<integer_seconds>` (no trailing 's'!)
      - ts_label like `@ 12:34` (or `Video` if no timestamp present)
    """
    raw = (url or "").strip()
    if not raw or not raw.startswith("http"):
        return raw, ""
    m_id = re.search(r"(?:youtu\.be/|youtube\.com/(?:watch\?.*?v=|embed/|shorts/))([A-Za-z0-9_-]{11})", raw)
    if not m_id:
        return raw, "Open"
    vid_id = m_id.group(1)
    m_t = re.search(r"[?&]t=(\d+)s?", raw)
    if m_t:
        secs = int(m_t.group(1))
        mm, ss = divmod(secs, 60)
        hh, mm = divmod(mm, 60)
        ts = f"{hh:02d}:{mm:02d}:{ss:02d}" if hh else f"{mm:02d}:{ss:02d}"
        return f"https://www.youtube.com/watch?v={vid_id}&t={secs}", f"@ {ts}"
    return f"https://www.youtube.com/watch?v={vid_id}", "Video"


def _hyperlink(url: str, label: str = "") -> str:
    clean_url, auto_lbl = normalize_youtube_url(url)
    if not clean_url.startswith(("http://", "https://")):
        return label or clean_url
    safe_url = clean_url.replace('"', '""')
    safe_lbl = (label or auto_lbl or clean_url).replace("▶", "").strip().replace('"', '""')
    return f'=HYPERLINK("{safe_url}", "{safe_lbl}")'


def _short(text: str, max_len: int = 260) -> str:
    s = " ".join((text or "").split())
    return s if len(s) <= max_len else s[: max_len - 1].rstrip() + "..."


# ---------- Tab 2: Principles & Insights (combines Principles + Market Insights) ----------

def build_principles_and_insights_rows(
    principles: list[dict[str, Any]],
    insights: list[dict[str, Any]],
) -> list[list[Any]]:
    header = [
        "Type",
        "Category / Topic",
        "Principle / His View",
        "Explanation / Argument",
        "Action / Impact",
        "Watch",
    ]
    rows: list[list[Any]] = [header]

    for p in principles:
        url, ts_lbl = normalize_youtube_url(p.get("source_url", ""))
        rows.append([
            "Principle",
            p.get("category", ""),
            p.get("principle", ""),
            _short(p.get("explanation", "") or p.get("akshat_statement", ""), 260),
            _short(p.get("practical_application", ""), 220),
            _hyperlink(url, ts_lbl) if url.startswith("http") else p.get("source_label", ""),
        ])

    for item in sorted(insights, key=lambda x: x.get("date", ""), reverse=True):
        url, ts_lbl = normalize_youtube_url(item.get("source_url", ""))
        lbl = f"{item.get('date', '')} {ts_lbl}".strip() if ts_lbl.startswith("@") else (item.get("date", "") or ts_lbl)
        impact = " | ".join(x for x in [item.get("expected_impact", ""), item.get("time_horizon", "")] if x)
        rows.append([
            "Insight",
            item.get("topic", ""),
            item.get("his_view", ""),
            _short(item.get("supporting_argument", ""), 260),
            _short(impact, 220),
            _hyperlink(url, lbl) if url.startswith("http") else item.get("source_label", ""),
        ])

    return rows


# ---------- Tab 3: Stocks & Valuation (combines Valuation + Long-Term Analysis) ----------

def build_stocks_and_valuation_rows(snapshot: dict[str, Any]) -> list[list[Any]]:
    header = [
        "Stock",
        "CMP",
        "PE",
        "Fwd PE",
        "EPS Gr%",
        "ROE%",
        "PEG (F)",
        "Decision Class",
        "Thesis / Outlook",
    ]
    rows: list[list[Any]] = [header]
    regime = snapshot.get("market_regime", "Neutral / Consolidating")
    for idx, st in enumerate(snapshot.get("stocks", []), start=2):
        ev = evaluate_investment(st, market_regime=regime)
        peg_formula = (
            f'=IF(AND(ISNUMBER(D{idx}),ISNUMBER(E{idx}),E{idx}>0),ROUND(D{idx}/(E{idx}*100),2),'
            f'IF(AND(ISNUMBER(C{idx}),ISNUMBER(E{idx}),E{idx}>0),ROUND(C{idx}/(E{idx}*100),2),"N/A"))'
        )
        rows.append([
            f"{st['name']} ({st['symbol']})",
            _fmt_num(st.get("cmp")),
            _fmt_num(st.get("current_pe")),
            _fmt_num(st.get("forward_pe")),
            _pct_dec(st.get("earnings_growth_pct")),
            _pct_dec(st.get("roe_pct")),
            peg_formula,
            ev["classification"],
            _short(ev.get("reasoning", ""), 200),
        ])
    return rows


# ---------- Tab 4: Swing & ETFs (combines Swing Trading + ETF Research) ----------

def build_swing_and_etfs_rows(snapshot: dict[str, Any]) -> list[list[Any]]:
    rows: list[list[Any]] = [
        ["SWING TRADING SETUPS (LIVE RISK / REWARD FORMULA)", "", "", "", "", "", "", ""],
        ["Stock / ETF", "CMP", "Trend", "RSI", "Support / Res", "Stop Loss", "Target", "R:R (F)"],
    ]
    swing_items = list(snapshot.get("stocks", [])) + [
        e for e in snapshot.get("etfs", [])
        if e.get("symbol") in ("NIFTYBEES.NS", "ITBEES.NS", "QQQ", "GOLDBEES.NS")
    ]
    for idx, st in enumerate(swing_items, start=3):
        rr_formula = (
            f'=IF(AND(ISNUMBER(B{idx}),ISNUMBER(F{idx}),ISNUMBER(G{idx}),B{idx}>F{idx}),'
            f'ROUND((G{idx}-B{idx})/(B{idx}-F{idx}),2),"N/A")'
        )
        sr = f"{_fmt_num(st.get('support'))} / {_fmt_num(st.get('resistance'))}" if st.get("support") or st.get("resistance") else ""
        rows.append([
            f"{st['name']} ({st['symbol']})",
            _fmt_num(st.get("cmp")),
            st.get("trend", ""),
            _fmt_num(st.get("rsi_14"), 1),
            sr,
            _fmt_num(st.get("stop_loss")),
            _fmt_num(st.get("target")),
            rr_formula,
        ])

    rows.append(["", "", "", "", "", "", "", ""])
    etf_banner_row = len(rows) + 1
    rows.append(["ETF RESEARCH (LIVE REAL 5Y CAGR vs FX CALC)", "", "", "", "", "", "", ""])
    rows.append(["ETF", "Geo / Index", "CMP", "Exp %", "1Y %", "3Y %", "5Y %", "Real 5Y (F)"])

    for i, e in enumerate(snapshot.get("etfs", [])):
        r = etf_banner_row + 2 + i
        geo = e.get("geo", "India")
        infl_ref = "'FX & Inflation Calc'!$B$10" if geo == "US" else "'FX & Inflation Calc'!$B$8"
        real_formula = f'=IF(ISNUMBER(G{r}),ROUND((1+G{r})/(1+{infl_ref})-1,4),"N/A")'
        rows.append([
            f"{e['name']} ({e['symbol']})",
            f"{geo} | {e.get('index', '')}",
            _fmt_num(e.get("cmp")),
            _pct_dec(e.get("expense")) if e.get("expense") is not None else "",
            _pct_dec(e.get("ret_1y_pct")),
            _pct_dec(e.get("cagr_3y_pct")),
            _pct_dec(e.get("cagr_5y_pct")),
            real_formula,
        ])
    return rows


# ---------- Tab 5: FX & Inflation Calc (interactive formula calculator) ----------

def build_calculator_rows(snapshot: dict[str, Any]) -> list[list[Any]]:
    fx = snapshot.get("fx", {})
    live_usdinr = fx.get("usdinr", 86.0)
    live_fx_1y = fx.get("usdinr_1y_chg_pct")
    live_fx_5y = fx.get("usdinr_5y_cagr_pct")
    ind_5y = snapshot.get("benchmarks", {}).get("India", {}).get("cagr_5y_pct")
    us_5y = snapshot.get("benchmarks", {}).get("US", {}).get("cagr_5y_pct")
    ndx_5y = snapshot.get("benchmarks", {}).get("Nasdaq100", {}).get("cagr_5y_pct")
    m = DEFAULT_MACRO

    return [
        ["FX & INFLATION REAL RETURN CALCULATOR", "", "", "", "", "", ""],
        ["Cream cells in Section A are editable inputs. Sections B & C are 100% live formulas.", "", "", "", "", "", ""],
        ["", "", "", "", "", "", ""],
        ["SECTION A — ASSUMPTIONS", "Value", "Note", "", "LIVE BENCHMARKS", "Value", "Note"],
        ["Initial Capital (INR)", m["initial_capital_inr"], "Base INR", "", "USD/INR Spot", _fmt_num(live_usdinr), "INR / 1 USD"],
        ["Horizon (Years)", m["investment_horizon_yrs"], "Years", "", "USD/INR 1Y Chg", _pct_dec(live_fx_1y) if live_fx_1y is not None else "", "Trailing 1Y"],
        ["INR Depr vs USD / yr", m["inr_depreciation_pct"] / 100.0, "Hist ~3.5-4.5%", "", "USD/INR 5Y CAGR", _pct_dec(live_fx_5y) if live_fx_5y is not None else "", "Trailing 5Y"],
        ["India CPI Inflation / yr", m["india_inflation_pct"] / 100.0, "Official", "", "Nifty 50 5Y (INR)", _pct_dec(ind_5y) if ind_5y is not None else "", "Price index"],
        ["India Lifestyle Inflation", m["india_lifestyle_inflation_pct"] / 100.0, "Real 8-10%", "", "S&P 500 5Y (USD)", _pct_dec(us_5y) if us_5y is not None else "", "Price index"],
        ["US CPI Inflation / yr", m["us_inflation_pct"] / 100.0, "US CPI", "", "Nasdaq 100 5Y (USD)", _pct_dec(ndx_5y) if ndx_5y is not None else "", "Price index"],
        ["India Equity LTCG Tax", m["india_ltcg_tax_pct"] / 100.0, "Verify law", "", "US vs India (INR)", "=IF(AND(ISNUMBER(F8),ISNUMBER(F9),ISNUMBER(B7)),((1+F9)*(1+B7)-1)-F8,\"\")", "S&P(INR)-Nifty"],
        ["US Equity LTCG Tax", m["us_equity_ltcg_india_pct"] / 100.0, "Verify law", "", "FX 10Y Tailwind", "=(1+B7)^B6-1", "USD->INR gain"],
        ["", "", "", "", "", "", ""],
        ["SECTION B — INDIA vs US (SAME CURRENCY & PURCHASING POWER)", "", "", "", "", "", ""],
        ["Metric", "India 12%", "S&P 10.5%$", "Nasdaq 15%$", "FD 7%", "Gold 9%", "Formula"],
        ["Nominal CAGR (Base)", 0.12, 0.105, 0.15, 0.07, 0.09, "Editable"],
        ["Tax Rate", "=B11", "=B12", "=B12", 0.30, "=B11", "FD @ 30%"],
        ["Nominal CAGR (INR)", "=B16", "=(1+C16)*(1+$B$7)-1", "=(1+D16)*(1+$B$7)-1", "=E16", "=F16", "FX-adjusted"],
        ["Nominal CAGR (USD)", "=(1+B16)/(1+$B$7)-1", "=C16", "=D16", "=(1+E16)/(1+$B$7)-1", "=(1+F16)/(1+$B$7)-1", "USD terms"],
        ["Gross Value (INR)", "=$B$5*(1+B18)^$B$6", "=$B$5*(1+C18)^$B$6", "=$B$5*(1+D18)^$B$6", "=$B$5*(1+E18)^$B$6", "=$B$5*(1+F18)^$B$6", "Compounded"],
        ["Post-Tax Value (INR)", "=$B$5+(B20-$B$5)*(1-B17)", "=$B$5+(C20-$B$5)*(1-C17)", "=$B$5+(D20-$B$5)*(1-D17)", "=$B$5*(1+E18*(1-E17))^$B$6", "=$B$5+(F20-$B$5)*(1-F17)", "After tax"],
        ["Post-Tax CAGR (INR)", "=(B21/$B$5)^(1/$B$6)-1", "=(C21/$B$5)^(1/$B$6)-1", "=(D21/$B$5)^(1/$B$6)-1", "=(E21/$B$5)^(1/$B$6)-1", "=(F21/$B$5)^(1/$B$6)-1", "Annualized"],
        ["Real vs India CPI", "=(1+B22)/(1+$B$8)-1", "=(1+C22)/(1+$B$8)-1", "=(1+D22)/(1+$B$8)-1", "=(1+E22)/(1+$B$8)-1", "=(1+F22)/(1+$B$8)-1", "Fisher eq"],
        ["Real vs Lifestyle 9%", "=(1+B22)/(1+$B$9)-1", "=(1+C22)/(1+$B$9)-1", "=(1+D22)/(1+$B$9)-1", "=(1+E22)/(1+$B$9)-1", "=(1+F22)/(1+$B$9)-1", "True power"],
        ["Real USD (vs US CPI)", "=((1+B22)/(1+$B$7))/(1+$B$10)-1", "=((1+C22)/(1+$B$7))/(1+$B$10)-1", "=((1+D22)/(1+$B$7))/(1+$B$10)-1", "=((1+E22)/(1+$B$7))/(1+$B$10)-1", "=((1+F22)/(1+$B$7))/(1+$B$10)-1", "Global real"],
        ["Today's Value (INR)", "=B21/((1+$B$9)^$B$6)", "=C21/((1+$B$9)^$B$6)", "=D21/((1+$B$9)^$B$6)", "=E21/((1+$B$9)^$B$6)", "=F21/((1+$B$9)^$B$6)", "PV @ 9%"],
        ["", "", "", "", "", "", ""],
        ["SECTION C — 10% / 12% / 15% / 20% NOMINAL INR WEALTH MATRIX", "", "", "", "", "", ""],
        ["Nom INR", "Gross INR", "Post-Tax INR", "Post-Tax%", "Real CPI%", "Real 9%%", "Real Mult"],
        [0.10, "=$B$5*(1+A30)^$B$6", "=$B$5+(B30-$B$5)*(1-$B$11)", "=(C30/$B$5)^(1/$B$6)-1", "=(1+D30)/(1+$B$8)-1", "=(1+D30)/(1+$B$9)-1", "=(C30/((1+$B$9)^$B$6))/$B$5"],
        [0.12, "=$B$5*(1+A31)^$B$6", "=$B$5+(B31-$B$5)*(1-$B$11)", "=(C31/$B$5)^(1/$B$6)-1", "=(1+D31)/(1+$B$8)-1", "=(1+D31)/(1+$B$9)-1", "=(C31/((1+$B$9)^$B$6))/$B$5"],
        [0.15, "=$B$5*(1+A32)^$B$6", "=$B$5+(B32-$B$5)*(1-$B$11)", "=(C32/$B$5)^(1/$B$6)-1", "=(1+D32)/(1+$B$8)-1", "=(1+D32)/(1+$B$9)-1", "=(C32/((1+$B$9)^$B$6))/$B$5"],
        [0.20, "=$B$5*(1+A33)^$B$6", "=$B$5+(B33-$B$5)*(1-$B$11)", "=(C33/$B$5)^(1/$B$6)-1", "=(1+D33)/(1+$B$8)-1", "=(1+D33)/(1+$B$9)-1", "=(C33/((1+$B$9)^$B$6))/$B$5"],
    ]


# ---------- Tab 6: Video Library (compact 5 cols, Title+URL merged!) ----------

def build_video_library_rows(videos: list[dict[str, Any]]) -> list[list[Any]]:
    header = ["Video", "Topic", "Stocks / ETFs", "Key Takeaways", "Numbers"]
    rows: list[list[Any]] = [header]
    for v in sorted(videos, key=lambda x: x.get("date", ""), reverse=True):
        url = v.get("url", "")
        title = v.get("title", url)
        assets = " | ".join(
            x for x in [v.get("stocks_discussed", ""), v.get("etfs_discussed", "")]
            if x and x.lower() not in ("none specific", "broad market / none specific")
        )
        rows.append([
            _hyperlink(url, title),
            v.get("main_topic", ""),
            _short(assets, 140),
            _short(v.get("key_takeaways", ""), 260),
            _short(v.get("important_numbers", ""), 120),
        ])
    return rows


# ---------- Tab 1: Compact Investment Dashboard (4 cols, screen-fit!) ----------

def build_dashboard_rows(state: dict[str, Any]) -> list[list[Any]]:
    snapshot = state.get("market_snapshot", {})
    meta = state.get("meta", {})
    decisions = state.get("decision_log", [])
    fx = snapshot.get("fx", {})
    now_str = meta.get("last_run_utc") or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    strong = ", ".join(d["name"] for d in decisions if d.get("classification") == "Strong Research Candidate") or "None today"
    attr = ", ".join(d["name"] for d in decisions if d.get("classification") == "Attractive Valuation") or "None today"
    overval = ", ".join(d["name"] for d in decisions if d.get("classification") in ("Overvalued", "Wait for Consolidation")) or "None today"
    risky = ", ".join(d["name"] for d in decisions if d.get("classification") == "High Risk") or "None today"

    return [
        ["AKSHAT SHRIVASTAVA — INVESTMENT DASHBOARD", "", "", ""],
        [f"@AkshatZayn  |  Updated: {now_str}  |  Regime: {snapshot.get('market_regime', 'Neutral')}", "", "", ""],
        ["", "", "", ""],
        ["VIDEOS", "PRINCIPLES & INSIGHTS", "STOCKS EVALUATED", "USD / INR"],
        [
            "=COUNTA('Video Library'!A2:A500)",
            "=COUNTA('Principles & Insights'!A2:A500)",
            "=COUNTA('Stocks & Valuation'!A2:A200)",
            _fmt_num(fx.get("usdinr")),
        ],
        ["", "", "", ""],
        ["DECISION BUCKET", "Count", "Current Tickers", "Action"],
        ["Strong Research Candidate", '=COUNTIF(\'Stocks & Valuation\'!H2:H200,"Strong Research Candidate")', strong, "Deep-dive earnings"],
        ["Attractive Valuation", '=COUNTIF(\'Stocks & Valuation\'!H2:H200,"Attractive Valuation")', attr, "Check moat vs risk"],
        ["Watchlist", '=COUNTIF(\'Stocks & Valuation\'!H2:H200,"Watchlist")', "See Stocks & Valuation tab", "Wait for pullback"],
        ["Wait / Overvalued", '=COUNTIF(\'Stocks & Valuation\'!H2:H200,"Wait for Consolidation")+COUNTIF(\'Stocks & Valuation\'!H2:H200,"Overvalued")', overval, "Do not chase"],
        ["High Risk", '=COUNTIF(\'Stocks & Valuation\'!H2:H200,"High Risk")', risky, "Audit debt / FCF"],
        ["Avoid / Insufficient Data", '=COUNTIF(\'Stocks & Valuation\'!H2:H200,"Avoid / Insufficient Data")', "Missing inputs", "Verify filings"],
        ["Total Evaluated", "=SUM(B8:B13)", '=IF(B14=C5,"OK","CHECK")', ""],
        ["", "", "", ""],
        ["TOP THEMES (COUNT)", "Videos", "Key Takeaway", "Jump"],
        ["Valuation & PE", '=COUNTIF(\'Video Library\'!B2:B500,"*Valuation*")+COUNTIF(\'Video Library\'!B2:B500,"*PE*")', "Use Forward PE vs Hist PE, ROCE & cash-flow quality.", "See Principles"],
        ["Market Cycles & Crashes", '=COUNTIF(\'Video Library\'!B2:B500,"*Cycle*")+COUNTIF(\'Video Library\'!B2:B500,"*Crash*")+COUNTIF(\'Video Library\'!B2:B500,"*Correction*")', "Keep 20-25% cash buffer; deploy on dips.", "See Principles"],
        ["INR vs USD & FX", '=COUNTIF(\'Video Library\'!B2:B500,"*INR*")+COUNTIF(\'Video Library\'!B2:B500,"*Currency*")', "Convert India & US returns to same currency first.", "See FX Calc"],
        ["ETFs & Global", '=COUNTIF(\'Video Library\'!B2:B500,"*ETF*")+COUNTIF(\'Video Library\'!B2:B500,"*Global*")', "Balance QQQ/S&P USD core with Nifty dips.", "See Swing & ETFs"],
        ["Inflation & Real Returns", '=COUNTIF(\'Video Library\'!B2:B500,"*Inflation*")+COUNTIF(\'Video Library\'!B2:B500,"*Real*")', "8-10% lifestyle inflation erodes FD & 10% CAGR.", "See FX Calc"],
        ["Swing Trading", '=COUNTIF(\'Video Library\'!B2:B500,"*Swing*")+COUNTIF(\'Video Library\'!B2:B500,"*Rotation*")', "Index/blue-chip support entries with R:R >= 1.8.", "See Swing & ETFs"],
        ["", "", "", ""],
        ["BENCHMARKS (yfinance)", "CMP", "Note", "Disclaimer"],
        ["Nifty 50", _fmt_num(snapshot.get("benchmarks", {}).get("India", {}).get("cmp")), "Indian benchmark", "Educational only"],
        ["S&P 500", _fmt_num(snapshot.get("benchmarks", {}).get("US", {}).get("cmp")), "US benchmark", "Not SEBI advice"],
        ["Nasdaq 100", _fmt_num(snapshot.get("benchmarks", {}).get("Nasdaq100", {}).get("cmp")), "US tech / AI", "Verify live data"],
    ]


def build_all_tab_data(state: dict[str, Any]) -> dict[str, list[list[Any]]]:
    return {
        "Investment Dashboard": build_dashboard_rows(state),
        "Principles & Insights": build_principles_and_insights_rows(
            state.get("principles", []),
            state.get("market_insights", []),
        ),
        "Stocks & Valuation": build_stocks_and_valuation_rows(state.get("market_snapshot", {})),
        "Swing & ETFs": build_swing_and_etfs_rows(state.get("market_snapshot", {})),
        "FX & Inflation Calc": build_calculator_rows(state.get("market_snapshot", {})),
        "Video Library": build_video_library_rows(state.get("videos", [])),
    }


def push_all_tabs(spreadsheet_id: str, state: dict[str, Any]) -> None:
    """Push all 6 compact tabs via gspread using GOOGLE_CREDENTIALS_JSON env var."""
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
        ws = existing[tab_name] if tab_name in existing else sh.add_worksheet(tab_name, rows=max(len(padded) + 20, 60), cols=max(ncols, 10))
        ws.clear()
        ws.update(range_name="A1", values=padded, value_input_option="USER_ENTERED")
        log.info("Updated tab '%s' (%d rows x %d cols)", tab_name, len(padded), ncols)
