"""Comprehensive tests for Vaibhav Sisinty – AI Updates automation."""

from __future__ import annotations

import logging
from unittest.mock import patch

import pytest

from vaibhav_intelligence.dedup import (
    add_prompt_if_new,
    canonical_domain,
    upsert_feature,
    upsert_tool,
    upsert_video,
)
from vaibhav_intelligence.extractor import extract_draft_from_video
from vaibhav_intelligence.logger import RedactingFilter, redact_secrets
from vaibhav_intelligence.pipeline import check_channel_for_new_videos, ingest_video
from vaibhav_intelligence.sheets_sync import build_all_tabs
from vaibhav_intelligence.storage import KnowledgeBase
from vaibhav_intelligence.youtube_monitor import parse_rss_xml

SAMPLE_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015" xmlns="http://www.w3.org/2005/Atom">
  <author><name>Vaibhav Sisinty</name></author>
  <entry>
    <yt:videoId>PTm9ll8-uTY</yt:videoId>
    <title>Claude Is Completely Different Now (35 Features You Need to Know)</title>
    <link rel="alternate" href="https://www.youtube.com/watch?v=PTm9ll8-uTY"/>
    <published>2026-12-30T14:44:28+00:00</published>
  </entry>
  <entry>
    <yt:videoId>NEWVID12345</yt:videoId>
    <title>New Gemini 4 Workflows for Automation</title>
    <link rel="alternate" href="https://www.youtube.com/watch?v=NEWVID12345"/>
    <published>2027-01-02T10:00:00+00:00</published>
  </entry>
