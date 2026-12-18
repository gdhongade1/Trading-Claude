"""The sell setup: uptrend, higher high, breakdown, retest, break again.

The short side is the long side reflected, so the strongest test available is
symmetry: mirror a candle sequence about a price axis and the mirrored engine
must produce the mirrored result. That catches a flipped comparison anywhere
in the direction object, the state machine or the runner — which a hand-written
short-only test easily would not.
"""

from __future__ import annotations

import pytest

from llreclaim.backtest.costs import CostModel
from llreclaim.backtest.runner import BacktestRunner, ExitReason, RunnerParams
from llreclaim.bars import Bar
from llreclaim.engine.direction import (
    LongDirection,
    ShortDirection,
    build_direction,
)
from llreclaim.engine.state_machine import EngineParams, LLReclaimEngine
from llreclaim.engine.states import Invalidation, SetupState
from llreclaim.indicators.trend import NoTrendFilter

from .conftest import HAPPY_PATH, feed, seq

MIRROR = 200.0   # reflect prices about this axis


def flip(specs: list[tuple[float, float, float, float]]):
    """Reflect OHLC about MIRROR: highs become lows, red becomes green."""
    return [(MIRROR - o, MIRROR - low, MIRROR - h, MIRROR - c)
            for (o, h, low, c) in specs]


def engine(direction="SHORT", **kw) -> LLReclaimEngine:
    params = EngineParams(pivot_strength=kw.pop("pivot_strength", 1), **kw)
    return LLReclaimEngine("TEST", params, NoTrendFilter(),
                           build_direction(direction))


# The mirrored happy path: an uptrend making a higher high, breaking below the
# HH candle's low, closing back above it on a GREEN candle, then breaking down
# again. Derived from HAPPY_PATH so the two can never diverge.
SHORT_PATH = flip(HAPPY_PATH)


# --------------------------------------------------------------------------- #
# the mirrored sequence


def test_short_setup_fires_on_the_mirrored_sequence():
    signals = feed(engine(), seq(SHORT_PATH))

    assert len(signals) == 1
    sig = signals[0]
    assert sig.side == "SHORT"
    # LL high 98 / LL low 92 reflect to HH low 102 / HH high 108.
    assert sig.setup.trigger_level == pytest.approx(MIRROR - 98.0)
    assert sig.setup.invalidation_level == pytest.approx(MIRROR - 92.0)


def test_long_and_short_are_exact_mirrors():
    """The symmetry guarantee. One flipped comparison breaks this."""
    long_sigs = feed(engine("LONG"), seq(HAPPY_PATH))
    short_sigs = feed(engine("SHORT"), seq(SHORT_PATH))

    assert len(long_sigs) == len(short_sigs) == 1
    lo, sh = long_sigs[0], short_sigs[0]

    assert sh.setup.trigger_level == pytest.approx(MIRROR - lo.setup.trigger_level)
    assert sh.setup.invalidation_level == pytest.approx(
        MIRROR - lo.setup.invalidation_level)
    assert sh.stop_ref == pytest.approx(MIRROR - lo.stop_ref)
    assert sh.trigger_bar.ts == lo.trigger_bar.ts
    assert sh.swept == lo.swept


def test_short_states_are_visited_in_order():
    eng = engine()
    observed = []
    for bar in seq(SHORT_PATH):
        eng.on_bar(bar)
        observed.append(eng.state)

    assert observed[4] is SetupState.SEARCHING     # pivot not yet confirmed
    assert observed[5] is SetupState.PIVOT_MARKED
    assert observed[6] is SetupState.BREACHED
    assert observed[7] is SetupState.RETESTED
    assert observed[8] is SetupState.SEARCHING     # consumed by the signal


def test_short_does_not_fire_on_the_long_sequence():
    """A downtrend making lower lows must not produce a sell signal."""
    assert feed(engine("SHORT"), seq(HAPPY_PATH)) == []


def test_long_does_not_fire_on_the_short_sequence():
    assert feed(engine("LONG"), seq(SHORT_PATH)) == []


# --------------------------------------------------------------------------- #
# the rules that flip


def test_short_retest_must_be_a_green_candle():
    """Step 5 mirrored: the pullback into the HH low must close GREEN."""
    path = list(SHORT_PATH)
    # The mirrored retest bar, forced red (close below open).
    o, h, low, c = path[7]
    path[7] = (o, h, low, o - 2.0)
    assert feed(engine(require_red_retest=True), seq(path)) == []


def test_short_is_invalidated_by_a_close_above_the_hh_high():
    path = list(SHORT_PATH)
    hh_high = MIRROR - 92.0                     # the invalidation level
    path[6] = (MIRROR - 94.0, hh_high + 3.0, MIRROR - 99.0, hh_high + 2.0)
    eng = engine()

    assert feed(eng, seq(path)) == []
    assert eng.closed[-1].reason is Invalidation.CLOSE_BEYOND_INVALIDATION


def test_short_sweep_is_a_wick_ABOVE_the_hh_high():
    """Mirrored sweep: take out the highs, close back below, stay valid."""
    path = list(SHORT_PATH)
    hh_high = MIRROR - 92.0
    o, _, low, c = path[7]
    path[7] = (o, hh_high + 1.0, low, c)        # wicks above, closes below
    signals = feed(engine(), seq(path))

    assert len(signals) == 1
    assert signals[0].swept is True
    assert signals[0].setup.sweep_extreme == pytest.approx(hh_high + 1.0)
    # The stop goes ABOVE the sweep, not merely above the HH high.
    assert signals[0].stop_ref == pytest.approx(hh_high + 1.0)


