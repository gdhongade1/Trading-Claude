"""Console + rotating file logging."""

from __future__ import annotations

import logging
from datetime import datetime

from .paths import ensure_dir

_CONFIGURED = False


def setup_logging(verbose: bool = False, quiet: bool = False) -> logging.Logger:
    global _CONFIGURED
    logger = logging.getLogger("bulkdeals")
    if _CONFIGURED:
        return logger

    logger.setLevel(logging.DEBUG)
    logger.propagate = False

    console = logging.StreamHandler()
    console.setLevel(logging.WARNING if quiet else (logging.DEBUG if verbose else logging.INFO))
    console.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(console)

    log_dir = ensure_dir("logs")
    fh = logging.FileHandler(log_dir / f"bulkdeals-{datetime.now():%Y%m}.log", encoding="utf-8")
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s"))
    logger.addHandler(fh)

    _CONFIGURED = True
    return logger


def get_logger(name: str = "bulkdeals") -> logging.Logger:
    return logging.getLogger(name if name.startswith("bulkdeals") else f"bulkdeals.{name}")
