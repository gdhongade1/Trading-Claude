"""Point-in-time simulation of the trade the pipeline actually recommends.

`backtest.py` measures the *phenomenon*: what a stock did after a conviction
block, measured from that day's close. That is not the strategy. `levels.py`
never buys the close — it rests a limit at an institutional cost basis that
usually sits below the market, which is precisely what a `WAIT` verdict means.
A median favourable excursion measured from the wrong entry price says nothing
about the expectancy of the right one.

This module runs the real rule:

    at the signal date, using only deals and bars dated on or before it,
    compute levels -> if the verdict is tradeable, rest a limit at the rung ->
    if it fills inside the window, manage it to the stop, the target or the
    clock -> charge costs on both legs.

Three things it refuses to do, each of which would manufacture an edge:

  * **Read the future.** Every frame handed to `compute_levels` is sliced to
    `date <= signal_date`, and prices come from `as_of_quote`, never the live
    quote. `deep_dive` legitimately uses the whole file, because it is looking
    at today; reusing that path here would price a 2021 ladder against a 2026
    close.
  * **Resolve an ambiguous bar favourably.** When a bar's range covers both the
    stop and the target, daily data cannot say which came first. The stop wins.
  * **Trade through a split.** Bars are unadjusted so they stay comparable with
    the deal prices in the feed; a bonus issue inside the holding period is
    voided rather than booked as a 50% loss.
"""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass, field
from datetime import datetime

import numpy as np
import pandas as pd

from . import stats as stats_mod
from .config import Config, load_config
from .entities import CONVICTION_TIERS
from .insider import summarise as summarise_insider
from .ledger import Ledger
from .levels import compute_levels
from .liquidity import assess as assess_liquidity
from .logging_setup import get_logger
from .market_data import MarketData, has_corporate_action
from .narrative import supply_profile
from .paths import ensure_dir
from .reporting import render_simulation

log = get_logger("simulate")

# Reasons a candidate never became a trade. Counted, never silently dropped.
SKIP_REASONS = (
    "no_symbol", "no_prices", "stale_bar", "not_tradeable",
    "zero_size", "corporate_action", "no_bars_after",
)

KEY_FILL_WINDOW = "simulate.fill_window_days"
KEY_MAX_HOLD = "simulate.max_hold_days"
KEY_LOOKBACK = "simulate.lookback_days"


@dataclass
class Trade:
    stock: str = ""
    # The canonical key, not the display name. The feed calls one company
    # "Meesho" and "Meesho Ltd." on different days; clustering the bootstrap on
    # the display name would count it as two independent stocks and report an
    # interval tighter than the evidence supports.
    stock_key: str = ""
    symbol: str = ""
    signal_date: str = ""
    signal_value: float = 0.0
    families: int = 0

    verdict: str = ""
    entry_ref: float = 0.0
    stop: float = 0.0
    target: float = 0.0
    risk_pct: float = 0.0
    reward_risk: float = 0.0
    shares: int = 0
    # How many institutional cost bases the ladder actually found. When it finds
    # only one there is no deeper shelf to hide the stop under, so levels.py
    # falls back to `stop_buffer_pct` below the entry — a flat configured
    # number, not a measured level. Worth knowing how often that happens.
    ladder_levels: int = 0
    has_defence: bool = False

    status: str = ""             # FILLED | EXPIRED | OPEN
    entry_date: str = ""
    entry_price: float = 0.0     # after slippage
    exit_date: str = ""
    exit_price: float = 0.0      # after slippage
    exit_reason: str = ""
    hold_days: int = 0

    gross_pct: float = float("nan")
    net_pct: float = float("nan")
    gross_inr: float = float("nan")
    net_inr: float = float("nan")
    costs_inr: float = 0.0
    r_multiple: float = float("nan")     # net, against the planned risk
    mfe_pct: float = float("nan")
    mae_pct: float = float("nan")

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class SimResult:
    trades: pd.DataFrame = field(default_factory=pd.DataFrame)
    control: pd.DataFrame = field(default_factory=pd.DataFrame)
    funnel: dict = field(default_factory=dict)
    verdicts: dict = field(default_factory=dict)
    skipped: dict = field(default_factory=dict)
    unresolved: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------- #
# costs


