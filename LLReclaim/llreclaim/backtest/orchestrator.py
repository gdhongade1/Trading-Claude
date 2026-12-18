"""Wire the cache, the engine and the runner into one backtest.

Kept separate from the runner so the runner stays a pure bar-loop with no idea
where bars come from, and this module stays the only place that knows a
backtest needs daily bars when the daily trend filter is selected.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import date, datetime

from ..bars import Bar, to_bars
from ..config import Config, load_config
from ..engine.direction import LONG, SHORT, build_direction
from ..engine.state_machine import EngineParams, LLReclaimEngine
from ..indicators.trend import (
    CompositeTrend,
    HtfDailyTrend,
    HtfTrend,
    NEEDS_DAILY_BARS,
    build_htf_trend_series,
    ITrendFilter,
    build_daily_trend_map,
    build_ma_stack_trend,
    build_trend_filter,
)
from ..logging_setup import get_logger
from ..sources.cache import BarCache
from .costs import CostModel
from .runner import BacktestRunner, RunnerParams, Trade, apply_portfolio_constraints

log = get_logger("orchestrator")


@dataclass
class BacktestResult:
    interval: str
    trend_filter: str
    cost_profile: str = ""
    direction: str = LONG
    trades: list[Trade] = field(default_factory=list)
    constrained: list[Trade] = field(default_factory=list)
    signals: int = 0
    symbols_run: int = 0
    symbols_skipped: int = 0
    bars_seen: int = 0
    skipped: dict[str, int] = field(default_factory=dict)
    boxes: int = 0
    volume_available: bool = True
    first_bar: datetime | None = None
    last_bar: datetime | None = None

    def merge_skips(self, skips: dict[str, int]) -> None:
        for k, v in skips.items():
            self.skipped[k] = self.skipped.get(k, 0) + v


def _load_symbol_bars(cache: BarCache, symbol: str, interval: str,
                      start: date | None = None,
                      end: date | None = None) -> list[Bar]:
    df = cache.read(symbol, interval)
    if len(df) == 0:
        return []
    bars = to_bars(df)
    if start is not None:
        bars = [b for b in bars if b.session >= start]
    if end is not None:
        bars = [b for b in bars if b.session <= end]
    return bars


def trend_for(cfg: Config, kind: str, cache: BarCache,
               symbol: str) -> ITrendFilter | None:
    """Build this symbol's trend filter, loading daily bars if the kind needs them."""
    if kind == "weekly_daily":
        return _weekly_daily_trend(cfg, cache, symbol)
    if kind not in NEEDS_DAILY_BARS:
        return build_trend_filter(cfg, override=kind)

    # Returning None rather than an empty filter is deliberate: the caller
    # counts it as a skipped symbol. A daily filter built from no daily bars
    # answers FLAT for every session, which looks exactly like a strategy that
    # found no setups.
    daily = _load_symbol_bars(cache, symbol, "1d")
    if not daily:
        return None

    if kind == "ma_stack":
        return build_ma_stack_trend(
            daily, periods=cfg.get("strategy.ma_stack.periods", (50, 100, 200)))

    return HtfDailyTrend(build_daily_trend_map(
        daily,
        fast=int(cfg.get("strategy.htf_daily.fast", 20)),
        slow=int(cfg.get("strategy.htf_daily.slow", 50)),
        require_close_beyond_fast=bool(
            cfg.get("strategy.htf_daily.require_close_beyond_fast", True)),
    ))


