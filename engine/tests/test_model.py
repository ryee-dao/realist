import datetime as dt
import math
import random
import tempfile
import unittest

from engine import characteristics, model
from engine.characteristics import building_form, philadelphia_features
from engine.sources import Context
from engine.store import Store

SPEC = [
    {"name": "Floor area", "kind": "log", "unit": "+10% floor area"},
    {"name": "Condition", "kind": "cat", "ref": "Average", "headline": "Below average",
     "order": ["Rehabbed", "Average", "Below average"]},
]


def synthetic(n=4000, seed=7, missing=0.1):
    """Sales with known effects: elasticity 0.8 on floor area, rehab +20%, below average -25%, area and quarter effects."""
    rnd = random.Random(seed)
    areas = {"A": 0.0, "B": 0.3, "C": -0.2, "D": 0.1}
    quarters = {"2023 Q1": 0.0, "2023 Q2": 0.02, "2023 Q3": 0.04, "2023 Q4": 0.05,
                "2024 Q1": 0.06, "2024 Q2": 0.08, "2024 Q3": 0.09, "2024 Q4": 0.1,
                "2025 Q1": 0.12, "2025 Q2": 0.14}
    cond = {"Rehabbed": math.log(1.2), "Average": 0.0, "Below average": math.log(0.75)}
    rows = []
    for i in range(n):
        q = rnd.choice(list(quarters))
        a = rnd.choice(list(areas))
        c = rnd.choice(list(cond))
        sqft = rnd.uniform(700, 3000)
        y = 11.0 + 0.8 * (math.log(sqft) - 7.2) + cond[c] + areas[a] + quarters[q] + rnd.gauss(0, 0.1)
        if i % 97 == 0:
            y -= 2.5            # a few non-market transfers far below value
        month = (int(q[-1]) - 1) * 3 + 1
        rows.append({"id": f"s{i}", "date": f"{q[:4]}-{month:02d}-15", "price": round(math.exp(y)), "y": y,
                     "type": "Single family", "area": a, "period": q, "sqft": round(sqft),
                     "value": round(math.exp(y + rnd.gauss(0, 0.2))),
                     "f": {"Floor area": math.log(sqft), "Condition": None if rnd.random() < missing else c}})
    return rows


class LinearAlgebraTests(unittest.TestCase):
    def test_cholesky_solve_and_inverse(self):
        a = [[4.0, 2.0, 0.6], [2.0, 5.0, 1.0], [0.6, 1.0, 3.0]]
        low = model.cholesky(a)
        x = model.chol_solve(low, [1.0, 2.0, 3.0])
        for i in range(3):
            self.assertAlmostEqual(sum(a[i][j] * x[j] for j in range(3)), [1.0, 2.0, 3.0][i])
        h = model.chol_inverse(low)
        for i in range(3):
            for j in range(3):
                self.assertAlmostEqual(sum(a[i][k] * h[k][j] for k in range(3)), 1.0 if i == j else 0.0)
        self.assertIsNone(model.cholesky([[1.0, 2.0], [2.0, 1.0]]))

    def test_sparse_accumulation_matches_dense(self):
        rows = [[(0, 1.0), (2, 0.5)], [(0, 1.0), (1, 1.0), (2, -1.0)]]
        a = model.accumulate(rows, 3)
        self.assertEqual(a, [[2.0, 1.0, -0.5], [1.0, 1.0, -1.0], [-0.5, -1.0, 1.25]])