def leg_cost(turnover: float, side: str, cfg: Config) -> float:
    """Statutory charges and brokerage on one leg, in rupees.

    Slippage is deliberately NOT here — it is applied to the fill price, where
    it belongs, so the blotter shows the price actually paid.
    """
    if turnover <= 0:
        return 0.0
    pct = lambda key, default=0.0: float(cfg.get(f"costs.{key}", default)) / 100.0  # noqa: E731

    brokerage = min(turnover * pct("brokerage_pct"),
                    float(cfg.get("costs.brokerage_max_inr", 0.0)) or math.inf)
    stt = turnover * pct("stt_buy_pct" if side == "BUY" else "stt_sell_pct")
    exch = turnover * pct("exchange_txn_pct")
    sebi = turnover * pct("sebi_pct")
    stamp = turnover * pct("stamp_duty_buy_pct") if side == "BUY" else 0.0
    gst = (brokerage + exch + sebi) * pct("gst_pct")
    return float(brokerage + stt + exch + sebi + stamp + gst)


def _slip(price: float, side: str, cfg: Config) -> float:
    s = float(cfg.get("costs.slippage_pct", 0.0)) / 100.0
    return price * (1 + s) if side == "BUY" else price * (1 - s)


def _close_out(
    entry_ts, raw_entry: float, exit_ts, raw_exit: float, shares: int,
    reason: str, hold_days: int, mfe: float, mae: float, cfg: Config,
) -> dict:
    """Book a round trip: slippage on both legs, charges on both legs."""
    entry_price = _slip(raw_entry, "BUY", cfg)
    exit_price = _slip(raw_exit, "SELL", cfg)
    costs = (leg_cost(entry_price * shares, "BUY", cfg)
             + leg_cost(exit_price * shares, "SELL", cfg))
    net_inr = (exit_price - entry_price) * shares - costs
    return {
        "status": "FILLED",
        "entry_date": entry_ts, "entry_price": entry_price, "raw_entry": raw_entry,
        "exit_date": exit_ts, "exit_price": exit_price,
        "exit_reason": reason, "hold_days": hold_days,
        "gross_pct": (raw_exit / raw_entry - 1) * 100,
        "net_pct": (net_inr / (entry_price * shares) * 100)
        if shares and entry_price else float("nan"),
        "gross_inr": (raw_exit - raw_entry) * shares,
        "net_inr": net_inr,
        "costs_inr": costs,
        "mfe_pct": mfe,
        "mae_pct": mae,
    }


# --------------------------------------------------------------------------- #
# the execution engine — shared by the real run and the control


