"""Today's bars, fetched by this app and kept out of the shared cache.

### Why a separate store rather than a guard on the existing writer

`llreclaim/sources/cache.py` merges with "never evicts, new wins on overlap"
and has no completeness check. Fetching intraday through it would write the
half-formed candle into `LLReclaim/data/` — read by every scanner, every
backtest and the paper book across three projects. A partial bar there is
indistinguishable from a real one and corrects itself only at the next fetch,
so anything running in between computes correctly from a candle that does not
exist yet.

The shared cache's job is settled history. This app's need for a forming candle
is this app's problem, so it keeps its own store and overlays at read time.
Nothing here ever writes outside `data/live/`.

### Why it is written to disk at all rather than held in memory

A tick that fetched successfully should survive a restart, and the UI should be
able to say "this is the 12:15 bar, fetched at 12:47" even if the next fetch
fails. Holding it in memory would make a restart look like a market holiday.

### What is fetched

One day of bars (`lookback_days=1`), which for 60m is the current session and
for 1d is today. `YFinanceBarSource.fetch` is reused rather than reimplemented:
it batches, tolerates a bad symbol without failing the batch, and — the part
that matters here — returns frames **without writing anything**.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, datetime

from . import bootstrap  # noqa: F401  - puts the sibling projects on sys.path
from .paths import LIVE_DIR, ensure_dir
from .session import IST

from cprscan.bars import to_bars                              # noqa: E402
from llreclaim.sources.yfinance_source import YFinanceBarSource  # noqa: E402

log = logging.getLogger("live")

PARQUET = ".parquet"


@dataclass
class FetchReport:
    interval: str
    asked: int = 0
    got: int = 0
    bars: int = 0
    error: str = ""
    fetched_at: datetime | None = None
    symbols: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.error and self.got > 0


def _path(symbol: str, interval: str):
    return ensure_dir(LIVE_DIR / interval) / f"{symbol}{PARQUET}"


def fetch(symbols: list[str], interval: str,
          source: YFinanceBarSource | None = None) -> FetchReport:
    """Fetch today's bars and write them to the live store.

    Never raises. A failed fetch is reported and the caller falls back to the
    settled cache — a network problem should downgrade the scan to "closed
    candles only", not stop it.
    """
    report = FetchReport(interval=interval, asked=len(symbols))
    src = source or YFinanceBarSource()
    try:
        frames = src.fetch(symbols, interval, lookback_days=1)
    except Exception as exc:                      # noqa: BLE001 - reported, not raised
        report.error = f"{type(exc).__name__}: {exc}"
        log.error("live fetch failed for %s: %s", interval, exc)
        return report

    for symbol, frame in frames.items():
        if frame is None or len(frame) == 0:
            continue
        try:
            frame.to_parquet(_path(symbol, interval))
        except Exception as exc:                  # noqa: BLE001
            log.warning("could not write live %s %s: %s", symbol, interval, exc)
            continue
        report.got += 1
        report.bars += len(frame)
        report.symbols.append(symbol)

    report.fetched_at = datetime.now(IST)
    return report


def read(symbol: str, interval: str) -> list:
    """Today's bars for one symbol from the live store, or []."""
    path = _path(symbol, interval)
    if not path.exists():
        return []
    import pandas as pd
    try:
        return to_bars(pd.read_parquet(path))
    except Exception as exc:                      # noqa: BLE001
        log.warning("unreadable live file %s: %s", path, exc)
        return []


def overlay(settled: list, live: list) -> list:
    """Settled history with today's bars laid over the top.

    The live bars win on a shared timestamp, because they are newer. Note this
    is the same "new wins" rule the shared cache uses — the difference is only
    that it happens in memory, per read, and never reaches disk.
    """
    if not live:
        return settled
    by_ts = {b.ts: b for b in settled}
    by_ts.update({b.ts: b for b in live})
    return [by_ts[ts] for ts in sorted(by_ts)]


def stored_sessions(interval: str, probe: int = 3) -> set[date]:
    """Which sessions the live store holds, from a sample of its files.

    Sampled, because answering it exhaustively means parsing every parquet in
    the store — 218 symbols per interval — and the caller is a health endpoint,
    which is reached precisely when something is already slow or broken. A
    fetch writes every symbol in the same pass, so three files tell you the same
    thing as all of them.
    """
    folder = LIVE_DIR / interval
    if not folder.exists():
        return set()
    out: set[date] = set()
    for path in sorted(folder.glob(f"*{PARQUET}"))[:probe]:
        out.update(b.session for b in read(path.stem, interval))
    return out


def store_status(interval: str) -> dict:
    """What the live store holds for one interval, cheaply.

    File count and newest write come from the directory alone; the sessions
    come from a sample. Enough to answer "did this tick's fetch land?" without
    reading the whole store.
    """
    folder = LIVE_DIR / interval
    if not folder.exists():
        return {"files": 0, "written_at": None, "sessions": []}
    files = list(folder.glob(f"*{PARQUET}"))
    newest = max((f.stat().st_mtime for f in files), default=None)
    return {
        "files": len(files),
        "written_at": datetime.fromtimestamp(newest, IST).isoformat()
                      if newest else None,
        "sessions": sorted(str(d) for d in stored_sessions(interval)),
    }
