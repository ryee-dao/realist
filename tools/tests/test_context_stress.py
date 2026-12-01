"""Small checks of tools/context_stress.py: the grading port, the statistics helpers, polygons, the catchment rule,
and the NYC reporting-lag sum. No network, no store."""
import math
import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import context_stress as c  # noqa: E402


class Grading(unittest.TestCase):
    def test_percentiles_match_grades_ts(self):
        p = c.percentiles({"a": 1, "b": 2, "c": 2, "d": 3, "e": None})
        self.assertEqual((p["a"], p["b"], p["c"], p["d"]), (12.5, 50, 50, 87.5))
        self.assertNotIn("e", p)

    def test_fewer_incidents_grade_higher(self):
        g = c.grades_fewer({f"x{i}": float(i) for i in range(10)})
        self.assertEqual(g["x0"], "A")
        self.assertEqual(g["x9"], "E")

    def test_tier_shares(self):
        t = [c.tier_of(i, 100) for i in range(100)]
        self.assertEqual([t.count(x) for x in "SABCD"], [10, 20, 30, 25, 15])

    def test_grade_changes_identical(self):
        r = {f"x{i}": float(i) for i in range(20)}
        g = c.grade_changes(r, dict(r))
        self.assertEqual((g["same"], g["twoPlus"], g["spearman"]), (100.0, 0, 1.0))


class Stats(unittest.TestCase):
    def test_spearman_monotone(self):
        self.assertAlmostEqual(c.spearman([1, 2, 3, 4], [10, 20, 30, 400]), 1.0)
        self.assertAlmostEqual(c.spearman([1, 2, 3, 4], [4, 3, 2, 1]), -1.0)

    def test_norm_ppf(self):
        self.assertAlmostEqual(c.norm_ppf(0.975), 1.959964, places=4)
        self.assertAlmostEqual(c.norm_ppf(0.05), -1.644854, places=4)

    def test_poisson_range_brackets_count(self):
        lo, hi = c.poisson_range(100)
        self.assertTrue(80 < lo < 100 < hi < 120)
        lo, hi = c.poisson_range(0)
        self.assertEqual(lo, 0.0)
        self.assertAlmostEqual(hi, 3.0, delta=0.15)       # exact 90% upper bound is 2.996

    def test_poisson_sampler_mean(self):
        rnd = random.Random(1)
        for lam in (3, 400):
            m = sum(c.poisson(rnd, lam) for _ in range(4000)) / 4000
            self.assertAlmostEqual(m, lam, delta=0.05 * lam + 0.1)

    def test_wls_recovers_line(self):
        X = [[1, x] for x in range(10)]
        y = [2 + 3 * x for x in range(10)]
        b = c.wls(X, y)
        self.assertAlmostEqual(b[0], 2, places=4)
        self.assertAlmostEqual(b[1], 3, places=4)


class Geometry(unittest.TestCase):
    SQUARE = [[[0, 0], [2, 0], [2, 2], [0, 2], [0, 0]], [[0.5, 0.5], [1, 0.5], [1, 1], [0.5, 1], [0.5, 0.5]]]

    def test_point_in_polygon_with_hole(self):
        self.assertTrue(c.point_in_poly(1.5, 1.5, self.SQUARE))
        self.assertFalse(c.point_in_poly(0.75, 0.75, self.SQUARE))     # in the hole
        self.assertFalse(c.point_in_poly(3, 1, self.SQUARE))

    def test_nearest_respects_reach(self):
        geo = {"a": {"centre": (40.0, -75.0), "radius": 0.6}, "b": {"centre": (40.1, -75.0), "radius": 0.6}}
        near = c.make_nearest(geo)
        self.assertEqual(near((40.001, -75.0)), "a")
        self.assertEqual(near((40.099, -75.0)), "b")
        self.assertIsNone(near((40.05, -75.0)))      # ~5.5 km from both: beyond max(1 km, 1.6 x radius)

    def test_window(self):
        self.assertEqual(c.window("2026-10", 0), ("2025-11-01", "2026-11-01"))
        self.assertEqual(c.window("2026-10", 2), ("2023-11-01", "2024-11-01"))


class Lag(unittest.TestCase):
    def test_all_same_month_means_no_shortfall(self):
        rows = [{"m": f"2024-{m:02d}-01T00:00:00.000", "r": f"2024-{m:02d}-01T00:00:00.000", "n": "100"} for m in range(1, 13)]
        out = c.nyc_lag(rows, "2026-09")
        self.assertEqual(out["windowShortfallPct"], 0.0)

    def test_half_late_by_a_month(self):
        rows = []
        for m in range(1, 12):
            rows.append({"m": f"2024-{m:02d}-01", "r": f"2024-{m:02d}-01", "n": "50"})
            rows.append({"m": f"2024-{m:02d}-01", "r": f"2024-{m + 1:02d}-01", "n": "50"})
        out = c.nyc_lag(rows, "2026-09")
        self.assertAlmostEqual(out["windowShortfallPct"], 50 / 12, places=1)    # only the last month is half missing


class Wording(unittest.TestCase):
    def test_place_words_caught(self):
        self.assertTrue(c.FAR.search("a safe neighborhood"))
        self.assertTrue(c.FAR.search("Bad area"))
        self.assertFalse(c.FAR.search("Fewer reported incidents grade higher"))


if __name__ == "__main__":
    unittest.main()