def _simulate_order(
    prices: pd.DataFrame,
    from_date: pd.Timestamp,
    entry_ref: float,
    stop: float,
    target: float,
    shares: int,
    cfg: Config,
) -> dict:
    """Rest a limit, then manage the fill. Pure: no deal data reaches here."""
    fill_window = int(cfg.get(KEY_FILL_WINDOW, 20))
    max_hold = int(cfg.get(KEY_MAX_HOLD, 60))

    forward = prices.loc[prices.index > from_date]
    if forward.empty:
        return {"status": "OPEN", "exit_reason": "no_bars_after"}

    # --- the resting limit --------------------------------------------------
    entry_bar = None
    for ts, bar in forward.head(fill_window).iterrows():
        if float(bar["Low"]) <= entry_ref:
            # A gap below the limit fills at the open, which is better than the
            # limit — modelling it as the limit price would invent free money
            # in the wrong direction, so take whichever is lower.
            entry_bar = (ts, min(float(bar["Open"]), entry_ref))
            break
    if entry_bar is None:
        return {"status": "EXPIRED", "exit_reason": "unfilled"}

    entry_ts, raw_entry = entry_bar
    entry_price = _slip(raw_entry, "BUY", cfg)

    # --- the entry bar can stop you out on the day you get filled -----------
    # The limit fills on the way down. If the same bar then trades through the
    # stop, the position is gone that afternoon — waiting for tomorrow's bar to
    # notice would hold a dead trade through a recovery it never saw. The
    # target is deliberately NOT checked here: that bar's high may well have
    # printed before the fill, and awarding it would be the optimistic read of
    # the same ambiguity the stop rule resolves conservatively.
    entry_bar_row = prices.loc[entry_ts]
    entry_low = float(entry_bar_row["Low"])
    if entry_low <= stop:
        return _close_out(
            entry_ts, raw_entry, entry_ts,
            min(stop, raw_entry),          # a fill already below the stop exits flat
            shares, "STOP_SAME_BAR", 0,
            0.0, (entry_low / raw_entry - 1) * 100, cfg,
        )

    # --- management ---------------------------------------------------------
    hold = prices.loc[prices.index > entry_ts].head(max_hold)
    if hold.empty:
        return {
            "status": "OPEN", "exit_reason": "no_bars_after",
            "entry_date": entry_ts, "entry_price": entry_price, "raw_entry": raw_entry,
        }

    mfe = mae = 0.0
    raw_exit = None
    exit_ts = None
    reason = ""
    for ts, bar in hold.iterrows():
        high, low, op = float(bar["High"]), float(bar["Low"]), float(bar["Open"])
        mfe = max(mfe, (high / raw_entry - 1) * 100)
        mae = min(mae, (low / raw_entry - 1) * 100)

        if op <= stop:
            raw_exit, exit_ts, reason = op, ts, "STOP_GAP"
        elif op >= target:
            raw_exit, exit_ts, reason = op, ts, "TARGET_GAP"
        elif low <= stop:
            # Stop before target. When one bar's range spans both, daily data
            # cannot order them, and assuming the loss is the only honest read.
            raw_exit, exit_ts, reason = stop, ts, "STOP"
        elif high >= target:
            raw_exit, exit_ts, reason = target, ts, "TARGET"
        if raw_exit is not None:
            break

    if raw_exit is None:
        exit_ts = hold.index[-1]
        raw_exit = float(hold["Close"].iloc[-1])
        reason = "TIME" if len(hold) >= max_hold else "TRUNCATED"

    hold_days = int(len(prices.loc[(prices.index > entry_ts) & (prices.index <= exit_ts)]))
    return _close_out(entry_ts, raw_entry, exit_ts, raw_exit, shares,
                      reason, hold_days, mfe, mae, cfg)


# --------------------------------------------------------------------------- #
# candidate generation


def _first_symbol(series) -> str | None:
    for value in series:
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def candidates(ledger: Ledger, cfg: Config, stock: str | None = None) -> pd.DataFrame:
    """Conviction stock-days clearing the value floor — the signal population."""
    deals = ledger.history(stock=stock, tier=list(CONVICTION_TIERS), action="BUY")
    if deals.empty:
        return pd.DataFrame()
    min_value = float(cfg.get("simulate.min_signal_value_inr",
                              cfg.get("backtest.min_event_value_inr", 250_000_000)))
    grouped = (
        deals.groupby(["stock_key", "deal_date"])
        .agg(value=("value", "sum"),
             families=("family", "nunique"),
             symbol=("symbol", _first_symbol),
             stock=("stock", "first"))
        .reset_index()
    )
    grouped = grouped[grouped["value"] >= min_value]
    return grouped.sort_values("deal_date").reset_index(drop=True)


def _scope(all_deals: pd.DataFrame, stock_key: str, as_of: pd.Timestamp, lookback: int) -> pd.DataFrame:
    """The deal history visible on `as_of`, in the shape compute_levels wants.

    The upper bound is what makes this point-in-time. Without it the ladder
    would be built from blocks that had not happened yet.
    """
    start = as_of - pd.Timedelta(days=lookback)
    rows = all_deals[
        (all_deals["stock_key"] == stock_key)
        & (all_deals["deal_date"] > start)
        & (all_deals["deal_date"] <= as_of)
    ].copy()
    if rows.empty:
        return rows
    rows["date"] = rows["deal_date"]
    return rows


# --------------------------------------------------------------------------- #
# the run


@dataclass
class _Ctx:
    """Everything one candidate needs, resolved once for the whole run."""
    cfg: Config
    market: MarketData
    bars: dict
    symbols: dict
    all_deals: pd.DataFrame
    all_insider: pd.DataFrame
    lookback: int
    tradeable: set
    stale_days: int
    skip_ca: bool
    exit_on: str


