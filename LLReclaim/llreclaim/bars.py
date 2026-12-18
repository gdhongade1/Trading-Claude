"""The bar model and NSE session arithmetic.

`Bar` is a plain frozen dataclass, not a pandas row. That is deliberate: the
strategy engine consumes Bars and never imports pandas, so a unit test can build
an exact eight-candle sequence by hand and assert on every state transition
without touching a DataFrame or the network.

DataFrames live at the edges — the cache and the loaders — and `to_bars()` is
the single crossing point between the two worlds.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

# Canonical column schema. Everything on disk and in memory uses these names.
OHLCV = ("open", "high", "low", "close", "volume")

# Bars are labelled by their OPEN time throughout.
SESSION_OPEN = time(9, 15)
SESSION_CLOSE = time(15, 30)


@dataclass(frozen=True, slots=True)
class Bar:
    ts: datetime          # bar OPEN time, tz-aware IST
    open: float
    high: float
    low: float
    close: float
    volume: float

    @property
    def is_red(self) -> bool:
        """Close below open. A doji (close == open) is not red."""
        return self.close < self.open

    @property
    def is_green(self) -> bool:
        return self.close > self.open

    @property
    def session(self) -> date:
        return self.ts.astimezone(IST).date()

    @property
    def tod(self) -> time:
        return self.ts.astimezone(IST).time()

    @property
    def range(self) -> float:
        return self.high - self.low

    def is_valid(self) -> bool:
        """Reject bars that cannot be real rather than silently repairing them."""
        if not all(
            isinstance(v, (int, float)) and v == v  # NaN fails v == v
            for v in (self.open, self.high, self.low, self.close)
        ):
            return False
        if self.high < self.low:
            return False
        if not (self.low <= self.open <= self.high):
            return False
        if not (self.low <= self.close <= self.high):
            return False
        return self.low > 0


# Short names for the timeframes, so `--interval D` works as well as `1d`.
# The provider's own spellings (1d, 1wk, 1mo) stay canonical everywhere below
# the CLI; this maps only at the edge, so nothing downstream has to know that
# two names exist for one timeframe.
INTERVAL_ALIASES = {
    "d": "1d", "day": "1d", "daily": "1d",
    "w": "1wk", "wk": "1wk", "week": "1wk", "weekly": "1wk",
    "m": "1mo", "mo": "1mo", "month": "1mo", "monthly": "1mo",
    # "m" is deliberately MONTHLY, not minutes. Minute timeframes are always
    # written with their number (5m, 15m, 60m) and are passed through
    # untouched, so there is no collision — but an unqualified "m" has to mean
    # one of them, and monthly is the one a reader of `--interval D|W|M` means.
}

# Bars per year, for warmup and sample-size arithmetic that has to hold across
# timeframes. Approximate on purpose: NSE trades ~250 days a year.
BARS_PER_YEAR = {"1d": 250, "1wk": 52, "1mo": 12}

# The preset each timeframe needs when the caller did not name one.
#
# This mapping is not a convenience, it is a guard. settings.yaml warns that
# getting one holding-period setting wrong "fails quietly": a weekly run under
# the daily preset keeps the daily 15% risk cap, which silently refuses most
# weekly setups and reports a small biased sample as though it were the
# strategy. Pairing timeframe with preset by default makes that specific
# mistake impossible, and naming `--preset` explicitly still overrides it.
PRESET_FOR_INTERVAL = {"1d": "daily", "1wk": "weekly", "1mo": "monthly"}


def preset_for(interval: str, explicit: str | None = None) -> str | None:
    """The preset to use: the caller's choice, else the timeframe's default."""
    if explicit:
        return explicit
    return PRESET_FOR_INTERVAL.get(interval)


def normalize_interval(value: str) -> str:
    """'D' -> '1d', 'W' -> '1wk', 'M' -> '1mo'. Anything else passes through.

    Used as an argparse `type=`, so every command gets the short forms at no
    cost and nothing below the CLI ever sees them. Unknown values are returned
    unchanged rather than rejected: the cache and the data source are the right
    places to complain about an interval they cannot serve, and they do.
    """
    if not value:
        return value
    return INTERVAL_ALIASES.get(value.strip().lower(), value)


def parse_tod(value: str | int | time) -> time:
    """'14:30' -> time(14, 30). Also survives YAML's sexagesimal integers.

    The trap this exists for: YAML 1.1 reads an unquoted `11:00` as base-60
    and hands back the integer 660, not the string "11:00". Settings files
    here quote their times, but `--set session.entry_cutoff=14:30` on the
    command line goes through `yaml.safe_load` with no quotes to protect it,
    so the value arrives as 870 and a naive split on ":" dies.

    Since the sexagesimal reading is exactly minutes-since-midnight, the
    conversion back is unambiguous, and accepting it here fixes every caller
    at once rather than one flag at a time.
    """
    if isinstance(value, time):
        return value
    if isinstance(value, int):
        if not 0 <= value < 24 * 60:
            raise ValueError(
                f"Cannot read {value} as a time of day. Quote it: 'HH:MM'.")
        return time(value // 60, value % 60)

    text = str(value).strip()
    if ":" not in text:
        raise ValueError(f"Bad time of day '{text}'; expected 'HH:MM'.")
    hh, mm = text.split(":")[:2]
    return time(int(hh), int(mm))


def same_session(a: Bar, b: Bar) -> bool:
    return a.session == b.session


def is_after(bar: Bar, cutoff: time) -> bool:
    return bar.tod > cutoff


def is_at_or_after(bar: Bar, cutoff: time) -> bool:
    return bar.tod >= cutoff


def to_bars(df) -> list[Bar]:
    """DataFrame -> list[Bar]. The one crossing point from pandas to the engine.

    Expects a tz-aware DatetimeIndex and the OHLCV columns. Malformed rows are
    dropped, not repaired: a bar with high < low is a data fault, and inventing
    a plausible replacement would quietly corrupt a backtest.
    """
    import pandas as pd

    if df is None or len(df) == 0:
        return []

    missing = [c for c in OHLCV if c not in df.columns]
    if missing:
        raise ValueError(f"Bar frame missing columns: {missing}")

    idx = df.index
    if not isinstance(idx, pd.DatetimeIndex):
        raise TypeError(f"Bar frame needs a DatetimeIndex, got {type(idx).__name__}")
    if idx.tz is None:
        idx = idx.tz_localize(IST)
    else:
        idx = idx.tz_convert(IST)

    out: list[Bar] = []
    for ts, row in zip(idx, df[list(OHLCV)].itertuples(index=False), strict=True):
        bar = Bar(
            ts=ts.to_pydatetime(),
            open=float(row.open),
            high=float(row.high),
            low=float(row.low),
            close=float(row.close),
            volume=float(row.volume) if row.volume == row.volume else 0.0,
        )
        if bar.is_valid():
            out.append(bar)
    return out


def group_by_session(bars: list[Bar]) -> list[tuple[date, list[Bar]]]:
    """Split a bar list into per-session runs, preserving order."""
    groups: list[tuple[date, list[Bar]]] = []
    for bar in bars:
        if groups and groups[-1][0] == bar.session:
            groups[-1][1].append(bar)
        else:
            groups.append((bar.session, [bar]))
    return groups
