"""The clock. APScheduler, IST, market days only.

### The times fire before the candle closes, deliberately

    hourly   10:10 11:10 12:10 13:10 14:10 15:05
    daily    15:00
    weekly   Friday 12:00

Every one of these lands inside an unfinished candle, which is what the "about
to close" scanners are for. The same tick serves the "closes above" scanners
from the previous, completed candle — `session.py` decides which bar each gets,
so one tick answers both questions without either reading the other's bar.

### Why misfires are allowed to run late but not to pile up

`coalesce=True` with a generous `misfire_grace_time`: if the process was asleep
or a previous tick overran, run the skipped tick once, not six times. A laptop
that woke at 13:00 should produce one 60m board, not replay the morning.

### Holidays are not in a list

`is_trading_day` covers weekends only. A holiday reaches the runner, finds no
bar for the current period, and is recorded as `no_new_data` — which is also
what a provider outage looks like, and both deserve the same honest answer. A
hard-coded holiday calendar is a second thing to maintain and is wrong the
first year nobody updates it.
"""

from __future__ import annotations

import logging
from datetime import datetime

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from . import settle
from .config import Settings
from .service import Service
from .boards import FOREX_BOARD
from .session import CLOSE, DAILY, HOURLY, IST, OPEN, WEEKLY, is_trading_day

log = logging.getLogger("schedule")

DOW = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")

# A tick that starts late is still worth running - the bars it reads are
# timestamped, so a 11:13 run of the 11:10 tick is correct, just late.
MISFIRE_GRACE = 300


def _fire(service: Service, interval: str) -> None:
    """One scheduled tick. Never raises — a failure must not kill the job."""
    now = datetime.now(IST)
    if not is_trading_day(now.date()):
        log.info("%s tick skipped: %s is not a trading day", interval,
                 now.strftime("%A"))
        return
    try:
        result = service.tick(interval, now)
        log.info("%s %s run %d: %d hits across %d symbols", interval,
                 result.run.status, result.run_id, len(result.run.hits),
                 result.run.scanned)
    except Exception:                                 # noqa: BLE001
        # Logged, not raised: APScheduler would otherwise keep the job but
        # report nothing useful, and the next tick is the recovery.
        log.exception("%s tick failed", interval)


def _settle(settings: Settings, now: datetime | None = None) -> None:
    """The post-close cache refresh. Never raises; see settle.py.

    `now` is passed through to `settle.run` rather than left to the clock
    inside it, for the reason every other entry point in this app takes one:
    a decision that reads the wall clock can only be tested on a day the clock
    agrees with. `settle.run` was already injectable and this caller was not,
    so the one test that goes through here failed every weekend - correctly
    skipping, and asserting it had not.

    APScheduler calls this with `args=[settings]`, so the real schedule leaves
    it None and `settle.run` reads the clock, exactly as before.
    """
    report = settle.run(settings, now)
    LAST_SETTLE["report"] = report.as_dict()
    if not report.ok and not report.skipped:
        log.error("settle finished with failures: %s", report.as_dict())


# The most recent settle, for /api/health. Kept in memory rather than the
# database: it describes the shared cache, not a scan, and the next run
# supersedes it entirely.
LAST_SETTLE: dict[str, dict] = {}


def build(service: Service, settings: Settings) -> BackgroundScheduler:
    """A scheduler with every configured tick registered. Not yet started."""
    sched = BackgroundScheduler(timezone=IST, job_defaults={
        "coalesce": True, "max_instances": 1,
        "misfire_grace_time": MISFIRE_GRACE})
    s = settings.schedule

    for t in s.hourly:
        sched.add_job(_fire, CronTrigger(day_of_week="mon-fri", hour=t.hour,
                                         minute=t.minute, timezone=IST),
                      args=[service, HOURLY],
                      id=f"hourly-{t.hour:02d}{t.minute:02d}",
                      name=f"hourly {t:%H:%M}")

    for t in s.daily:
        sched.add_job(_fire, CronTrigger(day_of_week="mon-fri", hour=t.hour,
                                         minute=t.minute, timezone=IST),
                      args=[service, DAILY],
                      id=f"daily-{t.hour:02d}{t.minute:02d}",
                      name=f"daily {t:%H:%M}")

    # The post-close settle. Registered last so `describe` shows it after the
    # ticks that depend on it.
    if settings.settle.active:
        t = settings.settle.at
        sched.add_job(_settle, CronTrigger(day_of_week="mon-fri", hour=t.hour,
                                           minute=t.minute, timezone=IST),
                      args=[settings],
                      id=f"settle-{t.hour:02d}{t.minute:02d}",
                      name=f"settle {t:%H:%M}")

    # Forex: an interval cadence rather than clock times, because the board
    # has no session to fire relative to. `mon-sat` because the forex week runs
    # to 17:00 New York on Friday, which is 03:30 Saturday in IST; a Saturday
    # tick after that finds no new bars and records `no_new_data`, which is the
    # answer the runner already gives honestly.
    fx = settings.forex
    if fx.active:
        every = max(1, int(fx.every_minutes))
        sched.add_job(_fire, CronTrigger(day_of_week="mon-sat",
                                         minute=f"*/{every}" if every < 60
                                         else "0",
                                         hour="*" if every < 60
                                         else f"*/{every // 60}",
                                         timezone=IST),
                      args=[service, FOREX_BOARD],
                      id=f"forex-{every}m",
                      name=f"forex {fx.interval} every {every}m")

    day = DOW[s.weekly_day]
    for t in s.weekly:
        sched.add_job(_fire, CronTrigger(day_of_week=day, hour=t.hour,
                                         minute=t.minute, timezone=IST),
                      args=[service, WEEKLY],
                      id=f"weekly-{day}-{t.hour:02d}{t.minute:02d}",
                      name=f"weekly {day} {t:%H:%M}")

    return sched


def describe(sched: BackgroundScheduler) -> list[str]:
    """One line per job, with its next fire time.

    Computed from the trigger rather than read off `job.next_run_time`, which
    APScheduler only sets once the scheduler is running — and the moment you
    most want this printed is while deciding whether to start it.
    """
    now = datetime.now(IST)
    lines = []
    for job in sorted(sched.get_jobs(), key=lambda j: j.id):
        nxt = job.trigger.get_next_fire_time(None, now)
        when = f"{nxt:%a %Y-%m-%d %H:%M %Z}" if nxt else "never"
        lines.append(f"  {job.name:<18} next {when}")
    return lines


def startup_tick(service: Service, settings: Settings) -> None:
    """Scan once at boot, so a restart mid-session is not a blank UI.

    Only during a session on a trading day: starting the app at 21:00 should
    not fetch, and starting it on a Sunday should not either. Outside those
    hours the stored board from the last tick is the right thing to show.
    """
    if not settings.schedule.run_on_startup:
        return
    now = datetime.now(IST)
    if not is_trading_day(now.date()):
        log.info("startup tick skipped: %s", now.strftime("%A"))
        return
    if not (OPEN <= now.time() <= CLOSE):
        log.info("startup tick skipped: %s is outside the session",
                 now.strftime("%H:%M"))
        return
    log.info("startup tick")
    _fire(service, HOURLY)
