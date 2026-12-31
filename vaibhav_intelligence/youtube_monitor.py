"""Zero-cost YouTube RSS channel monitor and retry-aware transcript extractor."""

from __future__ import annotations

import html
import json
import re
import time
import xml.etree.ElementTree as ET
from typing import Any

import requests

from vaibhav_intelligence.config import (
    CHANNEL_RSS_URL,
    HTTP_TIMEOUT_SEC,
    TRANSCRIPT_MAX_RETRIES,
    TRANSCRIPT_RETRY_BACKOFF_SEC,
)
from vaibhav_intelligence.logger import get_logger

log = get_logger()

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}


def parse_rss_xml(xml_text: str) -> list[dict[str, str]]:
    """Parse YouTube Atom RSS XML into normalized video entry dicts."""
    root = ET.fromstring(xml_text)
    ns = {
        "atom": "http://www.w3.org/2005/Atom",
        "yt": "http://www.youtube.com/xml/schemas/2015",
    }
    videos: list[dict[str, str]] = []
    for entry in root.findall("atom:entry", ns):
        vid_id = (entry.findtext("yt:videoId", default="", namespaces=ns) or "").strip()
        title = (entry.findtext("atom:title", default="", namespaces=ns) or "").strip()
        published = (entry.findtext("atom:published", default="", namespaces=ns) or "").strip()
        pub_date = published[:10] if len(published) >= 10 else published
        link_el = entry.find("atom:link[@rel='alternate']", ns)
        url = (
            link_el.attrib.get("href", "")
            if link_el is not None
            else f"https://www.youtube.com/watch?v={vid_id}"
        )
        if vid_id:
            videos.append({
                "video_id": vid_id,
                "title": title,
                "published_date": pub_date,
                "published_iso": published,
                "url": url or f"https://www.youtube.com/watch?v={vid_id}",
            })
    return videos


def fetch_rss_videos(rss_url: str = CHANNEL_RSS_URL, timeout: int = HTTP_TIMEOUT_SEC) -> list[dict[str, str]]:
    """Fetch latest public uploads from Vaibhav Sisinty's YouTube RSS feed."""
    log.info("Fetching YouTube RSS feed: %s", rss_url)
    resp = requests.get(rss_url, headers=DEFAULT_HEADERS, timeout=timeout)
    resp.raise_for_status()
    videos = parse_rss_xml(resp.text)
    log.info("RSS feed returned %d videos", len(videos))
    return videos


def fetch_video_metadata(video_id: str, timeout: int = HTTP_TIMEOUT_SEC) -> dict[str, str]:
    """Retrieve exact title, publish date, duration, and description from public watch page."""
    url = f"https://www.youtube.com/watch?v={video_id}"
    meta = {
        "video_id": video_id,
        "title": "",
        "published_date": "",
        "duration_sec": "",
        "description": "",
        "channel_id": "",
        "url": url,
    }
    try:
        resp = requests.get(url, headers=DEFAULT_HEADERS, timeout=timeout)
        resp.raise_for_status()
        body = resp.text

        m_title = re.search(r'<meta property="og:title" content="([^"]+)"', body)
        if m_title:
            meta["title"] = html.unescape(m_title.group(1))

        m_pub = re.search(r'"publishDate":"(\d{4}-\d{2}-\d{2})', body)
        if not m_pub:
            m_pub = re.search(r'itemprop="datePublished"\s+content="(\d{4}-\d{2}-\d{2})', body)
        if m_pub:
            meta["published_date"] = m_pub.group(1)

        m_dur = re.search(r'"lengthSeconds":"(\d+)"', body)
        if m_dur:
            meta["duration_sec"] = m_dur.group(1)

        m_cid = re.search(r'"channelId":"(UC[^"]+)"', body)
        if m_cid:
            meta["channel_id"] = m_cid.group(1)

        m_desc = re.search(r'"shortDescription":"((?:\\.|[^"\\])*)"', body)
        if m_desc:
            try:
                meta["description"] = json.loads('"' + m_desc.group(1) + '"')
            except json.JSONDecodeError:
                pass
    except Exception as exc:
        log.warning("Metadata fetch failed for %s: %s", video_id, exc)
    return meta


