"""The RSI/MA pullback engine, bar by bar.

Every sequence here is hand-built, so each assertion is about a candle pattern
someone could draw rather than about whatever the market happened to do. The
daily MA stack is injected as explicit values for the same reason: a test that
built it from 200 synthetic daily bars would be testing the SMA, not the engine.

`rsi_period=3` throughout. A 14-period RSI needs 15 bars of warmup and then
moves slowly enough that engineering a dip-and-recovery by hand takes dozens of
candles; period 3 reaches the same states in six. The RSI maths itself is
pinned against Wilder's published numbers in test_momentum.py.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, time, timedelta

import pytest

from llreclaim.bars import IST, Bar
from llreclaim.engine.direction import LongDirection, ShortDirection
from llreclaim.engine.rsi_ma import DailyMaStack, RsiMaEngine, RsiMaParams
from llreclaim.engine.states import Invalidation, SetupState
from llreclaim.indicators.trend import DOWN, FLAT, UP, build_daily_ma_map, ma_stack_verdict

from .conftest import feed, seq

SESSION = date(2026, 1, 5)
PERIODS = (50, 100, 200)

# Fast RSI, and a 1% band around the 50 DMA.
PARAMS = RsiMaParams(rsi_period=3, pullback_ma=50, pullback_tolerance_pct=1.0,
                     rsi_dip_level=40.0, rsi_trigger_level=40.0,
                     rsi_max_at_entry=70.0, max_wait_bars=12)

# An uptrend stack: 50 > 100 > 200, so the 50 DMA sits at 100.
UPTREND = {SESSION: (100.0, 95.0, 90.0)}
# A downtrend stack, for the short mirror: 50 < 100 < 200.
DOWNTREND = {SESSION: (100.0, 105.0, 110.0)}
# Neither ordered nor disordered: 100 > 90, but 90 < 95. Deliberately keeps the
# 50 DMA at 100 and the slowest at 95, so a test using it is isolating the
# ORDERING and not accidentally also moving the MA out of the price's reach.
TANGLED = {SESSION: (100.0, 90.0, 95.0)}
# An uptrend whose 50 DMA sits ABOVE the whole sequence, so price reaches the
# band but no bar can close back above the average.
UPTREND_HIGH_MA = {SESSION: (110.0, 95.0, 90.0)}

# A textbook long: drift down into the 50 DMA, RSI collapses, then one strong
# bar closes back above the average with RSI recovered.
#
#   bar 5  low 100.5 touches the 1% band above the 50 DMA -> armed, RSI ~5
#   bar 6  closes 108 with RSI ~57 (> 40, < 70 cap)       -> TRIGGERED
#   stop   bar 5's low, 100.5
LONG_PULLBACK = [
    (110.0, 111.0, 109.0, 110.5),
    (110.5, 112.0, 110.0, 111.5),
    (111.5, 112.0, 110.5, 111.0),
    (111.0, 111.5, 110.0, 110.2),
    (110.2, 110.5, 105.0, 105.5),
    (105.5, 106.0, 100.5, 101.0),
    (101.0, 108.5, 100.8, 108.0),
]

# The short mirror: rally up into the 50 DMA from below, RSI runs hot, then a
# bar closes back below the average with RSI cooled off.
SHORT_RALLY = [
    (90.0, 91.0, 89.0, 90.5),
    (90.5, 92.0, 90.0, 91.5),
    (91.5, 92.0, 91.0, 91.0),
    (91.0, 91.5, 90.5, 91.8),
    (91.8, 99.5, 91.5, 99.0),
    (99.0, 99.2, 93.0, 93.5),
]


def engine(ma: dict | None = None, params: RsiMaParams | None = None,
           direction=None) -> RsiMaEngine:
    return RsiMaEngine(
        "TEST",
        DailyMaStack(ma if ma is not None else UPTREND, PERIODS),
        params or PARAMS,
        direction or LongDirection(),
    )


# --------------------------------------------------------------------------- #
# the happy path


def test_long_pullback_fires_once():
    eng = engine()
    signals = feed(eng, seq(LONG_PULLBACK))

    assert len(signals) == 1
    sig = signals[0]
    assert sig.symbol == "TEST"
    assert sig.side == "LONG"
    assert sig.setup.state is SetupState.TRIGGERED
    # The engine is flat again afterwards: one pullback, one trade.
    assert eng.setup is None


def test_stop_is_the_pullback_low():
    """The deepest bar of the leg, not the trigger bar."""
    sig = feed(engine(), seq(LONG_PULLBACK))[0]
    assert sig.stop_ref == pytest.approx(100.5)


def test_trigger_bar_is_the_signal_bar():
    """No pivot confirmation lag here, so the runner fills the very next bar."""
    sig = feed(engine(), seq(LONG_PULLBACK))[0]
    assert sig.trigger_bar.ts == sig.signal_bar.ts
    assert not sig.delayed_by_confirmation
    # A market order, not a resting limit.
    assert sig.limit_price is None
    assert not sig.is_limit


def test_counts_the_pullback_it_found():
    eng = engine()
    feed(eng, seq(LONG_PULLBACK))
    assert eng.pullbacks_found == 1


# --------------------------------------------------------------------------- #
# the gates, each denied in isolation


def test_no_signal_when_the_stack_is_not_stacked():
    """A tangled stack is FLAT and permits nothing.

    TANGLED keeps the 50 DMA at 100 and the slowest at 95, so the pullback
    still reaches the average and structure still holds. The ONLY thing
    stopping the trade is the ordering — otherwise this would pass for the
    wrong reason, by never getting near the MA at all.
    """
    assert ma_stack_verdict(TANGLED[SESSION]) == FLAT
    assert feed(engine(ma=TANGLED), seq(LONG_PULLBACK)) == []


def test_no_long_when_the_stack_is_bearish():
    assert feed(engine(ma=DOWNTREND), seq(LONG_PULLBACK)) == []


def test_no_signal_when_the_session_has_no_daily_mas():
    """Warmup, or a hole in the daily data: permits neither direction."""
    assert feed(engine(ma={}), seq(LONG_PULLBACK)) == []


def test_no_signal_when_price_never_reaches_the_ma():
    """Same RSI shape, but the whole move stays clear of the 50 DMA band."""
    far = [(o + 20, h + 20, low + 20, c + 20) for o, h, low, c in LONG_PULLBACK]
    assert feed(engine(), seq(far)) == []


def test_no_signal_when_rsi_never_dips():
    """Reaches the average on a strong bar, so RSI stays healthy throughout."""
    no_dip = [
        (100.5, 102.0, 100.2, 101.8),
        (101.8, 103.0, 101.5, 102.8),
        (102.8, 104.0, 102.5, 103.8),
        (103.8, 105.0, 103.5, 104.8),
        (104.8, 106.0, 100.6, 105.8),   # wicks to the band, closes strong
        (105.8, 107.0, 105.5, 106.8),
    ]
    assert feed(engine(), seq(no_dip)) == []


def test_no_signal_when_rsi_dips_but_never_recovers():
    """The pullback keeps falling. Nothing turned, so nothing is bought."""
    keeps_falling = LONG_PULLBACK[:6] + [
        (101.0, 101.2, 99.5, 99.8),
        (99.8, 100.0, 98.0, 98.2),
        (98.2, 98.5, 97.0, 97.2),
    ]
    assert feed(engine(), seq(keeps_falling)) == []


def test_overbought_trigger_bar_is_refused():
    """rsi_max_at_entry exists to refuse the bar that already made the move."""
    strict = replace(PARAMS, rsi_max_at_entry=50.0)   # trigger RSI is ~57
    assert feed(engine(params=strict), seq(LONG_PULLBACK)) == []


def test_require_close_above_ma_blocks_a_weak_trigger():
    """RSI recovers, but the bar never closes back above the 50 DMA.

    Same candles as the happy path against a 50 DMA at 110: the pullback
    reaches the band and RSI turns up exactly as before, so the recovery is
    not in question — only whether price reclaimed the average.
    """
    assert feed(engine(ma=UPTREND_HIGH_MA), seq(LONG_PULLBACK)) == []

    # With the gate off, the RSI turn alone is enough.
    loose = replace(PARAMS, require_close_above_ma=False)
    assert len(feed(engine(ma=UPTREND_HIGH_MA, params=loose),
                    seq(LONG_PULLBACK))) == 1


def test_structure_break_below_the_slowest_ma_kills_the_setup():
    broken = LONG_PULLBACK[:6] + [
        (101.0, 101.5, 85.0, 86.0),     # closes under the 200 DMA at 90
        (86.0, 95.0, 85.5, 94.0),
    ]
    eng = engine()
    assert feed(eng, seq(broken)) == []
    assert any(c.reason is Invalidation.CLOSE_BEYOND_INVALIDATION
               for c in eng.closed)


def test_control_group_takes_the_setup_without_a_regime():
    """require_ma_stack=false ignores the ordering but still needs MAs to exist.

    Same universe and same warmup as the gated run, so the comparison measures
    what the stack contributes rather than widening the sample.
    """
    loose = replace(PARAMS, require_ma_stack=False)
    assert len(feed(engine(ma=TANGLED, params=loose), seq(LONG_PULLBACK))) == 1
    # But with no MAs at all there is still nothing to measure against.
    assert feed(engine(ma={}, params=loose), seq(LONG_PULLBACK)) == []


# --------------------------------------------------------------------------- #
# timing


def test_setup_expires_after_max_wait_bars():
    stall = [(101.0, 101.4, 100.6, 101.0)] * 10
    eng = engine(params=replace(PARAMS, max_wait_bars=3))
    assert feed(eng, seq(LONG_PULLBACK[:6] + stall)) == []
    assert any(c.reason is Invalidation.EXPIRED for c in eng.closed)


def test_session_end_clears_an_armed_setup():
    """Intraday means nothing is carried overnight, armed or not."""
    bars = seq(LONG_PULLBACK[:6])
    # Push the trigger bar into the NEXT session.
    next_day = bars[-1].ts + timedelta(days=1)
    o, h, low, c = LONG_PULLBACK[6]
    bars.append(Bar(ts=next_day, open=o, high=h, low=low, close=c, volume=1000.0))

    eng = engine()
    assert feed(eng, bars) == []
    assert any(c.reason is Invalidation.SESSION_END for c in eng.closed)


def test_setup_survives_the_boundary_when_carry_is_allowed():
    """The same sequence, with overnight carry on, is a trade.

    The next session must be in the MA map too, or the regime is FLAT there.
    """
    bars = seq(LONG_PULLBACK[:6])
    next_day = bars[-1].ts + timedelta(days=1)
    o, h, low, c = LONG_PULLBACK[6]
    bars.append(Bar(ts=next_day, open=o, high=h, low=low, close=c, volume=1000.0))

    ma = {SESSION: (100.0, 95.0, 90.0), next_day.date(): (100.0, 95.0, 90.0)}
    carry = replace(PARAMS, allow_overnight_carry=True)
    assert len(feed(engine(ma=ma, params=carry), bars)) == 1


def test_setup_still_waiting_at_the_bell_is_abandoned():
    """A pullback that never triggers is closed out at 15:15, not carried."""
    # Arms at 14:15 (bar 6 of the pullback), then stalls below the 50 DMA so
    # `require_close_above_ma` keeps blocking the trigger, through to 15:15.
    stall = [(99.0, 99.3, 98.8, 99.0)] * 4
    bars = seq(LONG_PULLBACK[:6] + stall,
               start=datetime(2026, 1, 5, 13, 0, tzinfo=IST))

    assert bars[-1].tod == time(15, 15)
    eng = engine()
    assert feed(eng, bars) == []
    assert any(c.reason is Invalidation.SESSION_END for c in eng.closed)


def test_does_not_arm_on_the_last_bar_of_the_session():
    """A pullback marked at 15:15 has no bar left to trigger on."""
    # The sequence is arranged so the arming bar IS the 15:15 bar.
    bars = seq(LONG_PULLBACK[:6],
               start=datetime(2026, 1, 5, 14, 0, tzinfo=IST))
    assert bars[-1].tod == time(15, 15)

    eng = engine()
    assert feed(eng, bars) == []
    assert eng.setup is None
    # And it is not counted as a pullback that failed, because it never began.
    assert eng.pullbacks_found == 0

    # With carry allowed there is a tomorrow, so the same bar does arm.
    carry = replace(PARAMS, allow_overnight_carry=True)
    eng = engine(params=carry)
    feed(eng, bars)
    assert eng.pullbacks_found == 1


# --------------------------------------------------------------------------- #
# the short side


def test_short_rally_fires_once():
    eng = engine(ma=DOWNTREND, direction=ShortDirection())
    signals = feed(eng, seq(SHORT_RALLY))

    assert len(signals) == 1
    assert signals[0].side == "SHORT"
    # The stop sits ABOVE a short, at the rally's high.
    assert signals[0].stop_ref == pytest.approx(99.5)


def test_no_short_when_the_stack_is_bullish():
    eng = engine(ma=UPTREND, direction=ShortDirection())
    assert feed(eng, seq(SHORT_RALLY)) == []


def test_rsi_thresholds_mirror_for_a_short():
    """A long's 40 is a short's 60, since RSI is symmetric about 50."""
    eng = engine(ma=DOWNTREND, direction=ShortDirection())
    assert eng._mirror(40.0) == pytest.approx(60.0)
    assert eng._mirror(70.0) == pytest.approx(30.0)
    long_eng = engine()
    assert long_eng._mirror(40.0) == pytest.approx(40.0)


# --------------------------------------------------------------------------- #
# stops


def test_atr_stop_mode_sets_an_explicit_override():
    """The override, not the swing low, becomes the stop the runner sizes on.

    Whether an ATR stop lands tighter or wider than the swing low depends on
    the volatility of the leg, so this asserts the plumbing — that the override
    is set, and that `stop_ref` reads it — rather than a direction. The two
    modes are compared on real data by running the backtest twice.
    """
    atr_stop = replace(PARAMS, stop_mode="atr", atr_period=3, atr_stop_mult=1.5)
    sig = feed(engine(params=atr_stop), seq(LONG_PULLBACK))[0]

    assert sig.setup.stop_override is not None
    assert sig.stop_ref == pytest.approx(sig.setup.stop_override)
    # A long's stop sits below the bar it was measured from.
    assert sig.stop_ref < sig.trigger_bar.close
    # And it is NOT the swing low, which is what distinguishes the two modes.
    assert sig.stop_ref != pytest.approx(100.5)


def test_atr_stop_mirrors_for_a_short():
    """A short's ATR stop sits ABOVE the trigger close."""
    atr_stop = replace(PARAMS, stop_mode="atr", atr_period=3, atr_stop_mult=1.5)
    sig = feed(engine(ma=DOWNTREND, params=atr_stop, direction=ShortDirection()),
               seq(SHORT_RALLY))[0]
    assert sig.stop_ref > sig.trigger_bar.close


