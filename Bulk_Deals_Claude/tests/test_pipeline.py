"""Regression tests.

Each test pins a defect that was live in the previous pipeline, so a future
refactor cannot quietly reintroduce it. Run with:

    python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from bulkdeals.config import load_config                                  # noqa: E402
from bulkdeals.data_loader import (                                       # noqa: E402
    buys, by_tier, load_deals, quantity_weighted_percentile, sells,
    true_transferred, weighted_avg_price,
)
from bulkdeals.entities import get_resolver, normalise_stock              # noqa: E402
from bulkdeals.ledger import Ledger                                       # noqa: E402
from bulkdeals.levels import compute_levels                               # noqa: E402
from bulkdeals.market_data import Quote                                   # noqa: E402
from bulkdeals.narrative import structural_days, supply_profile           # noqa: E402
from bulkdeals.sanity import run_checks                                   # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"
BIOCON = FIXTURES / "biocon_triple_count.csv"
MEESHO = FIXTURES / "meesho_legs.csv"


class TestEntityResolution(unittest.TestCase):
    def setUp(self):
        self.r = get_resolver()

    def test_spelling_variants_collapse_to_one_family(self):
        a = self.r.resolve("ICICI PRUDENTIAL LIFE INSURANCE COMPANY LIMITED")
        b = self.r.resolve("ICICI PRUDENTIAL LIFE INSURANCECOMPANY LTD.")
        self.assertEqual(a.family, b.family)
        self.assertEqual(a.tier, "CONVICTION")

    def test_exchange_typo_is_repaired(self):
        self.assertEqual(self.r.resolve("KOTAK MAHINDRA MATUAL FUND").tier, "CONVICTION")

    def test_broker_desks_are_not_conviction(self):
        for name in ("SOCIETE GENERALE", "SOCIETE GENERALE - ODI",
                     "BNP PARIBAS ARBITRAGE", "GOLDMAN SACHS BANK EUROPE SE",
                     "CITIGROUP GLOBAL MARKETS SINGAPORE PTE LIMITED"):
            self.assertEqual(self.r.resolve(name).tier, "AGENCY", name)

    def test_pe_vc_holders_are_exit_tier(self):
        for name in ("PEAK XV PARTNERS INVESTMENTS V", "ELEVATION CAPITAL V LIMITED",
                     "SVF II MEERKAT (DE) LLC", "Y COMBINATOR CONTINUITY HOLDINGS I LLC"):
            self.assertEqual(self.r.resolve(name).tier, "EXIT", name)

    def test_fund_family_rollup(self):
        vehicles = [
            "FIDELITY FUNDS.- INDIA FOCUS FUND",
            "FIDELITY INVESTMENT TRUST FIDELITY SERIES EMERGING MARKETS FUND",
            "FID FDI 2117 LLC",
        ]
        families = {self.r.resolve(v).family for v in vehicles}
        self.assertEqual(families, {"FIDELITY"})

    def test_account_suffix_does_not_eat_tier_signal(self):
        e = self.r.resolve("NORGES BANK ON ACCOUNT OF THE GOVERNMENT PENSION FUND GLOBAL")
        self.assertEqual(e.tier, "CONVICTION")


class TestStockIdentity(unittest.TestCase):
    """The scanner sees "Biocon Ltd."; the deep dive sees "Biocon"."""

    def test_display_variants_share_one_key(self):
        for variant in ("Biocon Ltd.", "Biocon", "BIOCON LIMITED", "  biocon  ltd  "):
            self.assertEqual(normalise_stock(variant), "BIOCON", variant)

    def test_distinct_companies_keep_distinct_keys(self):
        self.assertNotEqual(normalise_stock("Graphite India Ltd."), normalise_stock("Biocon Ltd."))

    def test_watchlist_merges_the_variants(self):
        from bulkdeals.watchlist_state import WatchlistState
        self.assertEqual(WatchlistState.key("Biocon Ltd."), WatchlistState.key("Biocon"))

    def test_ledger_history_finds_either_spelling(self):
        import tempfile
        tmp = tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False)
        tmp.close()
        try:
            ledger = Ledger(db_path=tmp.name)
            ledger.upsert_deals(load_deals(BIOCON, stock_name="Biocon Ltd.").df)
            self.assertFalse(ledger.history(stock="Biocon").empty)
            self.assertFalse(ledger.history(stock="BIOCON LIMITED").empty)
        finally:
            Path(tmp.name).unlink(missing_ok=True)

    def test_same_deal_from_both_engines_stored_once(self):
        """The daily sheet and the stock sheet describe the same trade."""
        import tempfile
        tmp = tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False)
        tmp.close()
        try:
            ledger = Ledger(db_path=tmp.name)
            first = ledger.upsert_deals(load_deals(BIOCON, stock_name="Biocon Ltd.").df)
            second = ledger.upsert_deals(load_deals(BIOCON, stock_name="Biocon").df)
            self.assertGreater(first, 0)
            self.assertEqual(second, 0, "the same company under two spellings duplicated the ledger")
        finally:
            Path(tmp.name).unlink(missing_ok=True)


class TestDeduplication(unittest.TestCase):
    """The Biocon defect: one trade reported three times."""

    @classmethod
    def setUpClass(cls):
        cls.load = load_deals(BIOCON, stock_name="Biocon")
        cls.df = cls.load.df

    def test_triple_reported_trade_counted_once(self):
        icici = self.df[
            (self.df["family"] == "ICICI PRUDENTIAL")
            & (self.df["action"] == "BUY")
            & (self.df["date"] == pd.Timestamp("2026-07-14"))
            & (self.df["quantity"] == 18437500)
        ]
        self.assertEqual(len(icici), 1, "the same 18,437,500-share purchase survived three times")

    def test_family_total_is_not_inflated(self):
        total = self.df[
            (self.df["family"] == "ICICI PRUDENTIAL") & (self.df["action"] == "BUY")
        ]["quantity"].sum()
        # 18,437,500 (MF) + 1,250,000 (Life) on 14 Jul + 7,403,166 on 9 Sep.
        # The Life row appears twice, spelled "COMPANY LIMITED" and
        # "COMPANY LTD.", and must still count once.
        self.assertEqual(total, 27_090_666)

    def test_legal_suffix_variants_dedupe_as_one_entity(self):
        life = self.df[
            (self.df["action"] == "BUY")
            & (self.df["date"] == pd.Timestamp("2026-07-14"))
            & (self.df["quantity"] == 1_250_000)
        ]
        self.assertEqual(len(life), 1, "'COMPANY LIMITED' and 'COMPANY LTD.' were counted twice")

    def test_duplicates_are_reported_not_hidden(self):
        self.assertGreater(self.load.stats.duplicate_rows, 0)
        self.assertTrue(any("duplicate" in w.lower() for w in self.load.warnings))

    def test_bulk_block_rollup_collapsed(self):
        """Activ Pine's Bulk total covers its own Block components."""
        activ = self.df[(self.df["family"] == "ACTIV PINE") & (self.df["action"] == "SELL")]
        self.assertEqual(float(activ["quantity"].sum()), 10_127_168)

    def test_legs_reconcile_after_collapse(self):
        day = self.df[self.df["date"] == pd.Timestamp("2026-09-09")]
        self.assertEqual(float(buys(day)["quantity"].sum()), float(sells(day)["quantity"].sum()))


