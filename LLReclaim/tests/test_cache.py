"""Tests for the accumulating bar cache.

The behaviour under test is the one the whole project leans on: the cache must
grow past the provider's 60-day window and never lose a bar it has already seen.
"""

from __future__ import annotations

import pandas as pd
import pytest

from llreclaim.bars import IST
from llreclaim.sources.cache import (
    CSV_EXT,
    PARQUET_EXT,
    BarCache,
    detect_corporate_action,
)


def make_frame(start: str, periods: int, base: float = 100.0,
               freq: str = "15min") -> pd.DataFrame:
    idx = pd.date_range(start=start, periods=periods, freq=freq, tz=IST, name="ts")
    return pd.DataFrame(
        {
            "open": [base + i for i in range(periods)],
            "high": [base + i + 1 for i in range(periods)],
            "low": [base + i - 1 for i in range(periods)],
            "close": [base + i + 0.5 for i in range(periods)],
            "volume": [1000.0 + i for i in range(periods)],
        },
        index=idx,
    )


@pytest.fixture
def cache(tmp_path):
    return BarCache(tmp_path / "bars")


# --------------------------------------------------------------------------- #
# accumulation


def test_merge_into_empty_cache_adds_everything(cache):
    stats = cache.merge("TEST", "15m", make_frame("2026-01-01 09:15", 10))
    assert (stats.existing, stats.added, stats.revised, stats.total) == (0, 10, 0, 10)
    assert not stats.is_noop


def test_remerging_identical_data_is_a_noop(cache):
    frame = make_frame("2026-01-01 09:15", 10)
    cache.merge("TEST", "15m", frame)
    stats = cache.merge("TEST", "15m", frame)
    assert stats.added == 0
    assert stats.revised == 0
    assert stats.is_noop
    assert stats.total == 10


def test_cache_outgrows_the_provider_window(cache):
    """The point of the whole class.

    The provider serves a sliding window. After the window moves past the first
    bars, they exist nowhere but the cache -- and must survive there.
    """
    cache.merge("TEST", "15m", make_frame("2026-01-01 09:15", 10))

    # Provider window slides: it now serves bars 5..19 and has forgotten 0..4.
    slid = make_frame("2026-01-01 09:15", 20).iloc[5:]
    stats = cache.merge("TEST", "15m", slid)

    assert stats.added == 10          # bars 10..19 are new
    assert stats.total == 20          # bars 0..19 all present
    stored = cache.read("TEST", "15m")
    assert len(stored) == 20
    # The bars the provider dropped are still here.
    assert stored.index[0] == pd.Timestamp("2026-01-01 09:15", tz=IST)


def test_overlapping_bars_prefer_the_fresh_value(cache):
    cache.merge("TEST", "15m", make_frame("2026-01-01 09:15", 10))

    revised = make_frame("2026-01-01 09:15", 10)
    revised.iloc[3, revised.columns.get_loc("close")] = 999.0
    stats = cache.merge("TEST", "15m", revised)

    assert stats.revised == 1
    assert stats.added == 0
    assert cache.read("TEST", "15m").iloc[3]["close"] == 999.0


def test_read_of_unknown_symbol_is_empty_not_an_error(cache):
    df = cache.read("NOSUCH", "15m")
    assert len(df) == 0
    assert list(df.columns) == ["open", "high", "low", "close", "volume"]


# --------------------------------------------------------------------------- #
# corporate actions


def test_split_is_detected_and_history_rescaled(cache):
    """A 1:2 split halves every price. The cached history must follow."""
    original = make_frame("2026-01-01 09:15", 20)
    cache.merge("TEST", "15m", original)

    # Provider now reports the same bars at half price, plus new ones.
    post = make_frame("2026-01-01 09:15", 25).iloc[10:]
    for col in ("open", "high", "low", "close"):
        post[col] = post[col] / 2.0
    post["volume"] = post["volume"] * 2.0

    stats = cache.merge("TEST", "15m", post)
    assert stats.rescaled_by == pytest.approx(0.5, rel=1e-6)

    stored = cache.read("TEST", "15m")
    # Bar 0 was 100.0 open pre-split; it must now read 50.0.
    assert stored.iloc[0]["open"] == pytest.approx(50.0)
    # And the series must be continuous: no 50% cliff anywhere.
    closes = stored["close"]
    assert (closes.pct_change().abs().dropna() < 0.25).all()


def test_ordinary_revisions_do_not_trigger_a_rescale(cache):
    original = make_frame("2026-01-01 09:15", 20)
    cache.merge("TEST", "15m", original)

    noisy = make_frame("2026-01-01 09:15", 20)
    noisy.iloc[2, noisy.columns.get_loc("close")] *= 1.5   # one wild bar
    noisy.iloc[7, noisy.columns.get_loc("close")] *= 0.8   # another, different

    stats = cache.merge("TEST", "15m", noisy)
    assert stats.rescaled_by is None
    assert stats.revised == 2


def test_tiny_consistent_drift_is_not_a_corporate_action():
    existing = make_frame("2026-01-01 09:15", 20)
    fresh = make_frame("2026-01-01 09:15", 20)
    for col in ("open", "high", "low", "close"):
        fresh[col] = fresh[col] * 1.005          # 0.5% - under the 2% floor
    overlap = existing.index.intersection(fresh.index)
    assert detect_corporate_action(existing, fresh, overlap) is None


def test_too_few_overlapping_bars_to_judge():
    existing = make_frame("2026-01-01 09:15", 20)
    fresh = make_frame("2026-01-01 09:15", 23).iloc[20:]   # no overlap at all
    overlap = existing.index.intersection(fresh.index)
    assert detect_corporate_action(existing, fresh, overlap) is None


# --------------------------------------------------------------------------- #
# storage format


def test_csv_history_survives_a_switch_to_parquet(cache, monkeypatch):
    """Installing pyarrow must not orphan an accumulated CSV cache."""
    import llreclaim.sources.cache as cache_mod

    monkeypatch.setattr(cache_mod, "_parquet_available", lambda: False)
    cache.merge("TEST", "15m", make_frame("2026-01-01 09:15", 10))
    assert cache.read_path("TEST", "15m").name.endswith(CSV_EXT)

    # pyarrow appears.
    monkeypatch.setattr(cache_mod, "_parquet_available", lambda: True)
    assert len(cache.read("TEST", "15m")) == 10, "CSV history went invisible"

    # Next write migrates the file and leaves exactly one behind.
    cache.merge("TEST", "15m", make_frame("2026-01-01 09:15", 15).iloc[10:])
    assert cache.read_path("TEST", "15m").name.endswith(PARQUET_EXT)
    assert len(cache.read("TEST", "15m")) == 15
    assert len(list((cache.root / "15m").glob("TEST.*"))) == 1


def test_symbols_listing_is_deduplicated(cache):
    cache.merge("AAA", "15m", make_frame("2026-01-01 09:15", 5))
    cache.merge("BBB", "15m", make_frame("2026-01-01 09:15", 5))
    assert cache.symbols("15m") == ["AAA", "BBB"]


def test_dry_run_writes_nothing(cache):
    cache.merge("TEST", "15m", make_frame("2026-01-01 09:15", 10), dry_run=True)
    assert not cache.exists("TEST", "15m")
