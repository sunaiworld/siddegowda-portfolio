"""
Independent Telegram Notification Formatter for Stock Discovery.
Highlights Market Regime + Top 3-5 Swing & Long-Term Research Candidates + Risk Alerts.
"""

import html
import logging

import telegram_alerts

log = logging.getLogger("stock_discovery")


def build_discovery_telegram_message(trading_date, regime_info, swing_results, lt_results, improving, events_high, top_n=5):
    esc = html.escape
    reg = regime_info.get("regime", "N/A")
    n50 = regime_info.get("nifty50_cmp", "N/A")
    p50 = regime_info.get("pct_above_50dma", "N/A")
    p200 = regime_info.get("pct_above_200dma", "N/A")
    ad = regime_info.get("ad_ratio", "N/A")

    msg = f"🔭 <b>NSE 500 STOCK DISCOVERY ({esc(str(trading_date))})</b>\n"
    msg += f"<b>Regime:</b> {esc(str(reg))} | Nifty 50: {esc(str(n50))}\n"
    msg += f"<b>Breadth:</b> A/D {esc(str(ad))} | &gt;50EMA: {esc(str(p50))}% | &gt;200DMA: {esc(str(p200))}%\n"
    msg += f"<i>{esc(regime_info.get('swing_guidance', ''))}</i>\n"
    msg += "━━━━━━━━━━━━━━━━━━━━\n\n"

    top_sec = [s for s in (regime_info.get("sector_ranking") or []) if s.get("ret_1m") is not None][:3]
    if top_sec:
        sec_txt = ", ".join(f"{esc(s['sector_index'])} ({s['ret_1m']:+.1f}%)" for s in top_sec)
        msg += f"<b>🏭 Top Sectors (1M):</b> {sec_txt}\n\n"

    sw_picks = [
        r for r in (swing_results or [])
        if r["classification"] in ("Potential Entry", "Early Opportunity", "Watch for Breakout", "Recovery Watch")
        and r.get("chasing_risk") != "High"
    ][:top_n]
    msg += f"<b>⚡ DAILY SWING PRIORITY ({len(sw_picks)})</b>\n"
    if sw_picks:
        for i, r in enumerate(sw_picks, start=1):
            deliv = f" | Deliv {r['deliv_pct']:.0f}%" if r.get("deliv_pct") is not None else ""
            msg += (
                f"  {i}. <b>{esc(r['symbol'])}</b> (Opp {r['swing_score']:.0f} | Mom {r.get('momentum_score', 'N/A')} | ET {r.get('entry_timing_score', 'N/A')} | RS {esc(str(r.get('rs_trend','Stable')))})\n"
                f"     {esc(r['classification'])} | CMP ₹{r['cmp']} | Entry {esc(str(r.get('entry_zone','WAIT')))} | SL ₹{r.get('stop_loss')} | R:R {r.get('rr_ratio')}{deliv}\n"
                f"     <i>{esc(str(r.get('action_reason','')))}</i>\n"
            )
    else:
        msg += "  <i>No low-chasing swing entries today.</i>\n"
    msg += "\n"

    lt_picks = [
        r for r in (lt_results or [])
        if (r.get("longterm_score") or 0) >= 65.0
        and r.get("classification") in ("Strong + Attractive", "Strong + Fair", "Improving")
    ][:top_n]
    msg += f"<b>🏛️ DAILY LONG-TERM PRIORITY ({len(lt_picks)})</b>\n"
    if lt_picks:
        for i, r in enumerate(lt_picks, start=1):
            mos = f"{r['margin_of_safety_pct']:+.1f}% MoS" if r.get("margin_of_safety_pct") is not None else "N/A"
            msg += (
                f"  {i}. <b>{esc(r['symbol'])}</b> (LT {r['longterm_score_display']}/100 | {esc(r['classification'])})\n"
                f"     CMP ₹{r['cmp']} | {mos} | Entry: {esc(str(r.get('lt_entry','N/A')))} | Health: {esc(str(r.get('business_health','N/A')))}\n"
            )
    else:
        msg += "  <i>No 65+ long-term candidates in current cache.</i>\n"

    if improving:
        msg += "\n<b>📈 IMPROVING SCORES:</b> " + ", ".join(
            f"{esc(x['symbol'])} (+{x['delta']})" for x in improving[:5]
        ) + "\n"

    high_ev = [e for e in (events_high or []) if e.get("severity") == "HIGH"][:5]
    if high_ev:
        msg += "\n<b>⚠️ KEY RISK ALERTS</b>\n"
        for e in high_ev:
            msg += f"  • <b>{esc(e['symbol'])}</b> [{esc(e['status'])}] {esc(e['event_type'])}: {esc(e['summary'][:80])}\n"

    return msg


def send_discovery_alert(trading_date, regime_info, swing_results, lt_results, improving, events_high):
    msg = build_discovery_telegram_message(trading_date, regime_info, swing_results, lt_results, improving, events_high)
    return telegram_alerts.send_telegram(msg)
