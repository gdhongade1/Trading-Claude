"""The scan: narrow CPR, which side of it price closed, and the SMA stack.

Every condition is evaluated on the chosen interval's own bars, so a weekly
run uses weekly closes and weekly SMAs rather than daily ones dressed up. An
SMA20 on monthly bars is twenty MONTHS — stated here because it is easy to
read "20, 50, 200" and picture a daily chart.

The one rule the whole module turns on: levels come from the last bar that had
FINISHED by the as-of date. `indicator.last_completed` enforces it, and refuses
a still-forming weekly or monthly bar rather than returning half-formed levels.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from .bars import Bar
from .cache import BarCache
from .indicator import Cpr, cpr_from, last_completed, width_percentile


@dataclass
class Hit:
    symbol: str
    cpr: Cpr
    pctile: float | None
    smas: dict[int, float]

    @property
    def margin_vs_slowest(self) -> float:
        """How far the close sits above (or below) the furthest SMA, in %."""
        if not self.smas:
            return 0.0
        return min((self.cpr.close / v - 1.0) * 100.0 for v in self.smas.values())

    def as_row(self) -> dict:
        r = {
            "symbol": self.symbol,
            "bar_date": self.cpr.session.isoformat(),
            "close": round(self.cpr.close, 2),
            "cpr_width_pct": round(self.cpr.width_pct, 4),
            "width_pctile": None if self.pctile is None else round(self.pctile, 1),
            "bc": round(self.cpr.bc, 2),
            "tc": round(self.cpr.tc, 2),
            "pivot": round(self.cpr.pivot, 2),
            "r1": round(self.cpr.r1, 2),
            "r2": round(self.cpr.r2, 2),
            "s1": round(self.cpr.s1, 2),
            "s2": round(self.cpr.s2, 2),
            "range_pct": round(self.cpr.range_pct, 2),
            "vs_slowest_sma_pct": round(self.margin_vs_slowest, 2),
        }
        for p, v in sorted(self.smas.items()):
            r[f"sma{p}"] = round(v, 2)
        return r


@dataclass
class ScanParams:
    interval: str = "1d"
    as_of: date | None = None
    max_width_pct: float = 0.20
    max_pctile: float | None = None
    require_narrow: bool = True
    side: str = "long"                 # long | short | any
    sma_periods: tuple[int, ...] = (20, 50, 200)
    pctile_lookback: int = 20

    @property
    def any_side(self) -> bool:
        return self.side.lower() in ("any", "both", "either")

    @property
    def want_long(self) -> bool:
        return self.side.lower() != "short"


@dataclass
class ScanResult:
    params: ScanParams
    hits: list[Hit] = field(default_factory=list)
    bar_date: date | None = None        # the session the levels came from
    # Newest bar ON DISK for any scanned symbol, completed or not. Printed so
    # a stale cache announces itself: a scan whose data stops days before the
    # as-of date silently uses older levels, which is indistinguishable from a
    # correct scan unless the gap is shown.
    data_through: date | None = None
    funnel: dict[str, int] = field(default_factory=dict)
    no_completed_bar: list[str] = field(default_factory=list)
    thin_history: int = 0

    def bump(self, key: str) -> None:
        self.funnel[key] = self.funnel.get(key, 0) + 1


def _sma(bars: list[Bar], upto: date, period: int) -> float | None:
    """SMA of closes on bars at or before `upto`. None if history is short."""
    closes = [b.close for b in bars if b.session <= upto]
    if len(closes) < period:
        return None
    return sum(closes[-period:]) / period


def scan(symbols: list[str], cache: BarCache, params: ScanParams) -> ScanResult:
    """Run the filter over `symbols`, newest-first on narrowness."""
    out = ScanResult(params=params)
    as_of = params.as_of or date.today()
    # How much history a symbol must have to be scannable at all. The default
    # scan tests narrowness only and needs just the one finished bar plus one
    # to rank it against, so demanding `max(sma_periods)` here would reject
    # every symbol for no reason. It did: on a MONTHLY scan it asked for 200
    # months, which the derived series (bounded by the ~10-year daily cache)
    # cannot have, and the scan reported "no completed bar" for all 218 names
    # as though the data were missing. When a side IS requested the SMAs are
    # checked properly further down, and short history is counted there.
    need = (max(params.sma_periods)
            if params.sma_periods and not params.any_side else 1)

    for symbol in symbols:
        bars = cache.read(symbol, params.interval)
        if not bars:
            out.no_completed_bar.append(symbol)
            continue
        if out.data_through is None or bars[-1].session > out.data_through:
            out.data_through = bars[-1].session

        bar = last_completed(bars, params.interval, as_of)
        if bar is None:
            # Either no history before the date, or the only candidate bar is
            # still forming. Both mean "no levels", not "levels of zero".
            out.no_completed_bar.append(symbol)
            continue
        if len([b for b in bars if b.session <= bar.session]) < max(need, 2):
            out.thin_history += 1
            continue

        out.bump("scanned")
        cpr = cpr_from(bar)

        if params.require_narrow:
            if params.max_pctile is not None:
                pct = width_percentile(bars, params.interval, as_of,
                                       params.pctile_lookback)
                if pct is None or pct > params.max_pctile:
                    continue
            elif cpr.width_pct > params.max_width_pct:
                continue
        out.bump("narrow")

        if not params.any_side:
            if params.want_long and not cpr.close_above:
                continue
            if not params.want_long and not cpr.close_below:
                continue
        out.bump("side_of_cpr")

        # Not computed at all when no side/SMA test applies: the default scan
        # is "narrow CPR, nothing else", and an SMA column there would imply a
        # condition that was never checked.
        smas: dict[int, float] = {}
        if not params.any_side:
            ok = True
            for p in params.sma_periods:
                v = _sma(bars, bar.session, p)
                if v is None:
                    ok = False
                    break
                smas[p] = v
            if not ok:
                out.thin_history += 1
                continue

        if not params.any_side and smas:
            if params.want_long and not all(cpr.close > v for v in smas.values()):
                continue
            if not params.want_long and not all(cpr.close < v for v in smas.values()):
                continue
        out.bump("smas")

        pctile = width_percentile(bars, params.interval, as_of,
                                  params.pctile_lookback)
        out.hits.append(Hit(symbol=symbol, cpr=cpr, pctile=pctile, smas=smas))
        out.bar_date = bar.session if out.bar_date is None else max(
            out.bar_date, bar.session)

    out.hits.sort(key=lambda h: h.cpr.width_pct)
    return out
