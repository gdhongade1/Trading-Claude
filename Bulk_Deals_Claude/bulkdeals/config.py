"""Configuration loading with a content hash stamped into every report."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from .paths import CONFIG_DIR, resolve


@dataclass
class Config:
    settings: dict[str, Any]
    institutions: dict[str, Any]
    symbols: dict[str, Any]
    fingerprint: str = ""
    sources: list[Path] = field(default_factory=list)

    def get(self, dotted: str, default: Any = None) -> Any:
        node: Any = self.settings
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    # Convenience accessors used all over the codebase.
    def path(self, key: str) -> Path:
        return resolve(self.get(f"paths.{key}", key))

    @property
    def archive_subdir(self) -> str:
        return self.get("paths.archive_subdir", "done")


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise FileNotFoundError(f"Missing config file: {path}")
    with path.open("r", encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


@lru_cache(maxsize=4)
def load_config(config_dir: str | None = None) -> Config:
    cdir = Path(config_dir) if config_dir else CONFIG_DIR
    files = {
        "settings": cdir / "settings.yaml",
        "institutions": cdir / "institutions.yaml",
        "symbols": cdir / "symbols.yaml",
    }
    data = {name: _read_yaml(p) for name, p in files.items()}

    digest = hashlib.sha256()
    for p in files.values():
        digest.update(p.read_bytes())

    return Config(
        settings=data["settings"],
        institutions=data["institutions"],
        symbols=data["symbols"],
        fingerprint=digest.hexdigest()[:12],
        sources=list(files.values()),
    )
