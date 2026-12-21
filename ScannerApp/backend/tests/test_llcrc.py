"""The LL CRC adapter: that it reports what the engine knew, when it knew it.

The pattern itself is LLReclaim's and is tested there (541 tests). What is
tested here is the adapter — the three things that go wrong when you wrap a
stateful engine in a per-bar lookup:

  1. the snapshot captures VALUES, not a reference to a mutable Setup;
  2. a trigger is stamped where the engine KNEW, not where the pattern closed;
  3. truncating the series does not change an answer already given.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

import pytest
from conftest import FakeBar

from app import llcrc
from app.llcrc import Reclaim, params_for, reclaims, reclaims_for, to_ll_bars
from app.session import IST

from llreclaim.engine.states import SetupState

EPOCH = datetime.combine(date(2026, 1, 1), time(0, 0), tzinfo=IST)


def _bar(i: int, o: float, h: float, lo: float, c: float) -> FakeBar:
    """Bar `i`, stamped an hour apart so order is explicit and calendar-free."""
    return FakeBar(ts=EPOCH + timedelta(hours=i), open=o, high=h, low=lo,
                   close=c)


def _zigzag(turns: list[float], per_leg: int = 5) -> list[FakeBar]:
    """Bars walking linearly between `turns`, five to a leg.

    A zigzag, not a staircase, and that distinction is the whole reason this
    helper exists. `SwingStructureTrend` is driven by confirmed PIVOTS, not by
    bars, so a monotonic decline contains no structure at all — it has no local
    extremes for the detector to confirm, the trend is never established, and
    the engine refuses every setup. Five bars a leg gives a strength-3 detector
    room to confirm each turn.
    """
    bars: list[FakeBar] = []
    i = 0
    prev = turns[0]
    for target in turns[1:]:
        for k in range(1, per_leg + 1):
            p = prev + (target - prev) * k / per_leg
            bars.append(_bar(i, p, p + 0.6, p - 0.6, p))
            i += 1
        prev = target
    return bars


# Four lower highs and four lower lows, so `pivots=2` (which wants three
# consecutive of each) has a downtrend by the end, then a final lower low at
# 150 and a small bounce. The LL candle's high is 150.60 and its low 149.40.
_TURNS = [210.0, 190.0, 202.0, 178.0, 194.0, 166.0, 186.0, 150.0, 154.0]
LL_TRIGGER = 150.60      # the LL candle's HIGH - what must be closed through
LL_INVALID = 149.40      # the LL candle's LOW  - a close under this kills it


def _down_then_reclaim() -> list[FakeBar]:
    """A series that walks the whole LL -> C -> R -> C sequence.

    A downtrend in confirmed pivots, a final lower low, a close back above that
    candle's high (C), a red bar closing back inside it (R), and a close
    through the high again (C).
    """
    bars = _zigzag(_TURNS)
    n = len(bars)
    # R: RED, and closing back INSIDE the LL candle - below its high but above
    # its low. Below the low is not a retest, it is the invalidation.
    bars.append(_bar(n, 154.0, 154.5, 149.8, 150.0))
    # C: close back through the trigger level.
    bars.append(_bar(n + 1, 150.0, 158.0, 149.9, 157.0))
    # One bar after, to prove the trigger is reported once and not again.
    bars.append(_bar(n + 2, 157.0, 159.0, 156.0, 158.0))
    return bars


PARAMS = params_for("1d")


def test_the_fixture_levels_are_where_the_tests_assume():
    """Pinned: every assertion below is about this LL candle, and a tweak to
    the zigzag that moved its high or low would quietly retarget them all."""
    bars = _down_then_reclaim()
    out = reclaims(bars, PARAMS, "TEST")
    live = [out[b.ts] for b in bars if b.ts in out]
    assert live, "the fixture forms no setup at all"
    assert live[0].trigger_level == pytest.approx(LL_TRIGGER)
    assert live[0].invalidation_level == pytest.approx(LL_INVALID)


def test_the_sequence_reaches_triggered_and_passes_through_retested():
    bars = _down_then_reclaim()
    out = reclaims(bars, PARAMS, "TEST")

    states = [(i, out[b.ts].state) for i, b in enumerate(bars) if b.ts in out]
    assert states, "no setup formed at all - the fixture is not exercising it"

    reached = {s for _, s in states}
    assert SetupState.RETESTED in reached, (
        f"the R of CRC never happened; saw {sorted(s.value for s in reached)}")
    assert SetupState.TRIGGERED in reached, (
        f"the final C never happened; saw {sorted(s.value for s in reached)}")

    # Exactly one bar is the trigger: the pattern completes once.
    fired = [i for i, b in enumerate(bars)
             if b.ts in out and out[b.ts].triggered_here]
    assert len(fired) == 1, f"triggered on {len(fired)} bars, expected 1"
    # And RETESTED comes before it.
    retested = [i for i, s in states if s is SetupState.RETESTED]
    assert min(retested) < fired[0]


def test_triggered_here_is_narrower_than_the_triggered_state():
    """The distinction the scanner depends on.

    `state is TRIGGERED` can hold on more than one bar; `triggered_here` marks
    the single bar the engine stamped a Signal to. Listing on the state would
    relist a name every bar it stayed there.
    """
    bars = _down_then_reclaim()
    out = reclaims(bars, PARAMS, "TEST")
    triggered_state = [b for b in bars
                       if b.ts in out and out[b.ts].state is SetupState.TRIGGERED]
    stamped = [b for b in bars if b.ts in out and out[b.ts].triggered_here]
    assert len(stamped) <= len(triggered_state)
    assert len(stamped) == 1


def test_snapshots_hold_values_not_a_live_setup_reference():
    """`Setup` is mutated in place as bars advance.

    Storing the object would give every bar the FINAL state, which would look
    like the pattern completing far earlier than it did — a lookahead bug that
    no amount of careful level arithmetic would catch.
    """
    bars = _down_then_reclaim()
    out = reclaims(bars, PARAMS, "TEST")
    seen = [out[b.ts].state for b in bars if b.ts in out]
    assert len(set(seen)) > 1, (
        "every bar reports the same state - the snapshot is a reference, "
        "not a copy")
    assert all(isinstance(out[b.ts], Reclaim) for b in bars if b.ts in out)


@pytest.mark.parametrize("cut", range(36, 44))
def test_truncating_the_series_changes_nothing_already_known(cut: int):
    """The lookahead guard, as `test_levels.py` applies to swing highs."""
    bars = _down_then_reclaim()
    if cut > len(bars):
        pytest.skip("fixture shorter than this cut")
    full = reclaims(bars, PARAMS, "TEST")
    partial = reclaims(bars[:cut], PARAMS, "TEST")
    last = bars[cut - 1].ts
    assert partial.get(last) == full.get(last)


def test_a_bar_with_no_live_setup_is_absent_rather_than_empty():
    """Absent is a refusal the scanner can read. A Reclaim with zeroed levels
    would be a setup that does not exist, described as though it did."""
    flat = [_bar(i, 100.0, 101.0, 99.0, 100.0) for i in range(30)]
    assert reclaims(flat, PARAMS, "TEST") == {}


# --- the two settings that would silently empty three boards ---------------- #

def test_overnight_carry_is_on_for_every_board():
    """With it off, a pivot from another session is rejected and nothing
    survives the bell. On the daily and weekly boards every bar IS its own
    session, so the default would mean no setup can ever form — three
    permanently empty panels, never raising."""
    for interval in ("60m", "1d", "1wk"):
        assert params_for(interval).allow_overnight_carry is True


def test_the_daily_board_can_actually_produce_a_setup():
    """The end-to-end version of the test above: the same fixture that forms a
    setup must still form one under the daily preset, whose bars are each a
    separate session."""
    bars = _down_then_reclaim()
    assert reclaims(bars, params_for("1d"), "TEST") != {}


def test_an_unknown_interval_is_refused_not_guessed():
    with pytest.raises(ValueError, match="no LL CRC preset"):
        params_for("5m")


def test_the_trend_filter_is_the_measured_one():
    """LLReclaim's +0.228 R/trade daily result was taken with
    `swing_structure`. Pinning it here stops the board from quietly listing a
    setup that nobody has measured."""
    assert llcrc.TREND_PIVOTS == 2


# --- the bar conversion ------------------------------------------------------ #

def test_conversion_preserves_every_field_and_adds_the_colour():
    src = [_bar(0, 100.0, 105.0, 99.0, 104.0), _bar(1, 104.0, 106.0, 100.0, 101.0)]
    out = to_ll_bars(src)
    for a, b in zip(src, out):
        assert (a.ts, a.open, a.high, a.low, a.close) == \
               (b.ts, b.open, b.high, b.low, b.close)
    # The reason the conversion exists at all: the engine reads `is_red`.
    assert out[0].is_green
    assert out[1].is_red


# --- the gate ---------------------------------------------------------------- #

class _Cache:
    def __init__(self, bars):
        self.bars = bars
        self.reads = 0

    def read(self, symbol, interval):
        self.reads += 1
        return self.bars


def test_the_engine_is_not_run_when_no_scanner_asks():
    cache = _Cache(_down_then_reclaim())
    assert reclaims_for(cache, "TEST", "1d", wanted=False) == {}
    assert cache.reads == 0


def test_the_engine_runs_when_a_scanner_does_ask():
    cache = _Cache(_down_then_reclaim())
    assert reclaims_for(cache, "TEST", "1d", wanted=True) != {}
    assert cache.reads == 1


def test_a_symbol_with_no_bars_yields_nothing_rather_than_raising():
    assert reclaims_for(_Cache([]), "TEST", "1d", wanted=True) == {}


# --- the risk the list is really about --------------------------------------- #

def test_risk_pct_measures_trigger_to_invalidation():
    r = Reclaim(state=SetupState.RETESTED, trigger_level=100.0,
                invalidation_level=95.0, ll_ts=EPOCH)
    assert r.risk_pct == pytest.approx(5.0)
    assert r.is_armed


def test_risk_pct_refuses_to_divide_by_a_nonsense_trigger():
    r = Reclaim(state=SetupState.RETESTED, trigger_level=0.0,
                invalidation_level=0.0, ll_ts=EPOCH)
    assert r.risk_pct == 0.0


# =========================================================================== #
# Was the break real, or merely a touch?
#
# Reported from the UI as "the LL candle's high is not at all broken once". It
# had been: PRESTIGE closed 1650.60 against a 1649.50 trigger on 2026-12-21 -
# 1.10 points, 0.067% - on a gap-down bar that opened AT its high, so nothing
# had ever traded through the price being reclaimed. Nothing here was wrong;
# `llr.py scan` on the same bars agreed, and truncation never changes a past
# verdict. The engine simply has no notion of HOW FAR a close got through, so
# `Reclaim` grew one and `registry` reads it.
# =========================================================================== #

def test_breach_pct_measures_the_best_close_above_the_trigger():
    """The fixture's final C closes at 157.0 against a 150.60 trigger."""
    bars = _down_then_reclaim()
    out = reclaims(bars, PARAMS, "TEST")
    fired = next(r for r in out.values() if r.triggered_here)
    assert fired.breach_pct == pytest.approx(
        (157.0 - LL_TRIGGER) / LL_TRIGGER * 100, rel=1e-6)


