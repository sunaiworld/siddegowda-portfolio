# Akshat Shrivastava Investment Intelligence Dashboard

A **completely independent** investment research and decision-support system built around publicly available YouTube videos and transcripts from **Akshat Shrivastava** (`@AkshatZayn`), paired with live free market data (`yfinance`) and a dedicated 10-tab Google Spreadsheet.

> **Isolation guarantee:** This module NEVER reads, modifies, clears, or writes the existing portfolio tracker spreadsheet or its tabs. It uses its own spreadsheet, data directory, Python package, CLI script, tests, and GitHub Actions schedule.

---

## Dedicated Google Spreadsheet

- **Name:** `Akshat Shrivastava`
- **Spreadsheet ID:** `1wJ_VfRlMrTFTVbRn00v0VyRHGCpPGOhDsEbZVYFpBds`
- **URL:** https://docs.google.com/spreadsheets/d/1wJ_VfRlMrTFTVbRn00v0VyRHGCpPGOhDsEbZVYFpBds/edit

### Tabs (10 Total)

| # | Tab Name | Purpose |
|---|----------|---------|
| 1 | `Investment Dashboard` | Formula-driven KPIs, theme counts, Verified `[A]` vs AI `[B]` summary, live Decision Engine snapshot `[B+C]`, warnings, evolving views & latest updates |
| 2 | `Video Library` | Searchable database of researched `@AkshatZayn` videos with dates, clickable URLs, stocks/ETFs, numbers & explicit transcript status |
| 3 | `Investment Principles` | 32 structured principles separating verbatim quotes (with timestamps) from AI interpretations, conditions & confidence ratings |
| 4 | `Valuation Framework` | 23 Indian & US stocks with live CMP/PE/Forward PE/Growth, formula-driven PEG, Margin of Safety, Valuation Status & Decision Classification |
| 5 | `Currency and Inflation Calculator` | Editable assumptions + live USD/INR FX & 5Y benchmark CAGRs; 100% formula-driven India vs US real return comparison & 10%/12%/15%/20% purchasing-power matrix |
| 6 | `Long-Term Stock Analysis` | Fundamental quality table (Revenue/Profit growth, ROE, ROCE, Debt/Equity, FCF, PE, consolidation, thesis & source) |
| 7 | `Swing Trading Framework` | Independent technical setup table (Trend, Consolidation, RSI-14, 3M Relative Strength, Vol Ratio, S/R, Entry Zone, Stop Loss, Target, formula Risk/Reward) |
| 8 | `ETF Research` | 13 ETFs & indices (Nifty 50/500, Midcap 150, Smallcap 250, Nifty IT, Nasdaq 100, QQQ, VOO, XLK, SMH, Gold/Silver BeES) with live returns & formula inflation-adjusted 5Y CAGR |
| 9 | `Market Insights` | Chronological dated views preserving historical opinions when views evolve (e.g., Indian IT 2023→2025→2026, Gold Oct 2025→Dec 2026, US PE Oct→Nov 2026) |
| 10 | `Research Updates` | Append-only audit log of channel checks, market refreshes, unavailable transcripts & pipeline runs |
| 11 | `Multi-Expert Investment Insights` | Unified 6-creator synthesis hub (Sections A–F): Akshat Shrivastava + SOIC + Pranjal Kamra + Alok Jain + Nooresh Merani + Parimal Ade — all in one tab with dropdowns, hyperlinks, disagreements highlighted & 15-point checklist |

---

## Information Separation Standard

- **`[A]` Verified Akshat Views:** Directly backed by accessible YouTube transcripts with timestamps & URLs. Unavailable transcripts (`uGkBAgKRpDA`, `gZqZmVtDXoI` — `VideoUnplayable`) are explicitly marked and never fabricated.
- **`[B]` AI Interpretations:** Critical contextualization, risk caveats, and 10-factor Decision Engine classifications.
- **`[C]` Independent Market Data:** Live public data fetched from `yfinance` (prices, multiples, fundamentals, FX, technicals).

---

## Architecture & Files

```text
akshat_intelligence/
  __init__.py
  config.py               # Paths, channel ID, 10 tabs, decision classes, tracked stocks & ETFs
  youtube_tracker.py      # Free @AkshatZayn scraper (ytInitialData + Innertube + RSS fallback) & youtube-transcript-api
  market_data.py          # Free yfinance fetcher + technicals (RSI, SMA50/200, RS, S/R, consolidation)
  decision_engine.py      # 10-factor multi-metric evaluator (7 decision classifications)
  knowledge_base.py       # JSON persistence, dedupe & historical-view preservation
  sheets_writer.py        # 10-tab row & live formula builder + gspread updater
  main.py                 # CLI orchestrator
scripts/
  run_akshat_intelligence.py
data/akshat_intelligence/
  videos.json             # 47 researched videos (no duplicate IDs)
  principles.json         # 32 verified principles
  market_insights.json    # 18 chronological views (preserves evolutions)
  research_updates.json   # Audit log
  market_snapshot.json    # Latest yfinance data
  decision_log.json       # Latest 10-factor classifications
  config_meta.json        # Last run metadata & spreadsheet ID
.github/workflows/
  akshat_intelligence.yml # Weekly Sunday 11:00 UTC (16:30 IST) automation
tests/
  test_akshat_intelligence.py
```

---

## Automation & Zero-Paid-API Guarantee

- **Workflow:** `.github/workflows/akshat_intelligence.yml`
- **Schedule:** Every **Sunday at 11:00 UTC (16:30 IST)** (plus manual `workflow_dispatch`).
- **Secrets used:** Reuses existing `GOOGLE_CREDENTIALS_JSON` (make sure the service account email has **Editor** access on the new `Akshat Shrivastava` sheet!). Optionally add `AKSHAT_SHEET_ID` secret (defaults to `1wJ_VfRlMrTFTVbRn00v0VyRHGCpPGOhDsEbZVYFpBds`).
- **Cost:** **\$0 / month** — uses only public YouTube web pages, `youtube-transcript-api`, `yfinance`, GitHub Actions free tier, and Google Sheets API.

### Manual CLI Usage

```bash
# Dry-run check without modifying files or sheets
python scripts/run_akshat_intelligence.py --check-new --dry-run

# Full check + live market refresh + push to Google Sheets (requires GOOGLE_CREDENTIALS_JSON)
python scripts/run_akshat_intelligence.py --check-new --refresh-market --push-sheets
```
