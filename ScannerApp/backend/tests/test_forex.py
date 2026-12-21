"""The second market: a board that is not NSE.

What is actually being tested here is that `market` reaches the places that
decide whether a bar has closed. The scanners themselves are the same
`above_cprs` + `above_smas` shape as `h_bull_full` and need no new coverage —
what forex needed was the session model underneath, not a new kind of test.

No network: a hand-built forex cache and a frozen clock, like everywhere else.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest
from conftest import at, bar

from app import boards, forex, levels, registry, runner
from app.boards import FOREX_BOARD, Board
from app.session import DAILY, HOURLY, WEEKLY, is_trading_day
from llreclaim.bars import FOREX, NSE

FRIDAY = date(2026, 12, 18)
SATURDAY = date(2026, 12, 19)
SUNDAY = date(2026, 12, 20)


class FakeCache:
    root = "<fake forex>"

    def __init__(self, series: dict) -> None:
        self.series = series

    def read(self, symbol: str, interval: str) -> list:
        return list(self.series.get((symbol, interval), []))


def _fx_board(interval: str = "5m") -> Board:
    return Board(FOREX_BOARD, FOREX, interval, "forex")


# --- the board model -------------------------------------------------------- #

def test_the_forex_board_and_the_hourly_board_can_share_an_interval():
    """The whole reason `Board` exists. Before it, one string was both the
    board's identity and the bars it reads, and a 60m forex board would have
    collided with the NSE hourly one."""
    nse = boards.get(HOURLY)
    fx = boards.get(FOREX_BOARD, "60m")

    assert nse.interval == fx.interval == "60m"
    assert nse.id != fx.id
    assert nse.market is not fx.market


def test_the_nse_board_ids_are_still_their_intervals():
    """Deliberate, and worth pinning: these ids are already written into
    scan_run rows, the ?timeframe= parameter and the frontend's tabs. Renaming
    them would cost a store migration to buy nothing."""
    for interval in (HOURLY, DAILY, WEEKLY):
        assert boards.get(interval).id == interval
        assert boards.get(interval).market is NSE


def test_the_forex_interval_comes_from_settings():
    """5m while the schedule is being proven, 60m in production. Nothing else
    about the board differs between them."""
    assert boards.get(FOREX_BOARD, "5m").interval == "5m"
    assert boards.get(FOREX_BOARD, "60m").interval == "60m"


def test_a_disabled_forex_board_is_absent_rather_than_empty():
    assert FOREX_BOARD not in boards.all_boards(forex_enabled=False)
    assert FOREX_BOARD in boards.all_boards()


# --- the session model, through the app ------------------------------------- #

def test_an_evening_forex_bar_is_forming_where_an_nse_one_would_not_be():
    """Under NSE rules `bar_end` for a 19:30 bar is 15:30 — before the bar
    starts — so it reads complete while still accumulating. That is the failure
    the market model was added to prevent, stated at the app layer."""
    from app.session import bar_is_complete

    ts = at(FRIDAY, 19, 30)
    now = at(FRIDAY, 20, 9)
    assert not bar_is_complete(ts, "60m", now, FOREX)
    assert bar_is_complete(ts, "60m", now, NSE), "the wrong answer, pinned"


def test_forex_trades_into_saturday_and_nse_does_not():
    assert is_trading_day(SATURDAY, FOREX)
    assert not is_trading_day(SATURDAY, NSE)
    for market in (FOREX, NSE):
        assert is_trading_day(FRIDAY, market)
        assert not is_trading_day(SUNDAY, market)


def test_a_saturday_forex_tick_is_not_refused_out_of_hand():
    """It must reach the data and answer from it. Forex runs to 03:30 Saturday
    IST; after that the honest answer is `no_new_data`, which the runner already
    gives, not `not_trading_day`."""
    out = runner.run(_fx_board(), FakeCache({}), ["EURUSD=X"],
                     at(SATURDAY, 2, 0), fetch_live=False)
    assert out.status != runner.NOT_TRADING_DAY, out.note


def test_a_sunday_forex_tick_is_refused():
    out = runner.run(_fx_board(), FakeCache({}), ["EURUSD=X"],
                     at(SUNDAY, 2, 0), fetch_live=False)
    assert out.status == runner.NOT_TRADING_DAY
    assert "FX" in out.note


# --- what the board reads --------------------------------------------------- #

def test_the_forex_board_needs_its_own_interval_and_the_daily_series():
    """Its interval for the averages, 1d for the CPRs — which weekly and
    monthly are resampled from. Keyed off the INTERVAL would have sent a 60m
    forex board down the NSE hourly path."""
    assert runner.needs(_fx_board("5m")) == ("5m", DAILY)
    assert runner.needs(_fx_board("60m")) == ("60m", DAILY)


def test_the_forex_board_does_not_use_the_live_store():
    """The live store exists because the SHARED NSE cache must hold only settled
    bars and three other projects read it. The forex cache is this app's own and
    its writer already refuses a forming bar under FX rules, so there is one
    mechanism rather than two."""
    import app.live as live_mod

    called = []
    real = live_mod.fetch
    live_mod.fetch = lambda *a, **k: called.append(a) or real(*a, **k)
    try:
        runner.run(_fx_board(), FakeCache({}), ["EURUSD=X"], at(FRIDAY, 20, 0),
                   fetch_live=False)
    finally:
        live_mod.fetch = real
    assert called == []


# --- the two scanners -------------------------------------------------------- #

def test_the_board_carries_exactly_the_two_scanners_asked_for():
    """Two, not twenty. No bands, coils or Dow reversals were requested, and a
    board of untested lists is worse than a small one."""
    assert [s.id for s in registry.for_timeframe(FOREX_BOARD)] == \
        ["fx_bull_full", "fx_bear_full"]


def test_neither_forex_scanner_reads_a_forming_bar():
    """No ABOUT_TO_CLOSE pair: on the NSE boards that mode exists because the
    schedule fires before the candle closes, and the forex board fires on a
    cadence matched to its own interval."""
    for s in registry.for_timeframe(FOREX_BOARD):
        assert s.mode is registry.Mode.CLOSED, s.id


def test_the_forex_scanners_ask_for_every_cpr_and_every_average():
    bull, bear = (registry.BY_ID["fx_bull_full"],
                  registry.BY_ID["fx_bear_full"])
    assert bull.above_cprs == bear.below_cprs == (DAILY, WEEKLY, "1mo")
    assert bull.above_smas == bear.below_smas == (20, 50, 200)
    assert bull.side is registry.Side.LONG
    assert bear.side is registry.Side.SHORT


def test_the_pairs_are_the_five_that_exist():
    """Gold was asked for and dropped: XAUUSD=X and XAU=X both 404 on this
    provider, and GC=F is COMEX futures with a daily maintenance break — a
    second session shape for one symbol."""
    assert forex.PAIRS == ("EURUSD=X", "USDJPY=X", "USDCHF=X", "USDCAD=X",
                           "GBPUSD=X")
    assert all(p.endswith("=X") for p in forex.PAIRS)


def test_a_pair_is_labelled_without_the_providers_suffix():
    assert forex.label("EURUSD=X") == "EURUSD"


def test_a_forex_ticker_is_not_given_an_nse_suffix():
    """`EURUSD=X.NS` would fetch nothing, silently. The fetcher already knew
    this — `is_native_ticker` keys on the `=` — and these pin that it keeps
    applying to the pairs this board uses."""
    from llreclaim.sources.universe import to_yahoo

    for pair in forex.PAIRS:
        assert to_yahoo(pair) == pair
    assert to_yahoo("RELIANCE") == "RELIANCE.NS"


# --- end to end on hand-built bars ------------------------------------------- #

def _series(end: datetime, count: int, close: float) -> list:
    """`count` five-minute bars ending at `end`, all at one price.

    Counted BACKWARDS from the end, because the board's slowest average is 200
    bars and 200 five-minute bars is nearly 17 hours — a forwards count from
    midnight would run past the day it was meant to land in. Forex is continuous,
    so a series crossing midnight is ordinary rather than a fixture cheat.

    Callers pass enough bars for the PREVIOUS session to have 200 behind it as
    well, not just the final one. Freshness evaluates the conditions at the
    previous session's close using that session's own averages, and a 200 that
    does not exist yet is unknowable, which refuses — correctly, but it would
    make these tests fail for a reason that has nothing to do with barriers.
    """
    out = []
    for i in range(count, 0, -1):
        t = end - timedelta(minutes=5 * i)
        out.append(bar(t.date(), t.hour, t.minute, close=close,
                       high=close + 0.001, low=close - 0.001))
    return out


def _flat_daily(end: date, days: int, close: float) -> list:
    out, day = [], end
    while len(out) < days:
        if day.weekday() < 5:
            out.append(bar(day, 0, 0, close=close, high=close + 0.0010,
                           low=close - 0.0010))
        day -= timedelta(days=1)
    return list(reversed(out))


@pytest.mark.parametrize("final,expected,absent", [
    (1.0500, "fx_bear_full", "fx_bull_full"),
    (1.1500, "fx_bull_full", "fx_bear_full"),
])
def test_a_forex_scanner_fires_on_a_break_beyond_every_level(
        final, expected, absent):
    """A flat history puts all three averages at the price and the CPRs, derived
    from flat daily bars, on top of it. One bar away from that clears or breaks
    every level at once, in whichever direction it went."""
    end = at(FRIDAY, 12, 0)
    flat = _series(end, 500, 1.1000)
    moved = bar(FRIDAY, 12, 0, close=final, high=final + 0.001,
                low=final - 0.001)

    cache = FakeCache({("EURUSD=X", "5m"): flat + [moved],
                       ("EURUSD=X", DAILY): _flat_daily(FRIDAY, 40, 1.1000)})
    out = runner.run(_fx_board(), cache, ["EURUSD=X"], at(FRIDAY, 12, 10),
                     fetch_live=False)

    assert out.status == runner.OK, out.note
    fired = {h.scanner_id for h in out.hits}
    assert expected in fired, (out.warnings, out.note)
    assert absent not in fired


def test_the_forex_barrier_is_the_hardest_level_it_cleared():
    """Same rule as every other board: the highest level price got above, or the
    lowest it got below. Verified live on EURUSD at 20:17 — close 1.06792, the
    daily BC at 1.06795 binding at 0.003%, with the weekly and monthly BCs and
    all three averages further away."""
    end = at(FRIDAY, 12, 0)
    flat = _series(end, 500, 1.1000)
    moved = bar(FRIDAY, 12, 0, close=1.0500, high=1.0501, low=1.0499)

    cache = FakeCache({("EURUSD=X", "5m"): flat + [moved],
                       ("EURUSD=X", DAILY): _flat_daily(FRIDAY, 40, 1.1000)})
    out = runner.run(_fx_board(), cache, ["EURUSD=X"], at(FRIDAY, 12, 10),
                     fetch_live=False)

    hit = next(h for h in out.hits if h.scanner_id == "fx_bear_full")

    # Read the levels off the same view the scanner saw, rather than
    # re-deriving them: a second derivation is a second chance to be wrong, and
    # the claim under test is about the CHOICE among levels, not their values.
    reader = runner.TickReader(cache)
    view = levels.build("EURUSD=X", reader, "5m", at(FRIDAY, 12, 10),
                        sma_periods=(20, 50, 200), market=FOREX)
    undercut = [view.cpr(i).bc for i in (DAILY, WEEKLY, "1mo")] + \
        list(view.smas.values())

    assert hit.barrier == pytest.approx(min(undercut)), \
        "the barrier must be the LOWEST level undercut"
    assert hit.barrier_name == "SMA20", \
        "the 20 is dragged down by the moved bar, so it binds before the CPRs"
    assert hit.distance_pct > 0