def run_random_entry(interval: str, trend_filter: str = "none",
                     symbols: list[str] | None = None,
                     cfg: Config | None = None,
                     cache: BarCache | None = None,
                     start: date | None = None,
                     end: date | None = None,
                     direction: str = LONG,
                     seed: int = 0) -> BacktestResult:
    """The control: same universe, screen, stop and target — random entry."""
    from ..engine.random_entry import RandomEntryEngine, RandomEntryParams

    cfg = cfg or load_config()
    cache = cache or BarCache(cfg.get("paths.cache", "data/bars"))
    symbols = symbols if symbols is not None else cfg.symbols()

    costs = CostModel.from_config(cfg)
    runner = BacktestRunner(RunnerParams.from_config(cfg), costs,
                            EngineParams.from_config(cfg))
    params = RandomEntryParams.from_config(cfg, seed=seed)
    side = build_direction(direction)

    warmup = int(cfg.get("backtest.warmup_bars", 60))
    result = BacktestResult(interval=interval,
                            trend_filter=f"random:{trend_filter}",
                            cost_profile=costs.name, direction=side.name)

    for symbol in symbols:
        bars = _load_symbol_bars(cache, symbol, interval, start, end)
        if len(bars) < warmup:
            result.symbols_skipped += 1
            continue
        trend = trend_for(cfg, trend_filter, cache, symbol)
        if trend is None:
            result.symbols_skipped += 1
            continue

        engine = RandomEntryEngine(symbol, params, trend, side)
        sym_result = runner.run(symbol, bars, engine=engine)
        for t in sym_result.trades:
            t.trend_filter = f"random:{trend_filter}"

        result.trades.extend(sym_result.trades)
        result.signals += sym_result.signals
        result.merge_skips(sym_result.skipped)
        result.symbols_run += 1
        result.bars_seen += len(bars)
        first, last = bars[0].ts, bars[-1].ts
        result.first_bar = first if result.first_bar is None else min(result.first_bar, first)
        result.last_bar = last if result.last_bar is None else max(result.last_bar, last)

    result.constrained = apply_portfolio_constraints(
        result.trades, int(cfg.get("sizing.max_positions", 5)))
    return result


def build_level_book(cfg: Config, cache: BarCache, symbol: str):
    """Support/resistance from weekly AND daily swing pivots.

    Returns None when levels are switched off, so the engine can tell "no
    level nearby" from "levels were never consulted".
    """
    if not bool(cfg.get("levels.enabled", False)):
        return None

    from ..indicators.levels import CompositeLevelBook, LevelBook, build_pivot_points

    tol = float(cfg.get("levels.tolerance_pct", 0.75))
    touches = int(cfg.get("levels.min_touches", 2))
    books = []
    for interval, strength, step in (("1d", int(cfg.get("levels.daily_pivot_strength", 5)), 1),
                                     ("1wk", int(cfg.get("levels.weekly_pivot_strength", 3)), 7)):
        bars = _load_symbol_bars(cache, symbol, interval)
        if bars:
            books.append(LevelBook(build_pivot_points(bars, strength, interval, step),
                                   tolerance_pct=tol, min_touches=touches))
    return CompositeLevelBook(books) if books else None


def _weekly_daily_trend(cfg: Config, cache: BarCache, symbol: str):
    """Downtrend on the WEEKLY chart and the DAILY chart at the same time.

    This is how the setup is actually screened by hand: find names falling on
    both W and D, then drop to the daily to mark the candle. Every earlier
    daily run here used a daily filter alone, which is a materially looser
    condition.
    """
    weekly = _load_symbol_bars(cache, symbol, "1wk")
    daily = _load_symbol_bars(cache, symbol, "1d")
    if not weekly or not daily:
        return None

    fast = int(cfg.get("strategy.htf_daily.fast", 20))
    slow = int(cfg.get("strategy.htf_daily.slow", 50))
    beyond = bool(cfg.get("strategy.htf_daily.require_close_beyond_fast", True))
    w_fast = int(cfg.get("strategy.weekly.fast", 10))
    w_slow = int(cfg.get("strategy.weekly.slow", 30))

    return CompositeTrend([
        HtfTrend(build_htf_trend_series(weekly, w_fast, w_slow, beyond, step_days=7),
                 name="weekly"),
        HtfTrend(build_htf_trend_series(daily, fast, slow, beyond, step_days=1),
                 name="daily"),
    ], name="weekly_daily")


