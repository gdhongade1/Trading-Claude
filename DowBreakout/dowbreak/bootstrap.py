"""Locating the two sibling projects this one is built on.

### What is borrowed, and why none of it is copied here

- **CPR** (`cprscan`, `backtest.engine`) — the bar cache, the CPR maths, the
  derivation of weekly and monthly bars from a daily series verified against
  NSE's published bhavcopy, and a backtest engine that already encodes how
  fills, gaps and ambiguous bars must be handled.
- **LLReclaim** (`llreclaim.indicators`) — a streaming pivot detector that
  cannot report a swing before it was knowable, the swing-structure trend
  filter that *is* Dow's "lower highs and lower lows", and ATR.

Copying any of it would create a second version to drift from the first. That
is the same argument CPR makes for reading LLReclaim's bars instead of
fetching its own, and it applies with more force to code than to data: a
duplicated lookahead guard that silently stops matching its original is the
single most expensive bug available in this kind of project.

### Why the paths are configuration

`import cprscan` only works once that project's root is on `sys.path`, and
where it sits is a property of this machine, not of the strategy. Both roots
come from `config/settings.yaml`. A missing one raises here, naming the key
and the path it tried, rather than surfacing as a bare `ModuleNotFoundError`
three imports later.

Import this module before anything from `cprscan` or `llreclaim`.
"""

from __future__ import annotations

import sys
from pathlib import Path

import yaml

from .paths import CONFIG_DIR, resolve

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
            f"config/settings.yaml has no paths.{key}. It must point at the "
            f"{key.upper()} project root, e.g. paths.{key}: ../{key.upper()}")
    root = resolve(raw)
    if not root.exists():
        raise FileNotFoundError(
            f"paths.{key} points at {root}, which does not exist. "
            f"Fix it in config/settings.yaml.")
    return root


def ensure_paths() -> dict[str, Path]:
    """Put CPR and LLReclaim on sys.path. Idempotent."""
    global _DONE
    settings = _settings()
    roots = {key: project_root(key, settings) for key in ("cpr", "llreclaim")}
    if not _DONE:
        for root in roots.values():
            entry = str(root)
            if entry not in sys.path:
                # Appended, not inserted at 0: this project's own modules must
                # win a name clash with a sibling's.
                sys.path.append(entry)
        _DONE = True
    return roots


ensure_paths()
