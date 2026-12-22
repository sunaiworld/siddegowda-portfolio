#!/usr/bin/env python3
"""
CLI entrypoint for the independent NSE 500 Stock Discovery Engine.
Does not touch existing portfolio scripts or worksheets.
"""

import os
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)
SRC_DIR = os.path.join(REPO_ROOT, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from stock_discovery.main import main

if __name__ == "__main__":
    main()