def run_sweep(interval: str, trend_filter: str = "none",
              symbols: list[str] | None = None,
              cfg: Config | None = None,
              cache: BarCache | None = None,
              start: date | None = None,
              end: date | None = None,
              direction: str = LONG) -> BacktestResult:
    """The liquidity sweep in isolation, with no surrounding structure."""
    from ..engine.sweep import SweepEngine, SweepParams

    cfg = cfg or load_config()
    cache = cache or BarCache(cfg.get("paths.cache", "data/bars"))
    symbols = symbols if symbols is not None else cfg.symbols()

    costs = CostModel.from_config(cfg)
    runner = BacktestRunner(RunnerParams.from_config(cfg), costs,
                            EngineParams.from_config(cfg))
    params = SweepParams.from_config(cfg)
    side = build_direction(direction)

    warmup = int(cfg.get("backtest.warmup_bars", 60))
    result = BacktestResult(interval=interval, trend_filter=f"sweep:{trend_filter}",
                            cost_profile=costs.name, direction=side.name)

    for symbol in symbols:
        bars = _load_symbol_bars(cache, symbol, interval, start, end)
        if len(bars) < warmup:
            result.symbols_skipped += 1
            continue
        trend = trend_for(cfg, trend_filter, cache, symbol)
        if trend is None:
            result.symbols_skipped += 1
            continue

        engine = SweepEngine(symbol, params, trend, side)
        sym_result = runner.run(symbol, bars, engine=engine)
        for t in sym_result.trades:
            t.trend_filter = f"sweep:{trend_filter}"

        result.trades.extend(sym_result.trades)
        result.signals += sym_result.signals
        result.boxes += engine.pools_seen
        result.merge_skips(sym_result.skipped)
        result.symbols_run += 1
        result.bars_seen += len(bars)
        first, last = bars[0].ts, bars[-1].ts
        result.first_bar = first if result.first_bar is None else min(result.first_bar, first)
        result.last_bar = last if result.last_bar is None else max(result.last_bar, last)

    result.constrained = apply_portfolio_constraints(
        result.trades, int(cfg.get("sizing.max_positions", 5)))
    return result


def run_marubozu(interval: str, trend_filter: str = "none",
                 symbols: list[str] | None = None,
                 cfg: Config | None = None,
                 cache: BarCache | None = None,
                 start: date | None = None,
                 end: date | None = None,
                 direction: str = LONG) -> BacktestResult:
    """Marubozu retracement: buy a 50-60% pullback into a big clean candle."""
    from ..engine.marubozu import MarubozuEngine, MarubozuParams

    cfg = cfg or load_config()
    cache = cache or BarCache(cfg.get("paths.cache", "data/bars"))
    symbols = symbols if symbols is not None else cfg.symbols()

    costs = CostModel.from_config(cfg)
    runner = BacktestRunner(RunnerParams.from_config(cfg), costs,
                            EngineParams.from_config(cfg))
    params = MarubozuParams.from_config(cfg)
    side = build_direction(direction)

    warmup = int(cfg.get("backtest.warmup_bars", 60))
    result = BacktestResult(interval=interval,
                            trend_filter=f"marubozu:{trend_filter}",
                            cost_profile=costs.name, direction=side.name)

    for symbol in symbols:
        bars = _load_symbol_bars(cache, symbol, interval, start, end)
        if len(bars) < warmup:
            result.symbols_skipped += 1
            continue
        trend = trend_for(cfg, trend_filter, cache, symbol)
        if trend is None:
            result.symbols_skipped += 1
            continue

        engine = MarubozuEngine(symbol, params, trend, side)
        sym_result = runner.run(symbol, bars, engine=engine)
        for t in sym_result.trades:
            t.trend_filter = f"marubozu:{trend_filter}"

        result.trades.extend(sym_result.trades)
        result.signals += sym_result.signals
        result.boxes += engine.marubozus_found
        result.merge_skips(sym_result.skipped)
        result.symbols_run += 1
        result.bars_seen += len(bars)
        first, last = bars[0].ts, bars[-1].ts
        result.first_bar = first if result.first_bar is None else min(result.first_bar, first)
        result.last_bar = last if result.last_bar is None else max(result.last_bar, last)

    result.constrained = apply_portfolio_constraints(
        result.trades, int(cfg.get("sizing.max_positions", 5)))
    return result


