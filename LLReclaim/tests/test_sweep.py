"""The isolated liquidity sweep."""

from __future__ import annotations

import pytest

from llreclaim.engine.direction import LongDirection, ShortDirection
from llreclaim.engine.sweep import SweepEngine, SweepParams
from llreclaim.indicators.trend import NoTrendFilter

from .conftest import feed, seq

MIRROR = 200.0


def flip(specs):
    return [(MIRROR - o, MIRROR - low, MIRROR - h, MIRROR - c)
            for (o, h, low, c) in specs]


def engine(direction=None, **kw) -> SweepEngine:
    params = SweepParams(pivot_strength=kw.pop("pivot_strength", 1),
                         atr_period=kw.pop("atr_period", 3), **kw)
    return SweepEngine("TEST", params, NoTrendFilter(),
                       direction or LongDirection())


# bar 1 is a pivot low at 96, confirmed on bar 2. Bar 4 wicks to 94 and
# closes back at 99 — the pool is taken and price recovers.
SWEEP_PATH = [
    (100.0, 102.0, 99.0, 100.0),
    (99.0, 100.0, 96.0, 97.0),
    (97.0, 101.0, 97.0, 100.0),
    (100.0, 101.0, 98.0, 99.0),
    (99.0, 100.0, 94.0, 99.0),
]


def test_a_wick_through_a_pivot_that_closes_back_above_is_a_signal():
    signals = feed(engine(), seq(SWEEP_PATH))

    assert len(signals) == 1
    sig = signals[0]
    assert sig.swept is True
    assert sig.setup.invalidation_level == 96.0      # the pool
    assert sig.setup.sweep_extreme == 94.0
    assert sig.stop_ref == 94.0, "stop goes under the sweep, not the pool"


def test_closing_below_the_pool_is_a_breakdown_not_a_sweep():
    path = list(SWEEP_PATH)
    path[4] = (99.0, 100.0, 94.0, 94.5)             # closes under 96
    assert feed(engine(), seq(path)) == []


def test_the_control_accepts_a_breakdown_when_the_rule_is_off():
    """Without 'close back inside' this is just 'price traded below a pivot'."""
    path = list(SWEEP_PATH)
    path[4] = (99.0, 100.0, 94.0, 94.5)
    assert len(feed(engine(require_close_back_inside=False), seq(path))) == 1


def test_price_never_reaching_the_pool_does_nothing():
    path = list(SWEEP_PATH)
    path[4] = (99.0, 100.0, 97.0, 99.0)             # stays above 96
    assert feed(engine(), seq(path)) == []


def test_a_pivot_cannot_be_swept_by_a_bar_that_confirmed_it():
    """The pool only exists once the pivot is knowable.

    Bar 2 confirms the pivot at bar 1. If bar 2 itself could sweep it, the
    engine would be trading a level it did not yet know about.
    """
    path = [
        (100.0, 102.0, 99.0, 100.0),
        (99.0, 100.0, 96.0, 97.0),
        (97.0, 101.0, 94.0, 100.0),    # dips under 96 on the confirming bar
    ]
    assert feed(engine(), seq(path)) == []


def test_only_one_trade_per_pool():
    path = list(SWEEP_PATH) + [(99.0, 100.0, 93.0, 99.0)]
    assert len(feed(engine(), seq(path))) == 1


def test_a_stale_pool_is_dropped():
    path = list(SWEEP_PATH[:4]) + [(99.0, 100.0, 98.0, 99.0)] * 10
    path.append((99.0, 100.0, 94.0, 99.0))
    assert feed(engine(max_pool_age_bars=3), seq(path)) == []


def test_sweep_depth_floor_rejects_a_graze():
    path = list(SWEEP_PATH)
    path[4] = (99.0, 100.0, 95.9, 99.0)             # 0.1 below the pool
    eng = engine(min_sweep_depth_atr=1.0)
    assert feed(eng, seq(path)) == []
    assert eng.rejected_too_shallow == 1


def test_sweep_depth_ceiling_rejects_a_collapse():
    path = list(SWEEP_PATH)
    path[4] = (99.0, 100.0, 60.0, 99.0)             # far below, then recovers
    eng = engine(max_sweep_depth_atr=2.0)
    assert feed(eng, seq(path)) == []
    assert eng.rejected_too_deep == 1


def test_pool_does_not_survive_the_session_by_default():
    from datetime import datetime
    from llreclaim.bars import IST

    day1 = seq(SWEEP_PATH[:4])
    day2 = seq([SWEEP_PATH[4]], start=datetime(2026, 1, 6, 9, 15, tzinfo=IST))
    assert feed(engine(), day1 + day2) == []


# --------------------------------------------------------------------------- #
# the mirror


def test_mirrored_sweep_of_a_pivot_high_shorts():
    signals = feed(engine(ShortDirection()), seq(flip(SWEEP_PATH)))

    assert len(signals) == 1
    sig = signals[0]
    assert sig.side == "SHORT"
    assert sig.setup.invalidation_level == pytest.approx(MIRROR - 96.0)
    assert sig.stop_ref == pytest.approx(MIRROR - 94.0)


def test_long_and_short_sweeps_are_mirrors():
    lo = feed(engine(LongDirection()), seq(SWEEP_PATH))[0]
    sh = feed(engine(ShortDirection()), seq(flip(SWEEP_PATH)))[0]
    assert sh.stop_ref == pytest.approx(MIRROR - lo.stop_ref)
    assert sh.trigger_bar.ts == lo.trigger_bar.ts


def test_params_from_config():
    class FakeCfg:
        def get(self, key, default=None):
            return {"sweep.pivot_strength": 5,
                    "sweep.min_sweep_depth_atr": 0.25,
                    "sweep.require_close_back_inside": False}.get(key, default)

    p = SweepParams.from_config(FakeCfg())
    assert p.pivot_strength == 5
    assert p.min_sweep_depth_atr == 0.25
    assert p.require_close_back_inside is False
