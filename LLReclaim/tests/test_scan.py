"""End-to-end cover for `scan`.

This module existed for several refactors with no test at all, and quietly
accumulated four references to fields that had been renamed — `ll_bar`,
`ll_high`, `risk_low`, `SetupState.LL_MARKED`. Every one of them raised
AttributeError the first time a human ran the command, because nothing else
imports scan and the unit tests all target the engines directly.

So these tests are deliberately end-to-end and shallow: they call `scan()`
against a real on-disk cache and assert it returns without exploding. Their
job is to fail when a rename lands, not to re-test the state machine.
"""

from __future__ import annotations

import pandas as pd
import pytest

from llreclaim.bars import IST
from llreclaim.config import Config
from llreclaim.scan import scan
from llreclaim.sources.cache import BarCache

from .conftest import HAPPY_PATH


def make_cfg(**overrides) -> Config:
    settings = {
        "strategy": {"pivot_strength": 1, "trend_filter": "none",
                     "allow_overnight_carry": True,
                     "expiry_bars": {"ll_marked": 20, "reclaimed": 20,
                                     "retested": 20}},
        "backtest": {"warmup_bars": 5},
        "session": {"last_bar_open": "15:15"},
        "paths": {"cache": "data/bars"},
    }
    settings.update(overrides)
    return Config(settings=settings,
                  universe={"lists": {"t": ["TEST"]}, "default": "t"},
                  fingerprint="test00000000")


@pytest.fixture
def cache(tmp_path):
    """A cache holding one symbol whose tail completes the reclaim pattern."""
    c = BarCache(tmp_path / "bars")
    # Pad the front so the warmup requirement is met, then the pattern.
    specs = [(100.0, 101.0, 99.0, 100.0)] * 8 + HAPPY_PATH
    idx = pd.date_range("2026-01-05 09:15", periods=len(specs),
                        freq="15min", tz=IST, name="ts")
    df = pd.DataFrame(
        {"open": [s[0] for s in specs], "high": [s[1] for s in specs],
         "low": [s[2] for s in specs], "close": [s[3] for s in specs],
         "volume": [1000.0] * len(specs)},
        index=idx)
    c.merge("TEST", "15m", df)
    return c


def test_scan_runs_and_reports_the_symbol(cache):
    """The regression guard: a rename anywhere in Setup breaks this."""
    res = scan("15m", "none", symbols=["TEST"], cfg=make_cfg(), cache=cache)

    assert res.symbols_scanned == 1
    assert res.last_bar is not None
    assert res.interval == "15m"


def test_scan_reports_the_signal_that_fired_on_the_last_bar(cache):
    res = scan("15m", "none", symbols=["TEST"], cfg=make_cfg(), cache=cache)

    assert len(res.fired) == 1
    row = res.fired[0]
    assert row["symbol"] == "TEST"
    assert row["trigger"] == pytest.approx(98.0)     # the LL candle's high
    assert row["stop"] == pytest.approx(92.0)        # its low


def test_live_setup_rows_render(cache):
    """`as_row` is only exercised by the CLI, so assert its keys here."""
    truncated = scan("15m", "none", symbols=["TEST"], cfg=make_cfg(), cache=cache)
    rows = [s.as_row() for s in truncated.live]
    for row in rows:
        assert {"symbol", "state", "trigger", "invalidate", "last",
                "to_trigger_%", "swept", "bars", "side"} <= set(row)


def test_session_activity_rows_have_the_expected_shape(cache):
    res = scan("15m", "none", symbols=["TEST"], cfg=make_cfg(), cache=cache)
    for row in res.session_activity:
        assert {"symbol", "time", "outcome", "level", "stop", "swept"} <= set(row)
        assert isinstance(row["level"], float)


def test_unknown_symbol_is_skipped_not_fatal(cache):
    res = scan("15m", "none", symbols=["TEST", "NOSUCH"], cfg=make_cfg(),
               cache=cache)
    assert res.symbols_scanned == 1


def test_after_the_bell_flag(cache):
    res = scan("15m", "none", symbols=["TEST"], cfg=make_cfg(), cache=cache)
    # The fixture's last bar is 11:15, well inside the session.
    assert res.after_the_bell is False
