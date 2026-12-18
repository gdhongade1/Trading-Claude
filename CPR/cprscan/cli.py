"""Command line interface: `python3 cpr.py <command>`."""

from __future__ import annotations

import argparse
import sys
from datetime import date, timedelta

from .bars import INTERVAL_NAMES, normalize_interval
from .cache import BarCache
from .config import apply_overrides, load_config
from .indicator import next_period_label, period_key
from .paths import PROJECT_ROOT
from .refresh import describe, maybe_refresh, missing_weekdays
from .scanner import ScanParams, scan

BANNER = "CPR scanner - Central Pivot Range watchlists for NSE"


def _interval(value: str) -> str:
    """argparse type: D/W/M -> 1d/1wk/1mo, with a real error on a typo."""
    try:
        return normalize_interval(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="cpr.py", description=BANNER)
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("scan", help="narrow-CPR watchlist for the next period")
    s.add_argument("-d", "--date", dest="as_of", default=None, metavar="YYYY-MM-DD",
                   help="find stocks for the period AFTER this date "
                        "(default: today, i.e. for tomorrow)")
    s.add_argument("-i", "--interval", type=_interval, default="1d",
                   metavar="D|W|M",
                   help="D = daily CPR, W = weekly, M = monthly (default D)")
    s.add_argument("--index", default=None, help="universe list (default: fno)")
    s.add_argument("--symbol", action="append", help="specific symbol(s)")
    s.add_argument("--max-width", type=float, default=None, metavar="PCT",
                   help="narrow = width below this %% of close")
    s.add_argument("--max-pctile", type=float, default=None, metavar="PCT",
                   help="narrow RELATIVE to this stock's own recent periods")
    s.add_argument("--side", default=None,
                   help="long | short | any (any = narrow CPR only)")
    s.add_argument("--smas", default=None,
                   help="comma-separated SMA periods, in bars of the interval")
    s.add_argument("--no-narrow", action="store_true",
                   help="drop the narrow-CPR condition entirely")
    s.add_argument("--limit", type=int, default=40)
    s.add_argument("--csv", action="store_true", help="also write to reports/")
    s.add_argument("--no-refresh", action="store_true",
                   help="never auto-refresh the bar cache, even when it is "
                        "behind (scan uses whatever is on disk)")
    s.add_argument("--refresh", action="store_true",
                   help="refresh the bar cache before scanning, even if it "
                        "looks current")
    s.add_argument("--set", action="append", dest="overrides", metavar="KEY=VALUE")
    s.add_argument("-q", "--quiet", action="store_true")

    sw = sub.add_parser("swing",
                        help="hourly swing scanner: five filters over the "
                             "weekly/monthly CPR and the SMA stack")
    sw.add_argument("-d", "--date", dest="as_of", default=None,
                    metavar="YYYY-MM-DD",
                    help="scan as it stood at the end of this date")
    sw.add_argument("--index", default=None, help="universe (default: fno)")
    sw.add_argument("--symbol", action="append")
    sw.add_argument("--side", default="both",
                    help="both (default) | long | short")
    sw.add_argument("-f", "--filter", dest="which", default="all",
                    choices=("all", "full", "below_200", "pullback",
                             "under_monthly", "squeeze"),
                    help="show only one of the five")
    sw.add_argument("--sma-basis", default="60m", choices=("1d", "60m"))
    sw.add_argument("--smas", default="20,50,200")
    sw.add_argument("--support-near", type=float, default=1.5, metavar="PCT",
                    help="filter 3: within this %% of a support")
    sw.add_argument("--min-excursion", type=float, default=2.0, metavar="PCT",
                    help="filter 3: must have travelled this far from it first")
    sw.add_argument("--cluster", type=float, default=4.0, metavar="PCT",
                    help="filter 5: all levels within this %% of each other "
                         "(tightest measured was 2.8)")
    sw.add_argument("--max-clear-by", type=float, default=2.0, metavar="PCT",
                    help="filter 1: drop names already this far past the "
                         "barrier (0 = keep all)")
    sw.add_argument("--max-to-slow", type=float, default=3.0, metavar="PCT",
                    help="filter 2: only names this close to the 200")
    sw.add_argument("--max-to-monthly", type=float, default=5.0, metavar="PCT",
                    help="filter 4: only names this close to the monthly CPR")
    sw.add_argument("--min-ratio", type=float, default=2.0, metavar="X",
                    help="filter 3: excursion / giveback must be at least this")
    sw.add_argument("--fresh-sessions", type=int, default=1, metavar="N",
                    help="filters 1 and 2: only names whose breakout is N "
                         "completed sessions old or less (0 = today only, "
                         "1 = today or yesterday, -1 = any age)")
    sw.add_argument("--min-turnover", type=float, default=1e8, metavar="INR",
                    help="drop names whose median daily traded value is below "
                         "this (default Rs 10 cr; inert on F&O, matters on "
                         "--index nifty500)")
    sw.add_argument("--max-per-sector", type=int, default=2, metavar="N",
                    help="cap each list at N names per NSE sector (0 = off)")
    sw.add_argument("--no-trim", action="store_true",
                    help="show every qualifying name: disables all the caps above")
    sw.add_argument("--exclusive", action="store_true",
                    help="strip filter 1 of names that also appear in 3 or 4")
    sw.add_argument("--limit", type=int, default=20)
    sw.add_argument("--csv", action="store_true")
    sw.add_argument("--no-refresh", action="store_true",
                    help="never auto-refresh the bar cache, even when it is "
                         "behind (scan uses whatever is on disk)")
    sw.add_argument("--refresh", action="store_true",
                    help="refresh the bar cache before scanning, even if it "
                         "looks current")
    sw.add_argument("--set", action="append", dest="overrides", metavar="KEY=VALUE")

    d = sub.add_parser("doctor", help="config and data health check")
    d.add_argument("-i", "--interval", type=_interval, default="1d", metavar="D|W|M")

    u = sub.add_parser("universe", help="list the configured universes")
    u.add_argument("--index", default=None)

    return p


