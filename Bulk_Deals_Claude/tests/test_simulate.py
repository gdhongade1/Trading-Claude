"""Correctness tests for the strategy simulator.

Each of these pins a way a backtest can quietly report a profit it never could
have earned. They matter more than the arithmetic tests: a simulator that is
merely wrong gets noticed, whereas one that is optimistic gets believed.

    python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from bulkdeals.backtest import _calibrate                                 # noqa: E402
from bulkdeals.config import load_config                                  # noqa: E402
from bulkdeals.market_data import has_corporate_action                    # noqa: E402
from bulkdeals.simulate import _scope, _simulate_order, leg_cost          # noqa: E402
from bulkdeals.stats import cluster_bootstrap                             # noqa: E402


def bars(rows: list[tuple], start: str = "2024-01-01") -> pd.DataFrame:
    """(open, high, low, close) per day, on consecutive calendar dates."""
    idx = pd.date_range(start, periods=len(rows), freq="D")
    return pd.DataFrame(
        [{"Open": o, "High": h, "Low": lo, "Close": c, "Volume": 100_000}
         for o, h, lo, c in rows],
        index=idx,
    ).rename_axis("Date")


class TestFillRealism(unittest.TestCase):
    """The resting limit must not fill on prices that never traded."""

    def setUp(self):
        self.cfg = load_config()

    def test_limit_does_not_fill_when_price_never_reaches_it(self):
        # Entry 90, but the low of every bar is 95. There was no fill.
        prices = bars([(100, 102, 95, 101)] * 5)
        out = _simulate_order(prices, prices.index[0], 90, 85, 99, 10, self.cfg)
        self.assertEqual(out["status"], "EXPIRED")
        self.assertEqual(out["exit_reason"], "unfilled")

    def test_gap_down_fills_at_the_open_not_the_limit(self):
        # Limit at 95; the stock gaps to 80 and opens there. A buyer gets 80,
        # not 95 — but the danger is the reverse case, so pin the rule.
        prices = bars([
            (100, 101, 99, 100),
            (80, 82, 78, 81),
            (81, 120, 80, 119),
        ])
        out = _simulate_order(prices, prices.index[0], 95, 70, 110, 1, self.cfg)
        self.assertEqual(out["status"], "FILLED")
        self.assertAlmostEqual(out["raw_entry"], 80.0, places=6)

    def test_limit_expires_after_the_fill_window(self):
        cfg = load_config()
        window = int(cfg.get("simulate.fill_window_days", 20))
        # Unreachable for the whole window, then reachable one bar too late.
        rows = [(100, 101, 99, 100)] * (window + 1) + [(100, 101, 50, 60)]
        out = _simulate_order(bars(rows), bars(rows).index[0], 55, 40, 70, 1, cfg)
        self.assertEqual(out["status"], "EXPIRED")


class TestIntrabarAmbiguity(unittest.TestCase):
    """When one bar covers both stop and target, the stop must win."""

    def setUp(self):
        self.cfg = load_config()

    def test_stop_wins_when_one_bar_spans_both(self):
        prices = bars([
            (100, 101, 99, 100),      # signal bar
            (100, 100, 90, 95),       # fills at the 95 limit
            (95, 130, 70, 100),       # range covers target 110 AND stop 80
        ])
        out = _simulate_order(prices, prices.index[0], 95, 80, 110, 1, self.cfg)
        self.assertEqual(out["status"], "FILLED")
        self.assertEqual(out["exit_reason"], "STOP")
        # Exited at the stop, not at the 130 high the bar also printed.
        self.assertAlmostEqual(out["gross_pct"], (80 / 95 - 1) * 100, places=6)

    def test_gap_through_the_stop_exits_at_the_open_not_the_stop(self):
        # Stop at 80, but the stock opens at 60. Filling at 80 would book a
        # loss the trader could not have taken.
        prices = bars([
            (100, 101, 99, 100),
            (100, 100, 90, 95),       # fill at 95
            (60, 62, 55, 58),         # gap far through the stop
        ])
        out = _simulate_order(prices, prices.index[0], 95, 80, 110, 1, self.cfg)
        self.assertEqual(out["exit_reason"], "STOP_GAP")
        self.assertAlmostEqual(out["gross_pct"], (60 / 95 - 1) * 100, places=6)

    def test_entry_bar_that_runs_through_the_stop_exits_same_day(self):
        # The limit fills on the way down at 95, and the SAME bar keeps falling
        # to 70 — through the 80 stop. Holding the position into the next bar
        # would be free optimism: the trade was already dead that afternoon.
        prices = bars([
            (100, 101, 99, 100),
            (98, 99, 70, 75),         # fills at 95, then trades through the stop
            (76, 130, 75, 129),       # a recovery the trade was never around for
        ])
        out = _simulate_order(prices, prices.index[0], 95, 80, 110, 1, self.cfg)
        self.assertEqual(out["exit_reason"], "STOP_SAME_BAR")
        self.assertEqual(out["hold_days"], 0)
        self.assertAlmostEqual(out["gross_pct"], (80 / 95 - 1) * 100, places=6)

    def test_fill_already_below_the_stop_exits_flat_not_at_a_profit(self):
        # Gap open at 60 fills the 95 limit at 60 — already under the 80 stop.
        # Exiting "at the stop" would book a 33% gain on a stop-out.
        prices = bars([
            (100, 101, 99, 100),
            (60, 62, 55, 58),
            (58, 200, 57, 199),
        ])
        out = _simulate_order(prices, prices.index[0], 95, 80, 110, 1, self.cfg)
        self.assertEqual(out["exit_reason"], "STOP_SAME_BAR")
        self.assertLessEqual(out["gross_pct"], 0.0)

    def test_target_is_taken_when_the_bar_cannot_have_hit_the_stop(self):
        prices = bars([
            (100, 101, 99, 100),
            (100, 100, 90, 95),
            (96, 115, 94, 114),       # never near the 80 stop
        ])
        out = _simulate_order(prices, prices.index[0], 95, 80, 110, 1, self.cfg)
        self.assertEqual(out["exit_reason"], "TARGET")


class TestPointInTime(unittest.TestCase):
    """The ladder must never see a deal that had not happened yet."""

    def _deals(self) -> pd.DataFrame:
        return pd.DataFrame({
            "stock_key": ["ACME"] * 3,
            "deal_date": pd.to_datetime(["2024-01-10", "2024-02-01", "2024-03-15"]),
            "price": [100.0, 110.0, 200.0],
            "quantity": [1000.0, 1000.0, 1000.0],
            "value": [100_000.0, 110_000.0, 200_000.0],
            "tier": ["CONVICTION"] * 3,
            "action": ["BUY"] * 3,
            "family": ["A", "B", "C"],
            "client": ["A", "B", "C"],
            "stock": ["Acme"] * 3,
        })

    def test_scope_excludes_deals_after_the_signal_date(self):
        scoped = _scope(self._deals(), "ACME", pd.Timestamp("2024-02-01"), 90)
        self.assertEqual(len(scoped), 2)
        self.assertEqual(scoped["price"].max(), 110.0)
        # The 200.00 print on 2024-03-15 is in the future and must not appear.
        self.assertNotIn(200.0, set(scoped["price"]))

    def test_scope_excludes_deals_before_the_lookback_window(self):
        scoped = _scope(self._deals(), "ACME", pd.Timestamp("2024-03-15"), 30)
        self.assertEqual(len(scoped), 1)
        self.assertEqual(scoped["price"].iloc[0], 200.0)

    def test_scope_is_inclusive_of_the_signal_date_itself(self):
        scoped = _scope(self._deals(), "ACME", pd.Timestamp("2024-01-10"), 90)
        self.assertEqual(len(scoped), 1)


class TestCosts(unittest.TestCase):
    """Charges are checked against a hand-computed contract note."""

    def setUp(self):
        self.cfg = load_config()

    def test_buy_leg_matches_the_hand_calculation(self):
        # Rs 1,00,000 delivery buy at the configured defaults:
        #   brokerage 0, STT 0.1% = 100, exchange 0.00297% = 2.97,
        #   SEBI 0.0001% = 0.10, stamp 0.015% = 15, GST 18% of (0+2.97+0.10) = 0.5526
        expected = 100 + 2.97 + 0.10 + 15 + (2.97 + 0.10) * 0.18
        self.assertAlmostEqual(leg_cost(100_000, "BUY", self.cfg), expected, places=4)

    def test_sell_leg_has_no_stamp_duty(self):
        buy = leg_cost(100_000, "BUY", self.cfg)
        sell = leg_cost(100_000, "SELL", self.cfg)
        self.assertAlmostEqual(buy - sell, 15.0, places=4)

    def test_costs_are_actually_deducted_from_the_result(self):
        prices = bars([
            (100, 101, 99, 100),
            (100, 100, 90, 95),
            (96, 115, 94, 114),
        ])
        out = _simulate_order(prices, prices.index[0], 95, 80, 110, 100, self.cfg)
        self.assertGreater(out["costs_inr"], 0)
        self.assertLess(out["net_inr"], out["gross_inr"])
        # Slippage must bite too: the net percentage is strictly worse.
        self.assertLess(out["net_pct"], out["gross_pct"])

    def test_zero_turnover_costs_nothing(self):
        self.assertEqual(leg_cost(0, "BUY", self.cfg), 0.0)


class TestCorporateActions(unittest.TestCase):
    def test_split_inside_the_window_is_detected(self):
        prices = bars([(100, 101, 99, 100)] * 5)
        prices["Stock Splits"] = [0, 0, 2.0, 0, 0]
        self.assertTrue(has_corporate_action(prices, prices.index[0], prices.index[4]))

    def test_no_split_is_not_a_corporate_action(self):
        prices = bars([(100, 101, 99, 100)] * 5)
        prices["Stock Splits"] = 0.0
        self.assertFalse(has_corporate_action(prices, prices.index[0], prices.index[4]))

    def test_split_outside_the_window_is_ignored(self):
        prices = bars([(100, 101, 99, 100)] * 6)
        prices["Stock Splits"] = [0, 0, 0, 0, 0, 3.0]
        self.assertFalse(has_corporate_action(prices, prices.index[0], prices.index[3]))


class TestWalkForwardCalibration(unittest.TestCase):
    """A fit must never be trained on the event it is applied to."""

    def _events(self, n: int, horizon: int = 60) -> pd.DataFrame:
        dates = pd.date_range("2020-01-01", periods=n, freq="30D")
        return pd.DataFrame({
            "date": [d.strftime("%Y-%m-%d") for d in dates],
            "symbol": ["AAA.NS"] * n,
            "mfe_pct": np.linspace(5, 15, n),
            "mae_pct": np.linspace(-2, -8, n),
            "bars_available": [horizon + 5] * n,
        })

    def test_no_calibration_below_the_minimum(self):
        cfg = load_config()
        min_events = int(cfg.get("backtest.min_events", 30))
        cal, _ = _calibrate(self._events(min_events - 1), cfg, min_events, 60)
        self.assertEqual(cal, {})

    def test_walk_forward_training_sets_never_include_the_present(self):
        cfg = load_config()
        min_events = int(cfg.get("backtest.min_events", 30))
        events = self._events(min_events + 20)
        cal, _ = _calibrate(events, cfg, min_events, 60)
        self.assertTrue(cal["walk_forward"], "expected at least one walk-forward fit")

        dates = pd.to_datetime(events["date"])
        for row in cal["walk_forward"]:
            as_of = pd.Timestamp(row["as_of"])
            cutoff = as_of - pd.Timedelta(days=90)     # horizon 60 * 1.5
            # Every training event must predate the cutoff, so none of them
            # could still have been unresolved when this fit was made.
            self.assertEqual(row["train_n"], int((dates < cutoff).sum()))
            self.assertLessEqual(row["train_n"], int((dates < as_of).sum()))

    def test_unresolved_events_are_excluded_before_fitting(self):
        cfg = load_config()
        min_events = int(cfg.get("backtest.min_events", 30))
        events = self._events(min_events + 20)
        # The most recent ten have not run their full horizon yet.
        events.loc[events.index[-10:], "bars_available"] = 3
        resolved = events[events["bars_available"] >= 60]
        cal, _ = _calibrate(resolved, cfg, min_events, 60)
        self.assertEqual(cal["global"]["n_events"], len(resolved))

    def test_per_symbol_calibration_is_off_by_default(self):
        cfg = load_config()
        min_events = int(cfg.get("backtest.min_events", 30))
        cal, notes = _calibrate(self._events(min_events + 20), cfg, min_events, 60)
        self.assertEqual(cal["per_symbol"], {})
        self.assertTrue(any("Per-symbol" in n for n in notes))


class TestClusterBootstrap(unittest.TestCase):
    """Intervals must widen when the trades are concentrated in few stocks."""

    def test_clustered_sample_gives_a_wider_interval_than_a_spread_one(self):
        rng = np.random.default_rng(0)
        values = rng.normal(1.0, 5.0, 60)

        spread = cluster_bootstrap(values, np.arange(60), samples=2000, seed=1)
        clustered = cluster_bootstrap(values, np.repeat(np.arange(3), 20),
                                      samples=2000, seed=1)
        self.assertGreater(clustered["hi"] - clustered["lo"],
                           spread["hi"] - spread["lo"])
        self.assertEqual(clustered["groups"], 3)
        self.assertEqual(spread["groups"], 60)

    def test_empty_input_is_not_an_error(self):
        out = cluster_bootstrap(np.array([]), np.array([]), samples=10)
        self.assertEqual(out["n"], 0)

    def test_nan_values_are_dropped(self):
        values = np.array([1.0, 2.0, np.nan, 3.0])
        out = cluster_bootstrap(values, np.array([0, 0, 1, 1]), samples=500)
        self.assertEqual(out["n"], 3)


if __name__ == "__main__":
    unittest.main()
