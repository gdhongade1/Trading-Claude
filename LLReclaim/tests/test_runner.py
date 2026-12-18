"""Fill timing, intrabar ambiguity, square-off and sizing.

These are the rules that decide whether a backtest number means anything.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, time, timedelta

import pytest

from llreclaim.backtest.costs import CostModel
from llreclaim.backtest.runner import (
    BacktestRunner,
    TradingWindow,
    _windows_from_config,
    ExitReason,
    RunnerParams,
    SkipReason,
    Trade,
    apply_portfolio_constraints,
)
from llreclaim.bars import IST
from llreclaim.engine.state_machine import EngineParams
from llreclaim.indicators.trend import NoTrendFilter

from .conftest import HAPPY_PATH, seq

NO_SLIP = CostModel(slippage_pct=0.0)


def runner(**kw) -> BacktestRunner:
    # HAPPY_PATH's LL low sits ~8% under the entry, so the production
    # max_risk_pct of 2% would refuse every trade here. Widened so each test
    # exercises its own subject; the risk gates have dedicated tests below.
    kw.setdefault("max_risk_pct", 50.0)
    kw.setdefault("min_risk_pct", 0.0)
    params = RunnerParams(
        capital_inr=1_000_000.0,
        risk_per_trade_pct=1.0,
        max_bar_volume_pct=100.0,     # sizing not the subject unless tested
        min_price_inr=0.0,
        **kw,
    )
    return BacktestRunner(params, NO_SLIP, EngineParams(pivot_strength=1))


def run(bars, **kw):
    return runner(**kw).run("TEST", bars, NoTrendFilter())


# --------------------------------------------------------------------------- #
# fill timing


def test_entry_is_the_bar_after_the_signal_not_the_trigger_close():
    """The single most common way a backtest invents an edge."""
    path = list(HAPPY_PATH)
    path.append((120.0, 121.0, 119.0, 120.0))     # a big gap up after the trigger
    bars = seq(path)

    result = run(bars)
    assert len(result.trades) == 1
    trade = result.trades[0]

    # The trigger printed on bar 8 closing at 99. The fill is bar 9's OPEN.
    assert trade.entry_ts == bars[9].ts
    assert trade.raw_entry == bars[9].open == 120.0
    assert trade.entry_ts != bars[8].ts


def test_signal_on_the_final_bar_cannot_be_filled():
    result = run(seq(HAPPY_PATH))
    assert result.signals == 1
    assert result.trades == []
    assert result.skipped[SkipReason.NO_NEXT_BAR.value] == 1


def test_entry_after_the_cutoff_is_refused():
    """Late setups are not traded: a position needs room before square-off."""
    # Start at noon so the fill bar lands at 14:15, past a 13:00 cutoff, while
    # every bar stays inside the session (the engine kills setups at 15:15).
    noon = datetime(2026, 1, 5, 12, 0, tzinfo=IST)
    bars = seq(HAPPY_PATH + [(99.0, 100.0, 98.0, 99.5)], start=noon)
    result = run(bars, entry_cutoff=time(13, 0))

    assert bars[9].tod == time(14, 15)
    assert result.signals == 1
    assert result.trades == []
    assert result.skipped[SkipReason.AFTER_CUTOFF.value] == 1


def test_a_gap_through_the_stop_is_not_traded():
    path = list(HAPPY_PATH)
    path.append((85.0, 86.0, 84.0, 85.0))     # opens below the 92 stop
    result = run(seq(path))
    assert result.trades == []
    assert result.skipped[SkipReason.GAPPED_THROUGH_STOP.value] == 1


# --------------------------------------------------------------------------- #
# exits


def _entered(extra_bars, **kw):
    """HAPPY_PATH, then an entry bar, then whatever the test wants."""
    path = list(HAPPY_PATH) + [(100.0, 100.5, 99.5, 100.0)] + extra_bars
    return run(seq(path), **kw)


def test_target_exit():
    # entry 100, stop 92*(1-0.001)=91.908, risk 8.092, target at 2R = 116.18
    result = _entered([(100.0, 117.0, 100.0, 116.0)], stop_buffer_pct=0.10, target_r=2.0)
    trade = result.trades[0]
    assert trade.exit_reason is ExitReason.TARGET
    assert trade.net_r > 1.9


def test_stop_exit():
    result = _entered([(100.0, 100.5, 90.0, 91.0)], stop_buffer_pct=0.10)
    trade = result.trades[0]
    assert trade.exit_reason is ExitReason.STOP
    assert trade.net_r < -0.99


def test_squareoff_closes_the_position_at_the_bell():
    """Intraday means flat by the close, profit or not."""
    # Drift for many bars without touching stop or target.
    drift = [(100.0, 100.5, 99.5, 100.0)] * 40
    result = _entered(drift, squareoff=time(15, 15))

    trade = result.trades[0]
    assert trade.exit_reason is ExitReason.SQUAREOFF
    assert trade.exit_ts.astimezone(IST).time() == time(15, 15)


def test_no_position_survives_the_end_of_the_series():
    result = _entered([(100.0, 100.5, 99.5, 100.0)] * 3)
    assert all(t.exit_reason is not None for t in result.trades)
    assert all(t.exit_ts is not None for t in result.trades)


# --------------------------------------------------------------------------- #
# intrabar ambiguity — the honest-uncertainty rule


AMBIGUOUS_BAR = [(100.0, 130.0, 80.0, 100.0)]     # spans stop AND target


def test_ambiguous_bar_defaults_to_the_pessimistic_stop():
    result = _entered(AMBIGUOUS_BAR, intrabar_ambiguity="stop_first")
    trade = result.trades[0]
    assert trade.ambiguous_bar is True
    assert trade.exit_reason is ExitReason.STOP


def test_ambiguous_bar_can_be_resolved_optimistically():
    result = _entered(AMBIGUOUS_BAR, intrabar_ambiguity="target_first")
    trade = result.trades[0]
    assert trade.ambiguous_bar is True
    assert trade.exit_reason is ExitReason.TARGET


def test_ambiguous_bar_can_be_resolved_at_the_close():
    result = _entered(AMBIGUOUS_BAR, intrabar_ambiguity="skip")
    trade = result.trades[0]
    assert trade.exit_reason is ExitReason.AMBIGUOUS


def test_ambiguity_is_always_flagged_whatever_the_policy():
    """The count must survive into the report; it is an assumption, not a fact."""
    for policy in ("stop_first", "target_first", "skip"):
        result = _entered(AMBIGUOUS_BAR, intrabar_ambiguity=policy)
        assert result.trades[0].ambiguous_bar is True, policy


# --------------------------------------------------------------------------- #
# gaps — only reachable when positions are held overnight


def test_gap_through_the_stop_fills_at_the_open_not_the_stop():
    """A stop cannot execute across a gap.

    Entry 100, stop ~91.9. The next bar OPENS at 85. Filling at 91.9 would
    claim a price that never traded and would understate the loss by most of
    an R. This is the single largest difference between a real swing result
    and a flattering one.
    """
    result = _entered([(85.0, 86.0, 84.0, 85.5)], stop_buffer_pct=0.10)
    trade = result.trades[0]

    assert trade.exit_reason is ExitReason.GAP_STOP
    assert trade.gapped is True
    assert trade.raw_exit == 85.0            # the open, not the stop
    assert trade.net_r < -1.5, "a gap must be able to lose more than 1R"


def test_gap_through_the_target_also_fills_at_the_open():
    """Gaps cut both ways, and the favourable one must be modelled too."""
    result = _entered([(130.0, 131.0, 129.0, 130.5)], stop_buffer_pct=0.10)
    trade = result.trades[0]

    assert trade.exit_reason is ExitReason.GAP_TARGET
    assert trade.gapped is True
    assert trade.raw_exit == 130.0
    assert trade.net_r > 2.0


def test_an_ordinary_bar_is_not_flagged_as_a_gap():
    result = _entered([(100.0, 100.5, 90.0, 91.0)], stop_buffer_pct=0.10)
    trade = result.trades[0]
    assert trade.exit_reason is ExitReason.STOP
    assert trade.gapped is False
    assert trade.raw_exit == trade.stop


# --------------------------------------------------------------------------- #
# swing mode: no bell, so a time cap must end the trade


def test_max_hold_closes_a_position_with_no_squareoff():
    drift = [(100.0, 100.5, 99.5, 100.0)] * 20
    result = _entered(drift, squareoff=None, entry_cutoff=None, max_hold_bars=5)

    trade = result.trades[0]
    assert trade.exit_reason is ExitReason.MAX_HOLD
    assert trade.bars_held == 5


def test_without_squareoff_or_cap_a_trade_rides_to_the_end_of_the_data():
    drift = [(100.0, 100.5, 99.5, 100.0)] * 20
    result = _entered(drift, squareoff=None, entry_cutoff=None, max_hold_bars=0)

    trade = result.trades[0]
    assert trade.exit_reason is ExitReason.SQUAREOFF   # forced at series end
    assert trade.bars_held == 20


def test_disabling_the_cutoff_allows_a_late_entry():
    noon = datetime(2026, 1, 5, 12, 0, tzinfo=IST)
    bars = seq(HAPPY_PATH + [(99.0, 100.0, 98.0, 99.5)], start=noon)
    result = run(bars, entry_cutoff=None, squareoff=None)
    assert len(result.trades) == 1
    assert SkipReason.AFTER_CUTOFF.value not in result.skipped


# --------------------------------------------------------------------------- #
# session windows (UTC) — for 24-hour markets with no bell


def test_window_contains_within_the_day():
    w = TradingWindow.parse("07:00-21:00")
    assert w.contains(time(7, 0))
    assert w.contains(time(15, 30))
    assert not w.contains(time(6, 59))
    assert not w.contains(time(21, 0)), "end is exclusive"


def test_window_wrapping_midnight():
    """Sydney and the like genuinely span the UTC date line."""
    w = TradingWindow.parse("21:00-06:00")
    assert w.contains(time(23, 0))
    assert w.contains(time(2, 0))
    assert not w.contains(time(12, 0))


def test_malformed_window_is_rejected():
    with pytest.raises(ValueError, match="HH:MM-HH:MM"):
        TradingWindow.parse("london")


def test_entries_outside_the_window_are_refused():
    """The fill bar lands at 11:30 IST = 06:00 UTC, before London opens."""
    bars = seq(list(HAPPY_PATH) + [(100.0, 100.5, 99.5, 100.0)])
    assert bars[9].ts.astimezone(UTC).time() == time(6, 0)

    result = run(bars, session_windows=(TradingWindow.parse("07:00-21:00"),))
    assert result.trades == []
    assert result.skipped[SkipReason.OUTSIDE_SESSION.value] == 1


def test_entries_inside_the_window_are_allowed():
    bars = seq(list(HAPPY_PATH) + [(100.0, 100.5, 99.5, 100.0)])
    result = run(bars, session_windows=(TradingWindow.parse("00:00-23:59"),))
    assert len(result.trades) == 1


def test_no_windows_means_trade_all_hours():
    bars = seq(list(HAPPY_PATH) + [(100.0, 100.5, 99.5, 100.0)])
    assert len(run(bars, session_windows=()).trades) == 1


def test_session_preset_names_resolve():
    class FakeCfg:
        def __init__(self, v):
            self.v = v

        def get(self, key, default=None):
            return self.v if key == "session.trading_windows" else default

    assert _windows_from_config(FakeCfg("london_ny")) == (
        TradingWindow.parse("07:00-21:00"),)
    assert _windows_from_config(FakeCfg("all")) == ()
    assert _windows_from_config(FakeCfg(["07:00-16:00", "12:00-21:00"])) == (
        TradingWindow.parse("07:00-16:00"), TradingWindow.parse("12:00-21:00"))


# --------------------------------------------------------------------------- #
# target modes


def test_percent_target_is_a_fixed_move_from_entry():
    """Entry 100 with a 1% target exits at 101, whatever the stop distance."""
    result = _entered([(100.0, 102.0, 99.9, 101.5)],
                      target_mode="percent", target_pct=1.0)
    trade = result.trades[0]

    assert trade.target == pytest.approx(101.0)
    assert trade.exit_reason is ExitReason.TARGET


def test_percent_target_decouples_reward_from_risk():
    """The trade-off that makes a small fixed target dangerous.

    Entry 100, stop ~91.9, so risk is ~8.1 per share. A 1% target is 1.0 per
    share: 0.12 R, needing an ~89% win rate before costs. `realised_target_r`
    has to surface that rather than leave it implicit.
    """
    result = _entered([(100.0, 100.5, 99.5, 100.0)],
                      target_mode="percent", target_pct=1.0)
    trade = result.trades[0]

    assert trade.realised_target_r == pytest.approx(0.1236, abs=1e-3)
    assert trade.realised_target_r < 1.0


def test_r_multiple_target_keeps_reward_risk_constant():
    result = _entered([(100.0, 100.5, 99.5, 100.0)],
                      target_mode="r_multiple", target_r=2.0)
    assert result.trades[0].realised_target_r == pytest.approx(2.0)


def test_unknown_target_mode_is_rejected_not_silently_substituted():
    """A typo in settings.yaml must not yield a plausible-looking report."""
    with pytest.raises(ValueError, match="Unknown risk.target_mode"):
        _entered([(100.0, 100.5, 99.5, 100.0)], target_mode="atr_trail")


# --------------------------------------------------------------------------- #
# sizing


def test_position_size_follows_the_risk_budget():
    """1% of Rs 10 lakh = Rs 10,000 risk, over ~8.09 of risk per share."""
    bars = seq(list(HAPPY_PATH) + [(100.0, 100.5, 99.5, 100.0)])
    # Deep volume on the fill bar so the liquidity cap cannot be what binds.
    bars[9] = replace(bars[9], volume=10_000_000.0)

    result = run(bars, stop_buffer_pct=0.10)
    trade = result.trades[0]

    expected = int(10_000 / (trade.entry_price - trade.stop))
    assert trade.shares == expected
    assert trade.risk_inr == pytest.approx(10_000, rel=0.01)


def test_size_is_capped_by_the_bars_own_volume():
    """A backtest must not fill more than the book could absorb."""
    r = BacktestRunner(
        RunnerParams(capital_inr=1_000_000.0, risk_per_trade_pct=1.0,
                     max_bar_volume_pct=1.0, min_price_inr=0.0,
                     max_risk_pct=50.0, min_risk_pct=0.0),
        NO_SLIP, EngineParams(pivot_strength=1))
    bars = seq(list(HAPPY_PATH) + [(100.0, 100.5, 99.5, 100.0)] * 3)
    # Entry bar carries only 500 shares of volume; 1% of that is 5.
    bars[9] = replace(bars[9], volume=500.0)

    result = r.run("TEST", bars, NoTrendFilter())
    assert result.trades[0].shares == 5


def test_risk_wider_than_the_limit_is_refused():
    result = _entered([(100.0, 100.5, 99.5, 100.0)], max_risk_pct=1.0)
    assert result.trades == []
    assert result.skipped[SkipReason.RISK_TOO_WIDE.value] == 1


def test_risk_tighter_than_the_limit_is_refused():
    result = _entered([(100.0, 100.5, 99.5, 100.0)], min_risk_pct=50.0)
    assert result.trades == []
    assert result.skipped[SkipReason.RISK_TOO_TIGHT.value] == 1


# --------------------------------------------------------------------------- #
# costs are actually charged


def test_costs_are_deducted_from_gross():
    costed = BacktestRunner(
        RunnerParams(capital_inr=1_000_000.0, risk_per_trade_pct=1.0,
                     max_bar_volume_pct=100.0, min_price_inr=0.0,
                     max_risk_pct=50.0, min_risk_pct=0.0),
        CostModel(), EngineParams(pivot_strength=1))
    path = list(HAPPY_PATH) + [(100.0, 100.5, 99.5, 100.0),
                               (100.0, 117.0, 100.0, 116.0)]
    result = costed.run("TEST", seq(path), NoTrendFilter())
    trade = result.trades[0]

    assert trade.costs_inr > 0
    assert trade.net_inr == pytest.approx(trade.gross_inr - trade.costs_inr)
    assert trade.net_inr < trade.gross_inr


# --------------------------------------------------------------------------- #
# portfolio constraints


def _trade(symbol: str, start_h: int, end_h: int) -> Trade:
    base = datetime(2026, 1, 5, tzinfo=IST)
    t = Trade(symbol=symbol, entry_ts=base + timedelta(hours=start_h),
              entry_price=100.0, raw_entry=100.0, stop=95.0, target=110.0, shares=10)
    t.exit_ts = base + timedelta(hours=end_h)
    return t


def test_portfolio_cap_drops_overlapping_trades():
    trades = [_trade("A", 10, 14), _trade("B", 11, 13), _trade("C", 12, 13)]
    kept = apply_portfolio_constraints(trades, max_positions=2)
    assert [t.symbol for t in kept] == ["A", "B"]


def test_portfolio_cap_frees_a_slot_when_a_trade_closes():
    trades = [_trade("A", 10, 11), _trade("B", 12, 13)]
    kept = apply_portfolio_constraints(trades, max_positions=1)
    assert [t.symbol for t in kept] == ["A", "B"]


def test_zero_cap_means_unconstrained():
    trades = [_trade("A", 10, 14), _trade("B", 11, 13)]
    assert len(apply_portfolio_constraints(trades, 0)) == 2


# --------------------------------------------------------------------------- #
# statistical power — the guard against an exciting twelve-trade result


def _synthetic(n: int, r_each: float):
    """n closed trades each returning exactly `r_each`, plus a little noise."""
    from llreclaim.backtest.runner import Trade
    base = datetime(2026, 1, 5, tzinfo=IST)
    out = []
    for i in range(n):
        t = Trade(symbol="T", entry_ts=base + timedelta(hours=i),
                  entry_price=100.0, raw_entry=100.0, stop=90.0,
                  target=120.0, shares=1)
        t.exit_ts = base + timedelta(hours=i + 1)
        t.exit_price = 100.0
        # net_r derives from net_inr / risk_inr; risk is 10 per share, 1 share
        t.net_inr = (r_each + (0.5 if i % 2 else -0.5)) * 10.0
        out.append(t)
    return out


def test_small_samples_are_flagged_underpowered():
    """PF on a dozen trades tells you nothing, and the report must say so."""
    from llreclaim.backtest.metrics import compute, verdict
    s = compute(_synthetic(12, 1.0))
    assert s.trades == 12
    assert "UNDERPOWERED" in verdict(s)


def test_large_but_noisy_samples_are_inconclusive():
    from llreclaim.backtest.metrics import compute, verdict
    s = compute(_synthetic(400, 0.0))
    assert verdict(s) == "INCONCLUSIVE"


def test_a_large_consistent_edge_is_called_profitable():
    from llreclaim.backtest.metrics import compute, verdict
    s = compute(_synthetic(400, 1.0))
    assert s.t_stat > 2
    assert verdict(s) == "PROFITABLE"


def test_a_large_consistent_loss_is_called_unprofitable():
    from llreclaim.backtest.metrics import compute, verdict
    s = compute(_synthetic(400, -1.0))
    assert verdict(s) == "UNPROFITABLE"


def test_standard_error_shrinks_with_sample_size():
    from llreclaim.backtest.metrics import compute
    small = compute(_synthetic(25, 0.5))
    large = compute(_synthetic(2500, 0.5))
    assert large.expectancy_se < small.expectancy_se
    assert large.expectancy_se == pytest.approx(small.expectancy_se / 10, rel=0.2)
