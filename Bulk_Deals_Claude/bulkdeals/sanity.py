"""Sanity assertions.

The old pipeline made claims no one checked. Every report now carries its own
audit block instead.

Note on the market-cap check specifically: it is a guard against gross feed
corruption, not against the duplication defects. The old inflated Biocon figure
was Rs 4,780 crore against a ~Rs 63,600 crore market cap — 7.5%, well inside any
sane threshold. Duplication is caught upstream by the dedupe stages and by the
buy/sell leg reconciliation below.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

import pandas as pd

from .config import Config, load_config
from .data_loader import LoadResult, buys, leg_asymmetry_pct, sells

SEVERITY_ORDER = {"INFO": 0, "WARN": 1, "ERROR": 2}


@dataclass
class Check:
    name: str
    severity: str          # INFO | WARN | ERROR
    message: str
    value: float | None = None


@dataclass
class SanityReport:
    checks: list[Check] = field(default_factory=list)

    def add(self, name: str, severity: str, message: str, value: float | None = None) -> None:
        self.checks.append(Check(name, severity, message, value))

    @property
    def worst(self) -> str:
        return max((c.severity for c in self.checks), key=lambda s: SEVERITY_ORDER[s], default="INFO")

    @property
    def failed(self) -> bool:
        return self.worst == "ERROR"

    def problems(self) -> list[Check]:
        return [c for c in self.checks if c.severity in ("WARN", "ERROR")]

    def as_dicts(self) -> list[dict]:
        return [c.__dict__ for c in self.checks]


def run_checks(
    load: LoadResult,
    cfg: Config | None = None,
    market_cap: float | None = None,
    lookback_df: pd.DataFrame | None = None,
) -> SanityReport:
    cfg = cfg or load_config()
    rep = SanityReport()
    df = load.df
    st = load.stats

    rep.add("rows", "INFO", f"{st.raw_rows} raw rows -> {st.clean_rows} clean rows.", st.clean_rows)
    scope = lookback_df if lookback_df is not None else df

    if df.empty:
        rep.add("empty", "ERROR", "No usable rows after cleaning.")
        return rep

    # 1. duplicate pressure
    warn_ratio = float(cfg.get("sanity.warn_dedupe_ratio_pct", 15.0))
    if st.duplicate_rows or st.rollup_rows:
        sev = "WARN" if st.dedupe_ratio_pct >= warn_ratio else "INFO"
        rep.add(
            "duplicates", sev,
            f"{st.duplicate_rows} duplicate exchange report(s) and {st.rollup_rows} Bulk/Block "
            f"roll-up component(s) collapsed — {st.dedupe_ratio_pct:.1f}% of rows. "
            "Raw sums would have been inflated.",
            st.dedupe_ratio_pct,
        )
    else:
        rep.add("duplicates", "INFO", "No duplicate exchange reports found.", 0)

    # 2. buy/sell leg symmetry per day, inside the analysed window only
    max_asym = float(cfg.get("sanity.max_leg_asymmetry_pct", 20.0))
    skewed: list[str] = []
    for date, day in scope.groupby("date"):
        a = leg_asymmetry_pct(day)
        if a > max_asym:
            skewed.append(f"{pd.Timestamp(date):%Y-%m-%d} ({a:.0f}%)")
    if skewed:
        rep.add(
            "leg_symmetry", "WARN",
            "Buy and sell legs disagree on " + ", ".join(skewed[:5])
            + ". Transferred quantity uses the smaller leg.",
            len(skewed),
        )
    else:
        rep.add("leg_symmetry", "INFO", "Buy/sell legs reconcile on every date.", 0)

    # 3. absorption vs market cap — the check that would have caught the old bug
    absorbed = float(buys(scope)["value"].sum())
    if market_cap and market_cap > 0:
        pct = absorbed / market_cap * 100.0
        limit = float(cfg.get("sanity.max_absorbed_pct_of_mcap", 25.0))
        sev = "ERROR" if pct > limit * 2 else ("WARN" if pct > limit else "INFO")
        rep.add(
            "absorption_vs_mcap", sev,
            f"Purchases in scope = Rs {absorbed/1e7:,.0f} cr = {pct:.1f}% of market cap "
            f"(Rs {market_cap/1e7:,.0f} cr).",
            pct,
        )
    else:
        rep.add(
            "absorption_vs_mcap", "INFO",
            f"Purchases in scope = Rs {absorbed/1e7:,.0f} cr. Market cap unavailable, "
            "cross-check skipped.",
            absorbed,
        )

    # 4. promoter-category availability — never pass silently
    has_category = any(c in df.columns for c in ("client_category", "category"))
    promoter_rows = int((df["tier"] == "PROMOTER").sum())
    if not has_category and promoter_rows == 0:
        rep.add(
            "promoter_data", "WARN",
            "No 'Client Category' column in this feed; promoter/insider detection falls back "
            "to name patterns only. Absence of a red flag is NOT proof of no insider selling.",
        )
    elif promoter_rows:
        rep.add("promoter_data", "INFO", f"{promoter_rows} promoter/insider row(s) identified by name.", promoter_rows)

    # 5. price plausibility
    bad_price = int((df["price"] <= 0).sum())
    if bad_price:
        rep.add("prices", "WARN", f"{bad_price} row(s) have a non-positive price.", bad_price)

    # 6. stale / future dates
    latest = pd.Timestamp(df["date"].max())
    horizon = datetime.now() + timedelta(days=int(cfg.get("sanity.max_future_days", 2)))
    if latest.to_pydatetime() > horizon:
        rep.add("dates", "WARN", f"Latest deal date {latest:%Y-%m-%d} is in the future.", None)
    age_days = (datetime.now() - latest.to_pydatetime()).days
    if age_days > 30:
        rep.add("dates", "WARN", f"Most recent deal is {age_days} days old; levels may be stale.", age_days)

    # 7. unclassified money
    unknown_value = float(df[df["tier"] == "OTHER"]["value"].sum())
    total_value = float(df["value"].sum()) or 1.0
    share = unknown_value / total_value * 100
    if share > 40:
        rep.add(
            "classification", "WARN",
            f"{share:.0f}% of traded value is from unclassified entities. "
            "Consider adding patterns to config/institutions.yaml.",
            share,
        )
    else:
        rep.add("classification", "INFO", f"{100-share:.0f}% of traded value is classified.", 100 - share)

    return rep
