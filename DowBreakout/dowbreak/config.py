"""This project's own settings, plus borrowed access to CPR's cache and lists.

Two configurations are in play and they answer different questions.

- **This file's `settings.yaml`** owns the strategy: pivot strength, how many
  swings make a downtrend, which gates are on, what a trade costs.
- **CPR's config** owns the data: where the bar cache is, whether weekly and
  monthly bars are derived from the daily series, and what `fno` means as a
  list of symbols.

The second is deliberately not duplicated here. The derive-periods decision in
particular was settled by a measurement — a separately-fetched weekly series
carried a half-formed bar and made 213 of 215 F&O weekly bars wrong — and a
second copy of that flag is a second chance to get it wrong.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

import yaml

from . import bootstrap
from .paths import CONFIG_DIR

from cprscan.cache import BarCache                    # noqa: E402
from cprscan.config import load_config as _cpr_config  # noqa: E402


@dataclass
class Config:
    settings: dict[str, Any]
    fingerprint: str = ""

    def get(self, dotted: str, default: Any = None) -> Any:
        node: Any = self.settings
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    @property
    def cpr(self):
        """CPR's own Config, for the cache path and the universe lists."""
        return _cpr_config(str(bootstrap.project_root("cpr") / "config"))

    def symbols(self, index: str | None = None) -> list[str]:
        return self.cpr.symbols(index or self.get("universe.default", "fno"))

    def cache(self) -> BarCache:
        """CPR's bar cache, with CPR's own derive setting honoured.

        Note the path inside CPR's settings is relative to CPR's root, so it
        is resolved there rather than here — `cfg.path()` does that.
        """
        cpr = self.cpr
        return BarCache(cpr.path("cache"),
                        derive_periods=cpr.get("paths.derive_periods", True))


@lru_cache(maxsize=2)
def load_config() -> Config:
    path = CONFIG_DIR / "settings.yaml"
    if not path.exists():
        raise FileNotFoundError(f"Missing config file: {path}")
    raw = path.read_bytes()
    return Config(settings=yaml.safe_load(raw.decode("utf-8")) or {},
                  fingerprint=hashlib.sha256(raw).hexdigest()[:12])
