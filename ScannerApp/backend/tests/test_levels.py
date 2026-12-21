"""Confirmed swing highs: the lag is the feature, and lookahead is the bug.

`confirmed_swing_highs` exists so a scanner can ask "has this candle broken the
last swing high?" without the answer quietly depending on bars that had not
happened yet. Every test here is about that one property.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

import pytest
from conftest import FakeBar

from app.levels import (
    RANGE_LOOKBACK,
    confirmed_swing_highs,
    range_ranks,
    swing_highs_for,
)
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


# =========================================================================== #
# Ranking a period's RANGE, which is the half of "narrow" the CPR width misses.
#
# TC - BC = (2/3)|close - range midpoint|, so a CPR pinches to a point whenever
# the close finishes mid-range however wide the period was. The width alone put
# ordinary weeks on a panel headed "Coiled"; the rank is what makes that
# heading true. See `levels.range_ranks`.
# =========================================================================== #

def _daily(ranges: list[float], close: float = 100.0) -> list:
    """One bar per trading day, each with the given high-low range.

    Centred on `close` so every bar's CPR is maximally narrow - these fixtures
    are about the RANGE, and a width that varied too would not isolate it.
    """
    out, day = [], date(2026, 1, 1)
    for r in ranges:
        while day.weekday() >= 5:
            day += timedelta(days=1)
        out.append(FakeBar(ts=datetime.combine(day, time(15, 30), tzinfo=IST),
                           open=close, high=close + r / 2, low=close - r / 2,
                           close=close, volume=1_000))
        day += timedelta(days=1)
    return out


class _OneInterval:
    """A cache that answers only for `1d`, so a test can speak about one."""

    def __init__(self, bars):
        self.bars = bars

    def read(self, symbol, interval):
        return self.bars if interval == "1d" else []


def _rank(ranges: list[float]) -> float | None:
    """The rank of the LAST period in `ranges`.

    Asked as of that period's own session. For a DAILY series `last_completed`
    returns the day itself - a day is over once it has closed - so the period
    under test is the last bar, not the one before it.
    """
    bars = _daily(ranges)
    return range_ranks(_OneInterval(bars), "TEST", bars[-1].session,
                       lookback=RANGE_LOOKBACK).get("1d")


def test_the_narrowest_period_of_the_window_ranks_zero():
    assert _rank([5.0] * (RANGE_LOOKBACK - 1) + [1.0]) == 0.0


def test_the_widest_period_of_the_window_ranks_one():
    assert _rank([1.0] * (RANGE_LOOKBACK - 1) + [9.0]) == 1.0


def test_the_rank_is_the_fraction_of_the_window_that_was_narrower():
    """Four of nineteen narrower -> 4/19. A fraction rather than a percentage
    of close, because "narrow" has no absolute meaning across intervals: the
    median range is 2.77% daily, 6.43% weekly and 14.42% monthly."""
    ranges = [1.0, 2.0, 3.0, 4.0] + [9.0] * (RANGE_LOOKBACK - 5) + [5.0]
    assert _rank(ranges) == pytest.approx(4 / (RANGE_LOOKBACK - 1))


def test_a_wide_period_is_ranked_wide_however_narrow_its_cpr_is():
    """The whole point. Every bar in this fixture closes dead centre, so every
    CPR is as narrow as arithmetic allows - and the last period is still the
    widest of its twenty."""
    bars = _daily([1.0] * (RANGE_LOOKBACK - 1) + [20.0])
    from cprscan.indicator import cpr_from
    assert cpr_from(bars[-1]).width_pct == pytest.approx(0.0), \
        "a mid-range close really does collapse the CPR"
    assert _rank([1.0] * (RANGE_LOOKBACK - 1) + [20.0]) == 1.0


def test_a_symbol_with_too_little_history_is_absent_rather_than_narrow():
    """Fewer than `lookback` completed periods means there is nothing to be
    narrow relative to, and `_narrow` reads an absent interval as a refusal."""
    assert _rank([2.0] * (RANGE_LOOKBACK - 2)) is None


def test_the_window_ends_at_the_period_in_force_not_at_the_newest_bar():
    """Ranked against the twenty up to and including the period being judged.
    Letting later bars into the window would rank a past period against its own
    future, which is the lookahead every other walk here is written to avoid."""
    # Nineteen quiet periods, then a wide one, then a very wide one. Judged as
    # of the wide period the window stops there, so the very wide period that
    # follows cannot make it look narrow.
    bars = _daily([1.0] * (RANGE_LOOKBACK - 1) + [5.0, 99.0])
    judged = bars[-2]
    rank = range_ranks(_OneInterval(bars), "TEST", judged.session,
                       lookback=RANGE_LOOKBACK).get("1d")
    assert rank == 1.0


def test_an_interval_with_no_bars_is_absent_rather_than_raising():
    assert range_ranks(_OneInterval([]), "TEST", date(2026, 1, 30)) == {}
