"""The maths of tools/photo_effects.py: trimming, fold split, ridge shrinkage, weighted median, error measure."""
import json
import math
import random
import sys
import unittest
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import photo_effects as pe  # noqa: E402


class Trimming(unittest.TestCase):
    def test_drops_only_far_values(self):
        vals = [0.0, 0.1, -0.1, 0.05, -0.05, 0.02, 5.0, -4.0]
        keep, (centre, scale) = pe.robust_keep(vals, k=3.0)
        self.assertEqual(keep, [True] * 6 + [False, False])
        self.assertAlmostEqual(centre, 0.01)
        self.assertGreater(scale, 0)

    def test_zero_spread_keeps_everything(self):
        keep, _ = pe.robust_keep([1.0, 1.0, 1.0, 9.0])
        self.assertTrue(all(keep))


class Folds(unittest.TestCase):
    def test_balanced_per_stratum_and_deterministic(self):
        keys = [f"h{i:03d}" for i in range(103)]
        strata = ["a" if i % 3 else "b" for i in range(103)]
        f1 = pe.fold_split(keys, strata, 5, seed=1)
        f2 = pe.fold_split(list(reversed(keys)), list(reversed(strata)), 5, seed=1)
        self.assertEqual(f1, list(reversed(f2)))          # same fold per key whatever the input order
        sizes = Counter(f1)
        self.assertLessEqual(max(sizes.values()) - min(sizes.values()), 1)
        for s in "ab":
            c = Counter(f for f, st in zip(f1, strata) if st == s)
            self.assertLessEqual(max(c.values()) - min(c.values()), 1)
        self.assertNotEqual(f1, pe.fold_split(keys, strata, 5, seed=2))


class Ridge(unittest.TestCase):
    def setUp(self):
        rand = random.Random(0)
        # intercept, a big group (200 rows, true +0.3) and a small group (5 rows, true +0.3)
        self.rows, self.y = [], []
        for i in range(400):
            nz = [(0, 1.0)]
            if i < 200:
                nz.append((1, 1.0))
            elif i < 205:
                nz.append((2, 1.0))
            self.rows.append(nz)
            self.y.append(0.3 * (len(nz) > 1) + rand.gauss(0, 0.05))
        self.w = [1.0] * 400

    def test_tiny_penalty_is_least_squares(self):
        b = pe.ridge(self.rows, self.y, self.w, 3, 1e-8, [0, 1, 1])
        self.assertAlmostEqual(b[1], 0.3, delta=0.02)
        self.assertAlmostEqual(b[2], 0.3, delta=0.06)

    def test_penalty_shrinks_small_groups_most(self):
        b = pe.ridge(self.rows, self.y, self.w, 3, 10.0, [0, 1, 1])
        self.assertLess(b[2], b[1])                       # 5 rows are shrunk far more than 200
        self.assertGreater(b[1], 0.25)
        self.assertLess(b[2], 0.15)
        self.assertGreater(b[2], 0.0)

    def test_unpenalised_column_is_not_shrunk(self):
        b = pe.ridge(self.rows, self.y, self.w, 3, 1e6, [0, 1, 1])
        self.assertAlmostEqual(b[1], 0.0, delta=0.01)
        self.assertAlmostEqual(b[0], sum(self.y) / len(self.y), delta=0.01)

    def test_weights_count_like_repeats(self):
        rows = [[(0, 1.0), (1, 1.0)], [(0, 1.0), (1, 2.0)], [(0, 1.0), (1, 3.0)]]
        y = [1.0, 3.0, 4.0]
        bw = pe.ridge(rows, y, [2.0, 1.0, 1.0], 2, 1e-9, [0, 0])
        br = pe.ridge([rows[0]] + rows, [y[0]] + y, [1.0] * 4, 2, 1e-9, [0, 0])
        for a, b in zip(bw, br):
            self.assertAlmostEqual(a, b, places=6)


class Errors(unittest.TestCase):
    def test_weighted_median(self):
        self.assertEqual(pe.weighted_median([1, 2, 3], [1, 1, 1]), 2)
        self.assertEqual(pe.weighted_median([1, 2, 3], [5, 1, 1]), 1)

    def test_mdape_from_log_errors(self):
        errs = [math.log(1.1), math.log(0.8), 0.0]
        self.assertAlmostEqual(pe.mdape(errs), 10.0, places=6)

    def test_bands(self):
        self.assertEqual(pe.band_of(99_999), "Under $100k")
        self.assertEqual(pe.band_of(600_000), "$600k+")


