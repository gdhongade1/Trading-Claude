"""Tradeability screen.

A block deal in a stock that normally trades 7,668 shares a day is real
information, but it is not a trade you can take: the spread is wide, one block
dominates price discovery, and the "levels" describe an auction that barely
exists. Spectrum Electrical showed a Rs 30 cr institutional purchase against a
median turnover of Rs 1.69 cr a day.

All thresholds use MEDIAN daily activity, never the mean. The block deal itself
falls inside its own 20-day window and inflates the average — Corona Remedies
reads Rs 11.40 cr mean against Rs 2.83 cr median, a 4x overstatement of how
liquid it really is.
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict

from .config import Config, load_config
from .market_data import Quote


@dataclass
class LiquidityCheck:
    verdict: str = "UNKNOWN"        # PASS | FAIL | UNKNOWN
    reasons: list[str] = field(default_factory=list)
    adv_shares_median: float | None = None
    adv_value_median: float | None = None
    min_daily_shares: float | None = None
    deal_to_adv_ratio: float | None = None

    @property
    def failed(self) -> bool:
        return self.verdict == "FAIL"

    def as_dict(self) -> dict:
        return asdict(self)

    def summary(self) -> str:
        if self.verdict == "UNKNOWN":
            return "liquidity unknown (no market data)"
        vol = f"{self.adv_shares_median:,.0f}" if self.adv_shares_median else "?"
        val = f"Rs {self.adv_value_median/1e7:,.2f} cr" if self.adv_value_median else "?"
        return f"median {vol} shares/day, {val}/day"


def _median_or_mean(quote: Quote) -> tuple[float | None, float | None]:
    """Prefer the median; fall back to the mean for cache entries predating it."""
    shares = quote.adv_shares_median if quote.adv_shares_median is not None else quote.adv_shares
    value = quote.adv_value_median if quote.adv_value_median is not None else quote.adv_value
    return shares, value


def assess(
    quote: Quote | None,
    deal_value: float | None = None,
    cfg: Config | None = None,
) -> LiquidityCheck:
    """`deal_value` is ONE block, never a multi-day total.

    The ratio test asks whether a single trade dwarfs a normal session — Corona
    Remedies' Rs 315 cr block against Rs 2.83 cr/day is 111x, meaning the block
    *was* the market. Feeding it 90 days of cumulative buying instead compares a
    quarter's accumulation to one day and flags perfectly liquid stocks: Biocon
    absorbed Rs 3,054 cr over the window against Rs 95 cr/day, which is 32x and
    means nothing. Pass None when you only want the absolute floors.
    """
    cfg = cfg or load_config()
    check = LiquidityCheck()

    if not cfg.get("liquidity.enabled", True):
        check.verdict = "PASS"
        check.reasons.append("Liquidity screen disabled in settings.")
        return check

    if quote is None:
        check.reasons.append(
            "No market data, so tradeability could not be verified. Not filtered — "
            "add the symbol to config/symbols.yaml to screen it."
        )
        return check

    shares, value = _median_or_mean(quote)
    check.adv_shares_median = shares
    check.adv_value_median = value
    check.min_daily_shares = quote.min_daily_shares

    if shares is None and value is None:
        check.reasons.append("No volume history available.")
        return check

    min_value = float(cfg.get("liquidity.min_median_adv_value_inr", 50_000_000))
    min_shares = float(cfg.get("liquidity.min_median_adv_shares", 25_000))
    max_ratio = float(cfg.get("liquidity.max_deal_to_adv_ratio", 25.0))
    min_floor = float(cfg.get("liquidity.min_any_day_shares", 0))

    problems: list[str] = []
    if value is not None and value < min_value:
        problems.append(
            f"Median turnover Rs {value/1e7:,.2f} cr/day is below the "
            f"Rs {min_value/1e7:,.2f} cr floor."
        )
    if shares is not None and shares < min_shares:
        problems.append(
            f"Median volume {shares:,.0f} shares/day is below the {min_shares:,.0f} floor."
        )
    if min_floor and quote.min_daily_shares is not None and quote.min_daily_shares < min_floor:
        problems.append(
            f"Thinnest session traded only {quote.min_daily_shares:,.0f} shares."
        )
    if deal_value and value:
        check.deal_to_adv_ratio = deal_value / value
        if check.deal_to_adv_ratio > max_ratio:
            problems.append(
                f"The block is {check.deal_to_adv_ratio:,.0f}x a normal day's turnover "
                f"(limit {max_ratio:,.0f}x) — no continuous market to enter or exit against."
            )

    check.verdict = "FAIL" if problems else "PASS"
    check.reasons = problems or [f"Tradeable: {check.summary()}."]
    return check
