"""Dow detection, and the lookahead guard that makes it honest."""

from __future__ import annotations

import pytest
from conftest import daily, descending, session

from dowbreak.structure import LONG, SHORT, Armed, armed_levels


def test_clean_downtrend_arms_a_level(down_daily):
    armed = armed_levels(down_daily)
    assert armed, "a zigzag stepping down on both highs and lows must arm"
    level = next(iter(armed.values()))
    assert level.swing_low < level.high
    assert level.depth_pct > 0


def test_truncating_the_series_cannot_change_the_past():
    """The lookahead test, stated as an invariant rather than an example.

    Whatever happens after session D must be invisible to D's decision. So
    computing on the first k bars must agree, on every session up to the last
    of them, with computing on the whole series. Any peek forward — including
    the one an earlier probe of this strategy had, arming a level on the same
    session its pivot was confirmed — breaks this.
    """
    bars = descending(40)
    full = armed_levels(bars)
    for k in range(10, len(bars)):
        partial = armed_levels(bars[:k])
        cutoff = bars[k - 1].session
        past = {d: v for d, v in full.items() if d <= cutoff}
        assert partial == past, f"history changed when bar {k} arrived"


def test_a_level_is_never_armed_on_the_session_that_confirmed_it():
    """A strength-3 pivot high at bar i is knowable at bar i+3's CLOSE, so
    the earliest session that may trade it is i+4."""
    bars = descending(40)
    armed = armed_levels(bars, strength=3)
    by_session = {b.session: i for i, b in enumerate(bars)}
    for day, level in armed.items():
        pivot_idx = by_session[level.high_session]
        assert by_session[day] >= pivot_idx + 4


def test_expanding_range_is_not_a_downtrend():
    """Falling lows under RISING highs is an expanding range. Calling that a
    downtrend would arm the setup on chop, which is the whole reason Dow
    requires both sides."""
    bars = []
    hi, lo = 100.0, 98.0
    for n in range(40):
        step = 1.5 if n % 4 < 2 else -1.5
        hi += abs(step) * 0.5          # highs drift UP
        lo -= abs(step) * 0.5          # lows drift DOWN
        price = (hi + lo) / 2 + step
        bars.append(daily(n, hi, lo, price))
    assert armed_levels(bars) == {}


def _rising_zigzag(count: int = 40) -> list:
    """Higher highs AND higher lows. Has pivots, but is the opposite trend."""
    bars, level, n = [], 100.0, 0
    while len(bars) < count:
        for shape in (0.0, 3.0, 6.0, 3.0, 0.0, 3.0, 6.0, 3.0):
            if len(bars) >= count:
                break
            price = level + shape
            bars.append(daily(n, price + 1.0, price - 1.0, price))
            n += 1
        level += 8.0
    return bars


def test_uptrend_does_not_arm():
    assert armed_levels(_rising_zigzag()) == {}


def test_ablation_switch_arms_without_a_downtrend():
    """`require_trend=False` keeps the same levels and drops the trend
    test — that difference is what the ablation measures. The same bars that
    arm nothing above must arm here, or the two runs would differ in more
    than the one condition."""
    bars = _rising_zigzag()
    assert armed_levels(bars) == {}
    assert armed_levels(bars, require_trend=False)


def test_level_id_changes_only_on_a_new_swing_high(down_daily):
    armed = armed_levels(down_daily)
    seen: dict[int, float] = {}
    for level in armed.values():
        if level.level_id in seen:
            assert seen[level.level_id] == level.high
        seen[level.level_id] = level.high
    assert len(seen) > 1, "the fixture should produce several swing highs"


def test_short_series_arms_nothing():
    assert armed_levels([daily(n, 100, 98, 99) for n in range(5)]) == {}


def test_sessions_are_real_trading_days(down_daily):
    for day in armed_levels(down_daily):
        assert day.weekday() < 5
        assert day > session(0)


# =========================================================================== #
# The short side: the same structure read upside down.
#
# An UPTREND of higher highs and higher lows, armed at the most recent
# confirmed swing LOW, whose break downward says Dow has turned. Only the long
# side is backtested; these pin the mirror's shape, not its edge.
# =========================================================================== #

def test_a_clean_uptrend_arms_a_short_level():
    armed = armed_levels(_rising_zigzag(), side=SHORT)
    assert armed, "a zigzag stepping UP on both highs and lows must arm short"
    level = next(iter(armed.values()))
    assert level.trigger == level.swing_low, "the trigger is the swing LOW"
    assert level.stop == level.high, "the stop sits ABOVE the trigger"
    assert level.depth_pct > 0


