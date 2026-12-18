"""Timeframes the provider does not serve, built from a finer one.

yfinance offers 1m, 2m, 5m, 15m, 30m, 60m — but not 3m, and a 3m chart is a
perfectly ordinary thing to want to test. A derived interval is fetched at its
base resolution and aggregated here.

Two properties make this safe, and both are easy to get wrong:

**The aggregation must be OHLC-correct, not close-only.** A resampled bar's high
is the max of its constituents' highs, not the max of their closes. Getting that
wrong systematically understates every bar's range, which would inflate every
body/range ratio — and a marubozu test is exactly a body/range ratio.

**Partial buckets at the end of the series are dropped.** The last 3m bucket of
a run that stops mid-bar contains one or two minutes, so its "close" is not a
close at all. Keeping it would hand the engine a bar the market never printed.

The cost of a derived interval is history: 1m is capped at **30 calendar days**
by the provider, so a 3m series starts at ~9,000 bars and can only grow by
being refreshed before the window slides. That is precisely what the
accumulating cache is for — but it means a 3m backtest run once and left alone
is a 28-day sample forever.
"""

from __future__ import annotations

import pandas as pd

from ..bars import OHLCV
from ..logging_setup import get_logger

log = get_logger("resample")

# derived interval -> (base interval the provider serves, pandas rule)
DERIVED_INTERVALS: dict[str, tuple[str, str]] = {
    "3m": ("1m", "3min"),
    "10m": ("5m", "10min"),
}

_AGG = {"open": "first", "high": "max", "low": "min",
        "close": "last", "volume": "sum"}


def is_derived(interval: str) -> bool:
    return interval in DERIVED_INTERVALS


def base_interval(interval: str) -> str:
    """The interval to actually download for `interval`."""
    return DERIVED_INTERVALS.get(interval, (interval, ""))[0]


def resample(df: pd.DataFrame, interval: str) -> pd.DataFrame:
    """Aggregate a finer OHLCV frame up to `interval`.

    Buckets with no constituent bars are dropped rather than forward-filled:
    an empty three minutes is a gap in trading, and inventing a flat bar there
    would manufacture a doji the market never printed.
    """
    if not is_derived(interval):
        raise ValueError(f"{interval} is not a derived interval; "
                         f"known: {', '.join(sorted(DERIVED_INTERVALS))}")
    if df is None or len(df) == 0:
        return df

    missing = [c for c in OHLCV if c not in df.columns]
    if missing:
        raise ValueError(f"cannot resample, frame is missing {missing}")

    _, rule = DERIVED_INTERVALS[interval]
    out = df.resample(rule, label="left", closed="left").agg(_AGG)
    # A bucket with no trades aggregates to NaN across OHLC.
    out = out.dropna(subset=["open", "high", "low", "close"], how="any")

    if len(out) == 0:
        return out

    # Drop a trailing partial bucket. The source's last bar tells us where the
    # data really ends; any bucket whose window extends past it is incomplete.
    span = pd.Timedelta(rule)
    if out.index[-1] + span > df.index[-1] + pd.Timedelta(_base_span(interval)):
        out = out.iloc[:-1]

    return out


def _base_span(interval: str) -> str:
    """One bar's duration at the base resolution, as a pandas offset string."""
    base = base_interval(interval)
    return base.replace("m", "min") if base.endswith("m") else base