class TestTransferredQuantity(unittest.TestCase):
    """The Meesho defect: total / 2."""

    @classmethod
    def setUpClass(cls):
        cls.df = load_deals(MEESHO, stock_name="Meesho").df

    def test_transfer_uses_matched_leg_not_half_the_total(self):
        day = self.df[self.df["date"] == pd.Timestamp("2026-08-04")]
        qty, _value = true_transferred(day)
        self.assertEqual(qty, float(buys(day)["quantity"].sum()))

        # what the old pipeline did: sum every raw row, halve it
        raw = pd.read_csv(MEESHO)
        raw["Quantity"] = pd.to_numeric(raw["Quantity"].astype(str).str.replace(",", ""))
        raw_day = raw[raw["Date"] == "2026-08-04"]
        naive_half = float(raw_day["Quantity"].sum()) / 2
        self.assertNotEqual(qty, naive_half)
        self.assertLess(qty, naive_half, "the naive halving overstates the transfer")

    def test_seller_rollup_makes_legs_match(self):
        day = self.df[self.df["date"] == pd.Timestamp("2026-08-04")]
        self.assertEqual(float(buys(day)["quantity"].sum()), float(sells(day)["quantity"].sum()))

    def test_distribution_only_day_is_labelled_as_such(self):
        days = structural_days(self.df, cfg=load_config())
        june = [d for d in days if d.date == "2026-06-10"]
        self.assertTrue(june, "the 2026-06-10 distribution day should rank")
        self.assertIn("DISTRIBUTION", june[0].label)


class TestLevels(unittest.TestCase):
    """The Meesho defect: stop anchored to a seller's exit print."""

    @classmethod
    def setUpClass(cls):
        cls.cfg = load_config()
        cls.df = load_deals(MEESHO, stock_name="Meesho").df

    def test_levels_ignore_the_sell_side(self):
        lv = compute_levels(self.df, cfg=self.cfg)
        self.assertGreater(lv.stop, 170.0,
                           "stop drifted toward the 165.18 seller print")
        self.assertGreaterEqual(lv.zone_low, 186.0 * 0.98)

    def test_levels_ignore_agency_desks(self):
        lv = compute_levels(self.df, cfg=self.cfg)
        conv = buys(by_tier(self.df, ("CONVICTION",)))
        self.assertAlmostEqual(lv.conviction_wavg, weighted_avg_price(conv), places=4)
        socgen_qty = self.df[self.df["family"] == "SOCIETE GENERALE"]["quantity"].sum()
        self.assertGreater(socgen_qty, 0, "fixture should contain an agency buyer")
        self.assertNotIn(socgen_qty, [lv.conviction_qty])

    def test_reward_risk_gate_rejects_thin_setups(self):
        lv = compute_levels(self.df, cfg=self.cfg)
        if lv.reward_risk_t1 < float(self.cfg.get("levels.min_reward_risk")):
            self.assertEqual(lv.status, "REJECT")
            self.assertTrue(any("Reward/risk" in r for r in lv.reasons))

    def test_extended_price_blocks_a_stale_zone(self):
        lv = compute_levels(
            self.df, cfg=self.cfg,
            quote=Quote(symbol="TEST.NS", last_price=10_000.0),
        )
        self.assertEqual(lv.price_state, "EXTENDED")
        self.assertEqual(lv.status, "REJECT")

    def test_zone_never_collapses_to_a_point(self):
        single = self.df[self.df["date"] == pd.Timestamp("2026-09-03")]
        lv = compute_levels(single, cfg=self.cfg)
        self.assertGreater(lv.zone_high - lv.zone_low, 0.0)

    def test_position_respects_per_trade_investment(self):
        lv = compute_levels(self.df, cfg=self.cfg)
        self.assertGreater(lv.position_shares, 0)
        investment = float(self.cfg.get("risk.per_trade_investment_inr"))
        self.assertLessEqual(lv.position_value, investment)
        # and it should use most of the budget, not a token slice
        self.assertGreater(lv.position_value, investment - lv.entry_ref)

    def test_loss_at_stop_stays_inside_the_ceiling(self):
        lv = compute_levels(self.df, cfg=self.cfg)
        capital = float(self.cfg.get("risk.account_capital_inr"))
        ceiling = capital * float(self.cfg.get("risk.max_loss_per_trade_pct")) / 100.0
        self.assertLessEqual(lv.loss_at_stop_inr, ceiling * 1.001)
        self.assertAlmostEqual(lv.loss_at_stop_inr, lv.position_shares * lv.risk_per_share, places=4)

    def test_loss_ceiling_binds_when_the_stop_is_far(self):
        """A wide stop must shrink the position below the investment target."""
        import copy
        cfg = copy.deepcopy(self.cfg)
        cfg.settings["risk"]["max_loss_per_trade_pct"] = 0.2      # Rs 200 ceiling
        lv = compute_levels(self.df, cfg=cfg)
        self.assertEqual(lv.size_constraint, "loss_cap")
        self.assertLessEqual(lv.loss_at_stop_inr, 200.0 * 1.001)
        self.assertLess(lv.position_value, float(cfg.get("risk.per_trade_investment_inr")))


class TestWeightedPercentile(unittest.TestCase):
    def test_weight_dominates_row_count(self):
        # nine 1-share prints at 100, one 1,000,000-share print at 200
        prices = [100] * 9 + [200]
        weights = [1] * 9 + [1_000_000]
        self.assertAlmostEqual(quantity_weighted_percentile(prices, weights, 50), 200.0, places=2)

    def test_empty_input_is_nan(self):
        self.assertNotEqual(quantity_weighted_percentile([], [], 50),
                            quantity_weighted_percentile([], [], 50))  # nan != nan


