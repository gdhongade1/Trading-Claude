"""Noticing the cache is behind, and getting it caught up.

### Why this is a subprocess and not a fetcher

This project still does not fetch. Fetching means a universe list, a provider
client, rate limiting, corporate-action detection and a writer — all of which
LLReclaim already has, and a second implementation of would drift from the
first in exactly the way a second copy of the bars would. So the refresh runs
LLReclaim's own `fetch` command and reads the result back through the same
cache as always. The command is configuration (`refresh.command`), not a
hardcoded path, so pointing `paths.cache` at a different store only needs the
matching command beside it.

### Why it is automatic

A stale cache is the most expensive failure this tool has: it computes correct
levels from the wrong bar, which is indistinguishable from a correct answer
unless you already know the right one. It has produced four wrong watchlists.
Warning text did not prevent the fourth. Closing the gap is better than
describing it.

### The holiday problem, and the cooldown

There is no exchange holiday calendar here, so "a weekday with no bar" cannot
be told apart from "a session we have not downloaded". That is deliberate —
erring toward refreshing is cheap and erring toward silence is what caused the
problem — but it means a holiday would otherwise trigger a full re-fetch on
every single scan, forever, each one returning nothing.

The stamp file fixes that. After a refresh that does NOT advance the newest
session, the gap is recorded as probably-a-holiday and not retried until
`cooldown_minutes` has passed. A refresh that does advance it clears the stamp,
because the next gap is a real one.
"""

from __future__ import annotations

import json
import subprocess
import time
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from .cache import BarCache
from .paths import resolve

# How many symbols to look at when asking "how current is this cache?".
# The newest session across a handful of names is the newest session in the
# cache for every practical purpose, and reading all of them would double the
# scan's IO to answer a question about one date.
PROBE_SYMBOLS = 12


def missing_weekdays(data_through: date, as_of: date) -> list[date]:
    """Weekdays after the newest cached bar and on or before the as-of date.

    The staleness test, and deliberately a crude one. An earlier version
    compared calendar days against a threshold of four, which let the exact
    case it existed to catch slip through: a cache ending Wednesday 2 Dec with
    an as-of of Sunday 6 Dec is a gap of four days, not more than four, so it
    printed no warning while silently using Wednesday's bar for a watchlist
    that should have come from Friday's. Three names in that list had no
    narrow CPR at all.

    Counting weekdays removes the threshold entirely: either there is a weekday
    the cache does not cover or there is not.
    """
    out: list[date] = []
    day = data_through
    while day < as_of:
        day += timedelta(days=1)
        if day.weekday() < 5:
            out.append(day)
    return out


def newest_session(cache: BarCache, interval: str,
                   symbols: list[str]) -> date | None:
    """Newest bar date across a sample of symbols. None when nothing is cached.

    Reads the STORED series even for weekly and monthly, because those are
    derived from the daily bars and asking a derived series how fresh it is
    only ever reports on the daily one. Callers pass the interval they want
    refreshed, which for a weekly scan is still `1d`.
    """
    best: date | None = None
    for symbol in symbols[:PROBE_SYMBOLS]:
        bars = cache._read_stored(symbol, interval)
        if bars and (best is None or bars[-1].session > best):
            best = bars[-1].session
    return best


@dataclass
class IntervalOutcome:
    interval: str
    before: date | None = None
    after: date | None = None
    missing: list[date] = field(default_factory=list)
    ran: bool = False
    skipped: str = ""
    ok: bool = True
    detail: str = ""

    @property
    def advanced(self) -> bool:
        return (self.ran and self.after is not None
                and (self.before is None or self.after > self.before))


@dataclass
class RefreshReport:
    outcomes: list[IntervalOutcome] = field(default_factory=list)

    @property
    def ran_any(self) -> bool:
        return any(o.ran for o in self.outcomes)