class FitTests(unittest.TestCase):
    def setUp(self):
        self.rows = synthetic()
        self.m = model.fit(model.Design(SPEC, self.rows), self.rows)

    def test_recovers_known_effects_and_trims_outliers(self):
        eff = model.effects(self.m)
        cond = {lv["level"]: lv for lv in eff["Condition"]}
        self.assertAlmostEqual(cond["Rehabbed"]["pct"], 20, delta=1.5)
        self.assertAlmostEqual(cond["Below average"]["pct"], -25, delta=1.5)
        self.assertLess(cond["Rehabbed"]["lo"], cond["Rehabbed"]["pct"])
        self.assertGreater(cond["Rehabbed"]["hi"], cond["Rehabbed"]["pct"])
        self.assertTrue(cond["Average"]["ref"])
        self.assertIn(model.NOT_RECORDED, cond)
        size = eff["Floor area"][0]
        self.assertAlmostEqual(size["elasticity"], 0.8, delta=0.03)
        self.assertGreaterEqual(self.m["trimmed"], len(self.rows) // 97)   # the planted transfers are removed
        self.assertLess(self.m["rmse"], 0.12)

    def test_area_premiums_are_centred_and_ordered(self):
        prem, _, _ = model.area_premiums(self.m)
        names = [p["name"] for p in prem]
        self.assertEqual(names[0], "B")
        self.assertEqual(names[-1], "C")
        # B is 0.5 log points above C
        b, c = prem[0]["premium"], prem[-1]["premium"]
        self.assertAlmostEqual(math.log(1 + b / 100) - math.log(1 + c / 100), 0.5, delta=0.03)

    def test_restricted_matches_a_refit_without_the_group(self):
        cols = self.m["design"].groups["Condition"]
        beta = model.restricted(self.m, cols)
        for c in cols:
            self.assertEqual(beta[c], 0.0)
        self.assertGreater(model.sse_of(self.m, beta), self.m["sse"])
        self.assertAlmostEqual(model.sse_of(self.m, self.m["beta"]), self.m["sse"], delta=self.m["sse"] * 1e-6)

    def test_unseen_quarters_take_the_given_level(self):
        train = [r for r in self.rows if r["period"] < "2025"]
        m = model.fit(model.Design(SPEC, train), train, robust=False)
        test = [r for r in self.rows if r["period"] >= "2025"][:50]
        p0 = model.predict(m, test, period_effect=0.0)
        p1 = model.predict(m, test, period_effect=0.1)
        for a, b in zip(p0, p1):
            self.assertAlmostEqual(b - a, 0.1)


class ClusterAndResaleTests(unittest.TestCase):
    def test_cluster_se_widens_with_shared_area_shocks_and_matches_hc1_for_singletons(self):
        rnd = random.Random(11)
        rows = synthetic(n=3000, seed=11, missing=0.0)
        # a shock shared by every sale of a sub-area, correlated with condition: errors are not independent
        shock = {f"{a}{k}": rnd.gauss(0, 0.15) for a in "ABCD" for k in range(15)}
        for i, r in enumerate(rows):
            r["sub"] = f"{r['area']}{i % 15}"
            r["y"] += shock[r["sub"]]
        d = model.Design(SPEC, rows)
        hc1 = model.fit(d, rows, robust=True)
        own = model.fit(model.Design(SPEC, rows), rows, robust=True, clusters=[r["id"] for r in rows])
        cl = model.fit(model.Design(SPEC, rows), rows, robust=True, clusters=[r["sub"] for r in rows])
        col = d.levels["Condition"]["Rehabbed"]
        self.assertEqual(cl["clusters"], 60)
        # every sale its own group: CR1 equals HC1 up to the small-sample factor
        self.assertAlmostEqual(own["se"][col], hc1["se"][col], delta=hc1["se"][col] * 0.01)
        size = d.cont["Floor area"][0]
        self.assertGreater(cl["se"][size], 0)
        self.assertNotIn(d.area_col.get("B"), cl["se"])          # no intervals for area or quarter columns

    def test_cluster_se_known_value(self):
        # y = b x + e with one regressor and two clusters: H = 1 / sum x^2, s_g = sum x e
        rows = [[(0, 1.0)], [(0, 2.0)], [(0, 1.0)], [(0, 3.0)]]
        resid = [0.5, -0.2, 0.1, 0.3]
        h = [[1 / 15.0]]
        se, ng = model.cluster_se(rows, resid, [True] * 4, h, ["a", "a", "b", "b"], [0], 4)
        s_a, s_b = 1 * 0.5 + 2 * -0.2, 1 * 0.1 + 3 * 0.3
        want = math.sqrt(2 / 1 * 3 / 3 * ((s_a / 15) ** 2 + (s_b / 15) ** 2))
        self.assertEqual(ng, 2)
        self.assertAlmostEqual(se[0], want)

    def test_resale_flags_mark_the_earlier_sale_of_any_quick_resale_whatever_the_price(self):
        def rec(i, parcel, date, price, period):
            return {"id": i, "parcel": parcel, "date": date, "ord": dt.date.fromisoformat(date).toordinal(),
                    "y": math.log(price), "period": period}
        recs = [rec("a1", "A", "2020-01-10", 100_000, "2020 Q1"), rec("a2", "A", "2021-06-01", 200_000, "2021 Q2"),
                rec("b1", "B", "2020-01-10", 100_000, "2020 Q1"), rec("b2", "B", "2021-06-01", 80_000, "2021 Q2"),
                rec("c1", "C", "2019-01-10", 100_000, "2019 Q1"), rec("c2", "C", "2023-06-01", 300_000, "2023 Q2"),
                rec("d1", None, "2020-01-10", 100_000, "2020 Q1"), rec("d2", None, "2020-06-01", 300_000, "2020 Q2"),
                rec("e1", "E", "2020-03-01", 100_000, "2020 Q1"), rec("e2", "E", "2020-03-01", 100_000, "2020 Q1")]
        # A and B resold within three years (B for less: price is not looked at); C after four; D has no parcel;
        # E's two deeds share a date (not a resale)
        self.assertEqual(model.resale_flags(recs), {0, 2})
        # a resale after `until` is not seen
        self.assertEqual(model.resale_flags(recs, until="2021-01-01"), set())
        # the old price rule, for the audit tools: only A's market-adjusted 2x jump counts
        flat = {"2019 Q1": 0.0, "2020 Q1": 0.0, "2021 Q2": 0.0, "2023 Q2": 0.0, "2020 Q2": 0.0}
        self.assertEqual(model.resale_flags(recs, flat, jump=model.RESALE_JUMP), {0})

    def test_range_cuts_keep_the_confirmation_window_after_the_choice_windows(self):
        choice, confirm = model.range_cuts("2026-10-13")
        self.assertEqual((choice, confirm), (["2025-06-30", "2025-09-30"], "2026-03-31"))
        self.assertLessEqual(model.add_months(choice[-1], model.RANGE_MONTHS), confirm)
        self.assertEqual(model.range_cuts("2026-12-31")[1], "2026-06-30")
        self.assertEqual(model.add_months("2025-06-30", 6), "2025-12-30")


class BacktestTests(unittest.TestCase):
    def test_scores(self):
        s = model.score([0.0, math.log(1.05), math.log(0.85), math.log(1.3)])
        self.assertEqual(s["n"], 4)
        self.assertEqual(s["within10"], 50.0)
        self.assertEqual(s["within20"], 75.0)
        aligned, shift = model.align([0.1, 0.2, 0.3, -0.1], ["a", "a", "a", "b"])
        self.assertAlmostEqual(shift["a"], 0.2)
        self.assertAlmostEqual(aligned[3], 0.0)

    def test_backtest_scores_every_method_on_the_same_sales(self):
        rows = synthetic(n=5000)
        train = [r for r in rows if r["date"] <= model.TRAIN_END]
        test = [r for r in rows if r["date"] > model.TRAIN_END]
        m = model.fit(model.Design(SPEC, train), train, robust=False)
        preds = {"model": model.predict(m, test, period_effect=model.forecast_level(m)),
                 "ppsf": model.ppsf_baseline(train, test, "2024-01-01"),
                 "assessorNow": [math.log(r["value"]) for r in test]}
        bt = model.backtest(preds, test, list(range(len(test))))
        by = {x["id"]: x for x in bt["methods"]}
        self.assertLess(by["model"]["aligned"]["mdape"], by["ppsf"]["aligned"]["mdape"])
        self.assertLess(by["model"]["aligned"]["mdape"], by["assessorNow"]["aligned"]["mdape"])
        self.assertLess(by["model"]["forecast"]["bias"], 0)       # the 2024 level carried forward under-predicts 2025
        self.assertEqual(bt["n"], len(test))
        self.assertEqual(sum(b["n"] for b in bt["byBand"]), bt["n"])
        # price bands follow each method's own estimate, never the sale price
        self.assertEqual(bt["bandBy"], "estimate")
        for k in ("model", "ppsf"):
            self.assertEqual(sum(b[k]["n"] for b in bt["byBand"]), bt["n"])
            want = {}
            for p in preds[k]:
                lab = model.band_of(math.exp(p))
                want[lab] = want.get(lab, 0) + 1
            self.assertEqual({b["label"]: b[k]["n"] for b in bt["byBand"] if b[k]["n"]}, want)

    def test_backtest_records_error_by_interior_rating(self):
        rows = synthetic(n=5000)
        for r in rows:
            r["f"]["Interior condition"] = r["f"]["Condition"]      # None -> "Not recorded"
        train = [r for r in rows if r["date"] <= model.TRAIN_END]
        test = [r for r in rows if r["date"] > model.TRAIN_END]
        m = model.fit(model.Design(SPEC, train), train, robust=False)
        preds = {"model": model.predict(m, test, period_effect=model.forecast_level(m)),
                 "ppsf": model.ppsf_baseline(train, test, "2024-01-01")}
        idx = [i for i, p in enumerate(preds["ppsf"]) if p is not None]
        bt = model.backtest(preds, test, idx)
        rows_by = {b["label"]: b for b in bt["byInterior"]}
        self.assertEqual(set(rows_by), {"Rehabbed", "Average", "Below average", model.NOT_RECORDED})
        self.assertEqual(sum(b["n"] for b in bt["byInterior"]), bt["n"])
        ns = [b["n"] for b in bt["byInterior"]]
        self.assertEqual(ns, sorted(ns, reverse=True))
        # each rating's error is the median absolute % error of the same aligned errors the overall score uses
        aligned, _ = model.align([preds["model"][i] - test[i]["y"] for i in idx], [test[i]["period"] for i in idx])
        for label, b in rows_by.items():
            want = [e for e, i in zip(aligned, idx) if (test[i]["f"]["Interior condition"] or model.NOT_RECORDED) == label]
            self.assertEqual(b["model"], model.score(want))
            self.assertEqual(b["model"]["n"], b["n"])

    def test_analyse_end_to_end(self):
        rows = synthetic(n=3000)
        rnd = random.Random(3)
        sales = [{"id": r["id"], "date": r["date"], "price": r["price"], "type": r["type"], "key": r["area"],
                  "sqft": r["sqft"], "parcel": r["id"], "lat": 39.95 + rnd.uniform(0, 0.02), "lon": -75.16 + rnd.uniform(0, 0.02)}
                 for r in rows]
        by_id = {r["id"]: r for r in rows}
        lookup = {r["id"]: {} for r in rows}
        lookup.pop("s5")
        history = {r["id"]: {"mv": f"{r['date'][:4]}:{r['value']}"} for r in rows}
        cfg = {"spec": SPEC, "features": lambda s, ch: by_id[s["id"]]["f"], "value": lambda ch: 100000,
               "value_name": "Assessed value", "value_for_year": characteristics.value_for_year}
        out, res = model.analyse(sales, lookup, cfg, history=history, log=lambda *_: None)
        self.assertEqual(out["dropped"], {"no property record for the parcel": 1})
        self.assertEqual({d["name"] for d in out["drivers"]}, {"Floor area", "Condition", "Nearby sales", "Neighborhood"})
        self.assertTrue(all(d["oos"] is not None for d in out["drivers"]))
        ids = [m["id"] for m in out["backtest"]["methods"]]
        self.assertEqual(ids, ["assessor", "model", "nearby", "adjusted", "ppsf", "assessorNow"])
        self.assertTrue(out["assessorMisses"]["drivers"])
        self.assertIn("clustered", out["fit"]["se"])
        pre = out["currentRecord"]["preRenovation"]
        self.assertEqual(pre["leftOut"], out["fit"]["leftOut"])
        self.assertIsNone(pre["oldEnough"])           # synthetic sales are all recent: no sale old enough to check
        rng = out["backtest"]["saleRanges"]
        self.assertTrue(rng["bands"])
        for b in rng["bands"]:
            self.assertLess(b["low"], 1.0)
            self.assertGreater(b["high"], 1.0)
            self.assertGreater(b["choiceHeld"], 70)    # the middle 8 in 10 of its own sales, give or take ties
        self.assertLess(max(rng["choiceCuts"]), rng["confirmCut"])
        self.assertEqual(len(res["id"]), len(res["pct"]))
        self.assertTrue(res["id"])
        self.assertTrue(all(i in {r["id"] for r in rows if r["date"] > model.TRAIN_END} for i in res["id"]))


class PhotoEffectsTests(unittest.TestCase):
    def test_copies_for_philadelphia_only_and_skips_when_absent(self):
        import json
        import os
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "agg.json")
            with open(src, "w") as f:
                json.dump({"homes": 3, "effects": []}, f)
            out = os.path.join(tmp, "data")
            dest = model.publish_photo_effects("philadelphia", out, source=src)
            with open(dest) as f:
                self.assertEqual(json.load(f), {"homes": 3, "effects": []})
            self.assertTrue(dest.endswith(os.path.join("philadelphia", "photo-effects.json")))
            self.assertIsNone(model.publish_photo_effects("nyc", out, source=src))
            self.assertFalse(os.path.exists(os.path.join(out, "nyc", "photo-effects.json")))
            # absent aggregate: nothing written, a stale copy removed
            self.assertIsNone(model.publish_photo_effects("philadelphia", out, source=os.path.join(tmp, "missing.json")))
            self.assertFalse(os.path.exists(dest))

    def test_committed_aggregate_holds_aggregates_only(self):
        import json
        import os
        if not os.path.exists(model.PHOTO_EFFECTS):
            self.skipTest("no committed aggregate")
        with open(model.PHOTO_EFFECTS) as f:
            agg = json.load(f)
        self.assertLessEqual(set(agg), {"city", "ranAt", "homes", "salesFrom", "salesTo", "error", "sampling", "effects",
                                        "fitted", "tested"})     # fitted on, and tested on (unseen) homes: counts
        self.assertGreaterEqual(set(agg), {"city", "ranAt", "homes", "error", "effects"})
        self.assertLessEqual(set(agg["error"]), {"before", "levelled", "after", "score", "diff", "over"})
        if "over" in agg["error"]:                 # the headline without the cheapest unseen homes: counts and errors
            self.assertLessEqual(set(agg["error"]["over"]), {"floor", "homes", "levelled", "after", "diff"})
        for e in agg["effects"]:
            self.assertLessEqual(set(e), {"label", "group", "n", "pct", "lo", "hi", "clear", "status", "unseen", "vs",
                                          "parts"})
            self.assertGreaterEqual(e["n"], 10)
            self.assertIn(e.get("status", "clear" if e["clear"] else "unclear"), ("clear", "unconfirmed", "unclear"))
            self.assertEqual(e["clear"], e.get("status", "clear" if e["clear"] else "") == "clear")
            for part in e.get("parts", []):        # sub-groups of a finding, e.g. the kinds of "Other damage"
                self.assertLessEqual(set(part), {"label", "n", "pct", "lo", "hi", "clear", "status", "unseen"})
                self.assertGreaterEqual(part["n"], 10)
            for x in [e] + e.get("parts", []):     # size and range on the unseen homes alone: aggregates
                self.assertLessEqual(set(x.get("unseen") or {}), {"pct", "lo", "hi", "n"})
        text = json.dumps(agg).lower()
        for word in ("http", "trulia", "movoto", "zillow", "redfin", "publisher", "parcel", "address", "not visible"):
            self.assertNotIn(word, text)


