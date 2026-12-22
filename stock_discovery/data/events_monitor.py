"""
Corporate Events & Risk Monitoring across NSE 500.
Strictly distinguishes Confirmed Exchange Filings (NSE Corporate Announcements)
from Inferred Fundamental / News Warnings.
"""

import logging

log = logging.getLogger("stock_discovery")

EVENT_RULES = [
    ("Auditor Resignation", ("resignation of auditor", "auditor resign", "statutory auditor")),
    ("Regulatory Investigation", ("sebi", "ed raid", "search and seizure", "penalty", "show cause", "regulatory action", "inspection")),
    ("Promoter Pledge / Selling", ("pledge", "encumbrance", "invoked", "promoter sell", "sast", "insider sale")),
    ("Bulk / Block Deal", ("bulk deal", "block deal")),
    ("Fundraising / Dilution", ("qip", "qualified institutional placement", "preferential issue", "rights issue", "fund raising", "fpo")),
    ("Quarterly Results", ("financial results", "unaudited financial", "audited financial", "outcome of board meeting")),
]


def classify_announcement(text):
    low = str(text or "").lower()
    for label, kws in EVENT_RULES:
        if any(k in low for k in kws):
            return label
    return "Corporate Announcement"


def collect_events_and_risks(universe_symbols, nse_announcements, lt_candidates):
    """
    Combines confirmed NSE announcements with inferred fundamental deterioration
    warnings, explicitly labeled as `Confirmed (NSE)` vs `Inferred (Fundamentals)`.
    Returns dict `{symbol: [event_dicts]}` and flat list of top alerts for Dashboard.
    """
    univ_set = set(universe_symbols or [])
    events_by_sym = {}
    high_priority = []

    for sym, ann_list in (nse_announcements or {}).items():
        if univ_set and sym not in univ_set:
            continue
        for ann in ann_list[:3]:
            subj = ann.get("subject", "")
            ev_type = classify_announcement(f"{subj} {ann.get('detail','')}")
            severity = (
                "HIGH"
                if ev_type in ("Auditor Resignation", "Regulatory Investigation", "Promoter Pledge / Selling")
                else ("MEDIUM" if ev_type in ("Quarterly Results", "Fundraising / Dilution", "Bulk / Block Deal") else "INFO")
            )
            entry = {
                "symbol": sym,
                "date": ann.get("date", ""),
                "event_type": ev_type,
                "status": "Confirmed (NSE)",
                "severity": severity,
                "summary": subj[:120],
            }
            events_by_sym.setdefault(sym, []).append(entry)
            if severity in ("HIGH", "MEDIUM"):
                high_priority.append(entry)

    # Inferred fundamental deterioration warnings
    for lt in (lt_candidates or []):
        sym = lt["symbol"]
        warnings = []
        pat_g = lt.get("pat_cagr_3y")
        pat_1y = lt.get("pat_1y_yoy")
        opm_d = lt.get("opm_delta_pct")
        fcf_pos = lt.get("fcf_positive")
        if pat_1y is not None and pat_1y <= -20.0:
            warnings.append(f"PAT dropped {pat_1y:+.1f}% YoY")
        elif pat_g is not None and pat_g <= -15.0:
            warnings.append(f"3Y PAT CAGR {pat_g:+.1f}%")
        if opm_d is not None and opm_d <= -4.0:
            warnings.append(f"OPM contracted {opm_d:+.1f} pts")
        if fcf_pos is False and lt.get("business_type") == "NON_FINANCIAL":
            warnings.append("Negative Free Cash Flow")

        if warnings:
            entry = {
                "symbol": sym,
                "date": lt.get("reporting_period", ""),
                "event_type": "Earnings Deterioration",
                "status": "Inferred (Fundamentals)",
                "severity": "HIGH" if len(warnings) >= 2 else "MEDIUM",
                "summary": "; ".join(warnings),
            }
            events_by_sym.setdefault(sym, []).append(entry)
            if entry["severity"] == "HIGH":
                high_priority.append(entry)

    sev_rank = {"HIGH": 0, "MEDIUM": 1, "INFO": 2}
    high_priority.sort(key=lambda e: (sev_rank.get(e["severity"], 9), e["symbol"]))
    return events_by_sym, high_priority
