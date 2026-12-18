"""Persistence: what is kept, and what the UI can ask of it.

The property worth guarding is that an unsuccessful tick is still recorded.
Dropping it would make the UI fall back to the previous board and present it
under the current time — the same stale-answer-as-fresh failure the bar logic
exists to prevent, one layer up.
"""

from __future__ import annotations

import pytest
from conftest import FRIDAY, MONDAY, at

from app.registry import Hit
from app.runner import NO_NEW_DATA, OK, ScanRun
from app.session import HOURLY
from app.store import Store


@pytest.fixture()
def store(tmp_path) -> Store:
    return Store(tmp_path / "scans.db")


def _run(status=OK, hits=(), minute=10, note="") -> ScanRun:
    out = ScanRun(timeframe=HOURLY, fired_at=at(FRIDAY, 11, minute),
                  status=status, scanned=218, note=note)
    out.hits = list(hits)
    out.bar_labels = {"closed": "2026-12-18 10:15 (closed)"}
    return out


def _hit(symbol="NMDC", scanner="h_bull_full", distance=1.0) -> Hit:
    return Hit(symbol=symbol, scanner_id=scanner, close=100.0, barrier=99.0,
               barrier_name="SMA20", distance_pct=distance,
               bar_label="2026-12-18 10:15 (closed)")


def test_a_run_round_trips(store):
    run_id = store.save(_run(hits=[_hit(), _hit("SAIL", distance=2.0)]))
    row = store.latest(HOURLY)
    assert row.id == run_id
    assert row.status == OK and row.hits == 2 and row.scanned == 218
    assert row.bar_labels == {"closed": "2026-12-18 10:15 (closed)"}


def test_hits_come_back_in_full(store):
    run_id = store.save(_run(hits=[_hit()]))
    hit, = store.hits(run_id)
    assert hit.symbol == "NMDC" and hit.barrier_name == "SMA20"
    assert hit.bar_label == "2026-12-18 10:15 (closed)"


def test_a_run_with_no_new_data_is_still_recorded(store):
    """So the UI can say 'checked at 11:10, nothing new' instead of showing the
    10:10 board as though it were current."""
    store.save(_run(status=NO_NEW_DATA, note="newest bar is 2026-12-17"))
    row = store.latest(HOURLY)
    assert row.status == NO_NEW_DATA and row.hits == 0
    assert not row.ok and "2026-12-17" in row.note


def test_the_newest_run_and_the_newest_working_run_are_both_reachable(store):
    good = store.save(_run(hits=[_hit()], minute=10))
    bad = store.save(_run(status=NO_NEW_DATA, minute=40))
    assert store.latest(HOURLY).id == bad
    assert store.latest(HOURLY, only_ok=True).id == good


def test_latest_is_none_on_an_empty_store(store):
    assert store.latest(HOURLY) is None


def test_history_answers_whether_a_name_keeps_showing_up(store):
    for minute in (10, 40):
        store.save(_run(hits=[_hit("NMDC"), _hit("SAIL")], minute=minute))
    store.save(_run(hits=[_hit("NMDC")], minute=50))
    assert len(store.history("NMDC")) == 3
    assert len(store.history("SAIL")) == 2
    assert store.history("nmdc")[0]["timeframe"] == HOURLY, "case-insensitive"


def test_history_of_an_unseen_name_is_empty_not_an_error(store):
    assert store.history("NOTLISTED") == []


def test_runs_are_newest_first(store):
    ids = [store.save(_run(minute=m)) for m in (10, 20, 30)]
    assert [r.id for r in store.runs(HOURLY)] == list(reversed(ids))


def test_the_health_view_reports_one_row_per_timeframe(store):
    store.save(_run(minute=10))
    store.save(_run(minute=40, status=NO_NEW_DATA))
    last = store.last_run_per_timeframe()
    assert set(last) == {HOURLY}
    assert last[HOURLY]["status"] == NO_NEW_DATA, "the LAST one, not the best"


def test_deleting_a_run_takes_its_hits_with_it(store):
    """Pruning must not leave orphan rows that `history` would still find."""
    run_id = store.save(_run(hits=[_hit()]))
    with store._conn() as c:
        c.execute("DELETE FROM scan_run WHERE id = ?", (run_id,))
    assert store.hits(run_id) == []
    assert store.history("NMDC") == []


def test_a_second_store_on_the_same_file_sees_the_first_ones_runs(tmp_path):
    """The scheduler writes from its thread and the API reads from another."""
    path = tmp_path / "scans.db"
    run_id = Store(path).save(_run(hits=[_hit()]))
    assert Store(path).latest(HOURLY).id == run_id


# --- what a number means travels with it ------------------------------------ #

def test_the_metric_name_round_trips(store):
    """`distance_pct` is 'clear by' for a breakout, 'width' for a narrow CPR
    and 'spread' for a squeeze. Without the name the reader would take all
    three for the same quantity."""
    run = _run(hits=[
        Hit("NMDC", "h_bull_full", 100.0, 99.0, "SMA20", 1.0, "clear by",
            "bar"),
        Hit("SAIL", "h_narrow_weekly_cpr", 100.0, 100.2, "weekly TC", 0.08,
            "width", "bar"),
        Hit("LTM", "h_squeeze", 100.0, 101.0, "weekly cluster", 1.2, "spread",
            "bar"),
    ])
    run_id = store.save(run)
    got = {h.symbol: h.metric_name for h in store.hits(run_id)}
    assert got == {"NMDC": "clear by", "SAIL": "width", "LTM": "spread"}


def test_history_carries_the_metric_name_too(store):
    store.save(_run(hits=[Hit("SAIL", "h_squeeze", 100.0, 101.0, "cluster",
                              1.2, "spread", "bar")]))
    assert store.history("SAIL")[0]["metric_name"] == "spread"


def test_an_older_database_gains_the_new_columns(tmp_path):
    """`CREATE TABLE IF NOT EXISTS` will not add a column to a table that
    already exists, so a file written by the previous version must be migrated
    or every read of a new field fails."""
    import sqlite3
    path = tmp_path / "old.db"
    with sqlite3.connect(path) as c:
        c.executescript("""
            CREATE TABLE scan_run (
                id INTEGER PRIMARY KEY, timeframe TEXT NOT NULL,
                fired_at TEXT NOT NULL, status TEXT NOT NULL,
                note TEXT NOT NULL DEFAULT '',
                bar_labels TEXT NOT NULL DEFAULT '{}',
                scanned INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE scan_hit (
                id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL,
                scanner_id TEXT NOT NULL, symbol TEXT NOT NULL,
                close REAL NOT NULL, barrier REAL NOT NULL,
                barrier_name TEXT NOT NULL DEFAULT '',
                distance_pct REAL NOT NULL,
                bar_label TEXT NOT NULL DEFAULT '');
            INSERT INTO scan_run (timeframe, fired_at, status)
                VALUES ('60m', '2026-12-18T10:10:00+05:30', 'ok');
            INSERT INTO scan_hit (run_id, scanner_id, symbol, close, barrier,
                                  distance_pct)
                VALUES (1, 'h_bull_full', 'NMDC', 100.0, 99.0, 1.0);
        """)

    store = Store(path)                      # migrates on construction
    row = store.latest(HOURLY)
    assert row is not None and row.warnings == ()
    assert store.hits(row.id)[0].metric_name == "clear by", "sane default"
