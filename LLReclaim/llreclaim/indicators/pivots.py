"""Confirmed swing pivots.

A pivot low at bar `i` with strength `N` requires `i` to be strictly lower than
the N bars on each side. The consequence that matters more than the definition:
**the pivot is not knowable until bar i+N has closed.**

This detector is therefore streaming and deliberately late. `update()` is fed
one bar at a time and returns a pivot only at the moment it becomes confirmable,
reporting a bar N steps in the past. There is no batch API that looks at the
whole series, because that is precisely how a backtest ends up trading on
information it could not have had.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from enum import Enum

from ..bars import Bar


class PivotKind(Enum):
    HIGH = "high"
    LOW = "low"


@dataclass(frozen=True, slots=True)
class Pivot:
    kind: PivotKind
    bar: Bar              # the pivot candle itself
    confirmed_at: Bar     # the bar whose close made it knowable

    @property
    def price(self) -> float:
        return self.bar.low if self.kind is PivotKind.LOW else self.bar.high


class PivotDetector:
    """Streaming strict swing-pivot detector.

    Strict comparison on both sides: a flat double bottom is not a pivot. At
    intraday tick precision exact ties are rare, and treating them as pivots
    would arm setups on sideways chop.
    """

    def __init__(self, strength: int = 3) -> None:
        if strength < 1:
            raise ValueError("pivot strength must be >= 1")
        self.strength = strength
        self._window: deque[Bar] = deque(maxlen=2 * strength + 1)

    def reset(self) -> None:
        self._window.clear()

    @property
    def warm(self) -> bool:
        return len(self._window) == self._window.maxlen

    def update(self, bar: Bar) -> list[Pivot]:
        """Feed one bar. Returns any pivots confirmed by THIS bar's close."""
        self._window.append(bar)
        if not self.warm:
            return []

        n = self.strength
        bars = list(self._window)
        centre = bars[n]
        left, right = bars[:n], bars[n + 1:]

        found: list[Pivot] = []
        if all(centre.low < b.low for b in left) and all(centre.low < b.low for b in right):
            found.append(Pivot(PivotKind.LOW, centre, bar))
        if all(centre.high > b.high for b in left) and all(centre.high > b.high for b in right):
            found.append(Pivot(PivotKind.HIGH, centre, bar))
        return found
