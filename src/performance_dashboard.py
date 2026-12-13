"""
Complete Investment Performance Dashboard — Sunai (Zerodha) & Dad (Groww)
==========================================================================

Independently calculates for Sunai (Zerodha) and Dad (Groww):
1. Four cashflow-based equity XIRR metrics (mutually consistent FIFO ledger,
   zero mixing across accounts, zero mutual funds or non-Indian-equity ETFs):
     - Sold Stocks XIRR (preserves existing father_sold_analysis calculation)
     - Open Holdings XIRR (unsold FIFO lots + current market value)
     - Overall Equity XIRR (all matched buys, sells & open market value)
     - Overall Equity XIRR + Dividends (adds gross Ex-Date equity dividends)
2. Indian Market Benchmark Comparisons (exact dated portfolio buy/sell cash flows
   simulated into each benchmark through portfolio valuation date):
     - Nifty 50 (Large-Cap)
     - Nifty Midcap 150 (Mid-Cap)
     - Nifty Smallcap 250 (Small-Cap)
     - Nifty 500 (Broad Market)
   Shows BOTH Direct-Plan Growth Index Fund TRI Proxy (dividend-reinvested via
   mfapi.in, since raw niftyindices.com TRI API is WAF-blocked) AND NSE Price
   Index (yfinance, explicitly labeled Price Index — Ex-Div).
3. Tracked Non-Equity / International ETFs (SILVERBEES, GOLDBEES, MON100):
   Buy & hold return, XIRR, CAGR (where applicable), realised/unrealised P&L,
   dividend/distribution income, domestic/USD benchmark comparison, and explicit
   USD/INR currency & domestic scarcity premium disclosure for MON100.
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
import yfinance as yf

import data_fetcher
import father_sold_analysis as fsa
import mf_history_fetcher

log = logging.getLogger("portfolio")

# Non-Indian-equity / commodity / international ETFs excluded from Indian equity
# XIRRs and Indian equity index benchmark comparisons.
NON_INDIAN_EQUITY_ETFS = {"SILVERBEES", "GOLDBEES", "MON100", "MAHKTECH"}

# Corporate renames (same ISIN across years) applied consistently for open &
# overall equity tracking without altering the preserved Sold Stocks XIRR logic.
WHOLE_PORTFOLIO_ALIASES: Dict[str, str] = {
    "ZOMATO": "ETERNAL",      # INE758T01015
    "TATAMOTORS": "TMPV",     # INE155A01022
    "LTI": "LTM",             # INE214T01019
    "LTIM": "LTM",            # INE214T01019
}

# Corporate mergers across different ISINs with verified NSE swap ratios.
MERGER_CONVERSIONS: List[Tuple[str, str, str, float]] = [
    ("MINDTREE", "LTM", "2022-11-24", 0.73),       # 73 LTI/LTM per 100 MINDTREE
    ("EQUITAS", "EQUITASBNK", "2023-03-02", 2.31), # 231 EQUITASBNK per 100 EQUITAS
]

BENCHMARK_SPECS = [
    {
        "name": "Nifty 50",
        "category": "Large-Cap",
        "tri_scheme": 120716,
        "tri_source": "UTI Nifty 50 Index Dir-Gr (120716)",
        "price_ticker": "^NSEI",
    },
    {
        "name": "Nifty Midcap 150",
        "category": "Mid-Cap",
        "tri_scheme": 147622,
        "tri_source": "MO Nifty Midcap 150 Dir-Gr (147622)",
        "price_ticker": "NIFTYMIDCAP150.NS",
    },
    {
        "name": "Nifty Smallcap 250",
        "category": "Small-Cap",
        "tri_scheme": 147623,
        "tri_source": "MO Nifty Smallcap 250 Dir-Gr (147623)",
        "price_ticker": "NIFTYSMLCAP250.NS",
    },
    {
        "name": "Nifty 500",
        "category": "Broad Market",
        "tri_scheme": 147625,
        "tri_source": "MO Nifty 500 Index Dir-Gr (147625)",
        "price_ticker": "^CRSLDX",
    },
]

TRACKED_ETFS = [
    ("SILVERBEES", "Silver", "COMEX Silver (SI=F INR)", "SI=F", False),
    ("GOLDBEES", "Gold", "COMEX Gold (GC=F INR)", "GC=F", False),
    ("MON100", "NASDAQ 100", "NASDAQ 100 (^NDX INR)", "^NDX", True),
]


def _project_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_sunai_equity_dividends(div_dir: Optional[str] = None) -> Dict[str, Any]:
    """Loads deduplicated Zerodha dividend records for Sunai."""
    d_dir = div_dir or os.path.join(_project_root(), "data", "imports", "Sunai", "Dividend_Zerodha")
    if not os.path.isdir(d_dir):
        return {"records": [], "total_gross": 0.0, "total_net": None, "by_symbol": {}, "min_date": None, "max_date": None, "count": 0}

    csv_files = sorted(glob.glob(os.path.join(d_dir, "*.csv")))
    if not csv_files:
        return {"records": [], "total_gross": 0.0, "total_net": None, "by_symbol": {}, "min_date": None, "max_date": None, "count": 0}

    dfs = []
    for f in csv_files:
        try:
            dfs.append(pd.read_csv(f))
        except Exception as e:
            log.warning(f"[perf_dash] Failed reading dividend CSV {os.path.basename(f)}: {e}")
    if not dfs:
        return {"records": [], "total_gross": 0.0, "total_net": None, "by_symbol": {}, "min_date": None, "max_date": None, "count": 0}

    combined = pd.concat(dfs, ignore_index=True)
    combined.columns = [str(c).strip() for c in combined.columns]
    combined = combined.drop_duplicates()

    records: List[Dict[str, Any]] = []
    by_symbol: Dict[str, float] = defaultdict(float)
    for _, row in combined.iterrows():
        sym = str(row.get("Symbol", "")).strip().upper()
        sym = WHOLE_PORTFOLIO_ALIASES.get(sym, sym)
        try:
            dt = pd.to_datetime(row.get("Ex-date")).date()
            amt = float(row.get("Total dividend") or 0)
        except Exception:
            continue
        if amt <= 0 or not sym:
            continue
        records.append({"symbol": sym, "date": dt, "amount": amt})
        by_symbol[sym] += amt

    dates = [r["date"] for r in records]
    return {
        "records": records,
        "total_gross": round(sum(r["amount"] for r in records), 2),
        "total_net": None,  # Zerodha CSV reports gross Qty * DPS; TDS is not itemized
        "by_symbol": dict(by_symbol),
        "min_date": min(dates) if dates else None,
        "max_date": max(dates) if dates else None,
        "count": len(records),
    }


def load_dad_equity_dividends(div_dir: Optional[str] = None) -> Dict[str, Any]:
    """Loads Groww PDF dividend records for Dad using pypdf."""
    d_dir = div_dir or os.path.join(_project_root(), "data", "imports", "Father", "Dividend_Groww")
    empty = {"records": [], "total_gross": 0.0, "total_net": None, "by_symbol": {}, "min_date": None, "max_date": None, "count": 0}
    if not os.path.isdir(d_dir):
        return empty

    pdf_files = sorted(glob.glob(os.path.join(d_dir, "*.pdf")))
    if not pdf_files:
        return empty

    try:
        from pypdf import PdfReader
    except ImportError:
        log.warning("[perf_dash] pypdf not installed — cannot parse Dad's Groww Dividend PDF")
        return empty

    pat = re.compile(
        r"^(.*?)\s+(INE[A-Z0-9]+|IN[0-9A-Z]+)\s+(\d{2}-\d{2}-\d{4})\s+"
        r"([\d,]+(?:\.\d+)?)\s+Rs\.\s*([\d,]+(?:\.\d+)?)\s+Rs\.\s*([\d,]+(?:\.\d+)?)$"
    )
    records: List[Dict[str, Any]] = []
    by_symbol: Dict[str, float] = defaultdict(float)
    seen = set()

    for f in pdf_files:
        try:
            reader = PdfReader(f)
            for page in reader.pages:
                for line in (page.extract_text() or "").splitlines():
                    m = pat.match(line.strip())
                    if not m:
                        continue
                    comp, isin, ex_d, sh_s, dps_s, amt_s = m.groups()
                    try:
                        dt = datetime.strptime(ex_d, "%d-%m-%Y").date()
                        sh = float(sh_s.replace(",", ""))
                        dps = float(dps_s.replace(",", ""))
                        amt = float(amt_s.replace(",", ""))
                    except ValueError:
                        continue
                    key = (isin, dt, sh, dps, amt)
                    if key in seen or amt <= 0:
                        continue
                    seen.add(key)
                    comp_clean = comp.strip().upper()
                    records.append({"symbol": comp_clean, "isin": isin, "date": dt, "amount": amt})
                    by_symbol[comp_clean] += amt
        except Exception as e:
            log.warning(f"[perf_dash] Failed parsing Dad Dividend PDF {os.path.basename(f)}: {e}")

    dates = [r["date"] for r in records]
    return {
        "records": records,
        "total_gross": round(sum(r["amount"] for r in records), 2),
        # Groww PDF footnote states amounts are pre-TDS even though column header says 'Net Dividend Amount'
        "total_net": None,
        "by_symbol": dict(by_symbol),
        "min_date": min(dates) if dates else None,
        "max_date": max(dates) if dates else None,
        "count": len(records),
    }


def _build_equity_ledger(
    orders: List[Dict[str, Any]],
    *,
    exclude_symbols: set,
) -> Dict[str, Any]:
    """
    Replays FIFO transactions for Indian equities (applying same-ISIN renames,
    verified splits/bonuses, and merger conversions) to partition lots cleanly
    into matched sold cash flows and currently open lots with zero double-counting.
    """
    norm_orders: List[Dict[str, Any]] = []
    for o in orders:
        sym = WHOLE_PORTFOLIO_ALIASES.get(o["symbol"], o["symbol"])
        if sym in exclude_symbols:
            continue
        o2 = dict(o)
        o2["symbol"] = sym
        norm_orders.append(o2)

    by_sym: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for o in norm_orders:
        by_sym[o["symbol"]].append(o)

    old_to_merger = {m[0]: m for m in MERGER_CONVERSIONS}
    merger_transfers: Dict[str, List[Dict[str, Any]]] = defaultdict(list)

    # Process merger source symbols (MINDTREE, EQUITAS) before targets (LTM, EQUITASBNK)
    sym_order = sorted(by_sym.keys(), key=lambda s: (0 if s in old_to_merger else 1, s))

    lots_by_sym: Dict[str, List[List[Any]]] = {}
    sold_cfs: List[Tuple[date, float]] = []
    matched_buy_dates: List[date] = []
    orphan_sells: List[Dict[str, Any]] = []

    for sym in sym_order:
        txs = sorted(by_sym[sym], key=lambda o: (o["dt"], 0 if o["action"] == "BUY" else 1, o["order_id"]))
        splits = fsa._get_splits(sym)
        applied_splits = set()
        lots: List[List[Any]] = []

        events: List[Tuple[date, int, Dict[str, Any]]] = [
            (t["date"], 0 if t["action"] == "BUY" else 1, t) for t in txs
        ]
        if sym in merger_transfers:
            for mlot in merger_transfers[sym]:
                events.append((mlot["eff_date"], 0, mlot))
        events.sort(key=lambda x: (x[0], x[1]))

        for _, _, ev in events:
            if ev.get("is_merger_in"):
                lots.append([ev["qty"], ev["cost_per_share"], ev["orig_buy_date"]])
                continue

            d_iso = ev["date_iso"]
            for sd, sr in splits:
                if sd <= d_iso and sd not in applied_splits:
                    for lot in lots:
                        lot[0] *= sr
                        lot[1] /= sr
                    applied_splits.add(sd)

            if ev["action"] == "BUY":
                if ev["qty"] > 0:
                    lots.append([ev["qty"], ev["value"] / ev["qty"], ev["date"]])
            else:
                rem = ev["qty"]
                while rem > 1e-6 and lots:
                    lot = lots[0]
                    take = min(rem, lot[0])
                    cost_part = take * lot[1]
                    proc_part = ev["value"] * (take / ev["qty"]) if ev["qty"] > 0 else ev["value"]
                    sold_cfs.append((lot[2], -cost_part))
                    sold_cfs.append((ev["date"], proc_part))
                    matched_buy_dates.append(lot[2])
                    lot[0] -= take
                    rem -= take
                    if lot[0] <= 1e-6:
                        lots.pop(0)
                if rem > 1e-6:
                    orphan_sells.append({
                        "symbol": sym,
                        "date": ev["date"],
                        "qty": rem,
                        "proceeds": ev["value"] * (rem / ev["qty"]) if ev["qty"] > 0 else ev["value"],
                    })

        for sd, sr in splits:
            if sd not in applied_splits:
                for lot in lots:
                    lot[0] *= sr
                    lot[1] /= sr
                applied_splits.add(sd)

        if sym in old_to_merger and lots:
            _, target_sym, eff_str, ratio = old_to_merger[sym]
            eff_d = datetime.strptime(eff_str, "%Y-%m-%d").date()
            tot_old_q = sum(l[0] for l in lots)
            tot_new_raw = tot_old_q * ratio
            frac = tot_new_raw - int(tot_new_raw)
            adj_factor = (
                int(tot_new_raw) / tot_new_raw
                if (sym == "EQUITAS" and abs(frac - 0.4) < 0.05)
                else 1.0
            )
            for lq, lcp, ldt in lots:
                new_q = lq * ratio * adj_factor
                new_cp = (lq * lcp) / new_q
                merger_transfers[target_sym].append({
                    "is_merger_in": True,
                    "eff_date": eff_d,
                    "qty": new_q,
                    "cost_per_share": new_cp,
                    "orig_buy_date": ldt,
                })
            lots_by_sym[sym] = []
        else:
            lots_by_sym[sym] = lots

    open_holdings: Dict[str, Dict[str, float]] = {}
    open_lots: List[Tuple[str, date, float]] = []
    for sym, lots in lots_by_sym.items():
        rem_q = sum(l[0] for l in lots)
        if rem_q > 1e-4:
            open_cost = sum(l[0] * l[1] for l in lots)
            open_holdings[sym] = {"qty": round(rem_q, 4), "cost": round(open_cost, 2)}
            for lq, lcp, ldt in lots:
                open_lots.append((sym, ldt, lq * lcp))

    all_dates = [o["date"] for o in norm_orders]
    return {
        "sold_cfs": sold_cfs,
        "open_holdings": open_holdings,
        "open_lots": open_lots,
        "orphan_sells": orphan_sells,
        "start_date": min(all_dates) if all_dates else None,
        "last_trade_date": max(all_dates) if all_dates else None,
    }


def _series_from_mfapi(scheme_code: int) -> pd.Series:
    raw = mf_history_fetcher.fetch_historical_nav(scheme_code)
    items: Dict[date, float] = {}
    for row in raw or []:
        try:
            d = datetime.strptime(row["date"], "%d-%m-%Y").date()
            val = float(row["nav"])
            if val > 0:
                items[d] = val
        except Exception:
            continue
    if not items:
        return pd.Series(dtype=float)
    return pd.Series(items).sort_index()


def _series_from_yf_dict(tickers: List[str], start_iso: str = "2021-11-01") -> Dict[str, pd.Series]:
    out: Dict[str, pd.Series] = {}
    if not tickers:
        return out
    try:
        raw = yf.download(tickers, start=start_iso, progress=False, auto_adjust=False, group_by="ticker")
    except Exception as e:
        log.warning(f"[perf_dash] yfinance batch download failed: {e}")
        return out

    if raw is None or raw.empty:
        return out

    single = len(tickers) == 1
    for t in tickers:
        try:
            df_t = raw if single else raw[t]
            if df_t is None or df_t.empty or "Close" not in df_t.columns:
                continue
            s = df_t["Close"]
            if hasattr(s, "columns"):
                s = s.iloc[:, 0]
            s = s.dropna()
            if s.empty:
                continue
            s.index = [idx.date() if hasattr(idx, "date") else idx for idx in s.index]
            out[t] = s.sort_index()
        except Exception:
            continue
    return out


def _lookup_on_or_before(series: Optional[pd.Series], target_d: date) -> Optional[float]:
    if series is None or series.empty:
        return None
    sub = series.loc[:target_d]
    if sub.empty:
        return float(series.iloc[0])
    return float(sub.iloc[-1])


def fetch_market_reference_data(start_iso: str = "2021-11-01") -> Dict[str, Any]:
    """Fetches TRI proxy NAVs (mfapi.in), NSE Price Indices, commodity/FX/NDX series once."""
    yf_tickers = [b["price_ticker"] for b in BENCHMARK_SPECS] + [
        "USDINR=X", "GC=F", "SI=F", "^NDX", "SILVERBEES.NS", "GOLDBEES.NS", "MON100.NS",
    ]
    yf_map = _series_from_yf_dict(yf_tickers, start_iso=start_iso)

    tri_map: Dict[str, pd.Series] = {}
    for b in BENCHMARK_SPECS:
        tri_map[b["name"]] = _series_from_mfapi(b["tri_scheme"])

    fx = yf_map.get("USDINR=X")
    all_idx = sorted(
        set(fx.index if fx is not None else [])
        | set(yf_map.get("GC=F", pd.Series(dtype=float)).index)
        | set(yf_map.get("SI=F", pd.Series(dtype=float)).index)
        | set(yf_map.get("^NDX", pd.Series(dtype=float)).index)
    )
    derived: Dict[str, pd.Series] = {}
    if fx is not None and not fx.empty and all_idx:
        fx_al = fx.reindex(all_idx).ffill().bfill()
        derived["FX"] = fx_al
        for key, tk in [("GC=F", "GC=F"), ("SI=F", "SI=F"), ("^NDX", "^NDX")]:
            s = yf_map.get(tk)
            if s is not None and not s.empty:
                derived[key] = (s.reindex(all_idx).ffill() * fx_al).dropna()

    # Determine latest equity market close date (prefer ^NSEI, fallback today)
    nsei = yf_map.get("^NSEI")
    val_date = nsei.index[-1] if nsei is not None and not nsei.empty else date.today()
    return {
        "yf": yf_map,
        "tri": tri_map,
        "derived_inr": derived,
        "valuation_date": val_date,
    }


def _simulate_benchmark_xirr(
    series: Optional[pd.Series],
    ext_cfs: List[Tuple[date, float]],
    val_date: date,
) -> Optional[float]:
    """
    Simulates investing each dated portfolio external cash flow into the benchmark
    on that exact date (buy = add units, sell = withdraw units) and valuing the
    remaining benchmark units on ``val_date``.
    """
    if series is None or series.empty or not ext_cfs:
        return None

    cf_by_d: Dict[date, float] = defaultdict(float)
    for d, v in ext_cfs:
        cf_by_d[d] += v

    units = 0.0
    sim_dates: List[date] = []
    sim_vals: List[float] = []
    for d in sorted(cf_by_d):
        v = cf_by_d[d]
        px = _lookup_on_or_before(series, d)
        if not px or px <= 0:
            return None
        units += (-v) / px
        sim_dates.append(d)
        sim_vals.append(v)

    end_px = _lookup_on_or_before(series, val_date)
    if not end_px or end_px <= 0 or units <= 0:
        return None
    sim_dates.append(val_date)
    sim_vals.append(units * end_px)
    return fsa.compute_xirr_365(sim_vals, sim_dates)


def _compute_etf_section(
    orders: List[Dict[str, Any]],
    div_by_symbol: Dict[str, float],
    div_records: List[Dict[str, Any]],
    prices: Dict[str, Optional[float]],
    ref_data: Dict[str, Any],
    val_date: date,
) -> List[Dict[str, Any]]:
    """Computes independent ETF performance rows for SILVERBEES, GOLDBEES, MON100."""
    yf_map = ref_data.get("yf", {})
    derived_inr = ref_data.get("derived_inr", {})
    fx_ser = derived_inr.get("FX")
    rows: List[Dict[str, Any]] = []

    for sym, exposure, bench_label, bench_tk, has_usd_fx in TRACKED_ETFS:
        txs = sorted(
            [o for o in orders if o["symbol"] == sym],
            key=lambda o: (o["dt"], 0 if o["action"] == "BUY" else 1, o["order_id"]),
        )
        if not txs:
            rows.append({
                "symbol": sym,
                "exposure": exposure,
                "held": False,
                "qty": 0.0,
                "invested": 0.0,
                "current_value": 0.0,
                "realised_pnl": 0.0,
                "unrealised_pnl": 0.0,
                "div_income": 0.0,
                "buy_hold_pct": None,
                "xirr": None,
                "cagr": None,
                "bench_label": bench_label,
                "bench_xirr": None,
                "diff_pts": None,
                "notes": "Not Held (0 transactions in account history)",
            })
            continue

        lots: List[List[Any]] = []
        ext_cfs: List[Tuple[date, float]] = []
        realised_pnl = 0.0
        total_buy_capital = 0.0
        total_sell_proceeds = 0.0
        buy_dates_set = set()
        sell_dates_set = set()

        for o in txs:
            if o["action"] == "BUY" and o["qty"] > 0:
                lots.append([o["qty"], o["value"] / o["qty"], o["date"]])
                ext_cfs.append((o["date"], -o["value"]))
                total_buy_capital += o["value"]
                buy_dates_set.add(o["date"])
            elif o["action"] == "SELL" and o["qty"] > 0:
                rem = o["qty"]
                sell_dates_set.add(o["date"])
                matched_proc = 0.0
                matched_cost = 0.0
                while rem > 1e-6 and lots:
                    take = min(rem, lots[0][0])
                    c_part = take * lots[0][1]
                    p_part = o["value"] * (take / o["qty"])
                    matched_cost += c_part
                    matched_proc += p_part
                    lots[0][0] -= take
                    rem -= take
                    if lots[0][0] <= 1e-6:
                        lots.pop(0)
                if matched_proc > 0 or matched_cost > 0:
                    realised_pnl += (matched_proc - matched_cost)
                    total_sell_proceeds += matched_proc
                    ext_cfs.append((o["date"], matched_proc))

        qty = round(sum(l[0] for l in lots), 4)
        open_cost = round(sum(l[0] * l[1] for l in lots), 2)
        cmp = prices.get(sym)
        if not cmp or cmp <= 0:
            etf_s = yf_map.get(f"{sym}.NS")
            cmp = _lookup_on_or_before(etf_s, val_date)
        cur_val = round(qty * cmp, 2) if (cmp and qty > 0) else 0.0
        unrealised_pnl = round(cur_val - open_cost, 2) if qty > 0 else 0.0
        div_inc = round(sum(r["amount"] for r in div_records if r["symbol"] == sym), 2)
        if div_inc == 0.0:
            div_inc = round(float(div_by_symbol.get(sym, 0.0)), 2)

        buy_hold_pct = (
            ((realised_pnl + unrealised_pnl + div_inc) / total_buy_capital)
            if total_buy_capital > 0 else None
        )

        # XIRR (all cashflows + dividends if any + current terminal value)
        all_cf_map: Dict[date, float] = defaultdict(float)
        for d, v in ext_cfs:
            all_cf_map[d] += v
        for r in div_records:
            if r["symbol"] == sym:
                all_cf_map[r["date"]] += r["amount"]
        if cur_val > 0:
            all_cf_map[val_date] += cur_val
        xirr_dates = sorted(all_cf_map)
        xirr_vals = [all_cf_map[d] for d in xirr_dates]
        etf_xirr = fsa.compute_xirr_365(xirr_vals, xirr_dates)

        # CAGR strictly for single-buy lump-sum positions
        first_buy = min(buy_dates_set)
        hold_days = (val_date - first_buy).days if qty > 0 else ((max(sell_dates_set) - first_buy).days if sell_dates_set else 0)
        is_lump = (len(buy_dates_set) == 1 and len(sell_dates_set) <= 1 and hold_days >= 1 and total_buy_capital > 0 and (cur_val + total_sell_proceeds) > 0)
        cagr = (((cur_val + total_sell_proceeds) / total_buy_capital) ** (365.0 / hold_days) - 1.0) if is_lump else None

        bench_inr_ser = derived_inr.get(bench_tk)
        bench_xirr = _simulate_benchmark_xirr(bench_inr_ser, ext_cfs, val_date)
        diff_pts = (etf_xirr - bench_xirr) if (etf_xirr is not None and bench_xirr is not None) else None

        notes_parts = [f"Held {qty:g} u ({first_buy.strftime('%Y-%m-%d')}..{val_date.strftime('%Y-%m-%d')})"]
        if has_usd_fx:
            usd_ser = yf_map.get(bench_tk)
            if usd_ser is not None and fx_ser is not None:
                usd_cfs: List[Tuple[date, float]] = []
                for d, v in ext_cfs:
                    fx_d = _lookup_on_or_before(fx_ser, d)
                    if fx_d and fx_d > 0:
                        usd_cfs.append((d, v / fx_d))
                usd_xirr = _simulate_benchmark_xirr(usd_ser, usd_cfs, val_date)
                fx_s = _lookup_on_or_before(fx_ser, first_buy)
                fx_e = _lookup_on_or_before(fx_ser, val_date)
                if usd_xirr is not None and bench_xirr is not None and fx_s and fx_e:
                    fx_pw = bench_xirr - usd_xirr
                    notes_parts.append(
                        f"^NDX USD XIRR {usd_xirr*100:.2f}% | USD/INR {fx_s:.2f}->{fx_e:.2f} "
                        f"({fx_pw*100:+.2f}% p.a. FX tailwind) -> ^NDX INR {bench_xirr*100:.2f}%; "
                        "excess reflects NSE domestic scarcity premium over iNAV"
                    )
        elif diff_pts is not None:
            notes_parts.append(
                f"vs {bench_label} ({bench_xirr*100:.2f}% XIRR); spread reflects customs duty/GST/MCX-spot basis"
            )

        rows.append({
            "symbol": sym,
            "exposure": exposure,
            "held": True,
            "qty": qty,
            "invested": open_cost if qty > 0 else round(total_buy_capital, 2),
            "current_value": cur_val,
            "realised_pnl": round(realised_pnl, 2),
            "unrealised_pnl": unrealised_pnl,
            "div_income": div_inc,
            "buy_hold_pct": buy_hold_pct,
            "xirr": etf_xirr,
            "cagr": cagr,
            "bench_label": bench_label,
            "bench_xirr": bench_xirr,
            "diff_pts": diff_pts,
            "notes": "; ".join(notes_parts),
        })

    return rows


def _analyze_account_performance(
    *,
    account_label: str,
    orders: List[Dict[str, Any]],
    sold_analysis: Dict[str, Any],
    div_data: Dict[str, Any],
    prices: Dict[str, Optional[float]],
    ref_data: Dict[str, Any],
    val_date: date,
    history_notes: List[str],
) -> Dict[str, Any]:
    """Computes complete independent metrics for one account (Sunai OR Dad)."""
    ledger = _build_equity_ledger(orders, exclude_symbols=NON_INDIAN_EQUITY_ETFS)
    open_holdings = ledger["open_holdings"]
    open_lots = ledger["open_lots"]
    sold_cfs = ledger["sold_cfs"]

    # Map prices cleanly; fallback to downloaded yfinance closes if needed
    yf_map = ref_data.get("yf", {})
    open_cost = round(sum(v["cost"] for v in open_holdings.values()), 2)
    open_val = 0.0
    missing_open_syms = []
    for sym, h in open_holdings.items():
        cmp = prices.get(sym)
        if not cmp or cmp <= 0:
            s = yf_map.get(f"{sym}.NS")
            cmp = _lookup_on_or_before(s, val_date)
        if cmp and cmp > 0:
            open_val += h["qty"] * cmp
        else:
            missing_open_syms.append(sym)
    open_val = round(open_val, 2)

    # 1. Sold Stocks XIRR (preserved)
    sold_summary = sold_analysis["summary"]
    sold_xirr = sold_summary["overall_xirr"]

    # 2. Open Holdings XIRR
    open_cf_map: Dict[date, float] = defaultdict(float)
    for _, ldt, lcost in open_lots:
        open_cf_map[ldt] -= lcost
    if open_val > 0:
        open_cf_map[val_date] += open_val
    open_xirr = fsa.compute_xirr_365(
        [open_cf_map[d] for d in sorted(open_cf_map)],
        sorted(open_cf_map),
    )

    # 3. Overall Equity XIRR (external buys/sells + terminal open value, zero double-count)
    ext_equity_cfs: List[Tuple[date, float]] = list(sold_cfs) + [
        (ldt, -lcost) for _, ldt, lcost in open_lots
    ]
    all_cf_map: Dict[date, float] = defaultdict(float)
    for d, v in ext_equity_cfs:
        all_cf_map[d] += v
    if open_val > 0:
        all_cf_map[val_date] += open_val
    overall_dates = sorted(all_cf_map)
    overall_vals = [all_cf_map[d] for d in overall_dates]
    overall_xirr = fsa.compute_xirr_365(overall_vals, overall_dates)

    # 4. Overall Equity XIRR + Dividends (Ex-Date receipts, gross before TDS)
    eq_div_records = [
        r for r in div_data.get("records", [])
        if r["symbol"] not in NON_INDIAN_EQUITY_ETFS
    ]
    total_eq_div = round(sum(r["amount"] for r in eq_div_records), 2)
    div_cf_map: Dict[date, float] = defaultdict(float, all_cf_map)
    for r in eq_div_records:
        div_cf_map[r["date"]] += r["amount"]
    div_dates = sorted(div_cf_map)
    div_vals = [div_cf_map[d] for d in div_dates]
    overall_div_xirr = fsa.compute_xirr_365(div_vals, div_dates)

    # Overall P&L breakdown (pure capital accounting)
    sold_pnl = round(sold_summary["net_realised_pnl"], 2)
    open_pnl = round(open_val - open_cost, 2)
    total_eq_pnl = round(sold_pnl + open_pnl, 2)
    total_eq_pnl_div = round(total_eq_pnl + total_eq_div, 2)

    # Market Benchmark Comparisons using identical external cash flows ext_equity_cfs
    benchmarks: List[Dict[str, Any]] = []
    tri_map = ref_data.get("tri", {})
    for b in BENCHMARK_SPECS:
        b_name = b["name"]
        tri_x = _simulate_benchmark_xirr(tri_map.get(b_name), ext_equity_cfs, val_date)
        pr_x = _simulate_benchmark_xirr(yf_map.get(b["price_ticker"]), ext_equity_cfs, val_date)
        diff_tri = (overall_div_xirr - tri_x) if (overall_div_xirr is not None and tri_x is not None) else None
        diff_pr = (overall_xirr - pr_x) if (overall_xirr is not None and pr_x is not None) else None
        benchmarks.append({
            "name": b_name,
            "category": b["category"],
            "tri_xirr": tri_x,
            "diff_vs_eq_div": diff_tri,
            "price_xirr": pr_x,
            "diff_vs_eq": diff_pr,
            "source_label": f"TRI Proxy: {b['tri_source']} | Price: {b['price_ticker']}",
        })

    # Tracked ETFs (SILVERBEES, GOLDBEES, MON100)
    etf_rows = _compute_etf_section(
        orders,
        div_data.get("by_symbol", {}),
        div_data.get("records", []),
        prices,
        ref_data,
        val_date,
    )

    extra_notes = list(history_notes)
    if missing_open_syms:
        extra_notes.append(f"Open holdings missing NSE price (excluded from valuation): {', '.join(missing_open_syms)}")
    if ledger["orphan_sells"]:
        tot_orph_q = sum(x["qty"] for x in ledger["orphan_sells"])
        tot_orph_v = sum(x["proceeds"] for x in ledger["orphan_sells"])
        extra_notes.append(
            f"Excluded unmatched corporate-action/pre-history sell lots: {len(ledger['orphan_sells'])} lots "
            f"({tot_orph_q:g} shares, ₹{tot_orph_v:,.2f} gross proceeds) without fabricating zero cost."
        )

    return {
        "account_label": account_label,
        "start_date": ledger["start_date"],
        "last_trade_date": ledger["last_trade_date"],
        "valuation_date": val_date,
        "sold_xirr": sold_xirr,
        "sold_cost": sold_summary["total_purchase_cost"],
        "sold_proceeds": sold_summary["total_sale_value"],
        "sold_pnl": sold_pnl,
        "sold_count": sold_summary["stocks_count"],
        "open_xirr": open_xirr,
        "open_cost": open_cost,
        "open_value": open_val,
        "open_pnl": open_pnl,
        "open_count": len(open_holdings),
        "overall_xirr": overall_xirr,
        "overall_pnl": total_eq_pnl,
        "overall_div_xirr": overall_div_xirr,
        "total_dividends": total_eq_div,
        "div_count": len(eq_div_records),
        "div_min_date": div_data.get("min_date"),
        "div_max_date": div_data.get("max_date"),
        "overall_pnl_with_div": total_eq_pnl_div,
        "benchmarks": benchmarks,
        "etfs": etf_rows,
        "notes": extra_notes,
    }


def compute_sunai_and_dad_performance(
    prices: Optional[Dict[str, Optional[float]]] = None,
    zerodha_dir: Optional[str] = None,
    groww_dir: Optional[str] = None,
    sunai_div_dir: Optional[str] = None,
    dad_div_dir: Optional[str] = None,
    name_map: Optional[Dict[str, Any]] = None,
    ref_data: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Computes independent Investment Performance Dashboards for both Sunai (Zerodha)
    and Dad (Groww), sharing only read-only market reference series.
    """
    s_orders = fsa.load_sunai_stock_orders(zerodha_dir=zerodha_dir, name_map=name_map)
    f_orders = fsa.load_father_stock_orders(groww_dir=groww_dir)

    s_sold = fsa.analyze_sunai_sold_stocks(orders=s_orders, zerodha_dir=zerodha_dir, name_map=name_map)
    f_sold = fsa.analyze_father_sold_stocks(orders=f_orders, groww_dir=groww_dir)

    s_divs = load_sunai_equity_dividends(div_dir=sunai_div_dir)
    f_divs = load_dad_equity_dividends(div_dir=dad_div_dir)

    resolved_prices = dict(prices or {})
    if not resolved_prices:
        all_syms = sorted({
            WHOLE_PORTFOLIO_ALIASES.get(o["symbol"], o["symbol"])
            for o in (s_orders + f_orders)
        } | {t[0] for t in TRACKED_ETFS})
        resolved_prices = data_fetcher.fetch_prices_batch(all_syms)

    market_ref = ref_data or fetch_market_reference_data(start_iso="2021-11-01")
    val_date: date = market_ref.get("valuation_date", date.today())

    sunai_notes = [
        "Pre-2022 Trade History Gap: Zerodha Tradebooks start 2022-01-17 (Tradebook_2022..2026.csv), missing Nov–Dec 2021 vs Zerodha Console (2021-11-11).",
        "Scope Exclusions: Mutual Funds (tradebook-*-MF_*.csv) and Gold/Silver/International ETFs (GOLDBEES, SILVERBEES, MON100, MAHKTECH) are excluded from Indian equity XIRR.",
        "Dividends: Gross receipts (₹338,745.30 across 982 CSV payouts, 2022-04-05..2026-11-20) on Ex-Date proxy; TDS is not itemized in Zerodha CSV exports.",
    ]
    dad_notes = [
        "Groww Coverage: Stock Order History starts 2024-10-25 (Oct 2024–Dec 2026); Dividend PDF covers 2024-08-01..2026-12-02 (no post-2026-12-02 dividends yet exported).",
        "Scope Exclusions: Mutual Funds (Mutual_Funds_Order_History_*.xlsx) excluded; Gold/Silver/MON100 ETFs have zero trades (Not Held).",
        "Dividends: Groww PDF lists gross pre-TDS amounts (₹71,869.05 across 219 rows; PDF footnote explicitly confirms pre-TDS), applied on Ex-Date proxy.",
    ]

    sunai_perf = _analyze_account_performance(
        account_label="Sunai – Zerodha",
        orders=s_orders,
        sold_analysis=s_sold,
        div_data=s_divs,
        prices=resolved_prices,
        ref_data=market_ref,
        val_date=val_date,
        history_notes=sunai_notes,
    )
    dad_perf = _analyze_account_performance(
        account_label="Dad – Groww",
        orders=f_orders,
        sold_analysis=f_sold,
        div_data=f_divs,
        prices=resolved_prices,
        ref_data=market_ref,
        val_date=val_date,
        history_notes=dad_notes,
    )

    return {
        "computed_at": datetime.now().strftime("%Y-%m-%d %H:%M IST"),
        "valuation_date": val_date.strftime("%Y-%m-%d"),
        "sunai": sunai_perf,
        "dad": dad_perf,
    }


