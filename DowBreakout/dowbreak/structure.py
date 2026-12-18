"""Dow structure on daily bars: when is a reversal armed, and at what level?

### The rule

A Dow downtrend is a sequence of **lower highs AND lower lows**. Requiring
both is the whole point — a falling low under a rising high is an expanding
range, and calling that a downtrend would arm the setup on chop. That test
already exists as `SwingStructureTrend` in LLReclaim and is reused rather than
restated.

While a downtrend holds, two levels matter:

- the **most recent confirmed swing high** — the "lowest high" of the
  sequence, and the level whose break says the trend has turned;
- the **most recent confirmed swing low** — the last lower low, which is
  where a Dow stop belongs.

### Both directions, from one pass

`side="short"` reads the same structure upside down: an **uptrend** of higher
highs and higher lows, armed at the most recent confirmed swing **low**, whose
break downward says the trend has turned. `SwingStructureTrend` already had
`is_uptrend()`, so the mirror needed no new structure logic.

What it did need care with is the **re-arm pivot**. On the long side a new swing
high is a fresh untraded level; on the short side it is a new swing *low*. Bump
`level_id` on the wrong one and a level the caller has already filled re-arms
behind its back, which is the same trade-count inflation the disarm rule exists
to prevent — only harder to see, because the levels themselves stay correct.

Only the long side is backtested (see `README.md`). The short side is a
structural mirror of it and carries no measurement at all.

### The part that is easy to get wrong, and that I got wrong first

A swing high at bar `i` with strength `N` is not knowable until bar `i+N` has
closed. `PivotDetector` enforces that much. What it cannot enforce is the next
step: the pivot confirmed *at the close of session D* must not arm an entry
*during session D*. An exploratory version of this file wrote
`armed[D] = level` on the same bar that confirmed it, which quietly lets an
hourly entry at 10:15 trade a level that only existed at 15:30.

`_shift_one_session` — LLReclaim's existing guard, imported, not rewritten —
maps each session to the value computed on the session before it. Everything
this module returns has been through it, so a caller cannot forget.

### One break per armed high

Once a level is taken, it disarms until a NEW swing high is confirmed.
Without that, a stock that breaks out and keeps rising re-triggers on every
subsequent hourly bar and the "strategy" becomes "be long an uptrend", with
the trade count inflated by the length of the move rather than the number of
setups. The caller does the disarming (it knows which bar filled); this module
exposes `level_id` so it can tell one armed high from the next.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from . import bootstrap  # noqa: F401  - puts the sibling projects on sys.path

from llreclaim.indicators.pivots import PivotDetector, PivotKind   # noqa: E402
from llreclaim.indicators.trend import (                           # noqa: E402
    SwingStructureTrend,
    _shift_one_session,
)


LONG, SHORT = "long", "short"


@dataclass(frozen=True, slots=True)
class Armed:
    """What a daily trend offers the hourly timeframe to trade.

    ### The fields are the raw pivots; the properties are the reading

    Both setups watch the SAME two levels — the most recent confirmed swing
    high and the most recent confirmed swing low. What the side changes is only
    which of them is the trigger and which is the stop:

        long   downtrend, break UP   through the swing high; stop at the low
        short  uptrend,   break DOWN through the swing low;  stop at the high

    So `high` and `swing_low` keep their literal meaning on both sides and
    nothing is ever stored under a name that is not true of it. `trigger` and
    `stop` do the interpreting. Storing the trigger in a field called `high`
    when it is a low is precisely the kind of quiet mislabel that this
    toolchain keeps paying for, and it costs nothing to avoid here.
    """

    high: float                  # the swing high, whichever side is armed
    swing_low: float             # the swing low, whichever side is armed
    high_session: date           # the session the swing high occurred on
    level_id: int                # increments with each new TRIGGER pivot
    side: str = LONG
    low_session: date | None = None   # the session the swing low occurred on

    @property
    def is_long(self) -> bool:
        return self.side == LONG

    @property
    def trigger(self) -> float:
        """The level whose break says Dow has turned."""
        return self.high if self.is_long else self.swing_low

    @property
    def stop(self) -> float:
        """The opposite pivot, where the Dow stop belongs."""
        return self.swing_low if self.is_long else self.high

    @property
    def trigger_session(self) -> date | None:
        return self.high_session if self.is_long else self.low_session

    def broken_by(self, close: float) -> bool:
        """Has `close` taken the trigger out?

        Strict, both ways: a close sitting exactly on the level has not broken
        it. Dow asks for a decisive move through, and `>=` would arm on a touch.
        """
        return close > self.trigger if self.is_long else close < self.trigger

    @property
    def depth_pct(self) -> float:
        """How far the stop sits from the trigger, as a percentage of it."""
        if self.trigger <= 0:
            return 0.0
        return abs(self.stop - self.trigger) / self.trigger * 100.0


def armed_levels(daily: list, strength: int = 3, swings: int = 2,
                 require_trend: bool = True, side: str = LONG
                 ) -> dict[date, Armed]:
    """session -> the Dow level armed for it, already shifted one session.

    `strength` is the pivot half-width in daily bars; `swings` is how many
    consecutive lower highs and lower lows the trend must show.

    `side` picks which reversal is being watched for. **It changes the trend
    required and the pivot that re-arms, not the levels** — both sides track
    the same two pivots:

        long   a DOWNTREND must hold, and a new swing HIGH re-arms
        short  an UPTREND   must hold, and a new swing LOW  re-arms

    `require_trend=False` is the **ablation**, not an alternative setting. It
    keeps the same levels — the last confirmed pivot high and pivot low — but
    arms them whatever the structure is doing. The difference between the two
    runs is exactly what Dow's "lower highs and lower lows" is worth; with it
    off, the setup degrades to "break the last swing high", which is a different
    and much more common thing.

    A session is absent from the result when nothing was armed for it, or when
    either pivot was still unknown.
    """
    if side not in (LONG, SHORT):
        raise ValueError(f"side must be {LONG!r} or {SHORT!r}, not {side!r}")
    long = side == LONG

    detector = PivotDetector(strength=strength)
    structure = SwingStructureTrend(pivots=swings)

    last_high: float | None = None
    last_high_session: date | None = None
    last_low: float | None = None
    last_low_session: date | None = None
    level_id = 0

    # EVERY session goes into `computed`, carrying None when nothing is armed.
    # `_shift_one_session` pairs consecutive list entries, so it only means
    # "the previous session" if no session is missing. Appending just the
    # armed ones would hand a session in March the level from January.
    computed: list[tuple[date, Armed | None]] = []
    for bar in daily:
        for pivot in detector.update(bar):
            if pivot.kind is PivotKind.HIGH:
                structure.on_pivot_high(pivot.price)
                # A new TRIGGER pivot replaces the old one AND re-arms: it is a
                # fresh level that has not been traded. Which pivot that is
                # depends on the side, and incrementing on the wrong one would
                # re-arm a level the caller has already filled.
                if long and pivot.price != last_high:
                    level_id += 1
                last_high = pivot.price
                last_high_session = pivot.bar.session
            else:
                structure.on_pivot_low(pivot.price)
                if not long and pivot.price != last_low:
                    level_id += 1
                last_low = pivot.price
                last_low_session = pivot.bar.session

        in_trend = (structure.is_downtrend() if long
                    else structure.is_uptrend())
        armed = None
        if (last_high is not None and last_low is not None
                and last_low < last_high
                and (in_trend or not require_trend)):
            armed = Armed(high=last_high, swing_low=last_low,
                          high_session=last_high_session, level_id=level_id,
                          side=side, low_session=last_low_session)
        computed.append((bar.session, armed))

    # Each session gets the level that was knowable at the PREVIOUS close.
    shifted = _shift_one_session(computed)
    return {day: a for day, a in shifted.items() if a is not None}
