"""
Free YouTube channel monitor & transcript extractor for @AkshatZayn.

Uses public YouTube channel HTML (ytInitialData + Innertube browse continuation),
RSS fallback, and youtube-transcript-api. Zero paid APIs or API keys required.
"""

from __future__ import annotations

import html
import json
import logging
import re
import time
import xml.etree.ElementTree as ET
from typing import Any

import requests

from akshat_intelligence.config import CHANNEL_ID, CHANNEL_URL

log = logging.getLogger("akshat_intelligence")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}


def _extract_from_items(items: list[dict[str, Any]]) -> tuple[list[dict[str, str]], str | None]:
    videos: list[dict[str, str]] = []
    cont_token: str | None = None
    for item in items:
        if "continuationItemRenderer" in item:
            cc = (
                item["continuationItemRenderer"]
                .get("continuationEndpoint", {})
                .get("continuationCommand", {})
            )
            if cc.get("token"):
                cont_token = cc["token"]
            continue
        content = item.get("richItemRenderer", {}).get("content", {})
        if "lockupViewModel" in content:
            lm = content["lockupViewModel"]
            vid_id = lm.get("contentId", "")
            meta = lm.get("metadata", {}).get("lockupMetadataViewModel", {})
            title = meta.get("title", {}).get("content", "")
            rows = (
                meta.get("metadata", {})
                .get("contentMetadataViewModel", {})
                .get("metadataRows", [])
            )
            parts = [
                mp.get("text", {}).get("content", "")
                for row in rows
                for mp in row.get("metadataParts", [])
                if mp.get("text", {}).get("content")
            ]
            dur = ""
            for ov in lm.get("contentImage", {}).get("thumbnailViewModel", {}).get("overlays", []):
                for b in ov.get("thumbnailBottomOverlayViewModel", {}).get("badges", []):
                    txt = b.get("thumbnailBadgeViewModel", {}).get("text", "")
                    if txt:
                        dur = txt
            if vid_id and title:
                videos.append({
                    "id": vid_id,
                    "title": title,
                    "url": f"https://www.youtube.com/watch?v={vid_id}",
                    "meta": " | ".join(parts),
                    "duration": dur,
                })
        elif "videoRenderer" in content:
            vr = content["videoRenderer"]
            vid_id = vr.get("videoId", "")
            title = "".join(x.get("text", "") for x in vr.get("title", {}).get("runs", []))
            pub = vr.get("publishedTimeText", {}).get("simpleText", "")
            dur = vr.get("lengthText", {}).get("simpleText", "")
            views = vr.get("shortViewCountText", {}).get("simpleText", "")
            if vid_id and title:
                videos.append({
                    "id": vid_id,
                    "title": title,
                    "url": f"https://www.youtube.com/watch?v={vid_id}",
                    "meta": " | ".join(x for x in [views, pub] if x),
                    "duration": dur,
                })
    return videos, cont_token


def fetch_channel_rss(channel_id: str = CHANNEL_ID, timeout: int = 15) -> list[dict[str, str]]:
    """Fetch latest ~15 videos via YouTube public RSS feed."""
    url = f"https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}"
    try:
        r = requests.get(url, headers=HEADERS, timeout=timeout)
        if r.status_code != 200:
            log.warning("RSS feed returned HTTP %s", r.status_code)
            return []
        root = ET.fromstring(r.text)
        ns = {
            "atom": "http://www.w3.org/2005/Atom",
            "yt": "http://www.youtube.com/xml/schemas/2015",
        }
        out = []
        for entry in root.findall("atom:entry", ns):
            vid = entry.findtext("yt:videoId", default="", namespaces=ns)
            title = entry.findtext("atom:title", default="", namespaces=ns)
            pub = entry.findtext("atom:published", default="", namespaces=ns)[:10]
            if vid and title:
                out.append({
                    "id": vid,
                    "title": title,
                    "date": pub,
                    "url": f"https://www.youtube.com/watch?v={vid}",
                    "duration": "",
                })
        return out
    except Exception as exc:
        log.warning("RSS fetch failed: %s", exc)
        return []


