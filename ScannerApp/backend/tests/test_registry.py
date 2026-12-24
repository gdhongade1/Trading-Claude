"""Scanner evaluation: the conditions, the barrier, and what a missing level does."""

from __future__ import annotations

from dataclasses import replace
from unittest import mock

import pytest
from conftest import FRIDAY, FakeBar, at, bar

from app import llcrc as llcrc_mod
from app import registry
from app.levels import SymbolView
from app.registry import (
    SCANNERS,
    BY_ID,
    Mode,
    Scanner,
    Side,
    evaluate,
    for_timeframe,
    sma_periods_for,
    swing_strength_for,
)
from app.session import DAILY, HOURLY, MONTHLY, WEEKLY, BarChoice

from cprscan.indicator import cpr_from


# Every scanner in this file is read with its freshness gate OFF.
#
# These tests are about which conditions bind and which level ends up named the
# barrier. Freshness is a different question - *when* the crossing happened -
# and it needs a previous session to answer, which a view built by hand here
# does not have; the gate reads that absence as a refusal, correctly. Dating is
# the subject of test_freshness.py, whose
# `test_every_scanner_is_either_dated_or_deliberately_not` asserts over the real
# SCANNERS that the gate is switched on where it belongs - this shadow rebinds
# only the name used by this module, not the registry. Shadowing the lookup
# rather than editing seventy call sites keeps that split in one place.
BY_ID = {sid: replace(s, fresh_sessions=-1) for sid, s in BY_ID.items()}


def _cpr(high: float, low: float, close: float):
    return cpr_from(bar(FRIDAY, 9, 15, close=close, high=high, low=low))


# A CPR comfortably BELOW a 100 close and below the moving averages used here,
# so that in the default view the binding level is an SMA rather than a CPR.
# TC/BC are labelled by value in cprscan, so TC is the top edge: (88+84)/2 = 86.
LOW_CPR = _cpr(88.0, 84.0, 85.0)
# One whose BC sits well above 100.
HIGH_CPR = _cpr(140.0, 120.0, 138.0)


# --- capabilities the boards no longer use ---------------------------------- #
#
# Three of the engine's readings are now exercised against scanners BUILT HERE
# rather than looked up by id, because every board that carried them was
# stripped on request:
#
#   short_of_cprs        the "still short of the monthly CPR" panels
#   llcrc.ARMED          the "retested, awaiting the close" panels
#   Mode.ABOUT_TO_CLOSE  the "about to close" panels
#
# The capabilities stay and stay tested. Each is one tuple away from being back
# on a board, and `short_of_cprs` in particular encodes a distinction that cost
# a measured bug to get right: "has not cleared the top edge" is not "is below
# the bottom edge". What a board actually carries is a separate question, owned
# by the `..._in_the_requested_list_is_present` tests - which is exactly why
# these two were tangled before, and are not now.
UNDERMONTH = Scanner(
    id="x_bull_undermonth", timeframe=HOURLY, side=Side.LONG,
    label="above daily and weekly CPR and the stack, short of the monthly",
    above_cprs=(DAILY, WEEKLY), short_of_cprs=(MONTHLY,),
    above_smas=(20, 50, 200))
OVERMONTH = Scanner(
    id="x_bear_overmonth", timeframe=HOURLY, side=Side.SHORT,
    label="below daily and weekly CPR and the stack, short of the monthly",
    below_cprs=(DAILY, WEEKLY), short_of_cprs=(MONTHLY,),
    below_smas=(20, 50, 200))


def test_the_fixtures_are_where_the_tests_assume():
    """Pinned, because a CPR's TC is not the number you first expect: it is
    max(TC, BC) after labelling, and getting it wrong silently moves the
    barrier these tests are about."""
    assert LOW_CPR.tc == 86.0 and LOW_CPR.tc < 90.0
    assert HIGH_CPR.bc > 100.0


def _view(close=100.0, cprs=None, smas=None, forming=False) -> SymbolView:
    return SymbolView(
        symbol="TEST", bar=bar(FRIDAY, 11, 15, close=close),
        choice=BarChoice(bar_ts=at(FRIDAY, 11, 15), complete=not forming),
        cprs=cprs if cprs is not None else {i: LOW_CPR
                                            for i in (DAILY, WEEKLY, MONTHLY)},
        smas=smas if smas is not None else {20: 90.0, 50: 85.0, 200: 80.0})


# --- the happy path --------------------------------------------------------- #

def test_full_stack_fires_when_everything_is_cleared():
    hit = evaluate(BY_ID["h_bull_full"], _view())
    assert hit is not None
    assert hit.symbol == "TEST"


def test_the_barrier_is_the_hardest_level_to_have_cleared():
    """Several conditions, one binds. Here the 20 SMA at 90 is the highest
    level the close had to exceed, so it is the barrier."""
    hit = evaluate(BY_ID["h_bull_full"], _view(smas={20: 90.0, 50: 85.0,
                                                    200: 80.0}))
    assert hit.barrier == 90.0
    assert hit.barrier_name == "SMA20"
    assert hit.distance_pct == pytest.approx((100 - 90) / 100 * 100)


def test_a_cpr_can_be_the_barrier():
    tight = _cpr(99.5, 98.0, 99.0)          # TC just under the close
    hit = evaluate(BY_ID["h_bull_full"],
                   _view(cprs={DAILY: tight, WEEKLY: LOW_CPR,
                               MONTHLY: LOW_CPR},
                         smas={20: 80.0, 50: 75.0, 200: 70.0}))
    assert hit.barrier_name == "daily TC"
    assert hit.distance_pct < 2.0, "a close only just above its CPR"


# --- failures --------------------------------------------------------------- #

@pytest.mark.parametrize("smas", [
    {20: 105.0, 50: 85.0, 200: 80.0},     # under the 20
    {20: 90.0, 50: 105.0, 200: 80.0},     # under the 50
    {20: 90.0, 50: 85.0, 200: 105.0},     # under the 200
])
def test_one_unmet_average_is_enough_to_refuse(smas):
    assert evaluate(BY_ID["h_bull_full"], _view(smas=smas)) is None


def test_one_unmet_cpr_is_enough_to_refuse():
    cprs = {DAILY: LOW_CPR, WEEKLY: HIGH_CPR, MONTHLY: LOW_CPR}
    assert evaluate(BY_ID["h_bull_full"], _view(cprs=cprs)) is None


def test_touching_a_level_is_not_clearing_it():
    """Strictly above. Equal is not beyond."""
    assert evaluate(BY_ID["h_bull_full"],
                    _view(close=90.0, smas={20: 90.0, 50: 85.0,
                                            200: 80.0})) is None


# --- a missing level refuses, it does not pass ------------------------------ #

def test_a_missing_cpr_refuses():
    """A monthly period still forming yields no monthly CPR. The scanner must
    not fire on the conditions it CAN check."""
    cprs = {DAILY: LOW_CPR, WEEKLY: LOW_CPR}         # no monthly
    assert evaluate(BY_ID["h_bull_full"], _view(cprs=cprs)) is None


def test_a_missing_sma_refuses():
    """150 bars of history cannot clear a 200 SMA."""
    assert evaluate(BY_ID["h_bull_full"],
                    _view(smas={20: 90.0, 50: 85.0})) is None


def test_a_scanner_with_no_evaluable_condition_does_not_fire():
    empty = Scanner(id="x", timeframe=HOURLY, side=Side.LONG, label="nothing")
    assert evaluate(empty, _view()) is None


# --- the band scanner, which needs both sides ------------------------------- #

def test_below200_needs_to_be_above_two_and_below_one():
    s = BY_ID["h_bull_below200"]
    assert evaluate(s, _view(smas={20: 90.0, 50: 85.0, 200: 110.0})) is not None
    # above the 200 as well -> this is the FULL case, not the band
    assert evaluate(s, _view(smas={20: 90.0, 50: 85.0, 200: 80.0})) is None
    # below the 50 -> not in the band either
    assert evaluate(s, _view(smas={20: 90.0, 50: 105.0, 200: 110.0})) is None


def test_the_band_barrier_is_reported_from_the_upside_conditions():
    hit = evaluate(BY_ID["h_bull_below200"],
                   _view(smas={20: 90.0, 50: 95.0, 200: 110.0}))
    assert hit.barrier == 95.0 and hit.barrier_name == "SMA50"


# --- the bearish mirror ------------------------------------------------------ #

