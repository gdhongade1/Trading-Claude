"""Results in calendar time: CAGR, drawdown, Sharpe, return per unit of risk.

Everything in metrics.py is measured PER TRADE. That is the right unit for
asking whether a pattern has an edge, and the wrong unit for almost every
question an actual account owner asks:

    "how much does this make per year?"
    "what is the worst drawdown, and how long was I underwater?"
    "how often does a day make 1%?"

None of those can be answered from expectancy in R. A strategy at +0.165 R per
trade is excellent or worthless depending entirely on whether it trades 50 times
a year or 5,000, and expectancy cannot tell them apart. This module adds the
calendar axis so return and drawdown become comparable to an index fund, a
deposit rate, or a stated target.

**The one simplification, stated outright: P&L is realised on the EXIT date.**
An open position contributes nothing until it closes. The consequences are
specific and worth knowing rather than discovering:

- "How often does a day make +1%?" is answered correctly — that question is
  about realised cash, which is exactly what this measures.
- Drawdown DEPTH is accurate at trade granularity, matching `metrics._drawdown`.
- Drawdown DURATION is understated. A position that sinks for three weeks and
  then stops out registers as one bad day, not three bad weeks. Mark-to-market
  would fix this and needs per-bar position valuation the runner does not keep.
- Daily volatility is overstated and Sharpe correspondingly understated, because
  the same P&L is packed into fewer days. Treat Sharpe here as a conservative
  floor and a tool for RANKING configurations, not as a number to quote.

Returns are on FIXED starting capital, not compounded. The runner sizes every
trade off a constant `sizing.capital_inr`, so compounding the reporting while
the sizing stays flat would describe a strategy nobody ran.
"""

from __future__ import annotations

import statistics
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date

from .runner import Trade

# NSE trades about this many sessions a year. Used to annualise a daily
# volatility and to convert "1% a day" into an annual figure.
TRADING_DAYS = 250


@dataclass
class CalendarStats:
    """Calendar-time performance of one set of trades on fixed capital."""

    label: str = "all"
    trades: int = 0
    capital_inr: float = 0.0

    first_day: date | None = None
    last_day: date | None = None
    years: float = 0.0

    total_return_pct: float = 0.0
    annual_return_pct: float = 0.0        # simple: total / years
    cagr_pct: float = 0.0                 # compounded equivalent

    # Daily series statistics, over days with a realised exit.
    active_days: int = 0
    mean_day_pct: float = 0.0
    median_day_pct: float = 0.0
    sd_day_pct: float = 0.0
    best_day_pct: float = 0.0
    worst_day_pct: float = 0.0
    days_above_1pct: int = 0
    pct_days_above_1pct: float = 0.0
    pct_days_negative: float = 0.0

    annual_vol_pct: float = 0.0
    sharpe: float = 0.0
    sortino: float = 0.0

    max_dd_pct: float = 0.0
    max_dd_days: int = 0                  # longest peak-to-recovery, in days
    currently_underwater_days: int = 0
    return_dd_ratio: float = 0.0          # the headline risk-adjusted number

    def as_row(self) -> dict:
        return {
            "label": self.label,
            "trades": self.trades,
            "annual_%": round(self.annual_return_pct, 1),
            "max_dd_%": round(self.max_dd_pct, 1),
            "ret/dd": round(self.return_dd_ratio, 2),
            "sharpe": round(self.sharpe, 2),
            "cagr_%": round(self.cagr_pct, 1),
        }


def daily_pnl(trades: list[Trade], capital_inr: float) -> dict[date, float]:
    """{exit date -> realised P&L that day, as % of starting capital}.

    Only days on which something closed appear. A strategy holding five
    positions quietly for a month produces no entries here, which is the
    simplification this module's docstring describes.
    """
    if capital_inr <= 0:
        raise ValueError("capital_inr must be positive to express returns as %")

    out: dict[date, float] = defaultdict(float)
    for t in trades:
        if t.exit_ts is None:
            continue              # still open: nothing realised
        out[t.exit_ts.date()] += t.net_inr / capital_inr * 100.0
    return dict(out)


def equity_curve(trades: list[Trade], capital_inr: float) -> list[tuple[date, float]]:
    """Cumulative realised return (%) after each active day, in order."""
    pnl = daily_pnl(trades, capital_inr)
    total = 0.0
    curve: list[tuple[date, float]] = []
    for day in sorted(pnl):
        total += pnl[day]
        curve.append((day, total))
    return curve


def _drawdown(curve: list[tuple[date, float]]) -> tuple[float, int, int]:
    """(max depth %, longest underwater stretch in days, days still under).

    Depth and duration are tracked separately on purpose: they are different
    risks. A 15% drawdown recovered in a month and a 15% drawdown lasting three
    years are the same number and not remotely the same experience, and only
    one of them gets abandoned halfway.
    """
    if not curve:
        return 0.0, 0, 0

    peak = curve[0][1]
    peak_day = curve[0][0]
    max_depth = 0.0
    longest = 0

    for day, equity in curve:
        if equity >= peak:
            # A new high ends whatever stretch was running.
            longest = max(longest, (day - peak_day).days)
            peak, peak_day = equity, day
        else:
            max_depth = max(max_depth, peak - equity)

    # An unrecovered drawdown at the end of the series is still a drawdown.
    last_day = curve[-1][0]
    still_under = (last_day - peak_day).days if curve[-1][1] < peak else 0
    longest = max(longest, still_under)

    return max_depth, longest, still_under


