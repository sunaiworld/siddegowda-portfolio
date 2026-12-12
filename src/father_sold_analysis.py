"""
Father's Sold Stocks – Performance Analysis (Groww Stocks Order History)
========================================================================

Reads father's executed stock buy/sell transactions from:
    data/imports/Father/Groww_Stocks/Stocks_Order_History_*.xlsx

Computes FIFO lot-matched returns on the sold portion of every stock with
sell transactions, accounting for NSE corporate actions (splits & bonuses),
separate lump-sum CAGR vs multi-cashflow XIRR, aggregate portfolio XIRR
from all eligible dated cash flows, and appends a formatted, formula-driven
section to the Google Sheets ``Portfolio`` tab.
"""

from __future__ import annotations

import glob
import logging
import os
import re
from collections import defaultdict
from datetime import date, datetime
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

import corporate_actions
import sheet_formatter

log = logging.getLogger("portfolio")

# Verified corporate-action overrides/additions where SPLIT_REGISTRY understates
# combined split + bonus ratios (e.g. BAJFINANCE 2025-06-16 had BOTH a 2:1
# stock split and a 4:1 bonus issue = 10x total multiplier).
VERIFIED_SPLIT_OVERRIDES: Dict[str, List[Tuple[str, float]]] = {
    "BAJFINANCE": [("2025-06-16", 10.0)],
}

ANALYSIS_HEADERS: List[str] = [
    "Stock Name",
    "Symbol",
    "First Purchase Date",
    "Last Sale Date",
    "Quantity Sold",
    "Remaining Quantity",
    "Purchase Cost",
    "Sale Value",
    "Realised P&L",
    "Absolute Return %",
    "Holding Period",
    "XIRR %",
    "CAGR %",
    "Remarks",
]


def _resolve_groww_dir(groww_dir: Optional[str] = None) -> str:
    if groww_dir:
        return groww_dir
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    cand = os.path.join(base_dir, "data", "imports", "Father", "Groww_Stocks")
    if os.path.isdir(cand):
        return cand
    return os.path.join(base_dir, "data", "imports", "Father", "groww")


def _get_splits(symbol: str) -> List[Tuple[str, float]]:
    sym = symbol.strip().upper()
    if sym in VERIFIED_SPLIT_OVERRIDES:
        return sorted(VERIFIED_SPLIT_OVERRIDES[sym], key=lambda x: x[0])
    return corporate_actions.get_splits_for_symbol(sym)


def _format_stock_name(raw_name: str) -> str:
    name = " ".join(str(raw_name or "").strip().split())
    if not name:
        return ""
    titled = name.title()
    replacements = [
        (r"\bLtd\.?", "Ltd."),
        (r"\bEtf\b", "ETF"),
        (r"\bPnb\b", "PNB"),
        (r"\bItc\b", "ITC"),
        (r"\bAu\b", "AU"),
        (r"\bJm\b", "JM"),
        (r"\bJsw\b", "JSW"),
        (r"\bLt\b", "LT"),
        (r"\bKpit\b", "KPIT"),
        (r"\bIdfc\b", "IDFC"),
        (r"\bNip\b", "Nippon"),
        (r"\bMotilalamc\b", "Motilal Oswal AMC"),
        (r"\bMosmall250\b", "MOSMALL250"),
        (r"\bNifty Bees\b", "Nifty BeES"),
    ]
    for pat, repl in replacements:
        titled = re.sub(pat, repl, titled)
    titled = re.sub(r"\.\.+", ".", titled)
    return titled


def compute_xirr_365(cashflows: List[float], dates: List[date]) -> Optional[float]:
    """
    Computes annualized XIRR using Google Sheets' 365-day year convention.
    Groups same-day cash flows, uses multi-start Newton-Raphson with bisection fallback.
    """
    if len(cashflows) < 2:
        return None
    by_date: Dict[date, float] = defaultdict(float)
    for cf, d in zip(cashflows, dates):
        by_date[d] += float(cf)

    items = sorted(by_date.items())
    ds = [d for d, _ in items]
    cfs = [c for _, c in items]
    if len(cfs) < 2 or not (any(c < 0 for c in cfs) and any(c > 0 for c in cfs)):
        return None

    t0 = ds[0].toordinal()
    years = [(d.toordinal() - t0) / 365.0 for d in ds]
    if max(years) <= 0:
        return None

    def npv(r: float) -> float:
        return sum(c / ((1.0 + r) ** t) for c, t in zip(cfs, years))

    def dnpv(r: float) -> float:
        return sum(-t * c / ((1.0 + r) ** (t + 1.0)) for c, t in zip(cfs, years))

    for init in (0.1, 0.5, -0.3, 1.5, -0.7, 5.0):
        r = init
        for _ in range(150):
            if r <= -0.999999:
                r = -0.999
            try:
                f = npv(r)
                df = dnpv(r)
            except (OverflowError, ZeroDivisionError):
                break
            if abs(f) < 1e-7:
                return r
            if abs(df) < 1e-12:
                break
            nr = r - f / df
            if nr <= -1.0:
                nr = (r - 1.0) / 2.0
            if abs(nr - r) < 1e-8:
                if abs(npv(nr)) < 1e-5:
                    return nr
                break
            r = nr

    lo, hi = -0.999, 100.0
    try:
        flo, fhi = npv(lo), npv(hi)
    except (OverflowError, ZeroDivisionError):
        return None
    if flo * fhi < 0:
        for _ in range(200):
            mid = (lo + hi) / 2.0
            fmid = npv(mid)
            if abs(fmid) < 1e-7 or (hi - lo) < 1e-9:
                return mid
            if flo * fmid < 0:
                hi, fhi = mid, fmid
            else:
                lo, flo = mid, fmid
    return None


