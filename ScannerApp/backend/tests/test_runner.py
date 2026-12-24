"""The tick: which bar each mode reads, and what a tick with no data does.

These are the tests the whole design exists for. Reading the wrong bar is this
toolchain's most expensive failure — correct arithmetic on a candle that does
not exist yet, reported with the same confidence as a real answer — so the
properties asserted here are not conveniences:

    a CLOSED scanner never sees the forming bar
    a tick with no bar for the current period records no_new_data, not hits
    bars are read once per tick no matter how many scanners ask

No network, no real cache: a fake reader and a frozen clock, so what is being
tested is the decision and not the data.
"""

from __future__ import annotations

from datetime import date, datetime

import pytest
from conftest import FRIDAY, MONDAY, at, bar

from app import levels, runner
from app.registry import Mode, Scanner, Side
from app.runner import NO_NEW_DATA, NOT_TRADING_DAY, OK, ScanRun, TickReader
from app.session import DAILY, HOURLY, MONTHLY, WEEKLY

SUNDAY = date(2026, 12, 20)


def board(board_id: str = HOURLY):
    """The NSE board for an interval.

    `runner.run` takes a Board rather than a bare string since forex arrived:
    the forex board reads 60m too, so one string could no longer be both the
    board's identity and the bars it reads.
    """
    from app import boards
    return boards.get(board_id)


class FakeCache:
    """Hand-built bars, and a count of how often each read was served."""

    root = "<fake>"            # BarCache exposes it; health reports it

    def __init__(self, series: dict[tuple[str, str], list]) -> None:
        self.series = series
        self.calls: list[tuple[str, str]] = []

    def read(self, symbol: str, interval: str) -> list:
        self.calls.append((symbol, interval))
        return list(self.series.get((symbol, interval), []))


def _hourly_day(day: date, closes: list[float]) -> list:
    """One bar per hour from 09:15, each with the given close."""
    return [bar(day, 9 + i, 15, close=c) for i, c in enumerate(closes)]


def _daily(days: int, close: float, end: date = FRIDAY) -> list:
    """`days` daily bars ending on `end`, every one at the same price.

    A flat series puts every SMA exactly at the close, so a test that wants a
    scanner to fire can move the final close and know the averages sit below.
    """
    from datetime import timedelta
    out = []
    d = end
    while len(out) < days:
        if d.weekday() < 5:
            out.append(bar(d, 9, 15, close=close, high=close + 1,
                           low=close - 1))
        d -= timedelta(days=1)
    return list(reversed(out))


def _cache(hourly: list, daily: list, symbol: str = "TEST",
           weekly: list | None = None) -> FakeCache:
    """Weekly and monthly default to the daily series.

    Not a shortcut: in the real cache they are RESAMPLED from daily, so a test
    that wants them to disagree with it has to say so explicitly — which is
    what `weekly` is for.
    """
    return FakeCache({(symbol, HOURLY): hourly,
                      (symbol, DAILY): daily,
                      (symbol, WEEKLY): daily if weekly is None else weekly,
                      (symbol, MONTHLY): daily})


# --- the property the design exists for ------------------------------------- #

def test_a_closed_scanner_never_sees_the_forming_bar():
    """The forming bar's values WOULD qualify; the closed scanner must not use
    them.

    Built so the last closed bar (100) fails the scanner and the forming bar
    (500) would pass it. A CLOSED scanner that fired here would be reading a
    candle that has not finished.
    """
    hourly = _hourly_day(FRIDAY, [100, 100, 100, 100, 500])   # 13:15 forming
    daily = _daily(10, 100.0)
    cache = _cache(hourly, daily)
    now = at(FRIDAY, 13, 45)                      # 13:15 bar still forming

    closed = Scanner(id="c", timeframe=HOURLY, side=Side.LONG, label="c",
                     group="g", above_smas=(3,), mode=Mode.CLOSED)
    atc = Scanner(id="a", timeframe=HOURLY, side=Side.LONG, label="a",
                  group="g", above_smas=(3,), mode=Mode.ABOUT_TO_CLOSE)

    out = ScanRun(timeframe=HOURLY, fired_at=now)
    reader = TickReader(cache)
    runner._scan_symbol(out, "TEST", reader, (closed, atc),
                        {Mode.CLOSED, Mode.ABOUT_TO_CLOSE}, board(HOURLY), now, (3,))

    fired = {h.scanner_id for h in out.hits}
    assert "a" in fired, "the forming bar at 500 clears a 3-bar SMA"
    assert "c" not in fired, "the closed scanner must not have seen 500"