def run_fakey(interval: str, trend_filter: str = "none",
              symbols: list[str] | None = None,
              cfg: Config | None = None,
              cache: BarCache | None = None,
              start: date | None = None,
              end: date | None = None,
              direction: str = LONG) -> BacktestResult:
    """Fakey / W-bottom: lower low, rally, liquidity sweep, reclaim."""
    from ..engine.fakey import FakeyEngine, FakeyParams

    cfg = cfg or load_config()
    cache = cache or BarCache(cfg.get("paths.cache", "data/bars"))
    symbols = symbols if symbols is not None else cfg.symbols()

    runner = BacktestRunner(RunnerParams.from_config(cfg),
                            CostModel.from_config(cfg),
                            EngineParams.from_config(cfg))
    costs = CostModel.from_config(cfg)
    params = FakeyParams.from_config(cfg)
    side = build_direction(direction)

    warmup = int(cfg.get("backtest.warmup_bars", 60))
    result = BacktestResult(interval=interval, trend_filter=f"fakey:{trend_filter}",
                            cost_profile=costs.name, direction=side.name)
    volume_seen = False

    for symbol in symbols:
        bars = _load_symbol_bars(cache, symbol, interval, start, end)
        if len(bars) < warmup:
            result.symbols_skipped += 1
            continue
        trend = trend_for(cfg, trend_filter, cache, symbol)
        if trend is None:
            result.symbols_skipped += 1
            continue

        engine = FakeyEngine(symbol, params, trend, side)
        sym_result = runner.run(symbol, bars, engine=engine)
        volume_seen = volume_seen or engine.volume_available
        for t in sym_result.trades:
            t.trend_filter = f"fakey:{trend_filter}"

        result.trades.extend(sym_result.trades)
        result.signals += sym_result.signals
        result.merge_skips(sym_result.skipped)
        result.symbols_run += 1
        result.bars_seen += len(bars)
        first, last = bars[0].ts, bars[-1].ts
        result.first_bar = first if result.first_bar is None else min(result.first_bar, first)
        result.last_bar = last if result.last_bar is None else max(result.last_bar, last)

    result.volume_available = volume_seen
    result.constrained = apply_portfolio_constraints(
        result.trades, int(cfg.get("sizing.max_positions", 5)))
    return result


def run_rsi_ma(interval: str,
               symbols: list[str] | None = None,
               cfg: Config | None = None,
               cache: BarCache | None = None,
               start: date | None = None,
               end: date | None = None,
               direction: str = LONG) -> BacktestResult:
    """RSI pullback inside a daily MA stack, traded on `interval`.

    The daily MAs come from the `1d` cache rather than from a resample of the
    execution bars. That matters more than it looks: a 200 DMA rebuilt from 15m
    closes would only reach back as far as the intraday cache does — about 60
    days — so it would not be a 200-day average at all, and every regime
    verdict would be computed from a fraction of the history the name implies.
    """
    from ..engine.rsi_ma import DailyMaStack, RsiMaEngine, RsiMaParams

    cfg = cfg or load_config()
    cache = cache or BarCache(cfg.get("paths.cache", "data/bars"))
    symbols = symbols if symbols is not None else cfg.symbols()

    costs = CostModel.from_config(cfg)
    runner = BacktestRunner(RunnerParams.from_config(cfg), costs,
                            EngineParams.from_config(cfg))
    params = RsiMaParams.from_config(cfg)
    side = build_direction(direction)
    periods = tuple(cfg.get("strategy.ma_stack.periods", (50, 100, 200)))

    warmup = int(cfg.get("backtest.warmup_bars", 60))
    result = BacktestResult(interval=interval, trend_filter="rsi_ma",
                            cost_profile=costs.name, direction=side.name)

    for symbol in symbols:
        bars = _load_symbol_bars(cache, symbol, interval, start, end)
        if len(bars) < warmup:
            result.symbols_skipped += 1
            continue

        # Daily bars are loaded WITHOUT the start/end window. The window
        # selects which sessions are traded, not how much history the 200 DMA
        # may average over — clipping here would leave the first 200 sessions
        # of any windowed run with no regime at all.
        daily = _load_symbol_bars(cache, symbol, "1d", end=end)
        if len(daily) <= max(periods):
            result.symbols_skipped += 1
            continue

        ma_stack = DailyMaStack.build(daily, periods)
        if len(ma_stack) == 0:
            result.symbols_skipped += 1
            continue

        engine = RsiMaEngine(symbol, ma_stack, params, side)
        sym_result = runner.run(symbol, bars, engine=engine)
        for t in sym_result.trades:
            t.trend_filter = f"rsi_ma:{'/'.join(str(p) for p in periods)}"

        result.trades.extend(sym_result.trades)
        result.signals += sym_result.signals
        result.boxes += engine.pullbacks_found
        result.merge_skips(sym_result.skipped)
        result.symbols_run += 1
        result.bars_seen += len(bars)
        first, last = bars[0].ts, bars[-1].ts
        result.first_bar = first if result.first_bar is None else min(result.first_bar, first)
        result.last_bar = last if result.last_bar is None else max(result.last_bar, last)

    result.constrained = apply_portfolio_constraints(
        result.trades, int(cfg.get("sizing.max_positions", 5)))
    return result


