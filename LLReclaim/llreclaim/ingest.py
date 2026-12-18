"""Fetch bars from a source and accumulate them into the cache.

Thin by design: the source knows how to download, the cache knows how to merge
without losing history, and this module only sequences the two and reports what
changed. A re-run with no new bars is a no-op and says so.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .config import Config, load_config
from .logging_setup import get_logger
from .sources.base import IBarSource
from .sources.cache import BarCache, MergeStats
from .sources.resample import base_interval, is_derived, resample
from .sources.yfinance_source import YFinanceBarSource

log = get_logger("ingest")


@dataclass
class IngestReport:
    interval: str
    requested: int = 0
    returned: int = 0
    stats: list[MergeStats] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)

    @property
    def bars_added(self) -> int:
        return sum(s.added for s in self.stats)

    @property
    def bars_revised(self) -> int:
        return sum(s.revised for s in self.stats)

    @property
    def total_bars(self) -> int:
        return sum(s.total for s in self.stats)

    @property
    def corporate_actions(self) -> list[MergeStats]:
        return [s for s in self.stats if s.rescaled_by is not None]

    @property
    def is_noop(self) -> bool:
        return all(s.is_noop for s in self.stats) if self.stats else True

    def summary(self) -> str:
        if not self.stats:
            return f"{self.interval}: nothing fetched ({len(self.missing)} symbols unavailable)"
        head = (f"{self.interval}: {self.returned}/{self.requested} symbols, "
                f"+{self.bars_added} new bars, {self.bars_revised} revised, "
                f"{self.total_bars} total on disk")
        if self.missing:
            head += f", {len(self.missing)} unavailable"
        if self.corporate_actions:
            names = ", ".join(s.symbol for s in self.corporate_actions)
            head += f"\n  corporate actions rescaled: {names}"
        return head


def _fetch_derived(source, symbols: list[str], interval: str,
                   days: int | None, cfg: Config) -> dict:
    """Fetch a derived interval by downloading its base and aggregating.

    Chunked when the source supports it, because the base resolution for a
    derived interval is always the one with the shortest per-request window —
    1m serves 7 days at a time and ~30 in total, and taking only the first
    7 would cut the resulting sample by four.
    """
    base = base_interval(interval)
    base_days = (cfg.get("data.max_lookback_days") or {}).get(base)
    want = days or base_days or 30

    log.info("fetching %d symbols @ %s (base %s, %dd) from %s",
             len(symbols), interval, base, want, source.name)

    if hasattr(source, "fetch_chunked"):
        raw = source.fetch_chunked(symbols, base, lookback_days=want)
    else:
        raw = source.fetch(symbols, base, lookback_days=want)

    out = {}
    for sym, frame in raw.items():
        agg = resample(frame, interval)
        if agg is not None and len(agg):
            out[sym] = agg
    log.info("resampled %s -> %s for %d symbols", base, interval, len(out))
    return out


def build_source(cfg: Config) -> IBarSource:
    """Factory. The only place that names a concrete source."""
    return YFinanceBarSource(
        batch_size=int(cfg.get("data.batch_size", 40)),
        pause_s=float(cfg.get("data.pause_between_batches_s", 0.5)),
        suffix=str(cfg.get("universe.yahoo_suffix", ".NS")),
    )


def fetch(interval: str, symbols: list[str] | None = None,
          cfg: Config | None = None, source: IBarSource | None = None,
          cache: BarCache | None = None, lookback_days: int | None = None,
          dry_run: bool = False) -> IngestReport:
    cfg = cfg or load_config()
    source = source or build_source(cfg)
    cache = cache or BarCache(cfg.get("paths.cache", "data/bars"))
    symbols = symbols if symbols is not None else cfg.symbols()

    configured = (cfg.get("data.max_lookback_days") or {}).get(interval)
    days = lookback_days or configured

    if is_derived(interval):
        frames = _fetch_derived(source, symbols, interval, days, cfg)
    else:
        log.info("fetching %d symbols @ %s from %s",
                 len(symbols), interval, source.name)
        frames = source.fetch(symbols, interval, lookback_days=days)

    report = IngestReport(interval=interval, requested=len(symbols), returned=len(frames))
    for sym in symbols:
        frame = frames.get(sym)
        if frame is None or len(frame) == 0:
            report.missing.append(sym)
            continue
        report.stats.append(cache.merge(sym, interval, frame, dry_run=dry_run))

    if report.missing:
        log.warning("%d symbols returned no data: %s", len(report.missing),
                    ", ".join(report.missing[:10]) +
                    (" ..." if len(report.missing) > 10 else ""))
    return report
