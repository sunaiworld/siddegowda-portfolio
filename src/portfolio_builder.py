import os
import json
import time
import logging
import statistics
import requests
import math
import csv
import glob
import importlib.util
from datetime import datetime, date, timezone
from concurrent.futures import ThreadPoolExecutor, as_completed
import numpy as np
import pandas as pd
import yfinance as yf
import gspread
from google.oauth2.service_account import Credentials
import fund_cache

import portfolio_analytics
import sheet_formatter
import sheet_writer
import smallcase_loader
import corporate_actions

from news_engine.sources import google_news_rss
from news_engine import classifier

log = logging.getLogger("portfolio")

from config import *
from profiler import profiler


# ══════════════════════════════════════════════
# READ SYMBOLS
# ══════════════════════════════════════════════
def read_symbols(sh):
    skip = {"TOTAL","SYMBOL","SUM","SUBTOTAL","GRAND","NA","N/A",""}
    symbols = []
    try:
        pws  = sh.worksheet("Portfolio")
        all_rows = pws.get_all_values()
        if not all_rows:
            return symbols
            
        headers = all_rows[0]
        actual_sym_col = SYMBOL_COL
        for i, h in enumerate(headers):
            if str(h).strip().upper() == "SYMBOL":
                actual_sym_col = i
                break
                
        for row in all_rows[1:]:
            sym = row[actual_sym_col].strip().upper() if len(row) > actual_sym_col else ""
            if (
                sym in ("COMBINED TOTAL", "WIFE PORTFOLIO TOTAL")
                or "SECTOR ALLOCATION" in sym
                or "REALISED PROFIT" in sym
            ):
                break
            if (sym and sym not in symbols and sym not in skip
                    and len(sym) <= 15 and sym.replace("&","").isalnum()):
                symbols.append(sym)
        log.info(f"Portfolio tab found {len(symbols)} symbols in col index {actual_sym_col}")
    except Exception as e:
        log.warning(f"Could not read Portfolio: {e}")
    return symbols

def read_portfolio_sources(sh):
    source_map = {}
    try:
        pws = sh.worksheet("Portfolio")
        all_rows = pws.get_all_values()
        if not all_rows: return source_map
        headers = all_rows[0]
        sym_col = -1
        src_col = -1
        for i, h in enumerate(headers):
            h_upper = str(h).strip().upper()
            if h_upper == "SYMBOL": sym_col = i
            if h_upper == "INVESTMENT SOURCE": src_col = i
        
        if sym_col >= 0 and src_col >= 0:
            for row in all_rows[1:]:
                if len(row) > max(sym_col, src_col):
                    sym = row[sym_col].strip().upper()
                    src = row[src_col].strip().upper()
                    if sym and src:
                        source_map[sym] = src
    except Exception as e:
        log.warning(f"Could not read source_map: {e}")
    return source_map


# ══════════════════════════════════════════════
# READ TRADES
#
# read_trades() below reads the legacy "Trade Log" sheet tab. That tab is
# no longer how trades get into this system — real trades live in
# data/imports/{zerodha,groww} and are loaded via load_all_trades()
# further down this file. read_trades() is kept only because other code
# may still reference it; nothing in the daily pipeline should call it
# for portfolio math anymore. trades_to_legacy_rows() bridges the two:
# it converts load_all_trades()'s master-schema dicts into the same
# [symbol, date, type, qty, price] row shape read_trades() used to
# produce, so get_avg_buy_and_qty()/get_xirr()/get_entry_date() (and
# everything in main.py that depends on them — the Dashboard holdings
# dict, SL/target alerts, per-symbol XIRR) keep working unchanged and
# now source from the real trade data instead of the empty Trade Log tab.
# ══════════════════════════════════════════════
def read_trades(sh):
    try:
        return sh.worksheet("Trade Log").get_all_values()[1:]
    except:
        return []


def trades_to_legacy_rows(trades):
    """Adapts load_all_trades()'s master-schema dicts (symbol/date/action/
    quantity/price/...) into the legacy [symbol, date, type, qty, price]
    row list that get_avg_buy_and_qty/get_xirr/get_entry_date expect."""
    rows = []
    for t in trades:
        rows.append([
            t.get("symbol", ""),
            t.get("date", ""),
            t.get("action", ""),
            t.get("quantity", ""),
            t.get("price", ""),
            t.get("import_source", ""),
            t.get("notes", ""),
        ])
    return rows


def _parse_trade_date_iso(raw):
    raw = str(raw).strip()
    if not raw: return ""
    if " " in raw: raw = raw.split(" ")[0]
    for fmt in ["%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%Y/%m/%d", "%d-%b-%Y"]:
        try:
            return datetime.strptime(raw, fmt).strftime("%Y-%m-%d")
        except:
            pass
    return raw


def get_avg_buy_and_qty(sym, trades):
    total_cost, total_qty = 0.0, 0.0
    sym_clean = sym.strip().upper() if sym else ""
    splits = corporate_actions.get_splits_for_symbol(sym_clean)
    applied_splits = set()

    matching = [t for t in trades if t[0] and t[0].strip().upper() == sym_clean]
    matching.sort(key=lambda t: _parse_trade_date_iso(t[1]) if len(t) > 1 else "")

    for t in matching:
        t_date = _parse_trade_date_iso(t[1]) if len(t) > 1 else ""
        try:
            typ   = t[2].strip().upper()
            qty   = float(t[3])
            price = float(t[4])
        except:
            continue
        if qty <= 0: continue

        if splits:
            for s_date, ratio in splits:
                if s_date <= t_date and s_date not in applied_splits:
                    total_qty = round(total_qty * ratio, 4)
                    applied_splits.add(s_date)

        if typ == "BUY":
            total_cost += qty * price
            total_qty  += qty
        elif typ == "SELL" and total_qty > 0:
            sell_qty = min(qty, total_qty)
            avg = total_cost / total_qty
            total_cost -= sell_qty * avg
            total_qty  -= sell_qty

    if splits:
        for s_date, ratio in splits:
            if s_date not in applied_splits:
                total_qty = round(total_qty * ratio, 4)
                applied_splits.add(s_date)

    total_qty = max(total_qty, 0.0)
    avg_buy   = round(total_cost / total_qty, 2) if total_qty > 0 else None
    return avg_buy, total_qty


def compute_xirr(cashflows, dates):
    if len(cashflows) < 2: return None
    rate = 0.1
    for _ in range(100):
        t0 = dates[0].toordinal()
        try:
            fv  = sum(cf/(1+rate)**((d.toordinal()-t0)/365.25) for cf,d in zip(cashflows,dates))
            dfv = sum(-((d.toordinal()-t0)/365.25)*cf/(1+rate)**((d.toordinal()-t0)/365.25+1) for cf,d in zip(cashflows,dates))
        except (ZeroDivisionError, OverflowError):
            return None
        if abs(dfv) < 1e-10: break
        new_rate = rate - fv/dfv
        if abs(new_rate - rate) < 1e-7: return new_rate
        rate = new_rate
        if rate <= -1: rate = -0.999
    return None


def _extract_trade_fields(t):
    """Extract (symbol, date_str, action, qty, price) whether t is dict or list/tuple."""
    if isinstance(t, dict):
        s = str(t.get("symbol", "")).strip().upper()
        d = str(t.get("date", "")).strip()
        act = str(t.get("action", "")).strip().upper()
        try:
            q = float(t.get("quantity", 0) or 0)
            p = float(t.get("price", 0) or 0)
        except (ValueError, TypeError):
            q, p = 0.0, 0.0
        return s, d, act, q, p
    elif isinstance(t, (list, tuple)) and len(t) >= 5:
        s = str(t[0]).strip().upper() if t[0] else ""
        d = str(t[1]).strip() if t[1] else ""
        act = str(t[2]).strip().upper() if t[2] else ""
        try:
            q = float(t[3] or 0)
            p = float(t[4] or 0)
        except (ValueError, TypeError):
            q, p = 0.0, 0.0
        return s, d, act, q, p
    return "", "", "", 0.0, 0.0


