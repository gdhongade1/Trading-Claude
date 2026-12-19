"""The post-close cache refresh: that it runs the right command, after the close.

This is the one place the app touches the **shared** cache, so what it does and
when it does it both matter. The subprocess is faked throughout — these tests
assert the decision, never the fetch.
"""

from __future__ import annotations

import subprocess
from datetime import date, time

import pytest
from conftest import FRIDAY, at

from app import config, schedule, settle
from app.config import Schedule, Settings, Settle
from app.session import DAILY, HOURLY

SATURDAY = date(2026, 12, 19)


@pytest.fixture()
def settings(tmp_path) -> Settings:
    base = config.settings()
    return Settings(
        cpr=base.cpr, llreclaim=base.llreclaim, dowbreak=base.dowbreak,
        store_path=tmp_path / "s.db",
        settle=Settle(at=time(16, 15), intervals=(HOURLY, DAILY),
                      command=("python3", "llr.py", "fetch", "--interval",
                               "{interval}", "-q"),
                      timeout_seconds=900))


class FakeRun:
    """Records the subprocess calls instead of making them."""

    def __init__(self, returncode=0, stdout="60m: 218/218 symbols", stderr="",
                 raises=None) -> None:
        self.returncode, self.stdout, self.stderr = returncode, stdout, stderr
        self.raises = raises
        self.calls: list[dict] = []

    def __call__(self, cmd, **kw):
        self.calls.append({"cmd": cmd, **kw})
        if self.raises:
            raise self.raises
        return subprocess.CompletedProcess(cmd, self.returncode, self.stdout,
                                           self.stderr)


# --- what it runs ------------------------------------------------------------ #

def test_each_configured_interval_gets_its_own_fetch(settings, monkeypatch):
    fake = FakeRun()
    monkeypatch.setattr(subprocess, "run", fake)
    report = settle.run(settings, at(FRIDAY, 16, 15))

    assert report.ok
    assert len(fake.calls) == 2
    # Positional indexing would pass even if the placeholder were left in, so
    # check the substitution itself.
    for call, interval in zip(fake.calls, (HOURLY, DAILY), strict=True):
        cmd = call["cmd"]
        assert "{interval}" not in cmd, "the placeholder was not substituted"
        assert cmd[cmd.index("--interval") + 1] == interval


def test_the_fetch_runs_inside_llreclaim(settings, monkeypatch):
    """It is LLReclaim's own fetcher — the only writer to the shared cache."""
    fake = FakeRun()
    monkeypatch.setattr(subprocess, "run", fake)
    settle.run(settings, at(FRIDAY, 16, 15))
    assert fake.calls[0]["cwd"] == str(settings.llreclaim)


def test_the_command_is_an_argument_list_not_a_shell_string(settings,
                                                            monkeypatch):
    """So nothing in it is word-split or glob-expanded."""
    fake = FakeRun()
    monkeypatch.setattr(subprocess, "run", fake)
    settle.run(settings, at(FRIDAY, 16, 15))
    assert isinstance(fake.calls[0]["cmd"], list)
    assert fake.calls[0].get("shell") is None


def test_only_the_intervals_the_app_reads_are_fetched(settings):
    """1wk and 1mo are DERIVED from the daily series by CPR's derive.py, so
    fetching 1d covers them. Fetching them directly would write bars the
    scanners deliberately do not read."""
    assert settings.settle.intervals == (HOURLY, DAILY)


# --- when it refuses ----------------------------------------------------------- #

def test_a_weekend_settle_does_not_fetch(settings, monkeypatch):
    fake = FakeRun()
    monkeypatch.setattr(subprocess, "run", fake)
    report = settle.run(settings, at(SATURDAY, 16, 15))
    assert report.skipped and "Saturday" in report.skipped
    assert fake.calls == []


def test_no_intervals_configured_is_a_skip_not_a_crash(settings, monkeypatch):
    fake = FakeRun()
    monkeypatch.setattr(subprocess, "run", fake)
    bare = Settings(cpr=settings.cpr, llreclaim=settings.llreclaim,
                    dowbreak=settings.dowbreak, settle=Settle(at=time(16, 15)))
    assert settle.run(bare, at(FRIDAY, 16, 15)).skipped
    assert fake.calls == []


def test_a_missing_llreclaim_is_reported_not_raised(settings, monkeypatch,
                                                    tmp_path):
    fake = FakeRun()
    monkeypatch.setattr(subprocess, "run", fake)
    broken = Settings(cpr=settings.cpr, llreclaim=tmp_path / "nope",
                      dowbreak=settings.dowbreak, settle=settings.settle)
    report = settle.run(broken, at(FRIDAY, 16, 15))
    assert "does not exist" in report.skipped
    assert fake.calls == []


