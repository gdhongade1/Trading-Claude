"""How far did a trade go the right way before it went the wrong way?

The question this answers: **of the trades that ended at the stop, how much
profit were they showing first?** If losers routinely run +1 R before turning
round, a breakeven stop or a partial exit is worth money. If they mostly go
straight to the stop, both ideas cost money and add nothing.

### Measured, not inferred

Maximum favourable excursion is the highest HIGH between the entry bar and the
exit bar, against the filled entry price. The engine does not track it — it
books entry, exit and reason — so it is recomputed here by re-walking the same
hourly bars the trade lived through. Nothing is simulated differently; this is
a read of what already happened.

Two numbers are reported for each trade and they are not the same:

- **raw MFE** — the best unrealised price, against the entry fill.
- **net MFE** — the same, minus the round-trip toll and the exit slippage.
  This is what you could actually have *banked* by selling at the high. Indian
  delivery costs are ~0.222% plus slippage, so a trade that printed +0.20% in
  your favour never had any money in it.

The distinction matters most for exactly the rule people reach for after
seeing an MFE table — "move the stop to breakeven" — because breakeven at the
*price* you paid is a small loss after costs.

### The `--breakeven` what-if is a different strategy, not a statistic

Moving a stop changes which bars the trade sees, so it cannot be read off the
existing trades. `breakeven_what_if` re-walks each trade and applies the rule
honestly, including the case that decides whether it is any good: a winner
that first runs to the arming threshold, falls back to touch breakeven, and
*would have gone on to the target*. Those are the trades the rule costs you,
and a table that counts only the losers it saves is an advertisement.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass

from . import bootstrap  # noqa: F401  - puts the sibling projects on sys.path

from backtest.engine import Costs, Exit   # noqa: E402

STOP_EXITS = (Exit.STOP, Exit.GAP_STOP)


@dataclass(frozen=True, slots=True)
class Excursion:
    symbol: str
    reason: Exit
    risk_pct: float
    net_r: float
    mfe_pct: float        # best unrealised gain, against the entry fill
    mfe_net_pct: float    # the same, after the toll you would pay to take it
    mfe_r: float          # raw MFE in multiples of the risk taken
    bars_to_peak: int

    @property
    def never_green(self) -> bool:
        return self.mfe_net_pct <= 0.0


def _bars_between(data, trade) -> list:
    """The hourly bars the trade was open for, entry bar through exit bar."""
    out = []
    for bar in data.hourly:
        if bar.ts < trade.entry_ts:
            continue
        out.append(bar)
        if trade.exit_ts is not None and bar.ts >= trade.exit_ts:
            break
    return out


def measure(data, trades, costs: Costs | None = None) -> list[Excursion]:
    """One `Excursion` per trade, in the order given."""
    costs = costs or Costs()
    toll = costs.per_leg_pct * 2.0
    out: list[Excursion] = []
    for t in trades:
        bars = _bars_between(data, t)
        if not bars:
            continue
        # Seeded from the first bar, NOT from the entry price. Flooring it at
        # the entry would report 0.00% for a trade whose high never reached
        # the fill, which reads as "it got back to breakeven" when it did not.
        # The fill carries slippage, so that case is real.
        peak, at = bars[0].high, 0
        for i, bar in enumerate(bars):
            if bar.high > peak:
                peak, at = bar.high, i
        mfe = (peak - t.entry) / t.entry * 100.0
        # Selling at the peak still pays slippage on the way out and both
        # legs of the toll.
        net = (costs.sell(peak) - t.entry) / t.entry * 100.0 - toll
        out.append(Excursion(
            symbol=t.symbol, reason=t.reason, risk_pct=t.risk_pct,
            net_r=t.net_r, mfe_pct=mfe, mfe_net_pct=net,
            mfe_r=mfe / t.risk_pct if t.risk_pct > 0 else 0.0,
            bars_to_peak=at))
    return out


def breakeven_what_if(data, trades, arm_at_r: float,
                      costs: Costs | None = None) -> dict:
    """What moving the stop to breakeven after `arm_at_r` would have done.

    Re-walks each trade. Once the high has reached `arm_at_r`, a later touch
    of the entry price closes it at breakeven — a small net LOSS, because the
    toll is still due. Returns the losers rescued, the winners truncated, and
    the expectancy the rule would have produced.
    """
    costs = costs or Costs()
    toll = costs.per_leg_pct * 2.0
    rescued = truncated = unchanged = 0
    new_rs: list[float] = []

    for t in trades:
        risk = t.entry - t.stop
        if risk <= 0:
            continue
        arm = t.entry + risk * arm_at_r
        armed = False
        outcome: float | None = None

        for bar in _bars_between(data, t):
            # Order within the bar matters and is unknowable, so take the
            # pessimistic reading: a bar that both arms and retraces is
            # treated as having retraced after arming.
            if armed and bar.low <= t.entry:
                outcome = ((costs.sell(t.entry) - t.entry) / t.entry * 100.0
                           - toll)
                break
            if bar.high >= arm:
                armed = True
                if bar.low <= t.entry:
                    outcome = ((costs.sell(t.entry) - t.entry) / t.entry
                               * 100.0 - toll)
                    break

        if outcome is None:
            unchanged += 1
            new_rs.append(t.net_r)
            continue
        new_r = outcome / t.risk_pct if t.risk_pct > 0 else 0.0
        new_rs.append(new_r)
        if t.net_r < new_r:
            rescued += 1
        elif t.net_r > new_r:
            truncated += 1
        else:
            unchanged += 1

    return {"arm_at_r": arm_at_r, "rescued": rescued, "truncated": truncated,
            "unchanged": unchanged,
            "exp_r": statistics.mean(new_rs) if new_rs else 0.0,
            "n": len(new_rs)}


def quantiles(xs: list[float], points=(0, 10, 25, 50, 75, 90, 100)
              ) -> dict[int, float]:
    """Percentiles by nearest rank — no interpolation, so every value printed
    is a number some trade actually produced."""
    if not xs:
        return {}
    s = sorted(xs)
    out = {}
    for p in points:
        idx = min(len(s) - 1, max(0, round(p / 100.0 * (len(s) - 1))))
        out[p] = s[idx]
    return out
