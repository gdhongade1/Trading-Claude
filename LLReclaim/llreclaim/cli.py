"""Command line interface: `python3 llr.py <command>`."""

from __future__ import annotations

import argparse
import sys
from datetime import date

from .bars import normalize_interval, preset_for
from .sources.universe import normalize_universe
from .config import apply_overrides, apply_preset, load_config
from .logging_setup import setup_logging
from .paths import PROJECT_ROOT
from .version import CODE_VERSION

BANNER = f"LLReclaim v{CODE_VERSION} - lower-low reclaim, NSE intraday"


def _common(p: argparse.ArgumentParser) -> None:
    p.add_argument("--dry-run", action="store_true",
                   help="analyse without writing anything to disk")
    p.add_argument("--offline", action="store_true",
                   help="use only cached bars; never touch the network")
    p.add_argument("-v", "--verbose", action="store_true")
    p.add_argument("-q", "--quiet", action="store_true")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="llr.py", description=BANNER)
    sub = p.add_subparsers(dest="command", required=True)

    d = sub.add_parser("doctor", help="environment, config and cache health check")
    _common(d)

    u = sub.add_parser("universe", help="show or refresh the tradeable universe")
    u.add_argument("--refresh", action="store_true", help="re-download from NSE")
    u.add_argument("--index", type=normalize_universe, default=None,
                   help="50 | 100 | 200 | 300 | 400 | 500, or a full name")
    u.add_argument("--extend", action="store_true",
                   help="rebuild top300/top400 from the cache by traded value")
    _common(u)

    f = sub.add_parser("fetch", help="download bars into the accumulating cache")
    f.add_argument("--interval", type=normalize_interval, default="15m",
                   help="5m | 15m | 60m | 1d | 1wk | 1mo  (or D | W | M)")
    f.add_argument("--index", type=normalize_universe, default=None, help="universe list to fetch")
    f.add_argument("--symbol", action="append", help="specific symbol(s) instead of the index")
    f.add_argument("--lookback-days", type=int, default=None,
                   help="override the configured lookback (source cap still applies)")
    _common(f)

    b = sub.add_parser("backtest", help="run the strategy over cached bars")
    b.add_argument("--interval", type=normalize_interval, default="1d",
                   help="D | W | M for daily/weekly/monthly, or 5m | 15m | 60m | 1d | 1wk | 1mo")
    b.add_argument("--index", type=normalize_universe, default=None, help="universe list to test")
    b.add_argument("--symbol", action="append", help="specific symbol(s)")
    b.add_argument("--trend-filter", default=None,
                   help="none | ema_stack | swing_structure | htf_daily | all")
    b.add_argument("--no-csv", action="store_true", help="console output only")
    b.add_argument("--direction", default="long",
                   help="long (buy the lower-low reclaim) | short (sell the "
                        "higher-high breakdown) | both")
    b.add_argument("--preset", default=None,
                   help="intraday | swing | daily - sets holding period, costs and risk together")
    b.add_argument("--session", default=None,
                   help="UTC entry window: all | london | newyork | london_ny | overlap | asian")
    b.add_argument("--set", action="append", dest="overrides", metavar="KEY=VALUE",
                   help="override a config value, e.g. --set risk.target_r=1.5")
    b.add_argument("--from", dest="start", default=None, metavar="YYYY-MM-DD",
                   help="first session to include (for out-of-sample splits)")
    b.add_argument("--to", dest="end", default=None, metavar="YYYY-MM-DD")
    _common(b)

    ib = sub.add_parser("inside-bar",
                        help="inside-bar breakout: HTF box traded on a LTF")
    ib.add_argument("--interval", type=normalize_interval, default="15m", help="lower timeframe (execution)")
    ib.add_argument("--htf", type=normalize_interval, default="60m",
                    help="higher timeframe (the box)")
    ib.add_argument("--index", type=normalize_universe, default=None)
    ib.add_argument("--symbol", action="append")
    ib.add_argument("--direction", default="both", help="long | short | both")
    ib.add_argument("--preset", default=None)
    ib.add_argument("--session", default=None,
                   help="UTC entry window: all | london | newyork | london_ny | overlap | asian")
    ib.add_argument("--set", action="append", dest="overrides", metavar="KEY=VALUE")
    ib.add_argument("--from", dest="start", default=None, metavar="YYYY-MM-DD")
    ib.add_argument("--to", dest="end", default=None, metavar="YYYY-MM-DD")
    ib.add_argument("--no-csv", action="store_true")
    _common(ib)

    rm = sub.add_parser("rsi-ma",
                        help="RSI pullback inside a daily 50/100/200 MA stack")
    rm.add_argument("--interval", type=normalize_interval, default="15m", help="execution timeframe")
    rm.add_argument("--index", type=normalize_universe, default=None, help="universe list to test")
    rm.add_argument("--symbol", action="append", help="specific symbol(s)")
    rm.add_argument("--direction", default="long", help="long | short | both")
    rm.add_argument("--preset", default=None,
                    help="intraday | swing | daily")
    rm.add_argument("--session", default=None,
                    help="UTC entry window: all | london | newyork | london_ny | overlap | asian")
    rm.add_argument("--set", action="append", dest="overrides", metavar="KEY=VALUE",
                    help="override a config value, e.g. --set rsi_ma.stop_mode=atr")
    rm.add_argument("--from", dest="start", default=None, metavar="YYYY-MM-DD",
                    help="first session to include (for out-of-sample splits)")
    rm.add_argument("--to", dest="end", default=None, metavar="YYYY-MM-DD")
    rm.add_argument("--no-csv", action="store_true")
    _common(rm)

    cp = sub.add_parser("cpr",
                        help="end-of-day watchlist: narrow CPR, close above it, "
                             "above the SMA stack")
    cp.add_argument("--index", type=normalize_universe, default=None)
    cp.add_argument("--symbol", action="append")
    cp.add_argument("--max-width", type=float, default=0.20, metavar="PCT",
                    help="narrow CPR: width as %% of close (default 0.20)")
    cp.add_argument("--max-pctile", type=float, default=None, metavar="PCT",
                    help="narrow RELATIVE to this stock's last 20 days "
                         "(0-100); use instead of --max-width")
    cp.add_argument("--smas", default="20,50,200",
                    help="close must be above all of these SMAs (default 20,50,200)")
    cp.add_argument("--side", default="long",
                    help="long | short | any (any = skip the close-vs-CPR test)")
    cp.add_argument("--no-narrow", action="store_true",
                    help="drop the narrow-CPR condition (it does not predict "
                         "trend days - see llreclaim/indicators/cpr.py)")
    cp.add_argument("--as-of", dest="as_of", default=None, metavar="YYYY-MM-DD",
                    help="use the daily bar of this date; levels then apply to "
                         "the FOLLOWING session (default: the latest bar)")
    cp.add_argument("--limit", type=int, default=40)
    cp.add_argument("--csv", action="store_true", help="write the watchlist to reports/")
    cp.add_argument("--set", action="append", dest="overrides", metavar="KEY=VALUE")
    _common(cp)

    br = sub.add_parser("bracket",
                        help="big high-volume candle: BOTH sides at its midpoint")
    br.add_argument("--interval", type=normalize_interval, default="60m")
    br.add_argument("--index", type=normalize_universe, default=None)
    br.add_argument("--symbol", action="append")
    br.add_argument("--preset", default="swing",
                    help="swing (hold overnight) | intraday | daily")
    br.add_argument("--sweep", action="store_true",
                    help="vary the big-candle and volume thresholds")
    br.add_argument("--set", action="append", dest="overrides", metavar="KEY=VALUE")
    br.add_argument("--from", dest="start", default=None, metavar="YYYY-MM-DD")
    br.add_argument("--to", dest="end", default=None, metavar="YYYY-MM-DD")
    br.add_argument("--no-csv", action="store_true")
    _common(br)

    vb = sub.add_parser("volume-breakout",
                        help="green candle on 20-bar max volume, stop at its low")
    vb.add_argument("--interval", type=normalize_interval, default="60m")
    vb.add_argument("--index", type=normalize_universe, default=None)
    vb.add_argument("--symbol", action="append")
    vb.add_argument("--direction", default="long", help="long | short | both")
    vb.add_argument("--preset", default="intraday",
                    help="intraday (flat by the bell) | swing (held overnight)")
    vb.add_argument("--sweep", action="store_true",
                    help="vary lookback, mode and target; show the surface")
    vb.add_argument("--set", action="append", dest="overrides", metavar="KEY=VALUE")
    vb.add_argument("--from", dest="start", default=None, metavar="YYYY-MM-DD")
    vb.add_argument("--to", dest="end", default=None, metavar="YYYY-MM-DD")
    vb.add_argument("--no-csv", action="store_true")
    _common(vb)

    ex = sub.add_parser("expansion",
                        help="two expanding marubozu, long on the second close")
    ex.add_argument("--interval", type=normalize_interval, default="3m")
    ex.add_argument("--index", type=normalize_universe, default=None, help="universe list to test")
    ex.add_argument("--symbol", action="append", default=None)
    ex.add_argument("--direction", default="both", help="long | short | both")
    ex.add_argument("--preset", default="forex",
                    help="cost/holding profile; forex suits futures and FX")
    ex.add_argument("--sweep", action="store_true",
                    help="vary marubozu threshold and expansion, show the "
                         "frequency/edge trade-off")
    ex.add_argument("--set", action="append", dest="overrides", metavar="KEY=VALUE")
    ex.add_argument("--from", dest="start", default=None, metavar="YYYY-MM-DD")
    ex.add_argument("--to", dest="end", default=None, metavar="YYYY-MM-DD")
    ex.add_argument("--no-csv", action="store_true")
    _common(ex)

    pf = sub.add_parser("portfolio",
                        help="run a strategy through the portfolio risk layer "
                             "and report calendar-time returns")
    pf.add_argument("--interval", type=normalize_interval, default="1d")
    pf.add_argument("--index", type=normalize_universe, default=None)
    pf.add_argument("--symbol", action="append")
    pf.add_argument("--trend-filter", default="swing_structure")
    pf.add_argument("--direction", default="long")
    pf.add_argument("--preset", default="daily")
    pf.add_argument("--index-symbol", default="^CRSLDX",
                    help="index used by the regime gate (^CRSLDX = Nifty 500)")
    pf.add_argument("--ablate", action="store_true",
                    help="measure each risk control separately, then together")
    pf.add_argument("--target-dd", type=float, default=None, metavar="PCT",
                    help="report the risk-per-trade that would have held max "
                         "drawdown to this percentage")
    pf.add_argument("--monthly", action="store_true", help="monthly returns table")
    pf.add_argument("--set", action="append", dest="overrides", metavar="KEY=VALUE")
    pf.add_argument("--from", dest="start", default=None, metavar="YYYY-MM-DD")
    pf.add_argument("--to", dest="end", default=None, metavar="YYYY-MM-DD")
    _common(pf)

    pp = sub.add_parser("paper",
                        help="forward-test the strategy on a persistent paper book")
    pp.add_argument("--interval", type=normalize_interval, default="1d")
    pp.add_argument("--index", type=normalize_universe, default=None)
    pp.add_argument("--symbol", action="append")
    # swing_structure, not weekly_daily: on the nifty500 universe the weekly
    # screen measures +0.048 R at t = +0.93 against swing_structure's +0.228 R
    # at t = +4.11. The paper book must forward-test the configuration the
    # backtest actually endorses, or it is testing something nobody would trade.
    pp.add_argument("--trend-filter", default="swing_structure")
    pp.add_argument("--preset", default="daily")
    pp.add_argument("--direction", default="long")
    pp.add_argument("--status", action="store_true",
                    help="show the book without advancing it")
    pp.add_argument("--set", action="append", dest="overrides", metavar="KEY=VALUE")
    _common(pp)

    al = sub.add_parser("alert",
                        help="scan and send triggered/live setups to WhatsApp")
    al.add_argument("--interval", type=normalize_interval, default="1d")
    al.add_argument("--index", type=normalize_universe, default=None)
    al.add_argument("--symbol", action="append")
    al.add_argument("--trend-filter", default="swing_structure")
    al.add_argument("--preset", default="daily")
    al.add_argument("--via", default="console",
                    help="console | callmebot | twilio")
    al.add_argument("--send", action="store_true",
                    help="actually transmit; without it this is a dry run")
    al.add_argument("--force", action="store_true",
                    help="resend setups already in the sent-log")
    al.add_argument("--set", action="append", dest="overrides", metavar="KEY=VALUE")
    _common(al)

    s = sub.add_parser("scan", help="list live setups from the most recent bars")
    s.add_argument("--interval", type=normalize_interval, default="15m")
    s.add_argument("--index", type=normalize_universe, default=None)
    s.add_argument("--symbol", action="append")
    s.add_argument("--trend-filter", default=None)
    s.add_argument("--preset", default=None,
                   help="intraday | swing | daily | forex - REQUIRED for daily "
                        "scanning, which needs overnight carry enabled")
    s.add_argument("--set", action="append", dest="overrides", metavar="KEY=VALUE")
    s.add_argument("--limit", type=int, default=25, help="rows to print")
    s.add_argument("--near", type=float, default=3.0, metavar="PCT",
                   help="how close counts as 'about to trigger' (default 3%%)")
    s.add_argument("--all", action="store_true",
                   help="also list setups further from their trigger")
    _common(s)

    return p


