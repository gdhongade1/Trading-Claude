"""What the paper book looks like right now, against what was expected."""

from __future__ import annotations

from datetime import datetime

from ..backtest import metrics
from ..backtest.metrics import verdict

LINE = "-" * 78

# The backtested figure this forward test is checking, so the comparison is
# on the page rather than in someone's memory.
#
# UPDATED with the move to nifty500 + swing_structure. These were 0.165 / 1.26,
# measured on nifty200 with the weekly_daily screen — a configuration the
# backtest no longer endorses, since weekly_daily falls to t = +0.93 on the
# wider universe. A forward test quoting a benchmark from a strategy it is no
# longer running is worse than quoting none.
BACKTEST_EXPECTANCY_R = 0.228
BACKTEST_PF = 1.35
# Per-trade standard deviation of the same run (SE 0.056 over 777 trades).
# Needed because sample size depends on the SPREAD as well as the mean: a
# bigger edge does not automatically need fewer trades to prove.
BACKTEST_SD_R = 1.56


def trades_for_significance(t_target: float = 2.0) -> int:
    """Trades needed before a result like the backtest clears `t_target`.

    t = mean * sqrt(n) / sd, so n = (t * sd / mean)^2. Derived rather than
    hardcoded: the previous version said "roughly 150" next to an expectancy
    it was no longer measuring, and the two have to move together.
    """
    if BACKTEST_EXPECTANCY_R <= 0:
        return 0
    return int(round((t_target * BACKTEST_SD_R / BACKTEST_EXPECTANCY_R) ** 2))


def render(book, run_report=None, last_closes: dict | None = None) -> str:
    last_closes = last_closes or {}
    out = [LINE, "LLReclaim paper book", LINE]

    if run_report is not None:
        out.append(f"  as of              {run_report.as_of:%Y-%m-%d}"
                   if run_report.as_of else "  as of              (no bars)")
        out.append(f"  this run           {run_report.queued} queued, "
                   f"{run_report.filled} filled, {run_report.closed} closed, "
                   f"{run_report.advanced} bars applied")
        if run_report.rejected_full:
            out.append(f"  not taken          {run_report.rejected_full} "
                       f"(book was full)")
        if run_report.skipped:
            out.append(f"  entry gates        {run_report.skipped}")
    out.append(LINE)

    pending, open_pos, closed = book.pending(), book.open_positions(), book.closed()

    if pending:
        out.append(f"\n  PENDING ({len(pending)}) - fills at the next open")
        for p in pending:
            out.append(f"    {p.symbol:<14} {p.side:<6} "
                       f"signalled {p.signal_ts[:10]}  stop ref {p.stop_ref_price:g}")

    if open_pos:
        out.append(f"\n  OPEN ({len(open_pos)})")
        out.append(f"    {'symbol':<14}{'side':<6}{'entry':>10}{'stop':>10}"
                   f"{'target':>10}{'last':>10}{'unreal R':>10}{'days':>6}")
        out.append("    " + "-" * 72)
        for p in open_pos:
            last = last_closes.get(p.symbol, p.entry_price)
            out.append(f"    {p.symbol:<14}{p.side:<6}{p.entry_price:>10.2f}"
                       f"{p.stop:>10.2f}{p.target:>10.2f}{last:>10.2f}"
                       f"{p.unrealised_r(last):>+10.2f}{p.bars_held:>6}")

    if not closed:
        out += ["", "  No closed trades yet.", "",
                "  Expect this to look like noise for a while: at the backtested",
                f"  +{BACKTEST_EXPECTANCY_R:.3f} R per trade, roughly "
                f"{trades_for_significance()} trades are needed",
                "  before the result is distinguishable from zero.", LINE]
        return "\n".join(out)

    trades = book.closed_trades()
    s = metrics.compute(trades)
    out += [
        "", f"  CLOSED ({s.trades})",
        f"    win rate         {s.win_rate:.1f}%  ({s.wins}W / {s.losses}L)",
        f"    expectancy       {s.expectancy_r:+.3f} R  "
        f"(+/- {s.expectancy_se:.3f} SE, t = {s.t_stat:+.2f})",
        f"    profit factor    {s.profit_factor:.2f}",
        f"    net              Rs {s.total_net_inr:,.0f}",
        f"    costs            Rs {s.total_costs_inr:,.0f}",
        f"    max drawdown     {s.max_drawdown_r:.2f} R",
        f"    avg hold         {s.avg_bars_held:.1f} bars",
        f"    exits            {s.exits}",
        f"    verdict          {verdict(s)}",
        "",
        f"  vs backtest        expected {BACKTEST_EXPECTANCY_R:+.3f} R / "
        f"PF {BACKTEST_PF:.2f}",
        f"                     live     {s.expectancy_r:+.3f} R / "
        f"PF {s.profit_factor:.2f}",
    ]

    gap = s.expectancy_r - BACKTEST_EXPECTANCY_R
    if s.trades < 150:
        out.append(f"                     too early to read "
                   f"(n={s.trades}, want ~150)")
    elif abs(gap) > 2 * max(s.expectancy_se, 1e-9):
        out.append(f"                     DIVERGING by {gap:+.3f} R - "
                   f"worth investigating")
    else:
        out.append(f"                     consistent (gap {gap:+.3f} R, "
                   f"within 2 SE)")

    out += ["", LINE]
    return "\n".join(out)
