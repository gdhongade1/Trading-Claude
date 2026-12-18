"""The paper book: positions that survive between runs.

A backtest replays history in one pass with every bar already on disk. A
paper book has to work the other way — it wakes up, finds out what happened
since last time, and carries state forward. That difference is where the
operational bugs live, which is the whole reason to run one.

Stored as JSON rather than parquet: a few hundred rows that a human will
want to open, read and occasionally correct by hand.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from ..backtest.runner import ExitReason, Trade
from ..bars import IST
from ..logging_setup import get_logger
from ..paths import ensure_dir

log = get_logger("paper")

PENDING = "PENDING"     # signalled; waiting for the next bar's open to fill
OPEN = "OPEN"
CLOSED = "CLOSED"


@dataclass
class PaperPosition:
    """One paper trade, from signal to close."""

    symbol: str
    side: str
    signal_ts: str                 # ISO; the bar the engine knew on
    status: str = PENDING

    entry_ts: str | None = None
    entry_price: float = 0.0
    raw_entry: float = 0.0
    stop: float = 0.0
    target: float = 0.0
    shares: int = 0

    exit_ts: str | None = None
    exit_price: float = 0.0
    raw_exit: float = 0.0
    exit_reason: str | None = None
    bars_held: int = 0

    costs_inr: float = 0.0
    gross_inr: float = 0.0
    net_inr: float = 0.0
    net_r: float = 0.0

    swept: bool = False
    level_strength: int = 0
    trend_filter: str = ""
    # The protective level recorded AT SIGNAL TIME. The stop must come
    # from the setup that fired, not be recomputed off the entry bar.
    stop_ref_price: float = 0.0
    # The last bar already applied, so a re-run cannot double-count a day.
    last_bar_ts: str | None = None

    @property
    def key(self) -> str:
        """Identity of the SIGNAL, so one signal cannot be entered twice."""
        return f"{self.symbol}:{self.signal_ts}"

    @property
    def is_live(self) -> bool:
        return self.status in (PENDING, OPEN)

    def to_trade(self) -> Trade:
        """Rebuild a Trade so the shared exit logic can advance it."""
        t = Trade(
            symbol=self.symbol,
            entry_ts=datetime.fromisoformat(self.entry_ts),
            entry_price=self.entry_price,
            raw_entry=self.raw_entry,
            stop=self.stop,
            target=self.target,
            shares=self.shares,
            side=self.side,
            swept=self.swept,
            level_strength=self.level_strength,
        )
        t.bars_held = self.bars_held
        return t

    def absorb(self, trade: Trade) -> None:
        """Copy a Trade's state back after the runner has advanced it."""
        self.bars_held = trade.bars_held
        if trade.exit_reason is not None:
            self.status = CLOSED
            self.exit_ts = trade.exit_ts.isoformat() if trade.exit_ts else None
            self.exit_price = trade.exit_price
            self.raw_exit = trade.raw_exit
            self.exit_reason = trade.exit_reason.value
            self.costs_inr = trade.costs_inr
            self.gross_inr = trade.gross_inr
            self.net_inr = trade.net_inr
            self.net_r = trade.net_r

    def unrealised_r(self, last_close: float) -> float:
        risk = abs(self.entry_price - self.stop) * self.shares
        if risk <= 0:
            return 0.0
        sign = -1 if self.side == "SHORT" else 1
        return (last_close - self.entry_price) * self.shares * sign / risk


@dataclass
class PaperBook:
    path: Path
    positions: list[PaperPosition] = field(default_factory=list)

    @classmethod
    def load(cls, path: str | Path = "data/paper_book.json") -> PaperBook:
        p = ensure_dir(Path(path).parent) / Path(path).name
        if not p.exists():
            return cls(path=p)
        try:
            raw = json.loads(p.read_text())
        except (json.JSONDecodeError, OSError) as exc:
            # Refuse rather than silently starting a fresh book: losing the
            # record is how a forward test quietly becomes meaningless.
            raise RuntimeError(f"paper book at {p} is unreadable: {exc}") from exc
        return cls(path=p,
                   positions=[PaperPosition(**row) for row in raw.get("positions", [])])

    def save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(
            {"positions": [asdict(p) for p in self.positions]},
            indent=2, sort_keys=True))
        tmp.replace(self.path)

    # ------------------------------------------------------------- queries

    @property
    def keys(self) -> set[str]:
        return {p.key for p in self.positions}

    def live(self) -> list[PaperPosition]:
        return [p for p in self.positions if p.is_live]

    def open_positions(self) -> list[PaperPosition]:
        return [p for p in self.positions if p.status == OPEN]

    def pending(self) -> list[PaperPosition]:
        return [p for p in self.positions if p.status == PENDING]

    def closed(self) -> list[PaperPosition]:
        return [p for p in self.positions if p.status == CLOSED]

    def closed_trades(self) -> list[Trade]:
        """Closed positions as Trades, so the usual metrics apply unchanged."""
        out = []
        for p in self.closed():
            t = p.to_trade()
            t.exit_ts = datetime.fromisoformat(p.exit_ts) if p.exit_ts else None
            t.exit_price = p.exit_price
            t.raw_exit = p.raw_exit
            t.exit_reason = ExitReason(p.exit_reason) if p.exit_reason else None
            t.costs_inr = p.costs_inr
            t.gross_inr = p.gross_inr
            t.net_inr = p.net_inr
            out.append(t)
        return out
