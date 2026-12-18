"""The bar model, and the interval short names.

`Bar` is a plain frozen dataclass, not a pandas row, so a test can build an
exact sequence by hand and assert on it without touching a DataFrame. Same
contract as LLReclaim's bars.py — DataFrames live at the edges and `to_bars`
is the one crossing point.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
OHLCV = ("open", "high", "low", "close", "volume")

# D / W / M, as the command line takes them.
INTERVAL_ALIASES = {
    "d": "1d", "day": "1d", "daily": "1d", "1d": "1d",
    "w": "1wk", "wk": "1wk", "week": "1wk", "weekly": "1wk", "1wk": "1wk",
    "m": "1mo", "mo": "1mo", "month": "1mo", "monthly": "1mo", "1mo": "1mo",
}

INTERVAL_NAMES = {"1d": "DAILY", "1wk": "WEEKLY", "1mo": "MONTHLY"}


def normalize_interval(value: str) -> str:
    """'D' -> '1d', 'W' -> '1wk', 'M' -> '1mo'.

    Raises on anything else: unlike LLReclaim, which trades many timeframes,
    this tool supports exactly three, so an unrecognised one is a typo worth
    reporting rather than a value to pass along.
    """
    key = (value or "").strip().lower()
    if key not in INTERVAL_ALIASES:
        raise ValueError(
            f"Unknown interval '{value}'. Use D (daily), W (weekly) or M (monthly)."
        )
    return INTERVAL_ALIASES[key]


@dataclass(frozen=True, slots=True)
class Bar:
    ts: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float

    @property
    def session(self) -> date:
        return self.ts.astimezone(IST).date()

    @property
    def range(self) -> float:
        return self.high - self.low

    def is_valid(self) -> bool:
        """Reject bars that cannot be real rather than silently repairing them."""
        for v in (self.open, self.high, self.low, self.close):
            if not isinstance(v, (int, float)) or v != v:   # NaN fails v == v
                return False
        if self.high < self.low:
            return False
        if not (self.low <= self.close <= self.high):
            return False
        return self.low > 0


def to_bars(df) -> list[Bar]:
    """DataFrame -> list[Bar]. Malformed rows are dropped, not repaired."""
    import pandas as pd

    if df is None or len(df) == 0:
        return []
    missing = [c for c in OHLCV if c not in df.columns]
    if missing:
        raise ValueError(f"Bar frame missing columns: {missing}")

    idx = df.index
    if not isinstance(idx, pd.DatetimeIndex):
        raise TypeError(f"Bar frame needs a DatetimeIndex, got {type(idx).__name__}")
    idx = idx.tz_localize(IST) if idx.tz is None else idx.tz_convert(IST)

    out: list[Bar] = []
    for ts, row in zip(idx, df[list(OHLCV)].itertuples(index=False), strict=True):
        bar = Bar(ts=ts.to_pydatetime(), open=float(row.open), high=float(row.high),
                  low=float(row.low), close=float(row.close),
                  volume=float(row.volume) if row.volume == row.volume else 0.0)
        if bar.is_valid():
            out.append(bar)
    return out
