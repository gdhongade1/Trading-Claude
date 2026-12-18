"""Two expanding marubozu: momentum ignition, bought on the second close.

    1. Two consecutive candles of the SAME colour.
    2. Both are near-marubozu — nearly all body, almost no wick, so one side
       won the whole period twice running.
    3. The second body is at least `min_expansion` times the first: the move
       is accelerating, not merely continuing.
    4. Long on the second candle's close (filled at the next bar's open).
    5. Stop at the FIRST candle's close.

This is the two-candle reduction of a three-candle idea (bodies 1x / 2x / 3x)
that proved to have no instances at all — three consecutive marubozu is a ~0.1%
event on 3m gold, and adding same-colour and monotonic expansion drove it to
zero across every timeframe gold has. Dropping to two candles is what makes it
measurable.

Three things worth knowing about this setup specifically:

**It is stateless.** Every other engine here runs a state machine across many
bars; this pattern is entirely contained in two adjacent candles, so there is
nothing to arm, expire or carry overnight. The absence of a state machine is
the design, not an omission.

**The stop is a CLOSE, not a wick.** Step 5 puts it at the first candle's
close, which `Setup`'s pivot-bar geometry cannot express — that derives the
stop from a bar's high or low. This is what `Setup.stop_override` exists for.
The risk is therefore roughly the second candle's body, which is a much tighter
geometry than the three-candle version's (~5 body-units of risk for a 6-unit
move, against ~1 for 3 here).

**A volume floor is not optional on commodity data.** GC=F daily carries 126
zero-wick bars and SI=F 496, many with a handful of contracts traded: a
"perfect marubozu" printed on two contracts is an absence of trading, not
conviction. Applying the floor drops GC=F daily instances from 27 to 3.
Without it, a marubozu filter preferentially selects the emptiest bars in the
series.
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

log = get_logger("expansion")


@dataclass(frozen=True)
class ExpansionParams:
    # "Almost marubozu": body / total range. 1.0 is perfect.
    min_body_ratio: float = 0.85
    # body2 >= min_expansion * body1. The original sketch said "twice".
    min_expansion: float = 2.0
    # Reject a second candle so much larger it is a different event (a news
    # spike rather than an acceleration). 0 = no cap.
    max_expansion: float = 0.0
    # Both candles must trade at least this fraction of the rolling median
    # volume. 0 = off, which on commodity data means selecting dead bars.
    min_volume_ratio: float = 0.20
    volume_window: int = 200
    # Both candles in one session. Irrelevant for a 23-hour futures market,
    # and the default reflects that; set true for cash equities.
    require_same_session: bool = False
    # No new entries at or after this bar, when carry is off.
    allow_overnight_carry: bool = True
    session_last_bar: time = time(15, 15)

    @classmethod
    def from_config(cls, cfg) -> ExpansionParams:
        return cls(
            min_body_ratio=float(cfg.get("expansion.min_body_ratio", 0.85)),
            min_expansion=float(cfg.get("expansion.min_expansion", 2.0)),
            max_expansion=float(cfg.get("expansion.max_expansion", 0.0) or 0.0),
            min_volume_ratio=float(cfg.get("expansion.min_volume_ratio", 0.20)),
            volume_window=int(cfg.get("expansion.volume_window", 200)),
            require_same_session=bool(
                cfg.get("expansion.require_same_session", False)),
            allow_overnight_carry=bool(
                cfg.get("strategy.allow_overnight_carry", True)),
            session_last_bar=parse_tod(str(cfg.get("session.last_bar_open", "15:15"))),
        )


def body(bar: Bar) -> float:
    return abs(bar.close - bar.open)


def body_ratio(bar: Bar) -> float:
    return body(bar) / bar.range if bar.range > 0 else 0.0


class ExpansionEngine:
    """One instance per symbol. Stateless beyond the previous bar."""

    def __init__(self, symbol: str, params: ExpansionParams | None = None,
                 direction: Direction | None = None) -> None:
        self.symbol = symbol
        self.params = params or ExpansionParams()
        self.direction = direction or LongDirection()
        self._prev: Bar | None = None
        self._vols: deque[float] = deque(maxlen=max(10, self.params.volume_window))
        # Diagnostics: how far down the filter chain candidates get.
        self.pairs_same_colour = 0
        self.pairs_marubozu = 0
        self.pairs_expanded = 0
        self.rejected_volume = 0

    # ------------------------------------------------------------------ api

    @property
    def state(self) -> SetupState:
        return SetupState.SEARCHING          # nothing is ever carried

    def on_bar(self, bar: Bar) -> Signal | None:
        prev, self._prev = self._prev, bar
        signal = self._check(prev, bar) if prev is not None else None
        # The volume window advances AFTER the test, so the median a bar is
        # judged against never includes the bar itself.
        if bar.volume > 0:
            self._vols.append(bar.volume)
        return signal

    # -------------------------------------------------------------- matching

    def _check(self, first: Bar, second: Bar) -> Signal | None:
        p = self.params
        d = self.direction

        if p.require_same_session and first.session != second.session:
            return None
        if not p.allow_overnight_carry and second.tod >= p.session_last_bar:
            return None

        # 1. Same colour, and the colour this direction trades.
        wants_green = d.sign > 0
        for bar in (first, second):
            if (bar.is_green if wants_green else bar.is_red) is False:
                return None
        self.pairs_same_colour += 1

        # 2. Both almost marubozu.
        if body_ratio(first) < p.min_body_ratio:
            return None
        if body_ratio(second) < p.min_body_ratio:
            return None
        self.pairs_marubozu += 1

        # 3. The second body expands on the first.
        b1, b2 = body(first), body(second)
        if b1 <= 0 or b2 < p.min_expansion * b1:
            return None
        if p.max_expansion and b2 > p.max_expansion * b1:
            return None
        self.pairs_expanded += 1

        # 4. Both candles actually traded.
        if not self._has_volume(first, second):
            self.rejected_volume += 1
            return None

        # 5. Stop at the FIRST candle's close. For a long that sits below the
        #    entry (the second candle closed higher still); mirrored for a
        #    short. A pair that fails this is malformed data, not a setup.
        stop = first.close
        if (second.close - stop) * d.sign <= 0:
            return None

        setup = Setup(
            symbol=self.symbol,
            pivot_bar=first,
            direction=d,
            state=SetupState.TRIGGERED,
            marked_at=first.ts,
            stop_override=stop,
            history=[(first.ts, SetupState.PIVOT_MARKED),
                     (second.ts, SetupState.TRIGGERED)],
        )
        return Signal(symbol=self.symbol, setup=setup,
                      trigger_bar=second, signal_bar=second)

    def _has_volume(self, *bars: Bar) -> bool:
        """Both candles traded a credible share of the recent median.

        Returns True when volume is unavailable for the instrument (spot FX
        reports none), so the filter cannot silently reject an entire market
        for lacking a field it never had.
        """
        p = self.params
        if p.min_volume_ratio <= 0 or len(self._vols) < 10:
            return True
        median = statistics.median(self._vols)
        if median <= 0:
            return True
        return all(b.volume >= p.min_volume_ratio * median for b in bars)
