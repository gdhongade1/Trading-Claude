"""One symbol, pre-aligned: hourly bars, three CPRs, SMAs, and swing lows.

Everything here answers one question per hourly bar: **what could a trader have
known when this candle closed?** Get it wrong by one period and the backtest
trades levels derived from the very bar it is trading.

### The three CPRs

Weekly and monthly come from `CPR/backtest/data.levels_by_period`, imported
unchanged, so this backtest and `CPR/backtest` cannot disagree about which
weekly CPR governed a given week.

Daily needed a local function. `levels_by_period` routes through `_next_period`,
which raises for `1d` — it only knows how to roll ISO weeks and months. The
daily rule is simpler anyway: the session after a bar is governed by that bar.
`daily_levels_by_session` is the whole of it, and it mirrors
`last_completed(..., include_current_period=False)`, which is what
`ScannerApp/backend/app/levels.py` uses on the live board.

### Swing lows, and why they are streamed

`PivotDetector` has no batch API on purpose: a swing low at bar `i` with strength
N is not knowable until bar `i+N` closes, and a function handed the whole series
would hand back pivots from the future. Feeding it forward one bar at a time and
recording what is confirmed *so far* is what makes `swing_lows[i]` safe to use as
a stop for an entry at bar `i`.

The consequence is visible in the data and worth stating: the stop is the last
swing low **confirmed three bars ago or earlier**, not the lowest low since. That
is the honest version — a trader watching the chart at that close had exactly the
same information.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from . import bootstrap  # noqa: F401  - puts CPR and LLReclaim on sys.path

from cprscan.bars import Bar                                    # noqa: E402
from cprscan.cache import BarCache                              # noqa: E402
from cprscan.indicator import (                                 # noqa: E402
    MONTHLY,
    WEEKLY,
    Cpr,
    cpr_from,
    period_key,
)

# Imported, never modified - see the module docstring.
from backtest.data import levels_by_period, rolling_smas        # noqa: E402

from llreclaim.indicators.pivots import (                       # noqa: E402
    PivotDetector,
    PivotKind,
)

HOURLY = "60m"
DAILY = "1d"

# The timeframes a trade can be taken on. The three CPRs stay daily/weekly/
# monthly whichever is chosen — on the daily board the daily CPR comes from the
# previous session, which is what `d_bull_full` in the scanner registry also
# uses, and `w_bull_full` is the weekly equivalent.
#
# Weekly bars are stamped with their MONDAY (bars carry their open time), so a
# weekly bar's `session` is the start of its week. Both period CPRs therefore
# resolve to the week before it, and the daily CPR resolves to the Friday
# before it — all three knowable before the week being traded even opened,
# which is more conservative than the daily board rather than less.
TRADEABLE = (HOURLY, DAILY, WEEKLY)

# Enough history to form a 200 SMA with room to trade afterwards, and enough
# weekly/monthly bars for a CPR to exist at all.
MIN_BARS = 250
MIN_WEEKLY = 3
MIN_MONTHLY = 2


@dataclass
class SymbolData:
    """Everything the strategy needs for one symbol, aligned to `bars`."""

    symbol: str
    # The bars being TRADED - hourly or daily, per `timeframe`.
    bars: list[Bar]
    timeframe: str
    daily_cpr: dict[date, Cpr]              # session -> CPR in force that day
    weekly_cpr: dict[tuple, Cpr]            # ISO (year, week) -> CPR in force
    monthly_cpr: dict[tuple, Cpr]           # (year, month) -> CPR in force
    smas: list[dict[int, float] | None]     # per traded bar, None while warming
    swing_lows: list[float | None]          # per traded bar, last CONFIRMED low
    swing_highs: list[float | None]         # per traded bar, last CONFIRMED high

    @property
    def hourly(self) -> list[Bar]:
        """Alias for `bars`, because `CPR/backtest/engine.py` reads `.hourly`.

        The engine was written when the only timeframe was 1h and takes its
        series from `data.hourly`. It is imported, never modified, so the name
        has to exist — but storing daily bars in a field called `hourly` would
        be a lie everywhere else in this package, hence the alias.
        """
        return self.bars

    def daily_at(self, day: date) -> Cpr | None:
        return self.daily_cpr.get(day)

    def weekly_at(self, day: date) -> Cpr | None:
        return self.weekly_cpr.get(period_key(day, WEEKLY))

    def monthly_at(self, day: date) -> Cpr | None:
        return self.monthly_cpr.get(period_key(day, MONTHLY))

    def cprs_at(self, day: date) -> dict[str, Cpr] | None:
        """All three, or None when any one of them is missing.

        None is a refusal. "Above all CPRs" cannot be evaluated when one does
        not exist, and admitting the bar on the strength of the other two would
        quietly mix a two-CPR condition into a three-CPR result.
        """
        daily, weekly, monthly = (self.daily_at(day), self.weekly_at(day),
                                  self.monthly_at(day))
        if daily is None or weekly is None or monthly is None:
            return None
        return {DAILY: daily, WEEKLY: weekly, MONTHLY: monthly}


def daily_levels_by_session(daily: list[Bar]) -> dict[date, Cpr]:
    """Session -> the CPR computed from the previous completed session.

    A bar closes at the end of its own session, so it governs the NEXT one. The
    first session in the series has no predecessor and is therefore absent,
    which `cprs_at` reads as a refusal.

    Gaps need no special handling: a holiday simply means the next traded
    session is governed by the last one before it, which is what a trader
    looking at a chart would also have.
    """
    out: dict[date, Cpr] = {}
    for i, bar in enumerate(daily[:-1]):
        out[daily[i + 1].session] = cpr_from(bar)
    return out


def confirmed_swing_highs(bars: list[Bar], strength: int = 3
                          ) -> list[float | None]:
    """Per bar, the most recent swing HIGH knowable by its close.

    The mirror of `confirmed_swing_lows`, and lookahead-free for the same
    reason: `PivotDetector` reports a pivot only on the bar that confirms it,
    so a high at bar `i` is absent from `out[i-1]`.

    This is the level a breakout entry trades. The confirmation lag is the
    whole point rather than a cost — a swing high nobody could see yet is not a
    level anybody could have been watching for a break of.
    """
    out: list[float | None] = []
    detector = PivotDetector(strength=strength)
    latest: float | None = None
    for bar in bars:
        for pivot in detector.update(bar):
            if pivot.kind is PivotKind.HIGH:
                latest = pivot.price
        out.append(latest)
    return out


def confirmed_swing_lows(bars: list[Bar], strength: int = 3
                         ) -> list[float | None]:
    """Per bar, the price of the most recent swing low knowable by its close.

    Streamed through `PivotDetector`, which reports a pivot only on the bar that
    makes it confirmable. `out[i]` therefore never contains a low that bar `i`
    could not have seen.
    """
    out: list[float | None] = []
    detector = PivotDetector(strength=strength)
    latest: float | None = None
    for bar in bars:
        for pivot in detector.update(bar):
            if pivot.kind is PivotKind.LOW:
                latest = pivot.price
        out.append(latest)
    return out


def load(symbol: str, cache: BarCache,
         sma_periods: tuple[int, ...] = (20, 50, 200),
         swing_strength: int = 3,
         timeframe: str = HOURLY) -> SymbolData | None:
    """Assemble one symbol, or None when it cannot support the strategy.

    `timeframe` is the series being traded. The SMAs and the swing lows are
    measured on it — 200 bars means about 28 sessions of 1h bars but nearly a
    year of daily ones, so the same three numbers describe different things and
    the two are different strategies rather than one at two resolutions.
    """
    if timeframe not in TRADEABLE:
        raise ValueError(f"timeframe must be one of {TRADEABLE}, "
                         f"not {timeframe!r}")

    bars = cache.read(symbol, timeframe)
    daily = cache.read(symbol, DAILY)
    weekly = cache.read(symbol, WEEKLY)
    monthly = cache.read(symbol, MONTHLY)

    if (len(bars) < MIN_BARS or len(daily) < 2
            or len(weekly) < MIN_WEEKLY or len(monthly) < MIN_MONTHLY):
        return None

    return SymbolData(
        symbol=symbol,
        bars=bars,
        timeframe=timeframe,
        daily_cpr=daily_levels_by_session(daily),
        weekly_cpr=levels_by_period(weekly, WEEKLY),
        monthly_cpr=levels_by_period(monthly, MONTHLY),
        smas=rolling_smas(bars, sma_periods),
        swing_lows=confirmed_swing_lows(bars, swing_strength),
        swing_highs=confirmed_swing_highs(bars, swing_strength),
    )