def fetch_channel_videos(
    max_pages: int = 2,
    timeout: int = 25,
    channel_url: str = CHANNEL_URL,
    channel_id: str = CHANNEL_ID,
) -> list[dict[str, str]]:
    """
    Fetch recent videos from a YouTube channel using ytInitialData + Innertube pagination.
    Falls back to public RSS feed if the HTML page structure changes or fails.
    """
    all_vids: list[dict[str, str]] = []
    seen: set[str] = set()
    try:
        r = requests.get(f"{channel_url.rstrip('/')}/videos", headers=HEADERS, timeout=timeout)
        r.raise_for_status()
        m = re.search(r"ytInitialData\s*=\s*(\{.+?\})\s*;\s*</script>", r.text, re.DOTALL)
        if not m:
            raise ValueError("ytInitialData not found in channel HTML")
        data = json.loads(m.group(1))
        m_key = re.search(r'"INNERTUBE_API_KEY":"([^"]+)"', r.text)
        m_ver = re.search(r'"INNERTUBE_CLIENT_VERSION":"([^"]+)"', r.text)
        api_key = m_key.group(1) if m_key else None
        client_ver = m_ver.group(1) if m_ver else "2.20261222.00.00"

        tabs = data.get("contents", {}).get("twoColumnBrowseResultsRenderer", {}).get("tabs", [])
        items: list[dict[str, Any]] = []
        for t in tabs:
            tr = t.get("tabRenderer", {})
            if tr.get("selected"):
                items = tr.get("content", {}).get("richGridRenderer", {}).get("contents", [])
                break

        vids, cont = _extract_from_items(items)
        for v in vids:
            if v["id"] not in seen:
                seen.add(v["id"])
                all_vids.append(v)

        for _ in range(max(0, max_pages - 1)):
            if not cont or not api_key:
                break
            rr = requests.post(
                f"https://www.youtube.com/youtubei/v1/browse?key={api_key}",
                json={
                    "context": {
                        "client": {
                            "clientName": "WEB",
                            "clientVersion": client_ver,
                            "hl": "en",
                            "gl": "IN",
                        }
                    },
                    "continuation": cont,
                },
                headers=HEADERS,
                timeout=timeout,
            )
            if rr.status_code != 200:
                break
            j = rr.json()
            new_items: list[dict[str, Any]] = []
            for act in j.get("onResponseReceivedActions", []):
                new_items.extend(
                    act.get("appendContinuationItemsAction", {}).get("continuationItems", [])
                )
            pvids, cont = _extract_from_items(new_items)
            for v in pvids:
                if v["id"] not in seen:
                    seen.add(v["id"])
                    all_vids.append(v)
            time.sleep(0.4)
    except Exception as exc:
        log.warning("Channel HTML scrape failed (%s); falling back to RSS", exc)

    if not all_vids:
        return fetch_channel_rss(channel_id=channel_id)
    return all_vids


def fetch_video_metadata(video_id: str, timeout: int = 20) -> dict[str, str]:
    """Fetch exact publish date and title from a YouTube watch page."""
    url = f"https://www.youtube.com/watch?v={video_id}"
    pub_date = ""
    title = ""
    try:
        r = requests.get(url, headers=HEADERS, timeout=timeout)
        m = re.search(r'"publishDate":"(\d{4}-\d{2}-\d{2})', r.text)
        if not m:
            m = re.search(r'itemprop="datePublished"\s+content="(\d{4}-\d{2}-\d{2})', r.text)
        if m:
            pub_date = m.group(1)
        mt = re.search(r'<meta property="og:title" content="([^"]+)"', r.text)
        if mt:
            title = html.unescape(mt.group(1))
    except Exception as exc:
        log.warning("Metadata fetch failed for %s: %s", video_id, exc)
    return {"id": video_id, "date": pub_date, "title": title, "url": url}


def fetch_transcript(video_id: str) -> dict[str, Any]:
    """
    Retrieve English (or translated Hindi->English) transcript via youtube-transcript-api.
    Never fakes or hides failures: clearly marks unavailable status and error reason.
    """
    try:
        from youtube_transcript_api import YouTubeTranscriptApi
    except ImportError:
        return {
            "status": "Unavailable (youtube-transcript-api not installed)",
            "language": "",
            "word_count": 0,
            "snippets": [],
            "text": "",
        }

    try:
        ytt = YouTubeTranscriptApi()
        tl = ytt.list(video_id)
        chosen = None
        status = "Unavailable"
        for code in ("en", "en-IN", "en-US", "en-GB"):
            try:
                chosen = tl.find_manually_created_transcript([code])
                status = "Available (Manual EN)"
                break
            except Exception:
                pass
        if chosen is None:
            for code in ("en", "en-IN", "en-US", "en-GB"):
                try:
                    chosen = tl.find_generated_transcript([code])
                    status = "Available (Auto-EN)"
                    break
                except Exception:
                    pass
        if chosen is None:
            try:
                hi_tr = tl.find_transcript(["hi"])
                chosen = hi_tr.translate("en") if hi_tr.is_translatable else hi_tr
                status = "Available (HI->EN)" if hi_tr.is_translatable else "Available (HI)"
            except Exception:
                pass

        if chosen is None:
            return {
                "status": "Unavailable (No EN/HI track)",
                "language": "",
                "word_count": 0,
                "snippets": [],
                "text": "",
            }

        fetched = chosen.fetch()
        snippets = [{"start": round(s.start, 1), "text": s.text} for s in fetched]
        full_text = " ".join(s["text"].replace("\n", " ") for s in snippets)
        return {
            "status": status,
            "language": chosen.language_code,
            "word_count": len(full_text.split()),
            "snippets": snippets,
            "text": full_text,
        }
    except Exception as exc:
        return {
            "status": f"Unavailable ({type(exc).__name__})",
            "language": "",
            "word_count": 0,
            "snippets": [],
            "text": "",
        }


