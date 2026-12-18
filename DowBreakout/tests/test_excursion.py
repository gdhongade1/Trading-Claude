"""Maximum favourable excursion, and the breakeven what-if built on it."""

from __future__ import annotations

import pytest
from conftest import hourly
from test_strategy import LOW_CPR, RULES, _data

from dowbreak.excursion import (
    STOP_EXITS,
    breakeven_what_if,
    measure,
    quantiles,
)
from dowbreak.strategy import DowParams

from backtest.engine import Costs, run

NO_COST = Costs(per_leg_pct=0.0, slippage_pct=0.0)


def _run(bars, stop="dow_swing_low", target="rr3.0", costs=NO_COST):
    data = _data(bars, weekly=LOW_CPR, monthly=LOW_CPR)
    res = run(data, stop, target, params=DowParams(), costs=costs, rules=RULES)
    return data, res


def test_mfe_is_the_highest_high_while_the_trade_was_open():
    # Breaks at bar 1, fills at bar 2's open (102). Runs to 130, then stops.
    bars = [
        hourly(1, 10, 99.0),
        hourly(1, 11, 101.0),
        hourly(1, 12, 102.0),
        hourly(1, 13, 110.0, high=130.0),
        hourly(1, 14, 89.0, high=95.0, low=85.0),   # through the 90 stop
    ]
    data, res = _run(bars)
    assert len(res.trades) == 1
    e = measure(data, res.trades, NO_COST)[0]
    assert e.reason in STOP_EXITS
    assert e.mfe_pct == pytest.approx((130.0 - 102.0) / 102.0 * 100.0)
    assert e.bars_to_peak == 1, "peak is the second bar the trade was open"


def test_a_high_after_the_exit_is_not_counted():
    """The trade was closed. What the stock did next is not its excursion."""
    bars = [
        hourly(1, 10, 99.0),
        hourly(1, 11, 101.0),
        hourly(1, 12, 102.0),
        hourly(1, 13, 89.0, high=95.0, low=85.0),   # stopped out here
        hourly(1, 14, 300.0, high=300.0),           # irrelevant
    ]
    data, res = _run(bars)
    e = measure(data, res.trades, NO_COST)[0]
    assert e.mfe_pct < 10.0, "the 300 bar came after the exit"


def test_a_trade_that_never_traded_above_its_fill_reports_a_negative_mfe():
    """Not 0.00. The fill carries slippage, so the high can sit below it, and
    reporting zero would read as 'it got back to breakeven' when it did not."""
    bars = [
        hourly(1, 10, 99.0),
        hourly(1, 11, 101.0),
        hourly(1, 12, 102.0, high=102.0, low=102.0),
        hourly(1, 13, 89.0, high=95.0, low=85.0),
    ]
    data, res = _run(bars, costs=Costs(per_leg_pct=0.0, slippage_pct=0.5))
    e = measure(data, res.trades, Costs(per_leg_pct=0.0, slippage_pct=0.5))[0]
    assert e.mfe_pct < 0.0
    assert e.never_green


def test_costs_make_a_small_favourable_move_worthless():
    """+0.20% in your favour is not +0.20% in your pocket."""
    bars = [
        hourly(1, 10, 99.0),
        hourly(1, 11, 101.0),
        hourly(1, 12, 102.0, high=102.2),
        hourly(1, 13, 89.0, high=95.0, low=85.0),
    ]
    costs = Costs(per_leg_pct=0.111, slippage_pct=0.05)
    data, res = _run(bars, costs=costs)
    e = measure(data, res.trades, costs)[0]
    assert e.mfe_pct > 0.0
    assert e.mfe_net_pct < 0.0, "the toll exceeded the move"
    assert e.never_green


