"""The notification seam.

One interface, several transports. The scanner builds a message and hands it
to whatever notifier is configured; it knows nothing about WhatsApp, and
swapping Twilio for Telegram touches one factory.

CREDENTIALS NEVER LIVE IN CONFIG. settings.yaml is committed to git, so every
provider reads its secrets from the environment and says plainly which
variable is missing rather than failing with a opaque 401.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@dataclass(frozen=True)
class SendResult:
    ok: bool
    detail: str = ""


@runtime_checkable
class INotifier(Protocol):
    name: str

    def available(self) -> tuple[bool, str]:
        """(ready, why not). Checked before sending so setup errors surface
        as instructions rather than stack traces."""
        ...

    def send(self, text: str) -> SendResult:
        ...
