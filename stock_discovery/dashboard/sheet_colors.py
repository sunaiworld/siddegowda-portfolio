"""
Cell-level color rules & compact `updateCells` batch builder for all 5 Stock Discovery tabs:
  1. Stock Dashboard
  2. Swing Scanner
  3. Long Term Scanner
  4. Stock Research
  5. Signal History

Uses the exact same soft-pastel palette as GITHUB DATA (bright/soft greens, amber, soft red,
blue, purple, and muted grey for N/A) and emits `updateCells` chunks of 50 rows so all
~500 NSE stocks x 35 columns color in < 3 API chunks instead of 17,000+ repeatCell calls.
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
    "Relative Strength Leader": ("c6efce", "276221", True),
    "Breakout Watch":           ("d9ead3", "0b8043", True),
    "Pullback Opportunity":     ("e8f0fe", "1967d2", True),
    "Consolidation":            ("fff2cc", "7f4f00", True),
    "No Clear Setup":           ("f1f1f1", "666666", False),
}

LT_CLASS_COLORS = {
    "Quality Compounders":           ("c6efce", "276221", True),
    "Undervalued Quality Companies": ("d9ead3", "0b8043", True),
    "Improving Businesses":          ("e8f0fe", "1967d2", True),
    "Earnings Acceleration":         ("f3e8fd", "6a1b9a", True),
    "Quality Watch":                 ("fff2cc", "7f4f00", True),
    "Weak / Deteriorating":          ("fde9d9", "c62828", True),
    "Insufficient Data":             ("f1f1f1", "666666", False),
}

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
    """Build `(bg, fg, bold)` matrix for all 37 columns of Swing Scanner (with Row # & Mkt Cap Cr)."""
    styled = []
    for row in data_rows:
        if sheet_formatter.is_mcap_section_row(row):
            styled.append(_section_banner_style_row(row, 37))
            continue
        score = row[4]
        cls = str(row[5]).strip()
        rs_sec = _sf(row[12])
        sec_tint = GREEN_MINT if (rs_sec is not None and rs_sec > 0) else (RED_ROSE if (rs_sec is not None and rs_sec < 0) else INFO_SLATE)
        styles = [
            ("f8fafc", "555555", False),                                              # 0 Row #
            _symbol_badge_from_score(score, 80.0, 65.0),                              # 1 Symbol
            sec_tint,                                                                 # 2 Industry
            _mcap_style(row[3]),                                                      # 3 Mkt Cap Cr
            _score_style(score, 80.0, 65.0, 50.0),                                    # 4 Swing Score
            SWING_CLASS_COLORS.get(cls, INFO_SLATE),                                  # 5 Classification
            _cmp_trend_style(row[6], row[15], row[16]),                               # 6 CMP
            _pos_neg_style(row[7], 3.0, -3.0),                                        # 7 1D %
            _pos_neg_style(row[8], 8.0, -8.0),                                        # 8 1M %
            _pos_neg_style(row[9], 15.0, -10.0),                                      # 9 3M %
            _pos_neg_style(row[10], 5.0, -5.0),                                       # 10 RS vs N50 (1M)
            _pos_neg_style(row[11], 8.0, -8.0),                                       # 11 RS vs N500 (3M)
            _pos_neg_style(row[12], 5.0, -5.0),                                       # 12 RS vs Sector (1M)
            sec_tint,                                                                 # 13 Sector Index
            _pos_neg_style(row[14], 5.0, -5.0),                                       # 14 % > 20 EMA
            _pos_neg_style(row[15], 5.0, -5.0),                                       # 15 % > 50 EMA
            _pos_neg_style(row[16], 10.0, -10.0),                                     # 16 % > 200 DMA
            _tier_high_good(row[17], None, -10.0, -25.0),                              # 17 % from 52W High
            _rsi_style(row[18]),                                                      # 18 RSI
            _pos_neg_style(row[19], 5.0, -5.0),                                       # 19 MACD Hist
            (GREEN_BRIGHT if (_sf(row[20]) or 0) >= 2.0 else (GREEN_SOFT if (_sf(row[20]) or 0) >= 1.4 else (BLUE_SOFT if (_sf(row[20]) or 0) >= 1.0 else (NA_STYLE if _is_na(row[20]) else ("f5f5f5", "555555", False))))),  # 20 Vol 1D/20D
            (GREEN_SOFT if (_sf(row[21]) or 0) >= 1.4 else (BLUE_SOFT if (_sf(row[21]) or 0) >= 1.1 else (NA_STYLE if _is_na(row[21]) else ("f5f5f5", "555555", False)))),  # 21 Vol 5D/20D
            _tier_high_good(row[22], 55.0, 40.0, 25.0),                               # 22 Delivery %
            (GREEN_SOFT if (_sf(row[23]) or 0) >= 50.0 else (BLUE_SOFT if (_sf(row[23]) or 0) >= 10.0 else (AMBER_SOFT if (_sf(row[23]) or 0) >= 3.0 else (NA_STYLE if _is_na(row[23]) else RED_SOFT)))),  # 23 Turnover (Cr)
            _tier_low_good(row[24], 2.5, 4.0),                                        # 24 ATR %
            _tier_low_good(row[25], 10.0, 16.0),                                      # 25 Base Tightness %
            (NA_STYLE if _is_na(row[26]) else BLUE_SOFT),                             # 26 Entry Zone
            (NA_STYLE if _is_na(row[27]) else RED_ROSE),                              # 27 Stop-Loss
            (NA_STYLE if _is_na(row[28]) else GREEN_MINT),                            # 28 Target
            _tier_high_good(row[29], 2.5, 2.0, 1.5),                                 # 29 R:R
            _score_style(row[30], 20.0, 15.0, 10.0),                                  # 30 RS Pts (25)
            _score_style(row[31], 16.0, 12.0, 8.0),                                   # 31 Trend Pts (20)
            _score_style(row[32], 15.0, 10.0, 6.0),                                   # 32 Vol Pts (20)
            _score_style(row[33], 12.0, 8.0, 5.0),                                    # 33 Brk Pts (15)
            _score_style(row[34], 8.0, 6.0, 4.0),                                     # 34 Liq Pts (10)
            _score_style(row[35], 8.0, 6.0, 4.0),                                     # 35 Mkt/Sec (10)
            CONFIDENCE_COLORS.get(str(row[36]).strip(), NA_STYLE),                    # 36 Confidence
        ]
        styled.append(styles)
    return styled


def style_longterm_scanner_rows(data_rows):
    """Build `(bg, fg, bold)` matrix for all 36 columns of Long Term Scanner (with Row #)."""
    styled = []
    for row in data_rows:
        if sheet_formatter.is_mcap_section_row(row):
            styled.append(_section_banner_style_row(row, 36))
            continue
        btype = str(row[3]).strip()
        lt_score = row[4]
        cls = str(row[5]).strip()
        vv = str(row[30]).strip()
        cmp_bg = GREEN_MINT if vv == "Undervalued" else (RED_ROSE if vv == "Expensive" else ("fdf9e3", "7f4f00", False))
        if _is_na(row[7]):
            cmp_bg = NA_STYLE
        fcf_s = str(row[20]).strip()
        fcf_style = GREEN_SOFT_B if fcf_s == "Yes" else (RED_SOFT if fcf_s == "No" else NA_STYLE)
        styles = [
            ("f8fafc", "555555", False),                                              # 0 Row #
            _symbol_badge_from_score(lt_score, 75.0, 62.0),                           # 1 Symbol
            ("eef2f7", "1f4e78", False),                                              # 2 Industry
            BUSINESS_TYPE_COLORS.get(btype, INFO_SLATE),                              # 3 Business Type
            _score_style(lt_score, 75.0, 62.0, 48.0),                                 # 4 LT Score
            LT_CLASS_COLORS.get(cls, INFO_SLATE),                                     # 5 Classification
            _mcap_style(row[6]),                                                      # 6 Mkt Cap Cr
            cmp_bg,                                                                   # 7 CMP
            _tier_high_good(row[8], 18.0, 10.0, 3.0),                                 # 8 Rev 3Y CAGR %
            _tier_high_good(row[9], 18.0, 10.0, 3.0),                                 # 9 Rev 5Y CAGR %
            _tier_high_good(row[10], 18.0, 10.0, 3.0),                                # 10 EBITDA 3Y %
            _tier_high_good(row[11], 18.0, 10.0, 3.0),                                # 11 PAT 3Y CAGR %
            _tier_high_good(row[12], 18.0, 10.0, 0.0),                                # 12 PAT 1Y YoY %
            _pos_neg_style(row[13], 5.0, -5.0),                                       # 13 Earn Accel %
            _tier_high_good(row[14], 22.0, 14.0, 8.0),                                # 14 ROCE 3Y %
            _tier_high_good(row[15], 20.0, 14.0, 9.0),                                # 15 ROE 3Y %
            _roa_style(row[16], btype),                                               # 16 ROA %
            _tier_high_good(row[17], 24.0, 14.0, 8.0),                                # 17 OPM %
            _pos_neg_style(row[18], 2.0, -2.0),                                       # 18 OPM Delta
            _tier_high_good(row[19], 1.0, 0.80, 0.55),                                # 19 CFO/PAT
            fcf_style,                                                                # 20 FCF Positive
            _tier_low_good(row[21], 0.5, 1.0),                                        # 21 Debt/Eq
            _tier_high_good(row[22], 8.0, 4.0, 2.0),                                  # 22 Int Cov
            _pe_style(row[23], row[24]),                                              # 23 PE
            (NA_STYLE if _is_na(row[24]) else REF_SLATE),                             # 24 Peer PE
            _pb_style(row[25], row[26]),                                              # 25 P/B
            (NA_STYLE if _is_na(row[26]) else REF_SLATE),                             # 26 Peer P/B
            _tier_low_good(row[27], 15.0, 25.0),                                      # 27 EV/EBITDA
            _fair_value_style(row[28], row[7]),                                       # 28 Fair Value
            _tier_high_good(row[29], 20.0, 5.0, -10.0),                               # 29 Upside %
            VALUATION_COLORS.get(vv, NA_STYLE),                                       # 30 Valuation
            _tier_high_good(row[31], 60.0, 45.0, 25.0),                               # 31 Promoter %
            _tier_high_good(row[32], 25.0, 15.0, 5.0),                                # 32 Inst %
            (NA_STYLE if _is_na(row[33]) else INFO_SLATE),                            # 33 Reporting Period
            _tier_high_good(row[34], 85.0, 65.0, 45.0),                               # 34 Fund Coverage %
            CONFIDENCE_COLORS.get(str(row[35]).strip(), NA_STYLE),                    # 35 Confidence
        ]
        styled.append(styles)
    return styled


def style_stock_research_rows(data_rows):
    """Build `(bg, fg, bold)` matrix for all 30 columns of Stock Research."""
    styled = []
    for row in data_rows:
        sw_sc = row[5]
        lt_sc = row[7]
        best_sc = max((_sf(sw_sc) or 0.0), (_sf(lt_sc) or 0.0))
        vv = str(row[25]).strip()
        cmp_bg = GREEN_MINT if vv == "Undervalued" else (RED_ROSE if vv == "Expensive" else ("f8fafc", "0d1b2a", True))
        if _is_na(row[4]):
            cmp_bg = NA_STYLE
        styles = [
            _symbol_badge_from_score(best_sc, 80.0, 65.0),                            # 0 Symbol
            INFO_SLATE,                                                               # 1 Company
            ("eef2f7", "1f4e78", False),                                              # 2 Industry
            _mcap_style(row[3]),                                                      # 3 Mkt Cap Cr
            cmp_bg,                                                                   # 4 CMP
            _score_style(sw_sc, 80.0, 65.0, 50.0),                                    # 5 Swing Score
            SWING_CLASS_COLORS.get(str(row[6]).strip(), NA_STYLE),                    # 6 Swing Setup
            _score_style(lt_sc, 75.0, 62.0, 48.0),                                    # 7 LT Score
            LT_CLASS_COLORS.get(str(row[8]).strip(), NA_STYLE),                       # 8 LT Classification
            _pos_neg_style(row[9], 8.0, -8.0),                                        # 9 RS vs N500 (3M)
            _tier_high_good(row[10], 55.0, 40.0, 25.0),                               # 10 Delivery %
            (NA_STYLE if _is_na(row[11]) else BLUE_SOFT),                             # 11 Entry Zone
            (NA_STYLE if _is_na(row[12]) else RED_ROSE),                              # 12 Stop-Loss
            (NA_STYLE if _is_na(row[13]) else GREEN_MINT),                            # 13 Target
            _tier_high_good(row[14], 2.5, 2.0, 1.5),                                  # 14 R:R
            _tier_high_good(row[15], 18.0, 10.0, 3.0),                                # 15 Rev 3Y %
            _tier_high_good(row[16], 18.0, 10.0, 3.0),                                # 16 PAT 3Y %
            _tier_high_good(row[17], 22.0, 14.0, 8.0),                                # 17 ROCE %
            _tier_high_good(row[18], 20.0, 14.0, 9.0),                                # 18 ROE %
            _tier_low_good(row[19], 0.5, 1.0),                                        # 19 Debt/Eq
            _tier_high_good(row[20], 1.0, 0.80, 0.55),                                # 20 CFO/PAT
            _pe_style(row[21], row[22]),                                              # 21 PE
            (NA_STYLE if _is_na(row[22]) else REF_SLATE),                             # 22 Peer PE
            _fair_value_style(row[23], row[4]),                                       # 23 Fair Value
            _tier_high_good(row[24], 20.0, 5.0, -10.0),                               # 24 Upside %
            VALUATION_COLORS.get(vv, NA_STYLE),                                       # 25 Valuation
            _events_text_style(row[26]),                                              # 26 Recent Events & Warnings
            (NA_STYLE if _is_na(row[27]) else INFO_SLATE),                            # 27 Reporting Period
            CONFIDENCE_COLORS.get(str(row[28]).strip(), NA_STYLE),                    # 28 Price Conf
            CONFIDENCE_COLORS.get(str(row[29]).strip(), NA_STYLE),                    # 29 Fund Conf
        ]
        styled.append(styles)
    return styled


def style_signal_history_rows(data_rows):
    """Build `(bg, fg, bold)` matrix for all 16 columns of Signal History."""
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
            INFO_SLATE,                                                               # 5 Signal Price
            REF_SLATE,                                                                # 6 Benchmark Price (Nifty 50)
            REGIME_COLORS.get(str(row[7]).strip(), INFO_SLATE),                       # 7 Regime
        ]
        for idx in range(8, 16):
            styles.append(_pos_neg_style(row[idx], 8.0, -5.0, bold_strong=True))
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

    # 2. Sector Rotation (5 cols: Sector Index | 1W % | 1M % | 3M % | 1M RS vs Nifty 50)
    def _sector_row(row):
        rs_s = _pos_neg_style(row[4], 2.5, -2.5, bold_strong=True)
        sec_badge = GREEN_MINT if (_sf(row[4]) or 0) > 0 else (RED_ROSE if (_sf(row[4]) or 0) < 0 else INFO_SLATE)
        return [
            (sec_badge[0], sec_badge[1], True),
            _pos_neg_style(row[1], 2.0, -2.0),
            _pos_neg_style(row[2], 4.0, -4.0),
            _pos_neg_style(row[3], 8.0, -6.0),
            rs_s,
        ]

    _emit_table("sector", _sector_row)

    # 3. Top Swing Opportunities (12 cols)
    _emit_table("swing", lambda r: [
        _symbol_badge_from_score(r[2], 80.0, 65.0),
        ("eef2f7", "1f4e78", False),
        _score_style(r[2], 80.0, 65.0, 50.0),
        SWING_CLASS_COLORS.get(str(r[3]).strip(), INFO_SLATE),
        ("f8fafc", "0d1b2a", True),
        _pos_neg_style(r[5], 8.0, -8.0),
        _tier_high_good(r[6], 2.0, 1.4, 1.0),
        _tier_high_good(r[7], 55.0, 40.0, 25.0),
        (NA_STYLE if _is_na(r[8]) else BLUE_SOFT),
        (NA_STYLE if _is_na(r[9]) else RED_ROSE),
        (NA_STYLE if _is_na(r[10]) else GREEN_MINT),
        _tier_high_good(r[11], 2.5, 2.0, 1.5),
    ])

    # 4. Top Long-Term Opportunities (14 cols)
    _emit_table("longterm", lambda r: [
        _symbol_badge_from_score(r[2], 75.0, 62.0),
        ("eef2f7", "1f4e78", False),
        _score_style(r[2], 75.0, 62.0, 48.0),
        LT_CLASS_COLORS.get(str(r[3]).strip(), INFO_SLATE),
        ("f8fafc", "0d1b2a", True),
        _tier_high_good(r[5], 18.0, 10.0, 3.0),
        _tier_high_good(r[6], 18.0, 10.0, 3.0),
        _tier_high_good(r[7], 22.0, 14.0, 8.0),
        _tier_high_good(r[8], 20.0, 14.0, 9.0),
        _pe_style(r[9], r[10]),
        (NA_STYLE if _is_na(r[10]) else REF_SLATE),
        _tier_high_good(r[11], 20.0, 5.0, -10.0),
        VALUATION_COLORS.get(str(r[12]).strip(), NA_STYLE),
        CONFIDENCE_COLORS.get(str(r[13]).strip(), NA_STYLE),
    ])

    # 5. Approaching Breakouts & Consolidation Watch (8 cols)
    _emit_table("breakouts", lambda r: [
        _symbol_badge_from_score(r[2], 80.0, 65.0),
        ("eef2f7", "1f4e78", False),
        _score_style(r[2], 80.0, 65.0, 50.0),
        SWING_CLASS_COLORS.get(str(r[3]).strip(), INFO_SLATE),
        ("f8fafc", "0d1b2a", True),
        _tier_high_good(r[5], None, -10.0, -25.0),
        _tier_low_good(r[6], 10.0, 16.0),
        (GREEN_SOFT if (_sf(r[7]) or 0) >= 1.4 else (BLUE_SOFT if (_sf(r[7]) or 0) >= 1.1 else ("f5f5f5", "555555", False))),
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
