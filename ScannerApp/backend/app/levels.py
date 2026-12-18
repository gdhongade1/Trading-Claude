"""Assembling, for one symbol at one instant, everything a scanner reads.

Three CPRs and a set of moving averages, plus the bar they are compared
against. Nothing here decides whether a scanner fires — that is `registry.py`.
Keeping assembly separate is what lets every scanner for a timeframe share one
read of the bars, which is the difference between a tick finishing in seconds
and not fitting in its five-minute window at all.

### Which CPR is "in force"

`last_completed(..., include_current_period=False)` throughout, inherited from
`cprscan.indicator` rather than restated. Mid-week the weekly levels are last
week's; mid-month the monthly levels are last month's; today the daily levels
are yesterday's. That is what makes them tradeable rather than hindsight — a
level derived from the very period you are trading is not a level, it is a
summary.

Daily CPR needed no new code. `period_key(day, "1d")` already returns the day
itself and `period_is_over` already calls a past day finished, so the existing
machinery answers it; it had simply never been wired up, because `swing.py`
works in weekly and monthly only.

### Moving averages

Computed on the timeframe's OWN bars, up to and including the chosen bar. For a
CLOSED scanner that bar has finished, so the average contains only settled
data. For an ABOUT_TO_CLOSE scanner it contains the forming bar's current
price, which is correct and is the whole point: the question is what the stack
looks like *if the candle closed now*.

Note the same three numbers mean very different things per timeframe — 200
hourly bars is about 28 sessions, 200 daily bars nearly a year, 200 weekly bars
most of four years. A symbol without enough history gets `None`, and the
scanners refuse rather than pass.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from . import bootstrap  # noqa: F401  - puts the sibling projects on sys.path
from .session import DAILY, MONTHLY, NSE, WEEKLY, BarChoice, Market, choose

from cprscan.indicator import Cpr, cpr_from, last_completed   # noqa: E402
from dowbreak.structure import Armed, armed_levels             # noqa: E402

# The CPRs every scanner may ask about. Derived weekly/monthly come from the
# daily series via CPR's own `derive.py`, which is why they cannot disagree
# with it.
CPR_INTERVALS = (DAILY, WEEKLY, MONTHLY)


@dataclass(frozen=True, slots=True)
class SymbolView:
    """One symbol, as of one instant, ready to be tested."""

    symbol: str
    bar: object                      # the chosen bar: closed or forming
    choice: BarChoice
    cprs: dict[str, Cpr] = field(default_factory=dict)
    smas: dict[int, float] = field(default_factory=dict)
    # dowbreak's side ("long"/"short") -> the Dow level armed for this bar's
    # session. Absent when no trend holds, or while the pivots are warming up.
    dow: dict[str, Armed] = field(default_factory=dict)
    # The close of the PREVIOUS bar of this timeframe. Only the Dow scanners
    # read it, to tell a break that just happened from one that happened weeks
    # ago and never reversed.
    prev_close: float | None = None

    @property
    def close(self) -> float:
        return self.bar.close

    def cpr(self, interval: str) -> Cpr | None:
        return self.cprs.get(interval)


def rolling_sma(bars: list, period: int) -> float | None:
    """Mean close of the last `period` bars, or None if history is short.

    None is a refusal, not a zero. A symbol whose 200 SMA does not exist yet
    has not cleared it, and treating a missing average as passed would run the
    thin early part of the universe under a different rule from the rest.
    """
    if period <= 0 or len(bars) < period:
        return None
    return sum(b.close for b in bars[-period:]) / period


def cprs_in_force(cache, symbol: str, as_of) -> dict[str, Cpr]:
    """interval -> the CPR a trader could have had on `as_of`.

    A period still forming yields nothing for that interval, and a scanner
    asking about it then refuses. Erring that way reuses the previous period
    rather than inventing levels from a part-formed bar.
    """
    out: dict[str, Cpr] = {}
    for interval in CPR_INTERVALS:
        bars = cache.read(symbol, interval)
        if not bars:
            continue
        bar = last_completed(bars, interval, as_of,
                             include_current_period=False)
        if bar is not None:
            out[interval] = cpr_from(bar)
    return out


def dow_structure(cache, symbol: str, sides: tuple[str, ...]
                  ) -> dict[str, dict[date, Armed]]:
    """side -> {session -> the Dow level armed for it}, from the DAILY series.

    Always the daily series, whatever timeframe is being scanned: the structure
    this trades is a daily one, and `armed_levels` has already shifted it a
    session so a pivot confirmed at D's close is only usable from D+1. An hourly
    scanner asking at 10:15 therefore gets the level that existed at yesterday's
    close, which is the lookahead `structure.py` was written to prevent.

    Computed once per symbol and handed to every mode's view, because the
    structure does not depend on which bar you are reading — it is keyed by
    session, and both modes of a tick normally sit in the same session. Building
    it inside `build` instead cost a second full pivot walk per symbol per mode,
    four walks over 3,600 daily bars where one does.

    A session absent from the result simply has nothing armed — no trend, or the
    pivots are still warming up — and the scanner refuses rather than guessing.
    """
    if not sides:
        return {}
    daily = cache.read(symbol, DAILY)
    if not daily:
        return {}
    return {side: armed_levels(daily, side=side) for side in sides}


def build(symbol: str, cache, timeframe: str, now, *,
          sma_periods: tuple[int, ...] = (20, 50, 200),
          forming: bool = False,
          dow: dict[str, dict[date, Armed]] | None = None,
          market: Market = NSE) -> SymbolView | None:
    """Everything one scanner needs, or None when the symbol cannot be tested.

    `now` is passed in rather than read from the clock so a tick is
    reproducible and testable against a frozen time.
    """
    bars = cache.read(symbol, timeframe)
    if not bars:
        return None

    bar, choice = choose(bars, timeframe, now, forming=forming, market=market)
    if bar is None:
        return None

    # SMAs are measured up to and including the chosen bar, so a forming bar's
    # current price is in them. Anything after it is dropped.
    upto = [b for b in bars if b.ts <= bar.ts]
    smas = {p: v for p in sma_periods
            if (v := rolling_sma(upto, p)) is not None}

    armed = {side: level for side, by_session in (dow or {}).items()
             if (level := by_session.get(bar.session)) is not None}

    return SymbolView(symbol=symbol, bar=bar, choice=choice,
                      cprs=cprs_in_force(cache, symbol, bar.session),
                      smas=smas, dow=armed,
                      prev_close=upto[-2].close if len(upto) > 1 else None)
