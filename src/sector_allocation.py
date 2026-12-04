"""
sector_allocation.py
──────────────────────────────────────────────────────────────────────────────
Recommended Portfolio Allocation, Look-Through Exposure, Smallcase Mapping &
Portfolio Rebalancing Engine.

Reuses existing portfolio data sources and calculations:
- Direct Stock / ETF holdings (Combined & per-account Self/Dad) from portfolio_builder
- Smallcase constituent mappings & shares from smallcase_loader
- Mutual Fund holdings (Zerodha = Self, Groww = Dad) & AMFI NAVs from mutual_fund_builder
- Cached underlying MF stock holdings from mf_stock_overlap (mf_underlying_stocks_cache.json)
- Stock fundamentals, quality, valuation, and buying zones from score_engine / fund_map

Guarantees:
- Uses actual current NSE market values (not purchase costs) for allocation weights
- Separates Gold & Silver ETFs and REITs/InvITs from ordinary company sectors
- Excludes "Equity ETFs" and "Mutual Funds (Unallocated)" from the Sector Allocation
  & Portfolio Rebalancing Dashboard while retaining Mutual Fund look-through exposures
- Preserves Self (Zerodha) vs Dad (Groww) ownership and provides Combined + per-account views
- Maps all smallcase constituents and consolidates share quantities without double-counting
- Generates data-driven Recommended Sector Allocations (never hardcoded, never equal-weight)
  based on Business Quality, Valuation, Growth/Consistency, Risk/Concentration, and
  Diversification (capped at 25% per sector, totaling 100.00%)
- Provides valuation-aware rebalancing guidance (never recommends buying expensive stocks
  merely because a sector is underweight, nor selling quality compounders merely because a
  sector is overweight)
- Supports user-editable Target / Recommended % persisted across runs + Reset to Model Recommended
"""

import os
import csv
import json
import logging
from datetime import datetime
from typing import Dict, List, Optional, Tuple

import sheet_formatter
import mf_stock_overlap
import smallcase_loader
import score_engine

log = logging.getLogger(__name__)

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(HERE)
SECTOR_TARGETS_FILE = os.path.join(REPO_ROOT, "data", "sector_targets.json")

REBALANCE_TOLERANCE_PCT = 3.0  # Within +/-3.0% of target => "Maintain" (Neutral)
MAX_RECOMMENDED_SECTOR_PCT = 25.0
SECTOR_CONCENTRATION_PCT = 25.0
SECTOR_INSUFFICIENT_PCT = 5.0

DEFAULT_SECTOR_TARGETS = {
    "Financial Services": 32.00,
    "Technology": 18.00,
    "Consumer Defensive": 12.00,
    "Consumer Cyclical": 10.00,
    "Healthcare": 10.00,
    "Gold & Silver ETFs": 7.00,
    "Industrials": 5.00,
    "Basic Materials": 3.00,
    "Energy": 2.00,
    "Utilities": 1.00,
    "Communication Services": 0.00,
}

GOLD_SILVER_ETF_SYMBOLS = {
    "GOLDBEES", "SILVERBEES", "GOLDCASE", "GOLD1", "GOLDIETF", "SILVERIETF",
    "AXISGOLD", "HDFCGOLD", "SETFGOLD", "ICICIGOLD", "KOTAKGOLD", "QGOLDHALF",
    "ABSLGOLD", "SBIGOLD", "HDFCSILVER", "ICICISILVE",
}

KNOWN_EQUITY_ETF_SYMBOLS = {
    "NIFTYBEES", "BANKBEES", "ITBEES", "JUNIORBEES", "MID150BEES", "CPSEETF",
    "ICICIB22", "SETFNIF50", "HDFCMOMENT", "HDFCSML250", "MOM100", "MON100",
    "MAHKTECH", "CONSUMBEES", "PHARMABEES", "AUTOBEES", "PSUBNKBEES",
    "INFRABEES", "NV20BEES", "ALPHAETF",
}

NON_COMPANY_CATEGORIES = {
    "Equity ETFs",
    "Gold & Silver ETFs",
    "REITs & InvITs",
    "Mutual Funds (Unallocated)",
    "Unclassified",
}

EXCLUDED_DASHBOARD_CATEGORIES = {
    "Equity ETFs",
    "Mutual Funds (Unallocated)",
}

SECTOR_TABLE_HEADERS = [
    "Sector", "Companies", "Invested (₹)", "Current Value (₹)",
    "P&L (₹)", "P&L (%)", "Current Alloc %", "Target Alloc %",
    "Diff %", "Target Value (₹)", "Rebalance Adj (₹)",
    "Actual vs Target", "Action",
    "Model Rec %", "Self Value (₹)", "Dad Value (₹)", "Combined Value (₹)",
    "Self Invested (₹)", "Dad Invested (₹)", "Combined Invested (₹)",
    "Valuation-Aware Guidance", "Recommendation Reasoning",
]

HOLDINGS_TABLE_HEADERS = [
    "Sector", "Symbol / Instrument", "Account", "Holding Type",
    "Source / Smallcase / Fund", "Shares / Units", "CMP (₹)",
    "Invested (₹)", "Current Value (₹)", "P&L (₹)", "P&L (%)",
    "Quality", "Valuation", "Buying Zone", "Sector Wt %", "Portfolio Wt %",
]

ACCOUNT_COMPARISON_HEADERS = [
    "Sector", "Self Value (₹)", "Self %", "Self Rec Val (₹)", "Self Adj (₹)",
    "Dad Value (₹)", "Dad %", "Dad Rec Val (₹)", "Dad Adj (₹)",
    "Combined Value (₹)", "Combined %", "Shared Stocks (Self & Dad)",
]

SMALLCASE_TABLE_HEADERS = [
    "Account", "Smallcase Name", "NSE Symbol", "Stock Name", "Sector",
    "Smallcase Shares", "Verified Broker Shares", "Direct Shares",
    "CMP (₹)", "Smallcase Value (₹)", "Weightage %",
    "Overlap Attribution", "Verification Status",
]


def _num(val, default=0.0):
    if val is None or val == "":
        return default
    if isinstance(val, (int, float)):
        return float(val)
    try:
        cleaned = str(val).replace("₹", "").replace("%", "").replace(",", "").strip()
        return float(cleaned) if cleaned else default
    except (ValueError, TypeError):
        return default


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def _shorten_fund_name(name: str) -> str:
    s = str(name or "").strip()
    for suffix in (
        " - Direct Plan - Growth",
        " - Direct Plan",
        " Direct Plan - Growth",
        " Direct Plan-Growth",
        " Direct Plan",
        " Direct Growth",
        "-Direct Plan-Growth",
        " - Growth",
        " Growth",
    ):
        s = s.replace(suffix, "")
    return s.strip() or str(name)


def _norm_account_label(val: str) -> str:
    s = str(val or "").strip().lower()
    if "zerodha" in s or "self" in s or "sunai" in s:
        return "Self - Zerodha"
    if "groww" in s or "dad" in s or "father" in s:
        return "Dad - Groww"
    return "Combined"


def classify_direct_holding(row: dict, fund_info: Optional[dict] = None) -> Tuple[str, str]:
    """
    Classify a direct Portfolio holding into (sector_or_category, asset_type).

    Never classifies ETFs, gold/silver ETFs, or REITs/InvITs as ordinary equity sectors.
    Places stocks without reliable sector metadata in "Unclassified" without guessing.
    """
    sym = str(row.get("symbol", "")).strip().upper()
    info = fund_info or {}
    sector_meta = str(info.get("sector") or "").strip()
    industry_meta = str(info.get("industry") or "").strip()
    short_name = str(info.get("shortName") or "").strip()
    inv_src = str(row.get("investment_source") or "").strip().upper()

    raw_isins = row.get("isins") or set()
    if isinstance(raw_isins, str):
        isins = [raw_isins]
    else:
        isins = list(raw_isins)
    isins_u = [str(i).strip().upper() for i in isins if i]

    is_inf_isin = any(i.startswith("INF") for i in isins_u)
    is_etf = (
        is_inf_isin
        or inv_src == "ETF"
        or sector_meta.lower() in ("etf", "etfs")
        or industry_meta.lower() in ("etf", "etfs")
        or "BEES" in sym
        or sym.endswith("ETF")
        or sym in GOLD_SILVER_ETF_SYMBOLS
        or sym in KNOWN_EQUITY_ETF_SYMBOLS
    )

    if is_etf:
        upper_name = short_name.upper()
        if (
            sym in GOLD_SILVER_ETF_SYMBOLS
            or "GOLD" in sym
            or "SILVER" in sym
            or "GOLD" in upper_name
            or "SILVER" in upper_name
        ):
            return "Gold & Silver ETFs", "Gold/Silver ETF"
        return "Equity ETFs", "Equity ETF"

    # Indian REITs (INE...25...) and InvITs (INE...23...) or explicit REIT/InvIT industry
    is_reit_invit = (
        any(i.startswith("INE") and len(i) >= 9 and i[7:9] in ("23", "25") for i in isins_u)
        or "reit" in industry_meta.lower()
        or "invit" in industry_meta.lower()
    )
    if is_reit_invit:
        return "REITs & InvITs", "REIT / InvIT"

    if sector_meta and sector_meta.lower() not in ("unknown", "n/a", "none", "etf", "etfs"):
        return sector_meta, "Direct Stock"

    return "Unclassified", "Direct Stock"


def enrich_fund_map_from_sheet(sh, fund_map: Optional[dict] = None) -> dict:
    """
    Merge cached sector/industry/shortName/fundamental metadata from Google Sheets
    ('Fundamentals Cache' and 'GITHUB DATA') into a copy of fund_map without
    making any yfinance network calls. Safe against mocked worksheets.
    """
    merged = {str(k).upper(): dict(v) for k, v in (fund_map or {}).items() if isinstance(v, dict)}
    if sh is None:
        return merged

    try:
        cache_ws = sh.worksheet("Fundamentals Cache")
        c_rows = cache_ws.get_all_values()
        if isinstance(c_rows, list) and len(c_rows) > 1:
            for row in c_rows[1:]:
                if not isinstance(row, (list, tuple)) or len(row) < 3 or not row[0]:
                    continue
                sym = str(row[0]).strip().upper()
                try:
                    data = json.loads(row[2])
                    if isinstance(data, dict) and data:
                        existing = merged.setdefault(sym, {})
                        for k, v in data.items():
                            if existing.get(k) is None or existing.get(k) == "":
                                if v is not None and v != "":
                                    existing[k] = v
                except (ValueError, TypeError):
                    pass
    except Exception:
        pass

    try:
        gd_ws = sh.worksheet("GITHUB DATA")
        gd_rows = gd_ws.get_all_values()
        if isinstance(gd_rows, list) and len(gd_rows) > 2:
            hdr = gd_rows[1]
            if isinstance(hdr, (list, tuple)) and "Symbol" in hdr and "Sector" in hdr:
                def _col(name):
                    return hdr.index(name) if name in hdr else -1
                s_idx = _col("Symbol")
                sec_idx = _col("Sector")
                ind_idx = _col("Industry")
                pe_idx = _col("PE")
                pb_idx = _col("P/B")
                roe_idx = _col("ROE%")
                roa_idx = _col("ROA%")
                de_idx = _col("Debt/Equity")
                rev_idx = _col("Rev Growth%")
                beta_idx = _col("Beta")
                mcap_idx = _col("Mkt Cap Cr")
                for row in gd_rows[2:]:
                    if not isinstance(row, (list, tuple)) or len(row) <= max(s_idx, sec_idx):
                        continue
                    sym = str(row[s_idx]).strip().upper()
                    if not sym:
                        continue
                    existing = merged.setdefault(sym, {})
                    for idx, key, is_num in (
                        (sec_idx, "sector", False),
                        (ind_idx, "industry", False),
                        (pe_idx, "pe", True),
                        (pb_idx, "pb", True),
                        (roe_idx, "roe", True),
                        (roa_idx, "roa", True),
                        (de_idx, "debt_eq", True),
                        (rev_idx, "rev_growth", True),
                        (beta_idx, "beta", True),
                        (mcap_idx, "mcap_cr", True),
                    ):
                        if idx >= 0 and len(row) > idx and not existing.get(key):
                            val = str(row[idx]).strip()
                            if val:
                                existing[key] = _num(val, default=None) if is_num else val
    except Exception:
        pass

    return merged