def test_breach_pct_never_counts_a_bar_the_stamped_one_cannot_see():
    """The high-water mark is taken from closes up to and including the bar
    being stamped. Reading later bars would make a setup look stronger at the
    moment it armed than anyone could have known."""
    bars = _down_then_reclaim()
    out = reclaims(bars, PARAMS, "TEST")
    for b in bars:
        r = out.get(b.ts)
        if r is None or r.best_close <= 0:
            continue
        upto = [x.close for x in bars if r.ll_ts < x.ts <= b.ts]
        assert r.best_close == pytest.approx(max(upto)), b.ts


def test_breach_pct_is_zero_before_any_close_follows_the_lower_low():
    """PIVOT_MARKED with nothing after it yet is not a 0%-breach reclaim, and
    `registry` refuses it rather than treating 0 as cleared."""
    bars = _down_then_reclaim()
    out = reclaims(bars, PARAMS, "TEST")
    early = [r for r in out.values() if r.best_close <= 0]
    assert all(r.breach_pct == 0.0 for r in early)


def test_a_candle_that_traded_above_its_open_says_so():
    bars = _down_then_reclaim()
    out = reclaims(bars, PARAMS, "TEST")
    live = next(iter(out.values()))
    assert live.ll_traded_above_open is True
    assert live.ll_open < live.trigger_level


