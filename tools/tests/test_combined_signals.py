"""Pure helpers of tools/combined_signals.py: ranks, pooled correlation, Holm, neighbours, candidate rules."""
import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import combined_signals as cs  # noqa: E402


class Stats(unittest.TestCase):
    def test_pct_ranks_ties(self):
        self.assertEqual(cs.pct_ranks([3, 1, 3, 2]), [0.75, 0.125, 0.75, 0.375])

    def test_pooled_rho_perfect_and_reversed(self):
        s = [cs.summarize([1, 2, 3, 4, 5], [2, 4, 6, 8, 10]), cs.summarize([5, 1, 3], [50, 10, 30])]
        self.assertAlmostEqual(cs.pooled_rho(s), 1.0)
        s = [cs.summarize([1, 2, 3, 4, 5], [5, 4, 3, 2, 1])]
        self.assertAlmostEqual(cs.pooled_rho(s), -1.0)

    def test_pooled_rho_ignores_origin_levels(self):
        # same within-origin order, very different levels between origins: still perfect
        s = [cs.summarize([1, 2, 3], [100, 200, 300]), cs.summarize([1000, 2000, 3000], [-5, -4, -3])]
        self.assertAlmostEqual(cs.pooled_rho(s), 1.0)

    def test_fifths(self):
        x = list(range(10))
        y = [0] * 2 + [5] * 6 + [10] * 2
        self.assertAlmostEqual(cs.summarize(x, y)[6], 10.0)

    def test_holm(self):
        self.assertEqual(cs.holm([0.01, 0.04, 0.03]), [0.03, 0.06, 0.06])
        self.assertEqual(cs.holm([None, 0.02]), [None, 0.02])

    def test_bootstrap_null_interval_covers_zero(self):
        rng = random.Random(3)
        sums = []
        for _ in range(8):
            x = [rng.random() for _ in range(60)]
            y = [rng.random() for _ in range(60)]
            sums.append(cs.summarize(x, y))
        d, _, _ = cs.boot_origins(sums, 400, rng)
        lo, hi, p = cs.ci_p(d)
        self.assertLess(lo, 0)
        self.assertGreater(hi, 0)


class Rules(unittest.TestCase):
    def test_neighbours(self):
        pts = {"a": (40.0, -75.0), "b": (40.01, -75.0), "c": (40.02, -75.0), "d": (40.5, -75.0)}
        nb = cs.neighbour_sets(pts, "A", k=2)
        self.assertEqual(sorted(nb["a"]), ["b", "c"])
        nb = cs.neighbour_sets(pts, "B", radius=3.0, rmin=2)
        self.assertEqual(sorted(nb["b"]), ["a", "c"])
        self.assertNotIn("d", nb)

    def test_candidates_and_outcome(self):
        def series(start, rate):
            return {m: start * (1 + rate) ** ((m - cs.mi("2015-01")) / 12) for m in range(cs.mi("2015-01"), cs.mi("2020-01"))}
        zhvi = {f"0000{i}": ("philadelphia", series(100, 0.02 * i)) for i in range(1, 6)}
        zori = {f"0000{i}": ("philadelphia", series(10, 0.03)) for i in range(1, 6)}
        cents = {z: (40.0 + 0.01 * i, -75.0) for i, z in enumerate(sorted(zhvi))}
        mk = cs.Market(zhvi, zori, cents)
        t = cs.dec(2017)
        c0 = mk.signal("C0", "philadelphia", t)
        self.assertAlmostEqual(c0["00003"], 6.0, places=6)
        c1 = mk.signal("C1", "philadelphia", t)
        self.assertAlmostEqual(c1["00003"], -3.0, places=6)
        c2 = mk.signal("C2", "philadelphia", t)
        self.assertEqual([c2[z] for z in sorted(c2)], [0, 0, 0, 1, 1])   # rents all equal: no rent sign
        y, m = mk.outcome("philadelphia", t)
        self.assertAlmostEqual(y["00003"], 0.0, places=6)               # the median ZIP
        self.assertGreater(y["00005"], 0)

    def test_to_area_coverage(self):
        self.assertIsNone(cs.to_area({"a": 1.0}, {"a": 4, "b": 6}))
        self.assertAlmostEqual(cs.to_area({"a": 1.0, "b": 3.0}, {"a": 1, "b": 3, "c": 1}), 2.5)


if __name__ == "__main__":
    unittest.main()
