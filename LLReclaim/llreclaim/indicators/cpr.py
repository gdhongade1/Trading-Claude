"""Central Pivot Range and the classic floor pivots.

Computed from one COMPLETED bar's high, low and close, and in force for the
NEXT session. That is the whole reason CPR is safe to trade: today's levels
were fixed by yesterday's finished bar, so nothing about today leaks into them.
`cpr_for_next_session` takes the bar and returns the levels that bar implies
for tomorrow — the shift is in the function's meaning, not in a caller's
discipline.

    Pivot = (H + L + C) / 3
    BC    = (H + L) / 2
    TC    = 2 * Pivot - BC

TC and BC are labelled by VALUE, not by formula: whichever is larger is the top
of the range. The band between them is the CPR.

### Two identities worth knowing before trading the width

Substituting the definitions collapses the width to something much simpler
than it looks:

    TC - BC = (2C - H - L) / 3

so  **width = 2 * |C - midpoint| / 3**, where midpoint = (H + L) / 2.

The CPR width is therefore a measure of **how far the close finished from the
middle of the range** — not, as it is often described, of how quiet the day
was. The two are related only because |C - mid| can never exceed half the
range, which caps a quiet day's width; measured on the Nifty 500 the
correlation is +0.75, so "narrow CPR" is a decent proxy for "small day" but is
not the same statement.

The second identity matters more:

    C > max(TC, BC)   <=>   C > (H + L) / 2

**"Closed above the CPR" is exactly "closed above the midpoint of the day's
range."** Nothing more. And because width grows with |C - mid|, requiring a
NARROW CPR *and* a close above it is requiring the close to finish just barely
above mid-range — the two conditions pull against each other, and the narrower
the band, the smaller the margin by which the second can be satisfied.

### What the width does and does not predict

The popular claim is that a narrow CPR precedes a trending day. Measured over
47,892 Nifty 500 stock-days, it does not:

    CPR width       next-day |return|   next-day trendiness
    narrowest 20%         1.04%               0.448
    widest 20%            1.48%               0.438

Trendiness — |close - open| / range, so 1.0 is a pure one-way day — is **flat**
across every quintile. The next-day move is *smaller* after a narrow CPR, not
larger. Narrow CPR says "quiet day, probably another quiet day", which is
volatility clustering and carries no directional information.

That does not make it useless as a filter: it does select calmer names, which
suits a tighter stop. It does make it the wrong tool for finding breakouts.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..bars import Bar


@dataclass(frozen=True)
class Cpr:
    """The levels one finished bar implies for the next session."""

    pivot: float
    tc: float                 # top of the central range
    bc: float                 # bottom of the central range
    r1: float
    r2: float
    r3: float
    s1: float
    s2: float
    s3: float
    close: float              # the close that produced these levels

    @property
    def width(self) -> float:
        return self.tc - self.bc

    @property
    def width_pct(self) -> float:
        """Width as a percentage of the originating close.

        Percentage rather than absolute, so one threshold means the same thing
        on a Rs 100 stock and a Rs 25,000 one.
        """
        return self.width / self.close * 100.0 if self.close > 0 else 0.0

    @property
    def close_above(self) -> bool:
        """Did the originating close finish above the range?

        Identical to `close > (high + low) / 2` on that bar — see the module
        docstring. Kept as a named property because that equivalence is not
        obvious to a reader of the call site.
        """
        return self.close > self.tc

    @property
    def close_below(self) -> bool:
        return self.close < self.bc

    @property
    def close_inside(self) -> bool:
        return not self.close_above and not self.close_below


def cpr_for_next_session(bar: Bar) -> Cpr:
    """Levels in force for the session AFTER `bar`.

    The name says "next session" because that is the only correct way to use
    these numbers. Computing a bar's CPR and applying it to that same bar
    would be reading a level derived from a close that had not happened yet.
    """
    h, low, c = bar.high, bar.low, bar.close
    pivot = (h + low + c) / 3.0
    bc = (h + low) / 2.0
    tc = 2.0 * pivot - bc
    # Labelled by value: the formula does not say which of the two is on top.
    if tc < bc:
        tc, bc = bc, tc

    rng = h - low
    return Cpr(
        pivot=pivot, tc=tc, bc=bc,
        r1=2.0 * pivot - low,
        r2=pivot + rng,
        r3=h + 2.0 * (pivot - low),
        s1=2.0 * pivot - h,
        s2=pivot - rng,
        s3=low - 2.0 * (h - pivot),
        close=c,
    )


def width_percentile(bars: list[Bar], lookback: int = 20) -> float | None:
    """Where the LAST bar's CPR width ranks among the previous `lookback`.

    0 means narrower than every one of them, 100 means wider than all. A
    relative measure exists alongside the absolute `width_pct` because a
    threshold that makes a sleepy counter qualify every day will never admit a
    volatile one, and "narrow for this stock" is usually what a chart reader
    means.
    """
    if len(bars) < lookback + 1:
        return None
    current = cpr_for_next_session(bars[-1]).width_pct
    history = [cpr_for_next_session(b).width_pct for b in bars[-(lookback + 1):-1]]
    if not history:
        return None
    return 100.0 * sum(1 for h in history if h < current) / len(history)
