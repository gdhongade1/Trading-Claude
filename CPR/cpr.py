#!/usr/bin/env python3
"""Entry point. Runs from any working directory.

    python3 cpr.py scan                      # narrow-CPR stocks for tomorrow
    python3 cpr.py scan -i W                 # weekly CPR, for next week
    python3 cpr.py scan -d 2026-11-24        # as it stood on that date
    python3 cpr.py doctor                    # data and config health
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from cprscan.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
