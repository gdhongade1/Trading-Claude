#!/usr/bin/env python3
"""Entry point. Runs from any working directory.

    python3 llr.py doctor                   # environment + cache health
    python3 llr.py universe --refresh       # re-pull NSE index constituents
    python3 llr.py fetch --interval 15m     # accumulate bars into the cache
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from llreclaim.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