def test_bearish_full_stack_mirrors_the_bullish_one():
    cprs = {i: HIGH_CPR for i in (DAILY, WEEKLY, MONTHLY)}
    smas = {20: 110.0, 50: 115.0, 200: 120.0}
    hit = evaluate(BY_ID["h_bear_full"], _view(cprs=cprs, smas=smas))
    assert hit is not None
    # The binding level is the LOWEST that had to be undercut.
    assert hit.barrier == 110.0 and hit.barrier_name == "SMA20"
    assert hit.distance_pct == pytest.approx(10.0)


def test_bearish_refuses_when_price_is_above_one_average():
    cprs = {i: HIGH_CPR for i in (DAILY, WEEKLY, MONTHLY)}
    assert evaluate(BY_ID["h_bear_full"],
                    _view(cprs=cprs,
                          smas={20: 95.0, 50: 115.0, 200: 120.0})) is None


def test_distance_is_signed_from_the_trades_point_of_view():
    """Positive means 'the condition is met by this margin', on both sides."""
    long_hit = evaluate(BY_ID["h_bull_full"], _view())
    short_hit = evaluate(BY_ID["h_bear_full"],
                         _view(cprs={i: HIGH_CPR for i in (DAILY, WEEKLY, MONTHLY)},
                               smas={20: 110.0, 50: 115.0, 200: 120.0}))
    assert long_hit.distance_pct > 0 and short_hit.distance_pct > 0


# --- the registry itself ----------------------------------------------------- #

def test_scanner_ids_are_unique():
    ids = [s.id for s in SCANNERS]
    assert len(ids) == len(set(ids))


def test_sma_periods_are_collected_once_for_the_whole_timeframe():
    """So runner.py walks the bars once rather than per scanner."""
    assert sma_periods_for(HOURLY) == (20, 50, 200)


def test_every_scanner_has_a_label_and_a_group():
    for s in SCANNERS:
        assert s.label and s.group, s.id


def test_for_timeframe_filters():
    for timeframe in (HOURLY, DAILY, WEEKLY):
        board = for_timeframe(timeframe)
        assert board, timeframe
        assert all(s.timeframe == timeframe for s in board)
    assert for_timeframe("1mo") == (), "no monthly board; 1mo is a level only"


# =========================================================================== #
# The structural scanners: narrow CPR and squeeze.
#
# These ask about the LEVELS rather than about where price sits relative to
# them, which is why they are direction-free and why they report a measurement
# instead of a barrier.
# =========================================================================== #

# (88+84)/2 = 86 BC, 2*(85.67) - 86 = 85.33 TC... width is tiny by construction
# for a close near the middle of its range. These fixtures pin the two ends.
WIDE_CPR = _cpr(110.0, 90.0, 109.0)      # close near the HIGH -> wide CPR
TIGHT_CPR = _cpr(101.0, 99.0, 100.0)     # close at the MIDDLE -> narrow CPR


def test_the_width_fixtures_are_where_the_tests_assume():
    """`TC - BC = 2|C - mid|/3`, which is not the formula anyone guesses, so
    the two ends are pinned rather than assumed."""
    assert TIGHT_CPR.width_pct < 0.15, TIGHT_CPR.width_pct
    assert WIDE_CPR.width_pct > 1.0, WIDE_CPR.width_pct


# Two conditions now, so the fixture carries a range rank too. 0.0 is "the
# narrowest of its last twenty periods", which passes any threshold - the width
# tests below are about the width, and the rank gets its own tests.
def _narrow_view(cpr, close=100.0, rank=0.0) -> SymbolView:
    view = _view(close=close, cprs={DAILY: cpr, WEEKLY: cpr, MONTHLY: cpr})
    return replace(view, range_ranks={DAILY: rank, WEEKLY: rank,
                                      MONTHLY: rank})


def test_a_narrow_cpr_fires_and_reports_its_width():
    hit = evaluate(BY_ID["h_narrow_weekly_cpr"], _narrow_view(TIGHT_CPR))
    assert hit is not None
    assert hit.metric_name == "width", "not a 'clear by' distance"
    assert hit.distance_pct == pytest.approx(TIGHT_CPR.width_pct)
    assert hit.barrier == TIGHT_CPR.tc


def test_a_wide_cpr_does_not_fire():
    assert evaluate(BY_ID["h_narrow_weekly_cpr"], _narrow_view(WIDE_CPR)) is None


def test_narrow_cpr_ignores_where_price_is():
    """A narrow range is narrow whether price is above it, below it or in it.
    This is why the scanner is direction-free."""
    for close in (50.0, 100.0, 500.0):
        assert evaluate(BY_ID["h_narrow_weekly_cpr"],
                        _narrow_view(TIGHT_CPR, close=close)) is not None


def test_a_missing_cpr_refuses_rather_than_counting_as_narrow():
    """A monthly period still forming has no CPR, and 'no range' is not 'a
    narrow range'."""
    view = _view(cprs={DAILY: TIGHT_CPR, WEEKLY: TIGHT_CPR})   # no monthly
    assert evaluate(BY_ID["d_narrow_monthly_cpr"], view) is None


def test_each_narrow_scanner_reads_its_own_interval():
    view = replace(
        _view(cprs={DAILY: WIDE_CPR, WEEKLY: TIGHT_CPR, MONTHLY: WIDE_CPR}),
        range_ranks={DAILY: 0.0, WEEKLY: 0.0, MONTHLY: 0.0})
    assert evaluate(BY_ID["h_narrow_weekly_cpr"], view) is not None
    assert evaluate(BY_ID["d_narrow_monthly_cpr"], view) is None


# --- the range condition, which is what makes "narrow CPR" true ------------- #
#
# A CPR's width is (2/3)|close - range midpoint|, so it pinches to a point
# whenever the close finishes mid-range HOWEVER WIDE the period was. Found in
# production: every name on the panel had TC, BC and pivot near-identical while
# the periods behind them were ordinary - ANGELONE's week spanned 6.18% against
# a 6.43% median and its CPR came out 200x narrower than median. The narrow CPR
# panel was listing midpoint-closes.

def test_a_tight_cpr_on_a_wide_period_does_not_fire():
    """The defect, in one test. The CPR is as narrow as the fixture can make
    it; the period it came from was wider than four fifths of the last twenty,
    so it is not coiled and must not be listed."""
    assert evaluate(BY_ID["h_narrow_weekly_cpr"],
                    _narrow_view(TIGHT_CPR, rank=0.9)) is None


def test_a_tight_cpr_on_a_tight_period_still_fires():
    """Both conditions, not either. The rank cut is the bottom quintile."""
    assert evaluate(BY_ID["h_narrow_weekly_cpr"],
                    _narrow_view(TIGHT_CPR, rank=0.15)) is not None


def test_the_rank_cut_is_inclusive_at_its_boundary():
    """A rank exactly ON the threshold is in the bottom quintile, not outside
    it. `>` rather than `>=`, matching every other threshold here."""
    at = registry.NARROW_RANGE_RANK
    assert evaluate(BY_ID["h_narrow_weekly_cpr"],
                    _narrow_view(TIGHT_CPR, rank=at)) is not None
    assert evaluate(BY_ID["h_narrow_weekly_cpr"],
                    _narrow_view(TIGHT_CPR, rank=at + 0.01)) is None


def test_a_tight_period_with_a_wide_cpr_does_not_fire_either():
    """The converse: a genuinely quiet period whose close finished at one
    extreme. Quiet, but it did not close near its middle, so the CPR is wide and
    this is not the shape the scanner names."""
    assert evaluate(BY_ID["h_narrow_weekly_cpr"],
                    _narrow_view(WIDE_CPR, rank=0.0)) is None


def test_a_missing_rank_refuses_rather_than_counting_as_narrow():
    """Under twenty completed periods means there is nothing to be narrow
    relative to. Same rule a missing average gets - unknowable is a refusal."""
    view = _narrow_view(TIGHT_CPR)
    assert evaluate(BY_ID["h_narrow_weekly_cpr"],
                    replace(view, range_ranks={})) is None


def test_only_the_interval_a_scanner_names_is_ranked():
    """Ranking walks twenty periods per symbol, so a board pays only for the
    interval it asks about - weekly on the hourly board, monthly on the daily,
    and nothing at all on the weekly board, which has no narrow-CPR scanner.
    Measured: ranking all three everywhere cost the weekly board 1.4s for a
    number nobody read."""
    assert registry.ranked_intervals(HOURLY) == (WEEKLY,)
    assert registry.ranked_intervals(DAILY) == (MONTHLY,)
    assert registry.ranked_intervals(WEEKLY) == ()
    assert registry.ranked_intervals("forex") == ()


