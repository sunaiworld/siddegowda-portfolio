"""
evening_market_builder.py - Builds the Daily Indian Stock Market Closing Report
for Telegram delivery at 6:30 PM IST on NSE trading days.

Strictly factual, data-verified, and concise:
  - Uses verified trading_date closing data (never stale prices).
  - Covers Market Snapshot, Large/Mid/Small Cap, Sector Performance,
    complete 20-ETF Watchlist grouped by category, 5-8 Important Company News
    items with source links, Overall Market View, and Tomorrow's Watchlist.
  - Targets a single compact Telegram HTML message (< 4000 chars) while
    never breaking HTML tags if chunked.
"""
import html
import logging
from datetime import date, datetime, timedelta, timezone

from evening_etf_config import SECTOR_INDICES, SNAPSHOT_INDICES
from evening_market_data import (
    TradingSessionInfo,
    compute_segment_movers,
    detect_trading_session,
    fetch_bhavcopy,
    fetch_cap_constituents,
    fetch_etf_watchlist,
    fetch_global_benchmarks,
    fetch_index_closes,
    get_nse_session,
)
from evening_news_engine import (
    enrich_movers_with_reasons,
    extract_sector_reasons,
    fetch_financial_rss_news,
    fetch_nse_corporate_announcements,
    fetch_tomorrows_watchlist,
    select_important_company_news,
)

log = logging.getLogger("evening_report")

IST = timezone(timedelta(hours=5, minutes=30))


def esc(val) -> str:
    return html.escape("" if val is None else str(val))


def _fmt_pct(pct) -> str:
    if pct is None:
        return "N/A"
    return f"{pct:+.2f}%"


def _fmt_num(val) -> str:
    if val is None:
        return "N/A"
    return f"{val:,.2f}"


def _etf_icon(direction: str) -> str:
    if direction == "up":
        return "🟢"
    if direction == "down":
        return "🔴"
    return "⚪"


def _impact_tag(impact: str) -> str:
    if impact == "Positive":
        return "🟢 Positive"
    if impact == "Negative":
        return "🔴 Negative"
    return "⚪ Neutral"


def collect_market_report_data(
    target_date: date | None = None,
    allow_latest_session: bool = False,
) -> tuple[TradingSessionInfo, dict | None]:
    """
    Fetches and validates all market, ETF, constituent, and news data.
    Returns (session_info, payload_dict_or_None).
    """
    session = get_nse_session()
    sess_info = detect_trading_session(
        target_date=target_date,
        session=session,
        allow_latest_session=allow_latest_session,
    )
    if sess_info.trading_date is None:
        return sess_info, None

    td = sess_info.trading_date
    log.info(f"[builder] Collecting closing report data for trading date: {td}")

    index_closes = fetch_index_closes(td, session=session)
    if not index_closes:
        raise RuntimeError(f"Failed to fetch any NSE index closing data for {td}")

    # Verify Nifty 50 presence as a core sanity check
    nifty_info = index_closes.get("nifty 50")
    if not nifty_info or nifty_info.get("close") is None:
        raise RuntimeError(f"Core benchmark Nifty 50 missing for {td}; aborting report")

    bhavcopy = fetch_bhavcopy(td, session=session)
    global_data = fetch_global_benchmarks(td)
    etf_groups = fetch_etf_watchlist(td, bhavcopy, index_closes, global_data, session=session)

    constituents = fetch_cap_constituents(session=session)
    movers_by_seg = compute_segment_movers(td, constituents, bhavcopy)

    announcements = fetch_nse_corporate_announcements(td, constituents, session=session)
    rss_items = fetch_financial_rss_news(td)

    enrich_movers_with_reasons(movers_by_seg, announcements, rss_items, td)
    company_news = select_important_company_news(
        announcements, rss_items, bhavcopy, constituents, max_items=7
    )

    # Sector performance ranking
    sector_perf = []
    for sec in SECTOR_INDICES:
        info = index_closes.get(sec["nse_name"].lower())
        if info and info.get("pct") is not None:
            sector_perf.append({
                "label": sec["label"],
                "nse_name": sec["nse_name"],
                "close": info["close"],
                "pct": info["pct"],
                "keywords": sec["keywords"],
            })
    sector_perf.sort(key=lambda x: x["pct"], reverse=True)
    sector_reasons = extract_sector_reasons(sector_perf, rss_items)

    watchlist = fetch_tomorrows_watchlist(
        td, sess_info.holidays, rss_items, constituents, session=session
    )

    payload = {
        "trading_date": td,
        "index_closes": index_closes,
        "global_data": global_data,
        "etf_groups": etf_groups,
        "movers_by_seg": movers_by_seg,
        "sector_perf": sector_perf,
        "sector_reasons": sector_reasons,
        "company_news": company_news,
        "watchlist": watchlist,
        "bhavcopy_available": bool(bhavcopy),
    }
    return sess_info, payload


