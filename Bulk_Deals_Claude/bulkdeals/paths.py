"""Filesystem anchoring.

Every path is resolved against the project root (the parent of this package),
never against the current working directory, so the tools run identically from
any shell location.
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


def unique_path(path: Path) -> Path:
    """Return `path`, or `path` with a numeric suffix if it already exists.

    Archiving must never silently overwrite an earlier download of the same name.
    """
    if not path.exists():
        return path
    stem, suffix, parent = path.stem, path.suffix, path.parent
    for n in range(1, 1000):
        candidate = parent / f"{stem}__{n}{suffix}"
        if not candidate.exists():
            return candidate
    raise RuntimeError(f"Cannot find a free filename for {path}")
