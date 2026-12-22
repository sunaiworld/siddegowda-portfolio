import os
import json
import time
import logging
import statistics
import requests
import math
from datetime import datetime, date, timezone
from concurrent.futures import ThreadPoolExecutor, as_completed
import numpy as np
import pandas as pd
import yfinance as yf
import gspread
from google.oauth2.service_account import Credentials
import fund_cache

import portfolio_analytics

from news_engine.sources import google_news_rss
from news_engine import classifier

log = logging.getLogger("portfolio")

from config import *
from profiler import profiler



# ══════════════════════════════════════════════
# WRITE A GITHUB-DATA-STYLE TAB
# Generic writer reused for "GITHUB DATA" and any
# watchlist tab (e.g. "Future Buy") — identical layout,
# sorting-ready columns, search/filter-friendly headers,
# styling, and coloring rules.
# ══════════════════════════════════════════════

TECHNICAL_SETUP_COLORS = {
    "🟣 Breakout":      ("e1d5f7", "6a1b9a"),
    "🟢 Tight Base":    ("d9ead3", "0b8043"),
    "🔵 Pullback":      ("d9eaf7", "1565c0"),
    "🔴 Extended":      ("fde9d9", "c62828"),
    "🟡 Consolidating": ("fff2cc", "7f4f00"),
    "🟠 Volatile":      ("fce8b2", "7f4f00"),
    "⚪ Unknown":       ("f1f1f1", "666666"),
}


TREND_COLORS = {
    "Strong Uptrend":   ("c6efce", "276221"),
    "Uptrend":          ("d9ead3", "0b8043"),
    "Weak Uptrend":     ("ebf3e8", "0b8043"),
    "Neutral":          ("f3f3f3", "555555"),
    "Weak Downtrend":   ("fef3c7", "92400e"),
    "Downtrend":        ("fde9d9", "c62828"),
    "Strong Downtrend": ("fce5cd", "b45309"),
}


# ══════════════════════════════════════════════
# GITHUB DATA ROW-LEVEL PALETTES
# Single source of truth for write_github_data()'s Final Action /
# Buying Zone / Buy-Sell Price Range cell colours — used by GITHUB DATA
# and (via the same write_github_data() call) Future Buy. Moved here
# from github_data_builder.py so they're inspectable/reusable instead
# of living inline inside one function.
#
# NOTE: these are deliberately namespaced GITHUB_DATA_* and are separate
# from color_action_signal()'s own ACTION_COLORS below (Portfolio Signal
# palette) and from growth_screener_builder.py / history_tracker.py's
# local ACTION_COLORS — those use different colour/threshold choices for
# their own tabs and are intentionally left as-is.
# ══════════════════════════════════════════════
GITHUB_DATA_ACTION_COLORS = {
    "STRONG BUY":  ("c6efce", "276221"),  # strong green — light
    "BUY":         ("d9ead3", "0b8043"),  # light green
    "ACCUMULATE":  ("ebf3e8", "0b8043"),  # very light green
    "HOLD":        ("fff2cc", "7f4f00"),
    "WATCH":       ("fce8b2", "7f4f00"),
    "AVOID":       ("fde9d9", "c62828"),
    "SELL":        ("fce5cd", "b45309"),  # light orange — not dark red+white
}

GITHUB_DATA_BUYING_ZONE_COLORS = {
    "🟢🟢 ADD AGGRESSIVELY": ("c6efce", "276221"),  # strong light green
    "🟢 ACCUMULATE":         ("d9ead3", "0b8043"),  # light green
    "🟡 SMALL BUY":          ("fef3c7", "92400e"),  # light amber
    "🔎 INVESTIGATE WHY":    ("fce5cd", "b45309"),  # light orange — not dark red/saturated
    "❌ WAIT":               ("fde9d9", "c62828"),  # light red/pink
}

# Light-tint colour map for Buy/Sell Price Range — keyed by buying zone,
# defined once, reused per row.
GITHUB_DATA_PRICE_RANGE_LIGHT_COLORS = {
    "🟢🟢 ADD AGGRESSIVELY": ("c8f5dc", "0b5e2a"),
    "🔎 INVESTIGATE WHY":    ("fde3cc", "b84000"),
    "🟢 ACCUMULATE":         ("eaf5e8", "0b5e2a"),
    "🟡 SMALL BUY":          ("fdf9e3", "7f4f00"),
    "❌ WAIT":               ("fef2f0", "c62828"),
}

VALUATION_ASSESSMENT_COLORS = {
    "Deeply Undervalued":   ("c6efce", "276221"),
    "Undervalued":          ("d9ead3", "0b8043"),
    "Fairly Valued":        ("fff2cc", "7f4f00"),
    "Overvalued":           ("fde9d9", "c62828"),
    "Extremely Overvalued": ("f4cccc", "990000"),
    "Cannot Determine":     ("f1f1f1", "666666"),
}

VOLATILITY_ASSESSMENT_COLORS = {
    "Low Volatility":      ("d9ead3", "0b8043"),
    "Moderate Volatility": ("e8f0fe", "1967d2"),
    "High Volatility":     ("fef3c7", "92400e"),
    "Extreme Volatility":  ("fde9d9", "c62828"),
    "Cannot Determine":    ("f1f1f1", "666666"),
}

LONG_TERM_STATUS_COLORS = {
    "Strong + Attractive": ("c6efce", "276221"),
    "Strong + Fair":       ("d9ead3", "0b8043"),
    "Strong + Expensive":  ("fff2cc", "7f4f00"),
    "Weak":                ("fde9d9", "c62828"),
    "Deteriorating":       ("f4cccc", "990000"),
    "N/A":                 ("f1f1f1", "666666"),
}

SWING_STATUS_COLORS = {
    "Strong Momentum":      ("c6efce", "276221"),
    "Potential Breakout":   ("d9ead3", "0b8043"),
    "Improving Momentum":   ("e8f0fe", "1967d2"),
    "Consolidation":        ("fff2cc", "7f4f00"),
    "Weakening Momentum":   ("fce5cd", "b45309"),
    "Downtrend":            ("fde9d9", "c62828"),
    "No Clear Opportunity": ("f1f1f1", "666666"),
}

GITHUB_DATA_V2_ACTION_COLORS = {
    "Research Now": ("c6efce", "276221"),
    "Watch":        ("fef3c7", "92400e"),
    "Ignore":       ("f1f1f1", "555555"),
    "Avoid":        ("fde9d9", "c62828"),
}

GITHUB_DATA_V2_REASON_LIGHT_COLORS = {
    "Research Now": ("eaf5e8", "0b5e2a"),
    "Watch":        ("fdf9e3", "7f4f00"),
    "Ignore":       ("f5f5f5", "555555"),
    "Avoid":        ("fef2f0", "c62828"),
}

CHANGED_TODAY_COLORS = {
    "Yes": ("fce8b2", "7f4f00"),
    "No":  ("f5f5f5", "757575"),
}


# ══════════════════════════════════════════════
# FORMAT HELPERS
# ══════════════════════════════════════════════
def indian_cr(value):
    try:
        val = int(round(float(value)))
        if val == 0: return ""
        s = str(val)
        if len(s) <= 3: return f"₹{s} Cr"
        last3 = s[-3:]; rest = s[:-3]; parts = []
        while len(rest) > 2:
            parts.append(rest[-2:]); rest = rest[:-2]
        if rest: parts.append(rest)
        parts.reverse()
        return "₹" + ",".join(parts) + "," + last3 + " Cr"
    except:
        return ""


def hex_rgb(h):
    h = h.lstrip("#")
    return {"red": int(h[0:2], 16) / 255, "green": int(h[2:4], 16) / 255, "blue": int(h[4:6], 16) / 255}


def color_cell_req(sheet_id, row_idx, col_idx, bg, fg, bold=True, font_size=None):
    fmt = {
        "backgroundColor": hex_rgb(bg),
        "textFormat": {"foregroundColor": hex_rgb(fg), "bold": bold}
    }
    if font_size:
        fmt["textFormat"]["fontSize"] = font_size
        
    return {
        "repeatCell": {
            "range": {
                "sheetId": sheet_id,
                "startRowIndex": row_idx, "endRowIndex": row_idx + 1,
                "startColumnIndex": col_idx, "endColumnIndex": col_idx + 1
            },
            "cell": {"userEnteredFormat": fmt},
            "fields": "userEnteredFormat.backgroundColor,userEnteredFormat.textFormat"
        }
    }
def clear_all_formatting_reqs(ws_id):
    """Reset every cell's formatting to default across the whole sheet.
    ws.clear() only wipes values, not backgrounds/borders/fonts — call
    this first so no formatting survives from a previous schema/writer.
    Also unmerges every cell first: a leftover merge from a previous run
    (e.g. one written with a different column count) otherwise survives
    ws.clear()/repeatCell and makes the next mergeCells request fail with
    "You must select all cells in a merged range to merge or unmerge them"
    whenever this run's group-header ranges don't line up with the old
    merge boundaries exactly."""
    return [{
        "unmergeCells": {
            "range": {"sheetId": ws_id}
        }
    }, {
        "repeatCell": {
            "range": {"sheetId": ws_id},
            "cell": {"userEnteredFormat": {}},
            "fields": "userEnteredFormat"
        }
    }]

