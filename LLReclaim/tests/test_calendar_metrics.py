"""Calendar-time metrics, against hand-computed values.

Every expected number here is worked out by hand in the test, not copied from a
run of the code. A metrics module that is merely self-consistent will happily
report a confident CAGR that is wrong by a factor of the sample length.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from llreclaim.backtest import calendar_metrics as cm
from llreclaim.backtest.runner import ExitReason, Trade
from llreclaim.bars import IST

CAP = 1_000_000.0


def mk(net_inr: float, *, entry: str, exit_: str | None = None,
       symbol: str = "AAA", risk: float = 10_000.0) -> Trade:
    """A closed trade with a chosen P&L, entry date and exit date.

    `shares` and `stop` are set so `risk_inr` equals `risk`, which makes
    `net_r` predictable: net_r = net_inr / risk.
    """
    e = datetime.fromisoformat(entry).replace(tzinfo=IST)
    x = datetime.fromisoformat(exit_).replace(tzinfo=IST) if exit_ else None
    t = Trade(symbol=symbol, entry_ts=e, entry_price=100.0, raw_entry=100.0,
              stop=90.0, target=120.0, shares=int(risk / 10.0))
    t.exit_ts = x
    t.net_inr = net_inr
    t.gross_inr = net_inr
    t.exit_reason = ExitReason.TARGET if net_inr > 0 else ExitReason.STOP
    return t


# --------------------------------------------------------------------------- #
# daily_pnl


def test_daily_pnl_is_percent_of_starting_capital():
    trades = [mk(10_000, entry="2024-01-01", exit_="2024-01-05")]
    pnl = cm.daily_pnl(trades, CAP)
    assert pnl == {datetime.fromisoformat("2024-01-05").date(): pytest.approx(1.0)}


def test_daily_pnl_sums_same_day_exits():
    trades = [mk(10_000, entry="2024-01-01", exit_="2024-01-05"),
              mk(5_000, entry="2024-01-02", exit_="2024-01-05")]
    pnl = cm.daily_pnl(trades, CAP)
    assert pnl[datetime.fromisoformat("2024-01-05").date()] == pytest.approx(1.5)


def test_daily_pnl_ignores_open_trades():
    """An unclosed position has realised nothing, so it contributes nothing."""
    trades = [mk(99_999, entry="2024-01-01", exit_=None)]
    assert cm.daily_pnl(trades, CAP) == {}


def test_daily_pnl_rejects_zero_capital():
    with pytest.raises(ValueError, match="capital_inr must be positive"):
        cm.daily_pnl([mk(1.0, entry="2024-01-01", exit_="2024-01-02")], 0.0)


# --------------------------------------------------------------------------- #
# returns


def test_total_and_annual_return():
    """+10% over exactly two years = +5%/yr simple."""
    trades = [mk(50_000, entry="2024-01-01", exit_="2024-01-02"),
              mk(50_000, entry="2025-12-01", exit_="2026-01-01")]
    s = cm.compute(trades, CAP)
    # span is 2024-01-02 .. 2026-01-01, which is 730 days
    assert s.total_return_pct == pytest.approx(10.0)
    assert s.years == pytest.approx(730 / 365.25, abs=1e-6)
    assert s.annual_return_pct == pytest.approx(10.0 / (730 / 365.25))


def test_cagr_compounds_rather_than_averages():
    """+100% over 2 years is +41.4% CAGR, not +50%."""
    trades = [mk(1.0, entry="2024-01-01", exit_="2024-01-01"),
              mk(1_000_000, entry="2025-12-01", exit_="2025-12-31")]
    s = cm.compute(trades, CAP)
    yrs = s.years
    expected = ((1.0 + s.total_return_pct / 100.0) ** (1 / yrs) - 1) * 100
    assert s.cagr_pct == pytest.approx(expected)
    # And it is below the simple figure, which is the whole point.
    assert s.cagr_pct < s.annual_return_pct


def test_cagr_is_zero_when_capital_is_wiped_out():
    """A loss beyond 100% has no real compound rate; report 0, not a crash."""
    trades = [mk(-1_500_000, entry="2024-01-01", exit_="2025-01-01")]
    s = cm.compute(trades, CAP)
    assert s.total_return_pct == pytest.approx(-150.0)
    assert s.cagr_pct == 0.0


# --------------------------------------------------------------------------- #
# the daily distribution — the "1% a day" question


def test_days_above_one_percent():
    trades = [
        mk(20_000, entry="2024-01-01", exit_="2024-01-02"),   # +2.0%
        mk(10_000, entry="2024-01-01", exit_="2024-01-03"),   # +1.0% (inclusive)
        mk(5_000, entry="2024-01-01", exit_="2024-01-04"),    # +0.5%
        mk(-30_000, entry="2024-01-01", exit_="2024-01-05"),  # -3.0%
    ]
    s = cm.compute(trades, CAP)
    assert s.active_days == 4
    assert s.days_above_1pct == 2                       # +2.0 and +1.0
    assert s.pct_days_above_1pct == pytest.approx(50.0)
    assert s.pct_days_negative == pytest.approx(25.0)
    assert s.best_day_pct == pytest.approx(2.0)
    assert s.worst_day_pct == pytest.approx(-3.0)


def test_mean_and_median_day():
    trades = [mk(v, entry="2024-01-01", exit_=f"2024-01-0{i + 2}")
              for i, v in enumerate([10_000, 20_000, -30_000])]
    s = cm.compute(trades, CAP)
    assert s.mean_day_pct == pytest.approx(0.0)
    assert s.median_day_pct == pytest.approx(1.0)


# --------------------------------------------------------------------------- #
# drawdown — depth and duration are different risks


def test_max_drawdown_depth():
    """+5%, then -8%, then +1%: peak 5, trough -3, so depth is 8."""
    trades = [mk(50_000, entry="2024-01-01", exit_="2024-01-02"),
              mk(-80_000, entry="2024-01-01", exit_="2024-01-03"),
              mk(10_000, entry="2024-01-01", exit_="2024-01-04")]
    s = cm.compute(trades, CAP)
    assert s.max_dd_pct == pytest.approx(8.0)


def test_drawdown_duration_is_peak_to_recovery():
    """Underwater from Jan 2 until the Mar 2 recovery = 60 days."""
    trades = [mk(10_000, entry="2024-01-01", exit_="2024-01-02"),   # peak +1%
              mk(-5_000, entry="2024-01-01", exit_="2024-02-01"),   # under
              mk(6_000, entry="2024-01-01", exit_="2024-03-02")]    # new high
    s = cm.compute(trades, CAP)
    assert s.max_dd_days == 60
    assert s.currently_underwater_days == 0


def test_unrecovered_drawdown_is_still_reported():
    """A strategy that never recovers is underwater, not merely finished."""
    trades = [mk(10_000, entry="2024-01-01", exit_="2024-01-01"),
              mk(-5_000, entry="2024-01-01", exit_="2024-06-29")]
    s = cm.compute(trades, CAP)
    assert s.currently_underwater_days == 180
    assert s.max_dd_days >= 180
    assert s.max_dd_pct == pytest.approx(0.5)


def test_monotonic_rise_has_no_drawdown():
    trades = [mk(10_000, entry="2024-01-01", exit_=f"2024-01-0{i + 1}")
              for i in range(5)]
    s = cm.compute(trades, CAP)
    assert s.max_dd_pct == 0.0
    assert s.return_dd_ratio == 0.0      # undefined, reported as zero


# --------------------------------------------------------------------------- #
# the headline ratio


def test_return_dd_ratio_is_invariant_to_position_size():
    """The reason this is the number to optimise.

    Halving every trade halves return AND halves drawdown, so the ratio is
    unchanged. No sizing decision can improve it, which is what makes it a
    property of the strategy rather than of the bet.
    """
    trades = [mk(50_000, entry="2024-01-01", exit_="2024-01-02"),
              mk(-80_000, entry="2024-01-01", exit_="2024-06-03"),
              mk(90_000, entry="2024-01-01", exit_="2024-12-04")]
    full = cm.compute(trades, CAP)
    half = cm.compute([mk(t.net_inr / 2, entry=t.entry_ts.isoformat(),
                          exit_=t.exit_ts.isoformat()) for t in trades], CAP)

    assert half.annual_return_pct == pytest.approx(full.annual_return_pct / 2)
    assert half.max_dd_pct == pytest.approx(full.max_dd_pct / 2)
    assert half.return_dd_ratio == pytest.approx(full.return_dd_ratio)


def test_sharpe_scales_with_return_not_with_size():
    """Sharpe is also size-invariant, for the same reason."""
    trades = [mk(50_000, entry="2024-01-01", exit_="2024-01-02"),
              mk(-20_000, entry="2024-01-01", exit_="2024-03-03"),
              mk(30_000, entry="2024-01-01", exit_="2024-09-04")]
    full = cm.compute(trades, CAP)
    half = cm.compute([mk(t.net_inr / 2, entry=t.entry_ts.isoformat(),
                          exit_=t.exit_ts.isoformat()) for t in trades], CAP)
    assert half.sharpe == pytest.approx(full.sharpe)


# --------------------------------------------------------------------------- #
# edges and rendering


def test_empty_input_is_all_zeroes_not_a_crash():
    s = cm.compute([], CAP)
    assert s.trades == 0
    assert s.annual_return_pct == 0.0
    assert "NO REALISED TRADES" in cm.render(s)


def test_single_day_sample_does_not_divide_by_zero():
    s = cm.compute([mk(10_000, entry="2024-01-01", exit_="2024-01-01")], CAP)
    assert s.years > 0
    assert s.annual_return_pct != 0.0


def test_monthly_table_buckets_by_calendar_month():
    trades = [mk(10_000, entry="2024-01-01", exit_="2024-01-15"),
              mk(10_000, entry="2024-01-01", exit_="2024-01-20"),
              mk(-5_000, entry="2024-01-01", exit_="2024-02-10"),
              mk(10_000, entry="2024-01-01", exit_="2025-01-10")]
    table = cm.monthly_table(trades, CAP)
    assert table[2024][1] == pytest.approx(2.0)     # two +1% days
    assert table[2024][2] == pytest.approx(-0.5)
    assert table[2025][1] == pytest.approx(1.0)
    assert 3 not in table[2024]                      # no trades, no entry


def test_render_reports_the_one_percent_line():
    """The report must answer the question that prompted this module."""
    trades = [mk(20_000, entry="2024-01-01", exit_="2024-01-02"),
              mk(1_000, entry="2024-01-01", exit_="2025-01-03")]
    text = cm.render(cm.compute(trades, CAP))
    assert "days >= +1%" in text
    assert "return / drawdown" in text


def test_equity_curve_is_cumulative_and_ordered():
    trades = [mk(10_000, entry="2024-01-01", exit_="2024-01-03"),
              mk(10_000, entry="2024-01-01", exit_="2024-01-02")]
    curve = cm.equity_curve(trades, CAP)
    assert [d.day for d, _ in curve] == [2, 3]
    assert [round(v, 6) for _, v in curve] == [1.0, 2.0]


def test_annual_vol_annualises_the_daily_sd():
    trades = [mk(v, entry="2024-01-01", exit_=(
        datetime(2024, 1, 1) + timedelta(days=i)).date().isoformat())
        for i, v in enumerate([10_000, -10_000, 10_000, -10_000])]
    s = cm.compute(trades, CAP)
    assert s.annual_vol_pct == pytest.approx(
        s.sd_day_pct * (cm.TRADING_DAYS ** 0.5))
