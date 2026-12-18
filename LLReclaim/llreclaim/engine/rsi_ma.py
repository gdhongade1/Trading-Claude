"""RSI pullback inside a daily moving-average trend.

    1. The DAILY 50/100/200 moving averages are stacked bullishly
       (MA50 > MA100 > MA200), as of the last COMPLETED day.
    2. Intraday, price pulls back to within a tolerance of the daily MA50,
       while still holding above the MA200.
    3. RSI on the execution timeframe dips into the weak zone...
    4. ...and then closes back above it, without being overbought already.
    5. Long on the next bar's open. Stop under the pullback's low.

The short side is the exact mirror and comes free through `Direction`.

Three design notes, each of which is a way this strategy could have been got
quietly wrong:

**The MA values are daily, and read with a one-session lag.** A 200 DMA
recomputed from today's forming bar would let a decision at 10:00 consult the
close that has not happened yet. `build_daily_ma_map` shifts the series by one
session, so this engine physically cannot see it — the guard is structural, not
a comment asking the reader to be careful.

**The regime test reads only the moving averages, never a close.** Whether the
stack is ordered is a property of finished daily bars. Where the live price sits
relative to that stack is a separate question, asked with the current intraday
bar, where it is legitimate. Mixing the two is how a "daily" filter ends up
peeking at the session it is supposed to be trading.

**The stop is the pullback's own extreme, not a fixed percentage.** The engine
tracks the lowest low of the leg and hands that bar to `Setup` as its
`pivot_bar`, so `Setup.invalidation_level` is the swing low with no
special-casing. On a 15m chart that distance is frequently wider than the 2%
`risk.max_risk_pct` cap, and the runner will refuse those signals as
RISK_TOO_WIDE rather than silently resizing them — which is why `stop_mode: atr`
exists as the tighter alternative. Read the "signals not taken" line of the
report before reading the expectancy.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, time

from ..bars import Bar, parse_tod
from ..indicators.trend import FLAT, build_daily_ma_map, ma_stack_verdict
from ..indicators.momentum import Rsi
from ..indicators.volatility import Atr
from ..logging_setup import get_logger
from .direction import Direction, LongDirection
from .states import Invalidation, SetupClosed, SetupState, Setup, Signal

log = get_logger("rsi_ma")


class DailyMaStack:
    """This symbol's daily MA values, per session, as of the previous close.

    A session that is absent — during the 200-day warmup, or across a gap in
    the data — yields None and a FLAT verdict, which permits neither direction.
    That is the safe default: the alternative, treating "unknown" as "trend
    intact", would arm setups on exactly the symbols whose history is too
    short to judge.
    """

    def __init__(self, ma_by_session: dict[date, tuple[float, ...]],
                 periods: Sequence[int]) -> None:
        self._map = ma_by_session
        self.periods = tuple(periods)

    @classmethod
    def build(cls, daily_bars: list[Bar],
              periods: Sequence[int] = (50, 100, 200)) -> DailyMaStack:
        return cls(build_daily_ma_map(daily_bars, periods), periods)

    def __len__(self) -> int:
        return len(self._map)

    def values(self, session: date) -> tuple[float, ...] | None:
        return self._map.get(session)

    def verdict(self, session: date) -> int:
        return ma_stack_verdict(self._map.get(session))

    def ma(self, session: date, period: int) -> float | None:
        """One named MA — e.g. ma(session, 50) for the pullback reference.

        Raises on a period that is not in the stack rather than returning
        None: `pullback_ma: 55` against periods [50, 100, 200] is a config
        mistake, and silently treating it as "no level nearby" would report a
        strategy that never traded as though it had been tested.
        """
        try:
            i = self.periods.index(period)
        except ValueError:
            raise ValueError(
                f"pullback_ma {period} is not one of the configured "
                f"ma_stack periods {list(self.periods)}"
            ) from None
        values = self._map.get(session)
        return values[i] if values else None

    def slowest(self, session: date) -> float | None:
        values = self._map.get(session)
        return values[-1] if values else None


@dataclass(frozen=True)
class RsiMaParams:
    # --- RSI timing ------------------------------------------------------
    rsi_period: int = 14
    # The pullback must take RSI at least this low (for a long) before a
    # recovery counts. Without it, any bar near the MA with RSI drifting
    # sideways would qualify and the "pullback" would be decoration.
    rsi_dip_level: float = 40.0
    # ...and then RSI must close back above this. Held separate from the dip
    # level so the pair can be widened into a real round trip (dip below 35,
    # recover above 45) instead of flickering across one line.
    rsi_trigger_level: float = 40.0
    # Refuse an entry that is already extended: the move has been made.
    rsi_max_at_entry: float = 70.0

    # --- Where the pullback has to reach --------------------------------
    pullback_ma: int = 50
    pullback_tolerance_pct: float = 1.0
    # Require the trigger bar to close back above the pullback MA, not merely
    # to have recovered on RSI.
    require_close_above_ma: bool = True
    # false = the control group: RSI alone, no regime gate. If the stack adds
    # nothing over this, it is not earning its place.
    require_ma_stack: bool = True

    # --- Timing and risk -------------------------------------------------
    max_wait_bars: int = 12
    stop_mode: str = "swing_low"       # swing_low | atr
    atr_period: int = 14
    atr_stop_mult: float = 1.5
    allow_overnight_carry: bool = False
    session_last_bar: time = time(15, 15)

    @classmethod
    def from_config(cls, cfg) -> RsiMaParams:
        stop_mode = str(cfg.get("rsi_ma.stop_mode", "swing_low"))
        if stop_mode not in ("swing_low", "atr"):
            # A typo here would otherwise fall through to a plausible-looking
            # report for a stop nobody chose.
            raise ValueError(
                f"Unknown rsi_ma.stop_mode '{stop_mode}'. "
                f"Expected 'swing_low' or 'atr'."
            )
        return cls(
            rsi_period=int(cfg.get("rsi_ma.rsi_period", 14)),
            rsi_dip_level=float(cfg.get("rsi_ma.rsi_dip_level", 40.0)),
            rsi_trigger_level=float(cfg.get("rsi_ma.rsi_trigger_level", 40.0)),
            rsi_max_at_entry=float(cfg.get("rsi_ma.rsi_max_at_entry", 70.0)),
            pullback_ma=int(cfg.get("rsi_ma.pullback_ma", 50)),
            pullback_tolerance_pct=float(
                cfg.get("rsi_ma.pullback_tolerance_pct", 1.0)),
            require_close_above_ma=bool(
                cfg.get("rsi_ma.require_close_above_ma", True)),
            require_ma_stack=bool(cfg.get("rsi_ma.require_ma_stack", True)),
            max_wait_bars=int(cfg.get("rsi_ma.max_wait_bars", 12)),
            stop_mode=stop_mode,
            atr_period=int(cfg.get("rsi_ma.atr_period", 14)),
            atr_stop_mult=float(cfg.get("rsi_ma.atr_stop_mult", 1.5)),
            allow_overnight_carry=bool(
                cfg.get("strategy.allow_overnight_carry", False)),
            session_last_bar=parse_tod(str(cfg.get("session.last_bar_open", "15:15"))),
        )


class RsiMaEngine:
    """One instance per symbol. One pullback tracked at a time."""

    def __init__(self, symbol: str, ma_stack: DailyMaStack,
                 params: RsiMaParams | None = None,
                 direction: Direction | None = None) -> None:
        self.symbol = symbol
        self.ma = ma_stack
        self.params = params or RsiMaParams()
        self.direction = direction or LongDirection()
        self._rsi = Rsi(self.params.rsi_period)
        self._atr = Atr(self.params.atr_period)
        self._setup: Setup | None = None
        self._dipped = False
        self._last_session: date | None = None
        self.closed: list[SetupClosed] = []
        self.pullbacks_found = 0

    # ------------------------------------------------------------------ api

    @property
    def setup(self) -> Setup | None:
        return self._setup

    @property
    def state(self) -> SetupState:
        return self._setup.state if self._setup else SetupState.SEARCHING

    def on_bar(self, bar: Bar) -> Signal | None:
        self._handle_session_boundary(bar)

        # Both indicators advance on the bar that has just CLOSED, before any
        # decision is taken, so the trigger reads this bar's own RSI. That is
        # information that exists; the fill still happens on the next bar.
        rsi = self._rsi.update(bar)
        self._atr.update(bar)

        if rsi is None:
            return None            # still in RSI warmup

        permitted = self._regime_permits(bar.session)

        if self._setup is not None:
            signal = self._advance(bar, rsi, permitted)
            if signal is not None or self._setup is None:
                return signal

        if self._setup is None and permitted and self._can_arm(bar) \
                and self._reached_ma(bar):
            self._arm(bar, rsi)

        return None

    def _can_arm(self, bar: Bar) -> bool:
        """Refuse to arm a setup that has no bar left to trigger on.

        With carry off, a pullback marked on the 15:15 bar is dead on arrival:
        the trigger needs a LATER bar, and the session has none. Arming anyway
        would inflate `pullbacks_found` with setups that never had a chance,
        making the report's pullback-to-signal ratio read as a strategy that
        misses rather than one that was never given the chance.
        """
        if self.params.allow_overnight_carry:
            return True
        return bar.tod < self.params.session_last_bar

    # -------------------------------------------------------------- regime

    def _regime_permits(self, session: date) -> bool:
        """Is the daily stack ordered the way this direction needs?"""
        if not self.params.require_ma_stack:
            # Control group. Still requires the MAs to EXIST, so the universe
            # and warmup stay identical to the gated run and the comparison is
            # like-for-like rather than one over a wider sample.
            return self.ma.values(session) is not None

        # UP is +1 and DOWN is -1 in trend.py, matching Direction.sign, so one
        # comparison covers both sides. FLAT is 0 and matches neither, which is
        # what makes a tangled stack permit nothing rather than permit a short.
        verdict = self.ma.verdict(session)
        return verdict != FLAT and verdict == self.direction.sign

    def _reached_ma(self, bar: Bar) -> bool:
        """Has price come back to the pullback MA, within tolerance?"""
        d = self.params
        ma = self.ma.ma(bar.session, d.pullback_ma)
        if ma is None or ma <= 0:
            return False

        sign = self.direction.sign
        # Long: the band sits ABOVE the MA, so a dip to within tolerance
        # counts. Short: below it. One expression, no branch.
        band = ma * (1.0 + sign * d.pullback_tolerance_pct / 100.0)
        # `wick` is the low for a long and the high for a short: the extreme
        # that reaches back toward the average.
        return (self.direction.wick(bar) - band) * sign <= 0

    def _structure_broken(self, bar: Bar) -> bool:
        """A close beyond the SLOWEST MA ends the trend this setup assumed."""
        slowest = self.ma.slowest(bar.session)
        if slowest is None:
            return True
        return self.direction.breaches_invalidation(bar.close, slowest)

    # ----------------------------------------------------------- RSI sides

    def _mirror(self, level: float) -> float:
        """An RSI threshold as this direction reads it.

        RSI is symmetric about 50, so a short's "overbought" counterpart of a
        long's 40 is 60. Mirroring here rather than in `Direction` keeps the
        shared direction objects free of anything RSI-specific.
        """
        return level if self.direction.sign > 0 else 100.0 - level

    def _is_weak(self, rsi: float, level: float) -> bool:
        """Has RSI reached the exhausted side of `level` for this direction?"""
        lvl = self._mirror(level)
        return rsi <= lvl if self.direction.sign > 0 else rsi >= lvl

    def _has_recovered(self, rsi: float, level: float) -> bool:
        lvl = self._mirror(level)
        return rsi > lvl if self.direction.sign > 0 else rsi < lvl

    def _within_entry_cap(self, rsi: float) -> bool:
        cap = self._mirror(self.params.rsi_max_at_entry)
        return rsi < cap if self.direction.sign > 0 else rsi > cap

    # -------------------------------------------------------------- arming

    def _arm(self, bar: Bar, rsi: float) -> None:
        self.pullbacks_found += 1
        self._setup = Setup(
            symbol=self.symbol,
            pivot_bar=bar,              # the pullback extreme, so far
            direction=self.direction,
            state=SetupState.PIVOT_MARKED,
            marked_at=bar.ts,
            history=[(bar.ts, SetupState.PIVOT_MARKED)],
        )
        # A pullback that is ALREADY weak on arrival has done step 3 on the
        # very bar that reached the average.
        self._dipped = self._is_weak(rsi, self.params.rsi_dip_level)

    # ----------------------------------------------------------- advancing

    def _advance(self, bar: Bar, rsi: float, permitted: bool) -> Signal | None:
        setup = self._setup
        if setup is None or bar.ts <= setup.pivot_bar.ts:
            return None

        setup.bars_in_state += 1

        if not permitted:
            return self._close(setup, Invalidation.CLOSE_BEYOND_INVALIDATION, bar)
        if self._structure_broken(bar):
            return self._close(setup, Invalidation.CLOSE_BEYOND_INVALIDATION, bar)
        if setup.bars_in_state > self.params.max_wait_bars:
            return self._close(setup, Invalidation.EXPIRED, bar)

        # The stop belongs under the deepest point of the pullback, so the
        # reference bar follows the leg down. `is_sweep` against the current
        # extreme reads "bar.low < pivot.low" for a long and the mirror for a
        # short, so this needs no branch on direction.
        if self.direction.is_sweep(bar, self.direction.wick(setup.pivot_bar)):
            setup.pivot_bar = bar

        if self._is_weak(rsi, self.params.rsi_dip_level):
            self._dipped = True

        if self._dipped and self._triggered(bar, rsi):
            setup.transition(SetupState.TRIGGERED, bar.ts)
            if self.params.stop_mode == "atr" and self._atr.value:
                # Measured from this bar's close, which is the best estimate of
                # the fill available before the next bar opens.
                setup.stop_override = (
                    bar.close - self.direction.sign
                    * self.params.atr_stop_mult * self._atr.value)
            self._setup, self._dipped = None, False
            return Signal(symbol=self.symbol, setup=setup,
                          trigger_bar=bar, signal_bar=bar)

        if (not self.params.allow_overnight_carry
                and bar.tod >= self.params.session_last_bar):
            return self._close(setup, Invalidation.SESSION_END, bar)
        return None

    def _triggered(self, bar: Bar, rsi: float) -> bool:
        p = self.params
        if not self._has_recovered(rsi, p.rsi_trigger_level):
            return False
        if not self._within_entry_cap(rsi):
            return False
        if p.require_close_above_ma:
            ma = self.ma.ma(bar.session, p.pullback_ma)
            if ma is None or self.direction.breaches_invalidation(bar.close, ma):
                return False
        return True

    def _close(self, setup: Setup, reason: Invalidation, bar: Bar) -> None:
        self.closed.append(SetupClosed(self.symbol, setup, reason, bar))
        self._setup, self._dipped = None, False
        return None

    # ------------------------------------------------------------- session

    def _handle_session_boundary(self, bar: Bar) -> None:
        crossed = (self._last_session is not None
                   and bar.session != self._last_session)
        if crossed and not self.params.allow_overnight_carry and self._setup is not None:
            self.closed.append(
                SetupClosed(self.symbol, self._setup, Invalidation.SESSION_END, bar))
            self._setup, self._dipped = None, False
        self._last_session = bar.session
