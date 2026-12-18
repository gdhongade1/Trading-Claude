"""The fakey / W-bottom: a lower low, a rally, a liquidity sweep, a reclaim.

    1. Price makes a lower low.                          -> PIVOT_MARKED
    2. Price rallies away from it.                       -> RALLIED
    3. Price returns and SWEEPS the low — a wick through
       it that closes back above. This is the second
       foot of the W, and the trap being sprung.         -> SWEPT
    4. A candle closes above the low-making candle,
       on good volume.                                   -> TRIGGERED

How this differs from the LL reclaim engine, which it superficially resembles:
there, the sweep was an optional tag and the sequence was reclaim → retest →
reclaim. Here the **sweep is mandatory** and the shape is a W: down, up, down
through the low, up. It is a different pattern that happens to start from the
same reference candle, so it gets its own engine rather than another flag on
that one.

Direction-aware via the same `Direction` strategy as everywhere else, so the
mirrored M-top (higher high, sell-off, sweep of the high, close below) comes
free — and is worth running, because in this project the mirror has repeatedly
been the test that separated an edge from market drift.

VOLUME: rule 4 asks for "good volume". Spot forex has none — every yfinance FX
bar reports zero — so the filter is inert there and the run says so rather than
quietly passing every candle. Futures (gold, silver) do carry volume.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import time

from ..bars import Bar, parse_tod
from ..indicators.pivots import PivotDetector
from ..indicators.trend import ITrendFilter, NoTrendFilter
from ..logging_setup import get_logger
from .direction import Direction, LongDirection
from .states import Invalidation, SetupClosed, SetupState, Setup, Signal

log = get_logger("fakey")


@dataclass(frozen=True)
class FakeyParams:
    pivot_strength: int = 3
    min_lower_low_pct: float = 0.0
    # Step 2. By default "price goes up" just means it traded back above the
    # low-making candle's high — scale-free, so it means the same thing on
    # EURUSD at 1.08 and gold at 4000. The percentage is an extra floor.
    min_rally_pct: float = 0.0
    # Step 3. A wick through the low that closes back inside. Switching this
    # off turns the setup into a plain double bottom, which is the control.
    require_sweep: bool = True
    # How far through the low the sweep must reach, as a share of the LL
    # candle's own range. 0 = any wick counts.
    min_sweep_depth: float = 0.0
    # Step 4. Entry candle volume as a multiple of the recent average.
    # 0 disables. Inert where the feed has no volume.
    volume_mult: float = 0.0
    volume_lookback: int = 20
    max_wait_bars: int = 40
    allow_overnight_carry: bool = False
    session_last_bar: time = time(15, 15)

    @classmethod
    def from_config(cls, cfg) -> FakeyParams:
        return cls(
            pivot_strength=int(cfg.get("fakey.pivot_strength", 3)),
            min_lower_low_pct=float(cfg.get("fakey.min_lower_low_pct", 0.0)),
            min_rally_pct=float(cfg.get("fakey.min_rally_pct", 0.0)),
            require_sweep=bool(cfg.get("fakey.require_sweep", True)),
            min_sweep_depth=float(cfg.get("fakey.min_sweep_depth", 0.0)),
            volume_mult=float(cfg.get("fakey.volume_mult", 0.0)),
            volume_lookback=int(cfg.get("fakey.volume_lookback", 20)),
            max_wait_bars=int(cfg.get("fakey.max_wait_bars", 40)),
            allow_overnight_carry=bool(
                cfg.get("strategy.allow_overnight_carry", False)),
            session_last_bar=parse_tod(str(cfg.get("session.last_bar_open", "15:15"))),
        )


class FakeyEngine:
    """One instance per symbol. At most one live W at a time."""

    def __init__(self, symbol: str, params: FakeyParams | None = None,
                 trend: ITrendFilter | None = None,
                 direction: Direction | None = None) -> None:
        self.symbol = symbol
        self.params = params or FakeyParams()
        self.trend = trend or NoTrendFilter()
        self.direction = direction or LongDirection()
        self._pivots = PivotDetector(self.params.pivot_strength)
        self._setup: Setup | None = None
        self._prev_pivot: float | None = None
        self._extreme_since: float | None = None   # best price reached since the low
        self._volumes: deque[float] = deque(maxlen=max(1, self.params.volume_lookback))
        self._last_session = None
        self.closed: list[SetupClosed] = []
        self.volume_rejects = 0
        self.volume_available = False

    # ------------------------------------------------------------------ api

    @property
    def setup(self) -> Setup | None:
        return self._setup

    @property
    def state(self) -> SetupState:
        return self._setup.state if self._setup else SetupState.SEARCHING

    def on_bar(self, bar: Bar) -> Signal | None:
        self._handle_session_boundary(bar)
        self.trend.update(bar)

        if bar.volume > 0:
            self.volume_available = True

        pivots = self._pivots.update(bar)
        relevant = [p for p in pivots if p.kind is self.direction.pivot_kind]

        signal = None
        if self._setup is not None:
            signal = self._advance(bar)
        elif relevant:
            self._try_arm(bar, relevant[-1])

        # The volume window must exclude the bar being judged, so it is
        # updated only after this bar has been used.
        self._volumes.append(bar.volume)
        return signal

    # -------------------------------------------------------------- arming

    def _try_arm(self, bar: Bar, pivot) -> None:
        previous = self._prev_pivot
        self._prev_pivot = pivot.price
        if previous is None:
            return

        if not self.direction.is_new_extreme(
                pivot.price, previous, self.params.min_lower_low_pct):
            return
        if not self.direction.trend_permits(self.trend):
            return
        if not self.params.allow_overnight_carry and pivot.bar.session != bar.session:
            return

        self._setup = Setup(
            symbol=self.symbol,
            pivot_bar=pivot.bar,
            direction=self.direction,
            state=SetupState.PIVOT_MARKED,
            marked_at=bar.ts,
            history=[(bar.ts, SetupState.PIVOT_MARKED)],
        )
        self._extreme_since = None

    # ----------------------------------------------------------- advancing

    def _advance(self, bar: Bar) -> Signal | None:
        setup = self._setup
        d = self.direction
        if setup is None or bar.ts <= setup.pivot_bar.ts:
            return None

        trigger = setup.trigger_level
        invalidation = setup.invalidation_level
        setup.bars_in_state += 1

        # A CLOSE through the low is a real breakdown and ends the idea. Only
        # a wick is a sweep — the same single rule as everywhere else here.
        if d.breaches_invalidation(bar.close, invalidation):
            return self._close(setup, Invalidation.CLOSE_BEYOND_INVALIDATION, bar)

        if setup.bars_in_state > self.params.max_wait_bars:
            return self._close(setup, Invalidation.EXPIRED, bar)

        if setup.state is SetupState.PIVOT_MARKED:
            self._track_rally(bar, setup)

        elif setup.state is SetupState.RALLIED:
            if self._is_sweep(bar, setup):
                setup.swept = True
                wick = d.wick(bar)
                setup.sweep_extreme = (
                    wick if setup.sweep_extreme is None
                    else d.sweep_extreme(setup.sweep_extreme, wick))
                setup.transition(SetupState.SWEPT, bar.ts)
            elif not self.params.require_sweep and d.breaches_trigger(bar.close, trigger):
                # Control mode: a plain double bottom with no trap sprung.
                return self._fire(setup, bar)

        elif setup.state is SetupState.SWEPT:
            if d.breaches_trigger(bar.close, trigger):
                if self._volume_ok(bar):
                    return self._fire(setup, bar)
                self.volume_rejects += 1

        if (not self.params.allow_overnight_carry
                and bar.tod >= self.params.session_last_bar):
            return self._close(setup, Invalidation.SESSION_END, bar)
        return None

    def _track_rally(self, bar: Bar, setup: Setup) -> None:
        """Step 2: price has to actually leave the low before returning to it."""
        d = self.direction
        reach = d.reach(bar)
        self._extreme_since = (
            reach if self._extreme_since is None
            else d.favourable_extreme(self._extreme_since, reach))

        cleared = d.breaches_trigger(self._extreme_since, setup.trigger_level)
        if not cleared:
            return

        if self.params.min_rally_pct > 0:
            low = setup.invalidation_level
            travel = abs(self._extreme_since - low) / low * 100.0
            if travel < self.params.min_rally_pct:
                return

        setup.transition(SetupState.RALLIED, bar.ts)

    def _is_sweep(self, bar: Bar, setup: Setup) -> bool:
        d = self.direction
        level = setup.invalidation_level
        if not d.is_sweep(bar, level):
            return False
        if self.params.min_sweep_depth <= 0:
            return True
        rng = setup.pivot_bar.range or 1e-12
        depth = abs(level - d.wick(bar)) / rng
        return depth >= self.params.min_sweep_depth

    def _volume_ok(self, bar: Bar) -> bool:
        """Rule 4's 'good volume'. Inert when the feed carries none."""
        if self.params.volume_mult <= 0 or not self._volumes:
            return True
        average = sum(self._volumes) / len(self._volumes)
        if average <= 0:
            return True          # no volume data: cannot judge, do not block
        return bar.volume >= average * self.params.volume_mult

    def _fire(self, setup: Setup, bar: Bar) -> Signal:
        setup.transition(SetupState.TRIGGERED, bar.ts)
        self._setup = None
        return Signal(symbol=self.symbol, setup=setup,
                      trigger_bar=bar, signal_bar=bar)

    def _close(self, setup: Setup, reason: Invalidation, bar: Bar) -> None:
        self.closed.append(SetupClosed(self.symbol, setup, reason, bar))
        self._setup = None
        return None

    # ------------------------------------------------------------- session

    def _handle_session_boundary(self, bar: Bar) -> None:
        crossed = (self._last_session is not None
                   and bar.session != self._last_session)
        if crossed and not self.params.allow_overnight_carry and self._setup is not None:
            self.closed.append(
                SetupClosed(self.symbol, self._setup, Invalidation.SESSION_END, bar))
            self._setup = None
        self._last_session = bar.session
