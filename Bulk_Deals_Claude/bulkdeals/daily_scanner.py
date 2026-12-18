"""Engine 1 — daily EOD scan of the multi-stock bulk/block sheet.

Changes that matter versus the original scanner:
  * every file in DailyDeals/ is processed; no filename is hardcoded
  * rupee value is the primary size filter. `Traded %` alone was useless:
    88% of rows in a typical sheet clear 0.5% of equity because they are
    microcap operator trades, while genuine Tier-1 large-cap blocks sit far
    below it (the largest real institutional hit on 2026-09-09 was 0.4543%)
  * churn detection compares aggregated buys against aggregated sells per
    client+stock, instead of one buy row against the sum of all sells
  * the source file is archived only after every output is safely on disk
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import pandas as pd

from .config import Config, load_config
from .data_loader import LoadResult, UnsupportedSchemaError, load_deals
from .insider import is_insider_sheet, load_insider
from .ledger import Ledger
from .liquidity import assess as assess_liquidity
from .logging_setup import get_logger
from .market_data import MarketData
from .paths import ensure_dir, unique_path
from .reporting import cr, missing, qty, rs
from .version import CODE_VERSION
from .watchlist_state import WatchlistState

log = get_logger("scanner")

INPUT_GLOBS = ("*.xlsx", "*.xls", "*.csv")


@dataclass
class ScanResult:
    files: list[str] = field(default_factory=list)
    signals: pd.DataFrame = field(default_factory=pd.DataFrame)
    churn_dropped: int = 0
    below_threshold: int = 0
    total_rows: int = 0
    duplicates: int = 0
    warnings: list[str] = field(default_factory=list)
    report_paths: list[Path] = field(default_factory=list)
    archived: list[str] = field(default_factory=list)
    unsupported: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    cross_file_duplicates: int = 0
    illiquid: pd.DataFrame = field(default_factory=pd.DataFrame)
    insider_files: list[str] = field(default_factory=list)
    insider_rows: int = 0
    insider_new: int = 0
    insider_df: pd.DataFrame = field(default_factory=pd.DataFrame)
    insider_actions: pd.DataFrame = field(default_factory=pd.DataFrame)
    by_stock: pd.DataFrame = field(default_factory=pd.DataFrame)


def discover_inputs(cfg: Config) -> list[Path]:
    src = ensure_dir(cfg.path("daily_deals"))
    found: list[Path] = []
    for pattern in INPUT_GLOBS:
        found.extend(p for p in src.glob(pattern) if not p.name.startswith("~$"))
    return sorted(found)


def _drop_churn(df: pd.DataFrame, ratio: float) -> tuple[pd.DataFrame, int]:
    """Remove same-day round trips: client X bought and sold the same stock."""
    if df.empty:
        return df, 0
    agg = (
        df.groupby(["stock", "client", "date", "action"], dropna=False)["quantity"]
        .sum()
        .unstack("action")
        .reindex(columns=["BUY", "SELL"])
        .astype("float64")
        .fillna(0.0)
        .reset_index()
    )
    churned = agg[(agg["BUY"] > 0) & (agg["SELL"] >= ratio * agg["BUY"])]
    if churned.empty:
        return df, 0
    keys = set(zip(churned["stock"], churned["client"], churned["date"]))
    mask = pd.Series(
        [(s, c, d) in keys for s, c, d in zip(df["stock"], df["client"], df["date"])],
        index=df.index,
    )
    return df[~mask].copy(), int(mask.sum())


def _route_insider(
    path: Path, cfg: Config, result: ScanResult, dry_run: bool, ledger: Ledger
) -> bool:
    """Ingest an insider/SAST export into its own table. True if handled."""
    try:
        raw = pd.read_excel(path, nrows=0) if path.suffix.lower() in {".xlsx", ".xls"} \
            else pd.read_csv(path, nrows=0)
        headers = {str(c).strip().lower() for c in raw.columns}
    except Exception:
        return False
    if not is_insider_sheet(headers):
        return False

    try:
        load = load_insider(path, cfg=cfg)
    except Exception as exc:
        log.warning("Insider sheet %s could not be read: %s", path.name, exc)
        return False

    added = 0 if dry_run else ledger.upsert_insider(load.df)
    result.insider_files.append(path.name)
    result.insider_df = (
        load.df if result.insider_df.empty
        else pd.concat([result.insider_df, load.df], ignore_index=True)
    )
    result.insider_rows += len(load.df)
    result.insider_new += added
    result.warnings.extend(f"{path.name}: {w}" for w in load.warnings)
    log.info("%s: insider sheet, %d row(s), %d new", path.name, len(load.df), added)

    if not dry_run:
        archive_dir = ensure_dir(cfg.path("daily_deals") / cfg.archive_subdir)
        try:
            shutil.move(str(path), str(unique_path(archive_dir / path.name)))
            result.archived.append(path.name)
        except OSError as exc:
            log.warning("Could not archive %s: %s", path.name, exc)
    return True


def _summarise_by_stock(signals: pd.DataFrame, state: WatchlistState) -> pd.DataFrame:
    """One row per stock, ranked by total conviction capital.

    The signal table is one row per fund family per date, so a single stock can
    fill a dozen lines. That is the right level of detail for reading who bought,
    and the wrong level for deciding what to do next.
    """
    if signals.empty:
        return pd.DataFrame()

    grouped = (
        signals.groupby("stock", dropna=False)
        .agg(
            value=("value", "sum"),
            quantity=("quantity", "sum"),
            families=("family", "nunique"),
            sessions=("date", "nunique"),
            last_deal=("date", "max"),
            last_price=("last_price", "first"),
            whale=("whale", "any"),
            symbol=("symbol", "first"),
        )
        .reset_index()
        .sort_values("value", ascending=False)
    )
    grouped["avg_price"] = grouped["value"] / grouped["quantity"]
    grouped["vs_deal_pct"] = [
        ((lp / p - 1) * 100) if (not missing(lp) and p) else None
        for lp, p in zip(grouped["last_price"], grouped["avg_price"])
    ]

    # Has this name already been through a deep dive? The watchlist carries a
    # grade only once deepdive has run on it.
    done, notes = [], []
    for stock in grouped["stock"]:
        entry = state.entries.get(WatchlistState.key(str(stock)))
        done.append(bool(entry and entry.grade))
        if entry and entry.grade:
            label = f"grade {entry.grade}"
            if entry.status != "NEW":
                label += f" · {entry.status.lower()}"
            notes.append(label)
        else:
            notes.append("")
    grouped["analysed"] = done
    grouped["analysis_note"] = notes
    return grouped.reset_index(drop=True)


def _summarise_insider_actions(df: pd.DataFrame, cfg: Config, state: WatchlistState) -> pd.DataFrame:
    """Material open-market insider activity, one row per stock.

    Most disclosures are noise for a trader — a designated person buying 100
    shares worth Rs 14,186 tells you nothing. Only open-market trades above a
    rupee floor make the list.
    """
    if df.empty:
        return pd.DataFrame()

    min_value = float(cfg.get("insider.min_signal_value_inr", 2_500_000))
    live = df[df["signal"].isin(["OPEN_MARKET_BUY", "OPEN_MARKET_SELL"])].copy()
    if live.empty:
        return pd.DataFrame()
    live = live[live["value"] >= min_value]
    if live.empty:
        return pd.DataFrame()

    rows = []
    for (stock, signal), grp in live.groupby(["stock", "signal"], dropna=False):
        top = grp.sort_values("value", ascending=False).iloc[0]
        entry = state.entries.get(WatchlistState.key(str(stock)))
        rows.append({
            "stock": stock,
            "direction": "BUY" if signal == "OPEN_MARKET_BUY" else "SELL",
            "promoter": bool(grp["is_promoter"].any()),
            "people": int(grp["person"].nunique()),
            "who": str(top["person"]),
            "category": str(top["category"]),
            "quantity": float(grp["quantity"].sum()),
            "value": float(grp["value"].sum()),
            "last_date": pd.Timestamp(grp["date"].max()),
            "analysed": bool(entry and entry.grade),
        })
    out = pd.DataFrame(rows)
    # Promoter activity first, then by size.
    return out.sort_values(["promoter", "value"], ascending=[False, False]).reset_index(drop=True)



def _insider_date_label(result: ScanResult) -> str:
    if result.insider_df.empty:
        return datetime.now().strftime("%Y-%m-%d")
    dates = result.insider_df["date"].dropna()
    if dates.empty:
        return datetime.now().strftime("%Y-%m-%d")
    first, last = f"{dates.min():%Y-%m-%d}", f"{dates.max():%Y-%m-%d}"
    return last if first == last else f"{first} to {last}"


def _write_reports(result: ScanResult, cfg: Config, dry_run: bool, scan_date: str) -> None:
    import json

    out_dir = ensure_dir(cfg.path("results") / "daily")
    stem = scan_date.replace(" to ", "_to_").replace(" ", "_") + "_scan"
    text = render_scan(result, cfg, scan_date)
    if dry_run:
        return
    (out_dir / f"{stem}.md").write_text(text, encoding="utf-8")
    result.report_paths.append(out_dir / f"{stem}.md")

    signals = result.signals
    payload = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "code_version": CODE_VERSION,
        "config_hash": cfg.fingerprint,
        "scan_date": scan_date,
        "files": result.files,
        "rows": result.total_rows,
        "duplicates_collapsed": result.duplicates,
        "cross_file_duplicates": result.cross_file_duplicates,
        "churn_rows_dropped": result.churn_dropped,
        "below_value_threshold": result.below_threshold,
        "min_deal_value_inr": float(cfg.get("scanner.min_deal_value_inr", 0)),
        "by_stock": [] if result.by_stock.empty else result.by_stock.assign(
            last_deal=result.by_stock["last_deal"].astype(str)
        ).to_dict(orient="records"),
        "signals": [] if signals.empty else signals.assign(
            date=signals["date"].astype(str)
        ).to_dict(orient="records"),
        "insider_files": result.insider_files,
        "insider_actions": [] if result.insider_actions.empty else
            result.insider_actions.assign(
                last_date=result.insider_actions["last_date"].astype(str)
            ).to_dict(orient="records"),
        "illiquid": [] if result.illiquid.empty else result.illiquid.assign(
            date=result.illiquid["date"].astype(str)
        ).to_dict(orient="records"),
        "warnings": result.warnings,
    }
    (out_dir / f"{stem}.json").write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    result.report_paths.append(out_dir / f"{stem}.json")


def _archive_inputs(result: ScanResult, cfg: Config, loads, dry_run: bool) -> None:
    """Move processed sheets aside. Runs last, only after outputs are on disk."""
    if dry_run:
        return
    archive_dir = ensure_dir(cfg.path("daily_deals") / cfg.archive_subdir)
    for path, _ in loads:
        target = unique_path(archive_dir / path.name)
        try:
            shutil.move(str(path), str(target))
            result.archived.append(target.name)
        except OSError as exc:
            log.warning("Could not archive %s: %s", path.name, exc)
            result.warnings.append(f"Archive failed for {path.name}: {exc}")


def scan(
    cfg: Config | None = None,
    dry_run: bool = False,
    offline: bool = False,
    files: list[Path] | None = None,
) -> ScanResult:
    cfg = cfg or load_config()
    result = ScanResult()

    inputs = files if files is not None else discover_inputs(cfg)
    if not inputs:
        log.info("No files in %s — drop today's Trendlyne export there first.", cfg.path("daily_deals"))
        return result

    ledger = Ledger(cfg)
    state = WatchlistState(cfg)
    market = MarketData(cfg, enabled=not offline)
    run_id = ledger.start_run("scan", [p.name for p in inputs])

    alert_tiers = list(cfg.get("scanner.alert_tiers", ["CONVICTION"]))
    min_value = float(cfg.get("scanner.min_deal_value_inr", 250_000_000))
    whale_value = float(cfg.get("scanner.whale_value_inr", 1_000_000_000))
    whale_pct = float(cfg.get("scanner.whale_traded_pct", 0.5))
    whale_pct_min_value = float(cfg.get("scanner.whale_pct_min_value_inr", 500_000_000))
    churn_ratio = float(cfg.get("scanner.churn_ratio", 0.8))

    frames: list[pd.DataFrame] = []
    loads: list[tuple[Path, LoadResult]] = []

    for path in inputs:
        try:
            load = load_deals(path, cfg=cfg)
        except UnsupportedSchemaError as exc:
            # An insider/SAST sheet is not a bulk-deal sheet, but it is useful:
            # route it to its own pipeline rather than making the user manage a
            # second folder.
            routed = _route_insider(path, cfg, result, dry_run, ledger)
            if routed:
                continue
            note = f"{path.name}: SKIPPED — {exc}"
            log.warning(note)
            result.warnings.append(note)
            result.unsupported.append(path.name)
            if not dry_run:
                aside = ensure_dir(cfg.path("daily_deals") / "unsupported")
                try:
                    shutil.move(str(path), str(unique_path(aside / path.name)))
                except OSError as move_exc:
                    log.warning("Could not move %s aside: %s", path.name, move_exc)
            continue
        except Exception as exc:
            log.error("Could not read %s: %s", path.name, exc)
            result.warnings.append(f"{path.name}: FAILED — {exc}")
            result.failed.append(path.name)
            continue
        loads.append((path, load))
        result.files.append(path.name)
        result.total_rows += load.stats.raw_rows
        result.duplicates += load.stats.duplicate_rows
        result.warnings.extend(f"{path.name}: {w}" for w in load.warnings)
        if not load.df.empty:
            frames.append(load.df)
            if not dry_run:
                ledger.upsert_deals(load.df)

    result.insider_actions = _summarise_insider_actions(result.insider_df, cfg, state)

    if not frames:
        # Insider-only run: still worth a report, since those disclosures name
        # stocks to look at.
        if not result.insider_df.empty:
            _write_reports(result, cfg, dry_run, scan_date=_insider_date_label(result))
            _archive_inputs(result, cfg, loads, dry_run)
        ledger.finish_run(run_id, {"files": result.files, "signals": 0,
                                   "insider_rows": result.insider_rows})
        return result

    df = pd.concat(frames, ignore_index=True)

    # Dedupe ACROSS files as well as within them. Browsers name a re-download
    # "... (1).xlsx", so the same day's export can easily sit in the folder
    # twice; without this every value silently doubles.
    dedupe_keys = [k for k in cfg.get("loader.dedupe_keys", []) if k in df.columns]
    if dedupe_keys:
        cross = df.duplicated(subset=dedupe_keys, keep="first")
        if cross.any():
            overlap = sorted(set(df.loc[cross, "source_file"]))
            result.cross_file_duplicates = int(cross.sum())
            result.warnings.append(
                f"Removed {int(cross.sum())} row(s) already present in another file — "
                f"{', '.join(overlap)} duplicate an earlier export. "
                "Check for repeat downloads of the same day."
            )
            log.warning("Cross-file duplicates removed: %d (%s)", int(cross.sum()), ", ".join(overlap))
            df = df[~cross].copy()

    clean, churn_dropped = _drop_churn(df, churn_ratio)
    result.churn_dropped = churn_dropped

    candidates = clean[(clean["action"] == "BUY") & (clean["tier"].isin(alert_tiers))].copy()

    if candidates.empty:
        signals = pd.DataFrame()
    else:
        grouped = (
            candidates.groupby(["stock", "family", "date"], dropna=False)
            .agg(
                quantity=("quantity", "sum"),
                value=("value", "sum"),
                traded_pct=("traded_pct", "sum"),
                tier=("tier", "first"),
                symbol_hint=("symbol_hint", "first"),
                code=("code", "first"),
                vehicles=("client", "nunique"),
            )
            .reset_index()
        )
        grouped["price"] = grouped["value"] / grouped["quantity"]
        result.below_threshold = int((grouped["value"] < min_value).sum())
        signals = grouped[grouped["value"] >= min_value].copy()
        if not signals.empty:
            # A 0.5%-of-equity stake in a microcap is not a whale. The
            # percentage path only qualifies above a real rupee size.
            signals["whale"] = (
                (signals["value"] >= whale_value)
                | ((signals["traded_pct"].fillna(0) >= whale_pct)
                   & (signals["value"] >= whale_pct_min_value))
            )
            signals = signals.sort_values("value", ascending=False).reset_index(drop=True)

    # market enrichment for flagged names only
    if not signals.empty:
        quotes: dict[str, object] = {}
        for stock, code in signals[["stock", "code"]].drop_duplicates().itertuples(index=False):
            q = market.quote(str(stock), None if pd.isna(code) else str(code))
            if q:
                quotes[str(stock)] = q
        signals["symbol"] = [
            getattr(quotes.get(s), "symbol", None) or "" for s in signals["stock"]
        ]
        signals["last_price"] = [
            getattr(quotes.get(s), "last_price", None) for s in signals["stock"]
        ]
        signals["vs_deal_pct"] = [
            ((lp / p - 1) * 100) if (lp and p) else None
            for lp, p in zip(signals["last_price"], signals["price"])
        ]
        signals["pct_of_adv"] = [
            (v / getattr(quotes.get(s), "adv_value", None) * 100)
            if getattr(quotes.get(s), "adv_value", None) else None
            for s, v in zip(signals["stock"], signals["value"])
        ]

        # --- tradeability screen -------------------------------------------
        liq_verdict, liq_reason, liq_med_val, liq_med_vol = [], [], [], []
        for stock, value in zip(signals["stock"], signals["value"]):
            check = assess_liquidity(quotes.get(str(stock)), float(value), cfg)
            liq_verdict.append(check.verdict)
            liq_reason.append("; ".join(check.reasons))
            liq_med_val.append(check.adv_value_median)
            liq_med_vol.append(check.adv_shares_median)
        signals["liquidity"] = liq_verdict
        signals["liquidity_note"] = liq_reason
        signals["median_turnover_inr"] = liq_med_val
        signals["median_volume"] = liq_med_vol

        if cfg.get("liquidity.action", "filter") == "filter":
            failed_mask = signals["liquidity"] == "FAIL"
            if failed_mask.any():
                result.illiquid = signals[failed_mask].copy()
                signals = signals[~failed_mask].copy().reset_index(drop=True)
                log.info("Filtered %d signal(s) for insufficient liquidity", int(failed_mask.sum()))

    if not signals.empty:
        ledger.record_signals(run_id, signals)
        for _, row in signals.iterrows():
            state.record_signal(
                stock=str(row["stock"]),
                signal_date=f"{pd.Timestamp(row['date']):%Y-%m-%d}",
                value=float(row["value"]),
                symbol=str(row.get("symbol") or "") or None,
                note=f"{row['family']} bought {cr(row['value'])}",
            )
        if not dry_run:
            state.save()

    result.signals = signals
    result.by_stock = _summarise_by_stock(signals, state)

    # ---- reports -----------------------------------------------------------
    first = f"{pd.Timestamp(df['date'].min()):%Y-%m-%d}"
    last = f"{pd.Timestamp(df['date'].max()):%Y-%m-%d}"
    scan_date = last if first == last else f"{first} to {last}"
    _write_reports(result, cfg, dry_run, scan_date)
    _archive_inputs(result, cfg, loads, dry_run)

    ledger.finish_run(run_id, {
        "files": result.files,
        "rows": result.total_rows,
        "duplicates": result.duplicates,
        "signals": 0 if signals.empty else len(signals),
    })
    return result


def render_scan(result: ScanResult, cfg: Config, scan_date: str) -> str:
    min_value = float(cfg.get("scanner.min_deal_value_inr", 250_000_000))
    L: list[str] = []
    L.append(f"# Daily institutional scan — {scan_date}")
    L.append("")
    L.append(f"`generated {datetime.now():%Y-%m-%d %H:%M:%S}` · `engine v{CODE_VERSION}` · `config {cfg.fingerprint}`")
    L.append("")
    if result.files:
        if len(result.files) <= 3:
            L.append(f"**Files** {', '.join(result.files)}  ")
        else:
            L.append(f"**Files** {len(result.files)} sheets "
                     f"({result.files[0]} … {result.files[-1]})  ")
        L.append(f"**Rows** {result.total_rows} raw · {result.duplicates} duplicate exchange reports collapsed · "
                 + (f"{result.cross_file_duplicates} repeat-download rows removed · "
                    if result.cross_file_duplicates else "")
                 + f"{result.churn_dropped} churn rows dropped  ")
        L.append(f"**Filter** {', '.join(cfg.get('scanner.alert_tiers', []))} tier purchases ≥ {cr(min_value)} "
                 f"({result.below_threshold} group(s) fell below)")
        L.append("")
    if result.insider_files:
        L.append(f"**Insider/SAST** {', '.join(result.insider_files)} — {result.insider_rows} "
                 f"disclosure(s) read, {result.insider_new} new. Used by `deepdive` to verify "
                 "promoter activity.")
        L.append("")
    if result.unsupported or result.failed:
        L.append("> **Files not scanned**")
        for name in result.unsupported:
            L.append(f"> - `{name}` — wrong export type, moved to `DailyDeals/unsupported/`")
        for name in result.failed:
            L.append(f"> - `{name}` — could not be read; left in `DailyDeals/`")
        L.append("")

    if result.signals.empty:
        if result.files:
            L.append("## No qualifying institutional accumulation")
            L.append("")
            L.append("No conviction-tier buyer cleared the value threshold. "
                     "Lower `scanner.min_deal_value_inr` in settings.yaml to widen the net.")
        else:
            L.append("## No bulk/block deal sheet in this run")
            L.append("")
            L.append("Only insider/SAST data was supplied. For institutional accumulation "
                     "signals, download the **Bulk & Block Deals** export into `DailyDeals/`.")
        L.append("")
    else:
        todo = result.by_stock
        pending = todo[~todo["analysed"]] if not todo.empty else todo

        L.append(f"## ▶ Action list — {len(pending)} stock(s) to deep dive")
        L.append("")
        L.append("| # | stock | institutional buying | funds | days | avg deal price | price now | vs deal | status |")
        L.append("|---:|---|---:|---:|---:|---:|---:|---:|---|")
        for i, r in enumerate(todo.itertuples(index=False), start=1):
            now_px = "—" if missing(r.last_price) else rs(r.last_price)
            vs = "—" if missing(r.vs_deal_pct) else f"{r.vs_deal_pct:+.1f}%"
            if r.analysed:
                status = f"✅ analysed — {r.analysis_note}"
            else:
                status = "🚨 **run deepdive**" if r.whale else "**run deepdive**"
            L.append(
                f"| {i} | **{r.stock}** | {cr(r.value)} | {r.families} | {r.sessions} "
                f"| {rs(r.avg_price)} | {now_px} | {vs} | {status} |"
            )
        L.append("")

        if pending.empty:
            L.append("All flagged stocks have already been analysed. Nothing to download.")
            L.append("")
        else:
            L.append("### What to do")
            L.append("")
            L.append(f"Download the deal history for these {len(pending)} stock(s) from Trendlyne "
                     "into `StockDeals/`:")
            L.append("")
            for r in pending.itertuples(index=False):
                L.append(f"- {r.stock}")
            L.append("")
            L.append("Then run **one** command — it processes every file in the folder:")
            L.append("")
            L.append("```bash")
            L.append("python3 bulk.py deepdive")
            L.append("```")
            L.append("")

        whales = result.signals[result.signals["whale"]]
        if not whales.empty:
            L.append(f"<details><summary>🚨 Whale buyers ({len(whales)})</summary>")
            L.append("")
            for _, r in whales.iterrows():
                bits = [f"**{r['family']}** took {cr(r['value'])} of **{r['stock']}** @ {rs(r['price'])}"]
                if not missing(r.get("traded_pct")) and r["traded_pct"]:
                    bits.append(f"{r['traded_pct']:.2f}% of equity")
                if not missing(r.get("pct_of_adv")):
                    bits.append(f"{r['pct_of_adv']:.0f}% of 20d ADV")
                L.append("- " + " · ".join(bits))
            L.append("")
            L.append("</details>")
            L.append("")

        L.append(f"<details><summary>Every qualifying buyer ({len(result.signals)} rows)</summary>")
        L.append("")
        L.append("| stock | family | value | shares | deal price | now | vs deal | % equity | % ADV |")
        L.append("|---|---|---:|---:|---:|---:|---:|---:|---:|")
        for _, r in result.signals.iterrows():
            now_px = "—" if missing(r.get("last_price")) else rs(r["last_price"])
            vs_deal = "—" if missing(r.get("vs_deal_pct")) else f"{r['vs_deal_pct']:+.1f}%"
            equity = "—" if missing(r.get("traded_pct")) else f"{r['traded_pct']:.2f}%"
            adv = "—" if missing(r.get("pct_of_adv")) else f"{r['pct_of_adv']:.0f}%"
            L.append(
                f"| {r['stock']} | {r['family']} | {cr(r['value'])} | {qty(r['quantity'])} | "
                f"{rs(r['price'])} | {now_px} | {vs_deal} | {equity} | {adv} |"
            )
        L.append("")
        L.append("</details>")
        L.append("")

    acts = result.insider_actions
    if not acts.empty:
        pending = acts[~acts["analysed"]]
        L.append(f"## 👤 Insider activity — {len(acts)} stock signal(s)")
        L.append("")
        L.append("Open-market insider trades only. Allotments, gifts and intra-group "
                 "transfers are excluded because they commit no money at market price.")
        L.append("")
        L.append("| # | stock | direction | who | people | shares | value | date | status |")
        L.append("|---:|---|---|---|---:|---:|---:|---|---|")
        for i, r in enumerate(acts.itertuples(index=False), start=1):
            arrow = "🟢 BUY" if r.direction == "BUY" else "🔴 SELL"
            tag = "promoter" if r.promoter else r.category.lower()
            status = "✅ analysed" if r.analysed else "**run deepdive**"
            L.append(
                f"| {i} | **{r.stock}** | {arrow} | {r.who[:28]} ({tag}) | {r.people} "
                f"| {int(r.quantity):,} | {cr(r.value)} | {r.last_date:%Y-%m-%d} | {status} |"
            )
        L.append("")
        if not pending.empty:
            L.append("### What to do")
            L.append("")
            L.append(f"Download the deal history for these {len(pending)} stock(s) "
                     "into `StockDeals/`:")
            L.append("")
            for r in pending.itertuples(index=False):
                L.append(f"- {r.stock}")
            L.append("")
            L.append("```bash")
            L.append("python3 bulk.py deepdive")
            L.append("```")
            L.append("")
        L.append("_Promoters buying is the strongest corroboration of an institutional block; "
                 "promoters selling vetoes a long setup._")
        L.append("")
    elif result.insider_files:
        floor = cr(float(cfg.get("insider.min_signal_value_inr", 2_500_000)))
        L.append("## 👤 Insider activity — nothing material")
        L.append("")
        L.append(f"{result.insider_rows} disclosure(s) read, but none were open-market trades "
                 f"above {floor}. Allotments, gifts and intra-group transfers carry no signal.")
        L.append("")

    if not result.illiquid.empty:
        L.append(f"## 🚫 Filtered — too illiquid to trade ({len(result.illiquid)})")
        L.append("")
        L.append("Real institutional buying, but the stock does not trade enough for these "
                 "levels to be actionable. Figures are **median** daily activity; the block "
                 "itself inflates the mean.")
        L.append("")
        L.append("| stock | family | deal value | median turnover/day | median volume/day | why |")
        L.append("|---|---|---:|---:|---:|---|")
        for _, r in result.illiquid.iterrows():
            turn = "—" if missing(r.get("median_turnover_inr")) else cr(r["median_turnover_inr"])
            vol = "—" if missing(r.get("median_volume")) else f"{r['median_volume']:,.0f}"
            L.append(
                f"| {r['stock']} | {r['family']} | {cr(r['value'])} | {turn} | {vol} "
                f"| {r.get('liquidity_note', '')} |"
            )
        L.append("")
        L.append("_Relax `liquidity.min_median_adv_value_inr` in settings.yaml to include these._")
        L.append("")

    if result.warnings:
        L.append("## Notes")
        L.append("")
        for w in result.warnings:
            L.append(f"- {w}")
        L.append("")
    if result.archived:
        L.append(f"_Archived: {', '.join(result.archived)}_")
    return "\n".join(L)
