"""Midpoint bracket: a big high-volume candle, then BOTH sides at its middle.

    1. A candle prints with a large range AND volume well above average.
    2. Resting orders are placed at that candle's MIDPOINT — one long, one short.
    3. The long's stop sits below the candle's low; the short's above its high.
    4. Both target 1:2.

```
        high H  ─────────┐
                         │   short: entry M, stop above H, target M-(H-L)
        mid   M  ────────┤   <- BOTH legs rest here
                         │   long : entry M, stop below L, target M+(H-L)
        low   L  ─────────┘
```

**This is a volatility bet, not a directional one.** Each leg risks about half
the candle's range, so a 1:2 target is a full candle range away from the
midpoint. Whichever way price breaks, one leg targets (+2R) and the other
stops (−1R), netting **+1R**. If price stays inside the candle both legs are
closed near entry for roughly nothing; if it whipsaws through both stops the
pair loses **−2R**.

That arithmetic sets the bar: the pair needs a full-range move often enough to
pay for the chop, and it pays **two** round trips of costs every time rather
than one. Measured first, before this file existed: a full-range move follows
64–87% of such candles depending on how "big" is defined.

**The engine is deliberately single-sided.** `BacktestRunner` holds one
position per symbol, so a hedged pair cannot be run in one pass. Instead each
leg is backtested separately — they are independent once filled, each with its
own stop and target — and recombined afterwards by `(symbol, entry_ts)`, which
is a valid pairing because both legs rest at the same price and therefore fill
on the same bar. Summing two independent legs is exact, not an approximation.

Reading the per-leg numbers alone is misleading by construction: each leg is
roughly a coin flip with a 2:1 payoff and a built-in loser. The pair is the
strategy, which is why `llr.py bracket` reports the paired result first.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import time

from ..bars import Bar, parse_tod
from ..indicators.volatility import Atr
from ..logging_setup import get_logger
from .direction import Direction, LongDirection
from .states import Invalidation, SetupClosed, SetupState, Setup, Signal

log = get_logger("bracket")


@dataclass(frozen=True)
class BracketParams:
    # "Big": range as a multiple of ATR. Scale-free, so one threshold means
    # the same thing on a Rs 300 stock and a Rs 3,000 one.
    min_range_atr: float = 2.0
    atr_period: int = 20
    # "Volume twice average": multiple of the trailing mean volume.
    min_volume_mult: float = 2.0
    volume_lookback: int = 20
    # Bars the resting orders stay live waiting for price to return to the
    # midpoint. Measured: only 60-70% of big candles are revisited at all.
    max_wait_bars: int = 5
    # Require the midpoint touch to happen in the same session as the candle.
    require_same_session: bool = False
    allow_overnight_carry: bool = True
    session_last_bar: time = time(15, 15)

    @classmethod
    def from_config(cls, cfg) -> BracketParams:
        return cls(
            min_range_atr=float(cfg.get("bracket.min_range_atr", 2.0)),
            atr_period=int(cfg.get("bracket.atr_period", 20)),
            min_volume_mult=float(cfg.get("bracket.min_volume_mult", 2.0)),
            volume_lookback=int(cfg.get("bracket.volume_lookback", 20)),
            max_wait_bars=int(cfg.get("bracket.max_wait_bars", 5)),
            require_same_session=bool(
                cfg.get("bracket.require_same_session", False)),
            allow_overnight_carry=bool(
                cfg.get("strategy.allow_overnight_carry", True)),
            session_last_bar=parse_tod(cfg.get("session.last_bar_open", "15:15")),
        )


def midpoint(bar: Bar) -> float:
    return (bar.high + bar.low) / 2.0


class BracketEngine:
    """One leg of the pair, for one symbol. Run twice to get both sides."""

    def __init__(self, symbol: str, params: BracketParams | None = None,
                 direction: Direction | None = None) -> None:
        self.symbol = symbol
        self.params = params or BracketParams()
        self.direction = direction or LongDirection()
        self._atr = Atr(self.params.atr_period)
        self._vols: list[float] = []
        self._setup: Setup | None = None
        self._limit: float | None = None
        self.closed: list[SetupClosed] = []
        self.big_candles = 0
        self.never_touched = 0

    @property
    def state(self) -> SetupState:
        return self._setup.state if self._setup else SetupState.SEARCHING

    @property
    def limit_price(self) -> float | None:
        return self._limit

    def on_bar(self, bar: Bar) -> Signal | None:
        signal = None
        if self._setup is not None:
            signal = self._advance(bar)

        # A fresh big candle replaces any pending bracket: the newest one is
        # the relevant level, and holding a stale midpoint under it would rest
        # orders at a price the market has already left.
        if self._is_big(bar):
            self._arm(bar)

        self._atr.update(bar)
        self._vols.append(bar.volume)
        if len(self._vols) > self.params.volume_lookback:
            self._vols.pop(0)
        return signal

    # ------------------------------------------------------------------ arming

    def _is_big(self, bar: Bar) -> bool:
        """Large range AND heavy volume, both judged on PRIOR bars only.

        The ATR and the volume mean are updated after this test, so the
        candle is never compared against an average that includes itself —
        which would make a large bar partly raise its own threshold.
        """
        p = self.params
        if not self._atr.ready or not self._atr.value or self._atr.value <= 0:
            return False
        if bar.range < p.min_range_atr * self._atr.value:
            return False
        return self._volume_confirms(bar)

    def _volume_confirms(self, bar: Bar) -> bool:
        """The volume half of the test, or an explicit opt-out.

        `min_volume_mult: 0` disables it. That exists for instruments that
        report no volume at all — Yahoo gives spot FX a flat zero on every
        bar, so EURUSD=X cannot satisfy any volume condition and would
        silently produce no setups forever.

        Switching it off is NOT a neutral convenience: it drops half the
        specified strategy and tests range alone. The run header says so, and
        for FX the honest alternative is a futures contract (6E=F) that
        carries real volume.
        """
        p = self.params
        if p.min_volume_mult <= 0:
            return True
        if len(self._vols) < p.volume_lookback:
            return False
        mean_vol = sum(self._vols) / len(self._vols)
        if mean_vol <= 0 or bar.volume <= 0:
            return False
        return bar.volume >= p.min_volume_mult * mean_vol

    def _arm(self, bar: Bar) -> None:
        self.big_candles += 1
        # The big candle IS the reference: for a long its low invalidates, for
        # a short its high does, which is exactly what Setup derives by
        # default. No stop override needed.
        self._setup = Setup(
            symbol=self.symbol,
            pivot_bar=bar,
            direction=self.direction,
            state=SetupState.PIVOT_MARKED,
            marked_at=bar.ts,
            history=[(bar.ts, SetupState.PIVOT_MARKED)],
        )
        self._limit = midpoint(bar)

    # --------------------------------------------------------------- advancing

    def _advance(self, bar: Bar) -> Signal | None:
        setup = self._setup
        if setup is None or self._limit is None or bar.ts <= setup.pivot_bar.ts:
            return None

        setup.bars_in_state += 1
        p = self.params

        if p.require_same_session and bar.session != setup.pivot_bar.session:
            return self._close(setup, Invalidation.SESSION_END, bar)
        if setup.bars_in_state > p.max_wait_bars:
            self.never_touched += 1
            return self._close(setup, Invalidation.EXPIRED, bar)

        # Did price trade through the midpoint on this bar? Both legs rest at
        # the same level, so both fill on the same bar — which is what makes
        # the later pairing by (symbol, entry_ts) exact.
        if bar.low <= self._limit <= bar.high:
            limit = self._limit
            setup.transition(SetupState.TRIGGERED, bar.ts)
            self._setup, self._limit = None, None
            return Signal(symbol=self.symbol, setup=setup,
                          trigger_bar=bar, signal_bar=bar, limit_price=limit)

        if not p.allow_overnight_carry and bar.tod >= p.session_last_bar:
            return self._close(setup, Invalidation.SESSION_END, bar)
        return None

    def _close(self, setup: Setup, reason: Invalidation, bar: Bar) -> None:
        self.closed.append(SetupClosed(self.symbol, setup, reason, bar))
        self._setup, self._limit = None, None
        return None
