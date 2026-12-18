"""Auto-refresh: when it fires, when it stays out of the way, and the stamp.

No network and no subprocess — the fetch command is swapped for a recorder, so
what is under test is the decision to run it, not the fetching.
"""

from __future__ import annotations

import time
from datetime import date, datetime

import pytest

from cprscan import refresh as R
from cprscan.bars import IST, Bar


class FakeCache:
    """Answers `_read_stored` from a dict, and can be made to "advance"."""

    def __init__(self, through: date | None):
        self.through = through

    def _read_stored(self, symbol, interval):
        if self.through is None:
            return []
        return [Bar(ts=datetime(self.through.year, self.through.month,
                                self.through.day, 15, 30, tzinfo=IST),
                    open=1.0, high=1.0, low=1.0, close=1.0, volume=1.0)]


class FakeCfg:
    def __init__(self, stamp, **over):
        self.values = {
            "refresh.command": ["true"],
            "refresh.cwd": ".",
            "refresh.stamp": str(stamp),
            "refresh.cooldown_minutes": 30,
            "refresh.timeout_seconds": 60,
        }
        self.values.update(over)

    def get(self, key, default=None):
        return self.values.get(key, default)


@pytest.fixture
def stamp(tmp_path):
    return tmp_path / "refresh.json"


def run_with(monkeypatch, cfg, cache, as_of, advance_to=None, ok=True,
             intervals=("1d",), **kw):
    """Patch the fetch so it records calls and optionally moves the cache on."""
    calls = []

    def fake_run(_cfg, interval):
        calls.append(interval)
        if advance_to is not None:
            cache.through = advance_to
        return ok, "fetched"

    monkeypatch.setattr(R, "_run", fake_run)
    report = R.maybe_refresh(cfg, cache, intervals, as_of, ["AAA"], **kw)
    return report, calls


# --- when it fires --------------------------------------------------------- #

def test_a_missing_session_triggers_a_refresh(monkeypatch, stamp):
    """Cache to Wed 2 Dec, scanning for Sun 6 Dec: Thu and Fri are missing."""
    cache = FakeCache(date(2026, 12, 2))
    report, calls = run_with(monkeypatch, FakeCfg(stamp), cache,
                             date(2026, 12, 6), advance_to=date(2026, 12, 4))
    assert calls == ["1d"]
    out = report.outcomes[0]
    assert out.missing == [date(2026, 12, 3), date(2026, 12, 4)]
    assert out.advanced is True
    assert out.after == date(2026, 12, 4)


def test_a_current_cache_is_left_alone(monkeypatch, stamp):
    """Friday's bars, scanning for Sunday: nothing was missed."""
    cache = FakeCache(date(2026, 12, 4))
    report, calls = run_with(monkeypatch, FakeCfg(stamp), cache,
                             date(2026, 12, 6))
    assert calls == []
    assert report.outcomes[0].skipped == "up to date"


def test_no_refresh_flag_suppresses_it(monkeypatch, stamp):
    cache = FakeCache(date(2026, 12, 2))
    report, calls = run_with(monkeypatch, FakeCfg(stamp), cache,
                             date(2026, 12, 6), enabled=False)
    assert calls == []
    assert report.outcomes[0].skipped == "auto-refresh off"


def test_force_refreshes_a_cache_that_looks_current(monkeypatch, stamp):
    cache = FakeCache(date(2026, 12, 4))
    _, calls = run_with(monkeypatch, FakeCfg(stamp), cache,
                        date(2026, 12, 6), force=True)
    assert calls == ["1d"]


def test_an_empty_cache_is_not_refreshed_into_existence(monkeypatch, stamp):
    """Nothing cached is a setup problem, not a staleness one. Firing a fetch
    would hide a wrong paths.cache behind a long download."""
    report, calls = run_with(monkeypatch, FakeCfg(stamp), FakeCache(None),
                             date(2026, 12, 6))
    assert calls == []
    assert "nothing cached" in report.outcomes[0].skipped


def test_both_intervals_are_considered_for_the_swing_scan(monkeypatch, stamp):
    cache = FakeCache(date(2026, 12, 2))
    _, calls = run_with(monkeypatch, FakeCfg(stamp), cache, date(2026, 12, 6),
                        intervals=("60m", "1d"))
    assert calls == ["60m", "1d"]


# --- the holiday cooldown -------------------------------------------------- #