def test_mfe_in_r_uses_the_risk_actually_taken():
    bars = [
        hourly(1, 10, 99.0),
        hourly(1, 11, 101.0),
        hourly(1, 12, 102.0),
        hourly(1, 13, 108.0, high=108.0),
        hourly(1, 14, 89.0, high=95.0, low=85.0),
    ]
    data, res = _run(bars)
    t = res.trades[0]
    e = measure(data, res.trades, NO_COST)[0]
    assert e.mfe_r == pytest.approx(e.mfe_pct / t.risk_pct)
    # Entry 102, stop 90 -> 11.76% risk; a 5.88% MFE is half of it.
    assert e.mfe_r == pytest.approx(0.5, abs=0.01)


# --- the breakeven what-if ------------------------------------------------- #

def test_breakeven_rescues_a_loser_that_first_ran_far_enough():
    bars = [
        hourly(1, 10, 99.0),
        hourly(1, 11, 101.0),
        hourly(1, 12, 102.0),
        hourly(1, 13, 115.0, high=115.0),           # +13, past 1R (12)
        hourly(1, 14, 100.0, high=116.0, low=95.0),  # touches entry on the way
        hourly(1, 15, 89.0, high=95.0, low=85.0),   # would have stopped here
    ]
    data, res = _run(bars)
    assert res.trades[0].reason in STOP_EXITS
    out = breakeven_what_if(data, res.trades, arm_at_r=1.0, costs=NO_COST)
    assert out["rescued"] == 1
    assert out["truncated"] == 0


def test_breakeven_truncates_a_winner_that_dipped_back_first():
    """The case that decides whether the rule is any good. A table counting
    only rescued losers is an advertisement."""
    bars = [
        hourly(1, 10, 99.0),
        hourly(1, 11, 101.0),
        hourly(1, 12, 102.0),
        hourly(1, 13, 115.0, high=115.0),            # arms at 1R
        hourly(1, 14, 103.0, high=115.0, low=101.0),  # dips through entry
        hourly(1, 15, 140.0, high=140.0),            # then runs to target
    ]
    data, res = _run(bars)
    assert res.trades[0].net_r > 0, "it is a winner as it stands"
    out = breakeven_what_if(data, res.trades, arm_at_r=1.0, costs=NO_COST)
    assert out["truncated"] == 1
    assert out["rescued"] == 0


def test_a_trade_that_never_arms_is_untouched():
    bars = [
        hourly(1, 10, 99.0),
        hourly(1, 11, 101.0),
        hourly(1, 12, 102.0),
        hourly(1, 13, 89.0, high=103.0, low=85.0),
    ]
    data, res = _run(bars)
    out = breakeven_what_if(data, res.trades, arm_at_r=1.0, costs=NO_COST)
    assert out["unchanged"] == 1
    assert out["exp_r"] == pytest.approx(res.trades[0].net_r)


def test_breakeven_is_a_small_loss_not_a_scratch_once_costs_are_real():
    bars = [
        hourly(1, 10, 99.0),
        hourly(1, 11, 101.0),
        hourly(1, 12, 102.0),
        hourly(1, 13, 115.0, high=115.0),
        hourly(1, 14, 100.0, high=116.0, low=95.0),
        hourly(1, 15, 89.0, high=95.0, low=85.0),
    ]
    costs = Costs(per_leg_pct=0.111, slippage_pct=0.05)
    data, res = _run(bars, costs=costs)
    out = breakeven_what_if(data, res.trades, arm_at_r=1.0, costs=costs)
    assert out["exp_r"] < 0.0, "the toll is still due at breakeven"


# --- the percentile helper -------------------------------------------------- #

def test_quantiles_return_values_that_actually_occurred():
    xs = [5.0, 1.0, 3.0, 2.0, 4.0]
    q = quantiles(xs)
    assert q[0] == 1.0
    assert q[100] == 5.0
    assert q[50] == 3.0
    assert all(v in xs for v in q.values()), "no interpolated phantoms"


def test_quantiles_of_nothing_is_empty():
    assert quantiles([]) == {}
