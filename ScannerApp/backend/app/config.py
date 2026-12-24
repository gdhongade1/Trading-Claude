"""settings.yaml, loaded and checked once.

Paths are verified at load, so a wrong `cpr:` entry fails here, naming the key,
rather than surfacing as a `ModuleNotFoundError` three imports later with
nothing in the message pointing at the config file.

No credentials live here or in settings.yaml. Alerting in LLReclaim reads
`CALLMEBOT_APIKEY`, `TWILIO_AUTH_TOKEN` and the rest from the environment, and
that stays the case — a config file is committed, an environment variable is
not.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import time
from functools import lru_cache
from pathlib import Path

import yaml

from .paths import CONFIG_DIR, PROJECT_ROOT, resolve

SETTINGS = CONFIG_DIR / "settings.yaml"
DAYS = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}


def _time(text: str) -> time:
    h, m = str(text).split(":")[:2]
    return time(int(h), int(m))


@dataclass(frozen=True, slots=True)
class Schedule:
    hourly: tuple[time, ...] = ()
    daily: tuple[time, ...] = ()
    weekly: tuple[time, ...] = ()
    weekly_day: int = 4                      # Friday
    run_on_startup: bool = True


@dataclass(frozen=True, slots=True)
class Settle:
    """Post-close refresh of the shared cache. See settle.py."""

    at: time | None = None
    intervals: tuple[str, ...] = ()
    command: tuple[str, ...] = ()
    timeout_seconds: float = 1800.0
    enabled: bool = True

    @property
    def active(self) -> bool:
        return bool(self.enabled and self.at and self.intervals
                    and self.command)


@dataclass(frozen=True, slots=True)
class Forex:
    """The second market. See boards.py and llreclaim.bars.Market.

    `interval` is settable because production is 60m while the board is first
    being exercised at 5m — forex trades 24x5, so it is the only board that can
    prove the scheduler fires on its own without waiting for NSE to reopen.
    Nothing else differs between the two intervals, which is what makes it a
    test of the schedule rather than of a second code path.
    """

    enabled: bool = False
    interval: str = "60m"
    symbols: tuple[str, ...] = ()
    every_minutes: int = 60
    cache_path: Path = PROJECT_ROOT / "data" / "forex"

    @property
    def active(self) -> bool:
        return bool(self.enabled and self.symbols and self.interval)


@dataclass(frozen=True, slots=True)
class Terminal:
    """Where the Trade button sends you. Config, not code.

    This app does not place orders and is not going to; it finds names, and
    the order goes somewhere that can route it. Which somewhere is a setting,
    so pointing at a different broker never means editing TSX.

    `symbol_param` is the deep-link. It was empty for one commit because
    watching tradingcharts' address bar while switching instruments showed no
    change, and that read was WRONG: the terminal does not WRITE the symbol
    into the URL as you click around, but it does READ one on load. Its
    bundle parses `?symbol=`, and when the value is a plain ticker rather
    than its internal `EXCH:SEG:ID:TICKER` form it resolves the ticker
    against the datafeed's own symbol search. Verified against the live site,
    not just the bundle - `?symbol=RELIANCE&interval=60` loads
    "RELIANCE - 60 - NSE".

    `interval_param` carries the timeframe the same way, through `intervals`,
    which maps OUR board ids to the terminal's codes. The terminal's accepted
    set is `5S 15S 30S 1 2 ... 60 75 120 ... D 1D 2D 3D W 1W M 1M 3M 6M 12M`;
    anything outside it is ignored rather than rejected, so a wrong entry
    here means the terminal's default timeframe, never an error.

    An absent `symbol_param` still works: the frontend falls back to opening
    the bare URL and copying the symbol to the clipboard.
    """

    enabled: bool = False
    name: str = ""
    url: str = ""
    symbol_param: str = ""
    interval_param: str = ""
    # board id -> the terminal's code for that timeframe.
    intervals: dict[str, str] = field(default_factory=dict)


# A universe this app defines, rather than one of CPR's named lists.
#
# "All" means every name the board actually scanned, which is already exactly
# the union of the offered lists - see `scan_universe`. So it is the UNFILTERED
# view of the run, not a sixth index to fetch, and it costs nothing.
#
# Deliberately NOT a list in CPR's universe.yaml: written there it would be a
# second definition of the same set, and the moment `universe.offer` changed
# the two would disagree and the board would hide rows under a button labelled
# "All". Resolved from `offered()` here, it cannot.
ALL = "all"


@dataclass(frozen=True, slots=True)
class Settings:
    cpr: Path
    llreclaim: Path
    dowbreak: Path
    universe: str = "fno"
    # Which universes the UI offers as filters. The scan runs over their union;
    # see `scan_universe` and the note in settings.yaml.
    universe_offer: tuple[str, ...] = ("fno",)
    sma_periods: tuple[int, ...] = (20, 50, 200)
    cluster_pct: float = 3.0
    max_width_pct: float = 0.15
    # Unimplemented, and kept only so an existing settings.yaml still loads -
    # see the note in settings.yaml. Nothing reads it.
    about_to_close_pct: float = 0.5
    # How far through its period a forming bar must be before an
    # ABOUT_TO_CLOSE scanner reads it. Reaches `session.choose` through
    # `runner.run(min_progress=)`.
    forming_min_progress: float = 0.75
    store_path: Path = PROJECT_ROOT / "data" / "scans.db"
    keep_days: int = 180
    schedule: Schedule = field(default_factory=Schedule)
    settle: Settle = field(default_factory=Settle)
    forex: Forex = field(default_factory=Forex)
    terminal: Terminal = field(default_factory=Terminal)

    def check(self) -> list[str]:
        """Problems that would make the app misbehave, as readable lines."""
        bad = []
        for name in ("cpr", "llreclaim", "dowbreak"):
            path = getattr(self, name)
            if not path.is_dir():
                bad.append(f"paths.{name}: {path} is not a directory")
        if not self.sma_periods:
            bad.append("scan.sma_periods is empty")
        if set(self.universe_offer) <= {ALL}:
            # "All" is the union of the OTHER offered lists, so on its own it
            # is the empty set and the board would scan nothing while looking
            # configured. Caught here rather than discovered as a quiet market.
            bad.append("universe.offer must name at least one real list "
                       "besides 'all', which is their union")
        return bad


def load(path: Path | None = None) -> Settings:
    raw = yaml.safe_load((path or SETTINGS).read_text()) or {}
    paths = raw.get("paths") or {}
    scan = raw.get("scan") or {}
    store = raw.get("store") or {}
    sched = raw.get("schedule") or {}
    weekly = sched.get("weekly") or {}
    stl = raw.get("settle") or {}
    fx = raw.get("forex") or {}
    term = raw.get("terminal") or {}

    settings = Settings(
        cpr=resolve(paths.get("cpr", "../../CPR")).resolve(),
        llreclaim=resolve(paths.get("llreclaim", "../../LLReclaim")).resolve(),
        dowbreak=resolve(paths.get("dowbreak", "../../DowBreakout")).resolve(),
        universe=(raw.get("universe") or {}).get("default", "fno"),
        universe_offer=tuple(
            (raw.get("universe") or {}).get("offer", None)
            or [(raw.get("universe") or {}).get("default", "fno")]),
        sma_periods=tuple(scan.get("sma_periods") or (20, 50, 200)),
        cluster_pct=float(scan.get("cluster_pct", 3.0)),
        max_width_pct=float(scan.get("max_width_pct", 0.15)),
        about_to_close_pct=float(scan.get("about_to_close_pct", 0.5)),
        forming_min_progress=float(scan.get("forming_min_progress", 0.75)),
        store_path=resolve(store.get("path", "data/scans.db")),
        keep_days=int(store.get("keep_days", 180)),
        schedule=Schedule(
            hourly=tuple(_time(t) for t in sched.get("hourly") or ()),
            daily=tuple(_time(t) for t in sched.get("daily") or ()),
            weekly=tuple(_time(t) for t in weekly.get("times") or ()),
            weekly_day=DAYS.get(str(weekly.get("day", "fri")).lower()[:3], 4),
            run_on_startup=bool(sched.get("run_on_startup", True)),
        ),
        settle=Settle(
            at=_time(stl["at"]) if stl.get("at") else None,
            intervals=tuple(stl.get("intervals") or ()),
            command=tuple(str(p) for p in (stl.get("command") or ())),
            timeout_seconds=float(stl.get("timeout_seconds", 1800)),
            enabled=bool(stl.get("enabled", True)),
        ),
        forex=Forex(
            enabled=bool(fx.get("enabled", False)),
            interval=str(fx.get("interval", "60m")),
            symbols=tuple(str(s) for s in (fx.get("symbols") or ())),
            every_minutes=int(fx.get("every_minutes", 60)),
            cache_path=resolve(fx.get("cache_path", "data/forex")),
        ),
        terminal=Terminal(
            enabled=bool(term.get("enabled", False)),
            name=str(term.get("name", "")),
            url=str(term.get("url", "")),
            symbol_param=str(term.get("symbol_param", "")),
            interval_param=str(term.get("interval_param", "")),
            intervals={str(k): str(v)
                       for k, v in (term.get("intervals") or {}).items()},
        ),
    )

    problems = settings.check()
    if problems:
        raise ValueError("settings.yaml: " + "; ".join(problems))
    return settings


@lru_cache(maxsize=1)
def settings() -> Settings:
    """The loaded settings. `SCANNER_SETTINGS` overrides the file, for tests."""
    override = os.environ.get("SCANNER_SETTINGS")
    return load(Path(override) if override else None)


# --------------------------------------------------------------------------- #
# The universe and the cache come from CPR's own config, not from a second copy
# here. Both projects must agree on which symbols and which bars, and the way to
# guarantee that is to have one source. CPR's `paths.resolve` anchors to CPR's
# root, so `../LLReclaim/data/bars` points at the shared cache from any cwd.
# --------------------------------------------------------------------------- #

@lru_cache(maxsize=1)
def cpr_config():
    from . import bootstrap  # noqa: F401  - sys.path first
    from cprscan.config import load_config
    return load_config(str(settings().cpr / "config"))


@lru_cache(maxsize=1)
def bar_cache():
    """Read-only view of the shared, settled bar cache.

    `derive_periods=True` so weekly and monthly come from the daily series
    through CPR's `derive.py` — the derivation verified against NSE bhavcopy —
    rather than from the cache's own 1wk/1mo folders, which were written
    mid-period and are wrong.
    """
    from . import bootstrap  # noqa: F401
    from cprscan.cache import BarCache
    cfg = cpr_config()
    cache = BarCache(cfg.get("paths.cache"), derive_periods=True)
    if not cache.available():
        raise FileNotFoundError(
            f"bar cache not found at {cache.root}. Check paths.cache in "
            f"{settings().cpr}/config/settings.yaml.")
    return cache


def universe(name: str | None = None) -> list[str]:
    name = name or settings().universe
    return scan_universe() if name == ALL else cpr_config().symbols(name)


def offered() -> tuple[str, ...]:
    """The universes the UI may filter by, in the order it shows them."""
    return settings().universe_offer


def scan_universe() -> list[str]:
    """Every symbol any offered universe contains, sorted and de-duplicated.

    The board scans this ONCE and filters by membership when it is read, so a
    filter button costs a database read instead of a rescan. The union is only
    worth scanning because it is barely larger than its largest member: every
    Nifty tier is contained in nifty500, and F&O contributes exactly one name
    outside it.

    Keep it in sync with `offered()` by construction rather than by hand - a
    universe offered as a filter but missing from the scan would show an empty
    list and look like a quiet market.
    """
    names: set[str] = set()
    for name in offered():
        if name == ALL:
            # Resolved FROM this union, so it contributes nothing to it. The
            # alternative is unbounded recursion rather than a wrong answer.
            continue
        names.update(cpr_config().symbols(name))
    return sorted(names)
