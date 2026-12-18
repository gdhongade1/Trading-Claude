"""The backtest loop: turn Signals into filled, costed, closed trades.

Rules the runner exists to enforce, each of which is a way backtests lie:

1. **Fills are at the NEXT bar's open**, after the bar the engine knew on. Never
   at the trigger bar's close.
2. **Intrabar ambiguity is admitted, not resolved.** When a bar's range spans
   both the stop and the target, which came first is unknowable from 15m data.
   The default assumes the stop, and the count is reported so you can see how
   much of the result rests on that assumption.
3. **Square-off is mandatory.** Intraday means the position is flat by the
   closing bell, whatever the P&L.
4. **Size is capped by the bar's own volume.** Otherwise the backtest fills
   quantities the real book would never absorb.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import UTC, datetime, time
from enum import Enum

from ..bars import Bar, parse_tod
from ..engine.state_machine import EngineParams, LLReclaimEngine
from ..engine.states import Signal
from ..indicators.trend import ITrendFilter
from ..logging_setup import get_logger
from .costs import BUY, SELL, CostModel

log = get_logger("backtest")


class ExitReason(Enum):
    TARGET = "target"
    STOP = "stop"
    SQUAREOFF = "squareoff"
    AMBIGUOUS = "ambiguous"       # stop and target in one bar; policy applied
    GAP_STOP = "gap_stop"         # opened past the stop: filled at the open
    GAP_TARGET = "gap_target"     # opened past the target: filled at the open
    MAX_HOLD = "max_hold"         # swing mode: time exit


class SkipReason(Enum):
    NO_NEXT_BAR = "no_next_bar"
    AFTER_CUTOFF = "after_cutoff"
    RISK_TOO_WIDE = "risk_too_wide"
    RISK_TOO_TIGHT = "risk_too_tight"
    GAPPED_THROUGH_STOP = "gapped_through_stop"
    SIZE_ZERO = "size_zero"
    ILLIQUID = "illiquid"
    PRICE_TOO_LOW = "price_too_low"
    AMBIGUOUS_SKIPPED = "ambiguous_skipped"
    OUTSIDE_SESSION = "outside_session"


@dataclass(frozen=True)
class TradingWindow:
    """A UTC time-of-day window in which new entries are allowed.

    UTC rather than local time because forex sessions are defined that way,
    and because the two windows that matter most — London 07:00-16:00 and
    New York 12:00-21:00 — do not wrap midnight in UTC but do in IST.
    Wrapping is still supported for windows like Sydney that genuinely span
    the date line.
    """

    start: time
    end: time

    @classmethod
    def parse(cls, text: str) -> TradingWindow:
        try:
            a, b = text.split("-")
        except ValueError as exc:
            raise ValueError(
                f"Bad trading window '{text}'; expected 'HH:MM-HH:MM' UTC"
            ) from exc
        return cls(start=parse_tod(a), end=parse_tod(b))

    def contains(self, t: time) -> bool:
        if self.start <= self.end:
            return self.start <= t < self.end
        return t >= self.start or t < self.end      # wraps midnight

    def __str__(self) -> str:
        return f"{self.start:%H:%M}-{self.end:%H:%M}Z"


# Standard forex sessions, UTC. Named so a config can say what it means.
SESSION_PRESETS = {
    "all": (),
    "london": ("07:00-16:00",),
    "newyork": ("12:00-21:00",),
    "london_ny": ("07:00-21:00",),
    "overlap": ("12:00-16:00",),          # London/NY overlap: deepest book
    "asian": ("00:00-09:00",),
}


@dataclass(frozen=True)
class EntryRequest:
    """Everything `_open` needs to size and price a fill.

    Introduced so the paper trader can request an entry without fabricating
    a Signal. Both books therefore pass through the same gates — cutoff,
    session window, min price, gap-through-stop, risk bounds, sizing — and
    a rule added to one cannot miss the other.
    """

    symbol: str
    side: str
    stop_ref: float
    swept: bool = False
    at_level: bool = False
    level_strength: int = 0
    limit_price: float | None = None
    delayed: bool = False


@dataclass
class Trade:
    symbol: str
    entry_ts: datetime
    entry_price: float            # after slippage
    raw_entry: float
    stop: float
    target: float
    shares: int
    exit_ts: datetime | None = None
    exit_price: float = 0.0
    raw_exit: float = 0.0
    exit_reason: ExitReason | None = None
    bars_held: int = 0
    costs_inr: float = 0.0
    gross_inr: float = 0.0
    net_inr: float = 0.0
    side: str = "LONG"            # LONG | SHORT
    swept: bool = False
    at_level: bool = False
    level_strength: int = 0
    delayed: bool = False
    trend_filter: str = ""
    ambiguous_bar: bool = False
    gapped: bool = False          # exited through a gap, filled at the open

    @property
    def is_short(self) -> bool:
        return self.side == "SHORT"

    @property
    def sign(self) -> int:
        """+1 long, -1 short. Turns a price move into a P&L direction."""
        return -1 if self.is_short else 1

    @property
    def risk_per_share(self) -> float:
        """Always positive: the stop sits below a long and above a short."""
        return (self.entry_price - self.stop) * self.sign

    @property
    def realised_target_r(self) -> float:
        """Reward:risk this trade was actually given.

        Constant under `r_multiple`. Under `percent` it varies with how far
        the LL low sat below entry, and its average is the number that decides
        whether a fixed-percent target is survivable: a 1% target over a 2%
        stop is 0.5R, and needs a ~67% win rate before costs.
        """
        r = self.risk_per_share
        reward = (self.target - self.entry_price) * self.sign
        return reward / r if r > 0 else 0.0

    @property
    def risk_inr(self) -> float:
        return self.risk_per_share * self.shares

    @property
    def net_r(self) -> float:
        """P&L in multiples of the risk taken. The only comparable unit."""
        r = self.risk_inr
        return self.net_inr / r if r > 0 else 0.0

    @property
    def is_win(self) -> bool:
        return self.net_inr > 0

    @property
    def entry_hour(self) -> int:
        return self.entry_ts.hour


@dataclass
class SymbolResult:
    symbol: str
    trades: list[Trade] = field(default_factory=list)
    signals: int = 0
    skipped: dict[str, int] = field(default_factory=dict)

    def skip(self, reason: SkipReason) -> None:
        self.skipped[reason.value] = self.skipped.get(reason.value, 0) + 1


@dataclass(frozen=True)
class RunnerParams:
    entry_cutoff: time | None = time(14, 30)
    squareoff: time | None = time(15, 15)
    max_hold_bars: int = 0        # 0 = no time cap (intraday relies on the bell)
    session_windows: tuple[TradingWindow, ...] = ()   # empty = trade all hours
    target_mode: str = "r_multiple"     # r_multiple | percent
    target_r: float = 2.0
    target_pct: float = 1.0             # used when target_mode == "percent"
    stop_buffer_pct: float = 0.10
    max_risk_pct: float = 2.0
    min_risk_pct: float = 0.15
    capital_inr: float = 1_000_000.0
    risk_per_trade_pct: float = 1.0
    max_bar_volume_pct: float = 2.0
    min_price_inr: float = 50.0
    intrabar_ambiguity: str = "stop_first"

    @classmethod
    def from_config(cls, cfg) -> RunnerParams:
        # Setting either to null switches off that gate, which is how swing
        # mode (1H holding overnight) is expressed without a second code path.
        def tod_or_none(key: str, default: str) -> time | None:
            raw = cfg.get(key, default)
            if raw is None or str(raw).lower() in ("none", "null", ""):
                return None
            return parse_tod(str(raw))

        return cls(
            entry_cutoff=tod_or_none("session.entry_cutoff", "14:30"),
            squareoff=tod_or_none("session.squareoff_bar_open", "15:15"),
            max_hold_bars=int(cfg.get("risk.max_hold_bars", 0) or 0),
            session_windows=_windows_from_config(cfg),
            target_mode=str(cfg.get("risk.target_mode", "r_multiple")),
            target_r=float(cfg.get("risk.target_r", 2.0)),
            target_pct=float(cfg.get("risk.target_pct", 1.0)),
            stop_buffer_pct=float(cfg.get("risk.stop_buffer_pct", 0.10)),
            max_risk_pct=float(cfg.get("risk.max_risk_pct", 2.0)),
            min_risk_pct=float(cfg.get("risk.min_risk_pct", 0.15)),
            capital_inr=float(cfg.get("sizing.capital_inr", 1_000_000.0)),
            risk_per_trade_pct=float(cfg.get("sizing.risk_per_trade_pct", 1.0)),
            max_bar_volume_pct=float(cfg.get("sizing.max_bar_volume_pct", 2.0)),
            min_price_inr=float(cfg.get("backtest.min_price_inr", 50.0)),
            intrabar_ambiguity=str(cfg.get("backtest.intrabar_ambiguity", "stop_first")),
        )


def _windows_from_config(cfg) -> tuple[TradingWindow, ...]:
    """Resolve `session.trading_windows`: a preset name or explicit windows."""
    raw = cfg.get("session.trading_windows") or ()
    if isinstance(raw, str):
        raw = SESSION_PRESETS.get(raw.lower(), (raw,))
    return tuple(TradingWindow.parse(w) for w in raw)


def _request(signal: Signal) -> EntryRequest:
    """Signal -> EntryRequest. The one place the two shapes meet."""
    return EntryRequest(
        symbol=signal.symbol,
        side=signal.side,
        stop_ref=signal.stop_ref,
        swept=signal.swept,
        at_level=getattr(signal, "at_level", False),
        level_strength=getattr(signal, "level_strength", 0),
        limit_price=signal.limit_price,
        delayed=signal.delayed_by_confirmation,
    )


class BacktestRunner:
    """Runs one symbol's bar series through the engine and books the trades."""

    def __init__(self, params: RunnerParams, costs: CostModel,
                 engine_params: EngineParams) -> None:
        self.params = params
        self.costs = costs
        self.engine_params = engine_params

    def run(self, symbol: str, bars: list[Bar], trend: ITrendFilter | None = None,
            direction=None, engine=None) -> SymbolResult:
        """Walk one symbol's bars, booking whatever the engine signals.

        `engine` is any object with `on_bar(bar) -> Signal | None`. Passing one
        lets a different setup (the inside-bar breakout) reuse every rule in
        this class — next-bar fills, gap handling, intrabar ambiguity,
        square-off, sizing, costs — rather than reimplementing them and
        quietly disagreeing about one of them.
        """
        result = SymbolResult(symbol=symbol)
        if engine is None:
            engine = LLReclaimEngine(symbol, self.engine_params, trend, direction)

        pending: Signal | None = None
        position: Trade | None = None

        for i, bar in enumerate(bars):
            # 1. An open position is managed before anything else this bar.
            if position is not None:
                closed = self.advance_position(position, bar)
                if closed:
                    result.trades.append(position)
                    position = None

            # 2. A signal from the PREVIOUS bar fills at this bar's open.
            if position is None and pending is not None:
                position = self.open_position(_request(pending), bar, result)
                pending = None

            # 3. Only now does the engine see this bar.
            signal = engine.on_bar(bar)
            if signal is not None:
                result.signals += 1
                if position is not None:
                    pass           # already in a trade on this symbol
                elif signal.is_limit:
                    # A resting limit executed as price traded through it,
                    # on THIS bar. Waiting for the next open would model a
                    # market order instead, which is a different strategy.
                    position = self.open_position(_request(signal), bar,
                                                  result, limit=True)
                    if position is not None and self.advance_position(position, bar):
                        # The same bar that filled us also resolved us: it
                        # carried on to the stop, or reversed to the target.
                        result.trades.append(position)
                        position = None
                elif i + 1 >= len(bars):
                    result.skip(SkipReason.NO_NEXT_BAR)
                else:
                    pending = signal

        # A position still open at the end of the series is force-closed.
        if position is not None:
            self._close(position, bars[-1], bars[-1].close, ExitReason.SQUAREOFF)
            result.trades.append(position)

        return result

    # ------------------------------------------------------------------ fills

    def open_position(self, req: EntryRequest, bar: Bar, result,
                      limit: bool = False) -> Trade | None:
        """Apply the entry gates and size a fill. Public: paper uses it too."""
        p = self.params

        if p.entry_cutoff is not None and bar.tod > p.entry_cutoff:
            result.skip(SkipReason.AFTER_CUTOFF)
            return None
        if p.session_windows:
            utc_tod = bar.ts.astimezone(UTC).time()
            if not any(w.contains(utc_tod) for w in p.session_windows):
                result.skip(SkipReason.OUTSIDE_SESSION)
                return None
        if bar.open < p.min_price_inr:
            result.skip(SkipReason.PRICE_TOO_LOW)
            return None

        short = req.side == "SHORT"
        sign = -1 if short else 1

        if limit:
            # A resting limit fills at its own price, or better if the market
            # opened through it. A buy limit at 100 on a bar that opens at 98
            # fills at 98 — price improvement, and ignoring it would
            # understate the strategy.
            raw_entry = (max(req.limit_price, bar.open) if short
                         else min(req.limit_price, bar.open))
        else:
            raw_entry = bar.open
        # A short is opened by SELLING, so slippage works the other way.
        entry = self.costs.fill_price(raw_entry, SELL if short else BUY)
        # The stop sits beyond the protective level: below a long, above a short.
        stop = req.stop_ref * (1.0 - sign * p.stop_buffer_pct / 100.0)

        # The bar may open at or past the protective level outright.
        if (entry - stop) * sign <= 0:
            result.skip(SkipReason.GAPPED_THROUGH_STOP)
            return None

        risk_pct = (entry - stop) * sign / entry * 100.0
        if risk_pct > p.max_risk_pct:
            result.skip(SkipReason.RISK_TOO_WIDE)
            return None
        if risk_pct < p.min_risk_pct:
            result.skip(SkipReason.RISK_TOO_TIGHT)
            return None

        shares = self._size(entry, stop, bar, sign)
        if shares <= 0:
            result.skip(SkipReason.SIZE_ZERO)
            return None

        return Trade(
            symbol=req.symbol,
            entry_ts=bar.ts,
            entry_price=entry,
            raw_entry=raw_entry,
            stop=stop,
            target=self._target(entry, stop, sign),
            shares=shares,
            side="SHORT" if short else "LONG",
            swept=req.swept,
            at_level=req.at_level,
            level_strength=req.level_strength,
            delayed=req.delayed,
        )

    def _size(self, entry: float, stop: float, bar: Bar, sign: int = 1) -> int:
        p = self.params
        risk_amount = p.capital_inr * p.risk_per_trade_pct / 100.0
        per_share = (entry - stop) * sign
        if per_share <= 0:
            return 0

        shares = math.floor(risk_amount / per_share)
        # Never more than the capital can buy.
        shares = min(shares, math.floor(p.capital_inr / entry))
        # Never more of the bar than the real book would have absorbed.
        if bar.volume > 0:
            shares = min(shares, math.floor(bar.volume * p.max_bar_volume_pct / 100.0))
        return max(0, int(shares))

    def _target(self, entry: float, stop: float, sign: int = 1) -> float:
        """Where to take profit.

        `r_multiple` scales the target to the risk, so every trade has the
        same reward:risk whatever the stop distance. `percent` fixes the
        target in price terms instead, which decouples it from the stop: a
        trade whose stop is 2% away and whose target is 1% needs a ~66% win
        rate just to break even. That trade-off is the point of testing it,
        and `realised_target_r` on each trade records what was actually taken.
        """
        p = self.params
        if p.target_mode == "percent":
            return entry * (1.0 + sign * p.target_pct / 100.0)
        if p.target_mode == "r_multiple":
            return entry + (entry - stop) * p.target_r
        # Silently falling back would let a typo in settings.yaml produce a
        # plausible-looking report for a strategy nobody chose to test.
        raise ValueError(
            f"Unknown risk.target_mode '{p.target_mode}'. "
            f"Expected 'r_multiple' or 'percent'."
        )

    # ------------------------------------------------------------- management

    def advance_position(self, trade: Trade, bar: Bar) -> bool:
        """Advance one open trade by one bar. True when it closed.

        Public because the paper trader drives it too. Both books therefore
        resolve stops, targets, gaps, intrabar ambiguity, square-off and the
        time cap through this one function — if paper and backtest used
        separate copies they would drift, and the forward test would stop
        being a test of the backtested strategy.
        """
        trade.bars_held += 1

        # A bar that OPENS beyond a level gapped through it, and the fill is
        # the open, not the level. Intraday this is rare; holding overnight it
        # is the single largest difference between a real result and a
        # flattering one, because a stop cannot protect you across a gap.
        #
        # Every comparison below flips for a short: its stop is ABOVE and its
        # target BELOW, so `sign` carries the direction rather than a branch.
        sign = trade.sign
        if (bar.open - trade.stop) * sign <= 0:
            trade.gapped = True
            self._close(trade, bar, bar.open, ExitReason.GAP_STOP)
            return True
        if (bar.open - trade.target) * sign >= 0:
            trade.gapped = True
            self._close(trade, bar, bar.open, ExitReason.GAP_TARGET)
            return True

        # A long is stopped by the bar's LOW and targeted by its HIGH;
        # a short by the opposite extremes.
        hit_stop = (bar.high >= trade.stop) if trade.is_short else (bar.low <= trade.stop)
        hit_target = (bar.low <= trade.target) if trade.is_short else (bar.high >= trade.target)

        if hit_stop and hit_target:
            trade.ambiguous_bar = True
            policy = self.params.intrabar_ambiguity
            if policy == "target_first":
                self._close(trade, bar, trade.target, ExitReason.TARGET)
            elif policy == "skip":
                # Resolve at the close rather than guessing a touch order.
                self._close(trade, bar, bar.close, ExitReason.AMBIGUOUS)
            else:
                self._close(trade, bar, trade.stop, ExitReason.STOP)
            return True

        if hit_stop:
            self._close(trade, bar, trade.stop, ExitReason.STOP)
            return True
        if hit_target:
            self._close(trade, bar, trade.target, ExitReason.TARGET)
            return True

        if self.params.squareoff is not None and bar.tod >= self.params.squareoff:
            self._close(trade, bar, bar.close, ExitReason.SQUAREOFF)
            return True

        # Swing mode has no bell to force the exit, so a time cap stops a
        # position riding indefinitely and quietly becoming an investment.
        if self.params.max_hold_bars and trade.bars_held >= self.params.max_hold_bars:
            self._close(trade, bar, bar.close, ExitReason.MAX_HOLD)
            return True

        return False

    def _close(self, trade: Trade, bar: Bar, raw_exit: float,
               reason: ExitReason) -> None:
        # A short is closed by BUYING, which reverses both the slippage
        # direction and which leg each statutory charge lands on. Intraday STT
        # falls on the SELL leg, so for a short that is the ENTRY, not the exit.
        exit_price = self.costs.fill_price(raw_exit, BUY if trade.is_short else SELL)
        entry_side = SELL if trade.is_short else BUY
        exit_side = BUY if trade.is_short else SELL
        costs = (self.costs.leg_cost(trade.entry_price * trade.shares, entry_side)
                 + self.costs.leg_cost(exit_price * trade.shares, exit_side))

        trade.exit_ts = bar.ts
        trade.raw_exit = raw_exit
        trade.exit_price = exit_price
        trade.exit_reason = reason
        trade.costs_inr = costs
        trade.gross_inr = (exit_price - trade.entry_price) * trade.shares * trade.sign
        trade.net_inr = trade.gross_inr - costs


def apply_portfolio_constraints(trades: list[Trade],
                                max_positions: int,
                                prefer_levels: bool = False) -> list[Trade]:
    """Keep only the trades a trader holding `max_positions` could have taken.

    The per-symbol pass deliberately runs unconstrained, so the raw edge is
    visible. This second pass walks every trade in entry order and drops those
    that would have arrived with all slots full — which is what actually
    happens on a morning when forty names signal at once.
    """
    if max_positions <= 0:
        return list(trades)

    # Chronological, but ties are broken deliberately. On a daily chart many
    # setups trigger on the same date and the slots are genuinely contested,
    # so which one is taken is a real decision rather than an artefact of
    # list order. `prefer_levels` takes the setups sitting on the
    # best-established support first.
    def order(t: Trade):
        return (t.entry_ts, -t.level_strength) if prefer_levels else (t.entry_ts, 0)

    accepted: list[Trade] = []
    open_until: list[datetime] = []

    for trade in sorted(trades, key=order):
        open_until = [ts for ts in open_until if ts > trade.entry_ts]
        if len(open_until) >= max_positions:
            continue
        accepted.append(trade)
        if trade.exit_ts is not None:
            open_until.append(trade.exit_ts)

    return accepted