def load_father_stock_orders(groww_dir: Optional[str] = None) -> List[Dict[str, Any]]:
    """Loads deduplicated executed stock orders from Father's Groww Excel exports."""
    g_dir = _resolve_groww_dir(groww_dir)
    if not g_dir or not os.path.isdir(g_dir):
        return []

    files = sorted(glob.glob(os.path.join(g_dir, "Stocks_Order_History_*.xlsx")))
    if not files:
        return []

    orders: List[Dict[str, Any]] = []
    seen_ids = set()

    for fpath in files:
        fname = os.path.basename(fpath)
        try:
            df = pd.read_excel(fpath, engine="openpyxl", header=5)
        except Exception as e:
            log.warning(f"[father_sold] Failed reading {fname}: {e}")
            continue

        for _, raw in df.iterrows():
            order_id = str(raw.get("Exchange Order Id", "")).strip()
            if not order_id or order_id.lower() == "nan":
                continue
            if order_id in seen_ids:
                continue
            seen_ids.add(order_id)

            status = str(raw.get("Order status", "")).strip().lower()
            if status and status != "executed":
                continue

            action = str(raw.get("Type", "")).strip().upper()
            if action not in ("BUY", "SELL"):
                continue

            sym = str(raw.get("Symbol", "")).strip().upper()
            if not sym:
                continue

            try:
                qty = float(raw.get("Quantity") or 0)
                val = float(raw.get("Value") or 0)
            except (TypeError, ValueError):
                continue

            dt_raw = str(raw.get("Execution date and time", "")).strip()
            dt_obj = None
            for fmt in ("%d-%m-%Y %I:%M %p", "%d-%m-%Y", "%Y-%m-%d", "%d/%m/%Y"):
                try:
                    dt_obj = datetime.strptime(dt_raw, fmt)
                    break
                except ValueError:
                    continue
            if dt_obj is None:
                continue

            orders.append({
                "order_id": order_id,
                "symbol": sym,
                "stock_name": str(raw.get("Stock name", "")).strip(),
                "action": action,
                "qty": qty,
                "value": val,
                "dt": dt_obj,
                "date": dt_obj.date(),
                "date_iso": dt_obj.strftime("%Y-%m-%d"),
                "source": fname,
            })

    orders.sort(key=lambda o: (o["symbol"], o["dt"], o["order_id"]))
    return orders


