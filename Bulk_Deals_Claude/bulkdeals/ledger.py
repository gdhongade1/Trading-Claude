"""Persistent deal ledger (SQLite).

The old pipeline was amnesiac: each run saw one file and forgot it. The edge in
bulk-deal data is *repeat* accumulation by the same fund family across sessions,
which is invisible without history. Everything in scoring.py and backtest.py
reads from here.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

import pandas as pd

from .config import Config, load_config
from .entities import normalise_stock
from .logging_setup import get_logger
from .paths import ensure_dir
from .version import CODE_VERSION

log = get_logger("ledger")

SCHEMA = """
CREATE TABLE IF NOT EXISTS deals (
    deal_key    TEXT PRIMARY KEY,
    stock       TEXT NOT NULL,
    stock_key   TEXT,
    symbol      TEXT,
    isin        TEXT,
    client      TEXT NOT NULL,
    client_raw  TEXT,
    family      TEXT,
    tier        TEXT,
    action      TEXT NOT NULL,
    deal_date   TEXT NOT NULL,
    price       REAL,
    quantity    REAL,
    value       REAL,
    exchange    TEXT,
    deal_type   TEXT,
    traded_pct  REAL,
    source_file TEXT,
    ingested_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_deals_stock_date ON deals(stock_key, deal_date);
CREATE INDEX IF NOT EXISTS idx_deals_family     ON deals(family);
CREATE INDEX IF NOT EXISTS idx_deals_tier       ON deals(tier);

CREATE TABLE IF NOT EXISTS insider_trades (
    trade_key     TEXT PRIMARY KEY,
    stock         TEXT,
    stock_key     TEXT,
    isin          TEXT,
    person        TEXT,
    person_raw    TEXT,
    category      TEXT,
    insider_tier  TEXT,
    is_promoter   INTEGER,
    action        TEXT,
    mode          TEXT,
    signal        TEXT,
    deal_date     TEXT,
    reported_date TEXT,
    quantity      REAL,
    price         REAL,
    value         REAL,
    post_holding  REAL,
    traded_pct    REAL,
    source_file   TEXT,
    ingested_at   TEXT
);
CREATE INDEX IF NOT EXISTS idx_insider_stock ON insider_trades(stock_key, deal_date);
CREATE INDEX IF NOT EXISTS idx_insider_signal ON insider_trades(signal);

CREATE TABLE IF NOT EXISTS runs (
    run_id       TEXT PRIMARY KEY,
    kind         TEXT,
    started_at   TEXT,
    finished_at  TEXT,
    code_version TEXT,
    config_hash  TEXT,
    inputs       TEXT,
    stats        TEXT
);

CREATE TABLE IF NOT EXISTS signals (
    signal_id   TEXT PRIMARY KEY,
    run_id      TEXT,
    signal_date TEXT,
    stock       TEXT,
    symbol      TEXT,
    family      TEXT,
    tier        TEXT,
    quantity    REAL,
    value       REAL,
    price       REAL,
    traded_pct  REAL,
    whale       INTEGER,
    created_at  TEXT
);
CREATE INDEX IF NOT EXISTS idx_signals_stock ON signals(stock, signal_date);
"""


def _text(*candidates: Any, default: str = "") -> str:
    """First non-missing value as a string.

    `a or b` is unusable here: pandas NA raises TypeError on __bool__ rather
    than being falsy, and str(NA) yields the literal "<NA>".
    """
    for value in candidates:
        if value is None:
            continue
        try:
            if pd.isna(value):
                continue
        except (TypeError, ValueError):
            pass
        text = str(value).strip()
        if text and text.lower() not in {"nan", "<na>", "none"}:
            return text
    return default


def _num(value: Any, default: float = 0.0) -> float:
    if value is None:
        return default
    try:
        if pd.isna(value):
            return default
    except (TypeError, ValueError):
        pass
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def deal_key(row: Any) -> str:
    date = pd.Timestamp(row["date"]).strftime("%Y%m%d")
    return "|".join([
        _text(row.get("stock_key"), row.get("stock")).upper(),
        _text(row.get("client_key"), row.get("client")),
        date,
        _text(row.get("action")),
        f"{_num(row.get('price')):.4f}",
        f"{_num(row.get('quantity')):.0f}",
    ])


class Ledger:
    def __init__(self, cfg: Config | None = None, db_path: str | Path | None = None) -> None:
        self.cfg = cfg or load_config()
        if db_path is None:
            db_path = ensure_dir(self.cfg.get("paths.data", "data")) / "deals.sqlite"
        self.db_path = Path(db_path)
        self._init_schema()

    def _init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(SCHEMA)
            self._ensure_columns(conn, "deals", {"stock_key": "TEXT"})

    @staticmethod
    def _ensure_columns(conn: sqlite3.Connection, table: str, columns: dict[str, str]) -> None:
        """Add columns introduced after a database was first created."""
        existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        for name, decl in columns.items():
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    # ------------------------------------------------------------------ #

    def upsert_deals(self, df: pd.DataFrame, symbol: str | None = None) -> int:
        """Insert deals, ignoring anything already recorded. Returns new rows."""
        if df.empty:
            return 0
        now = datetime.now().isoformat(timespec="seconds")
        rows = []
        for _, r in df.iterrows():
            rows.append((
                deal_key(r),
                _text(r.get("stock")),
                _text(r.get("stock_key"), r.get("stock")),
                # Only a resolved exchange symbol belongs here. The sheet's
                # `Code` column is a scrip code, not something a data provider
                # will accept, so it is left for the resolver to derive later.
                symbol,
                None if pd.isna(r.get("isin")) else str(r.get("isin")),
                str(r.get("client", "")),
                str(r.get("client_raw", "")),
                str(r.get("family", "")),
                str(r.get("tier", "")),
                str(r.get("action", "")),
                pd.Timestamp(r["date"]).strftime("%Y-%m-%d"),
                float(r.get("price") or 0),
                float(r.get("quantity") or 0),
                float(r.get("value") or 0),
                None if pd.isna(r.get("exchange")) else str(r.get("exchange")),
                None if pd.isna(r.get("deal_type")) else str(r.get("deal_type")),
                None if pd.isna(r.get("traded_pct")) else float(r.get("traded_pct")),
                str(r.get("source_file", "")),
                now,
            ))
        with self.connect() as conn:
            before = conn.execute("SELECT COUNT(*) FROM deals").fetchone()[0]
            conn.executemany(
                "INSERT OR IGNORE INTO deals VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows
            )
            after = conn.execute("SELECT COUNT(*) FROM deals").fetchone()[0]
        added = after - before
        log.debug("ledger: %d rows offered, %d new", len(rows), added)
        return added

    def upsert_insider(self, df: pd.DataFrame) -> int:
        """Insider disclosures live in their own table, never mixed with deals."""
        if df.empty:
            return 0
        now = datetime.now().isoformat(timespec="seconds")
        rows = []
        for _, r in df.iterrows():
            date = pd.Timestamp(r["date"]).strftime("%Y-%m-%d") if pd.notna(r.get("date")) else ""
            # No price in the key — see the note in insider.load_insider.
            key = "|".join([
                _text(r.get("stock_key")), _text(r.get("person")), date,
                _text(r.get("signal")), f"{_num(r.get('quantity')):.0f}",
            ])
            rows.append((
                key, _text(r.get("stock")), _text(r.get("stock_key")), _text(r.get("isin")),
                _text(r.get("person")), _text(r.get("person_raw")), _text(r.get("category")),
                _text(r.get("insider_tier")), int(bool(r.get("is_promoter"))),
                _text(r.get("action")), _text(r.get("mode")), _text(r.get("signal")),
                date,
                pd.Timestamp(r["reported"]).strftime("%Y-%m-%d") if pd.notna(r.get("reported")) else "",
                _num(r.get("quantity")), _num(r.get("price")), _num(r.get("value")),
                _num(r.get("post_holding")), _num(r.get("traded_pct")),
                _text(r.get("source_file")), now,
            ))
        with self.connect() as conn:
            before = conn.execute("SELECT COUNT(*) FROM insider_trades").fetchone()[0]
            conn.executemany(
                "INSERT OR IGNORE INTO insider_trades VALUES (" + ",".join("?" * 21) + ")", rows
            )
            after = conn.execute("SELECT COUNT(*) FROM insider_trades").fetchone()[0]
        return after - before

    def insider_history(
        self, stock: str | None = None, since: str | None = None,
        promoters_only: bool = False,
    ) -> pd.DataFrame:
        sql = "SELECT * FROM insider_trades WHERE 1=1"
        params: list[Any] = []
        if stock:
            sql += " AND stock_key = ?"
            params.append(normalise_stock(stock))
        if since:
            sql += " AND deal_date >= ?"
            params.append(since)
        if promoters_only:
            sql += " AND is_promoter = 1"
        sql += " ORDER BY deal_date"
        with self.connect() as conn:
            df = pd.read_sql_query(sql, conn, params=params)
        if not df.empty:
            df["date"] = pd.to_datetime(df["deal_date"], errors="coerce")
            df["is_promoter"] = df["is_promoter"].astype(bool)
        return df

    def history(
        self,
        stock: str | None = None,
        since: str | None = None,
        tier: str | list[str] | None = None,
        action: str | None = None,
    ) -> pd.DataFrame:
        sql = "SELECT * FROM deals WHERE 1=1"
        params: list[Any] = []
        if stock:
            sql += " AND stock_key = ?"
            params.append(normalise_stock(stock))
        if since:
            sql += " AND deal_date >= ?"
            params.append(since)
        if tier:
            tiers = [tier] if isinstance(tier, str) else list(tier)
            sql += f" AND tier IN ({','.join('?' * len(tiers))})"
            params.extend(tiers)
        if action:
            sql += " AND action = ?"
            params.append(action)
        sql += " ORDER BY deal_date"
        with self.connect() as conn:
            df = pd.read_sql_query(sql, conn, params=params)
        if not df.empty:
            df["deal_date"] = pd.to_datetime(df["deal_date"])
        return df

    def start_run(self, kind: str, inputs: list[str]) -> str:
        run_id = f"{kind}-{datetime.now():%Y%m%dT%H%M%S}"
        with self.connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO runs VALUES (?,?,?,?,?,?,?,?)",
                (run_id, kind, datetime.now().isoformat(timespec="seconds"), None,
                 CODE_VERSION, self.cfg.fingerprint, json.dumps(inputs), None),
            )
        return run_id

    def finish_run(self, run_id: str, stats: dict) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE runs SET finished_at = ?, stats = ? WHERE run_id = ?",
                (datetime.now().isoformat(timespec="seconds"), json.dumps(stats, default=str), run_id),
            )

    def record_signals(self, run_id: str, signals: pd.DataFrame) -> int:
        if signals.empty:
            return 0
        now = datetime.now().isoformat(timespec="seconds")
        rows = []
        for _, r in signals.iterrows():
            date = pd.Timestamp(r["date"]).strftime("%Y-%m-%d")
            sid = f"{date}|{str(r['stock']).upper()}|{r['family']}"
            rows.append((
                sid, run_id, date, _text(r.get("stock")),
                _text(r.get("symbol"), r.get("symbol_hint")),
                _text(r.get("family")), _text(r.get("tier")),
                _num(r.get("quantity")), _num(r.get("value")), _num(r.get("price")),
                None if pd.isna(r.get("traded_pct")) else float(r.get("traded_pct")),
                int(r.get("whale") is True), now,
            ))
        with self.connect() as conn:
            conn.executemany("INSERT OR REPLACE INTO signals VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
        return len(rows)

    def signals(self, since: str | None = None) -> pd.DataFrame:
        sql, params = "SELECT * FROM signals", []
        if since:
            sql += " WHERE signal_date >= ?"
            params.append(since)
        sql += " ORDER BY signal_date DESC, value DESC"
        with self.connect() as conn:
            return pd.read_sql_query(sql, conn, params=params)

    def summary(self) -> dict:
        with self.connect() as conn:
            def one(q: str) -> Any:
                r = conn.execute(q).fetchone()
                return r[0] if r else None
            return {
                "db": str(self.db_path),
                "deals": one("SELECT COUNT(*) FROM deals") or 0,
                "stocks": one("SELECT COUNT(DISTINCT stock_key) FROM deals") or 0,
                "families": one("SELECT COUNT(DISTINCT family) FROM deals") or 0,
                "earliest": one("SELECT MIN(deal_date) FROM deals"),
                "latest": one("SELECT MAX(deal_date) FROM deals"),
                "runs": one("SELECT COUNT(*) FROM runs") or 0,
                "signals": one("SELECT COUNT(*) FROM signals") or 0,
                "insider_trades": one("SELECT COUNT(*) FROM insider_trades") or 0,
            }
