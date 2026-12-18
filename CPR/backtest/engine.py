"""The simulator: turn entry signals into filled, costed, closed trades.

Deliberately small, and explicit about the four ways a backtest of this shape
lies:

1. **Fills are at the NEXT bar's open.** The signal is a 1h CLOSE, so the
   earliest a market order can transact is the following bar. Filling at the
   signal close would book a price nobody could have had.
2. **A bar that OPENS beyond a level gapped through it**, and the fill is the
   open, not the level. A stop cannot protect across a gap, and for a swing
   trade held overnight that is the single largest difference between an
   honest result and a flattering one.
3. **When one bar spans both stop and target, which came first is unknowable.**
   The default assumes the stop, and the count is reported so you can see how
   much of the result rests on that assumption.
4. **Costs are delivery-rate**, because this holds for days or weeks. Indian
   delivery charges are roughly 0.222% round trip plus slippage — four times
   intraday STT and charged on both legs.

No portfolio cap: this measures the signal, so every setup is taken. A
concurrency limit would mix the edge with a capital-allocation decision.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum

from .strategy import STOPS, TARGETS, EntryParams, Levels, entry_signal, rr_target


class Exit(Enum):
    TARGET = "target"
    STOP = "stop"
    GAP_TARGET = "gap_target"
    GAP_STOP = "gap_stop"
    AMBIGUOUS = "ambiguous"
    TIME = "max_hold"
    END = "end_of_data"


@dataclass(frozen=True)
class Costs:
    """Delivery-rate round trip, as a single percentage each way."""

    # 0.222% statutory+brokerage round trip -> ~0.111% a leg.
    per_leg_pct: float = 0.111
    # The gap between a modelled fill and a real one. Zero here is fiction.
    slippage_pct: float = 0.05

    def buy(self, price: float) -> float:
        return price * (1.0 + self.slippage_pct / 100.0)

    def sell(self, price: float) -> float:
        return price * (1.0 - self.slippage_pct / 100.0)

    def leg(self, value: float) -> float:
        return abs(value) * self.per_leg_pct / 100.0


@dataclass
class Trade:
    symbol: str
    entry_ts: datetime
    entry: float
    stop: float
    target: float
    stop_rule: str
    target_rule: str
    exit_ts: datetime | None = None
    exit_price: float = 0.0
    reason: Exit | None = None
    bars_held: int = 0
    gross_pct: float = 0.0
    net_pct: float = 0.0
    ambiguous: bool = False
    gapped: bool = False

    @property
    def risk_pct(self) -> float:
        return (self.entry - self.stop) / self.entry * 100.0

    @property
    def net_r(self) -> float:
        """P&L in multiples of the risk taken - the only comparable unit."""
        r = self.risk_pct
        return self.net_pct / r if r > 0 else 0.0

    @property
    def is_win(self) -> bool:
        return self.net_pct > 0


@dataclass
class Result:
    stop_rule: str
    target_rule: str
    trades: list[Trade] = field(default_factory=list)
    signals: int = 0
    skipped: dict[str, int] = field(default_factory=dict)

    def skip(self, why: str) -> None:
        self.skipped[why] = self.skipped.get(why, 0) + 1


@dataclass(frozen=True)
class Rules:
    """The strategy half of a backtest: what signals, and what the exits mean.

    Everything above this line — next-bar-open fills, gaps filling at the open,
    a bar spanning both levels booking the stop and being counted — is about
    *honesty*, not about any one setup, and must not be re-derived per strategy.
    So a different strategy injects its three pieces here and inherits the
    rest. `DowBreakout` is the first caller to do so; passing nothing keeps the
    weekly-CPR entry this package was written for.
    """

    signal: Callable[[int, object, object], object | None]
    stops: dict[str, Callable[[object], float | None]]
    targets: dict[str, Callable[[object], float | None]]


DEFAULT_RULES = Rules(signal=entry_signal, stops=STOPS, targets=TARGETS)


def _resolve(levels: Levels, stop_rule: str, target_rule: str,
             rules: Rules = DEFAULT_RULES) -> tuple[float, float] | None:
    stop = rules.stops[stop_rule](levels)
    if stop is None:
        return None
    if target_rule.startswith("rr"):
        target = rr_target(levels.entry, stop, float(target_rule[2:]))
    else:
        target = rules.targets[target_rule](levels)
    if target is None or target <= levels.entry:
        return None
    return stop, target


def run(data, stop_rule: str, target_rule: str,
        params: EntryParams | None = None,
        costs: Costs | None = None,
        max_hold_bars: int = 0,
        intrabar: str = "stop_first",
        rules: Rules | None = None) -> Result:
    """Walk one symbol's 1h bars and book whatever the rule pair produces."""
    rules = rules or DEFAULT_RULES
    params = params if params is not None else EntryParams()
    costs = costs or Costs()
    out = Result(stop_rule=stop_rule, target_rule=target_rule)
    bars = data.hourly
    open_trade: Trade | None = None
    pending: Levels | None = None

    for i, bar in enumerate(bars):
        # 1. An open position is managed before anything else this bar.
        if open_trade is not None:
            if _advance(open_trade, bar, costs, max_hold_bars, intrabar):
                out.trades.append(open_trade)
                open_trade = None

        # 2. A signal from the PREVIOUS bar fills at this bar's open.
        if open_trade is None and pending is not None:
            resolved = _resolve(pending, stop_rule, target_rule, rules)
            pending = None
            if resolved is None:
                out.skip("no_valid_levels")
            else:
                stop, target = resolved
                raw = bar.open
                risk = (raw - stop) / raw * 100.0 if raw > 0 else 0.0
                if risk <= 0:
                    out.skip("gapped_through_stop")
                elif params.max_risk_pct and risk > params.max_risk_pct:
                    out.skip("risk_too_wide")
                elif risk < params.min_risk_pct:
                    out.skip("risk_too_tight")
                else:
                    open_trade = Trade(
                        symbol=data.symbol, entry_ts=bar.ts,
                        entry=costs.buy(raw), stop=stop, target=target,
                        stop_rule=stop_rule, target_rule=target_rule)

        # 3. Only now does the bar produce a signal of its own.
        if open_trade is None and pending is None:
            levels = rules.signal(i, data, params)
            if levels is not None:
                out.signals += 1
                if i + 1 < len(bars):
                    pending = levels
                else:
                    out.skip("no_next_bar")

    if open_trade is not None:
        _close(open_trade, bars[-1], bars[-1].close, Exit.END, costs)
        out.trades.append(open_trade)
    return out


