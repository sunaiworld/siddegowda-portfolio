"""Unit tests for Multi-Expert Investment Insights (5 additional Indian creators)."""

import os
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from akshat_intelligence.config import TABS
from akshat_intelligence.multi_expert import (
    EXPERT_CHANNELS,
    MULTI_EXPERT_TAB,
    build_multi_expert_tab_payload,
    merge_expert_tips,
    merge_expert_videos,
)


def test_multi_expert_tab_isolated_from_core_akshat_tabs():
    assert MULTI_EXPERT_TAB == "Multi-Expert Investment Insights"
    assert MULTI_EXPERT_TAB not in TABS
    assert len(TABS) == 10
    assert len(EXPERT_CHANNELS) == 5


def test_expert_video_dedupe_by_expert_and_id():
    existing = [{"expert": "SOIC", "video_id": "abc", "date": "2025-05-01", "title": "Old"}]
    cands = [
        {"expert": "SOIC", "video_id": "abc", "date": "2025-05-01", "title": "Dup"},
        {"expert": "Pranjal Kamra", "video_id": "xyz", "date": "2026-12-20", "title": "New"},
    ]
    merged, added = merge_expert_videos(existing, cands)
    assert added == 1
    assert len(merged) == 2
    assert merged[0]["video_id"] == "xyz"
    assert merged[1]["title"] == "Old"


def test_expert_tip_dedupe():
    existing = [{"expert": "Alok Jain", "tip": "Follow relative strength", "date": "2026-01-01"}]
    cands = [
        {"expert": "alok jain", "tip": "follow relative strength", "date": "2026-02-01"},
        {"expert": "Alok Jain", "tip": "Cut losers systematically", "date": "2026-12-01"},
    ]
    merged, added = merge_expert_tips(existing, cands)
    assert added == 1
    assert len(merged) == 2


def test_multi_expert_payload_contains_all_6_sections():
    rows, sec = build_multi_expert_tab_payload()
    flat = "\n".join(" ".join(str(c) for c in r) for r in rows)
    for marker in (
        "SECTION A —",
        "SECTION B —",
        "SECTION C —",
        "SECTION D —",
        "SECTION E —",
        "SECTION F —",
    ):
        assert marker in flat, f"Missing {marker}"
    assert all(len(r) == 9 for r in rows), "Every row must be padded to 9 columns"
    assert sec["A_end"] > sec["A_start"]
    assert sec["B_end"] > sec["B_start"]
    assert sec["C_end"] > sec["C_start"]
    assert sec["D_end"] - sec["D_start"] == 15  # Exact 15-point checklist!
    assert sec["E_end"] > sec["E_start"]
    assert sec["F_end"] > sec["F_start"]
