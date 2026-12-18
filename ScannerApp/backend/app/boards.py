"""What a board is: a market, an interval, and a universe to read it over.

### Why `timeframe` stopped being enough

Until forex arrived, every board read a different interval, so one string could
serve as both the board's identity and the bars it reads. `"60m"` meant "the
hourly board" and "sixty-minute bars" interchangeably.

The forex board reads 60m too. The two are not the same board — different
instruments, a different session model, different averages — so the single
string had to split. A `Board` holds the three facts that used to be inferred:

    id        what the store, the API and the UI key on
    market    whose session decides when a bar has closed
    interval  which bars to read
    universe  which symbols to read them for

### The NSE ids are unchanged, deliberately

`"60m"`, `"1d"` and `"1wk"` stay as board ids even though they now also name
intervals, because they are already written into `scan_run.timeframe` rows, the
`?timeframe=` query parameter and the frontend's tab list. Renaming them to
`"hourly"`/`"daily"`/`"weekly"` would be tidier and would cost a store
migration, an API change and a frontend change to buy nothing. The forex board
takes a name rather than an interval precisely so the collision cannot recur.

### The interval is configurable for forex only

Production is 60m. The board is being exercised at 5m first, because forex
trades 24x5 and the NSE boards cannot prove the scheduler fires on its own until
the market reopens. Everything else about the board is identical at either
interval, which is the point — the test is of the schedule, not of a different
code path.
"""

from __future__ import annotations

from dataclasses import dataclass

from . import bootstrap  # noqa: F401  - puts the sibling projects on sys.path

from llreclaim.bars import FOREX, NSE, Market        # noqa: E402

HOURLY, DAILY, WEEKLY, MONTHLY = "60m", "1d", "1wk", "1mo"
FOREX_BOARD = "forex"


@dataclass(frozen=True, slots=True)
class Board:
    id: str
    market: Market
    interval: str
    universe: str

    @property
    def is_forex(self) -> bool:
        return self.id == FOREX_BOARD


# `universe` names a list in CPR's config/universe.yaml for the NSE boards, and
# the `forex.symbols` setting for the forex one — resolved by `config.py`, which
# is the only module that should know where a universe comes from.
_NSE_BOARDS = {
    HOURLY: Board(HOURLY, NSE, HOURLY, "fno"),
    DAILY: Board(DAILY, NSE, DAILY, "fno"),
    WEEKLY: Board(WEEKLY, NSE, WEEKLY, "fno"),
}


def all_boards(forex_interval: str = HOURLY,
               forex_enabled: bool = True) -> dict[str, Board]:
    """Every board, with the forex interval resolved from settings."""
    out = dict(_NSE_BOARDS)
    if forex_enabled:
        out[FOREX_BOARD] = Board(FOREX_BOARD, FOREX, forex_interval, "forex")
    return out


def get(board_id: str, forex_interval: str = HOURLY) -> Board:
    """One board by id, or a readable error naming what does exist."""
    boards = all_boards(forex_interval)
    try:
        return boards[board_id]
    except KeyError:
        raise KeyError(
            f"no board {board_id!r}; have {sorted(boards)}") from None