def test_each_side_arms_on_the_other_sides_silence(down_daily):
    """The exact converse, which is the claim worth checking: bars that arm a
    breakout must arm no breakdown, and the reverse. If both fired on the same
    structure, one of the two trend tests is not doing anything."""
    rising = _rising_zigzag()
    assert armed_levels(down_daily, side=LONG)
    assert armed_levels(down_daily, side=SHORT) == {}
    assert armed_levels(rising, side=SHORT)
    assert armed_levels(rising, side=LONG) == {}


def test_both_sides_report_the_same_two_pivots():
    """The design's central claim. `side` changes which trend is required and
    which pivot re-arms — never the levels. Read with the ablation on, so both
    sides arm on one set of bars and the numbers can be compared directly."""
    bars = _rising_zigzag()
    long_side = armed_levels(bars, require_trend=False, side=LONG)
    short_side = armed_levels(bars, require_trend=False, side=SHORT)

    assert set(long_side) == set(short_side)
    for day in long_side:
        a, b = long_side[day], short_side[day]
        assert (a.high, a.swing_low) == (b.high, b.swing_low)
        assert a.trigger == b.stop and a.stop == b.trigger


def test_a_short_level_is_never_armed_on_the_session_that_confirmed_it():
    """The lookahead guard, on the pivot the short side actually trades. A
    strength-3 pivot LOW at bar i is knowable at bar i+3's close, so the
    earliest session that may trade it is i+4."""
    bars = _rising_zigzag(40)
    armed = armed_levels(bars, strength=3, side=SHORT)
    assert armed, "fixture armed nothing - the guard would be vacuous"
    by_session = {b.session: i for i, b in enumerate(bars)}
    for day, level in armed.items():
        assert by_session[day] >= by_session[level.low_session] + 4


def test_truncating_the_series_cannot_change_the_short_past():
    bars = _rising_zigzag(40)
    full = armed_levels(bars, side=SHORT)
    for k in range(10, len(bars)):
        partial = armed_levels(bars[:k], side=SHORT)
        cutoff = bars[k - 1].session
        assert partial == {d: v for d, v in full.items() if d <= cutoff}, \
            f"history changed when bar {k} arrived"


def test_level_id_changes_on_a_new_swing_low_not_a_new_high():
    """Bump it on the wrong pivot and a level the caller has already filled
    re-arms behind its back — the same trade-count inflation the disarm rule
    exists to prevent, but harder to see, because the levels stay correct."""
    armed = armed_levels(_rising_zigzag(), side=SHORT)
    seen: dict[int, float] = {}
    for level in armed.values():
        if level.level_id in seen:
            assert seen[level.level_id] == level.swing_low, \
                "one id covered two different trigger lows"
        seen[level.level_id] = level.swing_low
    assert len(seen) > 1, "the fixture should produce several swing lows"


# --- reading a level -------------------------------------------------------- #

def _level(side: str) -> Armed:
    return Armed(high=110.0, swing_low=100.0, high_session=session(0),
                 level_id=1, side=side, low_session=session(1))


def test_a_break_is_strict_in_both_directions():
    """A close sitting exactly on the level has not broken it. Dow asks for a
    decisive move through, and `>=` would arm the setup on a touch."""
    long_level, short_level = _level(LONG), _level(SHORT)

    assert long_level.broken_by(110.01)
    assert not long_level.broken_by(110.0)
    assert not long_level.broken_by(109.99)

    assert short_level.broken_by(99.99)
    assert not short_level.broken_by(100.0)
    assert not short_level.broken_by(100.01)


def test_depth_is_measured_from_the_trigger_on_each_side():
    """Positive both ways, and each divides by its OWN trigger — so the long
    formula is unchanged by the generalisation."""
    assert _level(LONG).depth_pct == pytest.approx((110 - 100) / 110 * 100)
    assert _level(SHORT).depth_pct == pytest.approx((110 - 100) / 100 * 100)


def test_the_long_side_defaults_so_existing_callers_are_untouched():
    assert Armed(high=110.0, swing_low=100.0, high_session=session(0),
                 level_id=1).is_long


def test_an_unknown_side_is_refused_not_guessed():
    with pytest.raises(ValueError, match="side must be"):
        armed_levels(descending(40), side="up")
