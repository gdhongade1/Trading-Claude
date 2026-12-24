"""Has this bar finished? The one question the rest of the app is built on.

### Why this exists when `period_is_over` already does

`cprscan.indicator.period_is_over` answers "has the week containing this date
finished trading?" — a question about **dates**. It returns `True` for DAILY
unconditionally, because for an end-of-day scan the day in hand is by
definition over.

This app runs at 10:10, 12:10 and 15:00, while the session is open. At 12:45
today's daily bar is not over, and neither is the hourly bar stamped 12:15. The
question is about the **clock**, and a date-aware test cannot answer it.

### Why getting it wrong is the expensive failure

Verified live on 18 Dec at 12:45 IST: yfinance returns the forming candle as
the last row. The 60m bar stamped 12:15 carried 374,608 volume against
1,148,154 for the completed 11:15 bar — a third of a candle, shaped like a
whole one.

Nothing downstream can tell the difference. A scanner handed that bar computes
a perfectly correct answer about a candle that does not exist yet, and reports
it with the same confidence as a real one. That is how a weekly series written
mid-week made 213 of 215 F&O bars wrong and produced four watchlists that
shared one name out of twelve with the truth.

So every bar reaching a scanner comes through this module, and a scanner says
which it wants:

    CLOSED           -> last_complete_bar()   the newest bar that has finished
    ABOUT_TO_CLOSE   -> forming_bar()         the one still being built

Asking explicitly is the point. The old failure mode was code that did not know
it was asking.

### Bar stamping

Bars are stamped with the START of their period, which is what yfinance returns
and what the cache stores. The 60m bar stamped 12:15 covers 12:15-13:15, so it
is complete from 13:15. The last bar of an NSE session is the exception worth
remembering: stamped 15:15, it covers only 15:15-15:30, because the exchange
closes before a full hour elapses.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from . import bootstrap  # noqa: F401  - puts the sibling projects on sys.path

# The clock-aware completeness arithmetic is NOT defined here. It lives in
# `llreclaim/bars.py`, the lowest layer, because the cache writer needs the same
# answer this app does — a fetch must refuse to write a forming bar, and a
# scanner must refuse to read one. Two copies of that rule would drift from each
# other in exactly the way two copies of the bars would, and the drift would be
# invisible: both sides would keep returning confident answers.
#
# What stays here is the layer above it — which bar a scanner is handed, and
# how that choice is labelled for the UI.
from llreclaim.bars import (                                  # noqa: E402
    IST,
    NSE,
    SESSION_CLOSE as CLOSE,
    SESSION_OPEN as OPEN,
    INTRADAY_SPAN as _SPAN,
    Market,
    bar_end as _bar_end,
    session_end,
)

HOURLY, DAILY, WEEKLY, MONTHLY = "60m", "1d", "1wk", "1mo"


@dataclass(frozen=True, slots=True)
class BarChoice:
    """Which bar a scanner was given, and whether it had finished.

    Carried into the API and the UI. Reading the wrong bar is this toolchain's
    most expensive failure, so a result that does not say which bar produced it
    is not a finished result.
    """

    bar_ts: datetime | None
    complete: bool
    interval: str = ""

    @property
    def label(self) -> str:
        """How the bar is named in the API and on screen.

        Formatted per interval, because a time of day on a calendar bar is
        noise that the reader has to look past: a daily bar is stamped
        midnight, so "2026-12-18 00:00" invites a second of wondering what
        happened at midnight. The whole value of this string is that it can be
        read at a glance and not misread.
        """
        if self.bar_ts is None:
            return "no bar"
        state = "closed" if self.complete else "forming"
        day = self.bar_ts.astimezone(IST)

        if self.interval == MONTHLY:
            return f"{day:%b %Y} ({state})"
        if self.interval == WEEKLY:
            return f"week of {day:%Y-%m-%d} ({state})"
        if self.interval == DAILY:
            return f"{day:%Y-%m-%d} ({state})"
        # Intraday: the time of day is the whole point.
        return f"{day:%Y-%m-%d %H:%M} ({state})"


def is_trading_day(day: date, market: Market = NSE) -> bool:
    """Days this market trades at all.

    Weekdays for NSE; forex also trades into Saturday, because its week runs to
    17:00 New York on Friday, which is 03:30 Saturday in IST. A Saturday tick
    after that finds no new bars and records `no_new_data`, which is the honest
    answer the runner already gives.

    Holidays are NOT known here, deliberately. A holiday looks exactly like a
    day on which the provider served no new bars, and `runner.py` already has
    to handle that case — a tick that finds nothing new records `no_new_data`
    rather than scanning yesterday and presenting it as today. Hard-coding a
    holiday list would add a second thing to maintain and would still be wrong
    the first year it was not updated.
    """
    return market.trades_on(day)


def previous_trading_day(day: date) -> date:
    """The weekday before `day`. Holidays are not known here; see
    `is_trading_day`."""
    out = day - timedelta(days=1)
    while not is_trading_day(out):
        out -= timedelta(days=1)
    return out


def sessions_between(start: date, end: date) -> int:
    """Weekdays strictly after `start` up to and including `end`.

    Used to measure how far a cache has fallen behind. Counting weekdays
    overstates the gap across a holiday, which is the right direction to be
    wrong in: it prompts a look rather than suppressing one.
    """
    if end <= start:
        return 0
    count, cursor = 0, start + timedelta(days=1)
    while cursor <= end:
        if is_trading_day(cursor):
            count += 1
        cursor += timedelta(days=1)
    return count


def covers(day: date, interval: str, today: date) -> bool:
    """Is a bar stamped `day` the one for the period containing `today`?

    This is how staleness is judged, and it cannot be a date comparison. Weekly
    bars are stamped with the Monday of their week, so on a Friday the current
    weekly bar reads four days old; comparing dates would call a perfectly
    current weekly scan `no_new_data` every day except Monday, and a monthly one
    on all but the first of the month.
    """
    if interval in _SPAN or interval == DAILY:
        return day == today
    if interval == WEEKLY:
        return day.isocalendar()[:2] == today.isocalendar()[:2]
    if interval == MONTHLY:
        return (day.year, day.month) == (today.year, today.month)
    raise ValueError(f"covers does not handle interval {interval!r}")


def bar_end(ts: datetime, interval: str,
            market: Market = NSE) -> datetime:
    """When the bar stamped `ts` stops accepting trades.

    A strict wrapper over `llreclaim.bars.bar_end`, which returns None for an
    interval it does not model. The two layers want opposite things from that
    case and both are right:

    - The **cache writer** treats an unmodelled interval as complete and writes
      it. Refusing would be a silent data outage, which is worse than the
      forming-bar hazard the guard exists for.
    - A **scanner** asking about an interval nobody models is a configuration
      error. There is no bar to hand it, and guessing either answer would put a
      name on a watchlist for a reason no one can check.

    So the arithmetic is shared and only the failure policy differs.
    """
    end = _bar_end(ts, interval, market)
    if end is None:
        raise ValueError(f"bar_end does not handle interval {interval!r}")
    return end


def bar_is_complete(ts: datetime, interval: str, now: datetime,
                    market: Market = NSE) -> bool:
    """Has the bar stamped `ts` finished?

    `now` is passed in rather than read from the clock so this is testable
    against a frozen time, which is the only way to test it honestly.
    """
    return now.astimezone(IST) >= bar_end(ts, interval, market)


def split(bars: list, interval: str, now: datetime,
          market: Market = NSE) -> tuple[list, object | None]:
    """(completed bars, forming bar or None).

    The single entry point. Everything else here is built on it, so there is
    one place that decides where the line falls.
    """
    if not bars:
        return [], None
    done, forming = [], None
    for bar in bars:
        if bar_is_complete(bar.ts, interval, now, market):
            done.append(bar)
        else:
            # Bars are sorted, so the first incomplete one is the forming bar
            # and anything after it would be stranger still. Keeping only the
            # first guards against a provider returning a stray future stamp.
            if forming is None:
                forming = bar
    return done, forming


def last_complete_bar(bars: list, interval: str, now: datetime,
                      market: Market = NSE):
    """The newest bar that has finished, or None."""
    done, _ = split(bars, interval, now, market)
    return done[-1] if done else None


def forming_bar(bars: list, interval: str, now: datetime,
                market: Market = NSE):
    """The bar still being built, or None when the period has closed."""
    return split(bars, interval, now, market)[1]


def period_progress(ts: datetime, interval: str, now: datetime,
                    market: Market = NSE) -> float:
    """How far through its period the bar stamped `ts` is, as 0.0 - 1.0.

    Bars are stamped with the START of their period, so the span is simply
    `ts -> bar_end(ts)`. Clamped at both ends: a bar that has run past its own
    close reports 1.0 rather than more, and a stray future stamp reports 0.0
    rather than a negative.
    """
    end = bar_end(ts, interval, market)
    span = (end - ts).total_seconds()
    if span <= 0:                       # not a span this module models
        return 1.0
    elapsed = (now.astimezone(IST) - ts).total_seconds()
    return max(0.0, min(1.0, elapsed / span))


def choose(bars: list, interval: str, now: datetime, forming: bool,
           market: Market = NSE, min_progress: float = 0.0):
    """(bar, BarChoice) for the mode a scanner asked for.

    Returns `(None, ...)` rather than falling back to the other kind. A scanner
    that wants a forming bar at 16:00, when nothing is forming, has no answer —
    and substituting the completed bar would silently turn an 'about to close'
    list into a 'closed' one.

    `min_progress` is the same refusal for a bar that exists but is too young
    to mean anything. "About to close above the weekly TC" is a claim about a
    candle near its end; three minutes into a sixty-minute bar it is a claim
    about noise. The hourly board is scanned twice an hour - once five minutes
    BEFORE the close for the preview and once just after it for the
    confirmation - and without this the second tick would publish a preview of
    a bar that had barely started. 0.0, the default, disables the check, which
    is what every closed-mode caller wants.
    """
    done, live = split(bars, interval, now, market)
    bar = live if forming else (done[-1] if done else None)
    if (bar is not None and forming and min_progress > 0.0
            and period_progress(bar.ts, interval, now, market) < min_progress):
        bar = None
    return bar, BarChoice(bar_ts=bar.ts if bar else None,
                          complete=not forming, interval=interval)