def compute(trades: list[Trade], capital_inr: float,
            label: str = "all") -> CalendarStats:
    """Calendar-time statistics for one set of trades."""
    s = CalendarStats(label=label, trades=len(trades), capital_inr=capital_inr)
    pnl = daily_pnl(trades, capital_inr)
    if not pnl:
        return s

    days = sorted(pnl)
    rets = [pnl[d] for d in days]

    s.first_day, s.last_day = days[0], days[-1]
    span_days = (s.last_day - s.first_day).days
    # A single-day sample has no span; call it one day rather than divide by zero.
    s.years = max(span_days, 1) / 365.25

    s.total_return_pct = sum(rets)
    s.annual_return_pct = s.total_return_pct / s.years

    # CAGR is only meaningful while equity stays positive. A strategy that
    # loses more than its capital has no compound rate, and reporting one
    # (or a complex number) would be worse than reporting nothing.
    growth = 1.0 + s.total_return_pct / 100.0
    if growth > 0:
        s.cagr_pct = ((growth ** (1.0 / s.years)) - 1.0) * 100.0

    s.active_days = len(days)
    s.mean_day_pct = statistics.mean(rets)
    s.median_day_pct = statistics.median(rets)
    s.sd_day_pct = statistics.stdev(rets) if len(rets) > 1 else 0.0
    s.best_day_pct, s.worst_day_pct = max(rets), min(rets)

    s.days_above_1pct = sum(1 for r in rets if r >= 1.0)
    s.pct_days_above_1pct = 100.0 * s.days_above_1pct / s.active_days
    s.pct_days_negative = 100.0 * sum(1 for r in rets if r < 0) / s.active_days

    if s.sd_day_pct > 0:
        s.annual_vol_pct = s.sd_day_pct * (TRADING_DAYS ** 0.5)
        # Excess return over zero. A real Sharpe nets the risk-free rate, which
        # for India is 6-7% and would LOWER every figure here; this is
        # deliberately the flattering version, and still usually unimpressive.
        s.sharpe = s.annual_return_pct / s.annual_vol_pct

        downside = [r for r in rets if r < 0]
        if len(downside) > 1:
            dsd = statistics.stdev(downside) * (TRADING_DAYS ** 0.5)
            s.sortino = s.annual_return_pct / dsd if dsd else 0.0

    s.max_dd_pct, s.max_dd_days, s.currently_underwater_days = _drawdown(
        equity_curve(trades, capital_inr))

    # The number this project should optimise. Return alone is a dial you can
    # turn with position size; return per unit of drawdown is the thing that
    # size cannot change, so it is the only honest way to rank two strategies.
    if s.max_dd_pct > 0:
        s.return_dd_ratio = s.annual_return_pct / s.max_dd_pct

    return s


def monthly_table(trades: list[Trade],
                  capital_inr: float) -> dict[int, dict[int, float]]:
    """{year -> {month -> return %}}. For seeing which regimes it survived."""
    pnl = daily_pnl(trades, capital_inr)
    out: dict[int, dict[int, float]] = defaultdict(lambda: defaultdict(float))
    for day, r in pnl.items():
        out[day.year][day.month] += r
    return {y: dict(m) for y, m in out.items()}


def render_monthly(trades: list[Trade], capital_inr: float) -> str:
    """The monthly table as text, with a year total column."""
    table = monthly_table(trades, capital_inr)
    if not table:
        return "  (no realised trades)"

    names = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
             "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    lines = ["  year " + " ".join(f"{n:>6}" for n in names) + f"{'YEAR':>8}"]
    lines.append("  " + "-" * (5 + 12 * 7 + 8))

    for year in sorted(table):
        row = [f"  {year}"]
        for month in range(1, 13):
            v = table[year].get(month)
            row.append(f"{v:>+6.1f}" if v is not None else f"{'':>6}")
        lines.append(" ".join(row) + f"{sum(table[year].values()):>+8.1f}")
    return "\n".join(lines)


def render(s: CalendarStats, extra: dict | None = None) -> str:
    """The calendar report. Deliberately leads with drawdown, not return."""
    if s.trades == 0 or s.active_days == 0:
        return "\n  NO REALISED TRADES - nothing to measure in calendar time.\n"

    out = [
        "",
        f"  period              {s.first_day} .. {s.last_day}  ({s.years:.1f} yrs)",
        f"  trades              {s.trades}  ({s.trades / s.years:.0f}/yr)",
        "",
        f"  annual return       {s.annual_return_pct:+.1f}%   (total "
        f"{s.total_return_pct:+.1f}% on fixed capital)",
        f"  CAGR                {s.cagr_pct:+.1f}%",
        f"  max drawdown        {s.max_dd_pct:.1f}%   "
        f"(longest underwater {s.max_dd_days} days)",
        f"  return / drawdown   {s.return_dd_ratio:.2f}"
        "        <- the number position size cannot fake",
        f"  Sharpe / Sortino    {s.sharpe:.2f} / {s.sortino:.2f}"
        f"   (vol {s.annual_vol_pct:.1f}%)",
        "",
        f"  days with an exit   {s.active_days}  of ~{int(s.years * TRADING_DAYS)} sessions",
        f"  mean / median day   {s.mean_day_pct:+.3f}% / {s.median_day_pct:+.3f}%"
        f"   (sd {s.sd_day_pct:.2f}%)",
        f"  best / worst day    {s.best_day_pct:+.2f}% / {s.worst_day_pct:+.2f}%",
        f"  days >= +1%         {s.days_above_1pct}  "
        f"({s.pct_days_above_1pct:.1f}% of active days)",
        f"  days negative       {s.pct_days_negative:.1f}% of active days",
    ]
    if s.currently_underwater_days:
        out.append(f"  still underwater    {s.currently_underwater_days} days")
    if extra:
        out.append("")
        for k, v in extra.items():
            out.append(f"  {k:<19} {v}")
    out.append("")
    return "\n".join(out)
