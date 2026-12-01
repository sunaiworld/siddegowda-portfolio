"""
evening_news_engine.py - Multi-source Indian market & company news aggregator
for the Daily Indian Stock Market Closing Report.

Combines:
  1. Official NSE Corporate Announcements & Event Calendar
  2. Live Indian financial RSS feeds (Economic Times, Business Standard, Livemint,
     Google News India Business / Reuters / Moneycontrol)
  3. Targeted Google News RSS (reusing news_engine.sources.google_news_rss &
     news_engine.classifier) for explaining top Large/Mid/Small Cap movers.

Strict freshness & anti-noise rules:
  - Rejects articles outside the target trading session window (no stale/frozen feeds).
  - Filters out routine NSE filings (investor meets, newspaper ads, RTA address changes)
    and generic retail "stocks to buy tomorrow" listicles from company news.
  - Deduplicates stories across sources and report sections.
"""
import html as html_lib
import logging
import re
import urllib.parse
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

from config import NEWS_WORKERS
from evening_market_data import get_nse_session, next_nse_trading_day
from news_engine.classifier import BEARISH_KEYWORDS, BULLISH_KEYWORDS, CATEGORY_KEYWORDS
from news_engine.sources import google_news_rss

log = logging.getLogger("evening_report")

IST = timezone(timedelta(hours=5, minutes=30))

RSS_FEEDS = [
    ("Economic Times", "https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms"),
    ("Economic Times", "https://economictimes.indiatimes.com/markets/stocks/rssfeeds/2146842.cms"),
    ("Business Standard", "https://www.business-standard.com/rss/markets-106.rss"),
    ("Business Standard", "https://www.business-standard.com/rss/companies-101.rss"),
    ("Livemint", "https://www.livemint.com/rss/markets"),
    ("Livemint", "https://www.livemint.com/rss/companies"),
    ("Google News", "https://news.google.com/rss/headlines/section/topic/BUSINESS?hl=en-IN&gl=IN&ceid=IN:en"),
    (
        "Google News",
        "https://news.google.com/rss/search?q=Nifty+OR+Sensex+OR+%22Indian+stock+market%22+when:1d&hl=en-IN&gl=IN&ceid=IN:en",
    ),
    (
        "Google News",
        "https://news.google.com/rss/search?q=(site:reuters.com+OR+site:moneycontrol.com)+India+stock+when:1d&hl=en-IN&gl=IN&ceid=IN:en",
    ),
]

NOISE_NSE_DESCS = {
    "Analysts/Institutional Investor Meet/Con. Call Updates",
    "Copy of Newspaper Publication",
    "Shareholders meeting",
    "ESOP/ESOS/ESPS",
    "Loss of Share Certificates",
    "Trading Window",
    "Clarification",
}

MATERIAL_NSE_DESCS = {
    "Awarding of order(s)/contract(s)": ("order_wins", "Positive", "Expands revenue visibility and order book."),
    "Acquisition": ("acquisitions", "Neutral", "Inorganic expansion / capital allocation event."),
    "Amalgamation/Merger": ("corporate_actions", "Neutral", "Corporate restructuring affecting business mix."),
    "Outcome of Board Meeting": ("corporate_actions", "Neutral", "Key board-approved corporate decision."),
    "Financial Result Updates": ("earnings", "Neutral", "Updates earnings trajectory and outlook."),
    "Monthly Business Updates": ("earnings", "Neutral", "Reflects latest operational volume/demand trends."),
    "Agreements": ("order_wins", "Positive", "Strategic/commercial agreement affecting operations."),
    "Change in Management": ("management", "Neutral", "Leadership transition affecting strategic execution."),
    "Change in Director(s)": ("management", "Neutral", "Board/leadership governance change."),
    "Appointment": ("management", "Neutral", "Key executive or board appointment."),
    "Action(s) taken or orders passed": ("regulatory", "Negative", "Regulatory/legal order with compliance impact."),
    "Pendency of Litigation(s)/dispute(s) or the outcome impacting the Company": ("regulatory", "Negative", "Legal/litigation development with potential financial impact."),
    "Credit Rating": ("credit_rating", "Neutral", "Affects borrowing cost and credit profile."),
    "Dividend": ("dividends", "Positive", "Shareholder capital return announcement."),
    "Buyback": ("corporate_actions", "Positive", "Capital return supporting EPS and share count."),
    "Press Release": ("general", "Neutral", "Official company operational update."),
}

