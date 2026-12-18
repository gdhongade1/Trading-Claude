"""Scan history in SQLite.

### Why history and not just the latest board

A latest-only store cannot answer "has this name been on the list three days
running", which is the question that separates a setup building from a name
that qualified once on a noisy bar. Keeping every run costs almost nothing —
thirty scanners over a year of ticks is a few hundred thousand rows — and it is
not recoverable later, because the bars that produced a 10:10 reading are gone
by 11:10.

### Why an unsuccessful run is still recorded

A tick that found no new data is a fact about the market, and it must be
stored, or the UI falls back to the previous board and shows it under the
current time. That is the same wrong-bar failure one level up: a stale answer
presented as a fresh one. So `no_new_data` and `error` runs are written with
zero hits, and the API reports the newest run and the newest *successful* run
separately, letting the UI say "checked at 11:10, nothing new; the board below
is from 10:10".

### Threading

APScheduler writes from its own thread while FastAPI reads from another, so
every call opens its own connection rather than sharing one — sqlite3 objects
are not safe to pass between threads. WAL mode keeps a read during a write from
blocking. At one write per tick this costs nothing measurable.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from .registry import Hit
from .runner import OK, ScanRun

SCHEMA = """
CREATE TABLE IF NOT EXISTS scan_run (
    id         INTEGER PRIMARY KEY,
    timeframe  TEXT    NOT NULL,
    fired_at   TEXT    NOT NULL,
    status     TEXT    NOT NULL,
    note       TEXT    NOT NULL DEFAULT '',
    bar_labels TEXT    NOT NULL DEFAULT '{}',
    scanned    INTEGER NOT NULL DEFAULT 0,
    warnings   TEXT    NOT NULL DEFAULT '[]'
);