def test_each_mode_reports_its_own_bar():
    hourly = _hourly_day(FRIDAY, [100, 101, 102, 103, 104])
    cache = _cache(hourly, _daily(10, 100.0))
    now = at(FRIDAY, 13, 45)

    out = ScanRun(timeframe=HOURLY, fired_at=now)
    runner._scan_symbol(out, "TEST", TickReader(cache), (),
                        {Mode.CLOSED, Mode.ABOUT_TO_CLOSE}, board(HOURLY), now, ())

    assert out.bar_labels["closed"] == "2026-12-18 12:15 (closed)"
    assert out.bar_labels["about_to_close"] == "2026-12-18 13:15 (forming)"


# --- reading the bars once --------------------------------------------------- #

def test_bars_are_read_once_per_symbol_and_interval():
    """Thirty scanners must not mean thirty reads. A full F&O scan is 26s of
    disk, so re-reading per scanner would not fit between 10:10 and 10:15."""
    cache = _cache(_hourly_day(FRIDAY, [100] * 5), _daily(10, 100.0))
    reader = TickReader(cache)
    for _ in range(20):
        reader.read("TEST", HOURLY)
        reader.read("TEST", DAILY)
    assert reader.reads == 2
    assert len(cache.calls) == 2


def test_the_reader_is_a_drop_in_for_the_cache():
    """levels.build takes it unchanged, which is the point of duck-typing it."""
    # levels is imported at module scope
    cache = _cache(_hourly_day(FRIDAY, [100, 101, 102, 103]), _daily(10, 100.0))
    view = levels.build("TEST", TickReader(cache), HOURLY, at(FRIDAY, 13, 45),
                        sma_periods=(3,), forming=False)
    # Four bars from 09:15 run to 12:15, which has closed by 13:45.
    assert view is not None and view.close == 103.0
    assert view.choice.label == "2026-12-18 12:15 (closed)"


# --- ticks that should not produce a board ----------------------------------- #

def test_a_weekend_tick_does_not_scan():
    cache = _cache(_hourly_day(FRIDAY, [100] * 5), _daily(10, 100.0))
    out = runner.run(board(HOURLY), cache, ["TEST"], at(SUNDAY, 11, 10),
                     fetch_live=False)
    assert out.status == NOT_TRADING_DAY
    assert out.hits == [] and out.scanned == 0
    assert not cache.calls, "a non-trading day must not even read"


def test_a_tick_with_no_bar_for_today_records_no_new_data():
    """A holiday, or a provider outage. Either way the honest answer is 'no
    data', not the last session's board under this tick's timestamp."""
    cache = _cache(_hourly_day(MONDAY, [100] * 5), _daily(10, 100.0))
    out = runner.run(board(HOURLY), cache, ["TEST"], at(FRIDAY, 11, 10),
                     fetch_live=False)
    assert out.status == NO_NEW_DATA
    assert out.hits == []
    assert "2026-12-14" in out.note and "2026-12-18" in out.note


def test_a_symbol_with_no_bars_at_all_is_an_error_not_an_empty_board():
    cache = FakeCache({})
    out = runner.run(board(HOURLY), cache, ["TEST"], at(FRIDAY, 11, 10),
                     fetch_live=False)
    assert out.status == "error" and "no 60m bars" in out.note


def test_a_board_with_no_scanners_does_not_silently_come_back_empty():
    """An empty board and a board nobody registered scanners for look identical
    on screen. The second is a configuration error and says so."""
    from app.boards import Board
    from llreclaim.bars import NSE

    nowhere = Board("5m", NSE, "5m", "fno")
    out = runner.run(nowhere, FakeCache({}), ["TEST"], at(FRIDAY, 11, 10),
                     fetch_live=False)
    assert out.status == "error"
    assert "no scanners" in out.note


