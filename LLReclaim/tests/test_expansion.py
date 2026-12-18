"""The two-expanding-marubozu engine, and the resampling that feeds it.

The volume-floor tests carry more weight here than they look. Commodity daily
series contain hundreds of zero-wick bars printed on a handful of contracts,
and a marubozu filter without a volume floor selects precisely those — it finds
the bars where nothing traded and calls them conviction.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from llreclaim.bars import IST, Bar
from llreclaim.engine.direction import LongDirection, ShortDirection
from llreclaim.engine.expansion import (
    ExpansionEngine,
    ExpansionParams,
    body,
    body_ratio,
)
from llreclaim.sources.resample import base_interval, is_derived, resample

from .conftest import feed

START = datetime(2026, 1, 5, 9, 15, tzinfo=IST)
P = ExpansionParams(min_body_ratio=0.85, min_expansion=2.0,
                    min_volume_ratio=0.0)     # volume off unless under test


def bars(specs: list[tuple[float, float, float, float]], *,
         volume: float = 1000.0, minutes: int = 3) -> list[Bar]:
    return [Bar(ts=START + timedelta(minutes=minutes * i), open=o, high=h,
                low=low, close=c, volume=volume)
            for i, (o, h, low, c) in enumerate(specs)]


# A clean long pair: body 1.0 then body 3.0, both near-perfect marubozu.
# A leading bar is included because the engine needs a previous bar to compare.
LONG_PAIR = [
    (100.0, 100.2, 99.8, 100.0),     # doji filler, forms no pair
    (100.0, 101.05, 99.95, 101.0),   # body 1.0, b/r ~0.91
    (101.0, 104.05, 100.95, 104.0),  # body 3.0, b/r ~0.97
]
SHORT_PAIR = [
    (100.0, 100.2, 99.8, 100.0),
    (100.0, 100.05, 98.95, 99.0),    # body 1.0 down
    (99.0, 99.05, 95.95, 96.0),      # body 3.0 down
]


def test_long_pair_fires_once():
    sigs = feed(ExpansionEngine("X", P), bars(LONG_PAIR))
    assert len(sigs) == 1
    assert sigs[0].side == "LONG"


def test_stop_is_the_first_candles_close():
    """Step 5, and the reason stop_override exists: a CLOSE, not a wick."""
    sig = feed(ExpansionEngine("X", P), bars(LONG_PAIR))[0]
    assert sig.setup.stop_override == pytest.approx(101.0)
    assert sig.stop_ref == pytest.approx(101.0)
    # NOT the pivot bar's low, which is what Setup would derive by default.
    assert sig.stop_ref != pytest.approx(sig.setup.pivot_bar.low)


def test_entry_is_the_second_close_filled_next_bar():
    sig = feed(ExpansionEngine("X", P), bars(LONG_PAIR))[0]
    assert sig.trigger_bar.close == pytest.approx(104.0)
    assert sig.signal_bar.ts == sig.trigger_bar.ts
    assert sig.limit_price is None          # market order at the next open


def test_risk_is_about_the_second_body():
    """The geometry that makes two candles viable where three were not."""
    sig = feed(ExpansionEngine("X", P), bars(LONG_PAIR))[0]
    risk = sig.trigger_bar.close - sig.stop_ref
    assert risk == pytest.approx(3.0)       # the second body, not 5 units


def test_short_pair_mirrors():
    sigs = feed(ExpansionEngine("X", P, ShortDirection()), bars(SHORT_PAIR))
    assert len(sigs) == 1
    assert sigs[0].side == "SHORT"
    assert sigs[0].stop_ref == pytest.approx(99.0)
    # A short's stop sits ABOVE its entry.
    assert sigs[0].stop_ref > sigs[0].trigger_bar.close


def test_long_engine_ignores_a_red_pair():
    assert feed(ExpansionEngine("X", P), bars(SHORT_PAIR)) == []


def test_mixed_colours_do_not_pair():
    mixed = [(100.0, 100.2, 99.8, 100.0),
             (100.0, 101.05, 99.95, 101.0),    # green
             (101.0, 101.05, 97.95, 98.0)]     # red
    assert feed(ExpansionEngine("X", P), bars(mixed)) == []


# --------------------------------------------------------------------------- #
# the marubozu condition


def test_wicky_candles_are_rejected():
    """Both candles must be nearly all body."""
    wicky = [(100.0, 100.2, 99.8, 100.0),
             (100.0, 102.0, 99.0, 101.0),      # body 1.0 of range 3.0 -> 0.33
             (101.0, 104.05, 100.95, 104.0)]
    assert feed(ExpansionEngine("X", P), bars(wicky)) == []
    # Relaxing the floor admits it.
    loose = replace(P, min_body_ratio=0.30)
    assert len(feed(ExpansionEngine("X", loose), bars(wicky))) == 1


def test_second_candle_must_also_be_marubozu():
    half = [(100.0, 100.2, 99.8, 100.0),
            (100.0, 101.05, 99.95, 101.0),
            (101.0, 107.0, 100.95, 104.0)]     # body 3 of range 6 -> 0.5
    assert feed(ExpansionEngine("X", P), bars(half)) == []


def test_body_ratio_helpers():
    b = Bar(ts=START, open=10.0, high=12.0, low=9.0, close=11.0, volume=1.0)
    assert body(b) == pytest.approx(1.0)
    assert body_ratio(b) == pytest.approx(1.0 / 3.0)
    flat = Bar(ts=START, open=10.0, high=10.0, low=10.0, close=10.0, volume=1.0)
    assert body_ratio(flat) == 0.0        # zero range, not a division error


# --------------------------------------------------------------------------- #
# the expansion condition


def test_second_body_must_expand_enough():
    """body2 = 1.5x body1 fails a 2x requirement and passes a 1.5x one."""
    modest = [(100.0, 100.2, 99.8, 100.0),
              (100.0, 101.05, 99.95, 101.0),    # body 1.0
              (101.0, 102.55, 100.95, 102.5)]   # body 1.5
    assert feed(ExpansionEngine("X", P), bars(modest)) == []
    assert len(feed(ExpansionEngine("X", replace(P, min_expansion=1.5)),
                    bars(modest))) == 1


def test_max_expansion_rejects_a_spike():
    huge = [(100.0, 100.2, 99.8, 100.0),
            (100.0, 101.05, 99.95, 101.0),      # body 1.0
            (101.0, 121.05, 100.95, 121.0)]     # body 20.0
    capped = replace(P, max_expansion=5.0)
    assert feed(ExpansionEngine("X", capped), bars(huge)) == []
    assert len(feed(ExpansionEngine("X", P), bars(huge))) == 1


def test_zero_body_first_candle_cannot_be_a_base():
    """A doji base would make every expansion ratio infinite."""
    doji = [(100.0, 100.2, 99.8, 100.0),
            (100.0, 100.0, 100.0, 100.0),       # body 0
            (100.0, 103.05, 99.95, 103.0)]
    assert feed(ExpansionEngine("X", P), bars(doji)) == []


# --------------------------------------------------------------------------- #
# the volume floor


def test_dead_volume_bars_are_rejected():
    """The filter that stops a marubozu scan selecting empty bars."""
    params = replace(P, min_volume_ratio=0.20, volume_window=20)
    # 20 bars of normal volume to establish a median, then the pair on 1%.
    warm = bars([(100.0, 100.2, 99.8, 100.0)] * 20, volume=1000.0)
    tail = [Bar(ts=warm[-1].ts + timedelta(minutes=3 * (i + 1)),
                open=o, high=h, low=low, close=c, volume=10.0)
            for i, (o, h, low, c) in enumerate(LONG_PAIR[1:])]
    assert feed(ExpansionEngine("X", params), warm + tail) == []

    # The identical pair on normal volume is taken.
    tail_ok = [replace(b, volume=1000.0) for b in tail]
    assert len(feed(ExpansionEngine("X", params), warm + tail_ok)) == 1


def test_volume_floor_is_skipped_when_the_instrument_reports_none():
    """Spot FX has no volume; the filter must not reject the whole market."""
    params = replace(P, min_volume_ratio=0.20, volume_window=20)
    warm = bars([(100.0, 100.2, 99.8, 100.0)] * 20, volume=0.0)
    tail = [Bar(ts=warm[-1].ts + timedelta(minutes=3 * (i + 1)),
                open=o, high=h, low=low, close=c, volume=0.0)
            for i, (o, h, low, c) in enumerate(LONG_PAIR[1:])]
    assert len(feed(ExpansionEngine("X", params), warm + tail)) == 1


def test_volume_median_excludes_the_bar_being_judged():
    """Otherwise a huge-volume bar would raise the bar it must clear."""
    params = replace(P, min_volume_ratio=0.20, volume_window=20)
    eng = ExpansionEngine("X", params)
    feed(eng, bars([(100.0, 100.2, 99.8, 100.0)] * 15, volume=100.0))
    assert len(eng._vols) == 15


# --------------------------------------------------------------------------- #
# session handling


def test_same_session_requirement_splits_a_pair():
    strict = replace(P, require_same_session=True)
    spec = bars(LONG_PAIR)
    # Push the second candle of the pair into the next day.
    spec[2] = replace(spec[2], ts=spec[2].ts + timedelta(days=1))
    assert feed(ExpansionEngine("X", strict), spec) == []
    # The default (futures) treats the boundary as nothing special.
    assert len(feed(ExpansionEngine("X", P), spec)) == 1


def test_no_entry_after_the_bell_when_carry_is_off():
    intraday = replace(P, allow_overnight_carry=False)
    late = [Bar(ts=datetime(2026, 1, 5, 15, 9, tzinfo=IST) + timedelta(minutes=3 * i),
                open=o, high=h, low=low, close=c, volume=1000.0)
            for i, (o, h, low, c) in enumerate(LONG_PAIR)]
    assert late[-1].tod.hour == 15 and late[-1].tod.minute >= 15
    assert feed(ExpansionEngine("X", intraday), late) == []


# --------------------------------------------------------------------------- #
# diagnostics and plumbing


def test_counters_track_the_filter_chain():
    eng = ExpansionEngine("X", P)
    feed(eng, bars(LONG_PAIR))
    assert eng.pairs_same_colour >= 1
    assert eng.pairs_marubozu == 1
    assert eng.pairs_expanded == 1


def test_engine_is_stateless_between_pairs():
    """Two separate pairs in one series both fire."""
    seq = bars(LONG_PAIR) + bars(LONG_PAIR)
    shifted = seq[:3] + [replace(b, ts=b.ts + timedelta(minutes=30))
                         for b in seq[3:]]
    assert len(feed(ExpansionEngine("X", P), shifted)) == 2


def test_params_from_config_defaults():
    class Cfg:
        def get(self, key, default=None):
            return default

    p = ExpansionParams.from_config(Cfg())
    assert p.min_body_ratio == 0.85
    assert p.min_expansion == 2.0
    assert p.min_volume_ratio == 0.20


# --------------------------------------------------------------------------- #
# resampling


def _minute_frame(n: int):
    import pandas as pd
    idx = pd.date_range("2026-01-05 09:15", periods=n, freq="1min", tz=IST)
    return pd.DataFrame({
        "open": [100.0 + i for i in range(n)],
        "high": [100.5 + i for i in range(n)],
        "low": [99.5 + i for i in range(n)],
        "close": [100.2 + i for i in range(n)],
        "volume": [10.0] * n,
    }, index=idx)


def test_resample_aggregates_ohlcv_correctly():
    out = resample(_minute_frame(9), "3m")
    assert len(out) == 3
    first = out.iloc[0]
    assert first["open"] == pytest.approx(100.0)       # first open
    assert first["close"] == pytest.approx(102.2)      # LAST close of the three
    assert first["high"] == pytest.approx(102.5)       # MAX high, not max close
    assert first["low"] == pytest.approx(99.5)         # MIN low
    assert first["volume"] == pytest.approx(30.0)      # SUM


def test_resample_drops_a_partial_trailing_bucket():
    """A bucket holding one minute has no real close."""
    out = resample(_minute_frame(7), "3m")
    assert len(out) == 2        # 6 minutes of complete buckets, 7th dropped


def test_resample_drops_empty_buckets_rather_than_filling():
    import pandas as pd
    df = _minute_frame(3)
    gap = _minute_frame(3)
    gap.index = pd.date_range("2026-01-05 10:15", periods=3, freq="1min", tz=IST)
    out = resample(pd.concat([df, gap]), "3m")
    # One bucket each side of the hour-long gap, and nothing invented between.
    assert len(out) == 2


def test_resample_rejects_an_unknown_interval():
    with pytest.raises(ValueError, match="not a derived interval"):
        resample(_minute_frame(3), "7m")


def test_resample_requires_ohlcv():
    df = _minute_frame(3).drop(columns=["volume"])
    with pytest.raises(ValueError, match="missing"):
        resample(df, "3m")


def test_derived_interval_registry():
    assert is_derived("3m") and base_interval("3m") == "1m"
    assert not is_derived("15m")
    assert base_interval("15m") == "15m"


def test_resample_handles_empty_input():
    import pandas as pd
    empty = pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
    assert len(resample(empty, "3m")) == 0