def test_the_ranked_intervals_are_exactly_what_the_scanners_name():
    """Derived from the registry, not listed beside it. A narrow-CPR scanner
    added on a new interval must start being ranked without anyone remembering
    to widen a tuple."""
    for tf in (HOURLY, DAILY, WEEKLY, "forex"):
        named = {s.narrow_cpr for s in for_timeframe(tf) if s.narrow_cpr}
        assert set(registry.ranked_intervals(tf)) == named, tf


def test_both_narrow_scanners_carry_a_range_cut():
    """Asserted over the registry rather than per id: a narrow-CPR scanner
    added later with the default 1.0 would silently restore the old behaviour,
    and 1.0 admits every range."""
    narrow = [s for s in SCANNERS if s.narrow_cpr]
    assert narrow, "the registry has narrow-CPR scanners to check"
    for s in narrow:
        assert 0.0 < s.max_range_rank < 1.0, s.id


# --- the squeeze ------------------------------------------------------------ #

def _squeeze_view(close=100.0, smas=None, cpr=None) -> SymbolView:
    cpr = cpr or _cpr(101.0, 99.0, 100.0)
    return _view(close=close, cprs={DAILY: cpr, WEEKLY: cpr, MONTHLY: cpr},
                 smas=smas if smas is not None else {20: 99.5, 50: 100.5,
                                                      200: 100.0})


def test_a_squeeze_fires_when_every_level_is_converged_and_price_is_inside():
    hit = evaluate(BY_ID["h_squeeze"], _squeeze_view())
    assert hit is not None
    assert hit.metric_name == "spread"
    assert hit.distance_pct < 4.0
    assert "cluster" in hit.barrier_name


def test_a_spread_wider_than_the_threshold_does_not_fire():
    assert evaluate(BY_ID["h_squeeze"],
                    _squeeze_view(smas={20: 99.5, 50: 100.5,
                                        200: 130.0})) is None


def test_price_outside_the_band_is_a_breakout_not_a_coil():
    """A cluster price has already left is a move that happened, not one
    waiting to. swing.py makes the same distinction."""
    assert evaluate(BY_ID["h_squeeze"], _squeeze_view(close=120.0)) is None
    assert evaluate(BY_ID["h_squeeze"], _squeeze_view(close=80.0)) is None


def test_the_squeeze_measures_the_cpr_edges_as_well_as_the_averages():
    """Five levels, as swing.py counts them. Three SMAs alone would be tighter
    and the threshold is set for five."""
    s = BY_ID["h_squeeze"]
    assert s.squeeze_cpr == WEEKLY
    assert s.squeeze_smas == (20, 50, 200)


def test_a_missing_sma_refuses_the_squeeze():
    assert evaluate(BY_ID["h_squeeze"],
                    _squeeze_view(smas={20: 99.5, 50: 100.5})) is None


def test_the_band_edges_come_back_with_the_hit():
    hit = evaluate(BY_ID["h_squeeze"],
                   _squeeze_view(smas={20: 99.0, 50: 100.0, 200: 101.0}))
    assert "99.00" in hit.barrier_name and "101.00" in hit.barrier_name


# --- direction-free means listed once ----------------------------------------- #

def test_the_structural_scanners_are_direction_free():
    for sid in ("h_narrow_weekly_cpr", "h_squeeze", "d_narrow_monthly_cpr",
                "d_squeeze"):
        s = BY_ID[sid]
        assert s.side is Side.NEUTRAL, sid
        assert s.is_structural, sid


def test_no_structural_scanner_is_mirrored_per_side():
    """The requested list has 'tight picture' under BOTH bullish and bearish.
    Listing it twice would report the same names twice and make the counts
    lie."""
    structural = [s for s in SCANNERS if s.is_structural]
    by_shape = {}
    for s in structural:
        shape = (s.timeframe, s.narrow_cpr, s.squeeze_cpr, s.max_width_pct,
                 s.max_cluster_pct)
        assert shape not in by_shape, f"{s.id} duplicates {by_shape.get(shape)}"
        by_shape[shape] = s.id


def test_a_scanner_with_no_conditions_at_all_is_not_structural():
    """It has nothing structural to measure, so it must fall through to the
    directional path and be refused there rather than reporting a hit with no
    number in it."""
    empty = Scanner(id="x", timeframe=HOURLY, side=Side.LONG, label="nothing")
    assert not empty.is_structural
    assert evaluate(empty, _view()) is None


# =========================================================================== #
# The rest of the hourly board
# =========================================================================== #

def test_the_bearish_band_mirrors_the_bullish_one():
    s = BY_ID["h_bear_above200"]
    assert evaluate(s, _view(smas={20: 110.0, 50: 115.0, 200: 90.0})) is not None
    # below the 200 as well -> that is the FULL case, not the band
    assert evaluate(s, _view(smas={20: 110.0, 50: 115.0, 200: 120.0})) is None
    # above the 20 -> not in the band
    assert evaluate(s, _view(smas={20: 95.0, 50: 115.0, 200: 90.0})) is None


def test_undermonth_needs_the_monthly_still_ahead():
    s = UNDERMONTH
    # daily and weekly cleared, monthly above -> fires
    assert evaluate(s, _view(cprs={DAILY: LOW_CPR, WEEKLY: LOW_CPR,
                                   MONTHLY: HIGH_CPR})) is not None
    # monthly cleared too -> this is the FULL case, not undermonth
    assert evaluate(s, _view(cprs={DAILY: LOW_CPR, WEEKLY: LOW_CPR,
                                   MONTHLY: LOW_CPR})) is None


def test_undermonth_still_requires_the_averages():
    assert evaluate(UNDERMONTH,
                    _view(cprs={DAILY: LOW_CPR, WEEKLY: LOW_CPR,
                                MONTHLY: HIGH_CPR},
                          smas={20: 105.0, 50: 85.0, 200: 80.0})) is None


def test_the_bearish_overmonth_mirrors_it():
    s = OVERMONTH
    smas = {20: 110.0, 50: 115.0, 200: 120.0}
    assert evaluate(s, _view(cprs={DAILY: HIGH_CPR, WEEKLY: HIGH_CPR,
                                   MONTHLY: LOW_CPR}, smas=smas)) is not None
    assert evaluate(s, _view(cprs={DAILY: HIGH_CPR, WEEKLY: HIGH_CPR,
                                   MONTHLY: HIGH_CPR}, smas=smas)) is None


def test_exactly_two_scanners_read_a_forming_bar():
    """The hourly full-stack preview pair, and nothing else.

    These exist to give the 10:10 / 11:10 / ... tick a job. Hourly candles
    close at :15, so five minutes earlier every CLOSED scanner is still
    reporting a bar 55 minutes old; without a forming-bar pair the early
    firing buys nothing at all.

    Pinned at TWO because the cost is a per-mode view in
    `runner._scan_symbol` and a longer board - a twin for every hourly
    scanner would roughly double a board that was just deliberately cut
    back. If a third is ever wanted, that is a decision, so make it here.
    """
    forming = {s.id for s in SCANNERS if s.mode.forming}
    assert forming == {"h_bull_full_atc", "h_bear_full_atc"}
    assert all(s.timeframe == HOURLY for s in SCANNERS if s.mode.forming)


def test_each_preview_matches_its_closed_twin_condition_for_condition():
    """A preview that tested something different from the scanner it previews
    would be worse than no preview: you would be told to get ready for a
    breakout that was never going to be reported."""
    for atc_id, closed_id in (("h_bull_full_atc", "h_bull_full"),
                              ("h_bear_full_atc", "h_bear_full")):
        atc, closed = BY_ID[atc_id], BY_ID[closed_id]
        assert atc.mode is Mode.ABOUT_TO_CLOSE
        assert closed.mode is Mode.CLOSED
        for field in ("timeframe", "side", "above_cprs", "below_cprs",
                      "short_of_cprs", "above_smas", "below_smas",
                      "narrow_cpr", "squeeze_cpr", "swing_breakout",
                      "llcrc", "fresh_sessions"):
            assert getattr(atc, field) == getattr(closed, field), \
                f"{atc_id} and {closed_id} differ on {field}"