def format_timestamp(seconds: float) -> str:
    """Format seconds into MM:SS or HH:MM:SS."""
    total = max(0, int(seconds))
    mm, ss = divmod(total, 60)
    hh, mm = divmod(mm, 60)
    return f"{hh:02d}:{mm:02d}:{ss:02d}" if hh else f"{mm:02d}:{ss:02d}"


def fetch_transcript_with_retry(
    video_id: str,
    max_retries: int = TRANSCRIPT_MAX_RETRIES,
    backoff_sec: float = TRANSCRIPT_RETRY_BACKOFF_SEC,
) -> dict[str, Any]:
    """
    Fetch transcript with retry/backoff using youtube-transcript-api.
    Priority: manual EN -> auto-generated EN -> translated HI->EN.
    Never fabricates text when captions are unavailable or blocked.
    """
    try:
        from youtube_transcript_api import YouTubeTranscriptApi
    except ImportError:
        return {
            "ok": False,
            "status": "Unavailable (youtube-transcript-api not installed)",
            "language": "",
            "segments": [],
            "full_text": "",
            "error": "Missing dependency youtube-transcript-api",
        }

    last_err = ""
    for attempt in range(1, max_retries + 1):
        try:
            api = YouTubeTranscriptApi()
            tl = api.list(video_id)
            chosen = None
            label = ""

            for codes, lbl, fn in [
                (["en", "en-IN", "en-US", "en-GB"], "Manual EN", "find_manually_created_transcript"),
                (["en", "en-IN", "en-US", "en-GB"], "Auto EN", "find_generated_transcript"),
            ]:
                if chosen is not None:
                    break
                for c in codes:
                    try:
                        chosen = getattr(tl, fn)([c])
                        label = lbl
                        break
                    except Exception:
                        pass

            if chosen is None:
                try:
                    hi = tl.find_transcript(["hi"])
                    if hi.is_translatable:
                        chosen = hi.translate("en")
                        label = "Translated HI->EN"
                    else:
                        chosen = hi
                        label = "Original HI"
                except Exception:
                    pass

            if chosen is None:
                return {
                    "ok": False,
                    "status": "Unavailable (No EN/HI captions)",
                    "language": "",
                    "segments": [],
                    "full_text": "",
                    "error": "No supported caption track found",
                }

            fetched = chosen.fetch()
            segments = [
                {
                    "start": round(float(s.start), 2),
                    "duration": round(float(s.duration), 2),
                    "timestamp": format_timestamp(float(s.start)),
                    "text": s.text.replace("\n", " ").strip(),
                }
                for s in fetched
                if s.text and s.text.strip()
            ]
            full_text = " ".join(seg["text"] for seg in segments)
            return {
                "ok": bool(segments),
                "status": f"Available ({label})",
                "language": getattr(chosen, "language_code", ""),
                "segments": segments,
                "full_text": full_text,
                "error": "",
            }
        except Exception as exc:
            err_name = type(exc).__name__
            last_err = f"{err_name}: {exc}"
            # Non-transient errors: fail fast instead of useless retries
            if err_name in ("TranscriptsDisabled", "NoTranscriptFound", "VideoUnavailable"):
                log.warning("Transcript permanently unavailable for %s (%s)", video_id, err_name)
                return {
                    "ok": False,
                    "status": f"Unavailable ({err_name})",
                    "language": "",
                    "segments": [],
                    "full_text": "",
                    "error": last_err,
                }
            if attempt < max_retries:
                wait = backoff_sec * (2 ** (attempt - 1))
                log.warning(
                    "Transcript attempt %d/%d failed for %s (%s); retrying in %.1fs",
                    attempt, max_retries, video_id, err_name, wait,
                )
                time.sleep(wait)

    return {
        "ok": False,
        "status": "Unavailable (Retry Exhausted)",
        "language": "",
        "segments": [],
        "full_text": "",
        "error": last_err,
    }
