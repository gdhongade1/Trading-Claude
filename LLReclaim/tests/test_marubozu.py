"""Marubozu retracement: detection, the resting limit, and the limit fill."""

from __future__ import annotations

import pytest

from llreclaim.backtest.costs import CostModel
from llreclaim.backtest.runner import BacktestRunner, ExitReason, RunnerParams
from llreclaim.bars import Bar
from llreclaim.engine.direction import LongDirection, ShortDirection
from llreclaim.engine.marubozu import MarubozuEngine, MarubozuParams, body_ratio
from llreclaim.engine.state_machine import EngineParams
from llreclaim.engine.states import Invalidation, SetupState
from llreclaim.indicators.trend import NoTrendFilter
from llreclaim.indicators.volatility import Atr, true_range

from .conftest import feed, seq

# Quiet bars to warm the ATR (range 1), then a big bullish Marubozu
# (open 100, high 110.2, low 99.9, close 110 -> range 10.3, body 10,
# ratio 0.97, about 10x ATR), then a retracement into it.
QUIET = [(100.0, 100.5, 99.5, 100.0)] * 20
MARU = (100.0, 110.2, 99.9, 110.0)


def engine(direction=None, **kw) -> MarubozuEngine:
    return MarubozuEngine("TEST", MarubozuParams(**kw), NoTrendFilter(),
                          direction or LongDirection())


# --------------------------------------------------------------------------- #
# ATR


def test_true_range_covers_a_gap():
    bar = Bar(ts=None, open=110, high=112, low=108, close=111, volume=1)
    assert true_range(bar, None) == 4
    assert true_range(bar, 100.0) == 12        # gap up from 100


def test_atr_is_not_ready_until_it_has_a_full_period():
    atr = Atr(5)
    bars = seq([(100, 101, 99, 100)] * 4)
    for b in bars:
        assert atr.update(b) is None
    assert atr.update(seq([(100, 101, 99, 100)])[0]) is not None


# --------------------------------------------------------------------------- #
# detection


def test_body_ratio():
    full = Bar(ts=None, open=100, high=110, low=100, close=110, volume=1)
    doji = Bar(ts=None, open=105, high=110, low=100, close=105, volume=1)
    assert body_ratio(full) == pytest.approx(1.0)
    assert body_ratio(doji) == pytest.approx(0.0)


def test_a_big_clean_candle_arms_a_limit():
    eng = engine()
    feed(eng, seq(QUIET + [MARU]))

    assert eng.marubozus_found == 1
    assert eng.state is SetupState.PIVOT_MARKED
    # 50% back into a 10.3 range from a high of 110.2
    assert eng.limit_price == pytest.approx(110.2 - 0.5 * 10.3)
    assert eng.setup.invalidation_level == 99.9


def test_a_long_wick_disqualifies_it():
    wicky = (100.0, 120.0, 99.9, 110.0)        # body 10 of a 20.1 range
    eng = engine()
    feed(eng, seq(QUIET + [wicky]))
    assert eng.marubozus_found == 0


def test_a_small_candle_disqualifies_it():
    """Clean body, but no bigger than the recent average."""
    small = (100.0, 100.6, 99.95, 100.55)
    eng = engine()
    feed(eng, seq(QUIET + [small]))
    assert eng.marubozus_found == 0


def test_a_bearish_candle_does_not_arm_a_long():
    bearish = (110.0, 110.1, 99.8, 100.0)
    eng = engine(LongDirection())
    feed(eng, seq(QUIET + [bearish]))
    assert eng.marubozus_found == 0


def test_a_bearish_candle_arms_a_short():
    bearish = (110.0, 110.1, 99.8, 100.0)
    eng = engine(ShortDirection())
    feed(eng, seq(QUIET + [bearish]))

    assert eng.marubozus_found == 1
    # For a short the trade reference is the LOW, retracing upward.
    assert eng.setup.trigger_level == 99.8
    assert eng.setup.invalidation_level == 110.1
    assert eng.limit_price == pytest.approx(99.8 + 0.5 * 10.3)


def test_atr_must_be_warm_before_anything_arms():
    eng = engine(atr_period=14)
    feed(eng, seq([MARU] * 3))
    assert eng.marubozus_found == 0


# --------------------------------------------------------------------------- #
# the retracement


def test_price_reaching_the_limit_produces_a_limit_signal():
    limit = 110.2 - 0.5 * 10.3        # 105.05
    retrace = (110.0, 110.0, 104.5, 106.0)      # trades through 105.05
    signals = feed(engine(), seq(QUIET + [MARU, retrace]))

    assert len(signals) == 1
    sig = signals[0]
    assert sig.is_limit
    assert sig.limit_price == pytest.approx(limit)
    assert sig.stop_ref == 99.9


def test_a_shallow_pullback_does_not_fill():
    shallow = (110.0, 110.0, 106.0, 108.0)      # never reaches 105.05
    assert feed(engine(), seq(QUIET + [MARU, shallow])) == []


def test_deeper_retracement_setting_waits_longer():
    """Range 10.3 from a high of 110.2: 50% is 105.05, 60% is 104.02.

    A pullback to 104.5 fills the shallower order and leaves the deeper one
    resting — which is the real trade-off in the 50-60% band: a better price
    or a filled order, not both.
    """
    pullback = (110.0, 110.0, 104.5, 106.0)
    assert len(feed(engine(entry_retracement=0.5), seq(QUIET + [MARU, pullback]))) == 1
    assert feed(engine(entry_retracement=0.6), seq(QUIET + [MARU, pullback])) == []