LISTICLE_NOISE_PATTERNS = (
    "market trading guide",
    "stocks to buy",
    "stocks to watch",
    "stock picks for",
    "buy or sell",
    "target price",
    "stocks in news",
    "share price target",
    "multibagger",
    "breakout stocks",
    "top stocks to",
    "day trading guide",
    "hot stocks",
)

STOP_NAME_TOKENS = {
    "limited", "ltd", "india", "indian", "industries", "enterprise", "enterprises",
    "corp", "corporation", "company", "services", "holdings", "group",
    "the", "and", "of", "private", "public", "finance", "financial",
    "bank", "technologies", "technology", "solutions", "systems", "infra",
    "national", "central", "union", "general", "global", "modern", "prime",
    "standard", "united", "federal", "first", "supreme", "delta", "alpha",
    "star", "sun", "life", "care", "home", "city", "metro", "premier",
    "royal", "century", "capital", "credit", "power", "energy", "health",
    "express", "amber", "angel", "asian", "western", "eastern", "northern",
    "southern", "blue", "silver", "gold", "asset", "management",
}

CONGLOMERATE_PREFIXES = {
    "tata", "aditya", "birla", "reliance", "bajaj", "mahindra", "hdfc",
    "icici", "kotak", "adani", "godrej", "larsen", "bharti", "hero", "tvs",
}

MARKET_WRAP_PATTERNS = (
    "stock market highlights", "sensex drops", "sensex falls", "sensex rises",
    "nifty closes", "why stock market is", "taking stock", "market wrap",
    "closing bell", "us stocks", "wall street", "in focus on wednesday",
    "in focus on thursday", "in focus on friday", "in focus on monday", "in focus on tuesday",
)

NON_INDIA_NOISE_PATTERNS = (
    "donald trump", "trump", "bitcoin", "nvidia", "spacex", "wall street",
    "us job", "nasdaq", "s&p 500", "amazon offers", "golden dome",
)


