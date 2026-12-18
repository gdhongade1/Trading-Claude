"""Backtest statistics.

Expectancy in R is the headline, not win rate. A 70%-win strategy that risks 2
to make 1 loses money, and win rate alone hides that. Everything here is net of
costs, because gross numbers on a 15-minute hold are not an optimistic estimate
of a real result — they are a different quantity altogether.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass, field

from .runner import ExitReason, Trade


@dataclass
class Stats:
    label: str = "all"
    trades: int = 0
    wins: int = 0
    losses: int = 0
    win_rate: float = 0.0
    expectancy_r: float = 0.0
    avg_win_r: float = 0.0
    avg_loss_r: float = 0.0
    profit_factor: float = 0.0
    total_net_inr: float = 0.0
    total_costs_inr: float = 0.0
    gross_inr: float = 0.0
    max_drawdown_inr: float = 0.0
    max_drawdown_r: float = 0.0
    avg_bars_held: float = 0.0
    exits: dict[str, int] = field(default_factory=dict)
    ambiguous_bars: int = 0
    cost_share_of_gross: float = 0.0
    avg_target_r: float = 0.0        # reward:risk actually given to each trade
    breakeven_win_rate: float = 0.0  # win rate that avg_target_r requires
    expectancy_se: float = 0.0       # standard error of the mean R
    t_stat: float = 0.0              # expectancy / its own standard error

    def as_row(self) -> dict:
        return {
            "label": self.label,
            "trades": self.trades,
            "win_rate": round(self.win_rate, 1),
            "expectancy_r": round(self.expectancy_r, 3),
            "profit_factor": round(self.profit_factor, 2),
            "net_inr": round(self.total_net_inr, 0),
            "max_dd_r": round(self.max_drawdown_r, 2),
            "avg_bars": round(self.avg_bars_held, 1),
        }


def compute(trades: list[Trade], label: str = "all") -> Stats:
    s = Stats(label=label, trades=len(trades))
    if not trades:
        return s

    rs = [t.net_r for t in trades]
    wins = [t for t in trades if t.is_win]
    losses = [t for t in trades if not t.is_win]

    s.wins, s.losses = len(wins), len(losses)
    s.win_rate = 100.0 * s.wins / s.trades
    s.expectancy_r = sum(rs) / len(rs)
    s.avg_win_r = sum(t.net_r for t in wins) / len(wins) if wins else 0.0
    s.avg_loss_r = sum(t.net_r for t in losses) / len(losses) if losses else 0.0

    won = sum(t.net_inr for t in wins)
    lost = -sum(t.net_inr for t in losses)
    s.profit_factor = won / lost if lost > 0 else float("inf") if won > 0 else 0.0

    s.total_net_inr = sum(t.net_inr for t in trades)
    s.total_costs_inr = sum(t.costs_inr for t in trades)
    s.gross_inr = sum(t.gross_inr for t in trades)
    s.cost_share_of_gross = (
        100.0 * s.total_costs_inr / abs(s.gross_inr) if s.gross_inr else 0.0
    )
    s.avg_bars_held = sum(t.bars_held for t in trades) / s.trades
    s.ambiguous_bars = sum(1 for t in trades if t.ambiguous_bar)

    s.avg_target_r = sum(t.realised_target_r for t in trades) / s.trades
    # Win rate a 1:avg_target_r payoff needs just to break even, ignoring
    # costs. Printed next to the actual win rate so a target that is
    # arithmetically unsurvivable is visible before anyone tunes further.
    if s.avg_target_r > 0:
        s.breakeven_win_rate = 100.0 / (1.0 + s.avg_target_r)

    for t in trades:
        key = t.exit_reason.value if t.exit_reason else "open"
        s.exits[key] = s.exits.get(key, 0) + 1

    # How much of this is signal? A profit factor computed on a dozen trades
    # tells you almost nothing, and this project has produced several
    # exciting-looking cells at n < 20. The standard error of the mean R, and
    # the t-statistic against zero, make that visible without having to
    # remember to check the trade count.
    if s.trades > 1:
        sd = statistics.stdev(rs)
        s.expectancy_se = sd / (s.trades ** 0.5)
        s.t_stat = s.expectancy_r / s.expectancy_se if s.expectancy_se else 0.0

    s.max_drawdown_inr, s.max_drawdown_r = _drawdown(trades)
    return s


def verdict(s: Stats, min_trades: int = 100, min_t: float = 2.0) -> str:
    """A one-word read on whether a result is worth believing."""
    if s.trades < min_trades:
        return f"UNDERPOWERED (n={s.trades})"
    if abs(s.t_stat) < min_t:
        return "INCONCLUSIVE"
    return "PROFITABLE" if s.expectancy_r > 0 else "UNPROFITABLE"


def _drawdown(trades: list[Trade]) -> tuple[float, float]:
    """Peak-to-trough of the equity curve, in rupees and in R."""
    ordered = sorted(trades, key=lambda t: t.entry_ts)

    equity = peak = 0.0
    max_dd = 0.0
    equity_r = peak_r = 0.0
    max_dd_r = 0.0

    for t in ordered:
        equity += t.net_inr
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)

        equity_r += t.net_r
        peak_r = max(peak_r, equity_r)
        max_dd_r = max(max_dd_r, peak_r - equity_r)

    return max_dd, max_dd_r


# --------------------------------------------------------------------------- #
# breakdowns


def by_sweep(trades: list[Trade]) -> list[Stats]:
    """The question the strategy prose left open: does the sweep matter?"""
    return [
        compute([t for t in trades if t.swept], "swept"),
        compute([t for t in trades if not t.swept], "not swept"),
    ]


def by_level(trades: list[Trade]) -> list[Stats]:
    """At a support/resistance level versus in open space."""
    return [
        compute([t for t in trades if t.at_level], "at S/R"),
        compute([t for t in trades if not t.at_level], "no level"),
    ]


def by_level_strength(trades: list[Trade]) -> list[Stats]:
    """Does a level that has held more often work better?"""
    buckets = [(0, 0), (1, 1), (2, 3), (4, 6), (7, 999)]
    out = []
    for lo, hi in buckets:
        subset = [t for t in trades if lo <= t.level_strength <= hi]
        if subset:
            label = f"{lo} touches" if lo == hi else f"{lo}-{hi} touches"
            out.append(compute(subset, label))
    return out


def by_exit(trades: list[Trade]) -> list[Stats]:
    out = []
    for reason in ExitReason:
        subset = [t for t in trades if t.exit_reason is reason]
        if subset:
            out.append(compute(subset, reason.value))
    return out


def by_hour(trades: list[Trade]) -> list[Stats]:
    hours = sorted({t.entry_hour for t in trades})
    return [compute([t for t in trades if t.entry_hour == h], f"{h:02d}:00")
            for h in hours]


def by_symbol(trades: list[Trade], top: int = 10) -> list[Stats]:
    symbols = {t.symbol for t in trades}
    stats = [compute([t for t in trades if t.symbol == s], s) for s in symbols]
    stats.sort(key=lambda s: s.total_net_inr, reverse=True)
    return stats[:top]
