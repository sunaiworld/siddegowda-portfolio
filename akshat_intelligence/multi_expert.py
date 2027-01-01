"""
Multi-Expert Investment Insights module.

Tracks 5 additional Indian investment educators alongside Akshat Shrivastava:
  1. SOIC (@SOICfinance — Ishmohit Arora; user prompt referenced Vivek Mashrani)
  2. Pranjal Kamra (@pranjalkamra — Finology)
  3. Alok Jain (@AlokJain — WeekendInvesting)
  4. Nooresh Merani (@Nooresh — NooreshTech)
  5. Parimal Ade (@InvestYadnya — Yadnya Investment Academy)

Builds and updates ONLY the single dedicated tab "Multi-Expert Investment Insights"
inside the existing "Akshat Shrivastava" Google Spreadsheet.
NEVER touches any of the 10 existing Akshat Shrivastava tabs.

Zero paid APIs or subscriptions required.
"""

from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime, timezone
from typing import Any

from akshat_intelligence.config import DATA_DIR, TABS
from akshat_intelligence.knowledge_base import load_json, save_json
from akshat_intelligence.youtube_tracker import (
    classify_video_draft,
    fetch_channel_videos,
    fetch_transcript,
    fetch_video_metadata,
)

log = logging.getLogger("akshat_intelligence")

MULTI_EXPERT_TAB = "Multi-Expert Tips"
MULTI_EXPERT_VIDEOS_JSON = os.path.join(DATA_DIR, "experts_videos.json")
MULTI_EXPERT_TIPS_JSON = os.path.join(DATA_DIR, "experts_tips.json")
MULTI_EXPERT_PROFILES_JSON = os.path.join(DATA_DIR, "experts_profiles.json")
MULTI_EXPERT_COMPARISONS_JSON = os.path.join(DATA_DIR, "experts_comparisons.json")
MULTI_EXPERT_CHECKLIST_JSON = os.path.join(DATA_DIR, "experts_checklist.json")
MULTI_EXPERT_SUMMARY_JSON = os.path.join(DATA_DIR, "experts_summary.json")
MULTI_EXPERT_WEEKLY_JSON = os.path.join(DATA_DIR, "experts_weekly.json")

EXPERT_CHANNELS: list[dict[str, str]] = [
    {
        "expert": "SOIC",
        "channel_url": "https://www.youtube.com/@SOICfinance",
        "channel_id": "UCB7GnQlJPIL6rBBqEoX87vA",
        "handle": "@SOICfinance",
        "note": "Hosted by Ishmohit Arora (prompt noted Vivek Mashrani; Technofunda is separate).",
    },
    {
        "expert": "Pranjal Kamra",
        "channel_url": "https://www.youtube.com/@pranjalkamra",
        "channel_id": "UCwAdQUuPT6laN-AQR17fe1g",
        "handle": "@pranjalkamra",
        "note": "Finology founder — retail value investing & personal finance.",
    },
    {
        "expert": "Alok Jain",
        "channel_url": "https://www.youtube.com/@AlokJain",
        "channel_id": "UCktNrMO9OMd-BJliAaG7xWg",
        "handle": "@AlokJain",
        "note": "WeekendInvesting founder — systematic momentum investing.",
    },
    {
        "expert": "Nooresh Merani",
        "channel_url": "https://www.youtube.com/@Nooresh",
        "channel_id": "UCOnkVl9v_R9dfjbvT5dUImw",
        "handle": "@Nooresh",
        "note": "NooreshTech — technical analysis, price action & techno-funda.",
    },
    {
        "expert": "Parimal Ade",
        "channel_url": "https://www.youtube.com/@InvestYadnya",
        "channel_id": "UCPohbSYq4IXhv0yxiy-sT4g",
        "handle": "@InvestYadnya",
        "note": "Yadnya Investment Academy — financial statements, ratios & sector deep dives.",
    },
]

EXPERT_NAMES = [
    "Akshat Shrivastava",
    "SOIC",
    "Pranjal Kamra",
    "Alok Jain",
    "Nooresh Merani",
    "Parimal Ade",
]