def _clean_text(text: str) -> str:
    s = html_lib.unescape(text or "")
    s = re.sub(r"<[^>]+>", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _parse_pub_ist(pub_str: str) -> datetime | None:
    if not pub_str:
        return None
    try:
        dt = parsedate_to_datetime(pub_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(IST)
    except Exception:
        return None


def _short_company_key(name: str) -> str:
    tokens = re.findall(r"[a-z0-9]+", (name or "").lower())
    kept = [t for t in tokens if t not in STOP_NAME_TOKENS]
    if not kept:
        kept = tokens[:2]
    return " ".join(kept[:3])


def _title_tokens(title: str) -> set[str]:
    words = set(re.findall(r"[a-z0-9]{3,}", (title or "").lower()))
    return words - {"the", "and", "for", "with", "from", "that", "this", "after", "amid", "says", "india", "indian", "stock", "stocks", "shares", "share"}


def _is_duplicate_title(title: str, seen_token_sets: list[set[str]]) -> bool:
    toks = _title_tokens(title)
    if not toks:
        return False
    for prev in seen_token_sets:
        inter = len(toks & prev)
        union = len(toks | prev)
        if union > 0 and (inter / min(len(toks), len(prev)) >= 0.45 or inter / union >= 0.38):
            return True
    return False


def _infer_impact(text: str, price_pct: float | None = None, default: str = "Neutral") -> str:
    low = (text or "").lower()
    b = sum(1 for kw in BULLISH_KEYWORDS if kw in low)
    b += sum(1 for kw in ("surges", "jumps", "rallies", "wins", "bags", "approval", "acquisition", "buyback", "expands", "inject", "raises", "soars", "up ") if kw in low)
    r = sum(1 for kw in BEARISH_KEYWORDS if kw in low)
    r += sum(1 for kw in ("scraps", "falls", "drops", "slips", "slumps", "cuts", "loss", "penalty", "fine", "settles", "violation", "probe", "fraud", "recall", "crash") if kw in low)
    if b > r:
        return "Positive"
    if r > b:
        return "Negative"
    if price_pct is not None:
        if price_pct >= 2.0:
            return "Positive"
        if price_pct <= -2.0:
            return "Negative"
    return default


def _infer_why_it_matters(category: str, text: str) -> str:
    low = (text or "").lower()
    if category == "earnings" or any(k in low for k in ("q1", "q2", "q3", "q4", "profit", "revenue", "ebitda", "auto sales", "monthly business")):
        return "Signals operating momentum and near-term earnings trajectory."
    if category == "order_wins" or any(k in low for k in ("order", "contract", "agreement", "l1")):
        return "Enhances revenue visibility and future execution pipeline."
    if category in ("acquisitions", "corporate_actions") or any(k in low for k in ("acquir", "merger", "amalgamation", "demerger", "buyback", "stake", "fundrais", "block deal")):
        return "Alters capital structure, ownership, or strategic business footprint."
    if category == "regulatory" or any(k in low for k in ("sebi", "rbi", "penalty", "fine", "litigation", "settlement", "nclt")):
        return "Carries regulatory, compliance, or legal overhang/resolution impact."
    if category == "management" or any(k in low for k in ("ceo", "managing director", "chairman", "director", "resign", "appoint")):
        return "Leadership transition that can influence governance and execution."
    if "scraps" in low or "cancel" in low or "asset sale" in low:
        return "Reshapes deleveraging/capital-allocation plans for the business."
    return "Material corporate development tracked by institutional investors."


# ══════════════════════════════════════════════════════════════════════════════
# 1. NSE CORPORATE ANNOUNCEMENTS
# ══════════════════════════════════════════════════════════════════════════════

def fetch_nse_corporate_announcements(trading_date: date, constituents: dict, session=None) -> list[dict]:
    """
    Fetches official NSE corporate announcements for `trading_date`, filtered to
    Nifty 50 / Midcap 150 / Smallcap 250 companies and material filing categories.
    """
    session = session or get_nse_session()
    dt_str = trading_date.strftime("%d-%m-%Y")
    url = f"https://www.nseindia.com/api/corporate-announcements?index=equities&from_date={dt_str}&to_date={dt_str}"
    out = []
    try:
        r = session.get(url, timeout=15)
        if r.status_code != 200:
            log.warning(f"[news] NSE corporate announcements HTTP {r.status_code}")
            return out
        raw = r.json()
        sym_to_cap = constituents.get("sym_to_cap", {})
        for item in raw:
            sym = (item.get("symbol") or "").strip().upper()
            desc = (item.get("desc") or "").strip()
            if not sym or sym not in sym_to_cap:
                continue
            if desc in NOISE_NSE_DESCS:
                continue
            text = _clean_text(item.get("attchmntText") or "")
            low = text.lower()
            # Filter out routine low-materiality filings under "General Updates" / "Updates"
            if desc in ("General Updates", "Updates"):
                if any(noise in low for noise in (
                    "esg rating", "investor conference", "investor presentation",
                    "registrar and share transfer", "corporate office address",
                    "investor relations agency", "transcript", "audio recording",
                    "press release" if False else "newspaper",
                )):
                    continue
                if not any(kw in low for kw in (
                    "acqui", "order", "contract", "merger", "amalgamation", "buyback",
                    "dividend", "result", "approval", "agreement", "expansion",
                    "commission", "plant", "rbi", "sebi", "penalty", "rating",
                    "resign", "appoint", "stake", "joint venture", "capex",
                )):
                    continue
            if desc == "Appointment" and ("investor relations" in low or "company secretary" in low):
                continue

            cat, default_impact, why = MATERIAL_NSE_DESCS.get(
                desc, ("general", "Neutral", "Material exchange disclosure under SEBI LODR.")
            )
            company = _clean_text(item.get("sm_name") or constituents.get("sym_to_name", {}).get(sym, sym))
            att_file = (item.get("attchmntFile") or "").strip()
            link = att_file if att_file.startswith("http") else f"https://www.nseindia.com/companies-listing/corporate-filings-announcements?symbol={urllib.parse.quote(sym)}"

            # Clean boilerplate prefix
            summary = re.sub(rf"^{re.escape(sym)}\s*:\s*", "", text, flags=re.IGNORECASE)
            summary = re.sub(
                r"^.*?has informed the Exchange (?:about|regarding)\s*",
                "",
                summary,
                flags=re.IGNORECASE,
            ).strip(" .'-")
            summary = re.sub(
                r"^(?:a\s+)?press\s+release\s+dated\s+[A-Za-z0-9,\s]+\s+titled\s*['\"]?",
                "",
                summary,
                flags=re.IGNORECASE,
            ).strip(" .'\"-")
            is_boilerplate = bool(
                re.match(r"^(?:pursuant to|in terms of|please refer|with reference to|intimation under reg|outcome of board meeting)", summary, re.IGNORECASE)
                or (
                    desc in ("Monthly Business Updates", "Press Release")
                    and not re.search(r"\d+%|\bunits\b|\bcrore\b|\bsurge\b|\bslip\b|\border\b", summary, re.IGNORECASE)
                )
            )
            if not summary:
                summary = desc

            cap_tier = sym_to_cap[sym]
            cap_weight = {"Large": 3, "Mid": 2, "Small": 1}.get(cap_tier, 0)
            cat_weight = 3 if cat in ("earnings", "order_wins", "acquisitions", "corporate_actions", "regulatory") else 1

            out.append({
                "symbol": sym,
                "company": company,
                "cap_tier": cap_tier,
                "desc": desc,
                "category": cat,
                "what_happened": summary[:160],
                "why_it_matters": why,
                "impact": _infer_impact(f"{desc} {summary}", default=default_impact),
                "source": "NSE Filing",
                "link": link,
                "is_boilerplate": is_boilerplate,
                "priority": cap_weight * 2 + cat_weight - (3 if is_boilerplate else 0),
            })
        out.sort(key=lambda x: x["priority"], reverse=True)
        log.info(f"[news] Filtered {len(out)} material NSE announcements for Nifty 500 universe")
    except Exception as e:
        log.warning(f"[news] NSE corporate announcements failed: {e}")
    return out


# ══════════════════════════════════════════════════════════════════════════════
# 2. LIVE FINANCIAL RSS FEEDS (SAME-DAY STRICT FILTER)
# ══════════════════════════════════════════════════════════════════════════════

def _fetch_single_rss(source_label: str, url: str, min_dt: datetime, max_dt: datetime, timeout=10) -> list[dict]:
    items = []
    try:
        sess = get_nse_session()
        r = sess.get(url, timeout=timeout)
        r.raise_for_status()
        root = ET.fromstring(r.content)
        for el in root.findall(".//item"):
            raw_title = _clean_text(el.findtext("title") or "")
            if not raw_title:
                continue
            pub_str = (el.findtext("pubDate") or "").strip()
            pub_dt = _parse_pub_ist(pub_str)
            if pub_dt is None or pub_dt < min_dt or pub_dt > max_dt:
                continue
            link = (el.findtext("link") or "").strip()
            src_el = el.find("source")
            outlet = _clean_text(src_el.text) if (src_el is not None and src_el.text) else source_label
            # Strip trailing " - Outlet" added by Google News
            if outlet and raw_title.endswith(f" - {outlet}"):
                raw_title = raw_title[: -len(f" - {outlet}")].strip()
            items.append({
                "title": raw_title,
                "source": outlet or source_label,
                "published_ist": pub_dt,
                "link": link,
            })
    except Exception as e:
        log.warning(f"[news] RSS fetch failed ({source_label}): {e}")
    return items


def fetch_financial_rss_news(trading_date: date) -> list[dict]:
    """
    Fetches today's Indian market & company news across ET, Business Standard,
    Livemint, and Google News (including Reuters & Moneycontrol).
    Strictly rejects stale articles outside the trading_date window.
    """
    min_dt = datetime.combine(trading_date, datetime.min.time(), tzinfo=IST) - timedelta(hours=2)
    max_dt = datetime.combine(trading_date, datetime.max.time(), tzinfo=IST) + timedelta(hours=2)

    raw_items = []
    with ThreadPoolExecutor(max_workers=NEWS_WORKERS) as ex:
        futs = [ex.submit(_fetch_single_rss, lbl, url, min_dt, max_dt) for lbl, url in RSS_FEEDS]
        for fut in as_completed(futs):
            raw_items.extend(fut.result() or [])

    # Sort newest first, prefer established outlets over generic aggregators
    outlet_rank = {
        "Reuters": 5, "Business Standard": 4, "Economic Times": 4,
        "The Economic Times": 4, "Moneycontrol": 4, "Livemint": 3, "Mint": 3,
    }
    raw_items.sort(key=lambda x: (outlet_rank.get(x["source"], 1), x["published_ist"]), reverse=True)

    deduped = []
    seen_tokens = []
    for item in raw_items:
        if _is_duplicate_title(item["title"], seen_tokens):
            continue
        seen_tokens.append(_title_tokens(item["title"]))
        deduped.append(item)

    log.info(f"[news] Collected {len(deduped)} unique same-day RSS items for {trading_date}")
    return deduped


# ══════════════════════════════════════════════════════════════════════════════
# 3. MOVER REASON MATCHING & TARGETED SYMBOL NEWS
# ══════════════════════════════════════════════════════════════════════════════

def _matches_company(text_low: str, sym: str, company_name: str) -> bool:
    if re.search(rf"\b{re.escape(sym.lower())}\b", text_low):
        return True
    short_key = _short_company_key(company_name)
    tokens = [t for t in short_key.split() if len(t) >= 3]
    if len(tokens) >= 2:
        req = tokens if tokens[0] in CONGLOMERATE_PREFIXES else tokens[:2]
        if all(re.search(rf"\b{re.escape(t)}\b", text_low) for t in req):
            return True
    elif len(tokens) == 1 and len(tokens[0]) >= 7 and re.search(rf"\b{re.escape(tokens[0])}\b", text_low):
        return True
    return False


def _short_headline(title: str, max_len: int = 85) -> str:
    t = re.sub(r"\s*\|.*$", "", title).strip()
    if len(t) <= max_len:
        return t
    return t[: max_len - 1].rsplit(" ", 1)[0] + "…"


def enrich_movers_with_reasons(
    movers_by_seg: dict,
    announcements: list[dict],
    rss_items: list[dict],
    trading_date: date,
):
    """
    Matches top Large/Mid/Small Cap gainers & losers against general market RSS,
    informative NSE announcements, and targeted per-symbol Google News RSS.
    Mutates mover dicts in-place with `reason` and `reason_link`.
    """
    ann_by_sym = {}
    for a in announcements:
        if not a.get("is_boilerplate"):
            ann_by_sym.setdefault(a["symbol"], []).append(a)

    min_dt = datetime.combine(trading_date, datetime.min.time(), tzinfo=IST) - timedelta(hours=3)
    max_dt = datetime.combine(trading_date, datetime.max.time(), tzinfo=IST) + timedelta(hours=2)

    need_targeted = []
    for seg in ("large", "mid", "small"):
        seg_data = movers_by_seg.get(seg, {})
        candidates = (seg_data.get("gainers") or [])[:3] + (seg_data.get("losers") or [])[:3]
        for m in candidates:
            sym = m["symbol"]
            name = m["name"]
            # 1. Prefer concrete RSS headline first (cleaner than filing stubs)
            matched_rss = None
            for item in rss_items:
                low = item["title"].lower()
                if (
                    any(p in low for p in LISTICLE_NOISE_PATTERNS)
                    or any(p in low for p in NON_INDIA_NOISE_PATTERNS)
                    or any(p in low for p in MARKET_WRAP_PATTERNS)
                ):
                    continue
                if _matches_company(low, sym, name):
                    matched_rss = item
                    break
            if matched_rss:
                m["reason"] = _short_headline(matched_rss["title"], 75)
                m["reason_link"] = matched_rss["link"]
                continue
            # 2. Check informative NSE announcements
            if sym in ann_by_sym:
                top_ann = ann_by_sym[sym][0]
                m["reason"] = _short_headline(top_ann["what_happened"], 75)
                m["reason_link"] = top_ann["link"]
                continue
            need_targeted.append(m)

    # 3. Targeted Google News RSS for remaining top movers (capped for speed)
    def _lookup_mover(m):
        sym = m["symbol"]
        short_name = _short_company_key(m["name"]) or sym
        articles = google_news_rss.fetch(sym, short_name)
        for art in articles:
            pub_dt = _parse_pub_ist(art.get("published", ""))
            if pub_dt is None or pub_dt < min_dt or pub_dt > max_dt:
                continue
            title = _clean_text(art.get("title", ""))
            src = _clean_text(art.get("source", ""))
            if src and title.endswith(f" - {src}"):
                title = title[: -len(f" - {src}")].strip()
            low = title.lower()
            if any(p in low for p in LISTICLE_NOISE_PATTERNS) or any(p in low for p in MARKET_WRAP_PATTERNS):
                continue
            if _matches_company(low, sym, m["name"]):
                return m, _short_headline(title, 75), art.get("link", "")
        return m, None, None

    with ThreadPoolExecutor(max_workers=NEWS_WORKERS) as ex:
        futs = [ex.submit(_lookup_mover, m) for m in need_targeted[:12]]
        for fut in as_completed(futs):
            try:
                m, reason, link = fut.result()
                if reason:
                    m["reason"] = reason
                    m["reason_link"] = link
            except Exception as e:
                log.debug(f"[news] Targeted mover lookup failed: {e}")

    # Re-sort gainers/losers per segment so explained big movers surface cleanly
    for seg in ("large", "mid", "small"):
        seg_data = movers_by_seg.get(seg, {})
        for key in ("gainers", "losers"):
            arr = seg_data.get(key) or []
            arr.sort(key=lambda x: (1 if x.get("reason") else 0, abs(x["pct"])), reverse=True)


# ══════════════════════════════════════════════════════════════════════════════
# 4. IMPORTANT COMPANY NEWS (5-8 ITEMS)
# ══════════════════════════════════════════════════════════════════════════════

def _detect_company_from_title(title: str, sym_to_name: dict) -> tuple[str, str] | tuple[None, None]:
    low = title.lower()
    best_sym = None
    best_name = None
    best_len = 0
    for sym, cname in sym_to_name.items():
        short_key = _short_company_key(cname)
        if not short_key:
            continue
        tokens = [t for t in short_key.split() if len(t) >= 3]
        if len(tokens) >= 2:
            req = tokens if tokens[0] in CONGLOMERATE_PREFIXES else tokens[:2]
            phrase = " ".join(req)
            if len(phrase) >= 6 and all(re.search(rf"\b{re.escape(t)}\b", low) for t in req) and len(phrase) > best_len:
                best_sym, best_name, best_len = sym, cname, len(phrase)
        elif len(tokens) == 1 and len(tokens[0]) >= 7:
            if re.search(rf"\b{re.escape(tokens[0])}\b", low) and len(tokens[0]) > best_len:
                best_sym, best_name, best_len = sym, cname, len(tokens[0])
    return best_sym, best_name


def _extract_subject_fallback(title: str) -> str:
    m = re.match(
        r"^([A-Z][A-Za-z0-9&\.\-\s]{2,35}?)\s+(?:scraps|cuts|wins|bags|acquires|files|posts|reports|settles|appoints|approves|injects|plans|raises|launches|drops|surges|jumps|slumps|to )",
        title,
    )
    if m:
        subj = m.group(1).strip()
        if subj.split()[0].lower() in {"indian", "global", "market", "stock", "stocks", "equity", "foreign", "domestic", "why", "how"}:
            return ""
        return subj
    return ""


def select_important_company_news(
    announcements: list[dict],
    rss_items: list[dict],
    bhavcopy: dict,
    constituents: dict,
    max_items: int = 7,
) -> list[dict]:
    """
    Produces 5-8 high-signal company news items combining verified RSS stories
    and material NSE corporate announcements, deduplicated across companies/topics.
    """
    sym_to_name = constituents.get("sym_to_name", {})
    sym_to_cap = constituents.get("sym_to_cap", {})

    candidates = []
    # A. High-signal RSS company stories
    for item in rss_items:
        title = item["title"]
        low = title.lower()
        if any(p in low for p in LISTICLE_NOISE_PATTERNS) or any(p in low for p in NON_INDIA_NOISE_PATTERNS):
            continue
        # Skip generic market wrap headlines & tomorrow-preview headlines
        if any(p in low for p in (
            "stock market highlights", "sensex drops", "sensex falls", "sensex rises",
            "nifty closes", "why stock market is", "taking stock", "in focus on wednesday",
            "in focus on thursday", "in focus on friday", "in focus on monday", "in focus on tuesday",
            "market wrap", "closing bell", "us stocks", "wall street",
        )):
            continue

        # Check material category match
        matched_cat = None
        for cat, kws in CATEGORY_KEYWORDS.items():
            if any(kw in low for kw in kws):
                matched_cat = cat
                break
        extra_material = any(kw in low for kw in (
            "scraps", "asset sale", "stake", "inject", "funding", "listing",
            "auto sales", "block deal", "nclt", "settles", "sebi", "rbi", "merger",
            "acquisition", "order", "contract", "ceo", "buyback", "ipo",
        ))
        if not matched_cat and not extra_material:
            continue

        sym, cname = _detect_company_from_title(title, sym_to_name)
        if not cname:
            subj = _extract_subject_fallback(title)
            if not subj:
                continue
            cname = subj
            sym = "-"
        cap_tier = sym_to_cap.get(sym, "Market")
        cap_score = {"Large": 4, "Mid": 3, "Small": 2}.get(cap_tier, 1)
        price_pct = (bhavcopy.get(sym) or {}).get("pct") if sym and sym != "-" else None
        impact = _infer_impact(title, price_pct=price_pct)

        candidates.append({
            "symbol": sym or "-",
            "company": cname,
            "cap_tier": cap_tier,
            "what_happened": _short_headline(title, 125),
            "why_it_matters": _infer_why_it_matters(matched_cat or "general", title),
            "impact": impact,
            "source": item["source"],
            "link": item["link"],
            "score": cap_score * 3 + (2 if sym != "-" else 0) + (1 if matched_cat else 0),
        })

    # B. Material NSE Filings (especially orders, M&A, results, board outcomes)
    for ann in announcements:
        if ann.get("is_boilerplate"):
            continue
        if ann["category"] not in ("order_wins", "acquisitions", "corporate_actions", "earnings", "regulatory", "management", "dividends"):
            continue
        sym = ann["symbol"]
        price_pct = (bhavcopy.get(sym) or {}).get("pct")
        impact = _infer_impact(ann["what_happened"], price_pct=price_pct, default=ann["impact"])
        cap_score = {"Large": 4, "Mid": 3, "Small": 2}.get(ann["cap_tier"], 1)
        candidates.append({
            "symbol": sym,
            "company": ann["company"],
            "cap_tier": ann["cap_tier"],
            "what_happened": _short_headline(f"{ann['desc']}: {ann['what_happened']}", 125),
            "why_it_matters": ann["why_it_matters"],
            "impact": impact,
            "source": "NSE Filing",
            "link": ann["link"],
            "score": cap_score * 2 + (3 if ann["category"] in ("order_wins", "acquisitions", "earnings", "corporate_actions") else 1),
        })

    candidates.sort(key=lambda x: x["score"], reverse=True)

    selected = []
    seen_syms = set()
    seen_tokens = []
    for c in candidates:
        sym = c["symbol"]
        if sym != "-" and sym in seen_syms:
            continue
        if _is_duplicate_title(c["what_happened"], seen_tokens):
            continue
        if sym != "-":
            seen_syms.add(sym)
        seen_tokens.append(_title_tokens(c["what_happened"]))
        selected.append(c)
        if len(selected) >= max_items:
            break

    return selected


# ══════════════════════════════════════════════════════════════════════════════
# 5. SECTOR REASONS & TOMORROW'S WATCHLIST
# ══════════════════════════════════════════════════════════════════════════════

def extract_sector_reasons(sector_list: list[dict], rss_items: list[dict]) -> dict:
    """Maps sector label -> concise verified driver headline if available."""
    reasons = {}
    for sec in sector_list:
        lbl = sec["label"]
        kws = sec.get("keywords", ())
        for item in rss_items:
            low = item["title"].lower()
            if any(p in low for p in LISTICLE_NOISE_PATTERNS) or any(p in low for p in NON_INDIA_NOISE_PATTERNS):
                continue
            if any(re.search(rf"\b{re.escape(kw.strip())}\b", low) for kw in kws):
                reasons[lbl] = _short_headline(item["title"], 75)
                break
    return reasons


def fetch_tomorrows_watchlist(
    trading_date: date,
    holidays: dict,
    rss_items: list[dict],
    constituents: dict,
    session=None,
) -> list[dict]:
    """
    Collects upcoming events for the next NSE trading day from NSE's event-calendar
    plus forward-looking catalysts from today's RSS (block deals, policy, macro).
    """
    session = session or get_nse_session()
    next_td = next_nse_trading_day(trading_date, holidays)
    sym_to_cap = constituents.get("sym_to_cap", {})
    items = []
    seen_syms = set()

    # 1. NSE Event Calendar for next trading day
    from_str = next_td.strftime("%d-%m-%Y")
    url = f"https://www.nseindia.com/api/event-calendar?index=equities&from_date={from_str}&to_date={from_str}"
    try:
        r = session.get(url, timeout=12)
        if r.status_code == 200:
            events = r.json()
            # Rank Nifty 500 events and high-signal purposes first
            scored = []
            for ev in events:
                sym = (ev.get("symbol") or "").strip().upper()
                purpose = (ev.get("purpose") or "").strip()
                if not sym or not purpose:
                    continue
                if "rescheduled" in purpose.lower() or "cancelled" in (ev.get("bm_desc") or "").lower():
                    continue
                in_univ = sym in sym_to_cap
                high_sig = any(k in purpose.lower() for k in ("result", "buyback", "dividend", "split", "bonus", "merger", "fund raising"))
                if not (in_univ or high_sig):
                    continue
                scored.append((
                    (2 if in_univ else 0) + (2 if high_sig else 0),
                    sym,
                    _clean_text(ev.get("company") or sym),
                    purpose,
                ))
            scored.sort(key=lambda x: x[0], reverse=True)
            for _, sym, comp, purpose in scored[:4]:
                if sym in seen_syms:
                    continue
                seen_syms.add(sym)
                items.append({
                    "label": f"{sym}: {purpose} ({next_td.strftime('%d-%b')})",
                    "source": "NSE Calendar",
                })
    except Exception as e:
        log.warning(f"[news] NSE event calendar failed: {e}")

    # 2. Forward-looking catalysts from today's RSS (block deals, RBI/macro, listings)
    next_day_name = next_td.strftime("%A").lower()
    next_day_str = next_td.strftime("%B %-d").lower() if False else f"{next_td.strftime('%B').lower()} {next_td.day}"
    for art in rss_items:
        low = art["title"].lower()
        if any(p in low for p in ("market trading guide", "stocks to buy", "stock picks for")):
            continue
        if any(k in low for k in (next_day_name, next_day_str, "tomorrow", "block deal", "rbi ", "mpc", "fed ", "us job", "fpi")):
            if any(k in low for k in ("block deal", "in focus", "rbi", "mpc", "fed", "gdp", "pmi", "inflation", "ipo", "listing", "merger")):
                items.append({
                    "label": _short_headline(art["title"], 95),
                    "source": art["source"],
                })
                if len(items) >= 6:
                    break

    return items[:6]
