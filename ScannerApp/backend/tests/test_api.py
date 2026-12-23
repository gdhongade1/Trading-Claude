"""The REST surface, against a fake cache and a temp database. No network.

The assertion that matters: every board says which bar it was computed from and
whether that bar had closed. A list of symbols without that is not an answer —
"above the weekly TC" is a different claim about a candle that has closed than
about one still being built — so the shape of the response is tested, not just
its contents.

The routes are mounted on a bare app rather than `app.main:app`, which would
start the scheduler and fire a startup tick.
"""

from __future__ import annotations

import pytest
from conftest import FRIDAY, MONDAY, at, bar
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_runner import FakeCache, _daily, _hourly_day

from app import api, config
from app.service import scanners as service_scanners
from app.registry import Hit
from app.runner import NO_NEW_DATA, OK, ScanRun
from app.service import Service
from app.session import DAILY, HOURLY, MONTHLY, WEEKLY
from app.store import Store


@pytest.fixture()
def service(tmp_path) -> Service:
    daily = _daily(250, 100.0)
    cache = FakeCache({("TEST", HOURLY): _hourly_day(FRIDAY, [100] * 5),
                       ("TEST", DAILY): daily,
                       ("TEST", WEEKLY): daily,
                       ("TEST", MONTHLY): daily})
    return Service(settings=config.settings(), cache=cache,
                   store=Store(tmp_path / "scans.db"), symbols=["TEST"])


@pytest.fixture()
def client(service) -> TestClient:
    app = FastAPI()
    app.include_router(api.router)
    api.use(service)
    return TestClient(app)


def _hit(symbol="NMDC", scanner="h_bull_full", distance=1.0) -> Hit:
    return Hit(symbol=symbol, scanner_id=scanner, close=100.0, barrier=99.0,
               barrier_name="SMA20", distance_pct=distance,
               bar_label="2026-12-18 10:15 (closed)")


def _store_run(service, *, status=OK, hits=(), minute=10) -> int:
    run = ScanRun(timeframe=HOURLY, fired_at=at(FRIDAY, 11, minute),
                  status=status, scanned=1)
    run.hits = list(hits)
    run.bar_labels = {"closed": "2026-12-18 10:15 (closed)"}
    return service.store.save(run)


# --- the registry ------------------------------------------------------------ #

def test_scanners_lists_the_registry(client):
    body = client.get("/api/scanners").json()
    ids = {s["id"] for s in body["scanners"]}
    assert {"h_bull_full", "h_bull_below200", "h_bull_above20_weekly",
            "h_bear_full"} <= ids


def test_a_scanner_carries_its_conditions_so_the_ui_can_show_them(client):
    full = next(s for s in client.get("/api/scanners").json()["scanners"]
                if s["id"] == "h_bull_full")
    assert full["above_smas"] == [20, 50, 200]
    assert full["above_cprs"] == [DAILY, WEEKLY, MONTHLY]
    assert full["side"] == "bullish" and full["mode"] == "closed"
    assert full["timeframe"] == "hourly", "the UI speaks in names, not intervals"


def test_a_panel_says_whether_it_lists_a_crossing_or_a_state(client):
    """`describe()` prints "crossed in this session" from this field. Without it
    the gate is invisible in the UI and a name the reader knows is above its
    stack reads as a missing row rather than as old news."""
    by_id = {s["id"]: s for s in client.get("/api/scanners").json()["scanners"]}
    assert by_id["h_bull_full"]["fresh_sessions"] == 0
    # A narrow CPR is a state, and a setup that dates its own break says so
    # through
    # its own fields instead. Both must come back negative, not absent.
    assert by_id["h_squeeze"]["fresh_sessions"] < 0
    assert by_id["h_bull_llcrc"]["fresh_sessions"] < 0


def test_a_reclaim_panel_says_how_far_the_high_must_be_cleared(client):
    """The panel prints these. Without them "closed through its high" reads as
    satisfied by a single tick, which is exactly the row that was reported."""
    by_id = {s["id"]: s for s in client.get("/api/scanners").json()["scanners"]}
    reclaim = by_id["h_bull_llcrc"]
    assert reclaim["min_breach_pct"] > 0
    assert reclaim["require_ll_upper_wick"] is True
    # A scanner that asks nothing of reclaims reports the inert defaults rather
    # than omitting the keys, so the UI can test them without a guard.
    assert by_id["h_bull_full"]["min_breach_pct"] == 0
    assert by_id["h_bull_full"]["require_ll_upper_wick"] is False


# --- the board ---------------------------------------------------------------- #

