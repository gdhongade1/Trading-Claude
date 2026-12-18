"""WhatsApp transports, plus a console default that always works.

Three routes, in increasing order of setup effort:

  console     prints the message. The default, and what a dry run uses.
  callmebot   one HTTPS GET. Free, no account, ~2 minutes to set up, but a
              third party relays (and therefore sees) every message.
  twilio      proper API with delivery receipts. Needs an account; the free
              sandbox requires re-joining every 72 hours, a paid sender does
              not. Nothing but Twilio sees the content.

Pick on how much you mind a third party reading a stock watchlist. For a
personal signal list either is defensible; for anything you would not post
publicly, use Twilio.
"""

from __future__ import annotations

import base64
import os
import urllib.error

from ..logging_setup import get_logger
from ..net import get as http_get
from ..net import post_form
from .base import SendResult

log = get_logger("notify")


class ConsoleNotifier:
    """Prints. Always available, sends nothing anywhere."""

    name = "console"

    def available(self) -> tuple[bool, str]:
        return True, ""

    def send(self, text: str) -> SendResult:
        print(text)
        return SendResult(True, "printed to console")


class CallMeBotNotifier:
    """Free WhatsApp relay. One GET, no SDK.

    Setup, once:
      1. Save +34 644 51 95 23 to your contacts as "CallMeBot".
      2. WhatsApp it:  I allow callmebot to send me messages
      3. It replies with an API key.
      4. export CALLMEBOT_PHONE='+9198XXXXXXXX'
         export CALLMEBOT_APIKEY='123456'

    The relay sees your message text. That is the price of the convenience.
    """

    name = "callmebot"
    ENDPOINT = "https://api.callmebot.com/whatsapp.php"

    def __init__(self) -> None:
        self.phone = os.environ.get("CALLMEBOT_PHONE", "").strip()
        self.apikey = os.environ.get("CALLMEBOT_APIKEY", "").strip()

    def available(self) -> tuple[bool, str]:
        missing = [n for n, v in (("CALLMEBOT_PHONE", self.phone),
                                  ("CALLMEBOT_APIKEY", self.apikey)) if not v]
        if missing:
            return False, f"set {' and '.join(missing)} in your environment"
        if not self.phone.startswith("+"):
            return False, "CALLMEBOT_PHONE must include the country code, e.g. +9198..."
        return True, ""

    def send(self, text: str) -> SendResult:
        ok, why = self.available()
        if not ok:
            return SendResult(False, why)
        try:
            status, body = http_get(self.ENDPOINT, {
                "phone": self.phone, "apikey": self.apikey, "text": text})
        except (urllib.error.URLError, OSError) as exc:
            return SendResult(False, f"network error: {exc}")
        return SendResult(200 <= status < 300, f"HTTP {status}: {body[:200]}")


class TwilioWhatsAppNotifier:
    """Twilio's WhatsApp API. Delivery receipts, no third-party relay.

    Setup, once:
      export TWILIO_ACCOUNT_SID='ACxxxxxxxx'
      export TWILIO_AUTH_TOKEN='xxxxxxxx'
      export TWILIO_WHATSAPP_FROM='whatsapp:+14155238886'   # sandbox number
      export TWILIO_WHATSAPP_TO='whatsapp:+9198XXXXXXXX'

    On the free sandbox you must re-send the join code every 72 hours or
    messages silently stop arriving — the API still returns success. A paid
    sender removes that.
    """

    name = "twilio"

    def __init__(self) -> None:
        self.sid = os.environ.get("TWILIO_ACCOUNT_SID", "").strip()
        self.token = os.environ.get("TWILIO_AUTH_TOKEN", "").strip()
        self.sender = os.environ.get("TWILIO_WHATSAPP_FROM", "").strip()
        self.to = os.environ.get("TWILIO_WHATSAPP_TO", "").strip()

    def available(self) -> tuple[bool, str]:
        missing = [n for n, v in (("TWILIO_ACCOUNT_SID", self.sid),
                                  ("TWILIO_AUTH_TOKEN", self.token),
                                  ("TWILIO_WHATSAPP_FROM", self.sender),
                                  ("TWILIO_WHATSAPP_TO", self.to)) if not v]
        if missing:
            return False, f"set {', '.join(missing)} in your environment"
        return True, ""

    def send(self, text: str) -> SendResult:
        ok, why = self.available()
        if not ok:
            return SendResult(False, why)

        url = f"https://api.twilio.com/2010-04-01/Accounts/{self.sid}/Messages.json"
        auth = base64.b64encode(f"{self.sid}:{self.token}".encode()).decode()
        try:
            status, body = post_form(
                url,
                {"From": self.sender, "To": self.to, "Body": text},
                {"Authorization": f"Basic {auth}",
                 "Content-Type": "application/x-www-form-urlencoded"},
            )
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:200]
            return SendResult(False, f"HTTP {exc.code}: {detail}")
        except (urllib.error.URLError, OSError) as exc:
            return SendResult(False, f"network error: {exc}")
        return SendResult(200 <= status < 300, f"HTTP {status}")


_PROVIDERS = {
    "console": ConsoleNotifier,
    "callmebot": CallMeBotNotifier,
    "twilio": TwilioWhatsAppNotifier,
}


def build_notifier(name: str):
    """Factory. The only place a provider name maps to a class."""
    key = (name or "console").lower()
    if key not in _PROVIDERS:
        raise ValueError(
            f"Unknown notifier '{name}'. Available: {', '.join(sorted(_PROVIDERS))}")
    return _PROVIDERS[key]()


PROVIDER_NAMES = tuple(sorted(_PROVIDERS))
