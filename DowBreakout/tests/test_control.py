"""The random-entry control, and the one way it can quietly stop being one.

A control is only a control if it differs from the treatment in exactly one
thing. These tests pin that, because the failure is silent: a control drawn
from a looser screen is easy to beat, and the comparison then flatters the
strategy without any error appearing anywhere.
"""

from __future__ import annotations

from conftest import hourly, session
from test_strategy import BLOCKING, LOW_CPR, PASSING_SMAS, _data

from dowbreak.control import eligible_bars, random_rules
from dowbreak.strategy import DowParams, entry_signal, gates_pass


def _bars(n: int = 8) -> list:
    """Hourly bars, the first of which breaks the armed level at 100."""
    return [hourly(1, 10, 101.0)] + [hourly(1, 10 + k, 99.0 + k * 0.1)
                                     for k in range(1, n)]


def test_the_real_trigger_is_never_in_the_control_pool():
    """Otherwise the control contains the treatment."""
    data = _data(_bars(), weekly=LOW_CPR, monthly=LOW_CPR)
    pool = eligible_bars(data, DowParams())
    assert data.triggers, "the fixture must produce a trigger"
    assert not set(pool) & set(data.triggers)


def test_the_pool_obeys_every_gate_the_entry_obeys():
    """The regression this file exists for. When the SMA gates were added,
    the control still screened on the CPR gates alone and drew its random
    entries from a pool the real setup could never have entered."""
    data = _data(_bars(), weekly=LOW_CPR, monthly=LOW_CPR)
    params = DowParams()
    for i in eligible_bars(data, params):
        assert gates_pass(i, data, params), f"bar {i} would fail the entry"


def test_a_gate_that_blocks_the_entry_also_empties_the_pool():
    data = _data(_bars(), weekly=LOW_CPR, monthly=LOW_CPR,
                 daily_smas=BLOCKING)
    assert eligible_bars(data, DowParams()) == []
    assert eligible_bars(data, DowParams(require_daily_smas=False)) != []


def test_loosening_a_gate_can_only_widen_the_pool():
    data = _data(_bars(), weekly=LOW_CPR, monthly=LOW_CPR,
                 hourly_smas=PASSING_SMAS, daily_smas=PASSING_SMAS)
    strict = set(eligible_bars(data, DowParams()))
    loose = set(eligible_bars(data, DowParams(require_daily_smas=False,
                                              require_hourly_smas=False)))
    assert strict <= loose


def test_random_rules_fire_only_on_drawn_bars_and_are_reproducible():
    data = _data(_bars(10), weekly=LOW_CPR, monthly=LOW_CPR)
    params = DowParams()
    rules = random_rules(data, params, count=2, seed=7)
    fired = [i for i in range(len(data.hourly))
             if rules.signal(i, data, params) is not None]
    assert len(fired) == 2
    again = random_rules(data, params, count=2, seed=7)
    assert [i for i in range(len(data.hourly))
            if again.signal(i, data, params) is not None] == fired
    # A different seed is a different draw, not a different rule.
    other = random_rules(data, params, count=2, seed=8)
    assert len([i for i in range(len(data.hourly))
                if other.signal(i, data, params) is not None]) == 2


def test_a_random_entry_carries_the_same_stop_reference_as_the_real_one():
    """Same armed swing low. If the control's stop geometry differed, the
    comparison would measure the stop, not the trigger."""
    data = _data(_bars(), weekly=LOW_CPR, monthly=LOW_CPR)
    params = DowParams()
    real = entry_signal(0, data, params)
    rules = random_rules(data, params, count=5, seed=1)
    drawn = [rules.signal(i, data, params) for i in range(len(data.hourly))]
    drawn = [d for d in drawn if d is not None]
    assert drawn
    assert all(d.swing_low == real.swing_low for d in drawn)


def test_asking_for_more_draws_than_the_pool_holds_is_capped():
    data = _data(_bars(4), weekly=LOW_CPR, monthly=LOW_CPR)
    params = DowParams()
    pool = eligible_bars(data, params)
    rules = random_rules(data, params, count=999, seed=0)
    fired = [i for i in range(len(data.hourly))
             if rules.signal(i, data, params) is not None]
    assert len(fired) == len(pool)


def test_an_unarmed_session_is_not_eligible():
    bars = [hourly(1, 10, 101.0), hourly(2, 10, 101.0)]
    data = _data(bars, weekly=LOW_CPR, monthly=LOW_CPR,
                 armed_on={session(1)})
    assert all(data.hourly[i].session == session(1)
               for i in eligible_bars(data, DowParams()))
