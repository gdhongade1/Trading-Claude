"""Timeframe aliases and the preset each one needs.

The preset pairing is the part worth testing. settings.yaml warns that a
holding-period setting fails *quietly*: a weekly run under the daily preset
keeps the daily 15% risk cap, silently refuses most weekly setups, and reports
a small biased sample as though it were the strategy. These tests pin the
pairing that prevents it.
"""

from __future__ import annotations

import pytest

from llreclaim.bars import (
    BARS_PER_YEAR,
    PRESET_FOR_INTERVAL,
    normalize_interval,
    preset_for,
)


@pytest.mark.parametrize("given,want", [
    ("D", "1d"), ("d", "1d"), ("day", "1d"), ("daily", "1d"),
    ("W", "1wk"), ("w", "1wk"), ("week", "1wk"), ("weekly", "1wk"),
    ("M", "1mo"), ("m", "1mo"), ("month", "1mo"), ("monthly", "1mo"),
])
def test_short_names_resolve(given, want):
    assert normalize_interval(given) == want


@pytest.mark.parametrize("given", ["1d", "1wk", "1mo", "5m", "15m", "60m", "3m"])
def test_canonical_names_pass_through(given):
    assert normalize_interval(given) == given


def test_minute_timeframes_are_not_mistaken_for_months():
    """'m' alone means monthly; minutes always carry their number."""
    assert normalize_interval("m") == "1mo"
    for minutes in ("3m", "5m", "15m", "30m", "60m"):
        assert normalize_interval(minutes) == minutes


def test_whitespace_and_case_tolerated():
    assert normalize_interval("  W  ") == "1wk"
    assert normalize_interval("WeEkLy") == "1wk"


def test_unknown_intervals_are_passed_through_not_rejected():
    """The cache and the data source are the right places to complain."""
    assert normalize_interval("7h") == "7h"
    assert normalize_interval("") == ""


def test_each_timeframe_gets_its_own_preset():
    assert preset_for("1d") == "daily"
    assert preset_for("1wk") == "weekly"
    assert preset_for("1mo") == "monthly"


def test_explicit_preset_always_wins():
    """Auto-selection is a default, not a lock."""
    assert preset_for("1wk", "intraday") == "intraday"
    assert preset_for("1mo", "daily") == "daily"


def test_intraday_timeframes_get_no_automatic_preset():
    """15m has no single right holding period, so it must stay a choice."""
    for iv in ("5m", "15m", "60m", "3m"):
        assert preset_for(iv) is None


def test_preset_map_covers_every_bars_per_year_entry():
    """The two tables describe the same timeframes and must not drift."""
    assert set(PRESET_FOR_INTERVAL) == set(BARS_PER_YEAR)


def test_bars_per_year_is_ordered_by_timeframe():
    assert BARS_PER_YEAR["1d"] > BARS_PER_YEAR["1wk"] > BARS_PER_YEAR["1mo"]


def test_configured_presets_exist_in_settings():
    """Every auto-selected preset must actually be defined, or a W run raises."""
    from llreclaim.config import load_config
    defined = load_config().get("presets") or {}
    for interval, name in PRESET_FOR_INTERVAL.items():
        assert name in defined, f"{interval} -> '{name}' is not in settings.yaml"


def test_higher_timeframe_presets_widen_the_risk_cap():
    """A weekly LL low sits further below entry than a daily one.

    Measured stop distance for this pattern: daily p90 10.5%, weekly 24.5%,
    monthly 59.6%. If these caps ever invert, higher-timeframe runs silently
    reject their own setups.
    """
    from llreclaim.config import apply_preset, load_config

    caps = {}
    for name in ("daily", "weekly", "monthly"):
        cfg = apply_preset(load_config(), name)
        caps[name] = float(cfg.get("risk.max_risk_pct"))
    assert caps["daily"] < caps["weekly"] < caps["monthly"]


def test_higher_timeframe_presets_disable_sr_levels():
    """The S/R book is built from daily+weekly pivots, which are not ABOVE
    a weekly or monthly execution timeframe."""
    from llreclaim.config import apply_preset, load_config

    for name in ("weekly", "monthly"):
        cfg = apply_preset(load_config(), name)
        assert cfg.get("levels.enabled") is False, name
