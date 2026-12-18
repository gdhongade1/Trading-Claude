"""Single ingestion path: load -> canonicalise -> clean -> DEDUPE -> classify.

Both the daily scanner and the deep dive consume this. Nothing else in the
codebase is allowed to read a raw spreadsheet.

The deduplication step is the most important line of code in the project.
Trendlyne reports one exchange trade under multiple `Deal Type` labels and once
per exchange, e.g. ICICI Prudential MF's single 18,437,500-share Biocon purchase
on 2026-07-14 appears three times (BSE/Block, NSE/Bulk, NSE/Block). Summing the
raw rows overstates that buyer by 2.4x.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from .config import Config, load_config
from .entities import is_promoter, normalise_stock, resolve_series
from .logging_setup import get_logger

log = get_logger("loader")

# canonical column -> accepted source headers (case/space insensitive)
COLUMN_ALIASES: dict[str, list[str]] = {
    "stock": ["stock", "stock name", "company", "company name", "security name", "scrip"],
    "isin": ["isin"],
    "code": ["code", "symbol", "scrip code", "nse code", "bse code"],
    "client_raw": ["client name", "client", "name of the client", "clientname"],
    "exchange": ["exchange", "exch"],
    "deal_type": ["deal type", "type", "dealtype"],
    "action": ["action", "buy/sell", "transaction type", "deal", "buy sell"],
    "date": ["date", "deal date", "trade date"],
    "price": ["average price", "avg. price", "avg price", "trade price", "price", "wap"],
    "quantity": ["quantity", "qty", "quantity traded", "no. of shares", "shares"],
    "traded_pct": ["traded %", "% traded", "traded percent", "% of equity", "traded pct"],
    "ltp": ["last traded price", "ltp", "close", "close price"],
    "intraday": ["intraday", "is intraday"],
}

REQUIRED = ("client_raw", "action", "date", "price", "quantity")

# Other Trendlyne exports that look similar but describe a different population.
# Ingesting them alongside bulk/block deals would silently mix incompatible data,
# so they are identified by their distinctive columns and refused by name.
FOREIGN_SCHEMAS: list[tuple[str, set[str], str]] = [
    (
        "Insider Trades / SAST disclosure",
        {"post transaction holding", "period", "mode"},
        "This is the insider/SAST disclosure export, not the bulk & block deals "
        "export. It reports holding changes over a period rather than individual "
        "trades, so its quantities are not comparable. Re-download from the "
        "Bulk & Block Deals page.",
    ),
    (
        "Shareholding pattern",
        {"shareholding %", "quarter"},
        "This is a shareholding-pattern export, not a deals export.",
    ),
]


class UnsupportedSchemaError(ValueError):
    """The file parses, but it is not a bulk/block deals export."""


def _detect_foreign_schema(headers: set[str]) -> tuple[str, str] | None:
    for name, signature, advice in FOREIGN_SCHEMAS:
        if signature.issubset(headers):
            return name, advice
    return None

CANONICAL_ORDER = [
    "stock", "stock_key", "symbol_hint", "isin", "code", "client_raw", "client", "client_key", "family", "tier",
    "exchange", "deal_type", "action", "date", "price", "quantity", "value",
    "traded_pct", "ltp", "intraday", "source_file",
]


@dataclass
class LoadStats:
    source: str = ""
    raw_rows: int = 0
    junk_rows: int = 0
    duplicate_rows: int = 0
    rollup_rows: int = 0
    intraday_rows: int = 0
    zero_qty_rows: int = 0
    clean_rows: int = 0

    @property
    def dedupe_ratio_pct(self) -> float:
        base = self.raw_rows - self.junk_rows
        return ((self.duplicate_rows + self.rollup_rows) / base * 100.0) if base else 0.0

    def as_dict(self) -> dict[str, Any]:
        d = self.__dict__.copy()
        d["dedupe_ratio_pct"] = round(self.dedupe_ratio_pct, 2)
        return d


@dataclass
class LoadResult:
    df: pd.DataFrame
    stats: LoadStats
    warnings: list[str] = field(default_factory=list)
    dropped_duplicates: pd.DataFrame | None = None

    @property
    def empty(self) -> bool:
        return self.df.empty


# --------------------------------------------------------------------------- #
# helpers


def _read_any(path: Path) -> pd.DataFrame:
    suffix = path.suffix.lower()
    if suffix in {".xlsx", ".xls", ".xlsm"}:
        return pd.read_excel(path)
    if suffix in {".csv", ".txt"}:
        return pd.read_csv(path)
    raise ValueError(f"Unsupported file type: {path.name}")


def _clean_header(name: Any) -> str:
    return str(name).strip().strip('"').strip("'").lower()


def _map_columns(df: pd.DataFrame) -> tuple[pd.DataFrame, list[str]]:
    header_map = {_clean_header(c): c for c in df.columns}
    out = pd.DataFrame(index=df.index)
    found: list[str] = []
    for canon, aliases in COLUMN_ALIASES.items():
        for alias in aliases:
            if alias in header_map:
                out[canon] = df[header_map[alias]]
                found.append(canon)
                break
    return out, found


def _to_number(series: pd.Series) -> pd.Series:
    """Parse to plain numpy float64, never a nullable extension dtype.

    pandas 3.0's to_numeric on a string column returns Int64/Float64 masked
    arrays. Those propagate into every downstream numpy call and into
    pivot_table(fill_value=...), which raises on them. Money is float here,
    uniformly, so the rest of the codebase never has to think about it.
    """
    text = series.astype("string").str.replace(",", "", regex=False)
    text = text.str.replace("%", "", regex=False).str.replace("₹", "", regex=False)
    text = text.str.strip()
    return pd.to_numeric(text, errors="coerce").astype("float64")


def _to_date(series: pd.Series) -> pd.Series:
    if pd.api.types.is_datetime64_any_dtype(series):
        return pd.to_datetime(series, errors="coerce").dt.normalize()
    text = series.astype("string").str.strip()
    parsed = pd.to_datetime(text, errors="coerce", format="mixed")
    missing = parsed.isna() & text.notna()
    if missing.any():
        retry = pd.to_datetime(text[missing], errors="coerce", dayfirst=True)
        parsed = parsed.copy()
        parsed[missing] = retry
    return parsed.dt.normalize()


def _norm_action(series: pd.Series) -> pd.Series:
    text = series.astype("string").str.upper().str.strip()
    out = pd.Series(pd.NA, index=series.index, dtype="string")
    out[text.str.contains("PURCHASE|BUY", na=False)] = "BUY"
    out[text.str.contains("SELL|SALE|DISPOSAL", na=False)] = "SELL"
    exact_b = text.fillna("") == "B"
    exact_s = text.fillna("") == "S"
    out[exact_b] = "BUY"
    out[exact_s] = "SELL"
    return out


def _collapse_rollups(
    df: pd.DataFrame, tolerance_pct: float, price_tolerance_pct: float = 5.0
) -> tuple[pd.DataFrame, int]:
    """Drop Block components already covered by the same client's Bulk total.

    Both disclosures are published for one economic trade. On Biocon 2026-09-09
    Activ Pine's Bulk row (16,581,180) and its own Block components (10,754,166)
    were both counted, inflating the sell leg by 65% against a buy leg of
    16,581,180.

    Price is deliberately NOT part of the grouping key: the Bulk row carries the
    client's volume-weighted price for the whole day while the Block rows carry
    each trade's own price. Fosun's Gland Pharma sale on 2026-09-04 shows the
    gap — Bulk at 2,827.38 / 2,833.45 against Block at 2,826.60 — which kept the
    two sides apart and left the sell leg 57% overstated. Prices must still be
    close, which `price_tolerance_pct` enforces.
    """
    if df.empty or "deal_type" not in df.columns:
        return df, 0

    kind = df["deal_type"].astype("string").str.upper().fillna("")
    is_bulk = kind.str.contains("BULK", na=False)
    is_block = kind.str.contains("BLOCK", na=False)
    if not (is_bulk.any() and is_block.any()):
        return df, 0

    keys = [k for k in ("stock_key", "client_key", "date", "action", "exchange") if k in df.columns]
    qty_factor = 1 - tolerance_pct / 100.0

    drop_index: list = []
    work = df.assign(_bulk=is_bulk, _block=is_block)
    for _, group in work.groupby(keys, dropna=False):
        bulk = group[group["_bulk"]]
        block = group[group["_block"]]
        if bulk.empty or block.empty:
            continue
        bulk_qty, block_qty = float(bulk["quantity"].sum()), float(block["quantity"].sum())
        if bulk_qty < block_qty * qty_factor:
            continue                      # the Bulk row does not cover the components
        bulk_px = float((bulk["price"] * bulk["quantity"]).sum() / bulk_qty) if bulk_qty else 0.0
        block_px = float((block["price"] * block["quantity"]).sum() / block_qty) if block_qty else 0.0
        if bulk_px > 0 and abs(bulk_px - block_px) / bulk_px * 100 > price_tolerance_pct:
            continue                      # too far apart to be the same trade
        drop_index.extend(block.index.tolist())

    if not drop_index:
        return df, 0
    return df.drop(index=drop_index), len(drop_index)


def _family_collisions(df: pd.DataFrame) -> list[str]:
    """Two entities of one group, same day, same exchange, same price and size.

    Usually genuine — placements allot identical round lots to several
    investors (Meesho gave KIA and Norges exactly 1,250,000 each). But it is
    also what a rename looks like when both the old and new legal name are
    published, so it is surfaced for a human to judge rather than merged away.
    """
    needed = {"family", "date", "exchange", "price", "quantity", "action", "client_key"}
    if df.empty or not needed.issubset(df.columns):
        return []
    grouped = df.groupby(["family", "date", "exchange", "action", "price", "quantity"], dropna=False)
    notes = []
    for (family, date, _exch, action, price, quantity), group in grouped:
        if group["client_key"].nunique() < 2:
            continue
        names = " / ".join(sorted(set(group["client_raw"].astype(str))))
        notes.append(
            f"Check: {family} has {group['client_key'].nunique()} entities each "
            f"{action} {int(quantity):,} @ {price:,.2f} on {pd.Timestamp(date):%Y-%m-%d} "
            f"[{names}]. Normal for a placement; also what a renamed entity looks like."
        )
    return notes[:5]


def _norm_yes_no(series: pd.Series) -> pd.Series:
    text = series.astype("string").str.upper().str.strip()
    return text.isin(["YES", "Y", "TRUE", "1"])


# --------------------------------------------------------------------------- #
# public API


def load_deals(
    path: str | Path,
    cfg: Config | None = None,
    stock_name: str | None = None,
    dedupe: bool = True,
) -> LoadResult:
    """Load one bulk/block deal file into the canonical schema.

    `stock_name` supplies the stock for single-stock sheets that lack a Stock
    column (the StockDeals exports); it becomes the dedupe partition key.
    """
    cfg = cfg or load_config()
    path = Path(path)
    warnings: list[str] = []
    stats = LoadStats(source=path.name)

    raw = _read_any(path)
    stats.raw_rows = len(raw)

    df, found = _map_columns(raw)
    missing = [c for c in REQUIRED if c not in found]
    if missing:
        foreign = _detect_foreign_schema({_clean_header(c) for c in raw.columns})
        if foreign:
            name, advice = foreign
            raise UnsupportedSchemaError(f"looks like a {name}. {advice}")
        raise ValueError(
            f"missing required column(s) {missing}. Headers seen: {list(raw.columns)}"
        )

    for optional in ("stock", "isin", "code", "exchange", "deal_type", "traded_pct", "ltp", "intraday"):
        if optional not in df.columns:
            df[optional] = pd.NA

    # --- type coercion -----------------------------------------------------
    df["quantity"] = _to_number(df["quantity"])
    df["price"] = _to_number(df["price"])
    df["traded_pct"] = _to_number(df["traded_pct"])
    df["ltp"] = _to_number(df["ltp"])
    df["date"] = _to_date(df["date"])
    df["action"] = _norm_action(df["action"])
    df["is_intraday"] = _norm_yes_no(df["intraday"]) if df["intraday"].notna().any() else False
    df["has_intraday_flag"] = bool(df["intraday"].notna().any())

    for text_col in ("stock", "client_raw", "exchange", "deal_type", "isin", "code"):
        df[text_col] = (
            df[text_col].astype("string").str.strip().str.replace('"', "", regex=False)
        )

    # --- junk rows ---------------------------------------------------------
    # Trendlyne appends footer rows ("Live deals data available here - Trendlyne").
    junk = (
        df["client_raw"].isna()
        | (df["client_raw"].fillna("").str.len() < 2)
        | df["date"].isna()
        | df["quantity"].isna()
        | df["action"].isna()
    )
    stats.junk_rows = int(junk.sum())
    if stats.junk_rows:
        warnings.append(f"Dropped {stats.junk_rows} unparseable/footer row(s).")
    df = df[~junk].copy()

    if cfg.get("loader.drop_zero_quantity", True):
        zero = df["quantity"] <= 0
        stats.zero_qty_rows = int(zero.sum())
        if stats.zero_qty_rows:
            warnings.append(f"Dropped {stats.zero_qty_rows} row(s) with zero/negative quantity.")
        df = df[~zero].copy()

    # --- stock identity ----------------------------------------------------
    if stock_name:
        df["symbol_hint"] = stock_name.upper()
        if df["stock"].isna().all():
            df["stock"] = stock_name
    else:
        df["symbol_hint"] = df["code"].fillna(df["stock"]).astype("string").str.upper()
    df["stock"] = df["stock"].fillna(stock_name or "UNKNOWN")
    df["stock_key"] = [normalise_stock(s) for s in df["stock"]]

    # --- entity resolution -------------------------------------------------
    names, keys, families, tiers = resolve_series(df["client_raw"].tolist())
    df["client"] = names
    df["client_key"] = keys
    df["family"] = families
    df["tier"] = tiers

    # Promoter status depends on which stock is being traded, so it is applied
    # after the name-only classification and overrides it.
    promoter_mask = [
        is_promoter(sk, nm) for sk, nm in zip(df["stock_key"], df["client"])
    ]
    if any(promoter_mask):
        df.loc[promoter_mask, "tier"] = "PROMOTER"
        flagged = sorted(set(df.loc[promoter_mask, "family"]))
        warnings.append(
            f"Promoter/controlling shareholder identified on this stock: {', '.join(flagged)}."
        )

    df["value"] = df["price"].fillna(0.0) * df["quantity"].fillna(0.0)
    df["source_file"] = path.name

    # --- DEDUPE ------------------------------------------------------------
    dropped = None
    if dedupe:
        keys = cfg.get("loader.dedupe_keys", ["stock", "client", "date", "action", "price", "quantity"])
        keys = [k for k in keys if k in df.columns]
        dup_mask = df.duplicated(subset=keys, keep="first")
        stats.duplicate_rows = int(dup_mask.sum())
        if stats.duplicate_rows:
            dropped = df[dup_mask].copy()
            collapsed = (
                dropped.groupby("client", dropna=False)["quantity"].sum().sort_values(ascending=False)
            )
            top = ", ".join(f"{k} ({int(v):,})" for k, v in collapsed.head(3).items())
            warnings.append(
                f"Collapsed {stats.duplicate_rows} duplicate exchange report(s). Largest: {top}"
            )
        df = df[~dup_mask].copy()

    if cfg.get("loader.collapse_rollups", True):
        before = len(df)
        df, n_rollup = _collapse_rollups(
            df,
            float(cfg.get("loader.rollup_tolerance_pct", 0.1)),
            float(cfg.get("loader.rollup_price_tolerance_pct", 5.0)),
        )
        stats.rollup_rows = n_rollup
        if n_rollup:
            warnings.append(
                f"Collapsed {n_rollup} Block component row(s) already covered by the same "
                f"client's Bulk disclosure ({before} -> {len(df)} rows)."
            )

    # --- intraday churn ----------------------------------------------------
    if cfg.get("loader.drop_intraday", True) and bool(df.get("has_intraday_flag", pd.Series([False])).any()):
        intr = df["is_intraday"].fillna(False)
        stats.intraday_rows = int(intr.sum())
        if stats.intraday_rows:
            warnings.append(f"Excluded {stats.intraday_rows} row(s) flagged Intraday=Yes.")
        df = df[~intr].copy()

    warnings.extend(_family_collisions(df))

    stats.clean_rows = len(df)

    ordered = [c for c in CANONICAL_ORDER if c in df.columns]
    extra = [c for c in df.columns if c not in ordered]
    df = df[ordered + extra].reset_index(drop=True)

    log.debug(
        "%s: %d raw -> %d clean (junk %d, dupes %d, intraday %d)",
        path.name, stats.raw_rows, stats.clean_rows,
        stats.junk_rows, stats.duplicate_rows, stats.intraday_rows,
    )
    return LoadResult(df=df, stats=stats, warnings=warnings, dropped_duplicates=dropped)


# --------------------------------------------------------------------------- #
# shared aggregation helpers (used by scanner, deep dive and backtest)


def buys(df: pd.DataFrame) -> pd.DataFrame:
    return df[df["action"] == "BUY"]


def sells(df: pd.DataFrame) -> pd.DataFrame:
    return df[df["action"] == "SELL"]


def by_tier(df: pd.DataFrame, tiers: tuple[str, ...] | list[str]) -> pd.DataFrame:
    return df[df["tier"].isin(list(tiers))]


def weighted_avg_price(df: pd.DataFrame) -> float:
    qty = df["quantity"].sum()
    if not qty:
        return 0.0
    return float((df["quantity"] * df["price"]).sum() / qty)


def true_transferred(day_df: pd.DataFrame) -> tuple[float, float]:
    """Shares and rupees genuinely transferred on a day.

    Bulk-deal feeds report both legs, but not symmetrically: on Meesho's
    2026-08-04 the buy side totals 104.8M across 40 rows while the sell side
    totals 209.6M across 4 rows (two sellers, each reported under Bulk *and*
    Block). Halving the combined total gives 157.2M, which is wrong in both
    directions. The transferred quantity is the smaller matched leg.
    """
    b = buys(day_df)
    s = sells(day_df)
    bq, sq = float(b["quantity"].sum()), float(s["quantity"].sum())
    if bq and sq:
        qty = min(bq, sq)
        price = weighted_avg_price(b if bq <= sq else s)
    elif bq:
        qty, price = bq, weighted_avg_price(b)
    elif sq:
        qty, price = sq, weighted_avg_price(s)
    else:
        return 0.0, 0.0
    return qty, qty * price


def leg_asymmetry_pct(day_df: pd.DataFrame) -> float:
    bq = float(buys(day_df)["quantity"].sum())
    sq = float(sells(day_df)["quantity"].sum())
    if not bq or not sq:
        return 0.0
    return abs(bq - sq) / max(bq, sq) * 100.0


def quantity_weighted_percentile(values, weights, pct: float) -> float:
    v = np.asarray(values, dtype=float)
    w = np.asarray(weights, dtype=float)
    mask = np.isfinite(v) & np.isfinite(w) & (w > 0)
    v, w = v[mask], w[mask]
    if v.size == 0:
        return float("nan")
    order = np.argsort(v)
    v, w = v[order], w[order]
    cw = np.cumsum(w) - 0.5 * w
    total = w.sum()
    if total <= 0:
        return float(v[0])
    return float(np.interp(pct / 100.0, cw / total, v))
