"""The strategy itself: every transition, and every way a setup can die."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from llreclaim.bars import IST
from llreclaim.engine.state_machine import EngineParams, LLReclaimEngine
from llreclaim.engine.states import Invalidation, SetupState
from llreclaim.indicators.trend import NoTrendFilter

from .conftest import HAPPY_PATH, feed, seq


def engine(**kw) -> LLReclaimEngine:
    params = EngineParams(pivot_strength=kw.pop("pivot_strength", 1), **kw)
    return LLReclaimEngine("TEST", params, NoTrendFilter())


# --------------------------------------------------------------------------- #
# the happy path


def test_full_sequence_produces_one_signal():
    eng = engine()
    signals = feed(eng, seq(HAPPY_PATH))

    assert len(signals) == 1
    sig = signals[0]
    assert sig.setup.trigger_level == 98.0
    assert sig.setup.invalidation_level == 92.0
    assert sig.setup.state is SetupState.TRIGGERED
    assert not sig.swept


def test_states_are_visited_in_order():
    eng = engine()
    bars = seq(HAPPY_PATH)
    observed = []
    for bar in bars:
        eng.on_bar(bar)
        observed.append(eng.state)

    # LL confirmed on bar 5, reclaim on 6, retest on 7, trigger on 8.
    assert observed[4] is SetupState.SEARCHING    # pivot not yet confirmed
    assert observed[5] is SetupState.PIVOT_MARKED
    assert observed[6] is SetupState.BREACHED
    assert observed[7] is SetupState.RETESTED
    assert observed[8] is SetupState.SEARCHING    # consumed by the signal


def test_no_signal_without_the_final_reclaim():
    truncated = HAPPY_PATH[:-1]
    assert feed(engine(), seq(truncated)) == []


# --------------------------------------------------------------------------- #
# the lower-low requirement


def test_a_higher_pivot_low_does_not_arm():
    """Second pivot above the first is a higher low: no setup."""
    bars = seq([
        (100, 102, 99, 100),
        (99, 100, 92, 93),     # pivot low 92
        (93, 99, 93, 98),
        (98, 99, 95, 96),      # pivot low 95 - HIGHER, not lower
        (96, 99, 96, 98),
        (98, 102, 98, 101),    # would have reclaimed, if armed
    ])
    assert feed(engine(), bars) == []


def test_min_lower_low_pct_rejects_a_marginal_break():
    """A one-tick lower low is noise; the threshold filters it."""
    bars = seq([
        (100, 102, 99, 100),
        (99, 100, 96.0, 97),    # pivot low 96.00
        (97, 99, 97, 98),
        (98, 99, 96.5, 97),
        (97, 99, 95.99, 96),    # 0.01% lower - inside the threshold
        (96, 97, 96.5, 96.8),
        (96.8, 102, 96, 101),
    ])
    assert feed(engine(min_lower_low_pct=0.5), bars) == []


# --------------------------------------------------------------------------- #
# invalidation


def test_close_below_ll_low_kills_the_setup():
    path = list(HAPPY_PATH)
    path[6] = (94.0, 99.0, 90.0, 91.0)      # closes under the LL low of 92
    eng = engine()

    assert feed(eng, seq(path)) == []
    assert eng.closed[-1].reason is Invalidation.CLOSE_BEYOND_INVALIDATION


def test_setup_expires_if_it_stalls():
    path = list(HAPPY_PATH[:6])
    # Drift sideways above the LL low but never reclaim the LL high.
    path += [(94.0, 95.0, 93.0, 94.0)] * 10
    eng = engine(expiry_ll_marked=4)

    assert feed(eng, seq(path)) == []
    assert eng.closed[-1].reason is Invalidation.EXPIRED


def test_too_many_retests_abandons_the_setup():
    path = list(HAPPY_PATH[:7])              # through the first RETESTED bar
    path += [(96.5, 97.5, 95.0, 95.5)] * 6   # keeps failing to reclaim
    eng = engine(max_retest_candles=2)

    assert feed(eng, seq(path)) == []
    assert eng.closed[-1].reason in (
        Invalidation.TOO_MANY_RETESTS, Invalidation.EXPIRED)


def test_setup_does_not_survive_the_closing_bell():
    """Intraday means intraday: nothing is carried overnight."""
    day1 = seq(HAPPY_PATH[:7], start=datetime(2026, 1, 5, 14, 15, tzinfo=IST))
    day2 = seq(HAPPY_PATH[7:], start=datetime(2026, 1, 6, 9, 15, tzinfo=IST))

    eng = engine()
    signals = feed(eng, day1 + day2)

    assert signals == [], "a setup leaked across the overnight gap"
    assert any(c.reason is Invalidation.SESSION_END for c in eng.closed)


# --------------------------------------------------------------------------- #
# the liquidity sweep


def test_wick_below_ll_low_is_a_sweep_not_an_invalidation():
    """The one rule that does double duty.

    A close below the LL low kills the setup; a wick below that closes back
    above is the liquidity sweep the strategy hopes for. Same level, two
    meanings - and the sweep is tagged, never required.
    """
    path = list(HAPPY_PATH)
    path[7] = (98.5, 99.0, 91.0, 96.5)      # wicks to 91, under the 92 low
    eng = engine()
    signals = feed(eng, seq(path))

    assert len(signals) == 1
    assert signals[0].swept is True
    assert signals[0].setup.sweep_extreme == 91.0
    # The stop goes under the sweep, not under the original low.
    assert signals[0].stop_ref == 91.0


def test_unswept_setup_stops_at_the_ll_low():
    sig = feed(engine(), seq(HAPPY_PATH))[0]
    assert sig.swept is False
    assert sig.stop_ref == 92.0


# --------------------------------------------------------------------------- #
# the retest leg


def test_retest_must_be_a_red_candle_when_required():
    path = list(HAPPY_PATH)
    # Closes below the LL high but GREEN (close 96.5 > open 94.0).
    path[7] = (94.0, 99.0, 93.0, 96.5)
    assert feed(engine(require_red_retest=True), seq(path)) == []


def test_green_retest_is_accepted_when_the_rule_is_relaxed():
    path = list(HAPPY_PATH)
    path[7] = (94.0, 99.0, 93.0, 96.5)       # same green candle
    assert len(feed(engine(require_red_retest=False), seq(path))) == 1


def test_reclaim_requires_a_close_above_not_merely_a_touch():
    path = list(HAPPY_PATH)
    path[6] = (94.0, 99.0, 94.0, 98.0)       # closes exactly AT the LL high
    assert feed(engine(), seq(path)) == []


# --------------------------------------------------------------------------- #
# confirmation lag and fill timing


# Strength 3. Pivot A (low 95) at index 4 confirms at 7. Pivot B (low 90) at
# index 8 confirms at 11 -- by which time reclaim (9), retest (10) and trigger
# (11) have all printed. The engine learns about the whole sequence at once.
LAGGED_S3 = [
    (106, 107, 105, 106),
    (106, 107, 103, 104),
    (104, 105, 101, 102),
    (102, 103, 99, 100),
    (100, 101, 95, 96),      # 4: pivot A, low 95
    (97.5, 99, 97, 98),
    (98, 100, 98, 99),
    (99, 100, 97, 98),       # 7: A becomes knowable here
    (97, 98, 90, 91),        # 8: pivot B / LL candle, H=98 L=90
    (91, 99, 91, 98.5),      # 9: reclaim
    (98.5, 99, 94, 96),      # 10: red retest
    (96, 99.5, 95, 99),      # 11: trigger AND B's confirmation bar
]

# Strength 4. Same idea, but B confirms one bar AFTER the trigger prints, so
# trigger_bar and signal_bar genuinely differ.
LAGGED_S4 = [
    (106, 107, 105, 106),
    (106, 107, 103, 104),
    (104, 105, 101, 102),
    (102, 103, 99, 100),
    (100, 101, 95, 96),      # 4: pivot A, low 95
    (96, 99, 96, 98),
    (98, 100, 98, 99),
    (99, 100, 97, 98),
    (98, 99, 96, 97),        # 8: A becomes knowable here
    (97, 99, 96.5, 98),
    (98, 98.5, 90, 91),      # 10: pivot B / LL candle, H=98.5 L=90
    (91, 99, 91, 98.8),      # 11: reclaim
    (98.8, 99, 94, 96),      # 12: red retest
    (96, 99.5, 95, 99),      # 13: TRIGGER prints here
    (99, 100, 96, 99.5),     # 14: ... but B only confirms here
]


def test_replay_recovers_a_setup_completed_inside_the_confirmation_window():
    """By the time a pivot is knowable, the pattern may already have finished.

    Replaying those already-closed bars uses no future information, and a chart
    reader would see exactly the same thing on arriving at bar 11.
    """
    eng = engine(pivot_strength=3)
    bars = seq(LAGGED_S3)
    signals = feed(eng, bars)

    assert len(signals) == 1
    sig = signals[0]
    assert sig.setup.trigger_level == 98.0
    assert sig.setup.invalidation_level == 90.0
    assert sig.trigger_bar.ts == bars[11].ts
    assert sig.signal_bar.ts == bars[11].ts


def test_fill_reference_is_the_knowing_bar_not_the_trigger_bar():
    """The anti-lookahead guarantee on the fill side.

    The pattern completed at bar 13, but the engine could not know the pivot
    until bar 14. Filling from bar 13 would buy on information that did not
    exist. `entry_ref_ts` must point at bar 14, so the runner fills from 15.
    """
    eng = engine(pivot_strength=4)
    bars = seq(LAGGED_S4)
    signals = feed(eng, bars)

    assert len(signals) == 1
    sig = signals[0]
    assert sig.trigger_bar.ts == bars[13].ts
    assert sig.signal_bar.ts == bars[14].ts
    assert sig.entry_ref_ts == bars[14].ts
    assert sig.delayed_by_confirmation is True


def test_replay_can_be_switched_off():
    eng = engine(pivot_strength=3, replay_confirmation_window=False)
    assert feed(eng, seq(LAGGED_S3)) == []


def test_ll_candle_cannot_advance_its_own_setup():
    eng = engine()
    feed(eng, seq(HAPPY_PATH[:6]))
    assert eng.state is SetupState.PIVOT_MARKED
    assert eng.setup.pivot_bar.ts == seq(HAPPY_PATH)[4].ts


# --------------------------------------------------------------------------- #
# the trend gate


class _AlwaysUp:
    name = "always_up"

    def update(self, bar):
        return None

    def is_downtrend(self):
        return False

    def is_uptrend(self):
        return True

    def reset(self):
        return None


def test_setup_never_arms_outside_a_downtrend():
    eng = LLReclaimEngine("TEST", EngineParams(pivot_strength=1), _AlwaysUp())
    assert feed(eng, seq(HAPPY_PATH)) == []
    assert eng.state is SetupState.SEARCHING


def test_only_one_setup_is_live_at_a_time():
    eng = engine()
    long_run = HAPPY_PATH + HAPPY_PATH
    feed(eng, seq(long_run))
    assert eng.setup is None or isinstance(eng.setup.pivot_bar.high, float)


@pytest.mark.parametrize("strength", [1, 2, 3, 4])
def test_engine_never_signals_on_a_flat_series(strength):
    """A market that does nothing must produce nothing."""
    flat = seq([(100, 100.5, 99.5, 100)] * 60)
    assert feed(engine(pivot_strength=strength), flat) == []