def test_short_needs_a_higher_high_not_a_lower_one():
    long_path = [
        (100, 102, 99, 100),
        (99, 108, 92, 93),      # pivot HIGH at 108
        (93, 99, 93, 94),
        (94, 105, 94, 96),      # pivot HIGH at 105 - LOWER, not higher
        (96, 99, 96, 98),
        (98, 99, 90, 91),
    ]
    assert feed(engine("SHORT"), seq(long_path)) == []


# --------------------------------------------------------------------------- #
# the trend gate


class _AlwaysDown:
    name = "always_down"

    def update(self, bar):
        return None

    def is_downtrend(self):
        return True

    def is_uptrend(self):
        return False

    def reset(self):
        return None


def test_short_never_arms_outside_an_uptrend():
    eng = LLReclaimEngine("TEST", EngineParams(pivot_strength=1),
                          _AlwaysDown(), ShortDirection())
    assert feed(eng, seq(SHORT_PATH)) == []


# --------------------------------------------------------------------------- #
# direction objects


def test_direction_factory():
    assert isinstance(build_direction("long"), LongDirection)
    assert isinstance(build_direction("SHORT"), ShortDirection)
    with pytest.raises(ValueError, match="Unknown direction"):
        build_direction("sideways")


def test_directions_disagree_on_every_comparison():
    """Each helper must genuinely flip, not accidentally share a sign."""
    lo, sh = LongDirection(), ShortDirection()
    bar = Bar(ts=None, open=100, high=110, low=90, close=105, volume=1)

    assert lo.trigger_level(bar) == 110 and sh.trigger_level(bar) == 90
    assert lo.invalidation_level(bar) == 90 and sh.invalidation_level(bar) == 110
    assert lo.breaches_trigger(111, 110) and sh.breaches_trigger(89, 90)
    assert lo.breaches_invalidation(89, 90) and sh.breaches_invalidation(111, 110)
    assert lo.is_new_extreme(90, 100, 0.0) and sh.is_new_extreme(110, 100, 0.0)
    assert lo.sign == 1 and sh.sign == -1


# --------------------------------------------------------------------------- #
# the runner books a short correctly


def _short_runner(**kw) -> BacktestRunner:
    kw.setdefault("max_risk_pct", 50.0)
    kw.setdefault("min_risk_pct", 0.0)
    params = RunnerParams(capital_inr=1_000_000.0, risk_per_trade_pct=1.0,
                          max_bar_volume_pct=100.0, min_price_inr=0.0, **kw)
    return BacktestRunner(params, CostModel(slippage_pct=0.0),
                          EngineParams(pivot_strength=1))


def test_short_trade_stop_is_above_and_target_below_entry():
    bars = seq(SHORT_PATH + [(100.0, 100.5, 99.5, 100.0)])
    result = _short_runner().run("TEST", bars, NoTrendFilter(), ShortDirection())

    assert len(result.trades) == 1
    t = result.trades[0]
    assert t.side == "SHORT"
    assert t.stop > t.entry_price, "a short's stop belongs above entry"
    assert t.target < t.entry_price, "a short's target belongs below entry"
    assert t.risk_per_share > 0
    assert t.realised_target_r == pytest.approx(2.0)


def test_short_profits_when_price_falls():
    bars = seq(SHORT_PATH + [(100.0, 100.5, 99.5, 100.0),
                             (100.0, 100.5, 70.0, 72.0)])
    result = _short_runner().run("TEST", bars, NoTrendFilter(), ShortDirection())

    t = result.trades[0]
    assert t.exit_reason is ExitReason.TARGET
    assert t.gross_inr > 0
    assert t.net_r > 1.9


def test_short_loses_when_price_rises():
    bars = seq(SHORT_PATH + [(100.0, 100.5, 99.5, 100.0),
                             (100.0, 130.0, 99.5, 129.0)])
    result = _short_runner().run("TEST", bars, NoTrendFilter(), ShortDirection())

    t = result.trades[0]
    assert t.exit_reason in (ExitReason.STOP, ExitReason.GAP_STOP)
    assert t.net_r < -0.99


def test_short_gap_above_the_stop_fills_at_the_open():
    bars = seq(SHORT_PATH + [(100.0, 100.5, 99.5, 100.0),
                             (150.0, 151.0, 149.0, 150.0)])
    result = _short_runner().run("TEST", bars, NoTrendFilter(), ShortDirection())

    t = result.trades[0]
    assert t.exit_reason is ExitReason.GAP_STOP
    assert t.raw_exit == 150.0
    assert t.net_r < -1.5


def test_short_pays_stt_on_the_entry_leg():
    """Intraday STT falls on the SELL leg - the ENTRY of a short.

    Costing a short as though its sell were the exit would misprice every
    trade, because the two legs trade at different prices.
    """
    costed = BacktestRunner(
        RunnerParams(capital_inr=1_000_000.0, risk_per_trade_pct=1.0,
                     max_bar_volume_pct=100.0, min_price_inr=0.0,
                     max_risk_pct=50.0, min_risk_pct=0.0),
        CostModel(), EngineParams(pivot_strength=1))
    bars = seq(SHORT_PATH + [(100.0, 100.5, 99.5, 100.0),
                             (100.0, 100.5, 70.0, 72.0)])
    t = costed.run("TEST", bars, NoTrendFilter(), ShortDirection()).trades[0]

    model = CostModel()
    expected = (model.leg_cost(t.entry_price * t.shares, "SELL")
                + model.leg_cost(t.exit_price * t.shares, "BUY"))
    assert t.costs_inr == pytest.approx(expected)
    assert t.net_inr == pytest.approx(t.gross_inr - t.costs_inr)
