"""Weekly+daily screening, and the random-entry control."""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from llreclaim.bars import IST, Bar
from llreclaim.engine.direction import LongDirection, ShortDirection
from llreclaim.engine.random_entry import RandomEntryEngine, RandomEntryParams
from llreclaim.indicators.trend import (
    DOWN,
    FLAT,
    UP,
    CompositeTrend,
    HtfTrend,
    build_htf_trend_series,
)

from .conftest import feed, seq


def bars_from_closes(closes, start=date(2026, 1, 5), step_days=1):
    out = []
    for i, c in enumerate(closes):
        d = start + timedelta(days=i * step_days)
        ts = datetime(d.year, d.month, d.day, 9, 15, tzinfo=IST)
        out.append(Bar(ts=ts, open=c, high=c + 1, low=c - 1, close=c, volume=1000.0))
    return out


# --------------------------------------------------------------------------- #
# HtfTrend


def test_verdict_takes_effect_only_after_its_bar_closes():
    """A weekly bar stamped Monday governs the FOLLOWING Monday onward."""
    weekly = bars_from_closes([100 - i for i in range(60)], step_days=7)
    series = build_htf_trend_series(weekly, fast=5, slow=10, step_days=7)

    first_bar_session = weekly[0].session
    effective, _ = series[0]
    assert effective == first_bar_session + timedelta(days=7)


def test_htf_trend_resolves_the_latest_verdict_in_force():
    series = [(date(2026, 1, 5), DOWN), (date(2026, 2, 2), UP)]
    f = HtfTrend(series)

    def verdict_on(d: date):
        ts = datetime(d.year, d.month, d.day, 9, 15, tzinfo=IST)
        f.update(Bar(ts=ts, open=1, high=1, low=1, close=1, volume=0))
        return f.is_downtrend(), f.is_uptrend()

    assert verdict_on(date(2026, 1, 20)) == (True, False)    # still the first
    assert verdict_on(date(2026, 2, 10)) == (False, True)    # now the second


def test_sessions_before_any_verdict_are_flat():
    f = HtfTrend([(date(2026, 6, 1), DOWN)])
    ts = datetime(2026, 1, 5, 9, 15, tzinfo=IST)
    f.update(Bar(ts=ts, open=1, high=1, low=1, close=1, volume=0))
    assert not f.is_downtrend()
    assert not f.is_uptrend()


def test_weekly_series_tracks_a_sustained_decline():
    weekly = bars_from_closes([200 - 2 * i for i in range(60)], step_days=7)
    series = build_htf_trend_series(weekly, fast=5, slow=10, step_days=7)
    assert series[-1][1] == DOWN


# --------------------------------------------------------------------------- #
# CompositeTrend


class _Fixed:
    def __init__(self, verdict):
        self.verdict = verdict

    def update(self, bar):
        return None

    def is_downtrend(self):
        return self.verdict == DOWN

    def is_uptrend(self):
        return self.verdict == UP

    def reset(self):
        return None


def test_composite_requires_every_part_to_agree():
    both_down = CompositeTrend([_Fixed(DOWN), _Fixed(DOWN)])
    assert both_down.is_downtrend()
    assert not both_down.is_uptrend()


def test_one_disagreeing_timeframe_blocks_the_screen():
    """'Downtrend on W and D' means both, not one of them."""
    split = CompositeTrend([_Fixed(DOWN), _Fixed(UP)])
    assert not split.is_downtrend()
    assert not split.is_uptrend()

    half_flat = CompositeTrend([_Fixed(DOWN), _Fixed(FLAT)])
    assert not half_flat.is_downtrend()


def test_empty_composite_permits_nothing():
    empty = CompositeTrend([])
    assert not empty.is_downtrend()
    assert not empty.is_uptrend()


# --------------------------------------------------------------------------- #
# the random-entry control


# A monotonic ramp contains NO pivot lows, so the control would never find a
# stop reference and never fire. Real series oscillate; this one zigzags with
# an upward drift so pivot lows actually form.
def zigzag(n=80, drift=0.3, swing=2.0, up=True):
    out = []
    for i in range(n):
        base = 100 + (drift * i if up else -drift * i)
        c = base + (swing if i % 2 else -swing)
        out.append((c, c + 1, c - 1, c))
    return out


UPWARD = zigzag()


def random_engine(direction=None, seed=0, **kw):
    params = RandomEntryParams(pivot_strength=kw.pop("pivot_strength", 1),
                               seed=seed, **kw)
    return RandomEntryEngine("TEST", params, None, direction or LongDirection())


def test_random_entry_is_reproducible_for_a_seed():
    bars = seq(UPWARD)
    a = [s.trigger_bar.ts for s in feed(random_engine(seed=7), bars)]
    b = [s.trigger_bar.ts for s in feed(random_engine(seed=7), bars)]
    assert a == b and a


def test_different_seeds_give_different_draws():
    bars = seq(UPWARD)
    a = [s.trigger_bar.ts for s in feed(random_engine(seed=1, entry_probability=0.2), bars)]
    b = [s.trigger_bar.ts for s in feed(random_engine(seed=2, entry_probability=0.2), bars)]
    assert a != b


def test_probability_controls_how_often_it_fires():
    bars = seq(UPWARD)
    rare = feed(random_engine(seed=3, entry_probability=0.01), bars)
    often = feed(random_engine(seed=3, entry_probability=0.9), bars)
    assert len(often) > len(rare)


def test_zero_probability_never_fires():
    assert feed(random_engine(entry_probability=0.0), seq(UPWARD)) == []


def test_random_entry_still_risks_a_real_pivot():
    """The control must carry the same risk model, or it is not a control."""
    sig = feed(random_engine(seed=5, entry_probability=0.5), seq(UPWARD))[0]
    assert sig.stop_ref == sig.setup.invalidation_level
    assert sig.stop_ref < sig.trigger_bar.close, "a long's stop sits below price"


def test_random_entry_obeys_the_trend_screen():
    class _NeverDown:
        def update(self, bar):
            return None

        def is_downtrend(self):
            return False

        def is_uptrend(self):
            return False

        def reset(self):
            return None

    eng = RandomEntryEngine("TEST", RandomEntryParams(pivot_strength=1, seed=1,
                                                      entry_probability=1.0),
                            _NeverDown(), LongDirection())
    assert feed(eng, seq(UPWARD)) == []


def test_random_entry_mirrors_for_shorts():
    sig = feed(random_engine(ShortDirection(), seed=4, entry_probability=0.5),
               seq(zigzag(up=False)))[0]
    assert sig.side == "SHORT"
    assert sig.stop_ref > sig.trigger_bar.close, "a short's stop sits above price"


def test_stale_pivots_are_not_used_as_stops():
    bars = seq(UPWARD)
    eng = random_engine(seed=9, entry_probability=1.0, max_pivot_age_bars=2)
    signals = feed(eng, bars)
    for s in signals:
        age = (s.trigger_bar.ts - s.setup.pivot_bar.ts).total_seconds() / 900
        assert age <= 4, "stop reference drifted far from the entry"