def test_an_unknown_board_id_names_the_ones_that_exist():
    """The lookup refuses rather than inventing a board. `run` can only be
    reached through a Board, so a typo must fail here, where it can say what
    was meant."""
    from app import boards

    with pytest.raises(KeyError, match="no board"):
        boards.get("hourly")        # a LABEL, not a board id
    assert boards.get(HOURLY).interval == HOURLY


# --- staleness is judged by period, not by date ------------------------------- #

def test_a_weekly_bar_stamped_monday_is_current_on_friday():
    """The bug this guards: weekly bars carry the Monday of their week, so a
    date comparison would call every Tuesday-to-Friday weekly scan stale."""
    daily = _daily(250, 100.0)
    cache = FakeCache({("TEST", WEEKLY): [bar(MONDAY, 9, 15, close=100.0)],
                       ("TEST", DAILY): daily})
    out = runner.run(board(WEEKLY), cache, ["TEST"], at(FRIDAY, 12, 0),
                     fetch_live=False)
    # No weekly scanners registered yet, so this asserts the staleness check
    # rather than a board.
    assert out.status != NO_NEW_DATA


def test_newest_session_samples_rather_than_reading_everything():
    series = {(f"S{i}", HOURLY): _hourly_day(FRIDAY, [100]) for i in range(40)}
    cache = FakeCache(series)
    reader = TickReader(cache)
    got = runner.newest_session(reader, [f"S{i}" for i in range(40)], HOURLY,
                                probe=5)
    assert got == FRIDAY
    assert reader.reads == 5, "the check must stay cheap enough to run first"


# --- ordering ----------------------------------------------------------------- #

def test_hits_come_back_closest_to_the_barrier_first():
    """A name needing 0.2% is a different proposition from one needing 8%, and
    the near ones are the actionable end of the list."""
    from app.registry import Hit
    out = ScanRun(timeframe=HOURLY, fired_at=at(FRIDAY, 11, 10))
    out.hits = [Hit("FAR", "h_bull_full", 100, 92, "SMA20", 8.0),
                Hit("NEAR", "h_bull_full", 100, 99.8, "SMA20", 0.2),
                Hit("MID", "h_bull_full", 100, 97, "SMA20", 3.0)]
    assert [h.symbol for h in out.by_scanner()["h_bull_full"]] == \
        ["NEAR", "MID", "FAR"]


def test_every_registered_scanner_appears_even_with_no_hits():
    """So the UI shows an empty section rather than dropping it — 'nothing
    qualified' and 'this scanner did not run' must look different."""
    out = ScanRun(timeframe=HOURLY, fired_at=at(FRIDAY, 11, 10))
    grouped = out.by_scanner()
    assert set(grouped) >= {"h_bull_full", "h_bull_below200",
                            "h_bull_above20_weekly", "h_bear_full"}
    assert all(v == [] for v in grouped.values())


# --- a gap in the settled history ------------------------------------------- #

def test_a_hole_behind_today_is_warned_about_not_hidden(monkeypatch):
    """Found live on 18 Dec: `1d/` was current through the 17th while `60m/`
    stopped on the 15th, so every hourly average jumped two sessions. The
    overlay supplied a bar for today, so the run reported `ok` and nothing said
    the window was wrong.

    Reproduced the way it actually happened: the SETTLED cache ends on the
    15th and today's bars arrive from the live store on top.
    """
    from app import live
    settled = _hourly_day(date(2026, 12, 15), [100] * 5)
    cache = _cache(settled, _daily(10, 100.0))

    monkeypatch.setattr(live, "fetch",
                        lambda *_a, **_k: live.FetchReport(interval=HOURLY,
                                                           got=1, bars=5))
    monkeypatch.setattr(live, "read",
                        lambda _s, iv: _hourly_day(FRIDAY, [100] * 5)
                        if iv == HOURLY else [])

    # A 3-bar average, because a 15-bar fixture cannot produce the board's real
    # 200 and this test is about the HOLE, not about depth. Left at the default
    # it would also warn that TEST is too young, which is true and not the point.
    out = runner.run(board(HOURLY), cache, ["TEST"], at(FRIDAY, 13, 45),
                     sma_periods=(3,))

    assert out.status == OK, f"the overlay supplies today: {out.note}"
    assert len(out.warnings) == 1, out.warnings
    assert "2026-12-15" in out.warnings[0]
    assert "2 trading day" in out.warnings[0]