# Lightweight deterministic topic/ticker extractor for newly discovered videos (zero paid LLM cost)
_TOPIC_RULES = [
    ("Valuation & PE", [r"\bp/?e\b", r"overvalued", r"undervalued", r"bubble", r"valuation", r"\bpeg\b"]),
    ("INR vs USD & FX", [r"\binr\b", r"\brupee\b", r"\busd\b", r"dollar", r"currency", r"depreciat"]),
    ("Inflation & Real Returns", [r"inflation", r"real return", r"purchasing power", r"nominal", r"crore won't feel"]),
    ("Swing Trading", [r"swing trad", r"breakout", r"\brsi\b", r"stop.?loss", r"mini.?rally", r"technical"]),
    ("ETFs & Global Investing", [r"\betf\b", r"nasdaq", r"s&p", r"nifty\s*50", r"mutual fund", r"index fund", r"\bsip\b", r"us stock"]),
    ("Market Cycles & Consolidation", [r"crash", r"collapse", r"correction", r"recession", r"dip", r"consolidat", r"sell", r"bear"]),
    ("Gold & Commodities", [r"\bgold\b", r"\bsilver\b", r"precious metal"]),
    ("AI & Technology", [r"\bai\b", r"nvidia", r"indian it", r"tech supercycle", r"deepseek"]),
    ("Portfolio Construction", [r"portfolio", r"allocate", r"salary", r"1 crore", r"10 lakh", r"boring portfolio"]),
]

_STOCK_PATTERNS = [
    ("HDFC Bank", r"\bhdfc\s*bank\b"),
    ("ICICI Bank", r"\bicici\s*bank\b"),
    ("Kotak Bank", r"\bkotak\b"),
    ("IDFC First Bank", r"\bidfc\b"),
    ("Bajaj Finance", r"\bbajaj\s*finance\b"),
    ("HDFC AMC", r"\bhdfc\s*amc\b"),
    ("SBI", r"\bsbi\b|\bstate\s*bank\b"),
    ("PNB", r"\bpnb\b|punjab\s*national"),
    ("CAMS", r"\bcams\b"),
    ("TCS", r"\btcs\b"),
    ("Infosys", r"\binfosys\b"),
    ("HCL Tech", r"\bhcl\s*tech"),
    ("Nestle India", r"\bnestle\b"),
    ("HUL", r"\bhul\b|hindustan\s*unilever"),
    ("DMart", r"\bdmart\b|avenue\s*supermart"),
    ("ITC", r"\bitc\b"),
    ("Pidilite", r"\bpidilite\b"),
    ("Reliance", r"\breliance\b"),
    ("Zomato/Eternal", r"\bzomato\b"),
    ("Microsoft", r"\bmicrosoft\b"),
    ("Google/Alphabet", r"\bgoogle\b|\balphabet\b"),
    ("Nvidia", r"\bnvidia\b"),
    ("Apple", r"\bapple\b"),
    ("Amazon", r"\bamazon\b"),
    ("Meta", r"\bmeta\b"),
    ("Tesla", r"\btesla\b"),
]

_ETF_PATTERNS = [
    ("Nifty 50", r"nifty\s*50"),
    ("Nifty 500", r"nifty\s*500"),
    ("Nifty Midcap", r"midcap"),
    ("Nifty Smallcap", r"smallcap"),
    ("Nifty IT", r"nifty\s*it"),
    ("Sensex", r"\bsensex\b"),
    ("S&P 500 / VOO", r"s&p\s*500|\bvoo\b"),
    ("Nasdaq 100 / QQQ", r"nasdaq|\bqqq\b"),
    ("Gold ETF / Gold", r"gold\s*(etf|bees)|\bgold\b"),
    ("Silver ETF / Silver", r"silver\s*(etf|bees)|\bsilver\b"),
]


def classify_video_draft(title: str, transcript_text: str) -> dict[str, str]:
    """Generate a transparent rule-based draft extraction for newly discovered videos."""
    combined = f"{title} {transcript_text[:6000]}".lower()
    topics = [name for name, pats in _TOPIC_RULES if any(re.search(p, combined) for p in pats)]
    stocks = [name for name, pat in _STOCK_PATTERNS if re.search(pat, combined)]
    etfs = [name for name, pat in _ETF_PATTERNS if re.search(pat, combined)]

    nums = re.findall(r"\b\d+(?:\.\d+)?\s*(?:%|percent|pe|x\b|crore|cr\b|lakh)", transcript_text, re.IGNORECASE)
    uniq_nums = []
    for n in nums:
        clean = re.sub(r"\s+", " ", n.strip())
        if clean.lower() not in {u.lower() for u in uniq_nums}:
            uniq_nums.append(clean)
        if len(uniq_nums) >= 8:
            break

    return {
        "main_topic": topics[0] if topics else "General Investing / Macro",
        "stocks_discussed": ", ".join(stocks[:8]) if stocks else "Broad market / none specific",
        "etfs_discussed": ", ".join(etfs[:6]) if etfs else "None specific",
        "important_numbers": ", ".join(uniq_nums) if uniq_nums else "See transcript",
        "key_takeaways": (
            "Auto-flagged new video (pending deep AI review). Topics detected: "
            + (", ".join(topics[:4]) if topics else "General Investing")
        ),
        "analysis_status": "Pending AI Review" if transcript_text else "Transcript Unavailable",
    }
