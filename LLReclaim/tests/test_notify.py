"""Alert composition, de-duplication and provider wiring.

No test here touches the network. Providers are checked for their
configuration contract and their failure messages; the one thing that must
never happen by accident — an actual send — is impossible in this file.
"""

from __future__ import annotations

from datetime import date, datetime

import pytest

from llreclaim.bars import IST
from llreclaim.engine.states import SetupState
from llreclaim.notify.compose import compose, signal_keys
from llreclaim.notify.providers import (
    PROVIDER_NAMES,
    CallMeBotNotifier,
    ConsoleNotifier,
    TwilioWhatsAppNotifier,
    build_notifier,
)
from llreclaim.notify.sentlog import SentLog
from llreclaim.scan import LiveSetup, ScanResult


def live(symbol, state=SetupState.RETESTED, strength=0, swept=False, dist=0.5):
    return LiveSetup(
        symbol=symbol, state=state,
        ll_ts=datetime(2026, 11, 4, 0, 0, tzinfo=IST),
        trigger_level=426.9, invalidation_level=393.4, last_close=425.45,
        bars_in_state=1, swept=swept, distance_pct=dist,
        level_strength=strength)


def fired(symbol, strength=0, swept=False):
    return {"symbol": symbol, "triggered": "2026-11-19 00:00",
            "trigger": 4059.0, "stop": 3902.1, "swept": swept,
            "level_strength": strength}


def result(**kw) -> ScanResult:
    r = ScanResult(interval="1d", trend_filter="weekly_daily")
    r.fired = kw.get("fired", [])
    r.live = kw.get("live", [])
    r.symbols_scanned = 200
    return r


# --------------------------------------------------------------------------- #
# composition


def test_nothing_actionable_produces_no_message():
    """Silence beats a daily 'nothing today', which trains you to ignore it."""
    assert compose(result()) == ""
    assert compose(result(live=[live("X", state=SetupState.BREACHED)])) == ""


def test_triggered_setups_lead_the_message():
    msg = compose(result(fired=[fired("CUMMINSIND")]), as_of=date(2026, 11, 20))
    assert "TRIGGERED (1)" in msg
    assert "CUMMINSIND" in msg
    assert "entry next open" in msg


def test_every_number_a_decision_needs_is_on_the_line():
    msg = compose(result(fired=[fired("ACME", strength=9, swept=True)]))
    line = next(x for x in msg.splitlines() if "ACME" in x)
    assert "4059" in line           # entry trigger
    assert "3902.1" in line         # stop
    assert "risk" in line           # how much that stop costs
    assert "S/R×9" in line
    assert "swept" in line


def test_close_to_trigger_section_shows_the_level_to_watch():
    msg = compose(result(live=[live("HINDCOPPER", strength=3, dist=0.34)]))
    line = next(x for x in msg.splitlines() if "HINDCOPPER" in x)
    assert "close >426.9" in line
    assert "+0.34%" in line
    assert "S/R×3" in line


def test_building_setups_are_counted_not_listed():
    msg = compose(result(fired=[fired("A")],
                         live=[live(f"S{i}", state=SetupState.PIVOT_MARKED)
                               for i in range(7)]))
    assert "7 more setups building" in msg
    assert "S3" not in msg


def test_long_lists_are_truncated_explicitly():
    msg = compose(result(fired=[fired(f"SYM{i}") for i in range(20)]), max_rows=5)
    assert "…and 15 more" in msg
    assert msg.count("entry ~") == 5


def test_message_is_stamped_with_the_bar_session_not_the_wall_clock():
    """They differ over a weekend, and while today's candle is still open."""
    res = result(fired=[fired("A")])
    res.last_bar = datetime(2026, 11, 19, 0, 0, tzinfo=IST)
    msg = compose(res, as_of=date(2026, 11, 23))
    assert "19 Nov 2026" in msg
    assert "23 Nov" not in msg


def test_an_unfinished_candle_is_flagged():
    """A signal from a forming bar can vanish before the close."""
    res = result(fired=[fired("A")])
    res.last_bar = datetime(2026, 11, 20, 0, 0, tzinfo=IST)
    msg = compose(res, as_of=date(2026, 11, 20))
    assert "still be forming" in msg


