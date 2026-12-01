"""Pure helpers of tools/short_term.py: ranks, (partial) Spearman, half splits, flip flags, power."""
import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import short_term as s  # noqa: E402


def sale(day, price, parcel, key="A|", unit=""):
    return (day, day // 30, price, parcel, key, "", "Single family", unit)


class Stats(unittest.TestCase):
    def test_ranks_ties(self):
        self.assertEqual(s.ranks([3, 1, 3, 2]), [3.5, 1.0, 3.5, 2.0])

    def test_spearman_monotone(self):
        self.assertAlmostEqual(s.spearman([1, 2, 3, 4, 5], [10, 20, 30, 40, 1000]), 1.0)
        self.assertAlmostEqual(s.spearman([1, 2, 3, 4, 5], [5, 4, 3, 2, 1]), -1.0)

    def test_partial_removes_common_driver(self):
        rng = random.Random(1)
        z = [rng.random() for _ in range(400)]
        x = [v + 0.05 * rng.random() for v in z]
        y = [v + 0.05 * rng.random() for v in z]
        self.assertGreater(s.spearman(x, y), 0.9)
        self.assertLess(abs(s.partial_spearman(x, y, [z])), 0.2)

    def test_binom_half_bounds_and_mean(self):
        rng = random.Random(2)
        draws = [s.binom_half(1000, rng) for _ in range(500)]
        self.assertTrue(all(0 <= d <= 1000 for d in draws))
        self.assertAlmostEqual(sum(draws) / len(draws), 500, delta=5)
        self.assertEqual(s.binom_half(0, rng), 0)

    def test_power_shrinks_with_areas(self):
        self.assertGreater(s.power_min_rho([60, 60]), s.power_min_rho([240, 240]))
        self.assertGreaterEqual(s.power_min_rho([1000, 1000]), 0.2)   # the 0.2 bar binds with many areas


class Flips(unittest.TestCase):
    def test_backward_flip_and_rerecord(self):
        sales = sorted([sale(1000, 100000, "p1"), sale(1200, 250000, "p1"),          # flip (200 days)
                        sale(1000, 100000, "p2"), sale(1050, 100000, "p2"),          # same-price re-record: one sale
                        sale(1000, 100000, "p3"), sale(2000, 150000, "p3")])         # 1000 days: not a flip
        eligible, flip, forward = s.sale_flags(sales)
        flips = [sales[i][3] for i in range(len(sales)) if flip[i]]
        self.assertEqual(flips, ["p1"])
        self.assertEqual(sum(eligible), 5)
        self.assertEqual(forward, [(1000, 1200)])

    def test_multi_unit_parcel_left_out(self):
        sales = sorted([sale(1000, 100000, "p1", unit="1"), sale(1100, 200000, "p1", unit="2")])
        eligible, flip, _ = s.sale_flags(sales)
        self.assertEqual(sum(eligible), 0)
        self.assertEqual(sum(flip), 0)


if __name__ == "__main__":
    unittest.main()
