"""Long and short as two implementations of one Strategy.

The sell setup is the buy setup reflected:

    LONG                                  SHORT
    downtrend                             uptrend
    pivot LOW below the previous low      pivot HIGH above the previous high
    LL candle: trigger = its HIGH         HH candle: trigger = its LOW
                invalidate on its LOW                 invalidate on its HIGH
    close ABOVE trigger  -> breached      close BELOW trigger  -> breached
    RED candle back below -> retested     GREEN candle back above -> retested
    close ABOVE trigger  -> fire          close BELOW trigger  -> fire
    sweep = wick under the low            sweep = wick over the high
    stop below, target above              stop above, target below

Encoding that as a Direction object rather than a second state machine is a
deliberate choice: there is exactly one copy of the sequence, the invalidation
rule and the sweep rule, so the short side cannot quietly drift away from the
long side as either is edited. Every comparison that depends on which way the
trade faces lives here and nowhere else.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from ..bars import Bar
from ..indicators.pivots import PivotKind

LONG = "LONG"
SHORT = "SHORT"


@runtime_checkable
class Direction(Protocol):
    name: str
    sign: int                 # +1 long, -1 short; multiplies price moves into P&L
    pivot_kind: PivotKind

    def is_new_extreme(self, new: float, prev: float, min_pct: float) -> bool: ...
    def trigger_level(self, pivot_bar: Bar) -> float: ...
    def invalidation_level(self, pivot_bar: Bar) -> float: ...
    def breaches_trigger(self, close: float, level: float) -> bool: ...
    def is_back_inside(self, close: float, level: float) -> bool: ...
    def is_retest_colour(self, bar: Bar) -> bool: ...
    def breaches_invalidation(self, close: float, level: float) -> bool: ...
    def is_sweep(self, bar: Bar, level: float) -> bool: ...
    def sweep_extreme(self, a: float, b: float) -> float: ...
    def wick(self, bar: Bar) -> float: ...
    def reach(self, bar: Bar) -> float: ...
    def favourable_extreme(self, a: float, b: float) -> float: ...
    def trend_permits(self, trend) -> bool: ...


class LongDirection:
    """Buy the reclaim of a lower low."""

    name = LONG
    sign = 1
    pivot_kind = PivotKind.LOW

    def is_new_extreme(self, new: float, prev: float, min_pct: float) -> bool:
        return new < prev * (1.0 - min_pct / 100.0)

    def trigger_level(self, pivot_bar: Bar) -> float:
        return pivot_bar.high

    def invalidation_level(self, pivot_bar: Bar) -> float:
        return pivot_bar.low

    def breaches_trigger(self, close: float, level: float) -> bool:
        return close > level

    def is_back_inside(self, close: float, level: float) -> bool:
        return close < level

    def is_retest_colour(self, bar: Bar) -> bool:
        return bar.is_red

    def breaches_invalidation(self, close: float, level: float) -> bool:
        return close < level

    def is_sweep(self, bar: Bar, level: float) -> bool:
        return bar.low < level

    def sweep_extreme(self, a: float, b: float) -> float:
        return min(a, b)

    def wick(self, bar: Bar) -> float:
        """The extreme that can sweep the protective level."""
        return bar.low

    def reach(self, bar: Bar) -> float:
        """The extreme in the direction the trade wants to go."""
        return bar.high

    def favourable_extreme(self, a: float, b: float) -> float:
        """The better of two prices for this side. Note this is the OPPOSITE
        of `sweep_extreme`, which tracks the worse one."""
        return max(a, b)

    def trend_permits(self, trend) -> bool:
        return trend.is_downtrend()


class ShortDirection:
    """Sell the breakdown through a higher high."""

    name = SHORT
    sign = -1
    pivot_kind = PivotKind.HIGH

    def is_new_extreme(self, new: float, prev: float, min_pct: float) -> bool:
        return new > prev * (1.0 + min_pct / 100.0)

    def trigger_level(self, pivot_bar: Bar) -> float:
        return pivot_bar.low

    def invalidation_level(self, pivot_bar: Bar) -> float:
        return pivot_bar.high

    def breaches_trigger(self, close: float, level: float) -> bool:
        return close < level

    def is_back_inside(self, close: float, level: float) -> bool:
        return close > level

    def is_retest_colour(self, bar: Bar) -> bool:
        return bar.is_green

    def breaches_invalidation(self, close: float, level: float) -> bool:
        return close > level

    def is_sweep(self, bar: Bar, level: float) -> bool:
        return bar.high > level

    def sweep_extreme(self, a: float, b: float) -> float:
        return max(a, b)

    def wick(self, bar: Bar) -> float:
        return bar.high

    def reach(self, bar: Bar) -> float:
        return bar.low

    def favourable_extreme(self, a: float, b: float) -> float:
        return min(a, b)

    def trend_permits(self, trend) -> bool:
        return trend.is_uptrend()


def build_direction(name: str) -> Direction:
    key = (name or LONG).upper()
    if key == LONG:
        return LongDirection()
    if key == SHORT:
        return ShortDirection()
    raise ValueError(f"Unknown direction '{name}'. Expected 'long' or 'short'.")


BOTH = (LONG, SHORT)