def test_every_hourly_scanner_in_the_requested_list_is_present():
    """Read against the original list, so a missing line is visible."""
    expected = {
        "h_bull_full", "h_bear_full",               # above/below D+W+M + SMAs
        "h_bull_full_atc", "h_bear_full_atc",       # the same two, previewed
        "h_bull_below200", "h_bear_above200",       # the band, upper rung
        "h_bull_above20_weekly",                    # the band, lower rung,
        "h_bear_below20_weekly",                    # gated on the weekly CPR
        "h_narrow_weekly_cpr",                      # narrow MONTHLY is on the
        "h_squeeze",                                # daily board - see below
        "h_bull_dowbreak", "h_bear_dowbreak",       # Dow reversal, daily pivots
        "h_bull_swingbreak",                        # long only - see below
        "h_bull_llcrc",                             # the completed reclaim only
    }
    assert {s.id for s in for_timeframe(HOURLY)} == expected


def test_the_sides_balance_except_where_they_are_meant_not_to():
    hourly = for_timeframe(HOURLY)
    longs = sum(1 for s in hourly if s.side is Side.LONG)
    shorts = sum(1 for s in hourly if s.side is Side.SHORT)
    neutral = sum(1 for s in hourly if s.side is Side.NEUTRAL)
    unmirrored = [s for s in hourly if s.swing_breakout or s.llcrc]
    assert longs == shorts + len(unmirrored), (
        "every directional scanner is mirrored EXCEPT the swing-high breakout "
        "and the LL CRC list, both asked for long-only. LL CRC has a "
        "higher-high mirror in LLReclaim's engine, but nobody asked for it and "
        "the measured result is for the long side")
    assert len(unmirrored) == 2
    assert all(s.side is Side.LONG for s in unmirrored)
    assert neutral == 2, "narrow weekly CPR and squeeze - once each"


# --- "short of" is not "below", and the difference is the whole bug ---------- #

# A monthly CPR whose range STRADDLES a 100 close: BC below it, TC above it.
# Price is inside the range — it has not cleared the top edge, but it is not
# below the bottom one either.
STRADDLE_CPR = _cpr(103.0, 95.0, 103.0)      # BC 99.00, TC 101.67


def test_the_straddle_fixture_brackets_the_close():
    assert STRADDLE_CPR.bc < 100.0 < STRADDLE_CPR.tc, \
        (STRADDLE_CPR.bc, STRADDLE_CPR.tc)


def test_price_inside_the_monthly_range_is_short_of_it():
    """The discriminating case. `below_cprs` would refuse this — price is not
    below the bottom edge. Measured at 13:15 on 18-Dec it matched 0 long names
    against the correct reading's 5.
    """
    hit = evaluate(UNDERMONTH,
                   _view(cprs={DAILY: LOW_CPR, WEEKLY: LOW_CPR,
                               MONTHLY: STRADDLE_CPR}))
    assert hit is not None


def test_a_close_exactly_on_the_monthly_tc_has_not_cleared_it():
    """`swing.py` writes this as `not side.beyond(close, tc)`, so equality
    counts as short of it. The strict tests go the other way — touching a level
    is not clearing it — which is why both forms exist."""
    on_tc = STRADDLE_CPR
    hit = evaluate(UNDERMONTH,
                   _view(close=on_tc.tc,
                         cprs={DAILY: LOW_CPR, WEEKLY: LOW_CPR,
                               MONTHLY: on_tc},
                         smas={20: 90.0, 50: 85.0, 200: 80.0}))
    assert hit is not None, "equal is not beyond"


def test_clearing_the_monthly_tc_leaves_the_undermonth_list():
    """By a hair, so the boundary is the thing being tested."""
    cpr = STRADDLE_CPR
    assert evaluate(UNDERMONTH,
                    _view(close=cpr.tc + 0.01,
                          cprs={DAILY: LOW_CPR, WEEKLY: LOW_CPR,
                                MONTHLY: cpr},
                          smas={20: 90.0, 50: 85.0, 200: 80.0})) is None


def test_the_bearish_side_is_short_of_the_bottom_edge():
    """Mirrored: a short has not cleared the monthly until it is below BC."""
    smas = {20: 110.0, 50: 115.0, 200: 120.0}
    cprs = {DAILY: HIGH_CPR, WEEKLY: HIGH_CPR, MONTHLY: STRADDLE_CPR}
    assert evaluate(OVERMONTH,
                    _view(cprs=cprs, smas=smas)) is not None
    # once below the monthly BC it is no longer "short of" it
    gone = STRADDLE_CPR
    assert evaluate(OVERMONTH,
                    _view(close=gone.bc - 0.01,
                          cprs={DAILY: HIGH_CPR, WEEKLY: HIGH_CPR,
                                MONTHLY: gone},
                          smas={20: 110.0, 50: 115.0, 200: 120.0})) is None


def test_a_still_ahead_level_is_never_named_the_barrier():
    """The barrier is what price CLEARED. Naming a level it has not reached
    would report an unpassed level as passed."""
    hit = evaluate(UNDERMONTH,
                   _view(cprs={DAILY: LOW_CPR, WEEKLY: LOW_CPR,
                               MONTHLY: STRADDLE_CPR}))
    assert "monthly" not in hit.barrier_name
    assert hit.barrier_name == "SMA20", "the highest level actually cleared"


def test_below_cprs_still_means_below_the_whole_range():
    """The bearish full stack keeps the original meaning — this change must not
    have widened it."""
    assert evaluate(BY_ID["h_bear_full"],
                    _view(cprs={i: STRADDLE_CPR for i in
                                (DAILY, WEEKLY, MONTHLY)},
                          smas={20: 110.0, 50: 115.0, 200: 120.0})) is None, \
        "price inside the range is not below the CPR"


# =========================================================================== #
# The daily board
# =========================================================================== #

def test_every_daily_scanner_in_the_requested_list_is_present():
    expected = {
        "d_bull_full", "d_bear_full",
        "d_bull_above20_monthly", "d_bear_below20_monthly",
        "d_narrow_monthly_cpr",
        "d_squeeze",
        "d_bull_dowbreak", "d_bear_dowbreak",
        "d_bull_swingbreak",
        "d_bull_llcrc",
    }
    assert {s.id for s in for_timeframe(DAILY)} == expected


def test_the_two_boards_differ_only_where_they_are_meant_to():
    """The boards used to be shape-for-shape identical. They are not any more,
    and the differences are the point rather than a gap in the list:

    - the hourly board keeps the 20/50-vs-200 rung; the daily board does not.
    - each board's lower rung is gated on the CPR one timeframe ABOVE its own,
      so hourly asks about the weekly CPR and daily about the monthly.

    Asserted as an exact set difference, so a shape that drifts apart for any
    OTHER reason still fails.
    """
    # CLOSED only. The hourly preview pair has, by design, exactly the
    # conditions of `h_bull_full` / `h_bear_full` and differs from them in
    # nothing but mode, so counting it would report a difference between the
    # boards that is not a difference in what they ASK. That the twins really
    # do match their originals is asserted by
    # `test_each_preview_matches_its_closed_twin_condition_for_condition`.
    def shapes(tf):
        return {(s.side, s.mode, s.above_cprs, s.below_cprs, s.short_of_cprs,
                 s.above_smas, s.below_smas)
                for s in for_timeframe(tf)
                if not s.is_structural and not s.mode.forming}

    hourly_only = shapes(HOURLY) - shapes(DAILY)
    daily_only = shapes(DAILY) - shapes(HOURLY)

    # The 20/50-vs-200 rung, both sides, hourly only.
    assert {(sh[0], sh[5], sh[6]) for sh in hourly_only} == {
        (Side.LONG, (20, 50), (200,)),
        (Side.SHORT, (200,), (20, 50)),
        (Side.LONG, (20,), (50, 200)),
        (Side.SHORT, (50, 200), (20,)),
    }
    # The lower rung differs only in WHICH CPR it names.
    assert {sh[2] or sh[3] for sh in hourly_only if sh[2] or sh[3]} == {(WEEKLY,)}
    assert {sh[2] or sh[3] for sh in daily_only if sh[2] or sh[3]} == {(MONTHLY,)}
    assert {(sh[0], sh[5], sh[6]) for sh in daily_only} == {
        (Side.LONG, (20,), (50, 200)),
        (Side.SHORT, (50, 200), (20,)),
    }


def test_the_daily_averages_are_measured_on_daily_bars():
    """200 hourly bars is about 28 sessions; 200 daily bars is a trading year.
    Same three numbers, different filters — so the labels have to say which."""
    for s in for_timeframe(DAILY):
        if s.above_smas or s.below_smas:
            assert "daily SMA" in s.label, s.id