# --------------------------------------------------------------------------- #
# commands


def cmd_doctor(args) -> int:
    from .sources.cache import BarCache, _parquet_available

    print(BANNER)
    print(f"root       : {PROJECT_ROOT}")

    ok = True
    try:
        cfg = load_config()
        print(f"config     : OK (fingerprint {cfg.fingerprint})")
    except Exception as exc:
        print(f"config     : FAIL - {exc}")
        return 1

    deps = {}
    for mod in ("pandas", "numpy", "yaml", "yfinance", "pyarrow", "certifi"):
        try:
            m = __import__(mod)
            deps[mod] = getattr(m, "__version__", "?")
        except ImportError:
            deps[mod] = None
    for mod, ver in deps.items():
        mark = "OK  " if ver else "MISS"
        if ver is None and mod == "pyarrow":
            mark = "WARN"  # optional: cache degrades to CSV
        elif ver is None:
            ok = False
        print(f"  {mark} {mod:10} {ver or '(not installed)'}")

    print(f"cache fmt  : {'parquet' if _parquet_available() else 'gzipped CSV'}")

    try:
        symbols = cfg.symbols(getattr(args, "index", None))
        print(f"universe   : {cfg.get('universe.default')} = {len(symbols)} symbols")
    except Exception as exc:
        print(f"universe   : FAIL - {exc}")
        ok = False

    cache = BarCache(cfg.get("paths.cache", "data/bars"))
    for interval in ("3m", "5m", "15m", "60m", "1d", "1wk", "1mo"):
        try:
            summary = cache.summary(interval)
        except Exception:
            continue
        if len(summary) == 0:
            continue
        print(f"cache {interval:4} : {len(summary)} symbols, "
              f"{int(summary['bars'].sum())} bars, "
              f"median {int(summary['bars'].median())} bars/symbol, "
              f"{summary['first'].min()} .. {summary['last'].max()}")

    print("\nstatus     :", "ready" if ok else "missing required dependencies")
    return 0 if ok else 1


def _build_extended_universes(args) -> int:
    """Write top300 / top400 into universe.yaml, ranked by traded value.

    NSE publishes no Nifty 300 or Nifty 400, so these are derived: the Nifty
    200 topped up from the Nifty 500 by median daily traded value. Written to
    the config rather than computed per run, so a backtest's universe is
    reproducible from the checked-in file and does not shift when the cache
    grows.
    """
    import statistics

    import yaml

    from .bars import to_bars
    from .paths import CONFIG_DIR
    from .sources.cache import BarCache
    from .sources.universe import EXTENDED_SIZES, build_extended

    cfg = load_config()
    cache = BarCache(cfg.get("paths.cache", "data/bars"))
    base = cfg.symbols("nifty200")
    pool = cfg.symbols("nifty500")

    turnover: dict[str, float] = {}
    for sym in pool:
        try:
            bars = to_bars(cache.read(sym, "1d"))
        except Exception:
            continue
        recent = bars[-250:]
        if not recent:
            continue
        turnover[sym] = statistics.median(b.close * b.volume for b in recent)

    missing = [s for s in pool if s not in turnover]
    print(f"  ranked {len(turnover)} of {len(pool)} nifty500 names by median "
          f"daily traded value (last 250 sessions)")
    if missing:
        print(f"  {len(missing)} had no daily bars and rank last: "
              f"{', '.join(missing[:6])}{' ...' if len(missing) > 6 else ''}")

    path = CONFIG_DIR / "universe.yaml"
    doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    lists = doc.setdefault("lists", {})
    for name, size in sorted(EXTENDED_SIZES.items(), key=lambda kv: kv[1]):
        built = build_extended(base, pool, turnover, size)
        lists[name] = built
        print(f"  {name:8} {len(built):4} names  "
              f"(nifty200 + {len(built) - len(base)} by turnover)")

    if args.dry_run:
        print("  (dry run - config/universe.yaml not written)")
        return 0

    header = (
        "# NSE index constituents. Regenerate with `python3 llr.py universe --refresh`.\n"
        "# Checked in deliberately: this is the offline fallback, so a backtest\n"
        "# never depends on NSE being reachable.\n"
        "#\n"
        "# `sectors` maps symbol -> NSE Industry, used by the portfolio layer's\n"
        "# concentration cap. Merged across refreshes, never replaced.\n"
        "#\n"
        "# top300 / top400 are DERIVED, not NSE indices (no Nifty 300 or 400\n"
        "# exists). They are the Nifty 200 extended by median daily traded\n"
        "# value, so the universes nest: n200 < top300 < top400 < n500.\n"
        "# Rebuild with `llr.py universe --extend`.\n"
    )
    path.write_text(
        header + yaml.safe_dump(doc, sort_keys=True, default_flow_style=False),
        encoding="utf-8",
    )
    print(f"  written to {path}")
    return 0


