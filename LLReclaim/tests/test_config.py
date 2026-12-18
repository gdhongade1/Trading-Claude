"""Config loading and the sweep-override mechanism."""

from __future__ import annotations

import pytest

from llreclaim.config import Config, apply_overrides, apply_preset

BASE = {
    "risk": {"target_r": 2.0, "stop_buffer_pct": 0.1},
    "strategy": {"pivot_strength": 3, "expiry_bars": {"ll_marked": 12}},
}


def cfg() -> Config:
    return Config(settings={k: dict(v) for k, v in BASE.items()},
                  universe={"lists": {"test": ["AAA", "BBB"]}, "default": "test"},
                  fingerprint="base00000000")


def test_dotted_get_reads_nested_values():
    c = cfg()
    assert c.get("risk.target_r") == 2.0
    assert c.get("strategy.expiry_bars.ll_marked") == 12
    assert c.get("nope.missing", "fallback") == "fallback"


def test_symbols_resolves_the_default_list():
    assert cfg().symbols() == ["AAA", "BBB"]


def test_unknown_universe_names_the_known_ones():
    with pytest.raises(KeyError, match="test"):
        cfg().symbols("nifty9000")


# --------------------------------------------------------------------------- #
# overrides


def test_override_replaces_a_scalar():
    c = apply_overrides(cfg(), ["risk.target_r=1.5"])
    assert c.get("risk.target_r") == 1.5


def test_override_parses_types_the_way_yaml_does():
    c = apply_overrides(cfg(), [
        "strategy.pivot_strength=2",
        "strategy.allow_overnight_carry=true",
        "risk.target_r=3.5",
    ])
    assert c.get("strategy.pivot_strength") == 2
    assert c.get("strategy.allow_overnight_carry") is True
    assert c.get("risk.target_r") == 3.5


def test_override_reaches_nested_sections():
    c = apply_overrides(cfg(), ["strategy.expiry_bars.ll_marked=4"])
    assert c.get("strategy.expiry_bars.ll_marked") == 4


def test_override_does_not_mutate_the_original():
    original = cfg()
    apply_overrides(original, ["risk.target_r=99"])
    assert original.get("risk.target_r") == 2.0


def test_override_changes_the_fingerprint():
    """A swept run must not claim the same identity as the base config."""
    base = cfg()
    swept = apply_overrides(base, ["risk.target_r=1.5"])
    assert swept.fingerprint != base.fingerprint
    assert swept.overrides == ["risk.target_r=1.5"]


def test_same_overrides_give_the_same_fingerprint_in_any_order():
    a = apply_overrides(cfg(), ["risk.target_r=1.5", "strategy.pivot_strength=2"])
    b = apply_overrides(cfg(), ["strategy.pivot_strength=2", "risk.target_r=1.5"])
    assert a.fingerprint == b.fingerprint


def test_empty_overrides_return_the_config_untouched():
    base = cfg()
    assert apply_overrides(base, None) is base
    assert apply_overrides(base, []) is base


# --------------------------------------------------------------------------- #
# presets


def preset_cfg() -> Config:
    c = cfg()
    c.settings["presets"] = {
        "daily": {
            "strategy.allow_overnight_carry": True,
            "session.squareoff_bar_open": None,
            "costs.profile": "delivery",
            "risk.target_r": 2.0,
        },
    }
    return c


def test_preset_applies_its_whole_bundle():
    c = apply_preset(preset_cfg(), "daily")
    assert c.get("strategy.allow_overnight_carry") is True
    assert c.get("session.squareoff_bar_open") is None
    assert c.get("costs.profile") == "delivery"
    assert c.preset == "daily"


def test_explicit_set_wins_over_the_preset():
    """A preset is a starting point, not a lock."""
    c = apply_overrides(apply_preset(preset_cfg(), "daily"), ["risk.target_r=3.0"])
    assert c.get("risk.target_r") == 3.0
    assert c.get("costs.profile") == "delivery"   # rest of the bundle intact
    assert c.preset == "daily"


def test_no_preset_is_a_passthrough():
    base = preset_cfg()
    assert apply_preset(base, None) is base


def test_unknown_preset_is_rejected():
    with pytest.raises(ValueError, match="Unknown preset"):
        apply_preset(preset_cfg(), "weekly")


def test_malformed_override_is_rejected():
    with pytest.raises(ValueError, match="dotted.key=value"):
        apply_overrides(cfg(), ["risk.target_r"])


def test_override_through_a_scalar_is_rejected():
    with pytest.raises(ValueError, match="not a section"):
        apply_overrides(cfg(), ["risk.target_r.nested=1"])
