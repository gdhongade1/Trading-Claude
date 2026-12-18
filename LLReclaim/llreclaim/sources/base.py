"""The bar-source seam.

Everything above this interface — cache, engine, backtest, scanner — is written
against `IBarSource` and knows nothing about yfinance. That is the whole point:
when the free 60-day intraday window becomes the binding constraint (it will),
a broker feed drops in as a second implementation and nothing downstream moves.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

import pandas as pd


@runtime_checkable
class IBarSource(Protocol):
    """Fetches OHLCV bars for NSE symbols."""

    name: str

    def max_lookback_days(self, interval: str) -> int:
        """Longest history this source will serve for `interval`."""
        ...

    def fetch(self, symbols: list[str], interval: str,
              lookback_days: int | None = None) -> dict[str, pd.DataFrame]:
        """Return {symbol: frame} with a tz-aware index and OHLCV columns.

        A symbol the source cannot serve is omitted from the result rather than
        returned empty, so callers can tell "no data" from "nothing new".
        Implementations must never raise for a single bad symbol in a batch.
        """
        ...
