"""Run the engine over the most recent cached bars and list live setups.

The point is not to generate orders. It is to let you put the engine's reading
of a chart next to your own: open the same symbol and timeframe on TradingView
and check that the LL candle it marked is the one you would have marked. If the
code and your eye disagree, the specification is wrong, not the data — and no
backtest number is worth anything until they agree.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, time

from .bars import to_bars
from .config import Config, load_config
from .engine.state_machine import EngineParams, LLReclaimEngine
from .engine.states import SetupState
from .indicators.trend import build_trend_filter
from .logging_setup import get_logger
from .sources.cache import BarCache
from .backtest.orchestrator import build_level_book, trend_for

log = get_logger("scan")


@dataclass
class LiveSetup:
    symbol: str
    state: SetupState
    ll_ts: datetime
    trigger_level: float      # LL candle high (long) / HH candle low (short)
    invalidation_level: float # where the setup dies, and where the stop goes
    last_close: float
    bars_in_state: int
    swept: bool
    distance_pct: float       # how far the last close sits from the trigger level
    side: str = "LONG"
    level_strength: int = 0   # S/R touches at the defended level, 0 if unknown

    def as_row(self) -> dict:
        return {
            "symbol": self.symbol,
            "state": self.state.value,
            "ll_time": self.ll_ts.strftime("%Y-%m-%d %H:%M"),
            "side": self.side,
            "trigger": round(self.trigger_level, 2),
            "invalidate": round(self.invalidation_level, 2),
            "last": round(self.last_close, 2),
            "to_trigger_%": round(self.distance_pct, 2),
            "swept": self.swept,
            "bars": self.bars_in_state,
        }


@dataclass
class ScanResult:
    interval: str
    trend_filter: str
    last_bar: datetime | None = None
    live: list[LiveSetup] = field(default_factory=list)
    fired: list[dict] = field(default_factory=list)
    session_activity: list[dict] = field(default_factory=list)
    symbols_scanned: int = 0

    @property
    def after_the_bell(self) -> bool:
        """True when the cache ends at or past the session's final bar.

        Worth stating plainly, because at that point "no live setups" is the
        CORRECT answer, not a failure: the engine clears every setup at the
        close by design. The scan is meant to run intraday.
        """
        return self.last_bar is not None and self.last_bar.time() >= time(15, 15)


def scan(interval: str, trend_filter: str | None = None,
         symbols: list[str] | None = None,
         cfg: Config | None = None,
         cache: BarCache | None = None) -> ScanResult:
    """Live setups, plus what the final cached session actually did."""
    cfg = cfg or load_config()
    cache = cache or BarCache(cfg.get("paths.cache", "data/bars"))
    symbols = symbols if symbols is not None else cfg.symbols()
    kind = trend_filter or cfg.get("strategy.trend_filter", "htf_daily")

    params = EngineParams.from_config(cfg)
    warmup = int(cfg.get("backtest.warmup_bars", 60))
    out = ScanResult(interval=interval, trend_filter=kind)

    for symbol in symbols:
        df = cache.read(symbol, interval)
        if len(df) < warmup:
            continue
        bars = to_bars(df)
        if not bars:
            continue

        trend = trend_for(cfg, kind, cache, symbol)
        if trend is None:
            continue

        out.symbols_scanned += 1
        last = bars[-1]
        final_session = last.session
        out.last_bar = last.ts if out.last_bar is None else max(out.last_bar, last.ts)

        engine = LLReclaimEngine(symbol, params, trend,
                                 levels=build_level_book(cfg, cache, symbol))
        signals = []
        for bar in bars:
            signal = engine.on_bar(bar)
            if signal is not None:
                signals.append(signal)

        _collect_session_activity(out, symbol, engine, signals, final_session)
        _collect_live(out, symbol, engine, last)

    # Closest to triggering first — those are the ones worth eyeballing.
    order = {SetupState.RETESTED: 0, SetupState.BREACHED: 1, SetupState.PIVOT_MARKED: 2}
    out.live.sort(key=lambda s: (order.get(s.state, 9), abs(s.distance_pct)))
    out.session_activity.sort(key=lambda r: r["time"])
    return out


def _collect_session_activity(out: ScanResult, symbol: str, engine, signals,
                              final_session) -> None:
    """What happened to this symbol during the last cached session."""
    for sig in signals:
        if sig.signal_bar.session != final_session:
            continue
        out.session_activity.append({
            "symbol": symbol,
            "time": sig.signal_bar.ts,
            "outcome": "TRIGGERED",
            "level": round(sig.setup.trigger_level, 2),
            "stop": round(sig.stop_ref, 2),
            "swept": sig.swept,
        })
        out.fired.append({
            "symbol": symbol,
            "triggered": sig.trigger_bar.ts.strftime("%Y-%m-%d %H:%M"),
            "trigger": round(sig.setup.trigger_level, 2),
            "stop": round(sig.stop_ref, 2),
            "swept": sig.swept,
            "level_strength": sig.setup.level_strength,
        })

    for closed in engine.closed:
        # Only setups that got far enough to be worth looking at on a chart.
        if closed.bar.session != final_session:
            continue
        if closed.setup.state in (SetupState.SEARCHING, SetupState.PIVOT_MARKED):
            continue
        out.session_activity.append({
            "symbol": symbol,
            "time": closed.bar.ts,
            "outcome": f"{closed.setup.state.value} -> {closed.reason.value}",
            "level": round(closed.setup.trigger_level, 2),
            "stop": round(closed.setup.risk_level, 2),
            "swept": closed.setup.swept,
        })


def _collect_live(out: ScanResult, symbol: str, engine, last) -> None:
    setup = engine.setup
    if setup is None or setup.state is SetupState.SEARCHING:
        return
    out.live.append(LiveSetup(
        symbol=symbol,
        state=setup.state,
        ll_ts=setup.pivot_bar.ts,
        trigger_level=setup.trigger_level,
        invalidation_level=setup.invalidation_level,
        side=setup.side,
        last_close=last.close,
        bars_in_state=setup.bars_in_state,
        swept=setup.swept,
        level_strength=setup.level_strength,
        distance_pct=(setup.trigger_level - last.close) / last.close * 100.0,
    ))
