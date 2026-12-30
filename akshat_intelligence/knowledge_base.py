"""
Persistent JSON knowledge base manager with strict deduplication and history preservation.

Guarantees:
  - Duplicate videos (same YouTube ID) are never added twice.
  - Duplicate principles (same category + title) are never added twice.
  - When Akshat's views evolve over time, older Market Insights are preserved — never overwritten.
  - Failed transcript fetches or pipeline errors are logged transparently in Research Updates.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any

from akshat_intelligence.config import (
    DATA_DIR,
    DECISION_LOG_JSON,
    MARKET_INSIGHTS_JSON,
    MARKET_SNAPSHOT_JSON,
    META_JSON,
    PRINCIPLES_JSON,
    RESEARCH_UPDATES_JSON,
    VIDEOS_JSON,
)


def _ensure_dir() -> None:
    os.makedirs(DATA_DIR, exist_ok=True)


def load_json(path: str, default: Any) -> Any:
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def save_json(path: str, data: Any) -> None:
    _ensure_dir()
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def load_all_state() -> dict[str, Any]:
    return {
        "videos": load_json(VIDEOS_JSON, []),
        "principles": load_json(PRINCIPLES_JSON, []),
        "market_insights": load_json(MARKET_INSIGHTS_JSON, []),
        "research_updates": load_json(RESEARCH_UPDATES_JSON, []),
        "market_snapshot": load_json(MARKET_SNAPSHOT_JSON, {}),
        "decision_log": load_json(DECISION_LOG_JSON, []),
        "meta": load_json(META_JSON, {}),
    }


def merge_new_videos(existing: list[dict[str, Any]], candidates: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """Add only videos whose `video_id` is not already present; never delete historical rows."""
    seen = {v["video_id"] for v in existing if v.get("video_id")}
    added = 0
    merged = list(existing)
    for c in candidates:
        vid = c.get("video_id", "")
        if not vid or vid in seen:
            continue
        seen.add(vid)
        merged.append(c)
        added += 1
    merged.sort(key=lambda x: x.get("date", ""), reverse=True)
    return merged, added


def merge_principles(existing: list[dict[str, Any]], candidates: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """Deduplicate principles strictly by (category, normalized principle title)."""
    def _key(p: dict[str, Any]) -> tuple[str, str]:
        return (
            (p.get("category") or "").strip().lower(),
            (p.get("principle") or "").strip().lower(),
        )

    seen = {_key(p) for p in existing}
    added = 0
    merged = list(existing)
    for c in candidates:
        k = _key(c)
        if not k[1] or k in seen:
            continue
        seen.add(k)
        merged.append(c)
        added += 1
    return merged, added


def append_market_insight(existing: list[dict[str, Any]], new_insight: dict[str, Any]) -> list[dict[str, Any]]:
    """
    Append dated market insight while strictly preserving older views.
    Skips only exact duplicates matching (date, topic, source_url).
    """
    key = (
        new_insight.get("date", ""),
        (new_insight.get("topic") or "").strip().lower(),
        (new_insight.get("source_url") or "").strip().lower(),
    )
    existing_keys = {
        (
            r.get("date", ""),
            (r.get("topic") or "").strip().lower(),
            (r.get("source_url") or "").strip().lower(),
        )
        for r in existing
    }
    merged = list(existing)
    if key not in existing_keys:
        merged.append(new_insight)
    merged.sort(key=lambda x: x.get("date", ""), reverse=True)
    return merged


def append_research_update(
    existing: list[dict[str, Any]],
    update_type: str,
    summary: str,
    details: str = "",
    status: str = "Completed",
    source_ref: str = "",
) -> list[dict[str, Any]]:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    entry = {
        "timestamp": now,
        "date": now[:10],
        "type": update_type,
        "summary": summary,
        "details": details,
        "status": status,
        "source_ref": source_ref,
    }
    merged = [entry] + list(existing)
    return merged[:500]  # Keep generous audit history