def _format_segment_line(title: str, idx_info: dict | None, seg_movers: dict, max_movers: int = 2) -> str:
    pct = idx_info.get("pct") if idx_info else None
    if pct is None:
        tone = "Data unavailable"
    elif pct >= 0.75:
        tone = f"Broad strength ({pct:+.2f}%)"
    elif pct > 0.15:
        tone = f"Mildly positive ({pct:+.2f}%)"
    elif pct <= -0.75:
        tone = f"Broad selling ({pct:+.2f}%)"
    elif pct < -0.15:
        tone = f"Mildly weak ({pct:+.2f}%)"
    else:
        tone = f"Flat/mixed ({pct:+.2f}%)"

    adv = seg_movers.get("advances", 0)
    dec = seg_movers.get("declines", 0)
    breadth = f" · {adv}A/{dec}D" if (adv + dec) > 0 else ""

    lines = [f"• <b>{esc(title)}:</b> {esc(tone)}{breadth}"]

    gainers = (seg_movers.get("gainers") or [])[:max_movers]
    losers = (seg_movers.get("losers") or [])[:max_movers]
    parts = []
    if gainers:
        g_strs = []
        for g in gainers:
            rsn = f" ({esc(g['reason'])})" if g.get("reason") else ""
            g_strs.append(f"<b>{esc(g['symbol'])}</b> {g['pct']:+.1f}%{rsn}")
        parts.append("▲ " + "; ".join(g_strs))
    if losers:
        l_strs = []
        for l_item in losers:
            rsn = f" ({esc(l_item['reason'])})" if l_item.get("reason") else ""
            l_strs.append(f"<b>{esc(l_item['symbol'])}</b> {l_item['pct']:+.1f}%{rsn}")
        parts.append("▼ " + "; ".join(l_strs))
    if parts:
        lines.append("  " + " | ".join(parts))
    return "\n".join(lines)


