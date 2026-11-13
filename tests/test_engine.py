from dataclasses import replace
from decimal import Decimal as D
import unittest

from arbwatch.engine import Limits, scan
from arbwatch.models import Level, money
from arbwatch.sources import demo
from arbwatch.execution import Fill, reconcile


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.books = demo(1000)
        self.limits = Limits()

    def test_example_all_in_profit(self):
        c, = scan(self.books, self.limits, 1000)
        self.assertEqual((c.quantity, c.cost, c.profit), (100, D("97.5"), D("2.5")))

    def test_depth_does_not_inflate_size(self):
        self.books[0] = replace(self.books[0], levels=(Level(D(".46"), 5), Level(D(".60"), 95)))
        c, = scan(self.books, replace(self.limits, min_profit=D(".01")), 1000)
        self.assertEqual(c.quantity, 5)
        self.assertEqual(c.profit, D(".125"))

    def test_fee_erases_opportunity(self):
        self.books[0] = replace(self.books[0], fee_per_contract=D(".05"))
        self.assertEqual(scan(self.books, self.limits, 1000), [])

    def test_cost_cap_includes_fees(self):
        c, = scan(self.books, replace(self.limits, max_cost=D("50")), 1000)
        self.assertEqual(c.quantity, 51)
        self.assertLessEqual(c.cost, D("50"))

    def test_rejects_invalid_comparisons(self):
        cases = [dict(observed_at=990), dict(observed_at=1001),
                 dict(observed_at=997), dict(healthy=False), dict(tradable=False),
                 dict(rules_verified=False), dict(fee_per_contract=None),
                 dict(settlement_group="other_rules"), dict(liquidity_pool="demo_pool_a"),
                 dict(venue="DEMO_A"), dict(levels=())]
        for change in cases:
            with self.subTest(change=change):
                books = [self.books[0], replace(self.books[1], **change)]
                self.assertEqual(scan(books, self.limits, 1000), [])

    def test_roi_uses_cost_not_payout(self):
        c, = scan(self.books, replace(self.limits, min_roi=D(".0255")), 1000)
        self.assertGreater(c.roi, D(".0255"))

    def test_no_float_nan_or_negative_prices(self):
        for value in [0.46, "NaN", "Infinity", True]:
            with self.assertRaises(ValueError):
                money(value)
        with self.assertRaises(ValueError):
            Level(D("-.1"), 1)
        with self.assertRaises(ValueError):
            Level(D(".5"), 1.5)

    def test_partial_fill_exposes_loss(self):
        r = reconcile(Fill(100, D("46"), D("1")), Fill(40, D("20"), D(".2")))
        self.assertEqual(r["state"], "UNHEDGED")
        self.assertEqual(r["unmatched_yes"], 60)
        self.assertEqual(r["worst_normal_settlement_pnl"], D("-27.2"))

    def test_matched_fill_is_not_realized_profit(self):
        r = reconcile(Fill(100, D("46"), D("1")), Fill(100, D("50"), D(".5")))
        self.assertEqual(r["state"], "MATCHED")
        self.assertEqual(r["worst_normal_settlement_pnl"], D("2.5"))
        self.assertFalse(r["realized"])