def test_a_complete_history_warns_about_nothing():
    bars = (_hourly_day(date(2026, 12, 16), [100] * 5)
            + _hourly_day(date(2026, 12, 17), [100] * 5)
            + _hourly_day(FRIDAY, [100] * 5))
    out = runner.run(board(HOURLY), _cache(bars, _daily(10, 100.0)), ["TEST"],
                     at(FRIDAY, 13, 45), fetch_live=False, sma_periods=(3,))
    assert out.warnings == []


def test_a_symbol_too_young_for_the_deepest_average_is_named():
    """208 of 218 F&O names have the 200 weekly bars the weekly board's slowest
    average needs; ten are recent listings that do not. `rolling_sma` returns
    None and no scanner needing the 200 can fire for them — correct, and
    indistinguishable in the output from "tested, no setup". So it is said.
    """
    bars = _hourly_day(FRIDAY, [100] * 5)
    out = runner.run(board(HOURLY), _cache(bars, _daily(10, 100.0)), ["TEST"],
                     at(FRIDAY, 13, 45), fetch_live=False,
                     sma_periods=(3, 200))

    assert out.scanned == 1, "it was tested, not dropped"
    assert out.thin == ["TEST"]
    assert any("too young" in w and "TEST" in w for w in out.warnings), \
        out.warnings


def test_the_gap_is_measured_against_the_settled_cache_not_the_overlay():
    """Read through the overlaying reader it would always look current, which
    is exactly how the live gap stayed invisible."""
    settled = _hourly_day(date(2026, 12, 15), [100] * 5)
    cache = _cache(settled, _daily(10, 100.0))
    basis, newest, behind = runner.settled_gap(cache, ["TEST"], HOURLY, FRIDAY)
    assert basis == HOURLY
    assert newest == date(2026, 12, 15) and behind == 2


def test_a_weekend_does_not_count_as_a_gap():
    """Monday's scan is not two days behind because Saturday and Sunday
    happened."""
    bars = _hourly_day(date(2026, 12, 18), [100] * 5)          # Friday
    cache = _cache(bars, _daily(10, 100.0))
    *_, behind = runner.settled_gap(cache, ["TEST"], HOURLY, MONDAY_NEXT)
    assert behind == 0


def test_a_weekly_history_is_judged_by_the_daily_series_it_derives_from():
    """A weekly bar is stamped with its MONDAY, so counting weekdays from the
    stamp calls it three days behind every Thursday — a warning on a perfectly
    current history. The same count made a monthly bar stamped 1 Dec look
    twelve days behind on the 18th.

    Weekly and monthly bars do not come from the provider at all: CPR's
    derive.py resamples them from the daily series. So the only thing that can
    make a weekly bar stale is a stale daily bar, and that is what to measure.
    """
    weekly = [bar(date(2026, 12, 14), 0, 0, 100.0)]        # this week's Monday
    cache = _cache([], _daily(10, 100.0), weekly=weekly)

    basis, newest, behind = runner.settled_gap(cache, ["TEST"], WEEKLY, FRIDAY)
    assert basis == DAILY, "the weekly stamp is not the thing to measure"
    assert behind == 0, f"spurious gap: ends {newest}"


def test_a_stale_daily_series_still_surfaces_on_the_weekly_board():
    """The redirection must not silence the warning it exists to report — a
    weekly scan over a daily series that stops on the 15th really is computing
    its averages over a hole."""
    cache = _cache([], _daily(10, 100.0, end=date(2026, 12, 15)),
                   weekly=[bar(date(2026, 12, 14), 0, 0, 100.0)])
    basis, newest, behind = runner.settled_gap(cache, ["TEST"], WEEKLY, FRIDAY)
    assert (basis, newest, behind) == (DAILY, date(2026, 12, 15), 2)


MONDAY_NEXT = date(2026, 12, 21)


# --- the derived intervals ---------------------------------------------------- #
#
# `BarCache.read` answers 1wk by resampling the daily series rather than opening
# a 1wk/ folder, because a period series fetched directly disagrees with one
# built from the days inside it. The reader has to keep that true for the
# forming bar too, which is the one every scan turns on.