def test_narrow_cpr_is_not_listed_twice_across_the_whole_app():
    """A CPR's width is a property of the period that produced it and has
    nothing to do with which bars you compare against it. Listing the same
    interval on two boards would return byte-identical lists under two names.
    """
    intervals = [s.narrow_cpr for s in SCANNERS if s.narrow_cpr]
    assert len(intervals) == len(set(intervals)), intervals


def test_the_two_boards_measure_different_squeezes():
    """Unlike narrow CPR, the squeeze DOES depend on the bar timeframe — its
    averages come from the timeframe's own bars and price must be inside the
    band. So these two are genuinely different lists, not copies."""
    h, d = BY_ID["h_squeeze"], BY_ID["d_squeeze"]
    assert h.timeframe != d.timeframe
    assert h.squeeze_cpr != d.squeeze_cpr


def test_the_daily_sides_balance():
    daily = for_timeframe(DAILY)
    longs = sum(1 for s in daily if s.side is Side.LONG)
    shorts = sum(1 for s in daily if s.side is Side.SHORT)
    # Unmirrored, both long only: the swing-high breakout and the LL CRC.
    unmirrored = [s for s in daily if s.swing_breakout or s.llcrc]
    assert len(unmirrored) == 2
    assert shorts == 3
    assert longs == shorts + len(unmirrored)
    assert longs == 5
    assert sum(1 for s in daily if s.side is Side.NEUTRAL) == 2


def test_the_daily_board_needs_the_same_three_averages():
    assert sma_periods_for(DAILY) == (20, 50, 200)


def test_a_daily_scanner_evaluates_the_same_way_as_its_hourly_twin():
    """The evaluation is timeframe-agnostic; only the bars differ. Fed the same
    view, the twins must agree — if they ever stop, a condition was changed on
    one board and not the other."""
    pairs = (("h_bull_full", "d_bull_full"),
             ("h_bear_full", "d_bear_full"),
             # Twins apart from WHICH CPR the rung names - hourly asks about
             # the weekly, daily about the monthly. The views below give both
             # intervals the same CPR, so the pair is comparable and the
             # difference that remains is the one the registry intends.
             ("h_bull_above20_weekly", "d_bull_above20_monthly"),
             ("h_bear_below20_weekly", "d_bear_below20_monthly"))
    views = (
        _view(cprs={i: LOW_CPR for i in (DAILY, WEEKLY, MONTHLY)}),
        _view(cprs={i: HIGH_CPR for i in (DAILY, WEEKLY, MONTHLY)},
              smas={20: 110.0, 50: 115.0, 200: 120.0}),
        _view(cprs={i: LOW_CPR for i in (DAILY, WEEKLY, MONTHLY)},
              smas={20: 90.0, 50: 115.0, 200: 120.0}),
    )
    for h_id, d_id in pairs:
        for view in views:
            a = evaluate(BY_ID[h_id], view)
            b = evaluate(BY_ID[d_id], view)
            assert (a is None) == (b is None), (h_id, d_id, view.bar.close)
            if a is not None:
                assert (a.barrier, a.barrier_name) == (b.barrier,
                                                       b.barrier_name)


def test_scanner_ids_are_unique_across_both_boards():
    ids = [s.id for s in SCANNERS]
    assert len(ids) == len(set(ids))


def test_every_scanner_id_is_prefixed_by_its_timeframe():
    """So a hit's scanner_id says which board it came from without a lookup."""
    from app.boards import FOREX_BOARD
    prefixes = {HOURLY: "h_", DAILY: "d_", WEEKLY: "w_", FOREX_BOARD: "fx_"}
    for s in SCANNERS:
        assert s.id.startswith(prefixes[s.timeframe]), s.id


# =========================================================================== #
# The weekly board: the split band.
#
# Hourly and daily ask one question about the averages — "above the 20 and 50,
# below the 200". Weekly asks two, and the pair is the only place in the app
# where one board carries two band scanners per side.
# =========================================================================== #

def test_each_board_carries_the_number_of_band_rungs_it_was_asked_for():
    """Not a styling detail: the request lists each rung separately, and
    collapsing two into one would merge two different stages of a recovery.

    Hourly and weekly carry two rungs per side, daily one. The counts differ
    because the request differed, which is why they are written out rather
    than derived from each other.
    """
    expected = {WEEKLY: 2, HOURLY: 2, DAILY: 1}
    for timeframe, want in expected.items():
        for side in (Side.LONG, Side.SHORT):
            rungs = [s.id for s in for_timeframe(timeframe)
                     if s.side is side and s.above_smas and s.below_smas]
            assert len(rungs) == want, (timeframe, side, rungs)


@pytest.mark.parametrize("pair", [
    ("w_bull_below50", "w_bull_below200"),
    # The hourly pair contradicts on the same average: one wants the 50 ahead,
    # the other wants it cleared. Added when the lower rung was, because a
    # second rung on a board is the only way to double-count a name.
    ("h_bull_above20_weekly", "h_bull_below200"),
])
def test_the_two_rungs_cannot_both_hold_for_one_name(pair):
    """`below 50` and `above 50` contradict, so the rungs partition rather than
    overlap. A name appearing in both lists would be double-counted."""
    for close in (82.0, 87.0, 95.0, 120.0):
        view = _view(close=close, smas={20: 80.0, 50: 90.0, 200: 110.0},
                     cprs={DAILY: LOW_CPR, WEEKLY: LOW_CPR, MONTHLY: LOW_CPR})
        fired = [sid for sid in pair
                 if evaluate(BY_ID[sid], view) is not None]
        assert len(fired) <= 1, (close, fired)


def test_the_first_rung_is_above_the_fast_average_and_under_the_medium():
    view = _view(close=85.0, smas={20: 80.0, 50: 90.0, 200: 110.0})
    hit = evaluate(BY_ID["w_bull_below50"], view)
    assert hit is not None
    assert (hit.barrier_name, hit.barrier) == ("SMA20", 80.0), \
        "the barrier is the level it cleared, not the one ahead"
    assert evaluate(BY_ID["w_bull_below200"], view) is None


def test_the_second_rung_is_past_the_medium_average():
    view = _view(close=95.0, smas={20: 80.0, 50: 90.0, 200: 110.0})
    hit = evaluate(BY_ID["w_bull_below200"], view)
    assert hit is not None
    assert (hit.barrier_name, hit.barrier) == ("SMA50", 90.0)
    assert evaluate(BY_ID["w_bull_below50"], view) is None


def test_the_bearish_rungs_mirror_the_bullish_ones():
    """Below the 20 with the 50 still underneath, and below the 50 with the 200
    still underneath — the same ladder read downwards."""
    inverted = {20: 110.0, 50: 90.0, 200: 80.0}
    assert evaluate(BY_ID["w_bear_above50"],
                    _view(close=95.0, smas=inverted)) is not None
    assert evaluate(BY_ID["w_bear_above200"],
                    _view(close=85.0, smas=inverted)) is not None


def test_a_name_too_young_for_the_200_is_absent_from_the_slow_rung_only():
    """Nine weekly names lack 200 bars. They must still be eligible for the
    fast rung, which does not ask for the 200 — refusing them everywhere would
    hide live setups rather than just the unknowable ones."""
    young = _view(close=85.0, smas={20: 80.0, 50: 90.0})      # no 200
    assert evaluate(BY_ID["w_bull_below50"], young) is not None
    assert evaluate(BY_ID["w_bull_below200"], young) is None
    assert evaluate(BY_ID["w_bull_full"], young) is None


def test_no_weekly_scanner_names_the_daily_cpr():
    """The weekly board's CPR stack is weekly + monthly, deliberately.

    The daily CPR re-computes every session while this board's bar is a WEEK,
    so it is a fast level on a slow chart. Measured on the real cache: of the
    40 names `w_bull_full` reported for the week of 14-Dec, 12 had been above
    every other level a week earlier and had failed ONLY the daily CPR - the
    panel was calling a slip under a daily level a fresh weekly breakout.

    Asserted over the whole board rather than per id, because the rule is what
    matters and a scanner added later must inherit it. Nothing pinned this
    before the daily CPR was removed, which is why removing it broke no test
    and why this one exists.
    """
    for scanner in for_timeframe(WEEKLY):
        assert DAILY not in scanner.above_cprs, scanner.id
        assert DAILY not in scanner.below_cprs, scanner.id


def test_the_other_boards_still_do_name_the_daily_cpr():
    """The guard against the rule above being "fixed" board-wide by accident.
    Hourly and daily bars are at or faster than a daily CPR's cadence, so there
    the condition is a fair one and the full stack keeps all three."""
    for timeframe in (HOURLY, DAILY):
        named = [s.id for s in for_timeframe(timeframe)
                 if DAILY in s.above_cprs or DAILY in s.below_cprs]
        assert named, timeframe


