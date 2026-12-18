"""The entry rule, and the exit levels the grid searches over.

Entry: a 1h candle CLOSES above the weekly CPR (above TC) and above every
moving average. Only the bar that first crosses up counts — once a stock is
trending above its CPR every subsequent 1h bar also satisfies the condition,
so without a crossing rule the strategy would "enter" hundreds of times in one
move and the statistics would describe the trend, not the signal.

Exits are named level-pickers rather than numbers, because the question asked
was *which levels work*, not *what multiple works*. Each one resolves against
the weekly CPR in force at entry and the moving averages at entry, so a
configuration is a (stop, target) pair of names and the grid is their product.

**The levels are STATIC for the life of the trade** — taken from the CPR
governing the entry week, not refreshed as weeks roll. That matches what "buy
above the weekly CPR, target weekly R1" means to a reader, and it keeps a
trade's reward:risk fixed at the moment it is taken. A rolling variant is a
different strategy and would need its own row in the grid.
"""

from __future__ import annotations

from dataclasses import dataclass

from cprscan.indicator import Cpr


@dataclass(frozen=True)
class Levels:
    """Everything available to an exit rule at the moment of entry."""

    cpr: Cpr                      # the weekly CPR in force
    smas: dict[int, float]
    entry: float
    monthly: Cpr | None = None    # the monthly CPR in force, when available


# --- stop candidates ------------------------------------------------------- #
# Each returns a price BELOW the entry, or None when it cannot (which the
# engine treats as "this setup is not takeable under this rule" rather than
# silently substituting something else).

def _below(value: float | None, entry: float) -> float | None:
    return value if value is not None and value < entry else None


STOPS = {
    # The bottom of the central range: price has fallen back through the whole
    # CPR, which is the cleanest invalidation of "closed above it".
    "cpr_bc": lambda L: _below(L.cpr.bc, L.entry),
    # The pivot itself - tighter, inside the range.
    "cpr_pivot": lambda L: _below(L.cpr.pivot, L.entry),
    # The first weekly support below.
    "cpr_s1": lambda L: _below(L.cpr.s1, L.entry),
    "cpr_s2": lambda L: _below(L.cpr.s2, L.entry),
    # Back under a moving average: the trend condition that allowed the entry
    # has failed.
    "sma20": lambda L: _below(L.smas.get(20), L.entry),
    "sma50": lambda L: _below(L.smas.get(50), L.entry),
    "sma200": lambda L: _below(L.smas.get(200), L.entry),
}

# --- target candidates ----------------------------------------------------- #

def _above(value: float | None, entry: float) -> float | None:
    return value if value is not None and value > entry else None


TARGETS = {
    "cpr_r1": lambda L: _above(L.cpr.r1, L.entry),
    "cpr_r2": lambda L: _above(L.cpr.r2, L.entry),
    "cpr_r3": lambda L: _above(L.cpr.r3, L.entry),
    # MONTHLY levels. The hypothesis being tested: weekly R1/R2/R3 lost to a
    # fixed 3R because they sit too close to a 7-8% stop, so a reward:risk
    # under 1 is locked in at entry. Monthly levels are much further out and
    # may not suffer that geometry.
    "mth_tc": lambda L: _above(L.monthly.tc, L.entry) if L.monthly else None,
    "mth_r1": lambda L: _above(L.monthly.r1, L.entry) if L.monthly else None,
    "mth_r2": lambda L: _above(L.monthly.r2, L.entry) if L.monthly else None,
    "mth_r3": lambda L: _above(L.monthly.r3, L.entry) if L.monthly else None,
}


def rr_target(entry: float, stop: float, multiple: float) -> float:
    """A fixed reward:risk target, for comparison against the level-based ones.

    Included as the control: if no CPR level beats a plain 2R, then the levels
    are decoration and the honest answer is to use a multiple.
    """
    return entry + (entry - stop) * multiple


@dataclass(frozen=True)
class EntryParams:
    sma_periods: tuple[int, ...] = (20, 50, 200)
    sma_basis: str = "60m"            # 60m | 1d
    # Require the PREVIOUS 1h close to be at or below TC, so only the crossing
    # bar signals.
    require_cross: bool = True
    # Skip an entry whose stop would be further than this from it. 0 = off.
    max_risk_pct: float = 0.0
    min_risk_pct: float = 0.05
    # Scanner filter 4: take the entry only while price is still BELOW the
    # monthly CPR, so the monthly level is overhead and can serve as a target.
    require_below_monthly: bool = False


def entry_signal(i: int, data, params: EntryParams) -> Levels | None:
    """Does the 1h bar at index `i` complete the entry condition?

    Returns the levels to trade it with, or None. Reads nothing after bar `i`.
    """
    bar = data.hourly[i]
    cpr = data.cpr_at(bar.session)
    if cpr is None:
        return None
    smas = data.smas[i]
    if not smas:
        return None

    if bar.close <= cpr.tc:
        return None
    if not all(bar.close > v for v in smas.values()):
        return None

    monthly = data.monthly_at(bar.session)
    if params.require_below_monthly:
        # No monthly level means the condition cannot be evaluated; refusing
        # is the safe reading, since admitting it would silently mix gated and
        # ungated trades in one result.
        if monthly is None or bar.close >= monthly.tc:
            return None

    if params.require_cross:
        if i == 0:
            return None
        prev = data.hourly[i - 1]
        prev_cpr = data.cpr_at(prev.session)
        # A crossing means the previous close was NOT already above the CPR it
        # was governed by. Comparing against the previous bar's own CPR matters
        # across a week boundary, where the level itself moves.
        if prev_cpr is not None and prev.close > prev_cpr.tc:
            return None

    return Levels(cpr=cpr, smas=dict(smas), entry=bar.close, monthly=monthly)
