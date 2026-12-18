"""Bulk historical ingest of date-range bulk/block deal exports.

`scan` is a daily ritual: it raises signals, moves the watchlist on and archives
its input. None of that makes sense when loading eight years of history in one
go, and the signals it would raise are for stocks whose stories ended years ago.

This module does the other half — load, clean, dedupe, classify, store — and
nothing else. It is re-runnable: the ledger's `deal_key` primary key means
re-ingesting an overlapping export is a no-op rather than a double count, which
matters because date-range downloads routinely overlap at the boundaries.

The coverage report it prints is the point. A backtest can only be as good as
the history behind it, and a year with four trading days in it is a year the
simulator should not be trusted on.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from .config import Config, load_config
from .data_loader import UnsupportedSchemaError, load_deals
from .entities import CONVICTION_TIERS
from .insider import is_insider_sheet, load_insider
from .ledger import Ledger
from .logging_setup import get_logger
from .paths import ensure_dir
from .reporting import cr
from .version import CODE_VERSION

log = get_logger("backfill")

READABLE = {".csv", ".xlsx", ".xls"}


@dataclass
class FileOutcome:
    path: Path
    rows_raw: int = 0
    rows_clean: int = 0
    rows_new: int = 0
    kind: str = "deals"          # deals | insider
    error: str = ""


@dataclass
class BackfillResult:
    outcomes: list[FileOutcome] = field(default_factory=list)
    coverage: pd.DataFrame = field(default_factory=pd.DataFrame)
    totals: dict = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    @property
    def failures(self) -> list[FileOutcome]:
        return [o for o in self.outcomes if o.error]


def _discover(cfg: Config, files: list[Path] | None) -> list[Path]:
    if files:
        return [f if f.is_absolute() else cfg.path("backfill") / f.name for f in files]
    root = cfg.path("backfill")
    if not root.exists():
        return []
    return sorted(
        p for p in root.iterdir()
        if p.is_file() and p.suffix.lower() in READABLE and not p.name.startswith(("~$", "."))
    )


def _coverage(ledger: Ledger, cfg: Config) -> tuple[pd.DataFrame, dict]:
    """Per-year census of what the ledger can actually support.

    `events` is the count that matters — conviction-tier stock-days clearing the
    value floor, i.e. the population the simulator draws its trades from.
    """
    df = ledger.history()
    if df.empty:
        return pd.DataFrame(), {}

    min_value = float(cfg.get("simulate.min_signal_value_inr",
                              cfg.get("backtest.min_event_value_inr", 250_000_000)))
    df["year"] = df["deal_date"].dt.year

    conv = df[(df["tier"].isin(CONVICTION_TIERS)) & (df["action"] == "BUY")]
    events = (
        conv.groupby(["year", "stock_key", "deal_date"])["value"].sum().reset_index()
    )
    events = events[events["value"] >= min_value]

    rows = []
    for year, grp in df.groupby("year"):
        ev = events[events["year"] == year]
        rows.append({
            "year": int(year),
            "deals": int(len(grp)),
            "sessions": int(grp["deal_date"].nunique()),
            "stocks": int(grp["stock_key"].nunique()),
            "events": int(len(ev)),
            "event_stocks": int(ev["stock_key"].nunique()) if not ev.empty else 0,
            "value": float(grp["value"].sum()),
        })
    coverage = pd.DataFrame(rows).sort_values("year")

    totals = {
        "deals": int(len(df)),
        "stocks": int(df["stock_key"].nunique()),
        "sessions": int(df["deal_date"].nunique()),
        "events": int(len(events)),
        "event_stocks": int(events["stock_key"].nunique()) if not events.empty else 0,
        "earliest": str(df["deal_date"].min().date()),
        "latest": str(df["deal_date"].max().date()),
        "min_value": min_value,
    }
    return coverage, totals


def _ingest_one(path: Path, cfg: Config, ledger: Ledger, dry_run: bool) -> FileOutcome:
    outcome = FileOutcome(path=path)
    try:
        # The insider/SAST export is a different population with different
        # semantics; scan routes it separately and so does this.
        head = pd.read_excel(path, nrows=0) if path.suffix.lower() in {".xlsx", ".xls"} \
            else pd.read_csv(path, nrows=0)
        if is_insider_sheet({str(c).strip().lower() for c in head.columns}):
            ins = load_insider(path, cfg=cfg)
            outcome.kind = "insider"
            outcome.rows_raw = ins.raw_rows
            outcome.rows_clean = len(ins.df)
            if not dry_run:
                outcome.rows_new = ledger.upsert_insider(ins.df)
            return outcome

        load = load_deals(path, cfg=cfg)
        outcome.rows_raw = load.stats.raw_rows
        outcome.rows_clean = load.stats.clean_rows
        if not dry_run and not load.df.empty:
            # No symbol is passed: resolving several thousand names against
            # Yahoo during an ingest would take hours, and it is the simulator's
            # job anyway, where the answers get cached.
            outcome.rows_new = ledger.upsert_deals(load.df, symbol=None)
    except UnsupportedSchemaError as exc:
        outcome.error = str(exc)
    except Exception as exc:
        outcome.error = f"{type(exc).__name__}: {exc}"
        log.error("%s: %s", path.name, exc)
    return outcome


def run(
    cfg: Config | None = None,
    files: list[Path] | None = None,
    dry_run: bool = False,
) -> BackfillResult:
    cfg = cfg or load_config()
    result = BackfillResult()
    ensure_dir(cfg.path("backfill"))

    paths = _discover(cfg, files)
    if not paths:
        result.notes.append(
            f"No files in {cfg.path('backfill')}. Export bulk & block deals by date "
            "range from Trendlyne (a year per file is a good size) and drop them there."
        )
        result.coverage, result.totals = _coverage(Ledger(cfg), cfg)
        return result

    ledger = Ledger(cfg)
    run_id = None if dry_run else ledger.start_run("backfill", [p.name for p in paths])

    for path in paths:
        result.outcomes.append(_ingest_one(path, cfg, ledger, dry_run))

    result.coverage, result.totals = _coverage(ledger, cfg)

    if not dry_run and run_id:
        ledger.finish_run(run_id, {
            "files": len(paths),
            "new_rows": sum(o.rows_new for o in result.outcomes),
            "failures": len(result.failures),
        })
    return result


def render(result: BackfillResult, cfg: Config) -> str:
    L: list[str] = []
    L.append(f"Backfill · engine v{CODE_VERSION} · config {cfg.fingerprint}")
    L.append("=" * 78)

    if result.outcomes:
        L.append("")
        L.append(f"{'file':<46}{'kind':<9}{'raw':>7}{'clean':>8}{'new':>8}")
        L.append("-" * 78)
        for o in result.outcomes:
            if o.error:
                L.append(f"{o.path.name[:44]:<46}FAILED   {o.error[:60]}")
            else:
                L.append(f"{o.path.name[:44]:<46}{o.kind:<9}{o.rows_raw:>7}"
                         f"{o.rows_clean:>8}{o.rows_new:>8}")
        total_new = sum(o.rows_new for o in result.outcomes)
        total_clean = sum(o.rows_clean for o in result.outcomes)
        dupes = total_clean - total_new
        L.append("-" * 78)
        L.append(f"{'':<46}{'':<9}{'':>7}{total_clean:>8}{total_new:>8}")
        if dupes > 0:
            L.append(f"{dupes:,} row(s) were already in the ledger — expected where "
                     "date-range exports overlap.")

    t = result.totals
    if t:
        L.append("")
        L.append("Ledger coverage")
        L.append("-" * 78)
        L.append(f"{t['deals']:,} deals · {t['stocks']:,} stocks · {t['sessions']:,} sessions · "
                 f"{t['earliest']} -> {t['latest']}")
        L.append(f"{t['events']:,} conviction event(s) >= {cr(t['min_value'])} "
                 f"across {t['event_stocks']:,} stock(s) — this is the simulator's population.")

    if not result.coverage.empty:
        L.append("")
        L.append(f"{'year':<8}{'deals':>9}{'sessions':>10}{'stocks':>9}{'events':>9}{'ev.stocks':>11}")
        L.append("-" * 78)
        for _, r in result.coverage.iterrows():
            L.append(f"{int(r['year']):<8}{int(r['deals']):>9}{int(r['sessions']):>10}"
                     f"{int(r['stocks']):>9}{int(r['events']):>9}{int(r['event_stocks']):>11}")
        L.append("")
        L.append("A year with few sessions is a gap in the history, not a quiet market. "
                 "The simulator cannot see what was never ingested.")

    for n in result.notes:
        L.append("")
        L.append(n)
    return "\n".join(L)
