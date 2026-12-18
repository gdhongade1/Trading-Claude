"""Aligning the weekly CPR to 1h bars.

`test_consecutive_weekly_bars_each_govern_the_following_week` exists because
the first version of this code was wrong in a way that produced ZERO setups
for every symbol — which is indistinguishable from "the strategy never
triggers". The bound was exclusive, so consecutive weekly bars wrote no
levels at all. It is now inclusive, and these tests keep it that way.
"""

from __future__ import annotations

import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from cprscan.bars import IST, Bar                       # noqa: E402
from cprscan.indicator import WEEKLY, period_key        # noqa: E402

from backtest.data import rolling_smas, weekly_levels_by_week   # noqa: E402


def wbar(h, low, c, day: date):
    return Bar(ts=datetime.combine(day, datetime.min.time(), tzinfo=IST),
               open=c, high=h, low=low, close=c, volume=1000.0)


MON46 = date(2026, 11, 9)
MON47 = date(2026, 11, 16)
MON48 = date(2026, 11, 23)


def test_consecutive_weekly_bars_each_govern_the_following_week():
    """THE regression test. An exclusive bound here wrote nothing."""
    bars = [wbar(110, 100, 105, MON46), wbar(120, 110, 115, MON47)]
    got = weekly_levels_by_week(bars)

    k47 = period_key(MON47, WEEKLY)
    k48 = period_key(MON48, WEEKLY)
    assert k47 in got, "week 47 has no levels - the fill-forward is broken"
    assert k48 in got
    # Week 47 must be governed by week 46's bar, not its own.
    assert got[k47].high == 110
    assert got[k47].low == 100
    # Week 48 by week 47's bar.
    assert got[k48].high == 120


def test_a_week_is_never_governed_by_its_own_bar():
    """The bar is still forming during its own week."""
    bars = [wbar(110, 100, 105, MON46), wbar(120, 110, 115, MON47)]
    got = weekly_levels_by_week(bars)
    k46 = period_key(MON46, WEEKLY)
    # Nothing precedes week 46's bar, so week 46 has no levels at all.
    assert k46 not in got


def test_a_gap_is_filled_forward_by_the_last_known_bar():
    """Three weeks missing: the stale CPR carries, as it would on a chart."""
    far = MON46 + timedelta(days=28)          # four weeks later
    bars = [wbar(110, 100, 105, MON46), wbar(120, 110, 115, far)]
    got = weekly_levels_by_week(bars)
    cursor = MON46 + timedelta(days=7)
    while cursor <= far:
        key = period_key(cursor, WEEKLY)
        assert key in got, f"{cursor} unmapped"
        assert got[key].high == 110, f"{cursor} should still use week 46's bar"
        cursor += timedelta(days=7)


def test_final_bar_governs_exactly_one_week_forward():
    """No bar after it, so we claim only the NEXT week - not forever.

    Week 47's bar governs week 48 and stops there. Claiming further would
    mean a scan run months later still quoting a stale CPR as current.
    """
    bars = [wbar(110, 100, 105, MON46), wbar(120, 110, 115, MON47)]
    got = weekly_levels_by_week(bars)
    k48 = period_key(MON48, WEEKLY)
    assert k48 in got and got[k48].high == 120
    beyond = period_key(MON48 + timedelta(days=7), WEEKLY)
    assert beyond not in got


def test_single_weekly_bar():
    got = weekly_levels_by_week([wbar(110, 100, 105, MON46)])
    assert len(got) == 1
    assert period_key(MON47, WEEKLY) in got


def test_empty_input():
    assert weekly_levels_by_week([]) == {}


def test_year_boundary_does_not_lose_a_week():
    """31 Dec and the following Monday sit in different ISO years."""
    dec = date(2026, 12, 28)
    bars = [wbar(110, 100, 105, dec), wbar(120, 110, 115, dec + timedelta(days=7))]
    got = weekly_levels_by_week(bars)
    assert period_key(dec + timedelta(days=7), WEEKLY) in got
    assert period_key(dec + timedelta(days=14), WEEKLY) in got


# --------------------------------------------------------------------------- #
# SMAs


def test_rolling_smas_include_the_current_bar():
    """The rule is 'the candle CLOSED above its average', so it is included."""
    bars = [wbar(10, 10, float(c), MON46 + timedelta(days=i))
            for i, c in enumerate([10, 20, 30])]
    got = rolling_smas(bars, (3,))
    assert got[0] is None and got[1] is None
    assert got[2][3] == pytest.approx(20.0)      # mean(10,20,30)


def test_rolling_smas_roll_the_window():
    closes = [10, 20, 30, 40, 50]
    bars = [wbar(10, 10, float(c), MON46 + timedelta(days=i))
            for i, c in enumerate(closes)]
    got = rolling_smas(bars, (3,))
    assert got[3][3] == pytest.approx(30.0)      # mean(20,30,40)
    assert got[4][3] == pytest.approx(40.0)      # mean(30,40,50)


def test_rolling_smas_warm_up_on_the_longest_period():
    bars = [wbar(10, 10, 10.0, MON46 + timedelta(days=i)) for i in range(5)]
    got = rolling_smas(bars, (2, 5))
    assert got[3] is None, "must wait for the LONGEST period"
    assert got[4] is not None and set(got[4]) == {2, 5}
