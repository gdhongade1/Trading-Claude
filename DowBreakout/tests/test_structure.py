"""Dow detection, and the lookahead guard that makes it honest."""

from __future__ import annotations

from conftest import daily, descending, session

from dowbreak.structure import armed_levels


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
    """`require_downtrend=False` keeps the same levels and drops the trend
    test — that difference is what the ablation measures. The same bars that
    arm nothing above must arm here, or the two runs would differ in more
    than the one condition."""
    bars = _rising_zigzag()
    assert armed_levels(bars) == {}
    assert armed_levels(bars, require_downtrend=False)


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