class TestSupplyAndSanity(unittest.TestCase):
    def test_promoter_check_is_flagged_unverified_without_the_column(self):
        df = load_deals(MEESHO, stock_name="Meesho").df
        profile = supply_profile(df, has_category_column=False)
        self.assertFalse(profile.promoter_selling)
        self.assertIn("NOT VERIFIED", profile.promoter_note)

    def test_pe_exit_supply_raises_overhang(self):
        df = load_deals(MEESHO, stock_name="Meesho").df
        profile = supply_profile(df)
        self.assertEqual(profile.dominant_tier, "EXIT")
        self.assertTrue(profile.overhang_risk)

    def test_absorption_above_market_cap_is_an_error(self):
        load = load_deals(BIOCON, stock_name="Biocon")
        rep = run_checks(load, market_cap=1e9)          # absurdly small cap
        names = {c.name: c for c in rep.checks}
        self.assertEqual(names["absorption_vs_mcap"].severity, "ERROR")

    def test_plausible_market_cap_passes(self):
        load = load_deals(BIOCON, stock_name="Biocon")
        rep = run_checks(load, market_cap=6.4e11)       # Rs 64,000 cr
        names = {c.name: c for c in rep.checks}
        self.assertEqual(names["absorption_vs_mcap"].severity, "INFO")


class TestLedger(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False)
        self.tmp.close()
        self.ledger = Ledger(db_path=self.tmp.name)

    def tearDown(self):
        Path(self.tmp.name).unlink(missing_ok=True)

    def test_ingestion_is_idempotent(self):
        df = load_deals(BIOCON, stock_name="Biocon").df
        first = self.ledger.upsert_deals(df)
        second = self.ledger.upsert_deals(df)
        self.assertEqual(first, len(df))
        self.assertEqual(second, 0, "re-running the same file duplicated the ledger")

    def test_history_filters_by_tier_and_action(self):
        df = load_deals(BIOCON, stock_name="Biocon").df
        self.ledger.upsert_deals(df)
        conv = self.ledger.history(tier="CONVICTION", action="BUY")
        self.assertFalse(conv.empty)
        self.assertTrue((conv["tier"] == "CONVICTION").all())
        self.assertTrue((conv["action"] == "BUY").all())


class TestLoaderRobustness(unittest.TestCase):
    def test_missing_required_column_raises_clearly(self):
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False) as fh:
            fh.write("Client Name,Quantity\nSOME FUND,100\n")
            path = fh.name
        try:
            with self.assertRaises(ValueError) as ctx:
                load_deals(path)
            self.assertIn("missing required column", str(ctx.exception))
        finally:
            Path(path).unlink(missing_ok=True)

    def test_footer_rows_are_dropped(self):
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False) as fh:
            fh.write('"Client Name","Action","Date","Avg. Price","Quantity"\n')
            fh.write('"SBI MUTUAL FUND","Purchase","2026-09-09","385","1000"\n')
            fh.write('"Live deals data available here - Trendlyne",,,,\n')
            path = fh.name
        try:
            load = load_deals(path, stock_name="Test")
            self.assertEqual(len(load.df), 1)
            self.assertEqual(load.stats.junk_rows, 1)
        finally:
            Path(path).unlink(missing_ok=True)


GLAND = FIXTURES / "gland_rollup_vwap.csv"


class TestRollupWithDifferentPrices(unittest.TestCase):
    """The Bulk row carries the day-VWAP; Block rows carry per-trade prices."""

    @classmethod
    def setUpClass(cls):
        cls.load = load_deals(GLAND, stock_name="Gland Pharma")
        cls.df = cls.load.df

    def test_components_collapse_despite_price_difference(self):
        self.assertEqual(self.load.stats.rollup_rows, 8,
                         "Block components survived because their price differs from the Bulk VWAP")

    def test_sell_leg_is_the_bulk_total_not_the_sum_of_both(self):
        s = sells(self.df)
        self.assertEqual(float(s["quantity"].sum()), 6_584_000.0)   # 4,292,500 + 2,291,500

    def test_asymmetry_falls_within_tolerance(self):
        day = self.df[self.df["date"] == pd.Timestamp("2026-09-04")]
        b = float(buys(day)["quantity"].sum())
        s = float(sells(day)["quantity"].sum())
        self.assertLess(abs(b - s) / max(b, s) * 100, 25.0)

    def test_far_apart_prices_are_not_collapsed(self):
        """A genuinely separate trade at a very different price must survive."""
        from bulkdeals.data_loader import _collapse_rollups
        frame = pd.DataFrame({
            "stock_key": ["X", "X"], "client_key": ["C", "C"],
            "date": [pd.Timestamp("2026-09-04")] * 2,
            "action": ["SELL", "SELL"], "exchange": ["BSE", "BSE"],
            "deal_type": ["Bulk", "Block"],
            "price": [100.0, 400.0], "quantity": [1000.0, 500.0],
        })
        _out, dropped = _collapse_rollups(frame, 0.1, price_tolerance_pct=5.0)
        self.assertEqual(dropped, 0)


class TestPromoterDetection(unittest.TestCase):
    """Fosun controls Gland Pharma; the same name elsewhere is only strategic."""

    def test_declared_promoter_is_tiered_promoter(self):
        df = load_deals(GLAND, stock_name="Gland Pharma").df
        fosun = df[df["client"].str.contains("FOSUN", na=False)]
        self.assertFalse(fosun.empty)
        self.assertTrue((fosun["tier"] == "PROMOTER").all())

    def test_same_name_on_another_stock_is_not_promoter(self):
        df = load_deals(GLAND, stock_name="Some Other Co").df
        fosun = df[df["client"].str.contains("FOSUN", na=False)]
        self.assertTrue((fosun["tier"] == "STRATEGIC").all())

    def test_promoter_sale_is_reported_not_swallowed(self):
        df = load_deals(GLAND, stock_name="Gland Pharma").df
        profile = supply_profile(df)
        self.assertTrue(profile.promoter_selling)
        self.assertEqual(profile.dominant_tier, "PROMOTER")
        self.assertNotIn("NOT VERIFIED", profile.promoter_note)

    def test_promoter_selling_vetoes_the_setup(self):
        df = load_deals(GLAND, stock_name="Gland Pharma").df
        profile = supply_profile(df)
        lv = compute_levels(df, cfg=load_config(), supply=profile)
        self.assertEqual(lv.status, "REJECT")
        self.assertTrue(any("Promoter" in r for r in lv.reasons))


