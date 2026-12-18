"""Support/resistance levels, and the point-in-time guard that makes them honest."""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from llreclaim.bars import IST, Bar
from llreclaim.indicators.levels import (
    CompositeLevelBook,
    LevelBook,
    PivotPoint,
    build_pivot_points,
)


def pt(day: int, price: float, tf: str = "1d") -> PivotPoint:
    return PivotPoint(available_from=date(2026, 1, day), price=price, timeframe=tf)


def daily_bars(lows_highs, start=date(2026, 1, 5)):
    out = []
    for i, (low, high) in enumerate(lows_highs):
        d = start + timedelta(days=i)
        ts = datetime(d.year, d.month, d.day, 9, 15, tzinfo=IST)
        mid = (low + high) / 2
        out.append(Bar(ts=ts, open=mid, high=high, low=low, close=mid, volume=1000.0))
    return out


# --------------------------------------------------------------------------- #
# the lookahead guard — the whole reason this module is careful


def test_a_level_cannot_support_a_trade_that_predates_it():
    """The trap: scanning the full series makes any S/R filter look brilliant.

    A pivot that only forms in March must not justify a trade in January.
    """
    book = LevelBook([pt(20, 100.0), pt(21, 100.2)], min_touches=2)

    book.advance(date(2026, 1, 10))          # before either pivot existed
    assert book.admitted == 0
    assert not book.is_at_level(100.0)

    book.advance(date(2026, 1, 21))          # now both are knowable
    assert book.admitted == 2
    assert book.is_at_level(100.0)


def test_pivots_are_admitted_progressively():
    book = LevelBook([pt(10, 100.0), pt(15, 100.1), pt(20, 100.2)], min_touches=2)

    book.advance(date(2026, 1, 10))
    assert book.strength_at(100.0) == 1
    assert not book.is_at_level(100.0)

    book.advance(date(2026, 1, 15))
    assert book.is_at_level(100.0)


def test_advance_is_monotonic_and_idempotent():
    book = LevelBook([pt(10, 100.0)], min_touches=1)
    book.advance(date(2026, 1, 10))
    book.advance(date(2026, 1, 10))
    book.advance(date(2026, 1, 9))           # going backwards admits nothing new
    assert book.admitted == 1


def test_build_pivot_points_carries_the_confirmation_lag():
    """A pivot is only usable after the bar that confirmed it has closed."""
    bars = daily_bars([(100, 102), (98, 101), (94, 99), (97, 100), (99, 103)])
    points = build_pivot_points(bars, strength=1, timeframe="1d", step_days=1)

    lows = [p for p in points if p.price == 94]
    assert len(lows) == 1
    # The pivot is bar index 2 (2026-01-07), confirmed by bar 3 (01-08),
    # so it is usable from 01-09.
    assert lows[0].available_from == date(2026, 1, 9)


def test_weekly_points_wait_a_week():
    bars = daily_bars([(100, 102), (98, 101), (94, 99), (97, 100), (99, 103)])
    points = build_pivot_points(bars, strength=1, timeframe="1wk", step_days=7)
    lows = [p for p in points if p.price == 94]
    assert lows[0].available_from == date(2026, 1, 8) + timedelta(days=7)


# --------------------------------------------------------------------------- #
# strength


def test_strength_counts_pivots_within_tolerance():
    book = LevelBook([pt(1, 100.0), pt(1, 100.5), pt(1, 107.0)],
                     tolerance_pct=1.0, min_touches=2)
    book.advance(date(2026, 2, 1))

    assert book.strength_at(100.0) == 2      # 100.0 and 100.5 are one level
    assert book.strength_at(107.0) == 1
    assert book.strength_at(50.0) == 0


def test_tolerance_scales_with_price():
    """0.75% of 100 is 0.75; of 10,000 it is 75. A fixed band cannot do both."""
    cheap = LevelBook([pt(1, 100.0), pt(1, 100.5)], tolerance_pct=0.75, min_touches=2)
    dear = LevelBook([pt(1, 10_000.0), pt(1, 10_050.0)], tolerance_pct=0.75,
                     min_touches=2)
    for b in (cheap, dear):
        b.advance(date(2026, 2, 1))
    assert cheap.is_at_level(100.0)
    assert dear.is_at_level(10_000.0)


def test_min_touches_gates_what_counts_as_a_level():
    book = LevelBook([pt(1, 100.0)], min_touches=2)
    book.advance(date(2026, 2, 1))
    assert book.strength_at(100.0) == 1
    assert not book.is_at_level(100.0)


def test_empty_book_is_never_at_a_level():
    book = LevelBook([])
    book.advance(date(2026, 2, 1))
    assert not book.is_at_level(100.0)
    assert book.strength_at(100.0) == 0


# --------------------------------------------------------------------------- #
# daily + weekly together


def test_composite_fires_when_either_timeframe_has_a_level():
    weekly = LevelBook([pt(1, 100.0, "1wk"), pt(1, 100.3, "1wk")], min_touches=2)
    daily = LevelBook([pt(1, 250.0)], min_touches=2)
    book = CompositeLevelBook([weekly, daily])
    book.advance(date(2026, 2, 1))

    assert book.is_at_level(100.0)           # weekly says yes
    assert not book.is_at_level(250.0)       # daily has only one touch


def test_composite_reports_the_stronger_timeframe():
    """A weekly level that has held three times is not diluted by the daily."""
    weekly = LevelBook([pt(1, 100.0, "1wk")] * 3, min_touches=2)
    daily = LevelBook([pt(1, 100.0)], min_touches=2)
    book = CompositeLevelBook([weekly, daily])
    book.advance(date(2026, 2, 1))

    assert book.strength_at(100.0) == 3
    assert book.admitted == 4


def test_composite_with_no_books():
    book = CompositeLevelBook([])
    book.advance(date(2026, 2, 1))
    assert not book.is_at_level(100.0)
    assert book.strength_at(100.0) == 0
