"""A bar whose period has not closed must never reach the cache.

### Why this guard exists

yfinance returns the FORMING candle as the last row. Measured live on
2026-12-18: the 60m bar stamped 12:15 carried 374,608 volume at 12:45 against
1,148,154 for the completed 11:15 bar, and 894,595 when probed again at 13:13 —
a candle accumulating in real time, shaped exactly like a whole one.

This cache is read by every scanner and every backtest across four projects, and
`merge` is "never evicts, new wins on overlap". A partial bar written here is
indistinguishable from a real one, corrects itself only at the next fetch, and
anything running in between computes a perfectly correct answer about a candle
that does not exist yet. That is how 213 of 215 weekly F&O bars came to be wrong
and produced four watchlists sharing one name in twelve with the truth.

The guard lives at the merge boundary rather than in each caller because a fetch
during market hours is an ordinary thing to do: CPR's `maybe_refresh` runs one
automatically whenever a scan finds the cache behind, with no time-of-day check.
Making the write safe beats asking every caller to remember.

`resample.py` already applied this rule to derived intervals. These tests cover
the intervals the provider serves directly, where it had never been applied.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pandas as pd
import pytest

from llreclaim.bars import (
    IST,
    Bar,
    bar_end,
    bar_is_complete,
    drop_forming,
    session_end,
)
from llreclaim.sources.cache import BarCache

FRIDAY = date(2026, 12, 18)
MONDAY = date(2026, 12, 14)


def at(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=IST)


def frame(stamps: list[datetime], base: float = 100.0) -> pd.DataFrame:
    idx = pd.DatetimeIndex(stamps, name="ts")
    n = len(stamps)
    return pd.DataFrame(
        {"open": [base] * n, "high": [base + 1] * n, "low": [base - 1] * n,
         "close": [base + 0.5] * n, "volume": [1000.0] * n},
        index=idx)


@pytest.fixture
def cache(tmp_path):
    return BarCache(tmp_path / "bars")


# --------------------------------------------------------------------------- #
# bar_end: when does a bar stop accepting trades?


def test_an_hourly_bar_ends_an_hour_after_its_stamp():
    """Bars are labelled by their OPEN time, so 12:15 covers 12:15-13:15."""
    assert bar_end(at(FRIDAY, 12, 15), "60m") == at(FRIDAY, 13, 15)


def test_the_last_hourly_bar_of_a_session_is_clipped_to_the_close():
    """Stamped 15:15 but only 15 minutes long, because the exchange shuts.

    Without the clip every session's final bar would be held incomplete until
    16:15 — long after it had in fact closed, and after the EOD fetch runs.
    """
    assert bar_end(at(FRIDAY, 15, 15), "60m") == at(FRIDAY, 15, 30)


def test_a_daily_bar_ends_at_the_close_of_its_own_day():
    assert bar_end(at(FRIDAY, 9, 15), "1d") == session_end(FRIDAY)


def test_a_weekly_bar_ends_on_the_friday_of_its_week():
    """Weekly bars are stamped with their Monday."""
    assert bar_end(at(MONDAY, 9, 15), "1wk") == session_end(FRIDAY)


def test_a_monthly_bar_ends_on_the_last_weekday_of_its_month():
    """31 Dec 2026 is a Thursday, so no weekend back-off is needed here; the
    back-off itself is covered below."""
    assert bar_end(at(date(2026, 12, 1), 9, 15), "1mo") == \
        session_end(date(2026, 12, 31))


def test_a_month_ending_on_a_weekend_backs_up_to_the_friday():
    """31 Jan 2026 is a Saturday."""
    assert bar_end(at(date(2026, 1, 1), 9, 15), "1mo") == \
        session_end(date(2026, 1, 30))


def test_an_unmodelled_interval_has_no_known_end():
    assert bar_end(at(FRIDAY, 9, 15), "4h") is None


# --------------------------------------------------------------------------- #
# bar_is_complete: the clock-aware question


@pytest.mark.parametrize("now,complete", [
    (at(FRIDAY, 12, 45), False),      # mid-bar
    (at(FRIDAY, 13, 14), False),      # one minute short
    (at(FRIDAY, 13, 15), True),       # exactly at the boundary
    (at(FRIDAY, 13, 16), True),
])
def test_the_1215_hourly_bar_across_the_clock(now, complete):
    assert bar_is_complete(at(FRIDAY, 12, 15), "60m", now) is complete


@pytest.mark.parametrize("now,complete", [
    (at(FRIDAY, 15, 0), False),       # the daily tick fires here
    (at(FRIDAY, 15, 29), False),
    (at(FRIDAY, 15, 30), True),
    (at(FRIDAY, 16, 30), True),       # when daily.sh runs
])
def test_a_daily_bar_across_the_clock(now, complete):
    """`period_is_over` returns True for DAILY unconditionally because it is
    date-aware. This is the question it cannot answer."""
    assert bar_is_complete(at(FRIDAY, 9, 15), "1d", now) is complete


def test_a_weekly_bar_is_not_complete_on_friday_noon():
    """The weekly tick fires at Friday 12:00, three and a half hours early."""
    assert not bar_is_complete(at(MONDAY, 9, 15), "1wk", at(FRIDAY, 12, 0))
    assert bar_is_complete(at(MONDAY, 9, 15), "1wk", at(FRIDAY, 15, 30))


def test_an_unmodelled_interval_is_treated_as_complete():
    """Refusing to write an interval this module does not model would be a
    silent data outage — worse than the thing the guard prevents."""
    assert bar_is_complete(at(FRIDAY, 9, 15), "4h", at(FRIDAY, 9, 16))


# --------------------------------------------------------------------------- #
# drop_forming


def _bar(ts: datetime) -> Bar:
    return Bar(ts=ts, open=100, high=101, low=99, close=100.5, volume=1000)


def test_drop_forming_removes_only_the_unfinished_tail():
    bars = [_bar(at(FRIDAY, h, 15)) for h in (9, 10, 11, 12)]
    kept = drop_forming(bars, "60m", at(FRIDAY, 12, 45))
    assert [b.ts.hour for b in kept] == [9, 10, 11]


def test_drop_forming_keeps_everything_once_the_session_is_over():
    bars = [_bar(at(FRIDAY, h, 15)) for h in (9, 10, 11, 12)]
    assert drop_forming(bars, "60m", at(FRIDAY, 16, 0)) == bars


def test_drop_forming_can_empty_a_list():
    assert drop_forming([_bar(at(FRIDAY, 9, 15))], "60m",
                        at(FRIDAY, 9, 30)) == []


# --------------------------------------------------------------------------- #
# the merge boundary — the property that actually matters


def test_a_forming_bar_is_not_written(cache):
    """The exact live case: a 60m fetch at 14:18 returns the forming 14:15
    candle, and it must not land in the cache."""
    stamps = [at(FRIDAY, h, 15) for h in (9, 10, 11, 12, 13, 14)]
    stats = cache.merge("RELIANCE", "60m", frame(stamps),
                        now=at(FRIDAY, 14, 18))

    assert stats.added == 5, "the 14:15 bar is still forming"
    stored = cache.read("RELIANCE", "60m")
    assert len(stored) == 5
    assert stored.index[-1].to_pydatetime() == at(FRIDAY, 13, 15)


def test_the_same_fetch_after_the_close_writes_everything(cache):
    """Nothing is lost — the bar arrives once it has finished. This is why the
    post-close settle is the right place to fetch intraday intervals."""
    stamps = [at(FRIDAY, h, 15) for h in (9, 10, 11, 12, 13, 14, 15)]
    stats = cache.merge("RELIANCE", "60m", frame(stamps),
                        now=at(FRIDAY, 16, 30))
    assert stats.added == 7
    assert len(cache.read("RELIANCE", "60m")) == 7


def test_a_forming_bar_cannot_overwrite_a_settled_one(cache):
    """The nastiest version: the bar is already in the cache, complete, and a
    mid-period refetch would revise it DOWNWARD to a partial value. "New wins
    on overlap" would accept that silently."""
    settled = frame([at(FRIDAY, 12, 15)], base=100.0)
    cache.merge("RELIANCE", "60m", settled, now=at(FRIDAY, 16, 30))

    partial = frame([at(FRIDAY, 12, 15)], base=50.0)
    stats = cache.merge("RELIANCE", "60m", partial, now=at(FRIDAY, 12, 45))

    assert stats.revised == 0
    assert float(cache.read("RELIANCE", "60m")["close"].iloc[-1]) == 100.5


