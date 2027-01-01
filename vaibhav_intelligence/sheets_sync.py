"""Google Sheets payload builder, formatter, and gspread sync adapter.

Supports:
1. Direct gspread sync (using GOOGLE_CREDENTIALS_JSON env var or service-account file)
   for GitHub Actions and headless daily runs.
2. Exporting exact batch JSON payloads for the `gsheets` CLI.

Safety:
- Strictly targets the single configured spreadsheet ID.
- Never creates a new spreadsheet per video.
- Never deletes existing spreadsheet rows blindly (full deterministic rebuild from
  history-preserving JSON knowledge base).
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any

from vaibhav_intelligence.config import (
    KNOWN_SHEET_IDS,
    SPREADSHEET_NAME,
    TABS,
    get_spreadsheet_id,
)
from vaibhav_intelligence.logger import get_logger
from vaibhav_intelligence.storage import KnowledgeBase

log = get_logger()


def _safe_hyperlink(url: str, label: str = "") -> str:
    clean_url = (url or "").strip()
    if not clean_url.startswith(("http://", "https://")):
        return clean_url
    safe_url = clean_url.replace('"', '""')
    safe_lbl = (label or clean_url).replace('"', '""')
    return f'=HYPERLINK("{safe_url}", "{safe_lbl}")'


# ---------- Tab builders ----------

def build_video_library_rows(kb: KnowledgeBase) -> list[list[Any]]:
    header = [
        "Video ID",
        "Video Title",
        "Video URL",
        "Published Date",
        "Date Analysed",
        "Category",
        "Main Topic",
        "Key Takeaways",
        "New AI Features",
        "Tools Mentioned",
        "Number of Prompts",
        "Analysis Status",
    ]
    rows: list[list[Any]] = [header]
    prompt_counts: dict[str, int] = {}
    for p in kb.prompts:
        u = str(p.get("video_url", "")).strip()
        if u:
            prompt_counts[u] = prompt_counts.get(u, 0) + 1

    for v in sorted(kb.videos, key=lambda x: x.get("published_date", ""), reverse=True):
        url = v.get("video_url", "")
        vid_id = v.get("video_id", "")
        # Keep stored prompt count or live count from Prompt Library, whichever is accurate
        live_p_count = prompt_counts.get(url, int(v.get("number_of_prompts", 0) or 0))
        rows.append([
            vid_id,
            v.get("video_title", ""),
            _safe_hyperlink(url, url),
            v.get("published_date", ""),
            v.get("date_analysed", ""),
            v.get("category", ""),
            v.get("main_topic", ""),
            v.get("key_takeaways", ""),
            v.get("new_ai_features", ""),
            v.get("tools_mentioned", ""),
            live_p_count,
            v.get("analysis_status", "Pending"),
        ])
    return rows


def build_prompt_library_rows(kb: KnowledgeBase) -> list[list[Any]]:
    header = [
        "Prompt ID",
        "Prompt Title",
        "Original Prompt",
        "Improved Prompt",
        "Purpose",
        "AI Tool",
        "Category",
        "How to Use",
        "Expected Output",
        "Timestamp",
        "Video Title",
        "Video URL",
        "Tags",
        "Prompt Source Type",
        "Verification Date",
    ]
    rows: list[list[Any]] = [header]
    for p in kb.prompts:
        url = p.get("video_url", "")
        ts = p.get("timestamp", "")
        # Build timestamped YouTube link when possible
        ts_link = url
        if url and ts and "youtu" in url and "&t=" not in url and "?t=" not in url:
            parts = [int(x) for x in ts.split("-")[0].split("–")[0].strip().split(":") if x.isdigit()]
            if len(parts) == 2:
                secs = parts[0] * 60 + parts[1]
                sep = "&" if "?" in url else "?"
                ts_link = f"{url}{sep}t={secs}s"
            elif len(parts) == 3:
                secs = parts[0] * 3600 + parts[1] * 60 + parts[2]
                sep = "&" if "?" in url else "?"
                ts_link = f"{url}{sep}t={secs}s"
        rows.append([
            p.get("prompt_id", ""),
            p.get("prompt_title", ""),
            p.get("original_prompt", ""),
            p.get("improved_prompt", ""),
            p.get("purpose", ""),
            p.get("ai_tool", ""),
            p.get("category", ""),
            p.get("how_to_use", ""),
            p.get("expected_output", ""),
            ts,
            p.get("video_title", ""),
            _safe_hyperlink(ts_link, f"Watch @ {ts}" if ts else url),
            p.get("tags", ""),
            p.get("prompt_source_type", ""),
            p.get("verification_date", ""),
        ])
    return rows


def build_features_rows(kb: KnowledgeBase) -> list[list[Any]]:
    header = [
        "Date",
        "AI Tool",
        "Feature Name",
        "What Changed",
        "Previous Capability",
        "New Capability",
        "Practical Use Case",
        "Limitations",
        "Video Source",
        "Timestamp",
        "Verification Source",
        "Verified Date",
        "Update History Count",
    ]
    rows: list[list[Any]] = [header]
    for f in kb.features:
        src_url = f.get("video_url", "")
        src_label = f.get("video_source", src_url)
        src_cell = _safe_hyperlink(src_url, src_label) if src_url else src_label
        rows.append([
            f.get("date", ""),
            f.get("ai_tool", ""),
            f.get("feature_name", ""),
            f.get("what_changed", ""),
            f.get("previous_capability", ""),
            f.get("new_capability", ""),
            f.get("practical_use_case", ""),
            f.get("limitations", ""),
            src_cell,
            f.get("timestamp", ""),
            f.get("verification_status", ""),
            f.get("verified_date", ""),
            len(f.get("history", []) or []),
        ])
    return rows


def build_tools_rows(kb: KnowledgeBase) -> list[list[Any]]:
    header = [
        "Tool Name",
        "Website URL",
        "Purpose",
        "Main Features",
        "Pricing",
        "Alternative Tools",
        "Source Video",
        "Category",
        "Video Mentions",
        "Prompt References",
    ]
    rows: list[list[Any]] = [header]
    for idx, t in enumerate(kb.tools, start=2):
        url = t.get("website_url", "")
        src_list = t.get("source_videos") or ([t.get("source_video", "")] if t.get("source_video") else [])
        mention_count = len([s for s in src_list if s])
        rows.append([
            t.get("tool_name", ""),
            _safe_hyperlink(url, url) if url else "",
            t.get("purpose", ""),
            t.get("main_features", ""),
            t.get("pricing", "Unknown"),
            t.get("alternative_tools", ""),
            t.get("source_video", ""),
            t.get("category", ""),
            mention_count,
            f'=COUNTIF(\'Prompt Library\'!$F$2:$F$1000, A{idx})',
        ])
    return rows


def build_dashboard_rows(kb: KnowledgeBase) -> list[list[Any]]:
    """Build dynamic Learning Dashboard powered by live Google Sheets formulas."""
    updated_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    months = sorted(
        {str(v.get("published_date", ""))[:7] for v in kb.videos if len(str(v.get("published_date", ""))) >= 7},
        reverse=True,
    )
    if not months:
        months = [datetime.now(timezone.utc).strftime("%Y-%m")]

    # Collect unique categories for prompts
    prompt_cats = sorted({str(p.get("category", "Other")) for p in kb.prompts if p.get("category")})
    if not prompt_cats:
        prompt_cats = ["Automation", "Research", "Productivity", "Coding"]

    rows: list[list[Any]] = [
        ["VAIBHAV SISINTY – AI UPDATES & PROMPT LIBRARY DASHBOARD", "", "", "", "", ""],
        [f"Channel: @vaibhavsisinty (UClXAalunTPaX1YV185DWUeg)  |  Last Synced: {updated_str}", "", "", "", "", ""],
        ["", "", "", "", "", ""],
        # KPI Summary Row
        ["TOTAL VIDEOS ANALYSED", "COMPLETED VIDEOS", "PENDING / RETRY", "TOTAL PROMPTS", "AI TOOLS DISCOVERED", "FEATURES DOCUMENTED"],
        [
            "=COUNTA('Video Library'!A2:A500)",
            '=COUNTIF(\'Video Library\'!L2:L500,"Completed")',
            '=COUNTIF(\'Video Library\'!L2:L500,"Pending")',
            "=COUNTA('Prompt Library'!A2:A1000)",
            "=COUNTA('Tools & Resources'!A2:A500)",
            "=COUNTA('AI Updates & Features'!C2:C1000)",
        ],
        ["", "", "", "", "", ""],
        # Section 1: Prompts by AI Platform & Source Integrity (Rows 7-15)
        ["PROMPTS BY AI PLATFORM", "Count", "", "PROMPTS BY SOURCE TYPE", "Count", ""],
        ["Claude (Chat & Projects)", '=COUNTIF(\'Prompt Library\'!$F$2:$F$1000,"Claude")', "", "Exact (Spoken / Command)", '=COUNTIF(\'Prompt Library\'!$N$2:$N$1000,"Exact (Spoken)")', ""],
        ["Claude Code", '=COUNTIF(\'Prompt Library\'!$F$2:$F$1000,"Claude Code")', "", "Exact Core + Context", '=COUNTIF(\'Prompt Library\'!$N$2:$N$1000,"Exact Core + Context")', ""],
        ["Claude Duet", '=COUNTIF(\'Prompt Library\'!$F$2:$F$1000,"Claude Duet")', "", "Reconstructed from Demo", '=COUNTIF(\'Prompt Library\'!$N$2:$N$1000,"Reconstructed from Demo")', ""],
        ["Gemini", '=COUNTIF(\'Prompt Library\'!$F$2:$F$1000,"Gemini")', "", "Auto-Detected (Pending Review)", '=COUNTIF(\'Prompt Library\'!$N$2:$N$1000,"Exact Candidate*")', ""],
        ["Google Antigravity", '=COUNTIF(\'Prompt Library\'!$F$2:$F$1000,"Google Antigravity")', "", "Total Verified Prompts", '=SUM(E8:E11)', ""],
        ["ChatGPT / Cross-Tool", '=COUNTIF(\'Prompt Library\'!$F$2:$F$1000,"*ChatGPT*")', "", "Check: Matches Total Prompts", '=IF(E12=D5,"OK","CHECK")', ""],
        ["Other", '=COUNTIF(\'Prompt Library\'!$F$2:$F$1000,"Other")', "", "", "", ""],
        ["Total Platform Prompts", '=SUM(B8:B14)', "", "Check: Matches Total Prompts", '=IF(B15=D5,"OK","CHECK")', ""],
        ["", "", "", "", "", ""],
        # Section 2: Videos by Month & Features by Verification/Status (starts Row 13)
        ["VIDEOS BY MONTH", "Videos", "", "NEW FEATURES BY AI TOOL", "Count", ""],
    ]

    # Add up to 6 months on the left, key AI tool feature counts on the right
    feature_tools = ["Claude", "Claude Code", "Claude Duet", "Gemini", "Google Antigravity", "ChatGPT", "Other"]
    max_pair = max(len(months[:6]), len(feature_tools))
    for i in range(max_pair):
        left_lbl = months[i] if i < len(months[:6]) else ""
        left_val = (
            f'=SUMPRODUCT(--(LEFT(\'Video Library\'!$D$2:$D$500,7)="{left_lbl}"))'
            if left_lbl
            else ""
        )
        right_lbl = feature_tools[i] if i < len(feature_tools) else ""
        right_val = (
            f'=COUNTIF(\'AI Updates & Features\'!$B$2:$B$1000,"{right_lbl}")'
            if right_lbl
            else ""
        )
        rows.append([left_lbl, left_val, "", right_lbl, right_val, ""])

    rows.append(["", "", "", "", "", ""])
    rows.append(["PROMPTS BY CATEGORY", "Count", "", "TOP AI TOOLS (BY REFS)", "Video Mentions", "Prompt Refs"])

    max_cat_tool = max(len(prompt_cats), min(len(kb.tools), 12))
    sorted_tools_idx = sorted(
        range(len(kb.tools)),
        key=lambda i: (
            len(kb.tools[i].get("source_videos") or [1]),
            1 if "claude" in str(kb.tools[i].get("tool_name", "")).lower() else 0,
        ),
        reverse=True,
    )
    for i in range(max_cat_tool):
        c_lbl = prompt_cats[i] if i < len(prompt_cats) else ""
        c_val = f'=COUNTIF(\'Prompt Library\'!$G$2:$G$1000,"{c_lbl}")' if c_lbl else ""
        if i < len(sorted_tools_idx) and i < 12:
            sheet_row = sorted_tools_idx[i] + 2
            t_lbl = f"='Tools & Resources'!A{sheet_row}"
            t_vid = f"='Tools & Resources'!I{sheet_row}"
            t_prm = f"='Tools & Resources'!J{sheet_row}"
        else:
            t_lbl = t_vid = t_prm = ""
        rows.append([c_lbl, c_val, "", t_lbl, t_vid, t_prm])

    rows.append(["", "", "", "", "", ""])
    rows.append(["LATEST AI DEVELOPMENTS (DEC 2026+)", "AI Tool", "Date", "Summary", "Timestamp", "Verified"])
    # Link dynamically to the latest 10 feature rows prioritizing Dec 2026 new releases
    latest_indices = sorted(
        range(len(kb.features)),
        key=lambda i: (
            kb.features[i].get("date", ""),
            1 if "new" in str(kb.features[i].get("what_changed", "")).lower() or "december 2026" in str(kb.features[i].get("what_changed", "")).lower() else 0,
        ),
        reverse=True,
    )[:10]
    for idx in latest_indices:
        sr = idx + 2
        rows.append([
            f"='AI Updates & Features'!C{sr}",
            f"='AI Updates & Features'!B{sr}",
            f"='AI Updates & Features'!A{sr}",
            f"='AI Updates & Features'!D{sr}",
            f"='AI Updates & Features'!J{sr}",
            f"='AI Updates & Features'!L{sr}",
        ])

    return rows


def build_all_tabs(kb: KnowledgeBase) -> dict[str, list[list[Any]]]:
    """Return mapping of tab name -> 2D matrix of cell values/formulas."""
    return {
        "Video Library": build_video_library_rows(kb),
        "Prompt Library": build_prompt_library_rows(kb),
        "AI Updates & Features": build_features_rows(kb),
        "Tools & Resources": build_tools_rows(kb),
        "Learning Dashboard": build_dashboard_rows(kb),
    }


def export_gsheets_batch_json(kb: KnowledgeBase, output_path: str) -> str:
    """Export simplified batch JSON file compatible with `gsheets mutate batch`."""
    tabs = build_all_tabs(kb)
    ops: list[dict[str, Any]] = []
    for tab_name in TABS:
        data = tabs[tab_name]
        ops.append({"op": "clear", "range": f"'{tab_name}'!A1:P1000"})
        ops.append({"op": "write", "range": f"'{tab_name}'!A1", "data": data})
    os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as fh:
        json.dump(ops, fh, indent=2, ensure_ascii=False)
    log.info("Exported gsheets batch JSON (%d ops) to %s", len(ops), output_path)
    return output_path


def _get_gspread_client(credentials_path: str | None = None):
    import gspread
    from google.oauth2.service_account import Credentials

    scopes = [
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/drive",
    ]
    raw_json = os.environ.get("GOOGLE_CREDENTIALS_JSON", "").strip()
    if raw_json:
        info = json.loads(raw_json)
        creds = Credentials.from_service_account_info(info, scopes=scopes)
        return gspread.authorize(creds)
    if credentials_path and os.path.exists(credentials_path):
        creds = Credentials.from_service_account_file(credentials_path, scopes=scopes)
        return gspread.authorize(creds)
    raise RuntimeError(
        "No Google credentials found. Set GOOGLE_CREDENTIALS_JSON env var "
        "or pass --credentials path/to/service-account.json."
    )


def push_to_google_sheets(
    kb: KnowledgeBase,
    spreadsheet_id: str | None = None,
    credentials_path: str | None = None,
) -> dict[str, int]:
    """Push all 5 tabs to the existing Google Spreadsheet via gspread (USER_ENTERED)."""
    sid = (spreadsheet_id or get_spreadsheet_id()).strip()
    client = _get_gspread_client(credentials_path)
    sh = client.open_by_key(sid)
    tabs = build_all_tabs(kb)
    counts: dict[str, int] = {}

    for tab_name in TABS:
        rows = tabs[tab_name]
        try:
            ws = sh.worksheet(tab_name)
        except Exception:
            ws = sh.add_worksheet(title=tab_name, rows=max(len(rows) + 50, 200), cols=20)
        ws.clear()
        ws.update(values=rows, range_name="A1", value_input_option="USER_ENTERED")
        counts[tab_name] = len(rows) - 1 if tab_name != "Learning Dashboard" else len(rows)
        log.info("Synced tab '%s' (%d rows) -> %s", tab_name, len(rows), SPREADSHEET_NAME)

    return counts