def _levels_at(ev, signal_date: pd.Timestamp, sym: str, quote, ctx: _Ctx):
    """Rebuild the pipeline's verdict exactly as it would have read that day."""
    key = str(ev["stock_key"])
    scope = _scope(ctx.all_deals, key, signal_date, ctx.lookback)
    if scope.empty:
        return None, None

    if ctx.all_insider.empty:
        ins_rows = pd.DataFrame()
    else:
        ins_rows = ctx.all_insider[
            (ctx.all_insider["stock_key"] == key)
            & (ctx.all_insider["date"] > signal_date - pd.Timedelta(days=ctx.lookback))
            & (ctx.all_insider["date"] <= signal_date)
        ]
    insider = summarise_insider(ins_rows, stock=str(ev["stock"]), window_days=ctx.lookback)
    supply = supply_profile(scope, has_category_column=False, insider=insider)
    liquidity = assess_liquidity(quote, None, ctx.cfg)
    return compute_levels(scope, cfg=ctx.cfg, quote=quote, symbol=sym,
                          supply=supply, liquidity=liquidity, insider=insider), scope


def _evaluate(ev, ctx: _Ctx, result: SimResult) -> tuple[Trade | None, dict | None]:
    """One candidate -> at most one trade. Returns (trade, control spec)."""
    key, signal_date = str(ev["stock_key"]), pd.Timestamp(ev["deal_date"])
    trade = Trade(
        stock=str(ev["stock"]), stock_key=key,
        signal_date=signal_date.strftime("%Y-%m-%d"),
        signal_value=float(ev["value"]), families=int(ev["families"]),
    )

    sym = ctx.symbols.get(key)
    if not sym:
        result.skipped["no_symbol"] += 1
        return None, None
    trade.symbol = sym

    prices = ctx.bars.get(sym)
    if prices is None or prices.empty:
        result.skipped["no_prices"] += 1
        return None, None

    quote = ctx.market.as_of_quote(sym, signal_date, prices, stale_bar_days=ctx.stale_days)
    if quote is None:
        result.skipped["stale_bar"] += 1
        return None, None

    lv, _ = _levels_at(ev, signal_date, sym, quote, ctx)
    if lv is None:
        result.skipped["not_tradeable"] += 1
        return None, None

    trade.verdict = lv.status
    result.verdicts[lv.status] = result.verdicts.get(lv.status, 0) + 1
    if lv.status not in ctx.tradeable:
        result.skipped["not_tradeable"] += 1
        return trade, None

    target = lv.target2 if ctx.exit_on == "target2" else lv.target1
    trade.entry_ref, trade.stop, trade.target = lv.entry_ref, lv.stop, target
    trade.risk_pct, trade.reward_risk = lv.risk_pct, lv.reward_risk_t1
    trade.shares = int(lv.position_shares)
    trade.ladder_levels = len(lv.entry_levels)
    trade.has_defence = lv.defence_level is not None
    if trade.shares <= 0:
        # The live pipeline would have sized this to nothing too.
        result.skipped["zero_size"] += 1
        return trade, None

    outcome = _simulate_order(prices, signal_date, lv.entry_ref, lv.stop,
                              target, trade.shares, ctx.cfg)
    trade.status = outcome["status"]
    trade.exit_reason = outcome.get("exit_reason", "")

    if trade.status != "FILLED":
        if trade.status == "OPEN":
            result.skipped["no_bars_after"] += 1
        return trade, None

    if ctx.skip_ca and has_corporate_action(prices, signal_date, outcome["exit_date"]):
        result.skipped["corporate_action"] += 1
        trade.status, trade.exit_reason = "VOID", "corporate_action"
        return trade, None

    trade.entry_date = outcome["entry_date"].strftime("%Y-%m-%d")
    trade.exit_date = outcome["exit_date"].strftime("%Y-%m-%d")
    for field_name in ("entry_price", "exit_price", "hold_days", "gross_pct", "net_pct",
                       "gross_inr", "net_inr", "costs_inr", "mfe_pct", "mae_pct"):
        setattr(trade, field_name, outcome[field_name])

    planned_risk = (lv.entry_ref - lv.stop) * trade.shares
    trade.r_multiple = (outcome["net_inr"] / planned_risk) if planned_risk > 0 else float("nan")

    spec = {
        "symbol": sym,
        "entry_gap_pct": (lv.entry_ref / quote.last_price - 1) * 100,
        "risk_pct": lv.risk_pct,
        "target_pct": (target / lv.entry_ref - 1) * 100,
        "shares": trade.shares,
    }
    return trade, spec


