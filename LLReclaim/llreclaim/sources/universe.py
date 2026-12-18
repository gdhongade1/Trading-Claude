"""The tradeable universe: NSE index constituents.

NSE publishes constituent CSVs at a stable archive URL. We refresh from there on
demand and write the result into config/universe.yaml, which is checked in and
serves as the offline fallback. The network is never required to run a backtest —
a stale list is a far smaller problem than a tool that cannot start.
"""

from __future__ import annotations

import csv
import io
import ssl
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from functools import lru_cache

import yaml

from ..logging_setup import get_logger
from ..paths import CONFIG_DIR

log = get_logger("universe")


@lru_cache(maxsize=1)
def _ssl_context() -> ssl.SSLContext:
    """Verified TLS using certifi's CA bundle.

    The python.org macOS build ships without a usable system trust store, so a
    plain urlopen fails with CERTIFICATE_VERIFY_FAILED even though curl works.
    certifi (already present via yfinance) supplies the roots. Verification is
    never disabled — a silently unverified download of a tradeable universe is
    worse than no download.
    """
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()

# NSE rejects requests without a browser-ish User-Agent.
_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                  "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36",
    "Accept": "text/csv,*/*",
}

# A name whose sector NSE does not give us. Kept as a real label rather than
# None so a sector cap counts unknowns as their own bucket instead of treating
# every unclassified name as interchangeable with every other.
UNKNOWN_SECTOR = "Unknown"

INDEX_URLS = {
    "nifty50": "https://nsearchives.nseindia.com/content/indices/ind_nifty50list.csv",
    "nifty100": "https://nsearchives.nseindia.com/content/indices/ind_nifty100list.csv",
    "nifty200": "https://nsearchives.nseindia.com/content/indices/ind_nifty200list.csv",
    "nifty500": "https://nsearchives.nseindia.com/content/indices/ind_nifty500list.csv",
}


# Short names for the universes, so `--index 200` works as well as `nifty200`.
#
# 50, 100, 200 and 500 are REAL NSE indices. 300 and 400 are not: NSE publishes
# no Nifty 300 or Nifty 400 (both URLs 404). They are built here instead — the
# Nifty 200 extended to 300 and 400 names by daily traded value — and named
# `top300` / `top400` rather than `nifty300` so a report never claims an index
# that does not exist.
UNIVERSE_ALIASES = {
    "50": "nifty50", "100": "nifty100", "200": "nifty200",
    "fno": "fno", "f&o": "fno", "fo": "fno", "derivatives": "fno",
    "300": "top300", "400": "top400", "500": "nifty500",
    "n50": "nifty50", "n100": "nifty100", "n200": "nifty200",
    "n500": "nifty500",
}

# The derived lists, and how many names each holds.
EXTENDED_SIZES = {"top300": 300, "top400": 400}


def normalize_universe(value: str) -> str:
    """'200' -> 'nifty200', '300' -> 'top300'. Anything else passes through.

    Used as an argparse `type=`, so every command takes the short forms and
    nothing below the CLI sees them. An unknown name is returned unchanged;
    `Config.symbols` already raises with the list of known universes, which is
    a better error than anything this function could produce.
    """
    if not value:
        return value
    return UNIVERSE_ALIASES.get(value.strip().lower(), value)


def build_extended(base: list[str], candidates: list[str],
                   turnover: dict[str, float], size: int) -> list[str]:
    """`base`, topped up to `size` names by traded value.

    Built this way, rather than by taking the `size` highest-turnover names
    outright, so the universes stay strictly NESTED:
    nifty200 subset of top300 subset of top400 subset of nifty500. Comparing a
    strategy across universe sizes only means something if each one contains
    the last; otherwise a change in the result could be a change of
    constituents rather than of breadth.

    Turnover, not market capitalisation, because turnover is what this project
    has and what actually decides whether a position can be filled. The two
    rank Indian equities similarly at the top and diverge in the tail, which
    is precisely where a tradeability measure is the more useful one.
    """
    chosen = list(dict.fromkeys(base))
    if len(chosen) >= size:
        return sorted(chosen[:size])

    held = set(chosen)
    extra = sorted((s for s in candidates if s not in held),
                   key=lambda s: turnover.get(s, 0.0), reverse=True)
    chosen.extend(extra[: size - len(chosen)])
    return sorted(chosen)


