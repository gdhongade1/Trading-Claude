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


@dataclass(frozen=True, slots=True)
class Armed:
    """What a daily downtrend offers the hourly timeframe to trade."""

    high: float          # the lowest high: break this and Dow says it turned
    swing_low: float     # the last lower low: where the Dow stop belongs
    high_session: date   # the session the swing high itself occurred on
    level_id: int        # increments with each new swing high; disarm key

    @property
    def depth_pct(self) -> float:
        """How far the stop sits below the trigger, as a percentage of it."""
        if self.high <= 0:
            return 0.0
        return (self.high - self.swing_low) / self.high * 100.0


def armed_levels(daily: list, strength: int = 3, swings: int = 2,
                 require_downtrend: bool = True) -> dict[date, Armed]:
    """session -> the Dow level armed for it, already shifted one session.

    `strength` is the pivot half-width in daily bars; `swings` is how many
    consecutive lower highs and lower lows the downtrend must show.

    `require_downtrend=False` is the **ablation**, not an alternative setting.
    It keeps the same levels — the last confirmed pivot high and pivot low —
    but arms them whatever the structure is doing. The difference between the
    two runs is exactly what Dow's "lower highs and lower lows" is worth; with
    it off, the setup degrades to "break the last swing high", which is a
    different and much more common thing.

    A session is absent from the result when nothing was armed for it, or when
    either pivot was still unknown.
    """
    detector = PivotDetector(strength=strength)
    structure = SwingStructureTrend(pivots=swings)

    last_high: float | None = None
    last_high_session: date | None = None
    last_low: float | None = None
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
                # A new swing high replaces the old one AND re-arms: this is
                # a fresh level that has not been traded.
                if pivot.price != last_high:
                    level_id += 1
                last_high = pivot.price
                last_high_session = pivot.bar.session
            else:
                structure.on_pivot_low(pivot.price)
                last_low = pivot.price

        armed = None
        if (last_high is not None and last_low is not None
                and last_low < last_high
                and (structure.is_downtrend() or not require_downtrend)):
            armed = Armed(high=last_high, swing_low=last_low,
                          high_session=last_high_session, level_id=level_id)
        computed.append((bar.session, armed))

    # Each session gets the level that was knowable at the PREVIOUS close.
    shifted = _shift_one_session(computed)
    return {day: a for day, a in shifted.items() if a is not None}
