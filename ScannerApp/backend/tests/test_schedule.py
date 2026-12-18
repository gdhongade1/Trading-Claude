"""The clock: that the configured times are the registered times.

A scanner that runs at the wrong minute is worse than one that does not run,
because the board still appears and still looks current. The hourly ticks fire
five minutes before each candle closes, by design — a tick registered at :15
instead of :10 would turn every "about to close" scanner into a slower copy of
the closed one, and nothing in the output would say so.

The jobs are inspected rather than executed: starting a scheduler in a test
fires real ticks, which fetch.
"""

from __future__ import annotations

from datetime import date, datetime, time

import pytest
from conftest import FRIDAY, at

from app import schedule
from app.config import Schedule, Settings
from app.session import DAILY, HOURLY, IST, WEEKLY

SATURDAY = date(2026, 12, 19)
SUNDAY = date(2026, 12, 20)


@pytest.fixture()
def settings(tmp_path) -> Settings:
    from app import config
    base = config.settings()
    return Settings(
        cpr=base.cpr, llreclaim=base.llreclaim, dowbreak=base.dowbreak,
        store_path=tmp_path / "s.db",
        schedule=Schedule(
            hourly=(time(10, 10), time(11, 10), time(12, 10), time(13, 10),
                    time(14, 10), time(15, 5)),
            daily=(time(15, 0),),
            weekly=(time(12, 0),), weekly_day=4))


class SpyService:
    """Records ticks instead of running them."""

    def __init__(self) -> None:
        self.ticks: list[tuple[str, datetime]] = []
        self.store = None

    def tick(self, interval, now=None, **_):
        self.ticks.append((interval, now))
        from app.runner import ScanRun
        from app.service import TickResult
        return TickResult(run_id=1, run=ScanRun(timeframe=interval,
                                                fired_at=now or at(FRIDAY, 11, 10)))


def _fields(job) -> dict:
    return {f.name: str(f) for f in job.trigger.fields}


# --- the registered times ---------------------------------------------------- #

def test_every_configured_time_becomes_a_job(settings):
    sched = schedule.build(SpyService(), settings)
    assert len(sched.get_jobs()) == 6 + 1 + 1


def test_the_hourly_ticks_fire_at_ten_past(settings):
    """Five minutes before each candle closes — what ABOUT_TO_CLOSE needs."""
    sched = schedule.build(SpyService(), settings)
    hourly = [j for j in sched.get_jobs() if j.id.startswith("hourly-")]
    minutes = {(_fields(j)["hour"], _fields(j)["minute"]) for j in hourly}
    assert minutes == {("10", "10"), ("11", "10"), ("12", "10"),
                       ("13", "10"), ("14", "10"), ("15", "5")}


def test_the_hourly_ticks_run_on_weekdays_only(settings):
    sched = schedule.build(SpyService(), settings)
    for job in sched.get_jobs():
        if job.id.startswith(("hourly-", "daily-")):
            assert _fields(job)["day_of_week"] == "mon-fri", job.id


def test_the_weekly_tick_is_on_friday_at_noon(settings):
    sched = schedule.build(SpyService(), settings)
    weekly, = [j for j in sched.get_jobs() if j.id.startswith("weekly-")]
    f = _fields(weekly)
    assert f["day_of_week"] == "fri" and f["hour"] == "12" and f["minute"] == "0"


def test_the_daily_tick_is_at_three(settings):
    sched = schedule.build(SpyService(), settings)
    daily, = [j for j in sched.get_jobs() if j.id.startswith("daily-")]
    assert (_fields(daily)["hour"], _fields(daily)["minute"]) == ("15", "0")


def test_every_job_is_registered_in_ist(settings):
    """A scheduler on a laptop in another timezone must still fire at 10:10
    IST, not 10:10 wherever the laptop is."""
    sched = schedule.build(SpyService(), settings)
    assert all(str(j.trigger.timezone) == "Asia/Kolkata"
               for j in sched.get_jobs())


