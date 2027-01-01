# Vaibhav Sisinty – AI Updates & Prompt Library Guide

An automated, zero-paid-API AI learning and knowledge-tracking system built around **Vaibhav Sisinty's** official YouTube channel (`@vaibhavsisinty`, Channel ID `UClXAalunTPaX1YV185DWUeg`).

## 1. Live Assets

- **Google Spreadsheet:** `Vaibhav Sisinty – AI Updates`
  - **URL:** https://docs.google.com/spreadsheets/d/1T_yH6mZwK3HsIG9drMSXA5UITr_x_YM1BeFp0_Bbv6U/edit
  - **Tabs (compact 4-tab layout — fits a laptop screen with minimal scrolling):**
    1. `Prompt Library` — 6 compact columns: `Prompt Title`, `Copy-Ready Prompt`, `Original (From Video)`, `AI Tool`, `How to Use`, `Watch` (timestamped link)
    2. `AI Updates & Tools` — 5 compact columns combining latest AI updates (`Type = Update`) and tools (`Type = Tool`) in one filterable tab
    3. `Video Library` — 6 compact columns with hyperlinked `Video` title+URL, `Category`, `Key Takeaways`, `New AI Features`, `Tools`, `Prompts`
    4. `Learning Dashboard` — 4 compact columns with live formula KPIs, platform breakdowns, reconciliation check (`OK`), and latest developments
  - **Full metadata preserved in JSON:** `video_id`, `published_date`, `date_analysed`, `analysis_status`, `prompt_id`, `timestamp`, `tags`, `prompt_source_type`, `verification_date`, and `history[]` remain in `data/vaibhav_intelligence/*.json` for deduplication and daily GitHub Actions monitoring.
- **Local JSON Knowledge Base (source of truth, history-preserving):** `data/vaibhav_intelligence/`
  - `videos.json`
  - `prompts.json`
  - `features.json`
  - `tools.json`
  - `state.json`
- **Python Package:** `vaibhav_intelligence/`
- **CLI Entry Point:** `scripts/run_vaibhav_intelligence.py`
- **Daily Automation:** `.github/workflows/vaibhav_intelligence.yml` (runs daily at `02:00 UTC` / `07:30 IST`)

## 2. How Daily Monitoring Works (Zero Paid APIs)

1. Fetches public uploads from YouTube RSS: `https://www.youtube.com/feeds/videos.xml?channel_id=UClXAalunTPaX1YV185DWUeg`.
2. Checks every video ID against `data/vaibhav_intelligence/videos.json`.
   - `Completed` videos are skipped forever (never processed twice).
   - `Pending` videos are retried only when `--retry-pending` is enabled.
3. Fetches exact metadata (`title`, `publishDate`, `description`) from the public watch page.
4. Retrieves captions via `youtube-transcript-api` with exponential backoff retry (priority: Manual EN → Auto EN → Translated HI→EN).
   - If captions are unavailable/blocked, the video is marked `Pending` with **zero fabricated content**.
5. Runs conservative deterministic draft extraction (`extractor.py`) to detect known AI tools, external links, and explicit quoted prompt candidates—clearly marked `Pending` / `Auto-Detected` for deep review.
6. Runs multi-layer deduplication (`dedup.py`):
   - Unique YouTube Video ID
   - Exact hash + near-duplicate prompt matching (links `also_seen_in`)
   - Canonical tool name / domain merging
   - Feature update tracking (archives prior snapshot inside `history[]` when a feature receives a major update)
7. Atomically updates `data/vaibhav_intelligence/*.json` and syncs all 5 tabs to the existing Google Spreadsheet via `gspread` when `GOOGLE_CREDENTIALS_JSON` is configured.

## 3. Running Locally

```powershell
# Preview new videos on RSS without modifying files or Sheets
python scripts/run_vaibhav_intelligence.py --check-new --dry-run

# Ingest newly uploaded videos (up to 5) into local JSON
python scripts/run_vaibhav_intelligence.py --check-new --max-new 5

# Retry videos previously marked Pending (missing captions)
python scripts/run_vaibhav_intelligence.py --check-new --retry-pending

# Export batch JSON for the `gsheets` CLI
python scripts/run_vaibhav_intelligence.py --export-batch path/to/batch.json

# Push directly via gspread service account
$env:GOOGLE_CREDENTIALS_JSON = Get-Content path\to\service-account.json -Raw
python scripts/run_vaibhav_intelligence.py --push-sheets
```

## 4. GitHub Actions Setup (Credentials & Security)

1. In your GitHub repository → **Settings → Secrets and variables → Actions**, ensure:
   - `GOOGLE_CREDENTIALS_JSON`: Service account JSON key with Editor access to the **Vaibhav Sisinty – AI Updates** spreadsheet (share the sheet directly with the service account email—never make the sheet public).
   - `VAIBHAV_SHEET_ID` *(optional)*: Overrides the default spreadsheet ID (`1T_yH6mZwK3HsIG9drMSXA5UITr_x_YM1BeFp0_Bbv6U`).
2. Never commit API keys, tokens, or service-account JSON files to git. Log output automatically redacts keys and bearer tokens.
3. The workflow runs every 24 hours (`0 2 * * *` UTC) and also supports manual runs via **Actions → Vaibhav Sisinty AI Updates Monitor → Run workflow**.

## 5. Known Limitations & Quality Guarantees

- **YouTube transcript blocking in cloud runners:** Occasionally YouTube rate-limits transcript requests from cloud IPs. The pipeline retries with exponential backoff and marks blocked videos `Pending` rather than inventing content. Re-run locally or with `retry_pending=true` later.
- **Draft vs. Deep Analysis:** Automated zero-cost monitoring reliably captures transcripts, tools, links, and explicit quoted prompts, while nuanced visual/demo prompts (typed on screen without speaking them) require human/AI review using the timestamped video link.
- **External companion resources:** Links like the Outskill workshop and StayingAhead 27-prompt playbook are recorded in `Tools & Resources` without fabricating their unseen contents.
- **Never deletes history:** Feature updates preserve previous snapshots in `features.json` (`history[]`), and completed video rows are never overwritten by automated runs.

## 6. Running Tests

```powershell
pytest tests/test_vaibhav_intelligence.py -v
```
