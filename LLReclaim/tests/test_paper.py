"""The paper book: persistence, next-bar fills, and catching up missed days.

These cover the live path, so they lean on the behaviours a backtest can
never exercise — state carried between runs, and a gap since the last run.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pandas as pd
import pytest

from llreclaim.backtest.runner import ExitReason
from llreclaim.bars import IST
from llreclaim.config import Config
from llreclaim.paper.book import CLOSED, OPEN, PENDING, PaperBook, PaperPosition
from llreclaim.paper.trader import PaperTrader
from llreclaim.sources.cache import BarCache

from .conftest import HAPPY_PATH

# HAPPY_PATH triggers on its last bar; whatever follows is the fill and
# whatever follows that resolves the trade.
PAD = [(100.0, 101.0, 99.0, 100.0)] * 8


def write_bars(cache: BarCache, symbol: str, specs, interval="1d"):
    idx = pd.date_range("2026-01-05", periods=len(specs), freq="D",
                        tz=IST, name="ts")
    cache.merge(symbol, interval, pd.DataFrame(
        {"open": [s[0] for s in specs], "high": [s[1] for s in specs],
         "low": [s[2] for s in specs], "close": [s[3] for s in specs],
         "volume": [100000.0] * len(specs)}, index=idx))


def cfg_for(tmp_path) -> Config:
    return Config(
        settings={
            "paths": {"cache": str(tmp_path / "bars")},
            "paper": {"book": str(tmp_path / "book.json")},
            "strategy": {"pivot_strength": 1, "allow_overnight_carry": True,
                         "trend_filter": "none",
                         "expiry_bars": {"ll_marked": 30, "reclaimed": 30,
                                         "retested": 30}},
            "session": {"squareoff_bar_open": None, "entry_cutoff": None,
                        "last_bar_open": "15:15"},
            "risk": {"max_risk_pct": 50.0, "min_risk_pct": 0.0,
                     "target_r": 2.0, "stop_buffer_pct": 0.1,
                     "max_hold_bars": 0},
            "sizing": {"capital_inr": 1_000_000.0, "risk_per_trade_pct": 1.0,
                       "max_positions": 5, "max_bar_volume_pct": 100.0},
            "backtest": {"warmup_bars": 5, "min_price_inr": 0.0},
            "levels": {"enabled": False},
            "costs": {"profile": "delivery", "slippage_pct": 0.0,
                      "profiles": {"delivery": {"brokerage_pct": 0.0,
                                                "stt_buy_pct": 0.1,
                                                "stt_sell_pct": 0.1}}},
        },
        universe={"lists": {"t": ["TEST"]}, "default": "t"},
        fingerprint="paper0000")


@pytest.fixture
def setup(tmp_path):
    cache = BarCache(tmp_path / "bars")
    return cfg_for(tmp_path), cache, tmp_path


def trader(cfg, cache, tmp_path):
    return PaperTrader(cfg=cfg, cache=cache,
                       book=PaperBook.load(tmp_path / "book.json"))


# --------------------------------------------------------------------------- #
# the signal -> pending -> filled sequence


def test_a_signal_waits_for_the_next_bar_before_filling(setup):
    cfg, cache, tmp = setup
    write_bars(cache, "TEST", PAD + HAPPY_PATH)

    t = trader(cfg, cache, tmp)
    report = t.run(["TEST"], "1d", "none")

    assert report.queued == 1
    assert report.filled == 0, "nothing to fill: the next bar has not printed"
    assert len(t.book.pending()) == 1


def test_the_next_bar_fills_it_at_the_open(setup):
    cfg, cache, tmp = setup
    write_bars(cache, "TEST", PAD + HAPPY_PATH)
    trader(cfg, cache, tmp).run(["TEST"], "1d", "none")

    # The following session prints.
    write_bars(cache, "TEST", PAD + HAPPY_PATH + [(120.0, 121.0, 119.0, 120.0)])
    t = trader(cfg, cache, tmp)
    report = t.run(["TEST"], "1d", "none")

    assert report.filled == 1
    pos = t.book.open_positions()[0]
    assert pos.status == OPEN
    assert pos.raw_entry == 120.0, "filled at the next bar's OPEN"


def test_a_signal_is_never_entered_twice(setup):
    cfg, cache, tmp = setup
    write_bars(cache, "TEST", PAD + HAPPY_PATH)
    for _ in range(3):
        trader(cfg, cache, tmp).run(["TEST"], "1d", "none")

    book = PaperBook.load(tmp / "book.json")
    assert len(book.positions) == 1


# --------------------------------------------------------------------------- #
# catching up — the thing a backtest cannot test


def test_a_week_away_resolves_on_the_right_day(setup):
    """The book must not mark a missed week to the latest price.

    Run it, go away, come back: the position has to close on the day the
    stop was actually hit, not on the day you happened to look.
    """
    cfg, cache, tmp = setup
    write_bars(cache, "TEST", PAD + HAPPY_PATH)
    trader(cfg, cache, tmp).run(["TEST"], "1d", "none")

    # Fill bar, then a crash through the stop, then a week of recovery.
    tail = [(120.0, 121.0, 119.0, 120.0),       # fills here at 120
            (119.0, 120.0, 80.0, 85.0),         # stop is hit on THIS day
            (85.0, 130.0, 84.0, 129.0),
            (129.0, 140.0, 128.0, 139.0),
            (139.0, 150.0, 138.0, 149.0)]
    write_bars(cache, "TEST", PAD + HAPPY_PATH + tail)

    t = trader(cfg, cache, tmp)
    report = t.run(["TEST"], "1d", "none")

    assert report.closed == 1
    pos = t.book.closed()[0]
    assert pos.exit_reason in (ExitReason.STOP.value, ExitReason.GAP_STOP.value)
    # Closed on the crash day, not on the last bar in the file.
    assert pos.exit_ts.startswith("2026-01-23")
    assert pos.net_r < 0


def test_every_missed_bar_is_applied_once(setup):
    cfg, cache, tmp = setup
    write_bars(cache, "TEST", PAD + HAPPY_PATH)
    trader(cfg, cache, tmp).run(["TEST"], "1d", "none")

    drift = [(120.0, 121.0, 119.0, 120.0)] * 6
    write_bars(cache, "TEST", PAD + HAPPY_PATH + drift)
    t = trader(cfg, cache, tmp)
    t.run(["TEST"], "1d", "none")
    pos = t.book.open_positions()[0]
    assert pos.bars_held == 6

    # Re-running with no new bars must not advance it again.
    t2 = trader(cfg, cache, tmp)
    report = t2.run(["TEST"], "1d", "none")
    assert report.advanced == 0
    assert t2.book.open_positions()[0].bars_held == 6


def test_the_filling_bar_can_also_close_the_trade(setup):
    cfg, cache, tmp = setup
    write_bars(cache, "TEST", PAD + HAPPY_PATH)
    trader(cfg, cache, tmp).run(["TEST"], "1d", "none")

    # Opens at 120, then collapses through the stop on the same bar.
    write_bars(cache, "TEST", PAD + HAPPY_PATH + [(120.0, 121.0, 80.0, 85.0)])
    t = trader(cfg, cache, tmp)
    report = t.run(["TEST"], "1d", "none")

    assert report.filled == 1
    assert report.closed == 1


# --------------------------------------------------------------------------- #
# persistence


def test_the_book_survives_a_restart(setup):
    cfg, cache, tmp = setup
    write_bars(cache, "TEST", PAD + HAPPY_PATH)
    trader(cfg, cache, tmp).run(["TEST"], "1d", "none")

    reloaded = PaperBook.load(tmp / "book.json")
    assert len(reloaded.positions) == 1
    assert reloaded.positions[0].symbol == "TEST"
    assert reloaded.positions[0].stop_ref_price == 92.0


def test_a_corrupt_book_refuses_rather_than_starting_fresh(tmp_path):
    """Losing the record silently is how a forward test becomes meaningless."""
    path = tmp_path / "book.json"
    path.write_text("{ not json")
    with pytest.raises(RuntimeError, match="unreadable"):
        PaperBook.load(path)


def test_closed_positions_convert_to_trades_for_the_usual_metrics(setup):
    cfg, cache, tmp = setup
    book = PaperBook.load(tmp / "book.json")
    p = PaperPosition(symbol="X", side="LONG", signal_ts="2026-01-05T00:00:00+05:30",
                      status=CLOSED, entry_ts="2026-01-06T00:00:00+05:30",
                      entry_price=100.0, raw_entry=100.0, stop=90.0, target=120.0,
                      shares=10, exit_ts="2026-01-08T00:00:00+05:30",
                      exit_price=120.0, exit_reason="target", net_inr=200.0)
    book.positions.append(p)

    trades = book.closed_trades()
    assert len(trades) == 1
    assert trades[0].exit_reason is ExitReason.TARGET
    assert trades[0].net_inr == 200.0


# --------------------------------------------------------------------------- #
# book management


def test_a_full_book_refuses_new_fills(setup):
    cfg, cache, tmp = setup
    cfg.settings["sizing"]["max_positions"] = 0
    write_bars(cache, "TEST", PAD + HAPPY_PATH)
    trader(cfg, cache, tmp).run(["TEST"], "1d", "none")
    write_bars(cache, "TEST", PAD + HAPPY_PATH + [(120.0, 121.0, 119.0, 120.0)])

    t = trader(cfg, cache, tmp)
    report = t.run(["TEST"], "1d", "none")
    assert report.filled == 0
    assert report.rejected_full == 1


def test_a_live_position_is_managed_even_if_its_symbol_leaves_the_scan(setup):
    """Otherwise a name dropping out of the index hangs open forever."""
    cfg, cache, tmp = setup
    write_bars(cache, "TEST", PAD + HAPPY_PATH)
    trader(cfg, cache, tmp).run(["TEST"], "1d", "none")
    write_bars(cache, "TEST", PAD + HAPPY_PATH + [(120.0, 121.0, 119.0, 120.0)])

    t = trader(cfg, cache, tmp)
    t.run(["SOMETHINGELSE"], "1d", "none")      # TEST is no longer scanned
    assert len(t.book.open_positions()) == 1


def test_unrealised_r_tracks_the_open_position(setup):
    p = PaperPosition(symbol="X", side="LONG", signal_ts="x", status=OPEN,
                      entry_price=100.0, stop=90.0, shares=10)
    assert p.unrealised_r(110.0) == pytest.approx(1.0)
    assert p.unrealised_r(90.0) == pytest.approx(-1.0)
    assert p.unrealised_r(100.0) == pytest.approx(0.0)


def test_unrealised_r_mirrors_for_a_short():
    p = PaperPosition(symbol="X", side="SHORT", signal_ts="x", status=OPEN,
                      entry_price=100.0, stop=110.0, shares=10)
    assert p.unrealised_r(90.0) == pytest.approx(1.0)
    assert p.unrealised_r(110.0) == pytest.approx(-1.0)
