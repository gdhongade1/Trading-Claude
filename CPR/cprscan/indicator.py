"""Central Pivot Range, and deciding which bar is allowed to produce it.

    Pivot = (H + L + C) / 3
    BC    = (H + L) / 2
    TC    = 2 * Pivot - BC

TC and BC are labelled by VALUE, not formula: whichever is larger is the top of
the range. The band between them is the CPR, and it is in force for the period
AFTER the bar that produced it.

### The part that is easy to get wrong

A daily bar is finished the moment its session closes, so yesterday's bar
always gives today's levels. **A weekly or monthly bar is not.** A weekly bar
stamped Monday 23rd covers the 23rd to the 27th; on Wednesday the 25th it is
still forming, and its high, low and close will all change before the week is
out. Using it would produce "next week's" CPR from a bar that has not finished
— levels that could not have been known, and that will not match what the
scanner prints two days later.

`last_completed` exists to refuse that bar. It compares PERIOD KEYS rather
than dates: a weekly bar belongs to an ISO week, a monthly bar to a
(year, month), and the bar is usable only once the as-of date sits in a later
period than the bar does. That rule needs no exchange calendar and is right
across holidays, short weeks and year boundaries alike.

### Two identities worth knowing before trading the width

Substituting the definitions collapses the width:

    TC - BC = (2C - H - L) / 3        so  width = 2 * |C - mid| / 3

The width measures **how far the close finished from the middle of the range**,
not how quiet the period was. The two correlate (+0.75 on Nifty 500 dailies)
only because |C - mid| cannot exceed half the range.

    C > max(TC, BC)   <=>   C > (H + L) / 2

**"Closed above the CPR" is exactly "closed above the midpoint of the range."**
So asking for a narrow CPR *and* a close above it asks the close to finish
just barely above mid — the two conditions pull against each other.

### What the width predicts

The popular claim is that a narrow CPR precedes a trending period. Measured
over 47,892 Nifty 500 stock-days it does not: next-day "trendiness"
(|close - open| / range) is flat at ~0.44 across every width quintile, and the
next-day move is SMALLER after a narrow CPR (1.04% vs 1.48%). Narrow CPR means
"quiet, probably quiet again" — volatility clustering, carrying no direction.

It still selects calm names, which suits a tight stop. It is the wrong tool for
finding breakouts, and the scanner says so in its own output.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from .bars import Bar

# Canonical intervals, and how to name the period a bar belongs to.
DAILY, WEEKLY, MONTHLY = "1d", "1wk", "1mo"


def period_key(day: date, interval: str) -> tuple:
    """The period a date falls in, as a comparable key.

    Daily is the date itself. Weekly uses the ISO year and week, so a week
    spanning New Year does not split or collide. Monthly uses (year, month).
    """
    if interval == DAILY:
        return (day.year, day.month, day.day)
    if interval == WEEKLY:
        iso = day.isocalendar()
        return (iso[0], iso[1])
    if interval == MONTHLY:
        return (day.year, day.month)
    raise ValueError(f"Unknown interval '{interval}'")


def period_is_over(as_of: date, interval: str) -> bool:
    """Has the weekly/monthly period CONTAINING `as_of` finished trading?

    The ISO week containing Sunday 29 Nov ends that Sunday, but NSE's week
    ended on Friday the 27th. Judging completeness by the calendar boundary
    therefore throws away a finished week for the whole weekend — and silently,
    since falling back one period produces a perfectly plausible watchlist
    computed from the wrong bar. That is exactly how a weekend scan came to
    disagree with every other source.

    The test used instead: the period is over once **every remaining calendar
    day in it is a weekend day**. On Friday the only days left are Saturday and
    Sunday, so the week is done; on Wednesday it is not. The same sentence
    covers months, including one that ends on a Saturday.

    This treats `as_of` itself as closed, matching the daily rule, and assumes
    the exchange does not trade at weekends. It does NOT know about holidays:
    a week whose Friday is a holiday is called finished only from that Friday,
    not from the Thursday. Erring late is the safe direction — it reuses the
    previous period's levels rather than inventing new ones from a part-formed
    bar.
    """
    if interval == DAILY:
        return True
    end = _period_end(as_of, interval)
    day = as_of
    while day < end:
        day += timedelta(days=1)
        if day.weekday() < 5:
            return False
    return True


def _period_end(day: date, interval: str) -> date:
    """Last calendar day of the period `day` falls in."""
    if interval == DAILY:
        return day
    if interval == WEEKLY:
        return day + timedelta(days=6 - day.weekday())
    if interval == MONTHLY:
        nxt = (date(day.year + 1, 1, 1) if day.month == 12
               else date(day.year, day.month + 1, 1))
        return nxt - timedelta(days=1)
    raise ValueError(f"Unknown interval '{interval}'")


def last_completed(bars: list[Bar], interval: str, as_of: date, *,
                   include_current_period: bool = True) -> Bar | None:
    """The newest bar that had FINISHED by `as_of`.

    For daily that is simply the last bar on or before the date. For weekly and
    monthly it also requires the bar's period to have ended: a bar still forming
    is refused, however complete the data looks.

    Two different questions get asked of this function, and they want different
    answers for the SAME date:

    - *Planning* — "which levels govern the period after `as_of`?" On Sunday
      29 Nov that is the week of 23-27 Nov, which has stopped trading even
      though its ISO week technically contains the 29th. This is the default,
      and getting it wrong is what made a weekend scan quietly use the week
      before last.
    - *Positioning* — "which levels were in force DURING `as_of`?" During the
      week of 23-27 Nov that is the week BEFORE it, never itself. Callers
      walking bars inside a period pass `include_current_period=False`.

    **The DAILY branch used to ignore `include_current_period` entirely** and
    always return the as-of day's own bar. For *planning* that is right — a
    daily bar on the as-of date has closed, and its CPR governs tomorrow. For
    *positioning* it made the answer circular, and the consequence was not
    subtle. A CPR is by definition derived from the PREVIOUS period, so with
    `TC = (H + L + 4C)/6`,

        close > TC  <=>  6C > H + L + 4C  <=>  C > (H + L)/2

    which turned "closed above the daily CPR" on the daily board into "closed
    in the upper half of its own range" — a property of one candle's SHAPE,
    not a level. Measured identical on 12 of 12 sessions for KOTAKBANK and on
    60 of 60 F&O symbols.

    That flipped almost every session, so a freshness-dated scanner re-fired
    constantly: of the 14 names on `d_bull_full` for 2026-12-21, **6 were
    there only because of this**, including one that had been above every
    real level since 2026-08-24. On the hourly board it was worse in a
    different way — the daily bar is still FORMING intraday, so the level was
    derived from a candle that had not finished.

    Returns None when no finished bar exists, rather than falling back to a
    partial one — a scanner with no levels is correct, a scanner with
    half-formed levels is quietly wrong.
    """
    if interval == DAILY:
        # A daily bar on the as-of date has closed, so PLANNING counts it;
        # positioning cannot, or the level is derived from the very candle
        # being judged against it. Same flag, same meaning, as weekly/monthly.
        usable = [b for b in bars
                  if b.session < as_of
                  or (include_current_period and b.session == as_of)]
        return usable[-1] if usable else None

    target = period_key(as_of, interval)
    take_current = include_current_period and period_is_over(as_of, interval)
    usable = [
        b for b in bars
        if b.session <= as_of
        and (period_key(b.session, interval) < target
             or (take_current and period_key(b.session, interval) == target))
    ]
    return usable[-1] if usable else None


def next_period_label(bar: Bar, interval: str) -> str:
    """Human description of the period these levels govern."""
    if interval == DAILY:
        return "the next trading session"
    if interval == WEEKLY:
        iso = bar.session.isocalendar()
        return f"the week after ISO {iso[0]}-W{iso[1]:02d}"
    return f"the month after {bar.session:%b %Y}"


@dataclass(frozen=True)
class Cpr:
    """The levels one finished bar implies for the next period."""

    pivot: float
    tc: float
    bc: float
    r1: float
    r2: float
    r3: float
    s1: float
    s2: float
    s3: float
    close: float
    high: float
    low: float
    session: date

    @property
    def width(self) -> float:
        return self.tc - self.bc

    @property
    def width_pct(self) -> float:
        """Width as a percentage of the originating close.

        Percentage, so one threshold means the same on a Rs 100 stock and a
        Rs 25,000 one.
        """
        return self.width / self.close * 100.0 if self.close > 0 else 0.0

    @property
    def range_pct(self) -> float:
        return (self.high - self.low) / self.close * 100.0 if self.close > 0 else 0.0

    @property
    def close_above(self) -> bool:
        """Identical to `close > (high + low) / 2` — see the module docstring."""
        return self.close > self.tc

    @property
    def close_below(self) -> bool:
        return self.close < self.bc

    @property
    def close_inside(self) -> bool:
        return not self.close_above and not self.close_below


def cpr_from(bar: Bar) -> Cpr:
    """Levels in force for the period AFTER `bar`.

    Pass only a finished bar — `last_completed` is how you get one.
    """
    h, low, c = bar.high, bar.low, bar.close
    pivot = (h + low + c) / 3.0
    bc = (h + low) / 2.0
    tc = 2.0 * pivot - bc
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
        close=c, high=h, low=low, session=bar.session,
    )


def width_percentile(bars: list[Bar], interval: str, as_of: date,
                     lookback: int = 20) -> float | None:
    """Where the current CPR width ranks among the previous `lookback` periods.

    0 means narrower than all of them, 100 wider than all. A relative measure
    sits beside the absolute one because a threshold that lets a sleepy counter
    qualify every day will never admit a volatile name, and "narrow for this
    stock" is usually what a chart reader means.

    The bar being ranked is excluded from its own benchmark.
    """
    current = last_completed(bars, interval, as_of)
    if current is None:
        return None
    history = [b for b in bars if b.session < current.session][-lookback:]
    if not history:
        return None
    here = cpr_from(current).width_pct
    earlier = [cpr_from(b).width_pct for b in history]
    return 100.0 * sum(1 for w in earlier if w < here) / len(earlier)
