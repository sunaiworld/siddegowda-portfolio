"""End-to-end orchestration pipeline for Vaibhav Sisinty – AI Updates."""

from __future__ import annotations

from typing import Any

from vaibhav_intelligence.config import CHANNEL_RSS_URL, get_spreadsheet_id
from vaibhav_intelligence.dedup import (
    add_prompt_if_new,
    find_video,
    upsert_feature,
    upsert_tool,
    upsert_video,
)
from vaibhav_intelligence.extractor import extract_draft_from_video
from vaibhav_intelligence.logger import get_logger
from vaibhav_intelligence.sheets_sync import export_gsheets_batch_json, push_to_google_sheets
from vaibhav_intelligence.storage import KnowledgeBase, utc_now_iso
from vaibhav_intelligence.youtube_monitor import (
    fetch_rss_videos,
    fetch_transcript_with_retry,
    fetch_video_metadata,
)

log = get_logger()


def ingest_video(
    kb: KnowledgeBase,
    video_id: str,
    title_hint: str = "",
    published_hint: str = "",
    dry_run: bool = False,
    force_retry_pending: bool = False,
) -> dict[str, Any]:
    """
    Process a single YouTube video ID with strict duplicate prevention.
    Returns summary dict of actions taken.
    """
    existing = find_video(kb, video_id)
    if existing is not None:
        status = str(existing.get("analysis_status", "")).lower()
        if status == "completed":
            log.info("Skipping already-completed video %s (%s)", video_id, existing.get("video_title", ""))
            return {"video_id": video_id, "action": "skipped_duplicate", "reason": "already_completed"}
        if status == "pending" and not force_retry_pending:
            log.info("Skipping existing Pending video %s (use --retry-pending to re-try)", video_id)
            return {"video_id": video_id, "action": "skipped_pending", "reason": "awaiting_retry"}

    meta = fetch_video_metadata(video_id)
    if not meta.get("title") and title_hint:
        meta["title"] = title_hint
    if not meta.get("published_date") and published_hint:
        meta["published_date"] = published_hint

    transcript = fetch_transcript_with_retry(video_id)
    extracted = extract_draft_from_video(meta, transcript)

    if dry_run:
        return {
            "video_id": video_id,
            "action": "dry_run",
            "title": meta.get("title", ""),
            "transcript_status": transcript.get("status", ""),
            "prompts_detected": len(extracted["prompts"]),
            "tools_detected": len(extracted["tools"]),
        }

    v_action, _ = upsert_video(kb, extracted["video"])
    p_added = p_dups = 0
    for p in extracted["prompts"]:
        act, _ = add_prompt_if_new(kb, p)
        if act == "inserted":
            p_added += 1
        else:
            p_dups += 1

    f_added = f_updated = 0
    for f in extracted["features"]:
        act, _ = upsert_feature(kb, f)
        if act == "inserted":
            f_added += 1
        elif act == "updated_with_history":
            f_updated += 1

    t_added = t_merged = 0
    for t in extracted["tools"]:
        act, _ = upsert_tool(kb, t)
        if act == "inserted":
            t_added += 1
        else:
            t_merged += 1

    return {
        "video_id": video_id,
        "action": v_action,
        "title": extracted["video"].get("video_title", ""),
        "analysis_status": extracted["video"].get("analysis_status", ""),
        "transcript_status": transcript.get("status", ""),
        "prompts_added": p_added,
        "prompts_deduped": p_dups,
        "features_added": f_added,
        "features_updated": f_updated,
        "tools_added": t_added,
        "tools_merged": t_merged,
    }


def check_channel_for_new_videos(
    kb: KnowledgeBase,
    rss_url: str = CHANNEL_RSS_URL,
    max_new: int = 5,
    dry_run: bool = False,
    retry_pending: bool = False,
) -> list[dict[str, Any]]:
    """
    Poll Vaibhav Sisinty's public YouTube RSS feed and ingest unseen videos.
    Never processes already-completed videos twice.
    """
    feed_videos = fetch_rss_videos(rss_url=rss_url)
    results: list[dict[str, Any]] = []
    processed = 0

    for item in feed_videos:
        vid_id = item["video_id"]
        existing = find_video(kb, vid_id)
        if existing is not None:
            if str(existing.get("analysis_status", "")).lower() == "completed":
                results.append({"video_id": vid_id, "action": "skipped_duplicate"})
                continue
            if not retry_pending:
                results.append({"video_id": vid_id, "action": "skipped_pending"})
                continue

        if processed >= max_new:
            log.info("Reached max_new=%d cap; deferring %s to next run", max_new, vid_id)
            results.append({"video_id": vid_id, "action": "deferred_cap"})
            continue

        res = ingest_video(
            kb,
            video_id=vid_id,
            title_hint=item.get("title", ""),
            published_hint=item.get("published_date", ""),
            dry_run=dry_run,
            force_retry_pending=retry_pending,
        )
        results.append(res)
        processed += 1

    if not dry_run:
        kb.state["last_rss_check_utc"] = utc_now_iso()
        kb.state["last_rss_video_count"] = len(feed_videos)
    return results


def run_pipeline(
    check_new: bool = False,
    video_id: str | None = None,
    max_new: int = 5,
    retry_pending: bool = False,
    push_sheets: bool = False,
    export_batch: str | None = None,
    dry_run: bool = False,
    credentials_path: str | None = None,
    data_dir: str | None = None,
) -> dict[str, Any]:
    """Run requested pipeline actions and persist updated knowledge base."""
    kb = KnowledgeBase.load(data_dir=data_dir)
    summary: dict[str, Any] = {
        "spreadsheet_id": get_spreadsheet_id(),
        "dry_run": dry_run,
        "results": [],
        "sheet_counts": {},
    }

    if video_id:
        summary["results"].append(
            ingest_video(kb, video_id=video_id, dry_run=dry_run, force_retry_pending=retry_pending)
        )

    if check_new:
        summary["results"].extend(
            check_channel_for_new_videos(
                kb, max_new=max_new, dry_run=dry_run, retry_pending=retry_pending
            )
        )

    if not dry_run and (video_id or check_new):
        kb.save()

    if export_batch:
        summary["batch_path"] = export_gsheets_batch_json(kb, export_batch)

    if push_sheets and not dry_run:
        summary["sheet_counts"] = push_to_google_sheets(
            kb, credentials_path=credentials_path
        )

    summary["counts"] = {
        "videos": len(kb.videos),
        "prompts": len(kb.prompts),
        "features": len(kb.features),
        "tools": len(kb.tools),
    }
    return summary
