"""Engine 2 — per-stock deep dive.

Runs over every sheet in StockDeals/ with no code editing: the ticker is
inferred from the filename, overridable with --ticker.
"""

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import pandas as pd

from .config import Config, load_config
from .data_loader import buys, by_tier, load_deals, sells
from .entities import CONVICTION_TIERS, normalise_stock
from .insider import is_insider_sheet, load_insider, summarise as summarise_insider
from .ledger import Ledger
from .liquidity import assess as assess_liquidity
from .levels import compute_levels
from .logging_setup import get_logger
from .market_data import MarketData
from .narrative import structural_days, supply_profile
from .paths import ensure_dir, unique_path
from .reporting import DeepDiveReport, render_txt, write_report
from .sanity import run_checks
from .scoring import score_stock
from .tv_export import export_levels
from .watchlist_state import WatchlistState

log = get_logger("deepdive")

INPUT_GLOBS = ("*.csv", "*.xlsx", "*.xls")

_FILENAME_NOISE = re.compile(
    r"(bulk\s*and\s*block\s*deals?|bulk\s*deals?|block\s*deals?|"
    r"on\s+nse\s+and\s+bse|nse\s+and\s+bse|\bnse\b|\bbse\b|\bdeals?\b|"
    # per-stock insider/SAST exports
    r"disclosures?\s+under|insider\s+trades?|substantial\s+acquisition\s+of\s+shares"
    r"|and\s+takeovers?|\bsast\b|"
    r"\(\s*\d+\s*\)|\d{8}|trendlyne|_)",
    re.I,
)


@dataclass
class DeepDiveOutcome:
    stock: str
    source: str
    report: DeepDiveReport | None = None
    written: list[Path] = field(default_factory=list)
    archived: str | None = None
    error: str | None = None
    insider_rows: int = 0
    warnings: list[str] = field(default_factory=list)
    kind: str = "full"          # full | insider_only


def infer_ticker(path: Path) -> str:
    name = _FILENAME_NOISE.sub(" ", path.stem)
    name = re.sub(r"\s+", " ", name).strip(" -–—")
    return name.title() if name else path.stem


def sheet_kind(path: Path) -> str:
    """"deals" or "insider" — decided by columns, not by filename."""
    try:
        head = (pd.read_excel(path, nrows=0) if path.suffix.lower() in {".xlsx", ".xls"}
                else pd.read_csv(path, nrows=0))
    except Exception:
        return "deals"
    return "insider" if is_insider_sheet({str(c).strip().lower() for c in head.columns}) else "deals"


def group_by_stock(paths: list[Path], ticker: str | None = None) -> list[dict]:
    """Pair a stock's bulk-deal sheet with its insider sheet.

    Both describe the same company from different angles, so they belong in one
    report rather than two.
    """
    groups: dict[str, dict] = {}
    for path in sorted(paths):
        stock = ticker or infer_ticker(path)
        key = normalise_stock(stock) or stock.upper()
        entry = groups.setdefault(key, {"stock": stock, "deals": [], "insider": []})
        entry[sheet_kind(path)].append(path)
    return list(groups.values())


def discover_inputs(cfg: Config) -> list[Path]:
    src = ensure_dir(cfg.path("stock_deals"))
    found: list[Path] = []
    for pattern in INPUT_GLOBS:
        found.extend(p for p in src.glob(pattern) if not p.name.startswith("~$"))
    return sorted(found)


def _insider_for_stock(
    ledger: Ledger, stock: str, fresh: list[pd.DataFrame], since: str | None = None
) -> pd.DataFrame:
    """Insider rows for a stock: what is on the ledger plus what was just read.

    Analysis must not depend on a write having happened — under --dry-run
    nothing is persisted, and the freshly loaded sheet is all there is.
    """
    frames = [f for f in fresh if f is not None and not f.empty]
    stored = ledger.insider_history(stock=stock)
    if not stored.empty:
        frames.append(stored)
    if not frames:
        return pd.DataFrame()

    common = ["stock", "stock_key", "person", "category", "insider_tier", "is_promoter",
              "action", "mode", "signal", "date", "quantity", "price", "value",
              "post_holding", "traded_pct"]
    aligned = []
    for f in frames:
        cols = {c: (f[c] if c in f.columns else None) for c in common}
        aligned.append(pd.DataFrame(cols))
    out = pd.concat(aligned, ignore_index=True)
    out["date"] = pd.to_datetime(out["date"], errors="coerce")
    out["is_promoter"] = out["is_promoter"].fillna(False).astype(bool)
    out = out.drop_duplicates(subset=["stock_key", "person", "date", "signal", "quantity"])
    if since:
        out = out[out["date"] >= pd.Timestamp(since)]
    return out.reset_index(drop=True)


