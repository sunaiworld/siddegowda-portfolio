"""Unit tests for the independent Akshat Shrivastava Investment Intelligence module."""

import os
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from akshat_intelligence.config import DECISION_CLASSES, TABS
from akshat_intelligence.decision_engine import evaluate_investment
from akshat_intelligence.knowledge_base import (
    append_market_insight,
    append_research_update,
    load_all_state,
    merge_new_videos,
    merge_principles,
)
from akshat_intelligence.sheets_writer import build_all_tab_data


def test_compact_6_core_tabs():
    assert len(TABS) == 6
    assert "Investment Dashboard" in TABS
    assert "Principles & Insights" in TABS
    assert "Stocks & Valuation" in TABS
    assert "Swing & ETFs" in TABS
    assert "FX & Inflation Calc" in TABS
    assert "Video Library" in TABS


def test_video_deduplication_preserves_history():
    existing = [{"video_id": "abc", "date": "2025-01-01", "title": "Old"}]
    candidates = [
        {"video_id": "abc", "date": "2025-01-01", "title": "Duplicate"},
        {"video_id": "xyz", "date": "2026-12-25", "title": "New"},
    ]
    merged, added = merge_new_videos(existing, candidates)
    assert added == 1
    assert len(merged) == 2
    assert merged[0]["video_id"] == "xyz"
    assert merged[1]["title"] == "Old"  # original preserved


def test_principle_deduplication():
    existing = [{"category": "Valuation & PE", "principle": "Use Forward PE"}]
    candidates = [
        {"category": "valuation & pe", "principle": "use forward pe"},
        {"category": "Swing Trading", "principle": "Set Clear Exit"},
    ]
    merged, added = merge_principles(existing, candidates)
    assert added == 1
    assert len(merged) == 2


def test_market_insight_preserves_evolving_views():
    existing = [
        {
            "date": "2025-04-23",
            "topic": "Indian IT",
            "his_view": "Exited all Indian IT",
            "source_url": "https://www.youtube.com/watch?v=scBBJpZB2-U",
        }
    ]
    newer = {
        "date": "2026-07-16",
        "topic": "Indian IT",
        "his_view": "Re-examining TCS after 40% drop",
        "source_url": "https://www.youtube.com/watch?v=0uRcNJ4rZM4",
    }
    merged = append_market_insight(existing, newer)
    assert len(merged) == 2
    assert merged[0]["date"] == "2026-07-16"
    assert merged[1]["date"] == "2025-04-23"


def test_decision_engine_insufficient_data():
    res = evaluate_investment({"name": "Unknown Co", "sector": "IT"})
    assert res["classification"] == "Avoid / Insufficient Data"
    assert res["score"] is None


def test_decision_engine_strong_candidate_requires_multiple_factors():
    # Single low PE without fundamentals must NOT become Strong Research Candidate
    single_metric = evaluate_investment({"cmp": 100, "current_pe": 10, "geo": "India", "sector": "IT"})
    assert single_metric["classification"] != "Strong Research Candidate"

    # Strong multi-factor quality + discounted + healthy pullback
    strong = evaluate_investment({
        "cmp": 100,
        "current_pe": 18,
        "forward_pe": 16,
        "historical_pe": 24,
        "earnings_growth_pct": 18,
        "revenue_growth_pct": 15,
        "roe_pct": 22,
        "roce_pct": 25,
        "debt_to_equity": 0.2,
        "free_cash_flow": 500,
        "rsi_14": 42,
        "pct_from_52w_high": -16,
        "pct_vs_200dma": -4,
        "geo": "US",
        "sector": "US Technology",
    })
    assert strong["classification"] in DECISION_CLASSES
    assert strong["classification"] == "Strong Research Candidate"
    assert strong["score"] >= 70


def test_decision_engine_flags_extended_and_overvalued():
    ext = evaluate_investment({
        "cmp": 200,
        "current_pe": 25,
        "forward_pe": 24,
        "earnings_growth_pct": 15,
        "revenue_growth_pct": 15,
        "roe_pct": 18,
        "rsi_14": 74,
        "pct_from_52w_high": -1,
        "pct_vs_200dma": 28,
        "geo": "India",
        "sector": "Consumer",
    })
    assert ext["classification"] == "Wait for Consolidation"

    ov = evaluate_investment({
        "cmp": 500,
        "current_pe": 85,
        "forward_pe": 75,
        "earnings_growth_pct": 10,
        "revenue_growth_pct": 8,
        "roe_pct": 18,
        "geo": "India",
        "sector": "FMCG",
    })
    assert ov["classification"] == "Overvalued"


def test_research_update_audit_trail():
    log_entries = append_research_update([], "Channel Check", "No new videos", status="Completed")
    assert len(log_entries) == 1
    assert log_entries[0]["status"] == "Completed"


def test_knowledge_base_integrity_and_no_duplicates():
    state = load_all_state()
    videos = state["videos"]
    vids = [v["video_id"] for v in videos]
    assert len(vids) == len(set(vids)), "Duplicate video IDs found!"
    assert len(videos) >= 40

    # Ensure unavailable transcripts are explicitly marked, never fabricated
    unavail = [v for v in videos if v["transcript_status"].startswith("Unavailable")]
    for u in unavail:
        assert "Skipped" in u["analysis_status"] or "Unavailable" in u["analysis_status"]

    # Ensure all 6 compact tabs build cleanly with live formulas & fixed YouTube URLs
    tab_data = build_all_tab_data(state)
    assert set(tab_data.keys()) == set(TABS)
    calc_rows = tab_data["FX & Inflation Calc"]
    assert any("=(1+C16)*(1+$B$7)-1" in str(c) for row in calc_rows for c in row)
    dash_rows = tab_data["Investment Dashboard"]
    assert any("COUNTA('Video Library'!" in str(c) for row in dash_rows for c in row)
    pi_rows = tab_data["Principles & Insights"]
    assert pi_rows[0] == ["Type", "Category / Topic", "Principle / His View", "Explanation / Argument", "Action / Impact", "Watch"]
    # Every timestamped link uses canonical watch?v=<ID>&t=<int> (no trailing 's', no '▶')
    sample_link = pi_rows[1][5]
    assert "https://www.youtube.com/watch?v=" in sample_link
    assert "s\"" not in sample_link and "▶" not in sample_link
    assert not any("s\"" in str(r[5]) and "t=" in str(r[5]) for r in pi_rows[1:])
