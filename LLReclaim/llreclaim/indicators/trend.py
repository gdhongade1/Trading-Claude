"""Trend filters — the swappable answer to "is the stock in a downtrend?".

The strategy prose says only "stock is in downtrend", which is three different
rules depending on who reads it. Rather than pick one and bake it in, each is an
implementation of `ITrendFilter` and the backtest ranks them. `NoTrendFilter` is
the control group: if a filter cannot beat "no filter at all", it is decoration.

The daily filter is the one with teeth, and the one most easily got wrong: it
must read the last COMPLETED daily bar. Using today's forming bar to decide
whether to take a trade at 10:00 today is lookahead, and it flatters results
badly. That constraint is enforced structurally in `build_daily_trend_map`
by shifting the series, not by remembering to be careful.
"""

from __future__ import annotations

import bisect
from collections.abc import Sequence
from datetime import date, timedelta
from itertools import pairwise
from typing import Protocol, TypeVar, runtime_checkable

from ..bars import Bar

# What `_shift_one_session` carries: a trend verdict (int) or an MA tuple.
T = TypeVar("T")


@runtime_checkable
class ITrendFilter(Protocol):
    name: str

    def update(self, bar: Bar) -> None:
        """Advance internal state with the just-closed bar."""
        ...

    def is_downtrend(self) -> bool:
        """True if a LONG reversal setup may be armed on the current bar."""
        ...

    def is_uptrend(self) -> bool:
        """True if a SHORT reversal setup may be armed on the current bar.

        Deliberately not `not is_downtrend()`: a sideways market is neither,
        and a filter that treats "not down" as "up" would arm every short in
        a range.
        """
        ...

    def reset(self) -> None:
        ...


class Ema:
    """Streaming exponential moving average."""

    def __init__(self, period: int) -> None:
        if period < 1:
            raise ValueError("EMA period must be >= 1")
        self.period = period
        self.alpha = 2.0 / (period + 1.0)
        self.value: float | None = None
        self._count = 0

    def update(self, x: float) -> float | None:
        self._count += 1
        if self.value is None:
            self.value = x
        else:
            self.value += self.alpha * (x - self.value)
        # Not trustworthy until it has seen a full period of data.
        return self.value if self._count >= self.period else None

    @property
    def ready(self) -> bool:
        return self._count >= self.period

    def reset(self) -> None:
        self.value = None
        self._count = 0


class Sma:
    """Streaming simple moving average.

    Separate from `Ema` because "the 200 DMA" means a SIMPLE average in every
    chart package and every conversation about one. Running the RSI/MA strategy
    on EMAs would test a different, faster stack than the one the rules describe,
    and the two disagree most exactly where it matters — on the pullback, near
    the line.
    """

    def __init__(self, period: int) -> None:
        if period < 1:
            raise ValueError("SMA period must be >= 1")
        self.period = period
        self.value: float | None = None
        self._window: list[float] = []
        self._sum = 0.0

    def update(self, x: float) -> float | None:
        self._window.append(x)
        self._sum += x
        if len(self._window) > self.period:
            self._sum -= self._window.pop(0)
        if len(self._window) < self.period:
            return None
        self.value = self._sum / self.period
        return self.value

    @property
    def ready(self) -> bool:
        return len(self._window) >= self.period

    def reset(self) -> None:
        self.value = None
        self._window.clear()
        self._sum = 0.0


# --------------------------------------------------------------------------- #


class NoTrendFilter:
    """Control group. Takes every setup regardless of context."""

    name = "none"

    def update(self, bar: Bar) -> None:
        return None

    def is_downtrend(self) -> bool:
        return True

    def is_uptrend(self) -> bool:
        return True

    def reset(self) -> None:
        return None


class EmaStackTrend:
    """Downtrend = close < fast EMA < slow EMA, on the execution timeframe."""

    name = "ema_stack"

    def __init__(self, fast: int = 20, slow: int = 50) -> None:
        if fast >= slow:
            raise ValueError("fast EMA period must be shorter than slow")
        self._fast = Ema(fast)
        self._slow = Ema(slow)
        self._down = False
        self._up = False

    def update(self, bar: Bar) -> None:
        f = self._fast.update(bar.close)
        s = self._slow.update(bar.close)
        ready = f is not None and s is not None
        self._down = ready and bar.close < f < s
        self._up = ready and bar.close > f > s

    def is_downtrend(self) -> bool:
        return self._down

    def is_uptrend(self) -> bool:
        return self._up

    def reset(self) -> None:
        self._fast.reset()
        self._slow.reset()
        self._down = False
        self._up = False