CREATE TABLE IF NOT EXISTS scan_hit (
    id           INTEGER PRIMARY KEY,
    run_id       INTEGER NOT NULL REFERENCES scan_run(id) ON DELETE CASCADE,
    scanner_id   TEXT    NOT NULL,
    symbol       TEXT    NOT NULL,
    close        REAL    NOT NULL,
    barrier      REAL    NOT NULL,
    barrier_name TEXT    NOT NULL DEFAULT '',
    distance_pct REAL    NOT NULL,
    metric_name  TEXT    NOT NULL DEFAULT 'clear by',
    bar_label    TEXT    NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS ix_run_tf   ON scan_run(timeframe, fired_at DESC);
CREATE INDEX IF NOT EXISTS ix_hit_run  ON scan_hit(run_id, scanner_id);
CREATE INDEX IF NOT EXISTS ix_hit_sym  ON scan_hit(symbol);
"""


# Columns added after the first release. `CREATE TABLE IF NOT EXISTS` will not
# add a column to a table that already exists, so an existing database needs
# them applied explicitly — otherwise every read of a new field fails on a file
# written by the previous version.
MIGRATIONS = (
    ("scan_run", "warnings", "TEXT NOT NULL DEFAULT '[]'"),
    # What `distance_pct` means for this row: "clear by", "width", "spread" or
    # "room to". Without it a narrow-CPR row and a breakout row look identical
    # and the number would be read as the wrong quantity.
    ("scan_hit", "metric_name", "TEXT NOT NULL DEFAULT 'clear by'"),
)


@dataclass(frozen=True, slots=True)
class RunRow:
    id: int
    timeframe: str
    fired_at: str
    status: str
    note: str
    bar_labels: dict
    scanned: int
    hits: int = 0
    warnings: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return self.status == OK

    def as_dict(self) -> dict:
        return {"id": self.id, "timeframe": self.timeframe,
                "fired_at": self.fired_at, "status": self.status,
                "note": self.note, "bar_labels": self.bar_labels,
                "scanned": self.scanned, "hits": self.hits,
                "warnings": list(self.warnings)}


def _run_row(row: sqlite3.Row) -> RunRow:
    keys = row.keys()
    return RunRow(id=row["id"], timeframe=row["timeframe"],
                  fired_at=row["fired_at"], status=row["status"],
                  note=row["note"], bar_labels=json.loads(row["bar_labels"]),
                  scanned=row["scanned"],
                  hits=row["hits"] if "hits" in keys else 0,
                  warnings=tuple(json.loads(row["warnings"] or "[]")
                                 if "warnings" in keys else ()))


class Store:
    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as c:
            c.executescript(SCHEMA)
            self._migrate(c)

    @staticmethod
    def _migrate(conn: sqlite3.Connection) -> None:
        for table, column, spec in MIGRATIONS:
            have = {r["name"] for r in
                    conn.execute(f"PRAGMA table_info({table})")}
            if column not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {spec}")

    @contextmanager
    def _conn(self):
        conn = sqlite3.connect(self.path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    # --- writing ----------------------------------------------------------- #

    def save(self, run: ScanRun) -> int:
        """Record one tick. Returns the run id."""
        with self._conn() as c:
            cur = c.execute(
                "INSERT INTO scan_run (timeframe, fired_at, status, note, "
                "bar_labels, scanned, warnings) VALUES (?,?,?,?,?,?,?)",
                (run.timeframe, run.fired_at.isoformat(), run.status, run.note,
                 json.dumps(run.bar_labels), run.scanned,
                 json.dumps(run.warnings)))
            run_id = int(cur.lastrowid)
            if run.hits:
                c.executemany(
                    "INSERT INTO scan_hit (run_id, scanner_id, symbol, close, "
                    "barrier, barrier_name, distance_pct, metric_name, "
                    "bar_label) VALUES (?,?,?,?,?,?,?,?,?)",
                    [(run_id, h.scanner_id, h.symbol, h.close, h.barrier,
                      h.barrier_name, h.distance_pct, h.metric_name,
                      h.bar_label)
                     for h in run.hits])
        return run_id

    def prune(self, keep_days: int = 180) -> int:
        """Drop runs older than `keep_days`. Returns how many went."""
        with self._conn() as c:
            cur = c.execute(
                "DELETE FROM scan_run WHERE fired_at < "
                "datetime('now', ?)", (f"-{int(keep_days)} days",))
            return cur.rowcount

    # --- reading ----------------------------------------------------------- #

    _SELECT = ("SELECT r.*, (SELECT COUNT(*) FROM scan_hit h "
               "WHERE h.run_id = r.id) AS hits FROM scan_run r")

    def latest(self, timeframe: str, *, only_ok: bool = False
               ) -> RunRow | None:
        """The newest run for a timeframe, optionally the newest that worked."""
        sql = f"{self._SELECT} WHERE r.timeframe = ?"
        args: list = [timeframe]
        if only_ok:
            sql += " AND r.status = ?"
            args.append(OK)
        sql += " ORDER BY r.fired_at DESC, r.id DESC LIMIT 1"
        with self._conn() as c:
            row = c.execute(sql, args).fetchone()
        return _run_row(row) if row else None

    def runs(self, timeframe: str | None = None, limit: int = 50
             ) -> list[RunRow]:
        sql = self._SELECT
        args: list = []
        if timeframe:
            sql += " WHERE r.timeframe = ?"
            args.append(timeframe)
        sql += " ORDER BY r.fired_at DESC, r.id DESC LIMIT ?"
        args.append(int(limit))
        with self._conn() as c:
            return [_run_row(r) for r in c.execute(sql, args)]

    def hits(self, run_id: int) -> list[Hit]:
        with self._conn() as c:
            rows = c.execute(
                "SELECT * FROM scan_hit WHERE run_id = ? "
                "ORDER BY scanner_id, distance_pct", (run_id,)).fetchall()
        return [Hit(symbol=r["symbol"], scanner_id=r["scanner_id"],
                    close=r["close"], barrier=r["barrier"],
                    barrier_name=r["barrier_name"],
                    distance_pct=r["distance_pct"],
                    metric_name=r["metric_name"], bar_label=r["bar_label"])
                for r in rows]

    def history(self, symbol: str, limit: int = 200) -> list[dict]:
        """Every appearance of one name, newest first.

        The question this exists for: a symbol showing up on four consecutive
        ticks is a different signal from one that appeared once.
        """
        with self._conn() as c:
            rows = c.execute(
                "SELECT h.scanner_id, h.close, h.barrier, h.barrier_name, "
                "h.distance_pct, h.metric_name, h.bar_label, r.timeframe, "
                "r.fired_at "
                "FROM scan_hit h JOIN scan_run r ON r.id = h.run_id "
                "WHERE h.symbol = ? ORDER BY r.fired_at DESC LIMIT ?",
                (symbol.upper(), int(limit))).fetchall()
        return [dict(r) for r in rows]

    def last_run_per_timeframe(self) -> dict[str, dict]:
        """For the health endpoint: did each timeframe's last tick work?"""
        with self._conn() as c:
            rows = c.execute(
                f"{self._SELECT} WHERE r.id IN "
                "(SELECT MAX(id) FROM scan_run GROUP BY timeframe)"
            ).fetchall()
        return {r["timeframe"]: _run_row(r).as_dict() for r in rows}