def get_group_header_merge_reqs(ws_id, group_ranges, frozen_cols=0, row_idx=0):
    """group_ranges: list of (start_col_idx, end_col_idx_inclusive, label).
    Merges each group's columns in row_idx and styles that row as a
    dark-blue banner sitting above the normal column-name header row.
    frozen_cols: number of frozen columns (matches freeze_cols passed to
    get_structural_format_reqs for the same sheet). The Sheets API refuses
    to merge a range that spans across the frozen/non-frozen boundary, so
    any group crossing it is merged as two pieces: the lone frozen cell
    (left as-is, no merge needed for a single cell) and the remaining
    unfrozen columns (merged, carries the label)."""
    reqs = []
    for start_col, end_col, label in group_ranges:
        merge_start = frozen_cols if (start_col < frozen_cols <= end_col) else start_col
        if end_col > merge_start:
            reqs.append({
                "mergeCells": {
                    "range": {
                        "sheetId": ws_id,
                        "startRowIndex": row_idx, "endRowIndex": row_idx + 1,
                        "startColumnIndex": merge_start, "endColumnIndex": end_col + 1
                    },
                    "mergeType": "MERGE_ALL"
                }
            })
    last_col = group_ranges[-1][1] + 1
    reqs.append({
        "repeatCell": {
            "range": {"sheetId": ws_id, "startRowIndex": row_idx, "endRowIndex": row_idx + 1,
                      "startColumnIndex": 0, "endColumnIndex": last_col},
            "cell": {"userEnteredFormat": {
                "backgroundColor": hex_rgb("1f4e78"),
                "textFormat": {"foregroundColor": hex_rgb("ffffff"), "bold": True, "fontSize": 9},
                "horizontalAlignment": "CENTER", "verticalAlignment": "MIDDLE",
                "wrapStrategy": "WRAP"
            }},
            "fields": "userEnteredFormat"
        }
    })
    reqs.append({
        "updateDimensionProperties": {
            "range": {"sheetId": ws_id, "dimension": "ROWS", "startIndex": row_idx, "endIndex": row_idx + 1},
            "properties": {"pixelSize": 30}, "fields": "pixelSize"
        }
    })
    return reqs

def get_group_header_color_reqs(ws_id, group_ranges, frozen_cols=0, row_idx=0):
    """
    Apply differentiated colors to each group header in row_idx.
    Subtle pastel palette to visually distinguish group boundaries.
    group_ranges: list of (start_col_idx, end_col_idx_inclusive, label)
    """
    # Pastel color palette for 8 groups: (background, text)
    GROUP_COLORS = [
        ("cfe2f3", "1f4e78"),  # Group 1: light blue
        ("e2d7f3", "5b2c6f"),  # Group 2: light purple
        ("fef5d9", "7f6000"),  # Group 3: light yellow
        ("d9f0d3", "1b5e20"),  # Group 4: light green
        ("d0e8e8", "004d40"),  # Group 5: light teal
        ("ffe8d1", "b8860b"),  # Group 6: light orange
        ("e8e8f0", "424242"),  # Group 7: light blue-grey
        ("f3e5f5", "6a1b9a"),  # Group 8: light lavender
    ]
    
    reqs = []
    for idx, (start_col, end_col, label) in enumerate(group_ranges):
        if idx >= len(GROUP_COLORS):
            # Fallback to default dark blue if more than 8 groups
            bg_color = "1f4e78"
            fg_color = "ffffff"
        else:
            bg_color, fg_color = GROUP_COLORS[idx]
        
        # Determine merge start (accounting for frozen columns)
        merge_start = frozen_cols if (start_col < frozen_cols <= end_col) else start_col
        
        # Apply color to the full group range (will show in merged cells)
        reqs.append({
            "repeatCell": {
                "range": {
                    "sheetId": ws_id,
                    "startRowIndex": row_idx, "endRowIndex": row_idx + 1,
                    "startColumnIndex": start_col, "endColumnIndex": end_col + 1
                },
                "cell": {"userEnteredFormat": {
                    "backgroundColor": hex_rgb(bg_color),
                    "textFormat": {"foregroundColor": hex_rgb(fg_color), "bold": True, "fontSize": 9},
                    "horizontalAlignment": "CENTER", "verticalAlignment": "MIDDLE",
                    "wrapStrategy": "WRAP"
                }},
                "fields": "userEnteredFormat"
            }
        })
    
    return reqs

def get_structural_format_reqs(ws_id, num_rows, num_cols, widths=None, freeze_rows=1, freeze_cols=1, header_row_idx=0):
    profiler.increment("Formatting operations")
    reqs = []
    # Header format (column-name row — may sit at row 0 or lower if a
    # merged group-header row is stacked above it)
    reqs.append({
        "repeatCell": {
            "range": {"sheetId": ws_id, "startRowIndex": header_row_idx, "endRowIndex": header_row_idx + 1,
                      "startColumnIndex": 0, "endColumnIndex": num_cols},
            "cell": {"userEnteredFormat": {
                "backgroundColor": hex_rgb("0d1b2a"),
                "textFormat": {"foregroundColor": hex_rgb("ffffff"), "bold": True, "fontSize": 8},
                "verticalAlignment": "MIDDLE", "wrapStrategy": "WRAP"
            }},
            "fields": "userEnteredFormat"
        }
    })
    # Freeze row/col
    reqs.append({
        "updateSheetProperties": {
            "properties": {"sheetId": ws_id, "gridProperties": {"frozenRowCount": freeze_rows, "frozenColumnCount": freeze_cols}},
            "fields": "gridProperties.frozenRowCount,gridProperties.frozenColumnCount"
        }
    })
    # Row height for header row
    reqs.append({
        "updateDimensionProperties": {
            "range": {"sheetId": ws_id, "dimension": "ROWS", "startIndex": header_row_idx, "endIndex": header_row_idx + 1},
            "properties": {"pixelSize": 50}, "fields": "pixelSize"
        }
    })
    # Column widths
    if widths:
        reqs += [{"updateDimensionProperties": {
            "range": {"sheetId": ws_id, "dimension": "COLUMNS", "startIndex": i, "endIndex": i + 1},
            "properties": {"pixelSize": w}, "fields": "pixelSize"
        }} for i, w in enumerate(widths)]

    # Alternating row colors — start right after the header row
    data_start = header_row_idx + 1
    for i in range(num_rows):
        rn = data_start + i
        alt = "f8f9fa" if i % 2 == 0 else "ffffff"
        reqs.append({"repeatCell": {
            "range": {"sheetId": ws_id, "startRowIndex": rn, "endRowIndex": rn + 1,
                      "startColumnIndex": 0, "endColumnIndex": num_cols},
            "cell": {"userEnteredFormat": {"backgroundColor": hex_rgb(alt)}},
            "fields": "userEnteredFormat.backgroundColor"
        }})
    return reqs

def get_currency_format_reqs(ws_id, start_row, end_row, start_col, end_col):
    return [{
        "repeatCell": {
            "range": {"sheetId": ws_id, "startRowIndex": start_row, "endRowIndex": end_row,
                      "startColumnIndex": start_col, "endColumnIndex": end_col},
            "cell": {"userEnteredFormat": {"numberFormat": {"type": "CURRENCY", "pattern": '"₹"#,##0.00'}}},
            "fields": "userEnteredFormat.numberFormat"
        }
    }]

def get_percentage_format_reqs(ws_id, start_row, end_row, start_col, end_col):
    return [{
        "repeatCell": {
            "range": {"sheetId": ws_id, "startRowIndex": start_row, "endRowIndex": end_row,
                      "startColumnIndex": start_col, "endColumnIndex": end_col},
            "cell": {"userEnteredFormat": {"numberFormat": {"type": "NUMBER", "pattern": '0.00"%"'}}},
            "fields": "userEnteredFormat.numberFormat"
        }
    }]

def get_true_percentage_format_reqs(ws_id, start_row, end_row, start_col, end_col):
    return [{
        "repeatCell": {
            "range": {"sheetId": ws_id, "startRowIndex": start_row, "endRowIndex": end_row,
                      "startColumnIndex": start_col, "endColumnIndex": end_col},
            "cell": {"userEnteredFormat": {"numberFormat": {"type": "PERCENTAGE", "pattern": "0.00%"}}},
            "fields": "userEnteredFormat.numberFormat"
        }
    }]

def get_number_format_reqs(ws_id, start_row, end_row, start_col, end_col, pattern="#,##0"):
    return [{
        "repeatCell": {
            "range": {"sheetId": ws_id, "startRowIndex": start_row, "endRowIndex": end_row,
                      "startColumnIndex": start_col, "endColumnIndex": end_col},
            "cell": {"userEnteredFormat": {"numberFormat": {"type": "NUMBER", "pattern": pattern}}},
            "fields": "userEnteredFormat.numberFormat"
        }
    }]

def color_positive_negative(ws_id, rn, col_idx, val):
    try:
        val_f = float(val)
        if val_f > 0:
            return color_cell_req(ws_id, rn, col_idx, "d9ead3", "0b8043", bold=False)
        elif val_f < 0:
            return color_cell_req(ws_id, rn, col_idx, "fde9d9", "c62828", bold=False)
        else:
            return color_cell_req(ws_id, rn, col_idx, "f1f1f1", "666666", bold=False)
    except:
        return None

def color_action_signal(ws_id, rn, col_idx, action):
    # Combines GITHUB DATA Final Action colors and Portfolio Signal colors
    ACTION_COLORS = {
        # GITHUB DATA
        "STRONG BUY":  ("00c853", "ffffff"),
        "BUY":         ("0b8043", "ffffff"),
        "ACCUMULATE":  ("d9ead3", "0b8043"),
        "HOLD":        ("d9ead3", "0b8043"),
        "WATCH":       ("fce8b2", "7f4f00"),
        "AVOID":       ("fde9d9", "c62828"),
        "SELL":        ("cc0000", "ffffff"),
        # Portfolio Signals
        "BUY MORE":          ("e8f0fe", "1967d2"),
        "TARGET HIT - TRIM": ("d9ead3", "0b8043"),
        "SELL - SL HIT":     ("fde9d9", "c62828"),
    }
    if action in ACTION_COLORS:
        bg, fg = ACTION_COLORS[action]
        return color_cell_req(ws_id, rn, col_idx, bg, fg, bold=False)
    return None

