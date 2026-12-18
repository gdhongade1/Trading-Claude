"""The fakey / W-bottom: lower low, rally, liquidity sweep, reclaim."""

from __future__ import annotations

from dataclasses import replace

import pytest

from llreclaim.engine.direction import LongDirection, ShortDirection
from llreclaim.engine.fakey import FakeyEngine, FakeyParams
from llreclaim.engine.states import Invalidation, SetupState
from llreclaim.indicators.trend import NoTrendFilter

from .conftest import feed, seq

# A textbook W. Pivot strength 1 throughout.
#
#   bar 1  pivot low 96                 (the reference)
#   bar 4  LOWER low 92                 -> LL candle, high 98, low 92
#   bar 6  rallies to 100, above the
#          LL candle's high             -> RALLIED  (the W's middle peak)
#   bar 7  wicks to 91, closes 95       -> SWEPT    (the trap)
#   bar 8  closes 99, above the LL high -> TRIGGERED
W_PATH = [
    (100.0, 102.0, 99.0, 100.0),
    (99.0, 100.0, 96.0, 97.0),
    (97.0, 99.0, 97.0, 98.0),
    (98.0, 99.0, 95.0, 96.0),
    (96.0, 98.0, 92.0, 93.0),
    (93.0, 95.0, 93.0, 94.0),
    (94.0, 100.0, 94.0, 99.0),
    (99.0, 99.0, 91.0, 95.0),
    (95.0, 100.0, 95.0, 99.0),
]

MIRROR = 200.0


def flip(specs):
    return [(MIRROR - o, MIRROR - low, MIRROR - h, MIRROR - c)
            for (o, h, low, c) in specs]


def engine(direction=None, **kw) -> FakeyEngine:
    params = FakeyParams(pivot_strength=kw.pop("pivot_strength", 1), **kw)
    return FakeyEngine("TEST", params, NoTrendFilter(),
                       direction or LongDirection())


# --------------------------------------------------------------------------- #
# the sequence


def test_full_w_produces_one_signal():
    signals = feed(engine(), seq(W_PATH))

    assert len(signals) == 1
    sig = signals[0]
    assert sig.setup.trigger_level == 98.0
    assert sig.setup.invalidation_level == 92.0
    assert sig.swept is True


def test_states_are_visited_in_order():
    eng = engine()
    observed = []
    for bar in seq(W_PATH):
        eng.on_bar(bar)
        observed.append(eng.state)

    assert observed[4] is SetupState.SEARCHING      # pivot not yet confirmed
    assert observed[5] is SetupState.PIVOT_MARKED
    assert observed[6] is SetupState.RALLIED
    assert observed[7] is SetupState.SWEPT
    assert observed[8] is SetupState.SEARCHING      # consumed by the signal


def test_stop_sits_under_the_sweep_not_the_original_low():
    """The sweep is the real extreme; stopping at 92 would sit inside it."""
    sig = feed(engine(), seq(W_PATH))[0]
    assert sig.setup.sweep_extreme == 91.0
    assert sig.stop_ref == 91.0


# --------------------------------------------------------------------------- #
# each step is load-bearing


def test_no_sweep_means_no_trade():
    """Step 3 is mandatory here — that is what separates this from a reclaim."""
    path = list(W_PATH)
    path[7] = (99.0, 99.0, 93.0, 95.0)        # pulls back but never breaks 92
    assert feed(engine(require_sweep=True), seq(path)) == []


def test_without_the_sweep_requirement_it_becomes_a_double_bottom():
    """The control: same shape, trap never sprung."""
    path = list(W_PATH)
    path[7] = (99.0, 99.0, 93.0, 95.0)
    signals = feed(engine(require_sweep=False), seq(path))
    assert len(signals) == 1
    assert signals[0].swept is False


def test_no_rally_means_no_w():
    """Price must leave the low before returning to it, or there is no W."""
    path = list(W_PATH)
    path[6] = (94.0, 96.0, 93.0, 95.0)        # never reaches the LL high of 98
    assert feed(engine(), seq(path)) == []


def test_a_close_below_the_low_is_a_breakdown_not_a_sweep():
    path = list(W_PATH)
    path[7] = (99.0, 99.0, 88.0, 89.0)        # closes under 92
    eng = engine()

    assert feed(eng, seq(path)) == []
    assert eng.closed[-1].reason is Invalidation.CLOSE_BEYOND_INVALIDATION