def test_an_empty_store_gives_an_empty_board_not_an_error(client):
    body = client.get("/api/scans/latest?timeframe=hourly").json()
    assert body["checked"] is None and body["showing"] is None
    assert len(body["scanners"]) == len(
        [s for s in service_scanners() if s["timeframe"] == "hourly"])
    assert all(s["hits"] == [] for s in body["scanners"])


def test_the_board_groups_hits_under_their_scanner(client, service):
    _store_run(service, hits=[_hit("NMDC"), _hit("SAIL"),
                              _hit("TATASTEEL", "h_bear_full")])
    body = client.get("/api/scans/latest?timeframe=hourly").json()
    by_id = {s["id"]: s for s in body["scanners"]}
    assert {h["symbol"] for h in by_id["h_bull_full"]["hits"]} == {"NMDC", "SAIL"}
    assert [h["symbol"] for h in by_id["h_bear_full"]["hits"]] == ["TATASTEEL"]
    assert by_id["h_bull_below200"]["hits"] == []


def test_every_row_says_which_bar_it_came_from(client, service):
    """The single most important field in the response."""
    _store_run(service, hits=[_hit()])
    body = client.get("/api/scans/latest?timeframe=hourly").json()
    row = next(s for s in body["scanners"]
               if s["id"] == "h_bull_full")["hits"][0]
    assert row["bar"] == "2026-12-18 10:15 (closed)"
    assert body["showing"]["bar_labels"]["closed"] == "2026-12-18 10:15 (closed)"


def test_rows_are_ordered_closest_to_the_barrier_first(client, service):
    # Real F&O names, because the board filters rows to the selected universe
    # and invented tickers belong to none of them. NMDC is in F&O but NOT in
    # Nifty 50, which the universe-filter tests below rely on.
    _store_run(service, hits=[_hit("RELIANCE", distance=8.0),
                              _hit("INFY", distance=0.2),
                              _hit("NMDC", distance=3.0)])
    body = client.get("/api/scans/latest?timeframe=hourly").json()
    rows = next(s for s in body["scanners"]
                if s["id"] == "h_bull_full")["hits"]
    assert [r["symbol"] for r in rows] == ["INFY", "NMDC", "RELIANCE"]


def test_a_stale_board_says_so_and_names_both_runs(client, service):
    """The failure this prevents: showing the 10:10 board under the 11:10
    timestamp because 11:10 found nothing."""
    good = _store_run(service, hits=[_hit()], minute=10)
    bad = _store_run(service, status=NO_NEW_DATA, minute=40)

    body = client.get("/api/scans/latest?timeframe=hourly").json()
    assert body["stale"] is True
    assert body["checked"]["id"] == bad
    assert body["checked"]["status"] == NO_NEW_DATA
    assert body["showing"]["id"] == good
    assert body["showing"]["status"] == OK
    # The hits shown belong to the run named in `showing`, not to `checked`.
    assert sum(len(s["hits"]) for s in body["scanners"]) == 1


def test_a_current_board_is_not_marked_stale(client, service):
    _store_run(service, hits=[_hit()])
    body = client.get("/api/scans/latest?timeframe=hourly").json()
    assert body["stale"] is False
    assert body["checked"]["id"] == body["showing"]["id"]


# --- timeframe naming ---------------------------------------------------------- #

@pytest.mark.parametrize("name", ["hourly", "60m", "HOURLY", " hourly "])
def test_a_timeframe_can_be_named_either_way(client, name):
    assert client.get("/api/scans/latest", params={"timeframe": name}
                      ).status_code == 200


def test_an_unknown_timeframe_is_a_400_naming_the_valid_ones(client):
    r = client.get("/api/scans/latest?timeframe=fortnightly")
    assert r.status_code == 400
    assert "hourly" in r.json()["detail"]


# --- history -------------------------------------------------------------------- #

def test_history_counts_a_names_appearances(client, service):
    for minute in (10, 20, 30):
        _store_run(service, hits=[_hit("NMDC")], minute=minute)
    body = client.get("/api/scans/history?symbol=nmdc").json()
    assert body["symbol"] == "NMDC" and body["appearances"] == 3
    assert body["rows"][0]["scanner_id"] == "h_bull_full"


def test_history_of_an_unseen_name_is_empty(client):
    body = client.get("/api/scans/history?symbol=NOTLISTED").json()
    assert body["appearances"] == 0 and body["rows"] == []


def test_history_requires_a_symbol(client):
    assert client.get("/api/scans/history").status_code == 422


def test_runs_lists_recent_ticks(client, service):
    for minute in (10, 20):
        _store_run(service, minute=minute)
    body = client.get("/api/scans/runs?timeframe=hourly").json()
    assert len(body["runs"]) == 2
    assert body["runs"][0]["fired_at"] > body["runs"][1]["fired_at"]


