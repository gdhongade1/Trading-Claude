"""REST. Thin by design — `service.py` does the work.

Every board response carries which bar it was computed from and whether that
bar had closed, because a scanner result without that is not interpretable:
"NMDC is above its weekly TC" is a different claim about the 12:15 candle that
has closed than about the 13:15 one still being built. The UI renders it, and
`/api/scans/latest` refuses to omit it.
"""

from __future__ import annotations

import logging
from datetime import datetime

from fastapi import APIRouter, HTTPException, Query

from . import config, service
from .service import Service
from .session import IST

log = logging.getLogger("api")

router = APIRouter(prefix="/api")
_service: Service | None = None


def use(svc: Service) -> None:
    """Install the service the routes call. Set at startup, swapped in tests."""
    global _service
    _service = svc


def current() -> Service:
    global _service
    if _service is None:
        _service = Service()
    return _service


def _interval(timeframe: str) -> str:
    try:
        return service.interval_of(timeframe)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/scanners")
def scanners() -> dict:
    """The registry, so the UI builds its sections from one definition."""
    return {"scanners": service.scanners()}


@router.get("/universes")
def universes() -> dict:
    """The filter options and which one the UI should select on load."""
    return {"universes": list(config.offered()),
            "default": config.settings().universe,
            "scanned": len(current().symbols)}


@router.get("/scans/latest")
def latest(timeframe: str = Query("hourly"),
           universe: str | None = Query(None)) -> dict:
    """One board. `universe` filters the rows; it never triggers a rescan.

    An unknown name is a 400 naming what does exist, rather than an empty
    board — an empty board is indistinguishable from a quiet market, and this
    is the one case where the app knows the difference.
    """
    try:
        return current().board(_interval(timeframe), universe)
    except KeyError as exc:
        raise HTTPException(status_code=400, detail=str(exc).strip('"')) from exc


@router.get("/scans/runs")
def runs(timeframe: str | None = None, limit: int = Query(50, ge=1, le=500)
         ) -> dict:
    iv = _interval(timeframe) if timeframe else None
    return {"runs": [r.as_dict() for r in current().store.runs(iv, limit)]}


@router.get("/scans/history")
def history(symbol: str = Query(..., min_length=1),
            limit: int = Query(200, ge=1, le=2000)) -> dict:
    """Every appearance of one name.

    The question worth asking of a watchlist: a symbol on four consecutive
    ticks is a different proposition from one that qualified once on a bar that
    has since been taken back.
    """
    rows = current().store.history(symbol, limit)
    return {"symbol": symbol.upper(), "appearances": len(rows), "rows": rows}


@router.get("/chart")
def chart(symbol: str = Query(..., min_length=1),
          timeframe: str = Query("hourly"),
          bars: int = Query(300, ge=1, le=Service.MAX_CHART_BARS)) -> dict:
    """Candles for one symbol with the levels a scanner would have read.

    The point is that these are not a second opinion: the averages and CPRs
    come from the same functions the board does, so the picture explains the
    row rather than competing with it.

    An unknown symbol is a 400 for the same reason an unknown universe is —
    an empty chart and a name the provider has never returned look identical,
    and here the app knows which it is.
    """
    try:
        return current().chart(symbol, _interval(timeframe), bars)
    except KeyError as exc:
        raise HTTPException(status_code=400, detail=str(exc).strip('"')) from exc


@router.get("/terminal")
def terminal() -> dict:
    """Where the Trade button points, and whether to show it at all.

    Served rather than compiled into the bundle so that pointing at a
    different broker is a config edit, not a frontend change - including the
    deep-link, which is `?symbol=<ticker>&interval=<code>` for tradingcharts
    and may be anything or nothing for the next one.
    """
    t = config.settings().terminal
    return {"enabled": t.enabled, "url": t.url, "name": t.name,
            "symbol_param": t.symbol_param,
            "interval_param": t.interval_param,
            "intervals": dict(t.intervals)}


@router.get("/health")
def health() -> dict:
    return current().health()


@router.post("/scans/run")
def run_now(timeframe: str = Query("hourly"),
            fetch_live: bool = Query(True)) -> dict:
    """Fire a tick now.

    `fetch_live=false` scans the settled cache only — useful after the close,
    or on a machine without network, to check the app against the CLI without a
    fetch in the way.
    """
    iv = _interval(timeframe)
    try:
        result = current().tick(iv, datetime.now(IST), fetch_live=fetch_live)
    except Exception as exc:                          # noqa: BLE001
        log.exception("manual %s tick failed", iv)
        raise HTTPException(status_code=500,
                            detail=f"{type(exc).__name__}: {exc}") from exc
    return result.as_dict()
