"""Hand-built bars. No network, no cache, no clock."""

from __future__ import annotations

import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dowbreak import bootstrap  # noqa: F401,E402

from cprscan.bars import IST, Bar   # noqa: E402

START = date(2026, 1, 5)            # a Monday


def session(n: int) -> date:
    """Session n, skipping weekends so ISO weeks behave."""
    day = START
    added = 0
    while added < n:
        day += timedelta(days=1)
        if day.weekday() < 5:
            added += 1
    return day


def daily(n: int, high: float, low: float, close: float | None = None) -> Bar:
    """One daily bar on session n, stamped 15:30 IST."""
    ts = datetime.combine(session(n), datetime.min.time()).replace(
        hour=15, minute=30, tzinfo=IST)
    close = (high + low) / 2 if close is None else close
    return Bar(ts=ts, open=close, high=high, low=low, close=close, volume=1e6)


def hourly(n: int, hour: int, close: float, high: float | None = None,
           low: float | None = None) -> Bar:
    ts = datetime.combine(session(n), datetime.min.time()).replace(
        hour=hour, minute=15, tzinfo=IST)
    high = close if high is None else high
    low = close if low is None else low
    return Bar(ts=ts, open=close, high=max(high, close), low=min(low, close),
               close=close, volume=1e5)


def descending(count: int = 40, start: float = 200.0) -> list[Bar]:
    """A clean Dow downtrend: a zigzag whose highs and lows both step down.

    Four bars per leg so a strength-3 pivot detector can confirm them.
    """
    bars: list[Bar] = []
    level = start
    n = 0
    while len(bars) < count:
        for shape in (0.0, -3.0, -6.0, -3.0, 0.0, -3.0, -6.0, -3.0):
            if len(bars) >= count:
                break
            price = level + shape
            bars.append(daily(n, price + 1.0, price - 1.0, price))
            n += 1
        level -= 8.0
    return bars


@pytest.fixture
def down_daily() -> list[Bar]:
    return descending()