def _archive(path: Path, cfg: Config, outcome: DeepDiveOutcome) -> None:
    archive_dir = ensure_dir(cfg.path("stock_deals") / cfg.archive_subdir)
    target = unique_path(archive_dir / path.name)
    try:
        shutil.move(str(path), str(target))
        outcome.archived = target.name
    except OSError as exc:
        log.warning("Could not archive %s: %s", path.name, exc)


def _insider_only_report(
    stock: str, outcome: DeepDiveOutcome, cfg: Config, ledger: Ledger,
    market: MarketData, state: WatchlistState, offline: bool, dry_run: bool,
    fresh_insider: list[pd.DataFrame] | None = None,
) -> DeepDiveOutcome:
    """No bulk-deal sheet for this stock — report what the filings alone say."""
    outcome.kind = "insider_only"
    lookback = int(cfg.get("deepdive.lookback_days", 90))
    rows = _insider_for_stock(ledger, stock, fresh_insider or [])
    if rows.empty:
        outcome.error = "Insider sheet held no usable rows for this stock."
        return outcome

    latest = pd.Timestamp(rows["date"].max())
    window_start = latest - pd.Timedelta(days=lookback)
    scoped = rows[rows["date"] >= window_start]
    insider = summarise_insider(scoped, stock=stock, window_days=lookback)

    quote = market.quote(stock)
    symbol = quote.symbol if quote else market.resolve_symbol(stock)
    liquidity = assess_liquidity(quote, None, cfg)

    report = DeepDiveReport(
        stock=stock, symbol=symbol, source_file=outcome.source,
        config_hash=cfg.fingerprint, lookback_days=lookback,
        window_start=f"{window_start:%Y-%m-%d}", window_end=f"{latest:%Y-%m-%d}",
        load_stats={"raw_rows": len(rows), "clean_rows": len(scoped)},
        warnings=outcome.warnings + [
            "No bulk/block deal sheet for this stock — there are no institutional "
            "levels, only insider filings. Download the Bulk & Block Deals export "
            "into StockDeals/ for a full analysis."
        ],
        quote=quote.as_dict() if quote else None,
        liquidity=liquidity.as_dict(),
        insider=insider.as_dict(),
        levels={"status": "NO_DATA", "reasons": [
            "No bulk/block deal sheet supplied, so no institutional cost basis exists "
            "to build entry levels from."
        ]},
    )
    outcome.report = report

    if not dry_run:
        safe = re.sub(r"[^A-Za-z0-9]+", "", stock) or "STOCK"
        out_dir = ensure_dir(cfg.path("results") / "stocks" / safe.upper())
        stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
        formats = list(cfg.get("reporting.formats", ["txt", "md", "html", "json"]))
        outcome.written += write_report(report, out_dir, formats, f"{stamp}_{safe}")
        outcome.written += write_report(report, out_dir, formats, "latest")
        state.record_signal(stock=stock, signal_date=report.window_end, value=0.0,
                            symbol=symbol, note=f"insider only / {insider.verdict}")
        state.save()
    return outcome


