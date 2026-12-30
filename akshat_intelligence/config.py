"""
Centralized configuration for the Akshat Shrivastava Investment Intelligence Dashboard.

Uses ZERO paid APIs, paid data services, or paid AI subscriptions.
"""

import os

_PKG_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(_PKG_DIR)
DATA_DIR = os.path.join(REPO_ROOT, "data", "akshat_intelligence")

# Persistent JSON knowledge base files (committed to git for history preservation)
VIDEOS_JSON = os.path.join(DATA_DIR, "videos.json")
PRINCIPLES_JSON = os.path.join(DATA_DIR, "principles.json")
MARKET_INSIGHTS_JSON = os.path.join(DATA_DIR, "market_insights.json")
RESEARCH_UPDATES_JSON = os.path.join(DATA_DIR, "research_updates.json")
MARKET_SNAPSHOT_JSON = os.path.join(DATA_DIR, "market_snapshot.json")
DECISION_LOG_JSON = os.path.join(DATA_DIR, "decision_log.json")
META_JSON = os.path.join(DATA_DIR, "config_meta.json")

# YouTube channel reference
CHANNEL_HANDLE = "@AkshatZayn"
CHANNEL_URL = "https://www.youtube.com/@AkshatZayn"
CHANNEL_ID = "UCqW8jxh4tH1Z1sWPbkGWL4g"

# Dedicated Google Spreadsheet (override via AKSHAT_SHEET_ID env var in CI)
DEFAULT_SPREADSHEET_ID = "1wJ_VfRlMrTFTVbRn00v0VyRHGCpPGOhDsEbZVYFpBds"
SPREADSHEET_NAME = "Akshat Shrivastava"


def get_spreadsheet_id() -> str:
    return os.environ.get("AKSHAT_SHEET_ID", "").strip() or DEFAULT_SPREADSHEET_ID


# Exact 10 tabs owned exclusively by this module
TABS = [
    "Investment Dashboard",
    "Video Library",
    "Investment Principles",
    "Valuation Framework",
    "Currency and Inflation Calculator",
    "Long-Term Stock Analysis",
    "Swing Trading Framework",
    "ETF Research",
    "Market Insights",
    "Research Updates",
]

# Tab sheetIds for the created spreadsheet (resolved dynamically when using gspread)
KNOWN_SHEET_IDS = {
    "Investment Dashboard": 0,
    "Video Library": 971566158,
    "Investment Principles": 1773584271,
    "Valuation Framework": 1611678455,
    "Currency and Inflation Calculator": 374996237,
    "Long-Term Stock Analysis": 913130848,
    "Swing Trading Framework": 854257318,
    "ETF Research": 1243409137,
    "Market Insights": 597163922,
    "Research Updates": 20509641,
}

# Decision classifications (exact set required)
DECISION_CLASSES = [
    "Strong Research Candidate",
    "Attractive Valuation",
    "Watchlist",
    "Wait for Consolidation",
    "Overvalued",
    "High Risk",
    "Avoid / Insufficient Data",
]

PRINCIPLE_CATEGORIES = [
    "Valuation & PE",
    "INR vs USD & FX",
    "Inflation & Real Returns",
    "Market Cycles & Consolidation",
    "Long-Term Investing",
    "Swing Trading",
    "ETFs & Global Investing",
    "Macroeconomics",
    "Risk Management & Portfolio",
]

CONFIDENCE_LEVELS = ["High", "Medium", "Low"]

