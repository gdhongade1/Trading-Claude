"""The entry rule, the stop, and the target.

These are the three pieces `CPR/backtest/engine.py` takes through its `Rules`
dataclass. Everything the engine already owns — fills at the next bar's open,
gaps filling at the open rather than the level, a bar that spans both levels
booking the stop and being counted, delivery-rate costs — is inherited and must
not be re-derived here.

### Entry

An hourly candle closes above the TC of the daily, weekly AND monthly CPR, and
above the 20, 50 and 200 hourly SMA. That is `h_bull_full` from
`ScannerApp/backend/app/registry.py`, so this measures the board that is
actually run rather than an approximation of it.

TC is the comparison because, in this codebase, CPR edges are labelled by value:
`TC = 2*pivot - BC` is recomputed so the larger number is always TC. "Above the
CPR" therefore means above TC, the top edge.

### Only the crossing bar

Once a name is above the whole stack, every subsequent hourly bar also satisfies
the condition. Without a crossing rule the strategy would enter hundreds of times
in one move and the statistics would describe how long trends last rather than
whether the signal works. `CPR/backtest/strategy.py` documents the same trap.

The crossing is tested against the FULL condition on the previous bar, measured
with the previous bar's own levels. Comparing against today's levels would call a
bar a crossing merely because the CPR moved underneath a price that never went
anywhere — a period boundary is not a signal.

### Stop and target

The stop is the latest confirmed hourly swing low, which is already lookahead-free
(see `data.confirmed_swing_lows`). The target is a flat 1% above the entry.

Both may refuse. A swing low at or above the entry gives no stop below the fill,
and the engine books that as `no_valid_levels` rather than substituting
something. That refusal matters: silently widening to "some other level" would
report trades the strategy never specified.
"""

from __future__ import annotations

from dataclasses import dataclass

from . import bootstrap  # noqa: F401  - puts CPR and LLReclaim on sys.path

from cprscan.indicator import Cpr   # noqa: E402

from .data import SymbolData

# The condition, as named in the scanner registry.
SCANNER_ID = "h_bull_full"


@dataclass(frozen=True)
class StackLevels:
    """Everything an exit rule may read at the moment of entry.

    The engine reads `.entry` directly and passes the whole object to the stop
    and target callables; the rest is here so a trade can be explained after the
    fact without recomputing anything.
    """

    entry: float
    swing_low: float | None
    cprs: dict[str, Cpr]
    smas: dict[int, float]
    # The confirmed swing high this entry broke, in breakout mode. It is both
    # the trigger and the stop: price closing back under the level it just
    # cleared says the breakout failed.
    swing_high: float | None = None
    # The low of the bar that signalled. With `entry_delay = 0` that is the
    # crossing candle itself, which is what the "below the crossing candle's
    # low" stop means; with a delay it is the bar the levels were taken from,
    # consistent with everything else in here.
    bar_low: float = 0.0
    # The low of the CROSSING candle specifically - the marubozu, when one is
    # required. Identical to `bar_low` at the default `entry_delay = 0`; they
    # part company only when the entry is deliberately held back, and then
    # "stop below the marubozu's low" has to mean the marubozu's own low rather
    # than whichever bar happened to signal.
    crossing_low: float = 0.0
    # Body as a fraction of the crossing candle's range, 0..1. 1.0 is a candle
    # with no wick at all.
    body_frac: float = 0.0


@dataclass(frozen=True)
class EntryParams:
    """Engine-visible knobs. `max_risk_pct`/`min_risk_pct` are read by the engine."""

    sma_periods: tuple[int, ...] = (20, 50, 200)
    swing_strength: int = 3
    require_cross: bool = True
    # Enter only while the fastest SMA is above the slowest - 20 over 200 with
    # the default periods. A regime gate on top of the price condition, not a
    # trigger of its own: see `entry_signal`.
    require_fast_above_slow: bool = True
    # Bars to wait after the crossing before signalling. 0 fills on the bar
    # after the crossing; 1 on the second bar from it; 2 on the third. The
    # condition must still hold when the delayed bar signals.
    entry_delay: int = 0
    # Enter only when the SMAs sit within this percent of each other - the
    # "tight picture". 0 = off, which is the default because no threshold has
    # been shown to help - see `--max-sma-spread` and the README.
    max_sma_spread_pct: float = 0.0
    # The crossing candle must be a bullish marubozu: body at least this
    # fraction of its range, so the wicks together take at most the remainder.
    # 0 = off. A marubozu breakout is a close at or near the high after an open
    # at or near the low - conviction through the whole session rather than a
    # poke above the levels that got sold into.
    min_body_frac: float = 0.0
    # Trade the break of a confirmed swing high instead of the stack crossing.
    # The stack is then a FILTER that must hold at the breakout, rather than
    # the trigger: price may have crossed the averages weeks earlier, pulled
    # back, built a swing high, and only now broken it. That is the point of
    # the mode - see `entry_signal`.
    swing_high_breakout: bool = False
    # Skip an entry whose stop sits further than this below it. 0 = off.
    # Relevant here because the median swing low is ~1.8% away and the tail
    # reaches past 5%, where a 1% target is a very poor reward:risk.
    max_risk_pct: float = 0.0
    min_risk_pct: float = 0.05