</feed>
"""


def _make_kb(tmp_path) -> KnowledgeBase:
    return KnowledgeBase.load(data_dir=str(tmp_path))


def test_parse_rss_xml():
    vids = parse_rss_xml(SAMPLE_RSS)
    assert len(vids) == 2
    assert vids[0]["video_id"] == "PTm9ll8-uTY"
    assert vids[0]["published_date"] == "2026-12-30"
    assert vids[1]["video_id"] == "NEWVID12345"
    assert vids[1]["url"] == "https://www.youtube.com/watch?v=NEWVID12345"


def test_duplicate_video_not_processed_twice(tmp_path):
    kb = _make_kb(tmp_path)
    first = {
        "video_id": "PTm9ll8-uTY",
        "video_title": "Original Title",
        "video_url": "https://youtu.be/PTm9ll8-uTY",
        "published_date": "2026-12-30",
        "analysis_status": "Completed",
        "number_of_prompts": 28,
    }
    act1, _ = upsert_video(kb, first)
    assert act1 == "inserted"

    dup_attempt = dict(first, video_title="Modified Attempt", number_of_prompts=0)
    act2, kept = upsert_video(kb, dup_attempt)
    assert act2 == "skipped_duplicate"
    assert len(kb.videos) == 1
    assert kept["video_title"] == "Original Title"
    assert kept["number_of_prompts"] == 28


def test_new_video_added_without_disturbing_existing_records(tmp_path):
    kb = _make_kb(tmp_path)
    upsert_video(kb, {
        "video_id": "PTm9ll8-uTY",
        "video_title": "Claude 35 Features",
        "video_url": "https://youtu.be/PTm9ll8-uTY",
        "published_date": "2026-12-30",
        "analysis_status": "Completed",
    })
    add_prompt_if_new(kb, {
        "prompt_title": "Forward Check",
        "original_prompt": "when I paste a forward, find out if it's true, show me the sources, and write a reply for the group.",
        "improved_prompt": "Create a Forward Check skill...",
        "ai_tool": "Claude",
        "video_url": "https://youtu.be/PTm9ll8-uTY",
    })

    with patch("vaibhav_intelligence.pipeline.fetch_rss_videos", return_value=parse_rss_xml(SAMPLE_RSS)), \
         patch("vaibhav_intelligence.pipeline.fetch_video_metadata", return_value={
             "video_id": "NEWVID12345",
             "title": "New Gemini 4 Workflows for Automation",
             "published_date": "2027-01-02",
             "description": "Try Gemini and n8n today.",
             "url": "https://www.youtube.com/watch?v=NEWVID12345",
         }), \
         patch("vaibhav_intelligence.pipeline.fetch_transcript_with_retry", return_value={
             "ok": True,
             "status": "Available (Auto EN)",
             "language": "en",
             "segments": [{"start": 10.0, "timestamp": "00:10", "text": 'Ask it "summarize this automation workflow into 5 steps"'}],
             "full_text": "Today we look at Gemini and n8n automation workflows.",
             "error": "",
         }):
        results = check_channel_for_new_videos(kb, max_new=5)

    assert len(kb.videos) == 2
    assert kb.videos[0]["video_id"] == "PTm9ll8-uTY"
    assert kb.videos[0]["analysis_status"] == "Completed"
    assert kb.videos[1]["video_id"] == "NEWVID12345"
    assert any(r["action"] == "skipped_duplicate" and r["video_id"] == "PTm9ll8-uTY" for r in results)
    assert any(r["action"] == "inserted" and r["video_id"] == "NEWVID12345" for r in results)
    assert len(kb.prompts) == 2
    assert kb.prompts[0]["prompt_id"] == "VS-P001"
    assert kb.prompts[1]["prompt_id"] == "VS-P002"
    kb.save()

    reloaded = KnowledgeBase.load(data_dir=str(tmp_path))
    assert len(reloaded.videos) == 2
    assert len(reloaded.prompts) == 2


def test_duplicate_prompt_detection(tmp_path):
    kb = _make_kb(tmp_path)
    p1 = {
        "prompt_title": "Weekly Bills Due",
        "original_prompt": "every Monday morning, check my mail and list the bills that are due this week.",
        "improved_prompt": "Check my mail every Monday for bills due this week.",
        "ai_tool": "Claude",
        "video_url": "https://youtu.be/PTm9ll8-uTY",
    }
    act1, rec1 = add_prompt_if_new(kb, p1)
    assert act1 == "inserted"
    assert rec1["prompt_id"] == "VS-P001"

    p2_exact = dict(p1, video_url="https://youtu.be/ANOTHER123")
    act2, rec2 = add_prompt_if_new(kb, p2_exact)
    assert act2 == "skipped_duplicate"
    assert rec2["prompt_id"] == "VS-P001"
    assert "https://youtu.be/ANOTHER123" in rec2["also_seen_in"]

    p3_near = dict(
        p1,
        original_prompt="Every Monday morning check my email and list the bills due this week!",
        video_url="https://youtu.be/THIRD999",
    )
    act3, _ = add_prompt_if_new(kb, p3_near)
    assert act3 == "skipped_duplicate"
    assert len(kb.prompts) == 1


def test_duplicate_tool_detection_and_source_merge(tmp_path):
    kb = _make_kb(tmp_path)
    act1, _ = upsert_tool(kb, {
        "tool_name": "n8n",
        "website_url": "https://n8n.io",
        "purpose": "Workflow automation",
        "pricing": "Freemium",
        "source_video": "Video A",
    })
    assert act1 == "inserted"

    act2, merged = upsert_tool(kb, {
        "tool_name": "n8n",
        "website_url": "https://www.n8n.io/",
        "purpose": "",
        "pricing": "Unknown",
        "source_video": "Video B",
    })
    assert act2 == "merged"
    assert len(kb.tools) == 1
    assert merged["purpose"] == "Workflow automation"
    assert merged["pricing"] == "Freemium"
    assert "Video A" in merged["source_video"] and "Video B" in merged["source_video"]
    assert canonical_domain("https://www.n8n.io/workflows") == "n8n.io"


def test_feature_update_preserves_history(tmp_path):
    kb = _make_kb(tmp_path)
    f1 = {
        "date": "2026-12-22",
        "ai_tool": "Claude",
        "feature_name": "29. Projects That Message Each Other",
        "what_changed": "Beta launch on Pro, Max, Ultra.",
        "previous_capability": "Isolated project silos.",
        "new_capability": "Projects message each other with approval.",
        "video_source": "Video 1",
        "timestamp": "18:20",
        "verified_date": "2026-12-31",
    }
    act1, _ = upsert_feature(kb, f1)
    assert act1 == "inserted"

    # Identical re-ingestion is skipped
    act_dup, _ = upsert_feature(kb, f1)
    assert act_dup == "skipped_duplicate"

    # Major update preserves previous snapshot in history[]
    f2 = dict(f1, date="2027-02-01", what_changed="Generally available on all paid tiers.", video_source="Video 2")
    act2, updated = upsert_feature(kb, f2)
    assert act2 == "updated_with_history"
    assert len(kb.features) == 1
    assert len(updated["history"]) == 1
    assert updated["history"][0]["video_source"] == "Video 1"
    assert updated["history"][0]["what_changed"] == "Beta launch on Pro, Max, Ultra."
    assert updated["video_source"] == "Video 2"


def test_missing_transcript_marks_pending_without_fabrication(tmp_path):
    kb = _make_kb(tmp_path)
    with patch("vaibhav_intelligence.pipeline.fetch_video_metadata", return_value={
        "video_id": "NOTRANSC001",
        "title": "Demo Without Captions",
        "published_date": "2027-01-03",
        "description": "",
        "url": "https://www.youtube.com/watch?v=NOTRANSC001",
    }), patch("vaibhav_intelligence.pipeline.fetch_transcript_with_retry", return_value={
        "ok": False,
        "status": "Unavailable (TranscriptsDisabled)",
        "language": "",
        "segments": [],
        "full_text": "",
        "error": "disabled",
    }):
        res = ingest_video(kb, video_id="NOTRANSC001")

    assert res["analysis_status"] == "Pending"
    assert res["prompts_added"] == 0
    assert kb.videos[0]["analysis_status"] == "Pending"
    assert "not yet accessible" in kb.videos[0]["key_takeaways"].lower()
    assert len(kb.prompts) == 0


def test_secret_redaction_in_logs():
    sample = '{"private_key": "-----BEGIN PRIVATE KEY-----SECRET123", "access_token": "tok_abc"}'
    redacted = redact_secrets(sample)
    assert "SECRET123" not in redacted
    assert "tok_abc" not in redacted
    assert "[REDACTED]" in redacted

    filt = RedactingFilter()
    rec = logging.LogRecord("test", logging.INFO, "", 1, "Auth Bearer ya29.supersecretvalue123", (), None)
    filt.filter(rec)
    assert "supersecretvalue123" not in rec.getMessage()


def test_sheet_builders_produce_compact_four_tabs_and_reconciled_formulas():
    kb = KnowledgeBase.load()
    tabs = build_all_tabs(kb)
    expected_tabs = [
        "Prompt Library",
        "AI Updates & Tools",
        "Video Library",
        "Learning Dashboard",
    ]
    assert list(tabs.keys()) == expected_tabs
    assert len(tabs["Video Library"]) == 1 + len(kb.videos)
    assert tabs["Video Library"][0] == ["Video", "Category", "Key Takeaways", "New AI Features", "Tools", "Prompts"]
    assert tabs["Video Library"][1][0].startswith("=HYPERLINK(")

    assert len(tabs["Prompt Library"]) == 1 + len(kb.prompts)
    assert tabs["Prompt Library"][0] == ["Prompt Title", "Copy-Ready Prompt", "Original (From Video)", "AI Tool", "How to Use", "Watch"]

    assert len(tabs["AI Updates & Tools"]) == 1 + len(kb.features) + len(kb.tools)
    assert tabs["AI Updates & Tools"][0] == ["Type", "Tool / Name", "What's New / Purpose", "Use Case & Limits / Pricing", "Source / Link"]
    assert len(tabs["Learning Dashboard"][0]) == 4
    # Ensure timestamped Watch links use canonical watch?v=...&t=<int> format & clean ASCII labels (no ▶ / youtu.be / trailing 's')
    watch_formula = tabs["Prompt Library"][1][5]
    assert watch_formula == '=HYPERLINK("https://www.youtube.com/watch?v=PTm9ll8-uTY&t=13", "@ 00:13")'
    dash_link = tabs["Learning Dashboard"][17][2]
    assert "https://www.youtube.com/watch?v=" in dash_link
    assert "▶" not in watch_formula and "▶" not in dash_link
    assert "youtu.be" not in watch_formula and "youtu.be" not in dash_link
    assert "t=13s" not in watch_formula