def test_a_gap_open_lower_low_candle_is_recognised():
    """high == open: the session gapped down, opened at its high and sold off,
    so the level being reclaimed is where the gap started rather than a price
    anyone defended. 13% of armed hourly setups look like this."""
    bars = _down_then_reclaim()
    # Which bar the engine marks as the pivot is the zigzag's business, so it
    # is located rather than assumed - hardcoding an index here would silently
    # retarget the test if a turn moved.
    pivot_ts = next(iter(reclaims(bars, PARAMS, "TEST").values())).ll_ts
    i = next(k for k, b in enumerate(bars) if b.ts == pivot_ts)
    assert bars[i].open < bars[i].high, "the unmodified pivot has an upper wick"

    # Same high and low, but opening AT the high: a gap-down bar that sold off.
    bars[i] = _bar(i, bars[i].high, bars[i].high, bars[i].low, bars[i].close)
    out = reclaims(bars, PARAMS, "TEST")
    live = [r for r in out.values() if r.ll_ts == pivot_ts]
    assert live, "the fixture no longer forms a setup on that candle"
    assert all(r.ll_traded_above_open is False for r in live)
    assert all(r.ll_open == pytest.approx(r.trigger_level) for r in live)


def test_risk_pct_still_reads_off_the_same_two_levels():
    """Added fields must not have displaced the ones already relied on."""
    bars = _down_then_reclaim()
    live = next(iter(reclaims(bars, PARAMS, "TEST").values()))
    assert live.risk_pct == pytest.approx(
        (LL_TRIGGER - LL_INVALID) / LL_TRIGGER * 100)


