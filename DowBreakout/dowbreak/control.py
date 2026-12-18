"""The random-entry control: what the screen was worth without the trigger.

Knowing the setup made money is not the same as knowing the TRIGGER made
money. The universe is F&O, the period is three years of a rising market, and
a long book in a rising market profits whether or not its entry rule means
anything. Six of the seven setups recorded in `LLReclaim/RESEARCH.md` were
killed by a control group; this one gets the same test.

### What is held constant, and what is removed

Removed: **only** the breakout. Entries are drawn at random from the hourly
bars of sessions where a Dow level WAS armed and the CPR gates WOULD have
passed — the same names, the same sessions, the same stop reference (the same
armed swing low), the same exits, the same costs. The one difference is that
price has not broken the lowest high.

That is a harder control than shuffling dates across the whole series, and it
is the right one, because the strategy's claim is specifically that the break
matters. A control that also removed the downtrend screen would flatter the
setup by crediting it with the screen's contribution.

### Why not LLReclaim's `RandomEntryEngine`

It is built on LLReclaim's state machine, bars and direction objects — a
different simulator. A control that differs from the treatment in its *engine*
as well as its entry measures both differences at once and can attribute
neither. This runs through the same `CPR/backtest` engine, with the same
`Rules`, and differs in exactly one function.
"""

from __future__ import annotations

import random

from . import bootstrap  # noqa: F401  - puts the sibling projects on sys.path
from .strategy import STOPS, TARGETS, DowLevels, DowParams, gates_pass

from backtest.engine import Rules   # noqa: E402


def eligible_bars(data, params: DowParams) -> list[int]:
    """Hourly bars a random entry may land on.

    An armed level must exist (so the stop has the same reference the real
    trade would have had) and every step-2 gate must pass — through
    `strategy.gates_pass`, so a gate added there cannot be forgotten here.
    Bars that are the real trigger are excluded; otherwise the control
    contains the treatment.
    """
    return [i for i, bar in enumerate(data.hourly)
            if data.armed.get(bar.session) is not None
            and i not in data.triggers
            and gates_pass(i, data, params)]


def random_rules(data, params: DowParams, count: int, seed: int) -> Rules:
    """`Rules` that fire on `count` random eligible bars for this symbol.

    Drawn without replacement and fixed by seed, so a run is reproducible and
    several seeds give a distribution rather than one lucky draw.
    """
    pool = eligible_bars(data, params)
    rng = random.Random(f"{data.symbol}:{seed}")
    chosen = set(rng.sample(pool, min(count, len(pool))))

    def signal(i: int, d, _params) -> DowLevels | None:
        if i not in chosen:
            return None
        bar = d.hourly[i]
        level = d.armed.get(bar.session)
        if level is None:
            return None
        return DowLevels(entry=bar.close, level=level, breakout_low=bar.low,
                         cpr=d.cpr_at(bar.session),
                         monthly=d.monthly_at(bar.session),
                         atr=d.atr.get(bar.session))

    return Rules(signal=signal, stops=STOPS, targets=TARGETS)