def test_an_intraday_daily_fetch_writes_nothing_for_today(cache):
    """A 1d fetch at 15:00 — when the daily tick fires — returns a bar for
    today that has half an hour left to run."""
    stats = cache.merge("RELIANCE", "1d",
                        frame([at(FRIDAY - timedelta(days=1), 9, 15),
                               at(FRIDAY, 9, 15)]),
                        now=at(FRIDAY, 15, 0))
    assert stats.added == 1
    assert cache.read("RELIANCE", "1d").index[-1].date() == FRIDAY - \
        timedelta(days=1)


def test_a_fetch_entirely_of_forming_bars_is_a_noop(cache):
    stats = cache.merge("RELIANCE", "60m", frame([at(FRIDAY, 14, 15)]),
                        now=at(FRIDAY, 14, 18))
    assert stats.added == 0 and stats.total == 0 and stats.is_noop
    assert len(cache.read("RELIANCE", "60m")) == 0


def test_only_the_tail_is_trimmed(cache):
    """An incomplete bar in the MIDDLE would be a provider fault, not a forming
    candle. Dropping interior rows would punch a hole in history that looks
    exactly like a missing session."""
    stamps = [at(FRIDAY, 9, 15), at(FRIDAY, 10, 15), at(FRIDAY, 11, 15)]
    stats = cache.merge("RELIANCE", "60m", frame(stamps),
                        now=at(FRIDAY, 16, 0))
    assert stats.added == 3