class TestPriceAboveZone(unittest.TestCase):
    """An entry reference you cannot reach today is not an ACCEPT."""

    def setUp(self):
        self.df = load_deals(GLAND, stock_name="Some Other Co").df   # no promoter veto
        self.cfg = load_config()

    def test_price_above_zone_becomes_wait(self):
        lv = compute_levels(
            self.df, cfg=self.cfg,
            quote=Quote(symbol="T.NS", last_price=2922.30),
        )
        self.assertEqual(lv.price_state, "ABOVE_ZONE")
        self.assertEqual(lv.status, "WAIT")
        self.assertIn("WAIT for L1", lv.action)
        self.assertEqual(lv.target_level, "L1")

    def test_buy_now_reward_risk_is_exposed(self):
        lv = compute_levels(
            self.df, cfg=self.cfg,
            quote=Quote(symbol="T.NS", last_price=2922.30),
        )
        self.assertIsNotNone(lv.reward_risk_now)
        self.assertLess(lv.reward_risk_now, lv.reward_risk_t1,
                        "chasing must look worse than entering in the zone")
        expected = (lv.target1 - 2922.30) / (2922.30 - lv.stop)
        self.assertAlmostEqual(lv.reward_risk_now, expected, places=4)

    def test_price_inside_zone_still_accepts(self):
        lv = compute_levels(
            self.df, cfg=self.cfg,
            quote=Quote(symbol="T.NS", last_price=2800.00),
        )
        self.assertEqual(lv.price_state, "IN_ZONE")
        self.assertEqual(lv.status, "ACCEPT")


class TestAccumulatorDates(unittest.TestCase):
    def _accumulators(self, path, ticker):
        from bulkdeals.deep_dive import analyse_file
        outcome = analyse_file(Path(path), ticker=ticker, offline=True, dry_run=True)
        self.assertIsNone(outcome.error)
        return outcome.report.accumulators

    def test_every_accumulator_carries_its_dates(self):
        for a in self._accumulators(GLAND, "Gland Pharma Test"):
            self.assertTrue(a["dates"], f"{a['family']} has no dates")
            self.assertEqual(len(a["dates"]), a["sessions"])
            self.assertEqual(a["first_buy"], a["dates"][0])
            self.assertEqual(a["last_buy"], a["dates"][-1])

    def test_dates_are_sorted_iso_strings(self):
        for a in self._accumulators(MEESHO, "Meesho Test"):
            self.assertEqual(a["dates"], sorted(a["dates"]))
            for d in a["dates"]:
                self.assertRegex(d, r"^\d{4}-\d{2}-\d{2}$")

    def test_multi_session_buyer_lists_each_date(self):
        accs = {a["family"]: a for a in self._accumulators(MEESHO, "Meesho Test")}
        franklin = accs.get("FRANKLIN TEMPLETON")
        self.assertIsNotNone(franklin)
        self.assertEqual(franklin["dates"], ["2026-08-04", "2026-09-03"])
        self.assertEqual(franklin["sessions"], 2)
        # a single-session buyer must not be given a range
        self.assertEqual(accs["AXIS"]["dates"], ["2026-08-04"])

    def test_label_collapses_a_long_run_of_dates(self):
        from bulkdeals.reporting import dates_label
        self.assertEqual(dates_label(["2026-09-04"]), "2026-09-04")
        self.assertEqual(dates_label(["2026-08-04", "2026-09-03"]), "2026-08-04, 2026-09-03")
        self.assertEqual(dates_label([]), "—")
        many = [f"2026-08-{d:02d}" for d in range(1, 8)]
        self.assertEqual(dates_label(many), "2026-08-01 … 2026-08-07 (7 sessions)")

    def test_dates_appear_in_every_rendered_format(self):
        from bulkdeals.deep_dive import analyse_file
        from bulkdeals.reporting import render_html, render_md, render_txt
        report = analyse_file(Path(GLAND), ticker="Gland Pharma Test",
                              offline=True, dry_run=True).report
        for render in (render_txt, render_md, render_html):
            text = render(report)
            self.assertIn("2026-09-04", text, render.__name__)
            self.assertIn("ransaction dates", text, render.__name__)


class TestDefenceLadder(unittest.TestCase):
    """Entries are discrete institutional cost bases, not a percentile band."""

    def setUp(self):
        self.cfg = load_config()
        self.df = load_deals(MEESHO, stock_name="Meesho").df

    def _levels(self, last_price=None):
        quote = Quote(symbol="T.NS", last_price=last_price) if last_price else None
        return compute_levels(self.df, cfg=self.cfg, quote=quote)

    def test_levels_are_the_prices_institutions_actually_paid(self):
        lv = self._levels()
        prices = [round(el["price"], 2) for el in lv.entry_levels]
        self.assertEqual(prices, [206.30, 186.00])

    def test_levels_are_numbered_downward_from_the_top(self):
        lv = self._levels()
        labels = [el["label"] for el in lv.entry_levels]
        self.assertEqual(labels, ["L1", "L2"])
        self.assertGreater(lv.entry_levels[0]["price"], lv.entry_levels[1]["price"])

    def test_primary_is_the_largest_pool_of_capital_not_the_highest_price(self):
        lv = self._levels()
        primary = [el for el in lv.entry_levels if el["strength"] == "PRIMARY"]
        self.assertEqual(len(primary), 1)
        self.assertEqual(round(primary[0]["price"], 2), 186.00)      # the deeper floor
        self.assertEqual(primary[0]["label"], "L2")

    def test_capital_shares_sum_to_one_hundred(self):
        lv = self._levels()
        self.assertAlmostEqual(sum(el["capital_share_pct"] for el in lv.entry_levels), 100.0, places=2)

    def test_each_level_carries_its_dates_and_buyers(self):
        lv = self._levels()
        for el in lv.entry_levels:
            self.assertTrue(el["dates"])
            self.assertGreater(el["families"], 0)
            self.assertTrue(el["top_families"])

    def test_stop_sits_under_the_next_level_down(self):
        lv = self._levels(last_price=217.08)
        self.assertEqual(lv.target_level, "L1")
        self.assertEqual(lv.defence_level, "L2")
        defence = next(el for el in lv.entry_levels if el["label"] == "L2")
        buffer_pct = float(self.cfg.get("levels.stop_buffer_pct"))
        self.assertAlmostEqual(lv.stop, defence["price"] * (1 - buffer_pct / 100), places=4)

    def test_entry_is_the_level_price(self):
        lv = self._levels(last_price=217.08)
        target = next(el for el in lv.entry_levels if el["label"] == "L1")
        self.assertAlmostEqual(lv.entry_ref, target["price"], places=4)

    def test_above_the_ladder_waits_for_l1(self):
        lv = self._levels(last_price=217.08)
        self.assertEqual(lv.target_level, "L1")
        self.assertIn("L1", lv.action)
        self.assertEqual(lv.levels_broken, 0)

    def test_standing_on_a_lower_rung_targets_that_rung(self):
        lv = self._levels(last_price=190.00)        # below L1, above L2
        self.assertEqual(lv.target_level, "L2")
        self.assertEqual(lv.levels_broken, 1)       # L1 has failed
        self.assertTrue(any("breached" in r for r in lv.reasons))

    def test_below_every_level_is_a_reject(self):
        lv = self._levels(last_price=150.00)
        self.assertEqual(lv.status, "REJECT")
        self.assertIn("STAND ASIDE", lv.action)
        self.assertTrue(any("underwater" in r for r in lv.reasons))

    def test_distance_is_measured_from_the_live_price(self):
        lv = self._levels(last_price=206.30)
        l1 = next(el for el in lv.entry_levels if el["label"] == "L1")
        self.assertAlmostEqual(l1["distance_pct"], 0.0, places=4)
        self.assertEqual(l1["state"], "AT_PRICE")

    def test_nearby_prices_merge_into_one_level(self):
        from bulkdeals.levels import build_entry_levels
        frame = pd.DataFrame({
            "price": [206.30, 206.45, 186.00],
            "quantity": [1000.0, 1000.0, 1000.0],
            "value": [206300.0, 206450.0, 186000.0],
            "family": ["A", "B", "C"],
            "date": [pd.Timestamp("2026-09-03")] * 3,
        })
        built = build_entry_levels(frame, self.cfg)
        self.assertEqual(len(built), 2, "206.30 and 206.45 are the same shelf")
        self.assertEqual(built[0].families, 2)

    def test_ladder_is_rendered_in_every_format(self):
        from bulkdeals.deep_dive import analyse_file
        from bulkdeals.reporting import render_html, render_md, render_txt
        report = analyse_file(Path(MEESHO), ticker="Meesho Test",
                              offline=True, dry_run=True).report
        for render in (render_txt, render_md, render_html):
            text = render(report)
            self.assertIn("L1", text, render.__name__)
            self.assertIn("defence ladder", text.lower(), render.__name__)
            self.assertIn("206.30", text, render.__name__)


