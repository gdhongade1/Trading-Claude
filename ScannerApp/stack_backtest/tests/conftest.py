"""Make `stack_backtest` importable however pytest is invoked.

Importing the package runs its `bootstrap`, which is what puts CPR and
LLReclaim on the path — so `cprscan` and `llreclaim` are available to the tests
without repeating the path juggling here.
"""

from __future__ import annotations

import sys
from pathlib import Path

SCANNER_APP = Path(__file__).resolve().parents[2]
if str(SCANNER_APP) not in sys.path:
    sys.path.insert(0, str(SCANNER_APP))

import stack_backtest  # noqa: E402,F401  - triggers the sibling-project path setup
