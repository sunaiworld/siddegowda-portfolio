"""
sector_allocation.py
──────────────────────────────────────────────────────────────────────────────
Sector Allocation, Look-Through Exposure & Portfolio Rebalancing Engine.

Reuses existing portfolio data sources and calculations:
- Direct Stock / ETF holdings from portfolio_builder.build_portfolio()["combined"]
- Mutual Fund holdings & live AMFI NAV valuations from mutual_fund_builder
- Cached underlying MF stock holdings from mf_stock_overlap (mf_underlying_stocks_cache.json)
- Sector / industry / shortName metadata from fund_map (yfinance / Fundamentals Cache / GITHUB DATA)

Guarantees:
- Uses actual current market values (not purchase costs) for allocation weights
- Separates Gold & Silver ETFs and REITs/InvITs from ordinary company sectors
- Excludes "Equity ETFs" and "Mutual Funds (Unallocated)" from the Sector Allocation
  & Portfolio Rebalancing Dashboard
- Applies look-through sector exposure for diversified Mutual Funds where reliable
  underlying holdings data is cached (zero double-counting)
- Places stocks lacking reliable sector metadata into "Unclassified" (never guesses)
- Supports persisted, editable Target Allocation % (summing to 100%) with Reset to Default
  (concentrated macro-driven model allocation across active sectors)
"""

import os
import json
import logging
from typing import Dict, List, Optional, Tuple

import sheet_formatter
import mf_stock_overlap

log = logging.getLogger(__name__)

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(HERE)
SECTOR_TARGETS_FILE = os.path.join(REPO_ROOT, "data", "sector_targets.json")

REBALANCE_TOLERANCE_PCT = 3.0  # Within +/-3.0% of target => "Maintain" (Neutral)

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
]

HOLDINGS_TABLE_HEADERS = [
    "Sector", "Symbol / Instrument", "Asset Type", "Source / Fund",
    "Shares / Units", "Invested (₹)", "Current Value (₹)",
    "P&L (₹)", "P&L (%)", "Sector Wt %", "Portfolio Wt %",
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
    Merge cached sector/industry/shortName metadata from Google Sheets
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
                        for fld in ("sector", "industry", "shortName", "mcap_cr", "beta"):
                            if not existing.get(fld) and data.get(fld):
                                existing[fld] = data.get(fld)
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
                s_idx = hdr.index("Symbol")
                sec_idx = hdr.index("Sector")
                ind_idx = hdr.index("Industry") if "Industry" in hdr else -1
                for row in gd_rows[2:]:
                    if not isinstance(row, (list, tuple)) or len(row) <= max(s_idx, sec_idx):
                        continue
                    sym = str(row[s_idx]).strip().upper()
                    sec = str(row[sec_idx]).strip()
                    ind = str(row[ind_idx]).strip() if ind_idx >= 0 and len(row) > ind_idx else ""
                    if sym and sec:
                        existing = merged.setdefault(sym, {})
                        if not existing.get("sector"):
                            existing["sector"] = sec
                        if ind and not existing.get("industry"):
                            existing["industry"] = ind
    except Exception:
        pass

    return merged


def load_mf_portfolio_data(imports_dir: str = "data/imports", brokers: Tuple[str, ...] = ("zerodha", "groww")) -> Tuple[dict, dict]:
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

    # 1. Look for Reset checkbox in KPI header/value rows
    for idx, row in enumerate(existing_rows):
        if not isinstance(row, (list, tuple)):
            continue
        for c_idx, cell in enumerate(row):
            if "RESET TARGETS" in str(cell).strip().upper():
                if idx + 1 < len(existing_rows) and len(existing_rows[idx + 1]) > c_idx:
                    val = str(existing_rows[idx + 1][c_idx]).strip().upper()
                    if val in ("TRUE", "YES", "1"):
                        reset_requested = True

    # 2. Look for Sector Table header row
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
) -> Tuple[Dict[str, float], bool]:
    """
    Resolve final target allocations:
    1. If reset_requested: compute default model targets across active sectors (sum = 100%) and save.
    2. Else if sheet_targets has values for active sectors: use them (new sectors -> 0.0) and save.
    3. Else if saved JSON file has values: use them (new sectors -> 0.0).
    4. Else (first initialization): compute default model targets across active sectors (sum = 100%) and save.
    """
    active = [s for s in dict.fromkeys(sectors) if s]
    if not active:
        return {}, False

    if reset_requested:
        defaults = compute_default_targets(active)
        save_targets(defaults, targets_path)
        return defaults, True

    if sheet_targets and any(s in sheet_targets for s in active):
        resolved = {s: round(float(sheet_targets.get(s, 0.0)), 2) for s in active}
        # Preserve any previously saved targets for temporarily absent sectors if desired
        save_targets(resolved, targets_path)
        return resolved, False

    saved = load_saved_targets(targets_path)
    if saved and any(s in saved for s in active):
        resolved = {s: round(float(saved.get(s, 0.0)), 2) for s in active}
        return resolved, False

    defaults = compute_default_targets(active)
    save_targets(defaults, targets_path)
    return defaults, False