# Tracked stocks for Valuation, Long-Term & Swing analysis (Indian + US companies repeatedly discussed)
TRACKED_STOCKS = [
    # Indian Core Quality / Banks / FMCG / IT / Exchanges / Pharma
    {"symbol": "HDFCBANK.NS", "name": "HDFC Bank", "sector": "Financial Services", "geo": "India", "ref": "Repeatedly discussed as core banking compounder & dip-buy example (uHqtD6ByD00, cVNakcTzoaw)"},
    {"symbol": "ICICIBANK.NS", "name": "ICICI Bank", "sector": "Financial Services", "geo": "India", "ref": "High-quality private bank peer benchmark in banking analyses"},
    {"symbol": "KOTAKBANK.NS", "name": "Kotak Mahindra Bank", "sector": "Financial Services", "geo": "India", "ref": "Discussed for prolonged time-correction / consolidation vs earnings growth"},
    {"symbol": "IDFCFIRSTB.NS", "name": "IDFC First Bank", "sector": "Financial Services", "geo": "India", "ref": "Case study: growth bank vs incumbent valuation (XPCy1r6pZEM)"},
    {"symbol": "BAJFINANCE.NS", "name": "Bajaj Finance", "sector": "Financial Services", "geo": "India", "ref": "Discussed as consolidating blue-chip swing & long-term candidate (xot1f3SwA2E)"},
    {"symbol": "HDFCAMC.NS", "name": "HDFC AMC", "sector": "Financial Services", "geo": "India", "ref": "High-ROCE peer PE comparison case study (iWBjHPFrwrM)"},
    {"symbol": "CAMS.NS", "name": "CAMS", "sector": "Financial Services", "geo": "India", "ref": "Falling-market pullback case study (~22% dip) (cVNakcTzoaw)"},
    {"symbol": "TCS.NS", "name": "TCS", "sector": "Information Technology", "geo": "India", "ref": "Indian IT sector correction & AI disruption debate (0uRcNJ4rZM4, r7gUaz-eXRc)"},
    {"symbol": "INFY.NS", "name": "Infosys", "sector": "Information Technology", "geo": "India", "ref": "Nifty IT swing channel & AI headwind/valuation study (WQkSTOCt9wc, 0uRcNJ4rZM4)"},
    {"symbol": "HCLTECH.NS", "name": "HCL Technologies", "sector": "Information Technology", "geo": "India", "ref": "Indian IT peer for valuation & dividend/cash-flow resilience"},
    {"symbol": "NESTLEIND.NS", "name": "Nestle India", "sector": "FMCG", "geo": "India", "ref": "Cash-flow predictability & high-PE sustainability example (CSU28yiq2kE, xot1f3SwA2E)"},
    {"symbol": "HINDUNILVR.NS", "name": "Hindustan Unilever", "sector": "FMCG", "geo": "India", "ref": "FMCG cash-flow PE & below-200DMA swing example (CSU28yiq2kE, szltUYbWmIU, xot1f3SwA2E)"},
    {"symbol": "ITC.NS", "name": "ITC", "sector": "FMCG", "geo": "India", "ref": "Technical pattern / consolidation example (szltUYbWmIU)"},
    {"symbol": "PIDILITIND.NS", "name": "Pidilite Industries", "sector": "Specialty Chemicals", "geo": "India", "ref": "Monopoly cash-flow business PE example (CSU28yiq2kE)"},
    {"symbol": "DMART.NS", "name": "Avenue Supermarts (DMart)", "sector": "Consumer Retail", "geo": "India", "ref": "High-PE ultra-large-cap growth context example (cVNakcTzoaw, xot1f3SwA2E)"},
    {"symbol": "SBIN.NS", "name": "State Bank of India", "sector": "Financial Services", "geo": "India", "ref": "PSU bank PE comparison vs PNB (WQkSTOCt9wc, CSU28yiq2kE)"},
    {"symbol": "PNB.NS", "name": "Punjab National Bank", "sector": "Financial Services", "geo": "India", "ref": "Swing trade case study: price-to-book exit framing (WQkSTOCt9wc)"},
    # US Global Tech / AI / Compounders
    {"symbol": "MSFT", "name": "Microsoft", "sector": "US Technology / AI", "geo": "US", "ref": "Core AI/cloud global compounder theme (R_GPXyQPyp8, 4yIbBgtnvo8)"},
    {"symbol": "GOOGL", "name": "Alphabet (Google)", "sector": "US Technology / AI", "geo": "US", "ref": "US tech valuation & AI monetization analysis"},
    {"symbol": "NVDA", "name": "NVIDIA", "sector": "US Semiconductors / AI", "geo": "US", "ref": "AI infrastructure leader — growth vs cycle/bubble risk"},
    {"symbol": "AAPL", "name": "Apple", "sector": "US Technology", "geo": "US", "ref": "Global blue-chip cash-flow & ecosystem benchmark"},
    {"symbol": "AMZN", "name": "Amazon", "sector": "US Technology / Cloud", "geo": "US", "ref": "Global cloud + AI + retail moat benchmark"},
    {"symbol": "META", "name": "Meta Platforms", "sector": "US Technology / AI", "geo": "US", "ref": "Big-tech rebound & cash-flow growth case study"},
]