# --------------------------------------------------------------------------- #


def cmd_doctor(args) -> int:
    print(BANNER)
    print(f"root        : {PROJECT_ROOT}")
    ok = True
    try:
        cfg = load_config()
        print(f"config      : OK (fingerprint {cfg.fingerprint})")
    except Exception as exc:
        print(f"config      : FAIL - {exc}")
        return 1

    for mod in ("pandas", "yaml", "pyarrow"):
        try:
            m = __import__(mod)
            print(f"  OK   {mod:9} {getattr(m, '__version__', '?')}")
        except ImportError:
            print(f"  MISS {mod:9} (not installed)")
            ok = False

    cache = BarCache(cfg.get("paths.cache"),
                     derive_periods=cfg.get("paths.derive_periods", True))
    print(f"cache       : {cache.root}")
    if not cache.available():
        print("              NOT FOUND. This project reads LLReclaim's bar cache;")
        print("              set paths.cache in config/settings.yaml to point at it.")
        ok = False
    else:
        for iv in ("1d", "1wk", "1mo"):
            syms = cache.symbols(iv)
            print(f"  {INTERVAL_NAMES[iv]:8} {len(syms):4} symbols cached")

    try:
        uni = cfg.symbols()
        have = set(cache.symbols("1d")) if cache.available() else set()
        print(f"universe    : {cfg.get('universe.default')} = {len(uni)} symbols, "
              f"{len(set(uni) & have)} with daily bars")
    except Exception as exc:
        print(f"universe    : FAIL - {exc}")
        ok = False

    print("\nstatus      :", "ready" if ok else "not ready")
    return 0 if ok else 1


def cmd_universe(args) -> int:
    cfg = load_config()
    lists = cfg.universe.get("lists", {}) or {}
    if args.index:
        syms = cfg.symbols(args.index)
        print(f"{args.index}: {len(syms)} symbols")
        for i in range(0, len(syms), 8):
            print("  " + "  ".join(f"{s:<14}" for s in syms[i:i + 8]).rstrip())
        return 0
    print(f"{BANNER}\n")
    for name in sorted(lists):
        mark = "  <- default" if name == cfg.get("universe.default") else ""
        print(f"  {name:<12}{len(lists[name] or []):>5} symbols{mark}")
    return 0