def test_an_unguarded_interval_still_merges(cache):
    """A silent data outage would be worse than the hazard."""
    stats = cache.merge("RELIANCE", "4h", frame([at(FRIDAY, 9, 15)]),
                        now=at(FRIDAY, 9, 16))
    assert stats.added == 1


def test_the_guard_defaults_to_the_real_clock(cache):
    """Called without `now`, as every existing caller does. Bars from a past
    session are complete whatever the time, so this must behave exactly as
    before for settled history."""
    old = date(2020, 1, 2)
    stats = cache.merge("RELIANCE", "60m", frame([at(old, 9, 15),
                                                  at(old, 10, 15)]))
    assert stats.added == 2


# =========================================================================== #
# A second market: continuous trading.
#
# NSE's clip to 15:30 is right for an exchange that shuts and catastrophic for
# one that does not. These pin both halves, and above all the DEFAULT, which is
# what keeps the other three projects' arithmetic exactly where it was.
# =========================================================================== #

def test_the_default_market_is_nse():
    """The whole safety argument for this change. Every existing caller passes
    no market, so if the default ever moves, the NSE arithmetic that CPR,
    DowBreakout and the scanners rest on moves silently with it."""
    from llreclaim.bars import NSE, bar_end as be

    for interval in ("60m", "1d", "1wk", "1mo"):
        ts = at(FRIDAY, 12, 15)
        assert be(ts, interval) == be(ts, interval, NSE), interval
    assert session_end(FRIDAY) == session_end(FRIDAY, NSE)


def test_an_evening_bar_under_nse_rules_ends_before_it_starts():
    """Not a hypothetical. This is what `bar_end` returned for forex before the
    market model existed, and it is why the model had to exist: the bar reads
    complete the instant it appears, while it is still accumulating."""
    from llreclaim.bars import NSE

    ts = at(FRIDAY, 17, 0)
    assert bar_end(ts, "60m", NSE) == at(FRIDAY, 15, 30)
    assert bar_end(ts, "60m", NSE) < ts, "an end earlier than the bar's own start"
    assert bar_is_complete(ts, "60m", at(FRIDAY, 17, 1), NSE), \
        "which is exactly the wrong answer"


def test_a_continuous_market_takes_no_clip():
    from llreclaim.bars import FOREX

    for hour in (11, 17, 22):
        ts = at(FRIDAY, hour, 0)
        assert bar_end(ts, "60m", FOREX) == ts + timedelta(hours=1), hour