def get_weight_gradient_rule(ws_id, start_row, end_row, col_idx):
    return {
        "addConditionalFormatRule": {
            "rule": {
                "ranges": [{
                    "sheetId": ws_id,
                    "startRowIndex": start_row,
                    "endRowIndex": end_row,
                    "startColumnIndex": col_idx,
                    "endColumnIndex": col_idx + 1
                }],
                "gradientRule": {
                    "minpoint": {
                        "color": {"red": 0.34, "green": 0.73, "blue": 0.54},
                        "type": "NUMBER",
                        "value": "0"
                    },
                    "midpoint": {
                        "color": {"red": 1.0, "green": 0.88, "blue": 0.51},
                        "type": "NUMBER",
                        "value": "2.5"
                    },
                    "maxpoint": {
                        "color": {"red": 0.9, "green": 0.49, "blue": 0.45},
                        "type": "NUMBER",
                        "value": "5"
                    }
                }
            },
            "index": 0
        }
    }


def col_letter(col_idx):
    """Converts 0-based column index to letter (0 -> 'A', 25 -> 'Z', 26 -> 'AA', etc.)"""
    result = ""
    col_idx += 1
    while col_idx > 0:
        col_idx, remainder = divmod(col_idx - 1, 26)
        result = chr(65 + remainder) + result
    return result


def get_continuous_green_to_red_rgb(val, min_val=0.1, max_val=5.0):
    """
    Interpolates smoothly from Green (at min_val=0.1) through Yellow (at midpoint 2.55)
    to Red (at max_val=5.0).
    0% or None/empty is treated sensibly as neutral (returns None, None).
    Values > max_val return solid Red.
    """
    if val is None or val <= 0:
        return None, None
    if val > max_val:
        return "fde9d9", "c62828"
    
    # Clamp between min_val and max_val
    t = max(0.0, min(1.0, (val - min_val) / (max_val - min_val)))
    # Green: #d9ead3 (217, 234, 211), Yellow: #fff2cc (255, 242, 204), Red: #fde9d9 (253, 233, 217)
    if t < 0.5:
        sub_t = t / 0.5
        r = int(217 + (255 - 217) * sub_t)
        g = int(234 + (242 - 234) * sub_t)
        b = int(211 + (204 - 211) * sub_t)
        fg = "0b8043" if t < 0.25 else "7f4f00"
    else:
        sub_t = (t - 0.5) / 0.5
        r = int(255 + (253 - 255) * sub_t)
        g = int(242 + (233 - 242) * sub_t)
        b = int(204 + (217 - 204) * sub_t)
        fg = "7f4f00" if t < 0.75 else "c62828"
        
    bg_hex = f"{r:02x}{g:02x}{b:02x}"
    return bg_hex, fg


def get_invested_value_cf_rules(ws_id, start_row, end_row, invested_col_idx, value_col_idx):
    """
    Returns Google Sheets addConditionalFormatRule requests for Invested and Value columns.
    Compares Invested vs Value:
    - If Value > Invested: Value = Green, Invested = Red
    - If Invested > Value: Invested = Green, Value = Red
    - If Equal: neutral
    """
    i_letter = col_letter(invested_col_idx)
    v_letter = col_letter(value_col_idx)
    first_row_num = start_row + 1
    
    green_bg = hex_rgb("d9ead3")
    green_fg = hex_rgb("0b8043")
    red_bg = hex_rgb("fde9d9")
    red_fg = hex_rgb("c62828")
    
    return [
        # Value column: Green when Value > Invested
        {
            "addConditionalFormatRule": {
                "rule": {
                    "ranges": [{"sheetId": ws_id, "startRowIndex": start_row, "endRowIndex": end_row, "startColumnIndex": value_col_idx, "endColumnIndex": value_col_idx + 1}],
                    "booleanRule": {
                        "condition": {
                            "type": "CUSTOM_FORMULA",
                            "values": [{"userEnteredValue": f"=AND(ISNUMBER({v_letter}{first_row_num}), ISNUMBER({i_letter}{first_row_num}), {v_letter}{first_row_num}>{i_letter}{first_row_num})"}]
                        },
                        "format": {"backgroundColor": green_bg, "textFormat": {"foregroundColor": green_fg}}
                    }
                },
                "index": 0
            }
        },
        # Value column: Red when Value < Invested
        {
            "addConditionalFormatRule": {
                "rule": {
                    "ranges": [{"sheetId": ws_id, "startRowIndex": start_row, "endRowIndex": end_row, "startColumnIndex": value_col_idx, "endColumnIndex": value_col_idx + 1}],
                    "booleanRule": {
                        "condition": {
                            "type": "CUSTOM_FORMULA",
                            "values": [{"userEnteredValue": f"=AND(ISNUMBER({v_letter}{first_row_num}), ISNUMBER({i_letter}{first_row_num}), {v_letter}{first_row_num}<{i_letter}{first_row_num})"}]
                        },
                        "format": {"backgroundColor": red_bg, "textFormat": {"foregroundColor": red_fg}}
                    }
                },
                "index": 1
            }
        },
        # Invested column: Green when Invested > Value
        {
            "addConditionalFormatRule": {
                "rule": {
                    "ranges": [{"sheetId": ws_id, "startRowIndex": start_row, "endRowIndex": end_row, "startColumnIndex": invested_col_idx, "endColumnIndex": invested_col_idx + 1}],
                    "booleanRule": {
                        "condition": {
                            "type": "CUSTOM_FORMULA",
                            "values": [{"userEnteredValue": f"=AND(ISNUMBER({i_letter}{first_row_num}), ISNUMBER({v_letter}{first_row_num}), {i_letter}{first_row_num}>{v_letter}{first_row_num})"}]
                        },
                        "format": {"backgroundColor": green_bg, "textFormat": {"foregroundColor": green_fg}}
                    }
                },
                "index": 2
            }
        },
        # Invested column: Red when Invested < Value
        {
            "addConditionalFormatRule": {
                "rule": {
                    "ranges": [{"sheetId": ws_id, "startRowIndex": start_row, "endRowIndex": end_row, "startColumnIndex": invested_col_idx, "endColumnIndex": invested_col_idx + 1}],
                    "booleanRule": {
                        "condition": {
                            "type": "CUSTOM_FORMULA",
                            "values": [{"userEnteredValue": f"=AND(ISNUMBER({i_letter}{first_row_num}), ISNUMBER({v_letter}{first_row_num}), {i_letter}{first_row_num}<{v_letter}{first_row_num})"}]
                        },
                        "format": {"backgroundColor": red_bg, "textFormat": {"foregroundColor": red_fg}}
                    }
                },
                "index": 3
            }
        }
    ]


def get_not_gt_5pct_gradient_rules(ws_id, start_row, end_row, col_idx):
    """
    Returns Google Sheets conditional format rules for Not > 5%:
    - Blank or <= 0: Neutral / default (not green)
    - > 5.0%: Bold Red clearly indicating >5%
    - 0.1% to 5.0%: Continuous colour scale from Green (0.1%) to Red (5.0%)
    """
    rng = [{"sheetId": ws_id, "startRowIndex": start_row, "endRowIndex": end_row, "startColumnIndex": col_idx, "endColumnIndex": col_idx + 1}]
    white_bg = {"red": 1.0, "green": 1.0, "blue": 1.0}
    red_bg = hex_rgb("fde9d9")
    red_fg = hex_rgb("c62828")
    
    return [
        # 1. Blank cells neutral
        {
            "addConditionalFormatRule": {
                "rule": {
                    "ranges": rng,
                    "booleanRule": {
                        "condition": {"type": "BLANK"},
                        "format": {"backgroundColor": white_bg}
                    }
                },
                "index": 0
            }
        },
        # 2. Cells <= 0 neutral (not green)
        {
            "addConditionalFormatRule": {
                "rule": {
                    "ranges": rng,
                    "booleanRule": {
                        "condition": {
                            "type": "NUMBER_LESS_THAN_EQ",
                            "values": [{"userEnteredValue": "0"}]
                        },
                        "format": {"backgroundColor": white_bg}
                    }
                },
                "index": 1
            }
        },
        # 3. Cells > 5 clearly indicate >5% in red
        {
            "addConditionalFormatRule": {
                "rule": {
                    "ranges": rng,
                    "booleanRule": {
                        "condition": {
                            "type": "NUMBER_GREATER",
                            "values": [{"userEnteredValue": "5"}]
                        },
                        "format": {
                            "backgroundColor": red_bg,
                            "textFormat": {"bold": True, "foregroundColor": red_fg}
                        }
                    }
                },
                "index": 2
            }
        },
        # 4. Continuous colour scale from 0.1% (Green) to 5.0% (Red)
        {
            "addConditionalFormatRule": {
                "rule": {
                    "ranges": rng,
                    "gradientRule": {
                        "minpoint": {
                            "color": {"red": 0.34, "green": 0.73, "blue": 0.54},
                            "type": "NUMBER",
                            "value": "0.1"
                        },
                        "midpoint": {
                            "color": {"red": 1.0, "green": 0.88, "blue": 0.51},
                            "type": "NUMBER",
                            "value": "2.55"
                        },
                        "maxpoint": {
                            "color": {"red": 0.90, "green": 0.49, "blue": 0.45},
                            "type": "NUMBER",
                            "value": "5"
                        }
                    }
                },
                "index": 3
            }
        }
    ]


MCAP_SECTION_PREFIXES = (
    "LARGE CAP",
    "MID CAP",
    "SMALL CAP",
    "OTHER / ETF",
)

MCAP_SECTION_COLORS = {
    "LARGE CAP":   ("b7e1cd", "0b532b"),
    "MID CAP":     ("c9daf8", "114488"),
    "SMALL CAP":   ("f4cccc", "990000"),
    "OTHER / ETF": ("e8eaed", "3c4043"),
}


def is_mcap_section_row(row):
    """Return True if `row` is a Market Cap section banner row inserted by writer."""
    if not row:
        return False
    for cell in row[:2]:
        txt = str(cell or "").strip().upper()
        if any(txt.startswith(p) for p in MCAP_SECTION_PREFIXES):
            return True
    return False


def _mcap_banner_colors(row):
    for cell in (row[:2] if row else ()):
        txt = str(cell or "").strip().upper()
        for prefix, colors in MCAP_SECTION_COLORS.items():
            if txt.startswith(prefix):
                return colors
    return ("e8eaed", "3c4043")


