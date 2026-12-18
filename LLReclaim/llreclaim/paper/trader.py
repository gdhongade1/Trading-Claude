"""Drive the paper book forward against whatever bars have appeared.

Each run does three things, in this order, and the order matters:

  1. **Advance open positions** over every bar newer than the one already
     applied. Stops and targets are checked before anything new is opened,
     so a slot freed today can be reused today.
  2. **Fill pending entries** at the next bar's open — the same next-bar
     rule the backtest uses, and the reason a signal sits PENDING overnight.
  3. **Queue new signals** from the latest completed session.

Step 1 replays *every* missed bar, not just the newest. Miss a week and the
book catches up correctly, resolving each position on the day it would
really have closed rather than marking it all to the latest price. A paper
book that silently requires you to run it daily is a paper book that
quietly lies the first time you go on holiday.

Exits run through `BacktestRunner.advance_position`, the same function the
backtest uses. Nothing about stop, target, gap or square-off handling is
reimplemented here.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from ..backtest.costs import CostModel
from ..backtest.orchestrator import build_level_book, trend_for
from ..backtest.runner import (
    BacktestRunner,
    EntryRequest,
    RunnerParams,
    SkipReason,
)
from ..bars import Bar, to_bars
from ..config import Config, load_config
from ..engine.direction import LONG, build_direction
from ..engine.state_machine import EngineParams, LLReclaimEngine
from ..logging_setup import get_logger
from ..sources.cache import BarCache
from .book import OPEN, PENDING, PaperBook, PaperPosition

log = get_logger("paper")


@dataclass
class RunReport:
    advanced: int = 0
    filled: int = 0
    closed: int = 0
    queued: int = 0
    skipped: dict[str, int] = field(default_factory=dict)
    rejected_full: int = 0
    symbols: int = 0
    as_of: datetime | None = None

    def skip(self, reason: SkipReason) -> None:
        self.skipped[reason.value] = self.skipped.get(reason.value, 0) + 1


class PaperTrader:
    def __init__(self, cfg: Config | None = None, cache: BarCache | None = None,
                 book: PaperBook | None = None, direction: str = LONG) -> None:
        self.cfg = cfg or load_config()
        self.cache = cache or BarCache(self.cfg.get("paths.cache", "data/bars"))
        self.book = book or PaperBook.load(
            self.cfg.get("paper.book", "data/paper_book.json"))
        self.direction = build_direction(direction)
        self.params = RunnerParams.from_config(self.cfg)
        self.runner = BacktestRunner(self.params, CostModel.from_config(self.cfg),
                                     EngineParams.from_config(self.cfg))
        self.max_positions = int(self.cfg.get("sizing.max_positions", 5))

    # ------------------------------------------------------------------ api

    def run(self, symbols: list[str], interval: str = "1d",
            trend_filter: str = "weekly_daily") -> RunReport:
        report = RunReport()
        bars_by_symbol: dict[str, list[Bar]] = {}

        for symbol in self._symbols_of_interest(symbols):
            bars = self._bars(symbol, interval)
            if bars:
                bars_by_symbol[symbol] = bars

        report.symbols = len(bars_by_symbol)
        self._advance_open(bars_by_symbol, report)
        self._fill_pending(bars_by_symbol, report)
        # Again, deliberately. A position filled during catch-up has only had
        # its ENTRY bar applied; the days between that fill and now still have
        # to be walked, or a week away leaves the trade frozen on day one.
        # last_bar_ts makes the second pass a no-op for anything already current.
        self._advance_open(bars_by_symbol, report)
        self._queue_new(symbols, interval, trend_filter, bars_by_symbol, report)

        latest = [b[-1].ts for b in bars_by_symbol.values() if b]
        report.as_of = max(latest) if latest else None
        self.book.save()
        return report

    # -------------------------------------------------------------- stages

    def _symbols_of_interest(self, symbols: list[str]) -> list[str]:
        """Everything to scan, plus anything already live in the book.

        A position must keep being managed even if its symbol drops out of
        the index, or it would hang open forever.
        """
        return sorted(set(symbols) | {p.symbol for p in self.book.live()})

    def _bars(self, symbol: str, interval: str) -> list[Bar]:
        df = self.cache.read(symbol, interval)
        return to_bars(df) if len(df) else []

    def _advance_open(self, bars_by_symbol, report: RunReport) -> None:
        for pos in self.book.open_positions():
            bars = bars_by_symbol.get(pos.symbol, [])
            last_applied = (datetime.fromisoformat(pos.last_bar_ts)
                            if pos.last_bar_ts else None)
            fresh = [b for b in bars
                     if last_applied is None or b.ts > last_applied]
            if not fresh:
                continue

            trade = pos.to_trade()
            for bar in fresh:
                report.advanced += 1
                pos.last_bar_ts = bar.ts.isoformat()
                if self.runner.advance_position(trade, bar):
                    pos.absorb(trade)
                    report.closed += 1
                    break
            else:
                pos.absorb(trade)          # still open; just carry bars_held

    def _fill_pending(self, bars_by_symbol, report: RunReport) -> None:
        slots = self.max_positions - len(self.book.open_positions())

        for pos in self.book.pending():
            bars = bars_by_symbol.get(pos.symbol, [])
            signal_ts = datetime.fromisoformat(pos.signal_ts)
            following = [b for b in bars if b.ts > signal_ts]
            if not following:
                continue                   # the next bar has not printed yet

            if slots <= 0:
                report.rejected_full += 1
                continue

            entry_bar = following[0]
            trade = self._size_entry(pos, entry_bar, report)
            if trade is None:
                pos.status = "CLOSED"
                pos.exit_reason = "not_taken"
                continue

            pos.status = OPEN
            pos.entry_ts = trade.entry_ts.isoformat()
            pos.entry_price = trade.entry_price
            pos.raw_entry = trade.raw_entry
            pos.stop = trade.stop
            pos.target = trade.target
            pos.shares = trade.shares
            pos.last_bar_ts = entry_bar.ts.isoformat()
            report.filled += 1
            slots -= 1

            # The bar that filled us can also resolve us.
            if self.runner.advance_position(trade, entry_bar):
                pos.absorb(trade)
                report.closed += 1
                slots += 1
            else:
                pos.absorb(trade)

    def _size_entry(self, pos: PaperPosition, bar: Bar, report: RunReport):
        """Apply the same entry gates the backtest applies."""
        req = EntryRequest(
            symbol=pos.symbol,
            side=pos.side,
            stop_ref=pos.stop_ref_price,
            swept=pos.swept,
            at_level=pos.level_strength > 0,
            level_strength=pos.level_strength,
        )
        collector = _Collector()
        trade = self.runner.open_position(req, bar, collector)
        for reason, n in collector.skipped.items():
            report.skipped[reason] = report.skipped.get(reason, 0) + n
        return trade

    def _queue_new(self, symbols, interval, trend_filter,
                   bars_by_symbol, report: RunReport) -> None:
        known = self.book.keys
        for symbol in symbols:
            bars = bars_by_symbol.get(symbol, [])
            if len(bars) < int(self.cfg.get("backtest.warmup_bars", 60)):
                continue
            trend = trend_for(self.cfg, trend_filter, self.cache, symbol)
            if trend is None:
                continue

            engine = LLReclaimEngine(
                symbol, EngineParams.from_config(self.cfg), trend, self.direction,
                levels=build_level_book(self.cfg, self.cache, symbol))

            last_signal = None
            for bar in bars:
                sig = engine.on_bar(bar)
                if sig is not None:
                    last_signal = sig

            # Only the most recent session's signal is actionable; older ones
            # were either taken on a previous run or have gone stale.
            if last_signal is None or last_signal.signal_bar.ts != bars[-1].ts:
                continue

            pos = PaperPosition(
                symbol=symbol,
                side=last_signal.side,
                signal_ts=last_signal.signal_bar.ts.isoformat(),
                swept=last_signal.swept,
                level_strength=last_signal.setup.level_strength,
                trend_filter=trend_filter,
                stop_ref_price=last_signal.stop_ref,
            )
            if pos.key in known:
                continue
            self.book.positions.append(pos)
            report.queued += 1


class _Collector:
    """Minimal stand-in for SymbolResult, to capture entry-gate rejections."""

    def __init__(self) -> None:
        self.skipped: dict[str, int] = {}

    def skip(self, reason) -> None:
        self.skipped[reason.value] = self.skipped.get(reason.value, 0) + 1
