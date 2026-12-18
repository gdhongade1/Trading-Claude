"""A random-entry benchmark: the control every pattern should have to beat.

Knowing a setup makes money is not the same as knowing the SETUP makes money.
A long book in a rising market profits whether or not its entry rule means
anything, and the long/short mirror only partly controls for that, because
the long screen selects falling stocks while the short screen selects rising
ones — they are not the same names at the same time.

This engine removes the pattern and keeps everything else. Same universe,
same trend screen, same stop reference (the last confirmed swing pivot), same
1:2 target, same costs. The only difference is that it enters on a RANDOM bar
instead of on the pattern.

Whatever it earns is what the universe, the screen and the risk model were
worth on their own. A pattern is only adding something if it beats this.

Deterministic for a given seed, and meant to be run across several seeds so
the comparison is against a distribution rather than one draw.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import time

from ..bars import Bar, parse_tod
from ..indicators.pivots import PivotDetector
from ..indicators.trend import ITrendFilter, NoTrendFilter
from ..logging_setup import get_logger
from .direction import Direction, LongDirection
from .states import SetupState, Setup, Signal

log = get_logger("random_entry")


@dataclass(frozen=True)
class RandomEntryParams:
    # Chance of entering on any eligible bar. Tune so the trade count lands
    # near the pattern it is being compared with; expectancy is per-trade, so
    # an exact match is not required, only a comparable sample.
    entry_probability: float = 0.02
    pivot_strength: int = 3
    max_pivot_age_bars: int = 50
    seed: int = 0
    allow_overnight_carry: bool = False
    session_last_bar: time = time(15, 15)

    @classmethod
    def from_config(cls, cfg, seed: int = 0) -> RandomEntryParams:
        return cls(
            entry_probability=float(cfg.get("random_entry.probability", 0.02)),
            pivot_strength=int(cfg.get("random_entry.pivot_strength", 3)),
            max_pivot_age_bars=int(cfg.get("random_entry.max_pivot_age_bars", 50)),
            seed=seed,
            allow_overnight_carry=bool(
                cfg.get("strategy.allow_overnight_carry", False)),
            session_last_bar=parse_tod(str(cfg.get("session.last_bar_open", "15:15"))),
        )


class RandomEntryEngine:
    """Enters at random, but risks exactly what the pattern would have risked."""

    def __init__(self, symbol: str, params: RandomEntryParams | None = None,
                 trend: ITrendFilter | None = None,
                 direction: Direction | None = None) -> None:
        self.symbol = symbol
        self.params = params or RandomEntryParams()
        self.trend = trend or NoTrendFilter()
        self.direction = direction or LongDirection()
        self._pivots = PivotDetector(self.params.pivot_strength)
        self._pivot_bar: Bar | None = None
        self._pivot_age = 0
        # Seeded per symbol so one symbol's draw cannot shift another's, and
        # the whole run reproduces exactly.
        self._rng = random.Random(f"{params.seed if params else 0}:{symbol}")

    @property
    def state(self) -> SetupState:
        return SetupState.SEARCHING

    def on_bar(self, bar: Bar) -> Signal | None:
        self.trend.update(bar)
        p = self.params
        d = self.direction

        if self._pivot_bar is not None:
            self._pivot_age += 1
            if self._pivot_age > p.max_pivot_age_bars:
                self._pivot_bar = None

        signal = None
        eligible = (
            self._pivot_bar is not None
            and d.trend_permits(self.trend)
            and (p.allow_overnight_carry or bar.tod < p.session_last_bar)
            # The stop must be on the correct side of the market right now.
            and d.breaches_trigger(bar.close, d.invalidation_level(self._pivot_bar))
        )
        if eligible and self._rng.random() < p.entry_probability:
            setup = Setup(
                symbol=self.symbol,
                pivot_bar=self._pivot_bar,
                direction=d,
                state=SetupState.TRIGGERED,
                marked_at=bar.ts,
                history=[(bar.ts, SetupState.TRIGGERED)],
            )
            self._pivot_bar = None
            signal = Signal(symbol=self.symbol, setup=setup,
                            trigger_bar=bar, signal_bar=bar)

        for piv in self._pivots.update(bar):
            if piv.kind is d.pivot_kind:
                self._pivot_bar = piv.bar
                self._pivot_age = 0

        return signal
