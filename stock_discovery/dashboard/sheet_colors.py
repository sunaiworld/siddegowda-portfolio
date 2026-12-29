"""
Cell-level color rules & compact `updateCells` batch builder for the 4 Stock Discovery tabs:
  1. Stock Dashboard
  2. Swing Scanner
  3. Long Term Scanner
  4. Signal History

Uses the exact same soft-pastel palette as GITHUB DATA (bright/soft greens, amber, soft red,
blue, purple, and muted grey for N/A) and emits `updateCells` chunks of 50 rows so all
~500 NSE stocks x 36 columns color in < 3 API chunks instead of 17,000+ repeatCell calls.
"""

import sheet_formatter

# Standard palette pairs: (background_hex, foreground_hex, bold)
NA_STYLE = ("f1f1f1", "757575", False)
BLANK_STYLE = ("f8fafc", "94a3b8", False)
REF_SLATE = ("f1f5f9", "475569", False)
INFO_SLATE = ("f8fafc", "334155", False)
BLUE_SOFT = ("e8f0fe", "1967d2", False)
BLUE_BOLD = ("e8f0fe", "1967d2", True)
PURPLE_SOFT = ("f3e8fd", "6a1b9a", False)
CYAN_SOFT = ("e0f2fe", "0369a1", False)
GREEN_BRIGHT = ("c6efce", "276221", True)
GREEN_SOFT = ("d9ead3", "0b8043", False)
GREEN_SOFT_B = ("d9ead3", "0b8043", True)
GREEN_MINT = ("eaf5e8", "0b5e2a", False)
AMBER_SOFT = ("fff2cc", "7f4f00", False)
AMBER_WARM = ("fef3c7", "92400e", False)
ORANGE_SOFT = ("fce5cd", "b45309", False)
RED_SOFT = ("fde9d9", "c62828", False)
RED_ROSE = ("fef2f0", "c62828", False)
RED_DEEP = ("f4cccc", "990000", True)

SWING_CLASS_COLORS = {
    "Potential Entry":    ("c6efce", "276221", True),
    "Early Opportunity":  ("d9ead3", "0b8043", True),
    "Watch for Breakout": ("e8f0fe", "1967d2", True),
    "Recovery Watch":     ("e0f2fe", "0369a1", True),
    "Watch for Pullback": ("fff2cc", "7f4f00", True),
    "Weak Momentum":      ("f1f1f1", "666666", False),
    "Downtrend":          ("fde9d9", "c62828", True),
    "Avoid":              ("f4cccc", "990000", True),
}

LT_CLASS_COLORS = {
    "Strong + Attractive": ("c6efce", "276221", True),
    "Strong + Fair":       ("d9ead3", "0b8043", True),
    "Strong + Expensive":  ("fff2cc", "7f4f00", True),
    "Improving":           ("e8f0fe", "1967d2", True),
    "Deteriorating":       ("f4cccc", "990000", True),
    "Weak":                ("fde9d9", "c62828", True),
    "Insufficient Data":   ("f1f1f1", "666666", False),
}

CHASING_RISK_COLORS = {
    "Low":    ("d9ead3", "0b8043", True),
    "Medium": ("fff2cc", "7f4f00", True),
    "High":   ("fde9d9", "c62828", True),
}

QUALITY_BADGE_COLORS = {
    "Strong":        ("c6efce", "276221", True),
    "Fortress":      ("c6efce", "276221", True),
    "Consistent":    ("c6efce", "276221", True),
    "Attractive":    ("c6efce", "276221", True),
    "Leading":       ("c6efce", "276221", True),
    "Improving":     ("d9ead3", "0b8043", True),
    "Discount":      ("d9ead3", "0b8043", True),
    "Target Hit":    ("c6efce", "276221", True),
    "Accelerating":  ("d9ead3", "0b8043", True),
    "Good":          ("d9ead3", "0b8043", True),
    "Healthy":       ("d9ead3", "0b8043", True),
    "Reasonable":    ("e8f0fe", "1967d2", True),
    "Stable":        ("e8f0fe", "1967d2", False),
    "In-Line":       ("f1f5f9", "475569", False),
    "Moderate":      ("fff2cc", "7f4f00", False),
    "Slowing":       ("fce5cd", "b45309", False),
    "Stretched":     ("fce5cd", "b45309", True),
    "Premium":       ("fde9d9", "c62828", False),
    "Weakening":     ("fde9d9", "c62828", True),
    "Deteriorating": ("fde9d9", "c62828", True),
    "Leveraged":     ("fde9d9", "c62828", False),
    "Stop-Loss Hit": ("f4cccc", "990000", True),
    "Weak":          ("fde9d9", "c62828", True),
    "Avoid":         ("f4cccc", "990000", True),
    "Declining":     ("f4cccc", "990000", True),
    "N/A":           NA_STYLE,
}


