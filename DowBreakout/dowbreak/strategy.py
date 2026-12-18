"""The entry rule and the exit levels the grid searches over.

### Entry, in the words of the spec

> 1. Dow downtrend on the daily, then price breaks the lowest high.
> 2. Price above the monthly CPR on the daily, and above the weekly CPR on
>    the hourly. Price above the 20, 50 and 200 SMA on the hourly AND on the
>    daily.
> 3. Enter on the breakout candle, hourly.

Step 1 is `structure.armed_levels` and step 3 is `data.triggers` — both
resolved before this module runs, so `entry_signal` is a pure test of the
step 2 gates against a precomputed trigger.

### The moving-average gate pulls against step 1

Worth saying plainly, because it is the reason this filter is costly rather
than free: step 1 requires a daily DOWNTREND — lower highs and lower lows —
and the daily 20 SMA sits above price for most of one. Demanding the breakout
close above all three daily averages while the daily structure is still
falling is a narrow intersection, and it is narrow by construction, not by
accident. `--no-daily-smas` and `--no-hourly-smas` exist so the ablation can
price each half of it.

### "In the daily timeframe", read honestly

The monthly gate is specified on the daily timeframe and the weekly gate on
the hourly. At 10:15 on a Tuesday there is no Tuesday daily close, so the
daily reading can only be **Monday's** close. `monthly_on_daily_close` makes
that literal; left off, both gates read the hourly close that triggered the
entry, which is the more current number and never the more flattering one.
Both are offered because the difference is a real design choice and small
enough to measure rather than argue about.

### Why both gates are switchable

A read-only probe over three years of F&O said the weekly gate rejects about
5% of candidates — a stock that has just broken a daily swing high is
essentially always already above its weekly CPR. A filter that admits 95% of
what reaches it is not a filter, and the ablation has to be able to say so.

### The exits, and what the R-multiples are for

`CPR/backtest` has already found once that target *distance* is what moves the
result, not which named level supplies it. `rr1.0`/`rr2.0`/`rr3.0` are in the
grid to catch that again: if no CPR level beats a plain multiple of the risk,
the levels are decoration and the honest report says so.

Levels are **static for the life of the trade** — taken from the period in
force at entry, not refreshed as weeks roll. That fixes the reward:risk at the
moment the trade is taken, which is what the rule means to a reader.
"""

from __future__ import annotations

from dataclasses import dataclass

from . import bootstrap  # noqa: F401  - puts the sibling projects on sys.path
from .structure import Armed

from cprscan.indicator import Cpr   # noqa: E402


@dataclass(frozen=True)
class DowLevels:
    """Everything an exit rule can see at the moment of entry."""

    entry: float             # the hourly close that broke the level
    level: Armed             # the Dow high broken, and the swing low under it
    breakout_low: float      # the low of the hourly candle that broke it
    cpr: Cpr | None          # weekly CPR in force
    monthly: Cpr | None      # monthly CPR in force
    atr: float | None        # daily ATR knowable at entry

    @property
    def swing_low(self) -> float:
        return self.level.swing_low


def _below(value: float | None, entry: float) -> float | None:
    """A stop is only a stop if it is under the entry. None means 'this rule
    cannot be applied here', which the engine treats as not-takeable rather
    than quietly substituting something else."""
    return value if value is not None and value < entry else None


def _above(value: float | None, entry: float) -> float | None:
    return value if value is not None and value > entry else None


STOPS = {
    # Dow's own stop: below the last lower low. If price goes back under it,
    # the reversal the trade was taken on did not happen. Correct, and often
    # far away — which is why max_risk_pct exists.
    "dow_swing_low": lambda L: _below(L.swing_low, L.entry),
    # The trigger candle's low. Tightest of the set; the breakout failed if
    # price gives back the whole candle that made it.
    "breakout_low": lambda L: _below(L.breakout_low, L.entry),
    # Back under the central range: the "above the CPR" condition has failed.
    "wk_bc": lambda L: _below(L.cpr.bc, L.entry) if L.cpr else None,
    "mth_bc": lambda L: _below(L.monthly.bc, L.entry) if L.monthly else None,
    # Volatility-scaled, independent of structure — the control for the
    # structural stops in the same way rr targets control the level targets.
    "atr2": lambda L: _below(L.entry - 2.0 * L.atr, L.entry) if L.atr else None,
}