def test_every_weekly_scanner_that_names_a_cpr_names_the_same_ones():
    """One board, one definition of "the stack". The full-stack pair and the
    swing-high breakout all ask about the weekly and monthly CPR; a board
    carrying two different stacks is how the next discrepancy gets built."""
    stacks = {(s.above_cprs or s.below_cprs) for s in for_timeframe(WEEKLY)
              if s.above_cprs or s.below_cprs}
    assert stacks == {(WEEKLY, MONTHLY)}, stacks


def test_the_weekly_squeeze_is_not_a_copy_of_the_daily_one():
    """Both measure the monthly CPR against 20/50/200, but on different bars —
    a 200-week average is ~4 years of trend, a 200-day one ~10 months. Same
    definition, different basis, so both boards keep one."""
    w, d = BY_ID["w_squeeze"], BY_ID["d_squeeze"]
    assert w.squeeze_cpr == d.squeeze_cpr == MONTHLY
    assert w.timeframe != d.timeframe


def test_the_weekly_board_has_no_narrow_cpr_scanner():
    """Narrow is a property of the CPR, not of the board reading it. Narrow
    weekly is on the hourly board and narrow monthly on the daily; a weekly
    board entry would be one of those two under a new heading."""
    assert [s.id for s in for_timeframe(WEEKLY) if s.narrow_cpr] == []


def test_each_board_carries_exactly_one_squeeze():
    for timeframe in (HOURLY, DAILY, WEEKLY):
        found = [s.id for s in for_timeframe(timeframe) if s.squeeze_cpr]
        assert len(found) == 1, (timeframe, found)


# =========================================================================== #
# Dow reversals: neither a CPR nor an average.
#
# The level arrives on the view from `dowbreak.structure`, so what is tested
# here is the READING of it — did this bar break it, and is that break news.
# =========================================================================== #

from dowbreak.structure import LONG as DOW_LONG, SHORT as DOW_SHORT, Armed  # noqa: E402


def _armed(side: str, high: float = 110.0, low: float = 100.0) -> Armed:
    return Armed(high=high, swing_low=low, high_session=FRIDAY, level_id=1,
                 side=side, low_session=FRIDAY)


def _dow_view(close: float, prev_close: float | None, side: str) -> SymbolView:
    return SymbolView(
        symbol="TEST", bar=bar(FRIDAY, 11, 15, close=close),
        choice=BarChoice(bar_ts=at(FRIDAY, 11, 15), complete=True),
        dow={side: _armed(side)}, prev_close=prev_close)


def test_a_fresh_breakout_fires_and_names_the_swing_high():
    hit = evaluate(BY_ID["h_bull_dowbreak"],
                   _dow_view(111.0, 109.0, DOW_LONG))
    assert hit is not None
    assert (hit.barrier, hit.barrier_name) == (110.0, "Dow swing high")
    assert hit.distance_pct == pytest.approx((111 - 110) / 111 * 100)


def test_a_fresh_breakdown_fires_and_names_the_swing_low():
    hit = evaluate(BY_ID["h_bear_dowbreak"],
                   _dow_view(99.0, 101.0, DOW_SHORT))
    assert hit is not None
    assert (hit.barrier, hit.barrier_name) == (100.0, "Dow swing low")


def test_a_break_that_already_happened_is_not_reported_again():
    """Without this the list becomes "every name that has ever taken its level
    and kept going" — the same inflation structure.py's disarm rule exists to
    stop, in list form. Measured on 17 Dec: five F&O names sat through their
    short triggers, only ONE had crossed on that bar.
    """
    assert evaluate(BY_ID["h_bull_dowbreak"],
                    _dow_view(111.0, 110.5, DOW_LONG)) is None
    assert evaluate(BY_ID["h_bear_dowbreak"],
                    _dow_view(99.0, 99.5, DOW_SHORT)) is None


def test_a_close_sitting_exactly_on_the_level_has_not_broken_it():
    """Dow asks for a decisive move through. `>=` would arm on a touch."""
    assert evaluate(BY_ID["h_bull_dowbreak"],
                    _dow_view(110.0, 109.0, DOW_LONG)) is None
    assert evaluate(BY_ID["h_bear_dowbreak"],
                    _dow_view(100.0, 101.0, DOW_SHORT)) is None


def test_nothing_armed_means_no_hit_rather_than_a_guess():
    """No trend, or the pivots are still warming up. Either way the scanner has
    no level to test and must refuse, not fall back on price alone."""
    view = SymbolView(symbol="TEST", bar=bar(FRIDAY, 11, 15, close=500.0),
                      choice=BarChoice(bar_ts=at(FRIDAY, 11, 15), complete=True),
                      dow={}, prev_close=100.0)
    assert evaluate(BY_ID["h_bull_dowbreak"], view) is None
    assert evaluate(BY_ID["h_bear_dowbreak"], view) is None


def test_the_first_bar_of_a_series_can_still_break_out():
    """`prev_close=None` means there is no previous bar to compare against, not
    that the break is stale. Refusing then would silently drop the earliest
    testable bar of every symbol."""
    assert evaluate(BY_ID["h_bull_dowbreak"],
                    _dow_view(111.0, None, DOW_LONG)) is not None


def test_each_side_reads_only_its_own_armed_level():
    """A view carrying only the long level must not let the bear scanner fire
    off it — the two are different structures, not one level read two ways."""
    long_only = _dow_view(99.0, 101.0, DOW_LONG)
    assert evaluate(BY_ID["h_bear_dowbreak"], long_only) is None


def test_a_dow_scanner_is_neither_structural_nor_directional():
    """It must take its own branch in `evaluate`. Falling through to the
    directional path would find no conditions and refuse; falling through to the
    structural one would look for a width that does not exist."""
    s = BY_ID["h_bull_dowbreak"]
    assert s.is_dow
    assert not s.is_structural
    assert not s.has_directional
    assert s.sma_periods == () and s.cpr_intervals == ()


def test_the_dow_sides_translate_to_dowbreaks_vocabulary():
    assert Side.LONG.dow == DOW_LONG
    assert Side.SHORT.dow == DOW_SHORT
    with pytest.raises(ValueError, match="always directional"):
        Side.NEUTRAL.dow


def test_the_weekly_board_has_no_dow_scanner():
    """The armed level comes from DAILY pivots. A weekly scanner would compare a
    weekly close against daily structure and report the same names for days
    under a heading implying weekly structure. Weekly pivots would be a
    different indicator, not a third board."""
    assert [s.id for s in for_timeframe(WEEKLY) if s.dow] == []
    for timeframe in (HOURLY, DAILY):
        assert len([s for s in for_timeframe(timeframe) if s.dow]) == 2


# --- the swing-high breakout ------------------------------------------------ #
#
# Three conditions on top of the full stack: a confirmed swing high exists, the
# close is above it, and the breaking candle is a marubozu. Each is tested for
# the refusal as well as the hit, because a scanner that fires too easily is
# indistinguishable, on the board, from a market offering a lot of setups.

# A swing high at 95 sits below the 100 close and above the 90 SMA, so in the
# default view it is the BINDING level - which is the case worth pinning.
SWING = 95.0


def _marubozu(close=100.0, open_=92.0, high=None, low=None):
    """A candle with a body, which `conftest.bar` deliberately does not make."""
    high = close if high is None else high
    low = open_ if low is None else low
    return FakeBar(ts=at(FRIDAY, 11, 15), open=open_, high=high, low=low,
                   close=close)


def _swing_view(bar_=None, swing_high=SWING, prev_close=93.0, **kw):
    view = _view(**kw)
    return replace(view, bar=bar_ if bar_ is not None else _marubozu(),
                   swing_high=swing_high, prev_close=prev_close)


def test_the_swing_breakout_fires_when_all_three_conditions_hold():
    hit = evaluate(BY_ID["d_bull_swingbreak"], _swing_view())
    assert hit is not None
    assert hit.barrier_name == "swing high"
    assert hit.barrier == SWING
    # 100 is 5% above 95, measured as a fraction of the close.
    assert hit.distance_pct == pytest.approx(5.0)


def test_the_swing_high_is_only_the_barrier_when_it_is_the_hardest_level():
    """A swing high UNDER the 200 SMA is cleared more easily than the average,
    so the average binds. The barrier is whichever was hardest, not whichever
    condition is newest."""
    hit = evaluate(BY_ID["d_bull_swingbreak"],
                   _swing_view(swing_high=82.0, prev_close=81.0,
                               smas={20: 90.0, 50: 85.0, 200: 88.0}))
    assert hit is not None and hit.barrier_name == "SMA20"