def test_a_fruitless_refresh_is_not_retried_immediately(monkeypatch, stamp):
    """Without this, a holiday in the gap re-fetches the whole universe on
    every scan, forever, each one returning nothing."""
    cache = FakeCache(date(2026, 12, 2))
    cfg = FakeCfg(stamp)

    _, first = run_with(monkeypatch, cfg, cache, date(2026, 12, 6))
    assert first == ["1d"]                      # ran, brought nothing

    report, second = run_with(monkeypatch, cfg, cache, date(2026, 12, 6))
    assert second == []
    assert "holiday" in report.outcomes[0].skipped


def test_the_cooldown_expires(monkeypatch, stamp):
    cache = FakeCache(date(2026, 12, 2))
    cfg = FakeCfg(stamp)
    run_with(monkeypatch, cfg, cache, date(2026, 12, 6))

    import json
    data = json.loads(stamp.read_text())
    data["1d"]["at"] = time.time() - 31 * 60
    stamp.write_text(json.dumps(data))

    _, calls = run_with(monkeypatch, cfg, cache, date(2026, 12, 6))
    assert calls == ["1d"]


def test_a_fruitful_refresh_clears_the_stamp(monkeypatch, stamp):
    """The next gap is a real one and must not inherit a holiday's cooldown."""
    cache = FakeCache(date(2026, 12, 2))
    cfg = FakeCfg(stamp)
    run_with(monkeypatch, cfg, cache, date(2026, 12, 6))        # fruitless
    run_with(monkeypatch, cfg, cache, date(2026, 12, 6),
             advance_to=date(2026, 12, 4), force=True)          # fruitful

    import json
    assert "1d" not in json.loads(stamp.read_text())


def test_force_ignores_the_cooldown(monkeypatch, stamp):
    cache = FakeCache(date(2026, 12, 2))
    cfg = FakeCfg(stamp)
    run_with(monkeypatch, cfg, cache, date(2026, 12, 6))
    _, calls = run_with(monkeypatch, cfg, cache, date(2026, 12, 6), force=True)
    assert calls == ["1d"]


# --- failure is reported, not fatal ---------------------------------------- #

def test_a_failed_fetch_does_not_stop_the_scan(monkeypatch, stamp):
    cache = FakeCache(date(2026, 12, 2))
    report, calls = run_with(monkeypatch, FakeCfg(stamp), cache,
                             date(2026, 12, 6), ok=False)
    assert calls == ["1d"]
    out = report.outcomes[0]
    assert out.ok is False
    assert any("FETCH FAILED" in ln for ln in R.describe(report))
    assert any("continuing on cached bars" in ln for ln in R.describe(report))


def test_a_missing_command_is_reported_rather_than_raising(stamp):
    cfg = FakeCfg(stamp, **{"refresh.command": None})
    ok, detail = R._run(cfg, "1d")
    assert ok is False
    assert "no refresh.command" in detail


def test_the_interval_is_substituted_into_the_command(monkeypatch, stamp, tmp_path):
    seen = {}

    def fake_subprocess_run(cmd, **kw):
        seen["cmd"] = cmd
        class P:
            returncode, stdout, stderr = 0, "done\n", ""
        return P()

    monkeypatch.setattr(R.subprocess, "run", fake_subprocess_run)
    cfg = FakeCfg(stamp, **{
        "refresh.command": ["python3", "llr.py", "fetch", "--interval",
                            "{interval}"],
        "refresh.cwd": str(tmp_path)})
    ok, _ = R._run(cfg, "60m")
    assert ok is True
    assert seen["cmd"][-1] == "60m"


def test_describe_says_nothing_when_everything_was_current():
    report = R.RefreshReport(outcomes=[
        R.IntervalOutcome(interval="1d", skipped="up to date")])
    assert R.describe(report) == []


def test_a_forced_refresh_with_no_gap_does_not_claim_sessions_were_missing():
    """"was missing " with an empty list, and "those weekdays were not trading
    sessions" when there were no weekdays at all, both read as nonsense."""
    report = R.RefreshReport(outcomes=[
        R.IntervalOutcome(interval="1d", before=date(2026, 12, 7),
                          after=date(2026, 12, 7), missing=[], ran=True)])
    text = "\n".join(R.describe(report))
    assert "(forced)" in text
    assert "missing " not in text
    assert "already current" in text
