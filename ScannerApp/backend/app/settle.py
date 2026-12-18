"""Bringing the shared cache up to date, after the close.

### Why this app settles the cache at all

`60m` had no scheduled owner. `daily.sh` fetched `1d` and `1wk`; `60m` was
refreshed only as a side effect of running `cpr.py swing`, so on days nobody ran
a swing scan it stopped. Found on 2026-12-18 with `1d` current through the 17th
and `60m` stopped on the **15th** — every hourly average spanning a two-session
hole, correct arithmetic over the wrong window, nothing raised.

This app reads `60m` every trading hour, which makes it the component that cares
most, so it takes responsibility for keeping it fresh rather than depending on
someone having run a scan.

### Why it shells out instead of fetching

Same reason CPR's `refresh.py` does: LLReclaim already owns the universe list,
the provider client, rate limiting, corporate-action detection and the cache
writer. A second implementation would drift from the first exactly as a second
copy of the bars would. The command is configuration, not a hardcoded path.

Note this is the one place the app touches the **shared** cache, and only
through LLReclaim's own writer. `live.py` still never does.

### Why after the close, even though the writer is now safe

`llreclaim.bars.bar_is_complete` is a clock test, and it is now enforced at the
merge boundary — a fetch at any hour refuses to write a bar whose period has not
closed. That removes the corruption hazard but not a subtler one: for a short
while after 15:30 the provider may still be finalising the last bar's values, and
a bar that is complete by the clock can still be served with provisional numbers.
"New wins on overlap" means a later fetch corrects it, so the cost of being early
is a revision rather than a lasting error — but running at 16:15 avoids paying it
at all.
"""

from __future__ import annotations

import logging
import subprocess
from dataclasses import dataclass, field
from datetime import datetime

from .config import Settings
from .session import IST, is_trading_day

log = logging.getLogger("settle")


@dataclass
class IntervalOutcome:
    interval: str
    ok: bool = True
    detail: str = ""
    seconds: float = 0.0


@dataclass
class SettleReport:
    fired_at: datetime
    outcomes: list[IntervalOutcome] = field(default_factory=list)
    skipped: str = ""

    @property
    def ok(self) -> bool:
        return not self.skipped and all(o.ok for o in self.outcomes)

    def as_dict(self) -> dict:
        return {"fired_at": self.fired_at.isoformat(), "skipped": self.skipped,
                "ok": self.ok,
                "intervals": [{"interval": o.interval, "ok": o.ok,
                               "detail": o.detail,
                               "seconds": round(o.seconds, 1)}
                              for o in self.outcomes]}


def run(settings: Settings, now: datetime | None = None) -> SettleReport:
    """Fetch each configured interval into the shared cache. Never raises."""
    now = now or datetime.now(IST)
    report = SettleReport(fired_at=now)

    if not is_trading_day(now.date()):
        report.skipped = f"{now:%A} is not a trading day"
        log.info("settle skipped: %s", report.skipped)
        return report

    s = settings.settle
    if not s.intervals:
        report.skipped = "no intervals configured"
        return report

    cwd = settings.llreclaim
    if not cwd.is_dir():
        report.skipped = f"paths.llreclaim does not exist: {cwd}"
        log.error("settle skipped: %s", report.skipped)
        return report

    for interval in s.intervals:
        out = IntervalOutcome(interval=interval)
        cmd = [part.replace("{interval}", interval) for part in s.command]
        started = datetime.now(IST)
        try:
            proc = subprocess.run(cmd, cwd=str(cwd), capture_output=True,
                                  text=True, timeout=s.timeout_seconds)
            out.ok = proc.returncode == 0
            out.detail = _tail(proc)
        except subprocess.TimeoutExpired:
            out.ok, out.detail = False, f"timed out after {s.timeout_seconds}s"
        except OSError as exc:
            out.ok, out.detail = False, f"could not run {cmd[0]}: {exc}"
        out.seconds = (datetime.now(IST) - started).total_seconds()

        level = logging.INFO if out.ok else logging.ERROR
        log.log(level, "settle %s: %s (%.0fs) %s", interval,
                "ok" if out.ok else "FAILED", out.seconds, out.detail)
        report.outcomes.append(out)

    return report


def _tail(proc: subprocess.CompletedProcess) -> str:
    """The last meaningful line of output, for the log and the health page."""
    for stream in (proc.stdout, proc.stderr):
        lines = [ln.strip() for ln in (stream or "").splitlines() if ln.strip()]
        if lines:
            return lines[-1]
    return ""