def cmd_universe(args) -> int:
    from .sources import universe as uni

    if args.extend:
        return _build_extended_universes(args)

    cfg = load_config()
    index = args.index or cfg.get("universe.default", "nifty200")

    if args.refresh:
        if args.offline:
            print("--refresh needs the network; drop --offline")
            return 2
        try:
            result = uni.refresh(index, write=not args.dry_run)
        except Exception as exc:
            print(f"refresh failed: {exc}")
            return 1
        print(f"{index}: {len(result.symbols)} symbols")
        if result.added:
            print(f"  added  : {', '.join(result.added)}")
        if result.removed:
            print(f"  removed: {', '.join(result.removed)}")
        if not result.changed:
            print("  unchanged")
        if args.dry_run:
            print("  (dry run - config/universe.yaml not written)")
        return 0

    symbols = cfg.symbols(index)
    print(f"{index}: {len(symbols)} symbols")
    for i in range(0, len(symbols), 8):
        print("  " + "  ".join(f"{s:<14}" for s in symbols[i:i + 8]).rstrip())
    return 0


def cmd_fetch(args) -> int:
    from . import ingest

    cfg = load_config()
    if args.offline:
        print("fetch needs the network; drop --offline")
        return 2

    symbols = args.symbol or cfg.symbols(args.index)
    report = ingest.fetch(
        interval=args.interval,
        symbols=symbols,
        cfg=cfg,
        lookback_days=args.lookback_days,
        dry_run=args.dry_run,
    )
    print(report.summary())
    if report.is_noop:
        print("  (no change - cache already current)")
    if args.dry_run:
        print("  (dry run - nothing written)")
    return 0


def cmd_backtest(args) -> int:
    from .backtest import metrics, report
    from .backtest.orchestrator import run_backtest
    from .indicators.trend import ALL_FILTERS

    overrides = list(args.overrides or [])
    if args.session:
        overrides.append(f"session.trading_windows={args.session}")

    # `--interval W` is enough: the timeframe picks its own preset unless one
    # was named. Without this, a weekly run would inherit the daily 15% risk
    # cap and silently refuse most weekly setups — the quiet failure the
    # presets section of settings.yaml exists to prevent.
    preset = preset_for(args.interval, args.preset)
    cfg = apply_overrides(apply_preset(load_config(), preset), overrides)
    symbols = args.symbol or cfg.symbols(args.index)
    requested = args.trend_filter or cfg.get("strategy.trend_filter", "htf_daily")
    filters = list(ALL_FILTERS) if requested == "all" else [requested]

    # htf_daily and weekly_daily read a HIGHER timeframe than the one being
    # traded. On a weekly or monthly chart the daily series is lower, so the
    # filter would be screening with a faster chart than it executes on.
    if args.interval in ("1wk", "1mo"):
        bad = [f for f in filters if f in ("htf_daily", "weekly_daily")]
        if bad:
            print(f"  NOTE: {', '.join(bad)} reads DAILY bars, which are below "
                  f"a {args.interval} execution timeframe.")
            print("        Use swing_structure, ema_stack or none instead.\n")

    start = date.fromisoformat(args.start) if args.start else None
    end = date.fromisoformat(args.end) if args.end else None

    from .engine.direction import BOTH
    want = (args.direction or "long").upper()
    sides = list(BOTH) if want == "BOTH" else [want]

    for kind, side in [(k, s) for k in filters for s in sides]:
        result = run_backtest(args.interval, kind, symbols=symbols, cfg=cfg,
                              start=start, end=end, direction=side)
        trades = result.constrained
        overall = metrics.compute(trades)

        window = "no data"
        if result.first_bar and result.last_bar:
            window = (f"{result.first_bar:%Y-%m-%d} .. {result.last_bar:%Y-%m-%d}")

        meta = {
            "interval": args.interval,
            "trend filter": kind,
            "direction": result.direction,
            "cost profile": result.cost_profile,
            "preset": cfg.preset or "(none)",
            "universe": f"{result.symbols_run} symbols run, "
                        f"{result.symbols_skipped} skipped",
            "window": window,
            "bars": f"{result.bars_seen:,}",
            "signals": result.signals,
            "trades (raw)": len(result.trades),
            "trades (portfolio)": len(trades),
            "config": cfg.fingerprint,
        }
        if cfg.overrides:
            meta["overrides"] = ", ".join(cfg.overrides)
        if result.skipped:
            meta["signals not taken"] = result.skipped

        breakdowns = {}
        if trades:
            breakdowns = {
                "by liquidity sweep": metrics.by_sweep(trades),
                "by exit": metrics.by_exit(trades),
                "by entry hour": metrics.by_hour(trades),
                "best symbols": metrics.by_symbol(trades, top=8),
            }

        print(report.render(overall, breakdowns, meta))

        if trades and not args.no_csv and not args.dry_run:
            path = report.default_report_path(
                cfg.get("paths.reports", "reports"), args.interval,
                f"{kind}-{side.lower()}")
            report.write_trades_csv(trades, path)
            print(f"  trades written to {path}")

    return 0


def cmd_scan(args) -> int:
    from .scan import scan

    # Same timeframe -> preset pairing as the backtest, so `scan --interval W`
    # screens under weekly risk settings rather than daily ones.
    cfg = apply_overrides(
        apply_preset(load_config(), preset_for(args.interval, args.preset)),
        args.overrides)
    symbols = args.symbol or cfg.symbols(args.index)
    kind = args.trend_filter or cfg.get("strategy.trend_filter", "htf_daily")

    res = scan(args.interval, kind, symbols=symbols, cfg=cfg)
    live = res.live

    print(f"{BANNER}\n  scan {args.interval}, trend filter {kind}, "
          f"{res.symbols_scanned} symbols, config {cfg.fingerprint}")
    if res.last_bar:
        print(f"  last cached bar        {res.last_bar:%Y-%m-%d %H:%M}")

    # ---- 1. TRIGGERED: the pattern completed on the last cached bar -------
    # `res.fired` has always held exactly this and was never printed; the
    # old output buried it inside `session_activity` alongside setups that
    # merely expired, which is a different and much less interesting event.
    if res.fired:
        print(f"\n  TRIGGERED ({len(res.fired)}) - pattern completed, "
              f"fills at the next bar's open:")
        print(f"    {'symbol':<14}{'triggered':<18}{'entry above':>12}"
              f"{'stop':>10}{'risk %':>9}")
        print("    " + "-" * 63)
        for r in sorted(res.fired, key=lambda x: x["symbol"]):
            risk = ((r["trigger"] - r["stop"]) / r["trigger"] * 100.0
                    if r["trigger"] else 0.0)
            print(f"    {r['symbol']:<14}{r['triggered']:<18}"
                  f"{r['trigger']:>12}{r['stop']:>10}{risk:>8.1f}%"
                  f"{'  SWEPT' if r['swept'] else ''}")
    else:
        print("\n  TRIGGERED (0) - nothing completed on the last bar.")

    # ---- 2. ABOUT TO TRIGGER: still live, price below the trigger --------
    # Split on the SIGN of the distance. A negative distance means price has
    # already run past the trigger without the engine confirming a close
    # through it, so it is not "about to" anything — listing it next to a
    # genuine near-miss would invite chasing a level that already went.
    near = [s for s in live if 0 <= s.distance_pct <= args.near]
    if near:
        print(f"\n  ABOUT TO TRIGGER ({len(near)}) - within {args.near}% "
              f"of the trigger:")
        print(f"    {'symbol':<14}{'state':<14}{'LL candle':<13}"
              f"{'trigger':>10}{'stop':>10}{'last':>10}{'to go':>8}")
        print("    " + "-" * 76)
        for s in near[:args.limit]:
            r = s.as_row()
            print(f"    {r['symbol']:<14}{r['state']:<14}"
                  f"{r['ll_time'][:10]:<13}{r['trigger']:>10}"
                  f"{r['invalidate']:>10}{r['last']:>10}"
                  f"{r['to_trigger_%']:>7}%"
                  f"{'  SWEPT' if r['swept'] else ''}")
    else:
        print(f"\n  ABOUT TO TRIGGER (0) - none within {args.near}%.")

    building = len(live) - len(near)
    if building:
        print(f"\n  ({building} more setups live but further out - "
              f"add --all to see them)")

    if not args.all:
        print("\n  Cross-check against the same chart before acting.")
        return 0

    if not live:
        if res.after_the_bell:
            print("\n  No live setups - the cache ends at the closing bell, and every")
            print("  setup is cleared at the close by design. That is the correct")
            print("  answer after hours, not a failure. Run this intraday to see")
            print("  setups in flight.")
        else:
            print("\n  no live setups.")
        return 0

    print(f"\n  live setups ({len(live)}, closest to triggering first):")
    header = (f"    {'symbol':<14} {'state':<10} {'pivot candle':<17} "
              f"{'trigger':>10} {'stop at':>10} {'last':>10} {'to trig':>8} {'bars':>5}")
    print(header)
    print("    " + "-" * (len(header) - 4))
    for s in live[:args.limit]:
        r = s.as_row()
        print(f"    {r['symbol']:<14} {r['state']:<10} {r['ll_time']:<17} "
              f"{r['trigger']:>10} {r['invalidate']:>10} {r['last']:>10} "
              f"{r['to_trigger_%']:>7}% {r['bars']:>5}"
              f"{'  SWEPT' if r['swept'] else ''}")

    print("\n  Cross-check a few of these against the same chart on TradingView.")
    print("  If the marked LL candle is not the one you would have marked, the")
    print("  specification is wrong - fix that before trusting any backtest.")
    return 0