class Publish(unittest.TestCase):
    REP = {
        "ranAt": "2026-11-26 12:14", "sample": {"n": 572},
        "estimate": {"frameBands": {"since": "2025-10-13", "until": "2026-10-13"}},
        "validation": [{"group": "All (sample mix)", "methods": {"current": {"mdape": 18.2}, "recalibrated": {"mdape": 15.5},
                                                                 "photo": {"mdape": 13.6}, "score": {"mdape": 12.4}}},
                       {"group": "All (frame mix, weighted)", "methods": {"current": {"mdape": 19.4}, "photo": {"mdape": 14.2}}}],
        "effects": {"rows": [
            {"name": "log estimate", "group": "control", "n": 0, "shrunkPct": -16.9, "lo": -18.9, "hi": -14.8, "excludesZero": True},
            {"name": "publisher=Trulia", "group": "Publisher", "n": 7, "shrunkPct": -24.1, "lo": -35, "hi": -9, "excludesZero": True},
            {"name": "condition=updated", "group": "condition", "n": 228, "reference": True},
            {"name": "condition=dated", "group": "condition", "n": 80, "shrunkPct": -4.8, "lo": -11.1, "hi": 3.6, "excludesZero": False, "q": 0.36},
            {"name": "condition=needs_repair", "group": "condition", "n": 56, "shrunkPct": -18.6, "lo": -27.6, "hi": -6.8, "excludesZero": True, "q": 0.007},
            {"name": "condition=not_visible", "group": "condition", "n": 4, "shrunkPct": -16.8, "lo": -29, "hi": -1, "excludesZero": True},
            {"name": "bath_finish=damaged_or_missing", "group": "bath_finish", "n": 9, "shrunkPct": 23.9, "lo": -3, "hi": 44, "excludesZero": False},
            {"name": "defect=other_damage", "group": "Verified defect", "n": 109, "shrunkPct": -7.9, "lo": -12, "hi": -3.1, "excludesZero": True, "q": 0.005},
            {"name": "staging=mixed", "group": "staging", "n": 70, "shrunkPct": -6.9, "lo": -12.4, "hi": -0.3, "excludesZero": True, "q": 0.094},
        ]},
    }

    def test_aggregates_only_clear_first(self):
        agg = pe.publishable(self.REP)
        self.assertEqual(agg["homes"], 572)
        self.assertEqual(agg["ranAt"], "2026-11-26")
        self.assertEqual(agg["error"], {"before": 18.2, "levelled": 15.5, "after": 13.6, "score": 12.4})
        labels = [e["label"] for e in agg["effects"]]
        # no control, publisher, not visible, n<10; interval clear of zero but not after the correction: not clear
        self.assertEqual(labels, ["Needs repair", "Other damage", "Partly furnished", "Dated"])
        self.assertFalse(agg["effects"][2]["clear"])
        first = agg["effects"][0]
        self.assertEqual(first, {"label": "Needs repair", "group": "Condition", "n": 56, "pct": -18.6, "lo": -27.6,
                                 "hi": -6.8, "clear": True, "vs": "Updated"})
        self.assertNotIn("vs", agg["effects"][1])
        self.assertFalse(agg["effects"][2]["clear"])
        self.assertNotIn("trulia", json.dumps(agg).lower())
        self.assertNotIn("parts", agg["effects"][1])                          # no split fit in the report

    def test_other_damage_carries_its_sub_groups(self):
        rep = dict(self.REP, effectsSplit={"rows": [
            {"name": "defect=other_damage:masonry", "group": "Verified defect", "n": 27, "shrunkPct": -9.0, "lo": -15.0,
             "hi": -2.0, "excludesZero": True, "q": 0.03},
            {"name": "defect=other_damage:missing", "group": "Verified defect", "n": 24, "shrunkPct": -8.6, "lo": -15.5,
             "hi": -0.6, "excludesZero": True, "q": 0.148},
            {"name": "defect=other_damage:marks", "group": "Verified defect", "n": 15, "shrunkPct": -1.0, "lo": -8.0,
             "hi": 6.0, "excludesZero": False},
            {"name": "defect=other_damage:other", "group": "Verified defect", "n": 2, "shrunkPct": -3.0, "lo": -9.0,
             "hi": 4.0, "excludesZero": False},
            {"name": "condition=dated", "group": "condition", "n": 80, "shrunkPct": -5.0, "lo": -11.0, "hi": 3.0,
             "excludesZero": False},
        ]})
        agg = pe.publishable(rep)
        parent = next(e for e in agg["effects"] if e["label"] == "Other damage")
        self.assertEqual([p["label"] for p in parent["parts"]],
                         ["Crumbling plaster or masonry", "Missing, open or boarded-up parts",
                          "Scuffs, marks or torn wallpaper"])   # remainder n<10 dropped; clear first
        self.assertFalse(parent["parts"][1]["clear"])                          # fails the correction
        self.assertEqual(parent["parts"][0], {"label": "Crumbling plaster or masonry", "n": 27, "pct": -9.0,
                                              "lo": -15.0, "hi": -2.0, "clear": True})
        self.assertEqual(sum("parts" in e for e in agg["effects"]), 1)
        self.assertEqual(parent["pct"], -7.9)                                  # the parent row is the unsplit fit's


