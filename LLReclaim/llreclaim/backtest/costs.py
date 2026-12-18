"""Indian intraday equity transaction costs.

Adapted from Bulk_Deals_Claude's `simulate.leg_cost`, with the rates changed
from delivery to intraday (MIS). The differences are not cosmetic:

    STT        delivery 0.1% both legs  ->  intraday 0.025%, SELL leg only
    stamp duty delivery 0.015% buy      ->  intraday 0.003% buy
    brokerage  delivery often zero      ->  intraday 0.03% or Rs 20, lower of

A round trip lands near 0.05-0.07% of turnover before slippage. On a 15-minute
hold that is a large share of the expected move, which is the whole reason this
module exists rather than a `* 0.999` somewhere in the runner.

Slippage is deliberately NOT a cost here. It is applied to the fill price, where
it belongs, so the blotter shows the price actually paid.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

BUY = "BUY"
SELL = "SELL"


@dataclass(frozen=True)
class CostModel:
    brokerage_pct: float = 0.03
    brokerage_max_inr: float = 20.0
    stt_buy_pct: float = 0.0
    stt_sell_pct: float = 0.025
    exchange_txn_pct: float = 0.00297
    sebi_pct: float = 0.0001
    stamp_duty_buy_pct: float = 0.003
    gst_pct: float = 18.0
    slippage_pct: float = 0.05

    name: str = "intraday"

    @classmethod
    def from_config(cls, cfg, profile: str | None = None) -> CostModel:
        """Build from the named rate profile under `costs.profiles`.

        A strategy that holds overnight must use `delivery`, where STT is four
        times the intraday rate and charged on both legs. Selecting the wrong
        profile silently changes the answer, so an unknown name raises.
        """
        name = profile or str(cfg.get("costs.profile", "intraday"))
        profiles = cfg.get("costs.profiles") or {}
        rates = profiles.get(name)
        if rates is None:
            raise ValueError(
                f"Unknown costs.profile '{name}'. "
                f"Defined: {', '.join(sorted(profiles)) or '(none)'}"
            )

        def pct(key: str, default: float) -> float:
            return float(rates.get(key, default))

        return cls(
            brokerage_pct=pct("brokerage_pct", 0.03),
            brokerage_max_inr=pct("brokerage_max_inr", 20.0),
            stt_buy_pct=pct("stt_buy_pct", 0.0),
            stt_sell_pct=pct("stt_sell_pct", 0.025),
            exchange_txn_pct=pct("exchange_txn_pct", 0.00297),
            sebi_pct=pct("sebi_pct", 0.0001),
            stamp_duty_buy_pct=pct("stamp_duty_buy_pct", 0.003),
            gst_pct=pct("gst_pct", 18.0),
            # Slippage is shared: it is a market property, not a tax regime.
            slippage_pct=float(cfg.get("costs.slippage_pct", 0.05)),
            name=name,
        )

    # ------------------------------------------------------------------ api

    def leg_cost(self, turnover: float, side: str) -> float:
        """Statutory charges and brokerage on one leg, in rupees."""
        if turnover <= 0:
            return 0.0

        cap = self.brokerage_max_inr or math.inf
        brokerage = min(turnover * self.brokerage_pct / 100.0, cap)
        stt_rate = self.stt_buy_pct if side == BUY else self.stt_sell_pct
        stt = turnover * stt_rate / 100.0
        exch = turnover * self.exchange_txn_pct / 100.0
        sebi = turnover * self.sebi_pct / 100.0
        stamp = turnover * self.stamp_duty_buy_pct / 100.0 if side == BUY else 0.0
        gst = (brokerage + exch + sebi) * self.gst_pct / 100.0

        return float(brokerage + stt + exch + sebi + stamp + gst)

    def round_trip_cost(self, entry_price: float, exit_price: float,
                        shares: float) -> float:
        return (self.leg_cost(entry_price * shares, BUY)
                + self.leg_cost(exit_price * shares, SELL))

    def fill_price(self, price: float, side: str) -> float:
        """Apply slippage against the trader, on both legs."""
        s = self.slippage_pct / 100.0
        return price * (1.0 + s) if side == BUY else price * (1.0 - s)
