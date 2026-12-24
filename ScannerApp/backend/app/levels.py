"""Assembling, for one symbol at one instant, everything a scanner reads.

Three CPRs and a set of moving averages, plus the bar they are compared
against. Nothing here decides whether a scanner fires — that is `registry.py`.
Keeping assembly separate is what lets every scanner for a timeframe share one
read of the bars, which is the difference between a tick finishing in seconds
and not fitting in its five-minute window at all.

### Which CPR is "in force"

`last_completed(..., include_current_period=False)` throughout, inherited from
`cprscan.indicator` rather than restated. Mid-week the weekly levels are last
week's and mid-month the monthly levels are last month's. That is what makes
them tradeable rather than hindsight — a level derived from the very period
you are trading is not a level, it is a summary.

The daily CPR follows that rule too — **now.** It did not for a long time, and
the way it failed is worth keeping, because the symptom pointed anywhere but
at the cause.

`last_completed`'s DAILY branch short-circuited before it ever reached
`include_current_period`:

    if interval == DAILY:
        usable = [b for b in bars if b.session <= as_of]      # <= , not <

so the daily CPR in force on day D came from day D's OWN bar. The consequence
is algebraic. `TC = (H + L + 4C)/6`, so

    close > TC   ⟺   6C > H + L + 4C   ⟺   C > (H + L)/2

"Closed above the daily CPR" was therefore not a level test at all. It was
"the candle closed in the upper half of its own range" — a property of one
candle's SHAPE. Measured identical on 12 of 12 sessions for KOTAKBANK and
60 of 60 F&O symbols.

**How it surfaced.** Not as a wrong level — as a scanner that would not stop
listing the same names. The condition flipped almost every session, so
`fresh_sessions=0` dating saw a brand-new crossing constantly: of the 14 names
on `d_bull_full` for 2026-12-21, **6 were there only because of this**,
including KOTAKBANK, which had been above every real level since 2026-08-24.
The hourly board had it worse in a different way — intraday that same-day bar
is still forming, so the level came from an unfinished candle.

Fixed in `cprscan.indicator.last_completed` by honouring the flag the
docstring already promised, which also corrected CPR's own swing scanners and
`stack_backtest`. `_step` below mirrors the new rule, and
`test_chart.py::test_the_daily_cpr_comes_from_the_session_before_the_one_it_judges`
asserts the direction so it cannot silently go back.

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

from cprscan.indicator import (                                # noqa: E402
    Cpr,
    cpr_from,
    last_completed,
    period_key,
)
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
    # interval -> how that CPR's own period ranks for RANGE against the twenty
    # before it, 0.0 narrowest. A CPR's width says where the close landed, not
    # how wide the period was; this is the other half. See `range_ranks`.
    range_ranks: dict[str, float] = field(default_factory=dict)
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


# How many completed periods a range is ranked against - see `range_ranks`.
# Twenty weeks or twenty months: long enough that one quiet stretch does not
# get to define "normal" for a symbol, short enough to still describe the
# regime it is in now rather than the one it was in years ago.
RANGE_LOOKBACK = 20


def _period_in_force(bars: list, interval: str, as_of) -> int | None:
    """Index in `bars` of the period whose CPR governs `as_of`, or None.

    One definition, shared by `cprs_in_force` and `range_ranks`, because those
    two must describe the SAME period. Computing "which period is in force"
    twice is how a width and a range end up measured off different bars.
    """
    bar = last_completed(bars, interval, as_of, include_current_period=False)
    if bar is None:
        return None
    # `last_completed` returns a bar FROM `bars`, so this is a lookup rather
    # than a search for an equal value.
    return next((k for k, b in enumerate(bars) if b.ts == bar.ts), None)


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
        i = _period_in_force(bars, interval, as_of)
        if i is not None:
            out[interval] = cpr_from(bars[i])
    return out


def _step(src: list, interval: str, window: list) -> list[Cpr | None]:
    """`last_completed`'s rule, applied down a window in ONE pass.

    Both predicates `last_completed` uses are prefix properties of a series
    sorted by session — every bar up to some index satisfies them and none
    after — so taking the last bar that satisfies it in order gives the same
    answer as filtering the whole list and taking `[-1]`. That is what lets a
    single non-rewinding pointer replace a scan per bar.

    The pointer is safe to never rewind because `window` is ascending, so
    `as_of` and its period key are non-decreasing: a source bar that fails the
    test at one bar can only pass at a later one, and it is re-tested there
    because the pointer did not move past it.
    """
    out: list[Cpr | None] = []
    held = None
    j = 0
    for bar in window:
        as_of = bar.session
        if interval == DAILY:
            # STRICTLY before the as-of day, mirroring `last_completed` with
            # include_current_period=False. It used to be `<=`, matching that
            # function's old DAILY short-circuit; when the circularity there
            # was fixed this had to move with it, and the test that caught it
            # is `test_the_series_matches_a_per_bar_lookup_on_hand_built_bars`
            # - a chart drawing a different daily CPR from the scanner beside
            # it is the one failure this whole module exists to prevent.
            while j < len(src) and src[j].session < as_of:
                held = src[j]
                j += 1
        else:
            # Period keys, NOT raw sessions. A naive `session <` comparison is
            # wrong at every period boundary, which is how the first version
            # of this disagreed with `cprs_in_force` on 112 of 120 cases.
            target = period_key(as_of, interval)
            while (j < len(src) and src[j].session <= as_of
                   and period_key(src[j].session, interval) < target):
                held = src[j]
                j += 1
        out.append(cpr_from(held) if held is not None else None)
    return out


def level_series(cache, symbol: str, window: list,
                 intervals: tuple[str, ...] = CPR_INTERVALS
                 ) -> dict[str, list[Cpr | None]]:
    """interval -> the CPR in force at EACH bar of `window`, same order.

    The bulk form of `cprs_in_force`, and it exists for one reason: calling
    that function per bar is unusably slow. Measured on a 300-bar daily
    window, one symbol:

        per-bar `cprs_in_force`   10,283 ms
        this                           38 ms

    `last_completed` rebuilds a filtered list of the whole source series on
    every call, so the per-bar form is quadratic in the history length. This
    walks each source series once.

    ### It must agree with `cprs_in_force`, bar for bar

    This is drawn on a chart beside the row that a scanner produced, so a
    discrepancy would not be a rendering bug - it would explain a row with a
    picture of levels the scanner never tested. The agreement is asserted
    directly, over real symbols on all three boards, by
    `test_chart.py::test_the_series_agrees_with_the_scanners_own_levels`.
    Prefer extending that test to trusting this docstring.

    A `None` entry means no finished period existed yet, which is the same
    refusal `cprs_in_force` makes by omitting the key.
    """
    return {interval: _step(cache.read(symbol, interval) or [], interval,
                            window)
            for interval in intervals}


def range_ranks(cache, symbol: str, as_of,
                intervals: tuple[str, ...] = CPR_INTERVALS,
                lookback: int = RANGE_LOOKBACK) -> dict[str, float]:
    """interval -> where the in-force period's RANGE sits among recent ones.

    0.0 means it was the narrowest period in the window and 1.0 the widest;
    0.2 means a fifth of them were narrower than it.

    ### Why this exists at all

    A CPR's width is not its period's width. The identity is

        TC - BC = |2C - H - L| / 3 = (2/3) x |close - range midpoint|

    so the CPR pinches to a point whenever the close lands mid-range, **however
    wide the period was**. Measured on the real cache: ANGELONE's week spanned
    6.18% - the median weekly range is 6.43% - and its CPR came out 200x
    narrower than the median, purely because the close finished 0.019% from the
    midpoint. `CPR/cprscan/indicator.py:36` states the same identity, and its
    CLI prints the measurement behind it: over 47,892 stock-days next-period
    trendiness is flat across every width quintile, so a narrow CPR "selects
    calm stocks, not coiled ones".

    So the narrow CPR panel promised consolidation and delivered
    midpoint-closes. Ranking the range alongside the width is what makes the
    name true.

    ### Why a rank and not a percentage

    Because "narrow" has no absolute meaning across intervals or symbols. The
    median range is 2.77% daily, 6.43% weekly and 14.42% monthly, so one
    threshold cannot serve all three - the flat 0.15% width cut had exactly that
    bug, catching 17.5% of daily CPRs but only 3.4% of monthly ones. A rank
    against the symbol's own recent periods is scale-free in both directions.

    An interval with fewer than `lookback` completed periods is absent from the
    result, and a scanner asking about it refuses - the same rule a missing
    average gets.

    `intervals` is a gate, like the one on `swing_highs_for`. Only one interval
    is ever ranked per board - weekly on the hourly board, monthly on the daily
    - and the weekly board has no narrow-CPR scanner at all, so ranking all
    three everywhere cost 1.4s there for a number nobody read.
    """
    out: dict[str, float] = {}
    for interval in intervals:
        bars = cache.read(symbol, interval)
        if not bars:
            continue
        i = _period_in_force(bars, interval, as_of)
        if i is None or i + 1 < lookback:
            continue
        window = bars[i + 1 - lookback:i + 1]
        # `Cpr.range_pct` rather than a second copy of (H - L) / C: one
        # definition of "how wide was that period", shared with the CLI.
        mine = cpr_from(bars[i]).range_pct
        narrower = sum(1 for b in window if cpr_from(b).range_pct < mine)
        out[interval] = narrower / (len(window) - 1)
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
          rank_intervals: tuple[str, ...] = (),
          market: Market = NSE,
          min_progress: float = 0.0) -> SymbolView | None:
    """Everything one scanner needs, or None when the symbol cannot be tested.

    `now` is passed in rather than read from the clock so a tick is
    reproducible and testable against a frozen time.

    `min_progress` only bites when `forming` is set: it is how far through its
    period the forming bar must be before it is worth reading. See
    `session.choose`. A bar that fails it yields None, which is the same
    "cannot be tested" this function already returns for a symbol with no
    history - so an immature preview produces an empty panel, not a wrong one.
    """
    bars = cache.read(symbol, timeframe)
    if not bars:
        return None

    bar, choice = choose(bars, timeframe, now, forming=forming, market=market,
                         min_progress=min_progress)
    if bar is None:
        return None

    # The chosen bar's index. `choose` returns a bar FROM `bars`, so this is a
    # lookup rather than a search for an equal value.
    i = next(k for k, b in enumerate(bars) if b.ts == bar.ts)

    view = at_index(symbol, cache, bars, i, sma_periods=sma_periods,
                    choice=choice, rank_intervals=rank_intervals)
    armed = {side: level for side, by_session in (dow or {}).items()
             if (level := by_session.get(bar.session)) is not None}

    return replace(
        view, dow=armed,
        # Both keyed by the bar's own timestamp, so a forming bar gets what was
        # knowable before IT and a completed bar gets what was knowable before
        # IT - never each other's.
        swing_high=(swing_highs or {}).get(bar.ts),
        reclaim=(reclaims or {}).get(bar.ts),
        # No `rank_intervals`: freshness re-tests the price-vs-level
        # conditions only, and a narrow-CPR scanner is structural, so it is
        # never dated and never reads the prior view's ranks. Ranking it
        # anyway doubled the walk for a number nobody looks at.
        prior_session=(prior_session_view(symbol, cache, bars, i,
                                          sma_periods=sma_periods,
                                          choice=choice)
                       if with_prior_session else None),
    )


def at_index(symbol: str, cache, bars: list, i: int, *,
             sma_periods: tuple[int, ...], choice,
             rank_intervals: tuple[str, ...] = ()) -> SymbolView:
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
                      range_ranks=range_ranks(cache, symbol, bar.session,
                                              rank_intervals),
                      smas=smas,
                      prev_close=upto[-2].close if len(upto) > 1 else None)


def prior_session_view(symbol: str, cache, bars: list, i: int, *,
                       sma_periods: tuple[int, ...], choice,
                       rank_intervals: tuple[str, ...] = ()
                       ) -> SymbolView | None:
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
                            sma_periods=sma_periods, choice=choice,
                            rank_intervals=rank_intervals)
    return None
