"""Watchlist state — what you've reviewed, entered or dismissed.

Signals used to evaporate between sessions. This keeps a durable per-stock
status so a flagged name is never silently lost.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, asdict
from datetime import datetime
from pathlib import Path

from .config import Config, load_config
from .entities import normalise_stock
from .paths import ensure_dir

STATUSES = ("NEW", "REVIEWING", "ENTERED", "HOLDING", "DISMISSED", "EXITED")


@dataclass
class Entry:
    stock: str
    symbol: str | None = None
    status: str = "NEW"
    first_seen: str = ""
    last_signal: str = ""
    signal_count: int = 0
    last_value_inr: float = 0.0
    grade: str = ""
    note: str = ""
    updated_at: str = ""
    history: list[dict] = field(default_factory=list)

    def as_dict(self) -> dict:
        return asdict(self)


class WatchlistState:
    def __init__(self, cfg: Config | None = None, path: str | Path | None = None) -> None:
        self.cfg = cfg or load_config()
        self.path = Path(path) if path else ensure_dir(self.cfg.get("paths.data", "data")) / "watchlist_state.json"
        self.entries: dict[str, Entry] = {}
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text())
        except json.JSONDecodeError:
            return
        for key, payload in raw.get("entries", {}).items():
            self.entries[key] = Entry(**payload)

    def save(self) -> None:
        payload = {
            "updated_at": datetime.now().isoformat(timespec="seconds"),
            "entries": {k: v.as_dict() for k, v in self.entries.items()},
        }
        self.path.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")

    # ------------------------------------------------------------------ #

    @staticmethod
    def key(stock: str) -> str:
        """"Biocon Ltd." from the daily sheet and "Biocon" from a filename are
        the same watchlist entry."""
        return normalise_stock(stock) or str(stock).strip().upper()

    def record_signal(
        self, stock: str, signal_date: str, value: float,
        symbol: str | None = None, note: str = "",
    ) -> Entry:
        k = self.key(stock)
        now = datetime.now().isoformat(timespec="seconds")
        entry = self.entries.get(k)
        if entry is None:
            entry = Entry(stock=stock, symbol=symbol, first_seen=signal_date)
            self.entries[k] = entry
        entry.symbol = entry.symbol or symbol
        if entry.last_signal != signal_date:
            entry.signal_count += 1
            entry.history.append({"date": signal_date, "value": value, "note": note})
        entry.last_signal = signal_date
        entry.last_value_inr = value
        entry.updated_at = now
        if entry.status in ("DISMISSED", "EXITED"):
            entry.status = "NEW"        # a fresh block re-opens a dismissed name
            entry.note = f"Re-flagged {signal_date}; previously {entry.status.lower()}."
        return entry

    def record_grade(self, stock: str, grade: str) -> None:
        e = self.entries.get(self.key(stock))
        if e:
            e.grade = grade
            e.updated_at = datetime.now().isoformat(timespec="seconds")

    def set_status(self, stock: str, status: str, note: str = "") -> Entry:
        status = status.upper()
        if status not in STATUSES:
            raise ValueError(f"status must be one of {STATUSES}")
        k = self.key(stock)
        entry = self.entries.get(k)
        if entry is None:
            entry = Entry(stock=stock, first_seen=datetime.now().strftime("%Y-%m-%d"))
            self.entries[k] = entry
        entry.status = status
        if note:
            entry.note = note
        entry.updated_at = datetime.now().isoformat(timespec="seconds")
        return entry

    def open_items(self) -> list[Entry]:
        return [e for e in self.entries.values() if e.status in ("NEW", "REVIEWING", "ENTERED", "HOLDING")]

    def render(self) -> str:
        if not self.entries:
            return "Watchlist is empty."
        rows = sorted(self.entries.values(), key=lambda e: (e.status, e.last_signal), reverse=True)
        out = [f"{'STOCK':<34}{'STATUS':<11}{'GRADE':<7}{'SIGNALS':>8}  {'LAST':<12} NOTE"]
        out.append("-" * 104)
        for e in rows:
            out.append(
                f"{e.stock[:33]:<34}{e.status:<11}{e.grade or '-':<7}{e.signal_count:>8}  "
                f"{e.last_signal or '-':<12} {e.note[:38]}"
            )
        return "\n".join(out)
