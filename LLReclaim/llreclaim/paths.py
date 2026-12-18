"""Filesystem anchoring.

Every path resolves against the project root (the parent of this package), never
against the current working directory, so the tools behave identically from any
shell location. Same contract as Bulk_Deals_Claude's paths.py.
"""

from __future__ import annotations

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = PROJECT_ROOT / "config"


def resolve(rel: str | Path) -> Path:
    p = Path(rel)
    return p if p.is_absolute() else (PROJECT_ROOT / p)


def ensure_dir(path: str | Path) -> Path:
    p = resolve(path)
    p.mkdir(parents=True, exist_ok=True)
    return p