class SwingStructureTrend:
    """Structure from confirmed pivots.

    Downtrend = `pivots` consecutive lower highs AND lower lows.
    Uptrend   = `pivots` consecutive higher highs AND higher lows.

    Requiring both sides is the point: a falling low with a rising high is an
    expanding range, not a trend, and neither verdict should fire on it.

    Fed confirmed pivots by the engine rather than raw bars, so it inherits the
    same confirmation lag and cannot see a swing before it was knowable.
    """

    name = "swing_structure"

    def __init__(self, pivots: int = 2) -> None:
        self.required = max(1, pivots)
        self._lows: list[float] = []
        self._highs: list[float] = []

    def update(self, bar: Bar) -> None:
        return None  # driven by on_pivot, not by bars

    def on_pivot_low(self, price: float) -> None:
        self._lows.append(price)
        self._lows = self._lows[-(self.required + 1):]

    def on_pivot_high(self, price: float) -> None:
        self._highs.append(price)
        self._highs = self._highs[-(self.required + 1):]

    @staticmethod
    def _monotonic(xs: list[float], needed: int, rising: bool) -> bool:
        """True when the last `needed`+1 values move strictly one way."""
        if len(xs) < needed + 1:
            return False
        tail = xs[-(needed + 1):]
        if rising:
            return all(b > a for a, b in pairwise(tail))
        return all(b < a for a, b in pairwise(tail))

    def is_downtrend(self) -> bool:
        return (self._monotonic(self._lows, self.required, rising=False)
                and self._monotonic(self._highs, self.required, rising=False))

    def is_uptrend(self) -> bool:
        return (self._monotonic(self._lows, self.required, rising=True)
                and self._monotonic(self._highs, self.required, rising=True))

    def reset(self) -> None:
        self._lows.clear()
        self._highs.clear()


DOWN, FLAT, UP = -1, 0, 1


class HtfDailyTrend:
    """Trend decided on the daily chart, as of the last COMPLETED day.

    Takes a precomputed {session date -> DOWN | FLAT | UP} map. Building the
    map is where the one-session shift happens, so no caller can accidentally
    consult today's bar. A session absent from the map is FLAT, which permits
    neither direction — the safe default for warmup and for gaps in the data.
    """

    name = "htf_daily"

    def __init__(self, trend_by_session: dict[date, int]) -> None:
        self._map = trend_by_session
        self._current = FLAT

    def update(self, bar: Bar) -> None:
        self._current = self._map.get(bar.session, FLAT)

    def is_downtrend(self) -> bool:
        return self._current == DOWN

    def is_uptrend(self) -> bool:
        return self._current == UP

    def reset(self) -> None:
        self._current = FLAT


class HtfTrend:
    """Trend from ANY higher timeframe, resolved by effective date.

    Generalises the daily filter so a weekly verdict can govern daily
    execution. Each higher-timeframe bar yields one verdict and an
    `effective_from` date — the first day on which that bar had closed. A
    session takes the latest verdict already in force, found by bisect, so
    nothing can consult a bar that has not finished forming.
    """

    def __init__(self, series: list[tuple[date, int]], name: str = "htf") -> None:
        self.name = name
        self._dates = [d for d, _ in series]
        self._verdicts = [v for _, v in series]
        self._current = FLAT

    def update(self, bar: Bar) -> None:
        i = bisect.bisect_right(self._dates, bar.session) - 1
        self._current = self._verdicts[i] if i >= 0 else FLAT

    def is_downtrend(self) -> bool:
        return self._current == DOWN

    def is_uptrend(self) -> bool:
        return self._current == UP

    def reset(self) -> None:
        self._current = FLAT


class CompositeTrend:
    """Every constituent must agree. Used for 'weekly AND daily downtrend'.

    `all()` rather than a majority: the point of asking two timeframes is
    that both confirm, and a filter that fires when one disagrees is not the
    thing a chart reader means by "in a downtrend on W and D".
    """

    def __init__(self, parts: list, name: str = "composite") -> None:
        self.name = name
        self.parts = parts

    def update(self, bar: Bar) -> None:
        for p in self.parts:
            p.update(bar)

    def is_downtrend(self) -> bool:
        return bool(self.parts) and all(p.is_downtrend() for p in self.parts)

    def is_uptrend(self) -> bool:
        return bool(self.parts) and all(p.is_uptrend() for p in self.parts)

    def reset(self) -> None:
        for p in self.parts:
            p.reset()