def test_swing_low_mode_leaves_no_override():
    """So every other engine's behaviour is provably untouched."""
    sig = feed(engine(), seq(LONG_PULLBACK))[0]
    assert sig.setup.stop_override is None


def test_pullback_low_tracks_the_deepest_bar():
    """The stop follows the leg down rather than freezing at the arming bar."""
    deeper = LONG_PULLBACK[:6] + [
        (101.0, 101.2, 98.0, 100.5),    # a deeper low, still above the 200 DMA
        (100.5, 108.5, 100.4, 108.0),   # then the recovery
    ]
    sig = feed(engine(), seq(deeper))[0]
    assert sig.stop_ref == pytest.approx(98.0)


# --------------------------------------------------------------------------- #
# the lookahead guard — the test that matters most


def _daily(closes: list[float]) -> list[Bar]:
    start = datetime(2026, 1, 5, tzinfo=IST)
    return [
        Bar(ts=start + timedelta(days=i), open=c, high=c, low=c, close=c,
            volume=1000.0)
        for i, c in enumerate(closes)
    ]


def test_daily_ma_map_is_shifted_one_session():
    """Session D's MA must be computed from bars up to D-1 and no further.

    This is the difference between a backtest and a fantasy. With a 2-period
    SMA over closes 10, 20, 30, 40, the value in force on day 3 is mean(10, 20)
    — the average as it stood at day 2's close — not mean(20, 30).
    """
    bars = _daily([10.0, 20.0, 30.0, 40.0])
    ma_map = build_daily_ma_map(bars, periods=(2,))

    d1, d2, d3, d4 = (b.session for b in bars)
    # Day 1 has no MA at all, and day 2's MA is not usable until day 3.
    assert d1 not in ma_map
    assert d2 not in ma_map
    assert ma_map[d3] == pytest.approx((15.0,))   # mean(10, 20)
    assert ma_map[d4] == pytest.approx((25.0,))   # mean(20, 30)
    # Critically, the LAST bar's own average never governs any session.
    assert all(values != pytest.approx((35.0,)) for values in ma_map.values())


