"""RSI — "has this pullback stopped falling yet?"

The relative strength index is the timing half of the RSI/MA strategy. The MA
stack says a stock is in an uptrend and price has come back to the 50 DMA; RSI
is what distinguishes a pullback that is still falling from one that has turned.

Wilder's smoothing, not a simple average of gains. The difference is not
cosmetic: a simple-average RSI over the same period is noticeably jumpier and
crosses a threshold like 40 several more times per session, so a strategy tuned
on one is not the strategy the other trades. Wilder's is what every charting
package means by "RSI(14)", which matters here because the thresholds in
settings.yaml were chosen by reading charts.

Streaming, and deliberately shaped exactly like `Atr` in volatility.py:
`update(bar)` returns None until the indicator has actually seen enough data.
Returning a half-formed value during warmup is how a backtest ends up arming
setups on the first three bars of a symbol's history.
"""

from __future__ import annotations

from ..bars import Bar


class Rsi:
    """Wilder's RSI, streaming. Needs `period` + 1 closes before it is ready.

    The +1 is because RSI is built from price *changes*: n changes require n+1
    closes. Off-by-one here would report an RSI seeded from one fewer bar than
    the chart shows, and every threshold would be subtly wrong.
    """

    def __init__(self, period: int = 14) -> None:
        if period < 1:
            raise ValueError("RSI period must be >= 1")
        self.period = period
        self.value: float | None = None
        self._avg_gain: float | None = None
        self._avg_loss: float | None = None
        self._prev_close: float | None = None
        # Changes seen so far, used only to seed the first average.
        self._gains: list[float] = []
        self._losses: list[float] = []
        self._changes = 0

    @property
    def ready(self) -> bool:
        return self._changes >= self.period

    def update(self, bar: Bar) -> float | None:
        """Advance with a just-closed bar. None until `ready`."""
        close = bar.close
        if self._prev_close is None:
            self._prev_close = close
            return None

        change = close - self._prev_close
        self._prev_close = close
        self._changes += 1

        gain = max(change, 0.0)
        loss = max(-change, 0.0)

        if self._avg_gain is None:
            # Seed: the simple mean of the first `period` changes, which is
            # how Wilder defined the start of the series.
            self._gains.append(gain)
            self._losses.append(loss)
            if self._changes < self.period:
                return None
            self._avg_gain = sum(self._gains) / self.period
            self._avg_loss = sum(self._losses) / self.period
            self._gains.clear()
            self._losses.clear()
        else:
            # Wilder smoothing: an EMA with alpha = 1/period.
            self._avg_gain += (gain - self._avg_gain) / self.period
            self._avg_loss += (loss - self._avg_loss) / self.period

        self.value = self._rsi_from(self._avg_gain, self._avg_loss)
        return self.value

    @staticmethod
    def _rsi_from(avg_gain: float, avg_loss: float) -> float:
        """RSI from the two smoothed averages.

        An unbroken run of up bars gives avg_loss == 0, where RS is infinite
        and the textbook formula divides by zero. The limit is 100, and a
        flat series (neither gains nor losses) is conventionally 50 — neither
        overbought nor oversold, which is the honest reading of "no movement".
        """
        if avg_loss == 0.0:
            return 50.0 if avg_gain == 0.0 else 100.0
        rs = avg_gain / avg_loss
        return 100.0 - (100.0 / (1.0 + rs))

    def reset(self) -> None:
        self.value = None
        self._avg_gain = None
        self._avg_loss = None
        self._prev_close = None
        self._gains.clear()
        self._losses.clear()
        self._changes = 0