def analyse_file(
    path: Path | None,
    cfg: Config | None = None,
    ticker: str | None = None,
    insider_paths: list[Path] | None = None,
    offline: bool = False,
    dry_run: bool = False,
    ledger: Ledger | None = None,
    market: MarketData | None = None,
    state: WatchlistState | None = None,
) -> DeepDiveOutcome:
    cfg = cfg or load_config()
    insider_paths = insider_paths or []
    stock = ticker or infer_ticker(path if path else insider_paths[0])
    sources = [p.name for p in ([path] if path else []) + insider_paths]
    outcome = DeepDiveOutcome(stock=stock, source=", ".join(sources))

    ledger = ledger or Ledger(cfg)
    market = market or MarketData(cfg, enabled=not offline)
    state = state or WatchlistState(cfg)

    # Ingest the stock's insider/SAST sheet first so the analysis below can use it.
    fresh_insider: list[pd.DataFrame] = []
    for ipath in insider_paths:
        try:
            iload = load_insider(ipath, cfg=cfg, stock_name=stock)
            if not dry_run:
                ledger.upsert_insider(iload.df)
            fresh_insider.append(iload.df)
            outcome.insider_rows += len(iload.df)
            log.info("%s: %d insider disclosure(s) for %s", ipath.name, len(iload.df), stock)
        except Exception as exc:
            log.warning("Could not read insider sheet %s: %s", ipath.name, exc)
            outcome.warnings.append(f"{ipath.name}: {exc}")

    if path is None:
        return _insider_only_report(stock, outcome, cfg, ledger, market, state,
                                    offline, dry_run, fresh_insider)

    try:
        load = load_deals(path, cfg=cfg, stock_name=stock)
    except Exception as exc:
        outcome.error = str(exc)
        log.error("%s: %s", path.name, exc)
        return outcome

    df = load.df
    if df.empty:
        outcome.error = "No usable rows after cleaning."
        return outcome

    quote = market.quote(stock)
    symbol = quote.symbol if quote else market.resolve_symbol(stock)

    lookback = int(cfg.get("deepdive.lookback_days", 90))
    latest = pd.Timestamp(df["date"].max())
    window_start = latest - pd.Timedelta(days=lookback)
    scope = df[df["date"] >= window_start].copy()

    sanity = run_checks(
        load, cfg=cfg,
        market_cap=quote.market_cap if quote else None,
        lookback_df=scope,
    )

    # --- accumulators -------------------------------------------------------
    conv_buys = buys(by_tier(scope, CONVICTION_TIERS))
    min_family_value = float(cfg.get("deepdive.min_family_value_inr", 0))
    accumulators = []
    if not conv_buys.empty:
        g = conv_buys.groupby("family").agg(
            quantity=("quantity", "sum"),
            value=("value", "sum"),
            sessions=("date", "nunique"),
            vehicles=("client", "nunique"),
            dates=("date", lambda s: sorted({pd.Timestamp(d).strftime("%Y-%m-%d") for d in s})),
        )
        g["wavg"] = g["value"] / g["quantity"]
        g = g[g["value"] >= min_family_value]
        g = g.sort_values("value", ascending=False).head(int(cfg.get("deepdive.top_accumulators", 10)))
        accumulators = [
            {
                "family": idx, "quantity": float(r.quantity), "value": float(r.value),
                "wavg": float(r.wavg), "sessions": int(r.sessions), "vehicles": int(r.vehicles),
                "dates": list(r.dates),
                "first_buy": r.dates[0], "last_buy": r.dates[-1],
            }
            for idx, r in g.iterrows()
        ]

    # --- tier mix -----------------------------------------------------------
    all_buys = buys(scope)
    tier_mix = []
    if not all_buys.empty:
        total = float(all_buys["value"].sum()) or 1.0
        tg = all_buys.groupby("tier").agg(value=("value", "sum"), families=("family", lambda s: sorted(set(s))))
        tg = tg.sort_values("value", ascending=False)
        tier_mix = [
            {
                "tier": idx,
                "value": float(r.value),
                "pct": float(r.value / total * 100),
                "families": ", ".join(r.families[:4]) + (" …" if len(r.families) > 4 else ""),
            }
            for idx, r in tg.iterrows()
        ]

    # --- distributors -------------------------------------------------------
    distributors = []
    scope_sells = sells(scope)
    if not scope_sells.empty:
        sg = (
            scope_sells.groupby("family")
            .agg(quantity=("quantity", "sum"), value=("value", "sum"), tier=("tier", "first"))
            .sort_values("value", ascending=False).head(8)
        )
        distributors = [
            {"family": idx, "quantity": float(r.quantity), "value": float(r.value), "tier": r.tier}
            for idx, r in sg.iterrows()
        ]

    # --- insider / SAST corroboration ---------------------------------------
    insider_rows = _insider_for_stock(
        ledger, stock, fresh_insider, since=f"{window_start:%Y-%m-%d}")
    insider = summarise_insider(insider_rows, stock=stock, window_days=lookback)

    supply = supply_profile(scope, has_category_column=False, insider=insider)
    beds = structural_days(scope, cfg=cfg)
    # Deep-dive liquidity asks "can I trade this stock", so only the absolute
    # floors apply. The block-vs-turnover ratio belongs in the scanner, where
    # the question is whether one deal swamped the market.
    liquidity = assess_liquidity(quote, None, cfg)
    levels = compute_levels(scope, cfg=cfg, quote=quote, symbol=symbol,
                            supply=supply, liquidity=liquidity, insider=insider)

    # --- ledger --------------------------------------------------------------
    if not dry_run:
        ledger.upsert_deals(df, symbol=symbol)
    hist = ledger.history(stock=stock)
    ledger_context = {}
    if not hist.empty:
        buy_hist = hist[hist["action"] == "BUY"]
        recurring = (
            buy_hist[buy_hist["tier"].isin(CONVICTION_TIERS)]
            .groupby("family").agg(sessions=("deal_date", "nunique"), value=("value", "sum"))
            .sort_values("value", ascending=False)
        )
        ledger_context = {
            "total_deals": int(len(hist)),
            "first_seen": str(hist["deal_date"].min().date()),
            "last_seen": str(hist["deal_date"].max().date()),
            "recurring_buyers": [
                {"family": idx, "sessions": int(r.sessions), "value": float(r.value)}
                for idx, r in recurring.head(10).iterrows() if r.sessions >= 1
            ],
        }

    score = score_stock(
        scope, supply, cfg=cfg,
        market_cap=quote.market_cap if quote else None,
        adv_value=quote.adv_value if quote else None,
        ledger_history=hist[hist["deal_date"] < window_start] if not hist.empty else None,
    )

    report = DeepDiveReport(
        stock=stock,
        symbol=symbol,
        source_file=outcome.source,
        config_hash=cfg.fingerprint,
        lookback_days=lookback,
        window_start=f"{window_start:%Y-%m-%d}",
        window_end=f"{latest:%Y-%m-%d}",
        load_stats=load.stats.as_dict(),
        warnings=load.warnings,
        sanity=sanity.as_dicts(),
        quote=quote.as_dict() if quote else None,
        liquidity=liquidity.as_dict(),
        insider=insider.as_dict(),
        accumulators=accumulators,
        distributors=distributors,
        tier_mix=tier_mix,
        levels=levels.as_dict(),
        score=score.as_dict(),
        supply=supply.as_dict(),
        structural_days=[b.as_dict() for b in beds],
        ledger_context=ledger_context,
    )
    outcome.report = report

    if dry_run:
        return outcome

    safe = re.sub(r"[^A-Za-z0-9]+", "", stock) or "STOCK"
    out_dir = ensure_dir(cfg.path("results") / "stocks" / safe.upper())
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    formats = list(cfg.get("reporting.formats", ["txt", "md", "html", "json"]))

    outcome.written += write_report(report, out_dir, formats, f"{stamp}_{safe}")
    outcome.written += write_report(report, out_dir, formats, "latest")
    outcome.written += export_levels(report, cfg.path("results") / "tradingview")

    state.record_signal(
        stock=stock,
        signal_date=report.window_end,
        value=float(conv_buys["value"].sum()) if not conv_buys.empty else 0.0,
        symbol=symbol,
        note=f"deep dive {score.grade} / {levels.status}",
    )
    state.record_grade(stock, score.grade)
    state.save()

    archive_dir = ensure_dir(cfg.path("stock_deals") / cfg.archive_subdir)
    target = unique_path(archive_dir / path.name)
    try:
        shutil.move(str(path), str(target))
        outcome.archived = target.name
    except Exception as exc:
        log.warning("Could not archive %s: %s", path.name, exc)

    return outcome


