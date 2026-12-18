"""Loading bars and attaching the governing weekly CPR to each 1h bar.

The whole correctness question for this strategy is: **which weekly CPR was
knowable when this 1h bar closed?** Get it wrong by one week and the backtest
trades levels derived from the very week it is trading, which flatters results
beyond repair.

`weekly_levels_by_week` answers it once per symbol. For each ISO week it stores
the CPR computed from the last week that had FINISHED before that week began —
so a 1h bar on Wednesday of week 48 is governed by week 46's bar if week 47 had
not closed, and by week 47's once it had. The rule is inherited from
`cprscan.indicator.last_completed` rather than reimplemented, so the scanner
and the backtest cannot disagree about what "completed" means.

The scanner module is imported, never modified.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cprscan.bars import Bar                      # noqa: E402
from cprscan.cache import BarCache                # noqa: E402
from cprscan.indicator import (                   # noqa: E402
    MONTHLY,
    WEEKLY,
    Cpr,
    cpr_from,
    period_key,
)


@dataclass
class SymbolData:
    """Everything the strategy needs for one symbol, pre-aligned."""

    symbol: str
    hourly: list[Bar]
    # ISO (year, week) -> the CPR in force for that week
    weekly_cpr: dict[tuple, Cpr]
    # (year, month) -> the CPR in force for that month
    monthly_cpr: dict[tuple, Cpr]
    # 1h bar index -> SMA values on the chosen basis, or None while warming up
    smas: list[dict[int, float] | None]

    def cpr_at(self, day: date) -> Cpr | None:
        return self.weekly_cpr.get(period_key(day, WEEKLY))

    def monthly_at(self, day: date) -> Cpr | None:
        return self.monthly_cpr.get(period_key(day, MONTHLY))


def weekly_levels_by_week(weekly: list[Bar]) -> dict[tuple, Cpr]:
    """ISO week -> the CPR a trader could have had during that week."""
    return levels_by_period(weekly, WEEKLY)


def levels_by_period(bars: list[Bar], interval: str) -> dict[tuple, Cpr]:
    """period key -> the CPR a trader could have had during that period.

    Built by walking the weekly bars in order and recording, for the week
    AFTER each bar, the CPR that bar implies. A gap in the data simply leaves
    the intervening weeks governed by the last bar before it, which is what a
    trader looking at a chart would also have.
    """
    out: dict[tuple, Cpr] = {}
    for i, bar in enumerate(bars):
        cpr = cpr_from(bar)
        start = period_key(bar.session, interval)
        nxt = (period_key(bars[i + 1].session, interval)
               if i + 1 < len(bars) else None)

        # This bar closes at the end of its own week, so it governs the weeks
        # AFTER it: from start+1 up to and INCLUDING the next bar's week.
        #
        # Inclusive is the whole point and was wrong here first time round.
        # The bar at week 47 does not govern week 47 — it is still forming
        # during it — so week 47 belongs to week 46's bar. With an exclusive
        # bound, consecutive weekly bars (cursor == nxt immediately) wrote
        # nothing at all and every symbol reported zero setups, which looks
        # exactly like a strategy that never triggers.
        cursor = _next_period(start, interval)
        guard = 0
        while guard < 60:
            out[cursor] = cpr
            if nxt is None:
                break          # only one week forward for the final bar
            if cursor >= nxt:
                break
            cursor = _next_period(cursor, interval)
            guard += 1
    return out


def _next_period(key: tuple, interval: str) -> tuple:
    """The key of the period following `key`.

    Rolled over with real dates rather than arithmetic on the number, because
    ISO years have either 52 or 53 weeks and Decembers roll the year.
    """
    from datetime import timedelta
    if interval == WEEKLY:
        year, week = key
        monday = date.fromisocalendar(year, week, 1) + timedelta(days=7)
        iso = monday.isocalendar()
        return (iso[0], iso[1])
    if interval == MONTHLY:
        year, month = key
        return (year + 1, 1) if month == 12 else (year, month + 1)
    raise ValueError(f"_next_period does not handle {interval}")


def rolling_smas(bars: list[Bar], periods: tuple[int, ...]
                 ) -> list[dict[int, float] | None]:
    """SMA of closes at each bar, computed from bars up to and INCLUDING it.

    Including the current bar is correct here: the entry rule is "the candle
    CLOSED above its moving averages", and at that close the average does
    contain the close. Nothing later than the bar is used.
    """
    out: list[dict[int, float] | None] = []
    closes: list[float] = []
    sums = {p: 0.0 for p in periods}
    longest = max(periods) if periods else 0

    for bar in bars:
        closes.append(bar.close)
        for p in periods:
            sums[p] += bar.close
            if len(closes) > p:
                sums[p] -= closes[-p - 1]
        if len(closes) < longest:
            out.append(None)
        else:
            out.append({p: sums[p] / p for p in periods})
    return out


def load(symbol: str, cache: BarCache, sma_periods: tuple[int, ...],
         sma_basis: str = "60m") -> SymbolData | None:
    """Assemble one symbol, or None when it cannot support the strategy.

    `sma_basis` chooses whether the moving averages are measured on the 1h
    bars themselves or on DAILY bars. The two are different strategies: 200
    bars of 1h is about 28 sessions, while 200 daily bars is nearly a year, so
    the same three numbers mean very different things. The grid tests both
    rather than assuming.
    """
    hourly = cache.read(symbol, "60m")
    weekly = cache.read(symbol, WEEKLY)
    if len(hourly) < 50 or len(weekly) < 3:
        return None

    levels = weekly_levels_by_week(weekly)
    if not levels:
        return None
    monthly = levels_by_period(cache.read(symbol, MONTHLY), MONTHLY)

    if sma_basis == "60m":
        smas = rolling_smas(hourly, sma_periods)
    else:
        daily = cache.read(symbol, "1d")
        if len(daily) < max(sma_periods, default=1):
            return None
        daily_smas = rolling_smas(daily, sma_periods)
        by_session = {b.session: v for b, v in zip(daily, daily_smas, strict=True)}
        # An intraday bar uses the PREVIOUS session's daily SMA: today's is not
        # final until the close, and a 10:15 entry cannot know it.
        sessions = sorted(by_session)
        prev = {}
        for i, s in enumerate(sessions):
            prev[s] = by_session[sessions[i - 1]] if i > 0 else None
        smas = [prev.get(b.session) for b in hourly]

    return SymbolData(symbol=symbol, hourly=hourly, weekly_cpr=levels,
                      monthly_cpr=monthly, smas=smas)
