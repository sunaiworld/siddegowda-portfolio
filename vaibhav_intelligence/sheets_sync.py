"""Google Sheets payload builder, formatter, and gspread sync adapter.

Compact, laptop-screen-friendly 4-tab layout (no sideways scrolling):
  1. Prompt Library       (6 compact cols — copy-ready prompts & watch links)
  2. AI Updates & Tools   (5 compact cols — latest AI features + tools combined)
  3. Video Library        (6 compact cols — Video Title+URL merged via HYPERLINK)
  4. Learning Dashboard   (4 compact cols — live formula KPIs & breakdowns)

Full audit metadata (video_id, published_date, date_analysed, analysis_status,
prompt_id, timestamp, tags, prompt_source_type, verification_date, history[])
remains preserved inside data/vaibhav_intelligence/*.json for deduplication and
daily GitHub Actions monitoring.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any

from vaibhav_intelligence.config import (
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


def _extract_youtube_id(url: str) -> str:
    """Extract canonical 11-char YouTube video ID from youtu.be or youtube.com URLs."""
    import re
    m = re.search(r"(?:youtu\.be/|youtube\.com/(?:watch\?.*?v=|embed/|shorts/))([A-Za-z0-9_-]{11})", url or "")
    return m.group(1) if m else ""


def _timestamped_url(url: str, ts: str) -> str:
    """
    Build a direct HTTP-200 YouTube watch URL with integer seconds (`&t=139`),
    avoiding `youtu.be/... ?t=139s` 303 redirects that reset playback to 0:00
    in several browsers and mobile clients.
    """
    if not url or not ts or "youtu" not in url:
        return url
    vid_id = _extract_youtube_id(url)
    first_ts = ts.split("-")[0].split("–")[0].strip()
    parts = [int(x) for x in first_ts.split(":") if x.isdigit()]
    if len(parts) == 2:
        secs = parts[0] * 60 + parts[1]
    elif len(parts) == 3:
        secs = parts[0] * 3600 + parts[1] * 60 + parts[2]
    else:
        return f"https://www.youtube.com/watch?v={vid_id}" if vid_id else url
    if vid_id:
        return f"https://www.youtube.com/watch?v={vid_id}&t={secs}"
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}t={secs}"


def _shorten(text: str, max_len: int = 240) -> str:
    s = " ".join((text or "").split())
    if len(s) <= max_len:
        return s
    return s[: max_len - 1].rstrip() + "…"


# ---------- Tab builders ----------

def build_video_library_rows(kb: KnowledgeBase) -> list[list[Any]]:
    """
    Compact 6-column Video Library (~1,150 px total width).
    Removed per user request: Video ID, Published Date, Date Analysed, Analysis Status.
    Video Title and Video URL merged into one hyperlinked 'Video' column.
    """
    header = [
        "Video",
        "Category",
        "Key Takeaways",
        "New AI Features",
        "Tools",
        "Prompts",
    ]
    rows: list[list[Any]] = [header]
    prompt_counts: dict[str, int] = {}
    for p in kb.prompts:
        u = str(p.get("video_url", "")).strip()
        if u:
            prompt_counts[u] = prompt_counts.get(u, 0) + 1

    for v in sorted(kb.videos, key=lambda x: x.get("published_date", ""), reverse=True):
        url = v.get("video_url", "")
        title = v.get("video_title", url)
        live_p_count = prompt_counts.get(url, int(v.get("number_of_prompts", 0) or 0))
        rows.append([
            _safe_hyperlink(url, title),
            v.get("category", ""),
            v.get("key_takeaways", ""),
            v.get("new_ai_features", ""),
            v.get("tools_mentioned", ""),
            live_p_count,
        ])
    return rows


def build_prompt_library_rows(kb: KnowledgeBase) -> list[list[Any]]:
    """
    Compact 6-column Prompt Library (~1,130 px total width).
    Removed per user request: Prompt ID, Timestamp, Video Title, Tags,
    Prompt Source Type, Verification Date.
    """
    header = [
        "Prompt Title",
        "Copy-Ready Prompt",
        "Original (From Video)",
        "AI Tool",
        "How to Use",
        "Watch",
    ]
    rows: list[list[Any]] = [header]
    for p in kb.prompts:
        url = p.get("video_url", "")
        ts = p.get("timestamp", "")
        ts_link = _timestamped_url(url, ts)
        watch_label = f"@ {ts}" if ts else "Video"
        rows.append([
            p.get("prompt_title", ""),
            p.get("improved_prompt", ""),
            p.get("original_prompt", ""),
            p.get("ai_tool", ""),
            p.get("how_to_use", ""),
            _safe_hyperlink(ts_link, watch_label) if url else "",
        ])
    return rows


def build_updates_and_tools_rows(kb: KnowledgeBase) -> list[list[Any]]:
    """
    Combined 'AI Updates & Tools' tab (5 compact cols, ~1,150 px total width).
    Merges 'AI Updates & Features' and 'Tools & Resources' into one filterable tab.
    """
    header = [
        "Type",
        "Tool / Name",
        "What's New / Purpose",
        "Use Case & Limits / Pricing",
        "Source / Link",
    ]
    rows: list[list[Any]] = [header]

    # Latest AI features first (newest date first)
    for f in sorted(kb.features, key=lambda x: x.get("date", ""), reverse=True):
        use_parts = []
        if f.get("practical_use_case"):
            use_parts.append(f"Use: {f['practical_use_case']}")
        if f.get("limitations"):
            use_parts.append(f"Limit: {f['limitations']}")
        src_url = f.get("video_url", "")
        ts = f.get("timestamp", "")
        src_link = _timestamped_url(src_url, ts)
        src_label = f"{f.get('date', '')} @ {ts}" if ts else f.get("date", "Video")
        rows.append([
            "Update",
            f"{f.get('ai_tool', '')}: {f.get('feature_name', '')}",
            f.get("what_changed", "") or f.get("new_capability", ""),
            " | ".join(use_parts),
            _safe_hyperlink(src_link, src_label) if src_url else src_label,
        ])

    # Tools & Resources directly below (filterable via Type = 'Tool')
    for t in kb.tools:
        url = t.get("website_url", "")
        detail_parts = []
        if t.get("pricing"):
            detail_parts.append(f"Price: {t['pricing']}")
        if t.get("main_features"):
            detail_parts.append(t["main_features"])
        rows.append([
            "Tool",
            t.get("tool_name", ""),
            t.get("purpose", ""),
            " | ".join(detail_parts),
            _safe_hyperlink(url, "Open site") if url else "",
        ])

    return rows


def build_dashboard_rows(kb: KnowledgeBase) -> list[list[Any]]:
    """Compact 4-column Learning Dashboard (~760 px wide, zero sideways scroll)."""
    updated_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    rows: list[list[Any]] = [
        ["VAIBHAV SISINTY – AI UPDATES DASHBOARD", "", "", ""],
        [f"@vaibhavsisinty  |  Updated: {updated_str}", "", "", ""],
        ["", "", "", ""],
        ["VIDEOS", "PROMPTS", "AI UPDATES", "TOOLS"],
        [
            "=COUNTA('Video Library'!A2:A500)",
            "=COUNTA('Prompt Library'!A2:A1000)",
            '=COUNTIF(\'AI Updates & Tools\'!A2:A1000,"Update")',
            '=COUNTIF(\'AI Updates & Tools\'!A2:A1000,"Tool")',
        ],
        ["", "", "", ""],
        ["PROMPTS BY PLATFORM", "Count", "AI UPDATES BY TOOL", "Count"],
        ["Claude", '=COUNTIF(\'Prompt Library\'!$D$2:$D$1000,"Claude")', "Claude", '=COUNTIFS(\'AI Updates & Tools\'!$A$2:$A$1000,"Update",\'AI Updates & Tools\'!$B$2:$B$1000,"Claude:*")'],
        ["Claude Code", '=COUNTIF(\'Prompt Library\'!$D$2:$D$1000,"Claude Code")', "Claude Code", '=COUNTIFS(\'AI Updates & Tools\'!$A$2:$A$1000,"Update",\'AI Updates & Tools\'!$B$2:$B$1000,"Claude Code:*")'],
        ["Claude Duet", '=COUNTIF(\'Prompt Library\'!$D$2:$D$1000,"Claude Duet")', "Claude Duet", '=COUNTIFS(\'AI Updates & Tools\'!$A$2:$A$1000,"Update",\'AI Updates & Tools\'!$B$2:$B$1000,"Claude Duet:*")'],
        ["Gemini", '=COUNTIF(\'Prompt Library\'!$D$2:$D$1000,"Gemini")', "Gemini", '=COUNTIFS(\'AI Updates & Tools\'!$A$2:$A$1000,"Update",\'AI Updates & Tools\'!$B$2:$B$1000,"Gemini:*")'],
        ["Google Antigravity", '=COUNTIF(\'Prompt Library\'!$D$2:$D$1000,"Google Antigravity")', "Google Antigravity", '=COUNTIFS(\'AI Updates & Tools\'!$A$2:$A$1000,"Update",\'AI Updates & Tools\'!$B$2:$B$1000,"Google Antigravity:*")'],
        ["ChatGPT / Cross-Tool", '=COUNTIF(\'Prompt Library\'!$D$2:$D$1000,"*ChatGPT*")', "ChatGPT", '=COUNTIFS(\'AI Updates & Tools\'!$A$2:$A$1000,"Update",\'AI Updates & Tools\'!$B$2:$B$1000,"ChatGPT:*")'],
        ["Other", '=COUNTIF(\'Prompt Library\'!$D$2:$D$1000,"Other")', "Other", '=COUNTIFS(\'AI Updates & Tools\'!$A$2:$A$1000,"Update",\'AI Updates & Tools\'!$B$2:$B$1000,"Other:*")'],
        ["Total", "=SUM(B8:B14)", "Total", "=SUM(D8:D14)"],
        ["", "", "", ""],
        ["LATEST AI DEVELOPMENTS", "Summary", "Date / Jump", "Check"],
    ]

    latest_features = sorted(kb.features, key=lambda x: x.get("date", ""), reverse=True)[:10]
    for idx, f in enumerate(latest_features):
        src_url = f.get("video_url", "")
        ts = f.get("timestamp", "")
        link = _timestamped_url(src_url, ts)
        check_val = '=IF(AND(B15=B5,D15=C5),"OK","CHECK")' if idx == 0 else ""
        src_label = f"{f.get('date', '')} @ {ts}" if ts else f.get("date", "Video")
        rows.append([
            f"{f.get('ai_tool', '')}: {_shorten(f.get('feature_name', ''), 48)}",
            _shorten(f.get("what_changed", ""), 140),
            _safe_hyperlink(link, src_label) if src_url else f.get("date", ""),
            check_val,
        ])

    return rows


def build_all_tabs(kb: KnowledgeBase) -> dict[str, list[list[Any]]]:
    """Return mapping of tab name -> 2D matrix of cell values/formulas."""
    return {
        "Prompt Library": build_prompt_library_rows(kb),
        "AI Updates & Tools": build_updates_and_tools_rows(kb),
        "Video Library": build_video_library_rows(kb),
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
    """Push all 4 compact tabs to the existing Google Spreadsheet via gspread."""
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
            ws = sh.add_worksheet(title=tab_name, rows=max(len(rows) + 50, 200), cols=12)
        ws.clear()
        ws.update(values=rows, range_name="A1", value_input_option="USER_ENTERED")
        counts[tab_name] = len(rows) - 1 if tab_name != "Learning Dashboard" else len(rows)
        log.info("Synced tab '%s' (%d rows) -> %s", tab_name, len(rows), SPREADSHEET_NAME)

    return counts