class TestLiquidityScreen(unittest.TestCase):
    """Spectrum Electrical trades 7,668 shares a day. That is not a trade."""

    def setUp(self):
        from bulkdeals.liquidity import assess
        self.assess = assess
        self.cfg = load_config()

    def _quote(self, med_shares, med_value, mean_value=None, price=100.0):
        return Quote(
            symbol="T.NS", last_price=price,
            adv_shares=med_shares * 3, adv_value=mean_value or med_value * 3,
            adv_shares_median=med_shares, adv_value_median=med_value,
            min_daily_shares=med_shares / 2,
        )

    def test_thin_stock_fails(self):
        check = self.assess(self._quote(7_668, 1.69e7), None, self.cfg)
        self.assertEqual(check.verdict, "FAIL")
        self.assertTrue(any("turnover" in r for r in check.reasons))

    def test_liquid_stock_passes(self):
        check = self.assess(self._quote(2_816_730, 6.97e8), None, self.cfg)
        self.assertEqual(check.verdict, "PASS")

    def test_median_is_used_not_the_inflated_mean(self):
        """Corona Remedies: mean Rs 11.4 cr, median Rs 2.83 cr. Median must win."""
        check = self.assess(self._quote(13_378, 2.83e7, mean_value=1.14e8), None, self.cfg)
        self.assertEqual(check.verdict, "FAIL")
        self.assertAlmostEqual(check.adv_value_median, 2.83e7, places=2)

    def test_block_dwarfing_normal_turnover_fails(self):
        """A liquid-looking stock where the deal is 100x a normal day."""
        check = self.assess(self._quote(200_000, 6e7), deal_value=6e9, cfg=self.cfg)
        self.assertEqual(check.verdict, "FAIL")
        self.assertTrue(any("normal day" in r for r in check.reasons))
        self.assertAlmostEqual(check.deal_to_adv_ratio, 100.0, places=2)

    def test_missing_market_data_is_unknown_not_a_silent_drop(self):
        check = self.assess(None, 1e8, self.cfg)
        self.assertEqual(check.verdict, "UNKNOWN")
        self.assertFalse(check.failed)

    def test_stale_cache_without_medians_falls_back_to_mean(self):
        q = Quote(symbol="T.NS", last_price=100.0, adv_shares=1_000_000, adv_value=1e9)
        check = self.assess(q, None, self.cfg)
        self.assertEqual(check.verdict, "PASS")
        self.assertEqual(check.adv_value_median, 1e9)

    def test_scanner_moves_illiquid_names_to_their_own_bucket(self):
        import shutil
        import tempfile
        from bulkdeals import daily_scanner
        from bulkdeals.market_data import MarketData

        tmp = Path(tempfile.mkdtemp())
        try:
            src = tmp / "IND-20260909-DailyDeals.csv"
            shutil.copy(BIOCON, src)
            market = MarketData(enabled=False)
            market._quotes = {}
            result = daily_scanner.scan(dry_run=True, offline=True, files=[src])
            # offline => UNKNOWN liquidity => nothing filtered, nothing lost
            self.assertTrue(result.illiquid.empty)
            self.assertFalse(result.signals.empty)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_illiquidity_blocks_an_accept_in_the_deep_dive(self):
        from bulkdeals.liquidity import LiquidityCheck
        df = load_deals(GLAND, stock_name="Some Other Co").df
        thin = LiquidityCheck(verdict="FAIL", reasons=["Median turnover too low."])
        lv = compute_levels(df, cfg=self.cfg,
                            quote=Quote(symbol="T.NS", last_price=2826.60),
                            liquidity=thin)
        self.assertEqual(lv.status, "REJECT")
        self.assertTrue(any("illiquid" in r.lower() for r in lv.reasons))


INSIDER = FIXTURES / "insider_sast.csv"