# --- running a tick --------------------------------------------------------------- #

def test_a_manual_tick_scans_and_stores(client, service):
    body = client.post("/api/scans/run",
                       params={"timeframe": "hourly", "fetch_live": False}
                       ).json()
    assert body["timeframe"] == "hourly"
    assert body["run_id"] > 0
    assert service.store.latest(HOURLY).id == body["run_id"]


def test_a_manual_tick_does_not_fetch_when_told_not_to(client, service):
    """`fetch_live=false` is how the app is checked against the CLI after the
    close, with no network in the way."""
    body = client.post("/api/scans/run",
                       params={"timeframe": "hourly", "fetch_live": False}
                       ).json()
    assert "60m:" not in body["note"], "a fetch would have been noted"


def test_health_reports_the_last_run_of_each_timeframe(client, service):
    _store_run(service, status=NO_NEW_DATA, minute=40)
    body = client.get("/api/health").json()
    assert body["runs"][HOURLY]["status"] == NO_NEW_DATA
    assert body["symbols"] == 1
    assert HOURLY in body["cache"]


def test_health_survives_a_broken_cache(tmp_path):
    """The health endpoint is what you call *because* something is wrong, so it
    must not be the thing that fails."""
    class Broken:
        root = "?"

        def read(self, *_):
            raise OSError("cache gone")

    svc = Service(settings=config.settings(), cache=Broken(),
                  store=Store(tmp_path / "s.db"), symbols=["TEST"])
    app = FastAPI()
    app.include_router(api.router)
    api.use(svc)
    body = TestClient(app).get("/api/health").json()
    assert "cache gone" in body["cache_error"]


# --- the universe filter ----------------------------------------------------- #
#
# The board scans the UNION of the offered universes once and filters rows by
# membership when they are read. These assert the two halves of that bargain:
# the filter actually filters, and nothing disappears without being said.

def test_the_offered_universes_are_all_inside_what_is_scanned():
    """The invariant the whole design rests on.

    If a universe were offered as a filter but not covered by the scan, its
    panel would come back empty and read as a quiet market. Asserted against
    the real config, because that is where the mistake would be made.
    """
    scanned = set(config.scan_universe())
    for name in config.offered():
        members = set(config.universe(name))
        assert members <= scanned, (
            f"{name} has {len(members - scanned)} symbol(s) outside the "
            f"scanned union")


def test_all_is_the_union_of_the_other_offered_lists():
    """"All" is the UNFILTERED view of what the board already scans, not a
    sixth index. Resolved from `offered()` rather than written into CPR's
    universe.yaml, so the two definitions cannot drift apart and leave rows
    hidden behind a button labelled "All" - which is the only way this tab
    could lie."""
    others = [n for n in config.offered() if n != config.ALL]
    union: set[str] = set()
    for name in others:
        union |= set(config.universe(name))
    assert set(config.universe(config.ALL)) == union
    assert set(config.scan_universe()) == union


def test_all_contributes_nothing_to_the_union_it_is_made_of():
    """`scan_universe` iterates `offered()`, which now contains "all". Without
    the skip that is unbounded recursion rather than a wrong number, so this
    test passing at all is most of the assertion."""
    assert config.ALL in config.offered()
    assert len(config.scan_universe()) > 0


def test_all_is_the_tab_the_board_opens_on():
    """Asked for as the default so a tick's rows are not hidden behind a
    filter on first look."""
    assert config.settings().universe == config.ALL


def test_offering_only_all_is_a_configuration_error():
    """On its own the union is empty, so the board would scan nothing while
    looking configured - the quiet failure `check()` exists to catch."""
    from dataclasses import replace as _replace
    broken = _replace(config.settings(), universe_offer=(config.ALL,))
    assert any("universe.offer" in line for line in broken.check())


def test_the_nifty_tiers_nest_inside_each_other():
    """Not a config test - a property of the OUTPUT the user will check.
    Nifty 50's list must be a subset of Nifty 100's, and so on up."""
    tiers = ["nifty50", "nifty100", "nifty200", "nifty500"]
    sets = [set(config.universe(t)) for t in tiers]
    for small, big, a, b in zip(sets, sets[1:], tiers, tiers[1:]):
        assert small <= big, f"{a} is not contained in {b}"


