"""Central Pivot Range.

Two of these tests pin algebraic identities rather than behaviour, because
both are load-bearing and neither is obvious from the formulas:

  width          == 2 * |close - midpoint| / 3
  close_above    <=> close > (high + low) / 2

The first means CPR width measures where the close finished in the range, not
how quiet the day was. The second means "closed above the CPR" is exactly
"closed above mid-range". A refactor that broke either would still look
plausible, so they are asserted directly.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from llreclaim.bars import IST, Bar
from llreclaim.indicators.cpr import cpr_for_next_session, width_percentile

START = datetime(2026, 1, 5, tzinfo=IST)


def bar(h, low, c, o=None, i=0):
    return Bar(ts=START + timedelta(days=i), open=o if o is not None else c,
               high=h, low=low, close=c, volume=1000.0)


def test_textbook_values():
    """H=110 L=100 C=109 -> P=106.33, BC=105, TC=107.67."""
    c = cpr_for_next_session(bar(110, 100, 109))
    assert c.pivot == pytest.approx((110 + 100 + 109) / 3)
    assert c.bc == pytest.approx(105.0)
    assert c.tc == pytest.approx(2 * ((110 + 100 + 109) / 3) - 105.0)
    assert c.tc > c.bc


def test_tc_and_bc_are_labelled_by_value_not_formula():
    """A weak close makes the raw TC formula land BELOW BC."""
    c = cpr_for_next_session(bar(110, 100, 101))
    assert c.tc > c.bc                      # still correctly ordered
    assert c.bc == pytest.approx(102.3333, abs=1e-3)
    assert c.tc == pytest.approx(105.0)


@pytest.mark.parametrize("h,low,c", [
    (110, 100, 109), (110, 100, 101), (110, 100, 105),
    (250, 240, 244.5), (1000, 900, 975),
])
def test_width_equals_two_thirds_of_distance_from_midpoint(h, low, c):
    """width == 2 * |C - mid| / 3. The identity the module is built on."""
    got = cpr_for_next_session(bar(h, low, c)).width
    mid = (h + low) / 2
    assert got == pytest.approx(2 * abs(c - mid) / 3)


@pytest.mark.parametrize("h,low,c", [
    (110, 100, 109), (110, 100, 105.1), (110, 100, 105),
    (110, 100, 104.9), (110, 100, 101),
])
def test_close_above_cpr_is_exactly_close_above_midpoint(h, low, c):
    """The second identity: the CPR adds nothing to 'closed above mid-range'."""
    cpr = cpr_for_next_session(bar(h, low, c))
    assert cpr.close_above == (c > (h + low) / 2)


def test_close_at_the_midpoint_collapses_the_range():
    """C == mid gives a zero-width CPR, and the close is neither side of it."""
    c = cpr_for_next_session(bar(110, 100, 105))
    assert c.width == pytest.approx(0.0)
    assert c.tc == pytest.approx(c.bc)
    assert not c.close_above
    assert not c.close_below
    assert c.close_inside


def test_width_pct_is_scale_free():
    """The same geometry on a cheap and an expensive stock gives one number."""
    cheap = cpr_for_next_session(bar(110, 100, 109))
    rich = cpr_for_next_session(bar(1100, 1000, 1090))
    assert cheap.width_pct == pytest.approx(rich.width_pct)


def test_width_cannot_exceed_a_third_of_the_range():
    """Because |C - mid| <= range/2. This is why narrow CPR tracks a small day."""
    for h, low, c in [(110, 100, 110), (110, 100, 100), (110, 100, 103)]:
        cpr = cpr_for_next_session(bar(h, low, c))
        assert cpr.width <= (h - low) / 3 + 1e-9


def test_floor_pivots():
    h, low, c = 110.0, 100.0, 109.0
    p = (h + low + c) / 3
    x = cpr_for_next_session(bar(h, low, c))
    assert x.r1 == pytest.approx(2 * p - low)
    assert x.s1 == pytest.approx(2 * p - h)
    assert x.r2 == pytest.approx(p + (h - low))
    assert x.s2 == pytest.approx(p - (h - low))
    assert x.r3 == pytest.approx(h + 2 * (p - low))
    assert x.s3 == pytest.approx(low - 2 * (h - p))


def test_pivots_are_ordered():
    x = cpr_for_next_session(bar(110, 100, 105))
    assert x.s3 < x.s2 < x.s1 < x.pivot < x.r1 < x.r2 < x.r3


def test_close_below_for_the_short_side():
    c = cpr_for_next_session(bar(110, 100, 101))
    assert c.close_below
    assert not c.close_above


def test_zero_range_bar_does_not_divide_by_zero():
    c = cpr_for_next_session(bar(100, 100, 100))
    assert c.width == pytest.approx(0.0)
    assert c.width_pct == pytest.approx(0.0)


# --------------------------------------------------------------------------- #
# relative narrowness


def test_width_percentile_ranks_against_recent_history():
    """20 wide days then one flat day ranks at the bottom."""
    bars = [bar(110, 100, 109, i=i) for i in range(20)]
    bars.append(bar(110, 100, 105, i=20))       # zero-width CPR
    assert width_percentile(bars, 20) == pytest.approx(0.0)


def test_width_percentile_at_the_top():
    bars = [bar(110, 100, 105, i=i) for i in range(20)]   # all zero-width
    bars.append(bar(110, 100, 110, i=20))                 # widest possible
    assert width_percentile(bars, 20) == pytest.approx(100.0)


def test_width_percentile_excludes_the_bar_being_ranked():
    """Otherwise a bar would partly set its own benchmark."""
    bars = [bar(110, 100, 109, i=i) for i in range(21)]
    # Every width is identical, so none of the previous 20 is strictly less.
    assert width_percentile(bars, 20) == pytest.approx(0.0)


def test_width_percentile_needs_enough_history():
    bars = [bar(110, 100, 109, i=i) for i in range(5)]
    assert width_percentile(bars, 20) is None