def _action_text_style(text):
    s = str(text or "").strip().upper()
    if not s or s == "N/A":
        return NA_STYLE
    if s.startswith(("BUY SETUP", "RESEARCH")):
        return GREEN_MINT
    if s.startswith(("ACCUMULATE", "MONITOR")):
        return BLUE_SOFT
    if s.startswith(("WATCH", "WAIT")):
        return AMBER_WARM
    if s.startswith(("AVOID", "IGNORE")):
        return RED_ROSE
    return INFO_SLATE

VALUATION_COLORS = {
    "Undervalued": ("d9ead3", "0b8043", True),
    "Fair":        ("fff2cc", "7f4f00", False),
    "Expensive":   ("fde9d9", "c62828", True),
}

CONFIDENCE_COLORS = {
    "High":   ("d9ead3", "0b8043", True),
    "Medium": ("fff2cc", "7f4f00", False),
    "Low":    ("fde9d9", "c62828", False),
}

REGIME_COLORS = {
    "Bullish": ("c6efce", "276221", True),
    "Neutral": ("fff2cc", "7f4f00", True),
    "Bearish": ("fde9d9", "c62828", True),
}

BUSINESS_TYPE_COLORS = {
    "NON_FINANCIAL":       ("e8f0fe", "1967d2", False),
    "FINANCIAL_LENDER":    ("f3e8fd", "6a1b9a", False),
    "FINANCIAL_INSURANCE": ("e0f2fe", "0369a1", False),
}


def _sf(val):
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip()
    if not s or s.upper() == "N/A":
        return None
    try:
        cleaned = s.replace("%", "").replace(",", "").replace("₹", "").replace(" Cr", "").strip()
        return float(cleaned) if cleaned else None
    except Exception:
        return None


def _is_na(val):
    if val is None:
        return True
    s = str(val).strip()
    return s.upper() == "N/A"


def _pos_neg_style(val, strong_pos=5.0, strong_neg=-5.0, bold_strong=False):
    v = _sf(val)
    if v is None:
        return NA_STYLE if _is_na(val) else BLANK_STYLE
    if v >= strong_pos:
        return ("c6efce", "276221", bold_strong)
    if v > 0:
        return GREEN_SOFT
    if v == 0:
        return ("f1f1f1", "666666", False)
    if v <= strong_neg:
        return ("f4cccc", "990000", bold_strong) if strong_neg <= -8.0 else RED_SOFT
    return RED_SOFT


def _score_style(val, high=80.0, good=65.0, mid=50.0):
    v = _sf(val)
    if v is None:
        return NA_STYLE if _is_na(val) else BLANK_STYLE
    if v >= high:
        return GREEN_BRIGHT
    if v >= good:
        return GREEN_SOFT_B
    if v >= mid:
        return AMBER_SOFT
    return RED_SOFT


def _tier_high_good(val, g_bright=None, g_soft=10.0, amber=0.0):
    v = _sf(val)
    if v is None:
        return NA_STYLE if _is_na(val) else BLANK_STYLE
    if g_bright is not None and v >= g_bright:
        return GREEN_BRIGHT
    if v >= g_soft:
        return GREEN_SOFT
    if v >= amber:
        return AMBER_SOFT
    return RED_SOFT


def _tier_low_good(val, g_soft=10.0, amber=20.0):
    v = _sf(val)
    if v is None:
        return NA_STYLE if _is_na(val) else BLANK_STYLE
    if v <= g_soft:
        return GREEN_SOFT
    if v <= amber:
        return AMBER_SOFT
    return RED_SOFT


def _symbol_badge_from_score(score_val, high=80.0, good=65.0):
    v = _sf(score_val)
    if v is not None and v >= high:
        return ("c6efce", "276221", True)
    if v is not None and v >= good:
        return ("d9ead3", "0b8043", True)
    return ("eef2f7", "0d1b2a", True)


