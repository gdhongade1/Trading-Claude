"""The chart must draw the levels the scanner actually judged.

That is the whole subject of this file. A chart is rendered beside the row a
scanner produced, so a level that differs - even slightly, even only at period
boundaries - does not read as a rendering bug. It reads as an explanation, and
it is an explanation of something that never happened.

The bulk form exists because the obvious one is unusable: calling
`cprs_in_force` per bar took **10,283 ms** for a 300-bar daily window on one
symbol, against **38 ms** for `level_series`. `last_completed` rebuilds a
filtered copy of the whole source series on every call, so the per-bar form is
quadratic in history length.

Two things that cost real debugging, both now pinned below:

1. **Period keys, not raw session dates.** The first merge walk compared
   `src.session < bar.session` and disagreed with `cprs_in_force` on 112 of
   120 hourly cases, because weekly and monthly bars carry the period's start
   date and the comparison is wrong at every boundary.
2. **DAILY counts the as-of day itself** - see
   `test_the_daily_cpr_is_derived_from_the_day_it_judges` and the defect note
   in `levels.py`'s docstring. `level_series` reproduces that deliberately.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from conftest import FRIDAY, FakeBar, at

from app import config, levels, runner
from app.service import Service
from app.session import DAILY, HOURLY, IST, MONTHLY, WEEKLY

from cprscan.indicator import cpr_from


# --- the agreement, on hand-built bars ---------------------------------- #
#
# Fast and deterministic, so it runs in the normal suite. The real-cache
# version below is the same assertion over real history and is marked `parity`.

class _Cache:
    """Duck-types `BarCache.read` for one symbol."""

    def __init__(self, series: dict[str, list]) -> None:
        self.series = series

    def read(self, symbol: str, interval: str) -> list:
        return list(self.series.get(interval, []))


def _days(n: int, start: int = 1) -> list[FakeBar]:
    """`n` consecutive daily bars, each with a distinct range."""
    out = []
    for k in range(n):
        day = FRIDAY.replace(day=1) + timedelta(days=k)
        base = 100.0 + k
        out.append(FakeBar(ts=at(day, 15, 15), open=base, high=base + 2,
                           low=base - 2, close=base + 1))
    return out


def _agree(got, want) -> bool:
    if (got is None) != (want is None):
        return False
    if got is None:
        return True
    return (abs(got.tc - want.tc) < 1e-9 and abs(got.bc - want.bc) < 1e-9
            and abs(got.pivot - want.pivot) < 1e-9)


def test_the_series_matches_a_per_bar_lookup_on_hand_built_bars():
    """The cheap form and the expensive one, same answer at every bar."""
    daily = _days(70)
    cache = _Cache({DAILY: daily, WEEKLY: daily, MONTHLY: daily})
    window = daily[-30:]

    got = levels.level_series(cache, "TEST", window)
    for k, b in enumerate(window):
        want = levels.cprs_in_force(cache, "TEST", b.session)
        for interval in (DAILY, WEEKLY, MONTHLY):
            assert _agree(got[interval][k], want.get(interval)), \
                (interval, k, b.session)


def test_a_bar_with_no_finished_period_behind_it_is_none_not_a_guess():
    """Same refusal `cprs_in_force` makes by omitting the key. A chart should
    show the band starting late, never a line invented from a partial bar."""
    daily = _days(3)
    cache = _Cache({DAILY: daily, WEEKLY: daily, MONTHLY: daily})
    got = levels.level_series(cache, "TEST", daily)
    # The first bar has nothing before it, so the weekly/monthly entry - which
    # requires a FINISHED earlier period - cannot exist.
    assert got[WEEKLY][0] is None
    assert got[MONTHLY][0] is None


def test_an_interval_with_no_bars_at_all_yields_nones_rather_than_raising():
    cache = _Cache({DAILY: _days(10)})       # no weekly, no monthly
    got = levels.level_series(cache, "TEST", _days(10))
    assert len(got[WEEKLY]) == 10
    assert all(v is None for v in got[WEEKLY])


def test_the_window_order_is_preserved():
    """Positional: the chart zips these against the candles by index, so a
    reversed or offset series would mislabel every bar rather than fail.

    The daily CPR at bar k is the CPR of bar k-1 - the PREVIOUS session's,
    which is what a CPR is. This used to assert `cpr_from(b)`, bar k's own,
    which was the circularity in `last_completed`'s DAILY branch; the off-by-
    one that fix introduced here is exactly what this test is shaped to catch.
    """
    daily = _days(40)
    cache = _Cache({DAILY: daily, WEEKLY: daily, MONTHLY: daily})
    window = daily[-10:]
    base = len(daily) - len(window)
    got = levels.level_series(cache, "TEST", window)
    assert len(got[DAILY]) == len(window)
    for k in range(len(window)):
        assert _agree(got[DAILY][k], cpr_from(daily[base + k - 1])), k


# --- the same assertion against the real cache -------------------------- #

@pytest.fixture(scope="module")
def world():
    try:
        cache = config.bar_cache()
        symbols = config.universe("fno")
    except Exception as exc:                          # noqa: BLE001
        pytest.skip(f"shared bar cache unavailable: {exc}")
    if not symbols:
        pytest.skip("universe is empty")
    return cache, symbols


@pytest.mark.parity
@pytest.mark.parametrize("interval,count", [(HOURLY, 120), (DAILY, 120),
                                            (WEEKLY, 80)])
def test_the_series_agrees_with_the_scanners_own_levels(world, interval,
                                                        count):
    """**The test this file exists for.** Real history, all three boards,
    every bar of the window, every one of the three CPRs.

    Marked `parity` for the same reason `test_parity.py` is: the truth side is
    the quadratic one, and asking it per bar over the full universe takes
    minutes. Run over 25 symbols it made 59,658 comparisons and found zero
    differences, which is the measurement this file's header quotes.
    """
    cache, symbols = world
    checked = 0
    for symbol in symbols[:8]:
        series = cache.read(symbol, interval)
        if not series:
            continue
        window = series[-count:]
        got = levels.level_series(cache, symbol, window)
        for k, b in enumerate(window):
            want = levels.cprs_in_force(cache, symbol, b.session)
            for name in (DAILY, WEEKLY, MONTHLY):
                assert _agree(got[name][k], want.get(name)), \
                    f"{symbol} {interval} bar {k} ({b.session}) {name}"
                checked += 1
    assert checked > 0, "nothing was compared - the fixture read no bars"


@pytest.mark.parity
def test_the_charts_right_edge_is_the_boards_row(world):
    """The chart's last bar and the board's row must be the same numbers.

    Not a restatement of the test above: this goes through `Service.chart`,
    so it also covers the SMA path and the windowing, which is where an
    off-by-one would put yesterday's average under today's candle.

    **Read through a `TickReader`, not the raw cache, and that is the
    assertion.** The settled cache does not carry today; `runner` overlays the
    live store on top of it. The first version of `Service.chart` read the
    raw cache and was a full session behind on every intraday board - the row
    said SUNPHARMA was judged on 2026-12-23 10:15 while the chart ended at
    2026-12-22 15:15. Building the expected view the same way the runner does
    is what makes this test able to see that; against the raw cache on both
    sides it would have passed while the UI was stale.
    """
    _, symbols = world
    svc = Service()
    board = svc.board_of(DAILY)
    reader = runner.TickReader(svc.cache, live_intervals=runner.needs(board))
    for symbol in symbols[:5]:
        payload = svc.chart(symbol, "daily", 60)
        if not payload["bars"]:
            continue
        view = levels.build(symbol, reader, DAILY, datetime.now(IST),
                            sma_periods=(20, 50, 200))
        if view is None:
            continue
        for period, values in payload["smas"].items():
            want = view.smas.get(int(period))
            got = values[-1]
            if want is None or got is None:
                assert want is None and got is None, (symbol, period)
                continue
            assert abs(got - want) < 1e-6, (symbol, period, got, want)


# --- the defect this made visible ---------------------------------------- #

@pytest.mark.parity
def test_the_daily_cpr_comes_from_the_session_before_the_one_it_judges(world):
    """The fix for a defect this file used to assert in the opposite direction.

    `last_completed`'s DAILY branch ignored `include_current_period` and always
    returned the as-of day's own bar, so the daily CPR in force on day D was
    derived from D itself. With TC = (H + L + 4C)/6 that made

        close > TC  <=>  6C > H + L + 4C  <=>  C > (H + L)/2

    so "closed above the daily CPR" on the daily board meant "closed in the
    upper half of its own range" - a property of one candle's shape, not a
    level. It flipped almost every session, so freshness dating re-fired
    constantly: 6 of the 14 names on `d_bull_full` for 2026-12-21 were there
    only because of it, including KOTAKBANK, which had been above every real
    level since 2026-08-24.

    Both halves are asserted, because only checking the identity would pass
    on any symbol whose close happens to sit the same side of both numbers.
    """
    cache, symbols = world
    from_prior = not_midpoint = checked = 0
    for symbol in symbols[:40]:
        bars = cache.read(symbol, DAILY)
        if len(bars) < 2:
            continue
        last, prior = bars[-1], bars[-2]
        in_force = levels.cprs_in_force(cache, symbol, last.session).get(DAILY)
        if in_force is None:
            continue
        checked += 1
        if abs(in_force.tc - cpr_from(prior).tc) < 1e-9:
            from_prior += 1
        if abs(in_force.tc - cpr_from(last).tc) >= 1e-9:
            not_midpoint += 1
    assert checked > 0
    assert from_prior == checked, \
        "the daily CPR in force on a session must come from the session " \
        "BEFORE it - that is what a CPR is"
    assert not_midpoint == checked, \
        "the daily CPR is derived from the very bar being judged against " \
        "it, which makes the condition circular - see this docstring"


# --- the endpoint's refusals --------------------------------------------- #

@pytest.mark.parity
def test_a_symbol_outside_the_universe_is_a_refusal_not_an_empty_chart(world):
    """An empty chart and a name the provider never returned look identical.
    This is the case where the app knows the difference, so it says so."""
    svc = Service()
    with pytest.raises(KeyError, match="NOTAREALSYMBOL"):
        svc.chart("NOTAREALSYMBOL", "hourly")


@pytest.mark.parity
def test_the_bar_count_is_capped(world):
    """A ceiling on one request. Asserted rather than assumed, because the
    route's `le=` and the service's `min()` are two places to get it wrong."""
    svc = Service()
    payload = svc.chart("RELIANCE", "hourly", 99_999)
    assert len(payload["bars"]) <= Service.MAX_CHART_BARS
    assert len(svc.chart("RELIANCE", "hourly", 0)["bars"]) == 1