def load_mf_portfolio_data(
    imports_dir: str = "data/imports",
    brokers: Tuple[str, ...] = ("zerodha", "groww"),
) -> Tuple[dict, dict]:
    """
    Reuse mutual_fund_builder to load active Mutual Fund holdings and live AMFI
    NAV valuations for the specified brokers (Self + Dad for Portfolio tab;
    strictly excludes Wife unless explicitly requested).
    """
    try:
        import mutual_fund_builder
        trades = mutual_fund_builder.load_all_mf_trades(imports_dir)
        if not trades:
            return {}, {}
        all_holdings = mutual_fund_builder.compute_mf_holdings(trades)
        allowed = {b.lower() for b in brokers}
        filtered = {
            k: v for k, v in all_holdings.items()
            if str(v.get("broker", "")).strip().lower() in allowed
        }
        if not filtered:
            return {}, {}
        tax_data = mutual_fund_builder.compute_tax_harvest(filtered)
        return filtered, tax_data
    except Exception as e:
        log.warning(f"Could not load Mutual Fund portfolio data for sector allocation: {e}")
        return {}, {}


def compute_equal_weight_targets(sectors: List[str]) -> Dict[str, float]:
    """
    Compute equal-weight target percentages across all active sectors,
    adjusted on the first sector so total equals 100.00% exactly.
    """
    unique_sectors = [s for s in dict.fromkeys(sectors) if s]
    n = len(unique_sectors)
    if n == 0:
        return {}
    base = round(100.0 / n, 2)
    targets = {sec: base for sec in unique_sectors}
    remainder = round(100.0 - base * (n - 1), 2)
    targets[unique_sectors[0]] = remainder
    return targets


def compute_default_targets(sectors: List[str]) -> Dict[str, float]:
    """
    Compute default concentrated macro-driven target percentages using
    DEFAULT_SECTOR_TARGETS (summing to 100.00%). Scales proportionally if only
    a subset of model sectors is active, and falls back to equal weight for
    unrecognized sector sets.
    """
    unique_sectors = [s for s in dict.fromkeys(sectors) if s]
    if not unique_sectors:
        return {}

    raw_weights = {s: float(DEFAULT_SECTOR_TARGETS.get(s, 0.0)) for s in unique_sectors}
    raw_sum = round(sum(raw_weights.values()), 4)
    if raw_sum <= 0:
        return compute_equal_weight_targets(unique_sectors)

    if abs(raw_sum - 100.0) <= 1e-4:
        return {s: round(w, 2) for s, w in raw_weights.items()}

    targets = {s: round((w / raw_sum) * 100.0, 2) for s, w in raw_weights.items()}
    lead_sec = max(unique_sectors, key=lambda s: raw_weights[s])
    other_sum = sum(v for k, v in targets.items() if k != lead_sec)
    targets[lead_sec] = round(100.0 - other_sum, 2)
    return targets