def build_htf_trend_series(
    htf_bars: list[Bar], fast: int = 20, slow: int = 50,
    require_close_beyond_fast: bool = True, step_days: int = 1,
) -> list[tuple[date, int]]:
    """(effective_from, verdict) pairs for any higher timeframe.

    `step_days` is how long the bar covers: 1 for daily, 7 for weekly. The
    verdict computed on a bar takes effect only after the bar has closed, so
    a weekly bar stamped Monday governs the FOLLOWING Monday onward.
    """
    fast_ema, slow_ema = Ema(fast), Ema(slow)
    out: list[tuple[date, int]] = []

    for bar in htf_bars:
        f = fast_ema.update(bar.close)
        s = slow_ema.update(bar.close)
        if f is None or s is None:
            verdict = FLAT
        elif require_close_beyond_fast:
            if bar.close < f < s:
                verdict = DOWN
            elif bar.close > f > s:
                verdict = UP
            else:
                verdict = FLAT
        else:
            verdict = DOWN if f < s else UP
        out.append((bar.session + timedelta(days=step_days), verdict))

    return out


def build_daily_trend_map(
    daily_bars: list[Bar], fast: int = 20, slow: int = 50,
    require_close_beyond_fast: bool = True,
) -> dict[date, int]:
    """Map each session to the daily verdict from the PREVIOUS session.

    Returns DOWN / FLAT / UP. The shift is the whole point: session D's verdict
    is computed from daily bars up to and including D-1, so an intraday
    decision on day D never consults day D's own high, low or close.

    FLAT is a real third state, not a placeholder. Treating "not down" as "up"
    would arm a short on every sideways day.
    """
    fast_ema, slow_ema = Ema(fast), Ema(slow)
    verdicts: list[tuple[date, int]] = []

    for bar in daily_bars:
        f = fast_ema.update(bar.close)
        s = slow_ema.update(bar.close)
        if f is None or s is None:
            verdict = FLAT
        elif require_close_beyond_fast:
            if bar.close < f < s:
                verdict = DOWN
            elif bar.close > f > s:
                verdict = UP
            else:
                verdict = FLAT
        else:
            verdict = DOWN if f < s else UP
        verdicts.append((bar.session, verdict))

    return _shift_one_session(verdicts)


def _shift_one_session(computed: list[tuple[date, T]]) -> dict[date, T]:
    """Map each session to the value computed on the PREVIOUS session.

    The single copy of this project's most important rule: anything derived
    from daily bars governs the day AFTER the bar that produced it. An
    intraday decision on day D may consult D-1's close but never D's own
    high, low or close.

    Both the daily trend verdict and the daily MA values go through here, so
    there is one implementation of the shift rather than two that can drift
    apart. A session with no predecessor is simply absent from the result,
    which callers must read as "not knowable yet" rather than as a default.
    """
    out: dict[date, T] = {}
    for (_, value), (next_session, _) in zip(computed, computed[1:], strict=False):
        out[next_session] = value
    return out


def build_daily_ma_map(
    daily_bars: list[Bar], periods: Sequence[int] = (50, 100, 200),
) -> dict[date, tuple[float, ...]]:
    """Map each session to the daily MA VALUES as of the previous close.

    Values, not a verdict. The RSI/MA strategy needs the 50 DMA as a price —
    "has the stock pulled back to within 1% of its 50 DMA?" cannot be answered
    from an UP/DOWN/FLAT label. The regime verdict is then derived from the
    same tuple by `ma_stack_verdict`, so the number the engine measures
    proximity against and the number that decides the trend are guaranteed to
    be the same number.

    A session appears only once every MA in `periods` is fully formed, so the
    engine cannot arm a setup against a 200 DMA built from 30 bars.
    """
    if not periods:
        raise ValueError("ma_stack periods must not be empty")

    smas = [Sma(p) for p in periods]
    computed: list[tuple[date, tuple[float, ...]]] = []

    for bar in daily_bars:
        values = [sma.update(bar.close) for sma in smas]
        if all(v is not None for v in values):
            computed.append((bar.session, tuple(float(v) for v in values)))

    return _shift_one_session(computed)


