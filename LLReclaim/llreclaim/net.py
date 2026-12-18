"""Shared HTTPS helper.

The python.org macOS build ships without a usable system trust store, so a
plain urlopen fails with CERTIFICATE_VERIFY_FAILED even where curl works.
certifi (already present via yfinance) supplies the roots. Verification is
never disabled.
"""

from __future__ import annotations

import ssl
import urllib.error
import urllib.parse
import urllib.request
from functools import lru_cache


@lru_cache(maxsize=1)
def ssl_context() -> ssl.SSLContext:
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


def post_form(url: str, fields: dict, headers: dict | None = None,
              timeout: int = 20) -> tuple[int, str]:
    """POST an urlencoded form. Returns (status, body)."""
    data = urllib.parse.urlencode(fields).encode()
    req = urllib.request.Request(url, data=data, headers=headers or {})
    with urllib.request.urlopen(req, timeout=timeout, context=ssl_context()) as r:
        return r.status, r.read().decode("utf-8", errors="replace")


def get(url: str, params: dict | None = None, timeout: int = 20) -> tuple[int, str]:
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url)
    with urllib.request.urlopen(req, timeout=timeout, context=ssl_context()) as r:
        return r.status, r.read().decode("utf-8", errors="replace")
