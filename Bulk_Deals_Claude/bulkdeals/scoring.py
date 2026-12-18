"""Conviction score.

The signal in bulk-deal data is not one block. It is the same fund family
buying the same stock across several sessions, at rising prices, alongside
other families, against clean supply. That pattern only becomes visible once
the ledger has history, which is why this module reads from it.
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict

import pandas as pd

from .config import Config, load_config
from .data_loader import buys, by_tier, weighted_avg_price
from .entities import CONVICTION_TIERS
from .narrative import SupplyProfile


@dataclass
class ScoreComponent:
    name: str
    points: float
    max_points: float
    detail: str

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class ConvictionScore:
    total: float = 0.0
    grade: str = "D"
    components: list[ScoreComponent] = field(default_factory=list)
    repeat_families: list[dict] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "total": round(self.total, 1),
            "grade": self.grade,
            "components": [c.as_dict() for c in self.components],
            "repeat_families": self.repeat_families,
        }


def _grade(total: float, cfg: Config) -> str:
    bands = cfg.get("scoring.grade_bands", {"A": 75, "B": 60, "C": 45})
    if total >= bands.get("A", 75):
        return "A"
    if total >= bands.get("B", 60):
        return "B"
    if total >= bands.get("C", 45):
        return "C"
    return "D"


def score_stock(
    scope_df: pd.DataFrame,
    supply: SupplyProfile,
    cfg: Config | None = None,
    market_cap: float | None = None,
    adv_value: float | None = None,
    ledger_history: pd.DataFrame | None = None,
) -> ConvictionScore:
    cfg = cfg or load_config()
    w = cfg.get("scoring.weights", {}) or {}
    score = ConvictionScore()

    conv = buys(by_tier(scope_df, CONVICTION_TIERS))
    if conv.empty:
        score.components.append(ScoreComponent("repeat", 0, w.get("repeat", 25), "No conviction buying."))
        score.components.append(ScoreComponent("breadth", 0, w.get("breadth", 20), "No conviction buyers."))
        score.components.append(ScoreComponent("size", 0, w.get("size", 20), "No capital deployed."))
        score.components.append(ScoreComponent("ladder", 0, w.get("ladder", 15), "Not applicable."))
        supply_pts, supply_detail = _supply_points(supply, w.get("supply", 20))
        score.components.append(ScoreComponent("supply", supply_pts, w.get("supply", 20), supply_detail))
        score.total = supply_pts
        score.grade = _grade(score.total, cfg)
        return score

    # 1. repeat accumulation -------------------------------------------------
    max_repeat = float(w.get("repeat", 25))
    sessions = conv.groupby("family")["date"].nunique().sort_values(ascending=False)
    if ledger_history is not None and not ledger_history.empty:
        hist_sessions = (
            ledger_history[ledger_history["action"] == "BUY"]
            .groupby("family")["deal_date"].nunique()
        )
        sessions = sessions.add(hist_sessions, fill_value=0).sort_values(ascending=False)
    repeaters = sessions[sessions >= 2]
    score.repeat_families = [
        {"family": f, "sessions": int(n)} for f, n in repeaters.head(8).items()
    ]
    repeat_pts = min(max_repeat, len(repeaters) * (max_repeat / 3.0))
    detail = (
        f"{len(repeaters)} family(ies) bought on 2+ separate sessions: "
        + ", ".join(f"{f} x{int(n)}" for f, n in repeaters.head(4).items())
    ) if len(repeaters) else "No family bought on more than one session (single-event signal)."
    score.components.append(ScoreComponent("repeat", repeat_pts, max_repeat, detail))

    # 2. breadth -------------------------------------------------------------
    max_breadth = float(w.get("breadth", 20))
    n_families = int(conv["family"].nunique())
    breadth_pts = min(max_breadth, n_families * (max_breadth / 6.0))
    score.components.append(ScoreComponent(
        "breadth", breadth_pts, max_breadth,
        f"{n_families} distinct conviction family(ies) on the buy side.",
    ))

    # 3. size ----------------------------------------------------------------
    max_size = float(w.get("size", 20))
    value = float(conv["value"].sum())
    if market_cap:
        pct = value / market_cap * 100
        size_pts = min(max_size, pct / 3.0 * max_size)   # 3% of mcap = full marks
        size_detail = f"Rs {value/1e7:,.0f} cr absorbed = {pct:.2f}% of market cap."
    elif adv_value:
        mult = value / adv_value
        size_pts = min(max_size, mult / 20.0 * max_size)  # 20x ADV = full marks
        size_detail = f"Rs {value/1e7:,.0f} cr absorbed = {mult:.1f}x 20-day ADV."
    else:
        size_pts = min(max_size, value / 5e9 * max_size)  # Rs 500 cr = full marks
        size_detail = f"Rs {value/1e7:,.0f} cr absorbed (no market cap/ADV reference)."
    score.components.append(ScoreComponent("size", size_pts, max_size, size_detail))

    # 4. price ladder --------------------------------------------------------
    max_ladder = float(w.get("ladder", 15))
    dates = sorted(conv["date"].unique())
    if len(dates) >= 2:
        mid = len(dates) // 2
        early = conv[conv["date"].isin(dates[:mid])]
        late = conv[conv["date"].isin(dates[mid:])]
        p_early, p_late = weighted_avg_price(early), weighted_avg_price(late)
        drift = ((p_late / p_early - 1) * 100) if p_early else 0.0
        ladder_pts = max(0.0, min(max_ladder, (drift + 5) / 15 * max_ladder))
        ladder_detail = (
            f"Later purchases at Rs {p_late:,.2f} vs earlier Rs {p_early:,.2f} ({drift:+.1f}%). "
            + ("Institutions are paying up." if drift > 0 else "Institutions are averaging down.")
        )
    else:
        ladder_pts = max_ladder * 0.4
        ladder_detail = "Single session of conviction buying — no price ladder to read."
    score.components.append(ScoreComponent("ladder", ladder_pts, max_ladder, ladder_detail))

    # 5. supply quality ------------------------------------------------------
    supply_pts, supply_detail = _supply_points(supply, float(w.get("supply", 20)))
    score.components.append(ScoreComponent("supply", supply_pts, float(w.get("supply", 20)), supply_detail))

    score.total = sum(c.points for c in score.components)
    score.grade = _grade(score.total, cfg)
    return score


def _supply_points(supply: SupplyProfile, max_points: float) -> tuple[float, str]:
    if supply.promoter_selling:
        return 0.0, f"Promoter/insider on the sell side. {supply.promoter_note}"
    table = {
        "CONVICTION": 1.0,
        "AGENCY": 0.8,
        "HEDGE": 0.6,
        "OTHER": 0.5,
        "EXIT": 0.35,
        "PROMOTER": 0.0,
    }
    factor = table.get(supply.dominant_tier, 0.5)
    return max_points * factor, f"Dominant supply: {supply.description}. {supply.implication}"
