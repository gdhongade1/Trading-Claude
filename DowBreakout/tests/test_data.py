"""Alignment: which level was knowable when this hourly bar closed."""

from __future__ import annotations

from datetime import date

import pytest

from conftest import daily, descending, hourly, session

from dowbreak.data import (
    SymbolData,
    daily_atr,
    daily_sma_map,
    trigger_bars,
)
from dowbreak.structure import Armed, armed_levels

from cprscan.indicator import WEEKLY, cpr_from, period_key

from backtest.data import levels_by_period


def _armed(high: float, low: float, level_id: int, day: date) -> Armed:
    return Armed(high=high, swing_low=low, high_session=day, level_id=level_id)


# --- one break per armed level --------------------------------------------- #

def test_only_the_first_break_of_a_level_triggers():
    lvl = _armed(100.0, 90.0, 1, session(0))
    bars = [hourly(1, h, close) for h, close in
            ((10, 99.0), (11, 101.0), (12, 103.0), (13, 105.0))]
    triggers = trigger_bars(bars, {session(1): lvl})
    assert list(triggers) == [1], "the move's later bars are not new setups"


def test_a_new_swing_high_re_arms():
    one = _armed(100.0, 90.0, 1, session(0))
    two = _armed(110.0, 95.0, 2, session(2))
    bars = [hourly(1, 10, 101.0), hourly(1, 11, 103.0),
            hourly(3, 10, 108.0), hourly(3, 11, 112.0)]
    triggers = trigger_bars(bars, {session(1): one, session(3): two})
    assert list(triggers) == [0, 3]
    assert triggers[3].level_id == 2


def test_falling_back_and_breaking_the_same_level_again_does_not_retrigger():
    lvl = _armed(100.0, 90.0, 1, session(0))
    bars = [hourly(1, 10, 101.0), hourly(1, 11, 95.0), hourly(1, 12, 102.0)]
    assert list(trigger_bars(bars, {session(1): lvl})) == [0]


def test_a_bar_whose_session_is_not_armed_cannot_trigger():
    lvl = _armed(100.0, 90.0, 1, session(0))
    bars = [hourly(1, 10, 120.0), hourly(2, 10, 120.0)]
    assert list(trigger_bars(bars, {session(2): lvl})) == [1]


def test_touching_the_level_is_not_breaking_it():
    lvl = _armed(100.0, 90.0, 1, session(0))
    bars = [hourly(1, 10, 100.0, high=104.0)]
    assert trigger_bars(bars, {session(1): lvl}) == {}, "the CLOSE must clear it"


# --- the one-session shift, applied to everything daily --------------------- #

def test_atr_is_the_previous_sessions_value():
    bars = descending(30)
    atr = daily_atr(bars, period=14)
    assert atr, "30 bars is enough for a 14-period ATR"
    # Nothing is available for the first session, and a session's value must
    # not move when its own bar changes.
    assert bars[0].session not in atr
    louder = list(bars)
    k = len(bars) - 1
    louder[k] = daily(k, bars[k].high + 50, bars[k].low - 50, bars[k].close)
    before = {d: v for d, v in atr.items() if d <= bars[k].session}
    after = {d: v for d, v in daily_atr(louder, 14).items()
             if d <= bars[k].session}
    assert before == after


def test_daily_smas_are_the_previous_sessions_values():
    """Today's daily SMA contains today's close, which does not exist until
    the close. An 11:15 entry testing against it would read its own future."""
    bars = descending(40)
    smas = daily_sma_map(bars, (5, 10))
    assert smas, "40 bars is enough for a 10-period SMA"
    assert bars[0].session not in smas

    k = len(bars) - 1
    moved = list(bars)
    moved[k] = daily(k, bars[k].high, bars[k].low, bars[k].low)
    before = {d: v for d, v in smas.items() if d <= bars[k].session}
    after = {d: v for d, v in daily_sma_map(moved, (5, 10)).items()
             if d <= bars[k].session}
    assert before == after


def test_daily_sma_values_match_a_hand_average():
    bars = [daily(n, 100.0 + n, 100.0 + n, 100.0 + n) for n in range(10)]
    smas = daily_sma_map(bars, (3,))
    # The value for session 4 is the mean of closes from sessions 1..3.
    assert smas[session(4)][3] == pytest.approx((101.0 + 102.0 + 103.0) / 3)


def test_no_sma_periods_is_an_empty_map():
    assert daily_sma_map(descending(40), ()) == {}


def test_armed_map_is_shifted_too(down_daily):
    """Both daily inputs use the same guard, so neither can drift from the
    other by a session."""
    armed = armed_levels(down_daily)
    atr = daily_atr(down_daily, period=5)
    assert down_daily[0].session not in armed
    assert down_daily[0].session not in atr


# --- weekly / monthly CPR comes from the LAST FINISHED period --------------- #

def test_weekly_cpr_governs_the_week_after_its_bar():
    week1 = daily(0, 110.0, 90.0, 100.0)      # Mon 5 Jan, ISO week 2
    week2 = daily(5, 120.0, 100.0, 115.0)     # Mon 12 Jan, ISO week 3
    levels = levels_by_period([week1, week2], WEEKLY)
    data = SymbolData(symbol="X", hourly=[], weekly_cpr=levels,
                      monthly_cpr={}, armed={}, atr={})

    # A bar during week 3 is governed by week 2's bar, NOT week 3's own.
    got = data.cpr_at(session(5))
    assert got is not None
    assert got.pivot == cpr_from(week1).pivot
    assert got.pivot != cpr_from(week2).pivot


def test_a_week_with_no_prior_bar_has_no_cpr():
    week1 = daily(0, 110.0, 90.0, 100.0)
    levels = levels_by_period([week1], WEEKLY)
    data = SymbolData(symbol="X", hourly=[], weekly_cpr=levels,
                      monthly_cpr={}, armed={}, atr={})
    assert period_key(session(0), WEEKLY) not in levels
    assert data.cpr_at(session(0)) is None
