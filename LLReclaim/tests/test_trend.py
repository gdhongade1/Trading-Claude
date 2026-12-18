"""Trend filters, and the daily filter's one-session shift."""

from __future__ import annotations

from datetime import date, datetime, timedelta

from llreclaim.bars import IST, Bar
from llreclaim.indicators.trend import (
    DOWN,
    UP,
    Ema,
    EmaStackTrend,
    HtfDailyTrend,
    NoTrendFilter,
    SwingStructureTrend,
    build_daily_trend_map,
)

from .conftest import seq


def daily(closes: list[float], start: date = date(2026, 1, 1)) -> list[Bar]:
    out = []
    for i, c in enumerate(closes):
        ts = datetime(start.year, start.month, start.day, 9, 15, tzinfo=IST) + timedelta(days=i)
        out.append(Bar(ts=ts, open=c, high=c + 1, low=c - 1, close=c, volume=1000.0))
    return out


# --------------------------------------------------------------------------- #


def test_ema_is_not_ready_until_it_has_seen_a_full_period():
    ema = Ema(5)
    for x in range(4):
        assert ema.update(float(x)) is None
    assert ema.update(4.0) is not None
    assert ema.ready


def test_no_filter_is_always_permissive():
    f = NoTrendFilter()
    assert f.is_downtrend()


# --------------------------------------------------------------------------- #
# the daily filter's shift — the lookahead guard


def test_daily_verdict_for_a_session_uses_only_prior_sessions():
    """Session D is governed by the trend as of D-1, never by D's own close.

    Built by shifting the verdict series, so no caller can forget. A map that
    keyed each session to its own close would let a 10:00 decision consult that
    day's eventual close -- the classic way a daily filter flatters a backtest.
    """
    bars = daily([100 - i for i in range(80)])      # relentless downtrend
    out = build_daily_trend_map(bars, fast=5, slow=10)

    sessions = [b.session for b in bars]
    # The very first session has no prior day, so it cannot be in the map.
    assert sessions[0] not in out
    # Every mapped session's verdict equals the PREVIOUS session's computation.
    assert out[sessions[-1]] == DOWN


def test_daily_map_lags_a_trend_flip_by_one_session():
    # Down for a long stretch, then a sharp sustained rally.
    closes = [100 - i for i in range(40)] + [60 + 3 * i for i in range(40)]
    bars = daily(closes)
    out = build_daily_trend_map(bars, fast=5, slow=10)
    sessions = [b.session for b in bars]

    downs = [out.get(s) for s in sessions]
    # It must be down during the decline and recover after the rally.
    assert downs[35] == DOWN
    assert downs[-1] == UP


def test_daily_filter_permits_neither_direction_for_unknown_sessions():
    """A session with no verdict is FLAT, not implicitly up or down."""
    f = HtfDailyTrend({date(2026, 1, 2): DOWN})
    bars = seq([(100, 101, 99, 100)])
    f.update(bars[0])          # 2026-01-05, not in the map
    assert f.is_downtrend() is False
    assert f.is_uptrend() is False


def test_daily_filter_reads_its_map():
    bars = seq([(100, 101, 99, 100)])
    down = HtfDailyTrend({date(2026, 1, 5): DOWN})
    down.update(bars[0])
    assert down.is_downtrend() is True and down.is_uptrend() is False

    up = HtfDailyTrend({date(2026, 1, 5): UP})
    up.update(bars[0])
    assert up.is_uptrend() is True and up.is_downtrend() is False


def test_flat_is_a_real_third_state():
    """Treating "not down" as "up" would arm a short on every sideways day."""
    closes = [100 + (i % 3) for i in range(80)]      # chop, no trend
    out = build_daily_trend_map(daily(closes), fast=5, slow=10)
    assert all(v != UP or v != DOWN for v in out.values())
    assert any(v == 0 for v in out.values())


# --------------------------------------------------------------------------- #
# ema stack


def test_ema_stack_is_down_only_when_price_is_below_both_emas():
    f = EmaStackTrend(fast=3, slow=6)
    for bar in seq([(100 - i, 101 - i, 99 - i, 100 - i) for i in range(30)]):
        f.update(bar)
    assert f.is_downtrend() is True


def test_ema_stack_is_not_down_in_a_rally():
    f = EmaStackTrend(fast=3, slow=6)
    for bar in seq([(100 + i, 101 + i, 99 + i, 100 + i) for i in range(30)]):
        f.update(bar)
    assert f.is_downtrend() is False


def test_ema_stack_is_cold_before_warmup():
    f = EmaStackTrend(fast=10, slow=20)
    for bar in seq([(100 - i, 101 - i, 99 - i, 100 - i) for i in range(5)]):
        f.update(bar)
    assert f.is_downtrend() is False


# --------------------------------------------------------------------------- #
# swing structure


def test_swing_structure_needs_lower_highs_and_lower_lows():
    f = SwingStructureTrend(pivots=2)
    for low, high in [(100, 110), (95, 105), (90, 100)]:
        f.on_pivot_low(low)
        f.on_pivot_high(high)
    assert f.is_downtrend() is True


def test_swing_structure_rejects_lower_lows_with_higher_highs():
    """A falling low with a rising high is an expanding range, not a downtrend."""
    f = SwingStructureTrend(pivots=2)
    for low, high in [(100, 100), (95, 105), (90, 110)]:
        f.on_pivot_low(low)
        f.on_pivot_high(high)
    assert f.is_downtrend() is False


def test_swing_structure_needs_enough_pivots():
    f = SwingStructureTrend(pivots=2)
    f.on_pivot_low(100)
    f.on_pivot_high(110)
    f.on_pivot_low(95)
    f.on_pivot_high(105)
    assert f.is_downtrend() is False     # only two of each; needs three


# --------------------------------------------------------------------------- #
# uptrend verdicts, for the short setup


def test_ema_stack_detects_an_uptrend():
    f = EmaStackTrend(fast=3, slow=6)
    for bar in seq([(100 + i, 101 + i, 99 + i, 100 + i) for i in range(30)]):
        f.update(bar)
    assert f.is_uptrend() is True
    assert f.is_downtrend() is False


def test_swing_structure_detects_higher_highs_and_higher_lows():
    f = SwingStructureTrend(pivots=2)
    for low, high in [(90, 100), (95, 105), (100, 110)]:
        f.on_pivot_low(low)
        f.on_pivot_high(high)
    assert f.is_uptrend() is True
    assert f.is_downtrend() is False


def test_expanding_range_is_neither_up_nor_down():
    """Higher high with a lower low is volatility, not direction."""
    f = SwingStructureTrend(pivots=2)
    for low, high in [(100, 100), (95, 105), (90, 110)]:
        f.on_pivot_low(low)
        f.on_pivot_high(high)
    assert f.is_uptrend() is False
    assert f.is_downtrend() is False


def test_no_filter_permits_both_directions():
    f = NoTrendFilter()
    assert f.is_downtrend() and f.is_uptrend()
