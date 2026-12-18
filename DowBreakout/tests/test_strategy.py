"""The gates, the exit rules, and one trade end to end."""

from __future__ import annotations

import pytest
from conftest import daily, hourly, session

from dowbreak.data import SymbolData
from dowbreak.strategy import (
    STOPS,
    TARGETS,
    DowLevels,
    DowParams,
    entry_signal,
)
from dowbreak.structure import Armed

from cprscan.indicator import MONTHLY, WEEKLY, cpr_from, period_key

from backtest.engine import Costs, Exit, Rules, run

LEVEL = Armed(high=100.0, swing_low=90.0, high_session=session(0), level_id=1)


def _cpr(high: float, low: float, close: float):
    return cpr_from(daily(0, high, low, close))


# Low enough that any breakout close clears them, so a test that is not about
# the SMA gate is not silently blocked by it.
PASSING_SMAS = {20: 80.0, 50: 75.0, 200: 70.0}


def _data(hourly_bars, *, weekly=None, monthly=None, armed_on=None,
          atr=None, prev_close=None, hourly_smas=PASSING_SMAS,
          daily_smas=PASSING_SMAS) -> SymbolData:
    """A SymbolData assembled by hand, with the same shift already applied."""
    days = armed_on if armed_on is not None else {b.session for b in hourly_bars}
    d = SymbolData(
        symbol="TEST", hourly=hourly_bars,
        weekly_cpr={period_key(day, WEEKLY): weekly for day in days} if weekly else {},
        monthly_cpr={period_key(day, MONTHLY): monthly for day in days} if monthly else {},
        armed={day: LEVEL for day in days},
        atr={day: atr for day in days} if atr else {},
        prev_daily_close={day: prev_close for day in days} if prev_close else {},
        hourly_smas=[hourly_smas for _ in hourly_bars],
        daily_smas={day: daily_smas for day in days} if daily_smas else {})
    from dowbreak.data import trigger_bars
    d.triggers = trigger_bars(hourly_bars, d.armed)
    return d


# --- the gates ------------------------------------------------------------- #

LOW_CPR = _cpr(96.0, 92.0, 93.0)      # tc well below a 101 close
HIGH_CPR = _cpr(140.0, 120.0, 138.0)  # tc well above it


def test_both_gates_pass():
    data = _data([hourly(1, 10, 101.0)], weekly=LOW_CPR, monthly=LOW_CPR)
    assert entry_signal(0, data, DowParams()) is not None


@pytest.mark.parametrize("weekly,monthly", [
    (HIGH_CPR, LOW_CPR),    # below the weekly CPR
    (LOW_CPR, HIGH_CPR),    # below the monthly CPR
])
def test_a_failing_gate_refuses(weekly, monthly):
    data = _data([hourly(1, 10, 101.0)], weekly=weekly, monthly=monthly)
    assert entry_signal(0, data, DowParams()) is None


def test_a_gate_that_cannot_be_evaluated_refuses():
    """No level means the condition is unknown. Admitting the trade would mix
    gated and ungated entries into one number and make the ablation lie."""
    data = _data([hourly(1, 10, 101.0)], weekly=LOW_CPR, monthly=None)
    assert entry_signal(0, data, DowParams()) is None


def test_turning_a_gate_off_admits_what_it_rejected():
    data = _data([hourly(1, 10, 101.0)], weekly=HIGH_CPR, monthly=LOW_CPR)
    assert entry_signal(0, data, DowParams()) is None
    loose = DowParams(require_weekly_cpr=False)
    assert entry_signal(0, data, loose) is not None


def test_monthly_on_daily_close_reads_the_previous_session():
    """The hourly close clears the monthly CPR; the previous daily close does
    not. The two readings must disagree, or the flag means nothing."""
    monthly = _cpr(104.0, 96.0, 103.0)     # tc at 102
    data = _data([hourly(1, 10, 110.0)], weekly=LOW_CPR, monthly=monthly,
                 prev_close=95.0)
    assert entry_signal(0, data, DowParams()) is not None
    strict = DowParams(monthly_on_daily_close=True)
    assert entry_signal(0, data, strict) is None


# --- the moving-average gate ----------------------------------------------- #

BLOCKING = {20: 80.0, 50: 75.0, 200: 500.0}   # the 200 sits above any close


def test_a_close_under_one_hourly_average_is_refused():
    """ALL of them, not a majority. One average above price fails the gate."""
    data = _data([hourly(1, 10, 101.0)], weekly=LOW_CPR, monthly=LOW_CPR,
                 hourly_smas=BLOCKING)
    assert entry_signal(0, data, DowParams()) is None
    assert entry_signal(0, data, DowParams(require_hourly_smas=False)) is not None


def test_a_close_under_one_daily_average_is_refused():
    data = _data([hourly(1, 10, 101.0)], weekly=LOW_CPR, monthly=LOW_CPR,
                 daily_smas=BLOCKING)
    assert entry_signal(0, data, DowParams()) is None
    assert entry_signal(0, data, DowParams(require_daily_smas=False)) is not None


