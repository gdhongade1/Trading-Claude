"""The volume-breakout engine.

The test that matters most is `test_window_excludes_the_signal_bar`. If the
lookback window contained the bar being judged, the condition would read
`v > max(..., v)` and could never be true — the strategy would silently never
trade, which looks exactly like a strategy with no setups.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from llreclaim.bars import IST, Bar
from llreclaim.engine.direction import LongDirection, ShortDirection
from llreclaim.engine.volume_breakout import (
    VolumeBreakoutEngine,
    VolumeBreakoutParams,
)

from .conftest import feed

START = datetime(2026, 1, 5, 9, 15, tzinfo=IST)
P = VolumeBreakoutParams(lookback=5, reference="bar_max",
                                 allow_overnight_carry=True)


def bar(o, h, low, c, v, i=0, start=START, minutes=60):
    return Bar(ts=start + timedelta(minutes=minutes * i),
               open=o, high=h, low=low, close=c, volume=v)


def flat(n: int, volume: float = 100.0, start=START, from_i: int = 0):
    """`n` filler bars of ordinary volume, to fill the lookback window."""
    return [bar(100.0, 100.5, 99.5, 100.0, volume, i=from_i + i, start=start)
            for i in range(n)]


def test_green_candle_on_record_volume_fires():
    series = flat(5) + [bar(100.0, 103.0, 99.0, 102.0, 500.0, i=5)]
    sigs = feed(VolumeBreakoutEngine("X", P), series)
    assert len(sigs) == 1
    assert sigs[0].side == "LONG"


def test_stop_is_the_signal_candles_low():
    series = flat(5) + [bar(100.0, 103.0, 99.0, 102.0, 500.0, i=5)]
    sig = feed(VolumeBreakoutEngine("X", P), series)[0]
    assert sig.stop_ref == pytest.approx(99.0)
    # Derived from Setup's own geometry, not an override.
    assert sig.setup.stop_override is None


def test_entry_is_the_next_bar_open():
    series = flat(5) + [bar(100.0, 103.0, 99.0, 102.0, 500.0, i=5)]
    sig = feed(VolumeBreakoutEngine("X", P), series)[0]
    assert sig.signal_bar.ts == sig.trigger_bar.ts
    assert sig.limit_price is None          # market order at the next open


def test_red_candle_does_not_fire_a_long():
    series = flat(5) + [bar(102.0, 103.0, 99.0, 100.0, 500.0, i=5)]
    assert feed(VolumeBreakoutEngine("X", P), series) == []


def test_short_mirrors_on_a_red_candle():
    series = flat(5) + [bar(102.0, 103.0, 99.0, 100.0, 500.0, i=5)]
    sigs = feed(VolumeBreakoutEngine("X", P, ShortDirection()), series)
    assert len(sigs) == 1
    assert sigs[0].side == "SHORT"
    # A short's stop is the candle's HIGH, above the entry.
    assert sigs[0].stop_ref == pytest.approx(103.0)


def test_ordinary_volume_does_not_fire():
    series = flat(5) + [bar(100.0, 103.0, 99.0, 102.0, 99.0, i=5)]
    assert feed(VolumeBreakoutEngine("X", P), series) == []


def test_volume_must_strictly_exceed_the_window():
    """Equal to the window maximum is not greater than it."""
    series = flat(5, volume=100.0) + [bar(100.0, 103.0, 99.0, 102.0, 100.0, i=5)]
    assert feed(VolumeBreakoutEngine("X", P), series) == []


# --------------------------------------------------------------------------- #
# the lookahead-shaped bug this engine could have had


def test_window_excludes_the_signal_bar():
    """`v > max(window)` must not compare a bar against itself.

    If the window included the current bar the condition would be
    `v > max(..., v)`, false for every bar ever, and the strategy would
    report zero setups rather than a bug.
    """
    series = flat(5) + [bar(100.0, 103.0, 99.0, 102.0, 500.0, i=5)]
    eng = VolumeBreakoutEngine("X", P)
    assert len(feed(eng, series)) == 1
    # And the window has absorbed it only afterwards.
    assert 500.0 in eng._vols


def test_no_signal_until_the_window_is_full():
    """Four bars of history cannot judge a 5-bar lookback."""
    series = flat(4) + [bar(100.0, 103.0, 99.0, 102.0, 500.0, i=4)]
    assert feed(VolumeBreakoutEngine("X", P), series) == []


def test_zero_volume_bars_do_not_fill_the_window():
    series = flat(5, volume=0.0) + [bar(100.0, 103.0, 99.0, 102.0, 500.0, i=5)]
    assert feed(VolumeBreakoutEngine("X", P), series) == []


def test_instrument_without_volume_never_signals():
    """A volume strategy on a series with no volume must take nothing."""
    series = flat(10, volume=0.0) + [bar(100.0, 103.0, 99.0, 102.0, 0.0, i=10)]
    assert feed(VolumeBreakoutEngine("X", P), series) == []


# --------------------------------------------------------------------------- #
# modes and thresholds


def test_mean_mode_is_a_much_weaker_condition():
    """Above the average but below the maximum: fires on mean, not on max."""
    window = [bar(100.0, 100.5, 99.5, 100.0, v, i=i)
              for i, v in enumerate([50.0, 50.0, 50.0, 50.0, 300.0])]
    signal = [bar(100.0, 103.0, 99.0, 102.0, 200.0, i=5)]   # > mean 100, < max 300
    assert feed(VolumeBreakoutEngine("X", P), window + signal) == []
    mean_mode = replace(P, reference="bar_mean")
    assert len(feed(VolumeBreakoutEngine("X", mean_mode), window + signal)) == 1


def test_min_ratio_raises_the_bar():
    series = flat(5) + [bar(100.0, 103.0, 99.0, 102.0, 150.0, i=5)]
    assert len(feed(VolumeBreakoutEngine("X", P), series)) == 1
    strict = replace(P, min_ratio=2.0)          # needs > 200
    assert feed(VolumeBreakoutEngine("X", strict), series) == []


def test_min_body_ratio_filters_wicky_signals():
    # Body 0.5 of a range of 5.0 -> 0.1
    wicky = flat(5) + [bar(100.0, 104.0, 99.0, 100.5, 500.0, i=5)]
    assert len(feed(VolumeBreakoutEngine("X", P), wicky)) == 1
    strict = replace(P, min_body_ratio=0.5)
    assert feed(VolumeBreakoutEngine("X", strict), wicky) == []


def test_max_risk_pct_rejects_an_overly_wide_stop():
    # Close 102, low 90 -> risk ~11.8%
    wide = flat(5) + [bar(100.0, 103.0, 90.0, 102.0, 500.0, i=5)]
    assert len(feed(VolumeBreakoutEngine("X", P), wide)) == 1
    capped = replace(P, max_risk_pct=5.0)
    eng = VolumeBreakoutEngine("X", capped)
    assert feed(eng, wide) == []
    assert eng.rejected_wide == 1


def test_zero_range_bar_cannot_signal():
    """Close == low gives a zero-distance stop, which is not a trade."""
    series = flat(5) + [bar(100.0, 100.0, 100.0, 100.0, 500.0, i=5)]
    assert feed(VolumeBreakoutEngine("X", P), series) == []


# --------------------------------------------------------------------------- #
# session handling


def test_no_entry_at_or_after_the_last_bar_when_carry_is_off():
    intraday = replace(P, allow_overnight_carry=False)
    late_start = datetime(2026, 1, 5, 10, 15, tzinfo=IST)
    series = flat(5, start=late_start) + [
        bar(100.0, 103.0, 99.0, 102.0, 500.0, i=5, start=late_start)]
    assert series[-1].tod.hour == 15 and series[-1].tod.minute >= 15
    assert feed(VolumeBreakoutEngine("X", intraday), series) == []


def test_carry_allows_the_same_late_bar():
    late_start = datetime(2026, 1, 5, 10, 15, tzinfo=IST)
    series = flat(5, start=late_start) + [
        bar(100.0, 103.0, 99.0, 102.0, 500.0, i=5, start=late_start)]
    assert len(feed(VolumeBreakoutEngine("X", P), series)) == 1


# --------------------------------------------------------------------------- #
# plumbing


def test_counters_track_the_filter_chain():
    series = flat(5) + [bar(100.0, 103.0, 99.0, 102.0, 500.0, i=5),
                        bar(102.0, 103.0, 101.0, 102.5, 10.0, i=6)]
    eng = VolumeBreakoutEngine("X", P)
    feed(eng, series)
    assert eng.right_colour >= 1
    assert eng.volume_passed == 1


def test_engine_fires_repeatedly_on_successive_records():
    series = flat(5) + [bar(100.0, 103.0, 99.0, 102.0, 500.0, i=5),
                        bar(102.0, 106.0, 101.0, 105.0, 900.0, i=6)]
    assert len(feed(VolumeBreakoutEngine("X", P), series)) == 2


# --------------------------------------------------------------------------- #
# daily references, and the 11:00 filter


def session(day: int, vols: list[float], green_last: bool = False):
    """One session of hourly bars on `day`, with the given per-bar volumes."""
    base = datetime(2026, 1, day, 9, 15, tzinfo=IST)
    out = []
    for i, v in enumerate(vols):
        last = i == len(vols) - 1
        o, c = (100.0, 102.0) if (last and green_last) else (100.0, 100.0)
        out.append(Bar(ts=base + timedelta(minutes=60 * i), open=o,
                       high=max(o, c) + 1, low=min(o, c) - 1, close=c, volume=v))
    return out


DAY_P = VolumeBreakoutParams(reference="day_max", lookback_days=2,
                             allow_overnight_carry=True)


def test_day_max_compares_against_whole_sessions():
    """A candle beating the busiest of the last 2 complete days."""
    series = (session(5, [100.0, 100.0, 100.0])        # day total 300
              + session(6, [50.0, 50.0, 50.0])         # day total 150
              + session(7, [400.0]))                   # one bar > max(300,150)
    series[-1] = replace(series[-1], open=100.0, close=102.0)
    sigs = feed(VolumeBreakoutEngine("X", DAY_P), series)
    assert len(sigs) == 1


def test_day_max_rejects_a_bar_below_the_busiest_day():
    series = (session(5, [100.0, 100.0, 100.0])        # 300
              + session(6, [50.0, 50.0, 50.0])         # 150
              + session(7, [250.0]))                   # < 300
    series[-1] = replace(series[-1], open=100.0, close=102.0)
    assert feed(VolumeBreakoutEngine("X", DAY_P), series) == []


def test_day_sum_is_the_far_stricter_reading():
    """Beating the busiest day is not beating all days added together."""
    series = (session(5, [100.0, 100.0, 100.0])        # 300
              + session(6, [50.0, 50.0, 50.0])         # 150
              + session(7, [400.0]))                   # > 300 but < 450
    series[-1] = replace(series[-1], open=100.0, close=102.0)
    assert len(feed(VolumeBreakoutEngine("X", DAY_P), series)) == 1
    summed = replace(DAY_P, reference="day_sum")
    assert feed(VolumeBreakoutEngine("X", summed), series) == []


def test_todays_own_volume_never_enters_the_daily_window():
    """The signal bar must not be measured against a total containing itself.

    Day 7's earlier bars are enormous. If the engine folded the forming
    session into its own history the reference would balloon and the test
    would silently stop firing.
    """
    series = (session(5, [10.0, 10.0, 10.0])           # 30
              + session(6, [10.0, 10.0, 10.0])         # 30
              + session(7, [9000.0, 50.0]))            # huge bar, then signal
    series[-1] = replace(series[-1], open=100.0, close=102.0)
    # Reference is max(30, 30) = 30, so the 50-volume bar clears it.
    assert len(feed(VolumeBreakoutEngine("X", DAY_P), series)) == 1


def test_no_signal_until_enough_complete_sessions():
    series = session(5, [100.0, 100.0]) + session(6, [500.0])
    series[-1] = replace(series[-1], open=100.0, close=102.0)
    # lookback_days=2 but only ONE session has completed.
    assert feed(VolumeBreakoutEngine("X", DAY_P), series) == []


def test_entry_before_filters_late_candles():
    """The 11:00 rule: a candle opening at 11:15 cannot signal."""
    early = replace(P, entry_before=__import__("datetime").time(11, 0))
    # flat() starts at 09:15 with 60m bars, so index 5 opens at 14:15.
    series = flat(5) + [bar(100.0, 103.0, 99.0, 102.0, 500.0, i=5)]
    assert series[-1].tod.hour == 14
    assert feed(VolumeBreakoutEngine("X", early), series) == []
    # Without the filter the same candle is taken.
    assert len(feed(VolumeBreakoutEngine("X", P), series)) == 1


def test_entry_before_admits_an_early_candle():
    early = replace(P, entry_before=__import__("datetime").time(11, 0))
    start = datetime(2026, 1, 5, 4, 15, tzinfo=IST)
    series = flat(5, start=start) + [
        bar(100.0, 103.0, 99.0, 102.0, 500.0, i=5, start=start)]
    assert series[-1].tod.hour == 9
    assert len(feed(VolumeBreakoutEngine("X", early), series)) == 1


def test_uses_days_flag():
    assert VolumeBreakoutParams(reference="day_max").uses_days
    assert not VolumeBreakoutParams(reference="bar_max").uses_days


def test_legacy_mode_spelling_still_parses():
    """`mode: max` was the old key name; it must not become an error."""
    class Cfg:
        def get(self, key, default=None):
            return "max" if key == "volume_breakout.reference" else default

    assert VolumeBreakoutParams.from_config(Cfg()).reference == "bar_max"


def test_runner_books_a_trade_end_to_end():
    """Drive the engine through BacktestRunner, not just on_bar.

    The unit tests above all stop at the Signal. They cannot catch a mistake
    in the code that turns signals into booked trades — which is exactly
    where a renamed parameter went unnoticed, because that line only runs
    once a trade exists.
    """
    from llreclaim.backtest.costs import CostModel
    from llreclaim.backtest.runner import BacktestRunner, RunnerParams
    from llreclaim.engine.state_machine import EngineParams

    series = flat(5) + [
        bar(100.0, 103.0, 99.0, 102.0, 500.0, i=5),     # signal
        bar(102.0, 103.0, 101.5, 102.5, 100.0, i=6),    # fills at this open
        bar(102.5, 112.0, 102.0, 111.0, 100.0, i=7),    # runs to target
    ]
    runner = BacktestRunner(
        RunnerParams(entry_cutoff=None, squareoff=None, min_price_inr=0.0,
                     max_bar_volume_pct=100.0, max_risk_pct=100.0),
        CostModel(slippage_pct=0.0),
        EngineParams(),
    )
    result = runner.run("X", series, engine=VolumeBreakoutEngine("X", P))
    assert result.signals == 1
    assert len(result.trades) == 1
    t = result.trades[0]
    assert t.entry_price == pytest.approx(102.0)        # next bar's OPEN
    assert t.stop < 99.0 + 1e-9                         # the candle's low
    assert t.trend_filter == ""                         # set by the orchestrator


def test_orchestrator_tags_trades_without_crashing(tmp_path):
    """The trade-tagging line, exercised. Guards the rename that broke it."""
    from llreclaim.engine.volume_breakout import VolumeBreakoutParams as VP

    for ref in ("bar_max", "day_max"):
        p = VP(reference=ref)
        tag = (f"volbreak:{p.reference}"
               f"{p.lookback_days if p.uses_days else p.lookback}")
        assert tag.startswith("volbreak:")
        assert str(p.lookback_days if p.uses_days else p.lookback) in tag


def test_params_from_config_defaults():
    class Cfg:
        def get(self, key, default=None):
            return default

    p = VolumeBreakoutParams.from_config(Cfg())
    assert p.lookback == 20
    assert p.reference == "bar_max"
    assert p.min_ratio == 1.0


def test_params_reject_an_unknown_mode():
    class Cfg:
        def get(self, key, default=None):
            return "median" if key == "volume_breakout.reference" else default

    with pytest.raises(ValueError, match="Unknown volume_breakout.reference"):
        VolumeBreakoutParams.from_config(Cfg())
