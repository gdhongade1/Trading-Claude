"""Expectancy, and whether the sample is large enough to believe it.

A point estimate with no error bar is the single most common way a backtest
lies. Two specific hazards apply to this dataset:

**Clustering.** MEESHO produced three conviction blocks inside a month and
BIOCON two. Those are not independent draws — they share one company, one
sector move, one news cycle. A naive bootstrap over trades would treat them as
five and report a confidence interval far tighter than the evidence supports.
Every interval here resamples *stocks*, not trades.

**The control.** A positive expectancy is not an edge unless it beats the same
trade geometry placed on random dates. That comparison is the difference this
module reports, with its own interval.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from .config import Config, load_config


def _clean(series: pd.Series) -> np.ndarray:
    return series.replace([np.inf, -np.inf], np.nan).dropna().to_numpy(dtype=float)


def describe(trades: pd.DataFrame, cfg: Config | None = None) -> dict:
    """Headline performance of a set of filled trades."""
    cfg = cfg or load_config()
    filled = trades[trades["status"] == "FILLED"] if not trades.empty else trades
    out: dict = {"n": int(len(filled))}
    if filled.empty:
        return out

    r = _clean(filled["r_multiple"])
    net = _clean(filled["net_pct"])
    gross = _clean(filled["gross_pct"])
    wins, losses = net[net > 0], net[net <= 0]

    out.update({
        "stocks": int(filled["stock_key"].nunique()) if "stock_key" in filled.columns else 0,
        "win_rate_pct": float((net > 0).mean() * 100) if net.size else float("nan"),
        "avg_win_pct": float(wins.mean()) if wins.size else float("nan"),
        "avg_loss_pct": float(losses.mean()) if losses.size else float("nan"),
        "expectancy_pct": float(net.mean()) if net.size else float("nan"),
        "median_pct": float(np.median(net)) if net.size else float("nan"),
        "expectancy_r": float(r.mean()) if r.size else float("nan"),
        "median_r": float(np.median(r)) if r.size else float("nan"),
        "gross_expectancy_pct": float(gross.mean()) if gross.size else float("nan"),
        "payoff_ratio": float(wins.mean() / abs(losses.mean()))
        if wins.size and losses.size and losses.mean() != 0 else float("nan"),
        "profit_factor": float(
            filled.loc[filled["net_inr"] > 0, "net_inr"].sum()
            / abs(filled.loc[filled["net_inr"] < 0, "net_inr"].sum())
        ) if (filled["net_inr"] < 0).any() else float("inf"),
        "total_net_inr": float(filled["net_inr"].sum()),
        "total_gross_inr": float(filled["gross_inr"].sum()),
        "total_costs_inr": float(filled["costs_inr"].sum()),
        "median_hold_days": float(filled["hold_days"].median()),
        "exit_reasons": filled["exit_reason"].value_counts().to_dict(),
    })
    # What the charges and slippage actually took out of the edge.
    if net.size and gross.size:
        out["cost_drag_pct_per_trade"] = float(gross.mean() - net.mean())
    return out


def cluster_bootstrap(
    values: np.ndarray,
    groups: np.ndarray,
    samples: int = 5000,
    seed: int = 7,
    alpha: float = 0.05,
) -> dict:
    """Percentile CI for a mean, resampling whole groups with replacement.

    Resampling stocks rather than trades is what keeps three blocks in one
    company from being counted as three independent pieces of evidence.
    """
    mask = np.isfinite(values)
    values, groups = values[mask], groups[mask]
    if values.size == 0:
        return {"mean": float("nan"), "lo": float("nan"), "hi": float("nan"), "n": 0, "groups": 0}

    unique = np.unique(groups)
    buckets = [values[groups == g] for g in unique]
    rng = np.random.default_rng(seed)

    means = np.empty(samples, dtype=float)
    for i in range(samples):
        pick = rng.integers(0, len(buckets), len(buckets))
        pooled = np.concatenate([buckets[j] for j in pick])
        means[i] = pooled.mean()

    return {
        "mean": float(values.mean()),
        "lo": float(np.percentile(means, alpha / 2 * 100)),
        "hi": float(np.percentile(means, (1 - alpha / 2) * 100)),
        "n": int(values.size),
        "groups": int(unique.size),
        "p_le_zero": float((means <= 0).mean()),
    }


def confidence(trades: pd.DataFrame, cfg: Config | None = None) -> dict:
    """Cluster-bootstrapped intervals on net expectancy, in R and in percent."""
    cfg = cfg or load_config()
    filled = trades[trades["status"] == "FILLED"] if not trades.empty else trades
    if filled.empty:
        return {}
    samples = int(cfg.get("simulate.bootstrap_samples", 5000))
    seed = int(cfg.get("simulate.random_seed", 7))
    groups = filled["stock_key"].to_numpy()
    return {
        "r": cluster_bootstrap(filled["r_multiple"].to_numpy(dtype=float), groups, samples, seed),
        "pct": cluster_bootstrap(filled["net_pct"].to_numpy(dtype=float), groups, samples, seed),
    }


def compare_to_control(
    trades: pd.DataFrame, control: pd.DataFrame, cfg: Config | None = None
) -> dict:
    """Real expectancy minus control expectancy, with an interval on the gap.

    The interval is built by bootstrapping the two books independently and
    differencing the resampled means, so it carries the uncertainty of both.
    """
    cfg = cfg or load_config()
    filled = trades[trades["status"] == "FILLED"] if not trades.empty else trades
    ctrl = control[control["status"] == "FILLED"] if not control.empty else control
    if filled.empty or ctrl.empty:
        return {}

    samples = int(cfg.get("simulate.bootstrap_samples", 5000))
    rng = np.random.default_rng(int(cfg.get("simulate.random_seed", 7)) + 1)

    def buckets(df: pd.DataFrame, key: str) -> list[np.ndarray]:
        vals = df["net_pct"].to_numpy(dtype=float)
        grp = df[key].to_numpy()
        ok = np.isfinite(vals)
        vals, grp = vals[ok], grp[ok]
        return [vals[grp == g] for g in np.unique(grp)] if vals.size else []

    a = buckets(filled, "stock_key")
    b = buckets(ctrl, "symbol")
    if not a or not b:
        return {}

    diffs = np.empty(samples, dtype=float)
    for i in range(samples):
        pa = np.concatenate([a[j] for j in rng.integers(0, len(a), len(a))])
        pb = np.concatenate([b[j] for j in rng.integers(0, len(b), len(b))])
        diffs[i] = pa.mean() - pb.mean()

    real = float(np.nanmean(filled["net_pct"]))
    fake = float(np.nanmean(ctrl["net_pct"]))
    return {
        "real_pct": real,
        "control_pct": fake,
        "control_n": int(len(ctrl)),
        "diff_pct": real - fake,
        "lo": float(np.percentile(diffs, 2.5)),
        "hi": float(np.percentile(diffs, 97.5)),
        "p_control_wins": float((diffs <= 0).mean()),
    }


def equity(trades: pd.DataFrame, cfg: Config | None = None) -> dict:
    """Sequential capital replay: what the account would actually have done.

    Trades are taken in entry order against a finite account. Two signals a week
    apart compete for the same rupees, and one of them does not get taken — a
    constraint no per-trade average can show.
    """
    cfg = cfg or load_config()
    filled = trades[trades["status"] == "FILLED"] if not trades.empty else trades
    if filled.empty:
        return {}

    capital = float(cfg.get("risk.account_capital_inr", 100_000))
    book = filled.dropna(subset=["entry_date", "exit_date"]).copy()
    book["entry_dt"] = pd.to_datetime(book["entry_date"])
    book["exit_dt"] = pd.to_datetime(book["exit_date"])
    book = book.sort_values("entry_dt")

    cash = capital
    open_positions: list[tuple[pd.Timestamp, float, float]] = []   # (exit, cost, pnl)
    curve: list[dict] = []
    taken = skipped = 0
    peak = equity_now = capital
    max_dd = 0.0

    for _, t in book.iterrows():
        # release capital from anything that closed before this entry
        for pos in [p for p in open_positions if p[0] <= t["entry_dt"]]:
            cash += pos[1] + pos[2]
            equity_now += pos[2]
            open_positions.remove(pos)
            peak = max(peak, equity_now)
            max_dd = min(max_dd, (equity_now / peak - 1) * 100)
            curve.append({"date": pos[0].strftime("%Y-%m-%d"), "equity": equity_now})

        cost = t["entry_price"] * t["shares"]
        if cost > cash:
            skipped += 1
            continue
        cash -= cost
        taken += 1
        open_positions.append((t["exit_dt"], cost, float(t["net_inr"])))

    for pos in sorted(open_positions, key=lambda p: p[0]):
        cash += pos[1] + pos[2]
        equity_now += pos[2]
        peak = max(peak, equity_now)
        max_dd = min(max_dd, (equity_now / peak - 1) * 100)
        curve.append({"date": pos[0].strftime("%Y-%m-%d"), "equity": equity_now})

    streak = worst = 0
    for pnl in book["net_inr"]:
        streak = streak + 1 if pnl <= 0 else 0
        worst = max(worst, streak)

    return {
        "start_capital": capital,
        "end_equity": equity_now,
        "return_pct": (equity_now / capital - 1) * 100 if capital else float("nan"),
        "max_drawdown_pct": max_dd,
        "longest_losing_streak": worst,
        "taken": taken,
        "skipped_no_capital": skipped,
        "curve": curve,
    }