# --- stop candidates ------------------------------------------------------- #

def _below(value: float | None, entry: float) -> float | None:
    return value if value is not None and value < entry else None


def _slowest_sma(smas: dict[int, float]) -> float | None:
    """The value of the slowest configured average - the 200 by default."""
    return smas[max(smas)] if smas else None


def _low_or_slow_sma(L: StackLevels) -> float | None:
    """The FARTHER of the signalling candle's low and the slowest SMA.

    Both sit below the entry by construction - the entry condition requires a
    close above every average, and a bar's low cannot exceed its close - so
    "farther from the entry" is the LOWER of the two prices, hence `min`.

    Using whichever is farther is the wider, safer stop of the pair: it gives
    the trade room to breathe past both the candle that triggered it and the
    long-term average underpinning the trend. The cost is a worse reward:risk,
    and on daily bars the 200 SMA can sit a very long way below price, so this
    rule produces the widest stops in the package. The `risk%` column is where
    that shows up.
    """
    low = _below(L.bar_low, L.entry)
    slow = _below(_slowest_sma(L.smas), L.entry)
    if low is None:
        return slow
    if slow is None:
        return low
    return min(low, slow)


STOPS = {
    "swing_low": lambda L: _below(L.swing_low, L.entry),
    # "SL below the marubozu low" - the crossing candle's own low. The tightest
    # stop available here, and the one a breakout trader actually uses: if price
    # returns below the candle that broke out, the breakout failed.
    "crossing_low": lambda L: _below(L.crossing_low, L.entry),
    # "SL below the swing high" - the level the breakout cleared, which becomes
    # support if the break is real. Necessarily close to the entry, since the
    # entry is the close that first got above it, so this is the one rule here
    # that produces a reward:risk ABOVE 1 against a 2% target.
    "swing_high": lambda L: _below(L.swing_high, L.entry),
    # "Below the crossing candle's low or the 200 SMA, whichever is far."
    "low_or_200": _low_or_slow_sma,
    # The nearer of the two, for contrast - the same two levels read the other
    # way, so the cost of choosing the wider one is measurable rather than
    # assumed.
    "low_or_200_near": lambda L: max(
        [v for v in (_below(L.bar_low, L.entry),
                     _below(_slowest_sma(L.smas), L.entry)) if v is not None],
        default=None),
}

# --- target candidates ----------------------------------------------------- #

def _pct_target(pct: float):
    return lambda L: L.entry * (1.0 + pct / 100.0)


TARGETS = {
    "pct1.0": _pct_target(1.0),
    # Context only, reached via `run.py --compare`. The headline result is
    # pct1.0, which is the strategy as specified.
    "pct1.5": _pct_target(1.5),
    "pct2.0": _pct_target(2.0),
    "pct3.0": _pct_target(3.0),
    "pct4.0": _pct_target(4.0),
    "pct5.0": _pct_target(5.0),
    "pct6.0": _pct_target(6.0),
}

TARGET_AS_SPECIFIED = "pct1.0"
STOP_AS_SPECIFIED = "swing_low"


def _above_stack(close: float, cprs: dict[str, Cpr],
                 smas: dict[int, float]) -> bool:
    """The whole condition, in one place so entry and crossing cannot drift."""
    return (all(close > cpr.tc for cpr in cprs.values())
            and all(close > sma for sma in smas.values()))