def _build_overall_view(payload: dict) -> list[str]:
    idx = payload["index_closes"]
    n50 = (idx.get("nifty 50") or {}).get("pct")
    m150 = (idx.get("nifty midcap 150") or {}).get("pct")
    s250 = (idx.get("nifty smallcap 250") or {}).get("pct")
    sector_perf = payload["sector_perf"]
    etf_groups = payload["etf_groups"]
    watchlist = payload["watchlist"]

    # 1. Market tone
    if n50 is None:
        tone_line = "Benchmark direction could not be fully confirmed from closing feeds."
    elif n50 >= 0.4 and (m150 is None or m150 >= 0) and (s250 is None or s250 >= 0):
        tone_line = f"Market closed <b>bullish</b> (Nifty 50 {n50:+.2f}%) with broad buying participation."
    elif n50 <= -0.4 and (m150 is None or m150 <= 0) and (s250 is None or s250 <= 0):
        tone_line = f"Market closed <b>bearish</b> (Nifty 50 {n50:+.2f}%) under broad selling pressure."
    else:
        bias = "bearish-to-mixed" if (n50 or 0) < 0 else "mixed-to-positive"
        tone_line = f"Session was <b>{bias}</b>: Nifty 50 closed {n50:+.2f}% with divergent breadth across market caps."

    # 2. Sectors & Cap comparison
    strong_secs = [s["label"] for s in sector_perf[:2] if s["pct"] > 0]
    weak_secs = [s["label"] for s in reversed(sector_perf[-3:]) if s["pct"] < 0]
    sec_bits = []
    if strong_secs:
        sec_bits.append(f"{', '.join(strong_secs)} showed resilience")
    else:
        top_s = sector_perf[0]["label"] if sector_perf else "Defensives"
        sec_bits.append(f"{top_s} held up relatively best")
    if weak_secs:
        sec_bits.append(f"{', '.join(weak_secs[:2])} faced pressure")

    cap_comp = ""
    if n50 is not None and m150 is not None and s250 is not None:
        if m150 > n50 and s250 > n50:
            cap_comp = f"Mid ({m150:+.2f}%) &amp; Small Caps ({s250:+.2f}%) outperformed Large Caps ({n50:+.2f}%)."
        elif m150 < n50 and s250 < n50:
            cap_comp = f"Mid ({m150:+.2f}%) &amp; Small Caps ({s250:+.2f}%) underperformed Large Caps ({n50:+.2f}%)."
        else:
            out_lbl = "Small Caps" if s250 > n50 else "Mid Caps"
            out_val = s250 if s250 > n50 else m150
            cap_comp = f"Broader market was split: {out_lbl} ({out_val:+.2f}%) outperformed Nifty 50 ({n50:+.2f}%)."

    # 3. ETF watchlist summary
    all_etfs = [item for grp in etf_groups for item in grp["items"] if item["available"]]
    up_cnt = sum(1 for x in all_etfs if x["direction"] == "up")
    dn_cnt = sum(1 for x in all_etfs if x["direction"] == "down")
    etf_sorted = sorted([x for x in all_etfs if x["pct"] is not None], key=lambda x: x["pct"], reverse=True)
    lead = f"led by {etf_sorted[0]['symbol']} ({etf_sorted[0]['pct']:+.2f}%)" if etf_sorted else ""
    lag = f", while {etf_sorted[-1]['symbol']} ({etf_sorted[-1]['pct']:+.2f}%) lagged" if len(etf_sorted) >= 2 and etf_sorted[-1]["pct"] < 0 else ""
    etf_line = f"ETF watchlist: {up_cnt}/{len(all_etfs)} traded ETFs gained ({dn_cnt} declined), {lead}{lag}.".strip()

    # 4. Next session focus
    if watchlist:
        next_line = f"Tomorrow's focus: {esc(watchlist[0]['label'])} along with global overnight cues &amp; FII/DII flows."
    else:
        next_line = "Tomorrow's focus: overnight US tech/index cues, USD/INR movement, and institutional flows."

    lines = [tone_line]
    if sec_bits:
        lines.append("; ".join(sec_bits) + ".")
    if cap_comp:
        lines.append(cap_comp)
    lines.append(etf_line)
    lines.append(next_line)
    return lines


