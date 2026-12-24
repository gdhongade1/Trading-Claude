"""One tick, start to finish: fetch, scan, store. The only writer.

`api.py` and `schedule.py` both need to fire a tick, and they must not be able
to fire the same one twice at once — a manual POST landing on top of the 11:10
scheduled run would fetch the same symbols twice and write two runs for the same
bar. A single lock here is cheaper than making every layer below reentrant, and
the second caller gets the first one's result rather than a duplicate.

Keeping this between the runner and the API also keeps `runner.py` ignorant of
the database: the runner's job is to answer "what fires right now", and whether
that answer is persisted is not its business.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from datetime import datetime

from . import boards, config, forex, levels, live, registry, runner
from .boards import FOREX_BOARD
from .runner import ScanRun
from .session import DAILY, HOURLY, IST, WEEKLY, choose
from .store import RunRow, Store

log = logging.getLogger("service")

TIMEFRAMES = (HOURLY, DAILY, WEEKLY, FOREX_BOARD)

# A second request for the same timeframe within this window gets the first
# one's result. Comfortably shorter than the gap between scheduled ticks, and
# long enough to cover a full F&O scan, so a POST arriving while one runs waits
# rather than duplicating it.
DEDUPE_SECONDS = 45

# What the UI and the schedule call each board, vs the board's id. Forex is the
# one board whose id is already a name: its interval is configurable (5m while
# the schedule is being proven, 60m in production), so naming it after one would
# be wrong by the time the setting changed.
NAMES = {"hourly": HOURLY, "daily": DAILY, "weekly": WEEKLY,
         "forex": FOREX_BOARD}
LABELS = {v: k for k, v in NAMES.items()}


def interval_of(name: str) -> str:
    """Board id from either name. Accepts 'hourly' or '60m'; the UI says the
    former. Despite the name this returns a BOARD ID, which for the three NSE
    boards happens to equal their interval and for forex does not."""
    key = (name or "").strip().lower()
    if key in NAMES:
        return NAMES[key]
    if key in LABELS:
        return key
    raise ValueError(f"unknown timeframe {name!r}; "
                     f"try one of {', '.join(NAMES)}")


@dataclass(frozen=True, slots=True)
class TickResult:
    run_id: int
    run: ScanRun

    def as_dict(self) -> dict:
        return {"run_id": self.run_id,
                "timeframe": LABELS.get(self.run.timeframe, self.run.timeframe),
                "status": self.run.status, "note": self.run.note,
                "fired_at": self.run.fired_at.isoformat(),
                "bar_labels": self.run.bar_labels,
                "warnings": list(self.run.warnings),
                "scanned": self.run.scanned, "hits": len(self.run.hits)}


class Service:
    def __init__(self, settings=None, cache=None, store: Store | None = None,
                 symbols: list[str] | None = None) -> None:
        self.settings = settings or config.settings()
        self._cache = cache
        self._symbols = symbols
        self.store = store or Store(self.settings.store_path)
        self._lock = threading.Lock()
        self._last: dict[str, TickResult] = {}
        self._members: dict[str, set[str]] = {}

    # Resolved lazily so constructing a Service cannot fail on a missing cache,
    # which would take the whole API down rather than one endpoint.
    @property
    def cache(self):
        if self._cache is None:
            self._cache = config.bar_cache()
        return self._cache

    @property
    def symbols(self) -> list[str]:
        """Every symbol the board scans: the union of the offered universes.

        Not `config.universe()` - that is the one the UI SELECTS by default,
        which is a different question. Scanning the union is what lets the
        filter switch instantly; see `config.scan_universe`.
        """
        if self._symbols is None:
            self._symbols = config.scan_universe()
        return self._symbols

    def _drift_note(self, hits) -> list[str]:
        """Rows that no filter can ever show, said out loud.

        A hit outside the CHOSEN universe is the filter working as asked. A hit
        outside EVERY offered universe is drift — a stored run from before
        `universe.offer` changed, or an index list revised since the scan — and
        it disappears from the board under all five buttons with no
        explanation. Reporting it is the difference between "nothing qualified"
        and "the answer is being hidden from you".
        """
        # Measured against the OFFERED universes, not against `self.symbols`.
        # In production those are the same set; they are not the same question.
        # "What did this scan cover?" can legitimately be narrowed — a test
        # harness or a one-off run over a handful of names — while "what can
        # the buttons ever show?" is fixed by the config, and it is the second
        # one that decides whether a row is reachable.
        reachable: set[str] = set()
        for name in config.offered():
            reachable |= self.members(name)
        strays = {h.symbol for h in hits if h.symbol not in reachable}
        if not strays:
            return []
        shown = ", ".join(sorted(strays)[:5])
        more = "..." if len(strays) > 5 else ""
        return [f"{len(strays)} symbol(s) in this run are in none of the "
                f"offered universes, so no filter can show them ({shown}"
                f"{more}). The run predates a change to universe.offer, or an "
                f"index list has been revised since."]

    def members(self, name: str) -> set[str]:
        """The symbols in one offered universe, memoised per name."""
        if name not in self._members:
            if name not in config.offered():
                raise KeyError(
                    f"universe {name!r} is not offered; "
                    f"have {list(config.offered())}")
            self._members[name] = set(config.universe(name))
        return self._members[name]

    def board_of(self, board_id: str):
        return boards.get(board_id, self.settings.forex.interval)

    def _inputs(self, board) -> tuple[object, list[str]]:
        """(cache, symbols) for a board.

        Forex reads a different cache over a different universe. Resolving it
        here keeps `runner.run` ignorant of which market it is scanning beyond
        the session arithmetic the board carries.
        """
        if board.is_forex:
            return forex.reader(), forex.symbols()
        return self.cache, self.symbols

    # --- the tick ---------------------------------------------------------- #

    def tick(self, timeframe: str, now: datetime | None = None, *,
             fetch_live: bool = True) -> TickResult:
        interval = interval_of(timeframe)
        board = self.board_of(interval)
        now = now or datetime.now(IST)

        with self._lock:
            # Serialised, then deduplicated: a manual POST that queued behind
            # the 11:10 scheduled run gets that run's answer instead of
            # refetching the same symbols for the same bar.
            recent = self._last.get(interval)
            if recent is not None and recent.run.fired_at <= now and \
                    (now - recent.run.fired_at).total_seconds() < DEDUPE_SECONDS:
                log.info("%s tick %ds ago; reusing run %d", interval,
                         int((now - recent.run.fired_at).total_seconds()),
                         recent.run_id)
                return recent

            cache, symbols = self._inputs(board)
            run = runner.run(board, cache, symbols, now,
                             fetch_live=fetch_live,
                             sma_periods=self.settings.sma_periods,
                             min_progress=self.settings.forming_min_progress)
            run_id = self.store.save(run)
            result = TickResult(run_id=run_id, run=run)
            self._last[interval] = result
            log.info("%s run %d: %s, %d hits", interval, run_id, run.status,
                     len(run.hits))
            return result

    # --- reading ----------------------------------------------------------- #

    def board(self, timeframe: str, universe: str | None = None) -> dict:
        """The latest run for a timeframe, grouped by scanner, for the UI.

        Reports the newest run AND the newest successful one. When a tick found
        no new data the UI must be able to show that fact *and* say which
        earlier run the board below belongs to — not silently present the older
        board under the newer time.

        `universe` filters the rows to one offered list. The scan itself always
        covers the union, so this is a membership test over hits already in the
        database — no rescan, which is what makes the UI's filter instant.
        Filtered HERE rather than in the browser so membership has exactly one
        definition (CPR's `universe.yaml`) and the per-panel counts stay true.

        The forex board has its own universe and ignores the filter: the Nifty
        tiers say nothing about EURUSD, and silently returning an empty board
        would read as "nothing qualified".
        """
        interval = interval_of(timeframe)
        newest = self.store.latest(interval)
        shown = newest if (newest and newest.ok) else \
            self.store.latest(interval, only_ok=True)

        hits = self.store.hits(shown.id) if shown else []
        is_forex = self.board_of(interval).is_forex
        chosen = universe or self.settings.universe
        notes: list[str] = []
        if not is_forex:
            notes = self._drift_note(hits)
            keep = self.members(chosen)
            hits = [h for h in hits if h.symbol in keep]

        grouped: dict[str, list] = {s.id: [] for s in
                                    registry.for_timeframe(interval)}
        for hit in hits:
            grouped.setdefault(hit.scanner_id, []).append(hit)

        return {
            "timeframe": LABELS.get(interval, interval),
            "checked": newest.as_dict() if newest else None,
            "showing": shown.as_dict() if shown else None,
            "stale": bool(newest and shown and newest.id != shown.id),
            # What the rows were filtered to, and what was available to filter
            # — so a short list reads as "few names in Nifty 50 qualified"
            # rather than as "the scan found almost nothing".
            "universe": None if is_forex else chosen,
            "universes": [] if is_forex else list(config.offered()),
            "universe_size": 0 if is_forex else len(self.members(chosen)),
            "scanned_universe": len(self.symbols) if not is_forex else 0,
            "universe_notes": notes,
            "scanners": [
                {**_scanner_dict(s),
                 "hits": [h.as_row for h in
                          sorted(grouped.get(s.id, []),
                                 key=lambda h: h.distance_pct)]}
                for s in registry.for_timeframe(interval)],
        }

    # --- the chart --------------------------------------------------------- #

    # A ceiling on one request, not a display preference. Hourly bars run ~6.5
    # to a session, so 1000 is about three years - past any window worth
    # reading and far enough short of the full history that one request cannot
    # ask the server to serialise a decade.
    MAX_CHART_BARS = 1000

    def chart(self, symbol: str, timeframe: str, bars: int = 300) -> dict:
        """Candles for one symbol with the levels a scanner would have read.

        Deliberately NOT a second opinion. The averages come from
        `levels.rolling_sma` and the CPRs from `levels.level_series`, which are
        the same functions the scanners use - so a chart drawn here and a row
        on the board cannot disagree about where a level was. See the note on
        `level_series` for why the bulk form exists and the test that pins it.

        `None` survives into the payload rather than being dropped. A symbol
        with 150 bars has no 200 SMA, every scanner refuses on that basis, and
        the chart should show the line beginning late rather than starting
        confidently at a number it invented.
        """
        board = self.board_of(interval_of(timeframe))
        source, universe = self._inputs(board)

        # The same reader the tick used, so the chart's right edge is the bar
        # the board was computed from rather than the newest SETTLED one.
        #
        # Found by looking at the picture: the row said SUNPHARMA was judged
        # on 2026-12-23 10:15 and the chart ended at 2026-12-22 15:15, a full
        # session behind, because the settled cache does not carry today and
        # `runner` overlays the live store on top of it. Reading the raw cache
        # here made the chart quietly a day stale on every intraday board.
        #
        # It does NOT fetch. `_fetch_today` is the tick's job; this reads what
        # that already wrote, so opening a chart costs no network and cannot
        # race the scheduler. `TickReader` also derives weekly and monthly
        # from the overlaid daily series, which is what makes the weekly
        # board's CPRs match too.
        cache = (source if board.is_forex
                 else runner.TickReader(source,
                                        live_intervals=runner.needs(board)))

        symbol = (symbol or "").strip().upper()
        if symbol not in set(universe):
            raise KeyError(
                f"{symbol!r} is not in the scanned universe for the "
                f"{LABELS.get(board.id, board.id)} board; it has "
                f"{len(universe)} symbols")

        count = max(1, min(int(bars), self.MAX_CHART_BARS))
        series = cache.read(symbol, board.interval) or []

        # End where the BOARD ends, not at the newest bar on disk.
        #
        # Every scanner in the registry is CLOSED mode, so a board is computed
        # from the last completed candle. Drawing the forming one past it puts
        # a candle on the chart that no scanner has judged, and invites
        # reading a level cross that has not happened - the single most
        # expensive mistake available in this toolchain. Same `choose` the
        # runner uses, so "where the board ends" has one definition.
        chosen, _ = choose(series, board.interval, datetime.now(IST),
                           forming=False, market=board.market)
        if chosen is not None:
            cut = next((k for k, b in enumerate(series)
                        if b.ts == chosen.ts), len(series) - 1)
            series = series[:cut + 1]
        window = series[-count:]
        periods = registry.sma_periods_for(board.id)

        # Each average is computed over the history BEHIND its bar, not over
        # the window - a 200 SMA on the first bar shown still reads the 200
        # bars before it, exactly as `levels.at_index` does.
        #
        # Handed exactly `p` bars rather than the whole prefix. `rolling_sma`
        # averages its last `p` and refuses a short list, so the answer is
        # identical either way - but the prefix form copies the entire history
        # once per bar, which on the hourly series cost 162 ms against 21 ms
        # for this. Same function, so still one definition of "the average".
        base = len(series) - len(window)
        smas = {
            str(p): [levels.rolling_sma(series[max(0, end - p):end], p)
                     for end in range(base + 1, base + len(window) + 1)]
            for p in periods
        }
        cprs = levels.level_series(cache, symbol, window)

        return {
            "symbol": symbol,
            # The board's NAME, not whatever the caller passed. `interval_of`
            # accepts either "hourly" or "60m" and the route normalises to the
            # id, so echoing the argument would send "60m" under a key the UI
            # types as a board name.
            "timeframe": LABELS.get(board.id, board.id),
            "interval": board.interval,
            "bars": [{"t": int(b.ts.timestamp()), "o": b.open, "h": b.high,
                      "l": b.low, "c": b.close, "v": b.volume}
                     for b in window],
            "smas": smas,
            "cprs": {interval: [None if c is None else
                                {"tc": c.tc, "bc": c.bc, "pivot": c.pivot}
                                for c in values]
                     for interval, values in cprs.items()},
            # Said rather than implied: an empty chart and a symbol the
            # provider has never returned look identical otherwise.
            "note": "" if window else
                    f"no {board.interval} bars cached for {symbol}",
        }

    def health(self) -> dict:
        """Is the data current and did the last tick of each timeframe work?

        Cache freshness is reported per interval because a stale cache is the
        failure that produces confident wrong answers: the arithmetic is right,
        the bar is old, and nothing raises.
        """
        now = datetime.now(IST)
        out: dict = {"now": now.isoformat(),
                     "universe": self.settings.universe,
                     "runs": self.store.last_run_per_timeframe()}
        try:
            out["symbols"] = len(self.symbols)
            cache = self.cache
            out["cache_root"] = str(cache.root)
            out["cache"] = {iv: _freshness(cache, self.symbols, iv)
                            for iv in (HOURLY, DAILY)}
        except Exception as exc:                      # noqa: BLE001
            out["cache_error"] = f"{type(exc).__name__}: {exc}"
        out["live_store"] = {iv: live.store_status(iv)
                             for iv in (HOURLY, DAILY)}
        # Imported here, not at module scope: schedule.py imports service.py.
        from .schedule import LAST_SETTLE
        out["settle"] = {
            "at": str(self.settings.settle.at) if self.settings.settle.at
                  else None,
            "intervals": list(self.settings.settle.intervals),
            "last": LAST_SETTLE.get("report"),
        }
        return out


def _scanner_dict(s: registry.Scanner) -> dict:
    return {"id": s.id, "timeframe": LABELS.get(s.timeframe, s.timeframe),
            "side": s.side.value, "label": s.label, "group": s.group,
            "mode": s.mode.value,
            "above_cprs": list(s.above_cprs), "below_cprs": list(s.below_cprs),
            "short_of_cprs": list(s.short_of_cprs),
            "above_smas": list(s.above_smas), "below_smas": list(s.below_smas),
            "narrow_cpr": s.narrow_cpr, "max_width_pct": s.max_width_pct,
            # What makes a narrow CPR panel mean a tight PERIOD - the width on
            # its own only says the close landed mid-range. The panel has to
            # say so, or a reader cannot tell why a hairline-CPR name is
            # absent.
            "max_range_rank": s.max_range_rank,
            "squeeze_cpr": s.squeeze_cpr,
            "max_cluster_pct": s.max_cluster_pct,
            # Without these two the swing-breakout panel would describe itself
            # as plain "above every CPR and SMA" and be indistinguishable from
            # the full-stack panel, which is a different and much longer list.
            "swing_breakout": s.swing_breakout,
            "min_body_frac": s.min_body_frac,
            "llcrc": s.llcrc,
            # Stated in the panel: "closed through the high" is satisfied by a
            # single tick, and a reader who knows a name retested its level
            # needs to see why it is absent.
            "min_breach_pct": s.min_breach_pct,
            "require_ll_upper_wick": s.require_ll_upper_wick,
            # Negative means the panel lists a standing state; 0 or more means
            # it lists a crossing and the reader needs telling, or a name they
            # know is above the stack will look like a missing row.
            "fresh_sessions": s.fresh_sessions}


def _freshness(cache, symbols: list[str], interval: str, probe: int = 12
               ) -> dict:
    newest = None
    missing = 0
    for symbol in symbols[:probe]:
        bars = cache.read(symbol, interval)
        if not bars:
            missing += 1
            continue
        if newest is None or bars[-1].session > newest:
            newest = bars[-1].session
    return {"newest_session": str(newest) if newest else None,
            "probed": min(probe, len(symbols)), "missing": missing}


def scanners() -> list[dict]:
    return [_scanner_dict(s) for s in registry.SCANNERS]