def compute_portfolio_total_xirr(trades, live_value, valid_symbols=None):
    """Computes overall portfolio XIRR across all matching trades and terminal portfolio value."""
    cashflows, dates = [], []
    valid_set = {s.strip().upper() for s in valid_symbols} if valid_symbols else None

    for t in trades:
        s, raw_d, act, qty, price = _extract_trade_fields(t)
        if not s or qty <= 0 or price <= 0:
            continue
        if valid_set is not None and s not in valid_set:
            continue

        dt = None
        for fmt in ["%d-%m-%Y", "%Y-%m-%d", "%d/%m/%Y", "%d-%b-%Y"]:
            try:
                dt = datetime.strptime(raw_d, fmt).date()
                break
            except (ValueError, TypeError):
                pass
        if not dt:
            continue

        if act == "BUY":
            cashflows.append(-qty * price)
            dates.append(dt)
        elif act == "SELL":
            cashflows.append(qty * price)
            dates.append(dt)

    if live_value and live_value > 0:
        cashflows.append(live_value)
        dates.append(date.today())

    if len(cashflows) < 2:
        return None
    paired = sorted(zip(dates, cashflows))
    dates_sorted = [d for d, _ in paired]
    cash_sorted = [c for _, c in paired]
    r = compute_xirr(cash_sorted, dates_sorted)
    return round(r * 100, 2) if r else None


def get_xirr(sym, trades, current_price):
    cashflows, dates, running_qty = [], [], 0.0
    sym_clean = sym.strip().upper() if sym else ""
    splits = corporate_actions.get_splits_for_symbol(sym_clean)
    applied_splits = set()

    matching = []
    for t in trades:
        s, d, act, q, p = _extract_trade_fields(t)
        if s == sym_clean:
            matching.append((s, d, act, q, p))

    matching.sort(key=lambda t: _parse_trade_date_iso(t[1]) if len(t) > 1 else "")

    for s, raw_d, typ, qty, price in matching:
        try:
            raw = str(raw_d).strip()
            dt  = None
            for fmt in ["%d-%m-%Y","%Y-%m-%d","%d/%m/%Y","%d-%b-%Y"]:
                try: dt = datetime.strptime(raw, fmt).date(); break
                except: pass
            if not dt: continue
            iso_date = dt.strftime("%Y-%m-%d")

            if splits:
                for s_date, ratio in splits:
                    if s_date <= iso_date and s_date not in applied_splits:
                        running_qty = round(running_qty * ratio, 4)
                        applied_splits.add(s_date)

            if typ == "BUY":
                cashflows.append(-qty * price); dates.append(dt)
                running_qty += qty
            elif typ == "SELL":
                sell_qty = min(qty, running_qty) if running_qty > 0 else 0.0
                if sell_qty > 0:
                    cashflows.append(sell_qty * price); dates.append(dt)
                running_qty = max(running_qty - qty, 0.0)
        except:
            continue

    if splits:
        for s_date, ratio in splits:
            if s_date not in applied_splits:
                running_qty = round(running_qty * ratio, 4)
                applied_splits.add(s_date)

    if running_qty > 0 and current_price:
        cashflows.append(running_qty * current_price)
        dates.append(date.today())
    if len(cashflows) < 2: return None
    r = compute_xirr(cashflows, dates)
    return round(r * 100, 2) if r else None
def get_entry_date(sym, trades):
    earliest = None
    for t in trades:
        if not t[0]:
            continue
        if t[0].strip().upper() != sym:
            continue
        try:
            if t[2].strip().upper() != "BUY":
                continue
            raw = str(t[1]).strip()
            dt = None
            for fmt in ["%d-%m-%Y", "%Y-%m-%d", "%d/%m/%Y", "%d-%b-%Y"]:
                try:
                    dt = datetime.strptime(raw, fmt).date()
                    break
                except ValueError:
                    pass
            if dt and (earliest is None or dt < earliest):
                earliest = dt
        except Exception:
            continue
    return earliest

from score_engine import score_symbol


def compute_risk_score(f, tech, score):
    risk = 0.0

    debt_eq = f.get("debt_eq")
    try:
        debt_eq = float(debt_eq) if debt_eq not in (None, "") else None
    except (TypeError, ValueError):
        debt_eq = None
    if debt_eq is not None:
        if debt_eq >= 2:
            risk += 25
        elif debt_eq >= 1.5:
            risk += 18
        elif debt_eq >= 1:
            risk += 10
        elif debt_eq >= 0.5:
            risk += 5

    v_sc = score.get("valuation")
    if isinstance(v_sc, (int, float)):
        risk += max(0, min(20, 20 - v_sc))
    else:
        risk += 5

    rsi = tech.get("rsi")
    try:
        rsi = float(rsi) if rsi not in (None, "") else None
    except (TypeError, ValueError):
        rsi = None
    if rsi is not None:
        if rsi >= 70 or rsi <= 30:
            risk += 10
        else:
            risk += max(0, min(10, abs(rsi - 50) / 5))

    trend = str(tech.get("trend", "")).strip().lower()
    is_bearish = "down" in trend or "bear" in trend
    is_bullish = "up" in trend or "bull" in trend
    if is_bearish:
        risk += 10

    vol_spike = tech.get("vol_spike")
    try:
        vol_spike = float(vol_spike) if vol_spike not in (None, "") else None
    except (TypeError, ValueError):
        vol_spike = None
    if vol_spike is not None and vol_spike >= 2:
        if is_bearish:
            risk += 10
        elif is_bullish:
            risk += 3

    weaknesses = score.get("weaknesses") or []
    risk += min(20, len(weaknesses) * 4)

    risk_score = int(round(max(0, min(100, risk))))
    risk_level = "Low" if risk_score <= 29 else "Medium" if risk_score <= 59 else "High"
    return risk_score, risk_level


# ══════════════════════════════════════════════
# TRADE IMPORTS (data/imports/zerodha/*.csv + data/imports/groww/*.xlsx)
#
# Reuses the broker-specific importers that already live next to the raw
# exports (data/imports/zerodha/import_zerodha.py, data/imports/groww/
# import_groww.py) instead of re-parsing the files with a second, ad-hoc
# CSV reader. Those importers were already fixed/verified against the real
# Zerodha CSV headers (trade_date/trade_type/quantity/price) and the real
# Groww XLSX layout (5 metadata rows, header on row 6) — this file no
# longer duplicates that parsing logic, it just calls it.
#
# They live outside the src/ package (under data/imports/<broker>/), so
# they're loaded by absolute file path rather than a normal import — this
# works regardless of the process's cwd or sys.path, the same way the old
# read_trade_imports() resolved its directory.
# ══════════════════════════════════════════════
def _load_broker_importer(module_name, relative_path):
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    mod_path = os.path.join(repo_root, relative_path)
    spec = importlib.util.spec_from_file_location(module_name, mod_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _resolve_imports_root(imports_dir):
    """Mirror the old read_trade_imports() cwd-independent path resolution:
    try the given path as-is, then relative to cwd, then relative to this
    file's directory and its parent (repo root)."""
    candidates = [
        imports_dir,
        os.path.join(os.getcwd(), imports_dir),
        os.path.join(os.path.dirname(os.path.abspath(__file__)), imports_dir),
        os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), imports_dir),
    ]
    for c in candidates:
        if (os.path.isdir(os.path.join(c, "Sunai", "Zerodha_Stocks")) or
            os.path.isdir(os.path.join(c, "Sunai", "zerodha")) or
            os.path.isdir(os.path.join(c, "zerodha")) or
            os.path.isdir(os.path.join(c, "Father", "Groww_Stocks")) or
            os.path.isdir(os.path.join(c, "Father", "groww")) or
            os.path.isdir(os.path.join(c, "groww")) or
            os.path.isdir(os.path.join(c, "Wife"))):
            return c
    return imports_dir