def test_the_two_timeframes_are_tested_separately():
    """Clearing the hourly averages says nothing about the daily ones: 200
    hourly bars is about 28 sessions, 200 daily bars is nearly a year."""
    data = _data([hourly(1, 10, 101.0)], weekly=LOW_CPR, monthly=LOW_CPR,
                 hourly_smas=PASSING_SMAS, daily_smas=BLOCKING)
    assert entry_signal(0, data, DowParams(require_daily_smas=False)) is not None
    assert entry_signal(0, data, DowParams(require_hourly_smas=False)) is None


def test_a_missing_average_refuses_rather_than_passes():
    """Still warming up is not the same as having cleared it. Admitting these
    would run the early sample under a different rule from the rest."""
    data = _data([hourly(1, 10, 101.0)], weekly=LOW_CPR, monthly=LOW_CPR,
                 hourly_smas=None)
    assert entry_signal(0, data, DowParams()) is None


def test_the_gate_can_be_turned_off_entirely():
    data = _data([hourly(1, 10, 101.0)], weekly=LOW_CPR, monthly=LOW_CPR,
                 hourly_smas=None, daily_smas=None)
    off = DowParams(require_hourly_smas=False, require_daily_smas=False)
    assert entry_signal(0, data, off) is not None


def test_a_bar_that_is_not_a_trigger_never_signals():
    data = _data([hourly(1, 10, 99.0)], weekly=LOW_CPR, monthly=LOW_CPR)
    assert entry_signal(0, data, DowParams()) is None


# --- the exit rules -------------------------------------------------------- #

def _levels(entry=101.0, breakout_low=99.0, atr=2.0):
    return DowLevels(entry=entry, level=LEVEL, breakout_low=breakout_low,
                     cpr=LOW_CPR, monthly=LOW_CPR, atr=atr)


def test_every_stop_is_below_the_entry_or_none():
    L = _levels()
    for name, fn in STOPS.items():
        v = fn(L)
        assert v is None or v < L.entry, name


def test_every_target_is_above_the_entry_or_none():
    L = _levels()
    for name, fn in TARGETS.items():
        v = fn(L)
        assert v is None or v > L.entry, name


def test_named_stops_resolve_to_the_right_numbers():
    L = _levels()
    assert STOPS["dow_swing_low"](L) == 90.0
    assert STOPS["breakout_low"](L) == 99.0
    assert STOPS["atr2"](L) == pytest.approx(101.0 - 4.0)


def test_a_stop_above_the_entry_is_refused_not_clamped():
    """A silently-substituted stop would book a trade nobody could take."""
    L = DowLevels(entry=101.0, level=LEVEL, breakout_low=102.0,
                  cpr=HIGH_CPR, monthly=HIGH_CPR, atr=None)
    assert STOPS["breakout_low"](L) is None
    assert STOPS["wk_bc"](L) is None
    assert STOPS["atr2"](L) is None, "no ATR means the rule cannot apply"


# --- end to end ------------------------------------------------------------ #

RULES = Rules(signal=entry_signal, stops=STOPS, targets=TARGETS)
NO_COST = Costs(per_leg_pct=0.0, slippage_pct=0.0)


def test_one_setup_produces_exactly_one_trade_filled_at_the_next_open():
    bars = [
        hourly(1, 10, 99.0),      # below the level
        hourly(1, 11, 101.0),     # the breakout: signals here
        hourly(1, 12, 102.0),     # fills at THIS bar's open
        hourly(1, 13, 103.0),
        # Entry 102, stop 90, so 2R sits at 126 and this does not reach it.
        hourly(1, 14, 121.0, high=121.0),
    ]
    data = _data(bars, weekly=LOW_CPR, monthly=LOW_CPR)
    res = run(data, "dow_swing_low", "rr2.0", params=DowParams(),
              costs=NO_COST, rules=RULES)
    assert res.signals == 1
    assert len(res.trades) == 1
    t = res.trades[0]
    assert t.entry == bars[2].open, "fills are the NEXT bar's open, not the close"
    assert t.stop == 90.0


def test_a_gap_through_the_stop_fills_at_the_open():
    bars = [
        hourly(1, 10, 99.0),
        hourly(1, 11, 101.0),
        hourly(1, 12, 102.0),
        hourly(1, 13, 80.0, high=80.0, low=80.0),   # opens under the stop
    ]
    data = _data(bars, weekly=LOW_CPR, monthly=LOW_CPR)
    res = run(data, "dow_swing_low", "rr2.0", params=DowParams(),
              costs=NO_COST, rules=RULES)
    t = res.trades[0]
    assert t.reason is Exit.GAP_STOP
    assert t.exit_price == 80.0, "a stop cannot protect across a gap"


def test_no_second_trade_while_the_move_continues():
    bars = ([hourly(1, 10, 99.0)]
            + [hourly(1, h, 100.0 + h) for h in range(11, 15)])
    data = _data(bars, weekly=LOW_CPR, monthly=LOW_CPR)
    res = run(data, "dow_swing_low", "rr3.0", params=DowParams(),
              costs=NO_COST, rules=RULES)
    assert res.signals == 1, "a continuing move is one setup, not four"
