#!/usr/bin/env python3
"""Entry point. Runs from any working directory.

    python3 bulk.py scan          # nightly: filter the DailyDeals sheet
    python3 bulk.py deepdive      # per-stock analysis of StockDeals sheets
    python3 bulk.py backtest      # event study + target/stop calibration
    python3 bulk.py watchlist     # what is open, entered, dismissed
    python3 bulk.py doctor        # environment check
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from bulkdeals.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
