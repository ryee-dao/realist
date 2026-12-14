"""The check functions of tools/guard_checks.py on toy inputs: each passes on sound data and fails on broken data."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import guard_checks as g  # noqa: E402


def area(name, **kw):
    return {"key": f"{name}|", "name": name, **kw}


class CityResidents(unittest.TestCase):
    def test_close_to_census_passes(self):
        areas = [area("A", residents=1_000_000), area("B", residents=1_750_000)]
        notes = []
        self.assertEqual(g.check_city_residents(areas, context_residents=2_750_000, notes=notes), [])
        self.assertIn("2,750,000", notes[0])

    def test_far_from_census_fails(self):
        areas = [area("A", residents=1_000_000), area("B", residents=2_000_000)]
        fails = g.check_city_residents(areas)
        self.assertEqual(len(fails), 1)
        self.assertIn("off the census total", fails[0])

    def test_index_disagreeing_with_areas_fails(self):
        areas = [area("A", residents=2_746_388)]
        self.assertTrue(any("index.json" in f for f in g.check_city_residents(areas, context_residents=2_700_000)))

    def test_missing_residents(self):
        self.assertIn("missing", g.check_city_residents([area("A")])[0])
        fails = g.check_city_residents([area("A", residents=2_746_388), area("B", residents=None)])
        self.assertTrue(any("no residents figure" in f for f in fails))


class AreaResidents(unittest.TestCase):
    REF = {"FOREST GLEN": 19596, "BURNSIDE": 2527}

    def test_matching_passes_and_small_gaps_tolerated(self):
        areas = [area("Forest Glen", residents=20500), area("Burnside", residents=3200)]   # 4.6%; 27% but 673 residents
        self.assertEqual(g.check_area_residents(areas, self.REF), [])

    def test_old_forest_glen_bug_fails(self):
        fails = g.check_area_residents([area("Forest Glen", residents=51799), area("Burnside", residents=2527)], self.REF)
        self.assertEqual(len(fails), 1)
        self.assertIn("Forest Glen", fails[0])

    def test_unmatched_names_fail(self):
        fails = g.check_area_residents([area("Forest Glen", residents=19596), area("Nowhere", residents=10)], self.REF)
        self.assertTrue(any("Nowhere is not in the reference" in f for f in fails))
        self.assertTrue(any("Burnside is in the reference" in f for f in fails))


def model(rehab=28.9, avg=0.0, held=78.3, by_interior=None, overall=19.4):
    m = {"drivers": [{"name": "Interior condition", "ref": "Average", "levels": [
            {"level": "Rehabbed", "pct": rehab}, {"level": "Average", "pct": avg, "ref": True}]}],
         "backtest": {"methods": [{"id": "assessor", "aligned": {"mdape": 30.0}}, {"id": "model", "aligned": {"mdape": overall}}],
                      "saleRanges": {"confirm": {"n": 7553, "held": held}, "confirmByInterior": {"Average": {"n": 10, "held": 80}}}}}
    if by_interior is not None:
        m["backtest"]["byInterior"] = by_interior
    return m


class PriceModel(unittest.TestCase):
    def test_rehab_above_average(self):
        self.assertEqual(g.check_rehab_effect(model()), [])
        self.assertEqual(len(g.check_rehab_effect(model(rehab=-2.0))), 1)
        self.assertEqual(len(g.check_rehab_effect(model(rehab=0.0))), 1)

    def test_rehab_missing(self):
        self.assertIn("missing", g.check_rehab_effect({"drivers": []})[0])
        m = model()
        m["drivers"][0]["levels"] = [{"level": "Average", "pct": 0.0}]
        self.assertIn("missing", g.check_rehab_effect(m)[0])

    def test_error_by_interior_not_recorded(self):
        fails = g.check_error_by_interior(model())
        self.assertEqual(len(fails), 1)
        self.assertTrue(fails[0].startswith("not recorded"))

    def test_error_by_interior_list_and_dict(self):
        rows = [{"label": "Average", "n": 4000, "model": {"n": 4000, "mdape": 18.0}},
                {"label": "Vacant or damaged", "n": 14, "model": {"n": 14, "mdape": 90.0}}]   # tiny count: ignored
        self.assertEqual(g.check_error_by_interior(model(by_interior=rows)), [])
        bad = {"Average": {"n": 4000, "mdape": 18.0}, "Below average": {"n": 300, "mdape": 45.0}}
        fails = g.check_error_by_interior(model(by_interior=bad))
        self.assertEqual(len(fails), 1)
        self.assertIn("Below average", fails[0])

    def test_error_by_interior_needs_overall(self):
        m = model(by_interior={"Average": {"n": 4000, "mdape": 18.0}})
        m["backtest"]["methods"] = []
        self.assertIn("missing", g.check_error_by_interior(m)[0])

    def test_sale_range_held(self):
        self.assertEqual(g.check_sale_range_held(model(held=78.3)), [])
        self.assertEqual(g.check_sale_range_held(model(held=75.0)), [])
        self.assertEqual(len(g.check_sale_range_held(model(held=70.4))), 1)
        self.assertEqual(len(g.check_sale_range_held(model(held=91.0))), 1)
        self.assertIn("missing", g.check_sale_range_held({"backtest": {}})[0])


def photo(**kw):
    p = {"homes": 1002, "fitted": 572, "tested": 430,
         "error": {"before": 17.2, "levelled": 16.6, "after": 14.6, "score": 14.5, "diff": [-2.0, -4.4, -0.1],
                   "over": {"floor": 100000, "homes": 397, "levelled": 15.5, "after": 14.1, "diff": [-1.3, -3.8, 0.5]}},
         "effects": [{"label": "Distressed", "pct": -21.6, "lo": -27.4, "hi": -14.9, "clear": True, "status": "clear",
                      "unseen": {"pct": -22.2, "lo": -31.3, "hi": -9.2, "n": 13}},
                     {"label": "Renovated", "pct": 7.1, "lo": 3.5, "hi": 12.4, "clear": True, "status": "clear",
                      "unseen": {"pct": 6.9, "lo": 0.0, "hi": 14.7, "n": 105}},      # 0.0: rounded from above zero
                     {"label": "High-end kitchen", "pct": 10.1, "lo": 4.5, "hi": 15.2, "clear": False,
                      "status": "unconfirmed", "unseen": {"pct": 5.2, "lo": -3.2, "hi": 14.0, "n": 34}},
                     {"label": "Other damage", "pct": -6.4, "lo": -9.6, "hi": -3.2, "clear": False, "status": "unconfirmed",
                      "parts": [{"label": "Plaster", "pct": -5.4, "lo": -10.1, "hi": -0.0, "clear": False, "status": "unclear"}]},
                     {"label": "Dated", "pct": -2.3, "lo": -7.1, "hi": 3.1, "clear": False, "status": "unclear"},
                     {"label": "Staged", "pct": 2.9, "lo": -1.8, "hi": 7.7, "clear": False, "status": "unclear"}]}
    p.update(kw)
    return p


def finding(label, status, pct=-10.0, lo=-15.0, hi=-5.0, unseen=None):
    e = {"label": label, "pct": pct, "lo": lo, "hi": hi, "clear": status == "clear", "status": status}
    if unseen is not None:
        e["unseen"] = dict(zip(("lo", "hi"), unseen))
    return e


class PhotoEffects(unittest.TestCase):
    def test_sound_file_passes(self):
        p = photo()
        notes = []
        self.assertEqual(g.check_photo_headline(p) + g.check_photo_clear(p, notes=notes) + g.check_photo_tested(p), [])
        self.assertIn("2 clear, 2 not confirmed on new homes, 2 not clear", notes[0])
        self.assertIn("Renovated", notes[0])        # the rounded 0.0 edge is named

    def test_headline_missing_or_absurd(self):
        self.assertIn("missing", g.check_photo_headline(photo(error=None))[0])
        self.assertTrue(any("error.after" in f for f in g.check_photo_headline(photo(error={"before": 17.2}))))
        err = photo()["error"]
        self.assertEqual(len(g.check_photo_headline(photo(error={**err, "after": 140.0}))), 1)

    def test_headline_without_cheap_homes_required(self):
        err = photo()["error"]
        fails = g.check_photo_headline(photo(error={k: v for k, v in err.items() if k != "over"}))
        self.assertTrue(any("error.over" in f for f in fails))
        over = {k: v for k, v in err["over"].items() if k != "after"}
        self.assertEqual(g.check_photo_headline(photo(error={**err, "over": over})), ["missing: error.over.after"])
        self.assertEqual(len(g.check_photo_headline(photo(error={**err, "over": {**err["over"], "homes": 500}}))), 1)
        self.assertEqual(len(g.check_photo_headline(photo(error={**err, "diff": [-2.0, -0.1, -4.4]}))), 1)

    def test_status_must_be_valid_and_match_flag(self):
        effects = photo()["effects"] + [{"label": "Odd", "pct": 1.0, "lo": -1.0, "hi": 3.0, "clear": False, "status": "maybe"}]
        fails = g.check_photo_clear(photo(effects=effects))
        self.assertEqual(len(fails), 1)
        self.assertIn("Odd ('maybe')", fails[0])
        effects = photo()["effects"]
        effects[2] = {**effects[2], "clear": True}            # unconfirmed but flagged clear
        self.assertIn("clear flag disagrees", g.check_photo_clear(photo(effects=effects))[0])
        effects = photo()["effects"]
        effects[3]["parts"][0] = {k: v for k, v in effects[3]["parts"][0].items() if k != "status"}    # parts count too
        self.assertIn("Plaster", g.check_photo_clear(photo(effects=effects))[0])

    def test_too_many_clear(self):
        effects = [finding(f"e{i}", "clear", unseen=(-20.0, -2.0)) for i in range(4)]
        self.assertEqual(len(g.check_photo_clear(photo(effects=effects))), 1)
        self.assertIn("missing", g.check_photo_clear(photo(effects=None))[0])

    def test_clear_shown_range_touching_zero(self):
        effects = [finding("Odd", "clear", lo=-13.0, hi=2.0, unseen=(-20.0, -2.0))] + [finding(f"u{i}", "unclear") for i in range(3)]
        fails = g.check_photo_clear(photo(effects=effects))
        self.assertEqual(len(fails), 1)
        self.assertIn("Odd", fails[0])

    def test_clear_needs_unseen_range_on_the_shown_side(self):
        rest = [finding(f"u{i}", "unclear") for i in range(3)]
        for unseen in (None, (-12.0, 1.5), (2.0, 9.0), (-12.0, 0.0)):    # absent, crossing, wrong side, touching from above
            fails = g.check_photo_clear(photo(effects=[finding("Odd", "clear", unseen=unseen)] + rest))
            self.assertEqual(len(fails), 1, unseen)
            self.assertIn("unseen-homes range", fails[0])
        self.assertEqual(g.check_photo_clear(photo(effects=[finding("Ok", "clear", unseen=(-12.0, -0.0))] + rest)), [])

    def test_tested_homes(self):
        p = photo()
        del p["tested"]
        self.assertEqual(g.check_photo_tested(p), ["missing: tested"])
        self.assertEqual(len(g.check_photo_tested(photo(fitted=800, tested=430))), 1)

    def test_committed_aggregate_passes(self):
        import json
        pe = json.loads((g.ROOT / "engine" / "photo_effects.json").read_text())
        self.assertEqual(g.check_photo_headline(pe) + g.check_photo_clear(pe) + g.check_photo_tested(pe), [])


class Growth5(unittest.TestCase):
    def test_shown_exactly_when_both_windows_have_enough(self):
        areas = [area("A", change5y=12.0), area("B", change5y=None), area("C", change5y=None)]
        self.assertEqual(g.check_growth5_sales(areas, {"A|": 300, "B|": 40, "C|": 9}, {"A|": 10, "B|": 5, "C|": 400}, 10), [])

    def test_thin_window_fails_either_side(self):
        areas = [area("Old thin", change5y=12.0), area("Now thin", change5y=3.0)]
        fails = g.check_growth5_sales(areas, {"Old thin|": 300, "Now thin|": 9}, {"Old thin|": 9, "Now thin|": 400}, 10)
        self.assertEqual(len(fails), 2)

    def test_hidden_despite_enough_sales_fails(self):
        fails = g.check_growth5_sales([area("A", change5y=None)], {"A|": 10}, {"A|": 10}, 10)
        self.assertEqual(len(fails), 1)
        self.assertIn("shows no 5-yr change", fails[0])

    def test_no_recount_fails(self):
        self.assertEqual(len(g.check_growth5_sales([area("A", change5y=1.0)], {"A|": 30}, {}, 10)), 1)

    def test_window_counts_and_prices(self):
        rows = [{"key": "A|", "month": m, "price": i} for i, m in
                enumerate(("2020-05", "2021-04", "2021-05", "2026-04", "2025-05", "2025-04"))]
        self.assertEqual(g.window_counts(rows, "2026-04", 60)["A|"], 2)
        self.assertEqual(g.window_counts(rows, "2026-04", 0)["A|"], 2)
        self.assertEqual(sorted(g.window_prices(rows, "2026-04", 60)["A|"]), [0, 1])

    def test_ranges_and_weights(self):
        good = [area("A", change5y=12.0, change5yLow=4.0, change5yHigh=20.0, change5yWeight=0.6),
                area("B", change5y=None, change5yLow=None, change5yHigh=None, change5yWeight=None)]
        self.assertEqual(g.check_growth5_ranges(good), [])
        bad = [area("Out", change5y=25.0, change5yLow=4.0, change5yHigh=20.0, change5yWeight=0.6),
               area("Heavy", change5y=12.0, change5yLow=4.0, change5yHigh=20.0, change5yWeight=1.2),
               area("Bare", change5y=12.0, change5yLow=None, change5yHigh=None, change5yWeight=0.5),
               area("Ghost", change5y=None, change5yLow=1.0, change5yHigh=3.0, change5yWeight=None)]
        fails = g.check_growth5_ranges(bad)
        self.assertEqual(len(fails), 4)
        for name, f in zip(("Out", "Heavy", "Bare", "Ghost"), fails):
            self.assertIn(name, f)

    @staticmethod
    def _pairs(now, before):
        return {k: (now[k], before[k]) for k in now}

    def test_growth_rebuild_skips_an_area_with_no_like_for_like_basis(self):
        areas, cg, now, old = self._published()
        pairs = self._pairs(now, old)
        pairs["F|"] = None                  # F publishes no change: nothing to rebuild, no half-samples either
        self.assertEqual(g.check_growth5_rebuild(areas, cg, pairs), [])

    def test_change_prices_compares_like_with_like_across_the_switch(self):
        def row(month, price, source="", key="A|"):
            return {"key": key, "month": month, "date": month + "-15", "price": price, "source": source, "type": "single"}
        est = g.A.ROLL_PRICE
        rows = [row("2020-06", 100, est), row("2024-02", 200), row("2025-06", 300)]   # recorded from 2024-02
        estimates = [row("2020-06", 90, est), row("2025-06", 250, est), row("2025-06", 260, est, key="B|")]
        city = next(c for c, cfg in g.A.CITIES.items() if cfg.get("mixed_prices"))
        mixed = g.change_prices(rows, city, "2025-06", 60, estimates)
        self.assertEqual(mixed["A|"], ([250], [90]))           # estimates at both ends, the area's own only
        plain_city = next(c for c, cfg in g.A.CITIES.items() if not cfg.get("mixed_prices"))
        self.assertEqual(g.change_prices(rows, plain_city, "2025-06", 60, estimates)["A|"], ([300], [100]))
        late = g.change_prices(rows, city, "2026-12", 12, estimates)   # past the newest estimate: no basis
        self.assertEqual(late["A|"], ([], [300]))                       # both windows recorded: shown prices
        self.assertIsNone(g.change_prices(rows, city, "2026-12", 60, estimates)["A|"])

    def _published(self):
        import random
        rnd = random.Random(5)
        now = {f"{n}|": [round(rnd.lognormvariate(12 + i * 0.1, 0.5)) for _ in range(30 + 20 * i)] for i, n in enumerate("ABCDE")}
        old = {f"{n}|": [round(rnd.lognormvariate(11.8, 0.5)) for _ in range(25 + 10 * i)] for i, n in enumerate("ABCDE")}
        now["F|"], old["F|"] = [100000] * 40, [90000] * 4          # too few old sales: no change
        areas, noise = [], {}
        for k in now:
            fields, noise[k] = g.A.growth5(now[k], old[k])
            areas.append({"key": k, "name": k[0], **fields})
        spread = g.A.growth5_weights(areas, noise, samples={k: (now[k], old[k]) for k in now})   # as build_city
        return areas, {"spread5": spread}, now, old

    def test_rebuild_matches_engine(self):
        areas, cg, now, old = self._published()
        notes = []
        self.assertEqual(g.check_growth5_rebuild(areas, cg, self._pairs(now, old), notes=notes), [])
        self.assertIn("6 areas rebuilt", notes[0])
        self.assertEqual(g.check_growth5_ranges(areas), [])

    def test_rebuild_catches_drift(self):
        areas, cg, now, old = self._published()
        areas[0]["change5yLow"] = round(areas[0]["change5yLow"] - 0.2, 1)
        areas[1]["change5yWeight"] = round(areas[1]["change5yWeight"] + 0.01, 3)
        fails = g.check_growth5_rebuild(areas, {"spread5": cg["spread5"] + 0.01}, self._pairs(now, old))
        self.assertEqual(len(fails), 3)
        self.assertTrue(any("spread5" in f for f in fails))
        with self.assertRaises(g.Missing):
            g.check_growth5_rebuild(areas, {}, self._pairs(now, old))

    def _published1(self):
        import random
        rnd = random.Random(7)
        now = {f"{n}|": [round(rnd.lognormvariate(12 + i * 0.05, 0.5)) for _ in range(30 + 20 * i)] for i, n in enumerate("ABCD")}
        prev = {f"{n}|": [round(rnd.lognormvariate(12, 0.5)) for _ in range(25 + 10 * i)] for i, n in enumerate("ABCD")}
        old = {k: v[:12] for k, v in prev.items()}
        areas, noise = [], {}
        for k in now:
            c = g.A.pct_change(round(g.A.median(now[k])), round(g.A.median(prev[k])))
            noise[k] = g.A.growth1_noise(now[k], prev[k])
            lo, hi = g.A.growth1_range(noise[k])
            areas.append({"key": k, "name": k[0], "medianYoY": c, "medianYoYLow": lo, "medianYoYHigh": hi, "change5y": 1.0, "change1ySales": min(len(now[k]), len(prev[k])),
                          "change5ySales": min(len(now[k]), len(old[k]))})
        spread = g.A.growth5_weights(areas, noise, field="medianYoY", weight_field="change1yWeight",
                                     samples={k: (list(reversed(now[k])), prev[k]) for k in now})   # order cannot matter
        return areas, {"spread1": spread}, now, prev, old

    def test_growth1_rebuild_matches_and_catches_drift(self):
        areas, cg, now, prev, old = self._published1()
        self.assertEqual(g.check_growth1(areas, cg, self._pairs(now, prev), self._pairs(now, old)), [])
        areas[0]["change1yWeight"] = 1.2
        areas[1]["change1ySales"] += 1
        areas[2]["medianYoYLow"] = round(areas[2]["medianYoYLow"] - 0.3, 1)
        fails = g.check_growth1(areas, cg, self._pairs(now, prev), self._pairs(now, old))
        self.assertTrue(any("not from 0 to 1" in f for f in fails))
        self.assertTrue(any("change1ySales" in f for f in fails))
        self.assertTrue(any("medianYoYLow" in f for f in fails))
        with self.assertRaises(g.Missing):
            g.check_growth1(areas, {}, self._pairs(now, prev), self._pairs(now, old))


class NoiseCalibrationTests(unittest.TestCase):
    def _areas(self):
        import random
        rnd = random.Random(9)
        now, prev, old, areas = {}, {}, {}, []
        for i in range(40):
            k = f"a{i}|"
            n = 20 + 5 * i
            mixed = i % 4 == 0      # some areas sell two very different kinds of home
            draw = lambda: rnd.lognormvariate(12 if not mixed or rnd.random() < 0.5 else 13.2, 0.25 if mixed else 0.5)   # noqa: E731
            now[k], prev[k], old[k] = [draw() for _ in range(n)], [draw() for _ in range(n)], [draw() for _ in range(n)]
            areas.append({"key": k, "name": k, "change5y": 1.0, "medianYoY": 1.0})
        return areas, now, prev, old

    def test_bootstrap_noise_is_calibrated(self):
        areas, now, prev, old = self._areas()
        notes = []
        self.assertEqual(g.check_noise_calibration(areas, now, prev, old, notes=notes), [])
        self.assertIn("5-yr", notes[0])
        r = g.noise_ratio({a["key"]: (now[a["key"]], old[a["key"]]) for a in areas})
        self.assertEqual(r, g.noise_ratio({a["key"]: (now[a["key"]], old[a["key"]]) for a in areas}))   # seeded
        self.assertAlmostEqual(r, 1.0, delta=0.15)

    def test_a_band_it_misses_fails(self):
        areas, now, prev, old = self._areas()
        fails = g.check_noise_calibration(areas, now, prev, old, low=1.3, high=2.0)
        self.assertEqual(len(fails), 2)
        self.assertIsNone(g.noise_ratio({}))


GRADES_SNIPPET = """
export const CHEAP_SHARE = 20
export const TIER_IDS: Graded[] = ['change5y', 'sales12', 'yield']
    if (ps.length * 2 < TIER_IDS.length) return
