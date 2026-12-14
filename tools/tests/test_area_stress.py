"""The Python port of grades.ts in tools/area_stress.py must give the answers the site gave at the 2026-11-26 run, on the
earlier five groups S-D (cases from web/src/lib/grades.test.mjs as it was then; the site now shows fifths), plus the
small statistics helpers."""
import math
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import area_stress as a  # noqa: E402


class Percentiles(unittest.TestCase):
    def test_ties_and_ends(self):
        items = [(f"a{i}", v) for i, v in enumerate([1, 2, 2, 3])]
        p = a.percentiles(items, lambda v: v)
        self.assertEqual(p["a0"], 12.5)
        self.assertEqual(p["a1"], 50)
        self.assertEqual(p["a2"], 50)
        self.assertEqual(p["a3"], 87.5)
        self.assertEqual(a.percentiles([("x", 5), ("y", 5)], lambda v: v)["x"], 50)

    def test_missing_left_out(self):
        p = a.percentiles([("x", 1), ("y", None)], lambda v: v)
        self.assertNotIn("y", p)


class Tiers(unittest.TestCase):
    def test_boundary_tie_goes_up(self):
        self.assertEqual(a.tiers_for_sorted([90, 80, 80, 70, 60, 50, 40, 30, 20, 10])[:3], ["S", "A", "A"])
        self.assertEqual(a.tiers_for_sorted([90, 90, 80, 70, 60, 50, 40, 30, 20, 10])[:3], ["S", "S", "A"])

    def test_shares(self):
        t = [a.tier_of(i, 100) for i in range(100)]
        self.assertEqual([t.count(x) for x in "SABCD"], [10, 20, 30, 25, 15])

    def test_geo_mean_less_compensatory(self):
        w = {"yield": 5, "growth1": 1, "growth5": 1, "price": 2, "activity": 2, "crime": 5}
        X = {"yield": 95, "growth1": 70, "growth5": 70, "price": 90, "activity": 70, "crime": 30}
        geo = lambda p: a.geo_mean([(p[f], w[f]) for f in a.FACTORS])  # noqa: E731
        self.assertLess(geo(X), geo({f: 65 for f in a.FACTORS}))

    def test_js_round(self):
        self.assertEqual(a.js_round(2.5), 3)
        self.assertEqual(a.js_round(-2.5), -2)


class Screener(unittest.TestCase):
    def area(self, k, **kw):
        base = {"key": k, "sales12": 100, "median12": 200000, "priceGrowth1": 1.0, "priceGrowth5": 10.0, "yield": 8.0,
                "violentRate": 5.0, "propertyRate": 30.0, "listings": None, "medianYoY": None, "change5y": None}
        base.update(kw)
        return base

    def test_min_sales_and_guard(self):
        areas = [self.area(f"r{i}", **{"yield": 5 + i, "violentRate": 20.0 - i}) for i in range(20)]
        areas[19]["violentRate"] = 30.0     # best yield, worst incidents
        w = {"yield": 5, "growth1": 0, "growth5": 0, "price": 0, "activity": 0, "crime": 4}
        out = a.screener(areas, w)
        self.assertNotEqual(out["r19"][0], "S")        # weak on a weight-4 factor: never S
        self.assertEqual(sum(t == "S" for t, _, _ in out.values()), 2)
        self.assertNotIn("x", a.screener(areas + [self.area("x", sales12=29)], a.PRESETS["rental"]))


class Stats(unittest.TestCase):
    def test_spearman(self):
        self.assertAlmostEqual(a.spearman([(i, i * i) for i in range(10)]), 1.0)
        self.assertAlmostEqual(a.spearman([(i, -i) for i in range(10)]), -1.0)

    def test_beat_share(self):
        self.assertEqual(a.beat_share([3, 4], [1, 2]), 1.0)
        self.assertEqual(a.beat_share([1], [1]), 0.5)

    def test_eb_shrink_pulls_noisy_more(self):
        obs = {"a": 10.0, "b": 10.0, "c": -10.0, "d": 0.0, "e": 0.0, "f": 0.0}
        se = {"a": 1.0, "b": 8.0, "c": 1.0, "d": 1.0, "e": 1.0, "f": 1.0}
        shr, tau2, _ = a.eb_shrink(obs, se)
        self.assertGreater(tau2, 0)
        self.assertGreater(shr["a"], shr["b"])

    def test_se_median_change(self):
        self.assertAlmostEqual(a.se_median_change(100, 0.5, 100, 0.5), 1.2533 * math.sqrt(0.005))
        self.assertIsNone(a.se_median_change(0, 0.5, 10, 0.5))


if __name__ == "__main__":
    unittest.main()
