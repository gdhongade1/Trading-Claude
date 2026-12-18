"""Marubozu retracement: buy the pullback into a big directionless-wick candle.

    1. A big MARUBOZU prints — a large range with almost no wick, so the
       whole bar is body and one side won the entire period.
    2. Price retraces 50-60% back into it.
    3. A resting limit buys that retracement.
    4. The stop sits below the Marubozu's low.

Two things make this different from every other setup here, and both are
reasons it needed new machinery rather than another flag:

**The entry is a LIMIT, not a market order.** Everything else in this project
fires on a close and fills at the next open. Here the order rests at a price
and executes the moment the market trades through it, on that same bar.
Modelling it as a next-open market fill would measure a different strategy —
see `Signal.limit_price` and the limit branch in `BacktestRunner.run`.

**"Big" has to be scale-free.** A fixed percentage or pip count cannot mean
the same thing on EURUSD at 1.08 and GBPJPY at 195, so size is measured in
ATR multiples.

The candle's own geometry maps onto the roles `Setup` already models: its high
is the trigger level (0% retracement) and its low is the invalidation level
(100%), which puts the stop below the Marubozu low exactly as specified. The
mirrored bearish version comes free through `Direction`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import time

from ..bars import Bar, parse_tod
from ..indicators.trend import ITrendFilter, NoTrendFilter
from ..indicators.volatility import Atr
from ..logging_setup import get_logger
from .direction import Direction, LongDirection
from .states import Invalidation, SetupClosed, SetupState, Setup, Signal

log = get_logger("marubozu")


@dataclass(frozen=True)
class MarubozuParams:
    # Step 1a: "no wick". body / total range. 1.0 is a perfect Marubozu;
    # 0.85 allows a little tail at each end.
    min_body_ratio: float = 0.85
    # Step 1b: "big". Range as a multiple of ATR.
    min_range_atr: float = 1.5
    atr_period: int = 14
    # Step 2: where the limit rests, as a fraction back into the candle.
    # The spec says 50-60%; 0.5 fills first and is the default.
    entry_retracement: float = 0.5
    # Bars the limit stays live before it is cancelled.
    max_wait_bars: int = 12
    # Abandon if price closes beyond the stop before the limit ever fills.
    allow_overnight_carry: bool = False
    session_last_bar: time = time(15, 15)

    @classmethod
    def from_config(cls, cfg) -> MarubozuParams:
        return cls(
            min_body_ratio=float(cfg.get("marubozu.min_body_ratio", 0.85)),
            min_range_atr=float(cfg.get("marubozu.min_range_atr", 1.5)),
            atr_period=int(cfg.get("marubozu.atr_period", 14)),
            entry_retracement=float(cfg.get("marubozu.entry_retracement", 0.5)),
            max_wait_bars=int(cfg.get("marubozu.max_wait_bars", 12)),
            allow_overnight_carry=bool(
                cfg.get("strategy.allow_overnight_carry", False)),
            session_last_bar=parse_tod(str(cfg.get("session.last_bar_open", "15:15"))),
        )


def body_ratio(bar: Bar) -> float:
    rng = bar.range
    return abs(bar.close - bar.open) / rng if rng > 0 else 0.0


class MarubozuEngine:
    """One instance per symbol. One resting limit at a time."""

    def __init__(self, symbol: str, params: MarubozuParams | None = None,
                 trend: ITrendFilter | None = None,
                 direction: Direction | None = None) -> None:
        self.symbol = symbol
        self.params = params or MarubozuParams()
        self.trend = trend or NoTrendFilter()
        self.direction = direction or LongDirection()
        self._atr = Atr(self.params.atr_period)
        self._setup: Setup | None = None
        self._limit: float | None = None
        self._last_session = None
        self.closed: list[SetupClosed] = []
        self.marubozus_found = 0

    # ------------------------------------------------------------------ api

    @property
    def setup(self) -> Setup | None:
        return self._setup

    @property
    def state(self) -> SetupState:
        return self._setup.state if self._setup else SetupState.SEARCHING

    @property
    def limit_price(self) -> float | None:
        return self._limit

    def on_bar(self, bar: Bar) -> Signal | None:
        self._handle_session_boundary(bar)
        self.trend.update(bar)

        signal = None
        if self._setup is not None:
            signal = self._advance(bar)

        # A fresh Marubozu replaces whatever was pending: the newest big
        # candle is the relevant one, and holding a stale limit under it
        # would buy a level the market has already left behind.
        if self._is_marubozu(bar):
            self._arm(bar)

        self._atr.update(bar)
        return signal

    # -------------------------------------------------------------- arming

    def _is_marubozu(self, bar: Bar) -> bool:
        p = self.params
        d = self.direction

        # The candle must point the way the trade does: a long buys the
        # retracement of a BULLISH Marubozu.
        if d.sign > 0 and not bar.is_green:
            return False
        if d.sign < 0 and not bar.is_red:
            return False

        if body_ratio(bar) < p.min_body_ratio:
            return False
        if not self._atr.ready or self._atr.value is None or self._atr.value <= 0:
            return False
        return bar.range >= p.min_range_atr * self._atr.value

    def _arm(self, bar: Bar) -> None:
        if not self.direction.trend_permits(self.trend):
            return

        self.marubozus_found += 1
        setup = Setup(
            symbol=self.symbol,
            pivot_bar=bar,                 # the Marubozu IS the reference candle
            direction=self.direction,
            state=SetupState.PIVOT_MARKED,
            marked_at=bar.ts,
            history=[(bar.ts, SetupState.PIVOT_MARKED)],
        )
        self._setup = setup
        # trigger_level is the candle's favourable extreme (high for a long),
        # so retracing means walking back from it by a fraction of the range.
        self._limit = (setup.trigger_level
                       - self.direction.sign * self.params.entry_retracement
                       * bar.range)

    # ----------------------------------------------------------- advancing

    def _advance(self, bar: Bar) -> Signal | None:
        setup = self._setup
        d = self.direction
        if setup is None or self._limit is None or bar.ts <= setup.pivot_bar.ts:
            return None

        setup.bars_in_state += 1

        # A close beyond the stop means the whole candle was undone; there is
        # nothing left to retrace into.
        if d.breaches_invalidation(bar.close, setup.invalidation_level):
            return self._close(setup, Invalidation.CLOSE_BEYOND_INVALIDATION, bar)

        if setup.bars_in_state > self.params.max_wait_bars:
            return self._close(setup, Invalidation.EXPIRED, bar)

        # Did price trade through the resting limit on this bar?
        touched = (bar.low <= self._limit if d.sign > 0
                   else bar.high >= self._limit)
        if touched:
            limit = self._limit
            setup.transition(SetupState.TRIGGERED, bar.ts)
            self._setup, self._limit = None, None
            return Signal(symbol=self.symbol, setup=setup,
                          trigger_bar=bar, signal_bar=bar, limit_price=limit)

        if (not self.params.allow_overnight_carry
                and bar.tod >= self.params.session_last_bar):
            return self._close(setup, Invalidation.SESSION_END, bar)
        return None

    def _close(self, setup: Setup, reason: Invalidation, bar: Bar) -> None:
        self.closed.append(SetupClosed(self.symbol, setup, reason, bar))
        self._setup, self._limit = None, None
        return None

    # ------------------------------------------------------------- session

    def _handle_session_boundary(self, bar: Bar) -> None:
        crossed = (self._last_session is not None
                   and bar.session != self._last_session)
        if crossed and not self.params.allow_overnight_carry and self._setup is not None:
            self.closed.append(
                SetupClosed(self.symbol, self._setup, Invalidation.SESSION_END, bar))
            self._setup, self._limit = None, None
        self._last_session = bar.session