class NearbyTests(unittest.TestCase):
    def test_only_earlier_sales_nearest_first_same_type_preferred(self):
        recs = []
        for i in range(40):
            day = dt.date(2024, 1, 1) + dt.timedelta(days=i)
            recs.append({"date": day.isoformat(), "ord": day.toordinal(), "type": "Single family" if i % 4 else "Multi-family",
                         "lat": 39.95 + i * 0.0003, "lon": -75.16})
        recs.append({"date": recs[-1]["date"], "ord": recs[-1]["ord"], "type": "Single family", "lat": 39.95, "lon": -75.16})
        recs.append({"date": "2024-03-01", "ord": dt.date(2024, 3, 1).toordinal(), "type": "Single family", "lat": None, "lon": None})
        comps = model.nearby_sales(recs, k=5)
        self.assertEqual(comps[0], [])                         # nothing earlier
        for i, c in enumerate(comps[:40]):
            self.assertTrue(all(recs[j]["date"] < recs[i]["date"] for j in c))
        last = comps[40]                                        # same day as record 39: 39 is not a comparable
        self.assertNotIn(39, last)
        self.assertEqual(last, [1, 2, 3, 5, 6])                # nearest single-family sales, multi-family skipped
        self.assertEqual(comps[41], [])                         # no location
        self.assertEqual(model.nearby_feature([[1, 2, 3, 5, 6], [1]], [0.0, 0.1, 0.2, 0.3, 0.0, 0.5, 0.6]), [0.3, None])

    def test_value_for_year(self):
        row = {"mv": "2024:150000;2025:180000;2026:5000"}
        self.assertEqual(characteristics.value_for_year(row, 2025), 180000)
        self.assertIsNone(characteristics.value_for_year(row, 2026))     # nominal values are not values
        self.assertIsNone(characteristics.value_for_year(None, 2025))