def cmd_inside_bar(args) -> int:
    from .backtest import metrics, report
    from .backtest.orchestrator import run_inside_bar

    overrides = list(args.overrides or [])
    if args.session:
        overrides.append(f"session.trading_windows={args.session}")
    cfg = apply_overrides(apply_preset(load_config(), args.preset), overrides)
    symbols = args.symbol or cfg.symbols(args.index)
    start = date.fromisoformat(args.start) if args.start else None
    end = date.fromisoformat(args.end) if args.end else None

    result = run_inside_bar(args.interval, args.htf, symbols=symbols, cfg=cfg,
                            start=start, end=end, direction=args.direction)
    trades = result.constrained
    overall = metrics.compute(trades)

    window = "no data"
    if result.first_bar and result.last_bar:
        window = f"{result.first_bar:%Y-%m-%d} .. {result.last_bar:%Y-%m-%d}"

    meta = {
        "setup": "inside-bar breakout",
        "box timeframe": args.htf,
        "execution timeframe": args.interval,
        "direction": result.direction,
        "cost profile": result.cost_profile,
        "preset": cfg.preset or "(none)",
        "universe": f"{result.symbols_run} symbols run, {result.symbols_skipped} skipped",
        "window": window,
        "inside bars found": f"{result.boxes:,}",
        "breakouts": result.signals,
        "trades (raw)": len(result.trades),
        "trades (portfolio)": len(trades),
        "config": cfg.fingerprint,
    }
    if cfg.overrides:
        meta["overrides"] = ", ".join(cfg.overrides)
    if result.skipped:
        meta["signals not taken"] = result.skipped

    breakdowns = {}
    if trades:
        breakdowns = {
            "by direction": [metrics.compute([t for t in trades if t.side == s], s)
                             for s in ("LONG", "SHORT")],
            "by exit": metrics.by_exit(trades),
            "by entry hour": metrics.by_hour(trades),
        }

    print(report.render(overall, breakdowns, meta))

    if trades and not args.no_csv and not args.dry_run:
        path = report.default_report_path(
            cfg.get("paths.reports", "reports"),
            f"insidebar-{args.interval}-{args.htf}", args.direction.lower())
        report.write_trades_csv(trades, path)
        print(f"  trades written to {path}")
    return 0


def cmd_rsi_ma(args) -> int:
    from .backtest import metrics, report
    from .backtest.orchestrator import run_rsi_ma
    from .engine.direction import BOTH

    overrides = list(args.overrides or [])
    if args.session:
        overrides.append(f"session.trading_windows={args.session}")
    cfg = apply_overrides(apply_preset(load_config(), args.preset), overrides)
    symbols = args.symbol or cfg.symbols(args.index)
    start = date.fromisoformat(args.start) if args.start else None
    end = date.fromisoformat(args.end) if args.end else None

    want = (args.direction or "long").upper()
    sides = list(BOTH) if want == "BOTH" else [want]

    periods = cfg.get("strategy.ma_stack.periods", (50, 100, 200))
    pullback_ma = cfg.get("rsi_ma.pullback_ma", 50)

    for side in sides:
        result = run_rsi_ma(args.interval, symbols=symbols, cfg=cfg,
                            start=start, end=end, direction=side)
        trades = result.constrained
        overall = metrics.compute(trades)

        window = "no data"
        if result.first_bar and result.last_bar:
            window = f"{result.first_bar:%Y-%m-%d} .. {result.last_bar:%Y-%m-%d}"

        meta = {
            "setup": "RSI pullback in a daily MA stack",
            "execution timeframe": args.interval,
            "daily MA stack": "/".join(str(p) for p in periods)
                              + (" (gate OFF - control group)"
                                 if not cfg.get("rsi_ma.require_ma_stack", True) else ""),
            "pullback to": f"{pullback_ma} DMA "
                           f"+/-{cfg.get('rsi_ma.pullback_tolerance_pct', 1.0)}%",
            "RSI": f"period {cfg.get('rsi_ma.rsi_period', 14)}, "
                   f"dip < {cfg.get('rsi_ma.rsi_dip_level', 40.0)}, "
                   f"trigger > {cfg.get('rsi_ma.rsi_trigger_level', 40.0)}, "
                   f"cap {cfg.get('rsi_ma.rsi_max_at_entry', 70.0)}",
            "stop mode": cfg.get("rsi_ma.stop_mode", "swing_low"),
            "direction": result.direction,
            "cost profile": result.cost_profile,
            "preset": cfg.preset or "(none)",
            "universe": f"{result.symbols_run} symbols run, "
                        f"{result.symbols_skipped} skipped",
            "window": window,
            "bars": f"{result.bars_seen:,}",
            "pullbacks found": f"{result.boxes:,}",
            "signals": result.signals,
            "trades (raw)": len(result.trades),
            "trades (portfolio)": len(trades),
            "config": cfg.fingerprint,
        }
        if cfg.overrides:
            meta["overrides"] = ", ".join(cfg.overrides)
        if result.skipped:
            meta["signals not taken"] = result.skipped

        breakdowns = {}
        if trades:
            breakdowns = {
                "by exit": metrics.by_exit(trades),
                "by entry hour": metrics.by_hour(trades),
                "best symbols": metrics.by_symbol(trades, top=8),
            }

        print(report.render(overall, breakdowns, meta))

        if trades and not args.no_csv and not args.dry_run:
            path = report.default_report_path(
                cfg.get("paths.reports", "reports"),
                f"rsima-{args.interval}", side.lower())
            report.write_trades_csv(trades, path)
            print(f"  trades written to {path}")

    return 0


def _pair_legs(longs, shorts):
    """Recombine the two legs into one trade per setup.

    Both legs rest at the same midpoint, so they fill on the same bar and
    (symbol, entry_ts) identifies a pair exactly. A leg without a partner is
    reported rather than dropped: it means one side was refused by a runner
    gate (risk too wide, price too low), leaving a naked position the strategy
    never intended, and pretending otherwise would flatter the result.
    """
    by_key: dict[tuple, dict] = {}
    for t in longs:
        by_key.setdefault((t.symbol, t.entry_ts), {})["long"] = t
    for t in shorts:
        by_key.setdefault((t.symbol, t.entry_ts), {})["short"] = t

    pairs, orphans = [], []
    for key, legs in by_key.items():
        if "long" in legs and "short" in legs:
            pairs.append((key, legs["long"], legs["short"]))
        else:
            orphans.append((key, legs))
    pairs.sort(key=lambda p: p[0][1])
    return pairs, orphans