def _mcap_style(val):
    v = _sf(val)
    if v is None:
        return NA_STYLE if _is_na(val) else BLANK_STYLE
    if v >= 25000:
        return ("d9ead3", "0b8043", False)
    if v >= 5000:
        return ("d9eaf7", "1565c0", False)
    return ("fde9d9", "c62828", False)


def _rsi_style(val):
    v = _sf(val)
    if v is None:
        return NA_STYLE
    if 50.0 <= v <= 68.0:
        return GREEN_SOFT
    if v > 75.0:
        return RED_SOFT
    if v > 68.0:
        return AMBER_SOFT
    if v < 35.0:
        return ORANGE_SOFT
    return INFO_SLATE


def _pe_style(pe_val, peer_pe_val=None):
    pe = _sf(pe_val)
    if pe is None:
        return NA_STYLE
    if pe <= 0:
        return RED_SOFT
    ppe = _sf(peer_pe_val)
    if ppe is not None and ppe > 0:
        if pe <= ppe * 0.85:
            return GREEN_SOFT
        if pe <= ppe * 1.15:
            return AMBER_SOFT
        return RED_SOFT
    if pe <= 25.0:
        return GREEN_SOFT
    if pe <= 40.0:
        return AMBER_SOFT
    return RED_SOFT


def _pb_style(pb_val, peer_pb_val=None):
    pb = _sf(pb_val)
    if pb is None:
        return NA_STYLE
    if pb <= 0:
        return RED_SOFT
    ppb = _sf(peer_pb_val)
    if ppb is not None and ppb > 0:
        if pb <= ppb * 0.90:
            return GREEN_SOFT
        if pb <= ppb * 1.20:
            return AMBER_SOFT
        return RED_SOFT
    if pb <= 3.0:
        return GREEN_SOFT
    if pb <= 5.0:
        return AMBER_SOFT
    return RED_SOFT


def _fair_value_style(fv_val, cmp_val):
    fv = _sf(fv_val)
    if fv is None:
        return NA_STYLE
    cmp_v = _sf(cmp_val)
    if cmp_v is not None and cmp_v > 0:
        if fv >= cmp_v * 1.10:
            return GREEN_SOFT
        if fv >= cmp_v * 0.90:
            return GREEN_MINT
        return RED_SOFT
    return GREEN_MINT


def _cmp_trend_style(cmp_val, pct_50ema=None, pct_200dma=None):
    if _sf(cmp_val) is None:
        return NA_STYLE
    p50 = _sf(pct_50ema)
    p200 = _sf(pct_200dma)
    if p50 is not None and p200 is not None:
        if p50 > 0 and p200 > 0:
            return GREEN_MINT
        if p200 < 0:
            return RED_ROSE
        return ("fdf9e3", "7f4f00", False)
    return ("f8fafc", "0d1b2a", True)


def _roa_style(roa_val, btype=None):
    v = _sf(roa_val)
    if v is None:
        return NA_STYLE
    if btype in ("FINANCIAL_LENDER", "FINANCIAL_INSURANCE"):
        return GREEN_SOFT if v >= 1.5 else (AMBER_SOFT if v >= 1.0 else RED_SOFT)
    return GREEN_SOFT if v >= 8.0 else (AMBER_SOFT if v >= 4.0 else RED_SOFT)


def _events_text_style(text):
    s = str(text or "").strip()
    if not s or s == "None":
        return ("e8f5e9", "1b5e20", False)
    if s == "N/A":
        return NA_STYLE
    if "[Confirmed (NSE)]" in s:
        return ("fde9d9", "c62828", False)
    return AMBER_WARM


def _fmt_cell(bg, fg, bold=False):
    return {
        "userEnteredFormat": {
            "backgroundColor": sheet_formatter.hex_rgb(bg),
            "textFormat": {
                "foregroundColor": sheet_formatter.hex_rgb(fg),
                "bold": bool(bold),
            },
        }
    }