def _params(args, cfg) -> ScanParams:
    """Flags win over settings.yaml, which wins over the defaults."""
    smas = args.smas if args.smas is not None else cfg.get("cpr.sma_periods", [20, 50, 200])
    if isinstance(smas, str):
        periods = tuple(int(x) for x in smas.split(",") if x.strip())
    else:
        periods = tuple(int(x) for x in smas)

    as_of = date.fromisoformat(args.as_of) if args.as_of else date.today()
    return ScanParams(
        interval=args.interval,
        as_of=as_of,
        max_width_pct=(args.max_width if args.max_width is not None
                       else float(cfg.get("cpr.max_width_pct", 0.20))),
        max_pctile=(args.max_pctile if args.max_pctile is not None
                    else cfg.get("cpr.max_pctile")),
        require_narrow=not args.no_narrow,
        side=(args.side or cfg.get("cpr.side", "long")),
        sma_periods=periods,
        pctile_lookback=int(cfg.get("cpr.pctile_lookback", 20)),
    )


def cmd_scan(args) -> int:
    cfg = apply_overrides(load_config(), args.overrides)
    cache = BarCache(cfg.get("paths.cache"),
                     derive_periods=cfg.get("paths.derive_periods", True))
    if not cache.available():
        print(f"  bar cache not found at {cache.root}")
        print("  Set paths.cache in config/settings.yaml, then run `cpr.py doctor`.")
        return 2

    params = _params(args, cfg)
    symbols = args.symbol or cfg.symbols(args.index)

    # BEFORE scanning, not after. Warning about a gap once the watchlist is
    # already on screen leaves the reader to decide whether to believe it;
    # closing the gap first means the watchlist below is simply right. Weekly
    # and monthly are derived from the daily bars, so `1d` is what gets
    # refreshed whatever interval was asked for.
    refreshed = maybe_refresh(
        cfg, cache, ("1d",), params.as_of, symbols,
        enabled=cfg.get("refresh.enabled", True) and not args.no_refresh,
        force=args.refresh)

    res = scan(symbols, cache, params)

    iv = INTERVAL_NAMES[params.interval]
    print("-" * 96)
    print(f"{BANNER}")
    print(f"  {iv} CPR | universe {args.index or cfg.get('universe.default')} "
          f"({len(symbols)} symbols) | config {cfg.fingerprint}")

    if res.bar_date is None:
        print(f"  asked for {params.as_of}: no completed {iv.lower()} bar on or "
              f"before it.")
        if params.interval != "1d":
            print(f"  A {iv.lower()} bar is only usable once its period has ENDED; "
                  f"the current one is still forming.")
        print("-" * 96)
        return 0

    asked = params.as_of
    note = ""
    if res.bar_date != asked:
        # A bar date differing from the as-of date is normal and says nothing
        # by itself: a weekly bar is stamped with its first session, so the
        # week containing the as-of date is labelled days earlier. Only a bar
        # from an EARLIER period means something was refused, and saying "the
        # period had not ended" in the ordinary case was simply false.
        if params.interval == "1d":
            note = f"   (asked for {asked}; not a trading session)"
        elif period_key(res.bar_date, params.interval) < period_key(
                asked, params.interval):
            note = (f"   (asked for {asked}; the {iv.lower()} period containing "
                    f"it had not finished trading)")
        else:
            note = f"   (the {iv.lower()} period containing {asked})"
    print(f"  levels from the {iv.lower()} bar of {res.bar_date}{note}")
    print(f"  in force for {next_period_label_for(res, params)}")

    # Staleness is a property of the DAILY series, which everything is built
    # from - not of the scanned interval. A monthly bar is stamped with the
    # 1st of its month, so comparing that against the as-of date declared the
    # cache six days behind on the 7th of every month, with a full daily cache
    # sitting on disk. Ask the refresh layer, which probed `1d` directly.
    daily_through = next((o.after or o.before for o in refreshed.outcomes
                          if o.interval == "1d"), None)
    if daily_through is not None:
        print(f"  daily bars on disk through {daily_through}")
    for line in describe(refreshed):
        print(line)
    if daily_through is not None and missing_weekdays(daily_through, asked):
        # Still behind after a refresh was attempted or declined. Say so, but
        # without the shouting the old warn-only path needed: by this point
        # either the fetch failed, which is printed above, or auto-refresh is
        # off and the reader turned it off.
        print(f"  !! still behind {asked} - levels come from {res.bar_date}")
    if params.interval != "1d" and cfg.get("paths.derive_periods", True):
        print(f"  {iv.lower()} bars DERIVED from the daily series, which is "
              f"verified against NSE bhavcopy")

    narrow = ("(off)" if not params.require_narrow else
              f"within the {params.max_pctile:.0f}th pctile of its own last "
              f"{params.pctile_lookback} periods" if params.max_pctile is not None
              else f"width <= {params.max_width_pct}% of close")
    if params.any_side:
        print(f"  narrow {narrow}   (no other conditions)")
    else:
        print(f"  narrow {narrow} | side "
              f"{'LONG' if params.want_long else 'SHORT'} | "
              f"SMAs {','.join(str(p) for p in params.sma_periods) or '(none)'}")
    print("-" * 96)

    f = res.funnel
    print(f"  {'with a completed bar':<30}{f.get('scanned', 0):>6}")
    print(f"  {'narrow CPR':<30}{f.get('narrow', 0):>6}")
    if not params.any_side:
        word = "above" if params.want_long else "below"
        last = f"  {'+ closed ' + word + ' the CPR':<30}{f.get('side_of_cpr', 0):>6}"
        if params.sma_periods:
            print(last)
            # Only claim an SMA test when one was actually run. With
            # `--smas ''` the stack is skipped entirely, and labelling the
            # final row "above every SMA" described a condition that was
            # never checked.
            print(f"  {'+ ' + word + ' every SMA':<30}{f.get('smas', 0):>6}"
                  f"   <- the watchlist")
        else:
            print(f"{last}   <- the watchlist")
            print(f"  {'':<30}{'':>6}        no SMA condition (--smas '')")
    else:
        print(f"  {'':<30}{'':>6}        narrow CPR is the only filter")
    if res.thin_history:
        print(f"  {'skipped, history too short':<30}{res.thin_history:>6}")
    if res.no_completed_bar:
        print(f"  {'skipped, no completed bar':<30}{len(res.no_completed_bar):>6}")

    if not res.hits:
        print("\n  Nothing passed. Loosen --max-width, or try --max-pctile 25 "
              "for a per-stock measure.\n")
        return 0

    show_sma = not params.any_side
    print(f"\n  WATCHLIST ({len(res.hits)}), narrowest CPR first:")
    header = (f"    {'symbol':<13}{'close':>10}{'CPRwidth':>10}{'pctile':>8}"
              f"{'BC':>10}{'TC':>10}{'pivot':>10}{'R1':>10}{'S1':>10}"
              f"{'range':>8}")
    if show_sma:
        header += f"{'vs SMA':>8}"
    print(header)
    print("    " + ("-" * (len(header) - 4)))
    for h in res.hits[:args.limit]:
        c = h.cpr
        pc = f"{h.pctile:.0f}%" if h.pctile is not None else "-"
        line = (f"    {h.symbol:<13}{c.close:>10.2f}{c.width_pct:>9.3f}%{pc:>8}"
                f"{c.bc:>10.2f}{c.tc:>10.2f}{c.pivot:>10.2f}"
                f"{c.r1:>10.2f}{c.s1:>10.2f}{c.range_pct:>7.2f}%")
        if show_sma:
            line += f"{h.margin_vs_slowest:>7.1f}%"
        print(line)
    if len(res.hits) > args.limit:
        print(f"    ... {len(res.hits) - args.limit} more (raise --limit)")

    print("\n  BC/TC bound the central range; R1/S1 are the first targets.")
    if cfg.get("cpr.show_evidence_note", True):
        print("\n  NOTE: a narrow CPR does not predict a trending period. Measured")
        print("  over 47,892 Nifty 500 stock-days, next-period trendiness is flat")
        print("  (~0.44) across every width quintile and the next move is SMALLER")
        print("  after a narrow CPR. It selects calm stocks, not coiled ones.")
        print("  Silence this with cpr.show_evidence_note: false")

    if args.csv:
        import csv as _csv

        from .paths import ensure_dir
        folder = ensure_dir(cfg.get("paths.reports", "reports"))
        stamp = res.bar_date.isoformat()
        path = folder / f"cpr-{params.interval}-{params.side}-{stamp}.csv"
        rows = [h.as_row() for h in res.hits]
        with path.open("w", newline="", encoding="utf-8") as fh:
            w = _csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
        print(f"\n  written to {path}")
    print()
    return 0