def test_no_session_appears_before_every_ma_is_formed():
    """A 200 DMA built from 30 bars must not exist at all."""
    bars = _daily([float(i) for i in range(1, 11)])
    ma_map = build_daily_ma_map(bars, periods=(2, 5))
    # The 5-period MA needs 5 bars, so the first usable session is the 7th
    # (5 bars to form, then shifted one).
    assert len(ma_map) == len(bars) - 5
    for values in ma_map.values():
        assert len(values) == 2


def test_engine_cannot_see_todays_daily_bar():
    """End to end: the engine's regime for a session comes from the map only."""
    # A stack that is bullish on the session being traded...
    eng = engine(ma={SESSION: (100.0, 95.0, 90.0)})
    assert len(feed(eng, seq(LONG_PULLBACK))) == 1
    # ...and bearish, with identical intraday bars, takes no trade. The candles
    # alone cannot produce a signal; only the daily map decides.
    eng = engine(ma={SESSION: (90.0, 95.0, 100.0)})
    assert feed(eng, seq(LONG_PULLBACK)) == []


# --------------------------------------------------------------------------- #
# the stack verdict


def test_ma_stack_verdict_reads_ordering_only():
    assert ma_stack_verdict((100.0, 95.0, 90.0)) == UP
    assert ma_stack_verdict((90.0, 95.0, 100.0)) == DOWN
    assert ma_stack_verdict((95.0, 100.0, 90.0)) == FLAT
    assert ma_stack_verdict((100.0, 100.0, 90.0)) == FLAT   # ties are not order
    assert ma_stack_verdict(None) == FLAT
    assert ma_stack_verdict(()) == FLAT
    assert ma_stack_verdict((100.0,)) == FLAT               # one MA is no stack


