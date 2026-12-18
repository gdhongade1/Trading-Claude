"""The portfolio risk layer: which candidates a real book could have taken.

Two tests here matter more than the rest:

`test_matches_apply_portfolio_constraints_with_controls_off` proves the
generalisation is faithful. `apply_risk_layer` reimplements the slot cap because
the controls interact and cannot be layered as filters; that is only safe if,
with everything switched off, it reproduces the original function exactly.

`test_regime_gate_cannot_see_the_session_it_judges` is the lookahead guard. An
index filter that peeks at today's close to decide today's trades produces a
beautiful drawdown number and a worthless strategy.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from llreclaim.backtest.portfolio import (
    PortfolioParams,
    RegimeGate,
    apply_risk_layer,
    solve_risk_for_drawdown,
)
from llreclaim.backtest.runner import ExitReason, Trade, apply_portfolio_constraints
from llreclaim.bars import IST, Bar

CAP = 1_000_000.0
P = PortfolioParams(max_positions=5, capital_inr=CAP)


def mk(symbol: str, entry: str, exit_: str, net_inr: float = 0.0,
       risk: float = 10_000.0) -> Trade:
    t = Trade(symbol=symbol,
              entry_ts=datetime.fromisoformat(entry).replace(tzinfo=IST),
              entry_price=100.0, raw_entry=100.0, stop=90.0, target=120.0,
              shares=int(risk / 10.0))
    t.exit_ts = datetime.fromisoformat(exit_).replace(tzinfo=IST)
    t.net_inr = net_inr
    t.gross_inr = net_inr
    t.exit_reason = ExitReason.TARGET if net_inr > 0 else ExitReason.STOP
    return t


def days(bools: list[bool], start: str = "2024-01-01") -> list[Bar]:
    """Index bars engineered so `close > SMA(2)` follows `bools`.

    Built explicitly rather than with a price path, so a test says what the
    regime IS instead of hoping a synthetic series produces it.
    """
    base = datetime.fromisoformat(start).replace(tzinfo=IST)
    out, prev = [], 100.0
    for i, up in enumerate(bools):
        # SMA(2) over (prev, close). close > mean(prev, close) iff close > prev.
        close = prev + 10.0 if up else prev - 10.0
        out.append(Bar(ts=base + timedelta(days=i), open=prev, high=max(prev, close),
                       low=min(prev, close), close=close, volume=1000.0))
        prev = close
    return out


# --------------------------------------------------------------------------- #
# faithfulness to the function it generalises


def test_matches_apply_portfolio_constraints_with_controls_off():
    """Same trades, same order, for every slot count."""
    trades = [mk(f"S{i}", f"2024-01-{1 + i:02d}T09:15",
                 f"2024-02-{1 + i:02d}T15:15", net_inr=100.0 * (i - 5))
              for i in range(20)]

    for slots in (1, 2, 3, 5, 10, 50):
        old = apply_portfolio_constraints(trades, slots)
        new = apply_risk_layer(trades, replace(P, max_positions=slots))
        assert [(t.symbol, t.entry_ts) for t in old] \
            == [(t.symbol, t.entry_ts) for t in new.accepted], f"slots={slots}"


def test_empty_input():
    res = apply_risk_layer([], P)
    assert res.accepted == []
    assert res.rejected == {}


def test_originals_are_never_mutated():
    """An ablation runs one candidate list through many configs."""
    trades = [mk("A", "2024-01-01T09:15", "2024-01-10T15:15", net_inr=-50_000)
              for _ in range(1)]
    before = trades[0].net_inr
    apply_risk_layer(trades, replace(P, dd_scale=True, dd_threshold_pct=0.1))
    assert trades[0].net_inr == before


# --------------------------------------------------------------------------- #
# slots


def test_slot_cap_blocks_and_then_frees():
    trades = [
        mk("A", "2024-01-01T09:15", "2024-01-05T15:15"),
        mk("B", "2024-01-02T09:15", "2024-01-06T15:15"),
        mk("C", "2024-01-03T09:15", "2024-01-07T15:15"),   # blocked: 2 open
        mk("D", "2024-01-10T09:15", "2024-01-15T15:15"),   # slot freed by then
    ]
    res = apply_risk_layer(trades, replace(P, max_positions=2))
    assert [t.symbol for t in res.accepted] == ["A", "B", "D"]
    assert res.rejected["no_slot"] == 1


# --------------------------------------------------------------------------- #
# sector cap


def test_sector_cap_admits_two_then_rejects_the_third():
    sectors = {"HDFC": "Financial Services", "ICICI": "Financial Services",
               "SBI": "Financial Services", "TCS": "Information Technology"}
    trades = [
        mk("HDFC", "2024-01-01T09:15", "2024-03-01T15:15"),
        mk("ICICI", "2024-01-02T09:15", "2024-03-01T15:15"),
        mk("SBI", "2024-01-03T09:15", "2024-03-01T15:15"),    # 3rd financial
        mk("TCS", "2024-01-04T09:15", "2024-03-01T15:15"),    # different sector
    ]
    res = apply_risk_layer(trades, replace(P, max_per_sector=2), sectors=sectors)
    assert [t.symbol for t in res.accepted] == ["HDFC", "ICICI", "TCS"]
    assert res.rejected["sector_cap"] == 1


def test_sector_cap_frees_as_positions_close():
    sectors = {s: "Financial Services" for s in ("A", "B", "C")}
    trades = [
        mk("A", "2024-01-01T09:15", "2024-01-05T15:15"),
        mk("B", "2024-01-10T09:15", "2024-01-15T15:15"),   # A already closed
        mk("C", "2024-01-11T09:15", "2024-01-20T15:15"),   # B still open
    ]
    res = apply_risk_layer(trades, replace(P, max_per_sector=1), sectors=sectors)
    assert [t.symbol for t in res.accepted] == ["A", "B"]


def test_missing_sector_map_disables_the_cap_rather_than_rejecting_everything():
    """Treating an unknown map as one sector would look like a working filter."""
    trades = [mk(c, f"2024-01-0{i + 1}T09:15", "2024-03-01T15:15")
              for i, c in enumerate("ABC")]
    res = apply_risk_layer(trades, replace(P, max_per_sector=1), sectors={})
    assert len(res.accepted) == 3
    assert "sector_cap" not in res.rejected


def test_unmapped_symbols_share_the_unknown_bucket():
    """Unknown is a real sector, not a free pass."""
    sectors = {"KNOWN": "Information Technology"}
    trades = [mk(c, f"2024-01-0{i + 1}T09:15", "2024-03-01T15:15")
              for i, c in enumerate(["MYSTERY1", "MYSTERY2"])]
    res = apply_risk_layer(trades, replace(P, max_per_sector=1), sectors=sectors)
    assert len(res.accepted) == 1


# --------------------------------------------------------------------------- #
# the regime gate and its lookahead guard


def test_regime_gate_blocks_when_the_index_is_below_its_ma():
    index = days([True, True, False, False, False, False])
    gate = RegimeGate.from_bars(index, period=2)
    trades = [mk("A", f"2024-01-{d:02d}T09:15", "2024-06-01T15:15")
              for d in range(1, 7)]
    res = apply_risk_layer(trades, replace(P, regime_gate=True), regime=gate)
    assert res.rejected.get("index_regime", 0) > 0
    assert len(res.accepted) < len(trades)


def test_regime_gate_cannot_see_the_session_it_judges():
    """THE lookahead test.

    The gate's verdict for session D comes from D-1's close. Changing day D's
    own close must not change whether day D was tradeable — otherwise the
    filter is deciding today's trade with today's outcome.
    """
    base = days([True, True, True, True, True])
    gate_a = RegimeGate.from_bars(base, period=2)

    # Replace the LAST bar with a violent decline. Everything before is identical.
    crashed = list(base[:-1])
    last = base[-1]
    crashed.append(Bar(ts=last.ts, open=last.open, high=last.open,
                       low=last.open * 0.5, close=last.open * 0.5,
                       volume=last.volume))
    gate_b = RegimeGate.from_bars(crashed, period=2)

    # Every session both gates cover must agree: the changed bar can only
    # affect a session AFTER it, and there is none.
    shared = set(gate_a._map) & set(gate_b._map)
    assert shared
    for session in shared:
        assert gate_a.permits(session) == gate_b.permits(session), session


def test_unknown_session_refuses_by_default():
    """Warmup and data gaps are not an exemption from the gate."""
    gate = RegimeGate.from_bars(days([True, True, True]), period=2)
    far_future = datetime.fromisoformat("2030-01-01").date()
    assert gate.permits(far_future) is False
    permissive = RegimeGate(dict(gate._map), allow_unknown=True)
    assert permissive.permits(far_future) is True


def test_gate_is_ignored_when_not_supplied():
    trades = [mk("A", "2024-01-01T09:15", "2024-01-05T15:15")]
    res = apply_risk_layer(trades, replace(P, regime_gate=True), regime=None)
    assert len(res.accepted) == 1


# --------------------------------------------------------------------------- #
# loss limit


def test_loss_limit_halts_then_resumes_after_the_cooldown():
    # Two closed losses of -2R each inside the window = -4R, hitting the limit.
    trades = [
        mk("L1", "2024-01-01T09:15", "2024-01-02T15:15", net_inr=-20_000),
        mk("L2", "2024-01-03T09:15", "2024-01-04T15:15", net_inr=-20_000),
        mk("BLOCKED", "2024-01-06T09:15", "2024-01-07T15:15", net_inr=50_000),
        mk("LATER", "2024-02-20T09:15", "2024-02-25T15:15", net_inr=50_000),
    ]
    res = apply_risk_layer(trades, replace(
        P, loss_limit_r=4.0, loss_lookback_days=20, loss_cooldown_days=10))

    taken = [t.symbol for t in res.accepted]
    assert "BLOCKED" not in taken
    assert "LATER" in taken               # cooldown expired by February
    assert res.cooldown_spells >= 1


def test_loss_limit_off_by_default():
    trades = [mk(f"L{i}", f"2024-01-{i + 1:02d}T09:15",
                 f"2024-01-{i + 2:02d}T15:15", net_inr=-50_000)
              for i in range(5)]
    res = apply_risk_layer(trades, P)
    assert len(res.accepted) == 5
    assert "loss_limit_cooldown" not in res.rejected


def test_losses_age_out_of_the_lookback_window():
    """An old loss must not keep the strategy switched off forever."""
    trades = [
        mk("OLD1", "2024-01-01T09:15", "2024-01-02T15:15", net_inr=-20_000),
        mk("OLD2", "2024-01-02T09:15", "2024-01-03T15:15", net_inr=-20_000),
        mk("MUCH_LATER", "2025-01-01T09:15", "2025-01-10T15:15", net_inr=0.0),
    ]
    res = apply_risk_layer(trades, replace(
        P, loss_limit_r=4.0, loss_lookback_days=20, loss_cooldown_days=5))
    assert "MUCH_LATER" in [t.symbol for t in res.accepted]


# --------------------------------------------------------------------------- #
# drawdown-scaled risk


def test_dd_scaling_halves_size_while_underwater():
    trades = [
        mk("LOSS", "2024-01-01T09:15", "2024-01-02T15:15", net_inr=-100_000),
        mk("AFTER", "2024-01-10T09:15", "2024-01-20T15:15", net_inr=40_000),
    ]
    res = apply_risk_layer(trades, replace(
        P, dd_scale=True, dd_threshold_pct=5.0, dd_risk_factor=0.5))

    after = next(t for t in res.accepted if t.symbol == "AFTER")
    assert after.net_inr == pytest.approx(20_000)     # halved
    assert res.scaled_down == 1


def test_dd_scaling_leaves_r_unchanged():
    """Halving size halves the rupees risked AND made, so R is identical."""
    trades = [
        mk("LOSS", "2024-01-01T09:15", "2024-01-02T15:15", net_inr=-100_000),
        mk("AFTER", "2024-01-10T09:15", "2024-01-20T15:15", net_inr=40_000),
    ]
    plain = apply_risk_layer(trades, P).accepted
    scaled = apply_risk_layer(trades, replace(
        P, dd_scale=True, dd_threshold_pct=5.0, dd_risk_factor=0.5)).accepted

    a = next(t for t in plain if t.symbol == "AFTER")
    b = next(t for t in scaled if t.symbol == "AFTER")
    assert b.net_r == pytest.approx(a.net_r)
    assert b.net_inr == pytest.approx(a.net_inr / 2)


def test_no_scaling_above_the_threshold():
    trades = [
        mk("SMALL_LOSS", "2024-01-01T09:15", "2024-01-02T15:15", net_inr=-10_000),
        mk("AFTER", "2024-01-10T09:15", "2024-01-20T15:15", net_inr=40_000),
    ]
    res = apply_risk_layer(trades, replace(
        P, dd_scale=True, dd_threshold_pct=5.0, dd_risk_factor=0.5))
    after = next(t for t in res.accepted if t.symbol == "AFTER")
    assert after.net_inr == pytest.approx(40_000)     # 1% DD < 5% threshold
    assert res.scaled_down == 0


def test_scaling_stops_once_equity_recovers():
    trades = [
        mk("LOSS", "2024-01-01T09:15", "2024-01-02T15:15", net_inr=-100_000),
        mk("RECOVER", "2024-01-05T09:15", "2024-01-06T15:15", net_inr=200_000),
        mk("AFTER", "2024-01-10T09:15", "2024-01-20T15:15", net_inr=40_000),
    ]
    res = apply_risk_layer(trades, replace(
        P, dd_scale=True, dd_threshold_pct=5.0, dd_risk_factor=0.5))
    after = next(t for t in res.accepted if t.symbol == "AFTER")
    # RECOVER was itself halved, but it still lifts equity back to a new high.
    assert after.net_inr == pytest.approx(40_000)


# --------------------------------------------------------------------------- #
# composition


def test_controls_compose_to_a_superset_of_rejections():
    sectors = {f"S{i}": "Financial Services" for i in range(20)}
    trades = [mk(f"S{i}", f"2024-01-{1 + i:02d}T09:15",
                 f"2024-03-{1 + i:02d}T15:15", net_inr=-20_000)
              for i in range(18)]

    alone = apply_risk_layer(trades, replace(P, max_per_sector=2),
                             sectors=sectors)
    both = apply_risk_layer(trades, replace(P, max_per_sector=2,
                                            loss_limit_r=4.0), sectors=sectors)
    assert len(both.accepted) <= len(alone.accepted)


# --------------------------------------------------------------------------- #
# risk solving


def test_solve_risk_for_drawdown_scales_linearly():
    trades = [mk("A", "2024-01-01T09:15", "2024-01-02T15:15", net_inr=100_000),
              mk("B", "2024-01-03T09:15", "2024-06-04T15:15", net_inr=-200_000),
              mk("C", "2024-07-01T09:15", "2024-12-02T15:15", net_inr=300_000)]
    # Observed max DD is 20%; asking for 10% should halve the risk.
    risk, _ = solve_risk_for_drawdown(trades, CAP, target_dd_pct=10.0,
                                      base_risk_pct=1.0)
    assert risk == pytest.approx(0.5)


def test_solve_risk_handles_a_drawdown_free_curve():
    trades = [mk("A", "2024-01-01T09:15", "2024-01-02T15:15", net_inr=10_000)]
    risk, _ = solve_risk_for_drawdown(trades, CAP, 15.0, base_risk_pct=1.0)
    assert risk == pytest.approx(1.0)


# --------------------------------------------------------------------------- #
# config


def test_params_from_config_defaults_everything_off():
    class Cfg:
        def get(self, key, default=None):
            return default

    p = PortfolioParams.from_config(Cfg())
    assert p.regime_gate is False
    assert p.max_per_sector == 0
    assert p.loss_limit_r == 0.0
    assert p.dd_scale is False
    assert p.max_positions == 5
