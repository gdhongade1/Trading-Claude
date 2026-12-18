"""Trade levels, reward/risk gate and position sizing.

Two rules the old version broke:
  1. Levels come from CONVICTION-tier BUY rows only. The previous stop of
     Rs 160.22 on Meesho traced to a single SELL print by a departing pre-IPO
     holder (FID FDI 2117 LLC, 2026-06-10 @ 165.18) three months earlier.
  2. Quantity-weighted percentiles, not min/max, so one odd-lot print cannot
     define the zone.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field, asdict
from pathlib import Path

import pandas as pd

from .config import Config, load_config
from .data_loader import (
    buys, by_tier, quantity_weighted_percentile, weighted_avg_price,
)
from .entities import CONVICTION_TIERS
from .logging_setup import get_logger
from .market_data import Quote
from .paths import resolve

log = get_logger("levels")


@dataclass
class EntryLevel:
    """One price at which institutions actually built a position.

    Block deals print at a single price, so the conviction buys cluster into a
    handful of discrete levels rather than a smooth distribution. Each cluster
    is a real cost basis that the funds holding it have an interest in
    defending, which makes it a far better entry reference than a percentile
    band spanning prices nobody traded at.
    """
    label: str                       # L1, L2, ... numbered downward from the top
    price: float
    quantity: float
    value: float
    capital_share_pct: float
    strength: str                    # PRIMARY | MAJOR | MINOR
    families: int = 0
    top_families: list[str] = field(default_factory=list)
    dates: list[str] = field(default_factory=list)
    distance_pct: float | None = None    # from the current price; negative = below
    state: str = "UNKNOWN"               # ABOVE_PRICE | AT_PRICE | BELOW_PRICE

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class Levels:
    status: str = "NO_DATA"                 # ACCEPT | WAIT | REJECT | NO_DATA
    reasons: list[str] = field(default_factory=list)

    # The ladder of institutional cost bases, highest price first.
    entry_levels: list[dict] = field(default_factory=list)
    target_level: str | None = None         # the level to buy at / wait for
    defence_level: str | None = None        # the level that backs it up
    action: str = ""                        # one plain sentence of what to do
    levels_broken: int = 0
    insider_support: bool = False           # promoters buying alongside institutions

    conviction_wavg: float = 0.0
    conviction_qty: float = 0.0
    conviction_value: float = 0.0

    zone_low: float = 0.0
    zone_high: float = 0.0
    stop: float = 0.0
    target1: float = 0.0
    target2: float = 0.0

    entry_ref: float = 0.0
    risk_per_share: float = 0.0
    risk_pct: float = 0.0
    reward_risk_t1: float = 0.0
    reward_risk_t2: float = 0.0

    # What buying at today's market price would actually give you. Distinct from
    # the zone-entry figures above, which assume a pullback that may never come.
    reward_risk_now: float | None = None
    risk_pct_now: float | None = None

    calibrated: bool = False
    calibration_note: str = ""

    # market context
    last_price: float | None = None
    price_state: str = "UNKNOWN"            # BELOW_ZONE | IN_ZONE | ABOVE_ZONE | EXTENDED
    distance_to_zone_pct: float | None = None

    # sizing
    position_shares: int = 0
    position_value: float = 0.0
    loss_at_stop_inr: float = 0.0           # what a stop-out actually costs
    loss_at_stop_pct_of_capital: float = 0.0
    max_loss_budget_inr: float = 0.0
    size_constraint: str = ""               # investment | loss_cap | liquidity
    position_notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return asdict(self)


def build_entry_levels(conv: pd.DataFrame, cfg: Config) -> list[EntryLevel]:
    """Cluster conviction purchases into discrete institutional cost bases.

    Prices within `cluster_tolerance_pct` of each other are one level — a block
    crossed at 206.30 and another at 206.45 are the same shelf. Levels are then
    labelled L1..Ln from the top down, so L1 is the first support a falling
    price meets and Ln is the deepest floor.
    """
    if conv.empty:
        return []

    tol = float(cfg.get("levels.cluster_tolerance_pct", 1.0))
    min_share = float(cfg.get("levels.min_level_capital_pct", 5.0))
    max_levels = int(cfg.get("levels.max_entry_levels", 4))

    rows = conv.sort_values("price", ascending=False)
    clusters: list[list] = []
    anchor: float | None = None
    for _, row in rows.iterrows():
        price = float(row["price"])
        if anchor is None or price < anchor * (1 - tol / 100.0):
            clusters.append([])
            anchor = price
        clusters[-1].append(row)

    total_value = float(conv["value"].sum()) or 1.0
    built: list[dict] = []
    for group in clusters:
        frame = pd.DataFrame(group)
        qty = float(frame["quantity"].sum())
        value = float(frame["value"].sum())
        if qty <= 0:
            continue
        fam = (
            frame.groupby("family")["value"].sum().sort_values(ascending=False)
        )
        built.append({
            "price": value / qty,
            "quantity": qty,
            "value": value,
            "capital_share_pct": value / total_value * 100.0,
            "families": int(frame["family"].nunique()),
            "top_families": [str(f) for f in fam.head(3).index],
            "dates": sorted({pd.Timestamp(d).strftime("%Y-%m-%d") for d in frame["date"]}),
        })

    if not built:
        return []

    # Keep the meaningful shelves: anything above the capital floor, plus the
    # largest one even if the floor would have excluded it.
    biggest = max(built, key=lambda c: c["value"])
    kept = [c for c in built if c["capital_share_pct"] >= min_share or c is biggest]
    if len(kept) > max_levels:
        kept = sorted(kept, key=lambda c: c["value"], reverse=True)[:max_levels]
        if biggest not in kept:
            kept[-1] = biggest

    kept.sort(key=lambda c: c["price"], reverse=True)

    levels: list[EntryLevel] = []
    for i, c in enumerate(kept, start=1):
        if c is biggest:
            strength = "PRIMARY"
        elif c["capital_share_pct"] >= 25.0:
            strength = "MAJOR"
        else:
            strength = "MINOR"
        levels.append(EntryLevel(
            label=f"L{i}",
            price=c["price"],
            quantity=c["quantity"],
            value=c["value"],
            capital_share_pct=c["capital_share_pct"],
            strength=strength,
            families=c["families"],
            top_families=c["top_families"],
            dates=c["dates"],
        ))
    return levels


def _choose_entry_level(ladder: list[EntryLevel], last_price: float | None, cfg: Config) -> int:
    """Which rung to trade.

    Above the whole ladder, the first support below is L1 — that is what you
    wait for. Inside the ladder, the shelf you are standing on is the highest
    level at or below the price. Without a live price, default to the top rung.
    """
    if not ladder:
        return 0
    if last_price is None:
        return 0
    band = float(cfg.get("levels.entry_band_pct", 1.0)) / 100.0
    # Walking down from the top, the first shelf at or below the current price
    # is the one still supporting it. Anything above that has already failed.
    for i, level in enumerate(ladder):
        if level.price <= last_price * (1 + band):
            return i
    return 0                              # price is under the whole ladder


def _annotate_levels(ladder: list[EntryLevel], last_price: float | None, cfg: Config) -> None:
    """Mark each rung relative to the current price."""
    if last_price is None:
        return
    band = float(cfg.get("levels.entry_band_pct", 1.0)) / 100.0
    for level in ladder:
        level.distance_pct = (level.price / last_price - 1) * 100
        if last_price > level.price * (1 + band):
            level.state = "BELOW_PRICE"   # support still intact beneath us
        elif last_price >= level.price * (1 - band):
            level.state = "AT_PRICE"
        else:
            level.state = "ABOVE_PRICE"   # price has fallen through this shelf


def _load_calibration(cfg: Config, symbol: str | None) -> dict | None:
    path = resolve(Path(cfg.get("paths.data", "data")) / "calibration.json")
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
    except json.JSONDecodeError:
        return None
    if symbol and symbol in data.get("per_symbol", {}):
        return data["per_symbol"][symbol]
    return data.get("global")


def compute_levels(
    scope_df: pd.DataFrame,
    cfg: Config | None = None,
    quote: Quote | None = None,
    symbol: str | None = None,
    supply=None,
    liquidity=None,
    insider=None,
) -> Levels:
    """`scope_df` is the lookback-window slice of a single stock's deals."""
    cfg = cfg or load_config()
    lv = Levels()

    conv = buys(by_tier(scope_df, CONVICTION_TIERS))
    conv = conv[(conv["price"] > 0) & (conv["quantity"] > 0)]
    if conv.empty:
        lv.status = "NO_DATA"
        lv.reasons.append(
            "No CONVICTION-tier purchases in the lookback window. "
            "Broker/arbitrage/ODI desks and PE exits are deliberately excluded from levels."
        )
        return lv

    lv.conviction_qty = float(conv["quantity"].sum())
    lv.conviction_value = float(conv["value"].sum())
    lv.conviction_wavg = weighted_avg_price(conv)

    p_lo = float(cfg.get("levels.zone_low_percentile", 25))
    p_hi = float(cfg.get("levels.zone_high_percentile", 75))
    p_stop = float(cfg.get("levels.stop_percentile", 10))

    prices, weights = conv["price"].to_numpy(), conv["quantity"].to_numpy()
    lv.zone_low = quantity_weighted_percentile(prices, weights, p_lo)
    lv.zone_high = quantity_weighted_percentile(prices, weights, p_hi)
    floor_price = quantity_weighted_percentile(prices, weights, p_stop)

    if not math.isfinite(lv.zone_low) or lv.zone_low <= 0:
        lv.zone_low = lv.conviction_wavg
    if not math.isfinite(lv.zone_high) or lv.zone_high <= 0:
        lv.zone_high = lv.conviction_wavg
    if lv.zone_high < lv.zone_low:
        lv.zone_low, lv.zone_high = lv.zone_high, lv.zone_low

    # A single placement price makes p25 == p75 and collapses the zone to a
    # point. Fall back to the deeper percentile, then to a symmetric band.
    min_width = float(cfg.get("levels.min_zone_width_pct", 1.5))
    if lv.zone_high > 0 and (lv.zone_high - lv.zone_low) / lv.zone_high * 100 < min_width:
        if math.isfinite(floor_price) and 0 < floor_price < lv.zone_low:
            lv.zone_low = floor_price
        if (lv.zone_high - lv.zone_low) / lv.zone_high * 100 < min_width:
            lv.zone_low = lv.zone_high * (1 - min_width / 100.0)

    # --- calibration from the event study, when available ------------------
    t1_pct = float(cfg.get("levels.target1_pct", 8.0))
    t2_pct = float(cfg.get("levels.target2_pct", 12.0))
    stop_buffer = float(cfg.get("levels.stop_buffer_pct", 2.0))

    if cfg.get("levels.use_backtest_calibration", True):
        cal = _load_calibration(cfg, symbol)
        if cal and cal.get("n_events", 0) >= int(cfg.get("backtest.min_events", 8)):
            t1_pct = float(cal.get("target1_pct", t1_pct))
            t2_pct = float(cal.get("target2_pct", t2_pct))
            stop_buffer = float(cal.get("stop_buffer_pct", stop_buffer))
            lv.calibrated = True
            lv.calibration_note = (
                f"Targets/stop calibrated on {cal['n_events']} historical conviction events "
                f"(median MFE {cal.get('median_mfe_pct', float('nan')):.1f}%, "
                f"p75 MAE {cal.get('p75_mae_pct', float('nan')):.1f}%)."
            )

    # --- the institutional ladder ------------------------------------------
    ladder = build_entry_levels(conv, cfg)
    lv.entry_levels = [x.as_dict() for x in ladder]
    last_price = quote.last_price if (quote and quote.last_price) else None

    _annotate_levels(ladder, last_price, cfg)
    lv.entry_levels = [x.as_dict() for x in ladder]
    entry_idx = _choose_entry_level(ladder, last_price, cfg)
    if ladder:
        entry = ladder[entry_idx]
        defence = ladder[entry_idx + 1] if entry_idx + 1 < len(ladder) else entry
        lv.target_level = entry.label
        lv.defence_level = defence.label if defence is not entry else None
        lv.entry_ref = entry.price
        # Stop sits under the next shelf down — the level institutions would
        # have to abandon before the trade is genuinely wrong.
        lv.stop = defence.price * (1 - stop_buffer / 100.0)
    else:
        lv.entry_ref = lv.zone_high        # worst realistic fill inside the zone
        lv.stop = floor_price * (1 - stop_buffer / 100.0)

    lv.target1 = lv.entry_ref * (1 + t1_pct / 100.0)
    lv.target2 = lv.entry_ref * (1 + t2_pct / 100.0)

    lv.risk_per_share = lv.entry_ref - lv.stop
    lv.risk_pct = (lv.risk_per_share / lv.entry_ref * 100.0) if lv.entry_ref else 0.0
    if lv.risk_per_share > 0:
        lv.reward_risk_t1 = (lv.target1 - lv.entry_ref) / lv.risk_per_share
        lv.reward_risk_t2 = (lv.target2 - lv.entry_ref) / lv.risk_per_share

    # --- gate --------------------------------------------------------------
    min_rr = float(cfg.get("levels.min_reward_risk", 1.5))
    max_risk = float(cfg.get("levels.max_risk_pct", 12.0))
    problems: list[str] = []
    if lv.risk_per_share <= 0:
        problems.append("Stop is at or above the entry reference.")
    if lv.reward_risk_t1 < min_rr:
        problems.append(
            f"Reward/risk to Target 1 is {lv.reward_risk_t1:.2f}:1, below the {min_rr:.2f}:1 floor."
        )
    if lv.risk_pct > max_risk:
        problems.append(
            f"Stop sits {lv.risk_pct:.1f}% below entry, beyond the {max_risk:.0f}% structural limit."
        )

    # A stock you cannot get in and out of is not a setup, however good the
    # accumulation looks.
    if (liquidity is not None and getattr(liquidity, "failed", False)
            and cfg.get("liquidity.reject_deepdive", True)):
        problems.append("Too illiquid to trade. " + " ".join(getattr(liquidity, "reasons", [])))

    # Insider distribution vetoes a long setup regardless of how clean the
    # buy side looks: the party with the best information is reducing.
    if (supply is not None and getattr(supply, "promoter_selling", False)
            and cfg.get("levels.reject_on_promoter_selling", True)):
        problems.append(
            "Promoter/controlling shareholder is on the sell side. "
            f"{getattr(supply, 'promoter_note', '')}"
        )

    # Verified promoter selling is a stronger veto than the name-pattern guess,
    # and verified promoter BUYING is the best corroboration available.
    if insider is not None and getattr(insider, "verdict", "NO_DATA") != "NO_DATA":
        if insider.promoter_selling and cfg.get("levels.reject_on_promoter_selling", True):
            problems.append(
                f"SAST filings confirm promoters sold {int(insider.promoter_sell_qty):,} "
                "shares in the open market."
            )
        elif insider.promoter_buying:
            lv.insider_support = True

    lv.status = "REJECT" if problems else "ACCEPT"
    lv.reasons.extend(problems)
    if lv.insider_support:
        lv.reasons.append(
            f"Promoters bought {int(insider.promoter_buy_qty):,} shares in the open market "
            "over the same window — insiders and institutions on the same side."
        )
    if not problems:
        lv.reasons.append(
            f"{len(ladder)} institutional level(s) built from {len(conv)} conviction purchases."
            if ladder else
            f"Zone spans the {p_lo:.0f}th-{p_hi:.0f}th quantity-weighted percentile of "
            f"{len(conv)} conviction purchases."
        )

    # --- market context ----------------------------------------------------
    if quote and quote.last_price:
        lv.last_price = quote.last_price
        if quote.last_price < lv.zone_low:
            lv.price_state = "BELOW_ZONE"
            lv.distance_to_zone_pct = (quote.last_price / lv.zone_low - 1) * 100
        elif quote.last_price <= lv.zone_high:
            lv.price_state = "IN_ZONE"
            lv.distance_to_zone_pct = 0.0
        elif quote.last_price <= lv.target1:
            lv.price_state = "ABOVE_ZONE"
            lv.distance_to_zone_pct = (quote.last_price / lv.zone_high - 1) * 100
        else:
            lv.price_state = "EXTENDED"
            lv.distance_to_zone_pct = (quote.last_price / lv.zone_high - 1) * 100

        # What you would get buying at the market right now, which is the only
        # trade actually available when price has left the zone.
        risk_now = quote.last_price - lv.stop
        if risk_now > 0:
            lv.risk_pct_now = risk_now / quote.last_price * 100
            lv.reward_risk_now = (lv.target1 - quote.last_price) / risk_now

    _decide_action(lv, ladder, cfg, min_rr)

    _size_position(lv, cfg, quote)
    return lv