def _bracket_report(pairs, orphans, cap) -> None:
    """The paired result. This, not the per-leg stats, is the strategy."""
    import statistics

    from .backtest.runner import ExitReason

    if not pairs:
        print("\n  NO COMPLETE PAIRS - nothing to measure.\n")
        return

    net_r = [lg.net_r + sh.net_r for _, lg, sh in pairs]
    net_inr = [lg.net_inr + sh.net_inr for _, lg, sh in pairs]
    costs = sum(lg.costs_inr + sh.costs_inr for _, lg, sh in pairs)
    gross = sum(lg.gross_inr + sh.gross_inr for _, lg, sh in pairs)

    wins = [r for r in net_r if r > 0]
    mean = statistics.mean(net_r)
    se = statistics.stdev(net_r) / len(net_r) ** 0.5 if len(net_r) > 1 else 0.0

    # How each pair resolved, by EXIT REASON rather than by sign.
    #
    # An earlier version of this counted "one leg profitable, the other not"
    # and reported it as a one-way break. That was wrong and badly flattering:
    # two legs squared off at the bell for +0.1 R and -0.1 R are not a break,
    # they are a non-event. Two thirds of pairs turn out to be exactly that,
    # so the distinction decides what this strategy is understood to be.
    def hit_target(t) -> bool:
        return t.exit_reason is not None and t.exit_reason in (
            ExitReason.TARGET, ExitReason.GAP_TARGET)

    def hit_stop(t) -> bool:
        return t.exit_reason is not None and t.exit_reason in (
            ExitReason.STOP, ExitReason.GAP_STOP)

    one_target = sum(1 for _, lg, sh in pairs
                     if hit_target(lg) != hit_target(sh))
    both_pos = sum(1 for _, lg, sh in pairs
                   if hit_target(lg) and hit_target(sh))
    both_stopped = sum(1 for _, lg, sh in pairs
                       if hit_stop(lg) and hit_stop(sh))
    no_target = sum(1 for _, lg, sh in pairs
                    if not hit_target(lg) and not hit_target(sh))

    # Pairs where a leg filled and resolved inside ONE bar. Those rest on the
    # intrabar touch ORDER, which a bar cannot show: if price reached the
    # target before returning to the midpoint, the fill never happened. On a
    # narrow universe this subset carries the entire result, so it is printed
    # rather than buried.
    same_bar = sum(1 for _, lg, sh in pairs
                   if lg.bars_held <= 1 or sh.bars_held <= 1)

    equity = 0.0
    peak = 0.0
    max_dd = 0.0
    for r in net_r:
        equity += r
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)

    print(f"\n  PAIRED RESULT  ({len(pairs)} brackets)")
    print("  " + "-" * 66)
    print(f"    net per bracket   {mean:+.3f} R   "
          f"(+/- {se:.3f} SE, t = {mean / se if se else 0:+.2f})")
    print(f"    win rate          {100 * len(wins) / len(pairs):.1f}%  "
          f"({len(wins)}W / {len(pairs) - len(wins)}L)")
    print(f"    net               Rs {sum(net_inr):,.0f}   "
          f"on capital Rs {cap:,.0f}")
    print(f"    costs             Rs {costs:,.0f}  "
          f"({100 * costs / abs(gross) if gross else 0:.1f}% of gross, TWO round trips)")
    print(f"    max drawdown      {max_dd:.1f} R")
    print()
    print(f"    ONE leg hit target  {one_target:>6}  "
          f"({100 * one_target / len(pairs):.1f}%)  the real one-way break")
    print(f"    NEITHER hit target  {no_target:>6}  "
          f"({100 * no_target / len(pairs):.1f}%)  squared off at the bell")
    print(f"    both legs stopped   {both_stopped:>6}  "
          f"({100 * both_stopped / len(pairs):.1f}%)  true whipsaw, the -2R case")
    print(f"    both hit target     {both_pos:>6}  "
          f"({100 * both_pos / len(pairs):.1f}%)  round trip through both")
    print()
    print(f"    filled AND resolved inside one bar: {same_bar} "
          f"({100 * same_bar / len(pairs):.1f}%)")
    print("      ^ these depend on intrabar touch order, which bars cannot")
    print("        show. Re-run excluding them before trusting the headline.")
    if orphans:
        print(f"\n    UNPAIRED legs     {len(orphans):>6}  one side refused by a "
              f"risk gate; a naked position, excluded above")
    print("  " + "-" * 66)
    print("    Breakeven needs ~67% one-way breaks: +1R when it breaks,")
    print("    -2R when both stops are hit. Costs are paid twice.")
    print()


def cmd_cpr(args) -> int:
    """End-of-day watchlist for tomorrow, from today's completed daily bar.

    Every condition is a DAILY one, so the scan runs on daily bars however the
    resulting names are traded. The levels printed are tomorrow's, derived
    from today's finished high/low/close, which is what makes them tradeable
    at tomorrow's open rather than hindsight.
    """
    from .bars import to_bars
    from .indicators.cpr import cpr_for_next_session, width_percentile
    from .sources.cache import BarCache

    cfg = apply_overrides(load_config(), args.overrides)
    symbols = args.symbol or cfg.symbols(args.index)
    cache = BarCache(cfg.get("paths.cache", "data/bars"))
    side = (args.side or "long").lower()
    any_side = side in ("any", "both", "either")
    want_long = side != "short"

    try:
        periods = sorted({int(p) for p in args.smas.split(",") if p.strip()})
    except ValueError:
        print(f"  --smas expects numbers, got '{args.smas}'")
        return 2
    need = max(periods) + 1 if periods else 2
    as_of = date.fromisoformat(args.as_of) if args.as_of else None

    rows = []
    funnel = {"scanned": 0, "narrow": 0, "side_of_cpr": 0, "smas": 0}
    for symbol in symbols:
        try:
            bars = to_bars(cache.read(symbol, "1d"))
        except Exception:
            continue
        if as_of is not None:
            # Clip to the as-of date so every SMA, percentile and level is
            # computed from bars that had closed by then. Without the clip a
            # backdated run would quietly use today's data to score a past
            # day, which is the whole mistake this project guards against.
            #
            # The LAST session on or before the date, not an exact match: ask
            # for a market holiday and the levels you want still come from the
            # previous trading day, which is what a CPR is. The session
            # actually used is printed, so the substitution is never silent.
            bars = [b for b in bars if b.session <= as_of]
            if not bars:
                continue
        if len(bars) < max(need, 21):
            continue
        funnel["scanned"] += 1

        last = bars[-1]
        cpr = cpr_for_next_session(last)
        pctile = width_percentile(bars, 20)

        if not args.no_narrow:
            if args.max_pctile is not None:
                if pctile is None or pctile > args.max_pctile:
                    continue
            elif cpr.width_pct > args.max_width:
                continue
        funnel["narrow"] += 1

        # "Closed above the CPR" is identical to "closed above the midpoint of
        # the day's range" — see indicators/cpr.py. Mirrored for a short.
        if not any_side:
            if want_long and not cpr.close_above:
                continue
            if not want_long and not cpr.close_below:
                continue
        funnel["side_of_cpr"] += 1

        closes = [b.close for b in bars]
        smas = {p: sum(closes[-p:]) / p for p in periods}
        if not any_side:
            if want_long and not all(last.close > v for v in smas.values()):
                continue
            if not want_long and not all(last.close < v for v in smas.values()):
                continue
        funnel["smas"] += 1

        rows.append({
            "symbol": symbol, "close": last.close, "date": last.session,
            "width_pct": cpr.width_pct, "pctile": pctile,
            "tc": cpr.tc, "bc": cpr.bc, "pivot": cpr.pivot,
            "r1": cpr.r1, "s1": cpr.s1,
            "above_sma": min((last.close / v - 1.0) * 100.0
                             for v in smas.values()),
        })

    rows.sort(key=lambda r: r["width_pct"])
    asof = rows[0]["date"] if rows else None

    # Which session do these levels actually govern? Taken from the data
    # rather than "the next calendar day", so holidays and weekends are
    # handled by the exchange calendar the bars already encode.
    applies_to = None
    if asof is not None:
        from .bars import to_bars as _tb
        try:
            probe = _tb(cache.read(rows[0]["symbol"], "1d"))
            later = [b.session for b in probe if b.session > asof]
            applies_to = later[0] if later else None
        except Exception:
            applies_to = None

    print("-" * 94)
    print(f"{BANNER}\n  CPR watchlist for the NEXT session | "
          f"{funnel['scanned']} symbols with enough history")
    if asof:
        note = ""
        if as_of is not None and asof != as_of:
            note = f"  (asked for {as_of}; that was not a trading session)"
        print(f"  levels derived from the daily bar of {asof}{note}")
        if applies_to:
            print(f"  they are in force for the session of {applies_to}")
        else:
            print("  they are in force for the NEXT session after that bar")
    narrow_desc = ("(off)" if args.no_narrow else
                   f"<= {args.max_pctile}th pctile of its own last 20 days"
                   if args.max_pctile is not None else
                   f"width <= {args.max_width}% of close")
    side_desc = "ANY (CPR-side and SMA tests skipped)" if any_side else (
        "LONG" if want_long else "SHORT")
    print(f"  narrow CPR {narrow_desc} | side {side_desc} "
          f"| SMAs {','.join(str(p) for p in periods) or '(none)'}")
    print("-" * 94)
    print(f"  {'scanned':<26}{funnel['scanned']:>6}")
    print(f"  {'narrow CPR':<26}{funnel['narrow']:>6}")
    print(f"  {'+ closed ' + ('above' if want_long else 'below') + ' CPR':<26}"
          f"{funnel['side_of_cpr']:>6}")
    print(f"  {'+ ' + ('above' if want_long else 'below') + ' every SMA':<26}"
          f"{funnel['smas']:>6}   <- the watchlist")

    if not rows:
        print("\n  Nothing passed. Loosen --max-width, or try --max-pctile 25 "
              "for a per-stock measure.\n")
        return 0

    print(f"\n  WATCHLIST ({len(rows)}), narrowest CPR first:")
    print(f"    {'symbol':<13}{'close':>10}{'CPRwidth':>10}{'pct20d':>8}"
          f"{'BC':>10}{'TC':>10}{'pivot':>10}{'R1':>10}{'S1':>10}{'vs SMA':>8}")
    print("    " + "-" * 89)
    for r in rows[:args.limit]:
        pc = f"{r['pctile']:.0f}%" if r["pctile"] is not None else "-"
        print(f"    {r['symbol']:<13}{r['close']:>10.2f}{r['width_pct']:>9.3f}%"
              f"{pc:>8}{r['bc']:>10.2f}{r['tc']:>10.2f}{r['pivot']:>10.2f}"
              f"{r['r1']:>10.2f}{r['s1']:>10.2f}{r['above_sma']:>7.1f}%")
    if len(rows) > args.limit:
        print(f"    ... {len(rows) - args.limit} more (raise --limit)")

    print("\n  BC/TC are tomorrow's central range; R1/S1 are the first targets.")
    print("  NOTE: a narrow CPR does NOT predict a trending day. Measured over")
    print("  47,892 stock-days, next-day 'trendiness' is flat across every")
    print("  width quintile and the next-day move is SMALLER after a narrow")
    print("  CPR. It selects calm stocks, not about-to-move ones.")

    if args.csv and not args.dry_run:
        import csv as _csv

        from .backtest.report import default_report_path
        path = default_report_path(cfg.get("paths.reports", "reports"),
                                   "cpr-watchlist", "long" if want_long else "short")
        with open(path, "w", newline="", encoding="utf-8") as fh:
            w = _csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
        print(f"\n  written to {path}")
    print()
    return 0


