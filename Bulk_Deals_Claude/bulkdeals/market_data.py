"""Live/EOD market data with on-disk caching and graceful offline degradation.

Nothing downstream may assume a quote exists. Every consumer handles None, so
`--offline` (or a dead network) produces a slightly thinner report rather than a
crash.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, asdict
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

from .config import Config, load_config
from .logging_setup import get_logger
from .entities import normalise_stock
from .paths import ensure_dir

log = get_logger("market")




@dataclass
class Quote:
    symbol: str
    last_price: float | None = None
    prev_close: float | None = None
    adv_shares: float | None = None
    adv_value: float | None = None
    # Medians, not means. A block deal lands inside its own 20-day window and
    # drags the mean up with it: Corona Remedies' mean turnover reads Rs 11.4 cr
    # against a median of Rs 2.83 cr. The median is what the stock normally does.
    adv_shares_median: float | None = None
    adv_value_median: float | None = None
    min_daily_shares: float | None = None
    shares_outstanding: float | None = None
    market_cap: float | None = None
    as_of: str | None = None
    source: str = "yfinance"

    def as_dict(self) -> dict:
        return asdict(self)


class MarketData:
    def __init__(self, cfg: Config | None = None, enabled: bool | None = None) -> None:
        self.cfg = cfg or load_config()
        self.enabled = self.cfg.get("market_data.enabled", True) if enabled is None else enabled
        self.cache_dir = ensure_dir(Path(self.cfg.get("paths.data", "data")) / "market_cache")
        self.quote_cache_file = self.cache_dir / "quotes.json"
        # Learned stock-name -> ticker map. Survives across runs so each company
        # costs one search, ever. Promote entries to config/symbols.yaml to pin them.
        self.learned_file = self.cache_dir / "resolved_symbols.json"
        self.ttl = timedelta(hours=float(self.cfg.get("market_data.cache_ttl_hours", 12)))
        self._quotes = self._load_quote_cache()
        self._learned = self._load_learned()
        self._yf = None
        self._yf_failed = False

    def _load_learned(self) -> dict:
        if self.learned_file.exists():
            try:
                return json.loads(self.learned_file.read_text())
            except json.JSONDecodeError:
                return {}
        return {}

    def _save_learned(self) -> None:
        self.learned_file.write_text(json.dumps(self._learned, indent=2, sort_keys=True))

    # ------------------------------------------------------------------ #

    def _load_quote_cache(self) -> dict:
        if self.quote_cache_file.exists():
            try:
                return json.loads(self.quote_cache_file.read_text())
            except json.JSONDecodeError:
                return {}
        return {}

    def _save_quote_cache(self) -> None:
        self.quote_cache_file.write_text(json.dumps(self._quotes, indent=2, default=str))

    def _yfinance(self):
        if self._yf is None and not self._yf_failed:
            try:
                import logging as _logging  # noqa: PLC0415

                import yfinance  # noqa: PLC0415
                # yfinance narrates every 404 to stderr; we report failures ourselves.
                for noisy in ("yfinance", "yfinance.data", "yfinance.ticker", "peewee"):
                    _logging.getLogger(noisy).setLevel(_logging.CRITICAL)
                self._yf = yfinance
            except Exception as exc:  # pragma: no cover - import guard
                log.warning("yfinance unavailable (%s); market data disabled.", exc)
                self._yf_failed = True
        return self._yf

    # ------------------------------------------------------------------ #

    def _search_symbol(self, stock: str) -> str | None:
        """Ask Yahoo to name the ticker for a company.

        Needed because a deal reported on BSE carries only the numeric scrip
        code, and Yahoo serves no data for those (543245.BO, 544644.BO and
        friends all return zero rows), while the NSE ticker works fine.
        Guessing from the name fails too: Gland Pharma is GLAND.NS, not
        GLANDPHARMA.NS.
        """
        yf = self._yfinance()
        if yf is None or not hasattr(yf, "Search"):
            return None

        base = normalise_stock(stock)
        # Trailing vehicle words defeat the search: "Nexus Select Trust REIT"
        # returns nothing, "Nexus Select Trust" returns NXST.
        trimmed = re.sub(r"\b(REIT|INVIT|INVITS|TRUST)\b\s*$", "", base).strip()
        queries = [base.title()] + ([trimmed.title()] if trimmed and trimmed != base else [])

        candidates: list[str] = []
        for query in queries:
            try:
                quotes = yf.Search(query, max_results=8).quotes or []
            except Exception as exc:
                log.debug("Symbol search failed for %s: %s", query, exc)
                continue
            candidates = [q.get("symbol", "") for q in quotes if q.get("symbol")]
            if candidates:
                break

        # NXST-RR.NS and NXST-BL.NS are rights and blocked-deal series, not the
        # tradeable listing. Prefer a plain ticker before falling back to those.
        plain = [s for s in candidates if "-" not in s.split(".")[0]]
        for pool in (plain, candidates):
            for suffix in self.cfg.get("market_data.suffix_order", [".NS", ".BO"]):
                for sym in pool:
                    if sym.endswith(suffix):
                        log.info("Resolved '%s' -> %s via symbol search", stock, sym)
                        return sym
        return None

    def resolve_symbol(self, stock: str, code: str | None = None) -> str | None:
        aliases = {k.upper(): v for k, v in (self.cfg.symbols.get("aliases") or {}).items()}
        skip = {s.upper() for s in (self.cfg.symbols.get("skip") or [])}

        base = normalise_stock(stock)
        if not base or base in skip:
            return None

        # 1. manual override wins
        if base in aliases:
            return aliases[base]
        for key, sym in aliases.items():
            if key and (key in base or base in key):
                return sym

        # 2. previously learned
        learned = self._learned.get(base)
        if learned:
            return learned

        # 3. an alphabetic Code column is the NSE ticker
        c = str(code).strip().upper() if code and str(code).strip().lower() != "nan" else ""
        if c and not c.isdigit():
            return f"{c}.NS"

        # 4. ask Yahoo, and remember the answer
        found = self._search_symbol(stock)
        if found:
            self._learned[base] = found
            self._save_learned()
            return found

        # 5. numeric BSE scrip code as a last resort
        if c.isdigit():
            return f"{c}.BO"
        return None

    def quote(self, stock: str, code: str | None = None, symbol: str | None = None) -> Quote | None:
        if not self.enabled:
            return None
        sym = symbol or self.resolve_symbol(stock, code)
        if not sym:
            return None

        cached = self._quotes.get(sym)
        if cached:
            fetched = datetime.fromisoformat(cached["_fetched_at"])
            if datetime.now() - fetched < self.ttl:
                payload = {k: v for k, v in cached.items() if not k.startswith("_")}
                return Quote(**payload)

        yf = self._yfinance()
        if yf is None:
            return None

        adv_days = int(self.cfg.get("market_data.adv_days", 20))
        try:
            ticker = yf.Ticker(sym)
            hist = ticker.history(period=f"{max(adv_days * 2, 40)}d", auto_adjust=False)
            if hist is None or hist.empty:
                # try the other exchange suffix once
                alt = sym.replace(".NS", ".BO") if sym.endswith(".NS") else sym.replace(".BO", ".NS")
                ticker = yf.Ticker(alt)
                hist = ticker.history(period=f"{max(adv_days * 2, 40)}d", auto_adjust=False)
                if hist is None or hist.empty:
                    log.info("No market data for %s", sym)
                    return None
                sym = alt

            tail = hist.tail(adv_days)
            last_price = float(hist["Close"].iloc[-1])
            prev_close = float(hist["Close"].iloc[-2]) if len(hist) > 1 else None
            turnover = tail["Close"] * tail["Volume"]
            adv_shares = float(tail["Volume"].mean())
            adv_value = float(turnover.mean())
            adv_shares_median = float(tail["Volume"].median())
            adv_value_median = float(turnover.median())
            min_daily_shares = float(tail["Volume"].min())

            shares = None
            try:
                fi = ticker.fast_info
                shares = fi.get("shares") if hasattr(fi, "get") else None
            except Exception:
                shares = None

            q = Quote(
                symbol=sym,
                last_price=last_price,
                prev_close=prev_close,
                adv_shares=adv_shares,
                adv_value=adv_value,
                adv_shares_median=adv_shares_median,
                adv_value_median=adv_value_median,
                min_daily_shares=min_daily_shares,
                shares_outstanding=float(shares) if shares else None,
                market_cap=float(shares) * last_price if shares else None,
                as_of=str(hist.index[-1].date()),
            )
        except Exception as exc:
            log.warning("Market data lookup failed for %s: %s", sym, exc)
            return None

        payload = q.as_dict()
        payload["_fetched_at"] = datetime.now().isoformat(timespec="seconds")
        self._quotes[sym] = payload
        self._save_quote_cache()
        return q

    # ------------------------------------------------------------------ #

    def history(
        self, symbol: str, start: str, end: str, allow_stale: bool = False
    ) -> pd.DataFrame | None:
        """Daily OHLCV, cached to a per-symbol CSV.

        `allow_stale` ignores the cache TTL and serves any cached file whose
        range covers the request. A backtest re-reads hundreds of symbols over
        a fixed historical window where nothing can have changed; expiring that
        on a 12-hour clock would re-download the same bars every run.
        """
        if not self.enabled or not isinstance(symbol, str) or not symbol.strip():
            return None
        cache = self.cache_dir / f"{symbol.replace('^', '_')}.csv"
        fresh = cache.exists() and (time.time() - cache.stat().st_mtime) < self.ttl.total_seconds()
        if cache.exists() and (fresh or allow_stale):
            df = pd.read_csv(cache, parse_dates=["Date"]).set_index("Date")
            # The right edge is allowed a week of slack: `end` is usually today
            # or beyond, and the last bar can only ever be the last session.
            edge = pd.Timestamp(end) - (pd.Timedelta(days=7) if allow_stale else pd.Timedelta(0))
            if not df.empty and df.index.min() <= pd.Timestamp(start) and df.index.max() >= edge:
                return df

        yf = self._yfinance()
        if yf is None:
            return None
        try:
            df = yf.Ticker(symbol).history(start=start, end=end, auto_adjust=False)
            if df is None or df.empty:
                return None
            df.index = pd.to_datetime(df.index).tz_localize(None).normalize()
            df.index.name = "Date"
            df.to_csv(cache)
            return df
        except Exception as exc:
            log.warning("History fetch failed for %s: %s", symbol, exc)
            return None

    # ------------------------------------------------------------------ #
    # point-in-time access, for the simulator

    def as_of_quote(
        self,
        symbol: str,
        as_of: pd.Timestamp,
        prices: pd.DataFrame,
        stale_bar_days: int = 5,
    ) -> Quote | None:
        """A `Quote` as it would have read on `as_of`, from dated bars only.

        The live `quote()` above calls Yahoo for *today*. Handing that to
        `compute_levels` while backtesting a 2021 signal would price the ladder
        against a price five years in its future. This builds the same object
        from the trailing slice of history and nothing else.

        `shares_outstanding` and `market_cap` are deliberately left None: the
        historical share count is not available, and guessing it with today's
        figure is exactly the leak this method exists to prevent. Only the
        market-cap sanity check consumes them, and it is not run here.
        """
        if prices is None or prices.empty:
            return None
        window = prices.loc[prices.index <= as_of]
        if window.empty:
            return None

        last_bar = window.index[-1]
        # A signal whose stock has not traded for a week is untradeable at that
        # date — suspended, delisted, or the symbol resolved to the wrong line.
        if (as_of - last_bar).days > stale_bar_days:
            return None

        adv_days = int(self.cfg.get("market_data.adv_days", 20))
        tail = window.tail(adv_days)
        if tail.empty:
            return None
        turnover = tail["Close"] * tail["Volume"]
        close = float(window["Close"].iloc[-1])
        if close <= 0:
            return None

        return Quote(
            symbol=symbol,
            last_price=close,
            prev_close=float(window["Close"].iloc[-2]) if len(window) > 1 else None,
            adv_shares=float(tail["Volume"].mean()),
            adv_value=float(turnover.mean()),
            adv_shares_median=float(tail["Volume"].median()),
            adv_value_median=float(turnover.median()),
            min_daily_shares=float(tail["Volume"].min()),
            shares_outstanding=None,
            market_cap=None,
            as_of=str(last_bar.date()),
            source="history",
        )

    def prefetch(
        self, symbols: list[str], start: str, end: str
    ) -> tuple[dict[str, pd.DataFrame], list[str]]:
        """Load bars for a whole universe once. Returns (bars, failures)."""
        bars: dict[str, pd.DataFrame] = {}
        failures: list[str] = []
        for sym in sorted({s for s in symbols if s}):
            df = self.history(sym, start, end, allow_stale=True)
            if df is None or df.empty:
                failures.append(sym)
                continue
            bars[sym] = df
        log.info("prefetched %d/%d symbols", len(bars), len(bars) + len(failures))
        return bars, failures


def has_corporate_action(prices: pd.DataFrame, start: pd.Timestamp, end: pd.Timestamp) -> bool:
    """Did a split or bonus land between two dates?

    Bars are fetched with `auto_adjust=False` so their prices stay comparable
    with the deal prices in the feed, which are what was actually paid. The
    cost is that a 1:2 split halves the close overnight, and a simulator
    reading that as a 50% drawdown would record a stop-out that never happened.
    Trades spanning one are dropped rather than silently mispriced.
    """
    if prices is None or prices.empty:
        return False
    window = prices.loc[(prices.index > start) & (prices.index <= end)]
    if window.empty or "Stock Splits" not in window.columns:
        return False
    # Cash dividends are left alone: they nick the price by a fraction of a
    # percent, well inside the slippage already modelled. Splits and bonuses
    # are the ones that move it by a multiple.
    return bool((window["Stock Splits"].fillna(0) != 0).any())
