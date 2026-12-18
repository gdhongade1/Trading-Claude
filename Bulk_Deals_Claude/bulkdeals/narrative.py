"""Structural day analysis and supply-side classification.

Who *sold* changes the meaning of a block entirely. A PE/VC exit (Peak XV,
Elevation, SoftBank out of Meesho) carries residual overhang; an MF-to-MF
transfer does not; a promoter sale is a different risk again. The previous
version described all three identically.
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict

import pandas as pd

from .config import Config, load_config
from .data_loader import buys, sells, true_transferred, weighted_avg_price

PHASE_LABELS = [
    ("PRIMARY FOUNDATION BED", "Largest single-day capital transfer in the window."),
    ("SECONDARY ABSORPTION NODE", "Second-largest transfer; usually where supply was defended."),
    ("AUXILIARY VOLATILITY ZONE", "Third-largest transfer."),
]

SUPPLY_NARRATIVE = {
    "EXIT": (
        "PE/VC or pre-IPO exit",
        "Early holders are distributing. Expect residual overhang: these sellers "
        "usually return in tranches once lock-ins and price targets allow.",
        True,
    ),
    "PROMOTER": (
        "Promoter / insider sale",
        "Insiders reduced their own stake. Treat any long setup with suspicion "
        "regardless of who bought the other side.",
        True,
    ),
    "CONVICTION": (
        "Institution-to-institution transfer",
        "One long-only book handed to another. Cleanest form of supply: no "
        "structural overhang implied.",
        False,
    ),
    "AGENCY": (
        "Broker / ODI desk unwind",
        "Supply came from an agency or derivative-hedge desk, so it reflects a "
        "position unwind rather than a view on the company.",
        False,
    ),
    "HEDGE": (
        "Hedge-fund distribution",
        "Fast money rotating out. Moderate overhang risk.",
        False,
    ),
    "STRATEGIC": (
        "Strategic / corporate holder sell-down",
        "A corporate or strategic shareholder is reducing. These stakes are "
        "released in tranches, so assume more supply is queued behind this block.",
        True,
    ),
    "OTHER": (
        "Unclassified seller",
        "Seller could not be classified; add a pattern to config/institutions.yaml.",
        False,
    ),
}


@dataclass
class StructuralDay:
    date: str
    rank: int
    label: str
    label_note: str
    transfer_qty: float
    transfer_value: float
    vwap: float
    buy_qty: float
    sell_qty: float
    leg_asymmetry_pct: float
    top_buyers: list[dict] = field(default_factory=list)
    top_sellers: list[dict] = field(default_factory=list)
    dominant_seller_tier: str = "OTHER"

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class SupplyProfile:
    dominant_tier: str = "OTHER"
    description: str = ""
    implication: str = ""
    overhang_risk: bool = False
    promoter_selling: bool = False
    promoter_qty: float = 0.0
    promoter_note: str = ""
    insider_verified: bool = False       # confirmed against SAST filings
    insider_verdict: str = "NO_DATA"     # BUYING | SELLING | MIXED | NEUTRAL
    breakdown: list[dict] = field(default_factory=list)

    def as_dict(self) -> dict:
        return asdict(self)


def _top_actors(df: pd.DataFrame, n: int = 3, scale_to_value: float | None = None) -> list[dict]:
    """Top families on one leg.

    `scale_to_value` rebases each actor onto the transferred value. Without it
    an over-reported leg (Mylan's Biocon sell side) would print a rupee figure
    larger than the deal itself.
    """
    if df.empty:
        return []
    g = (
        df.groupby("family", dropna=False)
        .agg(qty=("quantity", "sum"), value=("value", "sum"), tier=("tier", "first"))
        .sort_values("value", ascending=False)
    )
    leg_total = float(g["value"].sum()) or 1.0
    factor = (scale_to_value / leg_total) if (scale_to_value and leg_total) else 1.0
    factor = min(factor, 1.0)
    return [
        {
            "family": idx,
            "qty": float(r.qty) * factor,
            "value": float(r.value) * factor,
            "share_pct": float(r.value / leg_total * 100),
            "tier": r.tier,
        }
        for idx, r in g.head(n).iterrows()
    ]


def structural_days(df: pd.DataFrame, cfg: Config | None = None) -> list[StructuralDay]:
    cfg = cfg or load_config()
    top_n = int(cfg.get("deepdive.top_capital_days", 3))
    if df.empty:
        return []

    rows = []
    for date, day in df.groupby("date"):
        qty, value = true_transferred(day)
        if qty <= 0:
            continue
        bq = float(buys(day)["quantity"].sum())
        sq = float(sells(day)["quantity"].sum())
        rows.append({
            "date": pd.Timestamp(date),
            "qty": qty,
            "value": value,
            "vwap": (value / qty) if qty else 0.0,
            "buy_qty": bq,
            "sell_qty": sq,
            "asym": (abs(bq - sq) / max(bq, sq) * 100.0) if bq and sq else 0.0,
            "day": day,
        })

    rows.sort(key=lambda r: r["value"], reverse=True)
    out: list[StructuralDay] = []
    for i, r in enumerate(rows[:top_n]):
        label, note = PHASE_LABELS[i] if i < len(PHASE_LABELS) else (f"CAPITAL BLOCK {i+1}", "")
        if r["buy_qty"] == 0:
            label = "DISTRIBUTION BLOCK (supply only)"
            note = ("No buy leg was reported for this day, so this is disclosed supply "
                    "rather than an observed handover. Treat the price as a distribution "
                    "level, not an accumulation floor.")
        elif r["sell_qty"] == 0:
            label = "ACCUMULATION BLOCK (demand only)"
            note = "No sell leg was reported for this day."
        day_sells = sells(r["day"])
        dominant = "OTHER"
        if not day_sells.empty:
            dominant = str(day_sells.groupby("tier")["value"].sum().idxmax())
        out.append(StructuralDay(
            date=f"{r['date']:%Y-%m-%d}",
            rank=i + 1,
            label=label,
            label_note=note,
            transfer_qty=r["qty"],
            transfer_value=r["value"],
            vwap=r["vwap"],
            buy_qty=r["buy_qty"],
            sell_qty=r["sell_qty"],
            leg_asymmetry_pct=r["asym"],
            top_buyers=_top_actors(buys(r["day"]), scale_to_value=r["value"]),
            top_sellers=_top_actors(day_sells, scale_to_value=r["value"]),
            dominant_seller_tier=dominant,
        ))
    return out


def supply_profile(
    df: pd.DataFrame, has_category_column: bool = False, insider=None
) -> SupplyProfile:
    prof = SupplyProfile()
    s = sells(df)
    if s.empty:
        prof.description = "No sell-side rows in scope."
        prof.implication = "Supply source unknown."
        prof.promoter_note = (
            "Promoter check inconclusive: no sell rows to examine."
        )
        return prof

    by_tier_value = s.groupby("tier")["value"].sum().sort_values(ascending=False)
    total = float(by_tier_value.sum()) or 1.0
    prof.breakdown = [
        {"tier": t, "value": float(v), "pct": float(v / total * 100)}
        for t, v in by_tier_value.items()
    ]
    prof.dominant_tier = str(by_tier_value.index[0])
    desc, impl, overhang = SUPPLY_NARRATIVE.get(prof.dominant_tier, SUPPLY_NARRATIVE["OTHER"])
    prof.description = desc
    prof.implication = impl
    prof.overhang_risk = overhang

    promoter = s[s["tier"] == "PROMOTER"]
    prof.promoter_selling = not promoter.empty
    prof.promoter_qty = float(promoter["quantity"].sum())
    if prof.promoter_selling:
        prof.promoter_note = (
            f"Promoter/insider sold {int(prof.promoter_qty):,} shares "
            f"(Rs {promoter['value'].sum()/1e7:,.1f} cr) in the bulk-deal feed."
        )

    # The insider/SAST feed states Client Category outright, so where it exists
    # it replaces the name-pattern guess the bulk-deal feed forces on us.
    if insider is not None and getattr(insider, "verdict", "NO_DATA") != "NO_DATA":
        prof.insider_verified = True
        prof.insider_verdict = insider.verdict
        if insider.promoter_selling:
            prof.promoter_selling = True
            prof.promoter_qty = max(prof.promoter_qty, insider.promoter_sell_qty)
            prof.promoter_note = (
                f"VERIFIED from SAST filings — promoters sold {int(insider.promoter_sell_qty):,} "
                "shares in the open market. " + prof.promoter_note
            ).strip()
        elif insider.promoter_buying:
            prof.promoter_note = (
                f"VERIFIED from SAST filings — promoters BOUGHT {int(insider.promoter_buy_qty):,} "
                "shares in the open market. No insider distribution."
            )
        else:
            prof.promoter_note = (
                "VERIFIED from SAST filings — no open-market promoter buying or selling "
                "in this window."
            )
    elif has_category_column:
        prof.promoter_note = prof.promoter_note or \
            "No promoter/insider selling found in the Client Category column."
    elif not prof.promoter_selling:
        prof.promoter_note = (
            "NOT VERIFIED — no insider/SAST sheet on file for this stock, so insider "
            "selling was screened by name pattern only. Download the Insider Trades "
            "export into DailyDeals/ to confirm."
        )
    return prof