def load_all_trades(imports_dir="data/imports"):
    """Loads every Zerodha CSV and Groww XLSX under data/imports
    via the existing broker-specific importers and returns the combined list
    of master-schema trade dicts (symbol/action/quantity/price/...)."""
    imports_root = _resolve_imports_root(imports_dir)
    zerodha_dir = os.path.join(imports_root, "Sunai", "Zerodha_Stocks")
    if not os.path.isdir(zerodha_dir):
        zerodha_dir = os.path.join(imports_root, "Sunai", "zerodha")
    if not os.path.isdir(zerodha_dir):
        zerodha_dir = os.path.join(imports_root, "zerodha")

    groww_dir = os.path.join(imports_root, "Father", "Groww_Stocks")
    if not os.path.isdir(groww_dir):
        groww_dir = os.path.join(imports_root, "Father", "groww")
    if not os.path.isdir(groww_dir):
        groww_dir = os.path.join(imports_root, "groww")

    trades = []

    if os.path.isdir(zerodha_dir):
        zerodha_mod = _load_broker_importer(
            "_zerodha_importer", os.path.join(zerodha_dir, "import_zerodha.py")
        )
        for path in sorted(glob.glob(os.path.join(zerodha_dir, "*.csv"))):
            if "-MF_" in os.path.basename(path) or "_MF" in os.path.basename(path):
                continue
            try:
                trades.extend(zerodha_mod.import_zerodha(path))
            except Exception as e:
                log.warning(f"  Zerodha import failed for {os.path.basename(path)}: {e}")

    if os.path.isdir(groww_dir):
        groww_mod = _load_broker_importer(
            "_groww_importer", os.path.join(groww_dir, "import_groww.py")
        )
        for path in sorted(glob.glob(os.path.join(groww_dir, "*.xlsx"))):
            if "Mutual_Funds" in os.path.basename(path) or "MF" in os.path.basename(path):
                continue
            try:
                trades.extend(groww_mod.import_groww(path))
            except Exception as e:
                log.warning(f"  Groww import failed for {os.path.basename(path)}: {e}")

    log.info(f"Loaded {len(trades)} raw trade rows from data/imports (Zerodha + Groww)")
    trades.sort(key=lambda t: str(t.get("date", "")))
    return trades


def load_wife_trades(imports_dir="data/imports"):
    """Loads all CSV tradebook files under data/imports/Wife/ using Zerodha CSV format."""
    imports_root = _resolve_imports_root(imports_dir)
    wife_dir = os.path.join(imports_root, "Wife")
    trades = []

    if os.path.isdir(wife_dir):
        importer_candidates = [
            os.path.join(imports_root, "Sunai", "Zerodha_Stocks", "import_zerodha.py"),
            os.path.join(imports_root, "Sunai", "zerodha", "import_zerodha.py"),
            os.path.join(imports_root, "zerodha", "import_zerodha.py"),
            os.path.join(wife_dir, "import_zerodha.py"),
        ]
        zerodha_importer_path = next((p for p in importer_candidates if os.path.isfile(p)), None)
        if zerodha_importer_path:
            zerodha_mod = _load_broker_importer("_zerodha_importer_wife", zerodha_importer_path)
            for path in sorted(glob.glob(os.path.join(wife_dir, "*.csv"))):
                try:
                    trades.extend(zerodha_mod.import_zerodha(path))
                except Exception as e:
                    log.warning(f"  Wife import failed for {os.path.basename(path)}: {e}")

    log.info(f"Loaded {len(trades)} raw trade rows from data/imports/Wife")
    trades.sort(key=lambda t: str(t.get("date", "")))
    return trades


def compute_holdings(trades):
    book = {}  # (broker, sym) -> [cost, qty]
    applied_splits = {}  # (broker, sym) -> set of applied split dates
    last_isin = {}  # (broker, sym) -> isin

    sorted_trades = sorted(trades, key=lambda t: _parse_trade_date_iso(t.get("date", "")))

    for t in sorted_trades:
        sym = str(t.get("symbol", "")).strip().upper()
        if not sym:
            continue
        isin = str(t.get("isin", "")).strip().upper() or sym

        try:
            action = str(t.get("action", "")).strip().upper()
            t_qty   = float(t.get("quantity", 0) or 0)
            t_price = float(t.get("price", 0) or 0)
        except (TypeError, ValueError):
            continue
        if t_qty <= 0:
            continue

        broker = str(t.get("broker", "Combined")).strip().title() or "Combined"
        key = (broker, sym)
        last_isin[key] = isin

        if key not in book:
            book[key] = [0.0, 0.0]
            applied_splits[key] = set()

        t_date = _parse_trade_date_iso(t.get("date", ""))
        splits = corporate_actions.get_splits_for_symbol(sym)
        if splits:
            for s_date, ratio in splits:
                if s_date <= t_date and s_date not in applied_splits[key]:
                    book[key][1] = round(book[key][1] * ratio, 4)
                    applied_splits[key].add(s_date)

        if action == "BUY":
            book[key][0] += t_qty * t_price
            book[key][1] += t_qty
        elif action == "SELL" and book[key][1] > 0:
            sell_qty = min(t_qty, book[key][1])
            avg = book[key][0] / book[key][1]
            book[key][0] -= sell_qty * avg
            book[key][1] -= sell_qty

    # Apply any remaining splits that occurred after the last trade date
    for (broker, sym), vals in book.items():
        splits = corporate_actions.get_splits_for_symbol(sym)
        if splits:
            for s_date, ratio in splits:
                if s_date not in applied_splits.get((broker, sym), set()):
                    vals[1] = round(vals[1] * ratio, 4)
                    applied_splits[(broker, sym)].add(s_date)

    holdings = {}
    for (broker, sym), (cost, qty) in book.items():
        if qty > 1e-4:
            isin = last_isin.get((broker, sym), sym)
            holdings[f"{broker}:{sym}"] = {
                "symbol": sym,
                "isin": isin,
                "broker": broker,
                "avg_buy": round(cost / qty, 2),
                "qty": round(qty, 4),
                "cost": round(cost, 2)
            }
    return holdings


import math

def is_valid_price(p):
    return p is not None and isinstance(p, (int, float)) and not math.isnan(p) and p > 0