def run(
    cfg: Config | None = None,
    files: list[Path] | None = None,
    ticker: str | None = None,
    offline: bool = False,
    dry_run: bool = False,
    print_report: bool = True,
) -> list[DeepDiveOutcome]:
    cfg = cfg or load_config()
    inputs = files if files is not None else discover_inputs(cfg)
    if not inputs:
        log.info("No files in %s — drop a stock deal history there first.", cfg.path("stock_deals"))
        return []

    ledger = Ledger(cfg)
    market = MarketData(cfg, enabled=not offline)
    state = WatchlistState(cfg)
    run_id = ledger.start_run("deepdive", [p.name for p in inputs])

    outcomes: list[DeepDiveOutcome] = []
    for group in group_by_stock(inputs, ticker if len(inputs) == 1 else None):
        deal_sheet = group["deals"][0] if group["deals"] else None
        extra_deals = group["deals"][1:]
        outcome = analyse_file(
            deal_sheet, cfg=cfg, ticker=group["stock"],
            insider_paths=group["insider"],
            offline=offline, dry_run=dry_run,
            ledger=ledger, market=market, state=state,
        )
        outcomes.append(outcome)
        for spare in extra_deals:
            log.warning("%s: a second deal sheet for %s was left unprocessed",
                        spare.name, group["stock"])
        if outcome.error:
            log.error("%s -> %s", outcome.source, outcome.error)
            continue
        if print_report and outcome.report:
            print(render_txt(outcome.report))
            print()
        for p in outcome.written:
            log.info("wrote %s", p)
        if not dry_run:
            for done_path in group["insider"]:
                _archive(done_path, cfg, outcome)
        if outcome.archived:
            log.info("archived source -> %s/%s", cfg.archive_subdir, outcome.archived)

    ledger.finish_run(run_id, {
        "files": [p.name for p in inputs],
        "ok": sum(1 for o in outcomes if not o.error),
        "failed": sum(1 for o in outcomes if o.error),
    })
    return outcomes