def test_reclaim_must_close_above_the_ll_candle():
    path = list(W_PATH)
    path[8] = (95.0, 100.0, 95.0, 97.0)       # closes at 97, below the 98 high
    assert feed(engine(), seq(path)) == []


def test_setup_expires():
    path = list(W_PATH[:8]) + [(95.0, 96.0, 94.0, 95.0)] * 10
    eng = engine(max_wait_bars=4)
    assert feed(eng, seq(path)) == []
    assert eng.closed[-1].reason is Invalidation.EXPIRED


def test_minimum_sweep_depth_can_reject_a_shallow_wick():
    """LL candle range is 6 (98-92); a 1-point wick is 0.17 of it."""
    assert len(feed(engine(min_sweep_depth=0.1), seq(W_PATH))) == 1
    assert feed(engine(min_sweep_depth=0.5), seq(W_PATH)) == []


def test_minimum_rally_can_reject_a_shallow_bounce():
    # The rally reaches 100 from a low of 92: about 8.7%.
    assert len(feed(engine(min_rally_pct=5.0), seq(W_PATH))) == 1
    assert feed(engine(min_rally_pct=20.0), seq(W_PATH)) == []


# --------------------------------------------------------------------------- #
# rule 4: "good volume"


def _with_volume(specs, volumes):
    bars = seq(specs)
    from dataclasses import replace as dc_replace
    return [dc_replace(b, volume=v) for b, v in zip(bars, volumes, strict=True)]


def test_volume_filter_blocks_a_thin_breakout():
    bars = _with_volume(W_PATH, [1000.0] * 8 + [100.0])   # entry bar is thin
    eng = engine(volume_mult=1.5)
    assert feed(eng, bars) == []
    assert eng.volume_rejects == 1


def test_volume_filter_passes_a_heavy_breakout():
    bars = _with_volume(W_PATH, [1000.0] * 8 + [5000.0])
    assert len(feed(engine(volume_mult=1.5), bars)) == 1


def test_volume_filter_is_inert_without_volume_data():
    """Spot forex reports zero volume on every bar.

    The filter must not silently reject every trade there — it has no
    information, so it abstains rather than blocking.
    """
    bars = _with_volume(W_PATH, [0.0] * 9)
    eng = engine(volume_mult=2.0)
    assert len(feed(eng, bars)) == 1
    assert eng.volume_available is False


def test_volume_availability_is_reported():
    bars = _with_volume(W_PATH, [1000.0] * 9)
    eng = engine()
    feed(eng, bars)
    assert eng.volume_available is True


def test_entry_bar_is_excluded_from_its_own_volume_average():
    """A huge entry bar must not inflate the baseline it is judged against."""
    bars = _with_volume(W_PATH, [100.0] * 8 + [300.0])
    # Average of the prior bars is 100; 300 clears a 2x test.
    assert len(feed(engine(volume_mult=2.0), bars)) == 1
    assert feed(engine(volume_mult=4.0), bars) == []


# --------------------------------------------------------------------------- #
# the mirrored M-top


def test_mirrored_m_top_fires_for_a_short():
    signals = feed(engine(ShortDirection()), seq(flip(W_PATH)))

    assert len(signals) == 1
    sig = signals[0]
    assert sig.side == "SHORT"
    assert sig.setup.trigger_level == pytest.approx(MIRROR - 98.0)
    assert sig.stop_ref == pytest.approx(MIRROR - 91.0)
    assert sig.swept is True


def test_long_and_short_fakeys_are_exact_mirrors():
    lo = feed(engine(LongDirection()), seq(W_PATH))[0]
    sh = feed(engine(ShortDirection()), seq(flip(W_PATH)))[0]

    assert sh.setup.trigger_level == pytest.approx(MIRROR - lo.setup.trigger_level)
    assert sh.stop_ref == pytest.approx(MIRROR - lo.stop_ref)
    assert sh.trigger_bar.ts == lo.trigger_bar.ts


def test_short_does_not_fire_on_the_long_shape():
    assert feed(engine(ShortDirection()), seq(W_PATH)) == []


# --------------------------------------------------------------------------- #
# config


def test_params_from_config():
    class FakeCfg:
        def get(self, key, default=None):
            return {"fakey.pivot_strength": 2, "fakey.volume_mult": 1.5,
                    "fakey.require_sweep": False,
                    "fakey.min_rally_pct": 1.0}.get(key, default)

    p = FakeyParams.from_config(FakeCfg())
    assert p.pivot_strength == 2
    assert p.volume_mult == 1.5
    assert p.require_sweep is False
    assert replace(p, volume_mult=0.0).volume_mult == 0.0