def fast_above_slow(smas: dict[int, float],
                    periods: tuple[int, ...]) -> bool | None:
    """Is the fastest configured SMA above the slowest? None when unanswerable.

    20 over 200 with the default periods, and it follows `--smas` rather than
    hardcoding those two, so changing the periods cannot leave the filter
    silently testing averages the strategy is no longer using.

    None is a refusal, consistent with everything else here: a single configured
    period has no fast and slow to compare, and a missing value cannot be
    assumed either way.
    """
    if len(periods) < 2:
        return None
    fast, slow = min(periods), max(periods)
    if fast not in smas or slow not in smas:
        return None
    return smas[fast] > smas[slow]


def body_fraction(bar) -> float | None:
    """Bullish body as a fraction of the bar's range, or None if not bullish.

    1.0 is a candle with no wick at all — opened at its low, closed at its
    high. A marubozu is this fraction at or above some threshold.

    A bar with zero range (open == high == low == close, which real data does
    contain on untraded or frozen sessions) returns None rather than 1.0.
    Dividing by zero range would otherwise call the flattest possible candle a
    perfect marubozu, which is the exact opposite of what the pattern means.
    """
    span = bar.high - bar.low
    if span <= 0:
        return None
    body = bar.close - bar.open
    if body <= 0:
        return None          # bearish or doji: not a bullish marubozu
    return body / span


def is_marubozu(bar, min_body_frac: float) -> bool:
    """Is this a bullish marubozu at the given strictness?"""
    frac = body_fraction(bar)
    return frac is not None and frac >= min_body_frac


def sma_spread_pct(smas: dict[int, float]) -> float | None:
    """How tightly the moving averages are clustered, as a percentage.

    `(highest - lowest) / lowest * 100`, over whichever SMAs are present —
    the same arithmetic as `_squeeze` in `backend/app/registry.py`, normalised
    against the band's low rather than against price so two symbols at
    different prices compare directly.

    Deliberately NOT the other half of `_squeeze`: that function also requires
    price to sit inside the band, because it looks for a coil that has not yet
    broken. Here the entry condition already demands a close above all three
    SMAs, so price is necessarily outside and above the cluster. Carrying that
    requirement across would make the filter and the entry mutually exclusive
    and silently produce zero trades - which reads exactly like a strategy that
    never triggers.
    """
    if len(smas) < 2:
        return None
    lo, hi = min(smas.values()), max(smas.values())
    if lo <= 0:
        return None
    return (hi - lo) / lo * 100.0


def _stack_at(data: SymbolData, i: int) -> tuple[dict[str, Cpr], dict] | None:
    """The levels governing bar `i`, or None when any is unavailable."""
    bar = data.bars[i]
    cprs = data.cprs_at(bar.session)
    if cprs is None:
        return None
    smas = data.smas[i]
    if not smas:
        return None
    return cprs, smas


def is_crossing(i: int, data: SymbolData, params: EntryParams) -> bool:
    """Did the price condition turn true at bar `i`, having been false at i-1?

    The price condition only — the regime gate is not consulted, for the reason
    given in `entry_signal`.
    """
    levels = _stack_at(data, i)
    if levels is None:
        return False
    cprs, smas = levels
    if not _above_stack(data.bars[i].close, cprs, smas):
        return False
    if not params.require_cross:
        return True
    if i == 0:
        return False
    prev = _stack_at(data, i - 1)
    # A previous bar whose levels cannot be evaluated is NOT treated as a
    # crossing. Admitting it would turn every warm-up boundary and every data
    # gap into a signal.
    if prev is None:
        return False
    prev_cprs, prev_smas = prev
    return not _above_stack(data.bars[i - 1].close, prev_cprs, prev_smas)


