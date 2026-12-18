"""Pivot detection, and above all its confirmation lag."""

from __future__ import annotations

from llreclaim.indicators.pivots import PivotDetector, PivotKind

from .conftest import seq


def test_pivot_low_is_not_reported_before_it_is_knowable():
    """The central anti-lookahead guarantee.

    With strength 2 the pivot at index 2 cannot be known until index 4 closes.
    A detector that reports it at index 2 would let a backtest trade on a swing
    low that had not finished forming.
    """
    bars = seq([
        (100, 101, 99, 100),
        (100, 101, 97, 98),
        (98, 99, 94, 95),     # <- the pivot low
        (95, 97, 95, 96),
        (96, 98, 96, 97),     # <- only here does it become confirmable
    ])
    det = PivotDetector(strength=2)

    for i, bar in enumerate(bars[:4]):
        assert det.update(bar) == [], f"pivot leaked at index {i}"

    found = det.update(bars[4])
    lows = [p for p in found if p.kind is PivotKind.LOW]
    assert len(lows) == 1
    assert lows[0].bar.ts == bars[2].ts        # reports the PAST bar
    assert lows[0].confirmed_at.ts == bars[4].ts
    assert lows[0].price == 94


def test_flat_bottom_is_not_a_pivot():
    """Strict comparison: equal lows are chop, not structure."""
    bars = seq([
        (100, 101, 99, 100),
        (100, 101, 95, 96),
        (96, 97, 95, 96),     # equal low - ties must not count
        (96, 97, 95, 96),
        (96, 98, 97, 97),
    ])
    det = PivotDetector(strength=1)
    lows = [p for bar in bars for p in det.update(bar) if p.kind is PivotKind.LOW]
    assert lows == []


def test_detects_both_highs_and_lows():
    bars = seq([
        (100, 101, 99, 100),
        (100, 105, 99, 104),   # pivot HIGH at 105
        (104, 104, 98, 99),
        (99, 100, 95, 96),     # pivot LOW at 95
        (96, 101, 96, 100),
    ])
    det = PivotDetector(strength=1)
    found = [p for bar in bars for p in det.update(bar)]
    kinds = {(p.kind, p.price) for p in found}
    assert (PivotKind.HIGH, 105) in kinds
    assert (PivotKind.LOW, 95) in kinds


def test_detector_is_cold_until_the_window_fills():
    det = PivotDetector(strength=3)
    bars = seq([(100, 101, 99, 100)] * 6)
    for bar in bars:
        assert det.update(bar) == []
    assert not det.warm


def test_reset_clears_the_window():
    det = PivotDetector(strength=1)
    for bar in seq([(100, 101, 99, 100)] * 3):
        det.update(bar)
    assert det.warm
    det.reset()
    assert not det.warm