def test_a_settled_candle_is_not_flagged():
    res = result(fired=[fired("A")])
    res.last_bar = datetime(2026, 11, 19, 0, 0, tzinfo=IST)
    assert "still be forming" not in compose(res, as_of=date(2026, 11, 20))


def test_message_carries_a_disclaimer():
    assert "Not advice" in compose(result(fired=[fired("A")]))


# --------------------------------------------------------------------------- #
# de-duplication


def test_a_setup_is_announced_once_not_every_morning(tmp_path):
    """The failure that makes alerts stop being read."""
    res = result(live=[live("HINDCOPPER")])
    keys = signal_keys(res)
    log = SentLog(tmp_path / "sent.json")

    assert log.unsent(keys) == keys
    log.record(keys)
    assert log.unsent(keys) == []


def test_keys_are_content_based_not_date_based():
    """Same setup, scanned on a later day, must not re-fire."""
    res = result(live=[live("HINDCOPPER")])
    assert signal_keys(res, as_of=date(2026, 11, 20)) == \
           signal_keys(res, as_of=date(2026, 11, 25))


def test_a_state_change_is_news_again():
    retested = signal_keys(result(live=[live("X", state=SetupState.RETESTED)]))
    triggered = signal_keys(result(fired=[fired("X")]))
    assert retested != triggered


def test_sent_log_survives_a_restart(tmp_path):
    path = tmp_path / "sent.json"
    SentLog(path).record(["fired:ACME:2026-11-19 00:00"])
    assert SentLog(path).unsent(["fired:ACME:2026-11-19 00:00"]) == []


def test_a_corrupt_log_does_not_block_alerts(tmp_path):
    path = tmp_path / "sent.json"
    path.write_text("{ this is not json")
    log = SentLog(path)
    assert log.unsent(["k"]) == ["k"]       # worst case is one repeat


def test_old_entries_are_pruned(tmp_path):
    log = SentLog(tmp_path / "sent.json", retention_days=30)
    log.record(["old"], when=date(2020, 1, 1))
    assert len(log) == 0


# --------------------------------------------------------------------------- #
# providers


def test_console_is_always_available():
    ok, why = ConsoleNotifier().available()
    assert ok and why == ""


def test_factory_knows_every_provider():
    for name in PROVIDER_NAMES:
        assert build_notifier(name).name == name


def test_unknown_provider_is_rejected():
    with pytest.raises(ValueError, match="Unknown notifier"):
        build_notifier("telegram")


def test_callmebot_names_the_missing_variables(monkeypatch):
    monkeypatch.delenv("CALLMEBOT_PHONE", raising=False)
    monkeypatch.delenv("CALLMEBOT_APIKEY", raising=False)
    ok, why = CallMeBotNotifier().available()
    assert not ok
    assert "CALLMEBOT_PHONE" in why and "CALLMEBOT_APIKEY" in why


def test_callmebot_requires_a_country_code(monkeypatch):
    monkeypatch.setenv("CALLMEBOT_PHONE", "9876543210")
    monkeypatch.setenv("CALLMEBOT_APIKEY", "123456")
    ok, why = CallMeBotNotifier().available()
    assert not ok
    assert "country code" in why


def test_twilio_names_the_missing_variables(monkeypatch):
    for v in ("TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN",
              "TWILIO_WHATSAPP_FROM", "TWILIO_WHATSAPP_TO"):
        monkeypatch.delenv(v, raising=False)
    ok, why = TwilioWhatsAppNotifier().available()
    assert not ok
    for v in ("TWILIO_ACCOUNT_SID", "TWILIO_WHATSAPP_TO"):
        assert v in why


def test_an_unconfigured_provider_refuses_to_send_rather_than_crashing(monkeypatch):
    monkeypatch.delenv("CALLMEBOT_PHONE", raising=False)
    monkeypatch.delenv("CALLMEBOT_APIKEY", raising=False)
    res = CallMeBotNotifier().send("hello")
    assert not res.ok
    assert "CALLMEBOT_PHONE" in res.detail


def test_credentials_are_read_from_the_environment_only():
    """settings.yaml is in git, so nothing may read secrets from config."""
    from pathlib import Path
    cfg = Path(__file__).resolve().parent.parent / "config" / "settings.yaml"
    text = cfg.read_text().lower()
    for token in ("apikey", "auth_token", "account_sid", "whatsapp:+"):
        assert token not in text, f"{token} must not appear in committed config"
