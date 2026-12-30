"""
Akshat Shrivastava Investment Intelligence Dashboard package.

Completely independent research module that tracks @AkshatZayn YouTube content,
extracts structured investment principles and market insights, fetches live
public market data (via yfinance), runs a 10-factor investment decision engine,
and writes/maintains the dedicated "Akshat Shrivastava" Google Spreadsheet.

Never modifies or reads the existing portfolio tracking spreadsheet or its tabs.
"""

__all__ = [
    "config",
    "youtube_tracker",
    "market_data",
    "decision_engine",
    "knowledge_base",
    "sheets_writer",
    "main",
]
