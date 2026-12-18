"""Volume breakout: a green candle trading more than anything in 20 bars.

    1. The candle closes green.
    2. Its volume exceeds the volume of every one of the last 20 bars.
    3. Long at the next bar's open.
    4. Stop at the signal candle's LOW, target 1:2.

The short side is the mirror — a red candle on exceptional volume — and comes
free through `Direction`.

Unlike every other setup here this one needs no geometry: there is no pivot to
confirm, no box to break, no retest to wait for. The signal candle's own low is
the stop, which `Setup` already models (`invalidation_level` is the pivot bar's
low for a long), so the engine stays a single-bar test.

**"Greater than the last 20" is read as 20 BARS, not 20 sessions.** On a 1h
NSE chart a session is 7 bars, so 20 bars is about three days. Comparing an
hourly volume against daily volumes would not typecheck — an hourly bar trades
roughly a seventh of a day — so the bar reading is the only coherent one. The
20-session version is `volume_breakout.lookback: 140` and is a knob rather than
a rewrite.

**`max` versus `mean` is the parameter that decides what this strategy is.**
Against the maximum of the last 20 bars the condition fires on 6.8% of green
candles; against their mean it fires on 39.9%, which is barely a filter at all.
Both are available and the backtest ranks them, but they are not variants of
one idea — one is a rare-event breakout and the other is "volume is slightly
above normal".

One timing property worth stating plainly: the lookback window **excludes the
signal bar itself**. Comparing a bar's volume against a window containing that
volume would make the test `v > max(..., v)`, which is never true.
"""

from __future__ import annotations

import statistics
from collections import deque
from dataclasses import dataclass
from datetime import time

from ..bars import Bar, parse_tod
from ..logging_setup import get_logger
from .direction import Direction, LongDirection
from .states import SetupState, Setup, Signal

log = get_logger("volbreak")


# What the signal bar's volume is measured against. The `bar_*` references
# compare one candle to recent candles; the `day_*` references compare one
# candle to whole TRADING DAYS, which is a far higher bar and the reading of
# "more than the volume of the last N days".
#
# Measured on 60m green candles before 11:00 (112 symbols, 3 years):
#
#   day_sum   > the 20 daily totals ADDED TOGETHER     0.033% of green candles
#   day_max   > the busiest single day of the last 20  0.421%
#   day_mean  > the average day of the last 20         1.968%
#   bar_sum   > the last 20 candles added together     0.479%
#
# day_sum is the literal reading and is close to impossible: one candle would
# have to out-trade twenty whole days combined, a ~140x outlier. It is kept
# selectable so that claim can be re-checked rather than taken on trust.
REFERENCES = ("bar_max", "bar_mean", "bar_sum",
              "day_max", "day_mean", "day_sum")


@dataclass(frozen=True)
class VolumeBreakoutParams:
    # What to beat. See REFERENCES above.
    reference: str = "bar_max"
    # Candles of history, for the bar_* references. 20 bars ~ 3 sessions on
    # a 1h NSE chart.
    lookback: int = 20
    # COMPLETED trading days of history, for the day_* references.
    lookback_days: int = 20
    # Extra multiple on top, e.g. 1.5 means "50% above the reference figure".
    min_ratio: float = 1.0
    # Only candles opening strictly before this time may signal. None = any.
    # The early session is where volume events concentrate and where a trade
    # still has most of the day to work.
    entry_before: time | None = None
    # Optional body filter: 0 disables it, so a green candle is any close
    # above its open, exactly as specified.
    min_body_ratio: float = 0.0
    # Reject a signal bar whose own low is so far below the close that the
    # stop is uselessly wide. 0 = off; the runner's risk gates also apply.
    max_risk_pct: float = 0.0
    allow_overnight_carry: bool = False
    session_last_bar: time = time(15, 15)

    @classmethod
    def from_config(cls, cfg) -> VolumeBreakoutParams:
        ref = str(cfg.get("volume_breakout.reference", "bar_max"))
        # Accept the pre-`reference` spelling so older commands keep working.
        ref = {"max": "bar_max", "mean": "bar_mean"}.get(ref, ref)
        if ref not in REFERENCES:
            raise ValueError(
                f"Unknown volume_breakout.reference '{ref}'. "
                f"Expected one of: {', '.join(REFERENCES)}.")

        raw_before = cfg.get("volume_breakout.entry_before")
        before = None
        if raw_before is not None and str(raw_before).lower() not in ("none", "null", ""):
            # Passed RAW, not str()-ified: `--set ...=11:00` arrives as the
            # integer 660 from YAML's base-60 parsing, which parse_tod knows
            # how to read but "660" does not.
            before = parse_tod(raw_before)

        return cls(
            reference=ref,
            lookback=int(cfg.get("volume_breakout.lookback", 20)),
            lookback_days=int(cfg.get("volume_breakout.lookback_days", 20)),
            min_ratio=float(cfg.get("volume_breakout.min_ratio", 1.0)),
            entry_before=before,
            min_body_ratio=float(cfg.get("volume_breakout.min_body_ratio", 0.0)),
            max_risk_pct=float(cfg.get("volume_breakout.max_risk_pct", 0.0) or 0.0),
            allow_overnight_carry=bool(
                cfg.get("strategy.allow_overnight_carry", False)),
            session_last_bar=parse_tod(str(cfg.get("session.last_bar_open", "15:15"))),
        )

    @property
    def uses_days(self) -> bool:
        return self.reference.startswith("day_")