def _advance(t: Trade, bar, costs: Costs, max_hold: int, intrabar: str) -> bool:
    """Advance one open trade by one bar. True when it closed."""
    t.bars_held += 1

    # A gap through a level fills at the OPEN, not the level.
    if bar.open <= t.stop:
        t.gapped = True
        _close(t, bar, bar.open, Exit.GAP_STOP, costs)
        return True
    if bar.open >= t.target:
        t.gapped = True
        _close(t, bar, bar.open, Exit.GAP_TARGET, costs)
        return True

    hit_stop = bar.low <= t.stop
    hit_target = bar.high >= t.target
    if hit_stop and hit_target:
        t.ambiguous = True
        if intrabar == "target_first":
            _close(t, bar, t.target, Exit.TARGET, costs)
        elif intrabar == "skip":
            _close(t, bar, bar.close, Exit.AMBIGUOUS, costs)
        else:
            _close(t, bar, t.stop, Exit.STOP, costs)
        return True
    if hit_stop:
        _close(t, bar, t.stop, Exit.STOP, costs)
        return True
    if hit_target:
        _close(t, bar, t.target, Exit.TARGET, costs)
        return True
    if max_hold and t.bars_held >= max_hold:
        _close(t, bar, bar.close, Exit.TIME, costs)
        return True
    return False


def _close(t: Trade, bar, raw_exit: float, reason: Exit, costs: Costs) -> None:
    exit_price = costs.sell(raw_exit)
    t.exit_ts = bar.ts
    t.exit_price = exit_price
    t.reason = reason
    t.gross_pct = (exit_price - t.entry) / t.entry * 100.0
    # Both legs pay. Expressed in percent of the entry so trades of different
    # sizes and prices are comparable.
    toll = costs.per_leg_pct * 2.0
    t.net_pct = t.gross_pct - toll


def all_rule_pairs(extra_targets: tuple[str, ...] = ("rr1.0", "rr2.0", "rr3.0"),
                   rules: Rules | None = None) -> list[tuple[str, str]]:
    """Every (stop, target) combination the grid searches."""
    rules = rules or DEFAULT_RULES
    targets = list(rules.targets) + list(extra_targets)
    return [(s, t) for s in rules.stops for t in targets]