@dataclass(frozen=True)
class RefreshResult:
    index: str
    symbols: list[str]
    added: list[str]
    removed: list[str]
    sectors: dict[str, str] = field(default_factory=dict)

    @property
    def changed(self) -> bool:
        return bool(self.added or self.removed)


# The F&O universe does not come from an index CSV — it is whatever NSE
# currently admits to derivatives trading, published as the market-lots file.
FNO_LOTS_URL = "https://nsearchives.nseindia.com/content/fo/fo_mktlots.csv"


def fetch_fno_symbols(timeout: int = 30) -> list[str]:
    """Stocks currently eligible for futures and options on NSE.

    Parsed from the market-lots file rather than an index list, because F&O
    eligibility is its own thing: a stock can sit in the derivatives segment
    after leaving the Nifty 500 (UJJIVANSFB does today), and index membership
    is neither necessary nor sufficient.

    Two shapes in this file trip up a naive parse, and both are handled:
    the INDEX underlyings (NIFTY, BANKNIFTY, FINNIFTY and friends) are not
    stocks, and the file carries a second header row partway down whose
    SYMBOL column literally reads "Symbol".
    """
    req = urllib.request.Request(FNO_LOTS_URL, headers=_HEADERS)
    with urllib.request.urlopen(  # noqa: S310 - fixed https host
        req, timeout=timeout, context=_ssl_context()
    ) as resp:
        raw = resp.read().decode("utf-8-sig", errors="replace")

    out: list[str] = []
    for row in csv.reader(io.StringIO(raw)):
        cells = [c.strip() for c in row]
        if len(cells) < 2 or not cells[1]:
            continue
        underlying, symbol = cells[0], cells[1].upper()
        if symbol in ("SYMBOL", "") or underlying.upper() == "UNDERLYING":
            continue                      # the repeated header row
        if "NIFTY" in symbol or underlying.upper().startswith("NIFTY"):
            continue                      # index derivatives, not stocks
        out.append(symbol)

    if not out:
        raise ValueError(f"{FNO_LOTS_URL} parsed to zero stock underlyings")
    return sorted(set(out))


def fetch_index_symbols(index: str, timeout: int = 30) -> list[str]:
    """Download one index's constituents. Raises on any network or format failure."""
    if index == "fno":
        return fetch_fno_symbols(timeout=timeout)
    return sorted(fetch_index_sectors(index, timeout=timeout))


def fetch_index_sectors(index: str, timeout: int = 30) -> dict[str, str]:
    """{symbol -> NSE Industry} for one index.

    The constituent CSV has carried an `Industry` column all along and this
    project was discarding it. It matters for position sizing rather than for
    signals: Financial Services alone is about 98 of the Nifty 500's 500 names,
    so a five-slot long portfolio picked purely by signal time can hold five
    banks and believe it is diversified. A sector cap needs this map.

    `Industry` is treated as optional. If NSE ever drops or renames the column
    the symbol list still parses and every name maps to UNKNOWN, which disables
    the sector cap rather than taking down the universe loader with it.
    """
    url = INDEX_URLS.get(index)
    if url is None:
        raise KeyError(f"No NSE URL known for index '{index}'. "
                       f"Known: {', '.join(sorted(INDEX_URLS))}")

    req = urllib.request.Request(url, headers=_HEADERS)
    with urllib.request.urlopen(  # noqa: S310 - fixed https host from INDEX_URLS
        req, timeout=timeout, context=_ssl_context()
    ) as resp:
        raw = resp.read().decode("utf-8-sig", errors="replace")

    reader = csv.DictReader(io.StringIO(raw))
    if reader.fieldnames is None or "Symbol" not in reader.fieldnames:
        raise ValueError(f"Unexpected CSV layout from {url}: columns={reader.fieldnames}")

    if "Industry" not in (reader.fieldnames or []):
        log.warning("%s has no Industry column; sector caps will be unavailable", url)

    out: dict[str, str] = {}
    for row in reader:
        sym = (row.get("Symbol") or "").strip().upper()
        series = (row.get("Series") or "EQ").strip().upper()
        # Only the plain equity series is intraday-tradeable the way this
        # strategy assumes; BE/BZ names sit in trade-to-trade settlement.
        if sym and series == "EQ":
            out[sym] = (row.get("Industry") or "").strip() or UNKNOWN_SECTOR

    if not out:
        raise ValueError(f"{url} parsed to zero EQ symbols")
    return out