def home(i, band="$200k-350k", r=0.0, cond="updated", defects=(), gallery=20):
    return {"home": f"h{i:03d}", "saleId": f"s{i}", "salePrice": 300_000, "_band": band, "_logest": 12.6 + 0.01 * (i % 7),
            "_r": r, "_y": 12.6 + 0.01 * (i % 7) + r, "_w": 1.0, "_loglist": 0.02 * (i % 5) if i % 4 else None, "galleryCount": gallery,
            "publisher": "Movoto", "conditionScore": 75,
            "tags": {"condition": {"value": cond, "confidence": 0.6}, "defects": list(defects)}}


def defect(t, note="", status="verified"):
    return {"type": t, "note": note, "status": status, "confidence": 0.7}


class DamageGroups(unittest.TestCase):
    """Made-up notes in the tagger's style (no real note is copied here)."""
    CASES = [
        ("crumbling concrete on the front steps", "outside"),          # steps beat masonry words
        ("rotted boards on the rear deck", "outside"),
        ("tub deck surround broken", "missing"),                       # a tub deck is not a deck
        ("marker graffiti on a bedroom wall", "marks"),
        ("scuffs along the hallway wall", "marks"),
        ("torn wallpaper beside a window", "marks"),
        ("flaking plaster on the basement wall", "masonry"),
        ("cracked stucco on the side wall", "masonry"),
        ("window covered with plywood", "missing"),
        ("wall opened to bare studs", "missing"),
        ("plaster stripped, wall opened to studs", "missing"),          # opened-up wall beats plaster
        ("unfinished wall with bare plaster", "missing"),
        ("cabinet doors missing in the kitchen", "missing"),
        ("dark stains on bare concrete floor", "stains"),
        ("greasy range hood", "stains"),
        ("chipped enamel in the bathtub", "stains"),
        ("uneven finish near the floor", "other"),
        ("", "other"),
    ]

    def test_rules(self):
        for note, group in self.CASES:
            self.assertEqual(pe.damage_group(note), group, note)

    def test_every_group_has_a_label(self):
        for g, _ in pe.DAMAGE_GROUPS:
            self.assertIn(g, pe.DAMAGE_LABELS)
        self.assertIn(pe.DAMAGE_REMAINDER, pe.DAMAGE_LABELS)

    def test_one_home_counts_once_per_type_and_group_and_withheld_never(self):
        h = home(1, defects=[defect("peeling_paint"), defect("peeling_paint"), defect("peeling_paint"),
                             defect("exposed_wiring", status="withheld"),
                             defect("other_damage", "flaking plaster in basement"),
                             defect("other_damage", "crumbling plaster on a wall"),
                             defect("other_damage", "scuff marks on a door")])
        self.assertEqual(pe.verified_types(h), {"peeling_paint", "other_damage"})
        self.assertEqual(pe.verified_types(h, split=True),
                         {"peeling_paint", "other_damage:masonry", "other_damage:marks"})
        lay = pe.Layout([h] * 20, "photo_split")
        row = dict(lay.row(h, 0.0))
        self.assertEqual(row[lay.col["defect=other_damage:masonry"]], 1.0)
        self.assertNotIn("defect=exposed_wiring", lay.col)

    def test_sub_groups_are_never_pooled_and_unseen_types_are(self):
        hs = [home(i, defects=[defect("other_damage", "graffiti on a wall")]) for i in range(3)]
        hs += [home(10 + i, defects=[defect("debris_or_cleanout_needed")]) for i in range(3)]
        lay = pe.Layout(hs, "photo_split")
        self.assertIn("defect=other_damage:marks", lay.col)                  # 3 homes, still its own column
        self.assertIn(f"defect={pe.POOLED}", lay.col)                         # the 3-home ordinary type is pooled
        new = home(99, defects=[defect("mold")])
        self.assertEqual(dict(lay.row(new, 0.0)).get(lay.col[f"defect={pe.POOLED}"]), 1.0)