def _build_name_sector_lookup(fund_map: dict) -> Dict[str, str]:
    lookup = {}
    for sym, info in (fund_map or {}).items():
        if not isinstance(info, dict):
            continue
        sec = str(info.get("sector") or "").strip()
        sname = str(info.get("shortName") or "").strip()
        if sec and sec.lower() not in ("unknown", "etf", "etfs") and sname:
            norm = mf_stock_overlap.normalize_company_name(sname)
            if norm:
                lookup[norm] = sec
    return lookup


def build_sector_allocation_data(
    combined_rows: list,
    fund_map: Optional[dict] = None,
    mf_holdings: Optional[dict] = None,
    mf_tax_data: Optional[dict] = None,
    mf_stocks_map: Optional[dict] = None,
    sheet_targets: Optional[Dict[str, float]] = None,
    reset_requested: bool = False,
    targets_path: Optional[str] = None,
) -> dict:
    """
    Build complete sector allocation, rebalancing metrics, top 5 overweight/underweight,
    and detailed holdings breakdown from existing portfolio data.

    Excludes Equity ETFs and Mutual Funds (Unallocated) from the dashboard while
    retaining Mutual Fund look-through exposures mapped to underlying company sectors.
    """
    fmap = {str(k).upper(): v for k, v in (fund_map or {}).items() if isinstance(v, dict)}
    name_lookup = _build_name_sector_lookup(fmap)

    if mf_stocks_map is None:
        mf_stocks_map = mf_stock_overlap._load_cache()

    holding_entries = []  # detailed rows across direct stocks, ETFs, MF look-through & MF residual

    # 1. Direct holdings (Stocks, ETFs, REITs/InvITs)
    for r in (combined_rows or []):
        sym = str(r.get("symbol", "")).strip().upper()
        if not sym:
            continue
        inv = round(_num(r.get("invested")), 2)
        val = round(_num(r.get("value")), 2)
        shares = _num(r.get("shares"))
        if val <= 0 and inv <= 0:
            continue

        info = fmap.get(sym, {})
        sector, asset_type = classify_direct_holding(r, info)
        if sector in EXCLUDED_DASHBOARD_CATEGORIES:
            continue
        src = str(r.get("investment_source") or "").strip() or "DIRECT"

        holding_entries.append({
            "sector": sector,
            "symbol": sym,
            "company_key": sym,
            "asset_type": asset_type,
            "source": src,
            "shares": round(shares, 3) if shares else "",
            "invested": inv,
            "value": val,
        })

    # 2. Mutual Funds (with underlying stock look-through where cached)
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

        # Look up underlying stock holdings (cache may store {"holdings": [...]} or list directly)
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
            holding_entries.append({
                "sector": stk_sec,
                "symbol": disp_sym,
                "company_key": stk_sym or mf_stock_overlap.normalize_company_name(stk_name),
                "asset_type": "MF Look-Through",
                "source": short_fname,
                "shares": "",
                "invested": round(inv * eff_w, 2),
                "value": round(val * eff_w, 2),
            })

    # 3. Aggregate by Sector
    agg = {}
    for item in holding_entries:
        sec = item["sector"]
        bucket = agg.setdefault(sec, {
            "sector": sec,
            "companies": set(),
            "invested": 0.0,
            "value": 0.0,
            "holdings": [],
        })
        bucket["companies"].add(item["company_key"])
        bucket["invested"] += item["invested"]
        bucket["value"] += item["value"]
        bucket["holdings"].append(item)

    total_invested = round(sum(b["invested"] for b in agg.values()), 2)
    total_value = round(sum(b["value"] for b in agg.values()), 2)
    total_pnl = round(total_value - total_invested, 2)
    total_pnl_pct = round((total_pnl / total_invested) * 100, 2) if total_invested > 0 else 0.0

    # Sort sectors by current market value descending
    sorted_buckets = sorted(agg.values(), key=lambda b: b["value"], reverse=True)
    active_sectors = [b["sector"] for b in sorted_buckets]

    targets, did_reset = resolve_target_allocations(
        active_sectors,
        sheet_targets=sheet_targets,
        reset_requested=reset_requested,
        targets_path=targets_path,
    )

    sector_rows = []
    detailed_holdings = []
    max_sector_holdings = 0

    for b in sorted_buckets:
        sec = b["sector"]
        inv = round(b["invested"], 2)
        val = round(b["value"], 2)
        pnl = round(val - inv, 2)
        pnl_pct = round((pnl / inv) * 100, 2) if inv > 0 else 0.0
        actual_pct = round((val / total_value) * 100, 2) if total_value > 0 else 0.0
        target_pct = round(float(targets.get(sec, 0.0)), 2)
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

        sector_rows.append({
            "sector": sec,
            "company_count": len(b["companies"]),
            "invested": inv,
            "value": val,
            "pnl": pnl,
            "pnl_pct": pnl_pct,
            "actual_pct": actual_pct,
            "target_pct": target_pct,
            "diff_pct": diff_pct,
            "target_value": target_val,
            "adjustment": adj,
            "action": action,
            "status": status,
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
                "asset_type": h["asset_type"],
                "source": h["source"],
                "shares": h["shares"],
                "invested": h_inv,
                "value": h_val,
                "pnl": h_pnl,
                "pnl_pct": h_pnl_pct,
                "sector_wt_pct": sec_wt,
                "portfolio_wt_pct": port_wt,
            })

    target_sum = round(sum(r["target_pct"] for r in sector_rows), 2)
    target_valid = abs(target_sum - 100.0) <= 0.05

    top_overweight = sorted(
        [r for r in sector_rows if r["diff_pct"] > REBALANCE_TOLERANCE_PCT],
        key=lambda r: r["diff_pct"],
        reverse=True,
    )[:5]
    top_underweight = sorted(
        [r for r in sector_rows if r["diff_pct"] < -REBALANCE_TOLERANCE_PCT],
        key=lambda r: r["diff_pct"],
    )[:5]

    return {
        "scope_label": "Stocks + ETFs + Mutual Funds" if mf_included else "Stocks + ETFs",
        "mf_included": mf_included,
        "total_invested": total_invested,
        "total_value": total_value,
        "total_pnl": total_pnl,
        "total_pnl_pct": total_pnl_pct,
        "num_sectors": len(sector_rows),
        "target_sum": target_sum,
        "target_valid": target_valid,
        "did_reset": did_reset,
        "sector_rows": sector_rows,
        "top_overweight": top_overweight,
        "top_underweight": top_underweight,
        "detailed_holdings": detailed_holdings,
        "max_sector_holdings": max_sector_holdings,
    }