TARGETS = {
    "wk_r1": lambda L: _above(L.cpr.r1, L.entry) if L.cpr else None,
    "wk_r2": lambda L: _above(L.cpr.r2, L.entry) if L.cpr else None,
    "wk_r3": lambda L: _above(L.cpr.r3, L.entry) if L.cpr else None,
    "mth_tc": lambda L: _above(L.monthly.tc, L.entry) if L.monthly else None,
    "mth_r1": lambda L: _above(L.monthly.r1, L.entry) if L.monthly else None,
    "mth_r2": lambda L: _above(L.monthly.r2, L.entry) if L.monthly else None,
    "mth_r3": lambda L: _above(L.monthly.r3, L.entry) if L.monthly else None,
}


@dataclass(frozen=True)
class DowParams:
    require_weekly_cpr: bool = True
    require_monthly_cpr: bool = True
    # Read the monthly gate off the previous DAILY close rather than the
    # hourly close that triggered the entry.
    monthly_on_daily_close: bool = False
    # The moving-average gate: the breakout close must clear every one of
    # these, on the hourly series and on the daily series.
    sma_periods: tuple[int, ...] = (20, 50, 200)
    require_hourly_smas: bool = True
    require_daily_smas: bool = True
    max_risk_pct: float = 0.0
    min_risk_pct: float = 0.05


def gates_pass(i: int, data, params: DowParams) -> bool:
    """Do the step-2 conditions hold at hourly bar `i`? Says nothing about
    whether the bar is a breakout.

    Split out from `entry_signal` so the random-entry control can hold the
    screen constant without restating it. An earlier version of `control.py`
    did restate it, fell a gate behind when the moving averages were added,
    and silently drew its random entries from a LESS screened pool than the
    setup faced — which makes the control easy to beat and the comparison
    worthless. One definition, two callers.
    """
    bar = data.hourly[i]
    # A gate that cannot be evaluated REFUSES. Admitting it would silently
    # mix gated and ungated entries into one number, which is the failure
    # mode an ablation is supposed to detect.
    if params.require_weekly_cpr:
        cpr = data.cpr_at(bar.session)
        if cpr is None or bar.close <= cpr.tc:
            return False
    if params.require_monthly_cpr:
        monthly = data.monthly_at(bar.session)
        if monthly is None:
            return False
        price = (data.prev_daily_close.get(bar.session)
                 if params.monthly_on_daily_close else bar.close)
        if price is None or price <= monthly.tc:
            return False
    if params.require_hourly_smas and not _clears(bar.close,
                                                  data.hourly_smas_at(i)):
        return False
    return not (params.require_daily_smas
                and not _clears(bar.close, data.daily_smas_at(bar.session)))


def entry_signal(i: int, data, params: DowParams) -> DowLevels | None:
    """Does the hourly bar at index `i` complete the entry? Reads nothing
    after bar `i`."""
    level = data.triggers.get(i)
    if level is None or not gates_pass(i, data, params):
        return None
    bar = data.hourly[i]
    return DowLevels(entry=bar.close, level=level, breakout_low=bar.low,
                     cpr=data.cpr_at(bar.session),
                     monthly=data.monthly_at(bar.session),
                     atr=data.atr.get(bar.session))


def _clears(close: float, smas: dict[int, float] | None) -> bool:
    """Is the close above EVERY moving average?

    `None` — still warming up — is a refusal, not a pass. A symbol whose 200
    SMA does not exist yet has not satisfied the condition; admitting it would
    quietly let the early, thinly-covered part of the sample in under a
    different rule from the rest.
    """
    return bool(smas) and all(close > v for v in smas.values())
