"""Put the sibling projects on `sys.path`, and nothing else.

This package imports from CPR, LLReclaim and nowhere else writes. Importing it
for its side effect — the same pattern `dowbreak/bootstrap.py` and
`ScannerApp/backend/app/bootstrap.py` already use — keeps the path juggling in
one file instead of at the top of four.

### Why this package is not called `backtest`

CPR already ships a top-level package named `backtest`, and this code imports
`backtest.engine` from it. Two directories called `backtest` on `sys.path`
resolve by path order, so `import backtest.engine` would silently pick whichever
came first. A wrong-module import that still runs is exactly the failure mode
this toolchain is built to avoid, so the name is different and the ambiguity
does not exist.

### The cache path needs resolving, not reading

`cprscan.config` stores the bar cache as `../LLReclaim/data/bars` — relative to
the CPR project directory. `CPR/backtest/run.py` gets away with using it raw
because it is run from inside CPR. Run from here it would resolve against the
wrong parent and report an empty cache, which looks identical to a strategy that
never triggers. `cache_root()` anchors it to CPR explicitly.
"""

from __future__ import annotations

import sys
from pathlib import Path

# .../Trading-Claude/ScannerApp/stack_backtest/bootstrap.py
STACK_BACKTEST = Path(__file__).resolve().parent
SCANNER_APP = STACK_BACKTEST.parent
WORKSPACE = SCANNER_APP.parent

CPR = WORKSPACE / "CPR"
LLRECLAIM = WORKSPACE / "LLReclaim"

# CPR first: it owns both `cprscan` and the `backtest` engine being reused.
for _project in (CPR, LLRECLAIM):
    _path = str(_project)
    if _project.exists() and _path not in sys.path:
        sys.path.insert(0, _path)


def cache_root() -> Path:
    """Absolute path to the shared bar cache, however CPR spells it.

    Resolved against the CPR directory because that is what the relative path in
    `config.yaml` is relative to.
    """
    from cprscan.config import load_config

    configured = load_config().get("paths.cache", "../LLReclaim/data/bars")
    candidate = Path(configured)
    if candidate.is_absolute():
        return candidate
    return (CPR / candidate).resolve()