class TestInsiderFeed(unittest.TestCase):
    """SAST filings state Client Category outright — no name-pattern guessing."""

    @classmethod
    def setUpClass(cls):
        from bulkdeals.insider import load_insider
        cls.df = load_insider(INSIDER).df

    def test_sheet_is_recognised(self):
        from bulkdeals.insider import is_insider_sheet
        self.assertTrue(is_insider_sheet(
            {"post transaction holding", "period", "mode", "client category"}))
        self.assertFalse(is_insider_sheet({"client name", "deal type", "action"}))

    def test_categories_map_to_insider_tiers(self):
        tiers = dict(zip(self.df["person"], self.df["insider_tier"]))
        self.assertEqual(tiers["RAMESH PATEL"], "PROMOTER_DIRECTOR")
        self.assertEqual(tiers["SUNITA PATEL"], "PROMOTER_GROUP")
        self.assertEqual(tiers["VIKRAM MEHTA"], "PROMOTER")
        self.assertEqual(tiers["ANIL SHAH"], "DESIGNATED_PERSON")

    def test_only_market_trades_are_conviction_signals(self):
        by_mode = dict(zip(self.df["mode"], self.df["signal"]))
        self.assertEqual(by_mode["Market Purchase"], "OPEN_MARKET_BUY")
        self.assertEqual(by_mode["Market Sale"], "OPEN_MARKET_SELL")
        self.assertEqual(by_mode["Allotment"], "ALLOTMENT")
        self.assertEqual(by_mode["Gift"], "TRANSFER")
        self.assertEqual(by_mode["Inter-se-Transfer"], "TRANSFER")
        self.assertEqual(by_mode["Pledge Creation"], "PLEDGE")

    def test_transaction_date_comes_from_period_not_reporting_date(self):
        row = self.df[(self.df["person"] == "RAMESH PATEL")
                      & (self.df["signal"] == "OPEN_MARKET_BUY")].iloc[0]
        self.assertEqual(pd.Timestamp(row["date"]).strftime("%Y-%m-%d"), "2026-09-02")
        self.assertEqual(pd.Timestamp(row["reported"]).strftime("%Y-%m-%d"), "2026-09-05")

    def test_allotments_do_not_count_as_buying(self):
        from bulkdeals.insider import summarise
        sub = self.df[self.df["stock_key"] == "TESTCO"]
        summary = summarise(sub, stock="Testco")
        self.assertEqual(summary.verdict, "BUYING")
        # 50,000 + 25,000 market purchases; the 400,000 allotment is excluded
        self.assertEqual(summary.promoter_buy_qty, 75_000)
        self.assertTrue(any("allotment" in n.lower() for n in summary.notes))

    def test_promoter_selling_is_detected(self):
        from bulkdeals.insider import summarise
        sub = self.df[self.df["stock_key"] == "SELLCO"]
        summary = summarise(sub, stock="Sellco")
        self.assertEqual(summary.verdict, "SELLING")
        self.assertEqual(summary.promoter_sell_qty, 450_000)
        self.assertTrue(summary.promoter_selling)

    def test_inter_se_transfer_is_not_buying(self):
        from bulkdeals.insider import summarise
        sub = self.df[self.df["stock_key"] == "SELLCO"]
        self.assertEqual(summarise(sub).promoter_buy_qty, 0.0)

    def test_pledge_is_flagged_as_risk_not_as_a_purchase(self):
        from bulkdeals.insider import summarise
        sub = self.df[self.df["stock_key"] == "PLEDGECO"]
        summary = summarise(sub, stock="Pledgeco")
        self.assertEqual(summary.promoter_buy_qty, 0.0)
        self.assertTrue(summary.pledges)
        self.assertTrue(any("PLEDGE" in n for n in summary.notes))

    def test_ledger_keeps_insider_rows_separate_and_idempotent(self):
        import tempfile
        tmp = tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False)
        tmp.close()
        try:
            ledger = Ledger(db_path=tmp.name)
            first = ledger.upsert_insider(self.df)
            second = ledger.upsert_insider(self.df)
            self.assertEqual(first, len(self.df))
            self.assertEqual(second, 0)
            self.assertTrue(ledger.history().empty, "insider rows leaked into the deals table")
            self.assertEqual(len(ledger.insider_history(stock="Testco Ltd.")), 5)
        finally:
            Path(tmp.name).unlink(missing_ok=True)

    def test_verified_promoter_buying_supports_the_setup(self):
        from bulkdeals.insider import summarise
        df = load_deals(MEESHO, stock_name="Meesho").df
        ins = summarise(self.df[self.df["stock_key"] == "TESTCO"], stock="Testco")
        lv = compute_levels(df, cfg=load_config(), insider=ins)
        self.assertTrue(lv.insider_support)
        self.assertTrue(any("same side" in r for r in lv.reasons))

    def test_verified_promoter_selling_vetoes_the_setup(self):
        from bulkdeals.insider import summarise
        df = load_deals(MEESHO, stock_name="Meesho").df
        ins = summarise(self.df[self.df["stock_key"] == "SELLCO"], stock="Sellco")
        lv = compute_levels(df, cfg=load_config(), insider=ins)
        self.assertEqual(lv.status, "REJECT")
        self.assertTrue(any("SAST" in r for r in lv.reasons))

    def test_supply_note_becomes_verified(self):
        from bulkdeals.insider import summarise
        df = load_deals(MEESHO, stock_name="Meesho").df
        ins = summarise(self.df[self.df["stock_key"] == "TESTCO"], stock="Testco")
        profile = supply_profile(df, insider=ins)
        self.assertTrue(profile.insider_verified)
        self.assertIn("VERIFIED", profile.promoter_note)
        self.assertNotIn("NOT VERIFIED", profile.promoter_note)


class TestActionList(unittest.TestCase):
    """One row per stock, not one per fund family per date."""

    def _scan(self):
        import shutil
        import tempfile
        from bulkdeals import daily_scanner
        tmp = Path(tempfile.mkdtemp())
        src = tmp / "IND-20260909-DailyDeals.csv"
        shutil.copy(BIOCON, src)
        try:
            return daily_scanner.scan(dry_run=True, offline=True, files=[src])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_one_row_per_stock(self):
        result = self._scan()
        self.assertFalse(result.by_stock.empty)
        self.assertEqual(len(result.by_stock), result.by_stock["stock"].nunique())
        self.assertLessEqual(len(result.by_stock), len(result.signals))

    def test_ranked_by_total_capital(self):
        values = list(self._scan().by_stock["value"])
        self.assertEqual(values, sorted(values, reverse=True))

    def test_stock_total_equals_sum_of_its_families(self):
        result = self._scan()
        for row in result.by_stock.itertuples(index=False):
            detail = result.signals[result.signals["stock"] == row.stock]
            self.assertAlmostEqual(row.value, float(detail["value"].sum()), places=2)
            self.assertEqual(row.families, detail["family"].nunique())

    def test_report_names_the_stocks_to_download_once_each(self):
        from bulkdeals import daily_scanner
        result = self._scan()
        text = daily_scanner.render_scan(result, load_config(), "2026-09-09")
        self.assertIn("Action list", text)
        # the old report repeated a full sentence per stock
        self.assertNotIn("Download the full deal history for", text)
        for stock in result.by_stock["stock"]:
            self.assertEqual(text.count(f"- {stock}\n"), 1, stock)

    def test_analysed_stocks_are_marked_and_excluded_from_the_todo(self):
        from bulkdeals import daily_scanner
        from bulkdeals.watchlist_state import WatchlistState
        result = self._scan()
        stock = str(result.by_stock["stock"].iloc[0])

        import tempfile
        tmp = tempfile.NamedTemporaryFile(suffix=".json", delete=False)
        tmp.close()
        try:
            state = WatchlistState(path=tmp.name)
            state.set_status(stock, "REVIEWING")
            state.record_grade(stock, "A")
            marked = daily_scanner._summarise_by_stock(result.signals, state)
            row = marked[marked["stock"] == stock].iloc[0]
            self.assertTrue(row["analysed"])
            self.assertIn("grade A", row["analysis_note"])
            self.assertIn("reviewing", row["analysis_note"])
        finally:
            Path(tmp.name).unlink(missing_ok=True)


