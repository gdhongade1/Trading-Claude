"""Building weekly and monthly bars from daily ones.

### Why this exists

Weekly and monthly bars used to be read straight from the provider's own
`1wk` / `1mo` series. Three separate faults came out of that, all found by
checking the cache against NSE's official `sec_bhavdata_full` files:

1. **Partial periods get written and never revised.** A `1wk` bar fetched on
   Wednesday carries Wednesday's close as the week's close. Nothing about it
   looks wrong — it is a complete-looking row, stamped with the week's Monday —
   and `last_completed` cannot catch it, because by the following Monday the
   period genuinely HAS ended; only the numbers are stale. On the week of
   23-27 Nov 2026 this made 213 of 215 F&O weekly bars wrong, and turned a
   12-name narrow-CPR watchlist into a 17-name one that shared a single name
   with the truth.

2. **The provider's weekly series disagrees with its own daily series.** Even
   after a clean refetch, ~6% of 2026 weeks had a weekly high or close matching
   no daily bar of that week.

3. **Corporate actions get rescaled twice, independently.** A split detected in
   the `1d` series and again in the `1wk` series is two separate adjustments to
   two separate files, which can and do diverge.

Deriving removes all three at once: there is exactly one price series on disk,
it is verified against the exchange's own published file, and a period bar
cannot exist until the daily sessions that make it exist.

### What a derived bar is

Open of the first session in the period, highest high, lowest low, close of the
last session, volume summed. It is stamped with the FIRST session's timestamp,
matching how the provider labelled these bars, so nothing downstream that keys
off `bar.session` changes behaviour.

A period with one session yields a one-session bar. That is correct — a
holiday-shortened week is still a week — and it is why `coverage` is reported
separately rather than used to reject anything.
"""

from __future__ import annotations

from .bars import Bar
from .indicator import DAILY, MONTHLY, WEEKLY, period_key

DERIVABLE = (WEEKLY, MONTHLY)


def resample(daily: list[Bar], interval: str) -> list[Bar]:
    """Daily bars -> weekly or monthly bars, oldest first.

    `daily` must be sorted oldest first, which is what `BarCache.read`
    guarantees. Passing DAILY returns the input unchanged rather than raising,
    so a caller can resample unconditionally.
    """
    if interval == DAILY:
        return list(daily)
    if interval not in DERIVABLE:
        raise ValueError(f"Cannot derive '{interval}' from daily bars")
    if not daily:
        return []

    out: list[Bar] = []
    cur_key = None
    first = None
    high = low = close = 0.0
    volume = 0.0

    for bar in daily:
        key = period_key(bar.session, interval)
        if key != cur_key:
            if first is not None:
                out.append(Bar(ts=first.ts, open=first.open, high=high, low=low,
                               close=close, volume=volume))
            cur_key, first = key, bar
            high, low, volume = bar.high, bar.low, 0.0
        high = max(high, bar.high)
        low = min(low, bar.low)
        close = bar.close
        volume += bar.volume

    if first is not None:
        out.append(Bar(ts=first.ts, open=first.open, high=high, low=low,
                       close=close, volume=volume))
    return out


def coverage(daily: list[Bar], interval: str) -> dict[tuple, int]:
    """period key -> how many daily sessions went into it.

    Reported rather than enforced. A short count is usually a holiday week, but
    it is also what a truncated cache looks like, and the caller is better
    placed than this module to decide which it is looking at.
    """
    if interval == DAILY:
        return {period_key(b.session, DAILY): 1 for b in daily}
    counts: dict[tuple, int] = {}
    for bar in daily:
        key = period_key(bar.session, interval)
        counts[key] = counts.get(key, 0) + 1
    return counts