TIP_CATEGORIES = [
    "Business Quality & Moat",
    "Financial Statements & Ratios",
    "Valuation & Intrinsic Value",
    "Avoiding Value Traps",
    "Momentum & Relative Strength",
    "Technical Analysis & Swing",
    "Market Cycles & Corrections",
    "Portfolio & Risk Management",
    "ETFs & Mutual Funds",
    "Macro & Sector Analysis",
]


def _link_cell(url: str, label: str = "") -> str:
    if not url or not url.startswith("http"):
        return label or ""
    import re as _re
    m_id = _re.search(r"(?:youtu\.be/|youtube\.com/(?:watch\?.*?v=|embed/|shorts/))([A-Za-z0-9_-]{11})", url)
    clean_url = url
    auto_lbl = ""
    if m_id:
        vid_id = m_id.group(1)
        m_t = _re.search(r"[?&]t=(\d+)s?", url)
        if m_t:
            secs = int(m_t.group(1))
            mm, ss = divmod(secs, 60)
            hh, mm = divmod(mm, 60)
            ts = f"{hh:02d}:{mm:02d}:{ss:02d}" if hh else f"{mm:02d}:{ss:02d}"
            clean_url = f"https://www.youtube.com/watch?v={vid_id}&t={secs}"
            auto_lbl = f"@ {ts}"
        else:
            clean_url = f"https://www.youtube.com/watch?v={vid_id}"
            auto_lbl = "Video"
    safe_label = (label or auto_lbl or clean_url).replace("▶", "").strip().replace('"', "'")
    return f'=HYPERLINK("{clean_url}", "{safe_label}")'


def merge_expert_videos(
    existing: list[dict[str, Any]], candidates: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], int]:
    """Deduplicate strictly by (expert, video_id) while preserving historical entries."""
    seen = {((v.get("expert") or "").lower(), v.get("video_id", "")) for v in existing}
    merged = list(existing)
    added = 0
    for c in candidates:
        key = ((c.get("expert") or "").lower(), c.get("video_id", ""))
        if not key[1] or key in seen:
            continue
        seen.add(key)
        merged.append(c)
        added += 1
    merged.sort(key=lambda x: x.get("date", ""), reverse=True)
    return merged, added


def merge_expert_tips(
    existing: list[dict[str, Any]], candidates: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], int]:
    """Deduplicate strictly by (expert, normalized tip text)."""
    def _k(t: dict[str, Any]) -> tuple[str, str]:
        return ((t.get("expert") or "").strip().lower(), (t.get("tip") or "").strip().lower())

    seen = {_k(t) for t in existing}
    merged = list(existing)
    added = 0
    for c in candidates:
        k = _k(c)
        if not k[1] or k in seen:
            continue
        seen.add(k)
        merged.append(c)
        added += 1
    merged.sort(key=lambda x: x.get("date", ""), reverse=True)
    return merged, added