class TestInsiderOnlyScan(unittest.TestCase):
    """A run with only an insider sheet must still name stocks to act on."""

    def _scan(self):
        import shutil
        import tempfile
        from bulkdeals import daily_scanner
        tmp = Path(tempfile.mkdtemp())
        src = tmp / "Insider Trading Significant acquisitions.csv"
        shutil.copy(INSIDER, src)
        try:
            return daily_scanner.scan(dry_run=True, offline=True, files=[src])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_insider_sheet_is_ingested_not_rejected(self):
        result = self._scan()
        self.assertEqual(len(result.insider_files), 1)
        self.assertEqual(result.insider_rows, 9)
        self.assertEqual(result.unsupported, [])

    def test_material_open_market_trades_become_actions(self):
        acts = self._scan().insider_actions
        self.assertFalse(acts.empty, "insider-only run produced no action list")
        stocks = set(acts["stock"])
        self.assertIn("Testco Ltd.", stocks)      # 50k @ 210.50 = Rs 1.05 cr
        self.assertIn("Sellco Ltd.", stocks)      # promoter selling

    def test_non_market_modes_never_reach_the_action_list(self):
        acts = self._scan().insider_actions
        # Pledgeco's only row is a pledge; Testco's allotment and gift are excluded
        self.assertNotIn("Pledgeco Ltd.", set(acts["stock"]))
        testco = acts[(acts["stock"] == "Testco Ltd.") & (acts["direction"] == "BUY")]
        self.assertAlmostEqual(float(testco["quantity"].iloc[0]), 75_000.0, places=2)

    def test_promoter_rows_rank_above_others(self):
        acts = self._scan().insider_actions
        self.assertTrue(bool(acts["promoter"].iloc[0]))

    def test_report_names_the_stocks_and_gives_one_command(self):
        from bulkdeals import daily_scanner
        result = self._scan()
        text = daily_scanner.render_scan(result, load_config(), "2026-09-05")
        self.assertIn("Insider activity", text)
        self.assertIn("Testco Ltd.", text)
        self.assertIn("python3 bulk.py deepdive", text)
        # no misleading zero-row header when there is no deal sheet
        self.assertNotIn("0 raw", text)
        self.assertIn("No bulk/block deal sheet", text)

    def test_same_trade_from_two_exports_counted_once(self):
        """Avenue Supermarts printed at 3662.18 in one file and 3662.20 in another."""
        from bulkdeals.insider import load_insider
        import tempfile
        rows = load_insider(INSIDER).df
        tmp = tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False)
        tmp.close()
        try:
            ledger = Ledger(db_path=tmp.name)
            ledger.upsert_insider(rows)
            shifted = rows.copy()
            shifted["price"] = shifted["price"] + 0.02
            added = ledger.upsert_insider(shifted)
            self.assertEqual(added, 0, "a 2-paisa price difference duplicated the disclosure")
        finally:
            Path(tmp.name).unlink(missing_ok=True)


PERSTOCK_INSIDER = FIXTURES / "perstock_insider.csv"


class TestDeepDiveWithBothSheets(unittest.TestCase):
    """A stock's bulk-deal sheet and its insider sheet belong in one report."""

    def setUp(self):
        import shutil
        import tempfile
        self.tmp = Path(tempfile.mkdtemp())
        shutil.copy(BIOCON, self.tmp / "Biocon Bulk and Block deals on NSE and BSE.csv")
        shutil.copy(
            PERSTOCK_INSIDER,
            self.tmp / ("Biocon - Disclosures under Insider Trades  "
                        "Substantial Acquisition of Shares and Takeovers.csv"),
        )

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _paths(self):
        return sorted(self.tmp.glob("*.csv"))

    def test_sheet_kind_is_decided_by_columns(self):
        from bulkdeals.deep_dive import sheet_kind
        kinds = {sheet_kind(p) for p in self._paths()}
        self.assertEqual(kinds, {"deals", "insider"})

    def test_both_sheets_group_under_one_stock(self):
        from bulkdeals.deep_dive import group_by_stock
        groups = group_by_stock(self._paths())
        self.assertEqual(len(groups), 1, "the two sheets produced two reports")
        self.assertEqual(len(groups[0]["deals"]), 1)
        self.assertEqual(len(groups[0]["insider"]), 1)

    def test_insider_filename_noise_is_stripped(self):
        from bulkdeals.deep_dive import infer_ticker
        name = ("Kwality Walls - Disclosures under Insider Trades  "
                "Substantial Acquisition of Shares and Takeovers.csv")
        self.assertEqual(infer_ticker(Path(name)), "Kwality Walls")

    def test_one_report_carries_levels_and_insider(self):
        from bulkdeals import deep_dive
        outcomes = deep_dive.run(files=self._paths(), offline=True, dry_run=True,
                                 print_report=False)
        self.assertEqual(len(outcomes), 1)
        report = outcomes[0].report
        self.assertIsNotNone(report)
        self.assertTrue(report.levels.get("entry_levels"), "lost the bulk-deal levels")
        self.assertEqual(report.insider["verdict"], "BUYING")
        self.assertIn("Disclosures under Insider Trades", report.source_file)

    def test_promoter_buying_is_verified_not_guessed(self):
        from bulkdeals import deep_dive
        report = deep_dive.run(files=self._paths(), offline=True, dry_run=True,
                               print_report=False)[0].report
        self.assertIn("VERIFIED", report.supply["promoter_note"])
        self.assertTrue(report.levels["insider_support"])

    def test_analysis_works_under_dry_run_without_a_ledger_write(self):
        """Nothing is persisted with --dry-run, so the fresh sheet must be used."""
        from bulkdeals import deep_dive
        report = deep_dive.run(files=self._paths(), offline=True, dry_run=True,
                               print_report=False)[0].report
        self.assertGreater(report.insider["promoter_buy_qty"], 0)


class TestInsiderOnlyDeepDive(unittest.TestCase):
    def _run(self):
        import shutil
        import tempfile
        from bulkdeals import deep_dive
        tmp = Path(tempfile.mkdtemp())
        dest = tmp / ("Kwality Walls - Disclosures under Insider Trades  "
                      "Substantial Acquisition of Shares and Takeovers.csv")
        shutil.copy(PERSTOCK_INSIDER, dest)
        try:
            return deep_dive.run(files=[dest], offline=True, dry_run=True, print_report=False)[0]
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_produces_a_report_rather_than_an_error(self):
        outcome = self._run()
        self.assertIsNone(outcome.error)
        self.assertEqual(outcome.kind, "insider_only")
        self.assertIsNotNone(outcome.report)

    def test_invents_no_levels_without_a_deal_sheet(self):
        report = self._run().report
        self.assertEqual(report.levels["status"], "NO_DATA")
        self.assertFalse(report.levels.get("entry_levels"))
        self.assertTrue(any("No bulk/block deal sheet" in w for w in report.warnings))


