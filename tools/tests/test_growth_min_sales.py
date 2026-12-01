"""Pure helpers of tools/growth_min_sales.py: bootstrap and split-half widths, bins, grade cuts, the threshold rule;
and tools/incident_swing.count_check."""
import math
import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import growth_min_sales as g  # noqa: E402


def lognormal(rnd, n, mu=12.0, sd=0.6):
    return [math.exp(rnd.gauss(mu, sd)) for _ in range(n)]


class Widths(unittest.TestCase):
    def test_width_shrinks_with_sales(self):
        rnd = random.Random(1)
        avg = lambda n: sum(g.width80(g.boot_changes(lognormal(rnd, n), lognormal(rnd, n), 200, rnd)) for _ in range(10)) / 10  # noqa: E731
        small, big = avg(20), avg(320)
        self.assertGreater(small, 2.5 * big)          # ~ sqrt(16) = 4 in theory

    def test_bootstrap_matches_theory(self):
        # log-median sd ~ 1.2533 sd / sqrt(n); change of two: x sqrt(2); 8-in-10 width = 2 x 1.2816 x that
        rnd = random.Random(2)
        n, sd = 200, 0.6
        ws = [g.width80(g.boot_changes(lognormal(rnd, n, sd=sd), lognormal(rnd, n, sd=sd), 200, rnd)) for _ in range(8)]
        theory = 2 * g.Z80 * 1.2533 * sd * math.sqrt(2 / n)
        self.assertAlmostEqual(sum(ws) / len(ws), theory, delta=0.25 * theory)

    def test_split_half_agrees_with_bootstrap(self):
        rnd = random.Random(3)
        old, now = lognormal(rnd, 200), lognormal(rnd, 200)
        b = g.width80(g.boot_changes(old, now, 300, rnd))
        s = g.split_half_width(old, now, 200, rnd)
        self.assertAlmostEqual(s, b, delta=0.35 * b)
        self.assertIsNone(g.split_half_width([1, 2, 3], now, 5, rnd))


class Rule(unittest.TestCase):
    def test_bin_of(self):
        self.assertIsNone(g.bin_of(9))
        self.assertEqual(g.bin_of(10), 10)
        self.assertEqual(g.bin_of(99), 80)
        self.assertEqual(g.bin_of(1000), 150)

    def test_grade_cuts_and_index(self):
        cuts = g.grade_cuts([i / 100 for i in range(101)])
        self.assertAlmostEqual(cuts[0], 0.2)
        self.assertAlmostEqual(g.band_of(cuts), 0.2)
        self.assertEqual(g.grade_index(-1, cuts), 0)      # E
        self.assertEqual(g.grade_index(0.5, cuts), 2)     # C
        self.assertEqual(g.grade_index(0.9, cuts), 4)     # A

    def test_threshold_needs_every_higher_bin(self):
        bins = {10: {"pairs": 5, "w_median": 0.5}, 15: {"pairs": 5, "w_median": 0.18}, 20: {"pairs": 5, "w_median": 0.25},
                25: {"pairs": 5, "w_median": 0.15}, 30: {"pairs": 5, "w_median": 0.1}}
        self.assertEqual(g.threshold(bins, 0.2), 25)      # 15 passes alone but 20 above it fails
        self.assertIsNone(g.threshold({10: {"pairs": 3, "w_median": 0.9}}, 0.2))

    def test_summarise_bins(self):
        ps = [{"n": 12, "w": 0.4}, {"n": 14, "w": 0.2}, {"n": 40, "w": 0.1}, {"n": 5, "w": 9}, {"n": 41, "w": None}]
        out = g.summarise_bins(ps, "w", 0.3)
        self.assertEqual(out[10], {"pairs": 2, "w_median": 0.3, "share_within": 0.5})
        self.assertEqual(out[40]["pairs"], 1)
        self.assertNotIn(5, out)


class CountCheck(unittest.TestCase):
    def test_poisson_counts_swing_like_chance(self):
        import incident_swing as s
        rnd = random.Random(4)

        def pois(lam):
            # normal approximation is enough for lam >= 30
            return max(0, round(rnd.gauss(lam, math.sqrt(lam))))
        pop = {f"a{i}": 5000 for i in range(400)}
        lam = {k: 40 + 3 * i for i, k in enumerate(pop)}
        cur, prev = {k: pois(v) for k, v in lam.items()}, {k: pois(v) for k, v in lam.items()}
        out = s.count_check(pop, cur, prev, 0.0)
        z = [v["z2"] for v in out.values() if v["areas"] >= 15]
        self.assertTrue(all(0.6 < x < 1.5 for x in z), out)
        self.assertTrue(all(v["shown"] < 0.15 for v in out.values()), out)


if __name__ == "__main__":
    unittest.main()