def test_an_evening_forex_bar_is_forming_until_its_hour_is_up():
    """The measurement that justified the model: at 20:09 IST the 19:30 bar had
    half an hour left to run."""
    from llreclaim.bars import FOREX

    ts = at(FRIDAY, 19, 30)
    assert not bar_is_complete(ts, "60m", at(FRIDAY, 20, 9), FOREX)
    assert not bar_is_complete(ts, "60m", at(FRIDAY, 20, 29), FOREX)
    assert bar_is_complete(ts, "60m", at(FRIDAY, 20, 30), FOREX)


def test_a_five_minute_forex_bar_completes_on_the_five():
    """The interval the scheduler is being exercised at tonight."""
    from llreclaim.bars import FOREX

    ts = at(FRIDAY, 20, 10)
    assert not bar_is_complete(ts, "5m", at(FRIDAY, 20, 14), FOREX)
    assert bar_is_complete(ts, "5m", at(FRIDAY, 20, 15), FOREX)


def test_a_continuous_daily_bar_runs_to_midnight_not_to_1530():
    """Conservative by up to the two hours between the Friday forex close and
    midnight IST. Holding a finished bar back briefly is the safe direction; the
    other way writes a forming one."""
    from llreclaim.bars import FOREX

    ts = at(FRIDAY, 0, 0)
    assert bar_end(ts, "1d", FOREX) == at(date(2026, 12, 19), 0, 0)
    assert not bar_is_complete(ts, "1d", at(FRIDAY, 23, 59), FOREX)


def test_forex_trades_into_saturday_and_nse_does_not():
    """Forex runs to 17:00 New York Friday, which is 03:30 Saturday in IST."""
    from llreclaim.bars import FOREX, NSE

    saturday = date(2026, 12, 19)
    assert FOREX.trades_on(saturday)
    assert not NSE.trades_on(saturday)
    for m in (FOREX, NSE):
        assert m.trades_on(FRIDAY)
        assert not m.trades_on(date(2026, 12, 20)), "Sunday"


# --- the write guard, on a continuous market -------------------------------- #

def test_a_forming_forex_bar_is_not_written(tmp_path):
    """The guard committed for NSE would have been actively harmful here: under
    NSE rules every one of these evening bars reads complete."""
    from llreclaim.bars import FOREX

    fx = BarCache(tmp_path / "forex", market=FOREX)
    stamps = [at(FRIDAY, 17, 0), at(FRIDAY, 18, 0), at(FRIDAY, 19, 0),
              at(FRIDAY, 20, 0)]
    stats = fx.merge("EURUSD=X", "60m", frame(stamps),
                     now=at(FRIDAY, 20, 30))

    assert stats.total == 3, "the 20:00 bar was still forming at 20:30"
    kept = fx.read("EURUSD=X", "60m")
    assert list(kept.index) == stamps[:3]


def test_the_same_forex_fetch_an_hour_later_writes_the_lot(tmp_path):
    from llreclaim.bars import FOREX

    fx = BarCache(tmp_path / "forex", market=FOREX)
    stamps = [at(FRIDAY, 17, 0), at(FRIDAY, 18, 0), at(FRIDAY, 19, 0),
              at(FRIDAY, 20, 0)]
    stats = fx.merge("EURUSD=X", "60m", frame(stamps), now=at(FRIDAY, 21, 0))
    assert stats.total == 4


def test_an_equity_cache_and_a_forex_cache_disagree_on_the_same_bar(tmp_path):
    """The same stamp, the same instant, two correct answers. That is the whole
    reason the market is a property of the cache instance."""
    from llreclaim.bars import FOREX, NSE

    stamps = [at(FRIDAY, 17, 0)]
    now = at(FRIDAY, 17, 30)

    nse = BarCache(tmp_path / "bars", market=NSE)
    fx = BarCache(tmp_path / "forex", market=FOREX)

    assert nse.merge("RELIANCE", "60m", frame(stamps), now=now).total == 1
    assert fx.merge("EURUSD=X", "60m", frame(stamps), now=now).total == 0
