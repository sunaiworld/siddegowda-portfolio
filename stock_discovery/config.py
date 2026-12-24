"""
Centralized configuration, weights, thresholds, index mappings, and cache paths
for the NSE 500 Stock Discovery Engine.
"""

import os

_PKG_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(_PKG_DIR)
DATA_DIR = os.path.join(REPO_ROOT, "data", "stock_discovery")

NIFTY500_CURRENT_CSV = os.path.join(DATA_DIR, "nifty500_current.csv")
NIFTY500_HISTORY_CSV = os.path.join(DATA_DIR, "nifty500_history.csv")
NIFTY500_CHANGES_CSV = os.path.join(DATA_DIR, "nifty500_changes.csv")
OHLCV_DB_PATH = os.path.join(DATA_DIR, "ohlcv_cache.sqlite")
FUNDAMENTALS_DB_PATH = os.path.join(DATA_DIR, "fundamentals_cache.sqlite")
SIGNAL_HISTORY_CSV = os.path.join(DATA_DIR, "signal_history.csv")
BACKTEST_REPORT_JSON = os.path.join(DATA_DIR, "backtest_summary.json")

# Universe sources
NIFTY500_URLS = [
    "https://www.niftyindices.com/IndexConstituent/ind_nifty500list.csv",
    "https://nsearchives.nseindia.com/content/indices/ind_nifty500list.csv",
]

# Known corporate symbol migrations (old -> current NSE ticker)
SYMBOL_MIGRATIONS = {
    "ZOMATO": "ETERNAL",
    "LTI": "LTIM",
    "MINDTREE": "LTIM",
    "HDFC": "HDFCBANK",
    "IDFC": "IDFCFIRSTB",
    "PVR": "PVRINOX",
    "TATAMOTORS": "TMPV",
}

EXCLUDED_SERIES = {"SM", "ST", "BZ", "SZ", "RR", "W1", "IV"}

# Data freshness & refresh budgets
MIN_BARS_FULL_TECHNICAL = 200
MIN_BARS_BASIC_TECHNICAL = 65
FUNDAMENTALS_TTL_DAYS = 14
MAX_FUNDAMENTALS_REFRESH_PER_RUN = 80
OHLCV_BACKFILL_PERIOD = "2y"
YF_DOWNLOAD_CHUNK_SIZE = 100
DEFAULT_WORKERS = 4

# Momentum Score Weights (sum = 100) — pure trend/RS/volume/breakout strength
SWING_WEIGHTS = {
    "relative_strength": 25.0,
    "price_trend": 20.0,
    "volume_confirmation": 20.0,
    "breakout_structure": 15.0,
    "liquidity": 10.0,
    "market_sector_strength": 10.0,
}

# Entry Timing Score Weights (sum = 100) — evaluates CMP entry attractiveness
ENTRY_TIMING_WEIGHTS = {
    "ma_proximity": 30.0,
    "rsi_headroom": 20.0,
    "base_volatility": 20.0,
    "risk_reward": 20.0,
    "trend_room": 10.0,
}

# Overall Swing Opportunity Score Weights (Entry Timing weighted higher than Momentum)
SWING_OPPORTUNITY_WEIGHTS = {
    "entry_timing": 0.45,
    "momentum": 0.40,
    "risk_reward": 0.15,
}

# Long-Term Business Quality Score Weights (sum = 100, valuation evaluated separately)
LONGTERM_WEIGHTS = {
    "growth": 25.0,
    "roce_roe": 25.0,
    "cash_flow": 20.0,
    "balance_sheet": 15.0,
    "governance": 10.0,
    "industry_prospects": 5.0,
}

# Sector / Industry -> NSE Index Name + Yahoo ticker
BENCHMARK_INDICES = {
    "NIFTY 50": {"yf": "^NSEI", "nse_name": "Nifty 50"},
    "NIFTY 500": {"yf": "^CRSLDX", "nse_name": "Nifty 500"},
    "NIFTY MIDCAP 150": {"yf": None, "nse_name": "Nifty Midcap 150"},
    "NIFTY SMALLCAP 250": {"yf": None, "nse_name": "Nifty Smallcap 250"},
}

SECTOR_INDEX_MAP = {
    "Financial Services": ("Nifty Financial Services", "^CNXFIN"),
    "Information Technology": ("Nifty IT", "^CNXIT"),
    "Healthcare": ("Nifty Pharma", "^CNXPHARMA"),
    "Automobile and Auto Components": ("Nifty Auto", "^CNXAUTO"),
    "Fast Moving Consumer Goods": ("Nifty FMCG", "^CNXFMCG"),
    "Consumer Durables": ("Nifty India Consumption", "^CNXCONSUM"),
    "Consumer Services": ("Nifty India Consumption", "^CNXCONSUM"),
    "Oil Gas & Consumable Fuels": ("Nifty Energy", "^CNXENERGY"),
    "Power": ("Nifty Energy", "^CNXENERGY"),
    "Metals & Mining": ("Nifty Metal", "^CNXMETAL"),
    "Realty": ("Nifty Realty", "^CNXREALTY"),
    "Media Entertainment & Publication": ("Nifty Media", "^CNXMEDIA"),
    "Capital Goods": ("Nifty Infrastructure", "^CNXINFRA"),
    "Construction": ("Nifty Infrastructure", "^CNXINFRA"),
    "Construction Materials": ("Nifty Infrastructure", "^CNXINFRA"),
    "Telecommunication": ("Nifty Infrastructure", "^CNXINFRA"),
    "Services": ("Nifty Infrastructure", "^CNXINFRA"),
    "Chemicals": ("Nifty Commodities", "^CNXCMDT"),
}

FINANCIAL_SECTORS = {"Financial Services"}

# Backtest friction (realistic NSE equity delivery round-trip STT + brokerage + slippage)
BACKTEST_ROUNDTRIP_COST_PCT = 0.35

# Google Sheets tabs owned exclusively by Stock Discovery
DISCOVERY_TABS = [
    "Stock Dashboard",
    "Swing Scanner",
    "Long Term Scanner",
    "Signal History",
]

MAX_DASHBOARD_ROWS = 15
SHORTLIST_MIN_SCORE = 68.0