def build_portfolio(prices, imports_dir="data/imports", fund_map=None, source_map=None, tech_map=None, trades=None, exclude_smallcases=False):
    if fund_map is None: fund_map = {}
    if source_map is None: source_map = {}
    if tech_map is None: tech_map = {}
    if trades is None:
        trades = load_all_trades(imports_dir)
    holdings = compute_holdings(trades)

    smallcase_map, smallcase_symbols = smallcase_loader.load_all_smallcases(imports_dir)
    
    if exclude_smallcases:
        broker_sym_set = {h["symbol"] for h in holdings.values() if h.get("qty", 0) > 0}
        smallcase_loader.generate_smallcase_audit(broker_sym_set, smallcase_map)

    # Compute combined natively (while retaining per-account attribution and missing-price audit)
    combined_dict = {}
    account_rows = []
    missing_price_holdings = []

    for key, h in holdings.items():
        sym = h["symbol"]
        norm_sym = smallcase_loader.normalize_symbol(sym)
        if exclude_smallcases and norm_sym in smallcase_symbols:
            # Stock is held in a smallcase -> completely excluded from Portfolio tab
            continue

        qty = h["qty"]
        invested_raw = h["cost"]
        broker = h.get("broker", "Combined")
        account_label = "Self - Zerodha" if broker.lower() == "zerodha" else ("Dad - Groww" if broker.lower() == "groww" else broker)
        cmp = prices.get(sym)
        if not is_valid_price(cmp):
            missing_price_holdings.append({
                "symbol": sym,
                "broker": broker,
                "account": account_label,
                "isin": h.get("isin", ""),
                "shares": round(qty, 4),
                "avg_buy": round(h.get("avg_buy", 0.0), 2),
                "invested": round(invested_raw, 2),
            })
            continue

        invested = round(invested_raw, 2)
        value    = round(cmp * qty, 2)
        pnl_acct = round(value - invested, 2)
        ret_acct = round((pnl_acct / invested) * 100, 2) if invested else 0.0

        account_rows.append({
            "symbol": sym,
            "broker": broker,
            "account": account_label,
            "shares": round(qty, 4),
            "avg_buy": round(invested / qty, 2) if qty else 0.0,
            "cmp": cmp,
            "invested": invested,
            "value": value,
            "pnl": pnl_acct,
            "return_pct": ret_acct,
            "isins": {h.get("isin", key)},
            "investment_source": "SELF" if broker.lower() == "zerodha" else ("DAD" if broker.lower() == "groww" else broker.upper()),
            "mcap_cr": (fund_map or {}).get(sym, {}).get("mcap_cr"),
        })
        
        if sym not in combined_dict:
            combined_dict[sym] = {
                "symbol": sym,
                "shares": 0.0,
                "invested": 0.0,
                "value": 0.0,
                "cmp": cmp,
                "isins": set(),
                "brokers": set()
            }
        combined_dict[sym]["shares"] += qty
        combined_dict[sym]["invested"] += invested
        combined_dict[sym]["value"] += value
        combined_dict[sym]["isins"].add(h.get("isin", key))
        combined_dict[sym]["brokers"].add(broker)

    combined_rows = []
    portfolio_live_value_c = sum(c["value"] for c in combined_dict.values())

    # Convert trades to legacy row format for XIRR calculation
    # (get_xirr/compute_xirr expect [symbol, date, type, qty, price] list rows,
    # but trades from load_all_trades() are master-schema dicts)
    legacy_trades = trades_to_legacy_rows(trades)

    for sym, c in combined_dict.items():
        if c["shares"] <= 0: continue
        c["avg_buy"] = round(c["invested"] / c["shares"], 2)
        c["pnl"] = round(c["value"] - c["invested"], 2)
        c["return_pct"] = round((c["pnl"] / c["invested"]) * 100, 2) if c["invested"] else 0
        c["wt_pct"] = round((c["value"] / portfolio_live_value_c) * 100, 2) if portfolio_live_value_c else 0
        c["not_gt_5pct"] = c["wt_pct"]
        c["mcap_cr"] = (fund_map or {}).get(sym, {}).get("mcap_cr")
        
        # Momentum returns
        t = tech_map.get(sym) or {}
        c["day_chg_pct"] = t.get("day_chg_pct", "")
        c["return_1w"] = t.get("return_1w", "")
        c["return_1m"] = t.get("return_1m", "")
        c["return_3m"] = t.get("return_3m", "")
        c["return_6m"] = t.get("return_6m", "")
        c["return_12m"] = t.get("return_12m", "")
        c["12_months"] = c["return_12m"]

        # XIRR calculation per symbol (using legacy row format for get_xirr compatibility)
        try:
            xirr_val = get_xirr(sym, legacy_trades, c["cmp"])
            c["xirr"] = xirr_val if xirr_val is not None else ""
        except Exception:
            c["xirr"] = ""

        # Suggested Exit Target % — 20% annualised XIRR equivalent target
        try:
            entry_dt = get_entry_date(sym, legacy_trades)
            if entry_dt is not None:
                holding_days = (date.today() - entry_dt).days
                # 20% annualised XIRR equivalent: ((1.20)^(days/365)) - 1
                xirr_equiv = ((1.20 ** (holding_days / 365)) - 1) * 100
                c["suggested_exit_target"] = f"20% XIRR: {xirr_equiv:.2f}%"
            else:
                c["suggested_exit_target"] = "N/A"
        except Exception:
            c["suggested_exit_target"] = "N/A"

        if sym in source_map and source_map[sym]:
            c["investment_source"] = source_map[sym].upper()
        elif fund_map.get(sym, {}).get("sector") == "ETFs" or "BEES" in sym.upper() or sym.upper().endswith("ETF") or sym.upper() in ("ICICIB22", "CPSEETF", "SETFNIF50", "GOLDBEES", "NIFTYBEES"):
            c["investment_source"] = "ETF"
        elif c.get("brokers") == {"Groww"}:
            c["investment_source"] = "DAD"
        elif c.get("brokers") == {"Zerodha"}:
            c["investment_source"] = "SELF"
        elif "Zerodha" in c.get("brokers", set()) and "Groww" in c.get("brokers", set()):
            c["investment_source"] = "SELF & DAD"
        elif c["invested"] > 0:
            c["investment_source"] = "SELF"
        else:
            c["investment_source"] = "UNKNOWN"

        if c["investment_source"] == "ETF":
            # ETFs represent broad basket/index allocation — exempt from generic -7% stock stop-loss
            c["sl_price"] = ""
            c["target"] = ""
            c["buy_more"] = round(c["avg_buy"] * 0.90, 2)
            if len(c["isins"]) > 1 and sym not in corporate_actions.SPLIT_REGISTRY:
                c["signal"] = "REQUIRES REVIEW (Corp Action)"
            elif c["cmp"] <= c["buy_more"]:
                c["signal"] = "BUY MORE"
            else:
                c["signal"] = "HOLD"
        else:
            c["sl_price"] = round(c["avg_buy"] * (1 - SL_PCT), 2)
            c["target"] = round(c["avg_buy"] * (1 + TARGET_PCT), 2)
            c["buy_more"] = round(c["avg_buy"] * 0.90, 2)
            if len(c["isins"]) > 1 and sym not in corporate_actions.SPLIT_REGISTRY:
                c["signal"] = "REQUIRES REVIEW (Corp Action)"
            elif c["cmp"] <= c["sl_price"]:
                c["signal"] = "SELL - SL HIT"
            elif c["cmp"] >= c["target"]:
                c["signal"] = "TARGET HIT - TRIM"
            elif c["cmp"] <= c["buy_more"]:
                c["signal"] = "BUY MORE"
            else:
                c["signal"] = "HOLD"
            
        combined_rows.append(c)

    valid_syms = {c["symbol"] for c in combined_rows}
    portfolio_xirr = compute_portfolio_total_xirr(trades, portfolio_live_value_c, valid_symbols=valid_syms)

    # We return an empty list for groww and zerodha to avoid breaking unpacking downstream
    return {
        "groww": [],
        "zerodha": [],
        "combined": combined_rows,
        "account_rows": account_rows,
        "missing_price_holdings": missing_price_holdings,
        "portfolio_xirr": portfolio_xirr,
    }