class _Stamp:
    """Remembers refreshes that brought nothing, so holidays stop re-fetching."""

    def __init__(self, path: Path) -> None:
        self.path = path
        try:
            self.data = json.loads(path.read_text())
        except Exception:
            self.data = {}

    def suppressed(self, interval: str, through: date | None,
                   cooldown_minutes: float) -> bool:
        row = self.data.get(interval)
        if not row or row.get("through") != (through.isoformat() if through else None):
            return False
        return (time.time() - row.get("at", 0)) < cooldown_minutes * 60.0

    def record(self, interval: str, through: date | None, fruitful: bool) -> None:
        if fruitful:
            self.data.pop(interval, None)
        else:
            self.data[interval] = {
                "at": time.time(),
                "through": through.isoformat() if through else None,
            }
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.data, indent=2))
        except OSError:
            pass          # a stamp we cannot write costs a redundant fetch


def maybe_refresh(cfg, cache: BarCache, intervals: tuple[str, ...],
                  as_of: date, symbols: list[str],
                  enabled: bool = True, force: bool = False) -> RefreshReport:
    """Bring each interval up to date if it is behind. Never raises.

    A refresh that fails is reported and the scan continues on whatever is
    cached — a network problem should not stop you reading yesterday's levels,
    as long as you are told that is what they are.
    """
    report = RefreshReport()
    stamp = _Stamp(resolve(cfg.get("refresh.stamp", ".state/refresh.json")))
    cooldown = float(cfg.get("refresh.cooldown_minutes", 30))

    for interval in intervals:
        out = IntervalOutcome(interval=interval)
        out.before = newest_session(cache, interval, symbols)
        out.missing = ([] if out.before is None
                       else missing_weekdays(out.before, as_of))

        if out.before is None:
            out.skipped = "nothing cached for this interval"
        elif not out.missing and not force:
            out.skipped = "up to date"
        elif not enabled and not force:
            out.skipped = "auto-refresh off"
        elif not force and stamp.suppressed(interval, out.before, cooldown):
            out.skipped = (f"tried within the last {cooldown:.0f} min and the "
                           f"cache did not move - likely a holiday")
        else:
            out.ran = True
            out.ok, out.detail = _run(cfg, interval)
            out.after = newest_session(cache, interval, symbols)
            stamp.record(interval, out.after, out.advanced)

        report.outcomes.append(out)
    return report


def _run(cfg, interval: str) -> tuple[bool, str]:
    """Invoke the configured fetch command. Returns (ok, last meaningful line)."""
    template = cfg.get("refresh.command")
    if not template:
        return False, "no refresh.command configured"
    cmd = [str(part).replace("{interval}", interval) for part in template]
    cwd = resolve(cfg.get("refresh.cwd", "."))
    if not cwd.exists():
        return False, f"refresh.cwd does not exist: {cwd}"

    try:
        proc = subprocess.run(
            cmd, cwd=str(cwd), capture_output=True, text=True,
            timeout=float(cfg.get("refresh.timeout_seconds", 900)))
    except subprocess.TimeoutExpired:
        return False, "fetch timed out"
    except OSError as exc:
        return False, f"could not run {cmd[0]}: {exc}"

    lines = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
    tail = lines[-1] if lines else (proc.stderr or "").strip().splitlines()[-1:] or [""]
    detail = tail if isinstance(tail, str) else (tail[0] if tail else "")
    return proc.returncode == 0, detail


def describe(report: RefreshReport) -> list[str]:
    """Report lines for the scan header. Empty when there was nothing to say."""
    lines: list[str] = []
    for o in report.outcomes:
        if not o.ran:
            if o.skipped and o.skipped != "up to date":
                lines.append(f"  cache {o.interval}: {o.skipped}")
            continue
        if o.missing:
            gap = ", ".join(d.strftime("%d-%b") for d in o.missing)
            lines.append(f"  REFRESHED {o.interval}: cache ended {o.before}, "
                         f"missing {gap}")
        else:
            lines.append(f"  REFRESHED {o.interval} (forced): cache ended "
                         f"{o.before}")
        if not o.ok:
            lines.append(f"    FETCH FAILED - {o.detail}")
            lines.append(f"    continuing on cached bars to {o.before}")
        elif o.advanced:
            lines.append(f"    now through {o.after}   ({o.detail})")
        elif o.missing:
            lines.append(f"    still through {o.after} - those weekdays were "
                         f"not trading sessions; will not retry for a while")
        else:
            lines.append(f"    still through {o.after} - already current")
    return lines
