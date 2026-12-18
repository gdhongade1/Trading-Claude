"""Average true range — the scale-free way to say "big candle".

A fixed percentage cannot define "big" across EURUSD at 1.08 and GBPJPY at
195, and a fixed pip count cannot either. ATR gives each instrument its own
yardstick, which is the only way one threshold can mean the same thing on all
of them.
"""

from __future__ import annotations

from ..bars import Bar


def true_range(bar: Bar, prev_close: float | None) -> float:
    """Range, extended to cover a gap from the previous close."""
    if prev_close is None:
        return bar.high - bar.low
    return max(bar.high - bar.low,
               abs(bar.high - prev_close),
               abs(bar.low - prev_close))


class Atr:
    """Wilder's ATR, streaming."""

    def __init__(self, period: int = 14) -> None:
        if period < 1:
            raise ValueError("ATR period must be >= 1")
        self.period = period
        self.value: float | None = None
        self._prev_close: float | None = None
        self._count = 0

    @property
    def ready(self) -> bool:
        return self._count >= self.period

    def update(self, bar: Bar) -> float | None:
        tr = true_range(bar, self._prev_close)
        self._prev_close = bar.close
        self._count += 1

        if self.value is None:
            self.value = tr
        else:
            # Wilder smoothing: equivalent to an EMA with alpha = 1/period.
            self.value += (tr - self.value) / self.period

        return self.value if self.ready else None

    def reset(self) -> None:
        self.value = None
        self._prev_close = None
        self._count = 0