def run_bracket(interval: str,
                symbols: list[str] | None = None,
                cfg: Config | None = None,
                cache: BarCache | None = None,
                start: date | None = None,
                end: date | None = None,
                direction: str = LONG) -> BacktestResult:
    """One leg of the midpoint bracket. Run both and pair them to get the trade.

    Each leg is a complete, independent trade once filled, so backtesting them
    separately and summing is exact rather than an approximation — which is
    just as well, because `BacktestRunner` holds one position per symbol and
    cannot carry a hedged pair in a single pass.
    """
    from ..engine.bracket import BracketEngine, BracketParams

    cfg = cfg or load_config()
    cache = cache or BarCache(cfg.get("paths.cache", "data/bars"))
    symbols = symbols if symbols is not None else cfg.symbols()

    costs = CostModel.from_config(cfg)
    runner = BacktestRunner(RunnerParams.from_config(cfg), costs,
                            EngineParams.from_config(cfg))
    params = BracketParams.from_config(cfg)
    side = build_direction(direction)

    warmup = max(int(cfg.get("backtest.warmup_bars", 60)),
                 params.atr_period + params.volume_lookback + 2)
    result = BacktestResult(interval=interval, trend_filter="bracket",
                            cost_profile=costs.name, direction=side.name)
    big = 0

    for symbol in symbols:
        bars = _load_symbol_bars(cache, symbol, interval, start, end)
        if len(bars) < warmup:
            result.symbols_skipped += 1
            continue

        engine = BracketEngine(symbol, params, side)
        sym_result = runner.run(symbol, bars, engine=engine)
        for t in sym_result.trades:
            t.trend_filter = f"bracket:{params.min_range_atr}atr"

        result.trades.extend(sym_result.trades)
        result.signals += sym_result.signals
        big += engine.big_candles
        result.merge_skips(sym_result.skipped)
        result.symbols_run += 1
        result.bars_seen += len(bars)
        first, last = bars[0].ts, bars[-1].ts
        result.first_bar = first if result.first_bar is None else min(result.first_bar, first)
        result.last_bar = last if result.last_bar is None else max(result.last_bar, last)

    result.boxes = big
    # No portfolio cap: the pair is one trade and capping would drop single
    # legs, leaving unhedged halves the strategy never intended to hold.
    result.constrained = list(result.trades)
    return result


def run_volume_breakout(interval: str,
                        symbols: list[str] | None = None,
                        cfg: Config | None = None,
                        cache: BarCache | None = None,
                        start: date | None = None,
                        end: date | None = None,
                        direction: str = LONG) -> BacktestResult:
    """Green candle on 20-bar maximum volume, stop at its low, target 1:2.

    No trend filter is loaded. The claim under test is that exceptional volume
    is itself the context, so gating it on a separate trend screen would
    measure something else. `--trend-filter` is deliberately absent.
    """
    from ..engine.volume_breakout import VolumeBreakoutEngine, VolumeBreakoutParams

    cfg = cfg or load_config()
    cache = cache or BarCache(cfg.get("paths.cache", "data/bars"))
    symbols = symbols if symbols is not None else cfg.symbols()

    costs = CostModel.from_config(cfg)
    runner = BacktestRunner(RunnerParams.from_config(cfg), costs,
                            EngineParams.from_config(cfg))
    params = VolumeBreakoutParams.from_config(cfg)
    side = build_direction(direction)

    warmup = max(int(cfg.get("backtest.warmup_bars", 60)), params.lookback + 1)
    result = BacktestResult(interval=interval, trend_filter="volume_breakout",
                            cost_profile=costs.name, direction=side.name)
    candidates = 0

    for symbol in symbols:
        bars = _load_symbol_bars(cache, symbol, interval, start, end)
        if len(bars) < warmup:
            result.symbols_skipped += 1
            continue

        engine = VolumeBreakoutEngine(symbol, params, side)
        sym_result = runner.run(symbol, bars, engine=engine)
        for t in sym_result.trades:
            t.trend_filter = (
                f"volbreak:{params.reference}"
                f"{params.lookback_days if params.uses_days else params.lookback}")

        result.trades.extend(sym_result.trades)
        result.signals += sym_result.signals
        candidates += engine.right_colour
        result.merge_skips(sym_result.skipped)
        result.symbols_run += 1
        result.bars_seen += len(bars)
        first, last = bars[0].ts, bars[-1].ts
        result.first_bar = first if result.first_bar is None else min(result.first_bar, first)
        result.last_bar = last if result.last_bar is None else max(result.last_bar, last)

    result.boxes = candidates          # candles of the right colour seen
    result.constrained = apply_portfolio_constraints(
        result.trades, int(cfg.get("sizing.max_positions", 5)))
    return result