"""


class TierParts(unittest.TestCase):
    def test_parse_rule(self):
        self.assertEqual(g.parse_tier_rule(GRADES_SNIPPET), (["change5y", "sales12", "yield"], 2, 20.0))
        with self.assertRaises(g.Missing):
            g.parse_tier_rule("export const TIER_IDS: Graded[] = ['sales12']")

    def test_real_grades_ts_still_parses(self):
        ids, k, cheap = g.parse_tier_rule(g.GRADES_TS.read_text())
        self.assertIn("sales12", ids)
        self.assertGreater(k, 0)

    def test_cheap_yield_is_no_part(self):
        self.assertIsNone(g.tier_part({"yield": 9.0, "under50kShare": 25}, "yield", 20))
        self.assertEqual(g.tier_part({"yield": 9.0, "under50kShare": 20}, "yield", 20), 9.0)

    def test_current_rule_passes(self):
        areas = [area("Two", change5y=None, sales12=50, **{"yield": 7.0}), area("One", change5y=None, sales12=50, **{"yield": None})]
        notes = []
        self.assertEqual(g.check_tier_parts(areas, ["change5y", "sales12", "yield"], 2, 20, notes=notes), [])
        self.assertIn("1 of 2 areas tiered", notes[0])

    def test_loosened_rule_fails(self):
        # a rule tiering with one part of three (ps.length * 3 < 3) would tier "One"
        areas = [area("One", change5y=None, sales12=50, **{"yield": 8.0, "under50kShare": 40})]
        fails = g.check_tier_parts(areas, ["change5y", "sales12", "yield"], 3, 20)
        self.assertEqual(len(fails), 1)
        self.assertIn("1 part", fails[0])

    def test_unknown_part(self):
        with self.assertRaises(g.Missing):
            g.check_tier_parts([area("A")], ["schools"], 2, 20)


class Incidents(unittest.TestCase):
    def test_a_city_marking_no_area_shows_none_up_or_down(self):
        flat = [area("A", crimeTrend="flat", crimeYoY=None, crimeChange=154.5), area("B", crimeTrend=None, crimeYoY=None)]
        self.assertEqual(g.check_no_area_trend(flat, {"crimeAreaTrend": False}), [])
        marked = flat + [area("C", crimeTrend="up", crimeYoY=86.2)]
        self.assertEqual(len(g.check_no_area_trend(marked, {"crimeAreaTrend": False})), 2)   # the trend and the marked change
        self.assertEqual(len(g.check_no_area_trend(flat, {})), 1)                                # the context must say so

    def test_shown_change_on_big_counts_passes(self):
        areas = [area("A", crimeTrend="down", residents=30000, crimeChange=-33.3, crimeChangeFewest=400),
                 area("B", crimeTrend="flat", residents=30000, crimeChange=None, crimeChangeFewest=2)]
        self.assertEqual(g.check_incident_floor(areas, {"A|": (400, 600), "B|": (3, 2)}, 10, 2000), [])

    def test_shown_change_below_floor_fails(self):
        areas = [area("A", crimeTrend="up", residents=30000, crimeChange=None, crimeChangeFewest=9)]
        fails = g.check_incident_floor(areas, {"A|": (25, 9)}, 10, 2000)
        self.assertEqual(len(fails), 1)
        self.assertIn("9 -> 25", fails[0])

    def test_shown_change_few_residents_or_no_recount_fails(self):
        self.assertEqual(len(g.check_incident_floor([area("A", crimeTrend="up", residents=900, crimeChange=100.0, crimeChangeFewest=200)], {"A|": (400, 200)}, 10, 2000)), 1)
        self.assertEqual(len(g.check_incident_floor([area("A", crimeTrend="up", residents=9000)], {}, 10, 2000)), 1)

    def test_always_shown_change_must_match_the_store(self):
        ok = area("A", crimeTrend="flat", residents=9000, crimeChange=6.2, crimeChangeFewest=500)
        self.assertEqual(g.check_incident_floor([ok], {"A|": (531, 500)}, 10, 2000), [])
        wrong = dict(ok, crimeChange=None)
        self.assertEqual(len(g.check_incident_floor([wrong], {"A|": (531, 500)}, 10, 2000)), 1)
        thin = dict(ok, crimeChange=12.0, crimeChangeFewest=8)          # a change shown on 8 incidents
        self.assertEqual(len(g.check_incident_floor([thin], {"A|": (9, 8)}, 10, 2000)), 1)

    def test_trend_agreement(self):
        areas = [area("A", crimeTrend="down"), area("B", crimeTrend="flat"), area("C", crimeTrend=None)]
        counts = {"A|": (100, 300), "B|": (2000, 2000), "C|": (1, 1)}
        agree, total = g.incident_trend_agreement(areas, counts, 0.1)
        self.assertEqual((agree, total), (2, 2))
        # the city's change is taken out: B steady while the city falls 9% is still within the usual swing, but
        # with a city of B alone falling A's fall would read differently
        areas[1]["crimeTrend"] = "up"
        self.assertEqual(g.incident_trend_agreement(areas, counts, 0.1), (1, 2))


class Runner(unittest.TestCase):
    def test_run_statuses(self):
        out = []
        g.run("ok", lambda n: n.append("3 of 3") or [], out)
        g.run("bad", lambda n: ["broke"], out)
        g.run("gone", lambda n: (_ for _ in ()).throw(g.Missing("missing file x.json")), out)
        g.run("skip", lambda n: ("SKIP", "no data"), out)
        self.assertEqual([s for s, _, _ in out], ["PASS", "FAIL", "FAIL", "SKIP"])
        self.assertEqual(out[0][2], "3 of 3")
        self.assertIn("missing file", out[2][2])


class PropertyRate(unittest.TestCase):
    @staticmethod
    def areas(floor):
        # thirty areas, 3,000 residents each, 30-320 incidents
        out = []
        for i in range(30):
            n = 30 + 10 * i
            out.append(area(f"A{i}", propertyCount=n, residents=3000, propertyMin=floor, propertyRaw=round(n / 3000 * 1000, 1),
                            propertyExpected=175.0))     # 3,000 x 5,250 / 90,000
        return out

    def recount(self, areas):
        return {a["key"]: a["propertyCount"] for a in areas}

    @staticmethod
    def refit(areas):
        """Expected counts again after a test changes counts or residents (rated areas pooled, as the engine does)."""
        have = [a for a in areas if a["residents"] >= 2000]
        m = sum(a["propertyCount"] for a in have) / sum(a["residents"] for a in have)
        for a in have:
            a["propertyExpected"] = round(a["residents"] * m, 1)

    def test_matching_recount_and_frozen_floor_pass(self):
        for city, floor in (("philadelphia", 150), ("nyc", 75), ("chicago", 20)):
            areas = self.areas(floor)
            notes = []
            self.assertEqual(g.check_property(areas, self.recount(areas), floor, context={"propertyMin": floor}, city=city, notes=notes), [])
            self.assertIn("per 1,000 residents;", notes[0])
            self.assertIn(f"floor {floor} (frozen {floor})", notes[0])

    def test_expected_count_must_be_residents_times_the_city_rate(self):
        areas = self.areas(20)
        self.assertEqual(g.check_property(areas, self.recount(areas), 20, city="chicago"), [])
        areas[4]["propertyExpected"] = round(areas[4]["propertyCount"] * 1.0, 1)      # the area's own count: wrong
        fails = g.check_property(areas, self.recount(areas), 20, city="chicago")
        self.assertEqual(len(fails), 1, fails)
        self.assertIn("propertyExpected", fails[0])
        for a in areas:
            del a["propertyExpected"]
        self.assertEqual(g.check_property(areas, self.recount(areas), 20, city="chicago"), ["no area publishes propertyExpected"])

    def test_floor_off_the_constant_fails(self):
        areas = self.areas(75)
        fails = g.check_property(areas, self.recount(areas), 75, city="chicago")
        self.assertTrue(any("not the frozen 20" in f for f in fails))

    def test_a_worker_weight_or_worker_count_fails(self):
        areas = self.areas(20)
        self.assertEqual(len(g.check_property(areas, self.recount(areas), 20, context={"propertyWorkerWeight": 0.1}, city="chicago")), 1)
        areas[0]["workers"] = 1000
        self.assertEqual(len(g.check_property(areas, self.recount(areas), 20, city="chicago")), 1)

    def test_a_rate_per_residents_plus_workers_fails(self):
        areas = self.areas(20)
        areas[5]["propertyRaw"] = round(areas[5]["propertyCount"] / (3000 + 1000) * 1000, 1)
        self.assertEqual(len(g.check_property(areas, self.recount(areas), 20, city="chicago")), 1)

    def test_zero_incidents_show_no_rate(self):
        areas = self.areas(20)
        areas[0].update(propertyCount=0, propertyRaw=None, propertyRate=None)
        self.refit(areas)
        self.assertEqual(g.check_property(areas, self.recount(areas), 20, city="chicago"), [])
        areas[0].update(propertyRaw=0.0, propertyRate=1.5)
        self.assertEqual(len(g.check_property(areas, self.recount(areas), 20, city="chicago")), 1)

    def test_wrong_count_rate_or_residents_fail(self):
        areas = self.areas(20)
        areas[0]["propertyRaw"] = 99.0
        areas[2]["residents"] = 1500
        self.refit(areas)
        recount = self.recount(areas)
        recount["A3|"] = 1
        fails = g.check_property(areas, recount, 20, city="chicago")
        self.assertEqual(len(fails), 3, fails)

    def test_jobs_lookup_keeps_no_breakdown(self):
        self.assertEqual(g.check_jobs_columns(["key", "lat", "lon", "jobs", "year"]), [])
        self.assertEqual(len(g.check_jobs_columns(["key", "lat", "lon", "jobs", "year", "CR01"])), 1)
        self.assertEqual(g.check_jobs_columns(None), [])

    def test_site_fills_the_grade_from_the_floor_and_draws_it_hollow_below(self):
        ok = ("export const propertyGraded = (a: { propertyCount?: number | null; propertyMin?: number | null }) =>\n"
              "  a.propertyMin != null && Math.max(a.propertyCount ?? 0, a.propertyExpected ?? 0) >= a.propertyMin\n"
              "  if (id === 'propertyRate') return propertyGraded(a)\n"
              "export const gradeHollow = (a: GradeArea, id: Graded) => !gradeShown(a, id)\n")
        screener = "const hollow = id != null && gradeHollow(s.area, id!)"
        self.assertEqual(g.check_property_floor_in_site(ok, screener), [])
        self.assertEqual(len(g.check_property_floor_in_site(ok.replace(">= a.propertyMin", ">= 150"), screener)), 1)
        self.assertEqual(len(g.check_property_floor_in_site(ok.replace("return propertyGraded(a)", "return true"), "")), 2)
        self.assertEqual(len(g.check_property_floor_in_site(ok, screener + " if (x) pc[thi].set(a.key, 50)")), 1)
        with self.assertRaises(g.Missing):
            g.check_property_floor_in_site("", screener)

    def test_real_grades_ts_still_passes_the_floor_rules(self):
        screener = "const hollow = id != null && gradeHollow(s.area, id!)"
        self.assertEqual(g.check_property_floor_in_site(g.GRADES_TS.read_text(), screener), [])

    def test_every_change_has_a_weight(self):
        ok = [area("A", change5y=10.0, change5yWeight=0.4, medianYoY=2.0, change1yWeight=0.0), area("B", change5y=None, change5yWeight=None, medianYoY=None, change1yWeight=None)]
        self.assertEqual(g.check_growth_weights(ok), [])
        bad = [area("A", change5y=10.0, change5yWeight=None, medianYoY=None, change1yWeight=0.5)]
        self.assertEqual(len(g.check_growth_weights(bad)), 2)


if __name__ == "__main__":
    unittest.main()


class CondoRatios(unittest.TestCase):
    """2d: the published condo ratios against the guard's own recount from the store's condo lookups."""

    def lookups(self, high=40, other=40):
        import datetime as dt
        units, values, sales = {}, {}, {}
        for i in range(high + other):
            p = f"P{i}"
            units[p] = {"bdesc": "RES CONDO 5+ STY MASONRY" if i < high else "RES CONDO 3 STY MASONRY"}
            values[p] = {"mv": "2025:100000;2026:200000;2027:200000"}
            ratio = 1.2 if i < high else 0.9
            sales[f"D{i}"] = {"date": (dt.date(2026, 6, 1) + dt.timedelta(days=i % 60)).isoformat(),
                              "price": str(round(200000 * ratio)), "parcel": p}
        return units, values, sales

    def section(self, **over):
        s = {"estimateDate": "2026-12-02", "status": "ok", "sales": 80, "newestSale": "2026-07-30", "clockSale": "2026-07-21",
             "ratios": {"high": {"ratio": 1.2, "n": 40, "own": True}, "other": {"ratio": 0.9, "n": 40, "own": True},
                        "pooled": {"ratio": round((1.2 * 0.9) ** 0.5, 6), "n": 80}}}
        s.update(over)
        return s

    def recount(self, **kw):
        import datetime as dt
        return g.condo_recount(*self.lookups(**kw), dt.date(2026, 12, 2))

    def test_matching_section_passes(self):
        notes = []
        self.assertEqual(g.check_condo_ratios(self.section(), self.recount(), notes=notes), [])
        self.assertIn("5+ storey 1.2", notes[0])

    def test_wrong_ratio_count_or_date_fails(self):
        bad = self.section(ratios={"high": {"ratio": 1.25, "n": 40, "own": True}, "other": {"ratio": 0.9, "n": 40, "own": True},
                                   "pooled": {"ratio": round((1.2 * 0.9) ** 0.5, 6), "n": 80}})
        self.assertTrue(any("high ratio" in f for f in g.check_condo_ratios(bad, self.recount())))
        self.assertTrue(any("window sales" in f for f in g.check_condo_ratios(self.section(sales=79), self.recount())))
        self.assertTrue(any("newest sale" in f for f in g.check_condo_ratios(self.section(newestSale="2026-07-01"), self.recount())))
        self.assertIn("missing", g.check_condo_ratios(None, self.recount())[0])

    def test_a_group_under_30_must_show_the_pooled_ratio(self):
        rc = self.recount(high=29)
        pooled = rc["ratio"]["pooled"]
        ok = self.section(sales=69, ratios={"high": {"ratio": round(pooled, 6), "n": 29, "own": False},
                                            "other": {"ratio": 0.9, "n": 40, "own": True},
                                            "pooled": {"ratio": round(pooled, 6), "n": 69}}, newestSale=rc["newest"],
                          clockSale=rc["clock"])
        self.assertEqual(g.check_condo_ratios(ok, rc), [])
        wrong = dict(ok, ratios=dict(ok["ratios"], high={"ratio": 1.2, "n": 29, "own": True}))
        self.assertEqual(len(g.check_condo_ratios(wrong, rc)), 2)

    def test_ok_status_on_stale_or_thin_data_fails(self):
        import datetime as dt
        units, values, sales = self.lookups()
        rc = g.condo_recount(units, values, sales, dt.date(2027, 6, 1))     # newest 2026-07-30: over 9 months
        s = self.section(estimateDate="2027-06-01", sales=rc["n"]["pooled"], newestSale=rc["newest"], clockSale=rc["clock"],
                         ratios={k: {"ratio": round(rc["ratio"][k], 6), "n": rc["n"][k], "own": rc["n"][k] >= 30}
                                 for k in ("high", "other")} | {"pooled": {"ratio": round(rc["ratio"]["pooled"], 6), "n": rc["n"]["pooled"]}})
        self.assertTrue(any("more than 9 months" in f for f in g.check_condo_ratios(s, rc)))
        self.assertTrue(any("10th-newest" in f for f in g.check_condo_ratios(dict(s, clockSale="2026-01-01"), rc)))
        self.assertEqual(g.check_condo_ratios(dict(s, status="stale"), rc), [])


class CondoCards(unittest.TestCase):
    """2e: a priced condo card is its unit's city value x the ratio it states, the block's ratio for its group."""

    def doc(self, value=390_000, ratio=1.008879, date="2026-12-02"):
        return {"condo": {"estimateDate": date, "ratios": {"high": {"ratio": 1.008879}, "other": {"ratio": 1.10943},
                                                           "pooled": {"ratio": 1.053025}}},
                "cards": [{"address": "1326 Spruce St #1605", "estimate": {"kind": "condo", "value": value, "cityValue": 385800,
                                                                            "ratio": ratio, "highRise": True}},
                          {"address": "house", "estimate": {"kind": "model", "value": 1}}]}

    MODEL = {"estimateDate": "2026-12-02", "ratios": {"high": {"ratio": 1.008879}, "other": {"ratio": 1.10943},
                                                      "pooled": {"ratio": 1.053025}}}

    def test_sound_cards_pass(self):
        notes = []
        self.assertEqual(g.check_condo_cards(self.doc(), self.MODEL, notes=notes), [])
        self.assertIn("1 priced condo cards", notes[0])

    def test_wrong_value_or_ratio_or_disagreeing_files_fail(self):
        self.assertTrue(any("is not city value" in f for f in g.check_condo_cards(self.doc(value=400_000), self.MODEL)))
        self.assertTrue(any("in the condo block" in f for f in g.check_condo_cards(self.doc(ratio=1.10943, value=430_000), self.MODEL)))
        other = dict(self.MODEL, ratios=dict(self.MODEL["ratios"], high={"ratio": 1.2}))
        self.assertTrue(any("differs between" in f for f in g.check_condo_cards(self.doc(), other)))
        self.assertEqual(g.check_condo_cards(self.doc(), dict(other, estimateDate="2026-11-30")), [])   # another day
        self.assertEqual(g.check_condo_cards({"cards": []}, None)[0], "SKIP")


class TestLotDrawings(unittest.TestCase):
    CARDS = {"cards": [{"id": "1 A ST"}, {"id": "2 B ST"}]}

    def test_drawings_of_current_cards_pass(self):
        self.assertEqual(g.check_lot_drawings(self.CARDS, {"lots": {"1 A ST": {"home": "", "near": ""}}}, 1000), [])

    def test_stray_drawing_or_large_file_fails(self):
        self.assertTrue(any("no card" in f for f in g.check_lot_drawings(self.CARDS, {"lots": {"9 Z ST": {}}}, 1000)))
        self.assertTrue(any("over" in f for f in g.check_lot_drawings(self.CARDS, {"lots": {}}, 1_600_000)))
        self.assertEqual(g.check_lot_drawings(self.CARDS, {}, 10), ["missing: listing-lots.json lots"])