def test_verdict_signs_match_direction_signs():
    """The engine relies on UP == LongDirection.sign and DOWN == short's."""
    assert UP == LongDirection().sign
    assert DOWN == ShortDirection().sign
    assert FLAT not in (LongDirection().sign, ShortDirection().sign)


def test_ma_stack_handles_a_longer_stack():
    """The 20-DMA variant is a config change, not a code change."""
    assert ma_stack_verdict((110.0, 100.0, 95.0, 90.0)) == UP


# --------------------------------------------------------------------------- #
# config plumbing


def test_pullback_ma_must_be_in_the_stack():
    """A period not in the stack is a config error, not an empty result."""
    stack = DailyMaStack(UPTREND, PERIODS)
    with pytest.raises(ValueError, match="not one of the configured"):
        stack.ma(SESSION, 55)


def test_stack_accessors():
    stack = DailyMaStack(UPTREND, PERIODS)
    assert stack.ma(SESSION, 50) == pytest.approx(100.0)
    assert stack.ma(SESSION, 200) == pytest.approx(90.0)
    assert stack.slowest(SESSION) == pytest.approx(90.0)
    assert stack.verdict(SESSION) == UP
    # An unknown session is unknown, not a default.
    assert stack.values(date(2020, 1, 1)) is None
    assert stack.slowest(date(2020, 1, 1)) is None
    assert stack.verdict(date(2020, 1, 1)) == FLAT


def test_params_reject_an_unknown_stop_mode():
    class Cfg:
        def get(self, key, default=None):
            return "trailing" if key == "rsi_ma.stop_mode" else default

    with pytest.raises(ValueError, match="Unknown rsi_ma.stop_mode"):
        RsiMaParams.from_config(Cfg())


def test_build_daily_ma_map_rejects_empty_periods():
    with pytest.raises(ValueError, match="must not be empty"):
        build_daily_ma_map(_daily([1.0, 2.0]), periods=())
