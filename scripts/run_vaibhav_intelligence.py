"""CLI entry point for the Vaibhav Sisinty – AI Updates & Prompt Library pipeline."""

from __future__ import annotations

import argparse
import json
import os
import sys

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from vaibhav_intelligence.logger import get_logger
from vaibhav_intelligence.pipeline import run_pipeline

log = get_logger()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Automated AI learning & knowledge tracker for Vaibhav Sisinty's YouTube channel."
    )
    parser.add_argument("--check-new", action="store_true", help="Poll YouTube RSS feed for new uploads.")
    parser.add_argument("--video-id", type=str, default=None, help="Process a specific YouTube video ID.")
    parser.add_argument("--max-new", type=int, default=5, help="Max new videos to process per run.")
    parser.add_argument("--retry-pending", action="store_true", help="Retry previously Pending videos.")
    parser.add_argument("--push-sheets", action="store_true", help="Push all 5 tabs to Google Sheets via gspread.")
    parser.add_argument("--export-batch", type=str, default=None, help="Export gsheets CLI batch JSON to path.")
    parser.add_argument("--credentials", type=str, default=None, help="Path to Google service-account JSON key.")
    parser.add_argument("--dry-run", action="store_true", help="Simulate run without modifying JSON or Sheets.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not any([args.check_new, args.video_id, args.push_sheets, args.export_batch]):
        log.info("No action flag provided; running --dry-run --check-new preview.")
        args.check_new = True
        args.dry_run = True

    try:
        summary = run_pipeline(
            check_new=args.check_new,
            video_id=args.video_id,
            max_new=args.max_new,
            retry_pending=args.retry_pending,
            push_sheets=args.push_sheets,
            export_batch=args.export_batch,
            dry_run=args.dry_run,
            credentials_path=args.credentials,
        )
        print(json.dumps(summary, indent=2, ensure_ascii=False))
        return 0
    except Exception as exc:
        log.error("Pipeline failed: %s", exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
