import unittest

from tools import listing_stress as S


class Helpers(unittest.TestCase):
    def test_add_months(self):
        self.assertEqual(S.add_months("2026-03-31", 6), "2026-09-30")
        self.assertEqual(S.add_months("2026-01-31", 1), "2026-02-28")
        self.assertEqual(S.add_months("2025-11-15", -12), "2024-11-15")

    def test_cut_for_uses_the_lagged_complete_quarter(self):
        # Nov 2026 -> last complete month Jul 2026 -> quarters done through Q2 (the site's predictor today)
        self.assertEqual(S.cut_for("2026-11-26", cuts=["2026-03-31", "2026-06-30", "2026-09-30"]), "2026-06-30")
        self.assertEqual(S.cut_for("2026-01-12", cuts=S.CUTS), "2025-09-30")
        self.assertEqual(S.cut_for("2026-10-01", cuts=["2026-06-30"]), "2026-06-30")
        self.assertIsNone(S.cut_for("2025-02-01", cuts=["2024-12-31"]))

    def test_gap_bins(self):
        self.assertEqual(S.gap_bin(-25), "20%+ under")
        self.assertEqual(S.gap_bin(-10), "10-20% under")
        self.assertEqual(S.gap_bin(0), "within 5%")
        self.assertEqual(S.gap_bin(99), "20%+ over")

    def test_summary(self):
        s = S.summary([1.0, 1.08, 0.8, 1.3, 0.95])
        self.assertEqual(s["n"], 5)
        self.assertEqual(s["mdape"], 8.0)
        self.assertEqual(s["within10"], 60.0)
        self.assertEqual(s["median"], 0.0)

    def test_slope(self):
        xs = [0.0, 1.0, 2.0, 3.0]
        self.assertAlmostEqual(S.ols_slope(xs, [2 * x + 1 for x in xs]), 2.0)
        lo, hi = S.boot_slope(xs * 5, [0.5 * x for x in xs * 5], draws=50)
        self.assertAlmostEqual(lo, 0.5)
        self.assertAlmostEqual(hi, 0.5)

    def test_shown_matches_the_card(self):
        pred = {"bands": [[0, 100000, "a"], [100000, 10 ** 12, "b"]],
                "errorByBand": [{"label": "a", "model": {"mdape": 50.0}}, {"label": "b", "model": {"mdape": 20.0}}],
                "error": {"model": {"mdape": 21.0}}}
        s = S.shown(pred, 201_234)
        self.assertEqual((s["value"], s["err"], s["low"], s["high"]), (200_000, 20.0, 165_000, 240_000))


if __name__ == "__main__":
    unittest.main()
