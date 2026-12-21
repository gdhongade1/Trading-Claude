"""The lower-low reclaim pattern, read off LLReclaim's own engine.

LL CRC is: a **L**ower **L**ow, a **C**lose back through that candle's high, a
**R**etest down inside it, and a **C**lose through the high again. That is
`LLReclaim/llreclaim/engine/state_machine.py` exactly, state for state:

    SEARCHING    --(trend ok AND new lower low)-----> PIVOT_MARKED
    PIVOT_MARKED --(close beyond the LL high)-------> BREACHED      <- C
    BREACHED     --(right colour, close inside)-----> RETESTED      <- R
    RETESTED     --(close beyond the LL high)-------> TRIGGERED     <- C

So nothing about the pattern is implemented here. This module is an adapter:
it feeds this app's bars to that engine and records, per bar, what the engine
knew at that bar's close. Reimplementing the state machine would be a second
definition of the strategy, and the two would disagree on the one bar every
scan is about.

### `signal_bar`, not `trigger_bar`

A pivot low is only knowable `pivot_strength` bars after it forms, so when the
pattern completes inside that window the engine replays it - using no future
information, since every replayed bar has already closed. `Signal` therefore
carries both bars, and its docstring is explicit: "The runner must fill from
the bar after `signal_bar`, never after `trigger_bar`, or it buys on
information that did not exist yet."

A scanner is in exactly the runner's position. `triggered_here` is keyed by
`signal_bar.ts`, so a name appears on the board on the tick that first *could*
have seen it, not on the tick its candle happened to close.

### Overnight carry is not optional here

`EngineParams.allow_overnight_carry` defaults to False, which is right for the
intraday strategy it was written for: a pivot from a session we no longer trade
is rejected, and nothing survives the closing bell. On a DAILY or WEEKLY board
every bar *is* its own session, so that default would reject every pivot and
three boards would return empty lists forever - correct-looking, never
raising, and completely wrong. LLReclaim's own `swing`, `daily` and `weekly`
presets all set it True. So does `params_for` below.

### No level book

`build_level_book` feeds the `at_level` and `level_strength` tags, not the
pattern, and LLReclaim's weekly preset disables it anyway: the S/R book is
built from daily and weekly pivots, which sit at or below the weekly execution
timeframe rather than above it. `levels=None` here, on every board.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from . import bootstrap  # noqa: F401  - puts the sibling projects on sys.path
from .boards import DAILY, HOURLY, WEEKLY

from llreclaim.bars import Bar as LLBar                      # noqa: E402
from llreclaim.engine.state_machine import (                 # noqa: E402
    EngineParams,
    LLReclaimEngine,
)
from llreclaim.engine.states import SetupState               # noqa: E402
from llreclaim.indicators.trend import SwingStructureTrend   # noqa: E402

# The trend gate. `swing_structure` is LLReclaim's configured default and the
# filter its one positive measurement was taken with - the daily long at
# +0.228 R/trade over 777 portfolio trades. Choosing a different one here would
# mean the board lists a setup nobody has measured.
TREND_PIVOTS = 2

# The two states a scanner can ask about. RETESTED is the actionable one: the
# retest is in and the trigger close has not happened yet.
TRIGGERED = "triggered"
ARMED = "armed"
STATES = (TRIGGERED, ARMED)


@dataclass(frozen=True, slots=True)
class Reclaim:
    """What the engine knew about one symbol at one bar's close.

    Frozen, and built from VALUES rather than from the live `Setup`: that
    object is mutated in place as bars advance, so storing a reference would
    give every bar in the series the final bar's state.
    """

    state: SetupState
    trigger_level: float        # the LL candle's HIGH - what must be closed through
    invalidation_level: float   # the LL candle's LOW - where the setup dies
    ll_ts: datetime             # which candle made the lower low
    swept: bool = False
    # A Signal was stamped to THIS bar. Distinct from `state is TRIGGERED`,
    # which stays true for as long as the setup sits there - listing on the
    # state alone would relist a name every bar, the inflation the Dow and
    # swing-break scanners each guard against separately.
    triggered_here: bool = False

    @property
    def is_armed(self) -> bool:
        return self.state is SetupState.RETESTED

    @property
    def risk_pct(self) -> float:
        """Trigger to invalidation, as a percentage of the trigger.

        How far the stop sits below entry if the setup fires - the number that
        decides whether a given name is worth taking at all.
        """
        if self.trigger_level <= 0:
            return 0.0
        return (self.trigger_level - self.invalidation_level) \
            / self.trigger_level * 100.0


def params_for(interval: str) -> EngineParams:
    """Engine settings for one board, mirroring LLReclaim's own presets.

    Only the settings that affect the PATTERN. LLReclaim's presets also carry
    risk caps, cost profiles and holding periods, which belong to a backtest
    placing orders and mean nothing to a list on a screen.
    """
    if interval not in (HOURLY, DAILY, WEEKLY):
        raise ValueError(f"no LL CRC preset for {interval!r}")
    # True on all three: the `swing`, `daily` and `weekly` presets agree, and
    # on the daily and weekly boards anything else means no setup can form.
    return EngineParams(allow_overnight_carry=True, pivot_strength=3)


def to_ll_bars(bars: list) -> list[LLBar]:
    """`cprscan.bars.Bar` -> `llreclaim.bars.Bar`.

    Needed because the engine reads `bar.is_red`, which the CPR bar does not
    have. Six fields copied rather than a shim class, so the engine gets the
    type its own tests use and nothing downstream has to duck-type.
    """
    return [LLBar(ts=b.ts, open=b.open, high=b.high, low=b.low,
                  close=b.close, volume=b.volume) for b in bars]


def reclaims(bars: list, params: EngineParams, symbol: str = "") -> dict:
    """bar timestamp -> what the engine knew at that bar's close.

    One engine instance, fed the series forward exactly once. Bars where no
    setup is live are absent, which a scanner reads as a refusal.
    """
    if not bars:
        return {}

    engine = LLReclaimEngine(symbol, params,
                            SwingStructureTrend(pivots=TREND_PIVOTS),
                            levels=None)
    fired: dict = {}
    snapshots: dict = {}

    for bar in to_ll_bars(bars):
        signal = engine.on_bar(bar)
        if signal is not None:
            # Stamped where the engine KNEW, which may be a later bar than the
            # one that completed the pattern. See the module docstring.
            fired[signal.signal_bar.ts] = signal
        setup = engine.setup
        if setup is None or setup.state is SetupState.SEARCHING:
            continue
        snapshots[bar.ts] = Reclaim(
            state=setup.state,
            trigger_level=setup.trigger_level,
            invalidation_level=setup.invalidation_level,
            ll_ts=setup.pivot_bar.ts,
            swept=setup.swept,
        )

    # Applied afterwards rather than inline, because a signal can be stamped to
    # a bar whose setup the engine has already closed and cleared - so there
    # may be no snapshot for that bar at the moment the signal arrives. The
    # signal carries its own setup, which is the authority either way.
    for ts, signal in fired.items():
        setup = signal.setup
        snapshots[ts] = Reclaim(
            state=SetupState.TRIGGERED,
            trigger_level=setup.trigger_level,
            invalidation_level=setup.invalidation_level,
            ll_ts=setup.pivot_bar.ts,
            swept=signal.swept,
            triggered_here=True,
        )
    return snapshots


def reclaims_for(cache, symbol: str, interval: str, wanted: bool) -> dict:
    """`reclaims` over one symbol's bars, or {} when no scanner asks.

    Gated exactly as `levels.swing_highs_for` is: the engine walk costs about
    13 seconds on the hourly board and 18 on the daily across 497 symbols, so
    a board with no LL CRC scanner should not read the bars at all.
    """
    if not wanted:
        return {}
    bars = cache.read(symbol, interval)
    if not bars:
        return {}
    return reclaims(bars, params_for(interval), symbol)
