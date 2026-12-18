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
from datetime import date, datetime, time, timedelta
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


# --------------------------------------------------------------------------- #
# Is a bar finished? The clock-aware question, as opposed to the date-aware one.
#
# `resample.py` already states the principle for derived intervals: "Partial
# buckets at the end of the series are dropped... Keeping it would hand the
# engine a bar the market never printed." The same hazard exists for the
# intervals the provider serves directly, where it had never been applied —
# yfinance returns the FORMING candle as the last row, and nothing downstream
# can tell it from a finished one.
#
# Measured live on 2026-12-18: the 60m bar stamped 12:15 carried 374,608 volume
# at 12:45 against 1,148,154 for the completed 11:15 bar, and 894,595 when
# probed again at 13:13 — a candle accumulating in real time, shaped exactly
# like a whole one. A scanner handed it computes a perfectly correct answer
# about a bar that does not exist yet.
#
# This lives here, in the lowest layer, because the cache writer, the scanners
# and the scheduled app all need the same answer and a second copy would drift
# from the first in exactly the way a second copy of the bars would.
# --------------------------------------------------------------------------- #

# How long a bar of each intraday interval covers. Calendar intervals are
# handled by period arithmetic below rather than by a duration.
INTRADAY_SPAN = {
    "1m": timedelta(minutes=1),
    "2m": timedelta(minutes=2),
    "3m": timedelta(minutes=3),
    "5m": timedelta(minutes=5),
    "10m": timedelta(minutes=10),
    "15m": timedelta(minutes=15),
    "30m": timedelta(minutes=30),
    "60m": timedelta(hours=1),
}


@dataclass(frozen=True, slots=True)
class Market:
    """When an instrument's market is open, for completeness arithmetic only.

    ### Why the clip to a session close is not universal

    An NSE hourly bar stamped 15:15 covers only 15:15-15:30, because the
    exchange shuts before a full hour elapses, so `bar_end` clips to the close.
    Applied to a 24-hour instrument that clip is not merely wrong, it is
    backwards: a spot-FX bar stamped 17:00 IST gets an end of 15:30 — BEFORE the
    bar starts — so it reads complete the instant it appears, while it is still
    accumulating. That is the precise failure this whole module exists to
    prevent, and it would reach disk through `cache.merge`.

    A `close` of None means continuous: no clip, and a bar ends exactly one span
    after it starts. That is simpler than the NSE case, not harder. A market with
    a mid-day halt (gold futures break 17:00-18:00 ET) needs no special case
    either: the halt shows up as a missing stamp, and the bar before it ends on
    time regardless.

    `saturday` says whether the week spills past midnight IST. Forex runs to
    17:00 New York on Friday, which is 03:30 Saturday in IST.
    """

    name: str
    open: time | None
    close: time | None
    saturday: bool = False

    @property
    def continuous(self) -> bool:
        return self.close is None

    def trades_on(self, day: date) -> bool:
        """Is `day` a day this market trades at all?

        Holidays are NOT known here, for the reason given in `is_trading_day`
        downstream: a holiday is indistinguishable from a day the provider
        served nothing, and that case is already handled honestly.
        """
        if day.weekday() < 5:
            return True
        return self.saturday and day.weekday() == 5


NSE = Market("NSE", SESSION_OPEN, SESSION_CLOSE)

# Spot FX: continuous from 17:00 New York Sunday to 17:00 New York Friday, which
# in IST is Monday 03:30 to Saturday 03:30. Verified against the provider —
# EURUSD=X returns 60m bars for all 24 hours, 1,419 of them over 60 days.
FOREX = Market("FX", None, None, saturday=True)


def session_end(day: date, market: Market = NSE) -> datetime:
    """When trading stops on `day`, IST.

    For a continuous market there is no such instant; the day simply rolls over,
    so this answers midnight at the end of `day` and callers clip nothing.
    """
    if market.close is None:
        return datetime.combine(day + timedelta(days=1), time(0, 0),
                                tzinfo=IST)
    return datetime.combine(day, market.close, tzinfo=IST)


def bar_end(ts: datetime, interval: str,
            market: Market = NSE) -> datetime | None:
    """When the bar stamped `ts` stops accepting trades, or None if unknown.

    Bars are labelled by their OPEN time, so the 60m bar stamped 12:15 covers
    12:15-13:15 and is finished from 13:15.

    The clip to the session close is the part that is easy to miss: the last
    hourly bar of an NSE session is stamped 15:15 but covers only 15:15-15:30,
    because the exchange shuts before a full hour elapses. Without the clip
    every session's final bar would be held "incomplete" until 16:15, long
    after it had in fact closed.

    A CONTINUOUS market takes no clip — see `Market`, where applying NSE's would
    hand an evening bar an end earlier than its own start.

    `market` defaults to NSE so every existing caller keeps its behaviour
    exactly; a test pins that default, because it is what protects the NSE
    correctness the other three projects rest on.

    None for an interval whose length is not known here, which callers treat as
    "cannot judge" rather than as either answer.
    """
    ist = ts.astimezone(IST)
    span = INTRADAY_SPAN.get(interval)
    if span is not None:
        if market.continuous:
            return ist + span
        return min(ist + span, session_end(ist.date(), market))
    if interval == "1d":
        return session_end(ist.date(), market)
    if interval == "1wk":
        # Through the Friday of the bar's week. Weekly bars are stamped with
        # their Monday.
        return session_end(ist.date() + timedelta(days=4 - ist.weekday()),
                           market)
    if interval == "1mo":
        day = ist.date()
        nxt = (date(day.year + 1, 1, 1) if day.month == 12
               else date(day.year, day.month + 1, 1))
        last = nxt - timedelta(days=1)
        while last.weekday() >= 5:              # back off a weekend
            last -= timedelta(days=1)
        return session_end(last, market)
    return None


def bar_is_complete(ts: datetime, interval: str,
                    now: datetime | None = None,
                    market: Market = NSE) -> bool:
    """Has the bar stamped `ts` finished trading?

    `now` is a parameter rather than a call to the clock so this is testable
    against a frozen time, which is the only way to test it honestly.

    An interval `bar_end` cannot measure returns True: refusing to write bars
    of an interval this module does not model would be a silent data outage,
    which is worse than the thing the guard protects against.
    """
    end = bar_end(ts, interval, market)
    if end is None:
        return True
    return (now or datetime.now(IST)).astimezone(IST) >= end


def drop_forming(bars: list[Bar], interval: str,
                 now: datetime | None = None,
                 market: Market = NSE) -> list[Bar]:
    """`bars` without any trailing bar whose period has not closed."""
    out = list(bars)
    while out and not bar_is_complete(out[-1].ts, interval, now, market):
        out.pop()
    return out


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