def cmd_bracket(args) -> int:
    from .backtest import metrics
    from .backtest.orchestrator import run_bracket

    cfg = apply_overrides(apply_preset(load_config(), args.preset), args.overrides)
    symbols = args.symbol or cfg.symbols(args.index)
    start = date.fromisoformat(args.start) if args.start else None
    end = date.fromisoformat(args.end) if args.end else None
    cap = float(cfg.get("sizing.capital_inr", 1_000_000.0))

    if args.sweep:
        return _bracket_sweep(args, cfg, symbols, start, end, cap)

    legs = {}
    for side in ("LONG", "SHORT"):
        legs[side] = run_bracket(args.interval, symbols=symbols, cfg=cfg,
                                 start=start, end=end, direction=side)

    L, S = legs["LONG"], legs["SHORT"]
    print("-" * 78)
    print(f"{BANNER}\n  midpoint bracket | {args.interval} | "
          f"{L.symbols_run} symbols | preset {cfg.preset or '(none)'}")
    window = (f"{L.first_bar:%Y-%m-%d} .. {L.last_bar:%Y-%m-%d}"
              if L.first_bar else "no data")
    print(f"  window {window} | bars {L.bars_seen:,} | "
          f"big candles {L.boxes:,} | config {cfg.fingerprint}")
    print(f"  big = range >= {cfg.get('bracket.min_range_atr')}x ATR and "
          f"volume >= {cfg.get('bracket.min_volume_mult')}x average")
    if cfg.overrides:
        print(f"  overrides: {', '.join(cfg.overrides)}")
    print("-" * 78)

    for side in ("LONG", "SHORT"):
        m = metrics.compute(legs[side].constrained)
        print(f"  {side:<6} leg   n={m.trades:<5} win={m.win_rate:>5.1f}%  "
              f"exp={m.expectancy_r:+.3f} R  PF={m.profit_factor:.2f}")
        if legs[side].skipped:
            print(f"               refused: {legs[side].skipped}")

    pairs, orphans = _pair_legs(L.constrained, S.constrained)
    _bracket_report(pairs, orphans, cap)
    return 0


def _bracket_sweep(args, cfg, symbols, start, end, cap) -> int:
    """Vary how big "big" has to be, and how heavy the volume."""
    import statistics

    from .backtest.orchestrator import run_bracket

    print(f"\n  {'range':>7}{'vol':>6}{'brackets':>10}{'net R':>9}{'t':>7}"
          f"{'win%':>7}{'oneway%':>9}{'both lost%':>11}{'cost%':>8}")
    print("  " + "-" * 74)
    for atr_mult in (1.5, 2.0, 2.5, 3.0):
        for vol_mult in (2.0, 3.0):
            c = apply_overrides(cfg, [
                f"bracket.min_range_atr={atr_mult}",
                f"bracket.min_volume_mult={vol_mult}",
            ])
            L = run_bracket(args.interval, symbols=symbols, cfg=c,
                            start=start, end=end, direction="LONG")
            S = run_bracket(args.interval, symbols=symbols, cfg=c,
                            start=start, end=end, direction="SHORT")
            pairs, _ = _pair_legs(L.constrained, S.constrained)
            if len(pairs) < 2:
                print(f"  {atr_mult:>7.1f}{vol_mult:>6.1f}{len(pairs):>10}")
                continue
            net_r = [lg.net_r + sh.net_r for _, lg, sh in pairs]
            mean = statistics.mean(net_r)
            se = statistics.stdev(net_r) / len(net_r) ** 0.5
            wins = sum(1 for r in net_r if r > 0)
            oneway = sum(1 for _, lg, sh in pairs
                         if (lg.net_r > 0) != (sh.net_r > 0))
            lost = sum(1 for _, lg, sh in pairs
                       if lg.net_r < 0 and sh.net_r < 0)
            cost = sum(lg.costs_inr + sh.costs_inr for _, lg, sh in pairs)
            gross = sum(lg.gross_inr + sh.gross_inr for _, lg, sh in pairs)
            print(f"  {atr_mult:>7.1f}{vol_mult:>6.1f}{len(pairs):>10}"
                  f"{mean:>+9.3f}{mean / se if se else 0:>+7.2f}"
                  f"{100 * wins / len(pairs):>7.1f}"
                  f"{100 * oneway / len(pairs):>9.1f}"
                  f"{100 * lost / len(pairs):>11.1f}"
                  f"{100 * cost / abs(gross) if gross else 0:>8.1f}")
    print("  " + "-" * 74)
    print("  Breakeven needs ~67% one-way breaks. Costs are paid twice.\n")
    return 0


def cmd_volume_breakout(args) -> int:
    from .backtest import metrics, report
    from .backtest.orchestrator import run_volume_breakout
    from .engine.direction import BOTH

    cfg = apply_overrides(apply_preset(load_config(), args.preset), args.overrides)
    symbols = args.symbol or cfg.symbols(args.index)
    start = date.fromisoformat(args.start) if args.start else None
    end = date.fromisoformat(args.end) if args.end else None
    want = (args.direction or "long").upper()
    sides = list(BOTH) if want == "BOTH" else [want]

    if args.sweep:
        return _volbreak_sweep(args, cfg, symbols, start, end, sides)

    for side in sides:
        result = run_volume_breakout(args.interval, symbols=symbols, cfg=cfg,
                                     start=start, end=end, direction=side)
        trades = result.constrained
        overall = metrics.compute(trades)
        window = "no data"
        if result.first_bar and result.last_bar:
            window = f"{result.first_bar:%Y-%m-%d} .. {result.last_bar:%Y-%m-%d}"

        ref = str(cfg.get("volume_breakout.reference", "bar_max"))
        ref = {"max": "bar_max", "mean": "bar_mean"}.get(ref, ref)
        look = cfg.get("volume_breakout.lookback", 20)
        days = cfg.get("volume_breakout.lookback_days", 20)
        stat = {"max": "the busiest", "mean": "the average",
                "sum": "the COMBINED"}[ref.split("_")[1]]
        unit = (f"{stat} of the last {days} trading DAYS" if ref.startswith("day_")
                else f"{stat} of the last {look} bars")
        ratio = float(cfg.get("volume_breakout.min_ratio", 1.0))
        before = cfg.get("volume_breakout.entry_before")

        meta = {
            "setup": "volume breakout",
            "execution timeframe": args.interval,
            "volume rule": f"candle volume > {unit}"
                           + (f" x {ratio}" if abs(ratio - 1.0) > 1e-9 else ""),
            "time filter": f"candles opening before {before}" if before
                           else "(none - any time of day)",
            "entry / stop": "next bar open / signal candle's low",
            "target": f"{cfg.get('risk.target_r', 2.0)} R",
            "direction": result.direction,
            "cost profile": result.cost_profile,
            "preset": cfg.preset or "(none)",
            "universe": f"{result.symbols_run} symbols run, "
                        f"{result.symbols_skipped} skipped",
            "window": window,
            "bars": f"{result.bars_seen:,}",
            "candles of right colour": f"{result.boxes:,}",
            "signals": result.signals,
            "trades (raw)": len(result.trades),
            "trades (portfolio)": len(trades),
            "config": cfg.fingerprint,
        }
        if cfg.overrides:
            meta["overrides"] = ", ".join(cfg.overrides)
        if result.skipped:
            meta["signals not taken"] = result.skipped

        breakdowns = {}
        if trades:
            breakdowns = {"by exit": metrics.by_exit(trades),
                          "by entry hour": metrics.by_hour(trades),
                          "best symbols": metrics.by_symbol(trades, top=6)}
        print(report.render(overall, breakdowns, meta))

        if trades and not args.no_csv and not args.dry_run:
            path = report.default_report_path(
                cfg.get("paths.reports", "reports"),
                f"volbreak-{args.interval}", side.lower())
            report.write_trades_csv(trades, path)
            print(f"  trades written to {path}")
    return 0