class Weights(unittest.TestCase):
    def test_frame_weights_are_frame_share_over_sample_share(self):
        w = pe.band_weights({"a": 50, "b": 50}, {"a": 300, "b": 100})
        self.assertAlmostEqual(w["a"], 1.5)
        self.assertAlmostEqual(w["b"], 0.5)

    def test_listed_weights_are_inverse_try_rates_summing_to_n(self):
        w = pe.band_weights({"a": 10, "b": 30}, {"a": 1000, "b": 1000}, "listed", {"a": 500, "b": 100})
        self.assertAlmostEqual(w["a"] / w["b"], (1000 / 500) / (1000 / 100))
        self.assertAlmostEqual(10 * w["a"] + 30 * w["b"], 40)
        with self.assertRaises(ValueError):
            pe.band_weights({"a": 10}, {"a": 10}, "listed", {})

    def test_attempts_from_state_counts(self):
        rates = {"state": {"a|done": 3, "a|skip": 7, "b|done": 2}, "state-trulia": {"a|done": 1}}
        self.assertEqual(pe.attempts_by_band(rates), {"a": 10, "b": 2})


class MultipleComparisons(unittest.TestCase):
    def test_bootstrap_p(self):
        self.assertAlmostEqual(pe.boot_p([1.0] * 99), 2 / 100)
        self.assertEqual(pe.boot_p([-1.0, 1.0] * 50), 1.0)

    def test_benjamini_hochberg(self):
        q = pe.bh_qvalues([0.01, 0.04, 0.03, None, 0.5])
        self.assertEqual(q[3], None)
        self.assertAlmostEqual(q[0], 0.04)        # 0.01 * 4 / 1
        self.assertAlmostEqual(q[2], 0.0533333, places=5)   # min(0.03*4/2, 0.04*4/3)
        self.assertAlmostEqual(q[1], 0.0533333, places=5)
        self.assertAlmostEqual(q[4], 0.5)


class NoLeakage(unittest.TestCase):
    """A held-out home's own sale price must not reach its own prediction."""

    def homes(self):
        rand = random.Random(3)
        conds = ["updated", "dated", "needs_repair", "maintained_original"]
        bands = ["Under $100k", "$100k-200k", "$200k-350k"]
        return [home(i, band=bands[i % 3], r=rand.gauss(0, 0.2), cond=conds[i % 4], gallery=10 + i % 40,
                     defects=[defect("other_damage", "flaking plaster")] if i % 5 == 0 else [])
                for i in range(90)]

    def test_cross_validated_prediction_ignores_own_price(self):
        hs = self.homes()
        preds, _, _ = pe.cross_validate(hs, 5, 1, log=lambda *_: None)
        hs2 = [dict(h) for h in hs]
        hs2[7]["_r"] += 0.9                       # same band, very different sale price
        hs2[7]["_y"] += 0.9
        preds2, _, _ = pe.cross_validate(hs2, 5, 1, log=lambda *_: None)
        for m in preds:
            self.assertAlmostEqual(preds[m][7], preds2[m][7], places=9, msg=m)

    def test_blind_predictions_ignore_blind_prices(self):
        hs = self.homes()
        train, blind = hs[:70], [dict(h) for h in hs[70:]]
        p1 = pe.predict_fixed(pe.fit_fixed(train, 1), blind)
        for h in blind:
            h["_r"] += 0.5
            h["_y"] += 0.5
        p2 = pe.predict_fixed(pe.fit_fixed(train, 1), blind)
        self.assertEqual(p1, p2)

    def test_fixed_trim_rule(self):
        hs = [home(i, r=v) for i, v in enumerate([0.0, 0.1, -0.1, 2.0])]
        self.assertEqual(len(pe.trimmed(hs, rule=(0.0, 0.1))), 3)
        self.assertEqual(len(pe.trimmed(hs, rule=(0.0, 1.0))), 4)