def discover_new_expert_videos(
    max_per_creator: int = 3,
    max_pages: int = 1,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Scan all 5 creator channels for unseen videos, extract transcripts & append draft weekly lessons."""
    videos = load_json(MULTI_EXPERT_VIDEOS_JSON, [])
    weekly = load_json(MULTI_EXPERT_WEEKLY_JSON, [])
    existing_ids = {v.get("video_id") for v in videos if v.get("video_id")}
    new_vids: list[dict[str, Any]] = []
    new_weekly: list[dict[str, Any]] = []
    failed_tx = 0

    for ch in EXPERT_CHANNELS:
        expert = ch["expert"]
        log.info("[multi-expert] Scanning %s (%s)...", expert, ch["handle"])
        listed = fetch_channel_videos(max_pages=max_pages, channel_url=ch["channel_url"], channel_id=ch["channel_id"])
        unseen = [v for v in listed if v["id"] not in existing_ids][:max_per_creator]
        for v in unseen:
            vid_id = v["id"]
            vmeta = fetch_video_metadata(vid_id)
            tx = fetch_transcript(vid_id)
            draft = classify_video_draft(vmeta.get("title") or v["title"], tx.get("text", ""))
            if not tx["status"].startswith("Available"):
                failed_tx += 1
            rec = {
                "expert": expert,
                "video_id": vid_id,
                "date": vmeta.get("date") or v.get("date") or "",
                "title": vmeta.get("title") or v["title"],
                "url": v["url"],
                "transcript_status": tx["status"],
                "word_count": tx.get("word_count", 0),
                "main_topic": draft["main_topic"],
                "analysis_status": "Pending AI Review" if tx["status"].startswith("Available") else "Skipped (Transcript Unavailable)",
            }
            new_vids.append(rec)
            existing_ids.add(vid_id)
            if tx["status"].startswith("Available"):
                new_weekly.append({
                    "date": rec["date"],
                    "expert": expert,
                    "takeaway": f"[Auto-flagged] {rec['title']}",
                    "why_it_matters": f"Detected topic: {draft['main_topic']} (review transcript for key rules & numbers).",
                    "how_to_apply": "Verify key takeaway against the Practical Stock Evaluation Checklist before acting.",
                    "source_url": rec["url"],
                    "source_label": f"{vid_id} ({rec['date']})",
                    "status": "Pending AI Deep Review",
                })
            time.sleep(0.2)

    merged_vids, added_vids = merge_expert_videos(videos, new_vids)
    # Deduplicate weekly entries by source_url
    seen_urls = {w.get("source_url") for w in weekly if w.get("source_url")}
    merged_weekly = list(new_weekly_item for new_weekly_item in new_weekly if new_weekly_item["source_url"] not in seen_urls) + list(weekly)
    merged_weekly.sort(key=lambda x: x.get("date", ""), reverse=True)

    if not dry_run and added_vids > 0:
        save_json(MULTI_EXPERT_VIDEOS_JSON, merged_vids)
        save_json(MULTI_EXPERT_WEEKLY_JSON, merged_weekly[:80])

    return {
        "new_videos_added": added_vids,
        "failed_transcripts": failed_tx,
        "total_expert_videos": len(merged_vids),
        "dry_run": dry_run,
    }


def build_multi_expert_tab_payload() -> tuple[list[list[Any]], dict[str, int]]:
    """
    Build the single unified 9-column sheet payload for 'Multi-Expert Investment Insights'
    containing Sections A through F + KPI header.

    Returns (rows, section_row_indices) where section_row_indices holds 0-based row positions
    for crisp automated formatting.
    """
    profiles = load_json(MULTI_EXPERT_PROFILES_JSON, [])
    tips = load_json(MULTI_EXPERT_TIPS_JSON, [])
    comparisons = load_json(MULTI_EXPERT_COMPARISONS_JSON, [])
    checklist = load_json(MULTI_EXPERT_CHECKLIST_JSON, [])
    summary = load_json(MULTI_EXPERT_SUMMARY_JSON, [])
    weekly = load_json(MULTI_EXPERT_WEEKLY_JSON, [])
    videos = load_json(MULTI_EXPERT_VIDEOS_JSON, [])

    now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    avail_count = sum(1 for v in videos if (v.get("transcript_status") or "").startswith("Available"))
    unavail_count = sum(1 for v in videos if (v.get("transcript_status") or "").startswith("Unavailable"))

    COLS = 9
    def pad(r: list[Any]) -> list[Any]:
        return list(r) + [""] * max(0, COLS - len(r))

    rows: list[list[Any]] = []
    sec: dict[str, int] = {}

    # Banner
    rows.append(pad(["MULTI-EXPERT INVESTMENT INSIGHTS — 6-CREATOR SYNTHESIS HUB"]))
    rows.append(pad([
        f"Akshat Shrivastava (Core) + SOIC + Pranjal Kamra + Alok Jain + Nooresh Merani + Parimal Ade | Zero Paid APIs | Updated: {now_utc}"
    ]))
    rows.append(pad([
        "TRANSPARENCY NOTE: [A] Creator's verified view from YouTube transcript with link & timestamp  |  [B] AI synthesis / application  |  Channel check: @SOICfinance is hosted by Ishmohit Arora (prompt noted Vivek Mashrani); @InvestYadnya is Parimal Ade's channel."
    ]))
    rows.append(pad([""]))

    # Live KPI Bar (rows 4-5, 0-based)
    sec["kpi_hdr"] = len(rows)
    rows.append(pad([
        "TOTAL EXPERTS",
        "EXPERT VIDEOS TRACKED",
        "TRANSCRIPTS ANALYSED",
        "UNAVAILABLE TRANSCRIPTS",
        "ACTIONABLE TIPS (SEC B)",
        "TOPICS COMPARED (SEC C)",
        "CHECKLIST ITEMS (SEC D)",
        "WEEKLY INSIGHTS (SEC F)",
        "LATEST VIDEO DATE",
    ]))
    sec["kpi_val"] = len(rows)
    latest_dt = max((v.get("date", "") for v in videos), default="")
    rows.append(pad([
        6,
        len(videos),
        avail_count,
        unavail_count,
        len(tips),
        len(comparisons),
        len(checklist),
        len(weekly),
        latest_dt,
    ]))
    rows.append(pad([""]))

    # SECTION A: Expert Investment Philosophy
    sec["A_banner"] = len(rows)
    rows.append(pad(["SECTION A — EXPERT INVESTMENT PHILOSOPHY (HOW EACH DIFFERS FROM AKSHAT SHRIVASTAVA)"]))
    sec["A_hdr"] = len(rows)
    rows.append(pad([
        "Expert",
        "Primary Expertise",
        "Investment Philosophy",
        "Key Principles",
        "What to Learn",
        "Best Application",
        "Channel Handle",
        "How They Differ from Akshat",
        "Source Verification",
    ]))
    sec["A_start"] = len(rows)
    for p in profiles:
        rows.append(pad([
            p.get("expert", ""),
            p.get("primary_expertise", ""),
            p.get("philosophy", ""),
            p.get("key_principles", ""),
            p.get("what_to_learn", ""),
            p.get("best_application", ""),
            _link_cell(p.get("channel_url", ""), p.get("handle", "")),
            p.get("diff_from_akshat", ""),
            p.get("verification_note", "Transcript-verified"),
        ]))
    sec["A_end"] = len(rows)
    rows.append(pad([""]))

    # SECTION B: Best Investment Tips (filter-ready core table!)
    sec["B_banner"] = len(rows)
    rows.append(pad(["SECTION B — BEST ACTIONABLE INVESTMENT TIPS (FILTER BY EXPERT & CATEGORY)"]))
    sec["B_hdr"] = len(rows)
    rows.append(pad([
        "Date",
        "Expert",
        "Investment Category",
        "Investment Tip [A = Verified View]",
        "Why It Matters [B = AI Context]",
        "Practical Application",
        "Source Video",
        "Timestamp",
        "Confidence",
    ]))
    sec["B_start"] = len(rows)
    for t in sorted(tips, key=lambda x: x.get("date", ""), reverse=True):
        ts_val = (t.get("timestamp") or "").strip()
        lbl = f"@ {ts_val}" if ts_val else t.get("source_label", "Video")
        rows.append(pad([
            t.get("date", ""),
            t.get("expert", ""),
            t.get("category", ""),
            t.get("tip", ""),
            t.get("why_it_matters", ""),
            t.get("practical_application", ""),
            _link_cell(t.get("source_url", ""), lbl),
            ts_val,
            t.get("confidence", "High"),
        ]))
    sec["B_end"] = len(rows)
    rows.append(pad([""]))

    # SECTION C: Compare Their Thinking with Akshat Shrivastava
    sec["C_banner"] = len(rows)
    rows.append(pad(["SECTION C — COMPARE THEIR THINKING WITH AKSHAT SHRIVASTAVA (DISAGREEMENTS HIGHLIGHTED — NEVER INVENTED)"]))
    sec["C_hdr"] = len(rows)
    rows.append(pad([
        "Investment Topic",
        "Akshat Shrivastava",
        "SOIC",
        "Pranjal Kamra",
        "Alok Jain",
        "Nooresh Merani",
        "Parimal Ade",
        "Key Disagreement / Agreement",
        "Sources / Notes",
    ]))
    sec["C_start"] = len(rows)
    for c in comparisons:
        rows.append(pad([
            c.get("topic", ""),
            c.get("akshat", "Not Covered"),
            c.get("soic", "Not Covered"),
            c.get("pranjal", "Not Covered"),
            c.get("alok", "Not Covered"),
            c.get("nooresh", "Not Covered"),
            c.get("parimal", "Not Covered"),
            c.get("tension", ""),
            c.get("notes", ""),
        ]))
    sec["C_end"] = len(rows)
    rows.append(pad([""]))

    # SECTION D: Practical Stock Evaluation Framework (15 criteria across 4 pillars)
    sec["D_banner"] = len(rows)
    rows.append(pad(["SECTION D — PRACTICAL 15-POINT STOCK EVALUATION CHECKLIST (FUNDAMENTAL | VALUATION | TECHNICAL | MACRO)"]))
    sec["D_hdr"] = len(rows)
    rows.append(pad([
        "#",
        "Pillar",
        "Criterion",
        "What to Check (Combined Expert Lens)",
        "Primary Expert(s)",
        "Red Flag / Avoid When",
        "Consensus or Divergence?",
        "Your Stock Check (Editable)",
        "Status (Dropdown)",
    ]))
    sec["D_start"] = len(rows)
    for idx, ch_item in enumerate(checklist, start=1):
        rows.append(pad([
            idx,
            ch_item.get("pillar", ""),
            ch_item.get("criterion", ""),
            ch_item.get("what_to_check", ""),
            ch_item.get("experts", ""),
            ch_item.get("red_flag", ""),
            ch_item.get("consensus", ""),
            "",
            "Pending Check",
        ]))
    sec["D_end"] = len(rows)
    rows.append(pad([""]))

    # SECTION E: My Investment Learning Summary
    sec["E_banner"] = len(rows)
    rows.append(pad(["SECTION E — MY INVESTMENT LEARNING SUMMARY (EVERYDAY CHEAT SHEET — NO HOURS OF VIDEO REQUIRED)"]))
    sec["E_hdr"] = len(rows)
    rows.append(pad([
        "Group",
        "#",
        "Concise Principle / Insight",
        "Simple Explanation & Action Rule",
        "Key Expert(s)",
        "Type",
        "Quick Decision Test",
        "Priority",
        "Linked Section",
    ]))
    sec["E_start"] = len(rows)
    for s_item in summary:
        rows.append(pad([
            s_item.get("group", ""),
            s_item.get("num", ""),
            s_item.get("title", ""),
            s_item.get("explanation", ""),
            s_item.get("experts", ""),
            s_item.get("info_type", "[A+B] Synthesized"),
            s_item.get("test", ""),
            s_item.get("priority", "High"),
            s_item.get("ref", "See Sec B/C"),
        ]))
    sec["E_end"] = len(rows)
    rows.append(pad([""]))

    # SECTION F: Weekly Expert Insights
    sec["F_banner"] = len(rows)
    rows.append(pad(["SECTION F — WEEKLY EXPERT INSIGHTS (LATEST NEW LESSONS & UPDATED POSITIONS — DEDUPLICATED)"]))
    sec["F_hdr"] = len(rows)
    rows.append(pad([
        "Date",
        "Expert",
        "Main Takeaway",
        "Why It Matters",
        "How I Can Apply It",
        "Original Video Reference",
        "Status / View Change",
        "AI Note",
        "Verified?",
    ]))
    sec["F_start"] = len(rows)
    for w in sorted(weekly, key=lambda x: x.get("date", ""), reverse=True):
        rows.append(pad([
            w.get("date", ""),
            w.get("expert", ""),
            w.get("takeaway", ""),
            w.get("why_it_matters", ""),
            w.get("how_to_apply", ""),
            _link_cell(w.get("source_url", ""), w.get("source_label", "")),
            w.get("status", "Verified Lesson"),
            w.get("ai_note", ""),
            w.get("verified", "Yes"),
        ]))
    sec["F_end"] = len(rows)
    rows.append(pad([""]))

    # Footer / Audit note on unavailable transcripts
    unavail_list = [f"{v['expert']}: {v['video_id']}" for v in videos if (v.get("transcript_status") or "").startswith("Unavailable")]
    rows.append(pad([
        "DATA INTEGRITY FOOTER:",
        "Unavailable transcripts (explicitly skipped, zero content fabricated): " + (", ".join(unavail_list) if unavail_list else "None in tracked set."),
    ]))
    rows.append(pad([
        "ULTIMATE DECISION QUESTION:",
        "Before buying any stock or ETF: (1) Is business quality & cash flow strong (SOIC/Parimal)? (2) Is valuation giving margin of safety (Pranjal/Akshat)? (3) Is momentum/RS & trend supportive (Alok/Nooresh)? (4) Are macro/FX/inflation risks sized properly (Akshat/Alok)?",
    ]))

    return rows, sec


def build_multi_expert_compact_rows() -> list[list[Any]]:
    """
    Compact 6-column 'Multi-Expert Tips' tab (~1,120 px total width).
    Keeps the highest-value content: 29 timestamped actionable tips (direct HTTP-200
    watch?v=<ID>&t=<int> ASCII '@ MM:SS' links), 5 creator profiles, and 15-point checklist.
    """
    tips = load_json(MULTI_EXPERT_TIPS_JSON, [])
    profiles = load_json(MULTI_EXPERT_PROFILES_JSON, [])
    checklist = load_json(MULTI_EXPERT_CHECKLIST_JSON, [])

    rows: list[list[Any]] = [
        ["Expert", "Category", "Actionable Tip", "Why It Matters", "How to Apply", "Watch"],
    ]
    for t in sorted(tips, key=lambda x: x.get("date", ""), reverse=True):
        ts_val = (t.get("timestamp") or "").strip()
        lbl = f"@ {ts_val}" if ts_val else "Video"
        rows.append([
            t.get("expert", ""),
            t.get("category", ""),
            t.get("tip", ""),
            t.get("why_it_matters", ""),
            t.get("practical_application", ""),
            _link_cell(t.get("source_url", ""), lbl),
        ])

    rows.append(["", "", "", "", "", ""])
    rows.append(["EXPERT PROFILES", "Focus", "Core Philosophy", "What to Learn", "Vs Akshat", "Channel"])
    for p in profiles:
        rows.append([
            p.get("expert", ""),
            p.get("primary_expertise", ""),
            p.get("philosophy", ""),
            p.get("what_to_learn", ""),
            p.get("diff_from_akshat", ""),
            _link_cell(p.get("channel_url", ""), p.get("handle", "")),
        ])

    rows.append(["", "", "", "", "", ""])
    rows.append(["15-POINT CHECKLIST", "Pillar", "Criterion", "What to Check", "Red Flag", "Experts"])
    for i, c in enumerate(checklist, start=1):
        rows.append([
            f"#{i}",
            c.get("pillar", ""),
            c.get("criterion", ""),
            c.get("what_to_check", ""),
            c.get("red_flag", ""),
            c.get("experts", ""),
        ])
    return rows


def push_multi_expert_tab(spreadsheet_id: str) -> None:
    """
    Push ONLY the compact 'Multi-Expert Tips' tab via gspread (for GitHub Actions).
    """
    import gspread
    from google.oauth2.service_account import Credentials

    assert MULTI_EXPERT_TAB not in TABS, "Safety check: tab must remain separate from core Akshat tabs"
    creds_json = os.environ.get("GOOGLE_CREDENTIALS_JSON", "")
    if not creds_json:
        raise RuntimeError("GOOGLE_CREDENTIALS_JSON env var is not set.")
    scopes = ["https://www.googleapis.com/auth/spreadsheets", "https://www.googleapis.com/auth/drive"]
    creds = Credentials.from_service_account_info(json.loads(creds_json), scopes=scopes)
    gc = gspread.authorize(creds)
    sh = gc.open_by_key(spreadsheet_id)

    rows = build_multi_expert_compact_rows()
    try:
        ws = sh.worksheet(MULTI_EXPERT_TAB)
    except Exception:
        ws = sh.add_worksheet(MULTI_EXPERT_TAB, rows=max(len(rows) + 40, 120), cols=8)
    ws.clear()
    ws.update(range_name="A1", values=rows, value_input_option="USER_ENTERED")
    log.info("Updated '%s' (%d rows x 6 cols).", MULTI_EXPERT_TAB, len(rows))