def test_the_limit_expires():
    drift = [(110.0, 110.1, 109.0, 110.0)] * 6
    eng = engine(max_wait_bars=3)
    assert feed(eng, seq(QUIET + [MARU] + drift)) == []
    assert eng.closed[-1].reason is Invalidation.EXPIRED


def test_a_close_below_the_marubozu_low_cancels_the_order():
    collapse = (110.0, 110.0, 95.0, 96.0)       # closes under 99.9
    eng = engine()
    assert feed(eng, seq(QUIET + [MARU, collapse])) == []
    assert eng.closed[-1].reason is Invalidation.CLOSE_BEYOND_INVALIDATION


def test_a_newer_marubozu_replaces_the_pending_one():
    second = (110.0, 120.4, 109.9, 120.2)
    eng = engine()
    feed(eng, seq(QUIET + [MARU, second]))
    assert eng.marubozus_found == 2
    assert eng.setup.pivot_bar.high == 120.4


# --------------------------------------------------------------------------- #
# the runner fills a limit on its own bar, not the next open


def _runner(**kw) -> BacktestRunner:
    kw.setdefault("max_risk_pct", 50.0)
    kw.setdefault("min_risk_pct", 0.0)
    params = RunnerParams(capital_inr=1_000_000.0, risk_per_trade_pct=1.0,
                          max_bar_volume_pct=100.0, min_price_inr=0.0, **kw)
    return BacktestRunner(params, CostModel(slippage_pct=0.0),
                          EngineParams(pivot_strength=1))


def test_limit_fills_on_the_signal_bar_at_the_limit_price():
    """A market order at the next open would be a different strategy."""
    retrace = (110.0, 110.0, 104.5, 106.0)
    bars = seq(QUIET + [MARU, retrace, (106.0, 107.0, 105.0, 106.0)])
    eng = MarubozuEngine("TEST", MarubozuParams(), NoTrendFilter(), LongDirection())

    result = _runner().run("TEST", bars, engine=eng)
    assert len(result.trades) == 1
    t = result.trades[0]

    assert t.entry_ts == bars[21].ts, "filled on the bar that reached the limit"
    assert t.raw_entry == pytest.approx(110.2 - 0.5 * 10.3)
    assert t.stop < t.entry_price


def test_a_gap_through_the_limit_fills_better_not_worse():
    """A buy limit at 105 on a bar opening at 102 fills at 102."""
    gap = (102.0, 103.0, 101.0, 102.5)
    bars = seq(QUIET + [MARU, gap, (102.5, 103.0, 102.0, 102.5)])
    eng = MarubozuEngine("TEST", MarubozuParams(), NoTrendFilter(), LongDirection())

    t = _runner().run("TEST", bars, engine=eng).trades[0]
    assert t.raw_entry == 102.0


def test_the_filling_bar_can_also_stop_the_trade_out():
    """Price fell to the limit and kept going. Both happened on one bar."""
    through = (110.0, 110.0, 95.0, 99.95)      # reaches limit, then the stop
    bars = seq(QUIET + [MARU, through, (99.95, 100.0, 99.0, 99.5)])
    eng = MarubozuEngine("TEST", MarubozuParams(), NoTrendFilter(), LongDirection())

    result = _runner().run("TEST", bars, engine=eng)
    assert len(result.trades) == 1
    t = result.trades[0]
    assert t.exit_reason in (ExitReason.STOP, ExitReason.GAP_STOP)
    assert t.exit_ts == bars[21].ts, "resolved on the same bar it filled"


def test_stop_sits_below_the_marubozu_low():
    retrace = (110.0, 110.0, 104.5, 106.0)
    bars = seq(QUIET + [MARU, retrace, (106.0, 130.0, 105.0, 129.0)])
    eng = MarubozuEngine("TEST", MarubozuParams(), NoTrendFilter(), LongDirection())

    t = _runner(stop_buffer_pct=0.1).run("TEST", bars, engine=eng).trades[0]
    assert t.stop < 99.9
    assert t.stop == pytest.approx(99.9 * (1 - 0.001))
    assert t.exit_reason is ExitReason.TARGET


def test_short_marubozu_is_booked_the_other_way():
    bearish = (110.0, 110.1, 99.8, 100.0)
    retrace = (100.0, 105.5, 100.0, 105.0)      # rallies through the 50% level
    bars = seq(QUIET + [bearish, retrace, (105.0, 106.0, 104.0, 105.0)])
    eng = MarubozuEngine("TEST", MarubozuParams(), NoTrendFilter(), ShortDirection())

    t = _runner().run("TEST", bars, engine=eng).trades[0]
    assert t.side == "SHORT"
    assert t.stop > t.entry_price
    assert t.target < t.entry_price


def test_params_from_config():
    class FakeCfg:
        def get(self, key, default=None):
            return {"marubozu.min_body_ratio": 0.9,
                    "marubozu.min_range_atr": 2.0,
                    "marubozu.entry_retracement": 0.6}.get(key, default)

    p = MarubozuParams.from_config(FakeCfg())
    assert p.min_body_ratio == 0.9
    assert p.min_range_atr == 2.0
    assert p.entry_retracement == 0.6
