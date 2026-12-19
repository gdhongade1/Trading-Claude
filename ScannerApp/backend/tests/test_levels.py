"""Confirmed swing highs: the lag is the feature, and lookahead is the bug.

`confirmed_swing_highs` exists so a scanner can ask "has this candle broken the
last swing high?" without the answer quietly depending on bars that had not
happened yet. Every test here is about that one property.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

import pytest
from conftest import FakeBar

from app.levels import confirmed_swing_highs, swing_highs_for
from app.session import IST

# Bars are stamped an hour apart rather than a day, so the timestamps are
# distinct and ordered without calendar arithmetic. Nothing here reads the
# session - the pivot walk cares only about order and shape.
EPOCH = datetime.combine(date(2026, 1, 1), time(0, 0), tzinfo=IST)


def _bar(i: int, high: float) -> FakeBar:
    """Bar `i` of a synthetic series, shaped only by its high."""
    low = high - 5.0
    return FakeBar(ts=EPOCH + timedelta(hours=i), open=low, high=high,
                   low=low, close=high)


def _series(highs: list[float]) -> list[FakeBar]:
    return [_bar(i, h) for i, h in enumerate(highs)]


# A single clean peak at index 4 (value 50), with three lower bars either side
# so a strength-3 detector can confirm it at index 7.
PEAK = [10.0, 20.0, 30.0, 40.0, 50.0, 40.0, 30.0, 20.0, 25.0, 28.0]


def test_a_swing_high_is_absent_until_strength_bars_after_it():
    out = confirmed_swing_highs(_series(PEAK), strength=3)
    bars = _series(PEAK)

    # The peak is bar 4. Nothing is confirmed at the peak itself, nor at the
    # two bars after it - three lower bars are needed and only two exist.
    for i in range(0, 7):
        assert out[bars[i].ts] is None, f"bar {i} knew too early"

    # Bar 7 is the third lower bar, so the peak becomes confirmable there.
    assert out[bars[7].ts] == 50.0
    assert out[bars[8].ts] == 50.0


def test_the_level_is_the_last_confirmed_high_not_the_highest_since():
    """A later, lower peak replaces an earlier, higher one once confirmed.

    This is the behaviour a trader watching the chart has, and it is NOT
    `max(highs)`. Asserting it pins the difference down.
    """
    highs = [10, 20, 30, 40, 90, 40, 30, 20, 25, 60, 25, 20, 15, 10]
    bars = _series([float(h) for h in highs])
    out = confirmed_swing_highs(bars, strength=3)

    assert out[bars[7].ts] == 90.0          # the tall peak, once confirmed
    assert out[bars[-1].ts] == 60.0         # superseded by the LOWER later one


@pytest.mark.parametrize("cut", range(4, 11))
def test_truncating_the_series_changes_nothing_already_known(cut: int):
    """The lookahead guard, and the reason this module is streamed.

    The value at bar `i` computed from the series truncated at `i` must equal
    the value computed from the full series. If a future bar could change an
    earlier answer, every board built on it would be reporting breaks that
    could not have been seen. `stack_backtest` carries the same test against
    its twin of this function.
    """
    highs = [10, 20, 30, 40, 90, 40, 30, 20, 25, 60, 25, 20, 15, 10]
    full = confirmed_swing_highs(_series([float(h) for h in highs]),
                                 strength=3)
    partial = confirmed_swing_highs(_series([float(h) for h in highs[:cut]]),
                                    strength=3)
    last = _series([float(h) for h in highs[:cut]])[-1]
    assert partial[last.ts] == full[last.ts]


def test_a_series_with_no_pivot_yet_reports_none_throughout():
    out = confirmed_swing_highs(_series([10.0, 20.0, 30.0]), strength=3)
    assert set(out.values()) == {None}


def test_every_bar_gets_an_entry_so_a_lookup_cannot_silently_miss():
    """`build` reads this by `bar.ts`. A bar absent from the dict would look
    exactly like a bar with nothing confirmed, which is a different fact."""
    bars = _series(PEAK)
    out = confirmed_swing_highs(bars, strength=3)
    assert [b.ts for b in bars] == list(out)


# --- the gate --------------------------------------------------------------- #

class _Cache:
    def __init__(self, bars):
        self.bars = bars
        self.reads = 0

    def read(self, symbol, interval):
        self.reads += 1
        return self.bars


def test_the_walk_is_skipped_entirely_when_no_scanner_asks():
    """The board pays about 4-5 seconds for this across the F&O universe, so
    "nobody asked" has to mean the bars are not even read."""
    cache = _Cache(_series(PEAK))
    assert swing_highs_for(cache, "TEST", "1d", wanted=False) == {}
    assert cache.reads == 0


def test_the_walk_runs_when_a_scanner_does_ask():
    cache = _Cache(_series(PEAK))
    out = swing_highs_for(cache, "TEST", "1d", wanted=True, strength=3)
    assert cache.reads == 1
    assert 50.0 in out.values()


def test_a_symbol_with_no_bars_yields_nothing_rather_than_raising():
    assert swing_highs_for(_Cache([]), "TEST", "1d", wanted=True) == {}


# --- parity with the backtest ------------------------------------------------ #

def test_this_agrees_with_the_backtest_twin(monkeypatch):
    """`stack_backtest/data.py` has its own copy of this walk.

    The copy is deliberate - the research package is pinned to the results it
    measured and should not import the live server - but a copy that drifts
    would put a board and the backtest justifying it on different definitions
    of "the last swing high". This is the test that notices.
    """
    from pathlib import Path
    # Prepended through monkeypatch so it is undone afterwards: the backtest
    # package is not a dependency of the app and must not stay importable
    # for the rest of the session.
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]))
    from stack_backtest.data import confirmed_swing_highs as backtest_version

    highs = [10, 20, 30, 40, 90, 40, 30, 20, 25, 60, 25, 20, 15, 10]
    bars = _series([float(h) for h in highs])

    mine = confirmed_swing_highs(bars, strength=3)
    theirs = backtest_version(bars, strength=3)

    assert [mine[b.ts] for b in bars] == theirs