def run(
    cfg: Config | None = None,
    offline: bool = False,
    stock: str | None = None,
    limit: int | None = None,
    with_control: bool = True,
) -> SimResult:
    cfg = cfg or load_config()
    result = SimResult()
    result.skipped = dict.fromkeys(SKIP_REASONS, 0)
    result.verdicts = {}

    if offline or not cfg.get("market_data.enabled", True):
        result.notes.append("Offline: the simulator needs price history. Nothing run.")
        return result

    ledger = Ledger(cfg)
    market = MarketData(cfg, enabled=True)

    cand = candidates(ledger, cfg, stock=stock)
    result.funnel["candidates"] = int(len(cand))
    if cand.empty:
        result.notes.append(
            "No conviction event cleared simulate.min_signal_value_inr. "
            "Run `bulk.py backfill` to load history, or lower the floor."
        )
        return result
    if limit:
        cand = cand.head(limit)

    lookback = int(cfg.get(KEY_LOOKBACK, cfg.get("deepdive.lookback_days", 90)))
    max_hold = int(cfg.get(KEY_MAX_HOLD, 60))
    fill_window = int(cfg.get(KEY_FILL_WINDOW, 20))

    # --- resolve the universe once -----------------------------------------
    symbols: dict[str, str] = {}
    for _, ev in cand.iterrows():
        key = str(ev["stock_key"])
        if key in symbols:
            continue
        sym = _first_symbol([ev["symbol"]]) or market.resolve_symbol(str(ev["stock"]))
        if sym:
            symbols[key] = sym
        elif str(ev["stock"]) not in result.unresolved:
            result.unresolved.append(str(ev["stock"]))

    pad = int(max(max_hold, fill_window) * 1.9) + 30
    start = (cand["deal_date"].min() - pd.Timedelta(days=lookback + 30)).strftime("%Y-%m-%d")
    end = (cand["deal_date"].max() + pd.Timedelta(days=pad)).strftime("%Y-%m-%d")
    bars, failed = market.prefetch(list(symbols.values()), start, end)
    result.notes.append(f"Price history: {len(bars)} symbol(s) loaded, {len(failed)} unavailable.")

    ctx = _Ctx(
        cfg=cfg, market=market, bars=bars, symbols=symbols,
        all_deals=ledger.history(stock=stock),
        all_insider=ledger.insider_history(stock=stock),
        lookback=lookback,
        tradeable=set(cfg.get("simulate.trade_verdicts", ["ACCEPT", "WAIT"])),
        stale_days=int(cfg.get("simulate.stale_bar_days", 5)),
        skip_ca=bool(cfg.get("simulate.skip_on_corporate_action", True)),
        exit_on=str(cfg.get("simulate.exit_on", "target1")),
    )

    rows: list[Trade] = []
    executed: list[dict] = []
    for _, ev in cand.iterrows():
        trade, spec = _evaluate(ev, ctx, result)
        if trade is not None:
            rows.append(trade)
        if spec is not None:
            executed.append(spec)

    result.trades = pd.DataFrame([t.as_dict() for t in rows])
    result.funnel.update({
        "with_prices": int(result.funnel["candidates"]
                           - result.skipped["no_symbol"]
                           - result.skipped["no_prices"]
                           - result.skipped["stale_bar"]),
        "tradeable_verdict": int(sum(v for k, v in result.verdicts.items()
                                     if k in ctx.tradeable)),
        "sized": int(len(executed) + sum(
            1 for t in rows if t.status in {"EXPIRED", "OPEN", "VOID"})),
        "filled": int(sum(1 for t in rows if t.status == "FILLED")),
        "expired": int(sum(1 for t in rows if t.status == "EXPIRED")),
        "open": int(sum(1 for t in rows if t.status == "OPEN")),
        "void": int(sum(1 for t in rows if t.status == "VOID")),
    })

    if with_control and executed:
        result.control = run_control(executed, bars, cfg)

    return result


# --------------------------------------------------------------------------- #
# the control


