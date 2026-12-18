"""Forward-return event study, and the calibration it feeds back into levels.py.

Fixed 8% / 12% targets and a 3% stop were invented, not measured. This module
takes every conviction-tier purchase in the ledger, measures what the stock
actually did over the following 1/5/20/60 trading days (absolute and versus
NIFTY), and writes data/calibration.json. levels.py then sizes targets and
stops from that distribution instead of from a guess.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from .config import Config, load_config
from .ledger import Ledger
from .logging_setup import get_logger
from .market_data import MarketData
from .paths import ensure_dir, resolve
from .reporting import cr
from .version import CODE_VERSION

log = get_logger("backtest")


@dataclass
class EventStudy:
    events: pd.DataFrame = field(default_factory=pd.DataFrame)
    per_horizon: pd.DataFrame = field(default_factory=pd.DataFrame)
    calibration: dict = field(default_factory=dict)
    skipped: dict[str, int] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)


def _first_symbol(series) -> str | None:
    """First genuine exchange symbol in a group; NULLs read back as NaN floats."""
    for value in series:
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _forward_stats(
    prices: pd.DataFrame, event_date: pd.Timestamp, horizons: list[int]
) -> dict | None:
    idx = prices.index.searchsorted(event_date)
    if idx >= len(prices):
        return None
    base = float(prices["Close"].iloc[idx])
    if base <= 0:
        return None

    out: dict = {"base_close": base, "base_date": prices.index[idx]}
    max_h = max(horizons)
    forward = prices.iloc[idx: idx + max_h + 1]
    if len(forward) < 2:
        return None

    for h in horizons:
        if idx + h < len(prices):
            out[f"ret_{h}"] = (float(prices["Close"].iloc[idx + h]) / base - 1) * 100
        else:
            out[f"ret_{h}"] = np.nan

    window = prices.iloc[idx + 1: idx + max_h + 1]
    if not window.empty:
        out["mfe_pct"] = (float(window["High"].max()) / base - 1) * 100
        out["mae_pct"] = (float(window["Low"].min()) / base - 1) * 100
    else:
        out["mfe_pct"] = np.nan
        out["mae_pct"] = np.nan
    out["bars_available"] = int(len(prices) - idx - 1)
    return out


def run_event_study(
    cfg: Config | None = None,
    offline: bool = False,
    write_calibration: bool = True,
    stock: str | None = None,
) -> EventStudy:
    cfg = cfg or load_config()
    study = EventStudy()
    horizons = [int(h) for h in cfg.get("backtest.horizons", [1, 5, 20, 60])]
    tier = cfg.get("backtest.tier", "CONVICTION")
    min_value = float(cfg.get("backtest.min_event_value_inr", 250_000_000))
    min_events = int(cfg.get("backtest.min_events", 8))

    ledger = Ledger(cfg)
    market = MarketData(cfg, enabled=not offline)

    deals = ledger.history(stock=stock, tier=tier, action="BUY")
    if deals.empty:
        study.notes.append("Ledger holds no conviction purchases yet. Run scan/deepdive first.")
        return study

    grouped = (
        deals.groupby(["stock_key", "deal_date"])
        .agg(value=("value", "sum"), quantity=("quantity", "sum"),
             families=("family", "nunique"),
             symbol=("symbol", _first_symbol),
             stock=("stock", "first"))
        .reset_index()
    )
    grouped = grouped[grouped["value"] >= min_value].copy()
    study.skipped["below_value"] = int(
        len(deals.groupby(["stock_key", "deal_date"])) - len(grouped)
    )
    if grouped.empty:
        study.notes.append(
            f"No conviction event cleared {cr(min_value)}. Lower backtest.min_event_value_inr."
        )
        return study

    if offline or not cfg.get("market_data.enabled", True):
        study.notes.append("Offline: price history unavailable, event study skipped.")
        return study

    benchmark_sym = cfg.get("market_data.benchmark", "^NSEI")
    start = (grouped["deal_date"].min() - timedelta(days=15)).strftime("%Y-%m-%d")
    end = (grouped["deal_date"].max() + timedelta(days=int(max(horizons) * 1.9) + 15)).strftime("%Y-%m-%d")
    bench = market.history(benchmark_sym, start, end) if cfg.get("backtest.benchmark_adjust", True) else None

    rows: list[dict] = []
    no_symbol = 0
    no_prices = 0
    for _, ev in grouped.iterrows():
        sym = _first_symbol([ev["symbol"]]) or market.resolve_symbol(str(ev["stock_key"]))
        if not sym:
            no_symbol += 1
            continue
        prices = market.history(sym, start, end)
        if prices is None or prices.empty:
            no_prices += 1
            continue

        stats = _forward_stats(prices, pd.Timestamp(ev["deal_date"]), horizons)
        if stats is None:
            no_prices += 1
            continue

        row = {
            # the canonical key, so one company is never two rows
            "stock": ev["stock_key"], "symbol": sym,
            "date": pd.Timestamp(ev["deal_date"]).strftime("%Y-%m-%d"),
            "value": float(ev["value"]), "families": int(ev["families"]),
            **{k: v for k, v in stats.items() if k != "base_date"},
        }

        if bench is not None and not bench.empty:
            b = _forward_stats(bench, pd.Timestamp(ev["deal_date"]), horizons)
            if b:
                for h in horizons:
                    if not np.isnan(row.get(f"ret_{h}", np.nan)) and not np.isnan(b.get(f"ret_{h}", np.nan)):
                        row[f"alpha_{h}"] = row[f"ret_{h}"] - b[f"ret_{h}"]
        rows.append(row)

    study.skipped["no_symbol"] = no_symbol
    study.skipped["no_prices"] = no_prices

    if not rows:
        study.notes.append("No event could be matched to price history.")
        return study

    ev_df = pd.DataFrame(rows).sort_values("date")
    study.events = ev_df

    summary = []
    for h in horizons:
        col = f"ret_{h}"
        series = ev_df[col].dropna()
        if series.empty:
            continue
        alpha_col = f"alpha_{h}"
        alpha = ev_df[alpha_col].dropna() if alpha_col in ev_df.columns else pd.Series(dtype=float)
        summary.append({
            "horizon": h,
            "n": int(series.size),
            "mean_pct": float(series.mean()),
            "median_pct": float(series.median()),
            "hit_rate_pct": float((series > 0).mean() * 100),
            "p25_pct": float(series.quantile(0.25)),
            "p75_pct": float(series.quantile(0.75)),
            "median_alpha_pct": float(alpha.median()) if not alpha.empty else float("nan"),
            "alpha_hit_rate_pct": float((alpha > 0).mean() * 100) if not alpha.empty else float("nan"),
        })
    study.per_horizon = pd.DataFrame(summary)

    # --- calibration ---------------------------------------------------------
    n = int(len(ev_df))
    resolved = ev_df[ev_df["bars_available"] >= max(horizons)]
    study.calibration, cal_notes = _calibrate(resolved, cfg, min_events, max(horizons))
    study.notes.extend(cal_notes)

    if study.calibration and write_calibration:
        path = resolve(Path(cfg.get("paths.data", "data")) / "calibration.json")
        ensure_dir(path.parent)
        path.write_text(json.dumps(study.calibration, indent=2), encoding="utf-8")
        study.notes.append(f"Calibration written to {path}.")
    elif not study.calibration:
        study.notes.append(
            f"{n} event(s) seen, {len(resolved)} fully resolved; {min_events} required "
            "before calibrating targets and stops. Configured defaults remain in force."
        )

    return study


def _fit(mfe: pd.Series, mae: pd.Series, n: int) -> dict:
    """Targets and a stop buffer from a resolved excursion distribution."""
    median_mfe = float(mfe.median())
    p75_mfe = float(mfe.quantile(0.75))
    p75_mae = float(abs(mae).quantile(0.75))
    return {
        "n_events": int(n),
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "median_mfe_pct": median_mfe,
        "p75_mfe_pct": p75_mfe,
        "p75_mae_pct": p75_mae,
        "target1_pct": round(max(3.0, median_mfe), 2),
        "target2_pct": round(max(max(3.0, median_mfe) + 2.0, p75_mfe), 2),
        "stop_buffer_pct": round(min(10.0, max(1.5, p75_mae)), 2),
    }


def _calibrate(
    resolved: pd.DataFrame, cfg: Config, min_events: int, horizon: int
) -> tuple[dict, list[str]]:
    """Fit targets and stops, walk-forward.

    The old version fitted on every event and then handed the result to
    `levels.py`, which used it to generate the very trades the next fit would
    measure. That is circular: the targets could not be wrong, because they were
    defined by the outcomes they were meant to predict.

    Two changes. First, only *resolved* events count — one that has not yet had
    `max(horizons)` bars to run cannot contribute its excursion without
    truncating it toward zero. Second, `as_of` fits are emitted alongside the
    live one, each using only events resolved before that date, so the
    out-of-sample behaviour of the rule can be inspected rather than assumed.
    """
    notes: list[str] = []
    if resolved.empty:
        return {}, notes

    mfe, mae = resolved["mfe_pct"].dropna(), resolved["mae_pct"].dropna()
    if len(resolved) < min_events or mfe.empty or mae.empty:
        return {}, notes

    calibration: dict = {
        "global": _fit(mfe, mae, len(resolved)),
        "per_symbol": {},
        "walk_forward": [],
    }

    # --- per-symbol ---------------------------------------------------------
    if cfg.get("backtest.per_symbol", False):
        per_symbol_min = int(cfg.get("backtest.min_events_per_symbol", 50))
        for sym, grp in resolved.groupby("symbol"):
            g_mfe, g_mae = grp["mfe_pct"].dropna(), grp["mae_pct"].dropna()
            if len(grp) < per_symbol_min or g_mfe.empty or g_mae.empty:
                continue
            calibration["per_symbol"][sym] = _fit(g_mfe, g_mae, len(grp))
    else:
        notes.append(
            "Per-symbol calibration is off. A stop fitted to one stock's handful of "
            "blocks describes that sample, not that stock — set backtest.per_symbol "
            "to re-enable it."
        )

    # --- walk-forward trace -------------------------------------------------
    if cfg.get("backtest.walk_forward", True):
        ordered = resolved.sort_values("date")
        dates = pd.to_datetime(ordered["date"])
        for i in range(len(ordered)):
            # An event only becomes usable once it has resolved, which takes
            # `horizon` trading days beyond its own date — so the training set
            # for event i is everything dated at least that far before it.
            cutoff = dates.iloc[i] - pd.Timedelta(days=int(horizon * 1.5))
            train = ordered[dates < cutoff]
            if len(train) < min_events:
                continue
            fit = _fit(train["mfe_pct"].dropna(), train["mae_pct"].dropna(), len(train))
            calibration["walk_forward"].append({
                "as_of": str(dates.iloc[i].date()),
                "train_n": len(train),
                "target1_pct": fit["target1_pct"],
                "stop_buffer_pct": fit["stop_buffer_pct"],
            })
        if not calibration["walk_forward"]:
            notes.append(
                f"No walk-forward fit was possible: no event has {min_events} fully "
                "resolved predecessors. The global figure below is in-sample and "
                "should not be trusted as a forecast."
            )

    return calibration, notes


def render(study: EventStudy, cfg: Config) -> str:
    L: list[str] = []
    L.append("# Bulk-deal event study")
    L.append("")
    L.append(f"`generated {datetime.now():%Y-%m-%d %H:%M:%S}` · `engine v{CODE_VERSION}` · "
             f"`config {cfg.fingerprint}`")
    L.append("")
    if study.events.empty:
        L.append("## No events")
        L.extend(["", *[f"- {n}" for n in study.notes]])
        return "\n".join(L)

    ev = study.events
    L.append(f"**{len(ev)} conviction events** across {ev['stock'].nunique()} stock(s), "
             f"{ev['date'].min()} → {ev['date'].max()}")
    if study.skipped:
        L.append("")
        L.append("Skipped: " + ", ".join(f"{k}={v}" for k, v in study.skipped.items() if v))
    L.append("")

    floor = int(cfg.get("backtest.min_report_n", 10))
    L.append("## Forward returns after a conviction block")
    L.append("")
    L.append("| horizon | n | median | mean | hit rate | p25 | p75 | median alpha vs NIFTY |")
    L.append("|---:|---:|---:|---:|---:|---:|---:|---:|")
    suppressed = 0
    for _, r in study.per_horizon.iterrows():
        n_h = int(r["n"])
        if n_h < floor:
            # A "+11.09% at T+60" computed from one observation is not a
            # statistic, and printing it in a table invites it to be read as one.
            suppressed += 1
            L.append(f"| T+{int(r['horizon'])} | {n_h} | — | — | — | — | — | — |")
            continue
        alpha = f"{r['median_alpha_pct']:+.2f}%" if pd.notna(r["median_alpha_pct"]) else "—"
        L.append(
            f"| T+{int(r['horizon'])} | {n_h} | {r['median_pct']:+.2f}% | {r['mean_pct']:+.2f}% | "
            f"{r['hit_rate_pct']:.0f}% | {r['p25_pct']:+.2f}% | {r['p75_pct']:+.2f}% | {alpha} |"
        )
    L.append("")
    if suppressed:
        L.append(f"_{suppressed} horizon(s) withheld: fewer than {floor} observations. "
                 "The events exist, but the averages over them do not mean anything yet._")
        L.append("")

    mfe, mae = ev["mfe_pct"].dropna(), ev["mae_pct"].dropna()
    if not mfe.empty:
        L.append("## Excursion inside the maximum horizon")
        L.append("")
        L.append(f"- Median favourable excursion: **{mfe.median():+.2f}%** (p75 {mfe.quantile(0.75):+.2f}%)")
        L.append(f"- Median adverse excursion: **{mae.median():+.2f}%** (p75 magnitude "
                 f"{abs(mae).quantile(0.75):.2f}%)")
        L.append("")

    if study.calibration:
        c = study.calibration["global"]
        L.append("## Calibration applied to future reports")
        L.append("")
        L.append(f"- Fitted on **{c['n_events']} fully resolved event(s)**")
        L.append(f"- Target 1 → **{c['target1_pct']}%** (was a hardcoded guess)")
        L.append(f"- Target 2 → **{c['target2_pct']}%**")
        L.append(f"- Stop buffer below the conviction floor → **{c['stop_buffer_pct']}%**")
        per_sym = study.calibration.get("per_symbol", {})
        if per_sym:
            L.append(f"- Per-symbol overrides: {', '.join(per_sym)}")
        L.append("")

        wf = study.calibration.get("walk_forward", [])
        if wf:
            L.append("### Walk-forward trace")
            L.append("")
            L.append("Each row is the fit that would have been in force on that date, using "
                     "only events resolved before it. A target that swings between rows is "
                     "being fitted to noise.")
            L.append("")
            L.append("| as of | train n | target 1 | stop buffer |")
            L.append("|---|---:|---:|---:|")
            for row in wf[-12:]:
                L.append(f"| {row['as_of']} | {row['train_n']} | {row['target1_pct']}% "
                         f"| {row['stop_buffer_pct']}% |")
            t1 = [r["target1_pct"] for r in wf]
            L.append("")
            L.append(f"Target 1 ranged {min(t1):.2f}% to {max(t1):.2f}% across "
                     f"{len(wf)} walk-forward fit(s).")
            L.append("")

    L.append("## Events")
    L.append("")
    cols = ["date", "stock", "value", "families", "ret_1", "ret_5", "ret_20", "mfe_pct", "mae_pct"]
    have = [c for c in cols if c in ev.columns]
    L.append("| " + " | ".join(have) + " |")
    L.append("|" + "---|" * len(have))
    for _, r in ev.iterrows():
        cells = []
        for c in have:
            v = r[c]
            if c == "value":
                cells.append(cr(v))
            elif isinstance(v, float) and c.startswith(("ret_", "mfe", "mae")):
                cells.append("—" if pd.isna(v) else f"{v:+.2f}%")
            else:
                cells.append(str(v))
        L.append("| " + " | ".join(cells) + " |")
    L.append("")
    for n in study.notes:
        L.append(f"_{n}_")
    return "\n".join(L)


def run_and_write(
    cfg: Config | None = None, offline: bool = False,
    write_calibration: bool = True, stock: str | None = None,
) -> tuple[EventStudy, list[Path]]:
    cfg = cfg or load_config()
    study = run_event_study(cfg=cfg, offline=offline, write_calibration=write_calibration, stock=stock)
    out_dir = ensure_dir(cfg.path("results") / "backtest")
    stamp = datetime.now().strftime("%Y%m%d")
    written: list[Path] = []

    md = out_dir / f"{stamp}_event_study.md"
    md.write_text(render(study, cfg), encoding="utf-8")
    written.append(md)

    payload = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "code_version": CODE_VERSION,
        "config_hash": cfg.fingerprint,
        "per_horizon": [] if study.per_horizon.empty else study.per_horizon.to_dict(orient="records"),
        "calibration": study.calibration,
        "skipped": study.skipped,
        "notes": study.notes,
        "events": [] if study.events.empty else study.events.to_dict(orient="records"),
    }
    js = out_dir / f"{stamp}_event_study.json"
    js.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    written.append(js)
    return study, written
