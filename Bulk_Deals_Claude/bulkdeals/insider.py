"""Insider / SAST disclosures — a separate population from bulk deals.

This feed answers the question the bulk-deal sheet cannot: *what are the people
who run the company doing with their own shares?* It carries a Client Category
column, so promoter identity is stated rather than guessed from a name.

It is deliberately NOT merged into the deals ledger. The two describe different
things — a bulk deal is one trade on one day, an insider disclosure is a change
in holding over a period — and summing them would be meaningless.

The `Mode` column is what makes this usable. Only open-market transactions
carry a conviction signal:

    Market Purchase   -> the insider spent their own money        (bullish)
    Market Sale       -> the insider took money off the table     (bearish)
    Allotment         -> preferential issue or ESOP, price often 0 (no signal)
    Gift / Inter-se   -> reshuffling inside the family or group    (no signal)
    Pledge Creation   -> shares posted as loan collateral          (risk flag)

Counting every "Acquisition" as bullish would have read 35 buys in one day's
sheet when only 26 were real purchases, four were allotments at zero price and
four were gifts.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any

import pandas as pd

from .config import Config, load_config
from .entities import normalise_stock
from .logging_setup import get_logger

log = get_logger("insider")

COLUMN_ALIASES: dict[str, list[str]] = {
    "stock": ["stock", "stock name", "company"],
    "isin": ["isin"],
    "code": ["code", "symbol"],
    "person_raw": ["client name", "name of the acquirer/disposer", "acquirer name", "name"],
    "category": ["client category", "category", "person category"],
    # The per-stock export writes "Action*"; the multi-stock one writes "Action".
    "action": ["action", "action*", "acquisition/disposal", "type of transaction"],
    "reported": ["reported to exchange", "reported to/by exchange",
                 "date of intimation", "reported date"],
    "value_reported": ["value", "transaction value"],
    "regulation": ["regulation (insider/sast)", "regulation", "disclosure type"],
    "quantity": ["quantity", "no. of securities", "securities acquired/disposed"],
    "post_holding": ["post transaction holding", "holding post transaction", "post holding"],
    "traded_pct": ["traded %", "% traded", "% of share capital"],
    "price": ["avg. price", "average price", "price"],
    "period": ["period", "date of transaction"],
    "security_type": ["security type", "type of security"],
    "mode": ["mode", "mode of acquisition"],
    "ltp": ["last traded price", "ltp"],
}

REQUIRED = ("person_raw", "quantity")

# Category -> how close this person is to the company's decisions.
CATEGORY_TIERS: list[tuple[str, str]] = [
    (r"PROMOTER AND DIRECTOR", "PROMOTER_DIRECTOR"),
    (r"PROMOTER GROUP", "PROMOTER_GROUP"),
    (r"PROMOTER IMMEDIATE RELATIVE", "PROMOTER_RELATIVE"),
    (r"\bPROMOTER\b", "PROMOTER"),
    (r"\bDIRECTOR\b", "DIRECTOR"),
    (r"DESIGNATED PERSON", "DESIGNATED_PERSON"),
    (r"\bTRUST\b", "TRUST"),
    (r"EMPLOYEE", "EMPLOYEE"),
]

PROMOTER_TIERS = ("PROMOTER", "PROMOTER_GROUP", "PROMOTER_DIRECTOR", "PROMOTER_RELATIVE")
INSIDER_TIERS = PROMOTER_TIERS + ("DIRECTOR", "DESIGNATED_PERSON")

# Mode -> signal. Only open-market activity means anything about conviction.
MODE_SIGNALS: list[tuple[str, str]] = [
    (r"MARKET PURCHASE", "OPEN_MARKET_BUY"),
    (r"MARKET SALE", "OPEN_MARKET_SELL"),
    (r"PLEDGE|INVOCATION|REVOCATION", "PLEDGE"),
    (r"ALLOTMENT|ESOP|PREFERENTIAL", "ALLOTMENT"),
    (r"GIFT|INTER.?SE|TRANSMISSION|SUCCESSION", "TRANSFER"),
    (r"AMALGAMATION|MERGER|DEMERGER|ARRANGEMENT|SCHEME", "CORPORATE_ACTION"),
    (r"OFF ?MARKET", "OFF_MARKET"),
]

SIGNAL_MEANING = {
    "OPEN_MARKET_BUY": "bought in the open market with their own money",
    "OPEN_MARKET_SELL": "sold into the open market",
    "PLEDGE": "pledged shares as collateral",
    "ALLOTMENT": "received an allotment (no money committed at market price)",
    "TRANSFER": "gift or intra-group transfer (no economic change)",
    "CORPORATE_ACTION": "shares moved via a scheme of arrangement",
    "OFF_MARKET": "negotiated off-market transaction",
    "UNKNOWN": "mode not stated",
}

_PERIOD = re.compile(r"(\d{1,2}\s+\w{3}\s+\d{4})")


@dataclass
class InsiderLoadResult:
    df: pd.DataFrame
    raw_rows: int = 0
    junk_rows: int = 0
    duplicate_rows: int = 0
    warnings: list[str] = field(default_factory=list)

    @property
    def empty(self) -> bool:
        return self.df.empty


def is_insider_sheet(headers: set[str]) -> bool:
    return {"post transaction holding", "period", "mode"}.issubset(headers)


def _clean_header(name: Any) -> str:
    return str(name).strip().strip('"').strip("'").lower()


def _tier_for(category: str) -> str:
    text = str(category or "").upper()
    for pattern, tier in CATEGORY_TIERS:
        if re.search(pattern, text):
            return tier
    return "OTHER"


def _signal_for(mode: str, action: str) -> str:
    text = str(mode or "").upper()
    for pattern, signal in MODE_SIGNALS:
        if re.search(pattern, text):
            return signal
    # Mode missing: fall back to the action, but never call it open-market.
    act = str(action or "").upper()
    if "ACQUISITION" in act or "DISPOSAL" in act:
        return "UNKNOWN"
    return "UNKNOWN"


def _parse_period(value: Any) -> tuple[pd.Timestamp | None, pd.Timestamp | None]:
    """"03 Sep 2026 03 Sep 2026" -> (start, end)."""
    found = _PERIOD.findall(str(value or ""))
    if not found:
        return None, None
    try:
        start = pd.to_datetime(found[0], format="%d %b %Y")
        end = pd.to_datetime(found[-1], format="%d %b %Y")
        return start, end
    except (ValueError, TypeError):
        return None, None


def load_insider(
    path: str | Path, cfg: Config | None = None, stock_name: str | None = None
) -> InsiderLoadResult:
    """`stock_name` supplies the company for per-stock exports, which carry no
    Stock column (the same convention as the StockDeals bulk sheets)."""
    cfg = cfg or load_config()
    path = Path(path)
    raw = pd.read_excel(path) if path.suffix.lower() in {".xlsx", ".xls"} else pd.read_csv(path)

    header_map = {_clean_header(c): c for c in raw.columns}
    df = pd.DataFrame(index=raw.index)
    for canon, aliases in COLUMN_ALIASES.items():
        for alias in aliases:
            if alias in header_map:
                df[canon] = raw[header_map[alias]]
                break
        else:
            df[canon] = pd.NA

    missing = [c for c in REQUIRED if df[c].isna().all()]
    if missing:
        raise ValueError(f"{path.name}: not an insider sheet (missing {missing})")

    result = InsiderLoadResult(df=df, raw_rows=len(raw))

    for col in ("quantity", "post_holding", "traded_pct", "price", "ltp", "value_reported"):
        text = df[col].astype("string")
        # Post-holding arrives as "0\n   \n   (0%)" in the per-stock export.
        text = text.str.replace(r"\(.*?\)", "", regex=True)
        text = text.str.replace(r"[\s,]+", "", regex=True)
        text = text.str.replace("-", "", regex=False)
        df[col] = pd.to_numeric(text, errors="coerce").astype("float64")

    for col in ("stock", "person_raw", "category", "action", "mode",
                "security_type", "isin", "code", "regulation"):
        df[col] = df[col].astype("string").str.strip()

    periods = [_parse_period(v) for v in df["period"]]
    df["period_start"] = [p[0] for p in periods]
    df["period_end"] = [p[1] for p in periods]
    df["reported"] = pd.to_datetime(df["reported"], errors="coerce").dt.normalize()
    # The transaction date is what matters; the reporting date can lag by days.
    df["date"] = df["period_end"].fillna(df["reported"])

    junk = df["person_raw"].isna() | (df["person_raw"].fillna("").str.len() < 2) | df["quantity"].isna()
    result.junk_rows = int(junk.sum())
    if result.junk_rows:
        result.warnings.append(f"Dropped {result.junk_rows} unparseable row(s).")
    df = df[~junk].copy()

    if stock_name:
        df["stock"] = df["stock"].fillna(stock_name)
        if df["stock"].isna().all() or (df["stock"].fillna("") == "").all():
            df["stock"] = stock_name
    df["stock_key"] = [normalise_stock(s) for s in df["stock"].fillna("")]
    df["person"] = df["person_raw"].str.upper().str.replace(r"[^A-Z0-9 ]+", " ", regex=True)
    df["person"] = df["person"].str.replace(r"\s+", " ", regex=True).str.strip()
    df["insider_tier"] = [_tier_for(c) for c in df["category"].fillna("")]
    df["signal"] = [_signal_for(m, a) for m, a in zip(df["mode"].fillna(""), df["action"].fillna(""))]
    df["is_promoter"] = df["insider_tier"].isin(PROMOTER_TIERS)
    computed = df["price"].fillna(0.0) * df["quantity"].fillna(0.0)
    df["value"] = df["value_reported"].where(df["value_reported"].notna() & (df["value_reported"] > 0),
                                             computed)
    df["source_file"] = path.name

    # Price is deliberately excluded: the same Avenue Supermarts sale is
    # published as 3662.18 in one export and 3662.20 in another. Stock, person,
    # date, direction and size already identify a transaction uniquely.
    keys = ["stock_key", "person", "date", "signal", "quantity"]
    dup = df.duplicated(subset=keys, keep="first")
    result.duplicate_rows = int(dup.sum())
    if result.duplicate_rows:
        result.warnings.append(f"Collapsed {result.duplicate_rows} duplicate disclosure(s).")
    df = df[~dup].copy()

    zero_priced = int(((df["price"].fillna(0) == 0) & (df["signal"] == "OPEN_MARKET_BUY")).sum())
    if zero_priced:
        result.warnings.append(
            f"{zero_priced} open-market purchase(s) reported at zero price; their value is unknown."
        )

    result.df = df.reset_index(drop=True)
    log.debug("%s: %d raw -> %d insider rows", path.name, result.raw_rows, len(result.df))
    return result


# --------------------------------------------------------------------------- #
# analysis


@dataclass
class InsiderSummary:
    stock: str = ""
    window_days: int = 0
    verdict: str = "NO_DATA"        # BUYING | SELLING | MIXED | NEUTRAL | NO_DATA
    headline: str = ""
    promoter_buy_qty: float = 0.0
    promoter_buy_value: float = 0.0
    promoter_sell_qty: float = 0.0
    promoter_sell_value: float = 0.0
    net_qty: float = 0.0
    buyers: list[dict] = field(default_factory=list)
    sellers: list[dict] = field(default_factory=list)
    pledges: list[dict] = field(default_factory=list)
    structural: list[dict] = field(default_factory=list)
    non_signal: list[dict] = field(default_factory=list)
    latest_holding: float | None = None
    notes: list[str] = field(default_factory=list)

    @property
    def promoter_selling(self) -> bool:
        return self.promoter_sell_qty > 0

    @property
    def promoter_buying(self) -> bool:
        return self.promoter_buy_qty > 0

    def as_dict(self) -> dict:
        d = asdict(self)
        d["promoter_selling"] = self.promoter_selling
        d["promoter_buying"] = self.promoter_buying
        return d


def _people(frame: pd.DataFrame) -> list[dict]:
    if frame.empty:
        return []
    g = (
        frame.groupby(["person", "insider_tier"], dropna=False)
        .agg(quantity=("quantity", "sum"), value=("value", "sum"),
             dates=("date", lambda s: sorted({pd.Timestamp(d).strftime("%Y-%m-%d")
                                              for d in s if pd.notna(d)})))
        .sort_values("quantity", ascending=False)
    )
    return [
        {"person": idx[0], "tier": idx[1], "quantity": float(r.quantity),
         "value": float(r.value), "dates": list(r.dates)}
        for idx, r in g.head(8).iterrows()
    ]


def summarise(df: pd.DataFrame, stock: str = "", window_days: int = 0) -> InsiderSummary:
    """Reduce a stock's insider rows to one verdict."""
    out = InsiderSummary(stock=stock, window_days=window_days)
    if df.empty:
        out.headline = "No insider or SAST disclosures on file for this stock."
        return out

    promoters = df[df["is_promoter"]]
    buys = promoters[promoters["signal"] == "OPEN_MARKET_BUY"]
    sells = promoters[promoters["signal"] == "OPEN_MARKET_SELL"]

    out.promoter_buy_qty = float(buys["quantity"].sum())
    out.promoter_buy_value = float(buys["value"].sum())
    out.promoter_sell_qty = float(sells["quantity"].sum())
    out.promoter_sell_value = float(sells["value"].sum())
    out.net_qty = out.promoter_buy_qty - out.promoter_sell_qty
    out.buyers = _people(buys)
    out.sellers = _people(sells)

    pledge = df[df["signal"] == "PLEDGE"]
    out.pledges = _people(pledge)

    # Off-market and scheme-of-arrangement rows carry no conviction signal, but a
    # 61.9% block moving between group entities is a change of control and must
    # not be silently dropped just because it is not a market trade.
    structural = df[
        df["signal"].isin(["OFF_MARKET", "CORPORATE_ACTION"])
        & (df["traded_pct"].fillna(0) >= 1.0)
    ]
    if not structural.empty:
        for _, row in structural.sort_values("traded_pct", ascending=False).head(6).iterrows():
            out.structural.append({
                "person": str(row["person"]),
                "action": str(row["action"]),
                "mode": str(row["mode"]),
                "quantity": float(row["quantity"]),
                "equity_pct": float(row["traded_pct"] or 0),
                "date": pd.Timestamp(row["date"]).strftime("%Y-%m-%d") if pd.notna(row["date"]) else "",
            })
        biggest = structural["traded_pct"].max()
        out.notes.append(
            f"STRUCTURAL: {len(structural)} off-market / scheme transfer(s), the largest "
            f"{biggest:.2f}% of equity. These move shares between entities rather than "
            "through the market — read as a restructuring or change of control, not as "
            "promoter conviction either way."
        )

    ignored = df[df["signal"].isin(["ALLOTMENT", "TRANSFER", "CORPORATE_ACTION", "UNKNOWN"])]
    if not ignored.empty:
        counts = ignored["signal"].value_counts()
        out.non_signal = [{"signal": k, "rows": int(v)} for k, v in counts.items()]
        out.notes.append(
            "Excluded from the verdict: "
            + ", ".join(f"{int(v)} {SIGNAL_MEANING.get(k, k)}" for k, v in counts.items())
            + "."
        )

    holdings = df.dropna(subset=["post_holding"]).sort_values("date")
    if not holdings.empty:
        out.latest_holding = float(holdings["post_holding"].iloc[-1])

    if out.promoter_buy_qty and out.promoter_sell_qty:
        out.verdict = "MIXED"
    elif out.promoter_buy_qty:
        out.verdict = "BUYING"
    elif out.promoter_sell_qty:
        out.verdict = "SELLING"
    elif not df.empty:
        out.verdict = "NEUTRAL"

    out.headline = {
        "BUYING": (f"Promoters bought {int(out.promoter_buy_qty):,} shares in the open market"
                   f"{_val(out.promoter_buy_value)}. Insiders adding with their own money is the "
                   "strongest corroboration an institutional block can get."),
        "SELLING": (f"Promoters sold {int(out.promoter_sell_qty):,} shares into the open market"
                    f"{_val(out.promoter_sell_value)}. The people who know most are reducing."),
        "MIXED": (f"Promoters both bought ({int(out.promoter_buy_qty):,}) and sold "
                  f"({int(out.promoter_sell_qty):,}) — net "
                  f"{int(out.net_qty):+,} shares."),
        "NEUTRAL": ("Insider disclosures exist but none are open-market trades — allotments, "
                    "gifts and intra-group transfers carry no conviction signal."),
        "NO_DATA": "No insider or SAST disclosures on file for this stock.",
    }[out.verdict]

    if out.pledges:
        out.notes.append(
            f"PLEDGE ACTIVITY: {len(out.pledges)} insider(s) pledged shares as collateral. "
            "Pledged promoter stock can be force-sold if the price falls."
        )
    return out


def _val(value: float) -> str:
    if not value:
        return " (value not disclosed)"
    if value >= 1e7:
        return f" worth Rs {value/1e7:,.2f} cr"
    return f" worth Rs {value/1e5:,.2f} lakh"