def _volbreak_sweep(args, cfg, symbols, start, end, sides) -> int:
    """Vary the volume reference and the target, both directions."""
    from .backtest import metrics
    from .backtest.orchestrator import run_volume_breakout

    days = int(cfg.get("volume_breakout.lookback_days", 20))
    refs = ("day_sum", "day_max", "day_mean", "bar_max")

    print(f"\n  {'reference':<10}{'targ':>6}{'side':>7}{'trades':>8}"
          f"{'win%':>7}{'exp R':>8}{'t':>7}{'PF':>6}{'cost%':>7}{'verdict':>16}")
    print("  " + "-" * 82)
    for ref in refs:
        for targ in (1.0, 2.0):
            for side in sides:
                c = apply_overrides(cfg, [
                    f"volume_breakout.reference={ref}",
                    f"risk.target_r={targ}",
                ])
                r = run_volume_breakout(args.interval, symbols=symbols,
                                        cfg=c, start=start, end=end,
                                        direction=side)
                m = metrics.compute(r.constrained)
                label = ref if ref.startswith("bar_") else f"{ref}{days}"
                if m.trades == 0:
                    print(f"  {label:<10}{targ:>6.1f}{side[:5]:>7}{0:>8}"
                          f"{'-':>7}{'-':>8}{'-':>7}{'-':>6}{'-':>7}"
                          f"{'NO SIGNALS':>16}")
                    continue
                print(f"  {label:<10}{targ:>6.1f}{side[:5]:>7}{m.trades:>8}"
                      f"{m.win_rate:>7.1f}{m.expectancy_r:>+8.3f}"
                      f"{m.t_stat:>+7.2f}{m.profit_factor:>6.2f}"
                      f"{m.cost_share_of_gross:>7.1f}{metrics.verdict(m):>16}")
    print("  " + "-" * 82)
    print("  Cells share candidates and overlap heavily; the best of these is")
    print("  not a finding until it survives an out-of-sample split.\n")
    return 0


def cmd_expansion(args) -> int:
    from .backtest import metrics, report
    from .backtest.orchestrator import run_expansion
    from .engine.direction import BOTH

    cfg = apply_overrides(apply_preset(load_config(), args.preset), args.overrides)
    symbols = args.symbol or cfg.symbols(args.index)
    start = date.fromisoformat(args.start) if args.start else None
    end = date.fromisoformat(args.end) if args.end else None
    want = (args.direction or "both").upper()
    sides = list(BOTH) if want == "BOTH" else [want]

    if args.sweep:
        return _expansion_sweep(args, cfg, symbols, start, end, sides)

    for side in sides:
        result = run_expansion(args.interval, symbols=symbols, cfg=cfg,
                               start=start, end=end, direction=side)
        trades = result.constrained
        overall = metrics.compute(trades)
        window = "no data"
        if result.first_bar and result.last_bar:
            window = f"{result.first_bar:%Y-%m-%d} .. {result.last_bar:%Y-%m-%d}"

        meta = {
            "setup": "two expanding marubozu",
            "execution timeframe": args.interval,
            "marubozu floor": cfg.get("expansion.min_body_ratio", 0.85),
            "expansion": f">= {cfg.get('expansion.min_expansion', 2.0)}x "
                         f"the first body",
            "volume floor": f"{cfg.get('expansion.min_volume_ratio', 0.2)} "
                            f"x rolling median",
            "entry / stop": "2nd close (filled next open) / 1st close",
            "direction": result.direction,
            "cost profile": result.cost_profile,
            "preset": cfg.preset or "(none)",
            "universe": f"{result.symbols_run} symbols run, "
                        f"{result.symbols_skipped} skipped",
            "window": window,
            "bars": f"{result.bars_seen:,}",
            "marubozu pairs seen": f"{result.boxes:,}",
            "signals": result.signals,
            "trades (raw)": len(result.trades),
            "trades (portfolio)": len(trades),
            "config": cfg.fingerprint,
        }
        if cfg.overrides:
            meta["overrides"] = ", ".join(cfg.overrides)
        if result.skipped:
            meta["signals not taken"] = result.skipped

        breakdowns = {}
        if trades:
            breakdowns = {"by exit": metrics.by_exit(trades),
                          "best symbols": metrics.by_symbol(trades, top=6)}
        print(report.render(overall, breakdowns, meta))

        if trades and not args.no_csv and not args.dry_run:
            path = report.default_report_path(
                cfg.get("paths.reports", "reports"),
                f"expansion-{args.interval}", side.lower())
            report.write_trades_csv(trades, path)
            print(f"  trades written to {path}")
    return 0


def _expansion_sweep(args, cfg, symbols, start, end, sides) -> int:
    """Vary the two thresholds and show frequency against edge.

    The pattern's whole difficulty is that strictness and sample size trade
    off directly: the three-candle original was strict enough to have zero
    instances. A single cell cannot show that; the sweep makes the point that
    any apparently good cell here is one of many tried.
    """
    from .backtest import metrics
    from .backtest.orchestrator import run_expansion

    print(f"\n  {'mbr':>5}{'expand':>8}{'side':>7}{'trades':>8}{'win%':>7}"
          f"{'exp R':>8}{'t':>7}{'PF':>6}{'costs%':>8}")
    print("  " + "-" * 64)

    for mbr in (0.85, 0.80, 0.75, 0.70):
        for mult in (2.0, 1.5, 1.0):
            for side in sides:
                c = apply_overrides(cfg, [
                    f"expansion.min_body_ratio={mbr}",
                    f"expansion.min_expansion={mult}",
                ])
                r = run_expansion(args.interval, symbols=symbols, cfg=c,
                                  start=start, end=end, direction=side)
                m = metrics.compute(r.constrained)
                if m.trades == 0:
                    print(f"  {mbr:>5.2f}{mult:>8.1f}{side[:5]:>7}{0:>8}"
                          f"{'-':>7}{'-':>8}{'-':>7}{'-':>6}{'-':>8}")
                    continue
                print(f"  {mbr:>5.2f}{mult:>8.1f}{side[:5]:>7}{m.trades:>8}"
                      f"{m.win_rate:>7.1f}{m.expectancy_r:>+8.3f}"
                      f"{m.t_stat:>+7.2f}{m.profit_factor:>6.2f}"
                      f"{m.cost_share_of_gross:>8.1f}")
    print("  " + "-" * 64)
    print("  Cells are not independent: they share candidates and overlap")
    print("  heavily. Treat the best one as the best of ~24 tries, not as a")
    print("  finding, and check it out of sample before believing it.\n")
    return 0


def _portfolio_candidates(args, cfg):
    """Run the base strategy once and return (raw trades, index bars, sectors).

    The base run is the expensive part — a full daily pass over ~500 symbols —
    so the ablation reuses ONE candidate list across every configuration. That
    is not only faster, it is the only way the comparison is honest: each row
    differs solely by which controls were applied.
    """
    from .backtest.orchestrator import _load_symbol_bars, run_backtest
    from .sources.cache import BarCache

    symbols = args.symbol or cfg.symbols(args.index)
    start = date.fromisoformat(args.start) if args.start else None
    end = date.fromisoformat(args.end) if args.end else None

    result = run_backtest(args.interval, args.trend_filter, symbols=symbols,
                          cfg=cfg, start=start, end=end,
                          direction=(args.direction or "long").upper())

    cache = BarCache(cfg.get("paths.cache", "data/bars"))
    index_bars = _load_symbol_bars(cache, args.index_symbol, "1d", end=end)
    return result, index_bars, cfg.sectors()