def run_expansion(interval: str,
                  symbols: list[str] | None = None,
                  cfg: Config | None = None,
                  cache: BarCache | None = None,
                  start: date | None = None,
                  end: date | None = None,
                  direction: str = LONG) -> BacktestResult:
    """Two expanding marubozu, bought on the second close.

    No trend filter is loaded. The pattern is a momentum-ignition signature
    that is supposed to carry its own context — two marubozu in one direction
    IS the trend statement — so gating it on a separate filter would test a
    different claim. `--trend-filter` is deliberately absent from the command.
    """
    from ..engine.expansion import ExpansionEngine, ExpansionParams

    cfg = cfg or load_config()
    cache = cache or BarCache(cfg.get("paths.cache", "data/bars"))
    symbols = symbols if symbols is not None else cfg.symbols()

    costs = CostModel.from_config(cfg)
    runner = BacktestRunner(RunnerParams.from_config(cfg), costs,
                            EngineParams.from_config(cfg))
    params = ExpansionParams.from_config(cfg)
    side = build_direction(direction)

    # The pattern needs two bars, not a warmup; the only reason to want more
    # is the rolling volume median, which degrades gracefully.
    warmup = min(int(cfg.get("backtest.warmup_bars", 60)), 50)
    result = BacktestResult(interval=interval, trend_filter="expansion",
                            cost_profile=costs.name, direction=side.name)
    pairs = 0

    for symbol in symbols:
        bars = _load_symbol_bars(cache, symbol, interval, start, end)
        if len(bars) < warmup:
            result.symbols_skipped += 1
            continue

        engine = ExpansionEngine(symbol, params, side)
        sym_result = runner.run(symbol, bars, engine=engine)
        for t in sym_result.trades:
            t.trend_filter = f"expansion:{params.min_expansion}x"

        result.trades.extend(sym_result.trades)
        result.signals += sym_result.signals
        pairs += engine.pairs_marubozu
        result.merge_skips(sym_result.skipped)
        result.symbols_run += 1
        result.bars_seen += len(bars)
        first, last = bars[0].ts, bars[-1].ts
        result.first_bar = first if result.first_bar is None else min(result.first_bar, first)
        result.last_bar = last if result.last_bar is None else max(result.last_bar, last)

    # `boxes` carries the "how many candidates existed" count for every setup.
    result.boxes = pairs
    result.constrained = apply_portfolio_constraints(
        result.trades, int(cfg.get("sizing.max_positions", 5)))
    return result