def _breakout_levels(i: int, data: SymbolData, params: EntryParams,
                     bar, cprs, smas) -> StackLevels | None:
    """The swing-high breakout trigger, with the stack already verified.

    Three things must hold at bar `i`:

    1. a swing high is confirmed and knowable (`swing_highs[i]`);
    2. this close is above it;
    3. the PREVIOUS close was not — so this is the bar that broke it, not the
       fifth bar of a move that broke it last week.

    The stack condition is checked by the caller and acts as a filter here
    rather than a trigger. That is the difference from every other mode in this
    file: price may have cleared the averages and the CPRs weeks ago, pulled
    back, built a swing high above them, and only now broken it.

    `require_cross` is deliberately not consulted. In this mode the breakout is
    the crossing, and also demanding a simultaneous stack crossing would ask
    for both events on one bar, which almost never happens and is not what was
    asked for.
    """
    level = data.swing_highs[i]
    if level is None or bar.close <= level:
        return None
    if i == 0:
        return None
    # In this mode the breakout bar IS the crossing candle, so a marubozu
    # requirement applies to it. Without this the gate would sit after the
    # early return above and be silently ignored whenever the two flags were
    # combined - a filter that reports nothing and does nothing.
    if params.min_body_frac > 0 and not is_marubozu(bar, params.min_body_frac):
        return None
    # The previous bar must have been under the SAME level. Comparing against
    # the previous bar's own swing high would let a newly-confirmed, lower high
    # turn a continuing move into a fresh breakout.
    if data.bars[i - 1].close > level:
        return None

    return StackLevels(entry=bar.close, swing_low=data.swing_lows[i],
                       cprs=cprs, smas=dict(smas), bar_low=bar.low,
                       crossing_low=bar.low, swing_high=level,
                       body_frac=body_fraction(bar) or 0.0)


def entry_signal(i: int, data: SymbolData,
                 params: EntryParams) -> StackLevels | None:
    """Does the hourly bar at index `i` complete the entry condition?

    Returns the levels to trade it with, or None. Reads nothing after bar `i`.

    ### Where the entry bar actually lands

    The engine fills at the bar AFTER the one that signals, because the signal
    is a close and no order can transact at it. So with `entry_delay = 0` the
    entry bar is the one straight after the crossing. Each extra unit of delay
    pushes it one bar further out:

        delay 0 -> fill at crossing+1   (the bar after the crossing)
        delay 1 -> fill at crossing+2   (the second bar from the crossing)
        delay 2 -> fill at crossing+3   (the third)

    A delayed entry is **not** a free look. The condition must still hold at the
    bar that signals, so a setup that fails during the wait is dropped rather
    than entered late — but a move that runs away during the wait is bought
    higher, and one that pulls back is bought closer to the stop. Which effect
    dominates is the question `--entry-delay` exists to answer, and it is
    measured rather than assumed.

    The levels come from the bar that signals, not from the crossing bar: the
    stop is the swing low confirmed by then, and the 1% is measured from that
    close. Carrying the crossing bar's levels forward would stop a trade at a
    level the chart had already left behind.
    """
    levels = _stack_at(data, i)
    if levels is None:
        return None
    cprs, smas = levels

    bar = data.bars[i]
    if not _above_stack(bar.close, cprs, smas):
        return None

    # The regime gate. Applied to the signalling bar only, and deliberately NOT
    # part of `_above_stack`: if it fed the crossing test, a bar where the
    # averages merely became aligned would count as a fresh crossing even though
    # price had not moved, turning a filter into a trigger. "Enter only when 20
    # is above 200" restricts entries; it does not create them.
    if params.require_fast_above_slow:
        aligned = fast_above_slow(smas, params.sma_periods)
        if aligned is not True:
            return None

    # The "tight picture" gate: the averages must be clustered within
    # `max_sma_spread_pct` of each other. Same placement and same reasoning as
    # the alignment gate - a bar where the cluster merely tightened is not a
    # crossing.
    if params.max_sma_spread_pct > 0:
        spread = sma_spread_pct(smas)
        if spread is None or spread > params.max_sma_spread_pct:
            return None

    if params.swing_high_breakout:
        return _breakout_levels(i, data, params, bar, cprs, smas)

    crossed_at = i - params.entry_delay
    if crossed_at < 0 or not is_crossing(crossed_at, data, params):
        return None

    # The marubozu gate is tested on the CROSSING candle, which is what "the
    # crossing candle should be a marubozu" asks for. At the default
    # `entry_delay = 0` that is this bar; with a delay it is the earlier one,
    # and the stop below follows the marubozu rather than the signalling bar.
    crossing = data.bars[crossed_at]
    if params.min_body_frac > 0 and not is_marubozu(crossing,
                                                    params.min_body_frac):
        return None

    return StackLevels(entry=bar.close, swing_low=data.swing_lows[i],
                       cprs=cprs, smas=dict(smas), bar_low=bar.low,
                       crossing_low=crossing.low,
                       body_frac=body_fraction(crossing) or 0.0)
