"""Area figures the Areas, Find areas and Market pages rank or flag: the 1-year change's likely range and the yield basis."""
import math
import random
import unittest

from engine import analytics, stats
from engine.schema import CONDO, SINGLE


class MedianChangeRangeTests(unittest.TestCase):
    def test_range_holds_the_change_and_narrows_with_more_sales(self):
        rnd = random.Random(3)
        draw = lambda n, m: sorted(rnd.lognormvariate(0, 0.5) * m for _ in range(n))   # noqa: E731
        small = stats.median_change_range(draw(25, 200000), draw(25, 220000))
        big = stats.median_change_range(draw(2000, 200000), draw(2000, 220000))
        self.assertLess(small[0], small[1])
        self.assertGreater(small[1] - small[0], big[1] - big[0])
        self.assertLess(big[0], 10.0)        # the true change, +10%, lies inside
        self.assertGreater(big[1], 10.0)
        self.assertGreater(big[0], 0)         # with 2,000 sales a side a 10% rise is clear
        self.assertLess(small[0], 0)          # with 25 a side it is not

    def test_too_few_sales_give_no_range(self):
        self.assertEqual(stats.median_change_range([1, 2, 3], [1, 2, 3, 4]), (None, None))


class FiveYearNoiseTests(unittest.TestCase):
    """The changes' noise (stats.boot_log_median_se; the older formula stats.log_median_se), the 5-year 8-in-10 range
    and the shrinkage weight (stats.shrink_weights)."""

    def test_boot_se_matches_simulated_spread_and_is_seeded(self):
        rnd = random.Random(11)
        for n in (15, 60, 61):
            draws = [sorted(rnd.lognormvariate(12, 0.6) for _ in range(n)) for _ in range(600)]
            logs = [math.log(analytics.quantile(d, 0.5)) for d in draws]
            mean = sum(logs) / len(logs)
            true_sd = math.sqrt(sum((x - mean) ** 2 for x in logs) / len(logs))
            typical = sorted(stats.boot_log_median_se(d) for d in draws[:200])[100]
            self.assertAlmostEqual(typical / true_sd, 1.0, delta=0.2)
        v = draws[0]
        self.assertEqual(stats.boot_log_median_se(v), stats.boot_log_median_se(list(v)))   # the same every build
        self.assertIsNone(stats.boot_log_median_se([5]))
        self.assertIsNone(stats.boot_log_median_se([0, 1, 2]))

    def test_boot_se_sees_mixed_homes_the_formula_misses(self):
        # half cheap homes, half dear ones (log prices 1.4 apart): the median sits in the gap between them and jumps
        # with which homes sold; the bell-curve formula reads the quartiles and calls it steady
        rnd = random.Random(4)
        mix = lambda n: sorted(rnd.lognormvariate(12 if rnd.random() < 0.5 else 13.4, 0.15) for _ in range(n))   # noqa: E731
        draws = [mix(80) for _ in range(600)]
        logs = [math.log(analytics.quantile(d, 0.5)) for d in draws]
        mean = sum(logs) / len(logs)
        true_sd = math.sqrt(sum((x - mean) ** 2 for x in logs) / len(logs))
        boot = sorted(stats.boot_log_median_se(d) for d in draws[:200])[100]
        formula = sorted(stats.log_median_se(d) for d in draws[:200])[100]
        self.assertAlmostEqual(boot / true_sd, 1.0, delta=0.25)
        self.assertLess(formula / true_sd, 0.75)

    def test_log_median_se_matches_simulated_spread_and_shrinks_with_sales(self):
        rnd = random.Random(11)
        draws = [sorted(rnd.lognormvariate(12, 0.6) for _ in range(60)) for _ in range(800)]
        logs = [math.log(analytics.quantile(d, 0.5)) for d in draws]
        mean = sum(logs) / len(logs)
        true_sd = math.sqrt(sum((x - mean) ** 2 for x in logs) / len(logs))
        typical = sorted(stats.log_median_se(d) for d in draws)[len(draws) // 2]
        self.assertAlmostEqual(typical / true_sd, 1.0, delta=0.15)     # the formula's figure is the real luck of a median
        big = sorted(rnd.lognormvariate(12, 0.6) for _ in range(960))
        self.assertAlmostEqual(stats.log_median_se(draws[0]) / stats.log_median_se(big), 4.0, delta=1.2)   # ~1/sqrt(n)
        self.assertIsNone(stats.log_median_se([5]))
        self.assertIsNone(stats.log_median_se([0, 1, 2]))

    def test_growth5_fields_floor_and_range(self):
        rnd = random.Random(5)
        old = [rnd.lognormvariate(12, 0.5) for _ in range(40)]
        now = [rnd.lognormvariate(12.2, 0.5) for _ in range(40)]
        f, noise = analytics.growth5(now, old)
        self.assertEqual(f["change5y"], analytics.pct_change(round(analytics.median(now)), round(analytics.median(old))))
        self.assertLess(f["change5yLow"], f["change5y"])
        self.assertGreater(f["change5yHigh"], f["change5y"])
        z80 = 1.2815515655446004    # 8 in 10: the range is the log change plus or minus 1.28 standard errors
        self.assertAlmostEqual(math.log(1 + f["change5yHigh"] / 100) - math.log(1 + f["change5yLow"] / 100), 2 * z80 * noise[1], places=2)
        thin, none = analytics.growth5(now, old[:analytics.GROWTH5_MIN_SALES - 1])
        self.assertEqual(thin, {"change5y": None, "change5yLow": None, "change5yHigh": None})
        self.assertIsNone(none)
        ok, _ = analytics.growth5(now, old[:analytics.GROWTH5_MIN_SALES])
        self.assertIsNotNone(ok["change5y"])      # published from the floor up, however thin

    def test_shrink_weights_method_of_moments(self):
        # real spread 0.10 (variance 0.01); half the areas measured with noise 0.10, half with 0.02
        rnd = random.Random(8)
        ses = [0.10, 0.02] * 2000
        vals = [rnd.gauss(0, 0.10) + rnd.gauss(0, s) for s in ses]
        real, ws = stats.shrink_weights(vals, ses)
        self.assertAlmostEqual(real, 0.01, delta=0.0015)
        self.assertAlmostEqual(ws[0], 0.5, delta=0.04)      # noise as large as the real spread: half counts
        self.assertAlmostEqual(ws[1], 0.01 / 0.0104, delta=0.01)
        self.assertGreater(ws[1], ws[0])
        # all noise, no real spread: the floor keeps the weights small but positive
        real, ws = stats.shrink_weights([0.1, -0.1, 0.1, -0.1], [0.3] * 4)
        self.assertEqual(real, stats.SPREAD_FLOOR)
        self.assertTrue(all(0 < w < 0.01 for w in ws))
        self.assertEqual(stats.shrink_weights([0.1], [0.1]), (None, [None]))

    def test_growth5_weights_sets_every_area(self):
        areas = [{"key": "a", "change5y": 10.0}, {"key": "b", "change5y": -20.0}, {"key": "c", "change5y": 30.0},
                 {"key": "d", "change5y": None}, {"key": "e", "change5y": 5.0}]
        noise = {"a": (math.log(1.1), 0.02), "b": (math.log(0.8), 0.2), "c": (math.log(1.3), 0.05), "d": None, "e": None}
        spread = analytics.growth5_weights(areas, noise)
        w = {a["key"]: a["change5yWeight"] for a in areas}
        self.assertGreater(spread, 0)
        self.assertGreater(w["a"], w["c"])
        self.assertGreater(w["c"], w["b"])
        self.assertIsNone(w["d"])          # no figure: no weight
        self.assertEqual(w["e"], 0.0)      # a figure with no noise figure counts as all luck

    def test_growth1_noise_uses_the_median_noise_method(self):
        rnd = random.Random(11)
        before = [rnd.lognormvariate(12, 0.5) for _ in range(60)]
        now = [rnd.lognormvariate(12.05, 0.5) for _ in range(30)]
        change, se = analytics.growth1_noise(now, before)
        self.assertAlmostEqual(change, math.log(analytics.quantile(sorted(now), 0.5) / analytics.quantile(sorted(before), 0.5)))
        self.assertAlmostEqual(se, math.hypot(stats.boot_log_median_se(sorted(now)), stats.boot_log_median_se(sorted(before))))
        self.assertIsNone(analytics.growth1_noise(now, [5.0]))
        # the 5-year change uses the very same noise
        _, noise5 = analytics.growth5(now, before)
        self.assertAlmostEqual(noise5[1], se)

    def test_growth1_range_is_95_percent_around_the_change(self):
        change, se = math.log(1.06), 0.04
        lo, hi = analytics.growth1_range((change, se))
        self.assertAlmostEqual(math.log(1 + hi / 100) - math.log(1 + lo / 100), 2 * 1.959964 * se, places=2)
        self.assertLess(lo, 6.0)
        self.assertGreater(hi, 6.0)
        self.assertEqual(analytics.growth1_range(None), (None, None))

    def test_growth1_weights_go_to_their_own_field(self):
        areas = [{"key": k, "medianYoY": v, "change5y": 1.0} for k, v in (("a", 4.0), ("b", -9.0), ("c", 12.0), ("d", None))]
        noise = {"a": (math.log(1.04), 0.03), "b": (math.log(0.91), 0.15), "c": (math.log(1.12), 0.05), "d": None}
        analytics.growth5_weights(areas, noise, field="medianYoY", weight_field="change1yWeight")
        w = {a["key"]: a["change1yWeight"] for a in areas}
        self.assertTrue(all("change5yWeight" not in a for a in areas))
        self.assertGreater(w["a"], w["c"])
        self.assertGreater(w["c"], w["b"])
        self.assertIsNone(w["d"])
        self.assertTrue(all(0 <= v <= 1 for v in w.values() if v is not None))


class YieldBasisTests(unittest.TestCase):
    def rows(self, prices, kind=SINGLE):
        return [{"price": p, "type": kind} for p in prices]

    def test_cheap_sales_are_left_out_of_the_yield_price_and_counted(self):
        rows = self.rows([20000] * 3 + [100000, 120000, 140000, 160000, 180000, 200000, 220000])
        b = analytics.yield_basis(rows)
        self.assertEqual(b["yieldPrice"], 160000)    # median of the seven sales of $50k and up
        self.assertEqual(b["under50kShare"], 30)
        self.assertEqual(b["apartmentShare"], 0)

    def test_apartment_share_and_too_few_sales(self):
        b = analytics.yield_basis(self.rows([300000] * 3, CONDO) + self.rows([400000]))
        self.assertIsNone(b["yieldPrice"])            # under five sales of $50k and up
        self.assertEqual(b["apartmentShare"], 75)
        self.assertEqual(analytics.yield_basis([]), {"yieldPrice": None, "under50kShare": None, "apartmentShare": None})


if __name__ == "__main__":
    unittest.main()
