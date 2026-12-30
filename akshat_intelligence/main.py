"""
CLI Orchestrator for the Akshat Shrivastava Investment Intelligence Dashboard.

Completely independent from the existing portfolio tracker & stock discovery pipeline.
Usage:
  python scripts/run_akshat_intelligence.py --refresh-market --push-sheets
  python scripts/run_akshat_intelligence.py --check-new --refresh-market --push-sheets
  python scripts/run_akshat_intelligence.py --dry-run
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from datetime import datetime, timezone

_PKG_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(_PKG_DIR)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from akshat_intelligence.config import (
    DECISION_LOG_JSON,
    MARKET_SNAPSHOT_JSON,
    META_JSON,
    RESEARCH_UPDATES_JSON,
    VIDEOS_JSON,
    get_spreadsheet_id,
)
from akshat_intelligence.decision_engine import evaluate_investment
from akshat_intelligence.knowledge_base import (
    append_research_update,
    load_all_state,
    merge_new_videos,
    save_json,
)
from akshat_intelligence.market_data import fetch_market_snapshot
from akshat_intelligence.sheets_writer import push_all_tabs
from akshat_intelligence.youtube_tracker import (
    classify_video_draft,
    fetch_channel_videos,
    fetch_transcript,
    fetch_video_metadata,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("akshat_intelligence")


def run_pipeline(
    check_new: bool = False,
    refresh_market: bool = False,
    push_sheets: bool = False,
    dry_run: bool = False,
    max_new_videos: int = 10,
    max_pages: int = 2,
    multi_expert: bool = False,
) -> dict:
    state = load_all_state()
    videos = state["videos"]
    updates = state["research_updates"]
    snapshot = state["market_snapshot"]
    meta = state["meta"]

    new_vids_added = 0
    failed_transcripts = 0

    # 1. Check @AkshatZayn for newly published videos not already in Video Library
    if check_new:
        log.info("Checking @AkshatZayn for new videos (max_pages=%d)...", max_pages)
        existing_ids = {v["video_id"] for v in videos if v.get("video_id")}
        channel_vids = fetch_channel_videos(max_pages=max_pages)
        unseen = [v for v in channel_vids if v["id"] not in existing_ids][:max_new_videos]
        log.info("Found %d total listed, %d new (processing up to %d)", len(channel_vids), len(unseen), max_new_videos)

        new_records = []
        for v in unseen:
            vid_id = v["id"]
            vmeta = fetch_video_metadata(vid_id)
            tx = fetch_transcript(vid_id)
            draft = classify_video_draft(vmeta.get("title") or v["title"], tx.get("text", ""))
            if not tx["status"].startswith("Available"):
                failed_transcripts += 1
            rec = {
                "video_id": vid_id,
                "date": vmeta.get("date") or v.get("date") or "",
                "title": vmeta.get("title") or v["title"],
                "url": v["url"],
                "duration": v.get("duration", ""),
                "main_topic": draft["main_topic"],
                "stocks_discussed": draft["stocks_discussed"],
                "etfs_discussed": draft["etfs_discussed"],
                "key_takeaways": draft["key_takeaways"],
                "important_numbers": draft["important_numbers"],
                "transcript_status": tx["status"],
                "analysis_status": draft["analysis_status"],
                "word_count": tx.get("word_count", 0),
                "foundational": False,
            }
            new_records.append(rec)

        if new_records:
            videos, new_vids_added = merge_new_videos(videos, new_records)
            if not dry_run:
                save_json(VIDEOS_JSON, videos)
                status = "Partial (Transcripts Unavailable)" if failed_transcripts else "Completed"
                updates = append_research_update(
                    updates,
                    update_type="New Videos Discovered",
                    summary=f"Added {new_vids_added} new video(s); {failed_transcripts} transcript(s) unavailable",
                    details="; ".join(f"{r['video_id']}: {r['title'][:50]}" for r in new_records),
                    status=status,
                    source_ref=", ".join(r["url"] for r in new_records[:3]),
                )
        else:
            if not dry_run:
                updates = append_research_update(
                    updates,
                    update_type="Channel Check",
                    summary="No new videos found since last check",
                    details=f"Scanned {len(channel_vids)} videos on @AkshatZayn; {len(existing_ids)} already tracked.",
                    status="Completed",
                )

    # 2. Refresh independent market, ETF & FX data via yfinance
    if refresh_market:
        log.info("Refreshing live market data via yfinance...")
        snapshot = fetch_market_snapshot(include_fundamentals=True)
        if not dry_run:
            save_json(MARKET_SNAPSHOT_JSON, snapshot)
            updates = append_research_update(
                updates,
                update_type="Market Data Refresh",
                summary=f"Updated {len(snapshot.get('stocks', []))} stocks, {len(snapshot.get('etfs', []))} ETFs, USD/INR={snapshot.get('fx', {}).get('usdinr')}",
                details=f"Market regime: {snapshot.get('market_regime')}",
                status="Completed",
                source_ref="yfinance (free public market data)",
            )

    # 3. Run 10-factor Investment Decision Engine
    regime = snapshot.get("market_regime", "Neutral / Consolidating")
    decisions = []
    for st in snapshot.get("stocks", []):
        ev = evaluate_investment(st, market_regime=regime)
        decisions.append({
            "symbol": st["symbol"],
            "name": st["name"],
            "type": "Stock",
            "geo": st.get("geo", "India"),
            "sector": st.get("sector", ""),
            "cmp": st.get("cmp"),
            **ev,
        })
    if not dry_run and decisions:
        save_json(DECISION_LOG_JSON, decisions)

    # Reload latest state before writing sheets
    state["videos"] = videos
    state["market_snapshot"] = snapshot
    state["decision_log"] = decisions
    state["research_updates"] = updates

    # 4. Update last successful metadata
    now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    meta["last_run_utc"] = now_utc
    meta["spreadsheet_id"] = get_spreadsheet_id()
    meta["total_videos"] = len(videos)
    meta["total_principles"] = len(state["principles"])
    meta["total_insights"] = len(state["market_insights"])

    if not dry_run:
        save_json(RESEARCH_UPDATES_JSON, updates)
        save_json(META_JSON, meta)

    # 5. Push to dedicated Google Sheet
    if push_sheets and not dry_run:
        sid = get_spreadsheet_id()
        log.info("Pushing all 10 tabs to Google Sheet %s...", sid)
        push_all_tabs(sid, state)
        meta["last_sheet_sync_utc"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        save_json(META_JSON, meta)

    # 6. Optional independent Multi-Expert Investment Insights refresh (5 additional creators)
    multi_res = None
    if multi_expert:
        from akshat_intelligence.multi_expert import (
            discover_new_expert_videos,
            push_multi_expert_tab,
        )
        if check_new:
            multi_res = discover_new_expert_videos(max_per_creator=3, max_pages=1, dry_run=dry_run)
        if push_sheets and not dry_run:
            push_multi_expert_tab(get_spreadsheet_id())

    return {
        "new_videos_added": new_vids_added,
        "failed_transcripts": failed_transcripts,
        "total_videos": len(videos),
        "total_principles": len(state["principles"]),
        "stocks_evaluated": len(decisions),
        "etfs_tracked": len(snapshot.get("etfs", [])),
        "multi_expert": multi_res,
        "dry_run": dry_run,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Akshat Shrivastava Investment Intelligence Pipeline")
    parser.add_argument("--check-new", action="store_true", help="Check @AkshatZayn for newly published videos")
    parser.add_argument("--refresh-market", action="store_true", help="Refresh live yfinance stock/ETF/FX data")
    parser.add_argument("--push-sheets", action="store_true", help="Write & format all 10 tabs in Google Sheets")
    parser.add_argument("--multi-expert", action="store_true", help="Also update the Multi-Expert Investment Insights tab (5 additional creators)")
    parser.add_argument("--dry-run", action="store_true", help="Run without saving files or touching Google Sheets")
    parser.add_argument("--max-new", type=int, default=10, help="Max new videos to fetch transcripts for per run")
    parser.add_argument("--max-pages", type=int, default=2, help="YouTube listing pages to scan")
    args = parser.parse_args()

    res = run_pipeline(
        check_new=args.check_new,
        refresh_market=args.refresh_market,
        push_sheets=args.push_sheets,
        dry_run=args.dry_run,
        max_new_videos=args.max_new,
        max_pages=args.max_pages,
        multi_expert=args.multi_expert,
    )
    log.info("Pipeline completed: %s", res)


if __name__ == "__main__":
    main()