def build_update_cells_reqs(ws_id, start_row, style_rows, chunk_rows=50):
    """
    Pack a 2D list of `(bg, fg, bold)` tuples into chunked `updateCells` requests.
    """
    if not style_rows:
        return []
    num_cols = max((len(r) for r in style_rows), default=0)
    if num_cols == 0:
        return []
    reqs = []
    for offset in range(0, len(style_rows), chunk_rows):
        block = style_rows[offset:offset + chunk_rows]
        rows_payload = []
        for srow in block:
            padded_s = list(srow) + [INFO_SLATE] * (num_cols - len(srow))
            rows_payload.append({"values": [_fmt_cell(bg, fg, b) for (bg, fg, b) in padded_s]})
        reqs.append({
            "updateCells": {
                "range": {
                    "sheetId": ws_id,
                    "startRowIndex": start_row + offset,
                    "endRowIndex": start_row + offset + len(block),
                    "startColumnIndex": 0,
                    "endColumnIndex": num_cols,
                },
                "rows": rows_payload,
                "fields": "userEnteredFormat.backgroundColor,userEnteredFormat.textFormat.foregroundColor,userEnteredFormat.textFormat.bold",
            }
        })
    return reqs


# ---------------------------------------------------------------------------
# Tab-specific style-row builders (1 style tuple per cell, covering all cols)
# ---------------------------------------------------------------------------

def _section_banner_style_row(row, num_cols):
    bg, fg = sheet_formatter._mcap_banner_colors(row)
    return [(bg, fg, True)] * num_cols


def style_swing_scanner_rows(data_rows):
    """Build `(bg, fg, bold)` matrix for all 41 columns of Swing Scanner."""
    styled = []
    for row in data_rows:
        if sheet_formatter.is_mcap_section_row(row):
            styled.append(_section_banner_style_row(row, 41))
            continue
        score = row[4]
        mom = row[5]
        et = row[6]
        cr = str(row[7]).strip()
        rs_tr = str(row[8]).strip()
        cls = str(row[9]).strip()
        rs_sec = _sf(row[16])
        sec_tint = GREEN_MINT if (rs_sec is not None and rs_sec > 0) else (RED_ROSE if (rs_sec is not None and rs_sec < 0) else INFO_SLATE)
        styles = [
            ("f8fafc", "555555", False),                                              # 0 Row #
            _symbol_badge_from_score(score, 78.0, 64.0),                              # 1 Symbol
            sec_tint,                                                                 # 2 Industry
            _mcap_style(row[3]),                                                      # 3 Mkt Cap Cr
            _score_style(score, 78.0, 64.0, 50.0),                                    # 4 Swing Score
            _score_style(mom, 78.0, 62.0, 48.0),                                      # 5 Momentum Score
            _score_style(et, 75.0, 62.0, 48.0),                                       # 6 Entry Timing Score
            CHASING_RISK_COLORS.get(cr, NA_STYLE),                                    # 7 Chasing Risk
            QUALITY_BADGE_COLORS.get(rs_tr, NA_STYLE),                                # 8 RS Trend
            SWING_CLASS_COLORS.get(cls, INFO_SLATE),                                  # 9 Classification
            _action_text_style(row[10]),                                              # 10 Action / Reason
            _pos_neg_style(row[11], 3.0, -3.0),                                       # 11 1D %
            _pos_neg_style(row[12], 8.0, -8.0),                                       # 12 1M %
            _pos_neg_style(row[13], 15.0, -10.0),                                     # 13 3M %
            _pos_neg_style(row[14], 5.0, -5.0),                                       # 14 RS vs N50 (1M)
            _pos_neg_style(row[15], 8.0, -8.0),                                       # 15 RS vs N500 (3M)
            _pos_neg_style(row[16], 5.0, -5.0),                                       # 16 RS vs Sector (1M)
            sec_tint,                                                                 # 17 Sector Index
            _pos_neg_style(row[18], 5.0, -5.0),                                       # 18 % > 20 EMA
            _pos_neg_style(row[19], 5.0, -5.0),                                       # 19 % > 50 EMA
            _pos_neg_style(row[20], 10.0, -10.0),                                     # 20 % > 200 DMA
            _tier_high_good(row[21], None, -10.0, -25.0),                              # 21 % from 52W High
            _rsi_style(row[22]),                                                      # 22 RSI
            _pos_neg_style(row[23], 5.0, -5.0),                                       # 23 MACD Hist
            (GREEN_BRIGHT if (_sf(row[24]) or 0) >= 2.0 else (GREEN_SOFT if (_sf(row[24]) or 0) >= 1.4 else (BLUE_SOFT if (_sf(row[24]) or 0) >= 1.0 else (NA_STYLE if _is_na(row[24]) else ("f5f5f5", "555555", False))))),  # 24 Vol 1D/20D
            (GREEN_SOFT if (_sf(row[25]) or 0) >= 1.4 else (BLUE_SOFT if (_sf(row[25]) or 0) >= 1.1 else (NA_STYLE if _is_na(row[25]) else ("f5f5f5", "555555", False)))),  # 25 Vol 5D/20D
            _tier_high_good(row[26], 55.0, 40.0, 25.0),                               # 26 Delivery %
            (GREEN_SOFT if (_sf(row[27]) or 0) >= 50.0 else (BLUE_SOFT if (_sf(row[27]) or 0) >= 10.0 else (AMBER_SOFT if (_sf(row[27]) or 0) >= 3.0 else (NA_STYLE if _is_na(row[27]) else RED_SOFT)))),  # 27 Turnover (Cr)
            _tier_low_good(row[28], 2.5, 4.0),                                        # 28 ATR %
            _tier_low_good(row[29], 10.0, 16.0),                                      # 29 Base Tightness %
            _cmp_trend_style(row[30], row[19], row[20]),                              # 30 CMP
            (AMBER_SOFT if str(row[31]).startswith("WAIT") else (NA_STYLE if _is_na(row[31]) else BLUE_SOFT)),  # 31 Entry Zone
            (NA_STYLE if _is_na(row[32]) else RED_ROSE),                              # 32 Stop-Loss
            (NA_STYLE if _is_na(row[33]) else GREEN_MINT),                            # 33 Target
            _tier_high_good(row[34], 2.5, 2.0, 1.5),                                 # 34 R:R
            _score_style(row[35], 20.0, 15.0, 10.0),                                  # 35 RS Pts (25)
            _score_style(row[36], 16.0, 12.0, 8.0),                                   # 36 Trend Pts (20)
            _score_style(row[37], 15.0, 10.0, 6.0),                                   # 37 Vol Pts (20)
            _score_style(row[38], 12.0, 8.0, 5.0),                                    # 38 Brk Pts (15)
            _score_style(row[39], 8.0, 6.0, 4.0),                                     # 39 Liq Pts (10)
            _score_style(row[40], 8.0, 6.0, 4.0),                                     # 40 Mkt/Sec (10)
        ]
        styled.append(styles)
    return styled


