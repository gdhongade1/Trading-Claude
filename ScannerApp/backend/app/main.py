"""FastAPI assembly: wire the service, start the clock, serve the API.

Run with:
    cd ScannerApp/backend && uvicorn app.main:app --reload

The scheduler lives in this process rather than a separate worker. One process
means one in-memory bar cache and one lock, which is what stops a manual POST
and a scheduled tick from fetching the same symbols twice. The cost is that the
clock stops when the API does — acceptable, because a scan nobody can read is
not worth running.
"""

from __future__ import annotations

import logging
import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from . import api, config, schedule
from .service import Service

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-7s %(name)-9s %(message)s",
    datefmt="%H:%M:%S")
log = logging.getLogger("main")

# The Vite dev server. Narrow rather than "*": this API reports a trading
# watchlist, and there is no reason for any other origin to read it.
DEV_ORIGINS = ["http://localhost:5173", "http://127.0.0.1:5173"]


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = config.settings()
    service = Service(settings=settings)
    api.use(service)
    app.state.service = service

    sched = schedule.build(service, settings)
    sched.start()
    app.state.scheduler = sched
    log.info("scheduled ticks:")
    for line in schedule.describe(sched):
        log.info(line)

    # In a thread: a scan takes ~30s for the full F&O universe and must not
    # hold up the server coming up, or the UI would be unreachable during
    # exactly the window someone restarted it to look at. `startup_tick`
    # decides for itself whether to run at all.
    threading.Thread(
        target=schedule.startup_tick, args=(service, settings),
        name="startup-tick", daemon=True).start()

    try:
        yield
    finally:
        sched.shutdown(wait=False)
        removed = service.store.prune(settings.keep_days)
        if removed:
            log.info("pruned %d runs older than %d days", removed,
                     settings.keep_days)


app = FastAPI(title="Scanner", version="0.1.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=DEV_ORIGINS,
                   allow_methods=["GET", "POST"], allow_headers=["*"])
app.include_router(api.router)


@app.get("/")
def root() -> dict:
    return {"service": "scanner", "api": "/api", "docs": "/docs"}