def group_rows_by_mcap_tier(rows, mcap_col_idx, num_cols, row_num_col_idx=0, label_col_idx=1):
    """
    Groups stock rows into 3 Market Cap sections — Large Cap (>= ₹25,000 Cr),
    Mid Cap (₹5,000–24,999 Cr), and Small Cap (< ₹5,000 Cr) — inserting a section
    banner row before each tier while preserving relative order inside each tier.
    Appends an 'OTHER / ETF' section only when rows lack Market Cap / are ETFs.
    Assigns sequential 1..N integers to `row[row_num_col_idx]` on every row
    (both section banners and stocks) so sorting Row # A->Z always restores order.
    """
    if not rows:
        return []
    if any(is_mcap_section_row(r) for r in rows):
        out = [list(r) for r in rows]
        if row_num_col_idx is not None:
            for idx, r in enumerate(out, start=1):
                if len(r) > row_num_col_idx:
                    r[row_num_col_idx] = idx
        return out

    large, mid, small, other = [], [], [], []
    for r in rows:
        raw_mcap = r[mcap_col_idx] if (mcap_col_idx is not None and len(r) > mcap_col_idx) else None
        cat = get_mcap_category(raw_mcap)
        if cat == "Large Cap":
            large.append(list(r))
        elif cat == "Mid Cap":
            mid.append(list(r))
        elif cat == "Small Cap":
            small.append(list(r))
        else:
            other.append(list(r))

    def _banner(title, count):
        b = [""] * num_cols
        unit = "Stock" if count == 1 else "Stocks"
        lbl_col = label_col_idx if (label_col_idx is not None and 0 <= label_col_idx < num_cols) else 0
        b[lbl_col] = f"{title} — {count} {unit}"
        return b

    grouped = []
    grouped.append(_banner("LARGE CAP (≥ ₹25,000 Cr)", len(large)))
    grouped.extend(large)
    grouped.append(_banner("MID CAP (₹5,000–24,999 Cr)", len(mid)))
    grouped.extend(mid)
    grouped.append(_banner("SMALL CAP (< ₹5,000 Cr)", len(small)))
    grouped.extend(small)
    if other:
        grouped.append(_banner("OTHER / ETF (Market Cap N/A)", len(other)))
        grouped.extend(other)

    if row_num_col_idx is not None:
        for idx, r in enumerate(grouped, start=1):
            if len(r) > row_num_col_idx:
                r[row_num_col_idx] = idx
    return grouped


def build_mcap_section_banner_reqs(ws_id, rows, data_start_idx, num_cols, row_num_col_idx=0):
    """Build full-width pastel banner styling and 24px row height for section rows."""
    reqs = []
    for i, row in enumerate(rows or []):
        if not is_mcap_section_row(row):
            continue
        rn = data_start_idx + i
        bg, fg = _mcap_banner_colors(row)
        reqs.append({
            "repeatCell": {
                "range": {
                    "sheetId": ws_id,
                    "startRowIndex": rn,
                    "endRowIndex": rn + 1,
                    "startColumnIndex": 0,
                    "endColumnIndex": num_cols,
                },
                "cell": {
                    "userEnteredFormat": {
                        "backgroundColor": hex_rgb(bg),
                        "textFormat": {"foregroundColor": hex_rgb(fg), "bold": True, "fontSize": 9},
                        "horizontalAlignment": "LEFT",
                        "verticalAlignment": "MIDDLE",
                        "wrapStrategy": "OVERFLOW_CELL",
                    }
                },
                "fields": "userEnteredFormat",
            }
        })
        if row_num_col_idx is not None and 0 <= row_num_col_idx < num_cols:
            reqs.append({
                "repeatCell": {
                    "range": {
                        "sheetId": ws_id,
                        "startRowIndex": rn,
                        "endRowIndex": rn + 1,
                        "startColumnIndex": row_num_col_idx,
                        "endColumnIndex": row_num_col_idx + 1,
                    },
                    "cell": {
                        "userEnteredFormat": {
                            "horizontalAlignment": "CENTER",
                            "numberFormat": {"type": "NUMBER", "pattern": "0"},
                        }
                    },
                    "fields": "userEnteredFormat.horizontalAlignment,userEnteredFormat.numberFormat",
                }
            })
        reqs.append({
            "updateDimensionProperties": {
                "range": {
                    "sheetId": ws_id,
                    "dimension": "ROWS",
                    "startIndex": rn,
                    "endIndex": rn + 1,
                },
                "properties": {"pixelSize": 24},
                "fields": "pixelSize",
            }
        })
    return reqs


def get_mcap_category(mcap_val):
    """
    Classifies a company's market cap into 'Large Cap', 'Mid Cap', or 'Small Cap'.
    Accepts:
    - Formatted string with Cr (e.g. '₹50,000 Cr')
    - Category name string (e.g. 'Large Cap', 'Mid Cap', 'Small Cap')
    - Numeric value in Crores (e.g. 50000, 15000, 2500)
    Returns: 'Large Cap' | 'Mid Cap' | 'Small Cap' | None
    """
    if mcap_val is None:
        return None

    s = str(mcap_val).strip()
    if not s:
        return None

    s_lower = s.lower()
    if "large" in s_lower:
        return "Large Cap"
    if "mid" in s_lower:
        return "Mid Cap"
    if "small" in s_lower:
        return "Small Cap"

    try:
        clean_v = s.replace("%", "").replace(",", "").replace("₹", "").replace(" Cr", "").strip()
        val = float(clean_v)
        if val >= 25000:
            return "Large Cap"
        elif val >= 5000:
            return "Mid Cap"
        elif val > 0:
            return "Small Cap"
        else:
            return None
    except (ValueError, TypeError):
        return None


def get_future_buy_eps_colors(eps_val, mcap_category):
    """
    Returns (bg_hex, fg_hex) for EPS cell in Future Buy tab based on Market Cap:
    - Small Cap: EPS >= 5 and <= 20 -> Green, else Red
    - Mid Cap:   EPS >= 20 and <= 50 -> Green, else Red
    - Large Cap: EPS >= 50 -> Green, else Red
    Returns None if eps_val or mcap_category cannot be determined.
    """
    if eps_val is None or mcap_category is None:
        return None

    try:
        if isinstance(eps_val, str):
            clean_eps = eps_val.replace("₹", "").replace(",", "").strip()
            v = float(clean_eps)
        else:
            v = float(eps_val)
    except (ValueError, TypeError):
        return None

    if mcap_category == "Small Cap":
        is_green = (5.0 <= v <= 20.0)
    elif mcap_category == "Mid Cap":
        is_green = (20.0 <= v <= 50.0)
    elif mcap_category == "Large Cap":
        is_green = (v >= 50.0)
    else:
        is_green = (v > 0)

    # Green: ("d9ead3", "0b8043"), Red: ("fde9d9", "c62828")
    return ("d9ead3", "0b8043") if is_green else ("fde9d9", "c62828")