def style_longterm_scanner_rows(data_rows):
    """Build `(bg, fg, bold)` matrix for all 42 columns of Long Term Scanner."""
    styled = []
    for row in data_rows:
        if sheet_formatter.is_mcap_section_row(row):
            styled.append(_section_banner_style_row(row, 42))
            continue
        btype = str(row[3]).strip()
        lt_score = row[4]
        cls = str(row[5]).strip()
        vv = str(row[35]).strip()
        cmp_bg = GREEN_MINT if vv == "Undervalued" else (RED_ROSE if vv == "Expensive" else ("fdf9e3", "7f4f00", False))
        if _is_na(row[31]):
            cmp_bg = NA_STYLE
        fcf_s = str(row[23]).strip()
        fcf_style = GREEN_SOFT_B if fcf_s == "Yes" else (RED_SOFT if fcf_s == "No" else NA_STYLE)
        styles = [
            ("f8fafc", "555555", False),                                              # 0 Row #
            _symbol_badge_from_score(lt_score, 75.0, 62.0),                           # 1 Symbol
            ("eef2f7", "1f4e78", False),                                              # 2 Industry
            BUSINESS_TYPE_COLORS.get(btype, INFO_SLATE),                              # 3 Business Type
            _score_style(lt_score, 75.0, 62.0, 48.0),                                 # 4 LT Score
            LT_CLASS_COLORS.get(cls, INFO_SLATE),                                     # 5 Classification
            QUALITY_BADGE_COLORS.get(str(row[6]).strip(), NA_STYLE),                  # 6 Earnings Quality
            QUALITY_BADGE_COLORS.get(str(row[7]).strip(), NA_STYLE),                  # 7 Growth Consistency
            QUALITY_BADGE_COLORS.get(str(row[8]).strip(), NA_STYLE),                  # 8 Business Health
            _action_text_style(row[9]),                                               # 9 LT Opportunity
            _mcap_style(row[10]),                                                     # 10 Mkt Cap Cr
            _tier_high_good(row[11], 18.0, 10.0, 3.0),                                # 11 Rev 3Y CAGR %
            _tier_high_good(row[12], 18.0, 10.0, 3.0),                                # 12 Rev 5Y CAGR %
            _tier_high_good(row[13], 18.0, 10.0, 3.0),                                # 13 EBITDA 3Y %
            _tier_high_good(row[14], 18.0, 10.0, 3.0),                                # 14 PAT 3Y CAGR %
            _tier_high_good(row[15], 18.0, 10.0, 0.0),                                # 15 PAT 1Y YoY %
            _pos_neg_style(row[16], 5.0, -5.0),                                       # 16 Earn Accel %
            _tier_high_good(row[17], 22.0, 14.0, 8.0),                                # 17 ROCE 3Y %
            _tier_high_good(row[18], 20.0, 14.0, 9.0),                                # 18 ROE 3Y %
            _roa_style(row[19], btype),                                               # 19 ROA %
            _tier_high_good(row[20], 24.0, 14.0, 8.0),                                # 20 OPM %
            _pos_neg_style(row[21], 2.0, -2.0),                                       # 21 OPM Delta
            _tier_high_good(row[22], 1.0, 0.80, 0.55),                                # 22 CFO/PAT
            fcf_style,                                                                # 23 FCF Positive
            _tier_low_good(row[24], 0.5, 1.0),                                        # 24 Debt/Eq
            _tier_high_good(row[25], 8.0, 4.0, 2.0),                                  # 25 Int Cov
            _pe_style(row[26], row[27]),                                              # 26 PE
            (NA_STYLE if _is_na(row[27]) else REF_SLATE),                             # 27 Peer PE
            _pb_style(row[28], row[29]),                                              # 28 P/B
            (NA_STYLE if _is_na(row[29]) else REF_SLATE),                             # 29 Peer P/B
            _tier_low_good(row[30], 15.0, 25.0),                                      # 30 EV/EBITDA
            cmp_bg,                                                                   # 31 CMP
            _fair_value_style(row[32], row[31]),                                      # 32 Fair Value
            _tier_high_good(row[33], 20.0, 5.0, -10.0),                               # 33 Upside %
            _tier_high_good(row[34], 15.0, 5.0, -10.0),                               # 34 Margin of Safety %
            VALUATION_COLORS.get(vv, NA_STYLE),                                       # 35 Valuation
            QUALITY_BADGE_COLORS.get(str(row[36]).strip(), NA_STYLE),                 # 36 Own Hist Val
            QUALITY_BADGE_COLORS.get(str(row[37]).strip(), NA_STYLE),                 # 37 LT Entry
            _tier_high_good(row[38], 60.0, 45.0, 25.0),                               # 38 Promoter %
            _tier_high_good(row[39], 25.0, 15.0, 5.0),                                # 39 Inst %
            (NA_STYLE if _is_na(row[40]) else INFO_SLATE),                            # 40 Reporting Period
            _tier_high_good(row[41], 85.0, 65.0, 45.0),                               # 41 Fund Coverage %
        ]
        styled.append(styles)
    return styled


