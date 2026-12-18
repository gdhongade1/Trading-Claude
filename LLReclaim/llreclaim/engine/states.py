"""State and signal types for the lower-low reclaim setup."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum

from ..bars import Bar


class SetupState(Enum):
    """Where a setup sits in the sequence described by the strategy."""

    SEARCHING = "searching"    # no lower low marked
    PIVOT_MARKED = "pivot_marked"  # step 2-3: the LL / HH candle is identified
    BREACHED = "breached"          # step 4: closed through its trigger level
    RETESTED = "retested"          # step 5: closed back inside, right colour
    # Fakey / W-bottom only:
    RALLIED = "rallied"            # price left the low before returning to it
    SWEPT = "swept"                # the low was wicked through and reclaimed
    TRIGGERED = "triggered"        # step 6: closed through again -> next bar


class Invalidation(Enum):
    CLOSE_BEYOND_INVALIDATION = "close_beyond_invalidation"
    EXPIRED = "expired"
    SESSION_END = "session_end"
    TOO_MANY_RETESTS = "too_many_retests"


@dataclass
class Setup:
    """One live attempt at the pattern, for one symbol.

    Direction-neutral. For a LONG the pivot bar made a lower low, its HIGH is
    the trigger level and its LOW invalidates; for a SHORT the pivot bar made
    a higher high, its LOW is the trigger and its HIGH invalidates. The
    `direction` object owns that mapping so this class never branches on it.
    """

    symbol: str
    pivot_bar: Bar                    # the LL candle (long) or HH candle (short)
    direction: object                 # a Direction; typed loosely to avoid a cycle
    state: SetupState = SetupState.PIVOT_MARKED
    marked_at: datetime | None = None
    bars_in_state: int = 0
    retest_count: int = 0

    # Liquidity sweep: a wick BEYOND the invalidation level that closed back
    # inside. Not a filter — a tag, so the backtest can report swept and
    # un-swept buckets separately instead of the author guessing which is
    # better. (On daily longs it helps; on 15m longs it did not.)
    swept: bool = False
    sweep_extreme: float | None = None

    # Support/resistance proximity, as of the moment the setup armed. A tag
    # first, not a filter: the sweep taught that an intuition worth testing
    # is worth measuring in both buckets before it gates anything.
    at_level: bool = False
    level_strength: int = 0

    # An explicit stop price, for setups whose stop is not a feature of the
    # pivot candle. The RSI/MA pullback offers an ATR-based stop as an
    # alternative to the swing low, and an ATR distance is not any bar's high
    # or low — the alternative would be fabricating a synthetic Bar whose low
    # happened to sit at the right price, which would then lie to anything
    # else that read it. Every other engine leaves this None and is unaffected.
    stop_override: float | None = None

    history: list[tuple[datetime, SetupState]] = field(default_factory=list)

    @property
    def side(self) -> str:
        return self.direction.name

    @property
    def trigger_level(self) -> float:
        """Close beyond this completes a step: LL high, or HH low."""
        return self.direction.trigger_level(self.pivot_bar)

    @property
    def invalidation_level(self) -> float:
        """A CLOSE beyond this kills the setup; a wick beyond it is the sweep."""
        return self.direction.invalidation_level(self.pivot_bar)

    @property
    def risk_level(self) -> float:
        """Where the stop belongs: past the sweep extreme if there was one.

        An explicit `stop_override` wins outright. A setup that names its own
        stop has already decided, and quietly widening it to a sweep low would
        change the position size and the R-multiple of every such trade.
        """
        if self.stop_override is not None:
            return self.stop_override
        if self.swept and self.sweep_extreme is not None:
            return self.direction.sweep_extreme(
                self.sweep_extreme, self.invalidation_level)
        return self.invalidation_level

    def transition(self, state: SetupState, ts: datetime) -> None:
        self.state = state
        self.bars_in_state = 0
        self.history.append((ts, state))


@dataclass(frozen=True)
class Signal:
    """A completed setup, ready for the runner to size and fill.

    `trigger_bar` is the candle that completed the pattern. `signal_bar` is the
    candle after whose close the engine actually knew — they differ when the
    pattern completed inside a pivot's confirmation window. The runner must fill
    from the bar after `signal_bar`, never after `trigger_bar`, or it buys on
    information that did not exist yet.
    """

    symbol: str
    setup: Setup
    trigger_bar: Bar
    signal_bar: Bar
    # A resting LIMIT price, for setups that buy a retracement rather than a
    # breakout. When set, the runner fills on THIS bar at this price — the
    # order was placed before the bar opened and executed as price traded
    # through it, so no future information is used. When None the runner
    # fills at the next bar's open, as a market order would.
    limit_price: float | None = None

    @property
    def is_limit(self) -> bool:
        return self.limit_price is not None

    @property
    def entry_ref_ts(self) -> datetime:
        return self.signal_bar.ts

    @property
    def stop_ref(self) -> float:
        return self.setup.risk_level

    @property
    def side(self) -> str:
        return self.setup.side

    @property
    def swept(self) -> bool:
        return self.setup.swept

    @property
    def at_level(self) -> bool:
        return self.setup.at_level

    @property
    def level_strength(self) -> int:
        return self.setup.level_strength

    @property
    def delayed_by_confirmation(self) -> bool:
        return self.trigger_bar.ts != self.signal_bar.ts


@dataclass(frozen=True)
class SetupClosed:
    """Emitted when a setup dies without triggering. Diagnostics only."""

    symbol: str
    setup: Setup
    reason: Invalidation
    bar: Bar
