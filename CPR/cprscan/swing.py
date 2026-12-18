"""Hourly swing scanner: five filters over one set of levels.

Every filter reads the same inputs — the last completed 1h bar, the weekly CPR,
the monthly CPR, and the 20/50/200 SMAs — and each is reported separately.

    1  FULL        closed beyond the weekly CPR and beyond all three SMAs
    2  BELOW200    beyond the weekly CPR and the 20/50, but NOT past the 200
    3  PULLBACK    beyond everything, then retraced to a support (CPR or SMA)
    4  UNDERMONTH  beyond everything weekly, but still short of the MONTHLY CPR
    5  SQUEEZE     weekly CPR and all three SMAs clustered, price inside them

### They deliberately overlap

3 and 4 are both subsets of 1: a stock beyond every weekly level is in FULL,
and if it has also retraced it appears in PULLBACK too. That is the point —
each list answers a different question about the same stock, and hiding a name
from FULL because it also qualifies elsewhere would make the counts lie. Use
`--exclusive` to see FULL stripped of names that appear in 3 or 4.

### 5 is direction-neutral

A squeeze is "everything converged and price inside it", which is neither
bullish nor bearish. It is computed once and reported once, not mirrored per
side like the other four.

### The barrier

Filters 1-4 need "beyond the CPR and beyond N moving averages", which is
several conditions but only one binds: whichever level is hardest to clear.

    long : barrier = MAX(weekly TC, SMA20, SMA50, SMA200)
    short: barrier = MIN(weekly BC, SMA20, SMA50, SMA200)

The output names it, because a stock needing 0.2% to clear its weekly TC is a
different proposition from one needing 8% to clear its 200 SMA.

### Which SMAs, and when the levels are knowable

Daily SMAs by default. `backtest/` measured both: daily returned +0.318 R per
trade against +0.189 R on hourly, so the slower filter is better. An intraday
bar reads the PREVIOUS session's daily SMA, today's not being final yet.

Weekly and monthly CPRs come from `indicator.last_completed`, which refuses a
still-forming period. Mid-week, the weekly levels are the previous week's;
mid-month, the monthly levels are the previous month's. That is what makes them
tradeable rather than hindsight.

### Before acting

`backtest/README.md` measures filter 1 as an entry: +0.514 R in the first half
of the available data, +0.008 R in the second, and it needs a wide stop (weekly
S2 or the 200 SMA, 7-8%). Filters 2-5 are not backtested at all, and the short
side is not backtested in any form.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from .bars import Bar
from .cache import BarCache
from .indicator import (
    MONTHLY,
    WEEKLY,
    Cpr,
    cpr_from,
    last_completed,
    period_key,
)

F_FULL = "full"
F_BELOW200 = "below_200"
F_PULLBACK = "pullback"
F_UNDERMONTH = "under_monthly"
F_SQUEEZE = "squeeze"

ALL_FILTERS = (F_FULL, F_BELOW200, F_PULLBACK, F_UNDERMONTH, F_SQUEEZE)

TITLES = {
    "long": {
        F_FULL: "1. CLOSED ABOVE weekly CPR and above 20/50/200 SMA",
        F_BELOW200: "2. ABOVE weekly CPR and 20/50 SMA, but still BELOW the 200",
        F_PULLBACK: "3. ABOVE everything, then RETRACED to a support",
        F_UNDERMONTH: "4. ABOVE everything weekly, but BELOW the MONTHLY CPR",
    },
    "short": {
        F_FULL: "1. CLOSED BELOW weekly CPR and below 20/50/200 SMA",
        F_BELOW200: "2. BELOW weekly CPR and 20/50 SMA, but still ABOVE the 200",
        F_PULLBACK: "3. BELOW everything, then RALLIED back to a resistance",
        F_UNDERMONTH: "4. BELOW everything weekly, but ABOVE the MONTHLY CPR",
    },
}
SQUEEZE_TITLE = "5. SQUEEZE - weekly CPR and all SMAs clustered, price inside"


@dataclass(frozen=True)
class Side:
    name: str
    sign: int

    @property
    def is_long(self) -> bool:
        return self.sign > 0

    def edge(self, cpr: Cpr) -> float:
        return cpr.tc if self.is_long else cpr.bc

    def beyond(self, price: float, level: float) -> bool:
        return price > level if self.is_long else price < level

    def gap_pct(self, price: float, level: float) -> float:
        """Signed: POSITIVE means price has not reached the level."""
        if price <= 0:
            return 0.0
        raw = (level - price) / price * 100.0
        return raw if self.is_long else -raw

    def barrier(self, cpr: Cpr, smas: dict[int, float]) -> tuple[float, str]:
        opts = [(self.edge(cpr), "weekly TC" if self.is_long else "weekly BC")]
        opts += [(v, f"SMA{p}") for p, v in smas.items()]
        return max(opts, key=lambda x: x[0]) if self.is_long else \
            min(opts, key=lambda x: x[0])

    def supports(self, cpr: Cpr, smas: dict[int, float]
                 ) -> list[tuple[float, str]]:
        out = [(cpr.tc, "weekly TC"), (cpr.pivot, "weekly pivot"),
               (cpr.bc, "weekly BC")]
        out += [(v, f"SMA{p}") for p, v in smas.items()]
        return out

    def stop_hint(self, cpr: Cpr) -> float:
        return cpr.s2 if self.is_long else cpr.r2


LONG, SHORT = Side("long", 1), Side("short", -1)


def build_side(name: str) -> Side:
    key = (name or "long").lower()
    if key in ("long", "bull", "bullish"):
        return LONG
    if key in ("short", "bear", "bearish"):
        return SHORT
    raise ValueError(f"Unknown side '{name}'. Use long or short.")


@dataclass
class Hit:
    symbol: str
    side: str
    bar: Bar
    weekly: Cpr
    smas: dict[int, float]
    barrier: float = 0.0
    barrier_name: str = ""
    to_barrier_pct: float = 0.0
    # filter 2 / 4
    to_slow_pct: float | None = None
    monthly: Cpr | None = None
    to_monthly_pct: float | None = None
    turnover: float = 0.0
    sector: str = ""
    # filter 3
    bars_since_cross: int | None = None
    # Completed sessions since the breakout: 0 = today, 1 = yesterday. This,
    # not the bar count, is what freshness is judged on - see `_cross_index`.
    sessions_since_cross: int | None = None
    level: float | None = None
    level_name: str | None = None
    from_level_pct: float | None = None
    excursion_pct: float | None = None
    # filter 5
    cluster_pct: float | None = None
    cluster_lo: float | None = None
    cluster_hi: float | None = None

    @property
    def pullback_ratio(self) -> float | None:
        """Excursion divided by giveback. Big advance, small retrace = high."""
        if self.excursion_pct is None or not self.from_level_pct:
            return None
        return self.excursion_pct / self.from_level_pct

    @property
    def support_rank(self) -> int:
        """How good the level price has come back to is, lower being better.

        A stock resting on its weekly CPR has given back only the part of the
        move that the CPR itself explains; one that has drooped all the way to
        its 200 SMA has given back everything the faster averages were holding,
        and is a different situation wearing the same label. The CPR levels
        therefore rank above the averages, and among the averages the faster
        one ranks higher because reaching it costs less of the advance.

        Ranked rather than filtered: a 200-SMA pullback with a huge excursion
        can still be the better row, so this orders the list and lets the
        ratio argue.
        """
        name = self.level_name or ""
        if name.startswith("weekly"):
            return 0
        if name.startswith("SMA"):
            try:
                period = int(name[3:])
            except ValueError:
                return 9
            return 1 + sorted(self.smas).index(period) if period in self.smas else 9
        return 9

    @property
    def is_fresh_unknown(self) -> bool:
        """True when the breakout is older than the lookback, or unmeasurable.

        Treated as STALE by the freshness filter rather than as missing data.
        A name that was already beyond its barrier 60 sessions ago is the most
        "already happened" case there is - admitting it because the number is
        None would let exactly the rows the filter exists to remove through.
        """
        return self.sessions_since_cross is None

    def monthly_target(self) -> tuple[float, str] | None:
        """The nearest monthly level still AHEAD of price, with its name.

        Not simply R1: by the time a stock has cleared its weekly CPR and all
        three SMAs, monthly R1 is usually already behind it, and a "target"
        below the entry is worse than none. Scanning TC/pivot/R1/R2/R3 for the
        closest one still overhead gives a level that can actually be aimed at.
        """
        if self.monthly is None:
            return None
        m = self.monthly
        cands = [(m.tc, "mTC"), (m.pivot, "mPV"), (m.r1, "mR1"),
                 (m.r2, "mR2"), (m.r3, "mR3")] if self.side == "long" else \
                [(m.bc, "mBC"), (m.pivot, "mPV"), (m.s1, "mS1"),
                 (m.s2, "mS2"), (m.s3, "mS3")]
        px = self.bar.close
        if self.side == "long":
            ahead = [(v, n) for v, n in cands if v > px]
            return min(ahead, key=lambda x: x[0]) if ahead else None
        ahead = [(v, n) for v, n in cands if v < px]
        return max(ahead, key=lambda x: x[0]) if ahead else None

    @property
    def clear_by_pct(self) -> float:
        """How far price has moved BEYOND the barrier (positive = cleared)."""
        return -self.to_barrier_pct

    def as_row(self, which: str) -> dict:
        r = {
            "filter": which, "symbol": self.symbol, "side": self.side,
            "bar_ts": self.bar.ts.isoformat(),
            "close": round(self.bar.close, 2),
            "weekly_tc": round(self.weekly.tc, 2),
            "weekly_bc": round(self.weekly.bc, 2),
            "weekly_pivot": round(self.weekly.pivot, 2),
            "weekly_r2": round(self.weekly.r2, 2),
            "weekly_s2": round(self.weekly.s2, 2),
            "barrier": round(self.barrier, 2),
            "barrier_is": self.barrier_name,
            "to_barrier_pct": round(self.to_barrier_pct, 2),
            **{f"sma{p}": round(v, 2) for p, v in sorted(self.smas.items())},
        }
        for key, val in (("to_slow_pct", self.to_slow_pct),
                         ("to_monthly_pct", self.to_monthly_pct),
                         ("from_level_pct", self.from_level_pct),
                         ("cluster_pct", self.cluster_pct)):
            if val is not None:
                r[key] = round(val, 2)
        if self.monthly is not None:
            r["monthly_tc"] = round(self.monthly.tc, 2)
            r["monthly_bc"] = round(self.monthly.bc, 2)
        if self.level_name:
            r["level_is"] = self.level_name
            r["level"] = round(self.level, 2)
        if self.bars_since_cross is not None:
            r["bars_since_cross"] = self.bars_since_cross
        return r


@dataclass
class SwingParams:
    side: str = "long"
    sma_periods: tuple[int, ...] = (20, 50, 200)
    # Averages on the HOURLY bars, matching the chart this scanner is read
    # against. On daily bars "SMA200" is ten months of trend; on hourly bars
    # it is about 33 sessions. They are different filters, and quoting one
    # while the reader looks at the other is how a name reaches the list with
    # its close BELOW the 20 SMA the reader can see.
    sma_basis: str = "60m"
    # "Just happened" beats "already happened": a name that broke out this
    # session still has its stop close behind it and the move ahead, while one
    # that broke out three weeks ago has the stop far away and the move spent.
    #
    # Counted in COMPLETED SESSIONS, not bars: 0 is today, 1 is yesterday.
    # Bars were tried first and are unusable - a single intraday dip below the
    # barrier resets a bar count, so the longest-standing names look newest.
    # See `_cross_index`. NEGATIVE = off; 0 is a real setting meaning "crossed
    # today", which is why it cannot double as the off switch - see
    # `_only_fresh`.
    fresh_sessions: int = 1
    support_near_pct: float = 1.5
    min_excursion_pct: float = 2.0
    lookback_bars: int = 200
    # How far back a breakout may be dated, in SESSIONS. Older than this and
    # the row is reported as stale rather than undated.
    lookback_sessions: int = 60
    # filter 5. Five levels (weekly TC + BC and three SMAs) spread wider than
    # three SMAs alone: measured across the F&O list the tightest cluster was
    # 2.81%, so a 2% threshold matches nothing.
    cluster_pct: float = 4.0
    exclusive: bool = False

    # --- trimming, so each list is short enough to act on -----------------
    # The backtest's target column was MONOTONIC in distance: the further the
    # target, the better the result. The corollary is that a name which has
    # already travelled a long way past its barrier has spent the move - the
    # stop is now far behind and the reward:risk is gone. These caps keep each
    # list to the names still in play. 0 disables any of them.
    max_clear_by_pct: float = 2.0        # filter 1
    max_to_slow_pct: float = 3.0         # filter 2
    max_to_monthly_pct: float = 5.0      # filter 4
    min_pullback_ratio: float = 2.0      # filter 3
    # Slippage on a 7-8% stop makes thin names untradeable whatever the setup.
    #
    # Be clear about what this earns: on the F&O universe, NOTHING. Every name
    # in filter 1 on 2026-12-02 traded at least Rs 28 crore a day and all 46
    # cleared Rs 25 crore. The floor exists for `--index nifty500` and wider
    # lists, where the tail is genuinely thin. Rs 10 crore is set low
    # deliberately: a floor that bites on the default universe would be
    # removing names for a reason the data does not support.
    min_turnover_inr: float = 1e8
    # Financial Services is 98 of 501 NSE names, so an untrimmed list can be
    # one bet wearing eight tickers. 0 = off.
    max_per_sector: int = 2

    @property
    def slow(self) -> int:
        return max(self.sma_periods)

    @property
    def fast_mid(self) -> tuple[int, ...]:
        return tuple(p for p in sorted(self.sma_periods) if p != self.slow)


@dataclass
class SwingResult:
    params: SwingParams
    buckets: dict[str, list[Hit]] = field(default_factory=dict)
    funnel: dict[str, int] = field(default_factory=dict)
    # Freshness of the HOURLY series, per symbol, reported so a partial fetch
    # cannot pass for a market that simply did not move. A refresh routinely
    # updates most names and silently leaves some behind — 25 of 218 on the
    # run that prompted this — and a row priced ten days ago looks exactly
    # like a row priced today.
    last_session: dict[str, date] = field(default_factory=dict)

    @property
    def data_through(self) -> date | None:
        return max(self.last_session.values()) if self.last_session else None

    def stale(self, behind_days: int = 3) -> list[str]:
        """Symbols whose newest hourly bar trails the freshest by that much."""
        newest = self.data_through
        if newest is None:
            return []
        return sorted(s for s, d in self.last_session.items()
                      if (newest - d).days > behind_days)

    def add(self, which: str, hit: Hit) -> None:
        self.buckets.setdefault(which, []).append(hit)

    def get(self, which: str) -> list[Hit]:
        return self.buckets.get(which, [])

    def bump(self, key: str) -> None:
        self.funnel[key] = self.funnel.get(key, 0) + 1


# --------------------------------------------------------------------------- #
# SMA series


def _sma_series(closes: list[float], periods: tuple[int, ...]
                ) -> list[dict[int, float] | None]:
    out: list[dict[int, float] | None] = []
    longest = max(periods)
    run = {p: 0.0 for p in periods}
    for i, c in enumerate(closes):
        for p in periods:
            run[p] += c
            if i >= p:
                run[p] -= closes[i - p]
        out.append({p: run[p] / p for p in periods} if i + 1 >= longest else None)
    return out


def _sma_accessor(cache: BarCache, symbol: str, hourly: list[Bar],
                  params: SwingParams, as_of: date):
    """(index -> SMAs) for the chosen basis, or None when unavailable."""
    if params.sma_basis == "60m":
        series = _sma_series([b.close for b in hourly], params.sma_periods)
        return series.__getitem__
    daily = [b for b in cache.read(symbol, "1d") if b.session <= as_of]
    if len(daily) < params.slow + 2:
        return None
    series = _sma_series([b.close for b in daily], params.sma_periods)
    # An intraday bar uses the PREVIOUS session's daily average.
    by_session = {b.session: series[i - 1] if i > 0 else None
                  for i, b in enumerate(daily)}
    return lambda i: by_session.get(hourly[i].session)


# --------------------------------------------------------------------------- #


def median_turnover(cache: BarCache, symbol: str, as_of: date,
                    sessions: int = 60) -> float:
    """Median daily traded value, as a tradability proxy."""
    import statistics
    daily = [b for b in cache.read(symbol, "1d") if b.session <= as_of]
    recent = daily[-sessions:]
    if not recent:
        return 0.0
    return statistics.median(b.close * b.volume for b in recent)


def _cap_per_sector(rows: list[Hit], limit: int) -> list[Hit]:
    """Keep the best `limit` per sector, preserving the existing order.

    Applied AFTER ranking, so each sector keeps its strongest candidates
    rather than whichever happened to come first alphabetically.
    """
    if limit <= 0:
        return rows
    seen: dict[str, int] = {}
    out: list[Hit] = []
    for h in rows:
        key = h.sector or "Unknown"
        if seen.get(key, 0) >= limit:
            continue
        seen[key] = seen.get(key, 0) + 1
        out.append(h)
    return out


def scan_swing(symbols: list[str], cache: BarCache, params: SwingParams,
               as_of: date | None = None,
               include_squeeze: bool = True,
               sectors: dict[str, str] | None = None) -> SwingResult:
    """Run all five filters over `symbols`, then rank and trim each list."""
    out = SwingResult(params=params)
    sectors = sectors or {}
    as_of = as_of or date.today()
    side = build_side(params.side)
    slow = params.slow

    for symbol in symbols:
        hourly = [b for b in cache.read(symbol, "60m") if b.session <= as_of]
        weekly = cache.read(symbol, WEEKLY)
        if not hourly or len(weekly) < 2:
            continue
        out.last_session[symbol] = hourly[-1].session

        sma_at = _sma_accessor(cache, symbol, hourly, params, as_of)
        if sma_at is None:
            continue
        last_i = len(hourly) - 1
        smas = sma_at(last_i)
        if not smas:
            continue

        bar = hourly[last_i]
        # The levels in force DURING this hourly bar's week, so strictly an
        # earlier week — never the one the bar sits in, even once that week
        # has stopped trading. See `last_completed`.
        wk = last_completed(weekly, WEEKLY, bar.session,
                            include_current_period=False)
        if wk is None or period_key(wk.session, WEEKLY) >= period_key(
                bar.session, WEEKLY):
            continue
        wcpr = cpr_from(wk)
        out.bump("scanned")

        # The monthly CPR is attached to EVERY hit, not just filter 4: the
        # backtest found it works as a TARGET (gated mth_r2 went from -0.002
        # to +0.353 once price was actually below it) even though gating
        # entries on it bought nothing. So it is information on every row.
        mcpr = None
        monthly = cache.read(symbol, MONTHLY)
        if monthly:
            mb = last_completed(monthly, MONTHLY, bar.session,
                                include_current_period=False)
            if mb is not None and period_key(mb.session, MONTHLY) < period_key(
                    bar.session, MONTHLY):
                mcpr = cpr_from(mb)

        turnover = (median_turnover(cache, symbol, as_of)
                    if params.min_turnover_inr > 0 else 0.0)
        if params.min_turnover_inr > 0 and turnover < params.min_turnover_inr:
            out.bump("thin")
            continue

        barrier, barrier_name = side.barrier(wcpr, smas)
        base = dict(symbol=symbol, side=side.name, bar=bar, weekly=wcpr,
                    smas=smas, barrier=barrier, barrier_name=barrier_name,
                    to_barrier_pct=side.gap_pct(bar.close, barrier),
                    monthly=mcpr, turnover=turnover,
                    sector=sectors.get(symbol, "Unknown"))

        # --- 5. SQUEEZE: everything converged, price inside ---------------
        if include_squeeze:
            levels = [wcpr.tc, wcpr.bc] + list(smas.values())
            lo, hi = min(levels), max(levels)
            if lo > 0:
                spread = (hi - lo) / lo * 100.0
                if spread <= params.cluster_pct and lo <= bar.close <= hi:
                    out.add(F_SQUEEZE, Hit(cluster_pct=spread, cluster_lo=lo,
                                           cluster_hi=hi, **base))

        beyond_cpr = side.beyond(bar.close, side.edge(wcpr))
        if not beyond_cpr:
            continue
        out.bump("beyond_cpr")

        beyond_fast = all(side.beyond(bar.close, smas[p]) for p in params.fast_mid)
        if not beyond_fast:
            continue
        out.bump("beyond_fast")

        past_slow = side.beyond(bar.close, smas[slow])

        # --- 2. BELOW200: fast averages cleared, slow one not -------------
        if not past_slow:
            # Dated against the FAST barrier only. These names are below the
            # slow average by definition, so the full barrier would report
            # every one of them as having "just crossed" one bar ago.
            fast_cross = _cross_index(hourly, sma_at, weekly, last_i, side,
                                      params.lookback_sessions,
                                      only_periods=params.fast_mid)
            out.add(F_BELOW200,
                    Hit(to_slow_pct=side.gap_pct(bar.close, smas[slow]),
                        bars_since_cross=(None if fast_cross is None
                                          else last_i - fast_cross),
                        sessions_since_cross=_sessions_between(
                            hourly, fast_cross, last_i),
                        **base))
            continue
        out.bump("beyond_all")

        in_three = in_four = False

        # --- 3. PULLBACK: beyond everything, then back to a support -------
        cross_i = _cross_index(hourly, sma_at, weekly, last_i, side,
                               params.lookback_sessions)
        since = None if cross_i is None else last_i - cross_i
        sessions_since = _sessions_between(hourly, cross_i, last_i)
        pull = _retrace(hourly, last_i, wcpr, smas, since, side, params)
        if pull is not None:
            level, name, frm, exc = pull
            out.add(F_PULLBACK, Hit(bars_since_cross=since,
                                    sessions_since_cross=sessions_since,
                                    level=level, level_name=name,
                                    from_level_pct=frm,
                                    excursion_pct=exc, **base))
            in_three = True

        # --- 4. UNDERMONTH: short of the monthly CPR ----------------------
        if mcpr is not None:
            m_edge = side.edge(mcpr)
            if not side.beyond(bar.close, m_edge):
                out.add(F_UNDERMONTH,
                        Hit(to_monthly_pct=side.gap_pct(bar.close, m_edge),
                            **base))
                in_four = True

        # --- 1. FULL ------------------------------------------------------
        if not (params.exclusive and (in_three or in_four)):
            out.add(F_FULL, Hit(bars_since_cross=since,
                                sessions_since_cross=sessions_since, **base))

    out.buckets = _rank_and_trim(out.buckets, params)
    return out


def _rank_and_trim(buckets: dict[str, list[Hit]],
                   params: SwingParams) -> dict[str, list[Hit]]:
    """Order each list by what makes a candidate tradeable, then cut it down.

    Filter 1 is sorted by SMALLEST clear-by, which reverses the original
    order. The backtest's target column was monotonic in distance, so a name
    that has already run a long way past its barrier has spent the move: the
    stop is now far behind it and the reward:risk is gone. The names worth
    looking at are the ones that just got there.

    Distance past the barrier and time since crossing say related but not
    identical things — a name can sit just above its barrier for three weeks —
    so filters 1 and 2 apply BOTH: `fresh_sessions` as a filter, distance as the
    sort. Distance is the sort because it is the number that sets where the
    stop goes, which is what makes one surviving row better than another.
    """
    out: dict[str, list[Hit]] = {}
    for which, rows in buckets.items():
        if which == F_SQUEEZE:
            # A squeeze is a state, not a crossing, so freshness does not
            # apply to it; tightness is the whole ranking.
            rows = sorted(rows, key=lambda h: h.cluster_pct or 0.0)
        elif which == F_BELOW200:
            rows = _only_fresh(rows, params.fresh_sessions)
            rows = sorted(rows, key=lambda h: h.to_slow_pct or 0.0)
            if params.max_to_slow_pct:
                rows = [h for h in rows
                        if (h.to_slow_pct or 0.0) <= params.max_to_slow_pct]
        elif which == F_UNDERMONTH:
            rows = sorted(rows, key=lambda h: h.to_monthly_pct or 0.0)
            if params.max_to_monthly_pct:
                rows = [h for h in rows
                        if (h.to_monthly_pct or 0.0) <= params.max_to_monthly_pct]
        elif which == F_PULLBACK:
            # Big advance, small giveback. A 2% rise that handed back 1.5% is
            # a failure, not a pullback, and the raw gap cannot tell them apart.
            #
            # Ordered by WHICH level price came back to first, then by that
            # ratio: resting on the weekly CPR and drooping to the 200 SMA are
            # different situations sharing a label. Freshness is deliberately
            # NOT applied here - a pullback is by definition some time after
            # the crossing, so filtering on recency would empty the list.
            rows = sorted(rows, key=lambda h: (h.support_rank,
                                               -(h.pullback_ratio or 0.0)))
            if params.min_pullback_ratio:
                rows = [h for h in rows
                        if (h.pullback_ratio or 0.0) >= params.min_pullback_ratio]
        else:                                   # FULL
            rows = _only_fresh(rows, params.fresh_sessions)
            rows = sorted(rows, key=lambda h: h.clear_by_pct)
            if params.max_clear_by_pct:
                rows = [h for h in rows
                        if h.clear_by_pct <= params.max_clear_by_pct]
        out[which] = _cap_per_sector(rows, params.max_per_sector)
    return out


def _only_fresh(rows: list[Hit], fresh_sessions: int) -> list[Hit]:
    """Keep rows whose breakout is recent, in SESSIONS. 0 = today only.

    Negative disables the filter; 0 is a meaningful setting ("broke out
    today"), so it cannot double as the off switch the way a bar count did.

    An undated breakout is dropped, not kept: it means the name was already
    beyond its barrier before the lookback began, which is the oldest case
    there is rather than an unknown one.
    """
    if fresh_sessions < 0:
        return rows
    return [h for h in rows
            if h.sessions_since_cross is not None
            and h.sessions_since_cross <= fresh_sessions]


def _beyond_at(hourly, sma_at, weekly, i: int, side: Side,
               only_periods: tuple[int, ...] | None) -> bool | None:
    """Was the close at bar `i` beyond the barrier IT faced? None = unknowable.

    Judged against that bar's own barrier, never today's: the weekly CPR steps
    weekly and the moving averages move every bar, so reusing the current one
    would misdate every crossing.
    """
    smas = sma_at(i)
    if not smas:
        return None
    if only_periods is not None:
        smas = {p: v for p, v in smas.items() if p in only_periods}
        if not smas:
            return None
    wk = last_completed(weekly, WEEKLY, hourly[i].session,
                        include_current_period=False)
    if wk is None:
        return None
    barrier, _ = side.barrier(cpr_from(wk), smas)
    return side.beyond(hourly[i].close, barrier)


def _cross_index(hourly, sma_at, weekly, last_i: int, side: Side,
                 lookback_sessions: int = 60,
                 only_periods: tuple[int, ...] | None = None) -> int | None:
    """Index of the first bar of the SESSION the current breakout began in.

    ### Why this is dated on session closes, not on hourly bars

    The obvious implementation — walk back to the last hourly bar that was not
    beyond the barrier — is wrong, and wrong in the direction that matters. On
    2026-12-02 HDFCBANK had been above its barrier since early November, dipped
    below the weekly TC for three hourly bars from 09:15, and recovered at
    12:15. Counting bars reported "crossed 3 bars ago" and put a month-old
    breakout at the top of a list whose entire purpose is to find new ones. Any
    stock oscillating around its barrier re-arms that clock every time it
    wobbles, so the names most likely to look fresh are the ones that have been
    sitting there longest.

    A session close is the smallest unit that cannot be re-armed by an
    intraday wobble. The breakout session is the first of the current unbroken
    run of sessions that CLOSED beyond the barrier; a dip that recovers before
    the close never happened as far as this is concerned.

    `only_periods` restricts which moving averages count toward the barrier.
    Filter 2 needs it: its names are below the slow average by definition, so
    including it asks when the close was last short of a level it has never
    passed, and the answer is always "the last bar".

    Returns None when no qualifying earlier session exists inside
    `lookback_sessions` — meaning the breakout is older than the window, which
    callers treat as stale rather than as missing.
    """
    # Session -> (first index, last index), in order, up to last_i.
    spans: list[tuple[date, int, int]] = []
    for i in range(last_i + 1):
        day = hourly[i].session
        if spans and spans[-1][0] == day:
            spans[-1] = (day, spans[-1][1], i)
        else:
            spans.append((day, i, i))
    spans = spans[-lookback_sessions:]

    # Walk back over session CLOSES. The newest session may still be forming;
    # its latest bar stands in for its close, which is what the scanner is
    # judging anyway.
    for n in range(len(spans) - 1, -1, -1):
        _, first_i, close_i = spans[n]
        beyond = _beyond_at(hourly, sma_at, weekly, close_i, side, only_periods)
        if beyond is None:
            return None
        if not beyond:
            # This session closed short of its barrier, so the breakout is the
            # NEXT session. If there is none, the current session is it.
            return spans[n + 1][1] if n + 1 < len(spans) else first_i
    return None


def _sessions_between(hourly, cross_i: int | None, last_i: int) -> int | None:
    """Completed sessions from the breakout to now. 0 = it happened today."""
    if cross_i is None:
        return None
    days = {hourly[i].session for i in range(cross_i, last_i + 1)}
    return len(days) - 1


def _retrace(hourly, last_i: int, cpr: Cpr, smas: dict[int, float],
             since: int | None, side: Side, params: SwingParams):
    """Is price back at a level it had clearly left?

    Three tests, because "near a level" is not a retracement: within
    `support_near_pct` on the correct side, still on that side, and having
    travelled `min_excursion_pct` away from it since the crossing. Without the
    third, every stock drifting on its 20 SMA would be reported as a setup.
    """
    bar = hourly[last_i]
    window = hourly[max(0, last_i - (since or params.lookback_bars)):last_i + 1]
    if not window:
        return None
    extreme = (max(b.high for b in window) if side.is_long
               else min(b.low for b in window))

    best = None
    for value, name in side.supports(cpr, smas):
        if value <= 0 or not side.beyond(bar.close, value):
            continue
        gap = abs(bar.close - value) / value * 100.0
        if gap > params.support_near_pct:
            continue
        exc = abs(extreme - value) / value * 100.0
        if exc < params.min_excursion_pct:
            continue
        if best is None or gap < best[2]:
            best = (value, name, gap, exc)
    return best
