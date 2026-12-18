#!/usr/bin/env python3
"""Backtest: hourly close above all CPRs and all SMAs, 1% target, swing-low stop.

Run from the `ScannerApp` directory, as a module - this is a package, and the
relative imports are what keep `backtest.engine` resolving to CPR's engine
rather than to a same-named sibling:

    python3 -m stack_backtest.run                     # as specified
    python3 -m stack_backtest.run --symbol RELIANCE --trades
    python3 -m stack_backtest.run --compare           # 1% vs wider targets
    python3 -m stack_backtest.run --split             # out of sample
    python3 -m stack_backtest.run --max-risk 2.0      # tighter setups only

Entry is `h_bull_full` from the scanner registry: an hourly candle closes above
the daily, weekly and monthly CPR and above the 20/50/200 hourly SMA, and the
previous bar did not. The scanner and backtest packages are imported, never
modified.

### Read the breakeven column first

A 1% target against a swing-low stop is a reward:risk below 1 — the median stop
sits about 1.8% below the entry, so the trade risks roughly 1.8 to make 1. The
`be%` column is the win rate this geometry needs to break even after costs. A
strategy whose `win%` is below its `be%` loses money however good it looks.
"""

from __future__ import annotations

import argparse
import statistics
import sys
from collections import Counter
from datetime import date

from . import bootstrap
from . import data as dataload
from .strategy import (
    STOP_AS_SPECIFIED,
    STOPS,
    TARGET_AS_SPECIFIED,
    TARGETS,
    EntryParams,
    entry_signal,
)

from cprscan.cache import BarCache                     # noqa: E402
from cprscan.config import load_config                 # noqa: E402

from backtest.engine import Costs, Rules, run          # noqa: E402
from backtest.run import summarise                     # noqa: E402

RULES = Rules(signal=entry_signal, stops=STOPS, targets=TARGETS)


def breakeven_win_pct(median_risk_pct: float, target_pct: float,
                      costs: Costs) -> float:
    """Win rate needed for zero net P&L at this reward:risk, after costs.

    Both legs pay, so the realised win is the target less the round trip while
    the loss stays the full stop width. Solving W*win = (1-W)*loss for W.
    """
    toll = costs.per_leg_pct * 2.0
    win = target_pct - toll
    loss = median_risk_pct + toll
    if win <= 0:
        return 100.0
    return 100.0 * loss / (win + loss)


def load_all(cache: BarCache, symbols: list[str], params: EntryParams,
             timeframe: str = dataload.HOURLY, quiet: bool = False) -> list:
    out, thin = [], []
    for symbol in symbols:
        loaded = dataload.load(symbol, cache, params.sma_periods,
                               params.swing_strength, timeframe)
        if loaded is None:
            thin.append(symbol)
        else:
            out.append(loaded)
    if not quiet:
        print(f"  loaded {len(out)} of {len(symbols)} symbols")
        if thin:
            # Said out loud rather than left as a silent shortfall: a symbol
            # without 250 bars or without a monthly CPR cannot produce a
            # signal, and a quietly smaller universe looks like a quieter
            # strategy.
            print(f"  {len(thin)} too thin to test "
                  f"(<{dataload.MIN_BARS} {timeframe} bars or no CPR): "
                  f"{', '.join(thin[:8])}{' ...' if len(thin) > 8 else ''}")
    return out


def collect(datasets, stop: str, target: str, params: EntryParams,
            costs: Costs, max_hold: int,
            start: date | None = None, end: date | None = None):
    trades, signals = [], 0
    skipped: Counter = Counter()
    for dataset in datasets:
        result = run(dataset, stop, target, params=params, costs=costs,
                     max_hold_bars=max_hold, rules=RULES)
        signals += result.signals
        skipped.update(result.skipped)
        for trade in result.trades:
            day = trade.entry_ts.date()
            if start and day < start:
                continue
            if end and day > end:
                continue
            trades.append(trade)
    return trades, signals, skipped