def style_signal_history_rows(data_rows):
    """Build `(bg, fg, bold)` matrix for all 31 columns of Signal History."""
    styled = []
    for row in data_rows:
        scanner = str(row[2]).strip()
        cls = str(row[3]).strip()
        cls_style = SWING_CLASS_COLORS.get(cls) or LT_CLASS_COLORS.get(cls) or INFO_SLATE
        scanner_style = PURPLE_SOFT if scanner == "Swing" else (BLUE_SOFT if scanner == "Long Term" else INFO_SLATE)
        styles = [
            REF_SLATE,                                                                # 0 Signal Date
            _symbol_badge_from_score(row[4], 80.0, 65.0),                             # 1 Symbol
            scanner_style,                                                            # 2 Scanner
            cls_style,                                                                # 3 Classification
            _score_style(row[4], 80.0, 65.0, 50.0),                                   # 4 Score
            _score_style(row[5], 78.0, 62.0, 48.0),                                   # 5 Momentum Score
            (_score_style(row[6], 75.0, 62.0, 48.0) if _sf(row[6]) is not None else QUALITY_BADGE_COLORS.get(str(row[6]).strip(), BLANK_STYLE)),  # 6 Entry Timing / LT Entry
            CHASING_RISK_COLORS.get(str(row[7]).strip(), BLANK_STYLE),                # 7 Chasing Risk
            INFO_SLATE,                                                               # 8 Signal Price
            (BLANK_STYLE if str(row[9]).strip() == "" else RED_ROSE),                 # 9 Stop-Loss
            (BLANK_STYLE if str(row[10]).strip() == "" else GREEN_MINT),              # 10 Target
            REF_SLATE,                                                                # 11 Nifty 50
            REF_SLATE,                                                                # 12 Nifty 500
            REGIME_COLORS.get(str(row[13]).strip(), INFO_SLATE),                      # 13 Regime
        ]
        for idx in range(14, 30):
            styles.append(_pos_neg_style(row[idx], 8.0, -5.0, bold_strong=True))
        out_txt = str(row[30]).strip()
        styles.append(QUALITY_BADGE_COLORS.get(out_txt, INFO_SLATE if out_txt else BLANK_STYLE))
        styled.append(styles)
    return styled


