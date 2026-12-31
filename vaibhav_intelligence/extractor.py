"""Transparent, zero-paid-API draft extractor for newly discovered YouTube videos.

Important quality policy:
- Never invents prompts or fabricates missing transcript content.
- Auto-extracted entries from new videos are clearly tagged as draft / pending review
  until inspected or refined by a human/LLM.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlparse

from vaibhav_intelligence.storage import today_iso

# Curated catalog of commonly referenced AI tools for deterministic detection
KNOWN_TOOLS: list[dict[str, str]] = [
    {"tool_name": "Claude", "website_url": "https://claude.ai", "pattern": r"\bclaude\b(?!\s+(?:code|duet|design|sheets|slides|docs))", "category": "AI Assistant", "pricing": "Freemium"},
    {"tool_name": "Claude Code", "website_url": "https://claude.ai", "pattern": r"\bclaude\s+code\b", "category": "AI Coding & Agents", "pricing": "Paid"},
    {"tool_name": "Claude Duet", "website_url": "https://claude.ai/duet", "pattern": r"\bclaude\s+duet\b|\bduet\b", "category": "AI Agent", "pricing": "Paid"},
    {"tool_name": "ChatGPT", "website_url": "https://chatgpt.com", "pattern": r"\bchatgpt\b|\bgpt-\d", "category": "AI Assistant", "pricing": "Freemium"},
    {"tool_name": "Gemini", "website_url": "https://gemini.google.com", "pattern": r"\bgemini\b", "category": "AI Assistant", "pricing": "Freemium"},
    {"tool_name": "Perplexity", "website_url": "https://www.perplexity.ai", "pattern": r"\bperplexity\b", "category": "AI Search", "pricing": "Freemium"},
    {"tool_name": "Cursor", "website_url": "https://www.cursor.com", "pattern": r"\bcursor\b", "category": "AI IDE", "pricing": "Freemium"},
    {"tool_name": "NotebookLM", "website_url": "https://notebooklm.google.com", "pattern": r"\bnotebook\s*lm\b", "category": "AI Research", "pricing": "Freemium"},
    {"tool_name": "n8n", "website_url": "https://n8n.io", "pattern": r"\bn8n\b", "category": "Automation", "pricing": "Freemium"},
    {"tool_name": "MCP (Model Context Protocol)", "website_url": "https://modelcontextprotocol.io", "pattern": r"\bmcp\b|model context protocol", "category": "Protocol / Agents", "pricing": "Free"},
]

CATEGORY_RULES: list[tuple[str, list[str]]] = [
    ("Claude", [r"\bclaude\b", r"\banthropic\b", r"\bsonnet\b", r"\bopus\b"]),
    ("ChatGPT", [r"\bchatgpt\b", r"\bopenai\b", r"\bgpt-\d"]),
    ("Gemini", [r"\bgemini\b", r"\bgoogle ai\b"]),
    ("AI Agents", [r"\bai agent", r"\bagentic\b", r"\bautonomous\b", r"\bduet\b"]),
    ("Automation", [r"\bautomat", r"\bworkflow\b", r"\bn8n\b", r"\bzapier\b"]),
    ("AI News & Predictions", [r"\bprediction", r"\b2027\b", r"\bannouncement\b", r"\blaunched\b"]),
    ("AI Coding", [r"\bclaude code\b", r"\bcursor\b", r"\bcoding\b", r"\bvibe cod"]),
]

URL_RE = re.compile(r"https?://[^\s<>)\]]+")
PROMPT_HINT_RE = re.compile(
    r"(?:(?:prompt|ask(?:ed)? it|tell it|told it|type)\s*[:\-]?\s*[\"“']([^\"”']{15,240})[\"”'])",
    re.IGNORECASE,
)


def detect_category(title: str, text: str) -> str:
    combined = f"{title} {text[:4000]}".lower()
    matched = [cat for cat, pats in CATEGORY_RULES if any(re.search(p, combined) for p in pats)]
    return matched[0] if matched else "General AI"


def extract_urls(description: str) -> list[str]:
    seen: set[str] = set()
    urls: list[str] = []
    skip_domains = ("instagram.com", "twitter.com", "x.com", "facebook.com", "linkedin.com", "youtu.be", "youtube.com")
    for raw in URL_RE.findall(description or ""):
        clean = raw.rstrip(".,;:'\"")
        host = (urlparse(clean).netloc or "").lower()
        if any(s in host for s in skip_domains):
            continue
        if clean not in seen:
            seen.add(clean)
            urls.append(clean)
    return urls


def extract_draft_from_video(
    video_meta: dict[str, str],
    transcript: dict[str, Any],
) -> dict[str, Any]:
    """
    Create a structured draft extraction for a newly detected video.
    Returns dict with keys: video, prompts, features, tools.
    If transcript is unavailable, marks status='Pending' with zero fabricated entries.
    """
    vid_id = video_meta.get("video_id", "")
    title = video_meta.get("title", "")
    url = video_meta.get("url", f"https://www.youtube.com/watch?v={vid_id}")
    pub_date = video_meta.get("published_date", "")
    description = video_meta.get("description", "")
    analysed_date = today_iso()

    if not transcript.get("ok"):
        return {
            "video": {
                "video_id": vid_id,
                "video_title": title,
                "video_url": url,
                "published_date": pub_date,
                "date_analysed": analysed_date,
                "category": detect_category(title, description),
                "main_topic": title,
                "key_takeaways": f"Transcript not yet accessible ({transcript.get('status', 'Unknown')}). Marked Pending for retry.",
                "new_ai_features": "Pending transcript",
                "tools_mentioned": "",
                "number_of_prompts": 0,
                "analysis_status": "Pending",
                "transcript_status": transcript.get("status", "Unavailable"),
            },
            "prompts": [],
            "features": [],
            "tools": [],
        }

    full_text = transcript.get("full_text", "")
    segments = transcript.get("segments", [])
    combined = f"{title}\n{description}\n{full_text}"

    # Detect mentioned tools
    tools: list[dict[str, Any]] = []
    for t in KNOWN_TOOLS:
        if re.search(t["pattern"], combined, re.IGNORECASE):
            tools.append({
                "tool_name": t["tool_name"],
                "website_url": t["website_url"],
                "purpose": f"Mentioned in '{title}' (auto-detected; pending review)",
                "main_features": "See source video for details",
                "pricing": t["pricing"],
                "alternative_tools": "",
                "source_video": f"{title} ({vid_id})",
                "category": t["category"],
            })

    # Detect explicit quoted prompts with timestamps (strictly conservative — never invents!)
    prompts: list[dict[str, Any]] = []
    seen_snippets: set[str] = set()
    category = detect_category(title, full_text)
    for seg in segments:
        for m in PROMPT_HINT_RE.finditer(seg["text"]):
            snippet = m.group(1).strip()
            norm = snippet.lower()
            if norm in seen_snippets:
                continue
            seen_snippets.add(norm)
            prompts.append({
                "prompt_id": "",
                "prompt_title": f"Auto-captured quote ({seg['timestamp']})",
                "original_prompt": snippet,
                "improved_prompt": snippet,
                "purpose": "Auto-detected instruction candidate from transcript — verify context.",
                "ai_tool": category if category in ("Claude", "ChatGPT", "Gemini") else "Other",
                "category": "Pending Review",
                "how_to_use": "Review video at the given timestamp to confirm full context before use.",
                "expected_output": "See video demonstration",
                "timestamp": seg["timestamp"],
                "video_title": title,
                "video_url": url,
                "tags": "auto-captured, pending-review",
                "prompt_source_type": "Exact Candidate (Auto-Detected)",
                "verification_date": analysed_date,
            })

    # Capture external URLs mentioned in description as resource notes
    desc_urls = extract_urls(description)
    takeaway = (
        f"Auto-ingested transcript ({len(full_text.split())} words, {transcript.get('status', '')}). "
        f"Detected {len(tools)} known AI tool(s) and {len(prompts)} quoted prompt candidate(s). "
        "Queued for deep prompt/feature review."
    )
    if desc_urls:
        takeaway += f" Description links: {', '.join(desc_urls[:5])}."

    return {
        "video": {
            "video_id": vid_id,
            "video_title": title,
            "video_url": url,
            "published_date": pub_date,
            "date_analysed": analysed_date,
            "category": category,
            "main_topic": title,
            "key_takeaways": takeaway,
            "new_ai_features": "Pending deep review (transcript captured)",
            "tools_mentioned": ", ".join(t["tool_name"] for t in tools),
            "number_of_prompts": len(prompts),
            "analysis_status": "Pending",
            "transcript_status": transcript.get("status", "Available"),
        },
        "prompts": prompts,
        "features": [],
        "tools": tools,
    }
