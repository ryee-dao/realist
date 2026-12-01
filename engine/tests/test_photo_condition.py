import json
import math
import unittest
from pathlib import Path

from engine import photo_condition as pc

COEF = {"intercept": 0.1, "slope": -0.2, "centre": math.log(200_000), "perTenLog": 0.06, "range": [0, 90],
        "logEstimateRange": [math.log(30_000), math.log(2_000_000)], "minUsefulPhotos": 6}


def photo(score=75, condition="updated", useful=12):
    return {"rawScore": score, "score": 40, "condition": condition, "coverage": {"usefulPhotos": useful}}


class Adjustment(unittest.TestCase):
    def test_the_whole_tested_model(self):
        adj, why = pc.adjustment(photo(), COEF, 400_000)
        self.assertIsNone(why)
        expected = 0.1 - 0.2 * math.log(2) + 0.06 * 1.5
        self.assertAlmostEqual(adj["log"], expected)
        self.assertEqual(adj["pct"], round((math.exp(expected) - 1) * 100, 1))
        self.assertEqual((adj["score"], adj["condition"]), (75, "updated"))

    def test_uses_the_raw_score_never_the_capped_one(self):
        a, _ = pc.adjustment(photo(score=75), COEF, 200_000)
        b, _ = pc.adjustment(dict(photo(score=75), score=10), COEF, 200_000)
        self.assertEqual(a, b)
        self.assertEqual(pc.adjustment({"score": 70, "condition": "updated", "coverage": {"usefulPhotos": 12}}, COEF,
                                       200_000), (None, "no condition"))

    def test_better_condition_means_a_higher_figure(self):
        vals = [pc.adjustment(photo(score=s), COEF, 200_000)[0]["log"] for s in (10, 45, 75, 90)]
        self.assertEqual(vals, sorted(vals))

    def test_refusals(self):
        self.assertEqual(pc.adjustment(photo(), None, 200_000), (None, "no coefficients"))
        self.assertEqual(pc.adjustment(photo(condition="not_visible"), COEF, 200_000), (None, "no condition"))
        self.assertEqual(pc.adjustment(photo(score=None), COEF, 200_000), (None, "no condition"))
        self.assertEqual(pc.adjustment(None, COEF, 200_000), (None, "no condition"))
        self.assertEqual(pc.adjustment(photo(useful=5), COEF, 200_000), (None, "few photos"))
        self.assertEqual(pc.adjustment({"rawScore": 70, "condition": "updated"}, COEF, 200_000), (None, "few photos"))
        self.assertEqual(pc.adjustment(photo(score=95), COEF, 200_000), (None, "outside"))
        self.assertEqual(pc.adjustment(photo(), COEF, 20_000), (None, "outside"))
        self.assertEqual(pc.adjustment(photo(), COEF, 5_000_000), (None, "outside"))
        self.assertIsNotNone(pc.adjustment(photo(useful=6), COEF, 200_000)[0])

    def test_published_coefficients_are_aggregates_only(self):
        coef = pc.load()
        self.assertIsNotNone(coef)
        self.assertEqual(coef["city"], "philadelphia")
        self.assertEqual((coef["fitted"], coef["tested"]), (572, 430))
        text = json.dumps(coef).lower()
        for banned in ("http", "parcel", "address", "movoto", "trulia", "saleid"):
            self.assertNotIn(banned, text)
        self.assertLess(coef["blind"]["diff"][2], 0)         # helped on the unseen homes, whole range below zero

    def test_load_rejects_unusable_files(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = Path(d, "c.json")
            p.write_text(json.dumps({"perTenLog": 0.1}))
            self.assertIsNone(pc.load(p))
            p.write_text("not json")
            self.assertIsNone(pc.load(p))
            self.assertIsNone(pc.load(Path(d, "missing.json")))
            p.write_text(json.dumps(COEF))
            self.assertEqual(pc.load(p), COEF)


if __name__ == "__main__":
    unittest.main()
