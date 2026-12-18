"""Locating the three sibling projects whose code this app runs.

### Why this app imports rather than shells out

The scanners are Python and so is this app, which means `cprscan.swing` can be
called directly. That is not merely tidier than a subprocess — it is what makes
the schedule feasible. A full F&O swing scan takes 26 seconds, almost all of it
reading bars from disk; re-running a CLI per scanner would take 13 minutes and
would not fit between 10:10 and the 10:15 close. Importing lets `runner.py`
load the bars **once** per tick and hand the same objects to every scanner.

### What is borrowed

- **CPR** (`cprscan`) — bars, cache, the CPR maths, weekly/monthly derivation
  verified against NSE bhavcopy, and the five swing filters with both sides
  already mirrored.
- **LLReclaim** (`llreclaim.indicators`) — the streaming pivot detector that
  cannot report a swing before it was knowable, and the swing-structure trend
  filter that *is* Dow's lower highs and lower lows.
- **DowBreakout** (`dowbreak.structure`) — armed Dow levels, already shifted a
  session so a level confirmed at D's close is only usable from D+1.

None of it is copied. A duplicated lookahead guard that silently stops matching
its original is the most expensive bug available in this kind of project.

Import this module before anything from those three packages.
"""

from __future__ import annotations

import sys
from pathlib import Path

import yaml

from .paths import CONFIG_DIR, resolve

PROJECTS = ("cpr", "llreclaim", "dowbreak")

_DONE = False


def _settings() -> dict:
    path = CONFIG_DIR / "settings.yaml"
    if not path.exists():
        raise FileNotFoundError(f"Missing config file: {path}")
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def project_root(key: str, settings: dict | None = None) -> Path:
    """Resolved root of a sibling project, or a readable error."""
    settings = settings if settings is not None else _settings()
    raw = (settings.get("paths") or {}).get(key)
    if not raw:
        raise KeyError(
            f"config/settings.yaml has no paths.{key}. It must point at that "
            f"project's root, e.g. paths.{key}: ../../{key.upper()}")
    root = resolve(raw)
    if not root.exists():
        raise FileNotFoundError(
            f"paths.{key} points at {root}, which does not exist. "
            f"Fix it in config/settings.yaml.")
    return root


def ensure_paths() -> dict[str, Path]:
    """Put the three projects on sys.path. Idempotent."""
    global _DONE
    settings = _settings()
    roots = {k: project_root(k, settings) for k in PROJECTS}
    if not _DONE:
        for root in roots.values():
            entry = str(root)
            if entry not in sys.path:
                # Appended, not inserted at 0: this app's own modules must win
                # a name clash with a sibling's.
                sys.path.append(entry)
        _DONE = True
    return roots


ensure_paths()