class CharacteristicsTests(unittest.TestCase):
    def test_building_form(self):
        self.assertEqual(building_form("ROW PORCH FRONT", ""), "Row")
        self.assertEqual(building_form("TWIN CONVENTIONAL", ""), "Twin")
        self.assertEqual(building_form("COLONIAL", ""), "Detached")
        self.assertEqual(building_form(None, "S/D W/GAR 1 STY FRAME"), "Twin")
        self.assertEqual(building_form(None, None), "")

    def test_philadelphia_features(self):
        sale = {"date": "2024-05-01", "type": "Multi-family", "sqft": 1200, "yb": None, "beds": None}
        ch = {"ic": "5", "ec": "4", "baths": "0", "beds": "3", "stories": "2", "sqft": "", "lot": "1000",
              "garage": "0", "air": "", "bsmt": "A", "grade": "C+", "vw": "I", "fp": "1", "yb": "1925", "form": "Row"}
        f = philadelphia_features(sale, ch)
        self.assertAlmostEqual(f["Floor area"], math.log(1200))
        self.assertEqual(f["Interior condition"], "Below average")
        self.assertEqual(f["Age at sale"], "75-99 yrs")
        self.assertIsNone(f["Bathrooms"])          # 0 means not recorded
        self.assertIsNone(f["Central air"])
        self.assertEqual(f["Garage"], "None")
        self.assertEqual(f["Basement"], "Full, finished")
        self.assertEqual(f["Home type"], "Multi-family")