def coinflip_win_pct(median_risk_pct: float, target_pct: float) -> float:
    """Win rate a driftless random walk would produce at this geometry.

    `stop / (stop + target)` — the chance of touching the target before the
    stop with no forecasting skill at all, and no costs. The reference the
    entry condition has to beat to be carrying any information.
    """
    total = median_risk_pct + target_pct
    return 100.0 * median_risk_pct / total if total > 0 else 0.0


def best_per_week(trades, cap: int, rank: str = "tight"):
    """Keep only the `cap` best setups entered in each ISO week.

    "Take 4-5 trades a week, just choose the best setups" needs a decision the
    engine cannot make: it runs each symbol independently and has no view
    across the universe, so it cannot know that this Tuesday offered forty
    candidates and only five should be taken.

    Both rankings available order by stop distance as a percentage of entry,
    which for a fixed percentage target is the same as ordering by reward:risk.
    It is rankable at entry time from information the bar already carries, which
    is what makes it a selection rule rather than hindsight. Ranking by outcome
    would be worthless, and ranking by anything needing later bars would be
    lookahead.

    - `tight` — the smallest stops, i.e. the best reward:risk. The obvious
      reading of "best setup".
    - `wide` — the largest stops, i.e. the most room beyond the overnight gap
      distribution.

    `tight` is the default because it is what "best" normally means, **not
    because it measured better — on the daily swing-high breakout it measured
    far worse** (-0.881R at a 0.48% median stop, against -0.158R for `wide` at
    5.63%). A stop a fraction of a daily range below the entry is the stop a gap
    jumps over, so selecting hardest for reward:risk selects hardest for trades
    that never get the reward:risk they were promised. Whenever a run shows a
    high `cf` with a collapsing `exp R`, this is the shape to suspect: see the
    README section on the swing-high breakout.

    Neither ranking produced a positive expectancy.

    One honest limitation: this filters the engine's completed trades rather
    than preventing the un-taken ones from ever opening. In a mode where a
    symbol can hold only one position at a time, declining a trade could in
    principle have freed that symbol for a different one later. With median
    holds of one to four bars and a cap well below the candidate count the
    effect is small, but it is an approximation and not an exact simulation of
    a five-slot book.
    """
    if cap <= 0:
        return trades
    weeks: dict[tuple, list] = {}
    for trade in trades:
        iso = trade.entry_ts.isocalendar()
        weeks.setdefault((iso[0], iso[1]), []).append(trade)
    kept = []
    for bucket in weeks.values():
        bucket.sort(key=lambda t: t.risk_pct, reverse=(rank == "wide"))
        kept.extend(bucket[:cap])
    return sorted(kept, key=lambda t: t.entry_ts)


def row_for(trades, stop: str, target: str, costs: Costs) -> dict | None:
    summary = summarise(trades, stop, target)
    if summary is None:
        return None
    target_pct = float(target.removeprefix("pct"))
    summary["be"] = breakeven_win_pct(summary["risk"], target_pct, costs)
    # Two different questions, and conflating them is easy:
    #   `edge` - does it clear the bar that MAKES MONEY (costs included)?
    #   `cf`   - does it beat a COIN FLIP at this geometry (costs excluded)?
    # A filter can carry real information (cf rises) and still not pay for the
    # spread (edge stays negative), which is exactly what the tight-cluster
    # filter does.
    summary["edge"] = summary["win"] - summary["be"]
    summary["cf"] = summary["win"] - coinflip_win_pct(summary["risk"],
                                                      target_pct)
    return summary


def print_table(rows, title: str) -> None:
    print(f"\n  {title}")
    print(f"  {'stop':<14}{'target':<9}{'n':>6}{'win%':>7}{'be%':>7}{'edge':>7}"
          f"{'cf':>7}{'exp R':>8}{'t':>7}{'PF':>6}{'risk%':>7}{'net%':>9}"
          f"{'holdbars':>9}{'maxDD_R':>9}{'amb%':>6}")
    print("  " + "-" * 125)
    for r in rows:
        print(f"  {r['stop']:<14}{r['target']:<9}{r['n']:>6}{r['win']:>7.1f}"
              f"{r['be']:>7.1f}{r['edge']:>+7.1f}{r['cf']:>+7.1f}"
              f"{r['exp_r']:>+8.3f}{r['t']:>+7.2f}{r['pf']:>6.2f}"
              f"{r['risk']:>7.2f}{r['net_pct']:>+9.0f}{r['hold']:>9.0f}"
              f"{r['dd_r']:>9.1f}{r['amb']:>6.1f}")


