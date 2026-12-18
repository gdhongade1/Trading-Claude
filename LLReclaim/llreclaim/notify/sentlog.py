"""A record of what has already been sent.

Without this, running the scanner on a schedule re-announces the same
RETESTED setup every morning until it resolves, and the alerts become noise
that stops being read — which is the same as having no alerts.

Keys are content-based (symbol + state + pivot candle), not time-based, so a
setup is announced when it appears and again only if its state changes.
Entries older than `retention_days` are pruned so the file cannot grow
without bound.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path

from ..logging_setup import get_logger
from ..paths import ensure_dir

log = get_logger("sentlog")


class SentLog:
    def __init__(self, path: str | Path = "data/sent_alerts.json",
                 retention_days: int = 60) -> None:
        self.path = ensure_dir(Path(path).parent) / Path(path).name
        self.retention_days = retention_days
        self._entries: dict[str, str] = self._load()

    def _load(self) -> dict[str, str]:
        if not self.path.exists():
            return {}
        try:
            return json.loads(self.path.read_text())
        except (json.JSONDecodeError, OSError) as exc:
            # A corrupt log must not stop alerts; worst case is one repeat.
            log.warning("sent-log unreadable (%s); starting fresh", exc)
            return {}

    def unsent(self, keys: list[str]) -> list[str]:
        return [k for k in keys if k not in self._entries]

    def has_new(self, keys: list[str]) -> bool:
        return bool(self.unsent(keys))

    def record(self, keys: list[str], when: date | None = None) -> None:
        stamp = (when or date.today()).isoformat()
        for k in keys:
            self._entries[k] = stamp
        self._prune()
        self._write()

    def _prune(self) -> None:
        cutoff = date.today() - timedelta(days=self.retention_days)
        self._entries = {
            k: v for k, v in self._entries.items()
            if _parse(v) is None or _parse(v) >= cutoff
        }

    def _write(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._entries, indent=2, sort_keys=True))
        tmp.replace(self.path)

    def __len__(self) -> int:
        return len(self._entries)


def _parse(value: str) -> date | None:
    try:
        return datetime.fromisoformat(value).date()
    except (ValueError, TypeError):
        return None