def append_sector_dashboard_rows(all_data: list, sector_data: dict, num_cols: int) -> dict:
    """
    Append all 7 Sector Allocation & Portfolio Rebalancing Dashboard sections
    to `all_data` using live Google Sheets formulas for instant client-side
    recalculation whenever Target Alloc % or the Sector selector is edited.

    Returns a metadata dict with 0-indexed row coordinates for formatting & charts.
    """
    def pad(row):
        return list(row) + [""] * max(0, num_cols - len(row))

    sector_rows = sector_data.get("sector_rows", [])
    detailed_holdings = sector_data.get("detailed_holdings", [])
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
    }

    # Blank separator
    all_data.append(pad([]))

    # ── 1. Dashboard Banner & Total Portfolio Value KPI Strip ────────────────
    b_idx = len(all_data)
    meta["banner_rows"].append(b_idx)
    all_data.append(pad(["SECTOR ALLOCATION & PORTFOLIO REBALANCING DASHBOARD"]))

    kpi_hdr_idx = len(all_data)
    meta["table_header_rows"].append((kpi_hdr_idx, 8))
    all_data.append(pad([
        "Portfolio Scope", "Total Invested (₹)", "Total Market Value (₹)",
        "Total P&L (₹)", "Total P&L (%)", "Active Sectors",
        "Target Sum Check", "Reset Targets to Default?",
    ]))

    kpi_val_idx = len(all_data)
    meta["kpi_value_row"] = kpi_val_idx
    # Placeholder row; populated once Sector Table coordinates are known
    all_data.append(pad([]))
    all_data.append(pad([]))

    # ── 2. Sector Allocation & Rebalancing Table ─────────────────────────────
    sec_hdr_idx = len(all_data)
    meta["table_header_rows"].append((sec_hdr_idx, len(SECTOR_TABLE_HEADERS)))
    all_data.append(pad(SECTOR_TABLE_HEADERS))

    sec_start_0 = len(all_data)
    sec_end_0 = sec_start_0 + len(sector_rows)  # exclusive
    sec_tot_0 = sec_end_0
    # 1-indexed sheet rows for Google Sheets formulas
    sec_start_1 = sec_start_0 + 1
    sec_end_1 = sec_end_0
    sec_tot_1 = sec_tot_0 + 1

    for idx, sr in enumerate(sector_rows):
        r1 = sec_start_1 + idx
        row = [
            sr["sector"],
            sr["company_count"],
            sr["invested"],
            sr["value"],
            f"=D{r1}-C{r1}",
            f"=IF(C{r1}>0,(E{r1}/C{r1})*100,0)",
            f"=IF($D${sec_tot_1}>0,(D{r1}/$D${sec_tot_1})*100,0)",
            sr["target_pct"],
            f"=G{r1}-H{r1}",
            f"=$D${sec_tot_1}*(H{r1}/100)",
            f"=J{r1}-D{r1}",
            f'=SPARKLINE(G{r1},{{"charttype","bar";"max",MAX($G${sec_start_1}:$H${sec_end_1},1);"color1",IF(I{r1}>{REBALANCE_TOLERANCE_PCT},"#c62828",IF(I{r1}<-{REBALANCE_TOLERANCE_PCT},"#0b8043","#5f6368"))}})',
            f'=IF(I{r1}>{REBALANCE_TOLERANCE_PCT},"Trim on Rallies ("&TEXT(I{r1},"0.00")&"%)",IF(I{r1}<-{REBALANCE_TOLERANCE_PCT},"Accumulate on Dips ("&TEXT(ABS(I{r1}),"0.00")&"%)","Maintain"))',
        ]
        rn = len(all_data)
        all_data.append(pad(row))
        meta["pos_neg_cells"].append((rn, 4, sr["pnl"]))
        meta["pos_neg_cells"].append((rn, 5, sr["pnl_pct"]))
        meta["pos_neg_cells"].append((rn, 10, sr["adjustment"]))

    # Sector Total Row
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
    ]
    all_data.append(pad(tot_row))

    # Now populate KPI value row with exact references to Sector Total row
    all_data[kpi_val_idx] = pad([
        sector_data.get("scope_label", "Stocks + ETFs"),
        f"=C{sec_tot_1}",
        f"=D{sec_tot_1}",
        f"=E{sec_tot_1}",
        f"=F{sec_tot_1}",
        len(sector_rows),
        f'=IF(ABS(H{sec_tot_1}-100)<=0.05,"OK ("&TEXT(H{sec_tot_1},"0.0")&"%)","Must Equal 100% ("&TEXT(H{sec_tot_1},"0.0")&"%)")',
        False,
    ])
    meta["target_sum_cell"] = (kpi_val_idx, 6)
    meta["reset_checkbox_cell"] = (kpi_val_idx, 7)
    meta["sector_table_range"] = (sec_start_0, sec_end_0)
    meta["sector_total_row"] = sec_tot_0
    meta["editable_target_range"] = (sec_start_0, sec_end_0, 7)
    meta["diff_cf_range"] = (sec_start_0, sec_end_0, 8)
    meta["action_cf_range"] = (sec_start_0, sec_end_0, 12)

    meta["currency_ranges"].extend([
        (kpi_val_idx, kpi_val_idx + 1, 1, 4),
        (sec_start_0, sec_tot_0 + 1, 2, 5),
        (sec_start_0, sec_tot_0 + 1, 9, 11),
    ])
    meta["pct_ranges"].extend([
        (kpi_val_idx, kpi_val_idx + 1, 4, 5),
        (sec_start_0, sec_tot_0 + 1, 5, 9),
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
    # Dynamic Google Sheets SORTN(FILTER(...)) formulas so edits to Target Alloc % reflect live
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

    # ── 4. Interactive Sector Drill-Down & Detailed Holdings by Sector ───────
    # We place the Full Detailed Holdings table after the Drill-Down panel, and
    # compute exact row coordinates up front so the FILTER formula points directly to it.
    dd_banner_idx = len(all_data)
    meta["subbanner_rows"].append((dd_banner_idx, 11))
    all_data.append(pad(["SECTOR DRILL-DOWN — SELECT SECTOR TO INSPECT HOLDINGS & WEIGHTS"]))

    sel_idx = len(all_data)
    sel_1 = sel_idx + 1
    default_sector = sector_rows[0]["sector"]
    all_data.append(pad([
        "Selected Sector:",
        default_sector,
        "Change dropdown in B to inspect another sector",
    ]))
    meta["sector_selector_cell"] = (sel_idx, 1)

    dd_hdr_idx = len(all_data)
    meta["table_header_rows"].append((dd_hdr_idx, 10))
    meta["drilldown_header_row"] = dd_hdr_idx
    all_data.append(pad(HOLDINGS_TABLE_HEADERS[1:]))  # Symbol .. Portfolio Wt %

    dd_start_0 = len(all_data)
    max_h = max(1, int(sector_data.get("max_sector_holdings", 1)))
    dd_slots = max_h + 2
    dd_end_0 = dd_start_0 + dd_slots

    # Full Detailed Holdings table will start after dd_slots + 1 blank + 1 banner + 1 header
    hd_banner_idx = dd_end_0 + 1
    hd_hdr_idx = hd_banner_idx + 1
    hd_start_0 = hd_hdr_idx + 1
    hd_end_0 = hd_start_0 + len(detailed_holdings)
    hd_start_1 = hd_start_0 + 1
    hd_end_1 = hd_end_0

    dd_formula = (
        f'=IFERROR(FILTER(B{hd_start_1}:K{hd_end_1},A{hd_start_1}:A{hd_end_1}=B{sel_1}),'
        f'"No holdings in selected sector")'
    )
    all_data.append(pad([dd_formula]))
    for _ in range(dd_slots - 1):
        all_data.append(pad([]))

    meta["drilldown_data_range"] = (dd_start_0, dd_end_0)
    meta["currency_ranges"].append((dd_start_0, dd_end_0, 4, 7))
    meta["pct_ranges"].append((dd_start_0, dd_end_0, 7, 10))

    # Spacer + Full Detailed Holdings by Sector Table
    all_data.append(pad([]))
    meta["subbanner_rows"].append((len(all_data), len(HOLDINGS_TABLE_HEADERS)))
    all_data.append(pad(["DETAILED HOLDINGS BY SECTOR (ALL DIRECT STOCKS, ETFS & MF EXPOSURES)"]))

    meta["table_header_rows"].append((len(all_data), len(HOLDINGS_TABLE_HEADERS)))
    all_data.append(pad(HOLDINGS_TABLE_HEADERS))

    # Build sector total row map so each holding's Sector Wt % updates dynamically
    sec_tot_row_map = {
        sr["sector"]: sec_start_1 + idx
        for idx, sr in enumerate(sector_rows)
    }

    hd_actual_start = len(all_data)
    for h in detailed_holdings:
        r1 = len(all_data) + 1
        sec_r1 = sec_tot_row_map.get(h["sector"], sec_start_1)
        row = [
            h["sector"],
            h["symbol"],
            h["asset_type"],
            h["source"],
            h["shares"],
            h["invested"],
            h["value"],
            f"=G{r1}-F{r1}",
            f"=IF(F{r1}>0,(H{r1}/F{r1})*100,0)",
            f"=IF($D${sec_r1}>0,(G{r1}/$D${sec_r1})*100,0)",
            f"=IF($D${sec_tot_1}>0,(G{r1}/$D${sec_tot_1})*100,0)",
        ]
        rn = len(all_data)
        all_data.append(pad(row))
        meta["pos_neg_cells"].append((rn, 7, h["pnl"]))
        meta["pos_neg_cells"].append((rn, 8, h["pnl_pct"]))
    hd_actual_end = len(all_data)

    meta["holdings_table_range"] = (hd_actual_start, hd_actual_end)
    meta["currency_ranges"].append((hd_actual_start, hd_actual_end, 5, 8))
    meta["pct_ranges"].append((hd_actual_start, hd_actual_end, 8, 11))

    return meta


def get_sector_dashboard_format_reqs(ws_id: int, meta: dict, num_cols: int) -> list:
    """
    Build Google Sheets API formatting, conditional formatting, data validation,
    and native chart (Donut + Actual vs Target Bar) requests for the Sector Dashboard.
    """
    if not meta or not meta.get("sector_table_range"):
        return []

    reqs = []

    # 1. Main dashboard banner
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

    # 2. Sub-banners
    for r_idx, span_cols in meta.get("subbanner_rows", []):
        reqs.append({
            "repeatCell": {
                "range": {
                    "sheetId": ws_id,
                    "startRowIndex": r_idx, "endRowIndex": r_idx + 1,
                    "startColumnIndex": 0, "endColumnIndex": max(span_cols, 13),
                },
                "cell": {"userEnteredFormat": {
                    "backgroundColor": sheet_formatter.hex_rgb("e8f0fe"),
                    "textFormat": {"foregroundColor": sheet_formatter.hex_rgb("1f4e78"), "bold": True, "fontSize": 9},
                    "horizontalAlignment": "LEFT", "verticalAlignment": "MIDDLE",
                }},
                "fields": "userEnteredFormat",
            }
        })

    # 3. Table header rows
    for r_idx, span_cols in meta.get("table_header_rows", []):
        reqs.append({
            "repeatCell": {
                "range": {
                    "sheetId": ws_id,
                    "startRowIndex": r_idx, "endRowIndex": r_idx + 1,
                    "startColumnIndex": 0, "endColumnIndex": span_cols,
                },
                "cell": {"userEnteredFormat": {
                    "backgroundColor": sheet_formatter.hex_rgb("2c3e50"),
                    "textFormat": {"foregroundColor": sheet_formatter.hex_rgb("ffffff"), "bold": True, "fontSize": 8},
                    "verticalAlignment": "MIDDLE", "wrapStrategy": "WRAP",
                }},
                "fields": "userEnteredFormat",
            }
        })

    # 4. KPI row emphasis
    kpi_r = meta.get("kpi_value_row")
    if kpi_r is not None:
        reqs.append({
            "repeatCell": {
                "range": {
                    "sheetId": ws_id,
                    "startRowIndex": kpi_r, "endRowIndex": kpi_r + 1,
                    "startColumnIndex": 0, "endColumnIndex": 8,
                },
                "cell": {"userEnteredFormat": {
                    "backgroundColor": sheet_formatter.hex_rgb("f8f9fa"),
                    "textFormat": {"bold": True, "fontSize": 9},
                    "verticalAlignment": "MIDDLE",
                }},
                "fields": "userEnteredFormat.backgroundColor,userEnteredFormat.textFormat,userEnteredFormat.verticalAlignment",
            }
        })

    # 5. Editable Target Alloc % highlight + numeric validation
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
                    "inputMessage": "Enter target allocation % (0 to 100). Total must equal 100%.",
                    "strict": True,
                    "showCustomUi": False,
                },
            }
        })

    # 6. Reset Checkbox validation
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
                    "inputMessage": "Tick to reset Target Alloc % to default model targets on next update",
                    "showCustomUi": True,
                },
            }
        })

    # 7. Interactive Sector Selector Dropdown validation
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

    # 8. Sector Total Row styling
    tot_r = meta.get("sector_total_row")
    if tot_r is not None:
        for c in range(len(SECTOR_TABLE_HEADERS)):
            reqs.append(sheet_formatter.color_cell_req(ws_id, tot_r, c, "1c3144", "ffffff", bold=True, font_size=8))

    # 9. Currency & Percentage formatting
    for sr, er, sc, ec in meta.get("currency_ranges", []):
        reqs += sheet_formatter.get_currency_format_reqs(ws_id, sr, er, sc, ec)
    for sr, er, sc, ec in meta.get("pct_ranges", []):
        reqs += sheet_formatter.get_percentage_format_reqs(ws_id, sr, er, sc, ec)

    # 10. Static P&L / Rebalance adjustment colors
    for r_idx, c_idx, val in meta.get("pos_neg_cells", []):
        req = sheet_formatter.color_positive_negative(ws_id, r_idx, c_idx, val)
        if req:
            reqs.append(req)

    # 11. Live Google Sheets Conditional Formatting on Diff % (col 8) & Action (col 12)
    # Note: deliberately avoids cols 10, 11, 13 so portfolio table CF rule tests stay isolated.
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

    # Target Sum Check live CF (col 6 of KPI row)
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
    Create native Google Sheets Donut Chart (Sector Allocation) and
    Grouped Horizontal Bar Chart (Actual vs Target Allocation).
    Anchored to column index 14 (right of the 13-column Rebalancing Table).
    """
    sec_rng = meta.get("sector_table_range")
    if not sec_rng:
        return []
    s_r, e_r = sec_rng
    if e_r <= s_r:
        return []

    anchor_row = max(0, (meta.get("kpi_value_row") or s_r) - 1)
    anchor_col = 14  # Column O — clear of all 13 Sector Table columns (A..M)

    donut_chart = {
        "addChart": {
            "chart": {
                "spec": {
                    "title": "Sector Allocation — Current Market Value (₹)",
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
                                    "startColumnIndex": 3, "endColumnIndex": 4,
                                }]
                            }
                        },
                    },
                },
                "position": {
                    "overlayPosition": {
                        "anchorCell": {"sheetId": ws_id, "rowIndex": anchor_row, "columnIndex": anchor_col},
                        "widthPixels": 520,
                        "heightPixels": 340,
                    }
                },
            }
        }
    }

    bar_chart = {
        "addChart": {
            "chart": {
                "spec": {
                    "title": "Actual vs Target Sector Allocation (%)",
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
                                "color": sheet_formatter.hex_rgb("90a4ae"),
                            },
                        ],
                        "headerCount": 1,
                    },
                },
                "position": {
                    "overlayPosition": {
                        "anchorCell": {"sheetId": ws_id, "rowIndex": anchor_row + 16, "columnIndex": anchor_col},
                        "widthPixels": 520,
                        "heightPixels": 380,
                    }
                },
            }
        }
    }

    return [donut_chart, bar_chart]
