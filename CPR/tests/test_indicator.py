"""CPR maths, and the rule that decides which bar may produce it.

`last_completed` carries the most weight here. A weekly bar stamped Monday is
not finished until Friday; using it mid-week produces levels from a bar whose
high, low and close will all still change, and the scanner would print
different numbers for the same "next week" two days later. These tests pin the
refusal.

Two tests assert algebraic identities rather than behaviour, because both are
load-bearing and neither is obvious from the formulas:

    width       == 2 * |close - midpoint| / 3
    close_above <=> close > (high + low) / 2
"""

from __future__ import annotations

import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cprscan.bars import IST, Bar, normalize_interval          # noqa: E402
from cprscan.indicator import (                                 # noqa: E402
    DAILY,
    MONTHLY,
    WEEKLY,
    cpr_from,
    last_completed,
    period_key,
    width_percentile,
)


def bar(h, low, c, day: date):
    return Bar(ts=datetime.combine(day, datetime.min.time(), tzinfo=IST),
               open=c, high=h, low=low, close=c, volume=1000.0)


# --------------------------------------------------------------------------- #
# interval names


@pytest.mark.parametrize("given,want", [
    ("D", "1d"), ("d", "1d"), ("daily", "1d"),
    ("W", "1wk"), ("w", "1wk"), ("weekly", "1wk"),
    ("M", "1mo"), ("m", "1mo"), ("monthly", "1mo"),
])
def test_interval_short_names(given, want):
    assert normalize_interval(given) == want


def test_unknown_interval_is_rejected():
    """This tool supports exactly three, so a typo is an error not a pass-through."""
    with pytest.raises(ValueError, match="Use D"):
        normalize_interval("15m")


# --------------------------------------------------------------------------- #
# the CPR itself


def test_textbook_values():
    c = cpr_from(bar(110, 100, 109, date(2026, 1, 5)))
    assert c.pivot == pytest.approx((110 + 100 + 109) / 3)
    assert c.bc == pytest.approx(105.0)
    assert c.tc == pytest.approx(2 * ((110 + 100 + 109) / 3) - 105.0)
    assert c.tc > c.bc


def test_tc_and_bc_are_labelled_by_value():
    """A weak close puts the raw TC formula BELOW BC; they must be swapped."""
    c = cpr_from(bar(110, 100, 101, date(2026, 1, 5)))
    assert c.tc > c.bc
    assert c.bc == pytest.approx(102.3333, abs=1e-3)
    assert c.tc == pytest.approx(105.0)


@pytest.mark.parametrize("h,low,c", [
    (110, 100, 109), (110, 100, 101), (110, 100, 105), (1000, 900, 975),
])
def test_width_equals_two_thirds_of_distance_from_midpoint(h, low, c):
    got = cpr_from(bar(h, low, c, date(2026, 1, 5))).width
    assert got == pytest.approx(2 * abs(c - (h + low) / 2) / 3)


@pytest.mark.parametrize("h,low,c", [
    (110, 100, 109), (110, 100, 105.1), (110, 100, 105),
    (110, 100, 104.9), (110, 100, 101),
])
def test_close_above_is_exactly_close_above_midpoint(h, low, c):
    cpr = cpr_from(bar(h, low, c, date(2026, 1, 5)))
    assert cpr.close_above == (c > (h + low) / 2)


def test_close_at_midpoint_collapses_the_range():
    c = cpr_from(bar(110, 100, 105, date(2026, 1, 5)))
    assert c.width == pytest.approx(0.0)
    assert c.close_inside


def test_width_pct_is_scale_free():
    cheap = cpr_from(bar(110, 100, 109, date(2026, 1, 5)))
    rich = cpr_from(bar(1100, 1000, 1090, date(2026, 1, 5)))
    assert cheap.width_pct == pytest.approx(rich.width_pct)


def test_floor_pivots_and_ordering():
    h, low, c = 110.0, 100.0, 105.0
    p = (h + low + c) / 3
    x = cpr_from(bar(h, low, c, date(2026, 1, 5)))
    assert x.r1 == pytest.approx(2 * p - low)
    assert x.s1 == pytest.approx(2 * p - h)
    assert x.r2 == pytest.approx(p + (h - low))
    assert x.s2 == pytest.approx(p - (h - low))
    assert x.s3 < x.s2 < x.s1 < x.pivot < x.r1 < x.r2 < x.r3


def test_zero_range_bar_does_not_divide_by_zero():
    c = cpr_from(bar(100, 100, 100, date(2026, 1, 5)))
    assert c.width_pct == pytest.approx(0.0)
    assert c.range_pct == pytest.approx(0.0)


# --------------------------------------------------------------------------- #
# period keys