def test_each_job_targets_the_right_timeframe(settings):
    sched = schedule.build(SpyService(), settings)
    by_prefix = {"hourly-": HOURLY, "daily-": DAILY, "weekly-": WEEKLY}
    for job in sched.get_jobs():
        prefix = next(p for p in by_prefix if job.id.startswith(p))
        assert job.args[1] == by_prefix[prefix], job.id


def test_a_late_tick_runs_once_rather_than_replaying_the_morning(settings):
    """A laptop that woke at 13:00 should produce one board, not six."""
    sched = schedule.build(SpyService(), settings)
    assert sched._job_defaults["coalesce"] is True
    assert sched._job_defaults["max_instances"] == 1
    assert sched._job_defaults["misfire_grace_time"] == schedule.MISFIRE_GRACE


def test_run_on_startup_false_suppresses_the_startup_tick(settings, monkeypatch):
    off = Settings(cpr=settings.cpr, llreclaim=settings.llreclaim,
                   dowbreak=settings.dowbreak,
                   schedule=Schedule(run_on_startup=False))
    spy = SpyService()
    monkeypatch.setattr(schedule, "datetime", _frozen(at(FRIDAY, 11, 10)))
    schedule.startup_tick(spy, off)
    assert spy.ticks == []


def test_no_times_configured_means_no_jobs(settings):
    bare = Settings(cpr=settings.cpr, llreclaim=settings.llreclaim,
                    dowbreak=settings.dowbreak, schedule=Schedule())
    assert schedule.build(SpyService(), bare).get_jobs() == []


# --- the market-day guard ------------------------------------------------------ #

def test_a_weekend_tick_does_not_reach_the_service(monkeypatch):
    spy = SpyService()
    for day in (SATURDAY, SUNDAY):
        monkeypatch.setattr(schedule, "datetime", _frozen(at(day, 11, 10)))
        schedule._fire(spy, HOURLY)
    assert spy.ticks == []


def test_a_weekday_tick_reaches_the_service(monkeypatch):
    spy = SpyService()
    monkeypatch.setattr(schedule, "datetime", _frozen(at(FRIDAY, 11, 10)))
    schedule._fire(spy, HOURLY)
    assert [t[0] for t in spy.ticks] == [HOURLY]


def test_a_failing_tick_is_logged_not_raised(monkeypatch):
    """APScheduler would keep the job but report nothing useful, and the next
    tick is the recovery."""
    class Exploding(SpyService):
        def tick(self, *_, **__):
            raise RuntimeError("cache gone")

    monkeypatch.setattr(schedule, "datetime", _frozen(at(FRIDAY, 11, 10)))
    schedule._fire(Exploding(), HOURLY)        # must not raise


# --- the startup tick ------------------------------------------------------------ #

@pytest.mark.parametrize("when,should_run", [
    (at(FRIDAY, 11, 10), True),          # mid-session
    (at(FRIDAY, 9, 15), True),           # the open
    (at(FRIDAY, 15, 30), True),          # the close
    (at(FRIDAY, 8, 0), False),           # before the open
    (at(FRIDAY, 21, 0), False),          # after the close
    (at(SATURDAY, 11, 10), False),       # a weekend
])
def test_the_startup_tick_only_runs_during_a_session(settings, monkeypatch,
                                                     when, should_run):
    """Starting the app at 21:00 should show the stored board, not fetch."""
    spy = SpyService()
    monkeypatch.setattr(schedule, "datetime", _frozen(when))
    schedule.startup_tick(spy, settings)
    assert bool(spy.ticks) is should_run


def _frozen(moment: datetime):
    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return moment
    return Frozen


def test_describe_names_every_job(settings):
    sched = schedule.build(SpyService(), settings)
    lines = schedule.describe(sched)
    assert len(lines) == 8
    assert any("weekly fri 12:00" in line for line in lines)