def warn_if_risk_is_dispersed(trades) -> None:
    """Say when `be%` and `cf` cannot be trusted, rather than letting them lie.

    Both columns compare the win rate against a single representative stop
    width - the median. That holds when stops cluster, as the swing-low rule's
    do (p25 to p75 inside a point). It breaks for a rule like `low_or_200`,
    whose stops run from under 5% to over 40%: there the median describes
    almost none of the trades, and worse, the width is not independent of the
    outcome. A tight stop is likelier to be hit, so losers are systematically
    the narrow-stopped trades and the median overstates the loss actually
    taken. `exp R` and `net%` are measured per trade and stay correct.
    """
    if len(trades) < 30:
        return
    risks = sorted(t.risk_pct for t in trades)
    p25, p75 = risks[len(risks) // 4], risks[3 * len(risks) // 4]
    if p25 <= 0 or p75 / p25 < 2.0:
        return
    losers = [t.risk_pct for t in trades if not t.is_win]
    winners = [t.risk_pct for t in trades if t.is_win]
    print(f"\n  NOTE: stop widths run p25 {p25:.1f}% to p75 {p75:.1f}%, so the "
          f"be% and cf columns - which assume one median width - do not "
          f"describe this rule.")
    if losers and winners:
        print(f"        losers median {statistics.median(losers):.1f}% vs "
              f"winners {statistics.median(winners):.1f}%: the narrow-stopped "
              f"trades are the ones that get hit, so the median overstates "
              f"the average loss. Read exp R and net%, which are per trade.")


def print_exits(trades, signals: int, skipped: Counter) -> None:
    print(f"\n  signals {signals}, trades {len(trades)}")
    if skipped:
        print("  not taken: " + ", ".join(
            f"{why} {n}" for why, n in skipped.most_common()))
    if not trades:
        return
    reasons = Counter(t.reason.value for t in trades)
    print("  exits:     " + ", ".join(
        f"{why} {n} ({100.0 * n / len(trades):.0f}%)"
        for why, n in reasons.most_common()))
    gapped = sum(1 for t in trades if t.gapped)
    print(f"  gapped through a level: {gapped} "
          f"({100.0 * gapped / len(trades):.1f}%) - filled at the open, "
          f"not the level")


def print_trades(trades, limit: int = 40) -> None:
    print(f"\n  first {min(limit, len(trades))} trades")
    print(f"  {'symbol':<12}{'entry_ts':<17}{'entry':>9}{'stop':>9}"
          f"{'target':>9}{'risk%':>7}{'exit':<12}{'net%':>7}{'bars':>6}")
    print("  " + "-" * 98)
    for t in sorted(trades, key=lambda x: x.entry_ts)[:limit]:
        print(f"  {t.symbol:<12}{t.entry_ts.strftime('%Y-%m-%d %H:%M'):<17}"
              f"{t.entry:>9.2f}{t.stop:>9.2f}{t.target:>9.2f}"
              f"{t.risk_pct:>7.2f}{(t.reason.value if t.reason else ''):<12}"
              f"{t.net_pct:>+7.2f}{t.bars_held:>6}")


def halves(trades) -> tuple[list, list, date | None]:
    """Split by entry date at the median, for a crude out-of-sample look."""
    if not trades:
        return [], [], None
    days = sorted(t.entry_ts.date() for t in trades)
    cut = days[len(days) // 2]
    return ([t for t in trades if t.entry_ts.date() < cut],
            [t for t in trades if t.entry_ts.date() >= cut], cut)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--timeframe", default=dataload.HOURLY,
                   choices=dataload.TRADEABLE,
                   help="the series to trade. 60m or 1d - these are different "
                        "strategies, not one at two resolutions")
    p.add_argument("--index", default=None, help="universe (default: fno)")
    p.add_argument("--symbol", action="append")
    p.add_argument("--limit-symbols", type=int, default=None)
    p.add_argument("--stop", default=STOP_AS_SPECIFIED, choices=sorted(STOPS))
    p.add_argument("--target", default=TARGET_AS_SPECIFIED,
                   choices=sorted(TARGETS))
    p.add_argument("--compare", action="store_true",
                   help="also run the wider targets, for context")
    p.add_argument("--smas", default="20,50,200")
    p.add_argument("--swing-strength", type=int, default=3,
                   help="bars each side for a swing low (default 3)")
    p.add_argument("--max-risk", type=float, default=0.0,
                   help="skip entries whose stop is further than this %%")
    p.add_argument("--max-hold", type=int, default=0, help="bars, 0 = no cap")
    p.add_argument("--no-cross", action="store_true",
                   help="signal on every qualifying bar, not just the crossing")
    p.add_argument("--no-ma-aligned", action="store_true",
                   help="drop the 20-above-200 filter (reproduces the "
                        "pre-filter results)")
    p.add_argument("--entry-delay", type=int, default=0,
                   help="bars to wait after the crossing: 0 fills on the next "
                        "bar, 1 on the second from the crossing, 2 on the third")
    p.add_argument("--max-sma-spread", type=float, default=0.0,
                   help="the tight picture: enter only when the SMAs sit "
                        "within this %% of each other. 0 = off")
    p.add_argument("--swing-breakout", action="store_true",
                   help="trade the break of a confirmed swing high; the stack "
                        "becomes a filter at the breakout rather than the "
                        "trigger")
    p.add_argument("--per-week", type=int, default=0, metavar="N",
                   help="take only the N tightest-risk setups entered in each "
                        "week. 0 = take everything")
    p.add_argument("--rank", default="tight", choices=("tight", "wide"),
                   help="what 'best' means when --per-week caps the count: "
                        "the tightest stops (best reward:risk) or the widest "
                        "(most room beyond the overnight gap distribution)")
    p.add_argument("--marubozu", type=float, default=0.0, metavar="FRAC",
                   help="the crossing candle must be a bullish marubozu with a "
                        "body at least FRAC of its range (e.g. 0.8). 0 = off")
    p.add_argument("--split", action="store_true",
                   help="report both halves of the period separately")
    p.add_argument("--from", dest="start", default=None,
                   help="only entries on or after this date (YYYY-MM-DD)")
    p.add_argument("--to", dest="end", default=None,
                   help="only entries on or before this date (YYYY-MM-DD)")
    p.add_argument("--trades", action="store_true", help="list trades")
    p.add_argument("--slippage", type=float, default=0.05,
                   help="per leg %%, on top of statutory costs")
    args = p.parse_args(argv)

    cfg = load_config()
    cache = BarCache(bootstrap.cache_root(),
                     derive_periods=cfg.get("paths.derive_periods", True))
    if not cache.available():
        print(f"  bar cache not found at {cache.root}")
        return 2

    symbols = args.symbol or cfg.symbols(args.index)
    if args.limit_symbols:
        symbols = symbols[:args.limit_symbols]

    params = EntryParams(
        sma_periods=tuple(int(x) for x in args.smas.split(",") if x.strip()),
        swing_strength=args.swing_strength,
        require_cross=not args.no_cross,
        require_fast_above_slow=not args.no_ma_aligned,
        entry_delay=args.entry_delay,
        max_sma_spread_pct=args.max_sma_spread,
        min_body_frac=args.marubozu,
        swing_high_breakout=args.swing_breakout,
        max_risk_pct=args.max_risk)
    costs = Costs(slippage_pct=args.slippage)

    print(f"  cache {cache.root}")
    label = {dataload.HOURLY: "hourly", dataload.DAILY: "daily"}.get(
        args.timeframe, "weekly")
    gates = [' (crossing only)' if params.require_cross else ' (every bar)']
    if params.require_fast_above_slow and len(params.sma_periods) > 1:
        gates.append(f", {min(params.sma_periods)} SMA above "
                     f"{max(params.sma_periods)} SMA")
    if params.entry_delay:
        gates.append(f", filling on bar {params.entry_delay + 1} from the "
                     f"crossing")
    if params.max_sma_spread_pct > 0:
        gates.append(f", SMAs within {params.max_sma_spread_pct:g}% of "
                     f"each other")
    if params.swing_high_breakout:
        gates[0] = " on a confirmed swing-high break"
    if args.per_week:
        gates.append(f", best {args.per_week} per week by reward:risk")
    if params.min_body_frac > 0:
        gates.append(f", crossing candle a marubozu "
                     f"(body >= {params.min_body_frac:g} of range)")
    print(f"  entry: {label} close above daily+weekly+monthly CPR and "
          f"{'/'.join(str(p) for p in params.sma_periods)} {label} SMA"
          f"{''.join(gates)}")
    datasets = load_all(cache, symbols, params, args.timeframe)
    if not datasets:
        print("  nothing to test")
        return 1

    spans = [d.bars[0].ts.date() for d in datasets]
    ends = [d.bars[-1].ts.date() for d in datasets]
    print(f"  period {min(spans)} -> {max(ends)}")

    window = (date.fromisoformat(args.start) if args.start else None,
              date.fromisoformat(args.end) if args.end else None)
    if any(window):
        print(f"  entries restricted to "
              f"{window[0] or 'start'} -> {window[1] or 'end'}")

    targets = ([args.target] if not args.compare
               else [args.target] + [t for t in sorted(TARGETS)
                                     if t != args.target])

    rows, headline = [], None
    for target in targets:
        trades, signals, skipped = collect(datasets, args.stop, target,
                                           params, costs, args.max_hold,
                                           start=window[0], end=window[1])
        trades = best_per_week(trades, args.per_week, args.rank)
        row = row_for(trades, args.stop, target, costs)
        if row is not None:
            rows.append(row)
        if target == args.target:
            headline = (trades, signals, skipped)

    if not rows:
        print("\n  no trades")
        if headline:
            print_exits(*headline)
        return 0

    print_table(rows, "as specified" if not args.compare
                else "target comparison (first row is as specified)")

    trades, signals, skipped = headline
    print_exits(trades, signals, skipped)
    warn_if_risk_is_dispersed(trades)

    if args.split and trades:
        first, second, cut = halves(trades)
        split_rows = [r for r in (row_for(first, args.stop, args.target, costs),
                                  row_for(second, args.stop, args.target, costs))
                      if r is not None]
        if split_rows:
            print_table(split_rows, f"out of sample, split at {cut}")

    if args.trades:
        print_trades(trades)

    verdict(rows[0])
    return 0


def verdict(row: dict) -> None:
    """State the answer in one line, because a table invites wishful reading.

    `edge` and `exp_r` can disagree: the breakeven uses the MEDIAN stop width
    while expectancy weights every trade by its own. When they do, expectancy is
    the one that decides — it is the money — and saying so is more useful than
    picking whichever reads better.
    """
    print()
    win, be, edge = row["win"], row["be"], row["edge"]
    profitable = row["exp_r"] > 0
    comparison = (f"Win rate {win:.1f}% "
                  f"{'clears' if edge > 0 else 'is below'} the {be:.1f}% "
                  f"a median-width stop needs ({edge:+.1f} points)")
    print(f"  {comparison}: {row['exp_r']:+.3f}R per trade "
          f"over {row['n']} trades.")

    if edge > 0 and not profitable:
        print("  The two disagree because the breakeven uses the median stop "
              "and expectancy uses each trade's own: the losers here are the "
              "wider-stopped trades, so expectancy decides and it is negative.")
    if profitable:
        return

    target_pct = float(row["target"].removeprefix("pct"))
    print(f"  A {target_pct:.1f}% target against a ~{row['risk']:.1f}% stop "
          f"is {target_pct / row['risk']:.2f}R before costs, so the win "
          "rate has to carry it. Try --compare for wider targets, or "
          "--max-risk to take only the tighter setups.")


if __name__ == "__main__":
    sys.exit(main())
