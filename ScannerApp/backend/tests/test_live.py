"""The quarantine: an intraday fetch must not touch the shared cache.

`LLReclaim/data/bars` is read by every scanner and every backtest in three
projects, and `cache.merge()` is "never evicts, new wins on overlap" with no
completeness guard. A forming candle written there is indistinguishable from a
real bar and corrects itself only at the next fetch, so anything running in
between computes correctly from a candle that does not exist yet. That is how
213 of 215 weekly F&O bars came to be wrong.

So the central assertion here is a negative one: after a fetch, the shared cache
is byte-for-byte what it was. It is checked by fingerprinting every file by
(name, mtime, size) — the same check run live against the real cache on 18 Dec,
which found 507 files untouched after a successful three-symbol fetch.

No network: a fake source returns frames the way yfinance does.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from conftest import FRIDAY, MONDAY, at, bar

from app import live
from app.session import DAILY, HOURLY

pd = pytest.importorskip("pandas")


def _frame(day, hours: list[int], close: float = 100.0):
    """A frame shaped like the fetcher's: tz-aware `ts` index plus OHLCV."""
    idx = pd.DatetimeIndex([at(day, h, 15) for h in hours], name="ts")
    return pd.DataFrame({"open": close, "high": close + 1, "low": close - 1,
                         "close": close, "volume": 1000}, index=idx)


class FakeSource:
    """Stands in for YFinanceBarSource: returns frames, writes nothing."""

    def __init__(self, frames=None, blow_up: str = "") -> None:
        self.frames = frames or {}
        self.blow_up = blow_up
        self.calls: list[tuple] = []

    def fetch(self, symbols, interval, lookback_days=1):
        self.calls.append((tuple(symbols), interval, lookback_days))
        if self.blow_up:
            raise RuntimeError(self.blow_up)
        return {s: self.frames.get(s) for s in symbols}


@pytest.fixture(autouse=True)
def live_dir(tmp_path, monkeypatch):
    """Point the live store at a temp directory for every test in this file."""
    monkeypatch.setattr(live, "LIVE_DIR", tmp_path / "live")
    return tmp_path / "live"


def _fingerprint(root) -> set:
    return {(p.relative_to(root).as_posix(), p.stat().st_mtime_ns,
             p.stat().st_size) for p in root.rglob("*") if p.is_file()}


# --- the quarantine ---------------------------------------------------------- #

def test_a_fetch_does_not_touch_the_shared_cache(tmp_path):
    """The whole reason live.py exists rather than a guard on the EOD writer."""
    shared = tmp_path / "bars" / HOURLY
    shared.mkdir(parents=True)
    _frame(FRIDAY, [9, 10]).to_parquet(shared / "RELIANCE.parquet")
    before = _fingerprint(tmp_path / "bars")

    report = live.fetch(["RELIANCE"], HOURLY,
                        source=FakeSource({"RELIANCE": _frame(FRIDAY, [9, 10, 11, 12])}))

    assert report.ok and report.bars == 4
    assert _fingerprint(tmp_path / "bars") == before, \
        "the shared cache must be byte-for-byte unchanged"


def test_everything_written_lands_under_the_live_directory(live_dir):
    live.fetch(["RELIANCE", "SAIL"], HOURLY,
               source=FakeSource({"RELIANCE": _frame(FRIDAY, [9]),
                                  "SAIL": _frame(FRIDAY, [9])}))
    written = list(live_dir.rglob("*.parquet"))
    assert len(written) == 2
    assert all(live_dir in p.parents for p in written)


def test_the_live_file_is_keyed_by_interval(live_dir):
    source = FakeSource({"RELIANCE": _frame(FRIDAY, [9])})
    live.fetch(["RELIANCE"], HOURLY, source=source)
    live.fetch(["RELIANCE"], DAILY, source=source)
    assert (live_dir / HOURLY / "RELIANCE.parquet").exists()
    assert (live_dir / DAILY / "RELIANCE.parquet").exists()


# --- a fetch that fails degrades, it does not stop the scan -------------------- #

def test_a_failed_fetch_is_reported_not_raised():
    report = live.fetch(["RELIANCE"], HOURLY,
                        source=FakeSource(blow_up="connection reset"))
    assert not report.ok
    assert "connection reset" in report.error
    assert report.bars == 0


def test_a_symbol_the_provider_skipped_does_not_fail_the_batch(live_dir):
    report = live.fetch(["GOOD", "BAD"], HOURLY,
                        source=FakeSource({"GOOD": _frame(FRIDAY, [9])}))
    assert report.ok and report.got == 1 and report.asked == 2
    assert report.symbols == ["GOOD"]


def test_an_empty_frame_is_not_written(live_dir):
    report = live.fetch(["EMPTY"], HOURLY,
                        source=FakeSource({"EMPTY": _frame(FRIDAY, [])}))
    assert report.got == 0
    assert not list(live_dir.rglob("*.parquet"))


def test_only_one_day_is_asked_for():
    """Today's bars only. Backfill is the EOD pipeline's job, through the
    shared cache, where completeness is already guaranteed."""
    source = FakeSource({"RELIANCE": _frame(FRIDAY, [9])})
    live.fetch(["RELIANCE"], HOURLY, source=source)
    assert source.calls[0][2] == 1


# --- reading and overlaying --------------------------------------------------- #

def test_read_round_trips_what_fetch_wrote(live_dir):
    live.fetch(["RELIANCE"], HOURLY,
               source=FakeSource({"RELIANCE": _frame(FRIDAY, [9, 10, 11])}))
    bars = live.read("RELIANCE", HOURLY)
    assert len(bars) == 3
    assert bars[-1].ts == at(FRIDAY, 11, 15)


def test_read_of_a_symbol_never_fetched_is_empty():
    assert live.read("NEVER", HOURLY) == []


def test_overlay_puts_todays_bars_after_the_settled_ones():
    settled = [bar(MONDAY, 9, 15, close=10.0), bar(MONDAY, 10, 15, close=11.0)]
    today = [bar(FRIDAY, 9, 15, close=20.0)]
    merged = live.overlay(settled, today)
    assert [b.close for b in merged] == [10.0, 11.0, 20.0]


def test_the_live_bar_wins_on_a_shared_timestamp():
    """A forming bar refetched five minutes later must replace the earlier
    snapshot, not sit beside it."""
    settled = [bar(FRIDAY, 9, 15, close=10.0)]
    today = [bar(FRIDAY, 9, 15, close=99.0)]
    merged = live.overlay(settled, today)
    assert len(merged) == 1 and merged[0].close == 99.0


def test_overlay_with_nothing_live_returns_the_settled_list_unchanged():
    settled = [bar(MONDAY, 9, 15, close=10.0)]
    assert live.overlay(settled, []) is settled


def test_overlay_sorts_even_if_the_inputs_were_not():
    settled = [bar(FRIDAY, 11, 15, close=3.0), bar(FRIDAY, 9, 15, close=1.0)]
    merged = live.overlay(settled, [bar(FRIDAY, 10, 15, close=2.0)])
    assert [b.close for b in merged] == [1.0, 2.0, 3.0]


def test_stored_sessions_reports_what_the_live_store_holds(live_dir):
    live.fetch(["RELIANCE"], HOURLY,
               source=FakeSource({"RELIANCE": _frame(FRIDAY, [9, 10])}))
    assert live.stored_sessions(HOURLY) == {FRIDAY}
    assert live.stored_sessions(DAILY) == set()