def run_inside_bar(ltf_interval: str, htf_interval: str,
                   symbols: list[str] | None = None,
                   cfg: Config | None = None,
                   cache: BarCache | None = None,
                   start: date | None = None,
                   end: date | None = None,
                   direction: str = "BOTH") -> BacktestResult:
    """Inside-bar breakout: boxes from `htf_interval`, traded on `ltf_interval`.

    Both series come from the same accumulating cache, so the higher timeframe
    is real data rather than a resample of the lower one — which matters,
    because a resampled 60m bar built from 15m closes does not have the same
    high and low as the exchange's own hourly bar.
    """
    from ..engine.inside_bar import InsideBarEngine, InsideBarParams, build_boxes

    cfg = cfg or load_config()
    cache = cache or BarCache(cfg.get("paths.cache", "data/bars"))
    symbols = symbols if symbols is not None else cfg.symbols()

    runner_params = RunnerParams.from_config(cfg)
    costs = CostModel.from_config(cfg)
    runner = BacktestRunner(runner_params, costs, EngineParams.from_config(cfg))

    box_params = InsideBarParams.from_config(cfg)
    want = (direction or "BOTH").upper()
    box_params = replace(
        box_params,
        allow_long=want in ("BOTH", LONG),
        allow_short=want in ("BOTH", SHORT),
    )

    warmup = int(cfg.get("backtest.warmup_bars", 60))
    result = BacktestResult(interval=f"{ltf_interval}<-{htf_interval}",
                            trend_filter="inside_bar",
                            cost_profile=costs.name, direction=want)

    for symbol in symbols:
        ltf = _load_symbol_bars(cache, symbol, ltf_interval, start, end)
        htf = _load_symbol_bars(cache, symbol, htf_interval, start, end)
        if len(ltf) < warmup or len(htf) < 3:
            result.symbols_skipped += 1
            continue

        boxes = build_boxes(
            htf, htf_interval,
            min_range_pct=float(cfg.get("inside_bar.min_range_pct", 0.0)),
            max_range_pct=float(cfg.get("inside_bar.max_range_pct", 100.0)),
            require_same_session=cfg.get("inside_bar.require_same_session"),
        )
        if not boxes:
            result.symbols_skipped += 1
            continue

        engine = InsideBarEngine(symbol, boxes, box_params)
        sym_result = runner.run(symbol, ltf, engine=engine)
        for t in sym_result.trades:
            t.trend_filter = f"inside_bar:{htf_interval}"

        result.trades.extend(sym_result.trades)
        result.signals += sym_result.signals
        result.boxes += engine.boxes_seen
        result.merge_skips(sym_result.skipped)
        result.symbols_run += 1
        result.bars_seen += len(ltf)

        first, last = ltf[0].ts, ltf[-1].ts
        result.first_bar = first if result.first_bar is None else min(result.first_bar, first)
        result.last_bar = last if result.last_bar is None else max(result.last_bar, last)

    result.constrained = apply_portfolio_constraints(
        result.trades, int(cfg.get("sizing.max_positions", 5)))
    return result


def run_backtest(interval: str, trend_filter: str,
                 symbols: list[str] | None = None,
                 cfg: Config | None = None,
                 cache: BarCache | None = None,
                 start: date | None = None,
                 end: date | None = None,
                 direction: str = LONG) -> BacktestResult:
    cfg = cfg or load_config()
    cache = cache or BarCache(cfg.get("paths.cache", "data/bars"))
    symbols = symbols if symbols is not None else cfg.symbols()

    engine_params = EngineParams.from_config(cfg)
    runner_params = RunnerParams.from_config(cfg)
    costs = CostModel.from_config(cfg)
    runner = BacktestRunner(runner_params, costs, engine_params)

    warmup = int(cfg.get("backtest.warmup_bars", 60))
    side = build_direction(direction)
    result = BacktestResult(interval=interval, trend_filter=trend_filter,
                            cost_profile=costs.name, direction=side.name)

    for symbol in symbols:
        bars = _load_symbol_bars(cache, symbol, interval, start, end)
        if len(bars) < warmup:
            result.symbols_skipped += 1
            continue

        trend = trend_for(cfg, trend_filter, cache, symbol)
        if trend is None:
            log.debug("%s: no daily bars for the htf_daily filter; skipping", symbol)
            result.symbols_skipped += 1
            continue

        levels = build_level_book(cfg, cache, symbol)
        engine = LLReclaimEngine(symbol, engine_params, trend, side, levels)
        sym_result = runner.run(symbol, bars, engine=engine)
        for t in sym_result.trades:
            t.trend_filter = trend_filter

        result.trades.extend(sym_result.trades)
        result.signals += sym_result.signals
        result.merge_skips(sym_result.skipped)
        result.symbols_run += 1
        result.bars_seen += len(bars)

        first, last = bars[0].ts, bars[-1].ts
        result.first_bar = first if result.first_bar is None else min(result.first_bar, first)
        result.last_bar = last if result.last_bar is None else max(result.last_bar, last)

    result.constrained = apply_portfolio_constraints(
        result.trades, int(cfg.get("sizing.max_positions", 5)))

    return result
