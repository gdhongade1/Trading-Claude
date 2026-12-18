"""Portfolio-level risk controls: what a trader would refuse to take.

The per-symbol backtest answers "does this pattern have an edge". It cannot
answer "what happens to an account trading all of them at once", and the
difference is not small. Measured on the daily reclaim edge over the Nifty 500:

    slots    annual     max DD    return/DD
      5      +11.0%      27.5%      0.40
     10      +11.6%      44.5%      0.26
     20      +17.9%      92.3%      0.19
    none     +23.9%     121.6%      0.20

Twenty concurrent long NSE equities is not twenty independent bets. It is one
leveraged bet on the Indian market, and the drawdown column is what that costs.
Harvesting more of the signal makes the strategy worse, not better, which is the
single most important fact about trading this edge and is invisible to any
per-trade statistic.

So the useful lever is not how much edge you harvest, it is **return per unit of
drawdown** — the one number position size cannot fake. Each control here exists
to improve that ratio, and each is independently switchable so each can be
measured alone. Nothing is adopted because it sounds prudent: a control that
does not improve the ratio is reported as not earning its place and defaulted
off. (The RSI/MA setup's moving-average gate was caught making results *worse*
exactly this way.)

### Why this is one walk rather than four filters

The controls interact, so they cannot be applied in sequence. A trade the
sector cap rejects must free its slot for the next candidate; a cooldown that
blocks three entries changes which positions are open when the fourth arrives.
Filtering one control at a time would answer a different question each pass.
`apply_risk_layer` therefore does a single chronological walk and owns the slot
cap too.

With every control off it is designed to reproduce `apply_portfolio_constraints`
([runner.py](runner.py)) exactly, and `tests/test_portfolio.py` asserts that
equivalence — so the generalisation is provably faithful rather than a plausible
rewrite. That function stays untouched for the other commands.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta

from ..logging_setup import get_logger
from .runner import Trade

log = get_logger("portfolio")

UNKNOWN_SECTOR = "Unknown"


@dataclass(frozen=True)
class PortfolioParams:
    """Every control, off by default except the slot cap.

    Off-by-default is deliberate: the baseline must be the thing already
    measured, so the ablation table shows what each addition contributes rather
    than what removing it costs.
    """

    # Concurrent positions. The dominant drawdown driver; 5 measured best.
    max_positions: int = 5
    prefer_levels: bool = False

    # --- Index regime gate ------------------------------------------------
    # No new longs while the index sits below its own long moving average,
    # read as of the last COMPLETED session.
    regime_gate: bool = False
    # What to do with a session the index map does not cover (warmup, gaps).
    # False = refuse to trade what cannot be verified. Permissive here would
    # quietly exempt the first 200 sessions from the gate entirely.
    regime_allow_unknown: bool = False

    # --- Sector concentration cap -----------------------------------------
    # Max concurrent positions sharing one NSE Industry. 0 = off.
    # Financial Services is ~98 of the Nifty 500, so five slots filled by
    # signal time alone can be five banks.
    max_per_sector: int = 0

    # --- Rolling loss limit -----------------------------------------------
    # Halt NEW entries once realised R over the lookback window falls to
    # -loss_limit_r. 0 = off. Ends a losing streak instead of compounding it.
    loss_limit_r: float = 0.0
    loss_lookback_days: int = 20
    loss_cooldown_days: int = 10

    # --- Drawdown-scaled risk ---------------------------------------------
    # While equity is more than dd_threshold_pct below its peak, take
    # positions at dd_risk_factor of normal size. Shrinks the TAIL of a
    # drawdown; it cannot prevent the start of one.
    dd_scale: bool = False
    dd_threshold_pct: float = 7.0
    dd_risk_factor: float = 0.5

    capital_inr: float = 1_000_000.0

    @classmethod
    def from_config(cls, cfg) -> PortfolioParams:
        return cls(
            max_positions=int(cfg.get("sizing.max_positions", 5)),
            regime_gate=bool(cfg.get("portfolio.regime_gate", False)),
            regime_allow_unknown=bool(
                cfg.get("portfolio.regime_allow_unknown", False)),
            max_per_sector=int(cfg.get("portfolio.max_per_sector", 0) or 0),
            loss_limit_r=float(cfg.get("portfolio.loss_limit_r", 0.0) or 0.0),
            loss_lookback_days=int(cfg.get("portfolio.loss_lookback_days", 20)),
            loss_cooldown_days=int(cfg.get("portfolio.loss_cooldown_days", 10)),
            dd_scale=bool(cfg.get("portfolio.dd_scale", False)),
            dd_threshold_pct=float(cfg.get("portfolio.dd_threshold_pct", 7.0)),
            dd_risk_factor=float(cfg.get("portfolio.dd_risk_factor", 0.5)),
            capital_inr=float(cfg.get("sizing.capital_inr", 1_000_000.0)),
        )


@dataclass
class LayerResult:
    """Surviving trades, plus where every rejected one went."""

    accepted: list[Trade] = field(default_factory=list)
    rejected: dict[str, int] = field(default_factory=dict)
    scaled_down: int = 0          # trades taken at reduced size
    cooldown_spells: int = 0

    def reject(self, reason: str) -> None:
        self.rejected[reason] = self.rejected.get(reason, 0) + 1


class RegimeGate:
    """Is the index above its long MA, as of the last completed session?

    Built from `build_above_ma_map`, which applies the project's one-session
    shift, so this cannot consult the session it is deciding.
    """

    def __init__(self, above_by_session: dict[date, bool],
                 allow_unknown: bool = False) -> None:
        self._map = above_by_session
        self.allow_unknown = allow_unknown

    @classmethod
    def from_bars(cls, index_bars: list, period: int = 200,
                  allow_unknown: bool = False) -> RegimeGate:
        from ..indicators.trend import build_above_ma_map
        return cls(build_above_ma_map(index_bars, period), allow_unknown)

    def __len__(self) -> int:
        return len(self._map)

    def permits(self, session: date) -> bool:
        verdict = self._map.get(session)
        if verdict is None:
            return self.allow_unknown
        return verdict


@dataclass
class _Position:
    exit_ts: datetime
    sector: str
    net_inr: float
    net_r: float


class _Book:
    """Running state of the simulated account during the walk.

    Extracted so `apply_risk_layer` reads as the sequence of refusals it is,
    rather than interleaving bookkeeping with policy.
    """

    def __init__(self, params: PortfolioParams) -> None:
        self.p = params
        self.open: list[_Position] = []
        self.realised_pct = 0.0
        self.peak_pct = 0.0
        self.recent: deque[tuple[date, float]] = deque()   # (exit date, net_r)
        self.cooldown_until: date | None = None
        self.cooldown_spells = 0

    def settle(self, now: datetime) -> None:
        """Book every position that closed at or before `now`.

        Closes are drained here, on the next candidate's arrival, rather than
        when a trade is accepted — the equity curve and the loss window have to
        advance in EXIT order, and the walk proceeds in entry order.
        """
        still_open: list[_Position] = []
        for pos in self.open:
            if pos.exit_ts <= now:
                self.realised_pct += pos.net_inr / self.p.capital_inr * 100.0
                self.peak_pct = max(self.peak_pct, self.realised_pct)
                self.recent.append((pos.exit_ts.date(), pos.net_r))
            else:
                still_open.append(pos)
        self.open = still_open

    def prune_loss_window(self, day: date) -> None:
        cutoff = day - timedelta(days=self.p.loss_lookback_days)
        while self.recent and self.recent[0][0] < cutoff:
            self.recent.popleft()

    def in_cooldown(self, day: date) -> bool:
        if self.cooldown_until is None:
            return False
        if day < self.cooldown_until:
            return True
        self.cooldown_until = None
        return False

    def breached_loss_limit(self, day: date) -> bool:
        """True when realised R over the window has fallen to the limit."""
        if self.p.loss_limit_r <= 0 or not self.recent:
            return False
        if sum(r for _, r in self.recent) > -self.p.loss_limit_r:
            return False
        self.cooldown_until = day + timedelta(days=self.p.loss_cooldown_days)
        self.cooldown_spells += 1
        return True

    def slots_full(self) -> bool:
        return 0 < self.p.max_positions <= len(self.open)

    def held_in(self, sector: str) -> int:
        return sum(1 for p in self.open if p.sector == sector)

    def risk_factor(self) -> float:
        """Position size for the current drawdown, as a fraction of normal."""
        if not self.p.dd_scale:
            return 1.0
        under = self.peak_pct - self.realised_pct
        return self.p.dd_risk_factor if under > self.p.dd_threshold_pct else 1.0

    def add(self, trade: Trade, sector: str) -> None:
        if trade.exit_ts is not None:
            self.open.append(_Position(trade.exit_ts, sector,
                                       trade.net_inr, trade.net_r))


def apply_risk_layer(trades: list[Trade],
                     params: PortfolioParams,
                     regime: RegimeGate | None = None,
                     sectors: dict[str, str] | None = None) -> LayerResult:
    """Walk every candidate in entry order and keep the ones a book could take.

    Returns copies of accepted trades, never the originals, so one candidate
    list can be run through several configurations for an ablation without one
    pass contaminating the next.
    """
    result = LayerResult()
    if not trades:
        return result

    if params.max_per_sector > 0 and not sectors:
        # Treating an empty map as "all one sector" would reject all but the
        # first position of every day and look like a working filter.
        log.warning("max_per_sector=%d but no sector map was supplied; "
                    "the sector cap is DISABLED for this run. "
                    "Run `llr.py universe --refresh` to capture sectors.",
                    params.max_per_sector)

    sector_cap_live = params.max_per_sector > 0 and bool(sectors)
    sectors = sectors or {}
    book = _Book(params)

    def order(t: Trade):
        # Same tie-break as apply_portfolio_constraints, so the two agree
        # exactly when every control here is switched off.
        return (t.entry_ts, -t.level_strength) if params.prefer_levels \
            else (t.entry_ts, 0)

    for trade in sorted(trades, key=order):
        day = trade.entry_ts.date()
        book.settle(trade.entry_ts)
        if params.loss_limit_r > 0:
            book.prune_loss_window(day)

        # Order matters: a breach is attributed to the loss limit rather than
        # to whatever happened to be filling the slots at the time.
        if book.in_cooldown(day) or book.breached_loss_limit(day):
            result.reject("loss_limit_cooldown")
            continue
        if params.regime_gate and regime is not None and not regime.permits(day):
            result.reject("index_regime")
            continue
        if book.slots_full():
            result.reject("no_slot")
            continue

        sector = sectors.get(trade.symbol, UNKNOWN_SECTOR)
        if sector_cap_live and book.held_in(sector) >= params.max_per_sector:
            result.reject("sector_cap")
            continue

        factor = book.risk_factor()
        if factor < 1.0:
            result.scaled_down += 1
        taken = _scaled(trade, factor) if factor < 1.0 else trade

        result.accepted.append(taken)
        book.add(taken, sector)

    result.cooldown_spells = book.cooldown_spells
    return result


def _scaled(trade: Trade, factor: float) -> Trade:
    """A copy of `trade` taken at `factor` of normal size.

    P&L and costs are both linear in share count, so scaling them is exact —
    with two caveats worth naming rather than hiding. Share count is rounded
    to an integer in reality, and the runner's `max_bar_volume_pct` cap is not
    re-applied here; a half-size position can only be MORE fillable, so the
    error is in the conservative direction.

    `net_r` is unchanged by design. Halving the size halves the rupees risked
    and the rupees made, so the result in R units is identical — which is
    exactly why R is the unit the engine reasons in.
    """
    return replace(
        trade,
        shares=max(1, int(trade.shares * factor)),
        net_inr=trade.net_inr * factor,
        gross_inr=trade.gross_inr * factor,
        costs_inr=trade.costs_inr * factor,
    )


def solve_risk_for_drawdown(trades: list[Trade], capital_inr: float,
                            target_dd_pct: float,
                            base_risk_pct: float = 1.0) -> tuple[float, float]:
    """Risk-per-trade that would have produced `target_dd_pct` drawdown.

    Drawdown in rupees scales linearly with position size, and position size
    scales linearly with risk-per-trade, so the rescale is a ratio rather than
    a search: at half the risk every trade's P&L halves and so does the depth
    of every drawdown.

    Returns (risk_pct, achieved_annual_pct).

    **This is a backward-looking answer and the honest caveat is large.** It
    reports the risk level that would have respected the ceiling over THIS
    history. The next drawdown has no obligation to resemble the worst one in
    the sample, and sizing to exactly fit the past is how people discover their
    real maximum is bigger than their backtest's. Treat it as an upper bound to
    discount, not a setting to adopt.
    """
    from . import calendar_metrics

    s = calendar_metrics.compute(trades, capital_inr)
    if s.max_dd_pct <= 0:
        return base_risk_pct, s.annual_return_pct

    factor = target_dd_pct / s.max_dd_pct
    return base_risk_pct * factor, s.annual_return_pct * factor
