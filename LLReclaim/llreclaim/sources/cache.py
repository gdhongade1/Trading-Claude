"""An accumulating on-disk bar cache.

This is the single most important module in the data layer, and the reason is a
hard external limit: yfinance serves only 60 calendar days of 15m history. A
cache that mirrored the provider would therefore be permanently capped at 60
days and this strategy could never be tested across more than one market regime.

So the cache ACCUMULATES. Every fetch is merged into what is already on disk and
old bars are never evicted. Run `fetch` weekly and in six months you hold six
months of 15m history that no single download could ever have produced. The
cache is the asset; the downloader is just how it gets fed.

Merge policy on an overlapping timestamp: the NEW bar wins. Providers do revise
recent bars, and the later observation is the better one. Beyond the overlap,
nothing is touched.

Storage is parquet when pyarrow is available and gzipped CSV otherwise, so a
missing optional dependency degrades the footprint rather than breaking the run.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from datetime import datetime
from pathlib import Path

import pandas as pd

from ..bars import IST, NSE, OHLCV, Market, bar_is_complete
from ..logging_setup import get_logger
from ..paths import ensure_dir

log = get_logger("cache")

PARQUET_EXT = ".parquet"
CSV_EXT = ".csv.gz"


@lru_cache(maxsize=1)
def _parquet_available() -> bool:
    try:
        import pyarrow  # noqa: F401
        return True
    except ImportError:
        try:
            import fastparquet  # noqa: F401
            return True
        except ImportError:
            log.warning(
                "pyarrow not installed - falling back to gzipped CSV. "
                "`pip install pyarrow` for a faster, smaller cache."
            )
            return False


@dataclass(frozen=True)
class MergeStats:
    symbol: str
    interval: str
    existing: int
    fetched: int
    added: int
    revised: int
    total: int
    rescaled_by: float | None = None   # set when a corporate action was absorbed

    @property
    def is_noop(self) -> bool:
        return self.added == 0 and self.revised == 0 and self.rescaled_by is None


# Corporate-action detection thresholds. A split shows up as EVERY overlapping
# bar differing by the same ratio; an ordinary data revision moves a few bars by
# unrelated amounts. These separate the two.
_CA_MIN_OVERLAP = 5        # too few shared bars to tell a split from noise
_CA_MIN_MOVE = 0.02        # ignore ratios within 2% of 1.0 — that is revision
_CA_CONSISTENCY = 0.01     # each ratio must sit within 1% of the median
_CA_MAX_OUTLIER_FRAC = 0.10


def detect_corporate_action(existing: pd.DataFrame, fresh: pd.DataFrame,
                            overlap: pd.Index) -> float | None:
    """Return the price ratio of a split/bonus, or None for ordinary revisions.

    An accumulating cache that ignores this silently corrupts itself: after a
    1:2 split the stored history sits at pre-split prices while every new bar
    arrives post-split, and the engine reads a 50% overnight crash that never
    happened. Detected here, at the only point where both regimes are visible.
    """
    if len(overlap) < _CA_MIN_OVERLAP:
        return None

    old_close = existing.loc[overlap, "close"]
    new_close = fresh.loc[overlap, "close"]
    ratios = (new_close / old_close).replace([float("inf"), float("-inf")], pd.NA).dropna()
    if len(ratios) < _CA_MIN_OVERLAP:
        return None

    median = float(ratios.median())
    if median <= 0 or abs(median - 1.0) < _CA_MIN_MOVE:
        return None

    outlier_frac = float(((ratios / median - 1.0).abs() > _CA_CONSISTENCY).mean())
    if outlier_frac > _CA_MAX_OUTLIER_FRAC:
        # Prices moved, but not by a single consistent factor. That is bad data
        # or a revision, and rescaling on it would do real damage.
        return None

    return median


def _rescale(df: pd.DataFrame, ratio: float) -> pd.DataFrame:
    """Restate historical bars in post-action terms. Volume moves inversely."""
    out = df.copy()
    for col in ("open", "high", "low", "close"):
        out[col] = out[col] * ratio
    out["volume"] = out["volume"] / ratio if ratio else out["volume"]
    return out


class BarCache:
    """Append-only (by timestamp) storage for OHLCV bars, one file per symbol."""

    def __init__(self, root: str | Path = "data/bars",
                 market: Market = NSE) -> None:
        self.root = ensure_dir(root)
        # A cache root holds ONE asset class, so the market belongs to the
        # instance rather than being looked up per symbol. It decides when a
        # bar's period has closed, and getting that wrong for a 24-hour
        # instrument writes forming candles to disk — see `Market`.
        self.market = market

    # ---------------------------------------------------------------- paths

    def _dir(self, interval: str) -> Path:
        return ensure_dir(self.root / interval)

    @staticmethod
    def _safe_name(symbol: str) -> str:
        # '/' and '&' appear in NSE symbols (M&M, BAJAJ-AUTO); keep filenames safe.
        return symbol.replace("/", "_").replace("&", "_AMP_")

    def path(self, symbol: str, interval: str) -> Path:
        """Where a write will go, in the currently preferred format."""
        ext = PARQUET_EXT if _parquet_available() else CSV_EXT
        return self._dir(interval) / f"{self._safe_name(symbol)}{ext}"

    def read_path(self, symbol: str, interval: str) -> Path | None:
        """Where the data actually is, in EITHER format.

        Installing pyarrow changes the preferred format. If reads only ever
        looked at the preferred extension, that install would make an existing
        gzipped-CSV history invisible and the cache would silently restart from
        the provider's 60-day window -- discarding exactly the accumulated
        history this class exists to protect. So reads accept both, and the
        next write migrates the file to the preferred format.
        """
        safe = self._safe_name(symbol)
        d = self._dir(interval)
        for ext in (PARQUET_EXT, CSV_EXT):
            p = d / f"{safe}{ext}"
            if p.exists():
                return p
        return None

    def exists(self, symbol: str, interval: str) -> bool:
        return self.read_path(symbol, interval) is not None

    def symbols(self, interval: str) -> list[str]:
        out: set[str] = set()
        for p in self._dir(interval).iterdir():
            for ext in (PARQUET_EXT, CSV_EXT):
                if p.name.endswith(ext):
                    out.add(p.name[: -len(ext)].replace("_AMP_", "&"))
                    break
        return sorted(out)

    # ----------------------------------------------------------------- read

    def read(self, symbol: str, interval: str) -> pd.DataFrame:
        """Return cached bars, or an empty correctly-shaped frame."""
        p = self.read_path(symbol, interval)
        if p is None:
            return self._empty()

        try:
            if p.name.endswith(PARQUET_EXT):
                df = pd.read_parquet(p)
            else:
                df = pd.read_csv(p, index_col=0, parse_dates=True, compression="gzip")
        except Exception as exc:  # corrupt file must not kill a 200-symbol run
            log.error("cache read failed for %s %s (%s); treating as empty",
                      symbol, interval, exc)
            return self._empty()

        return self._normalise(df)

    @staticmethod
    def _empty() -> pd.DataFrame:
        idx = pd.DatetimeIndex([], tz=IST, name="ts")
        return pd.DataFrame({c: pd.Series(dtype="float64") for c in OHLCV}, index=idx)

    @staticmethod
    def _normalise(df: pd.DataFrame) -> pd.DataFrame:
        """Lowercase columns, tz-aware IST index, sorted, de-duplicated."""
        if df is None or len(df) == 0:
            return BarCache._empty()

        df = df.copy()
        df.columns = [str(c).lower() for c in df.columns]

        missing = [c for c in OHLCV if c not in df.columns]
        if missing:
            raise ValueError(f"Cached frame missing columns {missing}; got {list(df.columns)}")
        df = df[list(OHLCV)].astype("float64")

        idx = pd.DatetimeIndex(df.index)
        idx = idx.tz_localize(IST) if idx.tz is None else idx.tz_convert(IST)
        df.index = idx
        df.index.name = "ts"

        df = df[~df.index.duplicated(keep="last")]
        return df.sort_index()

    # ---------------------------------------------------------------- write

    def _settled(self, symbol: str, interval: str, fresh: pd.DataFrame,
                 now: datetime | None = None) -> pd.DataFrame:
        """`fresh` without any trailing rows whose period has not closed.

        Only the TAIL is trimmed. An incomplete bar in the middle of a series
        would be a provider fault rather than a forming candle, and silently
        dropping interior rows would punch holes in history that look exactly
        like a missing session.
        """
        if len(fresh) == 0:
            return fresh
        keep = len(fresh)
        while keep and not bar_is_complete(fresh.index[keep - 1].to_pydatetime(),
                                           interval, now, self.market):
            keep -= 1
        if keep == len(fresh):
            return fresh
        dropped = fresh.index[keep:]
        log.info("%s %s: held back %d forming bar(s) (%s) - not yet closed",
                 symbol, interval, len(dropped),
                 ", ".join(ts.strftime("%Y-%m-%d %H:%M") for ts in dropped))
        return fresh.iloc[:keep]

    def merge(self, symbol: str, interval: str, fresh: pd.DataFrame,
              dry_run: bool = False, now: datetime | None = None) -> MergeStats:
        """Union fresh bars into the cache. Never evicts. New wins on overlap.

        Bars whose period has not closed are refused. yfinance returns the
        FORMING candle as the last row, and this cache is read by every scanner
        and every backtest across four projects — a partial bar written here is
        indistinguishable from a real one, corrects itself only at the next
        fetch, and anything running in between computes correctly from a candle
        that does not exist yet.

        The guard belongs at this boundary rather than in each caller: a fetch
        run during market hours is an ordinary thing to do (CPR's `maybe_refresh`
        does it automatically whenever a scan finds the cache behind, with no
        time-of-day check), so making it SAFE beats asking every caller to
        remember. `resample.py` already applies the same rule to derived
        intervals; this extends it to the ones the provider serves directly.
        """
        existing = self.read(symbol, interval)
        fresh = self._normalise(fresh) if fresh is not None and len(fresh) else self._empty()
        fresh = self._settled(symbol, interval, fresh, now)

        if len(fresh) == 0:
            return MergeStats(symbol, interval, len(existing), 0, 0, 0, len(existing))

        overlap = existing.index.intersection(fresh.index)

        # Absorb splits/bonuses BEFORE merging, or the two price regimes get
        # stitched together into a crash that never happened.
        ratio = detect_corporate_action(existing, fresh, overlap)
        if ratio is not None:
            log.warning(
                "%s %s: corporate action detected (x%.4f) - rescaling %d cached bars",
                symbol, interval, ratio, len(existing),
            )
            existing = _rescale(existing, ratio)

        # A "revision" is an overlapping timestamp whose values actually moved.
        if len(overlap):
            revised = int((existing.loc[overlap] != fresh.loc[overlap]).any(axis=1).sum())
        else:
            revised = 0
        added = int(len(fresh.index.difference(existing.index)))

        # concat with fresh last so keep='last' resolves overlaps in its favour
        combined = pd.concat([existing, fresh])
        combined = combined[~combined.index.duplicated(keep="last")].sort_index()

        stats = MergeStats(symbol, interval, len(existing), len(fresh),
                           added, revised, len(combined), rescaled_by=ratio)

        if not dry_run and not stats.is_noop:
            self._write(symbol, interval, combined)

        return stats

    def _write(self, symbol: str, interval: str, df: pd.DataFrame) -> None:
        p = self.path(symbol, interval)
        previous = self.read_path(symbol, interval)
        tmp = p.with_suffix(p.suffix + ".tmp")
        # Temp file + atomic rename: a crash mid-write must not leave a
        # half-written cache file that reads as a silently truncated history.
        if p.name.endswith(PARQUET_EXT):
            df.to_parquet(tmp)
        else:
            df.to_csv(tmp, compression="gzip")
        tmp.replace(p)

        # Format migration: the old file's rows are already inside `df`, so
        # dropping it now avoids two files disagreeing about the same symbol.
        if previous is not None and previous != p:
            previous.unlink(missing_ok=True)
            log.info("%s %s: migrated cache to %s", symbol, interval, p.suffix)

    # ---------------------------------------------------------------- stats

    def summary(self, interval: str) -> pd.DataFrame:
        """Per-symbol coverage, for `llr.py doctor`."""
        rows = []
        for sym in self.symbols(interval):
            df = self.read(sym, interval)
            if len(df) == 0:
                rows.append({"symbol": sym, "bars": 0, "sessions": 0,
                             "first": None, "last": None})
                continue
            rows.append({
                "symbol": sym,
                "bars": len(df),
                "sessions": int(df.index.normalize().nunique()),
                "first": df.index.min(),
                "last": df.index.max(),
            })
        return pd.DataFrame(rows)
