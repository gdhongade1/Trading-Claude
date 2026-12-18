"""Deriving weekly/monthly bars from daily, and when a period counts as over.

These pin the two faults that made the weekly narrow-CPR watchlist wrong:
a half-formed period bar that looked complete, and a weekend scan that threw
away a finished week.
"""

from __future__ import annotations

from datetime import date, datetime

import pytest

from cprscan.bars import IST, Bar
from cprscan.derive import coverage, resample
from cprscan.indicator import (
    DAILY,
    MONTHLY,
    WEEKLY,
    last_completed,
    period_is_over,
)


def bar(day: date, o: float, h: float, lo: float, c: float, v: float = 100.0) -> Bar:
    return Bar(ts=datetime(day.year, day.month, day.day, 15, 30, tzinfo=IST),
               open=o, high=h, low=lo, close=c, volume=v)


def week_of_23_nov() -> list[Bar]:
    """The real NSE week that exposed the bug, for WIPRO (bhavcopy figures)."""
    return [
        bar(date(2026, 11, 23), 187.75, 190.00, 186.52, 189.40),
        bar(date(2026, 11, 24), 189.50, 192.80, 188.90, 192.40),
        bar(date(2026, 11, 25), 192.50, 196.20, 191.00, 196.20),
        bar(date(2026, 11, 26), 196.00, 197.00, 193.10, 193.80),
        bar(date(2026, 11, 27), 193.90, 197.40, 191.79, 192.10),
    ]


# --- resampling ------------------------------------------------------------ #

def test_weekly_bar_takes_first_open_extremes_and_last_close():
    out = resample(week_of_23_nov(), WEEKLY)
    assert len(out) == 1
    w = out[0]
    assert w.open == 187.75          # Monday's open
    assert w.high == 197.40          # Friday's high, the week's highest
    assert w.low == 186.52           # Monday's low, the week's lowest
    assert w.close == 192.10         # FRIDAY's close, not Wednesday's 196.20
    assert w.volume == 500.0


def test_weekly_bar_is_stamped_with_the_first_session():
    """Downstream code keys off bar.session, and the provider labelled these
    bars with the period's first day. Changing that would move every level."""
    assert resample(week_of_23_nov(), WEEKLY)[0].session == date(2026, 11, 23)


def test_a_wednesday_close_cannot_become_the_weekly_close():
    """The exact fault: Wednesday's 196.20 was the cached week's close."""
    assert resample(week_of_23_nov(), WEEKLY)[0].close != 196.20


def test_weeks_are_split_on_iso_boundaries_not_every_five_bars():
    days = [bar(date(2026, 11, 26), 10, 11, 9, 10),   # Thu, week 48
            bar(date(2026, 11, 27), 10, 12, 9, 11),   # Fri, week 48
            bar(date(2026, 11, 30), 11, 13, 10, 12)]  # Mon, week 49
    out = resample(days, WEEKLY)
    assert [b.session for b in out] == [date(2026, 11, 26), date(2026, 11, 30)]
    assert out[0].high == 12 and out[1].high == 13


def test_a_one_session_week_still_yields_a_bar():
    """A holiday-shortened week is still a week; rejecting it would silently
    hand the following week the week-before-last's levels."""
    out = resample([bar(date(2026, 11, 27), 10, 11, 9, 10)], WEEKLY)
    assert len(out) == 1 and out[0].close == 10


def test_monthly_spans_the_whole_month_and_splits_at_the_boundary():
    days = [bar(date(2026, 11, 2), 100, 110, 95, 105),
            bar(date(2026, 11, 30), 105, 120, 104, 118),
            bar(date(2026, 12, 1), 118, 125, 117, 120)]
    out = resample(days, MONTHLY)
    assert [b.session for b in out] == [date(2026, 11, 2), date(2026, 12, 1)]
    assert (out[0].open, out[0].high, out[0].low, out[0].close) == (100, 120, 95, 118)


def test_week_spanning_new_year_is_one_bar():
    """ISO weeks straddle the year end; keying on (year, week) must not split
    them or collide two different years' week 1."""
    days = [bar(date(2026, 12, 31), 10, 11, 9, 10),    # Thu, ISO 2026-W53
            bar(date(2027, 1, 1), 10, 12, 9, 11)]      # Fri, ISO 2026-W53
    assert len(resample(days, WEEKLY)) == 1


def test_daily_passes_through_and_unknown_interval_raises():
    days = week_of_23_nov()
    assert resample(days, DAILY) == days
    assert resample([], WEEKLY) == []
    with pytest.raises(ValueError):
        resample(days, "60m")


def test_coverage_counts_sessions_per_period():
    assert coverage(week_of_23_nov(), WEEKLY) == {(2026, 48): 5}