def test_a_break_that_already_happened_last_bar_is_not_reported_again():
    """Without this a name that broke out in November and trended all December
    would sit on the list every day. Same rule as the Dow scanners."""
    assert evaluate(BY_ID["d_bull_swingbreak"],
                    _swing_view(prev_close=99.0)) is None


def test_a_previous_close_exactly_on_the_level_still_counts_as_a_break():
    """Strict both ways, matching `Test.ABOVE`: sitting ON the level is not
    being above it, so the level had not been taken out yet."""
    assert evaluate(BY_ID["d_bull_swingbreak"],
                    _swing_view(prev_close=SWING)) is not None


def test_a_symbol_with_no_previous_bar_is_refused():
    """One bar of history cannot show that a level was broken on this one."""
    assert evaluate(BY_ID["d_bull_swingbreak"],
                    _swing_view(prev_close=None)) is None


def test_no_confirmed_swing_high_yet_refuses():
    assert evaluate(BY_ID["d_bull_swingbreak"],
                    _swing_view(swing_high=None)) is None


@pytest.mark.parametrize("bar_,why", [
    (_marubozu(close=100.0, open_=99.0, low=90.0), "body only 10% of range"),
    (_marubozu(close=100.0, open_=100.0, low=90.0), "doji: no body at all"),
    (FakeBar(ts=at(FRIDAY, 11, 15), open=100.0, high=100.0, low=100.0,
             close=100.0), "zero range: not a perfect marubozu"),
    (_marubozu(close=100.0, open_=104.0, high=105.0, low=99.0), "bearish"),
])
def test_a_candle_without_a_body_refuses(bar_, why):
    assert evaluate(BY_ID["d_bull_swingbreak"], _swing_view(bar_)) is None, why


def test_the_threshold_is_the_one_the_backtest_measured():
    """0.7 exactly: a body at the threshold passes, one just under does not."""
    scanner = BY_ID["d_bull_swingbreak"]
    assert scanner.min_body_frac == 0.7
    # Range 10, body 7.
    assert evaluate(scanner, _swing_view(
        _marubozu(close=100.0, open_=93.0, low=90.0))) is not None
    # Range 10, body 6.9.
    assert evaluate(scanner, _swing_view(
        _marubozu(close=100.0, open_=93.1, low=90.0))) is None


def test_the_stack_still_has_to_be_cleared():
    """The candle shape is an extra condition, never a substitute for one."""
    assert evaluate(BY_ID["d_bull_swingbreak"],
                    _swing_view(smas={20: 90.0, 50: 85.0, 200: 120.0})) is None
    assert evaluate(BY_ID["d_bull_swingbreak"], _swing_view(
        cprs={DAILY: LOW_CPR, WEEKLY: LOW_CPR, MONTHLY: HIGH_CPR})) is None


def test_the_full_stack_scanner_ignores_the_swing_high_entirely():
    """Only scanners that ask get the extra conditions: `h_bull_full` must keep
    firing on a view whose previous bar was already above the swing high."""
    hit = evaluate(BY_ID["h_bull_full"], _swing_view(prev_close=99.0))
    assert hit is not None and hit.barrier_name == "SMA20"


def test_there_is_one_on_each_board_and_all_are_closed_and_long():
    ids = {t: [s for s in for_timeframe(t) if s.swing_breakout]
           for t in (HOURLY, DAILY, WEEKLY)}
    assert {t: len(v) for t, v in ids.items()} == {HOURLY: 1, DAILY: 1,
                                                   WEEKLY: 1}
    for scanners in ids.values():
        s = scanners[0]
        # A forming bar can still grow the wick that disqualifies it, so an
        # "about to close marubozu" list would promise what it cannot know.
        assert s.mode is Mode.CLOSED
        assert s.side is Side.LONG
        assert s.above_cprs and s.above_smas


def test_the_forex_board_has_none():
    assert [s for s in for_timeframe("forex") if s.swing_breakout] == []


def test_the_pivot_walk_is_requested_once_per_board():
    for timeframe in (HOURLY, DAILY, WEEKLY):
        assert swing_strength_for(timeframe) == 3
    assert swing_strength_for("forex") is None


def test_two_strengths_on_one_board_is_an_error_not_a_silent_choice():
    """One walk serves one strength. Serving two lists from it would put one of
    them under a heading that does not describe it."""
    clash = (Scanner(id="x1", timeframe="x", side=Side.LONG, label="a",
                     above_smas=(20,), swing_breakout=True, swing_strength=3),
             Scanner(id="x2", timeframe="x", side=Side.LONG, label="b",
                     above_smas=(20,), swing_breakout=True, swing_strength=5))
    with mock.patch("app.registry.SCANNERS", clash):
        with pytest.raises(ValueError, match="swing strengths"):
            swing_strength_for("x")


# --- LL CRC ----------------------------------------------------------------- #
#
# The pattern is LLReclaim's and is tested in test_llcrc.py. What matters here
# is how a scanner reads the result: which state it asks for, that the row
# names the reclaim level rather than a CPR, and that the stack variants really
# do apply the stack.

class _Reclaim:
    """Only what `registry` reads off a Reclaim.

    `breach_pct` and `ll_traded_above_open` default to values that PASS, so the
    tests below stay about which state a scanner asks for and which level names
    the row. The two conditions themselves are tested further down, and
    `test_llcrc.py` tests that the real `Reclaim` computes them.
    """

    def __init__(self, trigger=95.0, invalidation=90.0, *, armed=False,
                 triggered_here=False, breach_pct=1.0,
                 ll_traded_above_open=True):
        self.trigger_level = trigger
        self.invalidation_level = invalidation
        self.is_armed = armed
        self.triggered_here = triggered_here
        self.breach_pct = breach_pct
        self.ll_traded_above_open = ll_traded_above_open


def _llcrc_view(reclaim, **kw):
    return replace(_view(**kw), reclaim=reclaim)


def _ad_hoc_llcrc(sid: str, **kw) -> Scanner:
    """An LL CRC scanner carrying the two reality conditions that the registry
    applies as a RULE over its generated tuple rather than per constructor. Set
    here too, so an ad-hoc scanner behaves exactly like a registered one and a
    test using it cannot accidentally be testing a laxer scanner."""
    return Scanner(id=sid, timeframe=DAILY, side=Side.LONG,
                   label=sid, min_breach_pct=registry.MIN_BREACH_PCT,
                   require_ll_upper_wick=True, **kw)


# Neither reading is on a board any more: the armed panels were removed from
# all three boards on request, and so were the stack variants. Built here so
# the engine stays covered - see the note beside UNDERMONTH at the top of this
# file for why the capabilities are kept.
ARMED_LLCRC = _ad_hoc_llcrc("x_bull_llcrc_armed", llcrc=llcrc_mod.ARMED)
FULL_LLCRC = _ad_hoc_llcrc(
    "x_bull_llcrc_full", llcrc=llcrc_mod.TRIGGERED,
    above_cprs=(DAILY, WEEKLY, MONTHLY), above_smas=(20, 50, 200))


def test_a_completed_llcrc_fires_and_names_the_reclaim_level():
    hit = evaluate(BY_ID["d_bull_llcrc"],
                   _llcrc_view(_Reclaim(triggered_here=True)))
    assert hit is not None
    assert hit.barrier_name == "LL reclaim trigger"
    assert hit.barrier == 95.0
    assert hit.metric_name == "clear by"
    assert hit.distance_pct == pytest.approx(5.0)   # 100 is 5% above 95


def test_a_setup_sitting_in_triggered_is_not_relisted_every_bar():
    """`triggered_here` is the test, not the state. Listing on the state would
    put a name on the board for every bar it stayed there - the same inflation
    the Dow and swing-break scanners each guard against."""
    assert evaluate(BY_ID["d_bull_llcrc"],
                    _llcrc_view(_Reclaim(triggered_here=False))) is None


def test_an_armed_llcrc_reports_the_room_left_to_the_trigger():
    # Armed means the close is still UNDER the level, so put it there.
    hit = evaluate(ARMED_LLCRC,
                   _llcrc_view(_Reclaim(trigger=105.0, armed=True)))
    assert hit is not None
    assert hit.metric_name == "room to"
    assert hit.barrier == 105.0
    assert hit.distance_pct == pytest.approx(5.0)


