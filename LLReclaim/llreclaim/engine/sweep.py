"""The liquidity sweep, on its own.

Across four unrelated setups the same ordering kept appearing on forex 60m:

    fakey (sweep REQUIRED)        PF 0.76-0.83
    LL reclaim (sweep optional)      0.69-0.73
    Marubozu retracement (none)      0.60-0.67
    inside-bar breakout (none)       0.58-0.61

The more a pattern demanded a sweep, the better it did. That is a hypothesis,
not a finding, and it has an obvious test: strip everything else away and
measure the sweep alone.

So this engine is deliberately minimal. One confirmed pivot low is a pool of
resting stops. A bar that wicks through it and closes back above has swept
it. That is the entire setup — no reclaim of a high, no W, no retest, no
second leg. Stop below the sweep's own extreme, target 1:2.

If this performs as well as the fakey, the structure in those setups is
decoration and the sweep is the edge. If it performs worse, the structure is
doing real work. Either answer is worth more than a fifth pattern.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import time

from ..bars import Bar, parse_tod
from ..indicators.pivots import PivotDetector
from ..indicators.trend import ITrendFilter, NoTrendFilter
from ..indicators.volatility import Atr
from ..logging_setup import get_logger
from .direction import Direction, LongDirection
from .states import SetupState, Setup, Signal

log = get_logger("sweep")


@dataclass(frozen=True)
class SweepParams:
    pivot_strength: int = 3
    # Depth of the wick beyond the level, in ATR. A floor filters ticks that
    # merely graze it; a ceiling excludes a genuine breakdown that happens to
    # close back inside.
    min_sweep_depth_atr: float = 0.0
    max_sweep_depth_atr: float = 3.0
    atr_period: int = 14
    # The pool has to still be relevant. A pivot from 200 bars ago is not
    # where today's stops are sitting.
    max_pool_age_bars: int = 50
    # Require the sweeping bar to close back inside. Switching this off is
    # the control: it turns the setup into "price traded below a pivot",
    # which should be worthless if the sweep is what matters.
    require_close_back_inside: bool = True
    allow_overnight_carry: bool = False
    session_last_bar: time = time(15, 15)

    @classmethod
    def from_config(cls, cfg) -> SweepParams:
        return cls(
            pivot_strength=int(cfg.get("sweep.pivot_strength", 3)),
            min_sweep_depth_atr=float(cfg.get("sweep.min_sweep_depth_atr", 0.0)),
            max_sweep_depth_atr=float(cfg.get("sweep.max_sweep_depth_atr", 3.0)),
            atr_period=int(cfg.get("sweep.atr_period", 14)),
            max_pool_age_bars=int(cfg.get("sweep.max_pool_age_bars", 50)),
            require_close_back_inside=bool(
                cfg.get("sweep.require_close_back_inside", True)),
            allow_overnight_carry=bool(
                cfg.get("strategy.allow_overnight_carry", False)),
            session_last_bar=parse_tod(str(cfg.get("session.last_bar_open", "15:15"))),
        )


class SweepEngine:
    """Signals when a recent pivot's liquidity is taken and price recovers."""

    def __init__(self, symbol: str, params: SweepParams | None = None,
                 trend: ITrendFilter | None = None,
                 direction: Direction | None = None) -> None:
        self.symbol = symbol
        self.params = params or SweepParams()
        self.trend = trend or NoTrendFilter()
        self.direction = direction or LongDirection()
        self._pivots = PivotDetector(self.params.pivot_strength)
        self._atr = Atr(self.params.atr_period)
        self._pool: Bar | None = None        # the pivot bar whose level is the pool
        self._pool_age = 0
        self._last_session = None
        self.pools_seen = 0
        self.sweeps_seen = 0
        self.rejected_too_deep = 0
        self.rejected_too_shallow = 0

    @property
    def state(self) -> SetupState:
        return SetupState.PIVOT_MARKED if self._pool else SetupState.SEARCHING

    @property
    def pool_level(self) -> float | None:
        if self._pool is None:
            return None
        return self.direction.invalidation_level(self._pool)

    def on_bar(self, bar: Bar) -> Signal | None:
        self._expire_pool(bar)
        self.trend.update(bar)

        signal = self._check_sweep(bar)

        # A newly confirmed pivot becomes the pool AFTER this bar is judged,
        # so a pivot cannot be swept by a bar that helped confirm it.
        for p in self._pivots.update(bar):
            if p.kind is self.direction.pivot_kind:
                self._pool = p.bar
                self._pool_age = 0
                self.pools_seen += 1

        self._atr.update(bar)
        return signal

    # -------------------------------------------------------------- internals

    def _expire_pool(self, bar: Bar) -> None:
        crossed = (self._last_session is not None
                   and bar.session != self._last_session)
        self._last_session = bar.session
        if self._pool is None:
            return
        if crossed and not self.params.allow_overnight_carry:
            self._pool = None
            return
        self._pool_age += 1
        if self._pool_age > self.params.max_pool_age_bars:
            self._pool = None

    def _check_sweep(self, bar: Bar) -> Signal | None:
        p = self.params
        d = self.direction
        level = self.pool_level
        if level is None or self._pool is None or bar.ts <= self._pool.ts:
            return None
        if not d.trend_permits(self.trend):
            return None
        if not p.allow_overnight_carry and bar.tod >= p.session_last_bar:
            return None

        if not d.is_sweep(bar, level):
            return None

        # Closing back inside is what distinguishes a sweep from a breakdown.
        if p.require_close_back_inside and d.breaches_invalidation(bar.close, level):
            self._pool = None
            return None

        depth = abs(level - d.wick(bar))
        atr = self._atr.value
        if atr and atr > 0:
            if depth < p.min_sweep_depth_atr * atr:
                self.rejected_too_shallow += 1
                return None
            if depth > p.max_sweep_depth_atr * atr:
                self.rejected_too_deep += 1
                self._pool = None
                return None

        self.sweeps_seen += 1
        setup = Setup(
            symbol=self.symbol,
            pivot_bar=self._pool,
            direction=d,
            state=SetupState.TRIGGERED,
            marked_at=bar.ts,
            swept=True,
            sweep_extreme=d.wick(bar),
            history=[(bar.ts, SetupState.TRIGGERED)],
        )
        self._pool = None          # one trade per pool
        return Signal(symbol=self.symbol, setup=setup,
                      trigger_bar=bar, signal_bar=bar)