def build_above_ma_map(daily_bars: list[Bar],
                       period: int = 200) -> dict[date, bool]:
    """Map each session to "was the index above its N-day MA at the LAST close?".

    The classic long-only regime switch, and the one place a portfolio-level
    filter is most likely to cheat: asking "is the index above its 200 DMA"
    using *today's* close decides today's trades with today's outcome, and it
    flatters a drawdown number enormously. Going through
    `_shift_one_session` makes that impossible rather than merely discouraged.

    A session absent from the map is not knowable yet — during the first 200
    sessions, or across a gap — and callers must decide explicitly what to do
    with it rather than reading a missing key as False.
    """
    sma = Sma(period)
    computed: list[tuple[date, bool]] = []
    for bar in daily_bars:
        ma = sma.update(bar.close)
        if ma is not None:
            computed.append((bar.session, bar.close > ma))
    return _shift_one_session(computed)


def ma_stack_verdict(values: tuple[float, ...] | None) -> int:
    """UP when the MAs are stacked bullishly, DOWN when bearishly, else FLAT.

    `periods` is ordered fast-to-slow, so a bullish stack is strictly
    DESCENDING in value (MA50 > MA100 > MA200) and a bearish one strictly
    ascending.

    Deliberately reads only the moving averages, never a close. The stack
    ordering is a property of completed daily bars alone, which is what makes
    it safe to consult at 10:00 on an unfinished day; where the live price
    sits relative to the stack is a separate, intraday question the engine
    asks with the current bar.

    FLAT is a real third state. A tangled stack is neither an uptrend nor a
    downtrend, and treating "not up" as "down" would arm a short on every
    sideways name in the universe.
    """
    if not values or len(values) < 2:
        return FLAT
    if all(a > b for a, b in pairwise(values)):
        return UP
    if all(a < b for a, b in pairwise(values)):
        return DOWN
    return FLAT


def build_ma_stack_trend(daily_bars: list[Bar],
                         periods: Sequence[int] = (50, 100, 200)) -> HtfDailyTrend:
    """The 50/100/200 DMA stack as a plain trend filter.

    Exposed as a filter in its own right, not just as part of the RSI/MA
    strategy, so the existing setups can be re-run against an MA-stack regime
    and compared with the EMA-stack and swing-structure answers. The ranking is
    the point: a filter that cannot beat `none` is decoration.
    """
    ma_map = build_daily_ma_map(daily_bars, periods)
    return HtfDailyTrend({session: ma_stack_verdict(values)
                          for session, values in ma_map.items()})


def build_trend_filter(cfg, daily_bars: list[Bar] | None = None,
                       override: str | None = None) -> ITrendFilter:
    """Factory. The only place that maps a config string to a class."""
    kind = override or cfg.get("strategy.trend_filter", "htf_daily")

    if kind == "none":
        return NoTrendFilter()
    if kind == "ma_stack":
        return build_ma_stack_trend(
            daily_bars or [],
            periods=cfg.get("strategy.ma_stack.periods", (50, 100, 200)),
        )
    if kind == "ema_stack":
        return EmaStackTrend(
            fast=int(cfg.get("strategy.ema_stack.fast", 20)),
            slow=int(cfg.get("strategy.ema_stack.slow", 50)),
        )
    if kind == "swing_structure":
        return SwingStructureTrend(
            pivots=int(cfg.get("strategy.swing_structure.pivots", 2)),
        )
    if kind == "htf_daily":
        return HtfDailyTrend(build_daily_trend_map(
            daily_bars or [],
            fast=int(cfg.get("strategy.htf_daily.fast", 20)),
            slow=int(cfg.get("strategy.htf_daily.slow", 50)),
            require_close_beyond_fast=bool(
                cfg.get("strategy.htf_daily.require_close_beyond_fast", True)),
        ))
    raise ValueError(f"Unknown trend filter '{kind}'")


ALL_FILTERS = ("none", "ema_stack", "swing_structure", "htf_daily",
               "weekly_daily", "ma_stack")

# Filters that cannot be built from the execution timeframe alone: they need
# this symbol's DAILY bars loaded first. `orchestrator.trend_for` consults
# this rather than re-listing the names, so adding a daily filter in one place
# cannot leave the loader behind — which would silently build the filter from
# an empty bar list and return FLAT for every session.
NEEDS_DAILY_BARS = ("htf_daily", "ma_stack")