def build_legacy_github_data_format_requests(ws_id, rows, start_row=0, freeze_rows=2, freeze_cols=2, tab_name=None):
    """
    CANONICAL FORMATTING ENGINE FOR LEGACY 46-COLUMN TABLES (e.g. Future Buy, Watchlists).
    Preserves Future Buy formatting untouched while GITHUB DATA uses the redesigned engine.
    """
    from legacy_sheet_schema import (
        LEGACY_GITHUB_DATA_COLS as GITHUB_DATA_COLS,
        LEGACY_GITHUB_DATA_HEADER_NAMES as GITHUB_DATA_HEADER_NAMES,
        LEGACY_GITHUB_DATA_COL_WIDTHS as GITHUB_DATA_COL_WIDTHS,
        LEGACY_GROUP_DEFS as GROUP_DEFS,
    )
    is_future_buy = bool(tab_name and "future buy" in str(tab_name).lower())
    C = GITHUB_DATA_COLS
    num_cols = len(C)
    widths = [GITHUB_DATA_COL_WIDTHS.get(key, 70) for key in C]

    FROZEN_COLS = freeze_cols
    group_ranges = [(C[sk], C[ek], label) for sk, ek, label in GROUP_DEFS]

    group_hdr_idx = start_row
    col_hdr_idx = start_row + 1
    data_start_idx = start_row + 2
    num_rows = len(rows)

    reqs = []

    # 1. Structural formatting & Column widths & Alternating row backgrounds
    reqs += get_structural_format_reqs(
        ws_id, num_rows, num_cols, widths,
        freeze_rows=freeze_rows, freeze_cols=FROZEN_COLS,
        header_row_idx=col_hdr_idx
    )

    # 2. Group header merges, pastel background colors, and height 30px
    reqs += get_group_header_merge_reqs(ws_id, group_ranges, frozen_cols=FROZEN_COLS, row_idx=group_hdr_idx)
    reqs += get_group_header_color_reqs(ws_id, group_ranges, frozen_cols=FROZEN_COLS, row_idx=group_hdr_idx)

    # 3. Number formats for percentage and currency columns
    if num_rows > 0 and "row_num" in C:
        rn_col = C["row_num"]
        reqs.append({
            "repeatCell": {
                "range": {
                    "sheetId": ws_id,
                    "startRowIndex": data_start_idx,
                    "endRowIndex": data_start_idx + num_rows,
                    "startColumnIndex": rn_col,
                    "endColumnIndex": rn_col + 1,
                },
                "cell": {
                    "userEnteredFormat": {
                        "horizontalAlignment": "CENTER",
                        "textFormat": {"foregroundColor": hex_rgb("555555"), "fontSize": 8},
                        "numberFormat": {"type": "NUMBER", "pattern": "0"},
                    }
                },
                "fields": "userEnteredFormat.horizontalAlignment,userEnteredFormat.textFormat,userEnteredFormat.numberFormat",
            }
        })
    pct_cols = [C["day_chg_pct"], C["return_1w"], C["return_1m"], C["return_3m"], C["return_6m"], C["div"], C["roe"], C["roa"], C["rev_growth"]]
    for col_idx in pct_cols:
        reqs += get_percentage_format_reqs(ws_id, data_start_idx, data_start_idx + num_rows, col_idx, col_idx + 1)

    curr_cols = [C["low52"], C["cmp"], C["high52"], C["eps"], C["bv"], C["dcf"]]
    for col_idx in curr_cols:
        reqs += get_currency_format_reqs(ws_id, data_start_idx, data_start_idx + num_rows, col_idx, col_idx + 1)

    # Helper to parse float values safely
    def sf(row, key):
        idx = C[key]
        try:
            v = str(row[idx]).replace("%", "").replace(",", "").replace("₹", "").replace(" Cr", "").strip()
            return float(v) if len(row) > idx and v else None
        except Exception:
            return None

    # 4. Cell-level colorings for every row
    for i, row in enumerate(rows):
        if is_mcap_section_row(row):
            continue
        rn = data_start_idx + i

        action    = str(row[C["action"]]).strip() if len(row) > C["action"] else ""
        b_zone    = str(row[C["buying_zone"]]).strip() if len(row) > C["buying_zone"] else ""
        tech_set  = str(row[C["technical_setup"]]).strip() if len(row) > C["technical_setup"] else ""
        trend_val = str(row[C["trend"]]).strip() if len(row) > C["trend"] else ""
        risk_val  = str(row[C["econ_sens"]]).strip() if len(row) > C["econ_sens"] else ""

        cmp_v    = sf(row, "cmp")
        dcf_v    = sf(row, "dcf")
        rsi_v    = sf(row, "rsi")
        pe_v     = sf(row, "pe")
        eps_v    = sf(row, "eps")
        pb_v     = sf(row, "pb")
        div_v    = sf(row, "div")
        roe_v    = sf(row, "roe")
        roa_v    = sf(row, "roa")
        debt_v   = sf(row, "debt_eq")
        growth_v = sf(row, "rev_growth")
        beta_v   = sf(row, "beta")
        vol_v    = sf(row, "vol_spike")
        q_sc     = sf(row, "quality")
        v_sc     = sf(row, "valuation")
        t_sc     = sf(row, "timing")
        tot_sc   = sf(row, "total")

        # Market-cap tier family: Symbol, Mkt Cap Cr
        mcap_tier_v = sf(row, "mcap")
        if mcap_tier_v is not None:
            if mcap_tier_v >= 25000:     cb, cf = "d9ead3", "0b8043"   # Large Cap
            elif mcap_tier_v >= 5000:    cb, cf = "d9eaf7", "1565c0"   # Mid Cap
            else:                        cb, cf = "fde9d9", "c62828"  # Small Cap
            for key in ("symbol", "mcap"):
                reqs.append(color_cell_req(ws_id, rn, C[key], cb, cf))

        # 52W High / Low
        reqs.append(color_cell_req(ws_id, rn, C["high52"], "eaf4fb", "1565c0", bold=False))
        reqs.append(color_cell_req(ws_id, rn, C["low52"], "fdf2f2", "c62828", bold=False))

        # Day Chg%
        day_chg_v = sf(row, "day_chg_pct")
        if day_chg_v is not None:
            if day_chg_v > 0:
                reqs.append(color_cell_req(ws_id, rn, C["day_chg_pct"], "d9ead3", "0b8043"))
            elif day_chg_v < 0:
                reqs.append(color_cell_req(ws_id, rn, C["day_chg_pct"], "fde9d9", "c62828"))
            else:
                reqs.append(color_cell_req(ws_id, rn, C["day_chg_pct"], "f1f1f1", "666666"))

        # 1W Return %
        ret1w_v = sf(row, "return_1w")
        if ret1w_v is not None:
            if ret1w_v > 0:
                reqs.append(color_cell_req(ws_id, rn, C["return_1w"], "d9ead3", "0b8043"))
            elif ret1w_v < 0:
                reqs.append(color_cell_req(ws_id, rn, C["return_1w"], "fde9d9", "c62828"))
            else:
                reqs.append(color_cell_req(ws_id, rn, C["return_1w"], "f1f1f1", "666666"))

        # 1M Return %
        ret1m_v = sf(row, "return_1m")
        if ret1m_v is not None:
            if ret1m_v > 0:
                reqs.append(color_cell_req(ws_id, rn, C["return_1m"], "d9ead3", "0b8043"))
            elif ret1m_v < 0:
                reqs.append(color_cell_req(ws_id, rn, C["return_1m"], "fde9d9", "c62828"))
            else:
                reqs.append(color_cell_req(ws_id, rn, C["return_1m"], "f1f1f1", "666666"))

        # 3M Return %
        ret3m_v = sf(row, "return_3m")
        if ret3m_v is not None:
            if ret3m_v > 0:
                reqs.append(color_cell_req(ws_id, rn, C["return_3m"], "d9ead3", "0b8043"))
            elif ret3m_v < 0:
                reqs.append(color_cell_req(ws_id, rn, C["return_3m"], "fde9d9", "c62828"))
            else:
                reqs.append(color_cell_req(ws_id, rn, C["return_3m"], "f1f1f1", "666666"))

        # 6M Return %
        ret6m_v = sf(row, "return_6m")
        if ret6m_v is not None:
            if ret6m_v > 0:
                reqs.append(color_cell_req(ws_id, rn, C["return_6m"], "d9ead3", "0b8043"))
            elif ret6m_v < 0:
                reqs.append(color_cell_req(ws_id, rn, C["return_6m"], "fde9d9", "c62828"))
            else:
                reqs.append(color_cell_req(ws_id, rn, C["return_6m"], "f1f1f1", "666666"))

        # Buy 20% Less (% from 52W high)
        pct_high_v = sf(row, "pct_high")
        if pct_high_v is not None:
            if pct_high_v >= -20:
                reqs.append(color_cell_req(ws_id, rn, C["pct_high"], "d9ead3", "0b8043"))
            else:
                reqs.append(color_cell_req(ws_id, rn, C["pct_high"], "fde9d9", "c62828"))

        # PE
        if pe_v is not None:
            if 0 < pe_v <= 25:   reqs.append(color_cell_req(ws_id, rn, C["pe"], "d9ead3", "0b8043"))
            elif pe_v <= 40:     reqs.append(color_cell_req(ws_id, rn, C["pe"], "fff2cc", "7f4f00"))
            else:                reqs.append(color_cell_req(ws_id, rn, C["pe"], "fde9d9", "c62828"))

        # EPS
        if eps_v is not None:
            if is_future_buy:
                mcap_raw = row[C["mcap"]] if len(row) > C["mcap"] else None
                mcap_cat = get_mcap_category(mcap_raw if mcap_raw not in ("", None) else mcap_tier_v)
                eps_colors = get_future_buy_eps_colors(eps_v, mcap_cat)
                if eps_colors:
                    bg, fg = eps_colors
                    reqs.append(color_cell_req(ws_id, rn, C["eps"], bg, fg))
                else:
                    reqs.append(color_cell_req(ws_id, rn, C["eps"], "d9ead3", "0b8043") if eps_v > 0
                                else color_cell_req(ws_id, rn, C["eps"], "fde9d9", "c62828"))
            else:
                reqs.append(color_cell_req(ws_id, rn, C["eps"], "d9ead3", "0b8043") if eps_v > 0
                            else color_cell_req(ws_id, rn, C["eps"], "fde9d9", "c62828"))

        # P/B
        if pb_v is not None:
            if pb_v <= 3:        reqs.append(color_cell_req(ws_id, rn, C["pb"], "d9ead3", "0b8043"))
            elif pb_v <= 5:      reqs.append(color_cell_req(ws_id, rn, C["pb"], "fff2cc", "7f4f00"))
            else:                reqs.append(color_cell_req(ws_id, rn, C["pb"], "fde9d9", "c62828"))

        # Div Yield%
        if div_v is not None:
            if div_v >= 2:       reqs.append(color_cell_req(ws_id, rn, C["div"], "d9ead3", "0b8043"))
            elif div_v >= 1:     reqs.append(color_cell_req(ws_id, rn, C["div"], "fff2cc", "7f4f00"))

        # RSI
        if rsi_v is not None:
            if   rsi_v < 35:  reqs.append(color_cell_req(ws_id, rn, C["rsi"], "d9ead3", "0b8043"))
            elif rsi_v > 70:  reqs.append(color_cell_req(ws_id, rn, C["rsi"], "fde9d9", "c62828"))
            elif rsi_v > 60:  reqs.append(color_cell_req(ws_id, rn, C["rsi"], "fff2cc", "7f4f00"))

        # ROE% / ROA% / Debt-Equity / Rev Growth% / Beta
        if roe_v is not None:
            if roe_v >= 15:      reqs.append(color_cell_req(ws_id, rn, C["roe"], "d9ead3", "0b8043"))
            elif roe_v >= 8:     reqs.append(color_cell_req(ws_id, rn, C["roe"], "fff2cc", "7f4f00"))
            else:                reqs.append(color_cell_req(ws_id, rn, C["roe"], "fde9d9", "c62828"))
        if roa_v is not None:
            if roa_v >= 2:       reqs.append(color_cell_req(ws_id, rn, C["roa"], "d9ead3", "0b8043"))
            elif roa_v >= 1:     reqs.append(color_cell_req(ws_id, rn, C["roa"], "fff2cc", "7f4f00"))
            else:                reqs.append(color_cell_req(ws_id, rn, C["roa"], "fde9d9", "c62828"))
        if debt_v is not None:
            if debt_v <= 0.5:    reqs.append(color_cell_req(ws_id, rn, C["debt_eq"], "d9ead3", "0b8043"))
            elif debt_v <= 1:    reqs.append(color_cell_req(ws_id, rn, C["debt_eq"], "fff2cc", "7f4f00"))
            else:                reqs.append(color_cell_req(ws_id, rn, C["debt_eq"], "fde9d9", "c62828"))
        if growth_v is not None:
            if growth_v >= 10:   reqs.append(color_cell_req(ws_id, rn, C["rev_growth"], "d9ead3", "0b8043"))
            elif growth_v >= 0:  reqs.append(color_cell_req(ws_id, rn, C["rev_growth"], "fff2cc", "7f4f00"))
            else:                reqs.append(color_cell_req(ws_id, rn, C["rev_growth"], "fde9d9", "c62828"))
        if beta_v is not None:
            if beta_v <= 1:      reqs.append(color_cell_req(ws_id, rn, C["beta"], "d9ead3", "0b8043"))
            elif beta_v <= 1.5:  reqs.append(color_cell_req(ws_id, rn, C["beta"], "fff2cc", "7f4f00"))
            else:                reqs.append(color_cell_req(ws_id, rn, C["beta"], "fde9d9", "c62828"))

        # Strengths / Weaknesses
        reqs.append(color_cell_req(ws_id, rn, C["strengths"], "f1f9f1", "0b8043", bold=False))
        reqs.append(color_cell_req(ws_id, rn, C["weaknesses"], "fdf2f2", "c62828", bold=False))

        # Technical Setup / CMP / Fair Val / Final Action / Risk Level
        if tech_set in TECHNICAL_SETUP_COLORS:
            bg, fg = TECHNICAL_SETUP_COLORS[tech_set]
            reqs.append(color_cell_req(ws_id, rn, C["technical_setup"], bg, fg))
        reqs.append(color_cell_req(ws_id, rn, C["cmp"], "f1f8e9", "33691e", bold=False))
        reqs.append(color_cell_req(ws_id, rn, C["fair_val"], "e8f5e9", "1b5e20", bold=False))
        if dcf_v is not None and cmp_v is not None and cmp_v > 0:
            if dcf_v >= cmp_v * 1.15:
                reqs.append(color_cell_req(ws_id, rn, C["dcf"], "d9ead3", "0b8043", bold=False))
            elif dcf_v >= cmp_v * 0.90:
                reqs.append(color_cell_req(ws_id, rn, C["dcf"], "e8f5e9", "1b5e20", bold=False))
            else:
                reqs.append(color_cell_req(ws_id, rn, C["dcf"], "fde9d9", "c62828", bold=False))
        elif dcf_v is not None:
            reqs.append(color_cell_req(ws_id, rn, C["dcf"], "e8f5e9", "1b5e20", bold=False))
        else:
            reqs.append(color_cell_req(ws_id, rn, C["dcf"], "f1f1f1", "666666", bold=False))
        if action in GITHUB_DATA_ACTION_COLORS:
            bg_a, fg_a = GITHUB_DATA_ACTION_COLORS[action]
            reqs.append(color_cell_req(ws_id, rn, C["action"], bg_a, fg_a))
        if b_zone in GITHUB_DATA_BUYING_ZONE_COLORS:
            bg_b, fg_b = GITHUB_DATA_BUYING_ZONE_COLORS[b_zone]
            reqs.append(color_cell_req(ws_id, rn, C["buying_zone"], bg_b, fg_b))
            if b_zone in GITHUB_DATA_PRICE_RANGE_LIGHT_COLORS:
                lbg, lfg = GITHUB_DATA_PRICE_RANGE_LIGHT_COLORS[b_zone]
                reqs.append(color_cell_req(ws_id, rn, C["price_range"], lbg, lfg, bold=False))

        if risk_val:
            if risk_val == "Very High": reqs.append(color_cell_req(ws_id, rn, C["econ_sens"], "fde9d9", "c62828"))
            elif risk_val in ("Medium-High", "High"): reqs.append(color_cell_req(ws_id, rn, C["econ_sens"], "ffe599", "7f4f00"))
            elif risk_val == "Medium": reqs.append(color_cell_req(ws_id, rn, C["econ_sens"], "fff2cc", "7f4f00"))
            elif risk_val in ("Low", "Low-Medium"): reqs.append(color_cell_req(ws_id, rn, C["econ_sens"], "d9ead3", "0b8043"))

        # Quality / Valuation / Timing / Total
        if q_sc is not None:
            if q_sc >= 30:   reqs.append(color_cell_req(ws_id, rn, C["quality"], "d9ead3", "0b8043"))
            elif q_sc <= 15: reqs.append(color_cell_req(ws_id, rn, C["quality"], "fde9d9", "c62828"))
        if v_sc is not None:
            if v_sc >= 22:   reqs.append(color_cell_req(ws_id, rn, C["valuation"], "d9ead3", "0b8043"))
            elif v_sc <= 10: reqs.append(color_cell_req(ws_id, rn, C["valuation"], "fde9d9", "c62828"))
        if t_sc is not None:
            if t_sc >= 22:   reqs.append(color_cell_req(ws_id, rn, C["timing"], "d9ead3", "0b8043"))
            elif t_sc <= 10: reqs.append(color_cell_req(ws_id, rn, C["timing"], "fde9d9", "c62828"))
        if tot_sc is not None:
            if   tot_sc >= 65: reqs.append(color_cell_req(ws_id, rn, C["total"], "00c853", "ffffff"))
            elif tot_sc >= 50: reqs.append(color_cell_req(ws_id, rn, C["total"], "d9ead3", "0b8043"))
            elif tot_sc >= 35: reqs.append(color_cell_req(ws_id, rn, C["total"], "fff2cc", "7f4f00"))
            else:              reqs.append(color_cell_req(ws_id, rn, C["total"], "fde9d9", "c62828"))

        # Vol Spike / Trend
        if vol_v is not None:
            if vol_v >= 2:      reqs.append(color_cell_req(ws_id, rn, C["vol_spike"], "fde9d9", "c62828"))
            elif vol_v >= 1.5:  reqs.append(color_cell_req(ws_id, rn, C["vol_spike"], "fff2cc", "7f4f00"))
            else:               reqs.append(color_cell_req(ws_id, rn, C["vol_spike"], "d9ead3", "0b8043"))
        if trend_val in TREND_COLORS:
            bg, fg = TREND_COLORS[trend_val]
            reqs.append(color_cell_req(ws_id, rn, C["trend"], bg, fg))

        # AI News columns
        news_sent = str(row[C["news_sentiment"]]).strip() if len(row) > C["news_sentiment"] else ""
        if "Bullish" in news_sent:
            reqs.append(color_cell_req(ws_id, rn, C["news_sentiment"], "d9ead3", "0b8043"))
        elif "Bearish" in news_sent:
            reqs.append(color_cell_req(ws_id, rn, C["news_sentiment"], "fde9d9", "c62828"))
        elif news_sent:
            reqs.append(color_cell_req(ws_id, rn, C["news_sentiment"], "f1f1f1", "555555"))

        reqs.append(color_cell_req(ws_id, rn, C["news_summary"], "e8f5f9", "01579b", bold=False))
        reqs.append(color_cell_req(ws_id, rn, C["news_source"],  "f5f5f5", "757575", bold=False))

        # Valuation & Volatility framework columns (subtle colors, reduced font size 7, CLIP so row height stays compact)
        val_txt = str(row[C["valuation_assessment"]]).strip() if len(row) > C["valuation_assessment"] else ""
        for label, (vbg, vfg) in VALUATION_ASSESSMENT_COLORS.items():
            if val_txt.startswith(label):
                reqs.append(color_cell_req(ws_id, rn, C["valuation_assessment"], vbg, vfg, bold=False, font_size=7))
                break

        vol_txt = str(row[C["volatility_assessment"]]).strip() if len(row) > C["volatility_assessment"] else ""
        for label, (vbg, vfg) in VOLATILITY_ASSESSMENT_COLORS.items():
            if vol_txt.startswith(label):
                reqs.append(color_cell_req(ws_id, rn, C["volatility_assessment"], vbg, vfg, bold=False, font_size=7))
                break

    if num_rows > 0:
        for clip_key in ("news_summary", "news_sentiment", "valuation_assessment", "volatility_assessment"):
            if clip_key in C:
                col_i = C[clip_key]
                reqs.append({
                    "repeatCell": {
                        "range": {
                            "sheetId": ws_id,
                            "startRowIndex": data_start_idx,
                            "endRowIndex": data_start_idx + num_rows,
                            "startColumnIndex": col_i,
                            "endColumnIndex": col_i + 1,
                        },
                        "cell": {"userEnteredFormat": {"wrapStrategy": "CLIP", "verticalAlignment": "MIDDLE"}},
                        "fields": "userEnteredFormat.wrapStrategy,userEnteredFormat.verticalAlignment",
                    }
                })
        # Preserve standard compact single-line row thickness across all data rows
        reqs.append({
            "updateDimensionProperties": {
                "range": {
                    "sheetId": ws_id,
                    "dimension": "ROWS",
                    "startIndex": data_start_idx,
                    "endIndex": data_start_idx + num_rows,
                },
                "properties": {"pixelSize": 21},
                "fields": "pixelSize",
            }
        })
        reqs += build_mcap_section_banner_reqs(ws_id, rows, data_start_idx, num_cols)

    # 5. Default filter
    reqs.append({
        "setBasicFilter": {
            "filter": {
                "range": {
                    "sheetId": ws_id,
                    "startRowIndex": col_hdr_idx,
                    "endRowIndex": data_start_idx + num_rows,
                    "startColumnIndex": 0,
                    "endColumnIndex": num_cols,
                }
            }
        }
    })

    return reqs