def _decide_action(lv: Levels, ladder: list[EntryLevel], cfg: Config, min_rr: float) -> None:
    """Turn the ladder and the live price into one instruction."""
    if not ladder:
        lv.action = "No institutional level set — nothing to act on."
        return

    entry = next((x for x in ladder if x.label == lv.target_level), ladder[0])
    defence = next((x for x in ladder if x.label == lv.defence_level), None)
    defence_txt = (
        f" Defended by {defence.label} at Rs {defence.price:,.2f} "
        f"({defence.strength.lower()}, {defence.capital_share_pct:.0f}% of institutional capital)."
        if defence else
        f" No deeper level below — the stop at Rs {lv.stop:,.2f} is the last line."
    )

    if lv.last_price is None:
        lv.action = (
            f"Buy at {entry.label} Rs {entry.price:,.2f} "
            f"({entry.strength.lower()}, {entry.capital_share_pct:.0f}% of institutional capital)."
            + defence_txt + " No live price available to judge distance."
        )
        return

    lv.levels_broken = sum(1 for x in ladder if x.state == "ABOVE_PRICE")

    # Below the last defence: every institutional cost basis is underwater.
    if lv.last_price <= lv.stop:
        lv.status = "REJECT"
        lv.action = (
            f"STAND ASIDE — Rs {lv.last_price:,.2f} is below the deepest institutional "
            f"level ({ladder[-1].label} at Rs {ladder[-1].price:,.2f}) and through the "
            f"stop at Rs {lv.stop:,.2f}. The accumulation structure has failed."
        )
        lv.reasons.append(
            f"All {len(ladder)} institutional level(s) breached; the funds that bought here are underwater."
        )
        return

    gap_pct = (entry.price / lv.last_price - 1) * 100
    provenance = (
        f"{entry.strength.title()} accumulation: {entry.families} fund famil"
        f"{'y' if entry.families == 1 else 'ies'} bought {cr_short(entry.value)} "
        f"here on {', '.join(entry.dates)}."
    )

    if entry.state == "BELOW_PRICE":
        # Price sits above this rung; it is a pullback entry, not a buy now.
        if lv.status == "ACCEPT":
            lv.status = "WAIT"
        lead = (
            f"SKIP for now — the entry is {entry.label}"
            if lv.status == "REJECT" else
            f"WAIT for {entry.label}"
        )
        lv.action = (
            f"{lead} at Rs {entry.price:,.2f}, {abs(gap_pct):.1f}% below the current "
            f"Rs {lv.last_price:,.2f}. {provenance}{defence_txt}"
        )
        if lv.reward_risk_now is not None and lv.reward_risk_now < min_rr:
            lv.reasons.append(
                f"Buying now at Rs {lv.last_price:,.2f} returns only {lv.reward_risk_now:.2f}:1 "
                f"to Target 1 (risk {lv.risk_pct_now:.1f}%). The level, not the market price, is the entry."
            )
    elif entry.state == "AT_PRICE":
        lead = "DO NOT BUY despite the level being live" if lv.status == "REJECT" else "BUY"
        lv.action = (
            f"{lead} — Rs {lv.last_price:,.2f} is at {entry.label} (Rs {entry.price:,.2f}). "
            f"{provenance}{defence_txt}"
        )
    else:
        if lv.status == "ACCEPT":
            lv.status = "WAIT"
        lv.action = (
            f"Price Rs {lv.last_price:,.2f} has fallen through {entry.label} "
            f"(Rs {entry.price:,.2f}). Next defence is the stop at Rs {lv.stop:,.2f}."
        )

    if lv.levels_broken:
        failed = ", ".join(x.label for x in ladder if x.state == "ABOVE_PRICE")
        lv.reasons.append(
            f"{lv.levels_broken} level(s) already breached ({failed}) — "
            "institutions that bought there are holding losses."
        )