def load_saved_targets(targets_path: Optional[str] = None) -> Dict[str, float]:
    """Load persisted target allocation percentages from JSON if present."""
    if targets_path is None:
        targets_path = SECTOR_TARGETS_FILE
    if not targets_path or not os.path.isfile(targets_path):
        return {}
    try:
        with open(targets_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return {
                str(k): round(float(v), 2)
                for k, v in data.items()
                if v is not None and float(v) >= 0
            }
    except Exception as e:
        log.warning(f"Could not read saved sector targets from {targets_path}: {e}")
    return {}


def save_targets(targets: Dict[str, float], targets_path: Optional[str] = None):
    """Persist preferred target allocation percentages to JSON."""
    if targets_path is None:
        targets_path = SECTOR_TARGETS_FILE
    if not targets_path:
        return
    try:
        os.makedirs(os.path.dirname(targets_path), exist_ok=True)
        clean = {str(k): round(float(v), 2) for k, v in targets.items() if float(v) >= 0}
        with open(targets_path, "w", encoding="utf-8") as f:
            json.dump(clean, f, indent=2, sort_keys=True)
    except Exception as e:
        log.warning(f"Could not save sector targets to {targets_path}: {e}")


def extract_targets_from_sheet(existing_rows: list) -> Tuple[Dict[str, float], bool]:
    """
    Read user-edited Target Alloc % cells and the Reset checkbox from an existing
    Portfolio worksheet BEFORE it is cleared/rewritten.

    Returns (targets_dict, reset_requested).
    """
    if not isinstance(existing_rows, list) or not existing_rows:
        return {}, False

    reset_requested = False
    targets = {}

    for idx, row in enumerate(existing_rows):
        if not isinstance(row, (list, tuple)):
            continue
        for c_idx, cell in enumerate(row):
            if "RESET TARGETS" in str(cell).strip().upper():
                if idx + 1 < len(existing_rows) and len(existing_rows[idx + 1]) > c_idx:
                    val = str(existing_rows[idx + 1][c_idx]).strip().upper()
                    if val in ("TRUE", "YES", "1"):
                        reset_requested = True

    hdr_idx = None
    sec_col = 0
    tgt_col = -1
    for idx, row in enumerate(existing_rows):
        if not isinstance(row, (list, tuple)) or len(row) < 8:
            continue
        norm = [str(c).strip() for c in row]
        if "Sector" in norm and "Target Alloc %" in norm:
            hdr_idx = idx
            sec_col = norm.index("Sector")
            tgt_col = norm.index("Target Alloc %")
            break

    if hdr_idx is not None and tgt_col >= 0:
        for row in existing_rows[hdr_idx + 1:]:
            if not isinstance(row, (list, tuple)) or len(row) <= max(sec_col, tgt_col):
                break
            sec = str(row[sec_col]).strip()
            if not sec or sec.upper() in ("TOTAL", "SECTOR TOTAL"):
                break
            if sec in EXCLUDED_DASHBOARD_CATEGORIES:
                continue
            raw_tgt = str(row[tgt_col]).replace("%", "").replace(",", "").strip()
            if raw_tgt != "":
                try:
                    t_val = float(raw_tgt)
                    if t_val >= 0:
                        targets[sec] = round(t_val, 2)
                except ValueError:
                    pass

    return targets, reset_requested


def resolve_target_allocations(
    sectors: List[str],
    sheet_targets: Optional[Dict[str, float]] = None,
    reset_requested: bool = False,
    targets_path: Optional[str] = None,
    default_targets: Optional[Dict[str, float]] = None,
) -> Tuple[Dict[str, float], bool]:
    """
    Resolve final target allocations without hardcoding:
    1. If reset_requested: restore data-driven Recommended allocations (or fallback if absent) and save.
    2. Else if sheet_targets has values for active sectors: use user edits (new sectors -> default/0.0) and save.
    3. Else if saved JSON file has values: use saved values (new sectors -> default/0.0).
    4. Else (first initialization): use data-driven Recommended allocations (summing to 100%) and save.
    """
    active = [s for s in dict.fromkeys(sectors) if s]
    if not active:
        return {}, False

    fallback_defaults = default_targets if (default_targets and any(s in default_targets for s in active)) else compute_default_targets(active)

    if reset_requested:
        defaults = {s: round(float(fallback_defaults.get(s, 0.0)), 2) for s in active}
        save_targets(defaults, targets_path)
        return defaults, True

    if sheet_targets and any(s in sheet_targets for s in active):
        resolved = {s: round(float(sheet_targets.get(s, fallback_defaults.get(s, 0.0))), 2) for s in active}
        save_targets(resolved, targets_path)
        return resolved, False

    saved = load_saved_targets(targets_path)
    if saved and any(s in saved for s in active):
        resolved = {s: round(float(saved.get(s, 0.0)), 2) for s in active}
        return resolved, False

    defaults = {s: round(float(fallback_defaults.get(s, 0.0)), 2) for s in active}
    save_targets(defaults, targets_path)
    return defaults, False


def _build_name_sector_lookup(fund_map: dict) -> Dict[str, str]:
    lookup = {}
    for _, info in (fund_map or {}).items():
        if not isinstance(info, dict):
            continue
        sec = str(info.get("sector") or "").strip()
        sname = str(info.get("shortName") or "").strip()
        if sec and sec.lower() not in ("unknown", "etf", "etfs") and sname:
            norm = mf_stock_overlap.normalize_company_name(sname)
            if norm:
                lookup[norm] = sec
    return lookup


def _score_equity_holding(
    sym: str,
    cmp: float,
    fund_info: dict,
    tech_info: Optional[dict] = None,
    rev_growth: Optional[float] = None,
    pre_score: Optional[dict] = None,
) -> dict:
    """
    Obtain Quality (0-40), Valuation (0-30), Timing (0-30), Total Score (0-100),
    and Buying Zone reusing score_engine without duplicating scoring rules.
    """
    if pre_score and isinstance(pre_score, dict):
        q = _num(pre_score.get("quality"), default=None)
        v = _num(pre_score.get("valuation"), default=None)
        t = _num(pre_score.get("timing"), default=None)
        tot = _num(pre_score.get("total"), default=None)
        bz = pre_score.get("buying_zone")
        if q is not None and v is not None:
            return {
                "quality": q,
                "valuation": v,
                "timing": t if t is not None else 0,
                "total": tot if tot is not None else (q + v + (t or 0)),
                "buying_zone": bz or score_engine.calculate_buying_zone(q, v, tot, fund_info),
            }

    f = fund_info or {}
    t = tech_info or {}
    eff_rev = rev_growth if rev_growth is not None else f.get("rev_growth")

    # Only run score_symbol when at least minimal fundamental/valuation metadata exists
    has_meta = any(
        f.get(k) is not None for k in ("roe", "roa", "roce", "pe", "pb", "div", "sector", "industry")
    )
    if not has_meta:
        return {"quality": None, "valuation": None, "timing": None, "total": None, "buying_zone": ""}

    scored = score_engine.score_symbol(sym, cmp or 0.0, f, t, eff_rev)
    metrics = {
        "pe": f.get("pe"),
        "debt_eq": f.get("debt_eq"),
        "rev_growth": eff_rev,
    }
    bz = score_engine.calculate_buying_zone(scored["quality"], scored["valuation"], scored["total"], metrics)
    return {
        "quality": scored["quality"],
        "valuation": scored["valuation"],
        "timing": scored["timing"],
        "total": scored["total"],
        "buying_zone": bz,
    }


def build_smallcase_analysis(
    smallcase_data: Optional[dict],
    account_rows: List[dict],
    fund_map: dict,
    prices: Optional[dict] = None,
) -> dict:
    """
    Build complete Smallcase constituent attribution without double-counting:
    - Compares smallcase snapshot shares against verified broker share balances
      per (account, symbol).
    - Retains per-smallcase attribution and identifies multi-smallcase / direct overlap.
    - Separates verified broker holdings from unverified snapshot-only demergers
      (e.g., ENRIN, KWIL) or post-snapshot trade reductions.
    """
    constituents = (smallcase_data or {}).get("constituents", [])
    if not constituents:
        return {"rows": [], "by_account_symbol": {}, "snapshot_only": [], "summaries": []}

    prices = prices or {}

    # Verified broker qty and CMP per (account, symbol)
    broker_qty_map = {}
    broker_cmp_map = {}
    for ar in account_rows:
        acct = _norm_account_label(ar.get("account") or ar.get("broker") or "")
        sym = str(ar.get("symbol") or "").strip().upper()
        if not sym:
            continue
        broker_qty_map[(acct, sym)] = broker_qty_map.get((acct, sym), 0.0) + _num(ar.get("shares"))
        if _num(ar.get("cmp")) > 0:
            broker_cmp_map[(acct, sym)] = _num(ar.get("cmp"))

    # Group smallcases per (account, symbol)
    sc_total_by_acct_sym = {}
    sc_names_by_acct_sym = {}
    for c in constituents:
        acct = _norm_account_label(c.get("account") or c.get("broker") or "")
        sym = str(c.get("symbol") or "").strip().upper()
        sc_total_by_acct_sym[(acct, sym)] = sc_total_by_acct_sym.get((acct, sym), 0.0) + _num(c.get("shares"))
        sc_names_by_acct_sym.setdefault((acct, sym), [])
        if c["smallcase"] not in sc_names_by_acct_sym[(acct, sym)]:
            sc_names_by_acct_sym[(acct, sym)].append(c["smallcase"])

    rows = []
    by_account_symbol = {}
    snapshot_only = []

    for c in constituents:
        acct = _norm_account_label(c.get("account") or c.get("broker") or "")
        sym = str(c.get("symbol") or "").strip().upper()
        sc_name = c.get("smallcase", "")
        sc_sh = round(_num(c.get("shares")), 4)
        tot_sc_sh = round(sc_total_by_acct_sym.get((acct, sym), 0.0), 4)
        br_sh = round(broker_qty_map.get((acct, sym), 0.0), 4)
        direct_sh = round(max(0.0, br_sh - tot_sc_sh), 4)

        live_cmp = _num(prices.get(sym)) or broker_cmp_map.get((acct, sym), 0.0)
        eff_cmp = live_cmp if live_cmp > 0 else _num(c.get("snapshot_cmp"))
        sc_val = round(sc_sh * eff_cmp, 2)

        sc_list = sc_names_by_acct_sym.get((acct, sym), [])
        multi_sc = len(sc_list) > 1
        has_direct = direct_sh > 1e-4

        if br_sh <= 1e-4:
            status = "Snapshot Only / Demerger (Not in Tradebook)"
            snapshot_only.append({
                "account": acct,
                "smallcase": sc_name,
                "symbol": sym,
                "shares": sc_sh,
                "snapshot_value": sc_val,
            })
        elif tot_sc_sh > br_sh + 1e-4:
            status = "Broker < Snapshot (Post-Snapshot Sell / Rename)"
        elif multi_sc and has_direct:
            status = "Verified (Multi-Smallcase + Direct)"
        elif has_direct:
            status = "Verified (Smallcase + Direct)"
        elif multi_sc:
            status = "Verified (Multi-Smallcase)"
        else:
            status = "Verified (Smallcase)"

        overlap_parts = []
        if multi_sc:
            overlap_parts.append(f"{len(sc_list)} Smallcases: {', '.join(sc_list)}")
        if has_direct:
            overlap_parts.append(f"+ Direct ({direct_sh:g} sh)")
        overlap_str = " | ".join(overlap_parts) if overlap_parts else "Single Smallcase"

        sec = str((fund_map.get(sym) or {}).get("sector") or "").strip()
        if not sec:
            # Check REIT/InvIT/ETF cleanly before falling back to Unclassified
            if sym in GOLD_SILVER_ETF_SYMBOLS:
                sec = "Gold & Silver ETFs"
            elif sym in KNOWN_EQUITY_ETF_SYMBOLS:
                sec = "Equity ETFs"
            else:
                sec = "Unclassified"

        rec = {
            "account": acct,
            "smallcase": sc_name,
            "symbol": sym,
            "company_name": c.get("company_name", ""),
            "sector": sec,
            "smallcase_shares": sc_sh,
            "verified_broker_shares": br_sh,
            "direct_shares": direct_sh,
            "cmp": round(eff_cmp, 2),
            "smallcase_value": sc_val,
            "weight_pct": round(_num(c.get("weight_pct")), 2),
            "overlap_attribution": overlap_str,
            "verification_status": status,
        }
        rows.append(rec)

        by_account_symbol[(acct, sym)] = {
            "smallcases": sc_list,
            "sc_shares": tot_sc_sh,
            "verified_sc_shares": min(br_sh, tot_sc_sh),
            "direct_shares": direct_sh,
            "holding_type": (
                "Smallcase + Direct" if (has_direct and br_sh > 0)
                else ("Smallcase" if br_sh > 0 else "Snapshot Only")
            ),
            "source_label": ", ".join(sc_list) + (f" + Direct ({direct_sh:g} sh)" if has_direct else ""),
        }

    rows.sort(key=lambda r: (r["account"], r["smallcase"], -r["smallcase_value"]))
    return {
        "rows": rows,
        "by_account_symbol": by_account_symbol,
        "snapshot_only": snapshot_only,
        "summaries": (smallcase_data or {}).get("smallcase_summaries", []),
    }


def _compute_recommended_allocations(
    sorted_buckets: List[dict],
    total_value: float,
    fund_map: dict,
) -> Tuple[Dict[str, float], Dict[str, dict]]:
    """
    Generate non-hardcoded, data-driven Recommended Sector Allocations totaling 100.00%.

    Factors considered per sector:
    - Business quality (ROE, ROA, ROCE, Debt/Eq via score_engine Quality Score)
    - Valuation (PE, P/B, Div Yield, Buying Zone via score_engine Valuation Score)
    - Long-term growth & earnings consistency (Rev Growth + ROE stability)
    - Risk & concentration (Beta, Debt/Eq, single-stock >5%, sector >25%)
    - Diversification cap (<= 25% per sector when feasible)
    """
    n = len(sorted_buckets)
    if n == 0:
        return {}, {}

    # Dynamic cap so summing to 100% is always mathematically feasible for tiny portfolios
    eff_cap = max(MAX_RECOMMENDED_SECTOR_PCT, round(100.0 / n + 10.0, 2)) if n <= 4 else MAX_RECOMMENDED_SECTOR_PCT

    non_equity_alloc = {}
    equity_buckets = []
    meta_by_sec = {}

    for b in sorted_buckets:
        sec = b["sector"]
        val = b["value"]
        actual_pct = (val / total_value * 100.0) if total_value > 0 else 0.0

        if sec == "Unclassified":
            non_equity_alloc[sec] = 0.0
            meta_by_sec[sec] = {
                "avg_quality": None, "avg_valuation": None, "avg_rev_growth": None,
                "avg_roe": None, "avg_beta": None, "buyable_syms": [], "expensive_syms": [],
                "reasoning": "Unclassified holdings — verify sector metadata before allocating capital",
            }
        elif sec == "Mutual Funds (Unallocated)":
            rec_w = round(min(actual_pct, MAX_RECOMMENDED_SECTOR_PCT), 2)
            non_equity_alloc[sec] = rec_w
            conc_note = f" (cap {MAX_RECOMMENDED_SECTOR_PCT:.0f}%)" if actual_pct > MAX_RECOMMENDED_SECTOR_PCT else ""
            meta_by_sec[sec] = {
                "avg_quality": None, "avg_valuation": None, "avg_rev_growth": None,
                "avg_roe": None, "avg_beta": None, "buyable_syms": [], "expensive_syms": [],
                "reasoning": f"Diversified MF residual beyond top-10 look-through ({actual_pct:.1f}% actual){conc_note}",
            }
        elif sec == "Equity ETFs":
            rec_w = round(_clamp(actual_pct, 2.0, 15.0), 2)
            non_equity_alloc[sec] = rec_w
            meta_by_sec[sec] = {
                "avg_quality": None, "avg_valuation": None, "avg_rev_growth": None,
                "avg_roe": None, "avg_beta": None, "buyable_syms": [], "expensive_syms": [],
                "reasoning": f"Broad index / thematic ETF basket ({actual_pct:.1f}% actual) — passive diversification",
            }
        elif sec == "Gold & Silver ETFs":
            rec_w = round(_clamp(actual_pct, 3.0, 8.0), 2)
            non_equity_alloc[sec] = rec_w
            meta_by_sec[sec] = {
                "avg_quality": None, "avg_valuation": None, "avg_rev_growth": None,
                "avg_roe": None, "avg_beta": None, "buyable_syms": [], "expensive_syms": [],
                "reasoning": f"Precious metals hedge ({actual_pct:.1f}% actual) — target 3–8% drawdown cushion",
            }
        elif sec == "REITs & InvITs":
            rec_w = round(_clamp(actual_pct, 0.5, 3.0), 2)
            non_equity_alloc[sec] = rec_w
            meta_by_sec[sec] = {
                "avg_quality": None, "avg_valuation": None, "avg_rev_growth": None,
                "avg_roe": None, "avg_beta": None, "buyable_syms": [], "expensive_syms": [],
                "reasoning": f"Yield / real-asset diversifier ({actual_pct:.1f}% actual) — prudent 0.5–3% income sleeve",
            }
        else:
            equity_buckets.append(b)

    # If non-equity weights ever exceed 95% (e.g. an ETF-only portfolio), scale them to 100%
    non_eq_sum = sum(non_equity_alloc.values())
    if not equity_buckets:
        if non_eq_sum > 0:
            scaled = {s: round((w / non_eq_sum) * 100.0, 2) for s, w in non_equity_alloc.items()}
            diff_100 = round(100.0 - sum(scaled.values()), 2)
            adj_s = max((s for s in scaled if scaled[s] > 0), key=lambda s: scaled[s], default=None)
            if adj_s:
                scaled[adj_s] = round(scaled[adj_s] + diff_100, 2)
            return scaled, meta_by_sec
        return compute_equal_weight_targets([b["sector"] for b in sorted_buckets]), meta_by_sec

    if non_eq_sum > 80.0:
        scale_ne = 80.0 / non_eq_sum
        for s in non_equity_alloc:
            non_equity_alloc[s] = round(non_equity_alloc[s] * scale_ne, 2)
        non_eq_sum = sum(non_equity_alloc.values())

    equity_pool = round(100.0 - non_eq_sum, 4)
    total_eq_val = sum(b["value"] for b in equity_buckets)
    eq_n = len(equity_buckets)
    raw_scores = {}

    for b in equity_buckets:
        sec = b["sector"]
        val = b["value"]
        actual_pct = (val / total_value * 100.0) if total_value > 0 else 0.0
        eq_share_pct = (val / total_eq_val * equity_pool) if total_eq_val > 0 else (equity_pool / eq_n)
        holdings = b["holdings"]

        q_sum = q_w = v_sum = v_w = g_sum = g_w = r_sum = r_w = b_sum = b_w = d_sum = d_w = 0.0
        conc_stocks = 0
        buyable_syms = []
        expensive_syms = []

        for h in holdings:
            hv = max(h["value"], 1.0)
            sym = h["symbol"]
            f = fund_map.get(sym, {})
            h_wt = (h["value"] / total_value * 100.0) if total_value > 0 else 0.0
            if h_wt > 5.0:
                conc_stocks += 1

            q = h.get("quality")
            v = h.get("valuation")
            bz = h.get("buying_zone", "")
            if q is not None:
                q_sum += q * hv
                q_w += hv
            if v is not None:
                v_sum += v * hv
                v_w += hv
            if bz in ("🟢🟢 ADD AGGRESSIVELY", "🟢 ACCUMULATE", "🟠 SMALL BUY"):
                if sym not in buyable_syms:
                    buyable_syms.append(sym)
            elif bz == "❌ WAIT":
                if sym not in expensive_syms:
                    expensive_syms.append(sym)

            rg = f.get("rev_growth")
            roe = f.get("roe")
            beta = f.get("beta")
            de = f.get("debt_eq")
            if rg is not None:
                g_sum += _num(rg) * hv
                g_w += hv
            if roe is not None:
                r_sum += _num(roe) * hv
                r_w += hv
            if beta is not None:
                b_sum += _num(beta) * hv
                b_w += hv
            if de is not None:
                d_sum += _num(de) * hv
                d_w += hv

        avg_q = round(q_sum / q_w, 1) if q_w > 0 else None
        avg_v = round(v_sum / v_w, 1) if v_w > 0 else None
        avg_rg = round(g_sum / g_w, 1) if g_w > 0 else None
        avg_roe = round(r_sum / r_w, 1) if r_w > 0 else None
        avg_beta = round(b_sum / b_w, 2) if b_w > 0 else None
        avg_de = round(d_sum / d_w, 2) if d_w > 0 else None

        q_part = ((avg_q if avg_q is not None else 20.0) / 40.0) * 100.0
        v_part = ((avg_v if avg_v is not None else 15.0) / 30.0) * 100.0
        growth_base = 50.0 + _clamp(avg_rg if avg_rg is not None else 8.0, -20.0, 30.0)
        roe_bonus = (_clamp(avg_roe if avg_roe is not None else 12.0, 0.0, 25.0) / 25.0) * 20.0
        g_part = _clamp(growth_base + roe_bonus, 0.0, 100.0)

        risk_pen = 0.0
        if avg_beta is not None and avg_beta > 0.9:
            risk_pen += _clamp((avg_beta - 0.9) * 35.0, 0.0, 30.0)
        if avg_de is not None and avg_de > 0.5:
            risk_pen += _clamp((avg_de - 0.5) * 12.0, 0.0, 25.0)
        risk_pen += min(25.0, conc_stocks * 6.0)
        if actual_pct > SECTOR_CONCENTRATION_PCT:
            risk_pen += 15.0
        risk_part = _clamp(100.0 - risk_pen, 15.0, 100.0)

        comp_score = 0.35 * q_part + 0.25 * v_part + 0.20 * g_part + 0.20 * risk_part

        # Fundamental tilt around diversified base weight, blended 70/30 with existing equity scale
        div_base = equity_pool / eq_n
        tilt_mult = 0.60 + 0.80 * (comp_score / 100.0)
        desired_raw = 0.70 * (div_base * tilt_mult) + 0.30 * eq_share_pct
        raw_scores[sec] = max(0.5, desired_raw)

        parts = []
        if avg_q is not None:
            parts.append(f"Qual {avg_q:.0f}/40")
        if avg_v is not None:
            parts.append(f"Val {avg_v:.0f}/30")
        if avg_rg is not None:
            parts.append(f"RevGr {avg_rg:+.1f}%")
        if avg_roe is not None:
            parts.append(f"ROE {avg_roe:.1f}%")
        if actual_pct > SECTOR_CONCENTRATION_PCT:
            parts.append(f"Concentration >{SECTOR_CONCENTRATION_PCT:.0f}%")
        elif actual_pct < SECTOR_INSUFFICIENT_PCT and (avg_q or 0) >= 20:
            parts.append(f"Under-exposed (<{SECTOR_INSUFFICIENT_PCT:.0f}%)")
        reason = ", ".join(parts) if parts else f"Diversified sector weight ({len(b['companies'])} co.)"

        meta_by_sec[sec] = {
            "avg_quality": avg_q,
            "avg_valuation": avg_v,
            "avg_rev_growth": avg_rg,
            "avg_roe": avg_roe,
            "avg_beta": avg_beta,
            "buyable_syms": buyable_syms[:4],
            "expensive_syms": expensive_syms[:4],
            "reasoning": reason,
        }

    # Normalize active equity sectors into `equity_pool` respecting eff_cap
    alloc = dict(non_equity_alloc)
    remaining = equity_pool
    open_secs = list(raw_scores.keys())

    while open_secs:
        tot_sc = sum(raw_scores[s] for s in open_secs)
        capped_now = []
        for s in open_secs:
            prop = (raw_scores[s] / tot_sc) * remaining if tot_sc > 0 else (remaining / len(open_secs))
            if prop > eff_cap + 1e-6:
                alloc[s] = round(eff_cap, 2)
                capped_now.append(s)
        if not capped_now:
            for s in open_secs:
                prop = (raw_scores[s] / tot_sc) * remaining if tot_sc > 0 else (remaining / len(open_secs))
                alloc[s] = round(prop, 2)
            break
        remaining = round(remaining - sum(alloc[s] for s in capped_now), 4)
        open_secs = [s for s in open_secs if s not in capped_now]

    # Exact 100.00% rounding reconciliation on largest uncapped equity sector
    diff_100 = round(100.0 - sum(alloc.values()), 2)
    if abs(diff_100) > 0:
        adjustable = sorted(
            [s for s in raw_scores if alloc.get(s, 0) > 0 and alloc[s] + diff_100 <= eff_cap and alloc[s] + diff_100 >= 0],
            key=lambda s: alloc[s],
            reverse=True,
        ) or sorted([s for s in alloc if alloc[s] > 0], key=lambda s: alloc[s], reverse=True)
        if adjustable:
            alloc[adjustable[0]] = round(alloc[adjustable[0]] + diff_100, 2)

    return alloc, meta_by_sec


def _build_valuation_aware_guidance(
    sector: str,
    actual_pct: float,
    diff_pct: float,
    adjustment: float,
    sec_meta: dict,
) -> str:
    """
    Produce valuation-aware, quality-preserving rebalancing guidance:
    - Never recommends buying expensive stocks merely because a sector is underweight.
    - Never recommends selling quality compounders merely because a sector is overweight.
    """
    avg_q = sec_meta.get("avg_quality")
    avg_v = sec_meta.get("avg_valuation")
    buyable = sec_meta.get("buyable_syms", [])
    expensive = sec_meta.get("expensive_syms", [])

    if sector == "Unclassified":
        return "Classify sector metadata first"

    if diff_pct < -REBALANCE_TOLERANCE_PCT:
        if sector in NON_COMPANY_CATEGORIES:
            return f"Add ₹{abs(adjustment):,.0f} gradually if aligned with goal"
        if not buyable and (avg_v is not None and avg_v < 14):
            exp_txt = f" ({', '.join(expensive[:2])} WAIT)" if expensive else ""
            return f"Wait for pullback — underweight, but expensive (Val {avg_v:.0f}/30){exp_txt}"
        if buyable:
            return f"Deploy ₹{adjustment:,.0f} into attractively valued picks ({', '.join(buyable[:3])})"
        if avg_v is not None and avg_v >= 15:
            return f"Add ₹{adjustment:,.0f} selectively (sector Val {avg_v:.0f}/30)"
        return f"Screen attractively valued peers before deploying ₹{adjustment:,.0f}"

    if diff_pct > REBALANCE_TOLERANCE_PCT:
        conc_tag = f" [>{SECTOR_CONCENTRATION_PCT:.0f}% Conc.]" if actual_pct > SECTOR_CONCENTRATION_PCT else ""
        if sector in NON_COMPANY_CATEGORIES:
            return f"Pause fresh inflows{conc_tag}; let equity growth dilute weight"
        if avg_q is not None and avg_q >= 24:
            return f"Hold quality compounders (Qual {avg_q:.0f}/40){conc_tag}; pause buys or trim only weak/overvalued"
        return f"Trim ₹{abs(adjustment):,.0f} from lower-quality/overvalued holdings{conc_tag}"

    return f"Balanced — within ±{REBALANCE_TOLERANCE_PCT:.0f}% target range"


def build_sector_allocation_data(
    combined_rows: list,
    fund_map: Optional[dict] = None,
    mf_holdings: Optional[dict] = None,
    mf_tax_data: Optional[dict] = None,
    mf_stocks_map: Optional[dict] = None,
    sheet_targets: Optional[Dict[str, float]] = None,
    reset_requested: bool = False,
    targets_path: Optional[str] = None,
    account_rows: Optional[List[dict]] = None,
    smallcase_data: Optional[dict] = None,
    tech_map: Optional[dict] = None,
    rev_map: Optional[dict] = None,
    score_map: Optional[dict] = None,
    missing_price_holdings: Optional[List[dict]] = None,
    price_timestamp: Optional[str] = None,
) -> dict:
    """
    Build complete Recommended Sector Allocation, Account Breakdown (Self/Dad/Combined),
    Smallcase Stock Exposure, Rebalancing Metrics, Top 5 Overweight/Underweight, and
    Detailed Holdings breakdown from existing portfolio data.

    Excludes Equity ETFs and Mutual Funds (Unallocated) from the dashboard while
    retaining Mutual Fund look-through exposures mapped to underlying company sectors
    with zero double-counting.
    """
    fmap = {str(k).upper(): v for k, v in (fund_map or {}).items() if isinstance(v, dict)}
    tmap = {str(k).upper(): v for k, v in (tech_map or {}).items() if isinstance(v, dict)}
    rmap = {str(k).upper(): v for k, v in (rev_map or {}).items()}
    smap = {str(k).upper(): v for k, v in (score_map or {}).items() if isinstance(v, dict)}
    name_lookup = _build_name_sector_lookup(fmap)

    if mf_stocks_map is None:
        mf_stocks_map = mf_stock_overlap._load_cache()

    # Use account_rows if supplied; otherwise derive cleanly from combined_rows
    eff_account_rows = list(account_rows or [])
    if not eff_account_rows:
        for r in (combined_rows or []):
            src = str(r.get("investment_source") or "").upper()
            acct = "Dad - Groww" if src == "DAD" else ("Self - Zerodha" if src == "SELF" else "Combined")
            eff_account_rows.append({
                "symbol": r.get("symbol", ""),
                "broker": "Groww" if acct == "Dad - Groww" else ("Zerodha" if acct == "Self - Zerodha" else "Combined"),
                "account": acct,
                "shares": r.get("shares", 0),
                "avg_buy": r.get("avg_buy", 0),
                "cmp": r.get("cmp", 0),
                "invested": r.get("invested", 0),
                "value": r.get("value", 0),
                "isins": r.get("isins", set()),
                "investment_source": r.get("investment_source", ""),
            })

    # Build smallcase attribution map without double-counting
    prices_from_rows = {
        str(r.get("symbol") or "").strip().upper(): _num(r.get("cmp"))
        for r in (combined_rows or [])
        if _num(r.get("cmp")) > 0
    }
    sc_analysis = build_smallcase_analysis(smallcase_data, eff_account_rows, fmap, prices=prices_from_rows)
    sc_lookup = sc_analysis.get("by_account_symbol", {})

    holding_entries = []
    shared_stocks_by_sector = {}
    acct_syms_seen = {}  # sector -> {"Self - Zerodha": set(), "Dad - Groww": set()}

    # 1. Direct + Smallcase broker holdings (per account, zero double-counting)
    for r in eff_account_rows:
        sym = str(r.get("symbol", "")).strip().upper()
        if not sym:
            continue
        inv = round(_num(r.get("invested")), 2)
        val = round(_num(r.get("value")), 2)
        cmp_v = round(_num(r.get("cmp")), 2)
        shares = _num(r.get("shares"))
        if val <= 0 and inv <= 0:
            continue

        acct = _norm_account_label(r.get("account") or r.get("broker") or "")
        info = fmap.get(sym, {})
        sector, asset_type = classify_direct_holding(r, info)
        if sector in EXCLUDED_DASHBOARD_CATEGORIES:
            continue

        sc_info = sc_lookup.get((acct, sym))
        if asset_type == "Direct Stock" and sc_info:
            holding_type = sc_info["holding_type"]
            src_label = sc_info["source_label"]
        else:
            holding_type = asset_type
            src_label = acct

        scored = _score_equity_holding(
            sym, cmp_v, info,
            tech_info=tmap.get(sym),
            rev_growth=rmap.get(sym),
            pre_score=smap.get(sym),
        )

        acct_syms_seen.setdefault(sector, {"Self - Zerodha": set(), "Dad - Groww": set()})
        if acct in ("Self - Zerodha", "Dad - Groww"):
            acct_syms_seen[sector][acct].add(sym)

        holding_entries.append({
            "sector": sector,
            "symbol": sym,
            "company_key": sym,
            "account": acct,
            "holding_type": holding_type,
            "asset_type": holding_type,
            "source": src_label,
            "shares": round(shares, 3) if shares else "",
            "cmp": cmp_v,
            "invested": inv,
            "value": val,
            "quality": scored["quality"],
            "valuation": scored["valuation"],
            "buying_zone": scored["buying_zone"],
        })

    # 2. Mutual Funds (Self = Zerodha, Dad = Groww; look-through + residual)
    mf_included = False
    for k, mf in (mf_holdings or {}).items():
        inv = round(_num(mf.get("total_invested")), 2)
        tax_entry = (mf_tax_data or {}).get(k, {})
        val = round(_num(tax_entry.get("current_value"), default=inv), 2)
        if val <= 0 and inv <= 0:
            continue

        isin = str(mf.get("isin") or "").strip().upper()
        fname = str(mf.get("fund_name") or k).strip()
        short_fname = _shorten_fund_name(fname)
        broker = str(mf.get("broker") or "MF").strip()
        acct = _norm_account_label(broker)

        raw_entry = mf_stocks_map.get(isin) or mf_stocks_map.get(fname) or {}
        if isinstance(raw_entry, dict):
            raw_stocks = raw_entry.get("holdings", [])
        elif isinstance(raw_entry, list):
            raw_stocks = raw_entry
        else:
            raw_stocks = []

        valid_stocks = []
        total_w = 0.0
        for stk in raw_stocks:
            w = _num(stk.get("weight"))
            if w <= 0:
                continue
            c_sym = mf_stock_overlap.clean_stock_symbol(stk.get("clean_symbol") or stk.get("raw_symbol") or "")
            s_name = str(stk.get("name") or c_sym).strip()
            stk_sec = str((fmap.get(c_sym) or {}).get("sector") or "").strip()
            if not stk_sec and s_name:
                norm_n = mf_stock_overlap.normalize_company_name(s_name)
                stk_sec = name_lookup.get(norm_n, "")
            if (
                stk_sec
                and stk_sec.lower() not in ("unknown", "etf", "etfs")
                and stk_sec not in EXCLUDED_DASHBOARD_CATEGORIES
            ):
                valid_stocks.append((stk_sec, c_sym or s_name, s_name, w))
                total_w += w

        scale = (1.0 / total_w) if total_w > 1.0 else 1.0
        for stk_sec, stk_sym, stk_name, w in valid_stocks:
            eff_w = w * scale
            mf_included = True
            disp_sym = stk_sym if (stk_sym and not stk_sym.isdigit()) else stk_name
            info = fmap.get(stk_sym, {})
            scored = _score_equity_holding(
                stk_sym, prices_from_rows.get(stk_sym, 0.0), info,
                tech_info=tmap.get(stk_sym),
                rev_growth=rmap.get(stk_sym),
                pre_score=smap.get(stk_sym),
            )
            holding_entries.append({
                "sector": stk_sec,
                "symbol": disp_sym,
                "company_key": stk_sym or mf_stock_overlap.normalize_company_name(stk_name),
                "account": acct,
                "holding_type": "MF Look-Through",
                "asset_type": "MF Look-Through",
                "source": short_fname,
                "shares": "",
                "cmp": "",
                "invested": round(inv * eff_w, 2),
                "value": round(val * eff_w, 2),
                "quality": scored["quality"],
                "valuation": scored["valuation"],
                "buying_zone": scored["buying_zone"],
            })

    # 3. Aggregate by Sector (Combined, Self - Zerodha, Dad - Groww)
    agg = {}
    for item in holding_entries:
        sec = item["sector"]
        bucket = agg.setdefault(sec, {
            "sector": sec,
            "companies": set(),
            "invested": 0.0,
            "value": 0.0,
            "self_invested": 0.0,
            "self_value": 0.0,
            "dad_invested": 0.0,
            "dad_value": 0.0,
            "holdings": [],
        })
        bucket["companies"].add(item["company_key"])
        bucket["invested"] += item["invested"]
        bucket["value"] += item["value"]
        if item["account"] == "Self - Zerodha":
            bucket["self_invested"] += item["invested"]
            bucket["self_value"] += item["value"]
        elif item["account"] == "Dad - Groww":
            bucket["dad_invested"] += item["invested"]
            bucket["dad_value"] += item["value"]
        bucket["holdings"].append(item)

    for sec, accts in acct_syms_seen.items():
        shared = sorted(accts["Self - Zerodha"] & accts["Dad - Groww"])
        shared_stocks_by_sector[sec] = shared

    total_invested = round(sum(b["invested"] for b in agg.values()), 2)
    total_value = round(sum(b["value"] for b in agg.values()), 2)
    total_pnl = round(total_value - total_invested, 2)
    total_pnl_pct = round((total_pnl / total_invested) * 100, 2) if total_invested > 0 else 0.0

    self_total_invested = round(sum(b["self_invested"] for b in agg.values()), 2)
    self_total_value = round(sum(b["self_value"] for b in agg.values()), 2)
    dad_total_invested = round(sum(b["dad_invested"] for b in agg.values()), 2)
    dad_total_value = round(sum(b["dad_value"] for b in agg.values()), 2)

    sorted_buckets = sorted(agg.values(), key=lambda b: b["value"], reverse=True)
    active_sectors = [b["sector"] for b in sorted_buckets]

    # 4. Data-driven Recommended Sector Allocations + Editable Target Persistence
    model_rec_alloc, sec_meta_map = _compute_recommended_allocations(sorted_buckets, total_value, fmap)

    targets, did_reset = resolve_target_allocations(
        active_sectors,
        sheet_targets=sheet_targets,
        reset_requested=reset_requested,
        targets_path=targets_path,
        default_targets=model_rec_alloc,
    )

    sector_rows = []
    account_comparison_rows = []
    detailed_holdings = []
    max_sector_holdings = 0

    for b in sorted_buckets:
        sec = b["sector"]
        inv = round(b["invested"], 2)
        val = round(b["value"], 2)
        s_inv = round(b["self_invested"], 2)
        s_val = round(b["self_value"], 2)
        d_inv = round(b["dad_invested"], 2)
        d_val = round(b["dad_value"], 2)

        pnl = round(val - inv, 2)
        pnl_pct = round((pnl / inv) * 100, 2) if inv > 0 else 0.0
        actual_pct = round((val / total_value) * 100, 2) if total_value > 0 else 0.0
        model_rec_pct = round(float(model_rec_alloc.get(sec, 0.0)), 2)
        target_pct = round(float(targets.get(sec, model_rec_pct)), 2)
        diff_pct = round(actual_pct - target_pct, 2)
        target_val = round(total_value * (target_pct / 100.0), 2)
        adj = round(target_val - val, 2)

        if diff_pct > REBALANCE_TOLERANCE_PCT:
            action = f"Trim on Rallies ({round(diff_pct, 2):.2f}%)"
            status = "Overweight"
        elif diff_pct < -REBALANCE_TOLERANCE_PCT:
            action = f"Accumulate on Dips ({round(abs(diff_pct), 2):.2f}%)"
            status = "Underweight"
        else:
            action = "Maintain"
            status = "Balanced"

        s_meta = sec_meta_map.get(sec, {})
        guidance = _build_valuation_aware_guidance(sec, actual_pct, diff_pct, adj, s_meta)
        reasoning = s_meta.get("reasoning", "")

        sector_rows.append({
            "sector": sec,
            "company_count": len(b["companies"]),
            "invested": inv,
            "value": val,
            "self_invested": s_inv,
            "self_value": s_val,
            "dad_invested": d_inv,
            "dad_value": d_val,
            "pnl": pnl,
            "pnl_pct": pnl_pct,
            "actual_pct": actual_pct,
            "model_rec_pct": model_rec_pct,
            "target_pct": target_pct,
            "diff_pct": diff_pct,
            "target_value": target_val,
            "adjustment": adj,
            "action": action,
            "status": status,
            "guidance": guidance,
            "reasoning": reasoning,
        })

        # Per-account comparison row (Self - Zerodha vs Dad - Groww vs Combined)
        self_pct = round((s_val / self_total_value) * 100, 2) if self_total_value > 0 else 0.0
        self_rec_val = round(self_total_value * (target_pct / 100.0), 2)
        self_adj = round(self_rec_val - s_val, 2)

        dad_pct = round((d_val / dad_total_value) * 100, 2) if dad_total_value > 0 else 0.0
        dad_rec_val = round(dad_total_value * (target_pct / 100.0), 2)
        dad_adj = round(dad_rec_val - d_val, 2)

        shared_list = shared_stocks_by_sector.get(sec, [])
        shared_str = ", ".join(shared_list[:6]) + (f" (+{len(shared_list) - 6})" if len(shared_list) > 6 else "")
        account_comparison_rows.append({
            "sector": sec,
            "self_value": s_val,
            "self_pct": self_pct,
            "self_rec_val": self_rec_val,
            "self_adj": self_adj,
            "dad_value": d_val,
            "dad_pct": dad_pct,
            "dad_rec_val": dad_rec_val,
            "dad_adj": dad_adj,
            "combined_value": val,
            "combined_pct": actual_pct,
            "shared_stocks": shared_str or "None",
        })

        sec_holdings_sorted = sorted(b["holdings"], key=lambda x: x["value"], reverse=True)
        max_sector_holdings = max(max_sector_holdings, len(sec_holdings_sorted))
        for h in sec_holdings_sorted:
            h_inv = round(h["invested"], 2)
            h_val = round(h["value"], 2)
            h_pnl = round(h_val - h_inv, 2)
            h_pnl_pct = round((h_pnl / h_inv) * 100, 2) if h_inv > 0 else 0.0
            sec_wt = round((h_val / val) * 100, 2) if val > 0 else 0.0
            port_wt = round((h_val / total_value) * 100, 2) if total_value > 0 else 0.0
            detailed_holdings.append({
                "sector": sec,
                "symbol": h["symbol"],
                "account": h["account"],
                "holding_type": h["holding_type"],
                "asset_type": h["holding_type"],
                "source": h["source"],
                "shares": h["shares"],
                "cmp": h["cmp"],
                "invested": h_inv,
                "value": h_val,
                "pnl": h_pnl,
                "pnl_pct": h_pnl_pct,
                "quality": h["quality"] if h["quality"] is not None else "",
                "valuation": h["valuation"] if h["valuation"] is not None else "",
                "buying_zone": h["buying_zone"] or "",
                "sector_wt_pct": sec_wt,
                "portfolio_wt_pct": port_wt,
            })

    target_sum = round(sum(r["target_pct"] for r in sector_rows), 2)
    target_valid = abs(target_sum - 100.0) <= 0.05
    model_rec_sum = round(sum(r["model_rec_pct"] for r in sector_rows), 2)

    top_overweight = sorted(
        [r for r in sector_rows if r["diff_pct"] > REBALANCE_TOLERANCE_PCT],
        key=lambda r: r["diff_pct"],
        reverse=True,
    )[:5]
    top_underweight = sorted(
        [r for r in sector_rows if r["diff_pct"] < -REBALANCE_TOLERANCE_PCT],
        key=lambda r: r["diff_pct"],
    )[:5]

    unclassified_syms = sorted({
        h["symbol"] for h in detailed_holdings if h["sector"] == "Unclassified"
    })
    ts_str = price_timestamp or datetime.now().strftime("%Y-%m-%d %H:%M IST")
    audit = {
        "refresh_timestamp": ts_str,
        "missing_price_holdings": list(missing_price_holdings or []),
        "smallcase_snapshot_only": sc_analysis.get("snapshot_only", []),
        "unclassified_symbols": unclassified_syms,
    }

    return {
        "scope_label": "Self (Zerodha) + Dad (Groww)" + (" + Mutual Funds" if mf_included else ""),
        "mf_included": mf_included,
        "refresh_timestamp": ts_str,
        "total_invested": total_invested,
        "total_value": total_value,
        "total_pnl": total_pnl,
        "total_pnl_pct": total_pnl_pct,
        "self_total_invested": self_total_invested,
        "self_total_value": self_total_value,
        "dad_total_invested": dad_total_invested,
        "dad_total_value": dad_total_value,
        "num_sectors": len(sector_rows),
        "target_sum": target_sum,
        "model_rec_sum": model_rec_sum,
        "target_valid": target_valid,
        "did_reset": did_reset,
        "sector_rows": sector_rows,
        "account_comparison_rows": account_comparison_rows,
        "smallcase_rows": sc_analysis.get("rows", []),
        "top_overweight": top_overweight,
        "top_underweight": top_underweight,
        "detailed_holdings": detailed_holdings,
        "max_sector_holdings": max_sector_holdings,
        "audit": audit,
    }


def append_sector_dashboard_rows(all_data: list, sector_data: dict, num_cols: int) -> dict:
    """
    Append all Recommended Portfolio Allocation, Account Comparison, Smallcase Exposure,
    Rebalancing, Top 5 Overweight/Underweight, Interactive Drill-Down, and Detailed
    Holdings sections to `all_data` using live Google Sheets formulas.
    """
    def pad(row):
        return list(row) + [""] * max(0, num_cols - len(row))

    sector_rows = sector_data.get("sector_rows", [])
    detailed_holdings = sector_data.get("detailed_holdings", [])
    acct_comp_rows = sector_data.get("account_comparison_rows", [])
    smallcase_rows = sector_data.get("smallcase_rows", [])
    audit = sector_data.get("audit", {})
    if not sector_rows:
        return {}

    meta = {
        "banner_rows": [],
        "subbanner_rows": [],
        "table_header_rows": [],
        "currency_ranges": [],
        "pct_ranges": [],
        "pos_neg_cells": [],
        "editable_target_range": None,
        "reset_checkbox_cell": None,
        "account_filter_cell": None,
        "sector_selector_cell": None,
        "sector_list": [r["sector"] for r in sector_rows],
        "sector_table_range": None,
        "sector_total_row": None,
        "diff_cf_range": None,
        "action_cf_range": None,
        "target_sum_cell": None,
        "kpi_value_row": None,
        "holdings_table_range": None,
        "drilldown_header_row": None,
        "drilldown_data_range": None,
        "top_overweight_range": None,
        "top_underweight_range": None,
        "account_comp_range": None,
        "smallcase_range": None,
        "audit_row": None,
    }

    all_data.append(pad([]))

    # ── 1. Dashboard Banner, Refresh Audit & Account Filter + KPI Strip ──────
    b_idx = len(all_data)
    meta["banner_rows"].append(b_idx)
    all_data.append(pad(["RECOMMENDED PORTFOLIO ALLOCATION & SECTOR REBALANCING DASHBOARD"]))

    # Data Refresh & Audit notice row
    audit_idx = len(all_data)
    meta["audit_row"] = audit_idx
    missing_p = audit.get("missing_price_holdings", [])
    sc_only = audit.get("smallcase_snapshot_only", [])
    uncls = audit.get("unclassified_symbols", [])
    audit_parts = [f"Last Refresh: {sector_data.get('refresh_timestamp', '')}"]
    if missing_p:
        m_syms = ", ".join(sorted({x['symbol'] for x in missing_p}))
        m_cost = sum(_num(x.get("invested")) for x in missing_p)
        audit_parts.append(f"Missing NSE Price ({len(missing_p)}): {m_syms} [Cost ₹{m_cost:,.0f}]")
    if sc_only:
        s_syms = ", ".join(f"{x['symbol']}({x['shares']:g})" for x in sc_only)
        audit_parts.append(f"Smallcase Demerger/Snapshot-Only: {s_syms}")
    if uncls:
        audit_parts.append(f"Unclassified ({len(uncls)}): {', '.join(uncls[:6])}")
    if not (missing_p or sc_only or uncls):
        audit_parts.append("Data Audit: All active holdings & prices verified")
    all_data.append(pad([" | ".join(audit_parts)]))

    kpi_hdr_idx = len(all_data)
    meta["table_header_rows"].append((kpi_hdr_idx, 9))
    all_data.append(pad([
        "Portfolio Scope", "Account View:", "Total Invested (₹)", "Total Market Value (₹)",
        "Total P&L (₹)", "Total P&L (%)", "Active Sectors",
        "Target Sum Check", "Reset Targets to Default?",
    ]))

    kpi_val_idx = len(all_data)
    meta["kpi_value_row"] = kpi_val_idx
    acct_filter_1 = f"B{kpi_val_idx + 1}"
    meta["account_filter_cell"] = (kpi_val_idx, 1)
    all_data.append(pad([]))
    all_data.append(pad([]))

    # ── 2. Sector Allocation & Rebalancing Table (Cols A..V) ─────────────────
    sec_hdr_idx = len(all_data)
    meta["table_header_rows"].append((sec_hdr_idx, len(SECTOR_TABLE_HEADERS)))
    all_data.append(pad(SECTOR_TABLE_HEADERS))

    sec_start_0 = len(all_data)
    sec_end_0 = sec_start_0 + len(sector_rows)
    sec_tot_0 = sec_end_0
    sec_start_1 = sec_start_0 + 1
    sec_end_1 = sec_end_0
    sec_tot_1 = sec_tot_0 + 1

    # Col mapping: O=Self Value (14), P=Dad Value (15), Q=Combined Value (16),
    #              R=Self Invested (17), S=Dad Invested (18), T=Combined Invested (19)
    for idx, sr in enumerate(sector_rows):
        r1 = sec_start_1 + idx
        inv_formula = f'=IF(${acct_filter_1}="Self - Zerodha",R{r1},IF(${acct_filter_1}="Dad - Groww",S{r1},T{r1}))'
        val_formula = f'=IF(${acct_filter_1}="Self - Zerodha",O{r1},IF(${acct_filter_1}="Dad - Groww",P{r1},Q{r1}))'
        row = [
            sr["sector"],
            sr["company_count"],
            inv_formula,
            val_formula,
            f"=D{r1}-C{r1}",
            f"=IF(C{r1}>0,(E{r1}/C{r1})*100,0)",
            f"=IF($D${sec_tot_1}>0,(D{r1}/$D${sec_tot_1})*100,0)",
            sr["target_pct"],
            f"=G{r1}-H{r1}",
            f"=$D${sec_tot_1}*(H{r1}/100)",
            f"=J{r1}-D{r1}",
            f'=SPARKLINE(G{r1},{{"charttype","bar";"max",MAX($G${sec_start_1}:$H${sec_end_1},1);"color1",IF(I{r1}>{REBALANCE_TOLERANCE_PCT},"#c62828",IF(I{r1}<-{REBALANCE_TOLERANCE_PCT},"#0b8043","#5f6368"))}})',
            f'=IF(I{r1}>{REBALANCE_TOLERANCE_PCT},"Trim on Rallies ("&TEXT(I{r1},"0.00")&"%)",IF(I{r1}<-{REBALANCE_TOLERANCE_PCT},"Accumulate on Dips ("&TEXT(ABS(I{r1}),"0.00")&"%)","Maintain"))',
            sr["model_rec_pct"],
            sr["self_value"],
            sr["dad_value"],
            sr["value"],
            sr["self_invested"],
            sr["dad_invested"],
            sr["invested"],
            sr["guidance"],
            sr["reasoning"],
        ]
        rn = len(all_data)
        all_data.append(pad(row))
        meta["pos_neg_cells"].append((rn, 4, sr["pnl"]))
        meta["pos_neg_cells"].append((rn, 5, sr["pnl_pct"]))
        meta["pos_neg_cells"].append((rn, 10, sr["adjustment"]))

    tot_row = [
        "TOTAL",
        f"=SUM(B{sec_start_1}:B{sec_end_1})",
        f"=SUM(C{sec_start_1}:C{sec_end_1})",
        f"=SUM(D{sec_start_1}:D{sec_end_1})",
        f"=SUM(E{sec_start_1}:E{sec_end_1})",
        f"=IF(C{sec_tot_1}>0,(E{sec_tot_1}/C{sec_tot_1})*100,0)",
        f"=SUM(G{sec_start_1}:G{sec_end_1})",
        f"=SUM(H{sec_start_1}:H{sec_end_1})",
        f"=G{sec_tot_1}-H{sec_tot_1}",
        f"=SUM(J{sec_start_1}:J{sec_end_1})",
        f"=SUM(K{sec_start_1}:K{sec_end_1})",
        "",
        f'=IF(ABS(H{sec_tot_1}-100)<=0.05,"Balanced (100%)","Check Target Sum")',
        f"=SUM(N{sec_start_1}:N{sec_end_1})",
        f"=SUM(O{sec_start_1}:O{sec_end_1})",
        f"=SUM(P{sec_start_1}:P{sec_end_1})",
        f"=SUM(Q{sec_start_1}:Q{sec_end_1})",
        f"=SUM(R{sec_start_1}:R{sec_end_1})",
        f"=SUM(S{sec_start_1}:S{sec_end_1})",
        f"=SUM(T{sec_start_1}:T{sec_end_1})",
        "",
        "Data-driven model allocation totals 100%",
    ]
    all_data.append(pad(tot_row))

    all_data[kpi_val_idx] = pad([
        sector_data.get("scope_label", "Self + Dad"),
        "Combined",
        f"=C{sec_tot_1}",
        f"=D{sec_tot_1}",
        f"=E{sec_tot_1}",
        f"=F{sec_tot_1}",
        len(sector_rows),
        f'=IF(ABS(H{sec_tot_1}-100)<=0.05,"OK ("&TEXT(H{sec_tot_1},"0.0")&"%)","Must Equal 100% ("&TEXT(H{sec_tot_1},"0.0")&"%)")',
        False,
    ])
    meta["target_sum_cell"] = (kpi_val_idx, 7)
    meta["reset_checkbox_cell"] = (kpi_val_idx, 8)
    meta["sector_table_range"] = (sec_start_0, sec_end_0)
    meta["sector_total_row"] = sec_tot_0
    meta["editable_target_range"] = (sec_start_0, sec_end_0, 7)
    meta["diff_cf_range"] = (sec_start_0, sec_end_0, 8)
    meta["action_cf_range"] = (sec_start_0, sec_end_0, 12)

    meta["currency_ranges"].extend([
        (kpi_val_idx, kpi_val_idx + 1, 2, 5),
        (sec_start_0, sec_tot_0 + 1, 2, 5),
        (sec_start_0, sec_tot_0 + 1, 9, 11),
        (sec_start_0, sec_tot_0 + 1, 14, 20),
    ])
    meta["pct_ranges"].extend([
        (kpi_val_idx, kpi_val_idx + 1, 5, 6),
        (sec_start_0, sec_tot_0 + 1, 5, 9),
        (sec_start_0, sec_tot_0 + 1, 13, 14),
    ])

    all_data.append(pad([]))

    # ── 3. Top 5 Overweight & Top 5 Underweight Sectors (Side-by-Side) ───────
    top_banner_idx = len(all_data)
    meta["subbanner_rows"].append((top_banner_idx, 12))
    top_banner = [""] * 12
    top_banner[0] = "TOP 5 OVERWEIGHT SECTORS (Trim on Rallies)"
    top_banner[6] = "TOP 5 UNDERWEIGHT SECTORS (Accumulate on Dips)"
    all_data.append(pad(top_banner))

    top_hdr_idx = len(all_data)
    meta["table_header_rows"].append((top_hdr_idx, 12))
    all_data.append(pad([
        "Sector", "Current %", "Target %", "Diff (+%)", "Rebalance Adj (₹)", "",
        "Sector", "Current %", "Target %", "Diff (-%)", "Rebalance Adj (₹)", "",
    ]))

    top_start_0 = len(all_data)
    top_end_0 = top_start_0 + 5
    ov_formula = (
        f'=IFERROR(SORTN(FILTER({{A{sec_start_1}:A{sec_end_1},G{sec_start_1}:G{sec_end_1},'
        f'H{sec_start_1}:H{sec_end_1},I{sec_start_1}:I{sec_end_1},K{sec_start_1}:K{sec_end_1}}},'
        f'I{sec_start_1}:I{sec_end_1}>{REBALANCE_TOLERANCE_PCT}),5,0,4,FALSE),"None within target")'
    )
    un_formula = (
        f'=IFERROR(SORTN(FILTER({{A{sec_start_1}:A{sec_end_1},G{sec_start_1}:G{sec_end_1},'
        f'H{sec_start_1}:H{sec_end_1},I{sec_start_1}:I{sec_end_1},K{sec_start_1}:K{sec_end_1}}},'
        f'I{sec_start_1}:I{sec_end_1}<-{REBALANCE_TOLERANCE_PCT}),5,0,4,TRUE),"None within target")'
    )
    first_top_row = [""] * 12
    first_top_row[0] = ov_formula
    first_top_row[6] = un_formula
    all_data.append(pad(first_top_row))
    for _ in range(4):
        all_data.append(pad([]))

    meta["top_overweight_range"] = (top_start_0, top_end_0)
    meta["top_underweight_range"] = (top_start_0, top_end_0)
    meta["pct_ranges"].extend([
        (top_start_0, top_end_0, 1, 4),
        (top_start_0, top_end_0, 7, 10),
    ])
    meta["currency_ranges"].extend([
        (top_start_0, top_end_0, 4, 5),
        (top_start_0, top_end_0, 10, 11),
    ])

    all_data.append(pad([]))

    # ── 4. Self (Zerodha) vs Dad (Groww) Allocation Comparison ───────────────
    if acct_comp_rows:
        meta["subbanner_rows"].append((len(all_data), len(ACCOUNT_COMPARISON_HEADERS)))
        all_data.append(pad(["SELF (ZERODHA) VS DAD (GROWW) SECTOR ALLOCATION COMPARISON"]))

        meta["table_header_rows"].append((len(all_data), len(ACCOUNT_COMPARISON_HEADERS)))
        all_data.append(pad(ACCOUNT_COMPARISON_HEADERS))

        ac_start_0 = len(all_data)
        for ar in acct_comp_rows:
            rn = len(all_data)
            all_data.append(pad([
                ar["sector"],
                ar["self_value"],
                ar["self_pct"],
                ar["self_rec_val"],
                ar["self_adj"],
                ar["dad_value"],
                ar["dad_pct"],
                ar["dad_rec_val"],
                ar["dad_adj"],
                ar["combined_value"],
                ar["combined_pct"],
                ar["shared_stocks"],
            ]))
            meta["pos_neg_cells"].append((rn, 4, ar["self_adj"]))
            meta["pos_neg_cells"].append((rn, 8, ar["dad_adj"]))
        ac_end_0 = len(all_data)
        meta["account_comp_range"] = (ac_start_0, ac_end_0)
        meta["currency_ranges"].extend([
            (ac_start_0, ac_end_0, 1, 2),
            (ac_start_0, ac_end_0, 3, 6),
            (ac_start_0, ac_end_0, 7, 10),
        ])
        meta["pct_ranges"].extend([
            (ac_start_0, ac_end_0, 2, 3),
            (ac_start_0, ac_end_0, 6, 7),
            (ac_start_0, ac_end_0, 10, 11),
        ])
        all_data.append(pad([]))

    # ── 5. Interactive Sector Drill-Down & Detailed Holdings by Sector ───────
    dd_banner_idx = len(all_data)
    meta["subbanner_rows"].append((dd_banner_idx, 15))
    all_data.append(pad(["SECTOR DRILL-DOWN — SELECT SECTOR TO INSPECT HOLDINGS & WEIGHTS"]))

    sel_idx = len(all_data)
    sel_1 = sel_idx + 1
    default_sector = sector_rows[0]["sector"]
    all_data.append(pad([
        "Selected Sector:",
        default_sector,
        "Filters by Selected Sector & Account View (Combined / Self / Dad)",
    ]))
    meta["sector_selector_cell"] = (sel_idx, 1)

    dd_hdr_idx = len(all_data)
    meta["table_header_rows"].append((dd_hdr_idx, 15))
    meta["drilldown_header_row"] = dd_hdr_idx
    all_data.append(pad(HOLDINGS_TABLE_HEADERS[1:]))  # Symbol .. Portfolio Wt % (15 cols A..O)

    dd_start_0 = len(all_data)
    max_h = max(1, int(sector_data.get("max_sector_holdings", 1)))
    dd_slots = max_h + 2
    dd_end_0 = dd_start_0 + dd_slots

    hd_banner_idx = dd_end_0 + 1
    hd_hdr_idx = hd_banner_idx + 1
    hd_start_0 = hd_hdr_idx + 1
    hd_end_0 = hd_start_0 + len(detailed_holdings)
    hd_start_1 = hd_start_0 + 1
    hd_end_1 = hd_end_0

    dd_formula = (
        f'=IFERROR(FILTER(B{hd_start_1}:P{hd_end_1},'
        f'(A{hd_start_1}:A{hd_end_1}=B{sel_1})*'
        f'((${acct_filter_1}="Combined")+(C{hd_start_1}:C{hd_end_1}=${acct_filter_1}))),'
        f'"No holdings in selected sector/account")'
    )
    all_data.append(pad([dd_formula]))
    for _ in range(dd_slots - 1):
        all_data.append(pad([]))

    meta["drilldown_data_range"] = (dd_start_0, dd_end_0)
    meta["currency_ranges"].append((dd_start_0, dd_end_0, 5, 9))
    meta["pct_ranges"].extend([
        (dd_start_0, dd_end_0, 9, 10),
        (dd_start_0, dd_end_0, 13, 15),
    ])

    all_data.append(pad([]))
    meta["subbanner_rows"].append((len(all_data), len(HOLDINGS_TABLE_HEADERS)))
    all_data.append(pad(["DETAILED HOLDINGS BY SECTOR (ALL DIRECT, SMALLCASE & MF LOOK-THROUGH EXPOSURES)"]))

    meta["table_header_rows"].append((len(all_data), len(HOLDINGS_TABLE_HEADERS)))
    all_data.append(pad(HOLDINGS_TABLE_HEADERS))

    sec_tot_row_map = {
        sr["sector"]: sec_start_1 + idx
        for idx, sr in enumerate(sector_rows)
    }

    hd_actual_start = len(all_data)
    for h in detailed_holdings:
        r1 = len(all_data) + 1
        sec_r1 = sec_tot_row_map.get(h["sector"], sec_start_1)
        sec_wt_formula = (
            f'=IF(${acct_filter_1}="Self - Zerodha",IF($O${sec_r1}>0,(I{r1}/$O${sec_r1})*100,0),'
            f'IF(${acct_filter_1}="Dad - Groww",IF($P${sec_r1}>0,(I{r1}/$P${sec_r1})*100,0),'
            f'IF($Q${sec_r1}>0,(I{r1}/$Q${sec_r1})*100,0)))'
        )
        port_wt_formula = (
            f'=IF(${acct_filter_1}="Self - Zerodha",IF($O${sec_tot_1}>0,(I{r1}/$O${sec_tot_1})*100,0),'
            f'IF(${acct_filter_1}="Dad - Groww",IF($P${sec_tot_1}>0,(I{r1}/$P${sec_tot_1})*100,0),'
            f'IF($Q${sec_tot_1}>0,(I{r1}/$Q${sec_tot_1})*100,0)))'
        )
        row = [
            h["sector"],
            h["symbol"],
            h["account"],
            h["holding_type"],
            h["source"],
            h["shares"],
            h["cmp"],
            h["invested"],
            h["value"],
            f"=I{r1}-H{r1}",
            f"=IF(H{r1}>0,(J{r1}/H{r1})*100,0)",
            h["quality"],
            h["valuation"],
            h["buying_zone"],
            sec_wt_formula,
            port_wt_formula,
        ]
        rn = len(all_data)
        all_data.append(pad(row))
        meta["pos_neg_cells"].append((rn, 9, h["pnl"]))
        meta["pos_neg_cells"].append((rn, 10, h["pnl_pct"]))
    hd_actual_end = len(all_data)

    meta["holdings_table_range"] = (hd_actual_start, hd_actual_end)
    meta["currency_ranges"].append((hd_actual_start, hd_actual_end, 6, 10))
    meta["pct_ranges"].extend([
        (hd_actual_start, hd_actual_end, 10, 11),
        (hd_actual_start, hd_actual_end, 14, 16),
    ])

    # ── 6. Smallcase Stock Exposure & Overlap Mapping ────────────────────────
    if smallcase_rows:
        all_data.append(pad([]))
        meta["subbanner_rows"].append((len(all_data), len(SMALLCASE_TABLE_HEADERS)))
        all_data.append(pad(["SMALLCASE STOCK EXPOSURE & OVERLAP MAPPING (CONSOLIDATED WITHOUT DOUBLE-COUNTING)"]))

        meta["table_header_rows"].append((len(all_data), len(SMALLCASE_TABLE_HEADERS)))
        all_data.append(pad(SMALLCASE_TABLE_HEADERS))

        sc_start_0 = len(all_data)
        for sr in smallcase_rows:
            all_data.append(pad([
                sr["account"],
                sr["smallcase"],
                sr["symbol"],
                sr["company_name"],
                sr["sector"],
                sr["smallcase_shares"],
                sr["verified_broker_shares"],
                sr["direct_shares"],
                sr["cmp"],
                sr["smallcase_value"],
                sr["weight_pct"],
                sr["overlap_attribution"],
                sr["verification_status"],
            ]))
        sc_end_0 = len(all_data)
        meta["smallcase_range"] = (sc_start_0, sc_end_0)
        meta["currency_ranges"].append((sc_start_0, sc_end_0, 8, 10))
        meta["pct_ranges"].append((sc_start_0, sc_end_0, 10, 11))

    return meta


def get_sector_dashboard_format_reqs(ws_id: int, meta: dict, num_cols: int) -> list:
    """
    Build Google Sheets API formatting, conditional formatting, and data validation
    requests for the Recommended Portfolio Allocation & Rebalancing Dashboard.
    """
    if not meta or not meta.get("sector_table_range"):
        return []

    reqs = []

    for r_idx in meta.get("banner_rows", []):
        reqs.append({
            "repeatCell": {
                "range": {
                    "sheetId": ws_id,
                    "startRowIndex": r_idx, "endRowIndex": r_idx + 1,
                    "startColumnIndex": 0, "endColumnIndex": num_cols,
                },
                "cell": {"userEnteredFormat": {
                    "backgroundColor": sheet_formatter.hex_rgb("1b365d"),
                    "textFormat": {"foregroundColor": sheet_formatter.hex_rgb("ffffff"), "bold": True, "fontSize": 10},
                    "horizontalAlignment": "LEFT", "verticalAlignment": "MIDDLE",
                }},
                "fields": "userEnteredFormat",
            }
        })
        reqs.append({
            "updateDimensionProperties": {
                "range": {"sheetId": ws_id, "dimension": "ROWS", "startIndex": r_idx, "endIndex": r_idx + 1},
                "properties": {"pixelSize": 30}, "fields": "pixelSize",
            }
        })

    audit_r = meta.get("audit_row")
    if audit_r is not None:
        reqs.append({
            "repeatCell": {
                "range": {
                    "sheetId": ws_id,
                    "startRowIndex": audit_r, "endRowIndex": audit_r + 1,
                    "startColumnIndex": 0, "endColumnIndex": num_cols,
                },
                "cell": {"userEnteredFormat": {
                    "backgroundColor": sheet_formatter.hex_rgb("f8f9fa"),
                    "textFormat": {"foregroundColor": sheet_formatter.hex_rgb("3c4043"), "italic": True, "fontSize": 8},
                    "horizontalAlignment": "LEFT", "verticalAlignment": "MIDDLE",
                }},
                "fields": "userEnteredFormat",
            }
        })

    for r_idx, span_cols in meta.get("subbanner_rows", []):
        reqs.append({
            "repeatCell": {
                "range": {
                    "sheetId": ws_id,
                    "startRowIndex": r_idx, "endRowIndex": r_idx + 1,
                    "startColumnIndex": 0, "endColumnIndex": min(num_cols, max(span_cols, 13)),
                },
                "cell": {"userEnteredFormat": {
                    "backgroundColor": sheet_formatter.hex_rgb("e8f0fe"),
                    "textFormat": {"foregroundColor": sheet_formatter.hex_rgb("1f4e78"), "bold": True, "fontSize": 9},
                    "horizontalAlignment": "LEFT", "verticalAlignment": "MIDDLE",
                }},
                "fields": "userEnteredFormat",
            }
        })

    for r_idx, span_cols in meta.get("table_header_rows", []):
        reqs.append({
            "repeatCell": {
                "range": {
                    "sheetId": ws_id,
                    "startRowIndex": r_idx, "endRowIndex": r_idx + 1,
                    "startColumnIndex": 0, "endColumnIndex": min(num_cols, span_cols),
                },
                "cell": {"userEnteredFormat": {
                    "backgroundColor": sheet_formatter.hex_rgb("2c3e50"),
                    "textFormat": {"foregroundColor": sheet_formatter.hex_rgb("ffffff"), "bold": True, "fontSize": 8},
                    "verticalAlignment": "MIDDLE", "wrapStrategy": "WRAP",
                }},
                "fields": "userEnteredFormat",
            }
        })

    kpi_r = meta.get("kpi_value_row")
    if kpi_r is not None:
        reqs.append({
            "repeatCell": {
                "range": {
                    "sheetId": ws_id,
                    "startRowIndex": kpi_r, "endRowIndex": kpi_r + 1,
                    "startColumnIndex": 0, "endColumnIndex": 9,
                },
                "cell": {"userEnteredFormat": {
                    "backgroundColor": sheet_formatter.hex_rgb("f8f9fa"),
                    "textFormat": {"bold": True, "fontSize": 9},
                    "verticalAlignment": "MIDDLE",
                }},
                "fields": "userEnteredFormat.backgroundColor,userEnteredFormat.textFormat,userEnteredFormat.verticalAlignment",
            }
        })

    # Account View dropdown validation
    acct_cell = meta.get("account_filter_cell")
    if acct_cell:
        ar, ac = acct_cell
        reqs.append(sheet_formatter.color_cell_req(ws_id, ar, ac, "fffde7", "1f4e78", bold=True))
        reqs.append({
            "setDataValidation": {
                "range": {
                    "sheetId": ws_id,
                    "startRowIndex": ar, "endRowIndex": ar + 1,
                    "startColumnIndex": ac, "endColumnIndex": ac + 1,
                },
                "rule": {
                    "condition": {
                        "type": "ONE_OF_LIST",
                        "values": [
                            {"userEnteredValue": "Combined"},
                            {"userEnteredValue": "Self - Zerodha"},
                            {"userEnteredValue": "Dad - Groww"},
                        ],
                    },
                    "strict": True,
                    "showCustomUi": True,
                },
            }
        })

    tgt_rng = meta.get("editable_target_range")
    if tgt_rng:
        s_r, e_r, tgt_col = tgt_rng
        reqs.append({
            "repeatCell": {
                "range": {
                    "sheetId": ws_id,
                    "startRowIndex": s_r, "endRowIndex": e_r,
                    "startColumnIndex": tgt_col, "endColumnIndex": tgt_col + 1,
                },
                "cell": {"userEnteredFormat": {
                    "backgroundColor": sheet_formatter.hex_rgb("fffde7"),
                    "textFormat": {"foregroundColor": sheet_formatter.hex_rgb("1f4e78"), "bold": True},
                }},
                "fields": "userEnteredFormat.backgroundColor,userEnteredFormat.textFormat",
            }
        })
        reqs.append({
            "setDataValidation": {
                "range": {
                    "sheetId": ws_id,
                    "startRowIndex": s_r, "endRowIndex": e_r,
                    "startColumnIndex": tgt_col, "endColumnIndex": tgt_col + 1,
                },
                "rule": {
                    "condition": {"type": "NUMBER_BETWEEN", "values": [{"userEnteredValue": "0"}, {"userEnteredValue": "100"}]},
                    "inputMessage": "Edit recommended/target allocation % (0 to 100). Total must equal 100%.",
                    "strict": True,
                    "showCustomUi": False,
                },
            }
        })

    rst_cell = meta.get("reset_checkbox_cell")
    if rst_cell:
        r_r, r_c = rst_cell
        reqs.append({
            "setDataValidation": {
                "range": {
                    "sheetId": ws_id,
                    "startRowIndex": r_r, "endRowIndex": r_r + 1,
                    "startColumnIndex": r_c, "endColumnIndex": r_c + 1,
                },
                "rule": {
                    "condition": {"type": "BOOLEAN"},
                    "inputMessage": "Tick to reset Target Alloc % to Model Recommended % on next update",
                    "showCustomUi": True,
                },
            }
        })

    sel_cell = meta.get("sector_selector_cell")
    sec_list = meta.get("sector_list", [])
    if sel_cell and sec_list:
        s_r, s_c = sel_cell
        reqs.append(sheet_formatter.color_cell_req(ws_id, s_r, 0, "e8f0fe", "1f4e78", bold=True))
        reqs.append(sheet_formatter.color_cell_req(ws_id, s_r, s_c, "fffde7", "1f4e78", bold=True))
        reqs.append({
            "setDataValidation": {
                "range": {
                    "sheetId": ws_id,
                    "startRowIndex": s_r, "endRowIndex": s_r + 1,
                    "startColumnIndex": s_c, "endColumnIndex": s_c + 1,
                },
                "rule": {
                    "condition": {
                        "type": "ONE_OF_LIST",
                        "values": [{"userEnteredValue": s} for s in sec_list],
                    },
                    "strict": True,
                    "showCustomUi": True,
                },
            }
        })

    tot_r = meta.get("sector_total_row")
    if tot_r is not None:
        for c in range(min(num_cols, len(SECTOR_TABLE_HEADERS))):
            reqs.append(sheet_formatter.color_cell_req(ws_id, tot_r, c, "1c3144", "ffffff", bold=True, font_size=8))

    for sr, er, sc, ec in meta.get("currency_ranges", []):
        if sc < num_cols:
            reqs += sheet_formatter.get_currency_format_reqs(ws_id, sr, er, sc, min(ec, num_cols))
    for sr, er, sc, ec in meta.get("pct_ranges", []):
        if sc < num_cols:
            reqs += sheet_formatter.get_percentage_format_reqs(ws_id, sr, er, sc, min(ec, num_cols))

    for r_idx, c_idx, val in meta.get("pos_neg_cells", []):
        if c_idx < num_cols:
            req = sheet_formatter.color_positive_negative(ws_id, r_idx, c_idx, val)
            if req:
                reqs.append(req)

    # Wrap text on Guidance (col 20) and Reasoning (col 21)
    sec_rng = meta.get("sector_table_range")
    if sec_rng and num_cols >= 22:
        reqs.append({
            "repeatCell": {
                "range": {
                    "sheetId": ws_id,
                    "startRowIndex": sec_rng[0], "endRowIndex": sec_rng[1],
                    "startColumnIndex": 20, "endColumnIndex": 22,
                },
                "cell": {"userEnteredFormat": {"wrapStrategy": "WRAP", "verticalAlignment": "MIDDLE", "textFormat": {"fontSize": 8}}},
                "fields": "userEnteredFormat.wrapStrategy,userEnteredFormat.verticalAlignment,userEnteredFormat.textFormat",
            }
        })

    # Live CF on Diff % (col 8) & Action (col 12) — avoids cols 10, 11, 13
    diff_rng = meta.get("diff_cf_range")
    if diff_rng:
        s_r, e_r, d_col = diff_rng
        col_range = {"sheetId": ws_id, "startRowIndex": s_r, "endRowIndex": e_r, "startColumnIndex": d_col, "endColumnIndex": d_col + 1}
        reqs.extend([
            {
                "addConditionalFormatRule": {
                    "rule": {
                        "ranges": [col_range],
                        "booleanRule": {
                            "condition": {"type": "NUMBER_GREATER", "values": [{"userEnteredValue": str(REBALANCE_TOLERANCE_PCT)}]},
                            "format": {"backgroundColor": sheet_formatter.hex_rgb("fde9d9"), "textFormat": {"foregroundColor": sheet_formatter.hex_rgb("c62828"), "bold": True}},
                        },
                    },
                    "index": 0,
                }
            },
            {
                "addConditionalFormatRule": {
                    "rule": {
                        "ranges": [col_range],
                        "booleanRule": {
                            "condition": {"type": "NUMBER_LESS", "values": [{"userEnteredValue": str(-REBALANCE_TOLERANCE_PCT)}]},
                            "format": {"backgroundColor": sheet_formatter.hex_rgb("d9ead3"), "textFormat": {"foregroundColor": sheet_formatter.hex_rgb("0b8043"), "bold": True}},
                        },
                    },
                    "index": 1,
                }
            },
        ])

    act_rng = meta.get("action_cf_range")
    if act_rng:
        s_r, e_r, a_col = act_rng
        col_range = {"sheetId": ws_id, "startRowIndex": s_r, "endRowIndex": e_r, "startColumnIndex": a_col, "endColumnIndex": a_col + 1}
        reqs.extend([
            {
                "addConditionalFormatRule": {
                    "rule": {
                        "ranges": [col_range],
                        "booleanRule": {
                            "condition": {"type": "TEXT_CONTAINS", "values": [{"userEnteredValue": "Trim"}]},
                            "format": {"backgroundColor": sheet_formatter.hex_rgb("fde9d9"), "textFormat": {"foregroundColor": sheet_formatter.hex_rgb("c62828"), "bold": True}},
                        },
                    },
                    "index": 0,
                }
            },
            {
                "addConditionalFormatRule": {
                    "rule": {
                        "ranges": [col_range],
                        "booleanRule": {
                            "condition": {"type": "TEXT_CONTAINS", "values": [{"userEnteredValue": "Accumulate"}]},
                            "format": {"backgroundColor": sheet_formatter.hex_rgb("d9ead3"), "textFormat": {"foregroundColor": sheet_formatter.hex_rgb("0b8043"), "bold": True}},
                        },
                    },
                    "index": 1,
                }
            },
            {
                "addConditionalFormatRule": {
                    "rule": {
                        "ranges": [col_range],
                        "booleanRule": {
                            "condition": {"type": "TEXT_CONTAINS", "values": [{"userEnteredValue": "Maintain"}]},
                            "format": {"backgroundColor": sheet_formatter.hex_rgb("f1f3f4"), "textFormat": {"foregroundColor": sheet_formatter.hex_rgb("5f6368"), "bold": True}},
                        },
                    },
                    "index": 2,
                }
            },
        ])

    ts_cell = meta.get("target_sum_cell")
    if ts_cell:
        tr, tc = ts_cell
        ts_range = {"sheetId": ws_id, "startRowIndex": tr, "endRowIndex": tr + 1, "startColumnIndex": tc, "endColumnIndex": tc + 1}
        reqs.extend([
            {
                "addConditionalFormatRule": {
                    "rule": {
                        "ranges": [ts_range],
                        "booleanRule": {
                            "condition": {"type": "TEXT_STARTS_WITH", "values": [{"userEnteredValue": "OK"}]},
                            "format": {"backgroundColor": sheet_formatter.hex_rgb("d9ead3"), "textFormat": {"foregroundColor": sheet_formatter.hex_rgb("0b8043"), "bold": True}},
                        },
                    },
                    "index": 0,
                }
            },
            {
                "addConditionalFormatRule": {
                    "rule": {
                        "ranges": [ts_range],
                        "booleanRule": {
                            "condition": {"type": "TEXT_STARTS_WITH", "values": [{"userEnteredValue": "Must"}]},
                            "format": {"backgroundColor": sheet_formatter.hex_rgb("fde9d9"), "textFormat": {"foregroundColor": sheet_formatter.hex_rgb("c62828"), "bold": True}},
                        },
                    },
                    "index": 1,
                }
            },
        ])

    return reqs


def get_sector_chart_reqs(ws_id: int, meta: dict) -> list:
    """
    Create native Google Sheets Donut Chart (Recommended Sector Allocation ₹) and
    Grouped Horizontal Bar Chart (Actual vs Recommended Allocation %).
    Anchored cleanly to Column W (index 22), clear of all 22 table columns.
    """
    sec_rng = meta.get("sector_table_range")
    if not sec_rng:
        return []
    s_r, e_r = sec_rng
    if e_r <= s_r:
        return []

    anchor_row = max(0, (meta.get("kpi_value_row") or s_r) - 1)
    anchor_col = 22  # Column W — clear of all 22 columns (A..V)

    donut_chart = {
        "addChart": {
            "chart": {
                "spec": {
                    "title": "Recommended Sector Allocation — Target Value (₹)",
                    "pieChart": {
                        "legendPosition": "RIGHT_LEGEND",
                        "pieHole": 0.45,
                        "threeDimensional": False,
                        "domain": {
                            "sourceRange": {
                                "sources": [{
                                    "sheetId": ws_id,
                                    "startRowIndex": s_r, "endRowIndex": e_r,
                                    "startColumnIndex": 0, "endColumnIndex": 1,
                                }]
                            }
                        },
                        "series": {
                            "sourceRange": {
                                "sources": [{
                                    "sheetId": ws_id,
                                    "startRowIndex": s_r, "endRowIndex": e_r,
                                    "startColumnIndex": 9, "endColumnIndex": 10,
                                }]
                            }
                        },
                    },
                },
                "position": {
                    "overlayPosition": {
                        "anchorCell": {"sheetId": ws_id, "rowIndex": anchor_row, "columnIndex": anchor_col},
                        "widthPixels": 540,
                        "heightPixels": 350,
                    }
                },
            }
        }
    }

    bar_chart = {
        "addChart": {
            "chart": {
                "spec": {
                    "title": "Actual vs Recommended Sector Allocation (%)",
                    "basicChart": {
                        "chartType": "BAR",
                        "stackedType": "NOT_STACKED",
                        "legendPosition": "TOP_LEGEND",
                        "axis": [
                            {"position": "BOTTOM_AXIS", "title": "Allocation %"},
                            {"position": "LEFT_AXIS", "title": "Sector"},
                        ],
                        "domains": [{
                            "domain": {
                                "sourceRange": {
                                    "sources": [{
                                        "sheetId": ws_id,
                                        "startRowIndex": s_r - 1, "endRowIndex": e_r,
                                        "startColumnIndex": 0, "endColumnIndex": 1,
                                    }]
                                }
                            }
                        }],
                        "series": [
                            {
                                "series": {
                                    "sourceRange": {
                                        "sources": [{
                                            "sheetId": ws_id,
                                            "startRowIndex": s_r - 1, "endRowIndex": e_r,
                                            "startColumnIndex": 6, "endColumnIndex": 7,
                                        }]
                                    }
                                },
                                "targetAxis": "BOTTOM_AXIS",
                                "color": sheet_formatter.hex_rgb("1a73e8"),
                            },
                            {
                                "series": {
                                    "sourceRange": {
                                        "sources": [{
                                            "sheetId": ws_id,
                                            "startRowIndex": s_r - 1, "endRowIndex": e_r,
                                            "startColumnIndex": 7, "endColumnIndex": 8,
                                        }]
                                    }
                                },
                                "targetAxis": "BOTTOM_AXIS",
                                "color": sheet_formatter.hex_rgb("0b8043"),
                            },
                        ],
                        "headerCount": 1,
                    },
                },
                "position": {
                    "overlayPosition": {
                        "anchorCell": {"sheetId": ws_id, "rowIndex": anchor_row + 17, "columnIndex": anchor_col},
                        "widthPixels": 540,
                        "heightPixels": 390,
                    }
                },
            }
        }
    }

    return [donut_chart, bar_chart]
