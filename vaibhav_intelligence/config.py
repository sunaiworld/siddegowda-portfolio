"""Centralized configuration for Vaibhav Sisinty – AI Updates & Prompt Library."""

from __future__ import annotations

import os

_PKG_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(_PKG_DIR)
DATA_DIR = os.path.join(REPO_ROOT, "data", "vaibhav_intelligence")
LOG_DIR = os.path.join(DATA_DIR, "logs")

# Persistent JSON knowledge base files (history-preserving; append/update only)
VIDEOS_JSON = os.path.join(DATA_DIR, "videos.json")
PROMPTS_JSON = os.path.join(DATA_DIR, "prompts.json")
FEATURES_JSON = os.path.join(DATA_DIR, "features.json")
TOOLS_JSON = os.path.join(DATA_DIR, "tools.json")
STATE_JSON = os.path.join(DATA_DIR, "state.json")

# Verified official YouTube channel metadata
CHANNEL_NAME = "Vaibhav Sisinty"
CHANNEL_HANDLE = "@vaibhavsisinty"
CHANNEL_URL = "https://www.youtube.com/@vaibhavsisinty"
CHANNEL_ID = "UClXAalunTPaX1YV185DWUeg"
CHANNEL_RSS_URL = f"https://www.youtube.com/feeds/videos.xml?channel_id={CHANNEL_ID}"

# Dedicated Google Spreadsheet (override via VAIBHAV_SHEET_ID env var)
SPREADSHEET_NAME = "Vaibhav Sisinty – AI Updates"
DEFAULT_SPREADSHEET_ID = "1T_yH6mZwK3HsIG9drMSXA5UITr_x_YM1BeFp0_Bbv6U"

# Exact 5 tabs created in the spreadsheet
TABS = [
    "Video Library",
    "Prompt Library",
    "AI Updates & Features",
    "Tools & Resources",
    "Learning Dashboard",
]

KNOWN_SHEET_IDS = {
    "Video Library": 0,
    "Prompt Library": 1543779888,
    "AI Updates & Features": 1188797670,
    "Tools & Resources": 56525285,
    "Learning Dashboard": 350274708,
}

# Monitoring & retry settings
MONITOR_INTERVAL_HOURS = 24
TRANSCRIPT_MAX_RETRIES = 3
TRANSCRIPT_RETRY_BACKOFF_SEC = 2.0
HTTP_TIMEOUT_SEC = 20
PROMPT_DUPLICATE_THRESHOLD = 0.86
FEATURE_SIMILARITY_THRESHOLD = 0.88


def get_spreadsheet_id() -> str:
    """Return configured spreadsheet ID from environment or default."""
    return os.environ.get("VAIBHAV_SHEET_ID", "").strip() or DEFAULT_SPREADSHEET_ID


def ensure_dirs() -> None:
    """Ensure local data and log directories exist."""
    os.makedirs(DATA_DIR, exist_ok=True)
    os.makedirs(LOG_DIR, exist_ok=True)
