"""Symbols whose names are awkward in a filename.

### The bug this exists to prevent recurring

The writer (`llreclaim/sources/cache.py::_safe_name`) stores `M&M` as
`M_AMP_M.parquet`. The reader here used to try `M&M` and `M_M` — and its comment
named M&M and GVT&D as the cases it handled. It handled neither.

Both symbols read as EMPTY from every scan for as long as that comment stood.
The files were on disk the whole time, 138 KB of `GVT_AMP_D.parquet` among them,
simply unreachable by the name the universe uses. Nothing raised: a symbol with
no bars is dropped from the scan and the list comes back one name shorter. M&M
is a large, liquid F&O name, so this was two of 218 F&O symbols silently absent
from every watchlist.

The mangling is restated in `cache.py` rather than imported, because this
project deliberately has no Python dependency on LLReclaim. These tests are the
price of that choice: they pin the restatement against the LITERAL filenames the
writer produces, so a change on either side fails here instead of quietly
dropping a symbol.
"""

from __future__ import annotations

import pandas as pd
import pytest

from cprscan.cache import BarCache, _mangle, _stems, _unmangle

# Exactly what `_safe_name` produces. Written out rather than computed, so this
# file is a record of the format and not a second copy of the algorithm.
WRITER_FILENAMES = {
    "M&M": "M_AMP_M",
    "M&MFIN": "M_AMP_MFIN",
    "GVT&D": "GVT_AMP_D",
    "J&KBANK": "J_AMP_KBANK",
    "ARE&M": "ARE_AMP_M",
    "RELIANCE": "RELIANCE",
    "BAJAJ-AUTO": "BAJAJ-AUTO",
}


def _frame(n: int = 5) -> pd.DataFrame:
    idx = pd.date_range("2026-12-01 09:15", periods=n, freq="D",
                        tz="Asia/Kolkata", name="ts")
    return pd.DataFrame({"open": 100.0, "high": 101.0, "low": 99.0,
                         "close": 100.5, "volume": 1000.0}, index=idx)


@pytest.mark.parametrize("symbol,stem", WRITER_FILENAMES.items())
def test_the_mangling_matches_the_writers_filenames(symbol, stem):
    assert _mangle(symbol) == stem


@pytest.mark.parametrize("symbol,stem", WRITER_FILENAMES.items())
def test_unmangling_recovers_the_symbol(symbol, stem):
    assert _unmangle(stem) == symbol


def test_a_slash_is_mangled_too():
    """No F&O name has one today, but `_safe_name` handles it and a forex or
    index list may."""
    assert _mangle("USD/INR") == "USD_INR"


@pytest.mark.parametrize("symbol,stem", WRITER_FILENAMES.items())
def test_a_symbol_is_read_from_the_file_the_writer_wrote(tmp_path, symbol,
                                                          stem):
    """The whole bug in one assertion."""
    folder = tmp_path / "1d"
    folder.mkdir(parents=True)
    _frame().to_parquet(folder / f"{stem}.parquet")

    bars = BarCache(tmp_path, derive_periods=False).read(symbol, "1d")
    assert len(bars) == 5, f"{symbol} is stored as {stem}.parquet"


def test_the_listing_reports_names_the_universe_uses(tmp_path):
    """`symbols()` used to hand back `M_AMP_M`, which matches no universe entry,
    so a symbol could be present in the listing and still unusable."""
    folder = tmp_path / "1d"
    folder.mkdir(parents=True)
    for stem in ("M_AMP_M", "GVT_AMP_D", "RELIANCE"):
        _frame().to_parquet(folder / f"{stem}.parquet")

    assert BarCache(tmp_path).symbols("1d") == ["GVT&D", "M&M", "RELIANCE"]


def test_the_plain_name_is_tried_first():
    """Overwhelmingly the common case; it must not pay for the rare one."""
    assert _stems("RELIANCE")[0] == "RELIANCE"
    assert _stems("M&M")[0] == "M&M"


def test_a_legacy_single_underscore_file_is_still_read(tmp_path):
    """A cache written before the `_AMP_` scheme may hold files under the older
    form. Failing to read one would silently restart that symbol's history,
    discarding exactly the accumulation the cache exists to protect."""
    folder = tmp_path / "1d"
    folder.mkdir(parents=True)
    _frame().to_parquet(folder / "M_M.parquet")
    assert len(BarCache(tmp_path, derive_periods=False).read("M&M", "1d")) == 5


def test_stems_are_unique():
    """A symbol with no special characters must not probe the same path twice."""
    for symbol in ("RELIANCE", "M&M", "USD/INR"):
        stems = _stems(symbol)
        assert len(stems) == len(set(stems)), symbol


def test_an_absent_symbol_is_still_empty_not_an_error(tmp_path):
    (tmp_path / "1d").mkdir(parents=True)
    assert BarCache(tmp_path).read("NOSUCH", "1d") == []
