"""Console and CSV output for a backtest run.

Every report carries the config fingerprint and the sample it was computed on.
A result without its parameter set and its window is not a result.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from ..paths import ensure_dir
from ..version import CODE_VERSION
from .metrics import Stats, verdict as metrics_verdict
from .runner import Trade

LINE = "-" * 78


def _table(rows: list[Stats]) -> list[str]:
    if not rows:
        return ["  (none)"]
    head = (f"  {'':<16} {'trades':>7} {'win%':>7} {'exp R':>8} "
            f"{'PF':>7} {'net Rs':>12} {'maxDD R':>9}")
    out = [head, "  " + "-" * 74]
    for s in rows:
        pf = "inf" if s.profit_factor == float("inf") else f"{s.profit_factor:.2f}"
        out.append(
            f"  {s.label:<16} {s.trades:>7} {s.win_rate:>6.1f}% "
            f"{s.expectancy_r:>8.3f} {pf:>7} {s.total_net_inr:>12,.0f} "
            f"{s.max_drawdown_r:>9.2f}"
        )
    return out


def render(overall: Stats, breakdowns: dict[str, list[Stats]],
           meta: dict) -> str:
    lines: list[str] = [
        LINE,
        f"LLReclaim backtest v{CODE_VERSION}",
        LINE,
    ]
    for k, v in meta.items():
        lines.append(f"  {k:<22} {v}")
    lines.append(LINE)

    if overall.trades == 0:
        lines += [
            "",
            "  NO TRADES.",
            "",
            "  That is a result, not a bug. The usual causes, in order of how",
            "  often they are the real one:",
            "    - the trend filter rejected every setup (try --trend-filter none)",
            "    - too few bars cached (run `llr.py fetch` first)",
            "    - pivot_strength too high for a 25-bar session",
            "    - the 4-bar sequence rarely completes before the entry cutoff",
            LINE,
        ]
        return "\n".join(lines)

    lines += [
        "",
        f"  trades              {overall.trades}",
        f"  win rate            {overall.win_rate:.1f}%  "
        f"({overall.wins}W / {overall.losses}L)",
        f"  expectancy          {overall.expectancy_r:+.3f} R per trade  "
        f"(+/- {overall.expectancy_se:.3f} SE, t = {overall.t_stat:+.2f})",
        f"  verdict             {metrics_verdict(overall)}",
        f"  profit factor       {overall.profit_factor:.2f}",
        f"  avg win / avg loss  {overall.avg_win_r:+.2f} R / {overall.avg_loss_r:+.2f} R",
        f"  reward:risk given   {overall.avg_target_r:.2f} R  "
        f"(needs {overall.breakeven_win_rate:.1f}% wins before costs; "
        f"got {overall.win_rate:.1f}%)",
        f"  net                 Rs {overall.total_net_inr:,.0f}",
        f"  gross               Rs {overall.gross_inr:,.0f}",
        f"  costs               Rs {overall.total_costs_inr:,.0f}  "
        f"({overall.cost_share_of_gross:.1f}% of gross)",
        f"  max drawdown        {overall.max_drawdown_r:.2f} R  "
        f"(Rs {overall.max_drawdown_inr:,.0f})",
        f"  avg hold            {overall.avg_bars_held:.1f} bars",
        "",
        f"  exits               {overall.exits}",
    ]

    if overall.ambiguous_bars:
        pct = 100.0 * overall.ambiguous_bars / overall.trades
        lines += [
            "",
            f"  !! {overall.ambiguous_bars} trades ({pct:.1f}%) hit stop AND target in one bar.",
            "     Which came first is unknowable at this timeframe; the configured",
            "     policy decided them. Treat that share of the result as assumed,",
            "     not measured.",
        ]

    for title, rows in breakdowns.items():
        lines += ["", f"  {title}:"]
        lines += _table(rows)

    lines += ["", LINE]
    return "\n".join(lines)


def write_trades_csv(trades: list[Trade], path: str | Path) -> Path:
    import pandas as pd

    rows = [{
        "symbol": t.symbol,
        "entry_ts": t.entry_ts,
        "exit_ts": t.exit_ts,
        "entry_price": round(t.entry_price, 2),
        "exit_price": round(t.exit_price, 2),
        "stop": round(t.stop, 2),
        "target": round(t.target, 2),
        "shares": t.shares,
        "exit_reason": t.exit_reason.value if t.exit_reason else "",
        "bars_held": t.bars_held,
        "gross_inr": round(t.gross_inr, 2),
        "costs_inr": round(t.costs_inr, 2),
        "net_inr": round(t.net_inr, 2),
        "net_r": round(t.net_r, 4),
        "swept": t.swept,
        "delayed_by_confirmation": t.delayed,
        "ambiguous_bar": t.ambiguous_bar,
        "trend_filter": t.trend_filter,
    } for t in sorted(trades, key=lambda x: x.entry_ts)]

    out = ensure_dir(Path(path).parent) / Path(path).name
    pd.DataFrame(rows).to_csv(out, index=False)
    return out


def default_report_path(reports_dir: str | Path, interval: str,
                        trend_filter: str) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return ensure_dir(reports_dir) / f"backtest-{interval}-{trend_filter}-{stamp}.csv"