def build_dashboard_color_reqs(ws_id, padded, section_spans):
    """
    Color every non-banner, non-header cell across all sub-tables on Stock Dashboard.
    Uses `build_update_cells_reqs` per sub-table so the entire dashboard styles in <= 7 requests.
    """
    reqs = []

    def _emit_table(span_key, row_builder):
        s_idx, e_idx = section_spans.get(span_key, (0, 0))
        if e_idx <= s_idx:
            return
        style_rows = [row_builder(padded[rn]) for rn in range(s_idx, e_idx)]
        reqs.extend(build_update_cells_reqs(ws_id, s_idx, style_rows, chunk_rows=50))

    # 1. Market Overview table (4 cols)
    def _regime_row(row):
        metric = str(row[0]).strip()
        val_style = BLUE_SOFT
        if metric == "Market Regime":
            val_style = REGIME_COLORS.get(str(row[1]).strip(), AMBER_SOFT)
        elif "1M" in metric:
            val_style = _pos_neg_style(row[1], 3.0, -3.0, bold_strong=True)
        elif "Breadth" in metric:
            ad_str = str(row[1]).replace("A/D", "").strip()
            val_style = _tier_high_good(ad_str, 1.5, 1.1, 0.85)
        elif "Coverage" in metric:
            val_style = BLUE_BOLD
        return [("eef2f7", "1f4e78", True), val_style, REF_SLATE, INFO_SLATE]

    _emit_table("regime", _regime_row)

    # 2. Sector Rotation (6 cols: Sector Index | Sector Trend | 1W % | 1M % | 3M % | 1M RS vs Nifty 50)
    def _sector_row(row):
        tr = str(row[1]).strip()
        rs_s = _pos_neg_style(row[5], 2.5, -2.5, bold_strong=True)
        sec_badge = GREEN_MINT if (_sf(row[5]) or 0) > 0 else (RED_ROSE if (_sf(row[5]) or 0) < 0 else INFO_SLATE)
        return [
            (sec_badge[0], sec_badge[1], True),
            QUALITY_BADGE_COLORS.get(tr, INFO_SLATE),
            _pos_neg_style(row[2], 2.0, -2.0),
            _pos_neg_style(row[3], 4.0, -4.0),
            _pos_neg_style(row[4], 8.0, -6.0),
            rs_s,
        ]

    _emit_table("sector", _sector_row)

    # 3. Daily Priority — Swing (14 cols: Rank, Symbol, Industry, Classification, Swing Score, Mom Score, Entry Timing, Chasing Risk, RS Trend, Entry Zone, Stop-Loss, Target, R:R, Action / Reason)
    _emit_table("swing", lambda r: [
        ("f8fafc", "555555", True),
        _symbol_badge_from_score(r[4], 78.0, 64.0),
        ("eef2f7", "1f4e78", False),
        SWING_CLASS_COLORS.get(str(r[3]).strip(), INFO_SLATE),
        _score_style(r[4], 78.0, 64.0, 50.0),
        _score_style(r[5], 78.0, 62.0, 48.0),
        _score_style(r[6], 75.0, 62.0, 48.0),
        CHASING_RISK_COLORS.get(str(r[7]).strip(), NA_STYLE),
        QUALITY_BADGE_COLORS.get(str(r[8]).strip(), NA_STYLE),
        (AMBER_SOFT if str(r[9]).startswith("WAIT") else (NA_STYLE if _is_na(r[9]) else BLUE_SOFT)),
        (NA_STYLE if _is_na(r[10]) else RED_ROSE),
        (NA_STYLE if _is_na(r[11]) else GREEN_MINT),
        _tier_high_good(r[12], 2.5, 2.0, 1.5),
        _action_text_style(r[13]),
    ])

    # 4. Daily Priority — Long Term (12 cols: Rank, Symbol, Industry, LT Score, Classification, Business Health, Earnings Quality, Margin of Safety %, Valuation, Own Hist Val, LT Entry, LT Opportunity)
    _emit_table("longterm", lambda r: [
        ("f8fafc", "555555", True),
        _symbol_badge_from_score(r[3], 75.0, 62.0),
        ("eef2f7", "1f4e78", False),
        _score_style(r[3], 75.0, 62.0, 48.0),
        LT_CLASS_COLORS.get(str(r[4]).strip(), INFO_SLATE),
        QUALITY_BADGE_COLORS.get(str(r[5]).strip(), NA_STYLE),
        QUALITY_BADGE_COLORS.get(str(r[6]).strip(), NA_STYLE),
        _tier_high_good(r[7], 15.0, 5.0, -10.0),
        VALUATION_COLORS.get(str(r[8]).strip(), NA_STYLE),
        QUALITY_BADGE_COLORS.get(str(r[9]).strip(), NA_STYLE),
        QUALITY_BADGE_COLORS.get(str(r[10]).strip(), NA_STYLE),
        _action_text_style(r[11]),
    ])

    # 5. Watchlist — Breakouts, Early RS Weakness & Extended Pullbacks (8 cols)
    _emit_table("breakouts", lambda r: [
        _symbol_badge_from_score(r[2], 80.0, 65.0),
        ("eef2f7", "1f4e78", False),
        _score_style(r[2], 80.0, 65.0, 50.0),
        SWING_CLASS_COLORS.get(str(r[3]).strip(), INFO_SLATE),
        QUALITY_BADGE_COLORS.get(str(r[4]).strip(), NA_STYLE),
        ("f8fafc", "0d1b2a", True),
        _tier_low_good(r[6], 10.0, 16.0),
        _action_text_style(r[7]),
    ])

    # 6. Signal Performance Summary (12 cols)
    _emit_table("perf", lambda r: [
        ("eef2f7", "1f4e78", True),
        (SWING_CLASS_COLORS.get(str(r[1]).strip()) or LT_CLASS_COLORS.get(str(r[1]).strip()) or REGIME_COLORS.get(str(r[1]).strip()) or INFO_SLATE),
        REF_SLATE,
        _pos_neg_style(r[3], 5.0, -3.0),
        _pos_neg_style(r[4], 8.0, -5.0),
        _pos_neg_style(r[5], 10.0, -5.0),
        _pos_neg_style(r[6], 4.0, -4.0),
        _pos_neg_style(r[7], 4.0, -4.0),
        _tier_high_good(r[8], None, -5.0, -8.0),
        _tier_high_good(r[9], 12.0, 6.0, 2.0),
        _tier_low_good(r[10], 25.0, 45.0),
        _tier_high_good(r[11], 55.0, 35.0, 20.0),
    ])

    # 6. Stocks With Improving Scores (6 cols)
    _emit_table("improving", lambda r: [
        _symbol_badge_from_score(r[3], 80.0, 65.0),
        PURPLE_SOFT if str(r[1]).strip() == "Swing" else BLUE_SOFT,
        _score_style(r[2], 80.0, 65.0, 50.0),
        _score_style(r[3], 80.0, 65.0, 50.0),
        _pos_neg_style(r[4], 5.0, -5.0, bold_strong=True),
        SWING_CLASS_COLORS.get(str(r[5]).strip()) or LT_CLASS_COLORS.get(str(r[5]).strip()) or INFO_SLATE,
    ])

    # 7. Corporate Events & Risk Warnings (6 cols)
    def _event_row(r):
        verif = str(r[3]).strip()
        sev = str(r[4]).strip().upper()
        sev_style = (RED_SOFT[0], RED_SOFT[1], True) if sev == "HIGH" else (AMBER_SOFT if sev == "MEDIUM" else GREEN_SOFT)
        sum_style = RED_ROSE if sev == "HIGH" else (AMBER_WARM if sev == "MEDIUM" else GREEN_MINT)
        return [
            ("eef2f7", "0d1b2a", True),
            REF_SLATE,
            INFO_SLATE,
            BLUE_BOLD if "Confirmed" in verif else AMBER_SOFT,
            sev_style,
            sum_style,
        ]

    _emit_table("events", _event_row)
    return reqs