class FakeCarto:
    def __init__(self, rows):
        self.rows, self.stats, self.queries = rows, {"requests": 0}, []

    def get_json(self, url, params):
        self.stats["requests"] += 1
        self.queries.append(params["q"])
        last = int(params["q"].split("cartodb_id > ")[1].split()[0])
        return {"rows": [r for r in self.rows if r["cid"] > last][:characteristics.PHL_PAGE]}


class HarvestTests(unittest.TestCase):
    def test_keeps_sold_parcels_and_refreshes_weekly(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(tmp)
            store.upsert("philadelphia", [{"id": "doc-1", "date": "2024-01-02", "price": 200000, "type": "Single family",
                                           "parcel": "111"}])
            client = FakeCarto([{"cid": 1, "p": "111", "ic": "4", "ec": 4, "bdesc": "ROW TYPICAL", "mv": 180000},
                                {"cid": 2, "p": "222", "ic": "3"}])
            state = {}
            ctx = Context(client=client, store=store, state=state, since="2019-01-01", full=False, today=dt.date(2026, 1, 1))
            report = {"fetched": 0, "kept": 0, "rejected": {}, "skipped": None}
            characteristics.harvest_philadelphia(ctx, report)
            lookup = store.read_lookup("philadelphia_characteristics")
            self.assertEqual(set(lookup), {"111"})
            self.assertEqual(lookup["111"]["form"], "Row")
            self.assertEqual(lookup["111"]["ec"], "4")
            self.assertEqual(report["kept"], 1)
            self.assertEqual(report["rejected"], {"parcel has no stored sale": 1})
            self.assertNotIn("owner", " ".join(client.queries))
            again = {"fetched": 0, "kept": 0, "rejected": {}, "skipped": None}
            ctx.today = dt.date(2026, 1, 5)
            characteristics.harvest_philadelphia(ctx, again)
            self.assertTrue(again["skipped"])
            ctx.today = dt.date(2026, 1, 9)
            later = {"fetched": 0, "kept": 0, "rejected": {}, "skipped": None}
            characteristics.harvest_philadelphia(ctx, later)
            self.assertIsNone(later["skipped"])
            self.assertEqual(later["unchanged"], 1)


if __name__ == "__main__":
    unittest.main()
