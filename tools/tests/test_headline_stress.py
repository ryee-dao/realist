import unittest
from datetime import date

from engine import listing_summary as ls
from tools import headline_stress as H


def home(key, text="Sold as-is. Needs work.", kind="Single Family", posted="2026-12-10"):
    return {"key": key, "description": text, "type": kind, "date": posted}


class Pick(unittest.TestCase):
    def pending(self):
        rows = [(home(f"p{i}"), [{"text": "Sold as-is", "kind": "terms"}], ("as_is",)) for i in range(6)]
        rows += [(home(f"c{i}"), [{"text": "Fire damage", "kind": "issue"}], ("fire_water",)) for i in range(2)]
        rows += [(home(f"n{i}"), [{"text": "New roof", "kind": "update"}], ()) for i in range(10)]
        return rows

    def test_problem_homes_first_up_to_half_condition_terms_first(self):
        keys = H.pick(self.pending(), 8, seed=1)
        self.assertEqual(len(keys), 8)
        self.assertEqual(set(keys[:2]), {"c0", "c1"})          # condition terms lead the problem homes
        self.assertTrue(all(k[0] in "cp" for k in keys[:4]))  # problem homes fill the first half; the rest at random
        self.assertEqual(len(set(keys)), 8)

    def test_deterministic_for_a_seed_and_never_more_than_there_is(self):
        self.assertEqual(H.pick(self.pending(), 8, seed=3), H.pick(self.pending(), 8, seed=3))
        self.assertEqual(len(H.pick(self.pending()[:3], 26, seed=3)), 3)


class Rows(unittest.TestCase):
    def setUp(self):
        self.homes = [home("a"), home("b"), home("c")]
        facts = [{"text": "Sold as-is", "kind": "terms"}]
        self.results = {
            "a": {"facts": facts, "headline": "Sold as-is", "headlineVersion": ls.HEADLINE_VERSION,
                  "safetyNet": {"covered": ["as_is"], "missed": []}},
            "b": {"facts": facts, "headlineVersion": ls.HEADLINE_VERSION},
            "c": {"facts": facts, "headline": "Old headline", "headlineVersion": "older"}}

    def test_written_rejected_and_untried(self):
        items = {"b": {"headlineWhy": "too long", "headlineRaw": ["A very long phrase"]}}
        rows = H.rows_for("x", ["a", "b", "c", "gone"], self.homes, self.results, items)
        self.assertEqual([r["key"] for r in rows], ["a", "b", "c"])     # a key not in the listings is skipped
        self.assertEqual((rows[0]["headline"], rows[0]["why"], rows[0]["must"]), ("Sold as-is", None, ["as_is"]))
        self.assertEqual((rows[1]["headline"], rows[1]["why"], rows[1]["raw"]), (None, "too long", ["A very long phrase"]))
        self.assertEqual((rows[2]["headline"], rows[2]["why"]), (None, "not tried"))   # older version: not this pass's
        self.assertEqual(rows[0]["description"], "Sold as-is. Needs work.")

    def test_counts_and_sheet(self):
        rows = H.rows_for("x", ["a", "b", "c"], self.homes, self.results)
        c = H.counts(rows)["x"]
        self.assertEqual((c["sampled"], c["written"], c["problem"]), (3, 1, 3))
        self.assertEqual(dict(c["none"]), {"rejected": 1, "not tried": 1})
        text = H.sheet(rows)
        self.assertIn("- Headline: Sold as-is", text)
        self.assertIn("- Headline: (none: rejected)", text)
        self.assertIn("  - Sold as-is (terms)", text)
        self.assertIn("  > Sold as-is. Needs work.", text)


class HeldBack(unittest.TestCase):
    def test_reasons_and_window(self):
        today = date(2026, 12, 14)
        homes = [home("m"), home("s"), home("old", posted="2026-10-01"), home("ok")]
        homes[0]["description"] = "Sold as-is."
        v = ls.PROMPT_VERSION
        results = {k: {"facts": [{"text": "New roof", "kind": "update"}], "promptVersion": v} for k in ("m", "s", "old", "ok")}
        for k, h in zip(("m", "s", "old", "ok"), homes):
            results[k]["hash"] = ls.text_hash(ls.description_of(h))
        results["m"]["safetyNet"] = {"covered": [], "missed": ["as_is"]}
        results["old"]["safetyNet"] = {"covered": [], "missed": ["as_is"]}   # outside the window: not counted
        results["s"]["safetyNet"] = {"covered": ["as_is"], "missed": []}     # a term no sent fact states
        got = H.held_back(homes, results, today)
        self.assertEqual(dict(got), {"safety net missed a problem or sale term": 1, "a term no sent fact states": 1})


if __name__ == "__main__":
    unittest.main()
