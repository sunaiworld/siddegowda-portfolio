"""Deduplication and history-preserving merge logic.

Implements:
- Unique YouTube Video ID checking
- Exact & near-duplicate prompt detection
- Canonical domain/name tool duplicate detection
- Feature update tracking (updates record while preserving prior state in history[])
"""

from __future__ import annotations

import hashlib
import re
from difflib import SequenceMatcher
from typing import Any
from urllib.parse import urlparse

from vaibhav_intelligence.config import (
    FEATURE_SIMILARITY_THRESHOLD,
    PROMPT_DUPLICATE_THRESHOLD,
)
from vaibhav_intelligence.storage import KnowledgeBase, utc_now_iso


def normalize_text(text: str) -> str:
    """Normalize text for case-insensitive, punctuation-tolerant comparison."""
    s = (text or "").lower().strip()
    s = re.sub(r"https?://\S+", "", s)
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def text_hash(text: str) -> str:
    """Stable SHA-256 fingerprint of normalized text."""
    return hashlib.sha256(normalize_text(text).encode("utf-8")).hexdigest()[:16]


def similarity(a: str, b: str) -> float:
    na, nb = normalize_text(a), normalize_text(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    return SequenceMatcher(None, na, nb).ratio()


def canonical_domain(url: str) -> str:
    """Extract normalized domain (without www.) from a URL."""
    raw = (url or "").strip()
    if not raw:
        return ""
    if not raw.startswith(("http://", "https://")):
        raw = "https://" + raw
    try:
        parsed = urlparse(raw)
        host = (parsed.netloc or "").lower().strip()
        if host.startswith("www."):
            host = host[4:]
        return host
    except Exception:
        return ""


# ---------- Video ----------

def find_video(kb: KnowledgeBase, video_id: str) -> dict[str, Any] | None:
    vid = (video_id or "").strip()
    for v in kb.videos:
        if v.get("video_id") == vid:
            return v
    return None


def upsert_video(kb: KnowledgeBase, record: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """
    Insert a new video or update an existing Pending/Failed video in place.
    Completed videos are NEVER overwritten or processed twice unless explicitly updated elsewhere.
    Returns (action, record) where action is 'inserted' | 'updated' | 'skipped_duplicate'.
    """
    vid = str(record.get("video_id", "")).strip()
    if not vid:
        raise ValueError("Video record requires non-empty video_id")

    existing = find_video(kb, vid)
    if existing is None:
        kb.videos.append(record)
        return "inserted", record

    existing_status = str(existing.get("analysis_status", "")).lower()
    if existing_status == "completed":
        return "skipped_duplicate", existing

    # Retry / refresh pending or failed video without losing history
    existing.setdefault("retry_history", []).append({
        "previous_status": existing.get("analysis_status", ""),
        "previous_date": existing.get("date_analysed", ""),
        "checked_utc": utc_now_iso(),
    })
    for k, v in record.items():
        if v not in ("", None, []):
            existing[k] = v
    return "updated", existing


# ---------- Prompt ----------

def find_duplicate_prompt(
    kb: KnowledgeBase,
    candidate: dict[str, Any],
    threshold: float = PROMPT_DUPLICATE_THRESHOLD,
) -> dict[str, Any] | None:
    """Detect exact or near-duplicate prompt across existing Prompt Library records."""
    cand_orig = candidate.get("original_prompt", "")
    cand_imp = candidate.get("improved_prompt", "")
    cand_key = cand_orig if len(normalize_text(cand_orig)) >= 12 else cand_imp
    cand_hash = text_hash(cand_key)
    cand_title = candidate.get("prompt_title", "")
    cand_tool = normalize_text(candidate.get("ai_tool", ""))

    for existing in kb.prompts:
        ex_orig = existing.get("original_prompt", "")
        ex_imp = existing.get("improved_prompt", "")
        ex_key = ex_orig if len(normalize_text(ex_orig)) >= 12 else ex_imp
        if cand_hash and cand_hash == text_hash(ex_key):
            return existing
        if normalize_text(cand_tool) == normalize_text(existing.get("ai_tool", "")):
            if similarity(cand_key, ex_key) >= threshold:
                return existing
            if similarity(cand_title, existing.get("prompt_title", "")) >= 0.92 and similarity(cand_key, ex_key) >= 0.70:
                return existing
    return None


def add_prompt_if_new(kb: KnowledgeBase, candidate: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Append prompt only if no duplicate exists; otherwise record source video reference."""
    dup = find_duplicate_prompt(kb, candidate)
    if dup is not None:
        also_in = dup.setdefault("also_seen_in", [])
        src_url = candidate.get("video_url", "")
        if src_url and src_url != dup.get("video_url") and src_url not in also_in:
            also_in.append(src_url)
        return "skipped_duplicate", dup

    record = dict(candidate)
    if not record.get("prompt_id"):
        record["prompt_id"] = kb.next_prompt_id()
    kb.prompts.append(record)
    return "inserted", record


# ---------- Tool ----------

def find_duplicate_tool(kb: KnowledgeBase, candidate: dict[str, Any]) -> dict[str, Any] | None:
    """Match tools by normalized name or canonical official website domain (excluding shared hosts)."""
    cand_name = normalize_text(candidate.get("tool_name", ""))
    cand_dom = canonical_domain(candidate.get("website_url", ""))
    shared_hosts = {"youtube.com", "youtu.be", "github.com", "google.com", "claude.ai", "claude.com", "anthropic.com"}

    for existing in kb.tools:
        ex_name = normalize_text(existing.get("tool_name", ""))
        ex_dom = canonical_domain(existing.get("website_url", ""))
        if cand_name and cand_name == ex_name:
            return existing
        # For distinct products under the same parent domain (e.g., claude.ai/duet vs claude.ai),
        # only dedup by domain when it's not a shared umbrella host.
        if cand_dom and ex_dom and cand_dom == ex_dom and cand_dom not in shared_hosts:
            if similarity(cand_name, ex_name) >= 0.75 or not cand_name:
                return existing
    return None


def upsert_tool(kb: KnowledgeBase, candidate: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Insert new tool or merge additional source video mentions without deleting existing info."""
    existing = find_duplicate_tool(kb, candidate)
    if existing is None:
        record = dict(candidate)
        src = record.get("source_video", "")
        record.setdefault("source_videos", [src] if src else [])
        kb.tools.append(record)
        return "inserted", record

    src = candidate.get("source_video", "")
    sources = existing.setdefault("source_videos", [])
    if existing.get("source_video") and existing["source_video"] not in sources:
        sources.append(existing["source_video"])
    if src and src not in sources:
        sources.append(src)
        existing["source_video"] = "; ".join(sources)

    # Fill previously blank/unknown metadata without erasing curated entries
    for field_name in ("website_url", "purpose", "main_features", "alternative_tools", "category"):
        if not existing.get(field_name) and candidate.get(field_name):
            existing[field_name] = candidate[field_name]
    if existing.get("pricing", "").lower() in ("", "unknown") and candidate.get("pricing", "").lower() not in ("", "unknown"):
        existing["pricing"] = candidate["pricing"]
    return "merged", existing


# ---------- Feature Update Tracking ----------

def find_existing_feature(
    kb: KnowledgeBase,
    candidate: dict[str, Any],
    threshold: float = FEATURE_SIMILARITY_THRESHOLD,
) -> dict[str, Any] | None:
    cand_tool = normalize_text(candidate.get("ai_tool", ""))
    cand_name = normalize_text(candidate.get("feature_name", ""))
    for existing in kb.features:
        ex_tool = normalize_text(existing.get("ai_tool", ""))
        ex_name = normalize_text(existing.get("feature_name", ""))
        if cand_tool != ex_tool:
            continue
        if cand_name == ex_name or similarity(cand_name, ex_name) >= threshold:
            return existing
    return None


def upsert_feature(kb: KnowledgeBase, candidate: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """
    Insert a new feature record, or update an existing feature while archiving the
    previous snapshot into history[] when a newer video introduces a meaningful change.
    """
    existing = find_existing_feature(kb, candidate)
    if existing is None:
        record = dict(candidate)
        record.setdefault("history", [])
        kb.features.append(record)
        return "inserted", record

    # Check if this is truly a new video/update vs identical re-ingestion
    if (
        existing.get("video_source") == candidate.get("video_source")
        and normalize_text(existing.get("what_changed", "")) == normalize_text(candidate.get("what_changed", ""))
    ):
        return "skipped_duplicate", existing

    # Archive previous state before applying the update
    snapshot = {
        "archived_utc": utc_now_iso(),
        "date": existing.get("date", ""),
        "what_changed": existing.get("what_changed", ""),
        "previous_capability": existing.get("previous_capability", ""),
        "new_capability": existing.get("new_capability", ""),
        "limitations": existing.get("limitations", ""),
        "video_source": existing.get("video_source", ""),
        "timestamp": existing.get("timestamp", ""),
        "verified_date": existing.get("verified_date", ""),
    }
    existing.setdefault("history", []).append(snapshot)

    for field_name in (
        "date",
        "what_changed",
        "previous_capability",
        "new_capability",
        "practical_use_case",
        "limitations",
        "video_source",
        "timestamp",
        "verification_status",
        "verified_date",
    ):
        new_val = candidate.get(field_name)
        if new_val:
            existing[field_name] = new_val
    return "updated_with_history", existing