def test_an_armed_or_triggered_setup_never_reports_a_non_positive_breach():
    """The invariant that caught a real bug here.

    Reaching RETESTED or TRIGGERED required a close THROUGH the level, so the
    high-water mark since the lower low must be above it. An earlier version
    accumulated that mark as the walk advanced and reported a NEGATIVE breach on
    OBEROIRLTY, because `replay_confirmation_window=True` replays the bars
    between a pivot and its confirmation inside one `on_bar` and the breach
    happened in there, unseen from outside. Checked across the real F&O hourly
    history: 6,718 armed or triggered occurrences, none non-positive.
    """
    bars = _down_then_reclaim()
    for r in reclaims(bars, PARAMS, "TEST").values():
        if r.is_armed or r.triggered_here:
            assert r.breach_pct > 0.0, r


def test_the_breach_is_measured_from_the_pivot_not_from_the_series_start():
    """A slice bug would quietly return the highest close of all time, which on
    a recovering symbol passes every threshold."""
    bars = _down_then_reclaim()
    out = reclaims(bars, PARAMS, "TEST")
    r = next(r for r in out.values() if r.triggered_here)
    before_pivot = [b.close for b in bars if b.ts <= r.ll_ts]
    assert r.best_close <= max(b.close for b in bars)
    assert r.best_close != max(before_pivot) or len(before_pivot) == 0, \
        "the mark must come from bars AFTER the lower low"