# --- failures are reported, never raised ----------------------------------------- #

def test_a_failing_fetch_is_recorded(settings, monkeypatch):
    monkeypatch.setattr(subprocess, "run",
                        FakeRun(returncode=1, stdout="", stderr="no network"))
    report = settle.run(settings, at(FRIDAY, 16, 15))
    assert not report.ok
    assert all(not o.ok for o in report.outcomes)
    assert "no network" in report.outcomes[0].detail


def test_a_timeout_is_recorded(settings, monkeypatch):
    monkeypatch.setattr(
        subprocess, "run",
        FakeRun(raises=subprocess.TimeoutExpired("llr.py", 900)))
    report = settle.run(settings, at(FRIDAY, 16, 15))
    assert not report.ok and "timed out" in report.outcomes[0].detail


def test_a_missing_interpreter_is_recorded(settings, monkeypatch):
    monkeypatch.setattr(subprocess, "run",
                        FakeRun(raises=OSError("no such file")))
    report = settle.run(settings, at(FRIDAY, 16, 15))
    assert not report.ok and "could not run" in report.outcomes[0].detail


def test_one_interval_failing_does_not_stop_the_next(settings, monkeypatch):
    """A 60m outage must not also cost the daily refresh."""
    calls = []

    def flaky(cmd, **kw):
        calls.append(cmd)
        rc = 1 if HOURLY in cmd else 0
        return subprocess.CompletedProcess(cmd, rc, "done", "failed")

    monkeypatch.setattr(subprocess, "run", flaky)
    report = settle.run(settings, at(FRIDAY, 16, 15))
    assert len(calls) == 2
    assert [o.ok for o in report.outcomes] == [False, True]


# --- the scheduled job -------------------------------------------------------- #

def test_the_settle_is_registered_when_configured(settings):
    from test_schedule import SpyService
    sched = schedule.build(SpyService(), settings)
    jobs = [j for j in sched.get_jobs() if j.id.startswith("settle-")]
    assert len(jobs) == 1
    fields = {f.name: str(f) for f in jobs[0].trigger.fields}
    assert fields["hour"] == "16" and fields["minute"] == "15"
    assert fields["day_of_week"] == "mon-fri"


def test_no_settle_job_when_it_is_switched_off(settings):
    from test_schedule import SpyService
    off = Settings(cpr=settings.cpr, llreclaim=settings.llreclaim,
                   dowbreak=settings.dowbreak,
                   settle=Settle(at=time(16, 15), intervals=(HOURLY,),
                                 command=("python3",), enabled=False))
    sched = schedule.build(SpyService(), off)
    assert not [j for j in sched.get_jobs() if j.id.startswith("settle-")]


def test_the_settle_fires_after_every_hourly_tick(settings):
    """16:15 is after 15:05, the last hourly tick — so a day's final scan reads
    the cache as it was, and the settle then prepares tomorrow's."""
    last_tick = max(settings.schedule.hourly or (time(15, 5),))
    assert settings.settle.at > last_tick


def test_the_last_settle_is_exposed_for_health(settings, monkeypatch):
    monkeypatch.setattr(subprocess, "run", FakeRun())
    schedule.LAST_SETTLE.clear()
    schedule._settle(settings, at(FRIDAY, 16, 15))
    report = schedule.LAST_SETTLE["report"]
    assert report["ok"] is True
    assert [i["interval"] for i in report["intervals"]] == [HOURLY, DAILY]


def test_a_settle_on_a_non_trading_day_is_recorded_as_skipped(settings,
                                                              monkeypatch):
    """The other half of the clock, and the one that used to fail this file
    every weekend: `_settle` must still publish a report when it declines to
    run, or /api/health would show the previous weekday's settle as current."""
    monkeypatch.setattr(subprocess, "run", FakeRun())
    schedule.LAST_SETTLE.clear()
    schedule._settle(settings, at(SATURDAY, 16, 15))
    report = schedule.LAST_SETTLE["report"]
    assert report["ok"] is False
    assert "Saturday" in report["skipped"]
    assert report["intervals"] == []


def test_the_scheduled_settle_still_reads_the_clock(settings, monkeypatch):
    """`now` is optional, so APScheduler's `args=[settings]` call is unchanged
    and the live schedule behaves exactly as it did."""
    seen = []

    def spy(_settings, now=None):
        seen.append(now)
        return settle.SettleReport(fired_at=at(FRIDAY, 16, 15))

    monkeypatch.setattr(settle, "run", spy)
    schedule.LAST_SETTLE.clear()
    schedule._settle(settings)
    assert seen == [None]