def test_period_keys_distinguish_the_right_things():
    mon = date(2026, 11, 23)
    wed = date(2026, 11, 25)
    assert period_key(mon, DAILY) != period_key(wed, DAILY)
    assert period_key(mon, WEEKLY) == period_key(wed, WEEKLY)      # same week
    assert period_key(mon, MONTHLY) == period_key(wed, MONTHLY)    # same month


def test_weekly_key_uses_iso_year_so_new_year_does_not_collide():
    """31 Dec 2026 and 1 Jan 2027 fall in the same ISO week."""
    a, b = date(2026, 12, 31), date(2027, 1, 1)
    assert period_key(a, WEEKLY) == period_key(b, WEEKLY)
    assert period_key(a, MONTHLY) != period_key(b, MONTHLY)


def test_unknown_interval_in_period_key():
    with pytest.raises(ValueError, match="Unknown interval"):
        period_key(date(2026, 1, 1), "1h")


# --------------------------------------------------------------------------- #
# last_completed — the rule the scanner turns on


def test_daily_bar_on_the_as_of_date_counts():
    """A daily session that closed today gives today's levels for tomorrow."""
    bars = [bar(110, 100, 105, date(2026, 11, 23)),
            bar(110, 100, 106, date(2026, 11, 25))]
    got = last_completed(bars, DAILY, date(2026, 11, 25))
    assert got is not None and got.session == date(2026, 11, 25)


def test_daily_falls_back_over_a_holiday():
    """Ask for a non-trading day and the previous session is used."""
    bars = [bar(110, 100, 105, date(2026, 11, 23)),
            bar(110, 100, 106, date(2026, 11, 25))]
    got = last_completed(bars, DAILY, date(2026, 11, 24))   # holiday
    assert got is not None and got.session == date(2026, 11, 23)


def test_weekly_refuses_the_still_forming_week():
    """THE test. Mid-week, this week's bar has not finished."""
    bars = [bar(110, 100, 105, date(2026, 11, 16)),   # week 47, complete
            bar(120, 110, 115, date(2026, 11, 23))]   # week 48, still forming
    got = last_completed(bars, WEEKLY, date(2026, 11, 25))   # Wednesday of w48
    assert got is not None
    assert got.session == date(2026, 11, 16), "used a bar that had not closed"


def test_weekly_accepts_the_week_once_it_has_ended():
    bars = [bar(110, 100, 105, date(2026, 11, 16)),
            bar(120, 110, 115, date(2026, 11, 23))]
    got = last_completed(bars, WEEKLY, date(2026, 11, 30))   # following Monday
    assert got is not None and got.session == date(2026, 11, 23)


def test_monthly_refuses_the_current_month():
    bars = [bar(110, 100, 105, date(2026, 10, 1)),
            bar(120, 110, 115, date(2026, 11, 1))]
    got = last_completed(bars, MONTHLY, date(2026, 11, 29))
    assert got is not None and got.session == date(2026, 10, 1)


def test_monthly_accepts_once_the_month_has_turned():
    bars = [bar(110, 100, 105, date(2026, 10, 1)),
            bar(120, 110, 115, date(2026, 11, 1))]
    got = last_completed(bars, MONTHLY, date(2026, 12, 1))
    assert got is not None and got.session == date(2026, 11, 1)


def test_no_completed_bar_returns_none_rather_than_a_partial_one():
    """A scanner with no levels is correct; one with half-formed levels is not."""
    bars = [bar(110, 100, 105, date(2026, 11, 23))]     # only the live week
    assert last_completed(bars, WEEKLY, date(2026, 11, 25)) is None


def test_future_bars_are_never_used():
    bars = [bar(110, 100, 105, date(2026, 11, 23)),
            bar(120, 110, 115, date(2026, 12, 10))]
    got = last_completed(bars, DAILY, date(2026, 11, 25))
    assert got is not None and got.session == date(2026, 11, 23)


def test_empty_history():
    assert last_completed([], DAILY, date(2026, 11, 25)) is None


# --------------------------------------------------------------------------- #
# relative narrowness


def test_width_percentile_ranks_against_earlier_bars_only():
    days = [date(2026, 1, 5) + timedelta(days=i) for i in range(21)]
    bars = [bar(110, 100, 109, d) for d in days[:20]]      # all wide
    bars.append(bar(110, 100, 105, days[20]))              # zero width
    assert width_percentile(bars, DAILY, days[20], 20) == pytest.approx(0.0)


def test_width_percentile_at_the_top():
    days = [date(2026, 1, 5) + timedelta(days=i) for i in range(21)]
    bars = [bar(110, 100, 105, d) for d in days[:20]]      # all zero width
    bars.append(bar(110, 100, 110, days[20]))              # widest
    assert width_percentile(bars, DAILY, days[20], 20) == pytest.approx(100.0)


def test_width_percentile_without_history_is_none():
    assert width_percentile([bar(110, 100, 109, date(2026, 1, 5))],
                            DAILY, date(2026, 1, 5), 20) is None