def test_a_weekly_bar_is_derived_from_the_daily_series_not_read():
    """The cache's 1wk entry here is a DECOY: a single bar at 999 that no
    correct reader will ever return. If a weekly read ever starts coming from
    its own folder instead of from the days inside the week, this is what
    catches it."""
    daily = _daily(10, 100.0)
    decoy = [bar(date(2026, 12, 14), 0, 0, 999.0)]
    reader = TickReader(FakeCache({("TEST", DAILY): daily,
                                   ("TEST", WEEKLY): decoy}))

    weekly = reader.read("TEST", WEEKLY)
    assert weekly, "nothing derived"
    assert all(b.close == 100.0 for b in weekly), \
        "the decoy leaked in - 1wk was read rather than resampled"


def test_todays_live_bar_reaches_the_weekly_candle(monkeypatch):
    """The Friday noon scan is 3.5 hours before the weekly close, so the whole
    point of it is a weekly bar containing today. Today's daily bar lives in the
    live store, so if the weekly were derived from the SETTLED daily alone it
    would stop at Thursday and the forming bar would be a lie."""
    from app import live
    settled = _daily(10, 100.0, end=date(2026, 12, 17))     # through Thursday
    monkeypatch.setattr(live, "read",
                        lambda _s, iv: [bar(FRIDAY, 9, 15, 150.0)]
                        if iv == DAILY else [])

    reader = TickReader(FakeCache({("TEST", DAILY): settled}),
                        live_intervals=(DAILY,))
    weekly = reader.read("TEST", WEEKLY)

    assert weekly[-1].close == 150.0, "today never reached the weekly bar"
    assert weekly[-1].high == 150.0, "the week's high must include today"


def test_deriving_two_intervals_costs_one_pass_over_the_daily_files():
    """Reading parquet is almost all of a scan's 26 seconds, so the weekly board
    must not pay for the daily series three times over."""
    reader = TickReader(FakeCache({("TEST", DAILY): _daily(400, 100.0)}))
    reader.read("TEST", WEEKLY)
    reader.read("TEST", MONTHLY)
    reader.read("TEST", DAILY)
    assert reader.reads == 1, "the derived reads should be memoised, not re-read"


# --- Dow levels reach the view from the DAILY structure ---------------------- #

def _dow_daily(count: int = 40, start: float = 200.0) -> list:
    """A clean Dow downtrend on daily bars: highs and lows both step down.

    Four bars per leg so a strength-3 pivot detector can confirm them. Mirrors
    DowBreakout's own `descending` fixture, built on this project's `bar()`.
    """
    from datetime import timedelta
    out, level, day = [], start, FRIDAY - timedelta(days=count * 2)
    while len(out) < count:
        for shape in (0.0, -3.0, -6.0, -3.0, 0.0, -3.0, -6.0, -3.0):
            if len(out) >= count:
                break
            while day.weekday() >= 5:
                day += timedelta(days=1)
            price = level + shape
            out.append(bar(day, 9, 15, close=price, high=price + 1.0,
                           low=price - 1.0))
            day += timedelta(days=1)
        level -= 8.0
    return out


def test_an_hourly_dow_scanner_reads_the_daily_structure():
    """The structure is daily and the entry is hourly — that pairing is what
    DowBreakout exists for. So the hourly view's level must come from the DAILY
    series, keyed by the hourly bar's SESSION.
    """
    daily = _dow_daily()
    session_day = daily[-1].session
    hourly = _hourly_day(session_day, [100] * 5)
    reader = TickReader(FakeCache({("TEST", HOURLY): hourly,
                                   ("TEST", DAILY): daily}))

    view = levels.build("TEST", reader, HOURLY, at(session_day, 13, 45),
                        sma_periods=(3,),
                        dow=levels.dow_structure(reader, "TEST", ("long",)))
    assert view is not None
    assert "long" in view.dow, "no Dow level reached the hourly view"
    assert view.dow["long"].side == "long"