def run_control(executed: list[dict], bars: dict[str, pd.DataFrame], cfg: Config) -> pd.DataFrame:
    """The same trade geometry, placed on random dates in the same stocks.

    This is the question the headline expectancy cannot answer on its own: is
    the money coming from the *signal*, or from the fact that resting a limit
    1% under an Indian midcap and holding it for three months makes money on
    any date you like? Each executed trade is re-run with its own entry gap,
    stop distance and target distance preserved, anchored to a random session
    instead of a conviction block. If the control matches the real book, the
    pipeline is measuring drift, not information.
    """
    runs = int(cfg.get("simulate.control_runs", 1))
    rng = np.random.default_rng(int(cfg.get("simulate.random_seed", 7)))
    max_hold = int(cfg.get(KEY_MAX_HOLD, 60))
    fill_window = int(cfg.get(KEY_FILL_WINDOW, 20))
    need = max_hold + fill_window + 2

    out: list[dict] = []
    for spec in executed:
        prices = bars.get(spec["symbol"])
        if prices is None or len(prices) < need + 5:
            continue
        usable = prices.index[:-need]
        if len(usable) == 0:
            continue
        for _ in range(runs):
            anchor = pd.Timestamp(usable[int(rng.integers(0, len(usable)))])
            close = float(prices.loc[anchor, "Close"])
            if close <= 0:
                continue
            entry_ref = close * (1 + spec["entry_gap_pct"] / 100.0)
            stop = entry_ref * (1 - spec["risk_pct"] / 100.0)
            target = entry_ref * (1 + spec["target_pct"] / 100.0)
            res = _simulate_order(prices, anchor, entry_ref, stop, target, spec["shares"], cfg)
            if res["status"] != "FILLED":
                out.append({"symbol": spec["symbol"], "status": res["status"],
                            "net_pct": float("nan"), "r_multiple": float("nan")})
                continue
            planned = (entry_ref - stop) * spec["shares"]
            out.append({
                "symbol": spec["symbol"],
                "status": "FILLED",
                "anchor": anchor.strftime("%Y-%m-%d"),
                "net_pct": res["net_pct"],
                "net_inr": res["net_inr"],
                "exit_reason": res["exit_reason"],
                "r_multiple": res["net_inr"] / planned if planned > 0 else float("nan"),
            })
    return pd.DataFrame(out)


# --------------------------------------------------------------------------- #


def run_and_write(
    cfg: Config | None = None,
    offline: bool = False,
    stock: str | None = None,
    limit: int | None = None,
    dry_run: bool = False,
) -> tuple[SimResult, dict, list]:
    """Run, score and persist. Returns (result, report bundle, paths written)."""
    cfg = cfg or load_config()
    result = run(cfg=cfg, offline=offline, stock=stock, limit=limit)

    summary = stats_mod.describe(result.trades, cfg) if not result.trades.empty else {"n": 0}
    conf = stats_mod.confidence(result.trades, cfg) if summary.get("n") else {}
    control = (stats_mod.compare_to_control(result.trades, result.control, cfg)
               if summary.get("n") else {})
    eq = stats_mod.equity(result.trades, cfg) if summary.get("n") else {}
    bundle = {"summary": summary, "confidence": conf, "control": control, "equity": eq}

    text = render_simulation(result, summary, conf, control, eq, cfg)
    written: list = []
    if dry_run:
        return result, {**bundle, "text": text}, written

    out_dir = ensure_dir(cfg.path("results") / "simulate")
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    md = out_dir / f"{stamp}_simulation.md"
    md.write_text(text, encoding="utf-8")
    written.append(md)

    if not result.trades.empty:
        blotter = out_dir / f"{stamp}_trades.csv"
        result.trades.to_csv(blotter, index=False)
        written.append(blotter)
    if not result.control.empty:
        ctrl = out_dir / f"{stamp}_control.csv"
        result.control.to_csv(ctrl, index=False)
        written.append(ctrl)

    js = out_dir / f"{stamp}_simulation.json"
    js.write_text(json.dumps({
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "config_hash": cfg.fingerprint,
        "funnel": result.funnel,
        "verdicts": result.verdicts,
        "skipped": result.skipped,
        "unresolved": result.unresolved,
        "notes": result.notes,
        **bundle,
    }, indent=2, default=str), encoding="utf-8")
    written.append(js)

    return result, {**bundle, "text": text}, written
