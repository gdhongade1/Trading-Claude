"""Support and resistance, built only from what was knowable at the time.

A level is a price the market has turned at before. The more often it has
turned there, the more it counts. That is the whole definition used here —
no round numbers, no volume profile, just clustered swing pivots from the
daily and weekly charts.

**The lookahead trap.** The obvious implementation scans the full series for
pivots and asks "is today's setup near one of them". That silently uses
pivots from next month to justify today's trade, and it will make any S/R
filter look brilliant. So every pivot carries an `available_from` date — the
day it became knowable, already including the detector's confirmation lag —
and `LevelBook.advance()` admits them in time order as the backtest walks
forward. A level cannot support a trade that happened before the level
existed.

Strength is counted on demand rather than by pre-clustering, because the
clusters themselves change as pivots are admitted: the strength of a price is
simply how many admitted pivots sit within tolerance of it.
"""

from __future__ import annotations

import bisect
from dataclasses import dataclass, field
from datetime import date, timedelta

from ..bars import Bar
from .pivots import PivotDetector, PivotKind


@dataclass(frozen=True)
class PivotPoint:
    available_from: date      # the day this pivot became knowable
    price: float
    timeframe: str            # "1d" | "1wk" — kept for reporting


def build_pivot_points(bars: list[Bar], strength: int, timeframe: str,
                       step_days: int = 1) -> list[PivotPoint]:
    """Confirmed swing pivots, each stamped with when it became usable.

    Both highs and lows are collected: a broken resistance becomes support,
    and traders watch the level rather than its original polarity.
    """
    detector = PivotDetector(strength)
    out: list[PivotPoint] = []

    for bar in bars:
        for pivot in detector.update(bar):
            out.append(PivotPoint(
                # confirmed_at is the bar whose close revealed the pivot;
                # it is usable from the following period.
                available_from=pivot.confirmed_at.session + timedelta(days=step_days),
                price=pivot.price,
                timeframe=timeframe,
            ))

    out.sort(key=lambda p: p.available_from)
    return out


@dataclass
class LevelBook:
    """Pivots admitted over time, answering 'is this price at a level?'."""

    points: list[PivotPoint]
    tolerance_pct: float = 0.75     # how close two pivots must be to be one level
    min_touches: int = 2            # pivots needed before a price counts as S/R

    _admitted: list[float] = field(default_factory=list, init=False)
    _cursor: int = field(default=0, init=False)

    def __post_init__(self) -> None:
        self.points = sorted(self.points, key=lambda p: p.available_from)

    def advance(self, session: date) -> None:
        """Admit every pivot that had become knowable by `session`."""
        while (self._cursor < len(self.points)
               and self.points[self._cursor].available_from <= session):
            bisect.insort(self._admitted, self.points[self._cursor].price)
            self._cursor += 1

    def strength_at(self, price: float) -> int:
        """How many admitted pivots sit within tolerance of this price."""
        if price <= 0 or not self._admitted:
            return 0
        band = price * self.tolerance_pct / 100.0
        lo = bisect.bisect_left(self._admitted, price - band)
        hi = bisect.bisect_right(self._admitted, price + band)
        return hi - lo

    def is_at_level(self, price: float) -> bool:
        return self.strength_at(price) >= self.min_touches

    @property
    def admitted(self) -> int:
        return len(self._admitted)


class CompositeLevelBook:
    """Daily and weekly levels together, as they are read on a chart.

    A price counts as being at a level if EITHER timeframe says so, and the
    reported strength is the larger of the two — a weekly level that has held
    three times is not diminished by the daily chart having ignored it.
    """

    def __init__(self, books: list[LevelBook]) -> None:
        self.books = books

    def advance(self, session: date) -> None:
        for b in self.books:
            b.advance(session)

    def strength_at(self, price: float) -> int:
        return max((b.strength_at(price) for b in self.books), default=0)

    def is_at_level(self, price: float) -> bool:
        return any(b.is_at_level(price) for b in self.books)

    @property
    def admitted(self) -> int:
        return sum(b.admitted for b in self.books)