def next_period_label_for(res, params) -> str:
    """Phrase the period the levels govern, naming the date when known."""
    if params.interval == "1d":
        asked = params.as_of
        if res.bar_date and res.bar_date < asked:
            return f"the next session at or after {asked}"
        return f"the next session after {res.bar_date}"
    from .bars import Bar, IST
    from datetime import datetime
    probe = Bar(ts=datetime.combine(res.bar_date, datetime.min.time(), tzinfo=IST),
                open=0.0, high=0.0, low=0.0, close=0.0, volume=0.0)
    return next_period_label(probe, params.interval)



def cmd_swing(args) -> int:
    """Hourly swing scanner: five filters, each reported separately."""
    from .swing import (
        ALL_FILTERS,
        F_BELOW200,
        F_FULL,
        F_PULLBACK,
        F_SQUEEZE,
        F_UNDERMONTH,
        SQUEEZE_TITLE,
        TITLES,
        SwingParams,
        scan_swing,
    )

    cfg = apply_overrides(load_config(), args.overrides)
    cache = BarCache(cfg.get("paths.cache"),
                     derive_periods=cfg.get("paths.derive_periods", True))
    if not cache.available():
        print(f"  bar cache not found at {cache.root}")
        return 2

    periods = tuple(int(x) for x in args.smas.split(",") if x.strip())
    sides = ["long", "short"] if args.side.lower() in ("both", "all") \
        else [args.side.lower()]
    as_of = date.fromisoformat(args.as_of) if args.as_of else None
    symbols = args.symbol or cfg.symbols(args.index)
    want = None if args.which == "all" else args.which
    slow = max(periods)
    all_rows = []

    # Both series matter here: the hourly bars price every row, and the daily
    # ones carry the weekly CPR (derived) and the 1d SMA basis.
    refreshed = maybe_refresh(
        cfg, cache, ("60m", "1d"), as_of or date.today(), symbols,
        enabled=cfg.get("refresh.enabled", True) and not args.no_refresh,
        force=args.refresh)

    print("-" * 104)
    print(f"{BANNER}")
    print(f"  HOURLY SWING | universe {args.index or cfg.get('universe.default')} "
          f"({len(symbols)} symbols) | SMAs on "
          f"{'daily' if args.sma_basis == '1d' else 'hourly'} bars | "
          f"config {cfg.fingerprint}")
    if args.no_trim:
        print("  trimming OFF - every qualifying name shown")
    else:
        bits = [f"f1 clear-by <={args.max_clear_by}%",
                f"f2 to-200 <={args.max_to_slow}%",
                f"f3 ratio >={args.min_ratio}x",
                f"f4 to-monthly <={args.max_to_monthly}%",
                f"f5 cluster <={args.cluster}%"]
        if args.fresh_sessions >= 0:
            when = ("broke out today" if args.fresh_sessions == 0
                    else f"broke out within {args.fresh_sessions} sessions")
            bits.insert(0, f"f1+f2 {when}")
        if args.max_per_sector:
            bits.append(f"max {args.max_per_sector}/sector")
        if args.min_turnover:
            bits.append(f"turnover >=Rs {args.min_turnover/1e7:.1f} cr")
        print(f"  trimmed to what is in play: {' | '.join(bits)}")
    print("-" * 104)

    for n, side_name in enumerate(sides):
        params = SwingParams(
            side=side_name, sma_periods=periods, sma_basis=args.sma_basis,
            support_near_pct=args.support_near,
            min_excursion_pct=args.min_excursion,
            cluster_pct=args.cluster, exclusive=args.exclusive,
            max_clear_by_pct=0.0 if args.no_trim else args.max_clear_by,
            max_to_slow_pct=0.0 if args.no_trim else args.max_to_slow,
            max_to_monthly_pct=0.0 if args.no_trim else args.max_to_monthly,
            min_pullback_ratio=0.0 if args.no_trim else args.min_ratio,
            fresh_sessions=-1 if args.no_trim else args.fresh_sessions,
            min_turnover_inr=0.0 if args.no_trim else args.min_turnover,
            max_per_sector=0 if args.no_trim else args.max_per_sector,
        )
        # The squeeze is direction-neutral, so it is computed once.
        res = scan_swing(symbols, cache, params, as_of,
                         include_squeeze=(n == 0), sectors=cfg.sectors())
        titles = TITLES[side_name]
        is_long = side_name == "long"

        if n == 0:
            # Printed once, before any watchlist: a name whose hourly bars
            # stopped days ago is priced days ago, and nothing else in the
            # output distinguishes it from a live row.
            through = res.data_through
            if through is not None:
                stale = res.stale()
                msg = f"  hourly bars through {through}"
                if stale:
                    shown = ", ".join(stale[:6])
                    more = f" +{len(stale) - 6} more" if len(stale) > 6 else ""
                    msg += (f"   |   {len(stale)} symbols BEHIND and priced "
                            f"stale: {shown}{more}")
                print(msg)
                for line in describe(refreshed):
                    print(line)
                if missing_weekdays(through, as_of or date.today()):
                    print(f"  !! hourly bars still behind "
                          f"{as_of or date.today()}")

        print(f"\n{'=' * 104}")
        print(f"  {side_name.upper()}  -  scanned {res.funnel.get('scanned', 0)}"
              f" | beyond CPR {res.funnel.get('beyond_cpr', 0)}"
              f" | + beyond 20/50 {res.funnel.get('beyond_fast', 0)}"
              f" | + beyond {slow} {res.funnel.get('beyond_all', 0)}")
        print("=" * 104)

        for which in (F_FULL, F_BELOW200, F_PULLBACK, F_UNDERMONTH):
            if want and want != which:
                continue
            rows = res.get(which)
            _print_block(titles[which], which, rows, args, is_long, slow)
            all_rows += [h.as_row(which) for h in rows]

        if n == 0 and (want is None or want == F_SQUEEZE):
            rows = res.get(F_SQUEEZE)
            _print_block(SQUEEZE_TITLE, F_SQUEEZE, rows, args, True, slow)
            all_rows += [h.as_row(F_SQUEEZE) for h in rows]

    print(f"\n  Filters 3 and 4 are SUBSETS of filter 1 - a stock beyond every")
    print("  weekly level appears in 1, and in 3 or 4 as well if it qualifies.")
    print("  --exclusive strips those names out of 1.")
    print("\n  Only filter 1 is backtested (backtest/README.md): +0.514 R in the")
    print("  first half of the data, +0.008 R in the second, needing a WIDE stop")
    print(f"  (weekly S2 / the {slow} SMA, ~7-8%). Filters 2-5 and the whole short")
    print("  side are unmeasured.")

    if args.csv and all_rows:
        import csv as _csv

        from .paths import ensure_dir
        folder = ensure_dir(cfg.get("paths.reports", "reports"))
        stamp = (as_of or date.today()).isoformat()
        path = folder / f"swing-{stamp}.csv"
        keys = []
        for r in all_rows:
            for k in r:
                if k not in keys:
                    keys.append(k)
        with path.open("w", newline="", encoding="utf-8") as fh:
            w = _csv.DictWriter(fh, fieldnames=keys)
            w.writeheader()
            w.writerows(all_rows)
        print(f"\n  written to {path}")
    print()
    return 0


