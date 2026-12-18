"""The lower-low reclaim engine.

Pure: Bars in, Signals out. No pandas, no I/O, no clock. Everything it knows
arrives through `on_bar`, which is why a test can build an exact candle sequence
by hand and assert on every transition.

The sequence, as the strategy states it:

    SEARCHING    --(trend ok AND new extreme pivot)--> PIVOT_MARKED
    PIVOT_MARKED --(close beyond trigger level)------> BREACHED
    BREACHED     --(right colour, close back inside)-> RETESTED
    RETESTED     --(close beyond trigger level)------> TRIGGERED
    any          --(close beyond invalidation level
                    | expiry | session end)----------> SEARCHING

For a LONG the pivot is a lower low, the trigger level is its candle's HIGH
and the invalidation level is its LOW; a SHORT mirrors all three. The
`Direction` strategy owns that mapping — see engine/direction.py.

Invalidation is a CLOSE below the LL low, never a wick. That single choice gives
the liquidity sweep for free: a wick under the low that closes back above is the
sweep, and it is tagged rather than required.

### The confirmation window

A pivot low is only knowable `strength` bars after it forms. By then price may
already have reclaimed the LL high — a chart reader at that moment sees it and
reacts. So on confirmation the engine replays the bars between the pivot and
now, which uses no future information: every replayed bar has already closed.

What it must NOT do is let that replay produce a fill in the past. A signal is
always stamped with `signal_bar` = the bar after whose close the engine knew,
and the runner fills from the bar after that. See `Signal.delayed_by_confirmation`.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import time

from ..bars import Bar, parse_tod
from ..indicators.pivots import PivotDetector, PivotKind
from ..indicators.trend import ITrendFilter, NoTrendFilter, SwingStructureTrend
from .direction import Direction, LongDirection
from .states import Invalidation, SetupClosed, SetupState, Setup, Signal


@dataclass(frozen=True)
class EngineParams:
    pivot_strength: int = 3
    min_lower_low_pct: float = 0.0
    expiry_ll_marked: int = 12
    expiry_reclaimed: int = 12
    expiry_retested: int = 8
    max_retest_candles: int = 4
    require_red_retest: bool = True
    allow_overnight_carry: bool = False
    replay_confirmation_window: bool = True
    session_last_bar: time = time(15, 15)

    @classmethod
    def from_config(cls, cfg) -> EngineParams:
        exp = cfg.get("strategy.expiry_bars", {}) or {}
        return cls(
            pivot_strength=int(cfg.get("strategy.pivot_strength", 3)),
            min_lower_low_pct=float(cfg.get("strategy.min_lower_low_pct", 0.0)),
            expiry_ll_marked=int(exp.get("ll_marked", 12)),
            expiry_reclaimed=int(exp.get("reclaimed", 12)),
            expiry_retested=int(exp.get("retested", 8)),
            max_retest_candles=int(cfg.get("strategy.max_retest_candles", 4)),
            require_red_retest=bool(cfg.get("strategy.require_red_retest", True)),
            allow_overnight_carry=bool(cfg.get("strategy.allow_overnight_carry", False)),
            session_last_bar=parse_tod(str(cfg.get("session.last_bar_open", "15:15"))),
        )

    def expiry_for(self, state: SetupState) -> int:
        return {
            SetupState.PIVOT_MARKED: self.expiry_ll_marked,
            SetupState.BREACHED: self.expiry_reclaimed,
            SetupState.RETESTED: self.expiry_retested,
        }.get(state, 0)


class LLReclaimEngine:
    """One instance per symbol. Tracks at most one live setup at a time."""

    def __init__(self, symbol: str, params: EngineParams | None = None,
                 trend: ITrendFilter | None = None,
                 direction: Direction | None = None,
                 levels=None) -> None:
        self.symbol = symbol
        self.params = params or EngineParams()
        self.trend = trend or NoTrendFilter()
        self.direction = direction or LongDirection()
        self.levels = levels
        self._pivots = PivotDetector(self.params.pivot_strength)
        self._setup: Setup | None = None
        self._prev_pivot: float | None = None
        self._recent: deque[Bar] = deque(maxlen=2 * self.params.pivot_strength + 2)
        self._last_session = None
        self.closed: list[SetupClosed] = []

    # ------------------------------------------------------------------ api

    @property
    def setup(self) -> Setup | None:
        return self._setup

    @property
    def state(self) -> SetupState:
        return self._setup.state if self._setup else SetupState.SEARCHING

    def on_bar(self, bar: Bar) -> Signal | None:
        """Feed one closed bar. Returns a Signal when the pattern completes."""
        self._handle_session_boundary(bar)
        self.trend.update(bar)
        if self.levels is not None:
            # Admit only pivots knowable by now, before anything consults them.
            self.levels.advance(bar.session)
        self._recent.append(bar)

        pivots = self._pivots.update(bar)

        # Keep a structure-based trend filter fed with the same lagged pivots
        # the engine itself uses, so both see the market at the same moment.
        if isinstance(self.trend, SwingStructureTrend):
            for p in pivots:
                if p.kind is PivotKind.LOW:
                    self.trend.on_pivot_low(p.price)
                else:
                    self.trend.on_pivot_high(p.price)

        if self._setup is not None:
            # Swing structure keeps advancing while a setup is live, so the
            # next arming compares against the right reference.
            self._track_pivots(pivots)
            return self._advance(bar, signal_bar=bar)

        return self._try_arm(bar, pivots)

    def _track_pivots(self, pivots) -> float | None:
        """Advance the extreme this direction compares against.

        Longs track pivot LOWS and look for a lower one; shorts track pivot
        HIGHS and look for a higher one.
        """
        relevant = [p for p in pivots if p.kind is self.direction.pivot_kind]
        if not relevant:
            return None
        previous = self._prev_pivot
        self._prev_pivot = relevant[-1].price
        return previous

    def reset(self) -> None:
        self._setup = None
        self._prev_pivot = None
        self._pivots.reset()
        self._recent.clear()
        self.trend.reset()

    # -------------------------------------------------------------- arming

    def _try_arm(self, bar: Bar, pivots) -> Signal | None:
        relevant = [p for p in pivots if p.kind is self.direction.pivot_kind]
        if not relevant:
            return None

        pivot = relevant[-1]
        previous = self._track_pivots(pivots)

        if previous is None:
            return None  # nothing to be more extreme than yet

        if not self.direction.is_new_extreme(
                pivot.price, previous, self.params.min_lower_low_pct):
            return None  # not a lower low (long) / higher high (short)

        if not self.direction.trend_permits(self.trend):
            return None

        if not self.params.allow_overnight_carry and pivot.bar.session != bar.session:
            return None  # the pivot belongs to a session we no longer trade

        strength = 0
        if self.levels is not None:
            # The level that matters is the one the setup is leaning on: the
            # low being defended for a long, the high being capped for a short.
            strength = self.levels.strength_at(
                self.direction.invalidation_level(pivot.bar))

        self._setup = Setup(
            symbol=self.symbol,
            pivot_bar=pivot.bar,
            direction=self.direction,
            state=SetupState.PIVOT_MARKED,
            marked_at=bar.ts,
            at_level=bool(self.levels is not None
                          and self.levels.is_at_level(
                              self.direction.invalidation_level(pivot.bar))),
            level_strength=strength,
            history=[(bar.ts, SetupState.PIVOT_MARKED)],
        )

        if not self.params.replay_confirmation_window:
            return None

        # Replay the already-closed bars between the pivot and now. No future
        # information is used; every one of these has printed. But the signal
        # is stamped with THIS bar, so the fill cannot land in the past.
        for past in self._bars_after(pivot.bar):
            signal = self._advance(past, signal_bar=bar)
            if signal is not None:
                return signal
            if self._setup is None:
                return None  # invalidated during replay
        return None

    def _bars_after(self, pivot_bar: Bar) -> list[Bar]:
        out, seen = [], False
        for b in self._recent:
            if seen:
                out.append(b)
            elif b.ts == pivot_bar.ts:
                seen = True
        return out

    # ----------------------------------------------------------- advancing

    def _advance(self, bar: Bar, signal_bar: Bar) -> Signal | None:
        setup = self._setup
        if setup is None:
            return None

        # The pivot candle itself never advances its own setup.
        if bar.ts <= setup.pivot_bar.ts:
            return None

        d = self.direction
        trigger = setup.trigger_level
        invalidation = setup.invalidation_level
        setup.bars_in_state += 1

        # 1. Invalidation by CLOSE. A wick beyond is the sweep, and survives.
        #    One level, two meanings — the rule that gives the liquidity sweep
        #    for free in both directions.
        if d.breaches_invalidation(bar.close, invalidation):
            return self._close(setup, Invalidation.CLOSE_BEYOND_INVALIDATION, bar)
        if d.is_sweep(bar, invalidation):
            setup.swept = True
            wick = d.wick(bar)
            setup.sweep_extreme = (
                wick if setup.sweep_extreme is None
                else d.sweep_extreme(setup.sweep_extreme, wick))

        # 2. Staleness.
        if setup.bars_in_state > self.params.expiry_for(setup.state):
            return self._close(setup, Invalidation.EXPIRED, bar)

        # 3. The sequence.
        if setup.state is SetupState.PIVOT_MARKED:
            if d.breaches_trigger(bar.close, trigger):
                setup.transition(SetupState.BREACHED, bar.ts)

        elif setup.state is SetupState.BREACHED:
            is_retest = d.is_back_inside(bar.close, trigger) and (
                d.is_retest_colour(bar) or not self.params.require_red_retest)
            if is_retest:
                setup.retest_count += 1
                setup.transition(SetupState.RETESTED, bar.ts)

        elif setup.state is SetupState.RETESTED:
            if d.breaches_trigger(bar.close, trigger):
                setup.transition(SetupState.TRIGGERED, bar.ts)
                self._setup = None
                return Signal(symbol=self.symbol, setup=setup,
                              trigger_bar=bar, signal_bar=signal_bar)
            setup.retest_count += 1
            if setup.retest_count > self.params.max_retest_candles:
                return self._close(setup, Invalidation.TOO_MANY_RETESTS, bar)

        # 4. Intraday scope: nothing survives the closing bell.
        if (not self.params.allow_overnight_carry
                and bar.tod >= self.params.session_last_bar):
            return self._close(setup, Invalidation.SESSION_END, bar)

        return None

    def _close(self, setup: Setup, reason: Invalidation, bar: Bar) -> None:
        self.closed.append(SetupClosed(self.symbol, setup, reason, bar))
        self._setup = None
        return None

    # ------------------------------------------------------------- session

    def _handle_session_boundary(self, bar: Bar) -> None:
        """Kill live setups overnight; keep the swing structure.

        These are deliberately different. A POSITION cannot survive the close —
        this is an intraday strategy and square-off is mandatory. But the swing
        STRUCTURE is continuous: a trader marking a lower low at 10:30 compares
        it to yesterday afternoon's swing low without hesitation, and resetting
        the pivot history each morning would force both reference pivots to form
        inside a single 25-bar session, which almost never happens.
        """
        session = bar.session
        crossed = self._last_session is not None and session != self._last_session
        if crossed and not self.params.allow_overnight_carry and self._setup is not None:
            self.closed.append(
                SetupClosed(self.symbol, self._setup, Invalidation.SESSION_END, bar))
            self._setup = None
        self._last_session = session
