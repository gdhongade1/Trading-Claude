"""Command line interface: `python3 bulk.py <command>`."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import backfill as backfill_mod
from . import backtest as backtest_mod
from . import daily_scanner, deep_dive
from . import simulate as simulate_mod
from .config import load_config
from .entities import get_resolver
from .ledger import Ledger
from .logging_setup import setup_logging
from .market_data import MarketData
from .paths import PROJECT_ROOT
from .reporting import cr
from .version import CODE_VERSION
from .watchlist_state import STATUSES, WatchlistState

BANNER = f"Bulk_Deals_Claude v{CODE_VERSION}"
FILE_HELP = "specific file(s) instead of the whole folder"


def _common(p: argparse.ArgumentParser) -> None:
    p.add_argument("--dry-run", action="store_true", help="analyse without writing, archiving or saving state")
    p.add_argument("--offline", action="store_true", help="skip all market-data lookups")
    p.add_argument("-v", "--verbose", action="store_true")
    p.add_argument("-q", "--quiet", action="store_true")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="bulk.py", description=BANNER)
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("scan", help="scan every sheet in DailyDeals/")
    s.add_argument("--file", action="append", help=FILE_HELP)
    _common(s)

    d = sub.add_parser("deepdive", help="analyse every sheet in StockDeals/")
    d.add_argument("--file", action="append", help=FILE_HELP)
    d.add_argument("--ticker", help="override the stock name inferred from the filename")
    d.add_argument("--no-print", action="store_true", help="write reports without printing them")
    _common(d)

    b = sub.add_parser("backtest", help="forward-return event study + target/stop calibration")
    b.add_argument("--stock", help="restrict to one stock")
    b.add_argument("--no-calibration", action="store_true", help="report only, do not write calibration.json")
    _common(b)

    bf = sub.add_parser("backfill", help="ingest date-range deal exports from Backfill/")
    bf.add_argument("--file", action="append", help=FILE_HELP)
    _common(bf)

    sim = sub.add_parser("simulate", help="point-in-time strategy simulation with costs")
    sim.add_argument("--stock", help="restrict to one stock")
    sim.add_argument("--limit", type=int, help="cap the number of signals evaluated")
    _common(sim)

    w = sub.add_parser("watchlist", help="show or update tracked names")
    w.add_argument("--set", nargs=2, metavar=("STOCK", "STATUS"), help=f"one of {', '.join(STATUSES)}")
    w.add_argument("--note", default="", help="note to attach to --set")
    w.add_argument("--open", action="store_true", help="show only open items")
    _common(w)

    lg = sub.add_parser("ledger", help="inspect the deal ledger")
    lg.add_argument("--stock", help="filter to one stock")
    lg.add_argument("--since", help="YYYY-MM-DD")
    lg.add_argument("--limit", type=int, default=25)
    _common(lg)

    c = sub.add_parser("classify", help="check how a client name is normalised and tiered")
    c.add_argument("names", nargs="+")
    _common(c)

    doc = sub.add_parser("doctor", help="verify configuration, folders and connectivity")
    _common(doc)

    return p


# --------------------------------------------------------------------------- #


def cmd_scan(args) -> int:
    cfg = load_config()
    files = [Path(f) for f in args.file] if args.file else None
    if files:
        files = [f if f.is_absolute() else cfg.path("daily_deals") / f.name for f in files]
    result = daily_scanner.scan(cfg=cfg, dry_run=args.dry_run, offline=args.offline, files=files)

    if not result.files and not result.insider_files:
        print(f"Nothing to scan. Put today's export in {cfg.path('daily_deals')}")
        return 0

    scan_date = "today"
    if not result.signals.empty:
        scan_date = str(result.signals["date"].max())[:10]
    elif not result.insider_df.empty:
        scan_date = daily_scanner._insider_date_label(result)
    print(daily_scanner.render_scan(result, cfg, scan_date))
    print()
    for p in result.report_paths:
        print(f"wrote {p}")
    if args.dry_run:
        print("(dry run — nothing written, nothing archived)")
    return 0


def cmd_deepdive(args) -> int:
    cfg = load_config()
    files = [Path(f) for f in args.file] if args.file else None
    if files:
        files = [f if f.is_absolute() else cfg.path("stock_deals") / f.name for f in files]
    outcomes = deep_dive.run(
        cfg=cfg, files=files, ticker=args.ticker,
        offline=args.offline, dry_run=args.dry_run,
        print_report=not args.no_print,
    )
    if not outcomes:
        print(f"Nothing to analyse. Put a stock deal history in {cfg.path('stock_deals')}")
        return 0

    failures = [o for o in outcomes if o.error]
    print("=" * 72)
    for o in outcomes:
        if o.error:
            print(f"FAILED  {o.source}: {o.error}")
        else:
            lv = o.report.levels
            sc = o.report.score
            print(f"OK      {o.stock:<24} grade {sc.get('grade', '-')} "
                  f"({sc.get('total', 0):.0f}/100)  levels {lv.get('status')}"
                  + (f"  -> archived {o.archived}" if o.archived else ""))
    if args.dry_run:
        print("(dry run — nothing written, nothing archived)")
    return 1 if failures else 0


def cmd_backtest(args) -> int:
    cfg = load_config()
    study, written = backtest_mod.run_and_write(
        cfg=cfg, offline=args.offline,
        write_calibration=not args.no_calibration, stock=args.stock,
    )
    print(backtest_mod.render(study, cfg))
    print()
    for p in written:
        print(f"wrote {p}")
    return 0


def cmd_backfill(args) -> int:
    cfg = load_config()
    files = [Path(f) for f in args.file] if args.file else None
    result = backfill_mod.run(cfg=cfg, files=files, dry_run=args.dry_run)
    print(backfill_mod.render(result, cfg))
    if args.dry_run:
        print("\n(dry run — nothing written to the ledger)")
    return 1 if result.failures else 0


def cmd_simulate(args) -> int:
    cfg = load_config()
    _, bundle, written = simulate_mod.run_and_write(
        cfg=cfg, offline=args.offline, stock=args.stock,
        limit=args.limit, dry_run=args.dry_run,
    )
    print(bundle["text"])
    print()
    for p in written:
        print(f"wrote {p}")
    if args.dry_run:
        print("(dry run — nothing written)")
    return 0


def cmd_watchlist(args) -> int:
    cfg = load_config()
    state = WatchlistState(cfg)
    if args.set:
        stock, status = args.set
        entry = state.set_status(stock, status, args.note)
        state.save()
        print(f"{entry.stock} -> {entry.status}" + (f" ({entry.note})" if entry.note else ""))
        return 0
    if args.open:
        items = state.open_items()
        if not items:
            print("No open items.")
            return 0
        for e in items:
            print(f"{e.stock:<34}{e.status:<11}{e.grade or '-':<6}last signal {e.last_signal or '-'}")
        return 0
    print(state.render())
    return 0


def cmd_ledger(args) -> int:
    cfg = load_config()
    ledger = Ledger(cfg)
    summary = ledger.summary()
    print(f"{summary['deals']} deals · {summary['stocks']} stocks · {summary['families']} families · "
          f"{summary['earliest']} -> {summary['latest']} · {summary['runs']} runs · "
          f"{summary['signals']} signals")
    print(f"db: {summary['db']}")
    print()
    df = ledger.history(stock=args.stock, since=args.since)
    if df.empty:
        print("No matching rows.")
        return 0
    view = df.sort_values("deal_date", ascending=False).head(args.limit)
    print(f"{'date':<12}{'stock':<22}{'family':<26}{'tier':<11}{'act':<5}{'value':>14}")
    print("-" * 92)
    for _, r in view.iterrows():
        print(f"{r['deal_date']:%Y-%m-%d}  {str(r['stock'])[:20]:<22}{str(r['family'])[:24]:<26}"
              f"{r['tier']:<11}{r['action']:<5}{cr(r['value']):>14}")
    return 0


def cmd_classify(args) -> int:
    resolver = get_resolver()
    print(f"{'raw':<52}{'family':<26}{'tier'}")
    print("-" * 92)
    for name in args.names:
        e = resolver.resolve(name)
        print(f"{name[:50]:<52}{e.family[:24]:<26}{e.tier}")
    return 0


def cmd_doctor(args) -> int:
    cfg = load_config()
    print(BANNER)
    print(f"root        : {PROJECT_ROOT}")
    print(f"config hash : {cfg.fingerprint}")
    for src in cfg.sources:
        print(f"  {'ok ' if src.exists() else 'MISSING'} {src.name}")
    print()
    for key in ("daily_deals", "stock_deals", "backfill", "results", "data"):
        path = cfg.path(key)
        n = len(list(path.glob("*.*"))) if path.exists() else 0
        print(f"{key:<12}: {'ok ' if path.exists() else 'MISSING'} {path}  ({n} file(s))")
    print()
    ledger = Ledger(cfg)
    s = ledger.summary()
    print(f"ledger      : {s['deals']} deals, {s['stocks']} stocks, {s['signals']} signals")
    cal = cfg.path("data") / "calibration.json"
    print(f"calibration : {'present' if cal.exists() else 'absent (run `bulk.py backtest`)'}")
    print()
    if args.offline:
        print("market data : skipped (--offline)")
    else:
        md = MarketData(cfg)
        q = md.quote("Biocon")
        print(f"market data : {'ok — Biocon ' + str(round(q.last_price, 2)) if q else 'UNAVAILABLE'}")
    return 0


HANDLERS = {
    "scan": cmd_scan,
    "deepdive": cmd_deepdive,
    "backtest": cmd_backtest,
    "backfill": cmd_backfill,
    "simulate": cmd_simulate,
    "watchlist": cmd_watchlist,
    "ledger": cmd_ledger,
    "classify": cmd_classify,
    "doctor": cmd_doctor,
}


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    setup_logging(verbose=args.verbose, quiet=args.quiet)
    try:
        return HANDLERS[args.command](args)
    except KeyboardInterrupt:
        print("\ninterrupted")
        return 130


if __name__ == "__main__":
    sys.exit(main())
