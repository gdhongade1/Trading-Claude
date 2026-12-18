#!/usr/bin/env python3
"""Backtest the weekly-CPR swing entry, and search for the best exit levels.

    python3 backtest/run.py --grid              # every stop x target pair
    python3 backtest/run.py --stop cpr_bc --target cpr_r1
    python3 backtest/run.py --grid --sma-basis 1d
    python3 backtest/run.py --grid --split      # out of sample, both halves

Entry: a 1h candle closes above the weekly CPR and above the 20/50/200 SMA.
Exits are CPR levels and moving averages; which pair works is the question.

The scanner package is imported, never modified.
"""

from __future__ import annotations

import argparse
import statistics
import sys
from dataclasses import replace
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cprscan.cache import BarCache                     # noqa: E402
from cprscan.config import load_config                 # noqa: E402

from backtest import data as dataload                  # noqa: E402
from backtest.engine import Costs, all_rule_pairs, run  # noqa: E402
from backtest.strategy import STOPS, TARGETS, EntryParams  # noqa: E402


def summarise(trades, label_s: str, label_t: str) -> dict | None:
    """Per-trade statistics, in R so the pairs are comparable to each other."""
    if not trades:
        return None
    rs = [t.net_r for t in trades]
    wins = [t for t in trades if t.is_win]
    mean = statistics.mean(rs)
    se = statistics.stdev(rs) / len(rs) ** 0.5 if len(rs) > 1 else 0.0

    won = sum(t.net_pct for t in wins)
    lost = -sum(t.net_pct for t in trades if not t.is_win)
    pf = won / lost if lost > 0 else float("inf") if won > 0 else 0.0

    # Peak-to-trough of the equity curve in R, in entry order.
    eq = peak = dd = 0.0
    for t in sorted(trades, key=lambda x: x.entry_ts):
        eq += t.net_r
        peak = max(peak, eq)
        dd = max(dd, peak - eq)

    return {
        "stop": label_s, "target": label_t, "n": len(trades),
        "win": 100.0 * len(wins) / len(trades),
        "exp_r": mean, "t": mean / se if se else 0.0, "pf": pf,
        "risk": statistics.median(t.risk_pct for t in trades),
        "net_pct": sum(t.net_pct for t in trades),
        "hold": statistics.median(t.bars_held for t in trades),
        "dd_r": dd,
        "amb": 100.0 * sum(1 for t in trades if t.ambiguous) / len(trades),
    }


def load_all(cfg, cache, symbols, params, quiet=False):
    out = []
    for s in symbols:
        d = dataload.load(s, cache, params.sma_periods, params.sma_basis)
        if d is not None:
            out.append(d)
    if not quiet:
        print(f"  loaded {len(out)} of {len(symbols)} symbols")
    return out


def collect(datasets, stop, target, params, costs, max_hold, start, end):
    trades = []
    signals = 0
    for d in datasets:
        res = run(d, stop, target, params=params, costs=costs,
                  max_hold_bars=max_hold)
        signals += res.signals
        for t in res.trades:
            day = t.entry_ts.date()
            if start and day < start:
                continue
            if end and day > end:
                continue
            trades.append(t)
    return trades, signals


