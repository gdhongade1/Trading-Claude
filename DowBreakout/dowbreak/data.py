"""Assembling one symbol: hourly bars, and everything aligned to them.

Three timeframes meet here and each one can leak the future into the past in
its own way. The whole file exists to make each alignment explicit and testable
instead of implicit in a lookup.

| from | aligned how | the leak it prevents |
|---|---|---|
| daily Dow level | confirmed at D's close, usable from **D+1** | an hourly bar at 10:15 trading a level that only existed at 15:30 |
| daily ATR | same one-session shift | the same, for the stop width |
| weekly CPR | computed from the **last finished** week | trading levels derived from the week being traded |
| monthly CPR | same, by month | the same, a month wide |

The weekly and monthly maps are not built here. `CPR/backtest/data.py` already
answers "which CPR was knowable during this period?", inherited in turn from
`cprscan.indicator.last_completed`, so the scanner, CPR's backtest and this
one cannot disagree about what a completed period is.

### One break per armed level, decided here and not in the engine

Once price takes out an armed swing high, that level is spent. Without that,
a stock that breaks out and keeps climbing satisfies "hourly close above the
level" on every bar for weeks, and the trade count measures the length of the
move rather than the number of setups.

It is resolved at load time, into `triggers`: hourly index -> the level that
bar broke, present only for the FIRST bar to break each level. That keeps the
entry rule a pure function of an index, which is what makes it testable
against hand-built bars, and keeps the engine free of strategy state.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from . import bootstrap  # noqa: F401  - puts the sibling projects on sys.path
from .structure import Armed, armed_levels

from cprscan.bars import Bar                      # noqa: E402
from cprscan.cache import BarCache                # noqa: E402
from cprscan.indicator import (                   # noqa: E402
    MONTHLY,
    WEEKLY,
    Cpr,
    period_key,
)
from llreclaim.indicators.trend import _shift_one_session   # noqa: E402
from llreclaim.indicators.volatility import Atr             # noqa: E402

from backtest.data import levels_by_period, rolling_smas   # noqa: E402

MIN_HOURLY = 50
MIN_DAILY = 60
SMA_PERIODS = (20, 50, 200)


@dataclass
class SymbolData:
    """One symbol, pre-aligned. Named to match what `CPR/backtest` expects."""

    symbol: str
    hourly: list[Bar]
    weekly_cpr: dict[tuple, Cpr]
    monthly_cpr: dict[tuple, Cpr]
    armed: dict[date, Armed]          # session -> level armed FOR that session
    atr: dict[date, float]            # session -> daily ATR knowable that day
    # session -> the last DAILY close knowable during it (the previous
    # session's). The spec puts the monthly-CPR test "in the daily timeframe",
    # and this is the only honest reading of that intraday: today's daily
    # close does not exist until today has ended.
    prev_daily_close: dict[date, float] = field(default_factory=dict)
    # hourly bar index -> SMA values on the HOURLY series, or None while
    # warming up. Indexed by bar, not session, because there are several an
    # hour and each has its own value.
    hourly_smas: list[dict[int, float] | None] = field(default_factory=list)
    # session -> SMA values on the DAILY series, shifted one session. 200
    # hourly bars is about 28 sessions and 200 daily bars is nearly a year,
    # so these are the same three numbers meaning very different things.
    daily_smas: dict[date, dict[int, float]] = field(default_factory=dict)
    triggers: dict[int, Armed] = field(default_factory=dict)

    def cpr_at(self, day: date) -> Cpr | None:
        return self.weekly_cpr.get(period_key(day, WEEKLY))

    def monthly_at(self, day: date) -> Cpr | None:
        return self.monthly_cpr.get(period_key(day, MONTHLY))

    def hourly_smas_at(self, i: int) -> dict[int, float] | None:
        return self.hourly_smas[i] if i < len(self.hourly_smas) else None

    def daily_smas_at(self, day: date) -> dict[int, float] | None:
        return self.daily_smas.get(day)


def daily_atr(daily: list[Bar], period: int = 14) -> dict[date, float]:
    """session -> the ATR a trader had at that session's OPEN.

    Shifted one session for the same reason the Dow level is: today's ATR
    includes today's range, which is not final until today has closed.
    """
    computed: list[tuple[date, float | None]] = []
    atr = Atr(period=period)
    for bar in daily:
        computed.append((bar.session, atr.update(bar)))
    return {d: v for d, v in _shift_one_session(computed).items()
            if v is not None}


def daily_sma_map(daily: list[Bar], periods: tuple[int, ...]
                  ) -> dict[date, dict[int, float]]:
    """session -> the daily SMAs a trader had DURING it.

    Shifted one session, like the Dow level and the ATR. Today's daily SMA
    contains today's close, which does not exist until the close; an entry at
    11:15 that tested against it would be reading its own future.
    """
    if not periods:
        return {}
    computed = list(zip([b.session for b in daily],
                        rolling_smas(daily, periods), strict=True))
    return {d: v for d, v in _shift_one_session(computed).items()
            if v is not None}


def trigger_bars(hourly: list[Bar],
                 armed: dict[date, Armed]) -> dict[int, Armed]:
    """hourly index -> the armed level it broke. First break only.

    A level is identified by `level_id`, which changes when a NEW swing high
    is confirmed. So a level that is broken, falls back and is broken again
    does not re-trigger, but a fresh swing high after it does.
    """
    out: dict[int, Armed] = {}
    taken: set[int] = set()
    for i, bar in enumerate(hourly):
        level = armed.get(bar.session)
        if level is None or level.level_id in taken:
            continue
        if bar.close > level.high:
            taken.add(level.level_id)
            out[i] = level
    return out


def load(symbol: str, cache: BarCache, *, strength: int = 3, swings: int = 2,
         atr_period: int = 14, sma_periods: tuple[int, ...] = SMA_PERIODS,
         require_downtrend: bool = True) -> SymbolData | None:
    """Assemble one symbol, or None when it cannot support the strategy.

    A symbol short of history for the longest SMA is NOT dropped here. Its
    early bars simply have no SMA value, and the gate refuses them — which is
    the honest outcome, because dropping the symbol would also throw away the
    later bars where the average is perfectly well defined.
    """
    hourly = cache.read(symbol, "60m")
    daily = cache.read(symbol, "1d")
    if len(hourly) < MIN_HOURLY or len(daily) < MIN_DAILY:
        return None

    weekly = levels_by_period(cache.read(symbol, WEEKLY), WEEKLY)
    if not weekly:
        return None
    monthly = levels_by_period(cache.read(symbol, MONTHLY), MONTHLY)

    # This project IS the downtrend breakout, so it keeps saying
    # `require_downtrend` at its own boundary; `structure.py` serves both sides
    # and so names the same switch for the trend each one needs.
    armed = armed_levels(daily, strength=strength, swings=swings,
                         require_trend=require_downtrend)
    data = SymbolData(symbol=symbol, hourly=hourly, weekly_cpr=weekly,
                      monthly_cpr=monthly, armed=armed,
                      atr=daily_atr(daily, atr_period),
                      prev_daily_close=_shift_one_session(
                          [(b.session, b.close) for b in daily]),
                      hourly_smas=rolling_smas(hourly, sma_periods)
                      if sma_periods else [],
                      daily_smas=daily_sma_map(daily, sma_periods))
    data.triggers = trigger_bars(hourly, armed)
    return data
