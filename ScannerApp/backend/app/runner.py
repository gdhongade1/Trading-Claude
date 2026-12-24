"""One tick: fetch, read bars once, run every scanner for a timeframe.

### Reading the bars once is the whole reason this app imports rather than shells out

A full F&O swing scan takes 26 seconds, almost all of it reading parquet. Four
scanners re-running a CLI would take two minutes; thirty would take thirteen and
would not fit between 10:10 and the 10:15 close. `TickReader` memoises every
read for the duration of one tick, so the hourly board costs one pass over the
60m files plus one over the daily (from which weekly and monthly are derived),
no matter how many scanners ask.

### A tick that learns nothing says so

A market holiday looks exactly like a day the provider served no new bars, and
both must produce `no_new_data` rather than a board built from the last session
presented as though it were today. Scanning stale bars and labelling the result
with the current time is this toolchain's signature failure, and at this
cadence it would happen every holiday.

So the newest bar is checked against the tick's own date before any scanner
runs, and a stale tick returns a status instead of hits.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field, replace
from datetime import date, datetime

from . import bootstrap  # noqa: F401  - puts the sibling projects on sys.path
from cprscan.derive import DERIVABLE, resample  # noqa: E402  - needs bootstrap

from . import forex, levels, live, llcrc, registry
from .registry import Hit, Mode
from .session import (DAILY, HOURLY, MONTHLY, WEEKLY, covers, is_trading_day,
                      previous_trading_day, sessions_between)

log = logging.getLogger("runner")

# Which intervals each board needs TODAY'S bars for. Weekly and monthly are
# resampled from the daily series, so fetching 1d covers them — and fetching
# `1wk` would be worse than redundant, since the provider's own weekly bar is
# not built the way every other weekly bar in this app is.
NEEDS = {
    HOURLY: (HOURLY, DAILY),
    DAILY: (DAILY,),
    WEEKLY: (DAILY,),
}


def needs(board) -> tuple[str, ...]:
    """Intervals to refresh for `board`.

    Keyed off the board's INTERVAL rather than its id, because the forex board
    reads 60m too and would otherwise fall through to the default. Its own
    interval plus the daily series the CPRs come from is the same shape the
    hourly board has.
    """
    if board.is_forex:
        wanted = (board.interval, DAILY)
        return tuple(dict.fromkeys(wanted))
    return NEEDS.get(board.interval, (board.interval,))

OK = "ok"
NO_NEW_DATA = "no_new_data"
NOT_TRADING_DAY = "not_trading_day"
ERROR = "error"


class TickReader:
    """Memoised bar reads for one tick, with today's bars overlaid.

    Duck-types `BarCache.read`, so `levels.build` takes it unchanged.

    ### Weekly and monthly are derived here, not fetched

    `BarCache.read` already answers `1wk` by resampling the daily series rather
    than opening a `1wk/` folder, because a period series fetched directly
    disagrees with one built from the days inside it. That reasoning does not
    stop at the settled history: asking the provider for a forming weekly bar
    would reintroduce exactly the second construction the cache exists to avoid,
    and the two would differ on the one bar every scan is about.

    So a derived interval is resampled from THIS reader's daily series — the one
    with today already overlaid. One construction, and the forming weekly bar is
    built from the same days as the hundreds of settled ones behind it.
    """

    def __init__(self, cache, live_intervals: tuple[str, ...] = ()) -> None:
        self.cache = cache
        self.live_intervals = live_intervals
        self._seen: dict[tuple[str, str], list] = {}
        self.reads = 0

    def read(self, symbol: str, interval: str) -> list:
        key = (symbol, interval)
        if key not in self._seen:
            self._seen[key] = self._load(symbol, interval)
        return self._seen[key]

    def _load(self, symbol: str, interval: str) -> list:
        if interval in DERIVABLE:
            # Recurses once, into DAILY, which is memoised — so the weekly board
            # costs one pass over the daily files, not one per derived interval.
            return resample(self.read(symbol, DAILY), interval)
        self.reads += 1
        settled = self.cache.read(symbol, interval)
        if interval in self.live_intervals:
            settled = live.overlay(settled, live.read(symbol, interval))
        return settled


@dataclass
class ScanRun:
    timeframe: str
    fired_at: datetime
    status: str = OK
    scanned: int = 0
    note: str = ""
    bar_labels: dict[str, str] = field(default_factory=dict)
    hits: list[Hit] = field(default_factory=list)
    # Things wrong with the INPUT that do not stop the scan. A board computed
    # over a hole in the settled history is still the best available answer,
    # but it must not be presented as though the history were complete.
    warnings: list[str] = field(default_factory=list)
    # Symbols scanned but too young for every average this board asks for.
    # They were tested, and no scanner needing the missing average can fire for
    # them — a correct refusal that is indistinguishable, in the output, from
    # the market simply not offering a setup.
    thin: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.status == OK

    def by_scanner(self) -> dict[str, list[Hit]]:
        out: dict[str, list[Hit]] = {s.id: [] for s in
                                     registry.for_timeframe(self.timeframe)}
        for hit in self.hits:
            out.setdefault(hit.scanner_id, []).append(hit)
        # Closest to its barrier first: a name needing 0.2% is a different
        # proposition from one needing 8%, and the near ones are the actionable
        # end of the list.
        for hits in out.values():
            hits.sort(key=lambda h: h.distance_pct)
        return out


def newest_session(reader: TickReader, symbols: list[str], interval: str,
                   probe: int = 12):
    """Newest session across a sample of symbols, or None.

    Sampled rather than exhaustive: with 218 symbols a dozen is plenty to tell
    "the data is current" from "nothing arrived", and it keeps the staleness
    check cheap enough to run before every tick.
    """
    newest = None
    for symbol in symbols[:probe]:
        bars = reader.read(symbol, interval)
        if bars and (newest is None or bars[-1].session > newest):
            newest = bars[-1].session
    return newest


# Which series actually determines whether an interval's history is current.
# Weekly and monthly bars are DERIVED from the daily series by CPR's derive.py,
# so asking how fresh they are only ever reports on the daily one — and asking
# it the wrong way gives a false alarm, because a derived bar is stamped at the
# START of its period. A monthly bar stamped 1 Dec is twelve weekdays "behind"
# on the 18th while being perfectly current, and a weekly bar stamped Monday is
# behind every day but Monday. Measuring the source series answers the question
# that was actually being asked.
GAP_BASIS = {WEEKLY: DAILY, MONTHLY: DAILY}


def settled_gap(cache, symbols: list[str], interval: str, today: date,
                probe: int = 12) -> tuple[str, date | None, int]:
    """(series measured, its newest settled session, trading days behind).

    Read from the cache DIRECTLY, not through the overlaying reader: today's
    live bars would otherwise hide a hole in the settled history behind them.

    This is a real failure found in the live cache on 18 Dec — `1d/` was current
    through the 17th while `60m/` stopped on the 15th, so every hourly average
    jumped two sessions. The arithmetic stayed correct and the window silently
    was not the one a chart would show. Nothing raised, and the run reported
    `ok`, because the overlay supplied a bar for today.
    """
    basis = GAP_BASIS.get(interval, interval)
    newest = None
    for symbol in symbols[:probe]:
        bars = cache.read(symbol, basis)
        if bars and (newest is None or bars[-1].session > newest):
            newest = bars[-1].session
    if newest is None:
        return basis, None, 0
    return basis, newest, sessions_between(newest, previous_trading_day(today))


def _scan_symbol(out: ScanRun, symbol: str, reader: TickReader, scanners,
                 modes: set, board, now: datetime,
                 periods: tuple[int, ...],
                 dow_sides: tuple[str, ...] = (),
                 swing_strength: int | None = None,
                 want_llcrc: bool = False,
                 want_prior: bool = False,
                 rank_intervals: tuple[str, ...] = (),
                 min_progress: float = 0.0) -> None:
    """Build one view per mode and test every scanner against its own mode.

    Two scanners differing only in mode (`h_bull_full` and `h_bull_full_atc`)
    must each get their own bar, never a shared one — that substitution is
    exactly what `session.choose` refuses to make.

    `min_progress` reaches only the ABOUT_TO_CLOSE view: a forming bar too
    early in its period yields None there and the preview panels come back
    empty, while the closed-mode view beside it is unaffected.
    """
    # Once per symbol, not once per mode. The Dow structure is keyed by session
    # and the swing highs by bar timestamp; neither depends on which bar is
    # being read, and each costs a full pivot walk over the series.
    dow = levels.dow_structure(reader, symbol, dow_sides)
    swings = levels.swing_highs_for(reader, symbol, board.interval,
                                    wanted=swing_strength is not None,
                                    strength=swing_strength or 3)
    reclaims = llcrc.reclaims_for(reader, symbol, board.interval,
                                  wanted=want_llcrc)
    views: dict[Mode, levels.SymbolView | None] = {
        mode: levels.build(symbol, reader, board.interval, now,
                           sma_periods=periods, forming=mode.forming, dow=dow,
                           swing_highs=swings, reclaims=reclaims,
                           with_prior_session=want_prior,
                           rank_intervals=rank_intervals,
                           market=board.market,
                           min_progress=min_progress if mode.forming else 0.0)
        for mode in modes
    }
    built = [v for v in views.values() if v is not None]
    if not built:
        return
    out.scanned += 1

    # Any mode's view will do: the modes differ by one bar, and no symbol is one
    # bar away from having four years of weekly history.
    if set(periods) - set(built[0].smas):
        out.thin.append(symbol)

    for scanner in scanners:
        view = views.get(scanner.mode)
        if view is not None:
            hit = registry.evaluate(scanner, view)
            if hit is not None:
                out.hits.append(hit)

    for mode, view in views.items():
        if view is not None and mode.value not in out.bar_labels:
            out.bar_labels[mode.value] = view.choice.label


def _fetch_today(out: ScanRun, board, symbols: list[str],
                 intervals: tuple[str, ...]) -> None:
    """Bring today's bars in. A failure is noted, never raised.

    The settled cache is still there, so a failed fetch degrades the tick to
    "yesterday's close" rather than breaking it — and `covers()` downstream is
    what notices that and refuses to call the result today's board.

    Forex goes through `forex.fetch`, which merges into the forex cache behind
    the forming-bar guard, rather than through the live store. The live store
    exists because the SHARED NSE cache must hold only settled bars and three
    other projects read it; the forex cache is this app's own, and its writer
    already refuses a forming bar under the right market's rules. One mechanism
    instead of two, for the market that actually needs it.
    """
    if board.is_forex:
        for rep in forex.fetch(intervals):
            if not rep.ok:
                log.warning("forex %s: %s", rep.interval,
                            rep.error or "nothing returned")
            out.note = (out.note +
                        f" {rep.interval}:{rep.got}/{rep.asked}").strip()
        return

    for interval in intervals:
        rep = live.fetch(symbols, interval)
        if not rep.ok:
            log.warning("live %s: %s", interval,
                        rep.error or "nothing returned")
        out.note = (out.note + f" {interval}:{rep.got}/{rep.asked}").strip()


def _dating(board_id: str, scanners: tuple, override: int | None
            ) -> tuple[tuple, bool]:
    """The board's scanners under `override`, and whether any of them dates.

    Two answers from one place because they must agree: if a scanner dates its
    crossing, `_scan_symbol` has to build the prior-session view for it, and a
    board where nobody dates must not pay for one. Getting that pair out of step
    would either cost a second view per symbol for nothing or refuse every row
    on the board.

    `override` of None leaves each scanner's own setting alone, which is what a
    tick wants. A value is a blunt instrument on purpose: the parity suite needs
    the whole board undated in one call, and a per-scanner override would be a
    second way to configure the same thing.
    """
    if override is None:
        return scanners, registry.wants_freshness(board_id)
    return (tuple(replace(s, fresh_sessions=override) for s in scanners),
            override >= 0)


def run(board, cache, symbols: list[str], now: datetime, *,
        fetch_live: bool = True, sma_periods: tuple[int, ...] | None = None,
        fresh_sessions: int | None = None,
        min_progress: float = 0.0) -> ScanRun:
    """Fire every scanner on `board`. Never raises.

    `board` carries the market whose session decides when a bar has closed, the
    interval to read, and the id everything downstream keys on. Those used to be
    one string; the forex board reads 60m like the hourly one, so they split.

    `fresh_sessions` overrides every scanner's own dating setting at once. None
    means "each scanner decides", which is what a tick wants. The parity suite
    passes -1 so both it and the CPR CLI run undated and the comparison stays
    about bars, averages and CPRs.

    `min_progress` is how far through its period a forming bar must be before
    an ABOUT_TO_CLOSE scanner will read it - `scan.forming_min_progress` in
    settings. It exists because the hourly board is now scanned twice an hour,
    and only the earlier of the two ticks is near a close. 0.0 disables it.
    """
    out = ScanRun(timeframe=board.id, fired_at=now)
    scanners = registry.for_timeframe(board.id)
    if not scanners:
        out.status = ERROR
        out.note = f"no scanners registered for {board.id}"
        return out

    if not is_trading_day(now.date(), board.market):
        out.status = NOT_TRADING_DAY
        out.note = f"{now:%A} is not a trading day for {board.market.name}"
        return out

    # Only fetch what some scanner on this board actually reads.
    wanted = needs(board)
    if fetch_live:
        _fetch_today(out, board, symbols, wanted)

    reader = TickReader(cache, live_intervals=(
        () if (fetch_live is False or board.is_forex) else wanted))

    newest = newest_session(reader, symbols, board.interval)
    if newest is None:
        out.status = ERROR
        out.note = (f"no {board.interval} bars for any of "
                    f"{len(symbols)} symbols")
        return out
    if not covers(newest, board.interval, now.date()):
        # Nothing for the current period. A holiday, or the provider is behind.
        # Either way the honest answer is "no data", not the last session's
        # board with this tick's timestamp on it.
        out.status = NO_NEW_DATA
        out.note = (f"newest {board.interval} bar is {newest}, "
                    f"not {now.date()}")
        return out

    # The settled history behind today. A gap here does not stop the scan, but
    # every average computed over it spans the wrong window.
    basis, settled, behind = settled_gap(cache, symbols, board.interval,
                                         now.date())
    if behind > 0:
        of = (basis if basis == board.interval
              else f"{basis} (which {board.interval} derives from)")
        out.warnings.append(
            f"settled {of} history ends {settled}, {behind} trading "
            f"day(s) behind - averages span a gap. Run the EOD fetch.")

    periods = sma_periods or registry.sma_periods_for(board.id)
    modes = {s.mode for s in scanners}
    # Only pay for the Dow pivot pass if some scanner on this board asks, and
    # only for the sides that do: each side is its own walk over the daily bars.
    dow_sides = tuple(sorted({s.side.dow for s in scanners if s.is_dow}))

    # Dow levels are keyed by SESSION and come from the daily series, so an
    # hourly board reading today while the daily series stops at yesterday has
    # no level armed for the session it is scanning — and every Dow list comes
    # back empty. Empty looks exactly like "nothing broke out", so it is said.
    if dow_sides:
        daily_newest = newest_session(reader, symbols, DAILY)
        if daily_newest is None or daily_newest < newest:
            out.warnings.append(
                f"Dow lists are empty by construction: the daily series ends "
                f"{daily_newest}, before the {newest} session being scanned, "
                f"so nothing is armed for it. Run the EOD fetch.")

    # Same bargain as `dow_sides`: None means no scanner on this board asks for
    # swing highs, so no symbol pays for the pivot walk. Measured on the hourly
    # board over the 218-name F&O universe, which is the most expensive case:
    # 9.4s without it, 10.9s with. The bars are already memoised by TickReader,
    # so the 1.5s is the pivot arithmetic and nothing else.
    swing_strength = registry.swing_strength_for(board.id)

    # The LL reclaim engine, same bargain again. The forex board has no LL CRC
    # scanner, so `params_for` is never asked for a preset it does not have.
    want_llcrc = registry.wants_llcrc(board.id)

    # Freshness dates each crossing against the previous session's close, which
    # needs that session's own averages and CPRs - one extra view per symbol per
    # mode, shared by every scanner on the board. Measured at +0.6s on the
    # hourly board and +0.3s on the daily, across 497 symbols.
    scanners, want_prior = _dating(board.id, scanners, fresh_sessions)

    # Only the interval a narrow-CPR scanner names, if any - see
    # `registry.ranked_intervals`.
    rank_intervals = registry.ranked_intervals(board.id)

    for symbol in symbols:
        _scan_symbol(out, symbol, reader, scanners, modes, board, now,
                     periods, dow_sides, swing_strength, want_llcrc,
                     want_prior, rank_intervals, min_progress)

    _warn_about_the_universe(out, len(symbols), periods)

    log.info("%s tick: %d scanned, %d hits, %d cache reads",
             board.id, out.scanned, len(out.hits), reader.reads)
    return out


def _warn_about_the_universe(out: ScanRun, asked: int,
                             periods: tuple[int, ...]) -> None:
    """Symbols that could not take part, and why.

    Both of these are silent by nature: a symbol that produces no hit looks the
    same whether it was tested and found wanting, never read at all, or ruled
    out for want of history. Only the first of those is the market talking.
    """
    # A symbol the scan could not read at all is DROPPED, and a dropped symbol
    # produces no error anywhere — the list simply comes back one name shorter.
    # That is how M&M and GVT&D stayed absent from every CPR watchlist while
    # their files sat on disk: the reader looked for them under a name the
    # writer never uses. Reporting the count here is what makes the next
    # instance of that visible instead of invisible.
    unreadable = asked - out.scanned
    if unreadable:
        out.warnings.append(
            f"{unreadable} of {asked} symbols had no {out.timeframe} bars "
            f"and were not scanned")

    # Too young for the deepest average this board asks for. On the weekly board
    # the 200 SMA is four years of history, which ten F&O names genuinely do not
    # have — recent listings like SWIGGY and HYUNDAI. `rolling_sma` returns None
    # for them and the scanner correctly declines to fire. That refusal is right,
    # and it is also invisible, so it gets said out loud.
    if out.thin:
        shown = sorted(out.thin)
        names = ", ".join(shown[:5])
        more = f" and {len(shown) - 5} more" if len(shown) > 5 else ""
        out.warnings.append(
            f"{len(shown)} symbols are too young for the full {periods[-1]}-"
            f"bar average and cannot appear on lists needing it: {names}{more}")


def describe(run: ScanRun) -> list[str]:
    """Console lines, for the CLI and the logs."""
    lines = [f"  {run.timeframe} @ {run.fired_at:%Y-%m-%d %H:%M} - {run.status}"]
    if run.note:
        lines.append(f"    {run.note}")
    for mode, label in sorted(run.bar_labels.items()):
        lines.append(f"    {mode}: {label}")
    if not run.ok:
        return lines
    for scanner in registry.for_timeframe(run.timeframe):
        hits = run.by_scanner().get(scanner.id, [])
        lines.append(f"    {scanner.id:<20} {len(hits):>4}  {scanner.label}")
    return lines
