"""RSI and SMA correctness.

The RSI test checks against Wilder's own published worked example rather than
against another implementation of the same formula. That is the point: a
self-consistent RSI that disagrees with every charting package is worse than
useless here, because the thresholds in settings.yaml were chosen by reading
charts drawn by those packages.
"""

from __future__ import annotations

import pytest

from llreclaim.bars import IST, Bar
from llreclaim.indicators.momentum import Rsi
from llreclaim.indicators.trend import Sma

from datetime import datetime, timedelta

# Wilder's canonical 14-period RSI example, as reproduced by StockCharts.
CLOSES = [
    44.3389, 44.0902, 44.1497, 43.6124, 44.3278, 44.8264, 45.0955, 45.4245,
    45.8433, 46.0826, 45.8931, 46.0328, 45.6140, 46.2820, 46.2820, 46.0028,
    46.0328, 46.4116, 46.2222, 45.6439, 46.2122, 46.2521, 45.7137, 46.4515,
    45.7835, 45.3548, 44.0288, 44.1783, 44.2181, 44.5672, 43.4205, 42.6628,
    43.1314,
]

# The published RSI(14) series, starting at the 15th close.
EXPECTED = [
    70.53, 66.32, 66.55, 69.41, 66.36, 57.97, 62.93, 63.26, 56.06, 62.38,
    54.71, 50.42, 39.99, 41.46, 41.87, 45.46, 37.30, 33.08, 37.77,
]


def _bars(closes: list[float]) -> list[Bar]:
    """Closes into bars. RSI reads only the close, so OHLC can be flat."""
    start = datetime(2026, 1, 5, 9, 15, tzinfo=IST)
    return [
        Bar(ts=start + timedelta(minutes=15 * i), open=c, high=c, low=c,
            close=c, volume=1000.0)
        for i, c in enumerate(closes)
    ]


def test_rsi_matches_wilders_published_series():
    rsi = Rsi(14)
    got = [rsi.update(bar) for bar in _bars(CLOSES)]

    # 14 changes need 15 closes, so the first 14 updates must be None.
    assert got[:14] == [None] * 14
    produced = [v for v in got if v is not None]
    assert len(produced) == len(EXPECTED)
    for actual, expected in zip(produced, EXPECTED, strict=True):
        assert actual == pytest.approx(expected, abs=0.01)


def test_rsi_is_not_ready_during_warmup():
    rsi = Rsi(14)
    bars = _bars(CLOSES)
    for bar in bars[:14]:
        assert rsi.update(bar) is None
        assert not rsi.ready
    assert rsi.update(bars[14]) is not None
    assert rsi.ready


def test_rsi_period_one_is_binary():
    """A 1-period RSI has no smoothing: every up bar is 100, every down 0."""
    rsi = Rsi(1)
    values = [rsi.update(b) for b in _bars([10.0, 11.0, 12.0, 9.0, 8.0, 15.0])]
    assert values[1:] == [100.0, 100.0, 0.0, 0.0, 100.0]


def test_rsi_all_gains_is_100_not_a_zero_division():
    """avg_loss == 0 makes RS infinite; the limit is 100, not a crash."""
    rsi = Rsi(3)
    values = [rsi.update(b) for b in _bars([10.0, 11.0, 12.0, 13.0, 14.0])]
    assert values[-1] == 100.0


def test_rsi_flat_series_is_50():
    """No movement is neither overbought nor oversold."""
    rsi = Rsi(3)
    values = [rsi.update(b) for b in _bars([10.0] * 6)]
    assert values[-1] == 50.0


def test_rsi_all_losses_is_zero():
    rsi = Rsi(3)
    values = [rsi.update(b) for b in _bars([20.0, 19.0, 18.0, 17.0, 16.0])]
    assert values[-1] == 0.0


def test_rsi_reset_returns_to_warmup():
    rsi = Rsi(14)
    for bar in _bars(CLOSES):
        rsi.update(bar)
    assert rsi.ready
    rsi.reset()
    assert not rsi.ready
    assert rsi.value is None
    # And it rebuilds the identical series afterwards.
    again = [v for v in (rsi.update(b) for b in _bars(CLOSES)) if v is not None]
    assert again[0] == pytest.approx(EXPECTED[0], abs=0.01)


def test_rsi_rejects_bad_period():
    with pytest.raises(ValueError, match="must be >= 1"):
        Rsi(0)


# --------------------------------------------------------------------------- #
# SMA


def test_sma_is_none_until_the_window_fills():
    sma = Sma(3)
    assert sma.update(10.0) is None
    assert sma.update(20.0) is None
    assert not sma.ready
    assert sma.update(30.0) == pytest.approx(20.0)
    assert sma.ready


def test_sma_rolls_the_window():
    sma = Sma(3)
    for x in (10.0, 20.0, 30.0):
        sma.update(x)
    # Oldest value drops out rather than accumulating.
    assert sma.update(40.0) == pytest.approx(30.0)      # mean(20, 30, 40)
    assert sma.update(50.0) == pytest.approx(40.0)      # mean(30, 40, 50)


def test_sma_does_not_drift_over_a_long_series():
    """The running sum must not accumulate float error into a wrong average."""
    sma = Sma(50)
    for i in range(5000):
        sma.update(float(i % 7))
    expected = sum(float(i % 7) for i in range(4950, 5000)) / 50
    assert sma.value == pytest.approx(expected, abs=1e-9)


def test_sma_period_one_is_the_value_itself():
    sma = Sma(1)
    assert sma.update(42.0) == 42.0


def test_sma_reset():
    sma = Sma(2)
    sma.update(10.0)
    sma.update(20.0)
    sma.reset()
    assert sma.value is None
    assert not sma.ready
    assert sma.update(5.0) is None


def test_sma_rejects_bad_period():
    with pytest.raises(ValueError, match="must be >= 1"):
        Sma(0)