def test_the_dow_level_is_the_one_knowable_at_the_previous_close():
    """The lookahead guard, asserted through the app rather than inside
    DowBreakout. `armed_levels` shifts one session, so the level a 13:45 hourly
    view carries must equal the level computed up to the PREVIOUS session —
    never one that needed today's daily bar to confirm.
    """
    from dowbreak.structure import armed_levels
    daily = _dow_daily()
    session_day = daily[-1].session
    reader = TickReader(FakeCache({
        ("TEST", HOURLY): _hourly_day(session_day, [100] * 5),
        ("TEST", DAILY): daily}))

    view = levels.build("TEST", reader, HOURLY, at(session_day, 13, 45),
                        sma_periods=(3,),
                        dow=levels.dow_structure(reader, "TEST", ("long",)))
    # Computed WITHOUT today's daily bar at all: the same answer, which is the
    # definition of "nothing from today leaked into it".
    truncated = armed_levels(daily[:-1], side="long")
    assert view.dow["long"].high == truncated[daily[-2].session].high


def test_no_dow_scanner_on_the_board_means_no_pivot_pass():
    """Each side is its own walk over the daily bars, so the weekly board — which
    has no Dow scanner — must not pay for one."""
    from app import registry
    for timeframe, expected in ((HOURLY, 2), (DAILY, 2), (WEEKLY, 0)):
        sides = {s.side.dow for s in registry.for_timeframe(timeframe)
                 if s.is_dow}
        assert len(sides) == expected, timeframe


def test_the_view_carries_the_previous_bar_of_its_own_timeframe():
    """`prev_close` is what tells a break that just happened from one that
    happened weeks ago, so it must be the previous HOURLY bar on the hourly
    board — not the previous day."""
    hourly = _hourly_day(FRIDAY, [100, 101, 102, 103, 104])
    reader = TickReader(FakeCache({("TEST", HOURLY): hourly,
                                   ("TEST", DAILY): _daily(10, 100.0)}))
    view = levels.build("TEST", reader, HOURLY, at(FRIDAY, 13, 45),
                        sma_periods=(3,))
    assert view.close == 103.0, "the 12:15 bar closed at 13:15"
    assert view.prev_close == 102.0, "the bar before it"


def test_the_earliest_testable_bar_has_no_previous_close():
    reader = TickReader(FakeCache({("TEST", HOURLY): _hourly_day(FRIDAY, [100]),
                                   ("TEST", DAILY): _daily(10, 100.0)}))
    view = levels.build("TEST", reader, HOURLY, at(FRIDAY, 10, 45),
                        sma_periods=(1,))
    assert view.prev_close is None


def test_the_pivot_walk_happens_once_per_symbol_not_once_per_mode():
    """Both modes of a tick share one structure. Computing it inside `build`
    meant four walks over 3,600 daily bars where one does, which showed up as
    eight seconds on the hourly parity run."""
    calls = []

    def counting_armed_levels(daily, side="long", **kw):
        calls.append(side)
        return {}

    import app.levels as L
    real = L.armed_levels
    L.armed_levels = counting_armed_levels
    try:
        reader = TickReader(FakeCache({("TEST", DAILY): _daily(40, 100.0)}))
        L.dow_structure(reader, "TEST", ("long", "short"))
    finally:
        L.armed_levels = real

    assert calls == ["long", "short"], f"walked the pivots {len(calls)} times"


def test_an_hourly_dow_list_says_when_it_is_empty_by_construction():
    """Dow levels are keyed by session and come from the DAILY series. An
    hourly board reading today while the daily series stops at yesterday has no
    level armed for the session it is scanning, so every Dow list is empty —
    and empty looks exactly like "nothing broke out".

    Found running the real hourly board at 18 Dec with the daily cache settled
    through the 17th: both lists read 0, for a reason that had nothing to do
    with the market.
    """
    daily = _daily(40, 100.0, end=date(2026, 12, 17))      # stops yesterday
    hourly = _hourly_day(FRIDAY, [100] * 5)                # today
    out = runner.run(board(HOURLY), _cache(hourly, daily), ["TEST"],
                     at(FRIDAY, 13, 45), fetch_live=False, sma_periods=(3,))

    assert out.status == OK
    assert any("empty by construction" in w for w in out.warnings), out.warnings


