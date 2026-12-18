"""Inside-bar breakout: box detection, activation timing and the break."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from llreclaim.backtest.costs import CostModel
from llreclaim.backtest.runner import BacktestRunner, ExitReason, RunnerParams
from llreclaim.bars import IST, Bar
from llreclaim.engine.inside_bar import (
    InsideBarEngine,
    InsideBarParams,
    InsideBox,
    build_boxes,
    is_inside,
)
from llreclaim.engine.state_machine import EngineParams
from llreclaim.indicators.trend import NoTrendFilter

from .conftest import seq


def htf(specs, start=datetime(2026, 1, 5, 9, 15, tzinfo=IST), minutes=60):
    return seq(specs, start=start, minutes=minutes)


def daily(specs, start=datetime(2026, 1, 5, 0, 0, tzinfo=IST)):
    return [Bar(ts=start + timedelta(days=i), open=o, high=h, low=low,
                close=c, volume=1000.0)
            for i, (o, h, low, c) in enumerate(specs)]


# --------------------------------------------------------------------------- #
# detection


def test_inside_bar_needs_both_extremes_contained():
    outer = Bar(ts=None, open=100, high=110, low=90, close=105, volume=1)
    inner = Bar(ts=None, open=100, high=108, low=92, close=103, volume=1)
    assert is_inside(outer, inner)


def test_equal_high_is_not_inside():
    """Strict on both sides: a bar matching the high has not contracted."""
    outer = Bar(ts=None, open=100, high=110, low=90, close=105, volume=1)
    same_high = Bar(ts=None, open=100, high=110, low=92, close=103, volume=1)
    assert not is_inside(outer, same_high)


def test_engulfing_bar_is_not_inside():
    outer = Bar(ts=None, open=100, high=110, low=90, close=105, volume=1)
    bigger = Bar(ts=None, open=100, high=115, low=85, close=103, volume=1)
    assert not is_inside(outer, bigger)


def test_build_boxes_finds_only_the_inside_bars():
    bars = htf([
        (100, 110, 90, 105),      # 0 reference
        (105, 108, 92, 100),      # 1 INSIDE
        (100, 120, 80, 115),      # 2 engulfs
        (115, 118, 85, 90),       # 3 inside of 2
        (90, 130, 70, 120),       # 4 engulfs
    ])
    boxes = build_boxes(bars, "60m")
    assert [b.bar.ts for b in boxes] == [bars[1].ts, bars[3].ts]
    assert boxes[0].high == 108 and boxes[0].low == 92


def test_intraday_boxes_do_not_span_the_overnight_gap():
    """A quiet open inside a quiet close is not a coil.

    On 15m the first bar of a session would otherwise be compared with the
    previous session's last bar, across a gap where no trading happened.
    Nobody reading a chart would mark that as an inside bar.
    """
    last_of_day = Bar(ts=datetime(2026, 1, 5, 15, 15, tzinfo=IST),
                      open=100, high=110, low=90, close=105, volume=1000.0)
    first_of_next = Bar(ts=datetime(2026, 1, 6, 9, 15, tzinfo=IST),
                        open=100, high=108, low=92, close=103, volume=1000.0)

    assert is_inside(last_of_day, first_of_next)          # geometrically, yes
    assert build_boxes([last_of_day, first_of_next], "15m") == []


def test_daily_boxes_must_span_sessions():
    """Consecutive daily bars are always different sessions, so the rule is off."""
    bars = daily([(100, 110, 90, 105), (105, 108, 92, 100)])
    assert len(build_boxes(bars, "1d")) == 1


def test_same_session_rule_can_be_overridden():
    last_of_day = Bar(ts=datetime(2026, 1, 5, 15, 15, tzinfo=IST),
                      open=100, high=110, low=90, close=105, volume=1000.0)
    first_of_next = Bar(ts=datetime(2026, 1, 6, 9, 15, tzinfo=IST),
                        open=100, high=108, low=92, close=103, volume=1000.0)
    boxes = build_boxes([last_of_day, first_of_next], "15m",
                        require_same_session=False)
    assert len(boxes) == 1


def test_range_filter_excludes_boxes_that_are_too_wide_or_thin():
    bars = htf([
        (100, 110, 90, 105),
        (105, 108, 92, 100),       # ~16% range
    ])
    assert build_boxes(bars, "60m", min_range_pct=20.0) == []
    assert build_boxes(bars, "60m", max_range_pct=5.0) == []
    assert len(build_boxes(bars, "60m", min_range_pct=1.0, max_range_pct=50.0)) == 1


# --------------------------------------------------------------------------- #
# activation timing — the circularity guard


def test_an_hourly_box_activates_only_after_its_own_bar_closes():
    """Its own constituents are inside it by construction.

    A 60m bar stamped 09:15 covers 09:15-10:15, and the 15m bars inside that
    hour cannot break it — they are what defined its high and low. Watching
    them would manufacture signals out of arithmetic.
    """
    bars = htf([(100, 110, 90, 105), (105, 108, 92, 100)])
    box = build_boxes(bars, "60m")[0]
    assert box.bar.ts == datetime(2026, 1, 5, 10, 15, tzinfo=IST)
    assert box.active_from == datetime(2026, 1, 5, 11, 15, tzinfo=IST)


def test_a_daily_box_activates_on_the_following_session():
    bars = daily([(100, 110, 90, 105), (105, 108, 92, 100)])
    box = build_boxes(bars, "1d")[0]
    # The inside bar is 2026-01-06; it may only be traded from the 7th.
    assert box.bar.session.day == 6
    assert box.active_from > datetime(2026, 1, 6, 23, 59, tzinfo=IST)
    assert box.active_from <= datetime(2026, 1, 7, 0, 1, tzinfo=IST)


# --------------------------------------------------------------------------- #
# breaking out


def box_at(high=108.0, low=92.0, active_from=None) -> InsideBox:
    bar = Bar(ts=datetime(2026, 1, 5, 10, 15, tzinfo=IST),
              open=100, high=high, low=low, close=100, volume=1000.0)
    return InsideBox(bar=bar, active_from=active_from
                     or datetime(2026, 1, 5, 11, 15, tzinfo=IST))


def ltf(specs, start=datetime(2026, 1, 5, 11, 15, tzinfo=IST)):
    return seq(specs, start=start, minutes=15)


def run_engine(bars, box=None, **kw):
    eng = InsideBarEngine("TEST", [box or box_at()], InsideBarParams(**kw))
    return [s for s in (eng.on_bar(b) for b in bars) if s is not None], eng


def test_close_above_the_box_goes_long():
    bars = ltf([
        (100, 105, 98, 102),      # inside
        (102, 107, 100, 106),     # inside
        (106, 112, 105, 111),     # closes ABOVE 108
    ])
    signals, _ = run_engine(bars)

    assert len(signals) == 1
    sig = signals[0]
    assert sig.side == "LONG"
    assert sig.setup.trigger_level == 108.0
    assert sig.stop_ref == 92.0, "a long's stop is the box LOW"
    assert sig.trigger_bar.ts == bars[2].ts


def test_close_below_the_box_goes_short():
    bars = ltf([
        (100, 105, 98, 102),
        (102, 104, 95, 96),
        (96, 97, 88, 89),         # closes BELOW 92
    ])
    signals, _ = run_engine(bars)

    assert len(signals) == 1
    sig = signals[0]
    assert sig.side == "SHORT"
    assert sig.setup.trigger_level == 92.0
    assert sig.stop_ref == 108.0, "a short's stop is the box HIGH"


def test_staying_inside_produces_nothing():
    bars = ltf([(100, 105, 98, 102)] * 5)
    signals, _ = run_engine(bars)
    assert signals == []


def test_only_one_trade_per_box():
    bars = ltf([
        (100, 105, 98, 102),
        (106, 112, 105, 111),     # breaks up
        (111, 99, 88, 89),        # would break down; box is spent
    ])
    signals, _ = run_engine(bars)
    assert len(signals) == 1


def test_box_expires_after_the_wait_limit():
    bars = ltf([(100, 105, 98, 102)] * 6 + [(102, 112, 101, 111)])
    signals, eng = run_engine(bars, max_wait_bars=3)
    assert signals == []
    assert eng.boxes_expired == 1


def test_a_bar_piercing_both_sides_resolves_nothing():
    """Which edge broke first is unknowable from one bar, so neither counts."""
    bars = ltf([(100, 115, 85, 100)])
    signals, _ = run_engine(bars, breakout_trigger="touch")
    assert signals == []


def test_wicks_outside_may_be_required_to_kill_the_box():
    bars = ltf([
        (100, 109, 98, 102),      # wick above 108, closes inside
        (102, 112, 101, 111),     # would break up
    ])
    strict, _ = run_engine(bars, require_wicks_inside=True)
    loose, _ = run_engine(bars, require_wicks_inside=False)

    assert strict == []
    assert len(loose) == 1


def test_touch_trigger_fires_on_the_wick():
    bars = ltf([(100, 109, 98, 102)])        # high 109 > 108, close inside
    on_touch, _ = run_engine(bars, breakout_trigger="touch")
    on_close, _ = run_engine(bars, breakout_trigger="close")

    assert len(on_touch) == 1
    assert on_close == []


def test_direction_filters_suppress_the_unwanted_side():
    up = ltf([(106, 112, 105, 111)])
    down = ltf([(96, 97, 88, 89)])

    assert run_engine(up, allow_long=False)[0] == []
    assert len(run_engine(up, allow_short=False)[0]) == 1
    assert run_engine(down, allow_short=False)[0] == []
    assert len(run_engine(down, allow_long=False)[0]) == 1


def test_box_does_not_survive_into_the_next_session():
    bars = ltf([(100, 105, 98, 102)])
    tomorrow = ltf([(102, 112, 101, 111)],
                   start=datetime(2026, 1, 6, 9, 15, tzinfo=IST))
    signals, _ = run_engine(bars + tomorrow)
    assert signals == [], "a pending breakout leaked overnight"


def test_bars_before_activation_are_ignored():
    """Guards the circularity: the box's own hour must not trade it."""
    early = ltf([(100, 115, 85, 112)],      # would break, but too early
                start=datetime(2026, 1, 5, 10, 30, tzinfo=IST))
    signals, _ = run_engine(early)
    assert signals == []


