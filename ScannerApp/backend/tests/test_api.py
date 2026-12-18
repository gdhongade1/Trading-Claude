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
    assert {"h_bull_full", "h_bull_below200", "h_bull_full_atc",
            "h_bear_full"} <= ids


def test_a_scanner_carries_its_conditions_so_the_ui_can_show_them(client):
    full = next(s for s in client.get("/api/scanners").json()["scanners"]
                if s["id"] == "h_bull_full")
    assert full["above_smas"] == [20, 50, 200]
    assert full["above_cprs"] == [DAILY, WEEKLY, MONTHLY]
    assert full["side"] == "bullish" and full["mode"] == "closed"
    assert full["timeframe"] == "hourly", "the UI speaks in names, not intervals"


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
    _store_run(service, hits=[_hit("FAR", distance=8.0),
                              _hit("NEAR", distance=0.2),
                              _hit("MID", distance=3.0)])
    body = client.get("/api/scans/latest?timeframe=hourly").json()
    rows = next(s for s in body["scanners"]
                if s["id"] == "h_bull_full")["hits"]
    assert [r["symbol"] for r in rows] == ["NEAR", "MID", "FAR"]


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