def test_a_daily_series_that_reaches_today_warns_about_no_such_thing():
    hourly = _hourly_day(FRIDAY, [100] * 5)
    out = runner.run(board(HOURLY), _cache(hourly, _daily(40, 100.0, end=FRIDAY)),
                     ["TEST"], at(FRIDAY, 13, 45), fetch_live=False,
                     sma_periods=(3,))
    assert not any("empty by construction" in w for w in out.warnings), \
        out.warnings


# --- the two hourly ticks do different jobs ---------------------------------- #
#
# Hourly candles close at :15 and the board is scanned twice per candle:
#
#   :10  five minutes BEFORE the close - the preview, which is the only reason
#        to fire early at all.
#   :18  three minutes AFTER it - so the closed-mode scanners judge the candle
#        that just closed instead of one 55 minutes old.
#
# The hazard is that the second tick also finds a forming bar - three minutes
# old - and would publish a preview of it. `min_progress` refuses that, and
# these assert both halves against the runner rather than against `choose`.

def test_the_preview_tick_reports_both_a_preview_and_a_closed_bar():
    hourly = _hourly_day(FRIDAY, [100, 101, 102, 103, 104])
    cache = _cache(hourly, _daily(10, 100.0))
    now = at(FRIDAY, 13, 10)                   # 12:15 bar closes at 13:15

    out = ScanRun(timeframe=HOURLY, fired_at=now)
    runner._scan_symbol(out, "TEST", TickReader(cache), (),
                        {Mode.CLOSED, Mode.ABOUT_TO_CLOSE}, board(HOURLY),
                        now, (), min_progress=0.75)

    assert out.bar_labels["about_to_close"] == "2026-12-18 12:15 (forming)"
    assert out.bar_labels["closed"] == "2026-12-18 11:15 (closed)"


def test_the_confirmation_tick_reports_no_preview_at_all():
    """The closed label moves on by one candle - that is what the tick is for
    - and the preview disappears rather than showing a three-minute-old bar.
    """
    hourly = _hourly_day(FRIDAY, [100, 101, 102, 103, 104])
    cache = _cache(hourly, _daily(10, 100.0))
    now = at(FRIDAY, 13, 18)                   # 13:15 bar is 3 minutes old

    out = ScanRun(timeframe=HOURLY, fired_at=now)
    runner._scan_symbol(out, "TEST", TickReader(cache), (),
                        {Mode.CLOSED, Mode.ABOUT_TO_CLOSE}, board(HOURLY),
                        now, (), min_progress=0.75)

    assert out.bar_labels["closed"] == "2026-12-18 12:15 (closed)"
    assert "about_to_close" not in out.bar_labels


def test_without_the_gate_the_confirmation_tick_would_publish_noise():
    """The failure this guard exists to prevent, asserted directly: the same
    call with no gate hands the 13:15 bar - three minutes of trading - to an
    'about to close' scanner."""
    hourly = _hourly_day(FRIDAY, [100, 101, 102, 103, 104])
    cache = _cache(hourly, _daily(10, 100.0))
    now = at(FRIDAY, 13, 18)

    out = ScanRun(timeframe=HOURLY, fired_at=now)
    runner._scan_symbol(out, "TEST", TickReader(cache), (),
                        {Mode.CLOSED, Mode.ABOUT_TO_CLOSE}, board(HOURLY),
                        now, ())            # min_progress defaults to 0.0

    assert out.bar_labels["about_to_close"] == "2026-12-18 13:15 (forming)"


def test_the_gate_never_reaches_the_closed_view():
    """A gate that leaked into CLOSED would empty every panel on the board, so
    the closed label must be identical with and without it."""
    hourly = _hourly_day(FRIDAY, [100, 101, 102, 103, 104])
    cache = _cache(hourly, _daily(10, 100.0))
    now = at(FRIDAY, 13, 18)

    labels = []
    for gate in (0.0, 0.75, 1.0):
        out = ScanRun(timeframe=HOURLY, fired_at=now)
        runner._scan_symbol(out, "TEST", TickReader(cache), (), {Mode.CLOSED},
                            board(HOURLY), now, (), min_progress=gate)
        labels.append(out.bar_labels["closed"])
    assert labels == ["2026-12-18 12:15 (closed)"] * 3
