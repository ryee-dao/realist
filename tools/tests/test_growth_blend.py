"""Pure helpers of tools/growth_blend.py: mix-adjusted change, repeat-sales fit, blend, pairs, placebo shuffle."""
import math
import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import growth_blend as g  # noqa: E402
from engine import analytics as A, stats as S  # noqa: E402


def item(window, price, typ="Single family", size="m"):
    return (window, math.log(price), ((typ, size), (typ,)))


class MixAdjusted(unittest.TestCase):
    def test_mix_shift_moves_median_not_x(self):
        rnd = random.Random(1)
        small = lambda: 100000 * math.exp(rnd.gauss(0, 0.1))
        big = lambda: 300000 * math.exp(rnd.gauss(0, 0.1))
        before = [item(1, small(), size="s") for _ in range(45)] + [item(1, big(), size="l") for _ in range(15)]
        after = [item(0, small(), size="s") for _ in range(15)] + [item(0, big(), size="l") for _ in range(45)]
        x, se = g.x_est(before + after)
        m = math.log(g.q(sorted(math.exp(i[1]) for i in after), 0.5) / g.q(sorted(math.exp(i[1]) for i in before), 0.5))
        self.assertGreater(m, 0.5)          # the median jumps with the mix
        self.assertLess(abs(x), 3 * se)     # the mix-adjusted change does not
        self.assertLess(se, 0.1)

    def test_thin_cells_fall_back_to_remainder(self):
        items = [item(0, 100000 + i, size="s") for i in range(3)] + [item(1, 90000 + i, size="l") for i in range(3)]
        x, _ = g.x_est(items)   # no cell has 5 a side: one remainder stratum = change in median log price
        self.assertAlmostEqual(x, math.log(100001) - math.log(90001), places=6)

    def test_none_when_nothing_usable(self):
        self.assertIsNone(g.x_est([item(0, 100000)]))


class RepeatSales(unittest.TestCase):
    def test_matches_engine_index(self):
        rnd = random.Random(2)
        true = [0.0, 0.05, 0.12, 0.10, 0.18]
        pairs = []
        for _ in range(400):
            t1 = rnd.randrange(4)
            t2 = rnd.randrange(t1 + 1, 5)
            pairs.append((t1, t2, true[t2] - true[t1] + rnd.gauss(0, 0.1)))
        levels, _ = S.repeat_sales_index(pairs, 5)
        fit = g.r_fit(pairs, 5, 1)
        self.assertAlmostEqual(fit["est"], math.log(levels[4] / levels[3]), places=9)
        self.assertAlmostEqual(g.r_fit(pairs, 5, 4)["est"], math.log(levels[4] / levels[0]), places=9)
        self.assertLess(abs(fit["est"] - 0.08), 4 * fit["se"])
        self.assertTrue(g.r_ok(fit, g.R_RELAXED))

    def test_standard_error_is_calibrated(self):
        rnd = random.Random(3)
        zs = []
        for _ in range(200):
            pairs = []
            for _ in range(60):
                t1 = rnd.randrange(3)
                t2 = rnd.randrange(t1 + 1, 4)
                pairs.append((t1, t2, rnd.gauss(0, 0.2)))
            f = g.r_fit(pairs, 4, 1)
            zs.append(f["est"] / f["se"])
        sd = math.sqrt(sum(z * z for z in zs) / len(zs))
        self.assertTrue(0.8 < sd < 1.2, sd)

    def test_pairs_match_engine(self):
        rnd = random.Random(4)
        rows = []
        for p in range(300):
            for _ in range(rnd.choice([1, 2, 2, 3])):
                y, m = rnd.randrange(2019, 2026), rnd.randrange(1, 13)
                rows.append({"month": f"{y}-{m:02d}", "date": f"{y}-{m:02d}-15", "price": rnd.randrange(50, 500) * 1000,
                             "type": "Single family", "key": f"a{p % 7}|", "address": f"{p} Main St", "parcel": f"P{p}"})
        rows.sort(key=lambda r: r["date"])
        mine, periods = g.repeat_pairs_p(rows, "2025-12")
        theirs, periods2 = A.repeat_pairs(rows, "2025-12")
        self.assertEqual(periods, periods2)
        self.assertEqual(sorted(p[:4] for p in mine), sorted(theirs))
        longer, _ = g.repeat_pairs_p(rows, "2025-12", min_gap=24)
        self.assertLess(len(longer), len(mine))


class Blend(unittest.TestCase):
    def test_independent_equal_noise_is_the_average(self):
        est, se, w = g.blend([(0.1, 0.05), (0.3, 0.05)], [[0.0025, 0], [0, 0.0025]])
        self.assertAlmostEqual(est, 0.2)
        self.assertAlmostEqual(se, 0.05 / math.sqrt(2))
        self.assertEqual(w, [0.5, 0.5])

    def test_negative_weight_is_dropped(self):
        # strongly correlated, unequal noise: GLS would put a negative weight on the noisier one
        a, b, r = 0.03, 0.06, 0.9
        est, se, w = g.blend([(0.1, a), (0.4, b)], [[a * a, r * a * b], [r * a * b, b * b]])
        self.assertEqual(w, [1.0, 0.0])
        self.assertAlmostEqual(est, 0.1)

    def test_blends_for_uses_r_where_present(self):
        base = {"M": (0.10, 0.05), "X": (0.06, 0.05), "Xt": (0.08, 0.05), "Rr": (0.0, 0.05)}
        out = g.blends_for(base, {"X": 0.5, "Xt": 0.5})
        self.assertLess(out["BMXR"][0], out["BMX"][0])
        self.assertNotIn("BMXpR", out)


class Helpers(unittest.TestCase):
    def test_spearman_with_ties(self):
        self.assertAlmostEqual(g.spearman([1, 2, 2, 3], [1, 2, 2, 3]), 1.0)
        self.assertAlmostEqual(g.spearman([1, 2, 3], [3, 2, 1]), -1.0)

    def test_shuffle_keeps_counts(self):
        ds = {"areas": {k: {"sales": [(i, i % 2, 0.0, 1.0, None, None, None) for i in range(n)],
                            "pairs": [(i, 0, 1, 0.1) for i in range(n // 3)]} for k, n in (("a", 30), ("b", 12))}}
        sh = g.shuffled(ds, random.Random(5))
        for k in ds["areas"]:
            for w in (0, 1):
                self.assertEqual(sum(1 for s in sh["areas"][k]["sales"] if s[1] == w),
                                 sum(1 for s in ds["areas"][k]["sales"] if s[1] == w))
            self.assertEqual(len(sh["areas"][k]["pairs"]), len(ds["areas"][k]["pairs"]))

    def test_compare_rule(self):
        y1 = [{"M": (0.5, 10.0), "X": (0.6, 9.0)} for _ in range(10)]
        y2 = [{"_n": 20, "M": (0.4, 5.0), "X": (0.4, 5.0)} for _ in range(10)]
        self.assertTrue(g.compare(y1, y2, "X")["pass"])
        y2_thin = [{"_n": 10, "M": (0.4, 5.0), "X": (0.5, 4.0)} for _ in range(10)]
        self.assertFalse(g.compare(y1, y2_thin, "X")["pass"])   # too few truth areas: cannot show "not worse"
        y1_smooth = [{"M": (0.5, 10.0), "X": (0.4, 5.0)} for _ in range(10)]
        self.assertFalse(g.compare(y1_smooth, y2, "X")["pass"])  # smaller differences but worse ranks: no pass


if __name__ == "__main__":
    unittest.main()