def cr_short(value: float) -> str:
    return f"Rs {value/1e7:,.0f} cr" if abs(value) >= 1e7 else f"Rs {value/1e5:,.1f} lakh"


def _size_position(lv: Levels, cfg: Config, quote: Quote | None) -> None:
    """Fixed per-trade investment, floored by a hard rupee loss ceiling.

    Three constraints, smallest wins:
      1. the target deployment per position (risk.per_trade_investment_inr)
      2. the share count whose loss at the hard stop stays within
         risk.max_loss_per_trade_pct of account capital
      3. a share of 20-day ADV, so the position is exitable
    """
    if lv.risk_per_share <= 0:
        lv.position_notes.append("Sizing skipped: non-positive risk per share.")
        return

    capital = float(cfg.get("risk.account_capital_inr", 0))
    investment = float(cfg.get("risk.per_trade_investment_inr", 0))
    max_loss_pct = float(cfg.get("risk.max_loss_per_trade_pct", 3.0))

    if capital <= 0 or investment <= 0:
        lv.position_notes.append(
            "Set risk.account_capital_inr and risk.per_trade_investment_inr in "
            "settings.yaml to size positions."
        )
        return
    if investment > capital:
        investment = capital
        lv.position_notes.append("Per-trade investment exceeds account capital; clamped to capital.")

    max_loss = capital * max_loss_pct / 100.0
    lv.max_loss_budget_inr = max_loss

    shares_by_investment = math.floor(investment / lv.entry_ref)
    shares_by_loss = math.floor(max_loss / lv.risk_per_share)
    shares = min(shares_by_investment, shares_by_loss)
    lv.size_constraint = "investment" if shares_by_investment <= shares_by_loss else "loss_cap"

    lv.position_notes.append(
        f"Target deployment Rs {investment:,.0f} per trade; loss ceiling "
        f"Rs {max_loss:,.0f} ({max_loss_pct:.1f}% of Rs {capital:,.0f}) at "
        f"Rs {lv.risk_per_share:,.2f}/share risk."
    )
    if lv.size_constraint == "loss_cap":
        lv.position_notes.append(
            f"Cut below the Rs {investment:,.0f} target: a full position would lose "
            f"Rs {shares_by_investment * lv.risk_per_share:,.0f} at the stop, over the ceiling."
        )

    if quote and quote.adv_shares:
        adv_cap = math.floor(quote.adv_shares * float(cfg.get("risk.max_position_pct_of_adv", 5.0)) / 100.0)
        if shares > adv_cap:
            shares = adv_cap
            lv.size_constraint = "liquidity"
            lv.position_notes.append(
                f"Capped by liquidity: {cfg.get('risk.max_position_pct_of_adv')}% of "
                f"{quote.adv_shares:,.0f} share ADV."
            )

    lv.position_shares = max(int(shares), 0)
    lv.position_value = lv.position_shares * lv.entry_ref
    lv.loss_at_stop_inr = lv.position_shares * lv.risk_per_share
    lv.loss_at_stop_pct_of_capital = (lv.loss_at_stop_inr / capital * 100.0) if capital else 0.0

    if lv.position_shares == 0:
        lv.position_notes.append(
            f"Rounds to zero shares — one share costs Rs {lv.entry_ref:,.2f}, "
            f"above the Rs {investment:,.0f} per-trade budget."
        )
