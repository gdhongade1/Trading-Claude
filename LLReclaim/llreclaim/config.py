"""Configuration loading with a content hash stamped into every report.

The fingerprint matters more here than in an EOD tool: a backtest result is
meaningless without knowing which parameter set produced it, and these settings
are meant to be swept. Every report carries the hash of the config that made it.
"""

from __future__ import annotations

import copy
import hashlib
from dataclasses import dataclass, field, replace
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
    sources: list[Path] = field(default_factory=list)
    overrides: list[str] = field(default_factory=list)
    preset: str = ""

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
        """Resolve a named universe list.

        Precedence: explicit argument, then settings.yaml, then the `default`
        universe.yaml's own refresh wrote. Both files carry a default and only
        naming the order stops them disagreeing silently.
        """
        name = (name
                or self.get("universe.default")
                or self.universe.get("default")
                or "nifty200")
        lists = self.universe.get("lists", {}) or {}
        if name not in lists:
            raise KeyError(
                f"Unknown universe '{name}'. Known: {', '.join(sorted(lists)) or '(none)'}"
            )
        return list(lists[name] or [])

    def sectors(self) -> dict[str, str]:
        """{symbol -> NSE Industry}, for the portfolio concentration cap.

        Returns {} when `universe --refresh` has not been run since sector
        capture was added. Callers must treat an empty map as "cap unavailable"
        and say so, rather than as "every name is in the same sector" — which
        would reject all but the first position of every day.
        """
        return dict(self.universe.get("sectors") or {})


def apply_preset(cfg: Config, name: str | None) -> Config:
    """Apply a named bundle from `presets` in settings.yaml.

    Holding period changes several settings together, and getting one wrong
    fails quietly rather than loudly: a daily strategy taxed at intraday rates,
    or one whose setups are killed at 15:15 each evening, still produces a
    confident report. A preset makes the whole set one choice.
    """
    if not name:
        return cfg

    presets = cfg.get("presets") or {}
    bundle = presets.get(name)
    if bundle is None:
        raise ValueError(
            f"Unknown preset '{name}'. Defined: {', '.join(sorted(presets)) or '(none)'}"
        )

    pairs = [f"{key}={yaml.safe_dump(value).strip()}" for key, value in bundle.items()]
    out = apply_overrides(cfg, pairs)
    return replace(out, preset=name)


def apply_overrides(cfg: Config, pairs: list[str] | None) -> Config:
    """Return a copy of `cfg` with `dotted.key=value` overrides applied.

    Parameter sweeps are the main thing this project will be asked to do, and
    editing settings.yaml between runs loses track of which file produced which
    report. Overrides change the fingerprint, so the report still identifies
    its own parameter set.
    """
    if not pairs:
        return cfg

    settings = copy.deepcopy(cfg.settings)
    applied: list[str] = []

    for pair in pairs:
        if "=" not in pair:
            raise ValueError(f"--set expects dotted.key=value, got '{pair}'")
        key, raw = pair.split("=", 1)
        # yaml parses 1.5, true, null and bare strings the same way the file does.
        value = yaml.safe_load(raw)

        node = settings
        parts = key.strip().split(".")
        for part in parts[:-1]:
            node = node.setdefault(part, {})
            if not isinstance(node, dict):
                raise ValueError(f"--set {key}: '{part}' is not a section")
        node[parts[-1]] = value
        applied.append(f"{key}={raw}")

    digest = hashlib.sha256(cfg.fingerprint.encode())
    digest.update("|".join(sorted(applied)).encode())

    return Config(
        settings=settings,
        universe=cfg.universe,
        fingerprint=digest.hexdigest()[:12],
        sources=list(cfg.sources),
        overrides=(cfg.overrides + applied),
        preset=cfg.preset,
    )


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
        "universe": cdir / "universe.yaml",
    }
    data = {name: _read_yaml(p) for name, p in files.items()}

    digest = hashlib.sha256()
    for p in files.values():
        digest.update(p.read_bytes())

    return Config(
        settings=data["settings"],
        universe=data["universe"],
        fingerprint=digest.hexdigest()[:12],
        sources=list(files.values()),
    )
