"""yfinance-backed bar source for NSE equities.

Free and good enough to answer the first question, with one hard limit worth
restating: 60 calendar days of 15m/5m history, 730 of 60m. Verified empirically,
not assumed. The cache exists to accumulate past that ceiling.

Prices are fetched RAW (auto_adjust=False) because a backtest should fill at the
price that actually traded. The cost of that choice is that a split mid-history
would leave the accumulating cache with two incompatible price regimes — which
is why `BarCache.merge` detects the discontinuity and rescales rather than
pretending it did not happen.
"""

from __future__ import annotations

import time as _time

import pandas as pd

from ..bars import IST, OHLCV
from ..logging_setup import get_logger
from .universe import from_yahoo, to_yahoo

log = get_logger("yfinance")

# Verified against the live API on 2026-11-19.
_MAX_LOOKBACK = {"1m": 7, "5m": 60, "15m": 60, "30m": 60, "60m": 730, "1h": 730, "1d": 3650, "1wk": 7300, "1mo": 7300}

_COLMAP = {"open": "open", "high": "high", "low": "low", "close": "close", "volume": "volume"}


class YFinanceBarSource:
    """IBarSource over yfinance. Batches symbols; never raises for one bad name."""

    name = "yfinance"

    def __init__(self, batch_size: int = 40, pause_s: float = 0.5,
                 suffix: str = ".NS") -> None:
        self.batch_size = max(1, batch_size)
        self.pause_s = max(0.0, pause_s)
        self.suffix = suffix

    def max_lookback_days(self, interval: str) -> int:
        return _MAX_LOOKBACK.get(interval, 60)

    def fetch_chunked(self, symbols: list[str], interval: str,
                      lookback_days: int, window_days: int = 7
                      ) -> dict[str, pd.DataFrame]:
        """Fetch more history than one request allows, in dated windows.

        1m is the reason this exists. A single call returns at most 7 days, but
        the API will serve up to ~30 days if asked a window at a time. That
        matters disproportionately for a derived 3m series: 7 days is ~2,300
        bars and 30 days is ~9,100, which is the difference between a sample
        that cannot be read and one that can.

        Windows that the provider refuses (too old, market closed) are skipped
        with a warning rather than failing the run — the usable part of the
        range is still worth having.
        """
        import datetime as dt

        import yfinance as yf

        out: dict[str, list[pd.DataFrame]] = {}
        end = dt.datetime.now()
        n_windows = max(1, -(-lookback_days // window_days))   # ceil

        for w in range(n_windows):
            w_end = end - dt.timedelta(days=window_days * w)
            w_start = end - dt.timedelta(days=min(window_days * (w + 1),
                                                  lookback_days))
            if w_start >= w_end:
                break
            for batch in [symbols[i:i + self.batch_size]
                          for i in range(0, len(symbols), self.batch_size)]:
                tickers = [to_yahoo(s, self.suffix) for s in batch]
                try:
                    raw = yf.download(
                        tickers, start=w_start.date(), end=w_end.date(),
                        interval=interval, progress=False, auto_adjust=False,
                        group_by="ticker", threads=True,
                    )
                except Exception as exc:
                    log.warning("window %s..%s failed (%s); skipping",
                                w_start.date(), w_end.date(), exc)
                    continue
                for ticker in tickers:
                    frame = self._extract(raw, ticker)
                    if frame is not None and len(frame):
                        out.setdefault(from_yahoo(ticker, self.suffix),
                                       []).append(frame)
                if self.pause_s:
                    _time.sleep(self.pause_s)

        merged: dict[str, pd.DataFrame] = {}
        for sym, frames in out.items():
            df = pd.concat(frames).sort_index()
            # Windows overlap at their edges by a day; keep one row per stamp.
            merged[sym] = df[~df.index.duplicated(keep="last")]
        return merged

    # ------------------------------------------------------------------ api

    def fetch(self, symbols: list[str], interval: str,
              lookback_days: int | None = None) -> dict[str, pd.DataFrame]:
        import yfinance as yf

        days = min(lookback_days or self.max_lookback_days(interval),
                   self.max_lookback_days(interval))
        period = f"{days}d"

        out: dict[str, pd.DataFrame] = {}
        batches = [symbols[i:i + self.batch_size]
                   for i in range(0, len(symbols), self.batch_size)]

        for n, batch in enumerate(batches, 1):
            tickers = [to_yahoo(s, self.suffix) for s in batch]
            log.debug("batch %d/%d: %d symbols @ %s", n, len(batches), len(batch), interval)
            try:
                raw = yf.download(
                    tickers, period=period, interval=interval, progress=False,
                    auto_adjust=False, group_by="ticker", threads=True,
                )
            except Exception as exc:
                log.error("batch %d/%d failed entirely (%s); skipping %d symbols",
                          n, len(batches), exc, len(batch))
                continue

            for ticker in tickers:
                frame = self._extract(raw, ticker)
                if frame is None or len(frame) == 0:
                    continue
                out[from_yahoo(ticker, self.suffix)] = frame

            if self.pause_s and n < len(batches):
                _time.sleep(self.pause_s)

        return out

    # -------------------------------------------------------------- helpers

    @staticmethod
    def _extract(raw: pd.DataFrame, ticker: str) -> pd.DataFrame | None:
        """Pull one symbol out of a (possibly MultiIndex) yfinance result."""
        if raw is None or len(raw) == 0:
            return None

        try:
            if isinstance(raw.columns, pd.MultiIndex):
                if ticker not in raw.columns.get_level_values(0):
                    return None
                df = raw[ticker]
            else:
                df = raw  # single-ticker call
        except (KeyError, IndexError):
            return None

        df = df.copy()
        df.columns = [str(c).lower().replace(" ", "_") for c in df.columns]
        if not all(c in df.columns for c in OHLCV):
            return None

        df = df[list(OHLCV)].rename(columns=_COLMAP)
        # Rows where the provider has no print at all; a genuine gap, not a zero.
        df = df.dropna(subset=["open", "high", "low", "close"], how="any")
        if len(df) == 0:
            return None

        idx = pd.DatetimeIndex(df.index)
        df.index = idx.tz_localize(IST) if idx.tz is None else idx.tz_convert(IST)
        df.index.name = "ts"
        return df.astype("float64").sort_index()