def _since(h) -> str:
    """How old the breakout is, as a column value.

    Sessions, not hourly bars: 'today' and '1d' read as what they are, and a
    bar count is the wrong unit anyway because a single intraday dip below
    the barrier resets it (see `swing._cross_index`).

    '-' means older than the lookback, which the freshness filter treats as
    stale. It only reaches the screen when that filter is off, so the dash
    marks "broke out long ago", never "not applicable".
    """
    n = h.sessions_since_cross
    if n is None:
        return "-"
    return "today" if n == 0 else f"{n}d"


def _print_block(title, which, rows, args, is_long, slow) -> None:
    """One filter's table. Each has its own most-relevant columns."""
    from .swing import F_BELOW200, F_PULLBACK, F_SQUEEZE, F_UNDERMONTH

    stop_word = "wk S2" if is_long else "wk R2"
    print(f"\n  {title}  ({len(rows)})")
    if not rows:
        print("    none")
        return

    if which == F_SQUEEZE:
        print(f"    {'symbol':<13}{'close':>10}{'spread':>8}{'cluster lo':>12}"
              f"{'cluster hi':>12}{'wk TC':>10}{'wk BC':>10}{f'SMA{slow}':>10}")
        print("    " + "-" * 85)
        for h in rows[:args.limit]:
            print(f"    {h.symbol:<13}{h.bar.close:>10.2f}{h.cluster_pct:>7.2f}%"
                  f"{h.cluster_lo:>12.2f}{h.cluster_hi:>12.2f}"
                  f"{h.weekly.tc:>10.2f}{h.weekly.bc:>10.2f}"
                  f"{h.smas[slow]:>10.2f}")
    elif which == F_PULLBACK:
        word = "sitting on" if is_long else "capped by"
        print(f"    {'symbol':<13}{'close':>10}  {word:<14}{'level':>10}"
              f"{'gap':>8}{'went':>8}{'ratio':>7}{stop_word:>10}  "
              f"{'mth tgt':<6}{'away':>8}")
        print("    " + "-" * 97)
        for h in rows[:args.limit]:
            mt = h.monthly_target()
            lvl, name = mt if mt else (None, "-")
            away = ((lvl - h.bar.close) / h.bar.close * 100.0) if lvl else None
            if not is_long and away is not None:
                away = -away
            print(f"    {h.symbol:<13}{h.bar.close:>10.2f}  "
                  f"{h.level_name or '':<14}{h.level:>10.2f}"
                  f"{h.from_level_pct:>7.2f}%{h.excursion_pct:>7.1f}%"
                  f"{(h.pullback_ratio or 0):>6.1f}x"
                  f"{(h.weekly.s2 if is_long else h.weekly.r2):>10.2f}  "
                  f"{name:<6}{(f'{away:+.1f}%' if away is not None else '-'):>8}")
    elif which == F_BELOW200:
        print(f"    {'symbol':<13}{'close':>10}{'SMA20':>10}{'SMA50':>10}"
              f"{f'SMA{slow}':>10}{f'to SMA{slow}':>12}{'broke':>7}"
              f"{('wk TC' if is_long else 'wk BC'):>10}{stop_word:>10}")
        print("    " + "-" * 92)
        for h in rows[:args.limit]:
            sm = h.smas
            fast = sorted(p for p in sm if p != slow)
            print(f"    {h.symbol:<13}{h.bar.close:>10.2f}"
                  f"{sm[fast[0]]:>10.2f}{sm[fast[-1]]:>10.2f}{sm[slow]:>10.2f}"
                  f"{h.to_slow_pct:>+11.1f}%{_since(h):>7}"
                  f"{(h.weekly.tc if is_long else h.weekly.bc):>10.2f}"
                  f"{(h.weekly.s2 if is_long else h.weekly.r2):>10.2f}")
    elif which == F_UNDERMONTH:
        edge = "mth TC" if is_long else "mth BC"
        print(f"    {'symbol':<13}{'close':>10}{'wk TC':>10}{edge:>10}"
              f"{'to monthly':>12}{'mth pivot':>11}{'mth R1':>10}{stop_word:>10}")
        print("    " + "-" * 86)
        for h in rows[:args.limit]:
            m = h.monthly
            print(f"    {h.symbol:<13}{h.bar.close:>10.2f}{h.weekly.tc:>10.2f}"
                  f"{(m.tc if is_long else m.bc):>10.2f}"
                  f"{h.to_monthly_pct:>+11.1f}%{m.pivot:>11.2f}{m.r1:>10.2f}"
                  f"{(h.weekly.s2 if is_long else h.weekly.r2):>10.2f}")
    else:                                   # FULL
        print(f"    {'symbol':<13}{'close':>10}  {'binding on':<13}"
              f"{'clear by':>10}{'broke':>7}{stop_word:>10}  "
              f"{'mth tgt':<6}{'level':>10}{'away':>8}  {'sector':<20}")
        print("    " + "-" * 109)
        for h in rows[:args.limit]:
            mt = h.monthly_target()
            lvl, name = mt if mt else (None, "-")
            away = ((lvl - h.bar.close) / h.bar.close * 100.0) if lvl else None
            if not is_long and away is not None:
                away = -away
            print(f"    {h.symbol:<13}{h.bar.close:>10.2f}  "
                  f"{h.barrier_name:<13}{h.clear_by_pct:>+9.2f}%"
                  f"{_since(h):>7}"
                  f"{(h.weekly.s2 if is_long else h.weekly.r2):>10.2f}  "
                  f"{name:<6}{(f'{lvl:.2f}' if lvl else '-'):>10}"
                  f"{(f'{away:+.1f}%' if away is not None else '-'):>8}"
                  f"  {h.sector[:20]:<20}")
    if len(rows) > args.limit:
        print(f"    ... {len(rows) - args.limit} more (raise --limit)")


_COMMANDS = {"scan": cmd_scan, "swing": cmd_swing, "doctor": cmd_doctor, "universe": cmd_universe}


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return _COMMANDS[args.command](args)
    except KeyboardInterrupt:
        print("\ninterrupted")
        return 130


if __name__ == "__main__":
    sys.exit(main())