def append_performance_sections_to_dashboard(
    perf_dashboard: Optional[Dict[str, Any]],
    *,
    add_row,
    currency_cells: List[Tuple[int, int]],
    pct_cells: List[Tuple[int, int]],
    pos_neg_cells: List[Tuple[int, int, float]],
    extra_format_reqs_cb,
) -> None:
    """
    Appends independent Sunai (Zerodha) and Dad (Groww) Investment Performance
    sections (Overall XIRR, Market Benchmark Comparison, ETF Performance, and
    Data Validation Notes) to ``Dashboard`` via ``write_dashboard_tab`` hooks.
    """
    if not perf_dashboard:
        return

    import sheet_formatter

    computed_at = perf_dashboard.get("computed_at", "")
    val_date_str = perf_dashboard.get("valuation_date", "")

    def _pct100(val: Optional[float]) -> Any:
        return round(val * 100.0, 2) if val is not None else "Unavailable"

    def _render_account(banner_title: str, acct: Dict[str, Any]) -> None:
        if not acct:
            return
        start_s = acct["start_date"].strftime("%Y-%m-%d") if acct.get("start_date") else "N/A"
        end_s = acct["valuation_date"].strftime("%Y-%m-%d") if acct.get("valuation_date") else val_date_str
        add_row([])
        add_row([banner_title], is_header=True)
        sub_idx = add_row([
            f"Valuation: {end_s}  |  Calculated: {computed_at}  |  "
            f"Trade Span: {start_s} to {end_s}  |  MFs & Gold/Silver/MON100/MAHKTECH Excluded"
        ])
        extra_format_reqs_cb(lambda ws_id, nc, s_i=sub_idx: [
            {
                "repeatCell": {
                    "range": {"sheetId": ws_id, "startRowIndex": s_i - 1, "endRowIndex": s_i, "startColumnIndex": 0, "endColumnIndex": nc},
                    "cell": {"userEnteredFormat": {
                        "backgroundColor": sheet_formatter.hex_rgb("edf2f7"),
                        "textFormat": {"foregroundColor": sheet_formatter.hex_rgb("2d3748"), "italic": True, "fontSize": 8},
                    }},
                    "fields": "userEnteredFormat.backgroundColor,userEnteredFormat.textFormat",
                }
            },
            {
                "mergeCells": {
                    "range": {"sheetId": ws_id, "startRowIndex": s_i - 1, "endRowIndex": s_i, "startColumnIndex": 0, "endColumnIndex": nc},
                    "mergeType": "MERGE_ALL",
                }
            },
        ])

        # ── Section 1: Overall Performance ──
        add_row(["Section 1: Overall Equity Performance", "", "", "", "", "", "", "", "", "", ""], is_subheader=True)
        sec1_hdr_idx = add_row(["Metric", "Invested / Cost (₹)", "Value / Proceeds (₹)", "Net P&L / Income (₹)", "XIRR %", "Scope & Methodology Notes"], is_subheader=True)
        extra_format_reqs_cb(lambda ws_id, nc, h_i=sec1_hdr_idx: [{
            "mergeCells": {
                "range": {"sheetId": ws_id, "startRowIndex": h_i - 1, "endRowIndex": h_i, "startColumnIndex": 5, "endColumnIndex": nc},
                "mergeType": "MERGE_ALL",
            }
        }] if nc > 6 else [])

        sec1_specs = [
            ("Sold Stocks XIRR", acct["sold_cost"], acct["sold_proceeds"], acct["sold_pnl"], acct["sold_xirr"],
             f"FIFO matched exits ({acct['sold_count']} securities); preserves Sold Stocks analysis", False),
            ("Open Holdings XIRR", acct["open_cost"], acct["open_value"], acct["open_pnl"], acct["open_xirr"],
             f"{acct['open_count']} open Indian equity holdings (excl. Commodity/Intl ETFs & MFs)", False),
            ("Overall Equity XIRR", "", "", acct["overall_pnl"], acct["overall_xirr"],
             "Combined dated buys, sells & terminal open market value (no double-counting)", True),
            ("Overall Equity XIRR + Dividends", "", acct["total_dividends"], acct["overall_pnl_with_div"], acct["overall_div_xirr"],
             f"Adds {acct['div_count']} gross Ex-Date equity dividends before TDS (Ex-Date proxy)", True),
        ]
        for lbl, c_val, v_val, p_val, x_val, note, highlight in sec1_specs:
            x_num = _pct100(x_val)
            r_idx = add_row([lbl, c_val, v_val, p_val, x_num, note])
            if isinstance(c_val, (int, float)):
                currency_cells.append((r_idx, 1))
            if isinstance(v_val, (int, float)):
                currency_cells.append((r_idx, 2))
            if isinstance(p_val, (int, float)):
                currency_cells.append((r_idx, 3))
                pos_neg_cells.append((r_idx, 3, p_val))
            if isinstance(x_num, (int, float)):
                pct_cells.append((r_idx, 4))
                pos_neg_cells.append((r_idx, 4, x_num))
            extra_format_reqs_cb(lambda ws_id, nc, r_i=r_idx: [{
                "mergeCells": {
                    "range": {"sheetId": ws_id, "startRowIndex": r_i - 1, "endRowIndex": r_i, "startColumnIndex": 5, "endColumnIndex": nc},
                    "mergeType": "MERGE_ALL",
                }
            }] if nc > 6 else [])
            if highlight:
                extra_format_reqs_cb(lambda ws_id, nc, r_i=r_idx: [
                    {
                        "repeatCell": {
                            "range": {"sheetId": ws_id, "startRowIndex": r_i - 1, "endRowIndex": r_i, "startColumnIndex": 0, "endColumnIndex": 3},
                            "cell": {"userEnteredFormat": {"backgroundColor": sheet_formatter.hex_rgb("eef6ff")}},
                            "fields": "userEnteredFormat.backgroundColor",
                        }
                    },
                    {
                        "repeatCell": {
                            "range": {"sheetId": ws_id, "startRowIndex": r_i - 1, "endRowIndex": r_i, "startColumnIndex": 0, "endColumnIndex": 5},
                            "cell": {"userEnteredFormat": {"textFormat": {"bold": True}}},
                            "fields": "userEnteredFormat.textFormat.bold",
                        }
                    },
                ])

        add_row([])

        # ── Section 2: Market Benchmark Comparison ──
        add_row(["Section 2: Market Benchmark Comparison (Cash-Flow Matched Simulation)"], is_subheader=True)
        sec2_hdr_idx = add_row([
            "Benchmark Index", "Category", "Portfolio Eq %", "Portfolio Eq+Div %",
            "TRI Proxy XIRR %", "Diff vs Eq+Div (% pts)",
            "Price Index XIRR %", "Diff vs Eq (% pts)", "Index Data Source & Disclosure",
        ], is_subheader=True)
        extra_format_reqs_cb(lambda ws_id, nc, h_i=sec2_hdr_idx: [{
            "mergeCells": {
                "range": {"sheetId": ws_id, "startRowIndex": h_i - 1, "endRowIndex": h_i, "startColumnIndex": 8, "endColumnIndex": nc},
                "mergeType": "MERGE_ALL",
            }
        }] if nc > 9 else [])

        port_eq_num = _pct100(acct["overall_xirr"])
        port_div_num = _pct100(acct["overall_div_xirr"])
        for b in acct["benchmarks"]:
            tri_num = _pct100(b["tri_xirr"])
            diff_tri_num = _pct100(b["diff_vs_eq_div"])
            pr_num = _pct100(b["price_xirr"])
            diff_pr_num = _pct100(b["diff_vs_eq"])
            r_idx = add_row([
                b["name"], b["category"], port_eq_num, port_div_num,
                tri_num, diff_tri_num, pr_num, diff_pr_num, b["source_label"],
            ])
            extra_format_reqs_cb(lambda ws_id, nc, r_i=r_idx: [{
                "mergeCells": {
                    "range": {"sheetId": ws_id, "startRowIndex": r_i - 1, "endRowIndex": r_i, "startColumnIndex": 8, "endColumnIndex": nc},
                    "mergeType": "MERGE_ALL",
                }
            }] if nc > 9 else [])
            for c_i, val_n in [(2, port_eq_num), (3, port_div_num), (4, tri_num), (6, pr_num)]:
                if isinstance(val_n, (int, float)):
                    pct_cells.append((r_idx, c_i))
                    pos_neg_cells.append((r_idx, c_i, val_n))
            for c_i, val_d in [(5, diff_tri_num), (7, diff_pr_num)]:
                if isinstance(val_d, (int, float)):
                    pos_neg_cells.append((r_idx, c_i, val_d))
                    extra_format_reqs_cb(lambda ws_id, nc, r_i=r_idx, col_i=c_i: [{
                        "repeatCell": {
                            "range": {"sheetId": ws_id, "startRowIndex": r_i - 1, "endRowIndex": r_i, "startColumnIndex": col_i, "endColumnIndex": col_i + 1},
                            "cell": {"userEnteredFormat": {"numberFormat": {"type": "NUMBER", "pattern": '+0.00"% pts";-0.00"% pts";0.00"% pts"'}}},
                            "fields": "userEnteredFormat.numberFormat",
                        }
                    }])
            # Bold highlight on TRI Diff column (F) & Eq+Div column (D)
            extra_format_reqs_cb(lambda ws_id, nc, r_i=r_idx: [{
                "repeatCell": {
                    "range": {"sheetId": ws_id, "startRowIndex": r_i - 1, "endRowIndex": r_i, "startColumnIndex": 3, "endColumnIndex": 6},
                    "cell": {"userEnteredFormat": {"textFormat": {"bold": True}}},
                    "fields": "userEnteredFormat.textFormat.bold",
                }
            }])

        add_row([])

        # ── Section 3: ETF Performance ──
        add_row(["Section 3: Commodity & International ETF Performance (SILVERBEES, GOLDBEES, MON100)"], is_subheader=True)
        add_row([
            "ETF (Exposure)", "Invested (₹)", "Current Value (₹)", "Realised P&L (₹)",
            "Unrealised P&L (₹)", "Div Income (₹)", "Buy & Hold %", "ETF XIRR %",
            "CAGR %", "Bench XIRR %", "Spread (% pts) & Benchmark / FX Notes",
        ], is_subheader=True)

        for e in acct["etfs"]:
            lbl = f"{e['symbol']} ({e['exposure']})"
            if not e["held"]:
                add_row([lbl, "Not Held", "Not Held", "Not Held", "Not Held", "Not Held", "Not Held", "Not Held", "Not Held", "Not Held", e["notes"]])
                continue
            bh_num = _pct100(e["buy_hold_pct"])
            ex_num = _pct100(e["xirr"])
            cagr_num = round(e["cagr"] * 100.0, 2) if e["cagr"] is not None else "N/A (Multi-Lot)"
            bx_num = _pct100(e["bench_xirr"])
            diff_s = f"{e['diff_pts'] * 100:+.2f}% pts — " if e["diff_pts"] is not None else ""
            r_idx = add_row([
                lbl, e["invested"], e["current_value"], e["realised_pnl"],
                e["unrealised_pnl"], e["div_income"], bh_num, ex_num,
                cagr_num, bx_num, f"{diff_s}{e['notes']}",
            ])
            for c_i in (1, 2, 3, 4, 5):
                currency_cells.append((r_idx, c_i))
            for c_i, v_pn in [(3, e["realised_pnl"]), (4, e["unrealised_pnl"])]:
                if abs(v_pn) > 0:
                    pos_neg_cells.append((r_idx, c_i, v_pn))
            for c_i, v_pct in [(6, bh_num), (7, ex_num), (9, bx_num)]:
                if isinstance(v_pct, (int, float)):
                    pct_cells.append((r_idx, c_i))
                    pos_neg_cells.append((r_idx, c_i, v_pct))
            if isinstance(cagr_num, (int, float)):
                pct_cells.append((r_idx, 8))
                pos_neg_cells.append((r_idx, 8, cagr_num))
            if e["diff_pts"] is not None:
                pos_neg_cells.append((r_idx, 10, e["diff_pts"] * 100.0))

        add_row([])
        add_row([f"Data Validation & Completeness Notes — {acct['account_label']}"], is_subheader=True)
        for n in acct["notes"]:
            nr_idx = add_row([f"• {n}"])
            extra_format_reqs_cb(lambda ws_id, nc, nr_i=nr_idx: [{
                "mergeCells": {
                    "range": {"sheetId": ws_id, "startRowIndex": nr_i - 1, "endRowIndex": nr_i, "startColumnIndex": 0, "endColumnIndex": nc},
                    "mergeType": "MERGE_ALL",
                }
            }] if nc > 1 else [])

    _render_account("SUNAI – ZERODHA INVESTMENT PERFORMANCE DASHBOARD", perf_dashboard.get("sunai"))
    _render_account("DAD – GROWW INVESTMENT PERFORMANCE DASHBOARD", perf_dashboard.get("dad"))
    add_row([])
    disc_idx = add_row([
        "• Benchmark Source Disclosure: Direct NSE TRI feeds return WAF HTML in automated requests; "
        "TRI comparisons use dividend-reinvested Direct-Plan Growth Index Fund NAVs (api.mfapi.in) alongside "
        "NSE Price Indices (Yahoo Finance, explicitly marked Price Index — Ex-Div). Both use identical account equity cash flows."
    ])
    extra_format_reqs_cb(lambda ws_id, nc, d_i=disc_idx: [{
        "mergeCells": {
            "range": {"sheetId": ws_id, "startRowIndex": d_i - 1, "endRowIndex": d_i, "startColumnIndex": 0, "endColumnIndex": nc},
            "mergeType": "MERGE_ALL",
        }
    }] if nc > 1 else [])