def build_github_data_format_requests(ws_id, rows, start_row=0, freeze_rows=2, freeze_cols=2, tab_name=None):
    """
    Formatting engine for the redesigned GITHUB DATA worksheet.
    Delegates automatically to `build_legacy_github_data_format_requests` when
    formatting Future Buy or any legacy 46-column table so unrelated tabs never change.
    """
    from legacy_sheet_schema import LEGACY_GITHUB_DATA_COLS
    is_future_buy = bool(tab_name and "future buy" in str(tab_name).lower())
    is_legacy_width = bool(rows and len(rows[0]) == len(LEGACY_GITHUB_DATA_COLS))
    if is_future_buy or is_legacy_width:
        return build_legacy_github_data_format_requests(
            ws_id, rows, start_row=start_row, freeze_rows=freeze_rows,
            freeze_cols=freeze_cols, tab_name=tab_name,
        )

    from github_data_builder import (
        GITHUB_DATA_COLS as C,
        GITHUB_DATA_COL_WIDTHS,
        GROUP_DEFS,
    )
    num_cols = len(C)
    widths = [GITHUB_DATA_COL_WIDTHS.get(key, 80) for key in C]
    FROZEN_COLS = freeze_cols
    group_ranges = [(C[sk], C[ek], label) for sk, ek, label in GROUP_DEFS]

    group_hdr_idx = start_row
    col_hdr_idx = start_row + 1
    data_start_idx = start_row + 2
    num_rows = len(rows)
    reqs = []

    reqs += get_structural_format_reqs(
        ws_id, num_rows, num_cols, widths,
        freeze_rows=freeze_rows, freeze_cols=FROZEN_COLS,
        header_row_idx=col_hdr_idx,
    )
    reqs += get_group_header_merge_reqs(ws_id, group_ranges, frozen_cols=FROZEN_COLS, row_idx=group_hdr_idx)
    reqs += get_group_header_color_reqs(ws_id, group_ranges, frozen_cols=FROZEN_COLS, row_idx=group_hdr_idx)

    if num_rows > 0:
        pct_keys = (
            "pct_from_52w_high", "range_52w_pos_pct",
            "return_1w", "return_1m", "return_3m", "return_6m",
            "rs_nifty_1m", "rs_nifty_3m", "rs_sector_1m",
            "pct_above_50dma", "pct_above_200dma", "base_tightness_pct",
            "rev_growth_3y_cagr", "roe", "prem_disc_fv_pct",
            "div_yield", "roa", "pat_growth_cagr", "day_chg_pct",
        )
        for key in pct_keys:
            if key in C:
                col_i = C[key]
                reqs += get_percentage_format_reqs(ws_id, data_start_idx, data_start_idx + num_rows, col_i, col_i + 1)

        curr_keys = ("cmp", "fair_value_low", "fair_value_high", "eps", "bv")
        for key in curr_keys:
            if key in C:
                col_i = C[key]
                reqs += get_currency_format_reqs(ws_id, data_start_idx, data_start_idx + num_rows, col_i, col_i + 1)

        for key, pat in (("row_num", "0"), ("mcap", "#,##0"), ("quality_score", "0")):
            if key in C:
                col_i = C[key]
                reqs += get_number_format_reqs(ws_id, data_start_idx, data_start_idx + num_rows, col_i, col_i + 1, pattern=pat)
        if "row_num" in C:
            rn_col = C["row_num"]
            reqs.append({
                "repeatCell": {
                    "range": {
                        "sheetId": ws_id,
                        "startRowIndex": data_start_idx,
                        "endRowIndex": data_start_idx + num_rows,
                        "startColumnIndex": rn_col,
                        "endColumnIndex": rn_col + 1,
                    },
                    "cell": {
                        "userEnteredFormat": {
                            "horizontalAlignment": "CENTER",
                            "textFormat": {"foregroundColor": hex_rgb("555555"), "fontSize": 8},
                        }
                    },
                    "fields": "userEnteredFormat.horizontalAlignment,userEnteredFormat.textFormat",
                }
            })

        for key in ("vol_ratio_5d_50d", "rsi", "risk_reward_ratio", "debt_eq", "pe", "pb"):
            if key in C:
                col_i = C[key]
                reqs += get_number_format_reqs(ws_id, data_start_idx, data_start_idx + num_rows, col_i, col_i + 1, pattern="0.00")

    def sf(row, key):
        if key not in C:
            return None
        idx = C[key]
        if len(row) <= idx:
            return None
        raw = str(row[idx]).strip()
        if not raw or raw.upper() == "N/A":
            return None
        try:
            v = raw.replace("%", "").replace(",", "").replace("₹", "").replace(" Cr", "").strip()
            return float(v) if v else None
        except Exception:
            return None

    for i, row in enumerate(rows):
        if is_mcap_section_row(row):
            continue
        rn = data_start_idx + i
        lt_status = str(row[C["long_term_status"]]).strip() if len(row) > C["long_term_status"] else ""
        swing_status = str(row[C["swing_status"]]).strip() if len(row) > C["swing_status"] else ""
        action = str(row[C["action"]]).strip() if len(row) > C["action"] else ""
        changed = str(row[C["changed_today"]]).strip() if len(row) > C["changed_today"] else ""
        cf_txt = str(row[C["cash_flow_check"]]).strip() if len(row) > C["cash_flow_check"] else ""
        news_txt = str(row[C["news_flag"]]).strip() if len(row) > C["news_flag"] else ""

        if lt_status in LONG_TERM_STATUS_COLORS:
            bg, fg = LONG_TERM_STATUS_COLORS[lt_status]
            reqs.append(color_cell_req(ws_id, rn, C["long_term_status"], bg, fg))
        if swing_status in SWING_STATUS_COLORS:
            bg, fg = SWING_STATUS_COLORS[swing_status]
            reqs.append(color_cell_req(ws_id, rn, C["swing_status"], bg, fg))
        if action in GITHUB_DATA_V2_ACTION_COLORS:
            bg, fg = GITHUB_DATA_V2_ACTION_COLORS[action]
            reqs.append(color_cell_req(ws_id, rn, C["action"], bg, fg))
        if action in GITHUB_DATA_V2_REASON_LIGHT_COLORS:
            rbg, rfg = GITHUB_DATA_V2_REASON_LIGHT_COLORS[action]
            reqs.append(color_cell_req(ws_id, rn, C["action_reason"], rbg, rfg, bold=False))
        if changed in CHANGED_TODAY_COLORS:
            bg, fg = CHANGED_TODAY_COLORS[changed]
            reqs.append(color_cell_req(ws_id, rn, C["changed_today"], bg, fg, bold=(changed == "Yes")))

        mcap_v = sf(row, "mcap")
        if mcap_v is not None:
            if mcap_v >= 25000:
                cb, cf = "d9ead3", "0b8043"
            elif mcap_v >= 5000:
                cb, cf = "d9eaf7", "1565c0"
            else:
                cb, cf = "fde9d9", "c62828"
            reqs.append(color_cell_req(ws_id, rn, C["symbol"], cb, cf))
            reqs.append(color_cell_req(ws_id, rn, C["mcap"], cb, cf, bold=False))

        for k in ("return_1w", "return_1m", "return_3m", "return_6m",
                  "rs_nifty_1m", "rs_nifty_3m", "rs_sector_1m",
                  "pct_above_50dma", "pct_above_200dma", "day_chg_pct"):
            v = sf(row, k)
            if v is not None:
                c_req = color_positive_negative(ws_id, rn, C[k], v)
                if c_req:
                    reqs.append(c_req)

        pct52 = sf(row, "pct_from_52w_high")
        if pct52 is not None:
            if pct52 >= -10:
                reqs.append(color_cell_req(ws_id, rn, C["pct_from_52w_high"], "d9ead3", "0b8043", bold=False))
            elif pct52 >= -25:
                reqs.append(color_cell_req(ws_id, rn, C["pct_from_52w_high"], "fff2cc", "7f4f00", bold=False))
            else:
                reqs.append(color_cell_req(ws_id, rn, C["pct_from_52w_high"], "fde9d9", "c62828", bold=False))

        pos52 = sf(row, "range_52w_pos_pct")
        if pos52 is not None:
            if pos52 >= 70:
                reqs.append(color_cell_req(ws_id, rn, C["range_52w_pos_pct"], "d9ead3", "0b8043", bold=False))
            elif pos52 >= 40:
                reqs.append(color_cell_req(ws_id, rn, C["range_52w_pos_pct"], "fff2cc", "7f4f00", bold=False))
            else:
                reqs.append(color_cell_req(ws_id, rn, C["range_52w_pos_pct"], "fde9d9", "c62828", bold=False))

        rsi_v = sf(row, "rsi")
        if rsi_v is not None:
            if 50 <= rsi_v <= 68:
                reqs.append(color_cell_req(ws_id, rn, C["rsi"], "d9ead3", "0b8043", bold=False))
            elif rsi_v > 75:
                reqs.append(color_cell_req(ws_id, rn, C["rsi"], "fde9d9", "c62828", bold=False))
            elif rsi_v < 35:
                reqs.append(color_cell_req(ws_id, rn, C["rsi"], "fce5cd", "b45309", bold=False))

        vol_r = sf(row, "vol_ratio_5d_50d")
        if vol_r is not None:
            if vol_r >= 1.5:
                reqs.append(color_cell_req(ws_id, rn, C["vol_ratio_5d_50d"], "d9ead3", "0b8043", bold=True))
            elif vol_r >= 1.1:
                reqs.append(color_cell_req(ws_id, rn, C["vol_ratio_5d_50d"], "e8f0fe", "1967d2", bold=False))

        rr_v = sf(row, "risk_reward_ratio")
        if rr_v is not None:
            if rr_v >= 2.0:
                reqs.append(color_cell_req(ws_id, rn, C["risk_reward_ratio"], "d9ead3", "0b8043", bold=True))
            elif rr_v >= 1.5:
                reqs.append(color_cell_req(ws_id, rn, C["risk_reward_ratio"], "fff2cc", "7f4f00", bold=False))
            else:
                reqs.append(color_cell_req(ws_id, rn, C["risk_reward_ratio"], "fde9d9", "c62828", bold=False))

        # Business Quality metrics
        rev_g = sf(row, "rev_growth_3y_cagr")
        if rev_g is not None:
            if rev_g >= 10:
                reqs.append(color_cell_req(ws_id, rn, C["rev_growth_3y_cagr"], "d9ead3", "0b8043", bold=False))
            elif rev_g >= 0:
                reqs.append(color_cell_req(ws_id, rn, C["rev_growth_3y_cagr"], "fff2cc", "7f4f00", bold=False))
            else:
                reqs.append(color_cell_req(ws_id, rn, C["rev_growth_3y_cagr"], "fde9d9", "c62828", bold=False))

        roe_v = sf(row, "roe")
        if roe_v is not None:
            if roe_v >= 15:
                reqs.append(color_cell_req(ws_id, rn, C["roe"], "d9ead3", "0b8043", bold=False))
            elif roe_v >= 8:
                reqs.append(color_cell_req(ws_id, rn, C["roe"], "fff2cc", "7f4f00", bold=False))
            else:
                reqs.append(color_cell_req(ws_id, rn, C["roe"], "fde9d9", "c62828", bold=False))

        debt_v = sf(row, "debt_eq")
        if debt_v is not None:
            if debt_v <= 0.5:
                reqs.append(color_cell_req(ws_id, rn, C["debt_eq"], "d9ead3", "0b8043", bold=False))
            elif debt_v <= 1.0:
                reqs.append(color_cell_req(ws_id, rn, C["debt_eq"], "fff2cc", "7f4f00", bold=False))
            else:
                reqs.append(color_cell_req(ws_id, rn, C["debt_eq"], "fde9d9", "c62828", bold=False))

        qs_v = sf(row, "quality_score")
        if qs_v is not None:
            if qs_v >= 70:
                reqs.append(color_cell_req(ws_id, rn, C["quality_score"], "d9ead3", "0b8043", bold=True))
            elif qs_v >= 45:
                reqs.append(color_cell_req(ws_id, rn, C["quality_score"], "fff2cc", "7f4f00", bold=False))
            else:
                reqs.append(color_cell_req(ws_id, rn, C["quality_score"], "fde9d9", "c62828", bold=False))

        # Valuation metrics
        pe_v = sf(row, "pe")
        if pe_v is not None:
            if 0 < pe_v <= 25:
                reqs.append(color_cell_req(ws_id, rn, C["pe"], "d9ead3", "0b8043", bold=False))
            elif 25 < pe_v <= 40:
                reqs.append(color_cell_req(ws_id, rn, C["pe"], "fff2cc", "7f4f00", bold=False))
            else:
                reqs.append(color_cell_req(ws_id, rn, C["pe"], "fde9d9", "c62828", bold=False))

        cmp_v = sf(row, "cmp")
        for fv_key in ("fair_value_low", "fair_value_high"):
            fv_v = sf(row, fv_key)
            if fv_v is not None:
                if cmp_v is not None and cmp_v > 0:
                    if fv_v >= cmp_v * 1.10:
                        reqs.append(color_cell_req(ws_id, rn, C[fv_key], "d9ead3", "0b8043", bold=False))
                    elif fv_v >= cmp_v * 0.90:
                        reqs.append(color_cell_req(ws_id, rn, C[fv_key], "e8f5e9", "1b5e20", bold=False))
                    else:
                        reqs.append(color_cell_req(ws_id, rn, C[fv_key], "fde9d9", "c62828", bold=False))
                else:
                    reqs.append(color_cell_req(ws_id, rn, C[fv_key], "e8f5e9", "1b5e20", bold=False))

        prem_v = sf(row, "prem_disc_fv_pct")
        if prem_v is not None:
            if prem_v <= -10:
                reqs.append(color_cell_req(ws_id, rn, C["prem_disc_fv_pct"], "c6efce", "276221", bold=True))
            elif prem_v <= 10:
                reqs.append(color_cell_req(ws_id, rn, C["prem_disc_fv_pct"], "d9ead3", "0b8043", bold=False))
            elif prem_v <= 25:
                reqs.append(color_cell_req(ws_id, rn, C["prem_disc_fv_pct"], "fff2cc", "7f4f00", bold=False))
            else:
                reqs.append(color_cell_req(ws_id, rn, C["prem_disc_fv_pct"], "fde9d9", "c62828", bold=False))

        # Optional Research Information metrics
        eps_v = sf(row, "eps")
        if eps_v is not None:
            if eps_v > 0:
                reqs.append(color_cell_req(ws_id, rn, C["eps"], "d9ead3", "0b8043", bold=False))
            else:
                reqs.append(color_cell_req(ws_id, rn, C["eps"], "fde9d9", "c62828", bold=False))

        bv_v = sf(row, "bv")
        if bv_v is not None:
            if bv_v > 0:
                reqs.append(color_cell_req(ws_id, rn, C["bv"], "e8f5e9", "1b5e20", bold=False))
            else:
                reqs.append(color_cell_req(ws_id, rn, C["bv"], "fde9d9", "c62828", bold=False))

        pb_v = sf(row, "pb")
        if pb_v is not None:
            if pb_v <= 3:
                reqs.append(color_cell_req(ws_id, rn, C["pb"], "d9ead3", "0b8043", bold=False))
            elif pb_v <= 5:
                reqs.append(color_cell_req(ws_id, rn, C["pb"], "fff2cc", "7f4f00", bold=False))
            else:
                reqs.append(color_cell_req(ws_id, rn, C["pb"], "fde9d9", "c62828", bold=False))

        div_v = sf(row, "div_yield")
        if div_v is not None:
            if div_v >= 2:
                reqs.append(color_cell_req(ws_id, rn, C["div_yield"], "d9ead3", "0b8043", bold=False))
            elif div_v >= 1:
                reqs.append(color_cell_req(ws_id, rn, C["div_yield"], "fff2cc", "7f4f00", bold=False))
            else:
                reqs.append(color_cell_req(ws_id, rn, C["div_yield"], "f5f5f5", "555555", bold=False))

        roa_v = sf(row, "roa")
        if roa_v is not None:
            if roa_v >= 2:
                reqs.append(color_cell_req(ws_id, rn, C["roa"], "d9ead3", "0b8043", bold=False))
            elif roa_v >= 1:
                reqs.append(color_cell_req(ws_id, rn, C["roa"], "fff2cc", "7f4f00", bold=False))
            else:
                reqs.append(color_cell_req(ws_id, rn, C["roa"], "fde9d9", "c62828", bold=False))

        pat_g = sf(row, "pat_growth_cagr")
        if pat_g is not None:
            if pat_g >= 10:
                reqs.append(color_cell_req(ws_id, rn, C["pat_growth_cagr"], "d9ead3", "0b8043", bold=False))
            elif pat_g >= 0:
                reqs.append(color_cell_req(ws_id, rn, C["pat_growth_cagr"], "fff2cc", "7f4f00", bold=False))
            else:
                reqs.append(color_cell_req(ws_id, rn, C["pat_growth_cagr"], "fde9d9", "c62828", bold=False))

        if cf_txt.startswith(("Pass", "Healthy")):
            reqs.append(color_cell_req(ws_id, rn, C["cash_flow_check"], "d9ead3", "0b8043", bold=False))
        elif cf_txt.startswith("Watch"):
            reqs.append(color_cell_req(ws_id, rn, C["cash_flow_check"], "fff2cc", "7f4f00", bold=False))
        elif cf_txt.startswith(("Weak", "Negative")):
            reqs.append(color_cell_req(ws_id, rn, C["cash_flow_check"], "fde9d9", "c62828", bold=False))
        elif cf_txt.startswith("N/A"):
            reqs.append(color_cell_req(ws_id, rn, C["cash_flow_check"], "f1f1f1", "757575", bold=False))

        if "Bearish" in news_txt or "Negative" in news_txt:
            reqs.append(color_cell_req(ws_id, rn, C["news_flag"], "fde9d9", "c62828", bold=False))
        elif "Bullish" in news_txt or "Positive" in news_txt:
            reqs.append(color_cell_req(ws_id, rn, C["news_flag"], "d9ead3", "0b8043", bold=False))

        risk_txt = str(row[C["main_risk"]]).strip() if len(row) > C["main_risk"] else ""
        if risk_txt in ("", "None", "No major flag", "N/A"):
            if risk_txt in ("None", "No major flag"):
                reqs.append(color_cell_req(ws_id, rn, C["main_risk"], "e8f5e9", "1b5e20", bold=False))
        elif any(k in risk_txt for k in ("PAT shrinking", "Weak cash flow", "Bearish", "Below 200DMA", "Elevated debt", "Low ROE", "Low ROA", "Rich valuation", "Overbought")):
            reqs.append(color_cell_req(ws_id, rn, C["main_risk"], "fdf2f2", "c62828", bold=False))
        else:
            reqs.append(color_cell_req(ws_id, rn, C["main_risk"], "fef3c7", "92400e", bold=False))

        # Neutral muted styling for explicit N/A cells across key metrics
        for col_k, col_idx in C.items():
            if len(row) > col_idx and str(row[col_idx]).strip() == "N/A":
                reqs.append(color_cell_req(ws_id, rn, col_idx, "f1f1f1", "757575", bold=False))

    if num_rows > 0:
        for clip_key in (
            "sector", "archetype", "industry",
            "action_reason", "swing_levels", "cash_flow_check", "news_flag", "main_risk",
        ):
            if clip_key in C:
                col_i = C[clip_key]
                reqs.append({
                    "repeatCell": {
                        "range": {
                            "sheetId": ws_id,
                            "startRowIndex": data_start_idx,
                            "endRowIndex": data_start_idx + num_rows,
                            "startColumnIndex": col_i,
                            "endColumnIndex": col_i + 1,
                        },
                        "cell": {"userEnteredFormat": {"wrapStrategy": "CLIP", "verticalAlignment": "MIDDLE"}},
                        "fields": "userEnteredFormat.wrapStrategy,userEnteredFormat.verticalAlignment",
                    }
                })
        reqs.append({
            "updateDimensionProperties": {
                "range": {
                    "sheetId": ws_id,
                    "dimension": "ROWS",
                    "startIndex": data_start_idx,
                    "endIndex": data_start_idx + num_rows,
                },
                "properties": {"pixelSize": 21},
                "fields": "pixelSize",
            }
        })
        reqs += build_mcap_section_banner_reqs(ws_id, rows, data_start_idx, num_cols)

    reqs.append({
        "setBasicFilter": {
            "filter": {
                "range": {
                    "sheetId": ws_id,
                    "startRowIndex": col_hdr_idx,
                    "endRowIndex": data_start_idx + num_rows,
                    "startColumnIndex": 0,
                    "endColumnIndex": num_cols,
                }
            }
        }
    })
    return reqs