def cmd_portfolio(args) -> int:
    from dataclasses import replace as dc_replace

    from .backtest import calendar_metrics, metrics
    from .backtest.portfolio import (
        PortfolioParams,
        RegimeGate,
        apply_risk_layer,
        solve_risk_for_drawdown,
    )

    cfg = apply_overrides(apply_preset(load_config(), args.preset), args.overrides)
    cap = float(cfg.get("sizing.capital_inr", 1_000_000.0))

    base_result, index_bars, sectors = _portfolio_candidates(args, cfg)
    raw = base_result.trades
    if not raw:
        print(f"{BANNER}\n  no candidate trades; nothing to run a risk layer over.")
        return 0

    gate = RegimeGate.from_bars(index_bars) if index_bars else None
    base = dc_replace(PortfolioParams.from_config(cfg), capital_inr=cap)

    print("-" * 78)
    print(f"{BANNER}\n  portfolio layer | {args.interval} {args.trend_filter} "
          f"{(args.direction or 'long').upper()} | {args.index}")
    print(f"  candidates {len(raw):,} raw signals over {base_result.symbols_run} "
          f"symbols | capital Rs {cap:,.0f} | config {cfg.fingerprint}")
    if gate is None:
        print(f"  WARNING: no daily bars for {args.index_symbol}; "
              f"the regime gate is unavailable. "
              f"Run: llr.py fetch --symbol '{args.index_symbol}' --interval 1d")
    if not sectors:
        print("  WARNING: no sector map; the sector cap is unavailable. "
              "Run: llr.py universe --refresh --index nifty500")
    print("-" * 78)

    if args.ablate:
        return _ablate(raw, base, gate, sectors, cap)

    layered = apply_risk_layer(raw, base, gate, sectors)
    trades = layered.accepted
    cal = calendar_metrics.compute(trades, cap)
    per_trade = metrics.compute(trades)

    extra = {
        "expectancy": f"{per_trade.expectancy_r:+.3f} R  "
                      f"(t = {per_trade.t_stat:+.2f}, PF {per_trade.profit_factor:.2f})",
        "win rate": f"{per_trade.win_rate:.1f}%",
        "costs": f"{per_trade.cost_share_of_gross:.1f}% of gross",
    }
    if layered.rejected:
        extra["rejected by layer"] = layered.rejected
    if layered.scaled_down:
        extra["taken at reduced size"] = layered.scaled_down
    if layered.cooldown_spells:
        extra["loss-limit halts"] = layered.cooldown_spells

    print(calendar_metrics.render(cal, extra))

    if args.monthly:
        print("  monthly returns (%):")
        print(calendar_metrics.render_monthly(trades, cap))
        print()

    if args.target_dd:
        risk, _ = solve_risk_for_drawdown(
            trades, cap, args.target_dd,
            base_risk_pct=float(cfg.get("sizing.risk_per_trade_pct", 1.0)))
        scale = risk / float(cfg.get("sizing.risk_per_trade_pct", 1.0))
        print(f"  To have held max drawdown to {args.target_dd:.0f}%:")
        print(f"    risk per trade   {risk:.2f}%  "
              f"(from {cfg.get('sizing.risk_per_trade_pct', 1.0)}%)")
        print(f"    annual return    {cal.annual_return_pct * scale:+.1f}%  "
              f"(from {cal.annual_return_pct:+.1f}%)")
        print(f"    return/drawdown  {cal.return_dd_ratio:.2f}  (unchanged - "
              f"size cannot buy a better ratio)")
        print("    NOTE: fitted to the worst drawdown IN THIS SAMPLE. The next")
        print("          one is not obliged to be as kind. Discount it.")
        print()

    return 0


def _ablate(raw, base, gate, sectors, cap) -> int:
    """Measure each control alone against the base, then all together.

    Each row is base + ONE control, not a cumulative stack. A cumulative
    ablation cannot tell a control that helps from one that merely rides along
    behind an earlier row, and this project has already shipped one gate
    (RSI/MA's moving-average stack) that turned out to make results worse.
    """
    from dataclasses import replace as dc_replace

    from .backtest import calendar_metrics
    from .backtest.portfolio import PortfolioParams, apply_risk_layer

    # The baseline is defined HERE, not by settings.yaml. Otherwise enabling a
    # control in config would silently fold it into the "base" row and every
    # comparison below would be measured against the wrong thing.
    base = dc_replace(base, regime_gate=False, max_per_sector=0,
                      loss_limit_r=0.0, dd_scale=False)

    configs: list[tuple[str, PortfolioParams]] = [
        ("base (slots only)", base),
        ("+ index regime gate", dc_replace(base, regime_gate=True)),
        ("+ sector cap <=2", dc_replace(base, max_per_sector=2)),
        ("+ sector cap <=1", dc_replace(base, max_per_sector=1)),
        ("+ loss limit 4R/20d", dc_replace(base, loss_limit_r=4.0)),
        ("+ dd-scaled risk", dc_replace(base, dd_scale=True)),
        ("ALL controls", dc_replace(base, regime_gate=True, max_per_sector=2,
                                    loss_limit_r=4.0, dd_scale=True)),
    ]

    print(f"\n  {'configuration':<24}{'trades':>7}{'ann %':>8}{'maxDD %':>9}"
          f"{'ret/DD':>8}{'Sharpe':>8}{'under(d)':>9}")
    print("  " + "-" * 73)

    rows = []
    for label, params in configs:
        if params.regime_gate and gate is None:
            continue
        if params.max_per_sector and not sectors:
            continue
        res = apply_risk_layer(raw, params, gate, sectors)
        s = calendar_metrics.compute(res.accepted, cap)
        rows.append((label, s))
        print(f"  {label:<24}{s.trades:>7}{s.annual_return_pct:>+8.1f}"
              f"{s.max_dd_pct:>9.1f}{s.return_dd_ratio:>8.2f}"
              f"{s.sharpe:>8.2f}{s.max_dd_days:>9}")

    print("  " + "-" * 73)
    if rows:
        best = max(rows, key=lambda r: r[1].return_dd_ratio)
        base_ratio = rows[0][1].return_dd_ratio
        print(f"\n  best return/drawdown: {best[0]} at {best[1].return_dd_ratio:.2f}"
              f"  (base {base_ratio:.2f})")
        losers = [lbl for lbl, s in rows[1:-1]
                  if s.return_dd_ratio <= base_ratio]
        if losers:
            print(f"  earned nothing over base: {', '.join(losers)}")
        print("\n  A control that does not beat the base row does not belong in")
        print("  the strategy, however prudent it sounds.")
    print()
    return 0


def cmd_alert(args) -> int:
    from .notify.compose import compose, signal_keys
    from .notify.providers import build_notifier
    from .notify.sentlog import SentLog
    from .scan import scan

    cfg = apply_overrides(apply_preset(load_config(), args.preset), args.overrides)
    symbols = args.symbol or cfg.symbols(args.index)

    try:
        notifier = build_notifier(args.via)
    except ValueError as exc:
        print(exc)
        return 2

    res = scan(args.interval, args.trend_filter, symbols=symbols, cfg=cfg)
    message = compose(res)
    keys = signal_keys(res)

    if not message:
        print(f"{BANNER}\n  nothing triggered and nothing close. No alert.")
        return 0

    sent_log = SentLog(cfg.get("alerts.sent_log", "data/sent_alerts.json"))
    new_keys = keys if args.force else sent_log.unsent(keys)
    if not new_keys:
        print(f"{BANNER}\n  {len(keys)} setups, all previously alerted. "
              f"Nothing new (use --force to resend).")
        return 0

    print(f"{BANNER}")
    print(f"  via {notifier.name}  |  {len(new_keys)} new of {len(keys)} setups")
    print("-" * 60)
    print(message)
    print("-" * 60)

    if not args.send:
        print("  DRY RUN - nothing transmitted. Add --send to deliver.")
        return 0

    ready, why = notifier.available()
    if not ready:
        print(f"  {notifier.name} is not configured: {why}")
        return 2

    result = notifier.send(message)
    print(f"  {'sent' if result.ok else 'FAILED'}: {result.detail}")
    if result.ok and not args.dry_run:
        sent_log.record(new_keys)
    return 0 if result.ok else 1


def cmd_paper(args) -> int:
    from .bars import to_bars
    from .paper.book import PaperBook
    from .paper.report import render
    from .paper.trader import PaperTrader
    from .sources.cache import BarCache

    cfg = apply_overrides(apply_preset(load_config(), args.preset), args.overrides)
    symbols = args.symbol or cfg.symbols(args.index)
    cache = BarCache(cfg.get("paths.cache", "data/bars"))
    book = PaperBook.load(cfg.get("paper.book", "data/paper_book.json"))

    report = None
    if not args.status:
        trader = PaperTrader(cfg=cfg, cache=cache, book=book,
                             direction=args.direction)
        report = trader.run(symbols, args.interval, args.trend_filter)

    last_closes = {}
    for pos in book.open_positions():
        df = cache.read(pos.symbol, args.interval)
        bars = to_bars(df) if len(df) else []
        if bars:
            last_closes[pos.symbol] = bars[-1].close

    print(render(book, report, last_closes))
    return 0


_COMMANDS = {
    "doctor": cmd_doctor,
    "paper": cmd_paper,
    "alert": cmd_alert,
    "inside-bar": cmd_inside_bar,
    "rsi-ma": cmd_rsi_ma,
    "portfolio": cmd_portfolio,
    "expansion": cmd_expansion,
    "volume-breakout": cmd_volume_breakout,
    "bracket": cmd_bracket,
    "cpr": cmd_cpr,
    "universe": cmd_universe,
    "fetch": cmd_fetch,
    "backtest": cmd_backtest,
    "scan": cmd_scan,
}


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    setup_logging(verbose=args.verbose, quiet=args.quiet)
    try:
        return _COMMANDS[args.command](args)
    except KeyboardInterrupt:
        print("\ninterrupted")
        return 130


if __name__ == "__main__":
    sys.exit(main())