def format_closing_report(payload: dict, max_news_items: int = 6, compact: bool = False) -> str:
    """Formats the payload into the exact 7-section Telegram HTML message."""
    td = payload["trading_date"]
    idx = payload["index_closes"]
    movers = payload["movers_by_seg"]
    sector_perf = payload["sector_perf"]
    sector_reasons = payload["sector_reasons"]
    etf_groups = payload["etf_groups"]
    news_items = payload["company_news"][:max_news_items]
    watchlist = payload["watchlist"][: (3 if compact else 5)]

    lines = [
        "📊 <b>INDIAN MARKET CLOSING REPORT</b>",
        f"Date: <b>{td.strftime('%d-%b-%Y')}</b>",
        "",
        "<b>1. MARKET SNAPSHOT</b>",
    ]
    for s in SNAPSHOT_INDICES:
        info = idx.get(s["nse_name"].lower())
        if info and info.get("close") is not None:
            pct_str = _fmt_pct(info.get("pct"))
            icon = "🟢" if (info.get("pct") or 0) > 0 else ("🔴" if (info.get("pct") or 0) < 0 else "⚪")
            lines.append(f"{icon} {esc(s['label'])}: <b>{_fmt_num(info['close'])}</b> ({pct_str})")
        else:
            lines.append(f"⚪ {esc(s['label'])}: N/A")

    lines.extend(["", "<b>2. LARGE / MID / SMALL CAP</b>"])
    max_m = 1 if compact else 2
    lines.append(_format_segment_line("Large Cap (Nifty 50)", idx.get("nifty 50"), movers.get("large", {}), max_movers=max_m))
    lines.append(_format_segment_line("Mid Cap (Midcap 150)", idx.get("nifty midcap 150"), movers.get("mid", {}), max_movers=max_m))
    lines.append(_format_segment_line("Small Cap (Smallcap 250)", idx.get("nifty smallcap 250"), movers.get("small", {}), max_movers=max_m))

    lines.extend(["", "<b>3. SECTOR PERFORMANCE</b>"])
    if sector_perf:
        strong = [s for s in sector_perf if s["pct"] > 0][:3]
        if not strong:
            strong = sector_perf[:2]
        weak = [s for s in reversed(sector_perf) if s["pct"] < 0][:3]
        strong_str = ", ".join(f"{esc(s['label'])} ({s['pct']:+.2f}%)" for s in strong)
        weak_str = ", ".join(f"{esc(s['label'])} ({s['pct']:+.2f}%)" for s in weak) if weak else "None"
        lines.append(f"• <b>Strongest:</b> {strong_str}")
        lines.append(f"• <b>Weakest:</b> {weak_str}")
        driver_bits = []
        for s in (strong[:1] + weak[:2]):
            rsn = sector_reasons.get(s["label"])
            if rsn:
                driver_bits.append(f"{esc(s['label'])}: {esc(rsn)}")
        if driver_bits:
            lines.append(f"• <b>Key Drivers:</b> {' | '.join(driver_bits[:2])}")
    else:
        lines.append("• Sectoral index data unavailable.")

    lines.extend(["", "<b>4. MY ETF WATCHLIST</b>"])
    for grp in etf_groups:
        lines.append(f"<i>{esc(grp['category'])}</i>")
        for item in grp["items"]:
            icon = _etf_icon(item["direction"])
            if item["available"]:
                pct_s = _fmt_pct(item["pct"])
                note_s = f" · {esc(item['note'])}" if item.get("note") else ""
                lines.append(f"{icon} <b>{esc(item['symbol'])}</b> ₹{item['close']:,.2f} ({pct_s}){note_s}")
            else:
                lines.append(f"{icon} <b>{esc(item['symbol'])}</b> N/A ({esc(item['note'])})")

    lines.extend(["", "<b>5. IMPORTANT COMPANY NEWS</b>"])
    if news_items:
        for n in news_items:
            sym_lbl = f" ({esc(n['symbol'])})" if n.get("symbol") and n["symbol"] != "-" else ""
            src_lbl = esc(n.get("source") or "Source")
            link = n.get("link") or ""
            src_html = f'<a href="{esc(link)}">{src_lbl}</a>' if link.startswith("http") else src_lbl
            imp = _impact_tag(n["impact"])
            what = n["what_happened"] if not compact else (n["what_happened"][:80].rsplit(" ", 1)[0] + "…" if len(n["what_happened"]) > 80 else n["what_happened"])
            why_txt = n["why_it_matters"]
            if compact and len(why_txt) > 55:
                why_txt = why_txt[:54].rsplit(" ", 1)[0] + "…"
            why = f" — <i>{esc(why_txt)}</i>"
            lines.append(f"• <b>{esc(n['company'])}{sym_lbl}</b> [{imp}]: {esc(what)}{why} ({src_html})")
    else:
        lines.append("• No major verified company filings or news headlines matched today.")

    lines.extend(["", "<b>6. OVERALL MARKET VIEW</b>"])
    lines.extend(_build_overall_view(payload))

    lines.extend(["", "<b>7. TOMORROW'S WATCHLIST</b>"])
    if watchlist:
        for w in watchlist:
            lines.append(f"• {esc(w['label'])}")
    else:
        lines.append("• Monitor global overnight cues, FII/DII flows, and pre-open NSE announcements.")

    return "\n".join(lines)


def build_closing_report(
    target_date: date | None = None,
    allow_latest_session: bool = False,
) -> tuple[TradingSessionInfo, str | None]:
    """
    End-to-end builder. Returns (session_info, formatted_html_message_or_None).
    Automatically picks compact mode if needed to stay near Telegram's 4096-char
    single-message threshold without dropping ETF benchmarks or news links.
    """
    sess_info, payload = collect_market_report_data(
        target_date=target_date,
        allow_latest_session=allow_latest_session,
    )
    if payload is None:
        return sess_info, None

    msg = format_closing_report(payload, max_news_items=6, compact=False)
    if len(msg) > 4000:
        log.info(f"[builder] Full report is {len(msg)} chars; trying 5 news items")
        msg = format_closing_report(payload, max_news_items=5, compact=False)
    if len(msg) > 4000:
        log.info(f"[builder] Report is {len(msg)} chars; switching to compact mode for tighter fit")
        msg = format_closing_report(payload, max_news_items=5, compact=True)

    log.info(f"[builder] Final report length: {len(msg)} chars")
    return sess_info, msg
