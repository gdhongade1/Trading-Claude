"""Inside-bar breakout, higher timeframe box traded on a lower timeframe.

    1. A higher-timeframe candle closes INSIDE its predecessor's range.
    2. Lower-timeframe candles stay within that inside bar's high and low.
    3. The first lower-timeframe close outside the box is the entry: above the
       high goes long, below the low goes short.
    4. The stop is the opposite side of the box; the target is 1:2.

Reuses `Setup` and `Signal` unchanged, because the box maps exactly onto the
roles those types already model: the inside bar plays the part of the pivot
candle, its breakout side is the trigger level and its opposite side is the
invalidation level. The runner therefore prices, sizes, stops and squares off
an inside-bar trade with the code already tested against the reversal setup.

Unlike the reversal engine this one is bidirectional at the same instant: the
box has not chosen a side, so whichever edge breaks first decides the trade.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from ..bars import IST, Bar
from ..logging_setup import get_logger
from .direction import LONG, SHORT, LongDirection, ShortDirection
from .states import SetupState, Setup, Signal

log = get_logger("inside_bar")

# Minutes per intraday interval label. Daily is handled by session instead.
_MINUTES = {"1m": 1, "5m": 5, "15m": 15, "30m": 30, "60m": 60, "1h": 60}


@dataclass(frozen=True)
class InsideBox:
    """A higher-timeframe inside bar, and when it becomes tradeable."""

    bar: Bar
    active_from: datetime

    @property
    def high(self) -> float:
        return self.bar.high

    @property
    def low(self) -> float:
        return self.bar.low

    @property
    def range_pct(self) -> float:
        mid = (self.high + self.low) / 2.0
        return (self.high - self.low) / mid * 100.0 if mid else 0.0


def is_inside(prev: Bar, cur: Bar) -> bool:
    """Strictly inside: both extremes contained.

    Strict on both sides. A bar matching its predecessor's high exactly has
    not contracted, and counting it would arm boxes on flat, untradeable
    ranges.
    """
    return cur.high < prev.high and cur.low > prev.low


def _activation(bar: Bar, htf_interval: str) -> datetime:
    """When the box opens for business: after its own bar has closed.

    The inside bar's own lower-timeframe constituents are inside it by
    construction, so watching them would be circular. Trading only starts once
    the higher-timeframe bar is complete.
    """
    minutes = _MINUTES.get(htf_interval)
    if minutes is not None:
        return bar.ts + timedelta(minutes=minutes)
    # Daily (or anything session-shaped): the next session, whenever it starts.
    midnight = datetime.combine(bar.session, datetime.min.time(), tzinfo=IST)
    return midnight + timedelta(days=1)


def build_boxes(htf_bars: list[Bar], htf_interval: str,
                min_range_pct: float = 0.0,
                max_range_pct: float = 100.0,
                require_same_session: bool | None = None) -> list[InsideBox]:
    """Every inside bar in the higher-timeframe series, in time order.

    `require_same_session` defaults to True for intraday box timeframes and
    False for daily. The reason is that an intraday "inside bar" spanning the
    overnight gap is not the pattern: on 15m the 09:15 bar would be compared
    with the previous session's 15:15 stub, and a quiet open inside a quiet
    close would register as a coil that nobody watching a chart would mark.
    Consecutive daily bars are always different sessions, so the rule has to
    be off there.
    """
    if require_same_session is None:
        require_same_session = htf_interval in _MINUTES

    boxes: list[InsideBox] = []
    for prev, cur in zip(htf_bars, htf_bars[1:], strict=False):
        if require_same_session and prev.session != cur.session:
            continue
        if not is_inside(prev, cur):
            continue
        box = InsideBox(bar=cur, active_from=_activation(cur, htf_interval))
        if min_range_pct <= box.range_pct <= max_range_pct:
            boxes.append(box)
    return boxes


@dataclass(frozen=True)
class InsideBarParams:
    # Lower-timeframe bars the box stays live before it is abandoned.
    max_wait_bars: int = 12
    # Should a WICK outside the box kill it, or only a close? Rule 2 says
    # "all candles remain inside", which is ambiguous; closes-only is the
    # looser reading and the one that survives normal noise.
    require_wicks_inside: bool = False
    # close | touch. A close outside is conservative and consistent with the
    # rest of this project. `touch` models a resting stop order at the level,
    # which is how a breakout is usually actually executed.
    breakout_trigger: str = "close"
    allow_long: bool = True
    allow_short: bool = True
    # A box must not survive the bell; a pending breakout is not carried.
    allow_overnight_carry: bool = False

    @classmethod
    def from_config(cls, cfg) -> InsideBarParams:
        return cls(
            max_wait_bars=int(cfg.get("inside_bar.max_wait_bars", 12)),
            require_wicks_inside=bool(cfg.get("inside_bar.require_wicks_inside", False)),
            breakout_trigger=str(cfg.get("inside_bar.breakout_trigger", "close")),
            allow_overnight_carry=bool(
                cfg.get("strategy.allow_overnight_carry", False)),
        )


class InsideBarEngine:
    """Walks lower-timeframe bars against a list of higher-timeframe boxes."""

    def __init__(self, symbol: str, boxes: list[InsideBox],
                 params: InsideBarParams | None = None) -> None:
        self.symbol = symbol
        self.params = params or InsideBarParams()
        self._boxes = sorted(boxes, key=lambda b: b.active_from)
        self._next = 0
        self._active: InsideBox | None = None
        self._waited = 0
        self._spent = False          # this box has already fired or died
        self._session = None         # session the active box was adopted in
        self.boxes_seen = 0
        self.boxes_expired = 0
        self.boxes_broken_out = 0

    # ------------------------------------------------------------------ api

    @property
    def active_box(self) -> InsideBox | None:
        return None if self._spent else self._active

    def on_bar(self, bar: Bar) -> Signal | None:
        self._promote(bar)

        box = self._active
        if box is None or self._spent:
            return None

        if not self.params.allow_overnight_carry and bar.session != self._session:
            self._spent = True
            return None

        self._waited += 1

        signal = self._check_break(bar, box)
        if signal is not None:
            return signal

        if self.params.require_wicks_inside and (
                bar.high > box.high or bar.low < box.low):
            self._spent = True          # left the box on a wick
            return None

        if self._waited > self.params.max_wait_bars:
            self._spent = True
            self.boxes_expired += 1

        return None

    # -------------------------------------------------------------- internals

    def _promote(self, bar: Bar) -> None:
        """Adopt the newest box that has become active by this bar."""
        promoted = False
        while (self._next < len(self._boxes)
               and self._boxes[self._next].active_from <= bar.ts):
            self._active = self._boxes[self._next]
            self._next += 1
            promoted = True
        if promoted:
            self._waited = 0
            self._spent = False
            self._session = bar.session
            self.boxes_seen += 1

    def _check_break(self, bar: Bar, box: InsideBox) -> Signal | None:
        touch = self.params.breakout_trigger == "touch"
        up = bar.high > box.high if touch else bar.close > box.high
        down = bar.low < box.low if touch else bar.close < box.low

        # A bar that pierced both sides gives no honest answer about which
        # came first, so it resolves nothing and kills the box instead.
        if up and down:
            self._spent = True
            return None

        if up and self.params.allow_long:
            return self._fire(bar, box, LONG)
        if down and self.params.allow_short:
            return self._fire(bar, box, SHORT)
        if up or down:
            self._spent = True          # broke the side we do not trade
        return None

    def _fire(self, bar: Bar, box: InsideBox, side: str) -> Signal:
        self._spent = True
        self.boxes_broken_out += 1

        direction = LongDirection() if side == LONG else ShortDirection()
        setup = Setup(
            symbol=self.symbol,
            pivot_bar=box.bar,          # the box IS the reference candle
            direction=direction,
            state=SetupState.TRIGGERED,
            marked_at=box.active_from,
            history=[(bar.ts, SetupState.TRIGGERED)],
        )
        return Signal(symbol=self.symbol, setup=setup,
                      trigger_bar=bar, signal_bar=bar)
