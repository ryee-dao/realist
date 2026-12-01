"""Pure helpers of tools/growth_why.py: like-for-like adjustment, flip flag, stratified comparison, pooling, pass rule,
descriptive classification."""
import math
import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import growth_why as g  # noqa: E402


def sale(price, typ="Single family", sqft=1000, yb=1920, year=2022, beds=3, parcel="", date=None, sid=0):
    r = {"price": price, "lp": math.log(price), "type": typ, "sqft": sqft, "yb": yb, "beds": beds, "parcel": parcel,
         "date": date or f"{year}-06-01", "id": sid}
    r["age"] = g.age_band(yb, year)
    r["bedb"] = g.beds_band(beds, True)
    r["flip"] = False
    return r


class LikeForLike(unittest.TestCase):
    def test_mix_shift_moves_median_not_lfl(self):
        # same prices for each kind of home in both years; the later year sells more big homes
        small = [sale(100000 + i, sqft=800 + i) for i in range(60)]
        big = [sale(300000 + i, sqft=2400 + i) for i in range(60)]
        before = small[:45] + big[:15]
        after = small[:15] + big[:45]
        nm = g.norms(before + after)
        a, b = g.summ(after, nm), g.summ(before, nm)
        self.assertGreater(g.d100(a["med"], b["med"]), 50)
        self.assertLess(abs(g.d100(a["res"], b["res"])), 5)

    def test_real_rise_shows_in_lfl(self):
        before = [sale(100000 + 1000 * i, sqft=800 + 10 * i) for i in range(60)]
        after = [sale((100000 + 1000 * i) * 1.2, sqft=800 + 10 * i) for i in range(60)]
        nm = g.norms(before + after)
        x = g.d100(g.summ(after, nm)["res"], g.summ(before, nm)["res"])
        self.assertAlmostEqual(x, math.log(1.2) * 100, delta=3)

    def test_age_band(self):
        self.assertEqual(g.age_band(2022, 2022), "new")
        self.assertEqual(g.age_band(2021, 2022), "new")
        self.assertEqual(g.age_band(1900, 2022), "pre1940")
        self.assertEqual(g.age_band(None, 2022), "u")
        self.assertEqual(g.age_band(2030, 2022), "u")


class Flips(unittest.TestCase):
    def test_quick_big_resale_only(self):
        rs = [sale(100000, parcel="p", date="2021-01-10"), sale(200000, parcel="p", date="2022-01-10"),
              sale(100000, parcel="q", date="2021-01-10"), sale(120000, parcel="q", date="2022-01-10"),
              sale(100000, parcel="z", date="2018-01-10"), sale(300000, parcel="z", date="2022-01-10")]
        g.flag_flips(rs)
        self.assertEqual([r["flip"] for r in rs], [False, True, False, False, False, False])


class Compare(unittest.TestCase):
    def test_stratified_diff_removes_level(self):
        # within each stratum the signal adds 2; the signal is far more common in the cheap stratum, which does +10
        items = [("cheap", True, 12.0)] * 8 + [("cheap", False, 10.0)] * 3 + [("dear", True, 2.0)] * 3 + [("dear", False, 0.0)] * 8
        d = g.stratified_diff(items)
        self.assertAlmostEqual(d["diff"], 2.0)
        self.assertEqual(d["beat"], 1.0)

    def test_thin_is_none(self):
        self.assertIsNone(g.stratified_diff([("a", True, 1.0)] * 4 + [("a", False, 0.0)] * 10))

    def test_bootstrap_se(self):
        rnd = random.Random(1)
        items = [("a", True, rnd.gauss(1, 1)) for _ in range(30)] + [("a", False, rnd.gauss(0, 1)) for _ in range(30)]
        d = g.stratified_diff(items, boot=300, rnd=random.Random(2))
        self.assertAlmostEqual(d["se"], math.sqrt(2 / 30), delta=0.08)

    def test_pool_uses_larger_se(self):
        cells = [("x", "1", {"diff": 1.0, "se": 0.1, "beat": 0.6, "n_with": 5, "n_without": 5}),
                 ("y", "1", {"diff": 5.0, "se": 0.1, "beat": 0.6, "n_with": 5, "n_without": 5}),
                 ("z", "1", {"diff": -3.0, "se": 0.1, "beat": 0.6, "n_with": 5, "n_without": 5})]
        p = g.pool(cells)
        self.assertAlmostEqual(p["diff"], 1.0)
        self.assertAlmostEqual(p["se"], 4 / math.sqrt(3))


class PassRule(unittest.TestCase):
    def conf(self, diff, se, cities):
        return {"diff": diff, "se": se, "z": diff / se, "cells": 6, "city_mean": cities}

    def test_levels(self):
        ch = {"diff": 1.0}
        self.assertEqual(g.verdict(1, self.conf(4, 1, {"a": 1, "b": 1, "c": -1}), ch), "holds")
        self.assertEqual(g.verdict(1, self.conf(4, 1, {"a": 1, "b": 1, "c": -1}), {"diff": -1}), "suggestive")
        self.assertEqual(g.verdict(1, self.conf(2, 1, {"a": 1, "b": 1, "c": 1}), ch), "suggestive")
        self.assertEqual(g.verdict(1, self.conf(2, 1, {"a": 1, "b": -1, "c": -1}), ch), "no evidence")
        self.assertEqual(g.verdict(1, self.conf(-2, 1, {"a": -1, "b": -1, "c": -1}), ch), "contradicted")
        self.assertEqual(g.verdict(-1, self.conf(-2, 1, {"a": -1, "b": -1, "c": 1}), ch), "suggestive")
        self.assertEqual(g.verdict(1, None, ch), "no evidence")


class Classify(unittest.TestCase):
    def test_categories(self):
        self.assertEqual(g.classify(20, 2, 5, 35), "mostly different homes")
        self.assertEqual(g.classify(20, 18, 5, 35), "mostly like-for-like")
        self.assertEqual(g.classify(20, 10, 5, 35), "both")
        self.assertEqual(g.classify(20, 18, -5, 35), "too few sales to tell")
        self.assertEqual(g.classify(-20, -2, -35, -5), "mostly different homes")
        self.assertEqual(g.classify(20, 30, 5, 35), "mostly like-for-like")


class Prereg(unittest.TestCase):
    def test_block_has_pass_rule(self):
        t = g.prereg_text()
        self.assertIn("Pass rule", t)
        self.assertIn("sha256", t)


if __name__ == "__main__":
    unittest.main()
