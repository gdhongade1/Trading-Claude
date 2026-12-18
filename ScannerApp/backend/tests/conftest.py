"""Hand-built bars and a frozen clock. No network, no cache, no real time."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from datetime import date, datetime, time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.session import IST   # noqa: E402


@dataclass(frozen=True, slots=True)
class FakeBar:
    """Only what the scanners read. Duck-types `cprscan.bars.Bar`."""

    ts: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float = 1e5

    @property
    def session(self) -> date:
        return self.ts.astimezone(IST).date()


def at(day: date, hh: int, mm: int = 0) -> datetime:
    """A tz-aware IST instant, for freezing the clock."""
    return datetime.combine(day, time(hh, mm), tzinfo=IST)


def bar(day: date, hh: int, mm: int = 0, close: float = 100.0,
        high: float | None = None, low: float | None = None,
        volume: float = 1e5) -> FakeBar:
    """One bar stamped at the START of its period, as the cache stores them."""
    return FakeBar(ts=at(day, hh, mm), open=close,
                   high=max(high if high is not None else close, close),
                   low=min(low if low is not None else close, close),
                   close=close, volume=volume)


# A Friday, so weekly-period arithmetic is exercised on a real boundary.
FRIDAY = date(2026, 12, 18)
MONDAY = date(2026, 12, 14)


@pytest.fixture
def hourly_session() -> list[FakeBar]:
    """One NSE session of 60m bars, stamped as yfinance stamps them.

    Six bars: 09:15 through 14:15 are full hours, and 15:15 covers only the
    final 15 minutes because the exchange closes at 15:30.
    """
    return [bar(FRIDAY, h, 15, close=100.0 + h) for h in range(9, 16)]
