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

from dataclasses import dataclass, field, replace
from datetime import date

from . import bootstrap  # noqa: F401  - puts the sibling projects on sys.path
from .session import DAILY, MONTHLY, NSE, WEEKLY, BarChoice, Market, choose

from cprscan.indicator import Cpr, cpr_from, last_completed   # noqa: E402
from dowbreak.structure import Armed, armed_levels             # noqa: E402
from llreclaim.indicators.pivots import (                      # noqa: E402
    PivotDetector,
    PivotKind,
)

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
    # The close of the PREVIOUS bar of this timeframe. Read by the Dow
    # scanners and by the swing-high breakout, to tell a break that just
    # happened from one that happened weeks ago and never reversed.
    prev_close: float | None = None
    # The most recent swing high on THIS timeframe that was already confirmed
    # when the chosen bar closed. None while the pivots are warming up, which
    # the scanners read as a refusal.
    swing_high: float | None = None
    # What LLReclaim's engine knew about the lower-low reclaim at this bar's
    # close. None when no setup is live - see llcrc.py.
    reclaim: object | None = None
    # The view at the CLOSE of the PREVIOUS session of this timeframe, built
    # with its OWN averages and its OWN CPRs. This is what dates a breakout;
    # see `prior_session_view` for why it is a session and a whole view rather
    # than the previous bar's close. Never nested: a prior view's own
    # `prior_session` stays None.
    prior_session: object | None = None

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


def confirmed_swing_highs(bars: list, strength: int = 3) -> dict:
    """bar timestamp -> the most recent swing high knowable AT that close.

    ### Why it is streamed, and why the lag is the point

    `PivotDetector` has no batch API on purpose. A swing high at bar `i` with
    strength N is not confirmable until bar `i+N` closes, so a function handed
    the whole series would hand back pivots from the future. Feeding it forward
    one bar at a time and recording what is confirmed *so far* is what makes
    this safe to compare a close against.

    The consequence is worth stating rather than apologising for: the level is
    the last swing high **confirmed `strength` bars ago or earlier**, not the
    highest high since. A pivot nobody could see yet is not a level anybody was
    watching for a break of.

    ### Why this is keyed by timestamp, not by session

    `dowbreak.armed_levels(require_trend=False)` computes almost this level —
    its own docstring says that without the trend requirement "the setup
    degrades to 'break the last swing high'". It cannot be reused here because
    it is keyed by SESSION and shifted one session, which is right for daily
    structure driving an hourly entry and wrong for a swing high taken from the
    board's own bars: every hourly bar of a day would collapse onto one key.

    ### There is a twin of this function, deliberately

    `stack_backtest/data.py` has the same walk, because the research package is
    pinned to the results it measured and should not start importing the live
    server. `backend/tests/test_levels.py` asserts the two agree bar for bar,
    so a drift fails a test instead of quietly putting a board and the backtest
    that justified it on different definitions.
    """
    out: dict = {}
    detector = PivotDetector(strength=strength)
    latest: float | None = None
    for bar in bars:
        for pivot in detector.update(bar):
            if pivot.kind is PivotKind.HIGH:
                latest = pivot.price
        out[bar.ts] = latest
    return out


def swing_highs_for(cache, symbol: str, interval: str, wanted: bool,
                    strength: int = 3) -> dict:
    """`confirmed_swing_highs` over one symbol's bars, or {} if unwanted.

    Gated the way `dow_structure` is gated. The walk costs about 1.5 seconds
    across the F&O universe on the hourly board - small, because `TickReader`
    has already memoised the bars, but not nothing, and a board with no
    swing-high scanner should not pay it.
    """
    if not wanted:
        return {}
    bars = cache.read(symbol, interval)
    if not bars:
        return {}
    return confirmed_swing_highs(bars, strength)


def build(symbol: str, cache, timeframe: str, now, *,
          sma_periods: tuple[int, ...] = (20, 50, 200),
          forming: bool = False,
          dow: dict[str, dict[date, Armed]] | None = None,
          swing_highs: dict | None = None,
          reclaims: dict | None = None,
          with_prior_session: bool = False,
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

    # The chosen bar's index. `choose` returns a bar FROM `bars`, so this is a
    # lookup rather than a search for an equal value.
    i = next(k for k, b in enumerate(bars) if b.ts == bar.ts)

    view = at_index(symbol, cache, bars, i, sma_periods=sma_periods,
                    choice=choice)
    armed = {side: level for side, by_session in (dow or {}).items()
             if (level := by_session.get(bar.session)) is not None}

    return replace(
        view, dow=armed,
        # Both keyed by the bar's own timestamp, so a forming bar gets what was
        # knowable before IT and a completed bar gets what was knowable before
        # IT - never each other's.
        swing_high=(swing_highs or {}).get(bar.ts),
        reclaim=(reclaims or {}).get(bar.ts),
        prior_session=(prior_session_view(symbol, cache, bars, i,
                                          sma_periods=sma_periods,
                                          choice=choice)
                       if with_prior_session else None),
    )


def at_index(symbol: str, cache, bars: list, i: int, *,
             sma_periods: tuple[int, ...], choice) -> SymbolView:
    """The view as of bar `i`, with bar `i`'s OWN averages and CPRs.

    Separated from `build` so freshness can point it at a past bar. Everything
    is measured up to and including bar `i` and nothing after it, which is what
    makes the result a statement about that moment rather than about now.
    """
    bar = bars[i]
    upto = bars[:i + 1]
    smas = {p: v for p in sma_periods
            if (v := rolling_sma(upto, p)) is not None}
    return SymbolView(symbol=symbol, bar=bar, choice=choice,
                      cprs=cprs_in_force(cache, symbol, bar.session),
                      smas=smas,
                      prev_close=upto[-2].close if len(upto) > 1 else None)


def prior_session_view(symbol: str, cache, bars: list, i: int, *,
                       sma_periods: tuple[int, ...],
                       choice) -> SymbolView | None:
    """The view at the CLOSE of the session before bar `i`'s, or None.

    ### Why the session, and not simply the previous bar

    This is what dates a breakout, and `CPR/cprscan/swing.py:683` records what
    goes wrong if bars are used instead. On 2026-12-02 HDFCBANK had been above
    its barrier since early November, dipped below the weekly TC for three
    hourly bars from 09:15, and recovered at 12:15 — a bar-counting rule
    reported "crossed 3 bars ago" and put a month-old breakout at the top of a
    list whose whole purpose is to find new ones. Any name oscillating around
    its levels re-arms that clock every time it wobbles, so the names that look
    freshest are the ones that have sat there longest.

    A session close is the smallest unit an intraday wobble cannot re-arm.

    ### Why a whole view and not just a close

    Because the levels move. `swing.py:660` puts it exactly: judged against
    that bar's own barrier, never today's — the weekly CPR steps weekly and the
    moving averages move every bar, so reusing the current ones would misdate
    every crossing. `prev_close` on `SymbolView` is the other thing: a previous
    close compared against TODAY's level, which is correct for a fixed pivot
    like a swing high and wrong for an average.

    None when no earlier session exists in the series, which the freshness
    check reads as a refusal rather than as "it must be new".
    """
    session = bars[i].session
    for k in range(i - 1, -1, -1):
        if bars[k].session < session:
            return at_index(symbol, cache, bars, k,
                            sma_periods=sma_periods, choice=choice)
    return None
