#!/usr/bin/env python3
"""Dow-theory reversal breakout, filtered by CPR, executed on the hourly.

    python3 dow.py backtest --grid
    python3 dow.py backtest --ablate
    python3 dow.py backtest --control
    python3 dow.py scan

Reads bars and CPR levels through the CPR project, and pivots and trend
structure through LLReclaim. Owns no data of its own. Nothing transmits
anywhere.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from dowbreak.cli import main   # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
