"""Why an area's 1-year change in median moved: mix of homes sold, or similar homes selling for more (engine/price_why.py)."""
import math
import random
import unittest

from engine import price_why
from engine.schema import MULTI, SINGLE


def sale(key, price, kind=SINGLE, sqft=1200, yb=1925, date="2026-03-01"):
    return {"key": key, "price": price, "type": kind, "sqft": sqft, "yb": yb, "beds": 3, "date": date}


class ClassifyTests(unittest.TestCase):
    def test_three_answers(self):
        self.assertEqual(price_why.classify(10.0, 2.0, 4.0, 18.0), "mix")       # 80% of the change is mix
        self.assertEqual(price_why.classify(10.0, 6.0, 4.0, 18.0), "similar")   # 40% mix
        self.assertEqual(price_why.classify(10.0, 12.0, 4.0, 18.0), "similar")  # similar homes rose more than the median
        self.assertEqual(price_why.classify(-10.0, -1.0, -18.0, -3.0), "mix")   # falls read the same way
        self.assertEqual(price_why.classify(10.0, 9.0, -2.0, 22.0), "few")      # the range includes no change
        self.assertEqual(price_why.classify(10.0, None, 4.0, 18.0), "few")
        self.assertEqual(price_why.classify(None, 1.0, None, None), "few")

    def test_age_and_bed_bands(self):
        self.assertEqual(price_why.age_band(2025, 2026), "new")
        self.assertEqual(price_why.age_band(1920, 2026), "pre1940")
        self.assertEqual(price_why.age_band(None, 2026), "u")
        self.assertEqual(price_why.beds_band(2, True), "le2")
        self.assertEqual(price_why.beds_band(5, False), "u")


class DescribeTests(unittest.TestCase):
    def city(self, rnd, key_mix_now, lift):
        """Two windows of a city of three areas; area X sells more multi-family homes now (mix) unless lift."""
        now, before = [], []
        for key in ("X", "Y", "Z"):
            for i in range(200):
                kind = MULTI if (key == "X" and key_mix_now and i < 120) else SINGLE
                base = 300000 if kind == MULTI else 150000
                now.append(sale(key, base * (1 + lift * (key == "X")) * rnd.lognormvariate(0, 0.1), kind, date="2026-03-01"))
                kind_b = MULTI if (key == "X" and i < 20) else SINGLE
                base_b = 300000 if kind_b == MULTI else 150000
                before.append(sale(key, base_b * rnd.lognormvariate(0, 0.1), kind_b, date="2025-03-01"))
        return now, before

    def areas(self, now, before, yoy, low, high):
        return [{"key": "X", "medianYoY": yoy, "medianYoYLow": low, "medianYoYHigh": high}, {"key": "Y", "medianYoY": None}]

    def test_a_shift_to_dearer_homes_reads_as_mix(self):
        rnd = random.Random(1)
        now, before = self.city(rnd, True, 0.0)
        a = price_why.describe("nyc", self.areas(now, before, 90.0, 60.0, 120.0), now, before)
        self.assertEqual(a[0]["medianYoYWhy"], "mix")
        self.assertLess(abs(a[0]["medianYoYSimilar"]), 5)
        self.assertIsNone(a[1]["medianYoYWhy"])        # no published change, no description

    def test_same_homes_dearer_reads_as_similar(self):
        rnd = random.Random(2)
        now, before = self.city(rnd, False, 0.2)
        a = price_why.describe("nyc", self.areas(now, before, 20.0, 15.0, 25.0), now, before)
        self.assertEqual(a[0]["medianYoYWhy"], "similar")
        self.assertGreater(a[0]["medianYoYSimilar"], 10)
        self.assertTrue(math.isfinite(a[0]["medianYoYSimilar"]))


if __name__ == "__main__":
    unittest.main()
