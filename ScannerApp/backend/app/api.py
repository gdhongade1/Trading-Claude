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
