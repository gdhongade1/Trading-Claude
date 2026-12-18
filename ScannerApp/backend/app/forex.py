"""Forex bars: a second cache, a second market, the same two cache classes.

### Why forex has its own cache root

The shared cache at `LLReclaim/data/bars/` is NSE equities, and three other
projects read it without asking what is in it. An `EURUSD=X.parquet` sitting in
there would surface from `cache.symbols()` into CPR's universes and could reach
an NSE backtest, where it is not merely irrelevant but nonsensical — a currency
pair has no sector, no turnover in rupees and no 15:30 close.

So forex lives at `ScannerApp/backend/data/forex/`, under the only app that
consumes it. Under ScannerApp rather than LLReclaim because forex history is
re-fetchable: the provider serves 730 days of 60m bars, where the NSE intraday
window is 60 days and is the reason LLReclaim's cache has a backup script at all.

### Nothing here reimplements a cache

Two classes already exist and both are reused as they are:

    cprscan.cache.BarCache         reader   list[Bar], weekly/monthly derived
    llreclaim.sources.cache.BarCache  writer  merge(), the forming-bar guard

The writer is constructed with `market=FOREX`, which is the whole reason the
`Market` model was added. Under NSE rules a bar stamped 17:00 gets an end of
15:30 — earlier than its own start — so every evening forex bar would read
complete while still accumulating and `merge` would write it. Measured directly
before the model existed; see `llreclaim/bars.py`.

### Filenames

`EURUSD=X` needs no mangling. CPR's `_mangle` substitutes only `&` and `/`, and
`=` is legal in a filename on every platform this runs on, so the ticker
round-trips through `_mangle`/`_unmangle` unchanged.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from . import bootstrap  # noqa: F401  - puts the sibling projects on sys.path
from . import config

log = logging.getLogger("forex")

# The five pairs. Gold was asked for and dropped: XAUUSD=X and XAU=X both 404 on
# this provider, and the nearest substitute (GC=F, COMEX futures) is a different
# instrument with a daily 17:00-18:00 ET maintenance break — a second session
# shape for one symbol. These five are all continuous Mon-Fri, so the market
# model has exactly one new entry.
PAIRS = ("EURUSD=X", "USDJPY=X", "USDCHF=X", "USDCAD=X", "GBPUSD=X")

# How a pair is shown. The provider's `=X` suffix is noise on screen.
def label(symbol: str) -> str:
    return symbol.removesuffix("=X")


@dataclass(frozen=True, slots=True)
class FetchReport:
    interval: str
    asked: int = 0
    got: int = 0
    written: int = 0
    error: str = ""

    @property
    def ok(self) -> bool:
        return not self.error and self.got > 0


def symbols() -> list[str]:
    """The configured pairs, falling back to all five."""
    return list(config.settings().forex.symbols or PAIRS)


def root() -> Path:
    return config.settings().forex.cache_path


def reader():
    """Read-only view, weekly and monthly DERIVED from the daily series.

    Same `derive_periods=True` reasoning as the NSE cache: a period series
    fetched directly disagrees with one built from the days inside it.
    """
    from cprscan.cache import BarCache
    return BarCache(root(), derive_periods=True)


def writer():
    """The merging cache, told it is a continuous market."""
    from llreclaim.bars import FOREX
    from llreclaim.sources.cache import BarCache
    return BarCache(root(), market=FOREX)


def fetch(intervals: tuple[str, ...], lookback_days: int = 7,
          source=None) -> list[FetchReport]:
    """Pull `intervals` for every configured pair into the forex cache.

    Never raises. A failed fetch is reported and the board falls back to
    whatever is already on disk — the same degradation the NSE boards have, where
    `covers()` then refuses to call a stale board today's.
    """
    from llreclaim.sources.yfinance_source import YFinanceBarSource

    src = source or YFinanceBarSource()
    cache = writer()
    pairs = symbols()
    out: list[FetchReport] = []

    for interval in intervals:
        report = FetchReport(interval=interval, asked=len(pairs))
        try:
            frames = src.fetch(pairs, interval, lookback_days=lookback_days)
        except Exception as exc:                  # noqa: BLE001 - reported
            out.append(FetchReport(interval=interval, asked=len(pairs),
                                   error=f"{type(exc).__name__}: {exc}"))
            log.warning("forex %s fetch failed: %s", interval, exc)
            continue

        written = 0
        for symbol, frame in (frames or {}).items():
            if frame is None or len(frame) == 0:
                continue
            # The guard inside merge() holds back the forming bar. That is the
            # point of constructing the writer with market=FOREX.
            written += cache.merge(symbol, interval, frame).total
        out.append(FetchReport(interval=interval, asked=len(pairs),
                               got=len(frames or {}), written=written))
        log.info("forex %s: %d/%d pairs, %d bars on disk", interval,
                 len(frames or {}), len(pairs), written)

    return out
