"""The entry rule, the stop, and the thing that must never happen: lookahead.

Bars are hand-built so every expectation is arithmetic a reader can check,
and nothing here touches the network or the bar cache.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from stack_backtest import data as dataload
from stack_backtest import run as runner
from stack_backtest import strategy
from stack_backtest.strategy import (
    STOPS,
    TARGETS,
    EntryParams,
    entry_signal,
)

from cprscan.bars import Bar
from cprscan.indicator import Cpr, cpr_from

IST = timezone(timedelta(hours=5, minutes=30))
START = datetime(2026, 1, 5, 9, 15, tzinfo=IST)


def bar(i: int, close: float, high: float | None = None,
        low: float | None = None, open_: float | None = None) -> Bar:
    """One hourly bar `i` hours after START."""
    return Bar(ts=START + timedelta(hours=i),
               open=close if open_ is None else open_,
               high=close if high is None else high,
               low=close if low is None else low,
               close=close, volume=1000)


def flat_cpr(level: float) -> Cpr:
    """A CPR whose TC sits at `level`, built through cpr_from, not by hand."""
    return cpr_from(Bar(ts=START, open=level, high=level, low=level,
                        close=level, volume=1))


def make_data(closes: list[float], *, tc: float = 100.0,
              smas: list[dict[int, float] | None] | None = None,
              swing_lows: list[float | None] | None = None,
              bars: list[Bar] | None = None,
              swing_highs: list[float | None] | None = None,
              timeframe: str = dataload.HOURLY) -> dataload.SymbolData:
    """A SymbolData with every CPR at `tc` and controllable SMAs/swings."""
    series = bars or [bar(i, c) for i, c in enumerate(closes)]
    cpr = flat_cpr(tc)
    session = series[0].session
    return dataload.SymbolData(
        symbol="TEST",
        bars=series,
        timeframe=timeframe,
        daily_cpr={b.session: cpr for b in series},
        weekly_cpr={dataload.period_key(session, dataload.WEEKLY): cpr},
        monthly_cpr={dataload.period_key(session, dataload.MONTHLY): cpr},
        smas=smas if smas is not None else [{20: 90.0, 50: 80.0, 200: 70.0}] * len(series),
        swing_lows=(swing_lows if swing_lows is not None
                    else [95.0] * len(series)),
        # None by default: the non-breakout modes never read it, and a
        # placeholder number would let a breakout test pass by accident.
        swing_highs=(swing_highs if swing_highs is not None
                     else [None] * len(series)))


# --- the crossing rule ----------------------------------------------------- #

def test_only_the_crossing_bar_signals_not_every_bar_above_the_stack():
    """The whole reason require_cross exists.

    Five bars all closing above the stack must produce ONE signal. Without the
    rule this returns five, and the statistics would describe the length of the
    move rather than the setup.
    """
    data = make_data([99.0, 101.0, 102.0, 103.0, 104.0])
    params = EntryParams()
    fired = [i for i in range(len(data.bars))
             if entry_signal(i, data, params) is not None]
    assert fired == [1]


def test_without_the_crossing_rule_every_qualifying_bar_signals():
    data = make_data([99.0, 101.0, 102.0, 103.0, 104.0])
    params = EntryParams(require_cross=False)
    fired = [i for i in range(len(data.bars))
             if entry_signal(i, data, params) is not None]
    assert fired == [1, 2, 3, 4]


def test_dropping_back_below_rearms_the_crossing():
    data = make_data([99.0, 101.0, 99.5, 102.0])
    params = EntryParams()
    fired = [i for i in range(len(data.bars))
             if entry_signal(i, data, params) is not None]
    assert fired == [1, 3]


def test_the_first_bar_never_signals_because_it_has_no_predecessor():
    data = make_data([101.0, 102.0])
    assert entry_signal(0, data, EntryParams()) is None


# --- the condition itself -------------------------------------------------- #

def test_a_close_above_the_cprs_but_under_one_sma_does_not_signal():
    data = make_data([99.0, 101.0],
                     smas=[{20: 90.0, 50: 80.0, 200: 105.0}] * 2)
    assert entry_signal(1, data, EntryParams()) is None


def test_a_close_above_every_sma_but_not_above_tc_does_not_signal():
    data = make_data([99.0, 100.0], tc=100.0)
    # Strictly above is required: equal to TC is not above it.
    assert entry_signal(1, data, EntryParams()) is None


def test_a_missing_monthly_cpr_refuses_rather_than_passing_on_two():
    data = make_data([99.0, 101.0])
    data.monthly_cpr = {}
    assert data.cprs_at(data.bars[1].session) is None
    assert entry_signal(1, data, EntryParams()) is None


def test_a_warming_up_sma_refuses():
    data = make_data([99.0, 101.0], smas=[None, None])
    assert entry_signal(1, data, EntryParams()) is None


def test_a_previous_bar_with_no_levels_is_not_treated_as_a_crossing():
    """A warm-up boundary is not a signal.

    If bar 0's SMAs are missing, bar 1 must refuse rather than count bar 0 as
    "not above the stack" and call itself a crossing.
    """
    data = make_data([99.0, 101.0],
                     smas=[None, {20: 90.0, 50: 80.0, 200: 70.0}])
    assert entry_signal(1, data, EntryParams()) is None


# --- delaying the entry ----------------------------------------------------- #

def test_the_delay_moves_the_signal_that_many_bars_later():
    """delay 1 signals one bar after the crossing, delay 2 two bars after."""
    closes = [99.0, 101.0, 102.0, 103.0, 104.0]
    data = make_data(closes)
    for delay, expected in ((0, [1]), (1, [2]), (2, [3]), (3, [4])):
        fired = [i for i in range(len(closes))
                 if entry_signal(i, data, EntryParams(entry_delay=delay))
                 is not None]
        assert fired == expected, f"delay {delay}"


def test_a_delayed_entry_still_fires_only_once_per_crossing():
    data = make_data([99.0, 101.0, 102.0, 103.0, 104.0, 105.0])
    fired = [i for i in range(len(data.bars))
             if entry_signal(i, data, EntryParams(entry_delay=1)) is not None]
    assert fired == [2]


def test_a_setup_that_fails_during_the_wait_is_dropped_not_entered_late():
    """The delay is not a free look.

    Price crosses at bar 1 then falls back under the stack at bar 2. With
    delay 1 the signalling bar is 2, where the condition no longer holds, so
    nothing fires — rather than entering a setup that has already failed.
    """
    data = make_data([99.0, 101.0, 98.0, 103.0])
    assert entry_signal(2, data, EntryParams(entry_delay=1)) is None


def test_a_delayed_entry_prices_off_the_signalling_bar_not_the_crossing():
    """Stop and target must follow the bar that signals.

    Carrying the crossing bar's levels forward would stop a trade at a level the
    chart had already left behind.
    """
    data = make_data([99.0, 101.0, 104.0],
                     swing_lows=[None, 95.0, 97.0])
    levels = entry_signal(2, data, EntryParams(entry_delay=1))
    assert levels is not None
    assert levels.entry == pytest.approx(104.0)      # bar 2's close, not 101
    assert levels.swing_low == pytest.approx(97.0)   # bar 2's swing low


def test_a_delay_longer_than_the_history_fires_nothing():
    data = make_data([99.0, 101.0])
    assert entry_signal(1, data, EntryParams(entry_delay=5)) is None


def test_is_crossing_ignores_the_regime_gate():
    """The crossing is a price event; the gate must not alter what counts."""
    data = make_data([99.0, 101.0], smas=[INVERTED] * 2)
    assert strategy.is_crossing(1, data, EntryParams()) is True
    assert entry_signal(1, data, EntryParams()) is None


# --- the 20-above-200 regime filter ---------------------------------------- #

ALIGNED = {20: 90.0, 50: 80.0, 200: 70.0}        # 20 over 200
INVERTED = {20: 70.0, 50: 80.0, 200: 90.0}       # 200 over 20, price above all


def test_an_inverted_stack_is_refused_even_though_price_clears_everything():
    data = make_data([60.0, 101.0], smas=[INVERTED] * 2)
    # The price condition alone is satisfied: 101 is above every average.
    assert entry_signal(1, data, EntryParams(require_fast_above_slow=False)) \
        is not None
    # With the filter on, the regime refuses it.
    assert entry_signal(1, data, EntryParams()) is None


def test_the_filter_lets_an_aligned_stack_through():
    data = make_data([99.0, 101.0], smas=[ALIGNED] * 2)
    assert entry_signal(1, data, EntryParams()) is not None


def test_alignment_turning_true_is_not_itself_an_entry():
    """The filter restricts entries; it must not create them.

    Price is above the whole stack on bars 1-3 without interruption, so the only
    crossing is at bar 1 — where the averages were still inverted. When they
    align at bar 2, nothing new has happened to price, so nothing may fire.
    """
    data = make_data([99.0, 101.0, 102.0, 103.0],
                     smas=[INVERTED, INVERTED, ALIGNED, ALIGNED])
    fired = [i for i in range(len(data.bars))
             if entry_signal(i, data, EntryParams()) is not None]
    assert fired == []


def test_a_crossing_while_aligned_still_fires_after_an_inverted_stretch():
    """The mirror of the test above: a genuine new crossing is not suppressed."""
    data = make_data([99.0, 101.0, 98.0, 103.0],
                     smas=[INVERTED, INVERTED, ALIGNED, ALIGNED])
    fired = [i for i in range(len(data.bars))
             if entry_signal(i, data, EntryParams()) is not None]
    assert fired == [3]


def test_fast_above_slow_follows_the_configured_periods():
    """Changing --smas must move the filter, not leave it on 20 and 200."""
    smas = {10: 95.0, 100: 80.0}
    assert strategy.fast_above_slow(smas, (10, 100)) is True
    assert strategy.fast_above_slow({10: 80.0, 100: 95.0}, (10, 100)) is False


def test_fast_above_slow_refuses_rather_than_guessing():
    assert strategy.fast_above_slow({20: 90.0}, (20,)) is None
    assert strategy.fast_above_slow({20: 90.0}, (20, 200)) is None


def test_equal_averages_are_not_above():
    assert strategy.fast_above_slow({20: 90.0, 200: 90.0}, (20, 200)) is False


# --- the tight-picture (SMA compression) filter ----------------------------- #

TIGHT = {20: 99.0, 50: 98.5, 200: 98.0}      # spread ~1.02%
WIDE = {20: 95.0, 50: 85.0, 200: 70.0}       # spread ~35.7%


def test_the_spread_is_measured_against_the_band_low():
    """Matches `_squeeze` in registry.py: (hi - lo) / lo, not / close."""
    assert strategy.sma_spread_pct({20: 110.0, 200: 100.0}) == pytest.approx(10.0)
    assert strategy.sma_spread_pct(TIGHT) == pytest.approx(
        (99.0 - 98.0) / 98.0 * 100.0)


def test_a_wide_stack_is_refused_and_a_tight_one_allowed():
    tight = make_data([97.0, 101.0], smas=[TIGHT] * 2)
    wide = make_data([60.0, 101.0], smas=[WIDE] * 2)
    params = EntryParams(max_sma_spread_pct=2.0)
    assert entry_signal(1, tight, params) is not None
    assert entry_signal(1, wide, params) is None


def test_the_filter_is_off_at_zero():
    """0 must mean off, not 'spread must be zero', or every trade vanishes."""
    wide = make_data([60.0, 101.0], smas=[WIDE] * 2)
    assert entry_signal(1, wide, EntryParams(max_sma_spread_pct=0.0)) is not None


def test_the_threshold_boundary_is_inclusive():
    smas = {20: 101.0, 200: 100.0}            # exactly 1.0%
    data = make_data([99.5, 101.5], smas=[smas] * 2)
    assert entry_signal(1, data, EntryParams(max_sma_spread_pct=1.0)) is not None
    assert entry_signal(1, data, EntryParams(max_sma_spread_pct=0.9)) is None


def test_the_filter_does_not_require_price_inside_the_band():
    """The half of `_squeeze` that must NOT be copied.

    The entry demands a close above every SMA, so price is always above the
    cluster. Requiring it inside would make filter and entry mutually exclusive
    and yield zero trades, which looks just like a strategy that never fires.
    """
    data = make_data([97.0, 120.0], smas=[TIGHT] * 2)   # price far above band
    assert entry_signal(1, data, EntryParams(max_sma_spread_pct=2.0)) is not None


def test_a_tightening_cluster_is_not_itself_an_entry():
    """Same guarantee as the alignment gate: a filter, not a trigger."""
    data = make_data([99.0, 101.0, 102.0, 103.0],
                     smas=[WIDE, WIDE, TIGHT, TIGHT])
    fired = [i for i in range(len(data.bars))
             if entry_signal(i, data, EntryParams(max_sma_spread_pct=2.0))
             is not None]
    assert fired == []


def test_the_spread_refuses_when_there_is_nothing_to_compare():
    assert strategy.sma_spread_pct({20: 100.0}) is None
    assert strategy.sma_spread_pct({}) is None


# --- stop and target ------------------------------------------------------- #

def test_the_target_is_exactly_one_percent_above_the_entry():
    data = make_data([99.0, 101.0])
    levels = entry_signal(1, data, EntryParams())
    assert levels is not None
    assert TARGETS["pct1.0"](levels) == pytest.approx(101.0 * 1.01)


def test_the_stop_is_the_latest_confirmed_swing_low():
    data = make_data([99.0, 101.0], swing_lows=[None, 97.25])
    levels = entry_signal(1, data, EntryParams())
    assert STOPS["swing_low"](levels) == pytest.approx(97.25)


def test_a_swing_low_above_the_entry_yields_no_stop():
    """Refusal, not a clamp. The engine books this as no_valid_levels."""
    data = make_data([99.0, 101.0], swing_lows=[None, 105.0])
    levels = entry_signal(1, data, EntryParams())
    assert levels is not None
    assert STOPS["swing_low"](levels) is None


def test_no_confirmed_swing_low_yet_yields_no_stop():
    data = make_data([99.0, 101.0], swing_lows=[None, None])
    levels = entry_signal(1, data, EntryParams())
    assert STOPS["swing_low"](levels) is None


# --- the marubozu gate ------------------------------------------------------ #

def ohlc(i: int, o: float, h: float, low: float, c: float) -> Bar:
    return Bar(ts=START + timedelta(hours=i), open=o, high=h, low=low,
               close=c, volume=1000)


def test_body_fraction_measures_body_over_range():
    # opens at the low, closes at the high: a perfect marubozu.
    assert strategy.body_fraction(ohlc(0, 100.0, 110.0, 100.0, 110.0)) == 1.0
    # half the range is body, split evenly between the two wicks.
    assert strategy.body_fraction(
        ohlc(0, 102.5, 110.0, 100.0, 107.5)) == pytest.approx(0.5)


def test_a_bearish_or_flat_candle_is_never_a_marubozu():
    assert strategy.body_fraction(ohlc(0, 110.0, 110.0, 100.0, 100.0)) is None
    assert strategy.body_fraction(ohlc(0, 105.0, 110.0, 100.0, 105.0)) is None


def test_a_zero_range_candle_refuses_rather_than_scoring_a_perfect_body():
    """Real data has frozen sessions. Dividing by zero range would call the
    flattest possible candle a perfect marubozu - the opposite of the pattern."""
    assert strategy.body_fraction(ohlc(0, 100.0, 100.0, 100.0, 100.0)) is None
    assert not strategy.is_marubozu(ohlc(0, 100.0, 100.0, 100.0, 100.0), 0.8)


def test_the_gate_admits_a_marubozu_and_refuses_a_wicky_candle():
    smas = {20: 90.0, 50: 85.0, 200: 80.0}
    marubozu = [ohlc(0, 94.0, 95.0, 93.0, 94.5),
                ohlc(1, 100.5, 110.0, 100.0, 109.5)]      # body 0.9
    wicky = [ohlc(0, 94.0, 95.0, 93.0, 94.5),
             ohlc(1, 104.0, 110.0, 100.0, 106.0)]          # body 0.2
    params = EntryParams(min_body_frac=0.8)
    assert entry_signal(1, make_data([], smas=[smas] * 2, bars=marubozu),
                        params) is not None
    assert entry_signal(1, make_data([], smas=[smas] * 2, bars=wicky),
                        params) is None


def test_the_gate_is_off_at_zero():
    smas = {20: 90.0, 50: 85.0, 200: 80.0}
    wicky = [ohlc(0, 94.0, 95.0, 93.0, 94.5),
             ohlc(1, 104.0, 110.0, 100.0, 106.0)]
    assert entry_signal(1, make_data([], smas=[smas] * 2, bars=wicky),
                        EntryParams(min_body_frac=0.0)) is not None


def test_the_stop_is_the_marubozu_low_and_the_body_is_reported():
    smas = {20: 90.0, 50: 85.0, 200: 80.0}
    bars = [ohlc(0, 94.0, 95.0, 93.0, 94.5),
            ohlc(1, 100.5, 110.0, 100.0, 109.5)]
    levels = entry_signal(1, make_data([], smas=[smas] * 2, bars=bars),
                          EntryParams(min_body_frac=0.8))
    assert STOPS["crossing_low"](levels) == pytest.approx(100.0)
    assert levels.body_frac == pytest.approx(0.9)


def test_the_marubozu_is_judged_on_the_crossing_bar_not_the_signalling_one():
    """With a delay the gate and the stop must both follow the marubozu."""
    smas = {20: 90.0, 50: 85.0, 200: 80.0}
    bars = [ohlc(0, 94.0, 95.0, 93.0, 94.5),
            ohlc(1, 100.5, 110.0, 100.0, 109.5),           # the marubozu
            ohlc(2, 109.0, 115.0, 105.0, 111.0)]           # wicky, body 0.2
    levels = entry_signal(2, make_data([], smas=[smas] * 3, bars=bars),
                          EntryParams(min_body_frac=0.8, entry_delay=1))
    assert levels is not None, "the crossing bar was a marubozu, so it passes"
    # The stop follows the marubozu's low (100.0), not bar 2's low (105.0).
    assert STOPS["crossing_low"](levels) == pytest.approx(100.0)
    assert levels.bar_low == pytest.approx(105.0)


# --- the low-or-200 stop ---------------------------------------------------- #

def test_low_or_200_takes_whichever_is_farther_from_the_entry():
    """Farther means lower, since both sit below the entry by construction."""
    smas = {20: 99.0, 50: 98.0, 200: 90.0}
    bars = [bar(0, 95.0), bar(1, 101.0, low=97.0)]
    data = make_data([], smas=[smas] * 2, bars=bars)
    levels = entry_signal(1, data, EntryParams())
    assert levels is not None
    # candle low 97.0 vs SMA200 90.0 -> the 200 is farther.
    assert STOPS["low_or_200"](levels) == pytest.approx(90.0)
    assert STOPS["low_or_200_near"](levels) == pytest.approx(97.0)


def test_low_or_200_takes_the_candle_low_when_that_is_farther():
    smas = {20: 99.5, 50: 99.0, 200: 98.5}
    bars = [bar(0, 95.0), bar(1, 101.0, low=96.0)]
    data = make_data([], smas=[smas] * 2, bars=bars)
    levels = entry_signal(1, data, EntryParams())
    # candle low 96.0 vs SMA200 98.5 -> the low is farther.
    assert STOPS["low_or_200"](levels) == pytest.approx(96.0)
    assert STOPS["low_or_200_near"](levels) == pytest.approx(98.5)


def test_low_or_200_follows_the_configured_periods():
    """With --smas 10,100 the 'slowest' is the 100, not a hardcoded 200."""
    smas = {10: 99.0, 100: 88.0}
    bars = [bar(0, 95.0), bar(1, 101.0, low=97.0)]
    data = make_data([], smas=[smas] * 2, bars=bars)
    levels = entry_signal(1, data, EntryParams(sma_periods=(10, 100)))
    assert STOPS["low_or_200"](levels) == pytest.approx(88.0)


def test_a_candle_that_closed_on_its_low_falls_back_to_the_sma():
    """No stop below the entry from the candle, so the average carries it."""
    smas = {20: 99.0, 50: 98.0, 200: 90.0}
    bars = [bar(0, 95.0), bar(1, 101.0, low=101.0)]
    data = make_data([], smas=[smas] * 2, bars=bars)
    levels = entry_signal(1, data, EntryParams())
    assert STOPS["low_or_200"](levels) == pytest.approx(90.0)


# --- swing lows: the lookahead guard --------------------------------------- #

def test_a_swing_low_is_not_reported_until_strength_bars_have_closed():
    """A V at index 3 with strength 2 is unknowable until index 5."""
    bars = [bar(i, c) for i, c in
            enumerate([110.0, 108.0, 106.0, 100.0, 104.0, 107.0, 109.0])]
    lows = dataload.confirmed_swing_lows(bars, strength=2)
    assert lows[:5] == [None, None, None, None, None]
    assert lows[5] == pytest.approx(100.0)
    assert lows[6] == pytest.approx(100.0)


def test_swing_lows_computed_on_a_truncated_series_match_the_full_one():
    """The lookahead guard, stated as an invariant.

    Whatever the strategy sees at bar `i` must not change when later bars
    arrive. Truncating the series at `i` and recomputing has to give the same
    answer at `i` — if it does not, something read the future.
    """
    closes = [110, 108, 106, 100, 104, 107, 109, 103, 99, 101, 105, 112, 108]
    bars = [bar(i, float(c), high=float(c) + 1, low=float(c) - 1)
            for i, c in enumerate(closes)]
    full = dataload.confirmed_swing_lows(bars, strength=3)
    for i in range(len(bars)):
        truncated = dataload.confirmed_swing_lows(bars[:i + 1], strength=3)
        assert truncated[i] == full[i], f"bar {i} changed when the future arrived"


def test_the_entry_signal_is_unchanged_by_later_bars():
    """The same invariant, through the whole signal rather than just the stop."""
    closes = [99.0, 101.0, 102.0, 98.0, 103.0, 104.0]
    params = EntryParams()
    full = make_data(closes)
    for i in range(len(closes)):
        partial = make_data(closes[:i + 1])
        a = entry_signal(i, full, params)
        b = entry_signal(i, partial, params)
        assert (a is None) == (b is None), f"bar {i} disagrees"
        if a is not None:
            assert a.entry == b.entry


# --- the swing-high breakout mode ------------------------------------------- #

BREAKOUT = EntryParams(swing_high_breakout=True)


def test_a_confirmed_swing_high_is_reported_late_like_a_low():
    bars = [bar(i, c, high=c + 1, low=c - 1) for i, c in
            enumerate([100.0, 102.0, 104.0, 110.0, 106.0, 103.0, 101.0])]
    highs = dataload.confirmed_swing_highs(bars, strength=2)
    assert highs[:5] == [None, None, None, None, None]
    assert highs[5] == pytest.approx(111.0)      # bar 3's high


def test_the_breakout_fires_on_the_bar_that_clears_the_level():
    data = make_data([99.0, 99.5, 101.0, 102.0],
                     swing_lows=[95.0] * 4)
    data.swing_highs = [100.0] * 4
    fired = [i for i in range(4)
             if entry_signal(i, data, BREAKOUT) is not None]
    # bar 2 is the first close above 100.0; bar 3 is a continuation, not a break.
    assert fired == [2]


def test_no_confirmed_swing_high_means_no_breakout():
    data = make_data([99.0, 101.0])
    data.swing_highs = [None, None]
    assert entry_signal(1, data, BREAKOUT) is None


def test_the_stop_is_the_swing_high_and_sits_just_under_the_entry():
    data = make_data([99.0, 99.5, 100.4], swing_lows=[95.0] * 3)
    data.swing_highs = [100.0] * 3
    levels = entry_signal(2, data, BREAKOUT)
    assert levels is not None
    assert STOPS["swing_high"](levels) == pytest.approx(100.0)
    # The point of the mode: risk is a fraction of a percent, not 3%.
    risk = (levels.entry - 100.0) / levels.entry * 100.0
    assert risk < 0.5


def test_the_stack_still_filters_a_breakout():
    """The stack is a filter here, but it is not optional."""
    data = make_data([99.0, 99.5, 101.0],
                     smas=[{20: 90.0, 50: 80.0, 200: 105.0}] * 3)
    data.swing_highs = [100.0] * 3
    assert entry_signal(2, data, BREAKOUT) is None


def test_a_breakout_does_not_need_a_simultaneous_stack_crossing():
    """The whole point: the stack may have been cleared long before."""
    data = make_data([101.0, 101.5, 102.0, 103.0], swing_lows=[95.0] * 4)
    data.swing_highs = [102.5] * 4
    # Price is above the stack on every bar, so there is no stack crossing at
    # bar 3 - but there IS a swing-high break, and that must fire.
    assert entry_signal(3, data, BREAKOUT) is not None
    assert entry_signal(3, data, EntryParams()) is None


def test_the_marubozu_gate_applies_to_the_breakout_bar():
    smas = {20: 90.0, 50: 85.0, 200: 80.0}
    wicky = [ohlc(0, 95.0, 96.0, 94.0, 95.0),
             ohlc(1, 99.0, 100.0, 98.0, 99.0),
             ohlc(2, 104.0, 110.0, 100.0, 106.0)]       # body 0.2
    data = make_data([], smas=[smas] * 3, bars=wicky)
    data.swing_highs = [100.0] * 3
    assert entry_signal(2, data, BREAKOUT) is not None
    strict = EntryParams(swing_high_breakout=True, min_body_frac=0.8)
    assert entry_signal(2, data, strict) is None


# --- timeframes ------------------------------------------------------------- #

def test_the_tradeable_timeframes_are_the_three_boards():
    assert dataload.TRADEABLE == ("60m", "1d", "1wk")


def test_an_unknown_timeframe_raises_rather_than_reading_an_empty_series():
    """A typo must not look like a symbol with no history."""
    class Empty:
        def read(self, symbol, interval):
            return []

    with pytest.raises(ValueError, match="timeframe must be one of"):
        dataload.load("TEST", Empty(), timeframe="1mo")


# --- the daily CPR map ----------------------------------------------------- #

def test_a_daily_bar_governs_the_next_session_not_its_own():
    """The lookahead that `levels_by_period` exists to prevent, for daily."""
    days = [Bar(ts=datetime(2026, 1, 5 + i, 9, 15, tzinfo=IST),
                open=100.0, high=110.0 + i, low=90.0, close=100.0, volume=1)
            for i in range(3)]
    levels = dataload.daily_levels_by_session(days)

    # The first session has no predecessor, so it is absent - a refusal.
    assert days[0].session not in levels
    # Day 1 is governed by day 0's bar, not its own.
    assert levels[days[1].session].tc == pytest.approx(cpr_from(days[0]).tc)
    assert levels[days[2].session].tc == pytest.approx(cpr_from(days[1]).tc)


def test_a_single_daily_bar_governs_nothing():
    days = [Bar(ts=START, open=100.0, high=110.0, low=90.0,
                close=100.0, volume=1)]
    assert dataload.daily_levels_by_session(days) == {}


# --- the weekly best-N cap -------------------------------------------------
#
# The ranking is not a cosmetic choice: on the daily swing-high breakout the two
# directions differ by 0.72R. These pin the selection down so neither silently
# becomes the other.

def _trade(day: int, risk_pct: float):
    """Just enough of a Trade for `best_per_week` - it reads two fields."""
    class _T:
        entry_ts = START + timedelta(days=day)
    t = _T()
    t.risk_pct = risk_pct
    return t


def test_the_cap_keeps_the_tightest_stops_when_ranking_tight():
    trades = [_trade(0, 5.0), _trade(1, 1.0), _trade(2, 3.0)]
    kept = runner.best_per_week(trades, 2, "tight")
    assert sorted(t.risk_pct for t in kept) == [1.0, 3.0]


def test_the_cap_keeps_the_widest_stops_when_ranking_wide():
    trades = [_trade(0, 5.0), _trade(1, 1.0), _trade(2, 3.0)]
    kept = runner.best_per_week(trades, 2, "wide")
    assert sorted(t.risk_pct for t in kept) == [3.0, 5.0]


def test_the_cap_applies_per_week_not_across_the_whole_series():
    # START is a Monday, so days 0-1 are one ISO week and days 7-8 the next.
    trades = [_trade(0, 9.0), _trade(1, 8.0), _trade(7, 1.0), _trade(8, 2.0)]
    kept = runner.best_per_week(trades, 1, "tight")
    # One from each week - and NOT the two globally tightest, which both sit in
    # the second week.
    assert sorted(t.risk_pct for t in kept) == [1.0, 8.0]


def test_a_cap_of_zero_takes_everything():
    trades = [_trade(0, 5.0), _trade(1, 1.0)]
    assert runner.best_per_week(trades, 0, "tight") is trades
