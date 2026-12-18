"""Filesystem anchoring.

Every path resolves against the backend root, never the current working
directory, so the app behaves identically whether started by uvicorn, by a
test, or by the scheduler. Same contract as CPR's, LLReclaim's and
DowBreakout's `paths.py`.
"""

from __future__ import annotations

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = PROJECT_ROOT / "config"
DATA_DIR = PROJECT_ROOT / "data"

# Intraday bars the app fetches itself. Deliberately NOT inside
# LLReclaim/data/: that cache is read by every backtest in three projects and
# must contain only settled bars. See live.py.
LIVE_DIR = DATA_DIR / "live"


def resolve(rel: str | Path) -> Path:
    p = Path(rel)
    return p if p.is_absolute() else (PROJECT_ROOT / p)


def ensure_dir(path: str | Path) -> Path:
    p = resolve(path)
    p.mkdir(parents=True, exist_ok=True)
    return p
