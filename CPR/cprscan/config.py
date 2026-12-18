"""Configuration, with a content hash stamped into every scan.

The fingerprint matters because these thresholds are meant to be swept: a
watchlist is meaningless without knowing which settings produced it.
"""

from __future__ import annotations

import copy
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
    universe: dict[str, Any]
    fingerprint: str = ""
    overrides: list[str] = field(default_factory=list)

    def get(self, dotted: str, default: Any = None) -> Any:
        node: Any = self.settings
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def path(self, key: str) -> Path:
        return resolve(self.get(f"paths.{key}", key))

    def symbols(self, name: str | None = None) -> list[str]:
        name = name or self.get("universe.default") or "fno"
        lists = self.universe.get("lists", {}) or {}
        if name not in lists:
            raise KeyError(
                f"Unknown universe '{name}'. Known: {', '.join(sorted(lists)) or '(none)'}"
            )
        return list(lists[name] or [])

    def sectors(self) -> dict[str, str]:
        """{symbol -> NSE Industry}, for the concentration cap.

        Empty when universe.yaml carries no `sectors` block. Callers must read
        that as "cap unavailable" and say so, not as "every name shares one
        sector" — which would keep only the first of every list.
        """
        return dict(self.universe.get("sectors") or {})


def apply_overrides(cfg: Config, pairs: list[str] | None) -> Config:
    """`dotted.key=value` overrides. They change the fingerprint, so a swept
    scan never claims the base config's identity."""
    if not pairs:
        return cfg
    settings = copy.deepcopy(cfg.settings)
    applied: list[str] = []
    for pair in pairs:
        if "=" not in pair:
            raise ValueError(f"--set expects dotted.key=value, got '{pair}'")
        key, raw = pair.split("=", 1)
        value = yaml.safe_load(raw)
        node = settings
        parts = key.strip().split(".")
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        node[parts[-1]] = value
        applied.append(f"{key}={raw}")
    digest = hashlib.sha256(cfg.fingerprint.encode())
    digest.update("|".join(sorted(applied)).encode())
    return Config(settings=settings, universe=cfg.universe,
                  fingerprint=digest.hexdigest()[:12],
                  overrides=cfg.overrides + applied)


@lru_cache(maxsize=4)
def load_config(config_dir: str | None = None) -> Config:
    cdir = Path(config_dir) if config_dir else CONFIG_DIR
    files = {"settings": cdir / "settings.yaml", "universe": cdir / "universe.yaml"}
    data = {}
    digest = hashlib.sha256()
    for name, p in files.items():
        if not p.exists():
            raise FileNotFoundError(f"Missing config file: {p}")
        data[name] = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        digest.update(p.read_bytes())
    return Config(settings=data["settings"], universe=data["universe"],
                  fingerprint=digest.hexdigest()[:12])