# --- when is a period over? ------------------------------------------------ #

@pytest.mark.parametrize("day,expected", [
    (date(2026, 11, 25), False),   # Wednesday - Thu and Fri still to trade
    (date(2026, 11, 26), False),   # Thursday  - Friday still to trade
    (date(2026, 11, 27), True),    # Friday    - only the weekend remains
    (date(2026, 11, 28), True),    # Saturday
    (date(2026, 11, 29), True),    # Sunday    - the date that was wrong
])
def test_weekly_period_is_over_once_only_the_weekend_remains(day, expected):
    assert period_is_over(day, WEEKLY) is expected


def test_monthly_period_is_over_only_at_month_end():
    assert period_is_over(date(2026, 11, 29), MONTHLY) is False  # 30th trades
    assert period_is_over(date(2026, 11, 30), MONTHLY) is True
    # February 2026 ends on a Saturday, so the 27th (Friday) finishes it.
    assert period_is_over(date(2026, 2, 27), MONTHLY) is True
    assert period_is_over(date(2026, 2, 26), MONTHLY) is False


def test_daily_is_always_over():
    assert period_is_over(date(2026, 11, 25), DAILY) is True


# --- the two rules together ------------------------------------------------ #

def test_sunday_scan_uses_the_week_that_just_finished():
    """The reported bug: asked for Sunday 29 Nov, the scanner returned week 47's
    bar, so every level came from the wrong week."""
    weekly = resample(
        [bar(date(2026, 11, 16), 1, 1, 1, 1),      # week 47
         bar(date(2026, 11, 20), 1, 1, 1, 1)] + week_of_23_nov(),  # week 48
        WEEKLY)
    got = last_completed(weekly, WEEKLY, date(2026, 11, 29))
    assert got is not None
    assert got.session == date(2026, 11, 23)
    assert got.close == 192.10


def test_midweek_scan_still_refuses_the_forming_week():
    """The guard that must not be lost while fixing the weekend case."""
    weekly = resample(
        [bar(date(2026, 11, 16), 1, 1, 1, 1)] + week_of_23_nov()[:3],
        WEEKLY)
    got = last_completed(weekly, WEEKLY, date(2026, 11, 25))
    assert got is not None
    assert got.session == date(2026, 11, 16)


def test_positioning_callers_never_get_the_bars_own_week():
    """The swing scanner asks which levels were in force DURING an hourly bar.
    For a bar inside the week of 23-27 Nov that is the week BEFORE it, even
    though that week has by then stopped trading. Letting the planning rule
    leak in here returned the bar's own week and skipped every symbol."""
    weekly = resample(
        [bar(date(2026, 11, 16), 1, 1, 1, 1)] + week_of_23_nov(), WEEKLY)
    friday = date(2026, 11, 27)

    planning = last_completed(weekly, WEEKLY, friday)
    positioning = last_completed(weekly, WEEKLY, friday,
                                 include_current_period=False)

    assert planning.session == date(2026, 11, 23)      # the week just finished
    assert positioning.session == date(2026, 11, 16)   # the week before it


def test_no_completed_period_returns_none_rather_than_a_partial_bar():
    weekly = resample(week_of_23_nov()[:2], WEEKLY)
    assert last_completed(weekly, WEEKLY, date(2026, 11, 24)) is None


# --- staleness detection --------------------------------------------------- #

def test_missing_weekdays_catches_the_gap_the_old_threshold_let_through():
    """Cache to Wed 2 Dec, asked for Sun 6 Dec. Four calendar days, so a
    `gap > 4` test stayed silent while the scan used Wednesday's bar and put
    three names with no narrow CPR on the watchlist."""
    from cprscan.refresh import missing_weekdays
    got = missing_weekdays(date(2026, 12, 2), date(2026, 12, 6))
    assert got == [date(2026, 12, 3), date(2026, 12, 4)]


def test_a_fresh_cache_over_a_weekend_is_not_stale():
    """Cache to Fri 4 Dec, asked for Sun 6 Dec: nothing was missed."""
    from cprscan.refresh import missing_weekdays
    assert missing_weekdays(date(2026, 12, 4), date(2026, 12, 6)) == []


def test_a_cache_ahead_of_the_as_of_date_is_not_stale():
    from cprscan.refresh import missing_weekdays
    assert missing_weekdays(date(2026, 12, 7), date(2026, 12, 6)) == []


def test_one_missing_session_is_enough_to_report():
    from cprscan.refresh import missing_weekdays
    assert missing_weekdays(date(2026, 12, 3), date(2026, 12, 4)) == [
        date(2026, 12, 4)]