def write_portfolio(
    sh,
    portfolio_dict,
    tab_name="Portfolio",
    view_title=None,
    fund_map=None,
    mf_holdings=None,
    mf_tax_data=None,
    reset_targets=False,
    smallcase_data=None,
    tech_map=None,
    rev_map=None,
    score_map=None,
    price_timestamp=None,
):
    headers = PORTFOLIO_COLUMNS
    col_keys = {
        "Shares": "shares", "Avg Buy": "avg_buy", "CMP": "cmp",
        "Day Chg%": "day_chg_pct", "1W Return %": "return_1w",
        "1M Return %": "return_1m", "3M Return %": "return_3m", "6M Return %": "return_6m",
        "12 Months": "return_12m",
        "Invested": "invested", "Value": "value", "P&L": "pnl",
        "Not > 5%": "not_gt_5pct",
        "XIRR": "xirr",
        "Return %": "return_pct", "Suggested Exit Target %": "suggested_exit_target", "Wt %": "wt_pct",
        "Stop Loss": "sl_price", "Target": "target", "Buy More@": "buy_more", "Signal": "signal"
    }

    all_data = [headers]
    header_indices = []
    subtotal_indices = []

    combined_rows = portfolio_dict.get("combined", [])

    header_indices.append(len(all_data))
    group_row = [""] * len(headers)
    default_title = "WIFE PORTFOLIO - VIEW ONLY" if "wife" in tab_name.lower() else "COMBINED - PORTFOLIO VIEW ONLY"
    group_row[SYMBOL_COL] = view_title or default_title
    all_data.append(group_row)
    
    if combined_rows:
        for r in combined_rows:
            sym = r["symbol"]
            row_data = [""] * len(headers)
            row_data[SYMBOL_COL] = sym
            for col_name, key in col_keys.items():
                if col_name in headers:
                    row_data[headers.index(col_name)] = r.get(key, "")
            all_data.append(row_data)
            
    subtotal_indices.append(len(all_data))
    tot_inv = sum(r["invested"] for r in combined_rows)
    tot_val = sum(r["value"] for r in combined_rows)
    tot_pnl = round(tot_val - tot_inv, 2)
    tot_ret = round((tot_pnl / tot_inv) * 100, 2) if tot_inv else 0
    tot_xirr = portfolio_dict.get("portfolio_xirr")
    
    subtotal_row = [""] * len(headers)
    subtotal_row[SYMBOL_COL] = "WIFE PORTFOLIO TOTAL" if "wife" in tab_name.lower() else "COMBINED TOTAL"
    if "Invested" in headers: subtotal_row[headers.index("Invested")] = round(tot_inv, 2)
    if "Value" in headers: subtotal_row[headers.index("Value")] = round(tot_val, 2)
    if "P&L" in headers: subtotal_row[headers.index("P&L")] = tot_pnl
    if "Not > 5%" in headers: subtotal_row[headers.index("Not > 5%")] = 100.0
    if "XIRR" in headers and tot_xirr is not None: subtotal_row[headers.index("XIRR")] = tot_xirr
    if "Return %" in headers: subtotal_row[headers.index("Return %")] = tot_ret
    all_data.append(subtotal_row)

    portfolio_table_end = len(all_data)

    try:
        ws = sh.worksheet(tab_name)
    except Exception:
        ws = sh.add_worksheet(tab_name, rows=len(all_data) + 60, cols=len(headers))

    # ── Sector Allocation & Portfolio Rebalancing Dashboard (Portfolio Tab) ───
    sector_meta = {}
    if tab_name == "Portfolio" and combined_rows:
        try:
            import sector_allocation
            existing_rows = []
            try:
                raw_existing = ws.get_all_values()
                if isinstance(raw_existing, list):
                    existing_rows = raw_existing
            except Exception:
                existing_rows = []

            sheet_targets, sheet_reset = sector_allocation.extract_targets_from_sheet(existing_rows)
            resolved_fund_map = sector_allocation.enrich_fund_map_from_sheet(sh, fund_map)
            eff_account_rows = portfolio_dict.get("account_rows")
            eff_missing_prices = portfolio_dict.get("missing_price_holdings")
            eff_smallcase_data = smallcase_data
            if eff_smallcase_data is None and eff_account_rows is not None:
                eff_smallcase_data = smallcase_loader.load_smallcase_holdings_detailed()

            sector_data = sector_allocation.build_sector_allocation_data(
                combined_rows,
                fund_map=resolved_fund_map,
                mf_holdings=mf_holdings,
                mf_tax_data=mf_tax_data,
                sheet_targets=sheet_targets,
                reset_requested=(reset_targets or sheet_reset),
                account_rows=eff_account_rows,
                smallcase_data=eff_smallcase_data,
                tech_map=tech_map,
                rev_map=rev_map,
                score_map=score_map,
                missing_price_holdings=eff_missing_prices,
                price_timestamp=price_timestamp,
            )
            sector_meta = sector_allocation.append_sector_dashboard_rows(all_data, sector_data, len(headers))
        except Exception as e:
            log.warning(f"Could not build Sector Allocation Dashboard for Portfolio tab: {e}", exc_info=True)
            sector_meta = {}

    # ── Monthly Realised Profit & Loss (Portfolio Tab) ────────────────────────
    # Positioned below the Portfolio table.
    # Strictly separated tables for Zerodha (Sunai) and Groww (Father) with months as horizontal columns.
    pnl_pos_neg_cells = []
    pnl_currency_cells = []
    pnl_merges = []
    pnl_banner_indices = []
    pnl_stat_indices = []
    pnl_col_header_indices = []
    pnl_total_row_indices = []
    pnl_loss_cell_indices = []

    if tab_name == "Portfolio":
        try:
            import realised_pnl as _rpnl
            rp_res = _rpnl.compute_horizontal_realised_pnl()
        except Exception as e:
            log.warning(f"Could not compute horizontal realised P&L for Portfolio tab: {e}")
            rp_res = {"Zerodha": {}, "Groww": {}}

        def pad_pnl(row_data):
            return row_data + [""] * max(0, len(headers) - len(row_data))

        from datetime import datetime as _dt
        _now = _dt.now()
        _cur_fy_start = _now.year if _now.month >= 4 else _now.year - 1
        cur_fy_lbl = f"FY {str(_cur_fy_start)[2:]}-{str(_cur_fy_start + 1)[2:]}"

        brokers_config = [
            ("Zerodha", "ZERODHA (SUNAI) — MONTHLY REALISED PROFIT & LOSS (STOCKS & MUTUAL FUNDS)"),
            ("Groww", "GROWW (FATHER) — MONTHLY REALISED PROFIT & LOSS (STOCKS & MUTUAL FUNDS)"),
        ]

        for broker_key, banner_title in brokers_config:
            b_matrix = rp_res.get(broker_key, {})
            b_grid = b_matrix.get("grid", {})
            b_fys = b_matrix.get("fy_labels", [])
            b_tot = b_matrix.get("all_time_total", 0.0)
            b_stk = b_matrix.get("stock_tot", 0.0)
            b_mf = b_matrix.get("mf_tot", 0.0)
            all_time_months = b_matrix.get("all_time_months", [0.0] * 12)

            # Blank separator row
            all_data.append(pad_pnl([]))

            # 1. Section Header Banner
            b_idx = len(all_data)
            pnl_banner_indices.append(b_idx)
            all_data.append(pad_pnl([banner_title]))
            pnl_merges.append((b_idx, b_idx + 1, 0, len(headers)))

            # 2. Subtitle / Stats Bar
            s_idx = len(all_data)
            pnl_stat_indices.append(s_idx)
            stat_text = (
                f"All-Time Realised P&L: ₹{b_tot:+,.2f}  |  "
                f"Stocks: ₹{b_stk:+,.2f}  |  "
                f"Mutual Funds: ₹{b_mf:+,.2f}"
            )
            all_data.append(pad_pnl([stat_text]))
            pnl_merges.append((s_idx, s_idx + 1, 0, len(headers)))

            # 3. Column Headers: Financial Year | Apr | May ... | Mar | FY Total | Loss-Making Stocks & Mutual Funds
            ch_idx = len(all_data)
            pnl_col_header_indices.append(ch_idx)
            col_headers = ["Financial Year"] + _rpnl.MONTHS_FY + ["FY Total", "Loss-Making Stocks & Mutual Funds (by Month)"]
            all_data.append(pad_pnl(col_headers))
            if len(headers) > 14:
                pnl_merges.append((ch_idx, ch_idx + 1, 14, len(headers)))

            if b_fys:
                # 4. FY Rows (Horizontal: 12 months in columns B..M)
                for fy_lbl in b_fys:
                    fy_data = b_grid.get(fy_lbl, {})
                    m_vals = fy_data.get("months", [0.0] * 12)
                    fy_tot = fy_data.get("fy_total", 0.0)
                    loss_str = fy_data.get("loss_details", "None (All Profitable)")

                    r_idx = len(all_data)
                    lbl_text = f"{fy_lbl} (Current)" if fy_lbl == cur_fy_lbl else fy_lbl
                    row_cells = [lbl_text]

                    # 12 monthly values across columns B..M (indices 1..12)
                    for c_off, m_val in enumerate(m_vals):
                        col_idx = 1 + c_off
                        if abs(m_val) > 0.01:
                            row_cells.append(m_val)
                            pnl_pos_neg_cells.append((r_idx, col_idx, m_val))
                            pnl_currency_cells.append((r_idx, col_idx))
                        else:
                            row_cells.append("-")

                    # FY Total in column N (index 13)
                    row_cells.append(fy_tot)
                    pnl_pos_neg_cells.append((r_idx, 13, fy_tot))
                    pnl_currency_cells.append((r_idx, 13))

                    # Loss details in column O (index 14)
                    row_cells.append(loss_str)
                    all_data.append(pad_pnl(row_cells))

                    if len(headers) > 14:
                        pnl_merges.append((r_idx, r_idx + 1, 14, len(headers)))
                    pnl_loss_cell_indices.append((r_idx, 14))

                # 5. All-Time Total Row
                tot_idx = len(all_data)
                pnl_total_row_indices.append(tot_idx)
                tot_cells = ["All-Time Total"]
                for c_off, m_val in enumerate(all_time_months):
                    col_idx = 1 + c_off
                    if abs(m_val) > 0.01:
                        tot_cells.append(m_val)
                        pnl_pos_neg_cells.append((tot_idx, col_idx, m_val))
                        pnl_currency_cells.append((tot_idx, col_idx))
                    else:
                        tot_cells.append("-")

                tot_cells.append(b_tot)
                pnl_pos_neg_cells.append((tot_idx, 13, b_tot))
                pnl_currency_cells.append((tot_idx, 13))
                tot_cells.append("All-Time Total across all historical trades")
                all_data.append(pad_pnl(tot_cells))

                if len(headers) > 14:
                    pnl_merges.append((tot_idx, tot_idx + 1, 14, len(headers)))
            else:
                all_data.append(pad_pnl([f"No trade records available for {broker_key}."]))

    father_sold_meta = {}
    sunai_sold_meta = {}
    if tab_name == "Portfolio":
        try:
            import father_sold_analysis as _fsa
            father_sold_meta = _fsa.append_father_sold_section(all_data, len(headers))
            sunai_sold_meta = _fsa.append_sunai_sold_section(
                all_data,
                len(headers),
                name_map=locals().get("resolved_fund_map", fund_map),
            )
        except Exception as e:
            log.warning(f"Could not compute Sold Stocks analysis for Portfolio tab: {e}", exc_info=True)
            father_sold_meta = {}
            sunai_sold_meta = {}

    # Clear any native conditional formatting rules & charts before updating
    try:
        rules = sh.fetch_sheet_metadata({"includeGridData": False})
        sheet_meta = next((s for s in rules.get('sheets', []) if s.get('properties', {}).get('sheetId') == ws.id), None)
        if sheet_meta:
            clear_pre_reqs = []
            cond_formats = sheet_meta.get("conditionalFormats", [])
            if cond_formats:
                clear_pre_reqs.extend([{"deleteConditionalFormatRule": {"sheetId": ws.id, "index": 0}} for _ in cond_formats])
            existing_charts = sheet_meta.get("charts", [])
            if existing_charts:
                clear_pre_reqs.extend([{"deleteEmbeddedObject": {"objectId": ch["chartId"]}} for ch in existing_charts if "chartId" in ch])
            if clear_pre_reqs:
                sheet_writer.batch_update_safe(sh, clear_pre_reqs)
    except Exception as e:
        log.warning(f"Could not clear conditional formats/charts on {tab_name}: {e}")

    sheet_writer.clear_sheet_safe(ws)

    sheet_writer.update_sheet_safe(ws, "A1", all_data, value_input_option="USER_ENTERED")
    log.info(f"write_portfolio: wrote {len(all_data)} rows to '{tab_name}'")
    profiler.increment("Rows written", len(all_data))

    nc = len(headers)
    width_map = {
        "Symbol": 140, "Shares": 65, "Avg Buy": 85, "CMP": 85,
        "Day Chg%": 75, "1W Return %": 75, "1M Return %": 80, "3M Return %": 80, "6M Return %": 80,
        "12 Months": 90,
        "Invested": 95, "Value": 115, "P&L": 85, "Not > 5%": 75, "XIRR": 65, "Return %": 65, "Suggested Exit Target %": 130, "Wt %": 55,
        "Stop Loss": 70, "Target": 70, "Buy More@": 70, "Signal": 110
    }
    widths = [width_map.get(h, 70) for h in headers]
    
    reqs = sheet_formatter.clear_all_formatting_reqs(ws.id) + sheet_formatter.get_structural_format_reqs(
        ws.id, max(0, portfolio_table_end - 1), nc, widths=widths, freeze_rows=1, freeze_cols=1)

    # Read market cap from GITHUB DATA tab (and Fundamentals Cache) for canonical symbol colour coding
    github_mcap_map = {}
    try:
        gd_ws = sh.worksheet("GITHUB DATA")
        gd_rows = gd_ws.get_all_values()
        if len(gd_rows) > 2:
            hdr = gd_rows[1]
            from github_data_builder import GITHUB_DATA_COLS
            s_idx = hdr.index("Symbol") if "Symbol" in hdr else GITHUB_DATA_COLS["symbol"]
            m_idx = hdr.index("Mkt Cap Cr") if "Mkt Cap Cr" in hdr else GITHUB_DATA_COLS["mcap"]
            from sheet_formatter import is_mcap_section_row
            for g_row in gd_rows[2:]:
                if is_mcap_section_row(g_row):
                    continue
                if len(g_row) > max(s_idx, m_idx):
                    s_name = g_row[s_idx].strip().upper()
                    m_val = g_row[m_idx].strip()
                    if s_name and m_val:
                        github_mcap_map[s_name] = m_val
    except Exception as e:
        log.warning(f"Could not read GITHUB DATA tab for symbol formatting: {e}")

    # Fallback to Fundamentals Cache if any symbols missing (read-only, never creates worksheet)
    if any(r.get("symbol") and r["symbol"].upper() not in github_mcap_map for r in combined_rows):
        try:
            cache_ws = sh.worksheet("Fundamentals Cache")
            c_rows = cache_ws.get_all_values()[1:]
            for row in c_rows:
                if not row or not row[0]: continue
                s_name = row[0].strip().upper()
                try:
                    c_data = json.loads(row[2])
                    if s_name not in github_mcap_map and c_data.get("mcap_cr"):
                        github_mcap_map[s_name] = c_data.get("mcap_cr")
                except Exception:
                    pass
        except Exception:
            pass

    currency_cols = ["Avg Buy", "CMP", "Invested", "Value", "P&L", "Stop Loss", "Target", "Buy More@"]
    for col_name in currency_cols:
        if col_name in headers:
            col_idx = headers.index(col_name)
            reqs += sheet_formatter.get_currency_format_reqs(ws.id, 1, portfolio_table_end, col_idx, col_idx + 1)

    pct_cols = [
        "Day Chg%", "1W Return %", "1M Return %", "3M Return %", "6M Return %", "12 Months",
        "Not > 5%", "XIRR", "Return %", "Wt %"
    ]
    for col_name in pct_cols:
        if col_name in headers:
            col_idx = headers.index(col_name)
            reqs += sheet_formatter.get_percentage_format_reqs(ws.id, 1, portfolio_table_end, col_idx, col_idx + 1)
            

    for i, row in enumerate(all_data[:portfolio_table_end]):
        rn = i
        if i == 0 or len(row) <= SYMBOL_COL or row[SYMBOL_COL] == "" or "SUBTOTAL" in row[SYMBOL_COL] or "TOTAL" in row[SYMBOL_COL] or "GROWW" in row[SYMBOL_COL] or "ZERODHA" in row[SYMBOL_COL] or "COMBINED" in row[SYMBOL_COL]:
            continue

        # Color Symbol with exact same logic and colours used in GITHUB DATA (Market Cap Tier)
        sym = str(row[SYMBOL_COL]).strip().upper()
        matched_h = next((h for h in combined_rows if h.get("symbol", "").upper() == sym), None)
        mcap_val = (matched_h.get("mcap_cr") if matched_h else None) or github_mcap_map.get(sym)
        if mcap_val is not None:
            try:
                v_str = str(mcap_val).replace("%", "").replace(",", "").replace("₹", "").replace(" Cr", "").strip()
                v_mcap = float(v_str)
                if v_mcap >= 25000:     cb, cf = "d9ead3", "0b8043"   # Large Cap
                elif v_mcap >= 5000:    cb, cf = "d9eaf7", "1565c0"   # Mid Cap
                elif v_mcap > 0:        cb, cf = "fde9d9", "c62828"   # Small Cap
                else:                   cb, cf = None, None
                if cb and cf:
                    reqs.append(sheet_formatter.color_cell_req(ws.id, rn, SYMBOL_COL, cb, cf))
            except (ValueError, TypeError):
                pass

        if "Stop Loss" in headers:
            reqs.append(sheet_formatter.color_cell_req(ws.id, rn, headers.index("Stop Loss"), "fde9d9", "c62828", bold=False))
        if "Target" in headers:
            reqs.append(sheet_formatter.color_cell_req(ws.id, rn, headers.index("Target"), "d9ead3", "0b8043", bold=False))
        if "Buy More@" in headers:
            reqs.append(sheet_formatter.color_cell_req(ws.id, rn, headers.index("Buy More@"), "e8f0fe", "1967d2", bold=False))

        # Invested vs Value colour coding
        if "Invested" in headers and "Value" in headers:
            inv_idx = headers.index("Invested")
            val_idx = headers.index("Value")
            try:
                inv_v = float(str(row[inv_idx]).replace("₹", "").replace(",", "").strip())
                val_v = float(str(row[val_idx]).replace("₹", "").replace(",", "").strip())
                if val_v > inv_v:
                    reqs.append(sheet_formatter.color_cell_req(ws.id, rn, val_idx, "d9ead3", "0b8043", bold=False))
                    reqs.append(sheet_formatter.color_cell_req(ws.id, rn, inv_idx, "fde9d9", "c62828", bold=False))
                elif val_v < inv_v:
                    reqs.append(sheet_formatter.color_cell_req(ws.id, rn, val_idx, "fde9d9", "c62828", bold=False))
                    reqs.append(sheet_formatter.color_cell_req(ws.id, rn, inv_idx, "d9ead3", "0b8043", bold=False))
            except (ValueError, TypeError):
                pass

        # Color P&L with canonical green/red
        if "P&L" in headers:
            pnl_idx = headers.index("P&L")
            try:
                pnl_v = float(str(row[pnl_idx]).replace("₹", "").replace(",", "").strip())
                if pnl_v > 0:
                    reqs.append(sheet_formatter.color_cell_req(ws.id, rn, pnl_idx, "d9ead3", "0b8043", bold=True))
                elif pnl_v < 0:
                    reqs.append(sheet_formatter.color_cell_req(ws.id, rn, pnl_idx, "fde9d9", "c62828", bold=True))
            except (ValueError, TypeError):
                pass

        # Color Not > 5% with continuous colour scale from Green (0.1%) to Red (5.0%)
        if "Not > 5%" in headers:
            n5_idx = headers.index("Not > 5%")
            try:
                n5_raw = str(row[n5_idx]).replace("%", "").replace(",", "").strip()
                n5_val = float(n5_raw) if n5_raw else None
                if n5_val is not None:
                    bg, fg = sheet_formatter.get_continuous_green_to_red_rgb(n5_val, min_val=0.1, max_val=5.0)
                    if bg and fg:
                        reqs.append(sheet_formatter.color_cell_req(ws.id, rn, n5_idx, bg, fg, bold=(n5_val > 5.0)))
            except (ValueError, TypeError):
                pass

        # Color XIRR with canonical green/red
        if "XIRR" in headers:
            xirr_idx = headers.index("XIRR")
            try:
                xirr_v = float(str(row[xirr_idx]).replace("%", "").replace(",", "").strip())
                if xirr_v > 0:
                    reqs.append(sheet_formatter.color_cell_req(ws.id, rn, xirr_idx, "d9ead3", "0b8043", bold=True))
                elif xirr_v < 0:
                    reqs.append(sheet_formatter.color_cell_req(ws.id, rn, xirr_idx, "fde9d9", "c62828", bold=True))
            except (ValueError, TypeError):
                pass

        # Color Return % with canonical green/red
        if "Return %" in headers:
            ret_idx = headers.index("Return %")
            try:
                ret_v = float(str(row[ret_idx]).replace("%", "").replace(",", "").strip())
                if ret_v > 0:
                    reqs.append(sheet_formatter.color_cell_req(ws.id, rn, ret_idx, "d9ead3", "0b8043", bold=True))
                elif ret_v < 0:
                    reqs.append(sheet_formatter.color_cell_req(ws.id, rn, ret_idx, "fde9d9", "c62828", bold=True))
            except (ValueError, TypeError):
                pass

        # Color Signal badge
        if "Signal" in headers:
            sig_idx = headers.index("Signal")
            sig_v = str(row[sig_idx]).strip()
            if "BUY MORE" in sig_v:
                reqs.append(sheet_formatter.color_cell_req(ws.id, rn, sig_idx, "c6efce", "276221", bold=True))
            elif "TARGET HIT" in sig_v:
                reqs.append(sheet_formatter.color_cell_req(ws.id, rn, sig_idx, "d9ead3", "0b8043", bold=True))
            elif "SELL" in sig_v or "SL HIT" in sig_v:
                reqs.append(sheet_formatter.color_cell_req(ws.id, rn, sig_idx, "fde9d9", "c62828", bold=True))
            elif "HOLD" in sig_v:
                reqs.append(sheet_formatter.color_cell_req(ws.id, rn, sig_idx, "fff2cc", "7f4f00", bold=True))
            elif "REVIEW" in sig_v:
                reqs.append(sheet_formatter.color_cell_req(ws.id, rn, sig_idx, "fce8b2", "7f4f00", bold=True))

        # Format Suggested Exit Target % column — wrap text, blue tint
        if "Suggested Exit Target %" in headers:
            set_idx = headers.index("Suggested Exit Target %")
            if set_idx < len(row) and str(row[set_idx]).strip() not in ("", "N/A"):
                reqs.append({
                    "repeatCell": {
                        "range": {
                            "sheetId": ws.id,
                            "startRowIndex": rn,
                            "endRowIndex": rn + 1,
                            "startColumnIndex": set_idx,
                            "endColumnIndex": set_idx + 1,
                        },
                        "cell": {
                            "userEnteredFormat": {
                                "wrapStrategy": "WRAP",
                                "verticalAlignment": "MIDDLE",
                                "backgroundColor": sheet_formatter.hex_rgb("e8f0fe"),
                                "textFormat": {
                                    "foregroundColor": sheet_formatter.hex_rgb("1a237e"),
                                    "fontSize": 8,
                                    "bold": False
                                }
                            }
                        },
                        "fields": "userEnteredFormat.wrapStrategy,userEnteredFormat.verticalAlignment,userEnteredFormat.backgroundColor,userEnteredFormat.textFormat",
                    }
                })

        # Color Day Chg%, 1W Return %, 1M Return %, 3M Return %, 6M Return % with canonical return palette
        for ret_col in ("Day Chg%", "1W Return %", "1M Return %", "3M Return %", "6M Return %"):
            if ret_col in headers:
                c_idx = headers.index(ret_col)
                val_raw = row[c_idx] if c_idx < len(row) else ""
                try:
                    val_f = float(str(val_raw).replace("%", "").replace(",", "").strip())
                    if val_f > 0:
                        reqs.append(sheet_formatter.color_cell_req(ws.id, rn, c_idx, "d9ead3", "0b8043", bold=True))
                    elif val_f < 0:
                        reqs.append(sheet_formatter.color_cell_req(ws.id, rn, c_idx, "fde9d9", "c62828", bold=True))
                    else:
                        reqs.append(sheet_formatter.color_cell_req(ws.id, rn, c_idx, "f1f1f1", "666666", bold=False))
                except (ValueError, TypeError):
                    pass

        # Color 12 Months with canonical return palette and BOLD text
        if "12 Months" in headers:
            m12_idx = headers.index("12 Months")
            val_raw = row[m12_idx] if m12_idx < len(row) else ""
            try:
                val_f = float(str(val_raw).replace("%", "").replace(",", "").strip())
                if val_f > 0:
                    reqs.append(sheet_formatter.color_cell_req(ws.id, rn, m12_idx, "d9ead3", "0b8043", bold=True))
                elif val_f < 0:
                    reqs.append(sheet_formatter.color_cell_req(ws.id, rn, m12_idx, "fde9d9", "c62828", bold=True))
                else:
                    reqs.append(sheet_formatter.color_cell_req(ws.id, rn, m12_idx, "f1f1f1", "666666", bold=True))
            except (ValueError, TypeError):
                pass

    # Color section header rows as dark blue banners
    for h_idx in header_indices:
        reqs.append({
            "repeatCell": {
                "range": {
                    "sheetId": ws.id,
                    "startRowIndex": h_idx, "endRowIndex": h_idx + 1,
                    "startColumnIndex": 0, "endColumnIndex": nc
                },
                "cell": {"userEnteredFormat": {
                    "backgroundColor": sheet_formatter.hex_rgb("1f4e78"),
                    "textFormat": {"foregroundColor": sheet_formatter.hex_rgb("ffffff"), "bold": True, "fontSize": 9},
                    "horizontalAlignment": "LEFT", "verticalAlignment": "MIDDLE"
                }},
                "fields": "userEnteredFormat"
            }
        })
        reqs.append({
            "updateDimensionProperties": {
                "range": {"sheetId": ws.id, "dimension": "ROWS", "startIndex": h_idx, "endIndex": h_idx + 1},
                "properties": {"pixelSize": 30}, "fields": "pixelSize"
            }
        })
            
    for s_idx in subtotal_indices:
        for col in range(nc):
            if col in [
                headers.index("P&L") if "P&L" in headers else -1,
                headers.index("XIRR") if "XIRR" in headers else -1,
                headers.index("Return %") if "Return %" in headers else -1
            ]:
                try:
                    val = float(str(all_data[s_idx][col]).replace("₹", "").replace("%", "").replace(",", "").strip()) if all_data[s_idx][col] else 0.0
                    bg = "d9ead3" if val > 0 else "fde9d9" if val < 0 else "f1f1f1"
                    fg = "0b8043" if val > 0 else "c62828" if val < 0 else "666666"
                    reqs.append(sheet_formatter.color_cell_req(ws.id, s_idx, col, bg, fg, bold=True, font_size=8))
                    continue
                except: pass
            reqs.append(sheet_formatter.color_cell_req(ws.id, s_idx, col, "1c3144", "ffffff", font_size=8))

    # Filter over the stock portfolio table (excluding the Realised P&L section below it)
    reqs.append({
        "setBasicFilter": {
            "filter": {
                "range": {
                    "sheetId": ws.id,
                    "startRowIndex": 0,
                    "endRowIndex": portfolio_table_end,
                    "startColumnIndex": 0,
                    "endColumnIndex": nc,
                }
            }
        }
    })

    # Native Google Sheets conditional formatting rules for data rows (excluding banner and subtotal)
    data_start_row = 2
    data_end_row = subtotal_indices[0] if subtotal_indices else len(all_data) - 1
    if data_end_row > data_start_row:
        if "Invested" in headers and "Value" in headers:
            inv_idx = headers.index("Invested")
            val_idx = headers.index("Value")
            reqs += sheet_formatter.get_invested_value_cf_rules(ws.id, data_start_row, data_end_row, inv_idx, val_idx)
        if "Not > 5%" in headers:
            n5_idx = headers.index("Not > 5%")
            reqs += sheet_formatter.get_not_gt_5pct_gradient_rules(ws.id, data_start_row, data_end_row, n5_idx)

    # Format Monthly Realised Profit & Loss sections on Portfolio tab
    # 1. Section Banners
    for b_idx in pnl_banner_indices:
        reqs.append({
            "repeatCell": {
                "range": {"sheetId": ws.id, "startRowIndex": b_idx, "endRowIndex": b_idx + 1, "startColumnIndex": 0, "endColumnIndex": nc},
                "cell": {"userEnteredFormat": {
                    "backgroundColor": sheet_formatter.hex_rgb("1b365d"),
                    "textFormat": {"foregroundColor": sheet_formatter.hex_rgb("ffffff"), "bold": True, "fontSize": 10},
                    "horizontalAlignment": "LEFT", "verticalAlignment": "MIDDLE"
                }},
                "fields": "userEnteredFormat"
            }
        })
        reqs.append({
            "updateDimensionProperties": {
                "range": {"sheetId": ws.id, "dimension": "ROWS", "startIndex": b_idx, "endIndex": b_idx + 1},
                "properties": {"pixelSize": 28}, "fields": "pixelSize"
            }
        })

    # 2. Stat / Subtitle rows
    for s_idx in pnl_stat_indices:
        reqs.append({
            "repeatCell": {
                "range": {"sheetId": ws.id, "startRowIndex": s_idx, "endRowIndex": s_idx + 1, "startColumnIndex": 0, "endColumnIndex": nc},
                "cell": {"userEnteredFormat": {
                    "backgroundColor": sheet_formatter.hex_rgb("e8f0fe"),
                    "textFormat": {"foregroundColor": sheet_formatter.hex_rgb("1a73e8"), "bold": True, "fontSize": 9},
                    "horizontalAlignment": "LEFT", "verticalAlignment": "MIDDLE"
                }},
                "fields": "userEnteredFormat"
            }
        })
        reqs.append({
            "updateDimensionProperties": {
                "range": {"sheetId": ws.id, "dimension": "ROWS", "startIndex": s_idx, "endIndex": s_idx + 1},
                "properties": {"pixelSize": 22}, "fields": "pixelSize"
            }
        })

    # 3. Column Header rows
    for ch_idx in pnl_col_header_indices:
        reqs.append({
            "repeatCell": {
                "range": {"sheetId": ws.id, "startRowIndex": ch_idx, "endRowIndex": ch_idx + 1, "startColumnIndex": 0, "endColumnIndex": nc},
                "cell": {"userEnteredFormat": {
                    "backgroundColor": sheet_formatter.hex_rgb("2c3e50"),
                    "textFormat": {"foregroundColor": sheet_formatter.hex_rgb("ffffff"), "bold": True, "fontSize": 8},
                    "verticalAlignment": "MIDDLE"
                }},
                "fields": "userEnteredFormat"
            }
        })
        # Center month headers
        reqs.append({
            "repeatCell": {
                "range": {"sheetId": ws.id, "startRowIndex": ch_idx, "endRowIndex": ch_idx + 1, "startColumnIndex": 1, "endColumnIndex": 13},
                "cell": {"userEnteredFormat": {"horizontalAlignment": "CENTER"}},
                "fields": "userEnteredFormat.horizontalAlignment"
            }
        })
        reqs.append({
            "updateDimensionProperties": {
                "range": {"sheetId": ws.id, "dimension": "ROWS", "startIndex": ch_idx, "endIndex": ch_idx + 1},
                "properties": {"pixelSize": 24}, "fields": "pixelSize"
            }
        })

    # 4. All-Time Total rows
    for t_idx in pnl_total_row_indices:
        reqs.append({
            "repeatCell": {
                "range": {"sheetId": ws.id, "startRowIndex": t_idx, "endRowIndex": t_idx + 1, "startColumnIndex": 0, "endColumnIndex": nc},
                "cell": {"userEnteredFormat": {
                    "backgroundColor": sheet_formatter.hex_rgb("f1f3f4"),
                    "textFormat": {"bold": True, "fontSize": 8}
                }},
                "fields": "userEnteredFormat.backgroundColor,userEnteredFormat.textFormat.bold,userEnteredFormat.textFormat.fontSize"
            }
        })

    # 5. Merges (guarded against crossing frozen column boundary at index 1)
    for r_start, r_end, c_start, c_end in pnl_merges:
        actual_start = 1 if (c_start < 1 < c_end) else c_start
        if c_end > actual_start + 1:
            reqs.append({
                "mergeCells": {
                    "range": {
                        "sheetId": ws.id,
                        "startRowIndex": r_start,
                        "endRowIndex": r_end,
                        "startColumnIndex": actual_start,
                        "endColumnIndex": c_end,
                    },
                    "mergeType": "MERGE_ALL",
                }
            })

    # 6. Loss details text wrapping
    for r_idx, c_idx in pnl_loss_cell_indices:
        reqs.append({
            "repeatCell": {
                "range": {
                    "sheetId": ws.id,
                    "startRowIndex": r_idx,
                    "endRowIndex": r_idx + 1,
                    "startColumnIndex": c_idx,
                    "endColumnIndex": nc,
                },
                "cell": {
                    "userEnteredFormat": {
                        "wrapStrategy": "WRAP",
                        "verticalAlignment": "MIDDLE",
                        "textFormat": {"fontSize": 8, "foregroundColor": sheet_formatter.hex_rgb("3c4043")},
                    }
                },
                "fields": "userEnteredFormat.wrapStrategy,userEnteredFormat.verticalAlignment,userEnteredFormat.textFormat",
            }
        })

    # 7. Positive / negative coloring
    for r_idx, c_idx, val in pnl_pos_neg_cells:
        req = sheet_formatter.color_positive_negative(ws.id, r_idx, c_idx, val)
        if req:
            reqs.append(req)

    # 8. Currency formatting
    for r_idx, c_idx in pnl_currency_cells:
        reqs += sheet_formatter.get_currency_format_reqs(ws.id, r_idx, r_idx + 1, c_idx, c_idx + 1)

    # 9. Sector Allocation & Portfolio Rebalancing Dashboard formatting
    if sector_meta:
        try:
            import sector_allocation
            reqs += sector_allocation.get_sector_dashboard_format_reqs(ws.id, sector_meta, nc)
        except Exception as e:
            log.warning(f"Sector dashboard formatting skipped: {e}")

    # 9b. Father's & Zerodha (Sunai) Sold Stocks – Performance Analysis formatting
    if father_sold_meta or sunai_sold_meta:
        try:
            import father_sold_analysis as _fsa
            if father_sold_meta:
                reqs += _fsa.get_father_sold_format_reqs(ws.id, father_sold_meta, nc)
            if sunai_sold_meta:
                reqs += _fsa.get_father_sold_format_reqs(ws.id, sunai_sold_meta, nc)
        except Exception as e:
            log.warning(f"Sold stocks formatting skipped: {e}")

    if reqs:
        sheet_writer.batch_update_safe(sh, reqs)

    # 10. Native Google Sheets charts (Donut + Actual vs Target Bar) after cell values/formats commit
    if sector_meta:
        try:
            import sector_allocation
            chart_reqs = sector_allocation.get_sector_chart_reqs(ws.id, sector_meta)
            if chart_reqs:
                sheet_writer.batch_update_safe(sh, chart_reqs)
        except Exception as e:
            log.warning(f"Sector dashboard chart insert failed (non-fatal): {e}")