class TestStructuralTransfers(unittest.TestCase):
    """61.9% moving between group entities is restructuring, not distribution."""

    def _summary(self):
        from bulkdeals.insider import load_insider, summarise
        df = load_insider(FIXTURES / "kwality_restructure.csv", stock_name="Kwality Walls").df
        return summarise(df, stock="Kwality Walls")

    def test_off_market_group_transfer_is_not_promoter_selling(self):
        s = self._summary()
        self.assertEqual(s.verdict, "NEUTRAL")
        self.assertFalse(s.promoter_selling)
        self.assertEqual(s.promoter_sell_qty, 0.0)

    def test_large_structural_moves_are_still_surfaced(self):
        s = self._summary()
        self.assertTrue(s.structural)
        self.assertAlmostEqual(max(e["equity_pct"] for e in s.structural), 61.90, places=2)
        self.assertTrue(any("STRUCTURAL" in n for n in s.notes))

    def test_messy_post_holding_is_parsed(self):
        from bulkdeals.insider import load_insider
        df = load_insider(FIXTURES / "kwality_restructure.csv", stock_name="KW").df
        self.assertTrue((df["post_holding"].fillna(0) >= 0).all())


class TestFormatters(unittest.TestCase):
    """NaN is truthy, so unresolved quotes used to print "Rs nan"."""

    def test_nan_and_none_render_as_na(self):
        import numpy as np
        from bulkdeals.reporting import cr, missing, pct, qty, rs
        for value in (None, float("nan"), np.float64("nan")):
            self.assertTrue(missing(value))
            for fn in (cr, rs, qty, pct):
                self.assertEqual(fn(value), "n/a", f"{fn.__name__}({value!r})")

    def test_real_values_still_render(self):
        from bulkdeals.reporting import cr, missing, rs
        self.assertFalse(missing(0))
        self.assertEqual(rs(206.3), "Rs 206.30")
        self.assertEqual(cr(12_500_000), "Rs 1.25 cr")
        self.assertEqual(cr(250_000), "Rs 2.50 lakh")
        self.assertEqual(cr(0), "Rs 0")


class TestForeignSchema(unittest.TestCase):
    """A different Trendlyne export must be named, not reported as a bad column."""

    def _write(self, headers: list[str]) -> str:
        import tempfile
        fh = tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False)
        fh.write(",".join(headers) + "\n")
        fh.write(",".join(["x"] * len(headers)) + "\n")
        fh.close()
        return fh.name

    def test_insider_export_is_identified(self):
        from bulkdeals.data_loader import UnsupportedSchemaError
        path = self._write([
            "Stock", "ISIN", "Code", "Client Name", "Client Category", "Action",
            "Reported to Exchange", "Quantity", "Post Transaction Holding",
            "Traded %", "Avg. Price", "Period", "Security Type", "Mode",
        ])
        try:
            with self.assertRaises(UnsupportedSchemaError) as ctx:
                load_deals(path)
            self.assertIn("insider", str(ctx.exception).lower())
        finally:
            Path(path).unlink(missing_ok=True)

    def test_a_genuinely_broken_file_still_raises_plain_valueerror(self):
        from bulkdeals.data_loader import UnsupportedSchemaError
        path = self._write(["Client Name", "Quantity"])
        try:
            with self.assertRaises(ValueError) as ctx:
                load_deals(path)
            self.assertNotIsInstance(ctx.exception, UnsupportedSchemaError)
            self.assertIn("missing required column", str(ctx.exception))
        finally:
            Path(path).unlink(missing_ok=True)


class TestSymbolResolution(unittest.TestCase):
    """Numeric BSE scrip codes serve no data on Yahoo; NSE tickers do."""

    def setUp(self):
        from bulkdeals.market_data import MarketData
        self.md = MarketData(enabled=False)      # offline: no search calls

    def test_manual_alias_wins(self):
        self.assertEqual(self.md.resolve_symbol("Biocon Ltd.", "543245"), "BIOCON.NS")

    def test_alphabetic_code_becomes_nse_ticker(self):
        self.assertEqual(self.md.resolve_symbol("Some New Co Ltd.", "SOMENEW"), "SOMENEW.NS")

    def test_learned_cache_takes_priority_over_scrip_code(self):
        self.md._learned["GLAND PHARMA"] = "GLAND.NS"
        self.assertEqual(self.md.resolve_symbol("Gland Pharma Ltd.", "543245"), "GLAND.NS")

    def test_numeric_code_is_only_a_last_resort(self):
        # offline, unknown name: falls through to the scrip code rather than
        # inventing a name-derived ticker like GLANDPHARMA.NS
        self.assertEqual(self.md.resolve_symbol("Totally Unknown Co Ltd.", "544644"), "544644.BO")


class TestCrossFileDedupe(unittest.TestCase):
    """A browser names a re-download "... (1).xlsx". Both copies in the folder
    must not double every number."""

    def test_same_export_twice_is_counted_once(self):
        import shutil
        import tempfile
        from bulkdeals import daily_scanner

        tmp = Path(tempfile.mkdtemp())
        try:
            a = tmp / "IND-20260909-DailyDeals.csv"
            b = tmp / "IND-20260909-DailyDeals (1).csv"
            shutil.copy(BIOCON, a)
            shutil.copy(BIOCON, b)

            single = daily_scanner.scan(dry_run=True, offline=True, files=[a])
            double = daily_scanner.scan(dry_run=True, offline=True, files=[a, b])

            self.assertGreater(double.cross_file_duplicates, 0)
            self.assertFalse(single.signals.empty)
            self.assertEqual(
                float(single.signals["value"].sum()),
                float(double.signals["value"].sum()),
                "a repeated export inflated the totals",
            )
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class TestWhaleGate(unittest.TestCase):
    def test_percentage_path_requires_real_size(self):
        cfg = load_config()
        whale_value = float(cfg.get("scanner.whale_value_inr"))
        pct_min = float(cfg.get("scanner.whale_pct_min_value_inr"))
        self.assertLess(pct_min, whale_value)
        # a Rs 26 cr deal at 0.51% of equity must not qualify as a whale
        self.assertLess(264_400_000, pct_min)


if __name__ == "__main__":
    unittest.main(verbosity=2)
