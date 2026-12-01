"""The pure helpers of tools/driver_stress.py: BH q-values, verdict rules, resale flags, folds, quantiles."""
import math
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import driver_stress as ds  # noqa: E402


class BenjaminiHochberg(unittest.TestCase):
    def test_known_values(self):
        q = ds.bh_qvalues([0.01, 0.04, 0.03, 0.20])
        self.assertAlmostEqual(q[0], 0.04)
        self.assertAlmostEqual(q[1], 0.04 * 4 / 3)
        self.assertAlmostEqual(q[2], 0.04 * 4 / 3)     # monotone: never above the next rank's
        self.assertAlmostEqual(q[3], 0.20)

    def test_p_two_sided(self):
        self.assertAlmostEqual(ds.p_two_sided(1.959963984540054), 0.05, places=6)
        self.assertAlmostEqual(ds.p_two_sided(0), 1.0)


class Verdict(unittest.TestCase):
    def test_solid(self):
        v, why = ds.verdict(10.0, 0.001, {"a": 9.0, "b": 11.5})
        self.assertEqual(v, "solid")
        self.assertEqual(why, [])

    def test_soft_needs_both_relative_and_absolute_move(self):
        self.assertEqual(ds.verdict(10.0, 0.001, {"a": 5.0})[0], "direction solid, size soft")
        self.assertEqual(ds.verdict(1.2, 0.001, {"a": 0.6})[0], "solid")      # a third, but under 1 point

    def test_flip_and_q(self):
        self.assertEqual(ds.verdict(5.0, 0.001, {"a": -2.0})[0], "not reliable")
        self.assertEqual(ds.verdict(5.0, 0.001, {"a": -0.2})[0], "direction solid, size soft")   # near zero: no flip
        self.assertEqual(ds.verdict(5.0, 0.2, {"a": 5.0})[0], "not reliable")


class ResaleFlags(unittest.TestCase):
    def test_flags_earlier_sale_of_big_resale_only(self):
        sales = [("p1", 0, 11.0, 0), ("p1", 300, 11.0 + math.log(1.6), 1),   # flip: flag sale 0
                 ("p2", 0, 12.0, 2), ("p2", 200, 12.1, 3),                    # ordinary resale
                 ("p3", 0, 11.0, 4), ("p3", 5000, 12.0, 5),                   # too far apart
                 ("", 0, 10.0, 6), ("", 10, 12.0, 7)]                         # no parcel
        self.assertEqual(ds.resale_flags(sales), {0})


class Helpers(unittest.TestCase):
    def test_fold_is_deterministic_and_spread(self):
        folds = [ds.fold_of(f"parcel{i}", 5, 7) for i in range(1000)]
        self.assertEqual(folds, [ds.fold_of(f"parcel{i}", 5, 7) for i in range(1000)])
        self.assertTrue(all(150 < folds.count(k) < 250 for k in range(5)))

    def test_quantile_and_sd(self):
        self.assertEqual(ds.quantile([3, 1, 2, 4, 5], 0.5), 3)
        self.assertAlmostEqual(ds.quantile([0, 10], 0.25), 2.5)
        self.assertAlmostEqual(ds.sd([1, 2, 3, 4]), math.sqrt(5 / 3))
        self.assertIsNone(ds.sd([1]))


if __name__ == "__main__":
    unittest.main()