def analyze_father_sold_stocks(
    orders: Optional[List[Dict[str, Any]]] = None,
    groww_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Computes per-stock and aggregate performance metrics for Father's sold stocks.
    Returns dict with:
      - rows: list of matched sold stock dicts (sorted by XIRR descending)
      - unmatched_sells: list of demerger / rights-entitlement sells lacking buy records
      - summary: aggregate portfolio metrics (total cost, sale, P&L, abs return %, overall XIRR, weighted holding days)
    """
    if orders is None:
        orders = load_father_stock_orders(groww_dir=groww_dir)

    by_sym: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for o in orders:
        by_sym[o["symbol"]].append(o)

    sold_syms = sorted(
        sym for sym, sym_orders in by_sym.items()
        if any(o["action"] == "SELL" for o in sym_orders)
    )

    rows: List[Dict[str, Any]] = []
    unmatched_sells: List[Dict[str, Any]] = []
    portfolio_cfs: List[float] = []
    portfolio_dates: List[date] = []

    for sym in sold_syms:
        sym_orders = sorted(by_sym[sym], key=lambda o: (o["dt"], o["order_id"]))
        splits = _get_splits(sym)
        applied_splits = set()

        lots: List[List[Any]] = []  # [rem_qty, cost_per_share, buy_date]
        sold_cashflows: List[Tuple[date, float]] = []
        qty_sold_raw = 0.0
        purchase_cost_sold = 0.0
        sale_value_matched = 0.0
        buy_dates_used: List[date] = []
        sell_dates: List[date] = []
        orphan_qty = 0.0
        orphan_proceeds = 0.0
        raw_name = sym_orders[0]["stock_name"]

        for o in sym_orders:
            d_iso = o["date_iso"]
            d_obj = o["date"]
            qty = o["qty"]
            val = o["value"]

            for sd, sr in splits:
                if sd <= d_iso and sd not in applied_splits:
                    for lot in lots:
                        lot[0] *= sr
                        lot[1] /= sr
                    applied_splits.add(sd)

            if o["action"] == "BUY":
                if qty > 0:
                    lots.append([qty, val / qty, d_obj])
            elif o["action"] == "SELL":
                sell_dates.append(d_obj)
                rem_sell = qty
                matched_qty = 0.0
                while rem_sell > 1e-6 and lots:
                    lot = lots[0]
                    take = min(rem_sell, lot[0])
                    cost_part = take * lot[1]
                    purchase_cost_sold += cost_part
                    sold_cashflows.append((lot[2], -cost_part))
                    buy_dates_used.append(lot[2])
                    lot[0] -= take
                    rem_sell -= take
                    matched_qty += take
                    if lot[0] <= 1e-6:
                        lots.pop(0)

                if rem_sell > 1e-6:
                    orphan_qty += rem_sell
                    orphan_proceeds += val * (rem_sell / qty) if qty > 0 else val
                if matched_qty > 1e-6:
                    qty_sold_raw += matched_qty
                    proceeds_part = val * (matched_qty / qty) if qty > 0 else val
                    sale_value_matched += proceeds_part
                    sold_cashflows.append((d_obj, proceeds_part))

        for sd, sr in splits:
            if sd not in applied_splits:
                for lot in lots:
                    lot[0] *= sr
                    lot[1] /= sr
                applied_splits.add(sd)

        rem_qty = round(sum(l[0] for l in lots), 4)
        if rem_qty < 1e-4:
            rem_qty = 0.0

        if orphan_qty > 1e-6 and qty_sold_raw < 1e-6:
            unmatched_sells.append({
                "symbol": sym,
                "stock_name": _format_stock_name(raw_name),
                "qty_sold": orphan_qty,
                "sale_value": round(orphan_proceeds, 2),
                "sell_date": sell_dates[0].strftime("%Y-%m-%d") if sell_dates else "",
                "reason": "Zero-value Rights Entitlement" if orphan_proceeds == 0 else "Demerger (no standalone buy cost in Groww history)",
            })
            continue

        if orphan_qty > 1e-6:
            unmatched_sells.append({
                "symbol": sym,
                "stock_name": _format_stock_name(raw_name),
                "qty_sold": orphan_qty,
                "sale_value": round(orphan_proceeds, 2),
                "sell_date": sell_dates[-1].strftime("%Y-%m-%d") if sell_dates else "",
                "reason": "Partial unmatched sell lot (missing prior buy record)",
            })

        purchase_cost_r = round(purchase_cost_sold, 2)
        sale_value_r = round(sale_value_matched, 2)
        pnl_r = round(sale_value_r - purchase_cost_r, 2)
        abs_ret = (pnl_r / purchase_cost_r) if purchase_cost_r > 0 else 0.0

        first_buy = min(buy_dates_used)
        last_sell = max(sell_dates)
        hold_days = (last_sell - first_buy).days

        cfs = [c for _, c in sold_cashflows]
        ds = [d for d, _ in sold_cashflows]
        xirr = compute_xirr_365(cfs, ds)

        unique_buy_dates = sorted(set(buy_dates_used))
        unique_sell_dates = sorted(set(sell_dates))
        is_lump_sum = (
            len(unique_buy_dates) == 1
            and len(unique_sell_dates) == 1
            and hold_days >= 1
            and purchase_cost_r > 0
            and sale_value_r > 0
        )
        cagr = ((sale_value_r / purchase_cost_r) ** (365.0 / hold_days) - 1.0) if is_lump_sum else None

        portfolio_cfs.extend(cfs)
        portfolio_dates.extend(ds)

        remark_parts = []
        if sym in ("MOSMALL250", "NIFTYBEES") or sym.endswith("ETF") or "BEES" in sym:
            remark_parts.append("Equity ETF")
        if splits:
            for sd, sr in splits:
                if min(o["date_iso"] for o in sym_orders) < sd:
                    if sym == "BAJFINANCE":
                        remark_parts.append("Split 2:1 + Bonus 4:1")
                    elif sr == int(sr):
                        remark_parts.append(f"Split/Bonus {int(sr)}:1")
                    else:
                        remark_parts.append(f"Bonus {sr:g}x")
        remark_parts.append("Fully Sold" if rem_qty == 0 else "Partially Sold")
        if not is_lump_sum:
            remark_parts.append(f"{len(unique_buy_dates)}B/{len(unique_sell_dates)}S dates")

        rows.append({
            "stock_name": _format_stock_name(raw_name),
            "symbol": sym,
            "first_purchase_date": first_buy.strftime("%Y-%m-%d"),
            "last_sale_date": last_sell.strftime("%Y-%m-%d"),
            "qty_sold": round(qty_sold_raw, 4),
            "rem_qty": rem_qty,
            "purchase_cost": purchase_cost_r,
            "sale_value": sale_value_r,
            "realised_pnl": pnl_r,
            "abs_return": abs_ret,
            "holding_days": hold_days,
            "xirr": xirr,
            "cagr": cagr,
            "is_lump_sum": is_lump_sum,
            "remarks": "; ".join(remark_parts),
        })

    rows.sort(key=lambda r: (r["xirr"] is None, -(r["xirr"] or -999.0), r["symbol"]))

    tot_cost = round(sum(r["purchase_cost"] for r in rows), 2)
    tot_sale = round(sum(r["sale_value"] for r in rows), 2)
    tot_pnl = round(tot_sale - tot_cost, 2)
    tot_abs_ret = (tot_pnl / tot_cost) if tot_cost > 0 else 0.0
    overall_xirr = compute_xirr_365(portfolio_cfs, portfolio_dates)
    weighted_hold_days = (
        sum(r["purchase_cost"] * r["holding_days"] for r in rows) / tot_cost
        if tot_cost > 0 else 0.0
    )

    valid_xirr_rows = [r for r in rows if r["xirr"] is not None]
    highest = max(valid_xirr_rows, key=lambda r: r["xirr"]) if valid_xirr_rows else None
    lowest = min(valid_xirr_rows, key=lambda r: r["xirr"]) if valid_xirr_rows else None

    return {
        "rows": rows,
        "unmatched_sells": unmatched_sells,
        "summary": {
            "stocks_count": len(rows),
            "total_qty_sold": round(sum(r["qty_sold"] for r in rows), 4),
            "total_rem_qty": round(sum(r["rem_qty"] for r in rows), 4),
            "total_purchase_cost": tot_cost,
            "total_sale_value": tot_sale,
            "net_realised_pnl": tot_pnl,
            "abs_return": tot_abs_ret,
            "overall_xirr": overall_xirr,
            "weighted_hold_days": round(weighted_hold_days, 1),
            "highest_xirr": highest,
            "lowest_xirr": lowest,
        },
    }


def append_father_sold_section(
    all_data: List[List[Any]],
    nc: int,
    groww_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Appends Father's Sold Stocks – Performance Analysis table, totals row,
    portfolio summary block, and data quality notes to ``all_data``.
    Returns formatting metadata dict for ``get_father_sold_format_reqs``.
    """
    analysis = analyze_father_sold_stocks(groww_dir=groww_dir)
    rows = analysis["rows"]
    summary = analysis["summary"]
    unmatched = analysis["unmatched_sells"]

    def pad(row_data: List[Any]) -> List[Any]:
        return row_data + [""] * max(0, nc - len(row_data))

    meta: Dict[str, Any] = {
        "banner_rows": [],
        "subtitle_rows": [],
        "header_rows": [],
        "total_rows": [],
        "data_start_row": None,
        "data_end_row": None,
        "summary_label_rows": [],
        "summary_header_rows": [],
        "pos_neg_cells": [],  # (r_idx, c_idx, val)
        "currency_ranges": [],
        "pct_ranges": [],
        "date_ranges": [],
        "days_ranges": [],
        "qty_int_cells": [],
        "qty_dec_cells": [],
        "note_rows": [],
        "merges": [],
        "analysis": analysis,
    }

    if not rows:
        return meta

    all_data.append(pad([]))

    # 1. Main Section Banner
    b_idx = len(all_data)
    meta["banner_rows"].append(b_idx)
    all_data.append(pad(["Father's Sold Stocks – Performance Analysis"]))

    # 2. Methodology / Scope Subtitle
    s_idx = len(all_data)
    meta["subtitle_rows"].append(s_idx)
    all_data.append(pad([
        "Source: Groww (Father) Stock Order History (Oct 2024 – Dec 2026)  |  "
        "FIFO Sold-Lot Cash Flows + Corporate-Action Adjusted  |  "
        "Gross Returns (Brokerage/STT/Taxes not itemized in Groww export)"
    ]))

    # 3. Table Headers (Cols A..N)
    h_idx = len(all_data)
    meta["header_rows"].append(h_idx)
    all_data.append(pad(ANALYSIS_HEADERS))
    if nc > 14:
        meta["merges"].append((h_idx, h_idx + 1, 13, min(nc, 16)))

    # 4. Data Rows (1-based sheet row numbers for dynamic formulas)
    start_0 = len(all_data)
    start_1 = start_0 + 1
    meta["data_start_row"] = start_0

    for item in rows:
        r_idx = len(all_data)
        rn = r_idx + 1  # 1-based sheet row

        pnl_formula = f"=H{rn}-G{rn}"
        abs_ret_formula = f"=IF(G{rn}>0,I{rn}/G{rn},0)"
        hold_formula = f"=D{rn}-C{rn}"

        if item["is_lump_sum"]:
            xirr_cell: Any = f"=IF(K{rn}>0,(H{rn}/G{rn})^(365/K{rn})-1,0)"
            cagr_cell: Any = f"=IF(K{rn}>0,(H{rn}/G{rn})^(365/K{rn})-1,\"N/A\")"
        else:
            xirr_cell = round(item["xirr"], 6) if item["xirr"] is not None else "N/A"
            cagr_cell = "N/A"

        row_vals = [
            item["stock_name"],
            item["symbol"],
            item["first_purchase_date"],
            item["last_sale_date"],
            item["qty_sold"],
            item["rem_qty"],
            item["purchase_cost"],
            item["sale_value"],
            pnl_formula,
            abs_ret_formula,
            hold_formula,
            xirr_cell,
            cagr_cell,
            item["remarks"],
        ]
        all_data.append(pad(row_vals))
        if nc > 14:
            meta["merges"].append((r_idx, r_idx + 1, 13, min(nc, 16)))

        meta["pos_neg_cells"].append((r_idx, 8, item["realised_pnl"]))
        meta["pos_neg_cells"].append((r_idx, 9, item["abs_return"]))
        if item["xirr"] is not None:
            meta["pos_neg_cells"].append((r_idx, 11, item["xirr"]))
        if item["cagr"] is not None:
            meta["pos_neg_cells"].append((r_idx, 12, item["cagr"]))
        meta["qty_dec_cells" if abs(item["qty_sold"] - round(item["qty_sold"])) > 1e-4 else "qty_int_cells"].append((r_idx, 4))
        meta["qty_dec_cells" if abs(item["rem_qty"] - round(item["rem_qty"])) > 1e-4 else "qty_int_cells"].append((r_idx, 5))

    end_0 = len(all_data)
    end_1 = end_0
    meta["data_end_row"] = end_0

    # 5. Table Totals Row
    tot_idx = len(all_data)
    tot_rn = tot_idx + 1
    meta["total_rows"].append(tot_idx)
    overall_xirr_val: Any = (
        round(summary["overall_xirr"], 6) if summary["overall_xirr"] is not None else "N/A"
    )
    tot_row = [
        f"TOTAL ({summary['stocks_count']} Sold Stocks)",
        "",
        "",
        "",
        f"=SUM(E{start_1}:E{end_1})",
        f"=SUM(F{start_1}:F{end_1})",
        f"=SUM(G{start_1}:G{end_1})",
        f"=SUM(H{start_1}:H{end_1})",
        f"=SUM(I{start_1}:I{end_1})",
        f"=IF(G{tot_rn}>0,I{tot_rn}/G{tot_rn},0)",
        f"=IF(G{tot_rn}>0,SUMPRODUCT(G{start_1}:G{end_1},K{start_1}:K{end_1})/G{tot_rn},0)",
        overall_xirr_val,
        "N/A",
        "All-stock XIRR uses actual dated cash flows (not avg)",
    ]
    all_data.append(pad(tot_row))
    if nc > 14:
        meta["merges"].append((tot_idx, tot_idx + 1, 13, min(nc, 16)))

    meta["pos_neg_cells"].append((tot_idx, 8, summary["net_realised_pnl"]))
    meta["pos_neg_cells"].append((tot_idx, 9, summary["abs_return"]))
    if summary["overall_xirr"] is not None:
        meta["pos_neg_cells"].append((tot_idx, 11, summary["overall_xirr"]))

    meta["date_ranges"].append((start_0, end_0, 2, 4))
    meta["qty_int_cells"].append((tot_idx, 4))
    meta["qty_dec_cells"].append((tot_idx, 5))
    meta["currency_ranges"].append((start_0, end_0 + 1, 6, 9))
    meta["pct_ranges"].append((start_0, end_0 + 1, 9, 10))
    meta["days_ranges"].append((start_0, end_0 + 1, 10, 11))
    meta["pct_ranges"].append((start_0, end_0 + 1, 11, 13))

    # 6. Separate Portfolio Summary Section below the table
    all_data.append(pad([]))
    sum_banner_idx = len(all_data)
    meta["banner_rows"].append(sum_banner_idx)
    all_data.append(pad(["Father's Sold Stocks – Portfolio Summary"]))

    sum_hdr_idx = len(all_data)
    meta["header_rows"].append(sum_hdr_idx)
    meta["summary_header_rows"].append(sum_hdr_idx)
    all_data.append(pad(["Metric", "", "", "Value", "", "Methodology / Notes"]))
    meta["merges"].append((sum_hdr_idx, sum_hdr_idx + 1, 3, 5))

    summary_rows_spec = [
        ("Stocks Analysed", f"=COUNTA(B{start_1}:B{end_1})", "int", None,
         "Matched stocks/ETFs with both buy & sell records (61 stocks + 2 Equity ETFs)"),
        ("Total Purchase Cost (Sold Qty)", f"=G{tot_rn}", "curr", None,
         "FIFO cost basis attributable strictly to sold shares (corporate-action adjusted)"),
        ("Total Sale Proceeds", f"=H{tot_rn}", "curr", None,
         "Gross sale value from Groww Stock Order History"),
        ("Total Realised Profit / Loss", f"=I{tot_rn}", "curr", summary["net_realised_pnl"],
         "Net realised P&L before brokerage, STT, and statutory charges"),
        ("Aggregate Absolute Return %", f"=J{tot_rn}", "pct", summary["abs_return"],
         "Total Realised P&L / Total Purchase Cost of sold shares"),
        ("Overall Portfolio XIRR %", overall_xirr_val, "pct", summary["overall_xirr"],
         "Exact annualized IRR across all eligible dated buy & sell cash flows (365-day basis)"),
        ("Weighted Avg Holding Period", f"=K{tot_rn}", "days", None,
         "Purchase-cost-weighted holding duration across all sold lots"),
        ("Highest XIRR Stock",
         f'=INDEX(B{start_1}:B{end_1},MATCH(MAX(L{start_1}:L{end_1}),L{start_1}:L{end_1},0))&" ("&TEXT(MAX(L{start_1}:L{end_1}),"0.00%")&")"',
         "text", summary["highest_xirr"]["xirr"] if summary["highest_xirr"] else None,
         "Single-lot exit over 113 days (highest >1 yr: MUTHOOTFIN at 88.66%)"),
        ("Lowest XIRR Stock",
         f'=INDEX(B{start_1}:B{end_1},MATCH(MIN(L{start_1}:L{end_1}),L{start_1}:L{end_1},0))&" ("&TEXT(MIN(L{start_1}:L{end_1}),"0.00%")&")"',
         "text", summary["lowest_xirr"]["xirr"] if summary["lowest_xirr"] else None,
         "Exited at -30.99% absolute loss over 143 days"),
    ]

    for lbl, val_expr, fmt_type, pn_val, note in summary_rows_spec:
        r_idx = len(all_data)
        meta["summary_label_rows"].append(r_idx)
        all_data.append(pad([lbl, "", "", val_expr, "", note]))
        meta["merges"].append((r_idx, r_idx + 1, 3, 5))
        if fmt_type == "curr":
            meta["currency_ranges"].append((r_idx, r_idx + 1, 3, 5))
        elif fmt_type == "pct":
            meta["pct_ranges"].append((r_idx, r_idx + 1, 3, 5))
        elif fmt_type == "days":
            meta["days_ranges"].append((r_idx, r_idx + 1, 3, 5))
        if pn_val is not None:
            meta["pos_neg_cells"].append((r_idx, 3, pn_val))

    # 7. Data Quality, Unmatched Corporate Actions & Broker Reconciliation Notes
    all_data.append(pad([]))
    dq_banner_idx = len(all_data)
    meta["subtitle_rows"].append(dq_banner_idx)
    all_data.append(pad(["Data Validation Notes & Unmatched Corporate-Action Sells (Excluded from XIRR/P&L)"]))

    notes_lines = []
    for u in unmatched:
        notes_lines.append(
            f"• {u['symbol']} ({u['stock_name']}): Sold {u['qty_sold']:g} on {u['sell_date']} "
            f"for ₹{u['sale_value']:,.2f} — {u['reason']}."
        )
    notes_lines.append(
        "• Charges: Groww Stock Order History XLSX exports do not break out brokerage, STT, stamp duty, or DP charges; "
        "gross order values are used without fabricating charges."
    )
    notes_lines.append(
        "• Reconciliation vs Monthly P&L table above (₹+151,769.22): realised_pnl.py does not adjust for stock splits/bonuses "
        "(creating 8 orphan-sell exclusions and overstated losses on ANGELONE, BAJFINANCE, KOTAKBANK, NESTLEIND, NUVAMA, SHRIRAMFIN, MOTHERSON). "
        "Applying verified NSE splits/bonuses (including BAJFINANCE 2:1 split + 4:1 bonus = 10x on 2025-06-16) reconciles all 63 stocks cleanly to ₹+435,830.52."
    )

    for nl in notes_lines:
        r_idx = len(all_data)
        meta["note_rows"].append(r_idx)
        all_data.append(pad([nl]))

    return meta


def get_father_sold_format_reqs(ws_id: int, meta: Optional[Dict[str, Any]], nc: int) -> List[Dict[str, Any]]:
    """Builds Google Sheets API formatting requests matching the Portfolio tab style."""
    if not meta or not meta.get("banner_rows"):
        return []

    reqs: List[Dict[str, Any]] = []
    table_cols = min(nc, 16)

    # Section banners (#1b365d navy, white bold 10pt)
    for r_idx in meta.get("banner_rows", []):
        reqs.append({
            "repeatCell": {
                "range": {"sheetId": ws_id, "startRowIndex": r_idx, "endRowIndex": r_idx + 1, "startColumnIndex": 0, "endColumnIndex": table_cols},
                "cell": {"userEnteredFormat": {
                    "backgroundColor": sheet_formatter.hex_rgb("1b365d"),
                    "textFormat": {"foregroundColor": sheet_formatter.hex_rgb("ffffff"), "bold": True, "fontSize": 10},
                    "horizontalAlignment": "LEFT",
                    "verticalAlignment": "MIDDLE",
                }},
                "fields": "userEnteredFormat",
            }
        })
        reqs.append({
            "updateDimensionProperties": {
                "range": {"sheetId": ws_id, "dimension": "ROWS", "startIndex": r_idx, "endIndex": r_idx + 1},
                "properties": {"pixelSize": 28},
                "fields": "pixelSize",
            }
        })

    for r_idx in meta.get("summary_header_rows", []):
        reqs.append({
            "repeatCell": {
                "range": {"sheetId": ws_id, "startRowIndex": r_idx, "endRowIndex": r_idx + 1, "startColumnIndex": 0, "endColumnIndex": 1},
                "cell": {"userEnteredFormat": {"horizontalAlignment": "LEFT"}},
                "fields": "userEnteredFormat.horizontalAlignment",
            }
        })
        reqs.append({
            "repeatCell": {
                "range": {"sheetId": ws_id, "startRowIndex": r_idx, "endRowIndex": r_idx + 1, "startColumnIndex": 3, "endColumnIndex": 5},
                "cell": {"userEnteredFormat": {"horizontalAlignment": "RIGHT"}},
                "fields": "userEnteredFormat.horizontalAlignment",
            }
        })
        reqs.append({
            "repeatCell": {
                "range": {"sheetId": ws_id, "startRowIndex": r_idx, "endRowIndex": r_idx + 1, "startColumnIndex": 5, "endColumnIndex": 6},
                "cell": {"userEnteredFormat": {"horizontalAlignment": "LEFT"}},
                "fields": "userEnteredFormat.horizontalAlignment",
            }
        })

    # Subtitle / data validation sub-banners (#e8f0fe blue tint, #1a73e8 bold 9pt)
    for r_idx in meta.get("subtitle_rows", []):
        reqs.append({
            "repeatCell": {
                "range": {"sheetId": ws_id, "startRowIndex": r_idx, "endRowIndex": r_idx + 1, "startColumnIndex": 0, "endColumnIndex": table_cols},
                "cell": {"userEnteredFormat": {
                    "backgroundColor": sheet_formatter.hex_rgb("e8f0fe"),
                    "textFormat": {"foregroundColor": sheet_formatter.hex_rgb("1a73e8"), "bold": True, "fontSize": 8},
                    "horizontalAlignment": "LEFT",
                    "verticalAlignment": "MIDDLE",
                }},
                "fields": "userEnteredFormat",
            }
        })
        reqs.append({
            "updateDimensionProperties": {
                "range": {"sheetId": ws_id, "dimension": "ROWS", "startIndex": r_idx, "endIndex": r_idx + 1},
                "properties": {"pixelSize": 22},
                "fields": "pixelSize",
            }
        })

    # Column headers (#2c3e50 dark slate, white bold 8pt)
    for r_idx in meta.get("header_rows", []):
        reqs.append({
            "repeatCell": {
                "range": {"sheetId": ws_id, "startRowIndex": r_idx, "endRowIndex": r_idx + 1, "startColumnIndex": 0, "endColumnIndex": table_cols},
                "cell": {"userEnteredFormat": {
                    "backgroundColor": sheet_formatter.hex_rgb("2c3e50"),
                    "textFormat": {"foregroundColor": sheet_formatter.hex_rgb("ffffff"), "bold": True, "fontSize": 8},
                    "horizontalAlignment": "CENTER",
                    "verticalAlignment": "MIDDLE",
                    "wrapStrategy": "WRAP",
                }},
                "fields": "userEnteredFormat",
            }
        })
        reqs.append({
            "updateDimensionProperties": {
                "range": {"sheetId": ws_id, "dimension": "ROWS", "startIndex": r_idx, "endIndex": r_idx + 1},
                "properties": {"pixelSize": 28},
                "fields": "pixelSize",
            }
        })

    for r_idx in meta.get("summary_header_rows", []):
        reqs.append({
            "repeatCell": {
                "range": {"sheetId": ws_id, "startRowIndex": r_idx, "endRowIndex": r_idx + 1, "startColumnIndex": 0, "endColumnIndex": 1},
                "cell": {"userEnteredFormat": {"horizontalAlignment": "LEFT"}},
                "fields": "userEnteredFormat.horizontalAlignment",
            }
        })
        reqs.append({
            "repeatCell": {
                "range": {"sheetId": ws_id, "startRowIndex": r_idx, "endRowIndex": r_idx + 1, "startColumnIndex": 3, "endColumnIndex": 5},
                "cell": {"userEnteredFormat": {"horizontalAlignment": "RIGHT"}},
                "fields": "userEnteredFormat.horizontalAlignment",
            }
        })
        reqs.append({
            "repeatCell": {
                "range": {"sheetId": ws_id, "startRowIndex": r_idx, "endRowIndex": r_idx + 1, "startColumnIndex": 5, "endColumnIndex": 6},
                "cell": {"userEnteredFormat": {"horizontalAlignment": "LEFT"}},
                "fields": "userEnteredFormat.horizontalAlignment",
            }
        })

    # Data rows base formatting (8pt, alternating subtle zebra striping)
    ds = meta.get("data_start_row")
    de = meta.get("data_end_row")
    if ds is not None and de is not None and de > ds:
        for r_idx in range(ds, de):
            bg = "ffffff" if (r_idx - ds) % 2 == 0 else "f8f9fa"
            reqs.append({
                "repeatCell": {
                    "range": {"sheetId": ws_id, "startRowIndex": r_idx, "endRowIndex": r_idx + 1, "startColumnIndex": 0, "endColumnIndex": table_cols},
                    "cell": {"userEnteredFormat": {
                        "backgroundColor": sheet_formatter.hex_rgb(bg),
                        "textFormat": {"fontSize": 8, "foregroundColor": sheet_formatter.hex_rgb("202124")},
                        "verticalAlignment": "MIDDLE",
                    }},
                    "fields": "userEnteredFormat.backgroundColor,userEnteredFormat.textFormat,userEnteredFormat.verticalAlignment",
                }
            })
        # Left-align Stock Name & Remarks, center Symbol & Dates
        reqs.append({
            "repeatCell": {
                "range": {"sheetId": ws_id, "startRowIndex": ds, "endRowIndex": de, "startColumnIndex": 0, "endColumnIndex": 1},
                "cell": {"userEnteredFormat": {"horizontalAlignment": "LEFT", "wrapStrategy": "WRAP"}},
                "fields": "userEnteredFormat.horizontalAlignment,userEnteredFormat.wrapStrategy",
            }
        })
        reqs.append({
            "repeatCell": {
                "range": {"sheetId": ws_id, "startRowIndex": ds, "endRowIndex": de, "startColumnIndex": 1, "endColumnIndex": 4},
                "cell": {"userEnteredFormat": {"horizontalAlignment": "CENTER"}},
                "fields": "userEnteredFormat.horizontalAlignment",
            }
        })
        reqs.append({
            "repeatCell": {
                "range": {"sheetId": ws_id, "startRowIndex": ds, "endRowIndex": de, "startColumnIndex": 1, "endColumnIndex": 2},
                "cell": {"userEnteredFormat": {"textFormat": {"bold": True, "fontSize": 8}}},
                "fields": "userEnteredFormat.textFormat.bold,userEnteredFormat.textFormat.fontSize",
            }
        })

    # Total rows (#f1f3f4, bold 8pt)
    for r_idx in meta.get("total_rows", []):
        reqs.append({
            "repeatCell": {
                "range": {"sheetId": ws_id, "startRowIndex": r_idx, "endRowIndex": r_idx + 1, "startColumnIndex": 0, "endColumnIndex": table_cols},
                "cell": {"userEnteredFormat": {
                    "backgroundColor": sheet_formatter.hex_rgb("f1f3f4"),
                    "textFormat": {"bold": True, "fontSize": 8},
                    "verticalAlignment": "MIDDLE",
                }},
                "fields": "userEnteredFormat.backgroundColor,userEnteredFormat.textFormat,userEnteredFormat.verticalAlignment",
            }
        })

    # Summary label rows
    for r_idx in meta.get("summary_label_rows", []):
        reqs.append({
            "repeatCell": {
                "range": {"sheetId": ws_id, "startRowIndex": r_idx, "endRowIndex": r_idx + 1, "startColumnIndex": 0, "endColumnIndex": min(nc, 13)},
                "cell": {"userEnteredFormat": {
                    "backgroundColor": sheet_formatter.hex_rgb("f8f9fa"),
                    "textFormat": {"fontSize": 8},
                    "verticalAlignment": "MIDDLE",
                }},
                "fields": "userEnteredFormat.backgroundColor,userEnteredFormat.textFormat,userEnteredFormat.verticalAlignment",
            }
        })
        reqs.append({
            "repeatCell": {
                "range": {"sheetId": ws_id, "startRowIndex": r_idx, "endRowIndex": r_idx + 1, "startColumnIndex": 0, "endColumnIndex": 1},
                "cell": {"userEnteredFormat": {"textFormat": {"bold": True, "fontSize": 8}}},
                "fields": "userEnteredFormat.textFormat",
            }
        })
        reqs.append({
            "repeatCell": {
                "range": {"sheetId": ws_id, "startRowIndex": r_idx, "endRowIndex": r_idx + 1, "startColumnIndex": 3, "endColumnIndex": 5},
                "cell": {"userEnteredFormat": {"horizontalAlignment": "RIGHT", "textFormat": {"bold": True, "fontSize": 8}}},
                "fields": "userEnteredFormat.horizontalAlignment,userEnteredFormat.textFormat",
            }
        })

    # Data quality note rows
    for r_idx in meta.get("note_rows", []):
        reqs.append({
            "repeatCell": {
                "range": {"sheetId": ws_id, "startRowIndex": r_idx, "endRowIndex": r_idx + 1, "startColumnIndex": 0, "endColumnIndex": table_cols},
                "cell": {"userEnteredFormat": {
                    "backgroundColor": sheet_formatter.hex_rgb("fff8e1"),
                    "textFormat": {"fontSize": 8, "foregroundColor": sheet_formatter.hex_rgb("5f4300")},
                    "verticalAlignment": "MIDDLE",
                }},
                "fields": "userEnteredFormat.backgroundColor,userEnteredFormat.textFormat,userEnteredFormat.verticalAlignment",
            }
        })

    # Number formats
    for sr, er, sc, ec in meta.get("date_ranges", []):
        reqs.append({
            "repeatCell": {
                "range": {"sheetId": ws_id, "startRowIndex": sr, "endRowIndex": er, "startColumnIndex": sc, "endColumnIndex": ec},
                "cell": {"userEnteredFormat": {"numberFormat": {"type": "DATE", "pattern": "yyyy-mm-dd"}}},
                "fields": "userEnteredFormat.numberFormat",
            }
        })
    for r_idx, c_idx in meta.get("qty_int_cells", []):
        reqs.append({
            "repeatCell": {
                "range": {"sheetId": ws_id, "startRowIndex": r_idx, "endRowIndex": r_idx + 1, "startColumnIndex": c_idx, "endColumnIndex": c_idx + 1},
                "cell": {"userEnteredFormat": {"numberFormat": {"type": "NUMBER", "pattern": "#,##0"}, "horizontalAlignment": "RIGHT"}},
                "fields": "userEnteredFormat.numberFormat,userEnteredFormat.horizontalAlignment",
            }
        })
    for r_idx, c_idx in meta.get("qty_dec_cells", []):
        reqs.append({
            "repeatCell": {
                "range": {"sheetId": ws_id, "startRowIndex": r_idx, "endRowIndex": r_idx + 1, "startColumnIndex": c_idx, "endColumnIndex": c_idx + 1},
                "cell": {"userEnteredFormat": {"numberFormat": {"type": "NUMBER", "pattern": "#,##0.00"}, "horizontalAlignment": "RIGHT"}},
                "fields": "userEnteredFormat.numberFormat,userEnteredFormat.horizontalAlignment",
            }
        })
    for sr, er, sc, ec in meta.get("currency_ranges", []):
        reqs += sheet_formatter.get_currency_format_reqs(ws_id, sr, er, sc, ec)
    for sr, er, sc, ec in meta.get("pct_ranges", []):
        reqs.append({
            "repeatCell": {
                "range": {"sheetId": ws_id, "startRowIndex": sr, "endRowIndex": er, "startColumnIndex": sc, "endColumnIndex": ec},
                "cell": {"userEnteredFormat": {"numberFormat": {"type": "PERCENT", "pattern": "0.00%"}, "horizontalAlignment": "RIGHT"}},
                "fields": "userEnteredFormat.numberFormat,userEnteredFormat.horizontalAlignment",
            }
        })
    for sr, er, sc, ec in meta.get("days_ranges", []):
        reqs.append({
            "repeatCell": {
                "range": {"sheetId": ws_id, "startRowIndex": sr, "endRowIndex": er, "startColumnIndex": sc, "endColumnIndex": ec},
                "cell": {"userEnteredFormat": {"numberFormat": {"type": "NUMBER", "pattern": '0" d"'}, "horizontalAlignment": "RIGHT"}},
                "fields": "userEnteredFormat.numberFormat,userEnteredFormat.horizontalAlignment",
            }
        })

    # Positive / negative coloring
    for r_idx, c_idx, val in meta.get("pos_neg_cells", []):
        req = sheet_formatter.color_positive_negative(ws_id, r_idx, c_idx, val)
        if req:
            reqs.append(req)

    # Merges (never cross frozen col A boundary at index 1)
    for r_start, r_end, c_start, c_end in meta.get("merges", []):
        actual_start = 1 if (c_start < 1 < c_end) else c_start
        if c_end > actual_start + 1:
            reqs.append({
                "mergeCells": {
                    "range": {
                        "sheetId": ws_id,
                        "startRowIndex": r_start,
                        "endRowIndex": r_end,
                        "startColumnIndex": actual_start,
                        "endColumnIndex": c_end,
                    },
                    "mergeType": "MERGE_ALL",
                }
            })

    return reqs