# --------------------------------------------------------------------------- #
# the runner books it like any other trade


def _runner(**kw) -> BacktestRunner:
    kw.setdefault("max_risk_pct", 50.0)
    kw.setdefault("min_risk_pct", 0.0)
    params = RunnerParams(capital_inr=1_000_000.0, risk_per_trade_pct=1.0,
                          max_bar_volume_pct=100.0, min_price_inr=0.0, **kw)
    return BacktestRunner(params, CostModel(slippage_pct=0.0),
                          EngineParams(pivot_strength=1))


def test_long_breakout_targets_two_to_one():
    bars = ltf([
        (100, 105, 98, 102),
        (106, 112, 105, 111),     # break up, signal here
        (111, 112, 110, 111),     # entry at this open
        (111, 150, 110, 149),     # runs to target
    ])
    eng = InsideBarEngine("TEST", [box_at()], InsideBarParams())
    result = _runner().run("TEST", bars, engine=eng)

    assert len(result.trades) == 1
    t = result.trades[0]
    assert t.side == "LONG"
    # entry 111, stop 92 (less buffer) -> target = entry + 2 * risk
    assert t.realised_target_r == pytest.approx(2.0)
    assert t.exit_reason is ExitReason.TARGET
    assert t.net_r > 1.9


def test_short_breakout_is_booked_the_other_way():
    bars = ltf([
        (100, 105, 98, 102),
        (96, 97, 88, 89),         # break down
        (89, 90, 88, 89),         # entry at this open
        (89, 90, 50, 51),         # runs to target
    ])
    eng = InsideBarEngine("TEST", [box_at()], InsideBarParams())
    result = _runner().run("TEST", bars, engine=eng)

    t = result.trades[0]
    assert t.side == "SHORT"
    assert t.stop > t.entry_price and t.target < t.entry_price
    assert t.exit_reason is ExitReason.TARGET


def test_entry_is_the_bar_after_the_break():
    bars = ltf([
        (100, 105, 98, 102),
        (106, 112, 105, 111),     # break
        (120, 121, 119, 120),     # gap up; this open is the fill
        (120, 160, 119, 159),
    ])
    eng = InsideBarEngine("TEST", [box_at()], InsideBarParams())
    t = _runner().run("TEST", bars, engine=eng).trades[0]

    assert t.entry_ts == bars[2].ts
    assert t.raw_entry == 120.0


def test_params_from_config():
    class FakeCfg:
        def get(self, key, default=None):
            return {"inside_bar.max_wait_bars": 5,
                    "inside_bar.breakout_trigger": "touch",
                    "inside_bar.require_wicks_inside": True}.get(key, default)

    p = InsideBarParams.from_config(FakeCfg())
    assert p.max_wait_bars == 5
    assert p.breakout_trigger == "touch"
    assert p.require_wicks_inside is True
    assert replace(p, allow_short=False).allow_long is True