def test_the_filter_keeps_only_names_in_the_chosen_universe(client, service):
    # NMDC is in F&O but not in Nifty 50; RELIANCE is in both.
    _store_run(service, hits=[_hit("RELIANCE"), _hit("NMDC")])

    def symbols(universe):
        body = client.get(
            f"/api/scans/latest?timeframe=hourly&universe={universe}").json()
        rows = next(s for s in body["scanners"]
                    if s["id"] == "h_bull_full")["hits"]
        return {r["symbol"] for r in rows}

    assert symbols("fno") == {"RELIANCE", "NMDC"}
    assert symbols("nifty50") == {"RELIANCE"}
    # The end-to-end path for the synthetic universe: `service.members("all")`
    # has to resolve through `config.universe` to the scanned union, not raise
    # on a name CPR's universe.yaml has never heard of.
    assert symbols("all") == {"RELIANCE", "NMDC"}


def test_the_board_says_which_universe_it_filtered_to(client, service):
    _store_run(service, hits=[_hit("RELIANCE")])
    body = client.get(
        "/api/scans/latest?timeframe=hourly&universe=nifty50").json()
    assert body["universe"] == "nifty50"
    assert body["universe_size"] == 50
    # What this run covered, which the fixture narrows - distinct from what
    # the buttons can ever show, which the config fixes.
    assert body["scanned_universe"] == len(service.symbols)
    assert "nifty50" in body["universes"]


def test_no_universe_given_uses_the_configured_default(client, service):
    _store_run(service, hits=[_hit("RELIANCE")])
    body = client.get("/api/scans/latest?timeframe=hourly").json()
    assert body["universe"] == config.settings().universe


def test_an_unknown_universe_is_a_readable_error_not_an_empty_board(client,
                                                                   service):
    """An empty board is indistinguishable from a quiet market. This is the one
    case where the app knows the difference, so it says so."""
    _store_run(service, hits=[_hit("RELIANCE")])
    resp = client.get("/api/scans/latest?timeframe=hourly&universe=nifty7")
    assert resp.status_code == 400
    assert "nifty7" in resp.json()["detail"]
    assert "nifty50" in resp.json()["detail"]


def test_a_row_no_filter_can_show_is_reported_rather_than_vanishing(client,
                                                                   service):
    """Drift: a stored run naming a symbol that is in none of the offered
    universes. It disappears under all five buttons, so the board says why."""
    _store_run(service, hits=[_hit("RELIANCE"), _hit("DELISTEDCO")])
    body = client.get("/api/scans/latest?timeframe=hourly").json()
    notes = body["universe_notes"]
    assert len(notes) == 1
    assert "DELISTEDCO" in notes[0]
    assert "universe.offer" in notes[0]


def test_a_clean_run_carries_no_drift_note(client, service):
    _store_run(service, hits=[_hit("RELIANCE")])
    body = client.get("/api/scans/latest?timeframe=hourly").json()
    assert body["universe_notes"] == []


def test_the_universes_endpoint_lists_the_buttons_and_the_default(client,
                                                                 service):
    body = client.get("/api/universes").json()
    assert body["universes"] == list(config.offered())
    assert body["default"] == config.settings().universe
    assert body["scanned"] == len(service.symbols)


# --- out to the broker ------------------------------------------------------- #
#
# This button shipped once pointing at the terminal's bare URL, because the
# deep-link was tested by watching the address bar while switching instruments
# and seeing it never change. That tested the wrong direction: tradingcharts
# does not WRITE the symbol into the URL, but it does READ one on load. The
# tests below guard the shape the frontend builds its URL from, so the same
# mistake has to be made deliberately next time.

def test_the_terminal_route_carries_everything_the_button_needs(client):
    """The frontend builds the URL; this is the whole vocabulary it gets."""
    body = client.get("/api/terminal").json()
    for key in ("enabled", "url", "name", "symbol_param", "interval_param",
                "intervals"):
        assert key in body, key
    assert isinstance(body["intervals"], dict)


def test_every_board_the_terminal_can_reach_has_an_interval_code(client):
    """A board with no code still deep-links the SYMBOL and lands on the
    terminal's default timeframe, so a missing entry is a silent downgrade
    rather than a failure. That is exactly why it is asserted here.

    Forex is excluded on purpose: this terminal is Indian cash equity and a
    currency pair would not resolve at all.
    """
    body = client.get("/api/terminal").json()
    if not body["interval_param"]:
        pytest.skip("this terminal takes no timeframe")
    for board in ("hourly", "daily", "weekly"):
        assert body["intervals"].get(board), (
            f"no terminal timeframe code for the {board} board - the Trade "
            f"button will open on whatever timeframe it last showed")


def test_a_terminal_with_no_deep_link_is_still_a_valid_answer():
    """The clipboard fallback is a supported configuration, not a bug state:
    the next broker may well keep its instrument in app state. An empty
    `symbol_param` must come back as "" rather than vanish, because the
    frontend branches on it."""
    term = config.Terminal(enabled=True, name="x", url="https://example.test")
    assert term.symbol_param == ""
    assert term.interval_param == ""
    assert term.intervals == {}
