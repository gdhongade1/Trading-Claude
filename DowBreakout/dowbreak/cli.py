"""Command line: backtest the Dow breakout, or scan for it live.

    python3 dow.py backtest --grid
    python3 dow.py backtest --stop dow_swing_low --target mth_r1 --split
    python3 dow.py backtest --ablate
    python3 dow.py backtest --control
    python3 dow.py scan

`--grid` reports the best of ~40 pairs. That number is the point of the
warning it prints: the best of forty draws from noise still looks good, so a
grid winner is a hypothesis and the split is what tests it.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import replace
from datetime import date

from . import bootstrap  # noqa: F401  - puts the sibling projects on sys.path
from . import control, data as dataload, excursion, report
from .config import load_config
from .strategy import STOPS, TARGETS, DowParams, entry_signal

from cprscan import refresh                                     # noqa: E402

from backtest.engine import Costs, Rules, all_rule_pairs, run   # noqa: E402

RULES = Rules(signal=entry_signal, stops=STOPS, targets=TARGETS)
WIDTH = 103


def _sma_periods(cfg, args) -> tuple[int, ...]:
    raw = (args.smas if getattr(args, "smas", None) is not None
           else ",".join(str(x) for x in cfg.get("entry.sma_periods",
                                                 [20, 50, 200])))
    return tuple(int(x) for x in raw.split(",") if x.strip())


def _load_all(cfg, symbols, *, require_downtrend=True, quiet=False,
              sma_periods=(20, 50, 200)):
    cache = cfg.cache()
    if not cache.available():
        print(f"  bar cache not found at {cache.root}")
        return None
    out = []
    for s in symbols:
        d = dataload.load(
            s, cache,
            strength=int(cfg.get("structure.pivot_strength", 3)),
            swings=int(cfg.get("structure.swings", 2)),
            atr_period=int(cfg.get("structure.atr_period", 14)),
            sma_periods=sma_periods,
            require_downtrend=require_downtrend)
        if d is not None:
            out.append(d)
    if not quiet:
        armed = sum(1 for d in out if d.triggers)
        print(f"  loaded {len(out)} of {len(symbols)} symbols, "
              f"{armed} with at least one breakout")
    return out


def _collect(datasets, stop, target, params, costs, max_hold,
             start, end, rules=RULES, rules_per_symbol=None):
    trades, signals = [], 0
    for d in datasets:
        r = rules_per_symbol(d) if rules_per_symbol else rules
        res = run(d, stop, target, params=params, costs=costs,
                  max_hold_bars=max_hold, rules=r)
        signals += res.signals
        for t in res.trades:
            day = t.entry_ts.date()
            if (start and day < start) or (end and day > end):
                continue
            trades.append(t)
    return trades, signals


def _params(cfg, args) -> DowParams:
    periods = _sma_periods(cfg, args)
    return DowParams(
        require_weekly_cpr=cfg.get("entry.require_weekly_cpr", True),
        require_monthly_cpr=cfg.get("entry.require_monthly_cpr", True),
        monthly_on_daily_close=args.monthly_on_daily_close,
        sma_periods=periods,
        require_hourly_smas=bool(periods) and not args.no_hourly_smas
        and cfg.get("entry.require_hourly_smas", True),
        require_daily_smas=bool(periods) and not args.no_daily_smas
        and cfg.get("entry.require_daily_smas", True),
        max_risk_pct=args.max_risk if args.max_risk is not None
        else float(cfg.get("entry.max_risk_pct", 0.0)),
        min_risk_pct=float(cfg.get("entry.min_risk_pct", 0.05)))


def _gate_summary(p: DowParams) -> str:
    smas = ",".join(str(x) for x in p.sma_periods)
    gates = [n for n, on in (
        ("weekly CPR", p.require_weekly_cpr),
        ("monthly CPR", p.require_monthly_cpr),
        (f"{smas} SMA hourly", p.require_hourly_smas),
        (f"{smas} SMA daily", p.require_daily_smas)) if on]
    return " + ".join(gates) if gates else "NONE"


def _costs(cfg) -> Costs:
    return Costs(per_leg_pct=float(cfg.get("costs.per_leg_pct", 0.111)),
                 slippage_pct=float(cfg.get("costs.slippage_pct", 0.05)))


# --- backtest -------------------------------------------------------------- #

def cmd_backtest(cfg, args) -> int:
    symbols = args.symbol or cfg.symbols(args.index)
    if args.limit_symbols:
        symbols = symbols[:args.limit_symbols]
    params, costs = _params(cfg, args), _costs(cfg)
    start = date.fromisoformat(args.start) if args.start else None
    end = date.fromisoformat(args.end) if args.end else None

    print("-" * WIDTH)
    print("  Dow reversal breakout: daily downtrend (lower highs AND lower "
          "lows), hourly close takes out the lowest high")
    print(f"  gates: {_gate_summary(params)}"
          f"{' (monthly read off the previous daily close)' if params.monthly_on_daily_close else ''}")
    print(f"  pivot strength {cfg.get('structure.pivot_strength', 3)}, "
          f"{cfg.get('structure.swings', 2)} swings | "
          f"delivery costs {costs.per_leg_pct * 2:.3f}% round trip "
          f"+ {costs.slippage_pct}% slippage/leg")
    print("-" * WIDTH)

    if args.no_dow:
        print("  STRUCTURE OFF: levels are the last confirmed swing high in "
              "ANY structure, not only in a downtrend")
    datasets = _load_all(cfg, symbols, require_downtrend=not args.no_dow,
                         sma_periods=params.sma_periods)
    if not datasets:
        print("  nothing to test")
        return 0 if datasets is not None else 2

    if args.ablate:
        return _ablate(cfg, args, symbols, datasets, params, costs, start, end)

    pairs = all_rule_pairs(rules=RULES) if args.grid else [(args.stop, args.target)]
    rows = []
    for stop, target in pairs:
        trades, signals = _collect(datasets, stop, target, params, costs,
                                   args.max_hold, start, end)
        row = report.summarise(trades, stop, target)
        if row:
            row["signals"] = signals
            rows.append(row)
    if not rows:
        print("  no trades under any rule pair")
        return 0

    rows.sort(key=lambda r: r[args.sort], reverse=True)
    print(f"\n  signals: {rows[0]['signals']:,} breakouts "
          f"(the same for every row - only the exits differ)")
    report.print_table(rows, f"ranked by {args.sort}, best first")

    best = rows[0]
    print(f"\n  BEST by {args.sort}: stop {best['stop']} / target "
          f"{best['target']}  ->  {best['exp_r']:+.3f} R per trade at "
          f"t = {best['t']:+.2f}, PF {best['pf']:.2f}, n = {best['n']}")
    if len(rows) > 1:
        print(f"  (best of {len(rows)} pairs tried - treat it as the best of "
              f"{len(rows)}, not as a finding, until it survives a split)")

    if args.split:
        _split(datasets, best, params, costs, args, start, end)
    if args.control:
        _control(cfg, datasets, best, params, costs, args, start, end)
    print()
    return 0


def _split(datasets, best, params, costs, args, start, end) -> None:
    mid = report.midpoint(datasets)
    print(f"\n  OUT OF SAMPLE, split at {mid}:")
    halves = []
    for label, (s, e) in (("first", (start, mid)), ("second", (mid, end))):
        trades, _ = _collect(datasets, best["stop"], best["target"], params,
                             costs, args.max_hold, s, e)
        r = report.summarise(trades, best["stop"], best["target"])
        if r:
            r["stop"] = label
            halves.append(r)
    report.print_table(halves, "best pair, each half")
    a = next((h for h in halves if h["stop"] == "first"), None)
    b = next((h for h in halves if h["stop"] == "second"), None)
    print()
    for line in report.split_verdict(a, b):
        print(line)


def _control(cfg, datasets, best, params, costs, args, start, end) -> None:
    counts = {d.symbol: len(d.triggers) for d in datasets}
    draws = []
    seeds = args.seeds or int(cfg.get("control.seeds", 5))
    for seed in range(seeds):
        trades, _ = _collect(
            datasets, best["stop"], best["target"], params, costs,
            args.max_hold, start, end,
            rules_per_symbol=lambda d, s=seed: control.random_rules(
                d, params, counts[d.symbol], s))
        draws.append(trades)
    real, _ = _collect(datasets, best["stop"], best["target"], params, costs,
                       args.max_hold, start, end)
    report.print_control(real, draws)


def _ablate(cfg, args, symbols, datasets, params, costs, start, end) -> int:
    """Each condition removed alone, with the exits held fixed."""
    stop, target = args.stop, args.target
    variants = [
        ("full setup", params, datasets),
        ("no weekly CPR", replace(params, require_weekly_cpr=False), datasets),
        ("no monthly CPR", replace(params, require_monthly_cpr=False), datasets),
        ("neither CPR gate", replace(params, require_weekly_cpr=False,
                                     require_monthly_cpr=False), datasets),
        ("no hourly SMA gate", replace(params, require_hourly_smas=False),
         datasets),
        ("no daily SMA gate", replace(params, require_daily_smas=False),
         datasets),
        ("neither SMA gate", replace(params, require_hourly_smas=False,
                                     require_daily_smas=False), datasets),
        ("no gates at all", replace(params, require_weekly_cpr=False,
                                    require_monthly_cpr=False,
                                    require_hourly_smas=False,
                                    require_daily_smas=False), datasets),
    ]
    print("\n  reloading without the downtrend requirement...")
    loose = _load_all(cfg, symbols, require_downtrend=False, quiet=True,
                      sma_periods=params.sma_periods)
    if loose:
        variants.append(("no Dow downtrend", params, loose))

    rows = []
    for label, p, ds in variants:
        trades, _ = _collect(ds, stop, target, p, costs, args.max_hold,
                             start, end)
        r = report.summarise(trades, label, target)
        if r:
            rows.append(r)
    if not rows:
        print("  no trades in any variant")
        return 0
    base = next((r for r in rows if r["stop"] == "full setup"), None)
    print(f"\n  exits held fixed at stop {stop} / target {target}")
    report.print_ablation(rows, base)
    print()
    return 0


# --- excursion ------------------------------------------------------------- #

def cmd_excursion(cfg, args) -> int:
    """How far losers ran the right way before turning round."""
    symbols = args.symbol or cfg.symbols(args.index)
    if args.limit_symbols:
        symbols = symbols[:args.limit_symbols]
    params, costs = _params(cfg, args), _costs(cfg)
    datasets = _load_all(cfg, symbols, sma_periods=params.sma_periods)
    if not datasets:
        return 2

    print(f"\n  stop {args.stop} / target {args.target}  |  "
          f"gates: {_gate_summary(params)}")

    rows, all_trades = [], []
    for d in datasets:
        res = run(d, args.stop, args.target, params=params, costs=costs,
                  max_hold_bars=args.max_hold, rules=RULES)
        if res.trades:
            rows.extend(excursion.measure(d, res.trades, costs))
            all_trades.append((d, res.trades))
    if not rows:
        print("  no trades")
        return 0

    report.print_excursion(rows, excursion.quantiles)

    base = sum(e.net_r for e in rows) / len(rows)
    what_if = []
    for arm in (0.5, 1.0, 1.5, 2.0):
        totals = {"arm_at_r": arm, "rescued": 0, "truncated": 0,
                  "unchanged": 0, "n": 0, "sum": 0.0}
        for d, trades in all_trades:
            r = excursion.breakeven_what_if(d, trades, arm, costs)
            for k in ("rescued", "truncated", "unchanged", "n"):
                totals[k] += r[k]
            totals["sum"] += r["exp_r"] * r["n"]
        totals["exp_r"] = totals["sum"] / totals["n"] if totals["n"] else 0.0
        what_if.append(totals)
    report.print_breakeven(what_if, base)
    print()
    return 0


# --- scan ------------------------------------------------------------------ #

def _refresh(cfg, symbols: list[str], args) -> None:
    """Catch the cache up, using CPR's refresh and CPR's settings for it.

    Both intervals matter and for different reasons. The hourly series is what
    a trigger is read from, so a missing day means a missed entry. The daily
    series sets the Dow level AND, through derivation, the weekly and monthly
    CPRs — so a stale daily file computes perfectly correct levels from the
    wrong bar, which looks exactly like a right answer.
    """
    rep = refresh.maybe_refresh(
        cfg.cpr, cfg.cache(), ("1d", "60m"),
        date.today(), symbols,
        enabled=cfg.cpr.get("refresh.enabled", True) and not args.no_refresh,
        force=args.refresh)
    for line in refresh.describe(rep):
        print(line)


def cmd_scan(cfg, args) -> int:
    symbols = args.symbol or cfg.symbols(args.index)
    if args.limit_symbols:
        symbols = symbols[:args.limit_symbols]
    params = _params(cfg, args)

    # A scan says what to do TODAY, so it must not quietly answer for last
    # Tuesday. CPR's auto-refresh is reused rather than reimplemented; it runs
    # LLReclaim's fetcher and never raises, so a network problem downgrades
    # this to a stale-but-labelled scan instead of stopping it.
    _refresh(cfg, symbols, args)

    datasets = _load_all(cfg, symbols, sma_periods=params.sma_periods)
    if not datasets:
        return 2

    latest = max(d.hourly[-1].session for d in datasets)
    as_of = date.fromisoformat(args.date) if args.date else latest
    if as_of != latest:
        print(f"\n  NOTE: asked for {as_of}, hourly cache ends {latest}")

    triggered, armed = [], []
    for d in datasets:
        idx = [i for i, b in enumerate(d.hourly) if b.session == as_of]
        if not idx:
            continue
        fired = [i for i in idx if entry_signal(i, d, params) is not None]
        if fired:
            bar = d.hourly[fired[-1]]
            lvl = d.triggers[fired[-1]]
            triggered.append((d.symbol, bar.close, lvl))
        elif (lvl := d.armed.get(as_of)) is not None:
            armed.append((d.symbol, d.hourly[idx[-1]].close, lvl))

    print(f"\n  as of {as_of}  ({len(datasets)} symbols)\n")
    print(f"  TRIGGERED TODAY - hourly close took out the lowest high "
          f"({len(triggered)})")
    _rows(triggered)
    if args.all:
        print(f"\n  ARMED, not yet broken - daily downtrend with a high "
              f"overhead ({len(armed)})")
        _rows(armed, show_gap=True)
    else:
        print(f"\n  ({len(armed)} more armed but not broken - --all to list)")
    print()
    return 0


def _rows(items, show_gap: bool = False) -> None:
    """`risk%` is measured from the BREAK level, not from today's price.

    An armed name has not been entered yet; the entry happens at the level, so
    that is where the risk is measured from. Measuring from the current close
    would print a negative risk for a stock still falling under its swing low,
    which is not a tighter trade but no trade at all.
    """
    if not items:
        print("    none")
        return
    head = "to break" if show_gap else "broke"
    print(f"    {'symbol':<14}{'close':>10}{head:>10}{'stop':>10}"
          f"{'risk%':>8}{'away%':>8}{'armed since':>14}")
    for sym, close, lvl in sorted(items, key=lambda x: x[2].depth_pct):
        away = (lvl.high - close) / close * 100.0 if close else 0.0
        print(f"    {sym:<14}{close:>10.2f}{lvl.high:>10.2f}"
              f"{lvl.swing_low:>10.2f}{lvl.depth_pct:>8.1f}{away:>+8.1f}"
              f"{str(lvl.high_session):>14}")


# --- wiring ---------------------------------------------------------------- #

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="dow.py", description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    def shared(sp):
        sp.add_argument("--index", default=None, help="universe (default: fno)")
        sp.add_argument("--symbol", action="append")
        sp.add_argument("--limit-symbols", type=int, default=None)
        sp.add_argument("--max-risk", type=float, default=None,
                        help="skip entries whose stop is further than this %%")
        sp.add_argument("--monthly-on-daily-close", action="store_true",
                        help="read the monthly gate off the previous daily "
                             "close, not the hourly close")
        sp.add_argument("--smas", default=None,
                        help="moving averages the close must clear "
                             "(default 20,50,200; empty string = off)")
        sp.add_argument("--no-hourly-smas", action="store_true",
                        help="drop the hourly moving-average gate")
        sp.add_argument("--no-daily-smas", action="store_true",
                        help="drop the daily moving-average gate")

    b = sub.add_parser("backtest", help="measure the strategy")
    shared(b)
    b.add_argument("--grid", action="store_true", help="every stop x target")
    b.add_argument("--stop", default="dow_swing_low", choices=sorted(STOPS))
    b.add_argument("--target", default="rr2.0",
                   help=f"{' | '.join(sorted(TARGETS))} | rr1.0 | rr2.0 | rr3.0")
    b.add_argument("--ablate", action="store_true",
                   help="remove each condition on its own")
    b.add_argument("--no-dow", action="store_true",
                   help="drop the downtrend requirement and keep the swing "
                        "high: the ablation variant, with split and control")
    b.add_argument("--control", action="store_true",
                   help="compare against random entries on the same setups")
    b.add_argument("--seeds", type=int, default=None,
                   help="random draws for --control (default 5)")
    b.add_argument("--split", action="store_true", help="both halves, separately")
    b.add_argument("--max-hold", type=int, default=0, help="bars, 0 = no cap")
    b.add_argument("--from", dest="start", default=None)
    b.add_argument("--to", dest="end", default=None)
    b.add_argument("--sort", default="exp_r",
                   choices=("exp_r", "t", "pf", "net_pct", "n"))
    b.set_defaults(fn=cmd_backtest)

    e = sub.add_parser("excursion",
                       help="how far losers ran before turning round")
    shared(e)
    e.add_argument("--stop", default="dow_swing_low", choices=sorted(STOPS))
    e.add_argument("--target", default="rr3.0",
                   help=f"{' | '.join(sorted(TARGETS))} | rr1.0 | rr2.0 | rr3.0")
    e.add_argument("--max-hold", type=int, default=0, help="bars, 0 = no cap")
    e.set_defaults(fn=cmd_excursion)

    s = sub.add_parser("scan", help="today's breakouts and armed names")
    shared(s)
    s.add_argument("--date", default=None, help="YYYY-MM-DD, default latest")
    s.add_argument("--all", action="store_true", help="also list armed names")
    s.add_argument("--refresh", action="store_true",
                   help="fetch even if the cache looks current")
    s.add_argument("--no-refresh", action="store_true",
                   help="read the cache as it is, however stale")
    s.set_defaults(fn=cmd_scan)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    return args.fn(load_config(), args)


if __name__ == "__main__":
    sys.exit(main())
