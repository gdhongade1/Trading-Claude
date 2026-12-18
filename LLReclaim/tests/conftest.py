"""Shared test helpers: build exact candle sequences by hand."""

from __future__ import annotations

from datetime import datetime, timedelta

from llreclaim.bars import IST, Bar

START = datetime(2026, 1, 5, 9, 15, tzinfo=IST)   # a Monday


def mk(o: float, h: float, low: float, c: float, *, ts: datetime,
       volume: float = 1000.0) -> Bar:
    return Bar(ts=ts, open=o, high=h, low=low, close=c, volume=volume)


def seq(specs: list[tuple[float, float, float, float]], *,
        start: datetime = START, minutes: int = 15) -> list[Bar]:
    """[(open, high, low, close), ...] -> consecutive intraday bars."""
    return [
        mk(o, h, low, c, ts=start + timedelta(minutes=minutes * i))
        for i, (o, h, low, c) in enumerate(specs)
    ]


def feed(engine, bars: list[Bar]):
    """Run bars through an engine, returning every signal it emitted."""
    return [s for s in (engine.on_bar(b) for b in bars) if s is not None]


# A canonical textbook run of the pattern, used by several tests.
#
#   bar 1  pivot low at 96          (confirmed on bar 2)
#   bar 4  LOWER low at 92          (confirmed on bar 5) -> LL candle, H=98 L=92
#   bar 6  closes 98.5 above LL high                     -> RECLAIMED
#   bar 7  RED, closes 96.5 below LL high                -> RETESTED
#   bar 8  closes 99 above LL high                       -> TRIGGERED
HAPPY_PATH = [
    (100.0, 102.0, 99.0, 100.0),
    (99.0, 100.0, 96.0, 97.0),
    (97.0, 99.0, 97.0, 98.0),
    (98.0, 99.0, 95.0, 96.0),
    (96.0, 98.0, 92.0, 93.0),
    (93.0, 95.0, 93.0, 94.0),
    (94.0, 99.0, 94.0, 98.5),
    (98.5, 99.0, 96.0, 96.5),
    (96.5, 99.5, 96.0, 99.0),
]
