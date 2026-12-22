"""The scanners, declared as data, and the one function that evaluates them.

### Why data and not thirty functions

The requested list is thirty lines, but it is five conditions recombined. Each
line is "price on a given side of some CPRs and some moving averages, read off
either the closed or the forming candle". Written as thirty functions that is
thirty places for a typo to hide; written as thirty rows it is a table you can
read against the original list and check.

### Separate above_ and below_ sets

The obvious shape — one `smas=(20, 50, 200)` tuple — cannot express the weekly
timeframe, which asks for "above 20, below 50" and, separately, "above 50,
below 200". A single tuple says which averages matter but not which side of
each the price must sit on, so those rows would have been quietly
unrepresentable. Splitting the sets covers all three timeframes, and
`UNDERMONTH` ("above daily and weekly CPR but still below monthly") falls out
of the same shape through `below_cprs`.

### The barrier

A scanner names several conditions but only one binds: whichever level is
hardest to clear. That idea is lifted from `cprscan.swing`, and it matters for
reading the output — a name needing 0.2% to clear its weekly TC is a different
proposition from one needing 8% to clear its 200 SMA.

    long  : barrier = MAX(every level that must be exceeded)
    short : barrier = MIN(every level that must be undercut)

`distance_pct` is signed from the trade's point of view: positive means the
condition is met by that margin, and for an ABOUT_TO_CLOSE scanner it says how
much room there is before the close could take it back.

### A missing level is a refusal

If a scanner asks about the monthly CPR and the monthly period is still
forming, or about the 200 SMA on a symbol with 150 bars, the scanner does not
fire. It does not fire on the remaining conditions either. Admitting those
would mix tested and untested names into one list, which is the failure an
explicit condition set is meant to prevent.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import Enum

from . import llcrc
from .boards import FOREX_BOARD
from .session import DAILY, HOURLY, MONTHLY, WEEKLY


class Side(str, Enum):
    LONG = "bullish"
    SHORT = "bearish"
    NEUTRAL = "neutral"       # narrow CPR and squeeze: direction-free

    @property
    def dow(self) -> str:
        """The same side in `dowbreak.structure`'s vocabulary.

        Translated here rather than at each call site so the two spellings meet
        in exactly one place.
        """
        if self is Side.NEUTRAL:
            raise ValueError("a Dow level is always directional")
        return "long" if self is Side.LONG else "short"


class Mode(str, Enum):
    CLOSED = "closed"                 # read the last COMPLETED candle
    ABOUT_TO_CLOSE = "about_to_close"  # read the candle still forming

    @property
    def forming(self) -> bool:
        return self is Mode.ABOUT_TO_CLOSE


@dataclass(frozen=True, slots=True)
class Scanner:
    id: str
    timeframe: str
    side: Side
    label: str
    above_cprs: tuple[str, ...] = ()
    below_cprs: tuple[str, ...] = ()
    above_smas: tuple[int, ...] = ()
    below_smas: tuple[int, ...] = ()
    # CPRs price has NOT yet cleared, in this scanner's direction — the levels
    # still ahead of the trade. For a long that is "close <= TC", for a short
    # "close >= BC". Distinct from `below_cprs`, which means below the whole
    # range; see `_required`.
    short_of_cprs: tuple[str, ...] = ()

    # --- structural conditions ------------------------------------------- #
    # These ask about the LEVELS rather than about where price sits relative
    # to them, so they are checked separately and cannot produce a barrier.

    # "Narrow CPR": the named interval's CPR is tighter than max_width_pct of
    # its originating close AND its period's range ranks in the bottom
    # max_range_rank of the last twenty.
    #
    # Both, because the width alone does not mean what it reads as. TC - BC is
    # (2/3)|close - range midpoint|, so a CPR collapses to a point whenever the
    # close finishes mid-range however wide the period was - which is why the
    # labels below say "closed near the middle of its range" rather than
    # "quiet". The rank is what makes the narrow CPR panel mean a tight
    # PERIOD rather than a close that happened to land mid-range.
    # See `levels.range_ranks` for the measurement, and note that CPR's own CLI
    # reports a narrow CPR "selects calm stocks, not coiled ones".
    #
    # 1.0 on max_range_rank admits every range, which is what the old behaviour
    # was; it is not a default any scanner should keep.
    narrow_cpr: str = ""
    max_width_pct: float = 0.0
    max_range_rank: float = 1.0

    # "Tight picture" / squeeze: the named CPR's two edges and every SMA below
    # all sit within max_cluster_pct of the lowest of them, AND price is inside
    # that band. Lifted from swing.py, which measures exactly these five levels.
    squeeze_cpr: str = ""
    squeeze_smas: tuple[int, ...] = ()
    max_cluster_pct: float = 0.0

    # --- Swing-high breakout ----------------------------------------------- #
    # "Break the last swing high, on a marubozu." Two conditions that the
    # above_/below_ sets cannot express, for two different reasons.
    #
    # The LEVEL can be expressed - it is one more thing price must be above -
    # so `_required` adds it and the usual barrier arithmetic picks it up. What
    # cannot be is the other half: that the break is NEW (the previous bar was
    # still under the same level) and that the breaking candle has a body. Both
    # are properties of a bar rather than of a level, so they are checked in
    # `_swing_break_ok` after the level tests pass.
    swing_breakout: bool = False
    # Minimum bullish body as a fraction of the bar's range. 1.0 is a candle
    # with no wick at all; 0.7 is the strictness `stack_backtest` measured.
    min_body_frac: float = 0.0
    # Pivot half-width, in bars of THIS scanner's own timeframe.
    swing_strength: int = 3

    # --- LL CRC: the lower-low reclaim --------------------------------------- #
    # "" | "triggered" | "armed". The pattern comes from LLReclaim's engine via
    # `llcrc.py`; this field only says which end of it the list wants.
    #
    #   triggered  the final Close is in - the pattern completed on this bar
    #   armed      the Retest is in and the trigger close has not happened yet
    #
    # Combines freely with the CPR and SMA sets, which is the whole of the
    # second requested scanner: LL CRC plus "above everything".
    llcrc: str = ""
    # The reclaim close must clear the LL candle's high by at least this much,
    # in percent of the level, and the LL candle must have traded above its own
    # open.
    #
    # Both exist because "closed through the high" is satisfied by a single
    # tick. PRESTIGE armed on the hourly board on 2026-12-21 with a close of
    # 1650.60 against a 1649.50 trigger - 1.10 points, 0.067% - on a gap-down
    # bar that opened AT its high, so nothing had ever traded through the price
    # being reclaimed. It was reported as a bug from the UI and it was not one:
    # the engine and the adapter are both faithful, and `llr.py scan` agrees
    # with them. The list was simply admitting noise.
    #
    # Across the hourly history the median armed setup clears by 0.565% and the
    # bottom quartile by under 0.230%; the daily median is 1.977%. The pattern's
    # measured edge (+0.228 R, t = +4.11) is a DAILY result, which is most of
    # why the hourly board needed this and the daily one barely notices it.
    #
    # 0.3 is a judgement, not a measured optimum - LLReclaim's backtest can
    # settle it and has not been asked to. Said plainly here so nobody reads it
    # as tuned.
    min_breach_pct: float = 0.0
    require_ll_upper_wick: bool = False

    # --- Dow structure ---------------------------------------------------- #
    # Neither of the two kinds above. The level comes from `dowbreak.structure`
    # — the most recent confirmed swing high while a daily downtrend holds, or
    # the swing low while an uptrend does — so it is directional and it DOES
    # produce a barrier, but it is not a CPR or an average and the registry
    # cannot name it as a number. `dow=True` says "ask the view for it".
    dow: bool = False

    # --- freshness: the EVENT, not the state ------------------------------- #
    # How many sessions ago the breakout may have begun. NEGATIVE disables the
    # check; 0 is a real setting meaning "it began in the session being
    # scanned", which is why it cannot double as the off switch - the same
    # convention, for the same reason, as `SwingParams.fresh_sessions` in
    # CPR/cprscan/swing.py.
    #
    # Without this, "closed above every CPR and SMA" is a question about where
    # price IS, so a name that crossed on Monday is still on Wednesday's list.
    # The board exists to report the crossing. See `_is_fresh`.
    fresh_sessions: int = -1

    mode: Mode = Mode.CLOSED
    group: str = ""

    @property
    def sma_periods(self) -> tuple[int, ...]:
        return tuple(sorted(set(self.above_smas) | set(self.below_smas)
                            | set(self.squeeze_smas)))

    @property
    def cpr_intervals(self) -> tuple[str, ...]:
        named = set(self.above_cprs) | set(self.below_cprs) \
            | set(self.short_of_cprs)
        named.update(i for i in (self.narrow_cpr, self.squeeze_cpr) if i)
        return tuple(sorted(named))

    @property
    def has_structural(self) -> bool:
        return bool(self.narrow_cpr or self.squeeze_cpr)

    @property
    def has_directional(self) -> bool:
        return bool(self.above_cprs or self.below_cprs or self.short_of_cprs
                    or self.above_smas or self.below_smas)

    @property
    def is_dow(self) -> bool:
        """True when the Dow level is this scanner's whole test.

        Combining `dow` with CPR or SMA conditions is not supported and no
        scanner asks for it: the Dow setup is a statement about structure, and
        bolting an average onto it would make a list whose name no longer says
        what it contains.
        """
        return self.dow and not (self.has_structural or self.has_directional)

    @property
    def is_structural(self) -> bool:
        """True when this scanner's ONLY tests are about the levels themselves.

        Those scanners are direction-free — a narrow range is narrow and a
        cluster is tight whichever way you intend to trade it — so they appear
        ONCE rather than mirrored per side, or the counts double-count.

        Both halves matter. A scanner with no conditions at all has nothing
        structural either, so it must fall through to the directional path and
        be refused there, rather than being treated as a structural hit with no
        measurement to report.
        """
        return self.has_structural and not self.has_directional


@dataclass(frozen=True, slots=True)
class Hit:
    symbol: str
    scanner_id: str
    close: float
    barrier: float
    barrier_name: str
    # The number the list is ordered by, ASCENDING, and what it means. One sort
    # serves all three scanner kinds because smallest is most interesting in
    # every case, but it does not mean the same thing in each, so the name
    # travels with the number rather than being assumed by the reader:
    #
    #   clear by  - % past the binding level. Smallest = just crossed, stop
    #               still close behind, move still ahead.
    #   width     - TC to BC as % of close. Smallest = the close finished
    #               nearest the middle of its period's range. NOT "tightest
    #               coil": the range rank is the condition that says that, and
    #               a narrow CPR panel now requires both.
    #   spread    - the level cluster's span. Smallest = most compressed.
    distance_pct: float
    metric_name: str = "clear by"
    bar_label: str = ""

    @property
    def as_row(self) -> dict:
        return {"symbol": self.symbol, "close": round(self.close, 2),
                "barrier": round(self.barrier, 2),
                "barrier_name": self.barrier_name,
                "distance_pct": round(self.distance_pct, 2),
                "metric_name": self.metric_name,
                "bar": self.bar_label}


class Test(str, Enum):
    """How price must sit relative to a level.

    `ABOVE`/`BELOW` are strict — touching a level is not clearing it. The two
    `NOT_` forms are their negations and therefore allow equality, which is not
    a detail: `swing.py` writes "short of the monthly" as
    `not side.beyond(close, tc)`, so a close sitting exactly on the monthly TC
    has NOT cleared it and still counts.
    """

    ABOVE = "above"
    BELOW = "below"
    NOT_ABOVE = "not_above"      # close <= level: the level is still ahead
    NOT_BELOW = "not_below"      # close >= level: has not broken down through

    @property
    def is_upside(self) -> bool:
        """Does satisfying this test put price on the high side of the level?"""
        return self in (Test.ABOVE, Test.NOT_BELOW)

    def holds(self, close: float, level: float) -> bool:
        if self is Test.ABOVE:
            return close > level
        if self is Test.BELOW:
            return close < level
        if self is Test.NOT_ABOVE:
            return close <= level
        return close >= level


def _required(scanner: Scanner, view) -> list[tuple[str, float, Test]] | None:
    """(name, level, test) for every condition, or None if any is unknowable.

    Assembled from four contributors rather than inline, so each one can be
    read against the condition it expresses. None from ANY of them propagates:
    a scanner that asks about a level which does not exist yet refuses
    outright, and does not fall back to the conditions that do exist.
    """
    parts: list[list[tuple[str, float, Test]] | None] = [
        _cpr_conditions(scanner, view),
        _sma_conditions(scanner, view),
        _structure_conditions(scanner, view),
    ]
    out: list[tuple[str, float, Test]] = []
    for part in parts:
        if part is None:
            return None
        out.extend(part)
    return out or None


def _cpr_conditions(scanner: Scanner, view
                    ) -> list[tuple[str, float, Test]] | None:
    """The three CPR sets, or None when a named CPR does not exist yet."""
    out: list[tuple[str, float, Test]] = []

    for interval in scanner.above_cprs:
        cpr = view.cpr(interval)
        if cpr is None:
            return None
        # "Above the CPR" means above the whole range, which is its top edge.
        # TC and BC are labelled by value in cprscan, so TC is the top.
        out.append((f"{_short(interval)} TC", cpr.tc, Test.ABOVE))

    for interval in scanner.below_cprs:
        cpr = view.cpr(interval)
        if cpr is None:
            return None
        out.append((f"{_short(interval)} BC", cpr.bc, Test.BELOW))

    # "Short of" is NOT the same as "below", and conflating them is a real bug
    # rather than a shade of meaning. Below the monthly CPR means below its
    # BOTTOM edge — below the whole range. Short of the monthly CPR means it has
    # not cleared the TOP edge, so anywhere beneath that counts, including
    # inside the range. Measured on the F&O list at 13:15 on 18-Dec: the wrong
    # reading matched 0 long names and 3 short ones; the right one, 5 and 7.
    for interval in scanner.short_of_cprs:
        cpr = view.cpr(interval)
        if cpr is None:
            return None
        if scanner.side is Side.SHORT:
            out.append((f"{_short(interval)} BC", cpr.bc, Test.NOT_BELOW))
        else:
            out.append((f"{_short(interval)} TC", cpr.tc, Test.NOT_ABOVE))

    return out


def _sma_conditions(scanner: Scanner, view
                    ) -> list[tuple[str, float, Test]] | None:
    """The two SMA sets, or None while any named average is still warming up."""
    out: list[tuple[str, float, Test]] = []

    for period in scanner.above_smas:
        v = view.smas.get(period)
        if v is None:
            return None
        out.append((f"SMA{period}", v, Test.ABOVE))

    for period in scanner.below_smas:
        v = view.smas.get(period)
        if v is None:
            return None
        out.append((f"SMA{period}", v, Test.BELOW))

    return out


def _structure_conditions(scanner: Scanner, view
                          ) -> list[tuple[str, float, Test]] | None:
    """Levels that come from price structure rather than from a formula.

    The swing high and the LL reclaim trigger. Both are ordinary
    price-vs-level conditions once the level is known; what makes them
    different is that the level may not be knowable at all, in which case a
    scanner that asked for it refuses.
    """
    out: list[tuple[str, float, Test]] = []

    if scanner.swing_breakout:
        if view.swing_high is None:
            return None
        out.append(("swing high", view.swing_high, Test.ABOVE))

    if scanner.llcrc:
        reclaim = view.reclaim
        if reclaim is None:
            return None
        # Triggered means price has closed THROUGH the LL candle's high; armed
        # means the retest is in and that close has not happened yet, so the
        # level is still ahead. Same level, opposite side of it.
        test = Test.ABOVE if scanner.llcrc == llcrc.TRIGGERED else Test.NOT_ABOVE
        out.append(("LL reclaim trigger", reclaim.trigger_level, test))

    return out


def _llcrc_ok(scanner: Scanner, view) -> bool:
    """The part of LL CRC that is not a price-vs-level test.

    ### Triggered has to mean "triggered HERE"

    `state is TRIGGERED` stays true for as long as the setup sits in that
    state, so listing on the state alone would relist a name every bar. The
    engine already answers the right question: a `Signal` is stamped to the bar
    after whose close the engine KNEW, and `llcrc.py` records that as
    `triggered_here`. Same inflation the Dow and swing-break scanners each
    guard against, same fix.

    ### Armed has to be RETESTED specifically

    `Test.NOT_ABOVE` alone would also admit PIVOT_MARKED and BREACHED - setups
    that have not completed the R of CRC. Those are real and `llr.py scan`
    lists them, but they are a different list from "the retest is in and only
    the close is missing", and merging them would put names under a heading
    that does not describe them.
    """
    if not scanner.llcrc:
        return True
    reclaim = view.reclaim
    if reclaim is None:
        return False
    if not _break_is_real(scanner, reclaim):
        return False
    if scanner.llcrc == llcrc.TRIGGERED:
        return bool(reclaim.triggered_here)
    return reclaim.is_armed


def _break_is_real(scanner: Scanner, reclaim) -> bool:
    """Was the LL candle's high actually taken, or merely touched?

    Checked for both states. An armed setup has breached by definition - the
    engine required a close above the level to reach RETESTED - so the only
    question left is by HOW MUCH, and `Reclaim.breach_pct` answers it from
    closes up to the stamped bar only.
    """
    if scanner.min_breach_pct > 0 and \
            reclaim.breach_pct < scanner.min_breach_pct:
        return False
    return not (scanner.require_ll_upper_wick
                and not reclaim.ll_traded_above_open)


def _conditions_hold(scanner: Scanner, view) -> bool | None:
    """Do every one of this scanner's price-vs-level conditions hold on `view`?

    None when any level is unknowable, which every caller reads as a refusal
    rather than as a verdict. Extracted so `evaluate` and `_is_fresh` share one
    definition of "the conditions hold" - two copies would be two chances for
    the live board and the freshness gate to disagree about what the scanner
    even asks.
    """
    conditions = _required(scanner, view)
    if conditions is None:
        return None
    return all(test.holds(view.close, level) for _, level, test in conditions)


def _is_fresh(scanner: Scanner, view) -> bool:
    """Did this breakout begin in the session being scanned?

    The conditions hold now - `evaluate` has already checked that. The question
    here is whether they ALSO held at the close of the previous session. If
    they did, the crossing is old news and the name has been sitting where it
    crossed.

    Measured against the prior session's OWN averages and OWN CPRs, which is
    the whole reason `prior_session` is a view rather than a number. See
    `levels.prior_session_view` for the two bugs that shape this.

    Refuses when the answer is unknowable - no prior session in the series, or
    an average that had not formed yet. "Cannot tell" is not "must be new": a
    symbol whose 200 SMA only just formed would otherwise appear as a fresh
    breakout on every board at once.
    """
    if scanner.fresh_sessions < 0:
        return True
    prior = view.prior_session
    if prior is None:
        return False
    held = _conditions_hold(scanner, prior)
    if held is None:
        return False
    return not held


def _llcrc_hit(scanner: Scanner, view) -> Hit:
    """A hit whose headline level is the reclaim trigger, not the barrier.

    A deliberate override of `evaluate`'s `max(exceeded)`, and the reason is
    worth stating: on the stack-filtered variants the 200 SMA is usually the
    highest level cleared, so the generic barrier logic would report the
    average and bury the reclaim level — the one number these panels exist to
    show. The CPR and SMA conditions are still fully TESTED; they just do not
    get to name the row.

    `clear by` when the close is already through the level, `room to` when it
    is still ahead, so the column header says which without the reader having
    to know the scanner.
    """
    reclaim = view.reclaim
    level = reclaim.trigger_level
    triggered = scanner.llcrc == llcrc.TRIGGERED
    distance = abs(view.close - level) / view.close * 100.0
    return Hit(symbol=view.symbol, scanner_id=scanner.id, close=view.close,
               barrier=level, barrier_name="LL reclaim trigger",
               distance_pct=distance,
               metric_name="clear by" if triggered else "room to",
               bar_label=view.choice.label)


def _short(interval: str) -> str:
    return {DAILY: "daily", WEEKLY: "weekly", MONTHLY: "monthly"}.get(
        interval, interval)


def _narrow(scanner: Scanner, view) -> tuple[float, float] | None:
    """(width_pct, the CPR's top edge), or None when it is not narrow enough.

    TWO conditions, and the second is not decoration. Width comes from
    `Cpr.width_pct`, which is `(TC - BC) / close * 100` — a percentage, so one
    threshold means the same on a Rs 100 stock and a Rs 25,000 one. Not
    recomputed here: the identity `TC - BC = 2|C - mid|/3` is not obvious, and a
    second derivation of it would be a second chance to get it wrong.

    That identity is also why the width is not enough on its own. It says the
    close landed near the middle of the period, which a wide period does as
    readily as a tight one: BOSCHLTD's week of 14 Dec spanned 3.28% and its
    three CPR levels came out identical to the paisa. So the period's range must
    ALSO rank in the bottom `max_range_rank` of the last twenty - see
    `levels.range_ranks`.

    A missing rank is a refusal, not a pass: a symbol with under twenty
    completed periods has nothing to be narrow relative to.
    """
    cpr = view.cpr(scanner.narrow_cpr)
    if cpr is None:
        return None
    width = cpr.width_pct
    if width > scanner.max_width_pct:
        return None
    rank = view.range_ranks.get(scanner.narrow_cpr)
    if rank is None or rank > scanner.max_range_rank:
        return None
    return width, cpr.tc


def _squeeze(scanner: Scanner, view) -> tuple[float, float, float] | None:
    """(spread_pct, band low, band high), or None when it is not squeezed.

    The same five levels `swing.py` measures: the CPR's two edges and the three
    SMAs. Price must sit INSIDE the band — a cluster price has already left is
    a breakout that happened, not a coil waiting to.
    """
    cpr = view.cpr(scanner.squeeze_cpr)
    if cpr is None:
        return None
    levels = [cpr.tc, cpr.bc]
    for period in scanner.squeeze_smas:
        value = view.smas.get(period)
        if value is None:
            return None
        levels.append(value)

    lo, hi = min(levels), max(levels)
    if lo <= 0:
        return None
    spread = (hi - lo) / lo * 100.0
    if spread > scanner.max_cluster_pct:
        return None
    if not lo <= view.close <= hi:
        return None
    return spread, lo, hi


def body_fraction(bar) -> float | None:
    """Bullish body as a fraction of the bar's range, or None if not bullish.

    1.0 is a candle with no wick at all - opened at its low, closed at its
    high. A marubozu is this fraction at or above some threshold.

    A bar with zero range returns None rather than 1.0. Real data does contain
    such bars, on frozen or untraded sessions, and dividing by zero range would
    call the flattest possible candle a perfect marubozu - the exact opposite
    of what the pattern means.
    """
    span = bar.high - bar.low
    if span <= 0:
        return None
    body = bar.close - bar.open
    if body <= 0:
        return None            # bearish or doji: not a bullish marubozu
    return body / span


def _swing_break_ok(scanner: Scanner, view) -> bool:
    """The two bar-shaped conditions `_required` could not express.

    ### The break has to be new

    `close > swing high` alone would report every name that has ever taken its
    last swing high and kept going, so a stock that broke out in November and
    trended all December would sit on the list for weeks. The previous bar of
    this timeframe must therefore still have been under the SAME level.

    This is `_dow_hit`'s rule, and it needs no tunable freshness window for the
    same reason: the schedule reads every completed candle exactly once, so a
    break is reported on the tick that first sees it and not again.

    A symbol with no previous bar is refused rather than admitted. One bar of
    history cannot show that a level was broken on this one.

    ### The candle has to have a body

    A marubozu is the whole point of the request - the break should be
    decisive, not a wick poking through. Measured on the chosen bar, which for
    these scanners is always a completed one.
    """
    if not scanner.swing_breakout:
        return True
    level = view.swing_high
    if level is None:
        return False
    if view.prev_close is None or view.prev_close > level:
        return False
    frac = body_fraction(view.bar)
    return frac is not None and frac >= scanner.min_body_frac


def _dow_hit(scanner: Scanner, view) -> Hit | None:
    """A Dow reversal that happened on THIS bar, or None.

    ### The break has to be new

    `broken_by(close)` alone would report every name that has ever taken its
    armed level and kept going, so a stock that broke out in November and
    trended all December would sit on the list for weeks. That is the same
    inflation `structure.py`'s disarm rule exists to stop — "be long an uptrend"
    wearing a setup's name — only in list form instead of trade-count form.

    So the previous bar of this timeframe must still have been on the other
    side of the SAME level. No tunable freshness window is needed, because the
    schedule reads every completed candle exactly once: the 10:15 hourly bar is
    read by the 11:10 tick and by no other, so a break is reported once, on the
    tick that first sees it. Earlier breaks stay in the persisted run history
    rather than padding today's board.
    """
    level = view.dow.get(scanner.side.dow)
    if level is None:
        return None                 # nothing armed: no trend, or still warming
    if not level.broken_by(view.close):
        return None
    if view.prev_close is not None and level.broken_by(view.prev_close):
        return None                 # already through it last bar - not news

    name = "Dow swing high" if scanner.side is Side.LONG else "Dow swing low"
    trigger = level.trigger
    distance = abs(view.close - trigger) / view.close * 100.0
    return Hit(symbol=view.symbol, scanner_id=scanner.id, close=view.close,
               barrier=trigger, barrier_name=name, distance_pct=distance,
               bar_label=view.choice.label)


def evaluate(scanner: Scanner, view) -> Hit | None:
    """Does `scanner` fire on `view`? The barrier comes back with the hit."""
    close = view.close

    if scanner.is_dow:
        return _dow_hit(scanner, view)

    # Structural conditions first: they are cheaper than the level comparisons
    # and, for a direction-free scanner, they are the whole test.
    width = band = None
    if scanner.narrow_cpr:
        width = _narrow(scanner, view)
        if width is None:
            return None
    if scanner.squeeze_cpr:
        band = _squeeze(scanner, view)
        if band is None:
            return None

    if scanner.is_structural:
        return _structural_hit(scanner, view, width, band)

    conditions = _required(scanner, view)
    if conditions is None:
        return None
    if not all(test.holds(close, level) for _, level, test in conditions):
        return None

    # Checked after the levels, not before: both of its tests are about this
    # candle, and a candle shape means nothing on a name that failed the stack.
    if not _swing_break_ok(scanner, view):
        return None
    if not _llcrc_ok(scanner, view):
        return None

    # Last, because it re-evaluates the conditions above against an earlier
    # bar: no point dating a breakout on a name that has not broken out.
    if not _is_fresh(scanner, view):
        return None

    # The reclaim lists name their own row - see `_llcrc_hit`.
    if scanner.llcrc:
        return _llcrc_hit(scanner, view)

    return _barrier_hit(scanner, view, conditions)


def _barrier_hit(scanner: Scanner, view, conditions) -> Hit:
    """The hit for an ordinary price-vs-level scanner.

    The binding condition is the hardest to have cleared: the highest level
    price got above, or the lowest it got below.

    Only the STRICT tests are candidates. A level price has merely not
    reached — "short of the monthly" — was never cleared, so naming it the
    barrier would report a level the trade has not passed as though it had.
    """
    close = view.close
    exceeded = [(n, v) for n, v, t in conditions if t is Test.ABOVE]
    undercut = [(n, v) for n, v, t in conditions if t is Test.BELOW]
    if exceeded:
        name, barrier = max(exceeded, key=lambda x: x[1])
        distance = (close - barrier) / close * 100.0
    elif undercut:
        name, barrier = min(undercut, key=lambda x: x[1])
        distance = (barrier - close) / close * 100.0
    else:
        # Every condition is a "still ahead" one, so nothing was cleared. The
        # nearest pending level is the whole claim the scanner is making.
        name, barrier, _ = min(conditions, key=lambda c: abs(c[1] - close))
        return Hit(symbol=view.symbol, scanner_id=scanner.id, close=close,
                   barrier=barrier, barrier_name=name,
                   distance_pct=abs(barrier - close) / close * 100.0,
                   metric_name="room to", bar_label=view.choice.label)

    return Hit(symbol=view.symbol, scanner_id=scanner.id, close=close,
               barrier=barrier, barrier_name=name,
               distance_pct=distance, bar_label=view.choice.label)


def _structural_hit(scanner: Scanner, view, width, band) -> Hit:
    """A hit for a scanner with no price-vs-level test.

    There is no barrier to report, so the headline number is the structural
    measurement itself — the width or the spread — and `metric_name` says
    which. A squeeze that is ALSO narrow reports the spread, because the
    cluster is the larger claim and contains the CPR anyway.
    """
    if band is not None:
        spread, lo, hi = band
        return Hit(symbol=view.symbol, scanner_id=scanner.id, close=view.close,
                   barrier=hi, barrier_name=f"{_short(scanner.squeeze_cpr)} "
                                            f"cluster {lo:.2f}-{hi:.2f}",
                   distance_pct=spread, metric_name="spread",
                   bar_label=view.choice.label)

    width_pct, top = width
    return Hit(symbol=view.symbol, scanner_id=scanner.id, close=view.close,
               barrier=top, barrier_name=f"{_short(scanner.narrow_cpr)} TC",
               distance_pct=width_pct, metric_name="width",
               bar_label=view.choice.label)


# --------------------------------------------------------------------------- #
# The hourly board, complete.
#
# Eleven scanners, not twelve: narrow CPR and squeeze are direction-free and
# appear ONCE each rather than mirrored per side. The requested list has "tight
# picture" under both bullish and bearish; mirroring it would report the same
# names twice and make the counts lie. `swing.py` already says so and computes
# the squeeze once.
#
# Daily and weekly follow the same shape; Dow breakout and breakdown need
# structure levels and come after.
# --------------------------------------------------------------------------- #

ALL_CPRS = (DAILY, WEEKLY, MONTHLY)
STACK = (20, 50, 200)

# Groups, so the UI sections match the list these came from.
G_FULL = "Full stack"
G_BAND = "Band"
G_UNDER = "Short of the monthly"
# Two groups, not one. These shared a heading until the narrow CPR fix showed
# why that was the problem: a CPR's width says where the close landed, and a
# squeeze measures a cluster of five levels. Naming them separately keeps each
# panel's heading to what it actually tests.
G_NARROW_CPR = "Narrow CPR"
G_SQUEEZE = "Squeeze"

# A period counts as tight when its range is narrower than four fifths of the
# last twenty of its own kind - the bottom quintile. A rank rather than a
# percentage because the median range is 2.77% daily, 6.43% weekly and 14.42%
# monthly: no single number is "narrow" on all three, and the flat 0.15% width
# cut had exactly that bug. See `levels.range_ranks`.
NARROW_RANGE_RANK = 0.20
G_DOW = "Dow reversal"

SCANNERS: tuple[Scanner, ...] = (
    # --- 1. the full stack, both sides, closed and about to close --------- #
    Scanner(
        id="h_bull_full",
        timeframe=HOURLY, side=Side.LONG, group=G_FULL,
        label="Closed above daily, weekly and monthly CPR and above 20/50/200 SMA",
        above_cprs=ALL_CPRS, above_smas=STACK),

    Scanner(
        id="h_bear_full",
        timeframe=HOURLY, side=Side.SHORT, group=G_FULL,
        label="Closed below daily, weekly and monthly CPR and below 20/50/200 SMA",
        below_cprs=ALL_CPRS, below_smas=STACK),

    Scanner(
        id="h_bull_full_atc",
        timeframe=HOURLY, side=Side.LONG, group=G_FULL,
        label="About to close above daily, weekly and monthly CPR and "
              "above 20/50/200 SMA",
        above_cprs=ALL_CPRS, above_smas=STACK,
        mode=Mode.ABOUT_TO_CLOSE),

    Scanner(
        id="h_bear_full_atc",
        timeframe=HOURLY, side=Side.SHORT, group=G_FULL,
        label="About to close below daily, weekly and monthly CPR and "
              "below 20/50/200 SMA",
        below_cprs=ALL_CPRS, below_smas=STACK,
        mode=Mode.ABOUT_TO_CLOSE),

    # --- 2. the band: fast averages cleared, the slow one not ------------- #
    # Deliberately no CPR condition - the requested line asks only about the
    # averages. CPR's own `below_200` filter additionally requires the weekly
    # CPR, which makes it a strict subset of this one; the parity test asserts
    # exactly that containment.
    Scanner(
        id="h_bull_below200",
        timeframe=HOURLY, side=Side.LONG, group=G_BAND,
        label="Closed above 20 and 50 SMA but still below the 200",
        above_smas=(20, 50), below_smas=(200,)),

    Scanner(
        id="h_bear_above200",
        timeframe=HOURLY, side=Side.SHORT, group=G_BAND,
        label="Closed below 20 and 50 SMA but still above the 200",
        below_smas=(20, 50), above_smas=(200,)),

    # --- 3. past the weekly, short of the monthly ------------------------- #
    # The room-to-run case: everything weekly is cleared but the monthly CPR is
    # still ahead, so the move has a defined level left to travel to. The
    # backtest found the monthly CPR works as a TARGET (gated mth_r2 went from
    # -0.002 to +0.353 once price was actually below it) while gating entries
    # on it bought nothing - which is precisely what this scanner expresses.
    Scanner(
        id="h_bull_undermonth",
        timeframe=HOURLY, side=Side.LONG, group=G_UNDER,
        label="Closed above daily and weekly CPR and 20/50/200 SMA, but still "
              "below the monthly CPR",
        above_cprs=(DAILY, WEEKLY), short_of_cprs=(MONTHLY,),
        above_smas=STACK),

    Scanner(
        id="h_bear_overmonth",
        timeframe=HOURLY, side=Side.SHORT, group=G_UNDER,
        label="Closed below daily and weekly CPR and 20/50/200 SMA, but still "
              "above the monthly CPR",
        below_cprs=(DAILY, WEEKLY), short_of_cprs=(MONTHLY,),
        below_smas=STACK),

    # --- 4. narrow CPR and squeeze: direction-free, listed once ---------- #
    Scanner(
        id="h_narrow_weekly_cpr",
        timeframe=HOURLY, side=Side.NEUTRAL, group=G_NARROW_CPR,
        label="Narrow weekly CPR - a tight week that closed near its middle",
        narrow_cpr=WEEKLY, max_width_pct=0.15, max_range_rank=NARROW_RANGE_RANK),

    Scanner(
        id="h_squeeze",
        timeframe=HOURLY, side=Side.NEUTRAL, group=G_SQUEEZE,
        label="Tight picture - weekly CPR and 20/50/200 SMA converged, "
              "price inside them",
        squeeze_cpr=WEEKLY, squeeze_smas=STACK, max_cluster_pct=4.0),
)


# --------------------------------------------------------------------------- #
# The daily board.
#
# The same shapes on daily bars, which is a bigger change than it looks. The
# three SMA numbers mean very different things per timeframe:
#
#     200 hourly bars  ~ 28 sessions
#     200 daily bars   ~ 1 trading year
#
# They are different filters wearing the same name, and quoting one while the
# reader looks at the other is how a name reaches a list with its close below
# the average the reader can see. `levels.build` already computes averages on
# the timeframe's OWN bars, so nothing here needed generalising — but the
# interpretation does, which is why the labels say "daily".
#
# Checked before building: only 2 of 218 F&O symbols have fewer than 200 daily
# bars, and both were the `&` naming bug rather than thin history. So the daily
# 200 SMA is answerable for the whole universe.
#
# Narrow CPR appears ONCE per interval across the whole app, not once per board.
# A CPR's width is a property of the period that produced it and has nothing to
# do with which bars you are comparing against it, so `h_narrow_weekly_cpr` and
# a daily twin would return byte-identical lists. The requested list pairs them
# the same way: narrow WEEKLY on the hourly board, narrow MONTHLY on the daily.
# --------------------------------------------------------------------------- #

DAILY_SCANNERS: tuple[Scanner, ...] = (
    Scanner(
        id="d_bull_full",
        timeframe=DAILY, side=Side.LONG, group=G_FULL,
        label="Daily close above daily, weekly and monthly CPR and above "
              "20/50/200 daily SMA",
        above_cprs=ALL_CPRS, above_smas=STACK),

    Scanner(
        id="d_bear_full",
        timeframe=DAILY, side=Side.SHORT, group=G_FULL,
        label="Daily close below daily, weekly and monthly CPR and below "
              "20/50/200 daily SMA",
        below_cprs=ALL_CPRS, below_smas=STACK),

    Scanner(
        id="d_bull_full_atc",
        timeframe=DAILY, side=Side.LONG, group=G_FULL,
        label="Today's candle about to close above daily, weekly and monthly "
              "CPR and above 20/50/200 daily SMA",
        above_cprs=ALL_CPRS, above_smas=STACK, mode=Mode.ABOUT_TO_CLOSE),

    Scanner(
        id="d_bear_full_atc",
        timeframe=DAILY, side=Side.SHORT, group=G_FULL,
        label="Today's candle about to close below daily, weekly and monthly "
              "CPR and below 20/50/200 daily SMA",
        below_cprs=ALL_CPRS, below_smas=STACK, mode=Mode.ABOUT_TO_CLOSE),

    Scanner(
        id="d_bull_below200",
        timeframe=DAILY, side=Side.LONG, group=G_BAND,
        label="Daily close above the 20 and 50 daily SMA but still below the 200",
        above_smas=(20, 50), below_smas=(200,)),

    Scanner(
        id="d_bear_above200",
        timeframe=DAILY, side=Side.SHORT, group=G_BAND,
        label="Daily close below the 20 and 50 daily SMA but still above the 200",
        below_smas=(20, 50), above_smas=(200,)),

    Scanner(
        id="d_bull_undermonth",
        timeframe=DAILY, side=Side.LONG, group=G_UNDER,
        label="Daily close above daily and weekly CPR and 20/50/200 daily SMA, "
              "but still short of the monthly CPR",
        above_cprs=(DAILY, WEEKLY), short_of_cprs=(MONTHLY,),
        above_smas=STACK),

    Scanner(
        id="d_bear_overmonth",
        timeframe=DAILY, side=Side.SHORT, group=G_UNDER,
        label="Daily close below daily and weekly CPR and 20/50/200 daily SMA, "
              "but still short of the monthly CPR",
        below_cprs=(DAILY, WEEKLY), short_of_cprs=(MONTHLY,),
        below_smas=STACK),

    Scanner(
        id="d_narrow_monthly_cpr",
        timeframe=DAILY, side=Side.NEUTRAL, group=G_NARROW_CPR,
        label="Narrow monthly CPR - a tight month that closed near its "
              "middle",
        narrow_cpr=MONTHLY, max_width_pct=0.15,
        max_range_rank=NARROW_RANGE_RANK),

    Scanner(
        id="d_squeeze",
        timeframe=DAILY, side=Side.NEUTRAL, group=G_SQUEEZE,
        label="Tight picture on the daily - monthly CPR and 20/50/200 daily "
              "SMA converged, price inside them",
        # Monthly rather than weekly, matching the narrow-CPR pairing: the level
        # worth measuring against is the one a timeframe above. On the hourly
        # board that is the weekly CPR, which also keeps it identical to
        # swing.py so the parity test means something.
        squeeze_cpr=MONTHLY, squeeze_smas=STACK, max_cluster_pct=4.0),
)

# --- the weekly board -------------------------------------------------------- #
#
# Two differences from the boards above, both from the request rather than from
# convenience:
#
# 1. The band is split into TWO rungs per side instead of one. Hourly and daily
#    ask for "above the 20 and 50, below the 200" — a single list. Weekly asks
#    for "above 20, below 50" and, separately, "above 50, below 200". On a
#    weekly chart a stock takes months to cross an average, so the two rungs are
#    different stages of the same recovery and collapsing them would lose the
#    distinction. This is the reason `above_smas`/`below_smas` are separate sets
#    rather than one ordered tuple: a single `smas=(20,50,200)` cannot say which
#    side of each the price must sit on, and the weekly rows would have been
#    unrepresentable.
#
# 2. No narrow-CPR scanner. Narrow is a property of a CPR, not of the board
#    reading it, and both CPRs worth pairing here are already taken: narrow
#    weekly sits on the hourly board and narrow monthly on the daily. A third
#    copy would be the same list under a different heading.
#
# The squeeze IS here, and is not a duplicate: `d_squeeze` measures the monthly
# CPR against DAILY averages, `w_squeeze` against weekly ones. A 200-week
# average is about four years of trend and a 200-day average about ten months,
# so the two select different stocks from the same level.
G_BAND_SLOW = "Band - above the 50"

WEEKLY_SCANNERS: tuple[Scanner, ...] = (
    Scanner(
        id="w_bull_full",
        timeframe=WEEKLY, side=Side.LONG, group=G_FULL,
        label="Weekly close above daily, weekly and monthly CPR and above "
              "20/50/200 weekly SMA",
        above_cprs=ALL_CPRS, above_smas=STACK),

    Scanner(
        id="w_bear_full",
        timeframe=WEEKLY, side=Side.SHORT, group=G_FULL,
        label="Weekly close below daily, weekly and monthly CPR and below "
              "20/50/200 weekly SMA",
        below_cprs=ALL_CPRS, below_smas=STACK),

    Scanner(
        id="w_bull_full_atc",
        timeframe=WEEKLY, side=Side.LONG, group=G_FULL,
        label="This week's candle about to close above daily, weekly and "
              "monthly CPR and above 20/50/200 weekly SMA",
        above_cprs=ALL_CPRS, above_smas=STACK, mode=Mode.ABOUT_TO_CLOSE),

    Scanner(
        id="w_bear_full_atc",
        timeframe=WEEKLY, side=Side.SHORT, group=G_FULL,
        label="This week's candle about to close below daily, weekly and "
              "monthly CPR and below 20/50/200 weekly SMA",
        below_cprs=ALL_CPRS, below_smas=STACK, mode=Mode.ABOUT_TO_CLOSE),

    # Rung one: reclaimed the fast average, the medium one still overhead.
    Scanner(
        id="w_bull_below50",
        timeframe=WEEKLY, side=Side.LONG, group=G_BAND,
        label="Weekly close above the 20 weekly SMA but still below the 50",
        above_smas=(20,), below_smas=(50,)),

    Scanner(
        id="w_bear_above50",
        timeframe=WEEKLY, side=Side.SHORT, group=G_BAND,
        label="Weekly close below the 20 weekly SMA but still above the 50",
        below_smas=(20,), above_smas=(50,)),

    # Rung two: past the medium average, the slow one still overhead.
    Scanner(
        id="w_bull_below200",
        timeframe=WEEKLY, side=Side.LONG, group=G_BAND_SLOW,
        label="Weekly close above the 50 weekly SMA but still below the 200",
        above_smas=(50,), below_smas=(200,)),

    Scanner(
        id="w_bear_above200",
        timeframe=WEEKLY, side=Side.SHORT, group=G_BAND_SLOW,
        label="Weekly close below the 50 weekly SMA but still above the 200",
        below_smas=(50,), above_smas=(200,)),

    Scanner(
        id="w_bull_undermonth",
        timeframe=WEEKLY, side=Side.LONG, group=G_UNDER,
        label="Weekly close above daily and weekly CPR and 20/50/200 weekly "
              "SMA, but still short of the monthly CPR",
        above_cprs=(DAILY, WEEKLY), short_of_cprs=(MONTHLY,),
        above_smas=STACK),

    Scanner(
        id="w_bear_overmonth",
        timeframe=WEEKLY, side=Side.SHORT, group=G_UNDER,
        label="Weekly close below daily and weekly CPR and 20/50/200 weekly "
              "SMA, but still short of the monthly CPR",
        below_cprs=(DAILY, WEEKLY), short_of_cprs=(MONTHLY,),
        below_smas=STACK),

    Scanner(
        id="w_squeeze",
        timeframe=WEEKLY, side=Side.NEUTRAL, group=G_SQUEEZE,
        label="Tight picture on the weekly - monthly CPR and 20/50/200 weekly "
              "SMA converged, price inside them",
        squeeze_cpr=MONTHLY, squeeze_smas=STACK, max_cluster_pct=4.0),
)

# --- Dow reversals ----------------------------------------------------------- #
#
# The one condition in the requested list that is neither a CPR nor an average.
# The level is the most recent CONFIRMED swing pivot while the daily structure
# holds — a swing high under a downtrend, a swing low under an uptrend — and
# `dowbreak.structure` has already shifted it one session, so a pivot confirmed
# at Wednesday's close is tradeable from Thursday and not before.
#
# On the HOURLY board that shift is the whole design: the structure is daily and
# the entry is hourly, which is what DowBreakout was built for. The DAILY board
# asks the same question of the daily close.
#
# No weekly board entry. The armed level comes from daily pivots, so a weekly
# scanner would compare a weekly close against a daily structure and report the
# same handful of names several days running under a heading that implies weekly
# structure. Weekly pivots would be a different indicator, not a third board.
#
# Only the long side is backtested, and only as a full strategy with stops and
# sizing (`DowBreakout/README.md`: +0.514 R in the first half of the data, +0.008
# in the second). The short side is a structural mirror with no measurement
# behind it at all. These are watchlists, not signals.
DOW_SCANNERS: tuple[Scanner, ...] = (
    Scanner(
        id="h_bull_dowbreak",
        timeframe=HOURLY, side=Side.LONG, group=G_DOW,
        label="Dow breakout - hourly close takes out the swing high of a daily "
              "downtrend",
        dow=True),

    Scanner(
        id="h_bear_dowbreak",
        timeframe=HOURLY, side=Side.SHORT, group=G_DOW,
        label="Dow breakdown - hourly close takes out the swing low of a daily "
              "uptrend",
        dow=True),

    Scanner(
        id="d_bull_dowbreak",
        timeframe=DAILY, side=Side.LONG, group=G_DOW,
        label="Dow breakout - daily close takes out the swing high of a daily "
              "downtrend",
        dow=True),

    Scanner(
        id="d_bear_dowbreak",
        timeframe=DAILY, side=Side.SHORT, group=G_DOW,
        label="Dow breakdown - daily close takes out the swing low of a daily "
              "uptrend",
        dow=True),
)

# --- the swing-high breakout ------------------------------------------------- #
#
# Price clears all three CPRs and all three SMAs, makes a swing high, and then
# takes that swing high out with a marubozu. One scanner, on all three boards.
#
# ### The swing high is on the board's OWN timeframe
#
# Unlike the Dow scanners, which always read daily structure whatever board
# they sit on. The request was about the same candles doing all three things,
# and the backtest measured it that way. The practical difference on the weekly
# board is large: a strength-3 weekly pivot is confirmed three WEEKS after it
# forms, so the level being broken is a month old by construction.
#
# ### CLOSED only - there is no _atc pair, and there should not be
#
# A marubozu is a property of a finished candle. A forming bar can still grow
# the wick that disqualifies it, so an "about to close marubozu" list would
# promise something it cannot know. `session.choose` refuses the same
# substitution for the same reason.
#
# ### What this is worth, measured
#
# `stack_backtest/README.md` backtested exactly this entry on Nifty 500 daily
# bars, 2012-2026: 26,724 trades, 47.0% win against the 54.8% a 2% target over
# a 1.93% stop needs, -0.262R per trade, t = -13.44, both out-of-sample halves
# negative. Capping it to the five best setups a week did not rescue it under
# either definition of "best" - ranking by reward:risk made it three times
# worse (-0.881R), ranking the other way recovered to -0.158R and no further.
#
# So this is a watchlist, in the same sense the Dow scanners are a watchlist.
# It lists a shape worth looking at on a chart. It is not a signal, and the
# measurement says what happens to someone who trades it as one.
G_SWING = "Swing-high breakout"

# The strictness `stack_backtest` measured, carried over rather than re-chosen
# so the list and the numbers above describe the same candle.
MARUBOZU = 0.7

SWING_SCANNERS: tuple[Scanner, ...] = (
    Scanner(
        id="h_bull_swingbreak",
        timeframe=HOURLY, side=Side.LONG, group=G_SWING,
        label="Hourly marubozu takes out the last hourly swing high, with the "
              "close above daily, weekly and monthly CPR and 20/50/200 SMA",
        above_cprs=ALL_CPRS, above_smas=STACK,
        swing_breakout=True, min_body_frac=MARUBOZU),

    Scanner(
        id="d_bull_swingbreak",
        timeframe=DAILY, side=Side.LONG, group=G_SWING,
        label="Daily marubozu takes out the last daily swing high, with the "
              "close above daily, weekly and monthly CPR and 20/50/200 daily "
              "SMA",
        above_cprs=ALL_CPRS, above_smas=STACK,
        swing_breakout=True, min_body_frac=MARUBOZU),

    Scanner(
        id="w_bull_swingbreak",
        timeframe=WEEKLY, side=Side.LONG, group=G_SWING,
        label="Weekly marubozu takes out the last weekly swing high, with the "
              "close above daily, weekly and monthly CPR and 20/50/200 weekly "
              "SMA",
        above_cprs=ALL_CPRS, above_smas=STACK,
        swing_breakout=True, min_body_frac=MARUBOZU),
)


# --- LL CRC: the lower-low reclaim ------------------------------------------- #
#
# Lower Low, Close through that candle's high, Retest down inside it, Close
# through again. Twelve scanners: two lists (the pattern alone, and the pattern
# filtered to names already above every CPR and every SMA), each in two states
# (completed and armed), on each of the three boards.
#
# ### The pattern is LLReclaim's, not this file's
#
# `llcrc.py` feeds this app's bars to `LLReclaimEngine` and records what it
# knew at each bar's close. The state machine is not reimplemented here, which
# matters more than it saves: a second definition of the strategy would
# disagree with the first on the one bar every scan is about. Verified against
# `llr.py scan --interval 1d` on 2026-12-17 - all six of its "about to trigger"
# names matched number for number, including both SWEPT tags, and both agreed
# on 10 live setups and 0 triggered.
#
# ### Why "armed" is a separate list rather than a looser version of the first
#
# A completed CRC has already had its trigger close, so the move is underway by
# the time the board shows it. The armed list is the one still ahead of you:
# the retest is in and only the final close is missing. They are different
# propositions and they get different metric columns - "clear by" for the
# completed, "room to" for the armed.
#
# ### What this is worth, measured - and this one is NOT like the others
#
# `LLReclaim/README.md`: the **daily long** with the `swing_structure` trend
# filter, on Nifty 500, returns **+0.228 R/trade over 777 portfolio trades,
# t = +4.11, PF 1.35**, net of delivery costs, and beats a random-entry control
# in all four sub-periods. It is the one setup in this toolchain with a
# positive measurement behind it, which is why `llcrc.py` pins the same trend
# filter rather than choosing its own.
#
# That result is DAILY and LONG. The hourly and weekly boards run the same
# engine on different bars and carry no such measurement; LLReclaim's own
# summary table records the 15m variants as not working. Treat those two as
# watchlists.
#
# ### The stack-filtered pair is RARE, and that is structural
#
# Measured over the full daily history of all 497 symbols:
#
#     triggered         2652 occurrences, 94 of them above the whole stack (3.5%)
#     armed (retested) 10892 occurrences,  4 of them above the whole stack (0.04%)
#
# The cause is not a bug, it is the two conditions pulling opposite ways. The
# engine needs `SwingStructureTrend` to confirm a DOWNTREND — three consecutive
# lower highs and lower lows — before it will arm a long, and a name in that
# condition is nearly always below its own moving averages. Requiring it to be
# above all three CPRs and all three SMAs asks for the reversal and the trend
# to be true at once.
#
# `_full` still fires about seven times a year across the universe, which is a
# real if thin list. `_full_armed` fired four times in fourteen years and is
# empty for practical purposes: an armed setup sits BELOW its trigger level by
# definition, so the whole stack would have to sit under the retest low. Both
# are kept because both were asked for, and the numbers above are recorded here
# so an empty panel reads as "this is a rare shape" rather than "the scan is
# broken".
G_LLCRC = "LL reclaim (LL CRC)"
G_LLCRC_STACK = "LL CRC + CPR + MA"

_LLCRC_BOARDS = ((HOURLY, "h", "hourly"), (DAILY, "d", "daily"),
                 (WEEKLY, "w", "weekly"))

LLCRC_SCANNERS: tuple[Scanner, ...] = tuple(
    scanner
    for board, prefix, word in _LLCRC_BOARDS
    for scanner in (
        Scanner(
            id=f"{prefix}_bull_llcrc",
            timeframe=board, side=Side.LONG, group=G_LLCRC,
            label=f"LL CRC complete - {word} close back through the lower-low "
                  f"candle's high after retesting it",
            llcrc=llcrc.TRIGGERED),

        Scanner(
            id=f"{prefix}_bull_llcrc_armed",
            timeframe=board, side=Side.LONG, group=G_LLCRC,
            label=f"LL CRC armed - retested the lower-low candle's high on the "
                  f"{word} chart, awaiting the close through it",
            llcrc=llcrc.ARMED),

        Scanner(
            id=f"{prefix}_bull_llcrc_full",
            timeframe=board, side=Side.LONG, group=G_LLCRC_STACK,
            label=f"LL CRC complete on the {word} chart, with the close above "
                  f"daily, weekly and monthly CPR and 20/50/200 {word} SMA",
            llcrc=llcrc.TRIGGERED,
            above_cprs=ALL_CPRS, above_smas=STACK),

        Scanner(
            id=f"{prefix}_bull_llcrc_full_armed",
            timeframe=board, side=Side.LONG, group=G_LLCRC_STACK,
            label=f"LL CRC armed on the {word} chart, with the close above "
                  f"daily, weekly and monthly CPR and 20/50/200 {word} SMA",
            llcrc=llcrc.ARMED,
            above_cprs=ALL_CPRS, above_smas=STACK),
    )
)

# The reclaim has to be a real one. Applied as a rule over the generated tuple
# rather than typed into four constructors, so an LL CRC scanner added later
# cannot ship without it - the same shape as `FRESH_SESSIONS` below.
#
# 0.30% clears roughly the bottom quartile of hourly armed setups and about 8%
# of daily ones. See `Scanner.min_breach_pct` for the measurement and for the
# plain statement that this number is a judgement rather than an optimum.
MIN_BREACH_PCT = 0.30

LLCRC_SCANNERS = tuple(
    replace(s, min_breach_pct=MIN_BREACH_PCT, require_ll_upper_wick=True)
    for s in LLCRC_SCANNERS
)


# --- the forex board --------------------------------------------------------- #
#
# Two scanners, not twenty. The request was specific: the only forex list wanted
# is "the candle closed beyond every CPR and every SMA", in both directions.
# Nothing is mirrored into bands, coils or Dow reversals, because none of those
# were asked for and a board full of untested lists is worse than a small one.
#
# No ABOUT_TO_CLOSE pair either. On the NSE boards that mode exists because the
# schedule fires five minutes before the candle closes; the forex board fires on
# a cadence matched to its own interval and reads the completed bar.
#
# The scanners themselves need no new condition code at all — this is the same
# `above_cprs` + `above_smas` shape as `h_bull_full`. What forex needed was the
# market model underneath, not a new kind of test.
FOREX_SCANNERS: tuple[Scanner, ...] = (
    Scanner(
        id="fx_bull_full",
        timeframe=FOREX_BOARD, side=Side.LONG, group=G_FULL,
        label="Close above daily, weekly and monthly CPR and above "
              "20/50/200 SMA",
        above_cprs=ALL_CPRS, above_smas=STACK),

    Scanner(
        id="fx_bear_full",
        timeframe=FOREX_BOARD, side=Side.SHORT, group=G_FULL,
        label="Close below daily, weekly and monthly CPR and below "
              "20/50/200 SMA",
        below_cprs=ALL_CPRS, below_smas=STACK),
)

SCANNERS = (SCANNERS + DAILY_SCANNERS + WEEKLY_SCANNERS + DOW_SCANNERS
            + SWING_SCANNERS + LLCRC_SCANNERS + FOREX_SCANNERS)


# --------------------------------------------------------------------------- #
# Freshness, applied as a RULE rather than written on 28 rows.
#
# "Closed above every CPR and SMA" is a question about where price IS, so
# without a date a name that crossed on Monday is still on Wednesday's list.
# Every price-vs-level scanner therefore reports only crossings that began in
# the session being scanned.
#
# Three families are left alone, each for its own reason:
#
#   structural   A narrow CPR is narrow and a cluster is tight; neither is a
#                crossing, so there is nothing to date. `swing.py:604` reaches
#                the same conclusion and skips freshness for the squeeze.
#   dow          Already requires the previous BAR to have been on the other
#                side of the same level - a fixed pivot, so the bar-level rule
#                is both correct and stricter.
#   swing/llcrc  Likewise. `_swing_break_ok` and `_llcrc_ok` each date their
#                own break. Adding a session gate on top would mean two rules
#                had to be read together to know what a panel contains.
#
# Stated here once so a scanner added later inherits it instead of needing to
# remember it. `test_registry.py` asserts the partition over the whole
# registry rather than per id, for the same reason.
# --------------------------------------------------------------------------- #

FRESH_SESSIONS = 0


def _dates_its_crossing(s: Scanner) -> bool:
    return not (s.is_structural or s.is_dow or s.swing_breakout or s.llcrc)


SCANNERS = tuple(
    replace(s, fresh_sessions=FRESH_SESSIONS) if _dates_its_crossing(s) else s
    for s in SCANNERS
)

BY_ID = {s.id: s for s in SCANNERS}


def for_timeframe(timeframe: str) -> tuple[Scanner, ...]:
    return tuple(s for s in SCANNERS if s.timeframe == timeframe)


def swing_strength_for(timeframe: str) -> int | None:
    """The pivot half-width this board needs, or None if no scanner asks.

    None is what the runner gates on, so a board with no swing-high scanner
    never pays for the pivot walk - the same bargain `dow_sides` strikes.

    Raises rather than guessing if two scanners on one board want different
    strengths: they would need two walks, and silently serving both from one
    would put a list under a heading that does not describe it.
    """
    wanted = {s.swing_strength for s in for_timeframe(timeframe)
              if s.swing_breakout}
    if not wanted:
        return None
    if len(wanted) > 1:
        raise ValueError(f"{timeframe} scanners ask for swing strengths "
                         f"{sorted(wanted)}; one walk serves one strength")
    return wanted.pop()


def wants_llcrc(timeframe: str) -> bool:
    """Does any scanner on this board need the LL reclaim engine run?

    The runner gates the per-symbol engine walk on this - about 13 seconds on
    the hourly board and 18 on the daily across 497 symbols, so a board with no
    LL CRC scanner should not read the bars at all.
    """
    return any(s.llcrc for s in for_timeframe(timeframe))


def ranked_intervals(timeframe: str) -> tuple[str, ...]:
    """The CPR intervals whose RANGE this board needs ranked, or ().

    Gated the way `swing_highs_for` and `wants_llcrc` are gated, and for the
    same reason: ranking an interval walks twenty of its periods per symbol, and
    exactly one interval is ever asked for per board - weekly on the hourly
    board, monthly on the daily. The weekly board has no narrow-CPR scanner at
    all, so ranking all three everywhere cost it 1.4s for a number nobody read.
    """
    return tuple(dict.fromkeys(s.narrow_cpr for s in for_timeframe(timeframe)
                               if s.narrow_cpr))


def wants_freshness(timeframe: str) -> bool:
    """Does any scanner on this board need the prior session's view built?

    The runner gates on this. Building it costs one extra set of averages and
    one CPR lookup per symbol - about 0.4s across 497 symbols on the hourly
    board, measured through `TickReader` - and a board where nothing asks
    should not pay even that.
    """
    return any(s.fresh_sessions >= 0 for s in for_timeframe(timeframe))


def sma_periods_for(timeframe: str) -> tuple[int, ...]:
    """Every SMA any scanner on this timeframe needs, so bars are walked once."""
    periods: set[int] = set()
    for s in for_timeframe(timeframe):
        periods.update(s.sma_periods)
    return tuple(sorted(periods))