# Symbols that are already full Yahoo tickers and must not be suffixed:
# FX pairs end '=X', futures '=F', indices start '^'.
def is_native_ticker(symbol: str) -> bool:
    return symbol.startswith("^") or "=" in symbol


def to_yahoo(symbol: str, suffix: str = ".NS") -> str:
    """NSE symbol -> Yahoo ticker. 'M&M' and friends pass through unchanged.

    Forex and futures tickers are already Yahoo-native, so suffixing them
    would produce 'EURUSD=X.NS' and silently fetch nothing.
    """
    if is_native_ticker(symbol) or symbol.endswith(suffix):
        return symbol
    return f"{symbol}{suffix}"


def from_yahoo(ticker: str, suffix: str = ".NS") -> str:
    if is_native_ticker(ticker):
        return ticker
    return ticker[: -len(suffix)] if ticker.endswith(suffix) else ticker


def refresh(index: str, universe_yaml: dict | None = None,
            write: bool = True) -> RefreshResult:
    """Fetch `index` and merge it into config/universe.yaml."""
    path = CONFIG_DIR / "universe.yaml"
    if universe_yaml is None:
        universe_yaml = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}
    universe_yaml = universe_yaml or {}
    lists = universe_yaml.setdefault("lists", {})

    before = set(lists.get(index) or [])
    if index == "fno":
        # The lots file carries no Industry column, so sectors for these names
        # come from whatever an index refresh already recorded. Anything new to
        # the file keeps its existing label or none; the sector cap treats a
        # missing one as its own bucket rather than as interchangeable.
        symbols = fetch_fno_symbols()
        known = universe_yaml.get("sectors") or {}
        sectors = {s: known[s] for s in symbols if s in known}
    else:
        sectors = fetch_index_sectors(index)
        symbols = sorted(sectors)
    after = set(symbols)

    lists[index] = symbols
    universe_yaml.setdefault("default", index)

    # Sectors are MERGED across indices, not replaced. Refreshing nifty50 must
    # not wipe the sector labels the nifty500 refresh wrote, or a sector cap
    # would silently start treating 450 names as Unknown.
    known = universe_yaml.setdefault("sectors", {})
    known.update(sectors)

    if write:
        header = (
            "# NSE index constituents. Regenerate with `python3 llr.py universe --refresh`.\n"
            "# Checked in deliberately: this is the offline fallback, so a backtest\n"
            "# never depends on NSE being reachable.\n"
            "#\n"
            "# `sectors` maps symbol -> NSE Industry, used by the portfolio layer's\n"
            "# concentration cap. Merged across refreshes, never replaced.\n"
        )
        path.write_text(
            header + yaml.safe_dump(universe_yaml, sort_keys=True, default_flow_style=False),
            encoding="utf-8",
        )

    result = RefreshResult(
        index=index,
        symbols=symbols,
        added=sorted(after - before),
        removed=sorted(before - after),
        sectors=sectors,
    )
    log.info("universe %s: %d symbols (+%d/-%d), %d sectors",
             index, len(symbols), len(result.added), len(result.removed),
             len(set(sectors.values())))
    return result