class VolumeBreakoutEngine:
    """One instance per symbol. Stateless beyond the volume window."""

    def __init__(self, symbol: str, params: VolumeBreakoutParams | None = None,
                 direction: Direction | None = None) -> None:
        self.symbol = symbol
        self.params = params or VolumeBreakoutParams()
        self.direction = direction or LongDirection()
        self._vols: deque[float] = deque(maxlen=max(1, self.params.lookback))
        # Completed sessions' total volume, oldest first.
        self._days: deque[float] = deque(maxlen=max(1, self.params.lookback_days))
        self._cur_session = None
        self._cur_session_vol = 0.0
        # Diagnostics: how far candidates get down the filter chain.
        self.right_colour = 0
        self.volume_passed = 0
        self.rejected_wide = 0

    @property
    def state(self) -> SetupState:
        return SetupState.SEARCHING          # nothing is ever carried

    def on_bar(self, bar: Bar) -> Signal | None:
        self._roll_session(bar)
        signal = self._check(bar)
        # Both windows advance AFTER the test, so a bar is never compared
        # against a window that already contains it — and today's own
        # part-formed volume never enters the daily history.
        if bar.volume > 0:
            self._vols.append(bar.volume)
        self._cur_session_vol += max(bar.volume, 0.0)
        return signal

    def _roll_session(self, bar: Bar) -> None:
        """Close off the previous session's volume when the date changes.

        The completed total is pushed only once the session is over, so a
        signal at 09:15 is measured against whole days that had all finished
        before today opened. Accumulating today into the window as it formed
        would let a bar be compared with volume that included itself.
        """
        if self._cur_session is None:
            self._cur_session = bar.session
            return
        if bar.session != self._cur_session:
            if self._cur_session_vol > 0:
                self._days.append(self._cur_session_vol)
            self._cur_session = bar.session
            self._cur_session_vol = 0.0

    # -------------------------------------------------------------- matching

    def _check(self, bar: Bar) -> Signal | None:
        p = self.params
        d = self.direction

        if p.uses_days:
            if len(self._days) < p.lookback_days:
                return None                  # not enough completed sessions
        elif len(self._vols) < p.lookback:
            return None                      # window not yet full

        if p.entry_before is not None and bar.tod >= p.entry_before:
            return None
        if not p.allow_overnight_carry and bar.tod >= p.session_last_bar:
            return None                      # no time left to work

        # 1. The candle points the way the trade does.
        if (bar.is_green if d.sign > 0 else bar.is_red) is False:
            return None
        if p.min_body_ratio > 0:
            if bar.range <= 0 or abs(bar.close - bar.open) / bar.range < p.min_body_ratio:
                return None
        self.right_colour += 1

        # 2. Exceptional volume. Volume is unsigned, so this test is identical
        #    for both directions.
        if not self._volume_exceptional(bar):
            return None
        self.volume_passed += 1

        # 3. The stop is the candle's own low (high for a short), which is
        #    what Setup derives by default — no override needed.
        stop = d.invalidation_level(bar)
        if (bar.close - stop) * d.sign <= 0:
            return None                      # zero-range bar
        if p.max_risk_pct:
            risk_pct = abs(bar.close - stop) / bar.close * 100.0
            if risk_pct > p.max_risk_pct:
                self.rejected_wide += 1
                return None

        setup = Setup(
            symbol=self.symbol,
            pivot_bar=bar,
            direction=d,
            state=SetupState.TRIGGERED,
            marked_at=bar.ts,
            history=[(bar.ts, SetupState.TRIGGERED)],
        )
        return Signal(symbol=self.symbol, setup=setup,
                      trigger_bar=bar, signal_bar=bar)

    def _volume_exceptional(self, bar: Bar) -> bool:
        """Does this bar out-trade its reference?

        False when the instrument reports no volume at all, rather than True:
        a volume strategy on a series without volume is not a strategy, and
        silently taking every signal would be the worst possible answer.
        """
        if bar.volume <= 0:
            return False
        reference = self._reference_volume()
        if reference is None or reference <= 0:
            return False
        return bar.volume > self.params.min_ratio * reference

    def _reference_volume(self) -> float | None:
        """The figure this bar's volume has to beat."""
        ref = self.params.reference
        window = self._days if ref.startswith("day_") else self._vols
        if not window:
            return None
        if ref.endswith("_max"):
            return max(window)
        if ref.endswith("_mean"):
            return statistics.mean(window)
        return sum(window)              # _sum