def print_table(rows, title):
    print(f"\n  {title}")
    print(f"  {'stop':<11}{'target':<9}{'n':>6}{'win%':>7}{'exp R':>8}{'t':>7}"
          f"{'PF':>6}{'risk%':>7}{'net%':>9}{'holdbars':>9}{'maxDD_R':>9}{'amb%':>6}")
    print("  " + "-" * 101)
    for r in rows:
        print(f"  {r['stop']:<11}{r['target']:<9}{r['n']:>6}{r['win']:>7.1f}"
              f"{r['exp_r']:>+8.3f}{r['t']:>+7.2f}{r['pf']:>6.2f}"
              f"{r['risk']:>7.2f}{r['net_pct']:>+9.0f}{r['hold']:>9.0f}"
              f"{r['dd_r']:>9.1f}{r['amb']:>6.1f}")


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--index", default=None, help="universe (default: fno)")
    p.add_argument("--symbol", action="append")
    p.add_argument("--limit-symbols", type=int, default=None,
                   help="use only the first N symbols, for a quick look")
    p.add_argument("--grid", action="store_true", help="every stop x target pair")
    p.add_argument("--stop", default="cpr_bc", choices=sorted(STOPS))
    p.add_argument("--target", default="cpr_r1",
                   help=f"{' | '.join(sorted(TARGETS))} | rr1.0 | rr2.0 | rr3.0")
    p.add_argument("--sma-basis", default="60m", choices=("60m", "1d"),
                   help="moving averages on 1h bars or on DAILY bars")
    p.add_argument("--smas", default="20,50,200")
    p.add_argument("--max-risk", type=float, default=0.0,
                   help="skip entries whose stop is further than this %%")
    p.add_argument("--max-hold", type=int, default=0, help="bars, 0 = no cap")
    p.add_argument("--below-monthly", action="store_true",
                   help="scanner filter 4: enter only while price is still "
                        "below the monthly CPR")
    p.add_argument("--no-cross", action="store_true",
                   help="signal on every qualifying bar, not just the crossing")
    p.add_argument("--split", action="store_true",
                   help="also report both halves of the period separately")
    p.add_argument("--from", dest="start", default=None)
    p.add_argument("--to", dest="end", default=None)
    p.add_argument("--sort", default="exp_r", choices=("exp_r", "t", "pf", "net_pct"))
    args = p.parse_args(argv)

    cfg = load_config()
    cache = BarCache(cfg.get("paths.cache"),
                     derive_periods=cfg.get("paths.derive_periods", True))
    if not cache.available():
        print(f"  bar cache not found at {cache.root}")
        return 2

    symbols = args.symbol or cfg.symbols(args.index)
    if args.limit_symbols:
        symbols = symbols[:args.limit_symbols]

    params = EntryParams(
        sma_periods=tuple(int(x) for x in args.smas.split(",") if x.strip()),
        sma_basis=args.sma_basis,
        require_cross=not args.no_cross,
        max_risk_pct=args.max_risk,
        require_below_monthly=args.below_monthly,
    )
    costs = Costs()
    start = date.fromisoformat(args.start) if args.start else None
    end = date.fromisoformat(args.end) if args.end else None

    print("-" * 103)
    print("  Weekly-CPR swing entry: 1h close above weekly CPR and above "
          f"{','.join(str(x) for x in params.sma_periods)} SMA")
    if args.below_monthly:
        print("  ENTRY GATED: only while price is still below the monthly CPR")
    print(f"  SMAs on {args.sma_basis} bars | "
          f"{'crossing bar only' if params.require_cross else 'every qualifying bar'} | "
          f"delivery costs {costs.per_leg_pct * 2:.3f}% round trip "
          f"+ {costs.slippage_pct}% slippage/leg")
    print("-" * 103)

    datasets = load_all(cfg, cache, symbols, params)
    if not datasets:
        print("  nothing to test")
        return 0

    pairs = all_rule_pairs() if args.grid else [(args.stop, args.target)]
    rows = []
    for stop, target in pairs:
        trades, signals = collect(datasets, stop, target, params, costs,
                                  args.max_hold, start, end)
        row = summarise(trades, stop, target)
        if row:
            row["signals"] = signals
            rows.append(row)

    if not rows:
        print("  no trades under any rule pair")
        return 0

    rows.sort(key=lambda r: r[args.sort], reverse=True)
    print(f"\n  signals: {rows[0]['signals']:,} entry crossings "
          f"(the same for every row - only the exits differ)")
    print_table(rows, f"ranked by {args.sort}, best first")

    best = rows[0]
    print(f"\n  BEST by {args.sort}: stop {best['stop']} / target {best['target']}"
          f"  ->  {best['exp_r']:+.3f} R per trade at t = {best['t']:+.2f}, "
          f"PF {best['pf']:.2f}, n = {best['n']}")
    if len(rows) > 1:
        print(f"  (best of {len(rows)} pairs tried - treat it as the best of "
              f"{len(rows)}, not as a finding, until it survives a split)")

    if args.split and rows:
        mid = _midpoint(datasets)
        print(f"\n  OUT OF SAMPLE, split at {mid}:")
        half_rows = []
        for half, (s, e) in (("first", (None, mid)), ("second", (mid, None))):
            trades, _ = collect(datasets, best["stop"], best["target"],
                                params, costs, args.max_hold, s, e)
            r = summarise(trades, best["stop"], best["target"])
            if r:
                r["stop"] = half
                half_rows.append(r)
        print_table(half_rows, "best pair, each half")
        if len(half_rows) == 2:
            a, b = half_rows
            # Matching signs are too weak a bar: +0.5 R and +0.008 R are both
            # "positive" and the second is indistinguishable from nothing, so
            # the full-sample figure would still be one half carrying the
            # other. Require each half to stand on its own.
            MIN_T = 1.5
            strong = [h for h in (a, b) if h["exp_r"] > 0 and h["t"] >= MIN_T]
            if len(strong) == 2:
                print("\n  HOLDS: both halves positive and significant on their own.")
            elif (a["exp_r"] > 0) != (b["exp_r"] > 0):
                print("\n  SIGN FLIPS between halves - the full-sample figure is "
                      "one good half averaged with one bad one.")
            else:
                weak = min((a, b), key=lambda h: h["t"])
                print(f"\n  ONE HALF CARRIES IT: the {weak['stop']} half is "
                      f"{weak['exp_r']:+.3f} R at t = {weak['t']:+.2f} - "
                      f"indistinguishable from zero.")
                print("  Same sign is not the same as a reliable edge.")
    print()
    return 0


def _midpoint(datasets) -> date:
    days = [b.session for d in datasets for b in (d.hourly[0], d.hourly[-1])]
    lo, hi = min(days), max(days)
    return lo + (hi - lo) / 2


if __name__ == "__main__":
    sys.exit(main())