# Tracked ETFs & Benchmark Indices
TRACKED_ETFS = [
    {"symbol": "NIFTYBEES.NS", "name": "Nippon India ETF Nifty 50 BeES", "index": "Nifty 50", "geo": "India", "expense": 0.04, "tracking_diff": "Low (~0.05%-0.10%)", "fx_exposure": "INR (100%)", "ref": "Nifty 50 index swing & beginner core allocation (IEeJGw4yCN8, iWBjHPFrwrM)"},
    {"symbol": "^NSEI", "name": "Nifty 50 Index", "index": "Nifty 50", "geo": "India", "expense": 0.0, "tracking_diff": "Benchmark", "fx_exposure": "INR (100%)", "ref": "Primary Indian equity benchmark & valuation check"},
    {"symbol": "^CRSLDX", "name": "Nifty 500 Index", "index": "Nifty 500", "geo": "India", "expense": 0.0, "tracking_diff": "Benchmark", "fx_exposure": "INR (100%)", "ref": "Broad Indian market breadth vs Nifty 50"},
    {"symbol": "MID150BEES.NS", "name": "Nippon India ETF Nifty Midcap 150", "index": "Nifty Midcap 150", "geo": "India", "expense": 0.21, "tracking_diff": "Low-Mod", "fx_exposure": "INR (100%)", "ref": "Midcap correction & dip-buying analysis (soM-ceWZjoE, uGkBAgKRpDA)"},
    {"symbol": "HDFCSML250.NS", "name": "HDFC Nifty Smallcap 250 ETF", "index": "Nifty Smallcap 250", "geo": "India", "expense": 0.26, "tracking_diff": "Moderate", "fx_exposure": "INR (100%)", "ref": "Smallcap valuation & risk/reward check (uGkBAgKRpDA)"},
    {"symbol": "MON100.NS", "name": "Motilal Oswal Nasdaq 100 ETF", "index": "Nasdaq 100", "geo": "US (INR-listed)", "expense": 0.58, "tracking_diff": "Can trade at premium/discount", "fx_exposure": "USD -> INR (unhedged)", "ref": "India-listed US tech/AI access; watch premium to iNAV"},
    {"symbol": "QQQ", "name": "Invesco QQQ Trust", "index": "Nasdaq 100", "geo": "US", "expense": 0.20, "tracking_diff": "Very Low", "fx_exposure": "USD (INR hedge for Indian investors)", "ref": "Direct US tech & AI exposure (hRAQXObTL0k, gZqZmVtDXoI)"},
    {"symbol": "VOO", "name": "Vanguard S&P 500 ETF", "index": "S&P 500", "geo": "US", "expense": 0.03, "tracking_diff": "Negligible", "fx_exposure": "USD (INR hedge for Indian investors)", "ref": "Core US equity benchmark & USD wealth hedge"},
    {"symbol": "XLK", "name": "Technology Select Sector SPDR", "index": "S&P 500 Tech", "geo": "US", "expense": 0.09, "tracking_diff": "Very Low", "fx_exposure": "USD", "ref": "Pure-play US technology sector proxy"},
    {"symbol": "SMH", "name": "VanEck Semiconductor ETF", "index": "MVIS US Listed Semis", "geo": "US / Global", "expense": 0.35, "tracking_diff": "Low", "fx_exposure": "USD", "ref": "AI hardware / semiconductor supercycle proxy"},
    {"symbol": "GOLDBEES.NS", "name": "Nippon India ETF Gold BeES", "index": "Domestic Gold", "geo": "Global / India", "expense": 0.80, "tracking_diff": "Low-Mod", "fx_exposure": "USD Gold + INR FX", "ref": "Currency depreciation & inflation hedge (9DqxRtsjK7M, bAMBrS6Rx2k)"},
    {"symbol": "SILVERBEES.NS", "name": "Nippon India Silver ETF", "index": "Domestic Silver", "geo": "Global / India", "expense": 0.54, "tracking_diff": "Moderate", "fx_exposure": "USD Silver + INR FX", "ref": "Precious metals correction & diversification check (mimvQ72IbNs)"},
    {"symbol": "ITBEES.NS", "name": "Nippon India ETF Nifty IT", "index": "Nifty IT", "geo": "India", "expense": 0.22, "tracking_diff": "Low", "fx_exposure": "INR (USD revenue exporters)", "ref": "Nifty IT swing channel & 40% correction analysis (WQkSTOCt9wc, 0uRcNJ4rZM4)"},
]

# Default macro assumptions for Currency & Inflation Calculator (clearly labelled as editable inputs)
DEFAULT_MACRO = {
    "inr_depreciation_pct": 4.0,     # Historical long-term average USD/INR depreciation (~3.5-4.5%/yr)
    "india_inflation_pct": 5.5,      # Long-term CPI baseline (Akshat notes segmental/lifestyle inflation can be ~8-10%)
    "india_lifestyle_inflation_pct": 9.0,
    "us_inflation_pct": 2.8,         # Long-term US CPI assumption
    "india_ltcg_tax_pct": 12.5,      # Indian equity LTCG rate (post-Budget 2024)
    "us_equity_ltcg_india_pct": 12.5, # LTCG for Indian resident holding unlisted/foreign shares >24m (verify current tax law)
    "investment_horizon_yrs": 10,
    "initial_capital_inr": 1000000,  # Rs 10 Lakh illustrative base
}
