"""Intraday cost arithmetic, checked against hand-computed figures."""

from __future__ import annotations

import pytest

from llreclaim.backtest.costs import BUY, SELL, CostModel


@pytest.fixture
def model() -> CostModel:
    return CostModel()          # the documented intraday defaults


def test_buy_leg_charges_match_a_hand_computation(model):
    """Rs 1,00,000 buy leg, intraday (MIS).

        brokerage 0.03% = 30.00, under the Rs 20 cap -> 20.00
        STT                                          ->  0.00 (buy leg is exempt)
        exchange  0.00297%                           ->  2.97
        SEBI      0.0001%                            ->  0.10
        stamp     0.003%                             ->  3.00
        GST 18% on (20.00 + 2.97 + 0.10) = 23.07     ->  4.1526
                                                        -------
                                                        30.2226
    """
    assert model.leg_cost(100_000.0, BUY) == pytest.approx(30.2226, abs=1e-4)


def test_sell_leg_adds_stt_and_drops_stamp_duty(model):
    """Same turnover, sell leg.

        brokerage                                    -> 20.00
        STT 0.025%                                   -> 25.00
        exchange + SEBI                              ->  3.07
        stamp                                        ->  0.00
        GST 18% on 23.07                             ->  4.1526
                                                        -------
                                                        52.2226
    """
    assert model.leg_cost(100_000.0, SELL) == pytest.approx(52.2226, abs=1e-4)


def test_brokerage_is_capped_at_twenty_rupees(model):
    """0.03% of Rs 10 lakh would be Rs 300; the cap must bind."""
    big = model.leg_cost(1_000_000.0, BUY)
    # brokerage 20, exchange 29.70, sebi 1.00, stamp 30.00, gst on 50.70 = 9.126
    assert big == pytest.approx(89.826, abs=1e-3)


def test_brokerage_percentage_applies_below_the_cap(model):
    """On a small ticket, 0.03% is less than Rs 20 and wins."""
    # Rs 10,000: brokerage 3.00, exch 0.297, sebi 0.01, stamp 0.30,
    # gst 18% of 3.307 = 0.59526  -> 4.20226
    assert model.leg_cost(10_000.0, BUY) == pytest.approx(4.20226, abs=1e-4)


def test_round_trip_is_a_meaningful_share_of_a_small_move(model):
    """The reason this module exists.

    A round trip on Rs 1 lakh costs about 0.082% of turnover. A 15-minute
    trade targeting 0.3% hands over a quarter of the gross before slippage.
    """
    cost = model.round_trip_cost(100.0, 100.0, 1000)
    assert cost == pytest.approx(82.4452, abs=1e-3)
    assert 0.07 < cost / 100_000.0 * 100 < 0.09


def test_intraday_costs_less_than_delivery_on_stt(model):
    """Sanity: intraday STT is a quarter of delivery's, and sell-side only."""
    delivery_like = CostModel(stt_buy_pct=0.1, stt_sell_pct=0.1)
    assert (model.leg_cost(100_000.0, SELL)
            < delivery_like.leg_cost(100_000.0, SELL))
    assert model.leg_cost(100_000.0, BUY) < delivery_like.leg_cost(100_000.0, BUY)


def test_zero_turnover_is_free(model):
    assert model.leg_cost(0.0, BUY) == 0.0
    assert model.leg_cost(-5.0, SELL) == 0.0


# --------------------------------------------------------------------------- #
# slippage


def test_slippage_always_works_against_the_trader(model):
    assert model.fill_price(100.0, BUY) == pytest.approx(100.05)
    assert model.fill_price(100.0, SELL) == pytest.approx(99.95)


def test_zero_slippage_is_honoured_but_fictional():
    free = CostModel(slippage_pct=0.0)
    assert free.fill_price(100.0, BUY) == 100.0
    assert free.fill_price(100.0, SELL) == 100.0


class FakeCfg:
    """Minimal stand-in exposing the two cost keys from_config reads."""

    def __init__(self, profile="intraday", slippage=0.05):
        self._profile, self._slippage = profile, slippage

    def get(self, key, default=None):
        return {
            "costs.profile": self._profile,
            "costs.slippage_pct": self._slippage,
            "costs.profiles": {
                "intraday": {"brokerage_pct": 0.03, "stt_sell_pct": 0.025,
                             "stt_buy_pct": 0.0, "stamp_duty_buy_pct": 0.003},
                "delivery": {"brokerage_pct": 0.0, "stt_sell_pct": 0.1,
                             "stt_buy_pct": 0.1, "stamp_duty_buy_pct": 0.015},
            },
        }.get(key, default)


def test_config_selects_the_named_profile():
    m = CostModel.from_config(FakeCfg(profile="intraday", slippage=0.25))
    assert m.name == "intraday"
    assert m.slippage_pct == 0.25
    assert m.stt_sell_pct == 0.025
    assert m.brokerage_max_inr == 20.0      # untouched default


def test_delivery_profile_charges_stt_on_both_legs():
    """The difference that matters for any strategy holding overnight."""
    m = CostModel.from_config(FakeCfg(profile="delivery"))
    assert m.name == "delivery"
    assert m.stt_buy_pct == 0.1
    assert m.stt_sell_pct == 0.1
    # Delivery round trip is materially dearer than intraday.
    intraday = CostModel.from_config(FakeCfg(profile="intraday"))
    assert (m.round_trip_cost(100.0, 100.0, 1000)
            > 2 * intraday.round_trip_cost(100.0, 100.0, 1000))


def test_explicit_profile_argument_overrides_the_config():
    m = CostModel.from_config(FakeCfg(profile="intraday"), profile="delivery")
    assert m.name == "delivery"


def test_unknown_profile_is_rejected():
    """Silently defaulting would tax a daily strategy at intraday rates."""
    with pytest.raises(ValueError, match="Unknown costs.profile"):
        CostModel.from_config(FakeCfg(profile="futures"))