def test_armed_refuses_a_setup_that_has_not_retested_yet():
    """PIVOT_MARKED and BREACHED are real and `llr.py scan` lists them, but
    they are a different list from "the retest is in and only the close is
    missing"."""
    assert evaluate(ARMED_LLCRC,
                    _llcrc_view(_Reclaim(trigger=105.0, armed=False))) is None


def test_armed_refuses_once_price_is_already_through_the_level():
    """Then it is not armed, it has triggered - and that is the other panel."""
    assert evaluate(ARMED_LLCRC,
                    _llcrc_view(_Reclaim(trigger=95.0, armed=True))) is None


def test_a_completed_llcrc_refuses_while_price_is_under_the_level():
    assert evaluate(BY_ID["d_bull_llcrc"],
                    _llcrc_view(_Reclaim(trigger=105.0,
                                         triggered_here=True))) is None


def test_no_live_setup_refuses():
    assert evaluate(BY_ID["d_bull_llcrc"], _llcrc_view(None)) is None
    assert evaluate(ARMED_LLCRC, _llcrc_view(None)) is None


def test_the_reclaim_level_wins_the_row_even_when_an_sma_is_higher():
    """The deliberate override of `max(exceeded)`.

    On the stack variant the 200 SMA is usually the highest level cleared, so
    the generic barrier logic would report the average and bury the reclaim
    level - the one number these panels exist to show.
    """
    hit = evaluate(FULL_LLCRC,
                   _llcrc_view(_Reclaim(trigger=82.0, triggered_here=True),
                               smas={20: 90.0, 50: 85.0, 200: 99.0}))
    assert hit is not None
    assert hit.barrier_name == "LL reclaim trigger"
    assert hit.barrier == 82.0


@pytest.mark.parametrize("kw", [
    {"smas": {20: 90.0, 50: 85.0, 200: 120.0}},
    {"cprs": {DAILY: LOW_CPR, WEEKLY: LOW_CPR, MONTHLY: HIGH_CPR}},
])
def test_the_stack_variant_still_applies_the_stack(kw):
    assert evaluate(FULL_LLCRC,
                    _llcrc_view(_Reclaim(triggered_here=True), **kw)) is None


@pytest.mark.parametrize("kw", [
    {"smas": {20: 90.0, 50: 85.0, 200: 120.0}},
    {"cprs": {DAILY: LOW_CPR, WEEKLY: LOW_CPR, MONTHLY: HIGH_CPR}},
])
def test_the_plain_variant_ignores_the_stack(kw):
    """`d_bull_llcrc` asks about the pattern and nothing else, so an unmet CPR
    or average must not suppress it - that is what the `_full` pair is for."""
    assert evaluate(BY_ID["d_bull_llcrc"],
                    _llcrc_view(_Reclaim(triggered_here=True),
                                **kw)) is not None


def test_a_scanner_that_does_not_ask_ignores_the_reclaim_entirely():
    hit = evaluate(BY_ID["h_bull_full"], _llcrc_view(None))
    assert hit is not None and hit.barrier_name == "SMA20"


def test_one_llcrc_scanner_on_each_board_long_closed_and_unconditioned():
    """One panel per board, down from four. The armed state and the two stack
    variants were removed on request; what is left asks about the pattern and
    nothing else, so an unmet CPR or average must not suppress it."""
    for timeframe in (HOURLY, DAILY, WEEKLY):
        found = [s for s in for_timeframe(timeframe) if s.llcrc]
        assert len(found) == 1, timeframe
        only, = found
        assert only.llcrc == llcrc_mod.TRIGGERED
        assert only.side is Side.LONG
        assert only.mode is Mode.CLOSED
        assert not (only.above_cprs or only.above_smas), \
            "the plain variant carries no stack"


def test_the_forex_board_has_no_llcrc_scanner():
    """`llcrc.params_for` has no preset for the forex interval, so a scanner
    there would raise rather than list - and no measurement covers it."""
    assert [s for s in for_timeframe("forex") if s.llcrc] == []
    assert registry.wants_llcrc("forex") is False
    for timeframe in (HOURLY, DAILY, WEEKLY):
        assert registry.wants_llcrc(timeframe) is True


def test_every_llcrc_state_is_one_the_adapter_knows():
    """A typo in the registry would otherwise fall through `_llcrc_ok`'s final
    branch and silently behave as "armed"."""
    for s in SCANNERS:
        if s.llcrc:
            assert s.llcrc in llcrc_mod.STATES, s.id


# --- the reclaim has to be a real one --------------------------------------- #
#
# Reported from the UI as "LL candle's high is not at all broken once". It had
# been broken - PRESTIGE closed 1650.60 against a 1649.50 trigger on
# 2026-12-21 - by 1.10 points, 0.067%, on a gap-down bar that opened AT its
# high. The engine and the adapter were both faithful and `llr.py scan` agreed
# with them; the list was admitting noise. See `Scanner.min_breach_pct`.

# An ARMED scanner also asks that the close be BELOW the trigger - the trigger
# close is exactly what has not happened yet - so an armed fixture needs a
# trigger above the view's 100 close, while a triggered one needs it below.
def _armed_reclaim(**kw):
    return _Reclaim(trigger=105.0, armed=True, **kw)


def _fired_reclaim(**kw):
    return _Reclaim(trigger=95.0, triggered_here=True, **kw)


def _llcrc_scanners():
    return [(BY_ID["h_bull_llcrc"], _fired_reclaim),
            (BY_ID["d_bull_llcrc"], _fired_reclaim),
            (BY_ID["w_bull_llcrc"], _fired_reclaim),
            (ARMED_LLCRC, _armed_reclaim),
            (FULL_LLCRC, _fired_reclaim)]


@pytest.mark.parametrize("scanner,make", _llcrc_scanners(),
                         ids=lambda v: getattr(v, "id", ""))
def test_a_token_breach_does_not_count_as_a_reclaim(scanner, make):
    """0.067% is the real number that prompted this."""
    assert evaluate(scanner, _llcrc_view(make(breach_pct=0.067))) is None


@pytest.mark.parametrize("scanner,make", _llcrc_scanners(),
                         ids=lambda v: getattr(v, "id", ""))
def test_a_clear_breach_still_fires(scanner, make):
    assert evaluate(scanner, _llcrc_view(make(breach_pct=1.5))) is not None


def test_the_breach_threshold_is_inclusive_at_its_boundary():
    """A breach exactly ON the threshold has cleared it. `<` rather than `<=`,
    matching every other threshold in this registry."""
    at = registry.MIN_BREACH_PCT
    assert evaluate(ARMED_LLCRC,
                    _llcrc_view(_armed_reclaim(breach_pct=at))) is not None
    assert evaluate(ARMED_LLCRC,
                    _llcrc_view(_armed_reclaim(breach_pct=at - 0.001))) is None


def test_a_gap_open_lower_low_candle_is_refused():
    """When a session gaps down, its first bar often opens at its high and sells
    off - so the "high" being reclaimed is a price nothing traded through. 43%
    of armed hourly setups mark a 09:15 bar and 13% have high == open."""
    assert evaluate(ARMED_LLCRC,
                    _llcrc_view(_armed_reclaim(breach_pct=2.0,
                                       ll_traded_above_open=False))) is None


def test_both_conditions_are_required_not_either():
    """A wide breach does not excuse a gap-open candle, and a real candle does
    not excuse a token breach."""
    assert evaluate(ARMED_LLCRC,
                    _llcrc_view(_armed_reclaim(breach_pct=5.0,
                                       ll_traded_above_open=False))) is None
    assert evaluate(ARMED_LLCRC,
                    _llcrc_view(_armed_reclaim(breach_pct=0.05,
                                       ll_traded_above_open=True))) is None


def test_every_llcrc_scanner_carries_both_conditions():
    """Asserted over the registry, because the panels are generated from one
    comprehension and a variant added later must inherit the rule rather than
    remember it."""
    found = [s for s in SCANNERS if s.llcrc]
    assert len(found) == 3, "one per board"
    for s in found:
        assert s.min_breach_pct == registry.MIN_BREACH_PCT, s.id
        assert s.require_ll_upper_wick is True, s.id


def test_a_scanner_that_does_not_ask_about_reclaims_is_unaffected():
    """The two conditions live behind `scanner.llcrc`, so a full-stack scanner
    on a view carrying a token reclaim is not refused by them."""
    thin = _Reclaim(armed=True, breach_pct=0.0, ll_traded_above_open=False)
    assert evaluate(BY_ID["h_bull_full"], _llcrc_view(thin)) is not None
