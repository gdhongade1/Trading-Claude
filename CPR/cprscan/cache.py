"""Reading cached bars.

This project does not fetch. It reads the bar cache LLReclaim already
maintains, because duplicating two million bars of the same NSE history to
compute a pivot from three numbers would be waste, and a second copy would
drift from the first.

`paths.cache` in settings.yaml points at it. Set it elsewhere and this reads
elsewhere; the only contract is a directory of `<interval>/<symbol>.parquet`
(or .csv.gz) with OHLCV columns and a datetime index.

### Weekly and monthly bars are DERIVED, not read

By default a request for `1wk` or `1mo` is answered by resampling the daily
bars rather than by opening the cache's own `1wk` / `1mo` folder. The reasons
are in `derive.py`; the short version is that a period series fetched
independently of the daily one can hold a half-formed period that no
completeness check can detect, and on the week of 23-27 Nov 2026 it did, for
213 of 215 F&O names.

Set `paths.derive_periods: false` to go back to reading the stored series —
useful only for reproducing an old watchlist, since nothing else prefers it.
"""

from __future__ import annotations

from pathlib import Path

from .bars import Bar, to_bars
from .derive import DERIVABLE, resample
from .indicator import DAILY
from .paths import resolve


# How the WRITER mangles characters that are awkward in a filename. The
# definition lives in `llreclaim/sources/cache.py::_safe_name`:
#
#     symbol.replace("/", "_").replace("&", "_AMP_")
#
# Restated here rather than imported, because this project deliberately has no
# Python dependency on LLReclaim — `refresh.py` shells out to `llr.py` for the
# same reason. The cost of restating it was paid once already and is worth
# recording: the previous version of this code guessed the ampersand mangling as
# a bare underscore, and its comment named M&M and GVT&D as the cases it
# handled. It handled neither. Both symbols read as EMPTY from every scan for as
# long as that comment stood — the files were on disk the whole time, 138 KB of
# GVT_AMP_D.parquet among them, simply unreachable by the name the universe uses.
#
# A missing symbol produces no error anywhere: it is dropped from the scan and
# the list is one name shorter. M&M is a large, liquid F&O name, so this was two
# of 218 F&O symbols silently absent from every watchlist.
#
# `tests/test_cache_names.py` pins the mangling against the literal filenames
# the writer produces, so a change on either side fails loudly here.
_MANGLE = (("&", "_AMP_"), ("/", "_"))


def _mangle(symbol: str) -> str:
    for raw, safe in _MANGLE:
        symbol = symbol.replace(raw, safe)
    return symbol


def _unmangle(stem: str) -> str:
    for raw, safe in _MANGLE:
        stem = stem.replace(safe, raw)
    return stem


def _stems(symbol: str) -> tuple[str, ...]:
    """Filename stems this symbol might be stored under, best guess first.

    The plain name comes first because it is overwhelmingly the common case.
    The legacy single-underscore form is still tried last: a cache written
    before the `_AMP_` scheme may hold files under it, and failing to read one
    would silently restart that symbol's history.
    """
    out = [symbol, _mangle(symbol)]
    legacy = symbol.replace("&", "_").replace("/", "_")
    if legacy not in out:
        out.append(legacy)
    return tuple(dict.fromkeys(out))


class BarCache:
    """Read-only view over an on-disk bar cache."""

    def __init__(self, root: str | Path, derive_periods: bool = True) -> None:
        self.root = resolve(root)
        self.derive_periods = derive_periods

    def available(self) -> bool:
        return self.root.exists()

    def _file(self, symbol: str, interval: str) -> Path | None:
        folder = self.root / interval
        if not folder.exists():
            return None
        for stem in _stems(symbol):
            for ext in (".parquet", ".csv.gz", ".csv"):
                p = folder / f"{stem}{ext}"
                if p.exists():
                    return p
        return None

    def symbols(self, interval: str) -> list[str]:
        folder = self.root / interval
        if not folder.exists():
            return []
        out = set()
        for p in folder.iterdir():
            if p.suffix in (".parquet", ".gz", ".csv"):
                out.add(_unmangle(p.name.split(".")[0]))
        return sorted(out)

    def read(self, symbol: str, interval: str) -> list[Bar]:
        """Bars for one symbol, oldest first. Empty list when absent.

        Weekly and monthly are built from the daily series unless
        `derive_periods` is off — see the module docstring.
        """
        if self.derive_periods and interval in DERIVABLE:
            return resample(self._read_stored(symbol, DAILY), interval)
        return self._read_stored(symbol, interval)

    def _read_stored(self, symbol: str, interval: str) -> list[Bar]:
        """Whatever is actually on disk for this interval, unmodified."""
        import pandas as pd

        path = self._file(symbol, interval)
        if path is None:
            return []
        try:
            if path.suffix == ".parquet":
                df = pd.read_parquet(path)
            else:
                df = pd.read_csv(path, index_col=0, parse_dates=True)
        except Exception:
            return []
        df.columns = [str(c).lower() for c in df.columns]
        try:
            return to_bars(df.sort_index())
        except (ValueError, TypeError):
            return []