class Blind(unittest.TestCase):
    def test_verdicts(self):
        self.assertEqual(pe.verdict(-2.0, -3.5, -0.4, 40), "PASS")
        self.assertEqual(pe.verdict(-2.0, -5.0, 1.0, 40), "INCONCLUSIVE")
        self.assertEqual(pe.verdict(0.5, -1.0, 2.0, 400), "FAIL")
        self.assertEqual(pe.verdict(3.0, 0.5, 5.0, 40), "FAIL")

    def test_binomial_tail(self):
        self.assertAlmostEqual(pe.binom_tail(5, 5), 1 / 32)
        self.assertAlmostEqual(pe.binom_tail(0, 4), 1.0)

    def test_preregistration_is_fixed_text(self):
        for k in ("P1 (primary)", "PASS if the paired interval lies wholly below zero", "R1 PASS"):
            self.assertIn(k, pe.PREREGISTRATION)


if __name__ == "__main__":
    unittest.main()


class AfterBlind(unittest.TestCase):
    """The display rule and the listing cards' condition adjustment (follow-up to the blind test)."""

    def pooled(self):
        rows = [
            {"name": "condition=updated", "group": "condition", "n": 400, "reference": True},
            {"name": "condition=needs_repair", "group": "condition", "n": 103, "shrunkPct": -15.6, "lo": -21, "hi": -9,
             "excludesZero": True, "q": 0.001},
            {"name": "staging=mixed", "group": "staging", "n": 120, "shrunkPct": -4.0, "lo": -8, "hi": -0.5,
             "excludesZero": True, "q": 0.01},                     # clear in the pooled fit, opposite in the blind homes
            {"name": "kitchen_finish=dated", "group": "kitchen_finish", "n": 200, "shrunkPct": -3.0, "lo": -7, "hi": 1,
             "excludesZero": False, "q": 0.3},                    # same sign both, not clear pooled
            {"name": "defect=broken_windows_or_doors", "group": "Verified defect", "n": 18, "shrunkPct": -11, "lo": -18,
             "hi": -2, "excludesZero": True, "q": 0.03},          # pooled into rare types in the first fit: no sign
            {"name": "defect=other_damage", "group": "Verified defect", "n": 197, "shrunkPct": -6.4, "lo": -9.6,
             "hi": -3.2, "excludesZero": True, "q": 0.002},
        ]
        split = [{"name": "defect=other_damage:masonry", "group": "Verified defect", "n": 51, "shrunkPct": -5.4,
                  "lo": -10, "hi": -0.1, "excludesZero": True, "q": 0.04}]
        rep = dict(Publish.REP, sample={"n": 1002}, effects={"rows": rows}, effectsSplit={"rows": split})
        blind = {"fitting": 572, "blind": 430, "validation": [{"group": "All (sample mix)", "methods": {
            "current": {"mdape": 17.2}, "recalibrated": {"mdape": 16.6}, "photo": {"mdape": 14.6}, "score": {"mdape": 14.5}}}]}
        b = lambda fit, pt, lo, hi, n=40: {"fit": fit, "blind": pt, "blindLo": lo, "blindHi": hi, "blindN": n,
                                            "blindExcludesZero": lo > 0 or hi < 0}
        signs = {"photo": {"condition=needs_repair": b(-18.6, -17.5, -24.5, -9.0, 47),
                           "staging=mixed": b(-6.9, 3.9, 0.5, 8.0),          # clear on the unseen homes, other way
                           "kitchen_finish=dated": b(-4.5, -2.0, -4.0, -0.2),   # unseen alone clear, pooled not
                           "defect=other_damage": b(-7.9, -4.5, -10.6, 1.1, 87)},
                 "photo_split": {"defect=other_damage:masonry": b(-8.6, 0.0, -5, 5)}}
        return rep, blind, {"signs": signs}

    def test_clear_needs_the_pooled_correction_and_the_unseen_homes_alone(self):
        agg = pe.publishable_checked(*self.pooled())
        by = {e["label"]: e for e in agg["effects"]}
        self.assertEqual(by["Needs repair"]["status"], "clear")
        self.assertTrue(by["Needs repair"]["clear"])
        self.assertEqual(by["Needs repair"]["unseen"], {"pct": -17.5, "lo": -24.5, "hi": -9.0, "n": 47})
        self.assertEqual(by["Partly furnished"]["status"], "unconfirmed")   # unseen range clear, but the other way
        self.assertEqual(by["Dated kitchen"]["status"], "unclear")          # unseen alone is not enough
        self.assertEqual(by["Broken windows or doors"]["status"], "unconfirmed")   # no fit of its own on unseen homes
        self.assertNotIn("unseen", by["Broken windows or doors"])
        self.assertEqual(by["Other damage"]["status"], "unconfirmed")       # unseen range crosses zero
        self.assertFalse(by["Other damage"]["clear"])
        self.assertEqual(by["Other damage"]["parts"][0]["status"], "unconfirmed")   # same rule for parts
        order = [pe.STATUS_ORDER[e["status"]] for e in agg["effects"]]
        self.assertEqual(order, sorted(order))
        # headline from the unseen homes, sizes from the pooled fit
        self.assertEqual(agg["error"], {"before": 17.2, "levelled": 16.6, "after": 14.6, "score": 14.5})
        self.assertEqual((agg["homes"], agg["fitted"], agg["tested"]), (1002, 572, 430))
        self.assertEqual(by["Needs repair"]["pct"], -15.6)

    def test_old_follow_up_without_unseen_ranges_is_refused(self):
        rep, blind, fu = self.pooled()
        fu["signs"]["photo"]["condition=needs_repair"] = {"fit": -18.6, "blind": -17.5}
        with self.assertRaises(ValueError):
            pe.publishable_checked(rep, blind, fu)

    def test_headline_with_and_without_the_cheapest_homes(self):
        rows = []
        for i in range(40):                     # cheap homes: photos fix a large miss; others: a small gain
            cheap = i < 10
            sale = 60_000 if cheap else 300_000 + 1000 * i
            rows.append({"salePrice": str(sale), "band": "Under $100k" if cheap else "$200k-350k",
                         "pred_recalibrated": str(sale * (1.5 if cheap else 1.10)),
                         "pred_photo": str(sale * (1.1 if cheap else 1.09)), "pred_current": str(sale * 1.2), "weight": "1"})
        agg = pe.publishable_checked(*self.pooled(), blind_rows=rows)
        over = agg["error"]["over"]
        self.assertEqual((over["floor"], over["homes"]), (100_000, 30))
        self.assertEqual((over["levelled"], over["after"]), (10.0, 9.0))
        self.assertEqual(over["diff"][0], -1.0)
        self.assertEqual(len(agg["error"]["diff"]), 3)

    def test_same_sign(self):
        self.assertTrue(pe.same_sign(-1, -0.1))
        self.assertFalse(pe.same_sign(-1, 2))
        self.assertFalse(pe.same_sign(0, 1))
        self.assertFalse(pe.same_sign(None, 1))

    def adj(self):
        return {"beta": [0.1, -0.2, 0.06], "centre": 12.0, "meanScore": 55.0, "range": [0, 90],
                "logEstimateRange": [10.5, 14.7]}

    def test_card_adjustment_is_the_whole_p3_model_with_the_cards_refusals(self):
        h = dict(home(1), conditionScore=75, _logest=12.5,
                 tags={"photos": [{"room": "kitchen", "quality": "good"}] * 8, "condition": {"value": "updated"}})
        self.assertAlmostEqual(pe.adjusted_log(self.adj(), h), 0.1 - 0.2 * 0.5 + 0.06 * 1.5)
        self.assertAlmostEqual(pe.adjusted_log(self.adj(), h, relative_only=True), 0.06 * 2.0)
        self.assertEqual(pe.refused(self.adj(), dict(h, conditionScore=None)), "noScore")
        few = dict(h, tags={"photos": [{"room": "kitchen"}] * 3 + [{"room": "floor_plan"}] * 5})
        self.assertEqual(pe.refused(self.adj(), few), "fewPhotos")
        self.assertEqual(pe.refused(self.adj(), dict(h, conditionScore=95)), "outside")
        self.assertEqual(pe.refused(self.adj(), dict(h, _logest=15.0)), "outside")
        self.assertIsNone(pe.adjusted_log(self.adj(), few))

    def test_condition_aggregate_reproduces_the_model(self):
        fu = {"ranAt": "2026-11-28 02:51", "fitting": 572, "blind": 430,
              "condition": dict(self.adj(), perTenLog=0.06),
              "conditionBlind": {"adjusted": {"n": 414, "current": 16.8, "card": 14.2, "cardVsCurrent": [-2.6, -5.3, -0.5]}}}
        agg = pe.publishable_condition(fu)
        self.assertEqual((agg["intercept"], agg["slope"], agg["centre"], agg["perTenLog"]), (0.1, -0.2, 12.0, 0.06))
        self.assertEqual(agg["blind"], {"homes": 414, "current": 16.8, "adjusted": 14.2, "diff": [-2.6, -5.3, -0.5]})
        at = agg["levels"][f"{round(math.exp(12.0) / 1000)}k"]
        self.assertAlmostEqual(at["updated"], round(pe.pct(0.1 + 0.06 * 1.5), 1))
        self.assertGreater(at["updated"], at["dated"])
