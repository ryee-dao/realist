import contextlib
import json
import math
import random
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from engine import listing_cards as lc
from engine import model

NOW = datetime(2026, 11, 24, 12, tzinfo=timezone.utc)

PREDICTOR = {
    "intercept": 12.0, "level": {"quarters": ["2026 Q1", "2026 Q2"], "effect": 0.1}, "areaMean": 0.05, "pooled": 0.0,
    "areas": {"Fishtown|": 0.3},
    "log": {"Floor area": {"beta": 0.5, "centre": math.log(1200), "missing": None}},
    "cat": {"Basement": {"ref": "Full, other", "levels": {"Full, finished": math.log(1.08), "Not recorded": -0.1}},
            "Garage": {"ref": "None", "levels": {"1": math.log(1.06)}}},
    "error": {"model": {"mdape": 21.0}, "ppsf": {"mdape": 25.0}},
    "errorByBand": [{"label": "$200k-350k", "model": {"mdape": 18.0}, "ppsf": {"mdape": 20.0}}],
    "bands": [[0, 200000, "Under $200k"], [200000, 350000, "$200k-350k"], [350000, 10 ** 12, "$350k+"]],
    "saleRanges": {"bands": [{"label": "Under $100k", "min": 0, "max": 100000, "low": 0.5, "high": 1.6},
                             {"label": "$100k+", "min": 100000, "max": 10 ** 12, "low": 0.7, "high": 1.3, "confirmHeld": 80.0}],
                   "confirmByInterior": {"Rehabbed": {"n": 500, "held": 62.0}, "Average": {"n": 3000, "held": 79.0}}},
}

AREAS = {"through": "2026-07", "areas": [
    {"key": "Fishtown|", "name": "Fishtown", "lat": 39.97, "lon": -75.13, "zips": ["19125"], "sales12": 400,
     "median12": 300000, "ppsf12": 250, "topType": "Single family", "topTypeShare": 95, "priceGrowth1": 8.0,
     "violentRate": 4.0, "propertyRate": 30.0},
    {"key": "Kensington|", "name": "Kensington", "lat": 39.99, "lon": -75.12, "zips": ["19134"], "sales12": 300,
     "median12": 150000, "ppsf12": 140, "topType": "Single family", "topTypeShare": 97, "medianYoY": -1.0,
     "violentRate": 12.0, "propertyRate": 50.0},
]}


def write(root, path, obj):
    p = Path(root, path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj))


def row(url, address, date, price, **facts):
    return {"key": lc.normalize_address(address, "philadelphia") and address.upper(), "url": url, "address": address,
            "date": date, "price": price, "source": "Movoto", "sources": [{"provider": "movoto", "source": "Movoto", "url": url}],
            **facts}


class FakeStore:
    """The two store reads the cards need: the characteristics lookup and the stored sales."""

    def __init__(self, lookup, rows):
        self.lookup, self.rows = lookup, rows

    def read_lookup(self, name):
        return self.lookup if name == "philadelphia_characteristics" else {}

    def iter_rows(self, city):
        return iter(self.rows)

    def boundary_path(self, city):
        return "/nonexistent/boundaries.geojson"


class EstimateTests(unittest.TestCase):
    def test_parts_multiply_out_to_the_estimate(self):
        f = {"Floor area": math.log(1500), "Basement": "Full, finished", "Garage": None}
        est = lc.model_estimate(PREDICTOR, f, "Fishtown|", "Fishtown")
        expected = math.exp(12.0 + 0.1 + 0.3 + 0.5 * (math.log(1500) - math.log(1200)) + math.log(1.08))
        self.assertAlmostEqual(est["value"], expected, places=3)
        product = est["base"] * (1 + est["area"]["pct"] / 100)
        for p in est["parts"]:
            product *= 1 + p["pct"] / 100
        self.assertAlmostEqual(product / est["value"], 1, places=2)
        labels = [p["label"] for p in est["parts"]]
        self.assertIn("Finished basement", labels)
        self.assertIn("Bigger than typical", labels)
        self.assertFalse(any("Garage" in lab for lab in labels))   # an unrecorded level with no column adds nothing

    def test_unseen_area_takes_the_pooled_effect_and_no_area_gives_none(self):
        f = {"Floor area": math.log(1200), "Basement": None, "Garage": None}
        est = lc.model_estimate(PREDICTOR, f, "Nowhere|", "Nowhere")
        self.assertAlmostEqual(est["value"], math.exp(12.0 + 0.1 + 0.0 - 0.1), places=3)
        self.assertTrue(any(p.get("notRecorded") for p in est["parts"]))
        self.assertIsNone(lc.model_estimate(PREDICTOR, f, None, None))

    def test_no_estimate_without_floor_area_or_year_built(self):
        # the "not recorded" terms would multiply the estimate by ~7 (no floor area) or ~0.27 (no year built)
        pred = dict(PREDICTOR, log={"Floor area": {"beta": 0.5, "centre": math.log(1200), "missing": 1.96}},
                    cat=dict(PREDICTOR["cat"], **{"Age at sale": {"ref": "75-99 yrs", "levels": {"Not recorded": -1.31}}}))
        whole = {"Floor area": math.log(1200), "Age at sale": "75-99 yrs", "Basement": None, "Garage": None}
        self.assertIsNotNone(lc.model_estimate(pred, whole, "Fishtown|", "Fishtown"))
        self.assertIsNone(lc.model_estimate(pred, dict(whole, **{"Floor area": None}), "Fishtown|", "Fishtown"))
        self.assertIsNone(lc.model_estimate(pred, dict(whole, **{"Age at sale": None}), "Fishtown|", "Fishtown"))

    def test_asking_is_placed_against_the_tested_range_and_rough_estimates_say_why(self):
        e = lambda **kw: dict({"kind": "model", "value": 250000, "rating": "Average", "pooled": False,
                               "compare": {"differ": []}}, **kw)
        x = lc.place_against(e(), 260000, PREDICTOR)
        self.assertEqual((x["low"], x["high"], x["position"]), (175000, 325000, "in"))
        self.assertNotIn("rough", x)
        self.assertEqual(lc.place_against(e(), 150000, PREDICTOR)["position"], "under")
        self.assertEqual(lc.place_against(e(), 400000, PREDICTOR)["position"], "over")
        pred = dict(PREDICTOR, saleRanges=dict(PREDICTOR["saleRanges"], bands=[
            dict(PREDICTOR["saleRanges"]["bands"][0], confirmHeld=78.0), PREDICTOR["saleRanges"]["bands"][1]],
            confirmByInterior={"Rehabbed": {"n": 500, "held": 70.0}, "Vacant": {"n": 80, "held": 50.0}}))
        # rough, and the range held for such homes on the confirmation sales: range and position kept
        for kw, reason, price in ((dict(value=90000), lc.ROUGH["cheap"], 40000), (dict(rating="Rehabbed"), "rehabbed", 150000)):
            y = lc.place_against(e(**kw), price, pred)
            self.assertEqual((y["rough"], y["roughReason"]), (True, reason))
            self.assertEqual(y["position"], "under")
            self.assertIn("vsPct", y)
        # rough where the range was not measured or held too rarely: no range, no position
        for kw, reason in ((dict(pooled=True), lc.ROUGH["pooled"]), (dict(compare={"differ": ["beds"]}), lc.ROUGH["mismatch"]),
                           (dict(rating="Vacant"), "vacant"), (dict(value=90000, compare={"differ": ["sqft"]}), lc.ROUGH["mismatch"])):
            y = lc.place_against(e(**kw), 150000, pred)
            self.assertEqual((y["rough"], y["roughReason"]), (True, reason))
            for k in ("low", "high", "position", "vsPct"):
                self.assertNotIn(k, y)
        self.assertNotIn("low", lc.place_against(e(value=90000), 40000, PREDICTOR))   # the band's hold not measured
        self.assertNotIn("rough", lc.place_against(e(compare={"differ": ["baths"]}), 260000, PREDICTOR))   # shown only
        self.assertNotIn("rough", lc.place_against(e(rating="Rehabbed"), 260000, dict(PREDICTOR, saleRanges=dict(
            PREDICTOR["saleRanges"], confirmByInterior={"Rehabbed": {"n": 500, "held": 79.0}}))))

    def test_record_vs_listing(self):
        f = {"Floor area": math.log(1100), "Bedrooms": "3", "Home type": "Single family"}
        same = lc.record_vs_listing({"beds": 3, "sqft": 1200}, f, "Single family")
        self.assertEqual(same["differ"], [])
        off = lc.record_vs_listing({"beds": 4, "sqft": 1600}, f, "Multi-family")
        self.assertEqual(off["differ"], ["beds", "sqft", "type"])
        self.assertEqual(off["record"], {"beds": "3", "sqft": 1100, "type": "Single family"})
        self.assertEqual(lc.record_vs_listing({"beds": 6}, dict(f, Bedrooms="5+"), None)["differ"], [])
        baths = lambda n, rec: lc.record_vs_listing({"baths": n}, dict(f, Bathrooms=rec), None)["differ"]
        self.assertEqual((baths(1.5, "1"), baths(1.5, "2"), baths(4, "3+"), baths(2.5, "3+"), baths(2.5, "2")), ([], [], [], [], []))   # within half a bath
        self.assertEqual((baths(2, "1"), baths(2.5, "1"), baths(3, "1"), baths(1, "2"), baths(4.5, "2")), (["baths"],) * 5)

    def test_band_error_falls_back_to_overall(self):
        self.assertEqual(lc.band_error(PREDICTOR, "model", 250000), (18.0, "$200k-350k"))
        self.assertEqual(lc.band_error(PREDICTOR, "model", 900000), (21.0, None))

    def test_nice_rounding_never_reads_precise(self):
        self.assertEqual(lc.nice(204_321), 205_000)
        self.assertEqual(lc.nice(87_640), 88_000)
        self.assertEqual(lc.nice(1_234_567), 1_225_000)


class PredictorExportTests(unittest.TestCase):
    def test_predictor_reproduces_the_fit(self):
        rnd = random.Random(1)
        spec = [{"name": "Floor area", "kind": "log"},
                {"name": "Condition", "kind": "cat", "ref": "Average", "order": ["Rehabbed", "Average"]}]
        recs = []
        for i in range(1500):
            q = rnd.choice(["2025 Q1", "2025 Q2", "2025 Q3", "2025 Q4"])
            a, c, s = rnd.choice("ABC"), rnd.choice(["Rehabbed", "Average"]), rnd.uniform(800, 2500)
            y = 11 + 0.7 * math.log(s) + (0.2 if c == "Rehabbed" else 0) + {"A": 0, "B": 0.3, "C": -0.2}[a] + rnd.gauss(0, 0.05)
            recs.append({"id": f"r{i}", "y": y, "area": a, "period": q, "f": {"Floor area": math.log(s), "Condition": c}})
        fitted = model.fit(model.Design(spec, recs), recs, robust=False)
        pred = model.predictor_of(fitted, through="2025-09")
        self.assertEqual(pred["level"]["quarters"], ["2025 Q2", "2025 Q3"])     # Q4 ends after "through"
        f = {"Floor area": math.log(1500), "Condition": "Rehabbed"}
        est = lc.model_estimate(pred, f, "B", "B")
        direct = model.predict(fitted, [{"id": "x", "area": "B", "period": "2030 Q1", "f": f}], period_effect=pred["level"]["effect"])[0]
        self.assertAlmostEqual(math.log(est["value"]), direct, places=4)
        json.dumps(pred)   # JSON-ready


class BuildTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        write(self.root, "philadelphia/areas.json", AREAS)
        write(self.root, "philadelphia/overview.json", {"repeatIndex": {"growth1": 3.0}, "types": {}})
        write(self.root, "index.json", {"cities": [{"id": "philadelphia", "kpi": {"medianYoY": 2.0, "ppsf": 200},
                                                    "context": {"violentRate": 7.0, "propertyRate": 38.0}}]})
        rows = [
            row("https://x/1", "100 Main Street, Philadelphia, PA 19125", "2026-11-20", 250000, lat=39.971, lon=-75.131,
                sqft=1200, beds=3, baths=1, type="Row/Townhouse", zip="19125"),
            row("https://x/2", "5 Oak Street, Philadelphia, PA 19134", "2026-11-23", 120000, sqft=1000, type="Twin", zip="19134"),
            row("https://x/3", "7 Elm Street #2, Philadelphia, PA 19125", "2026-11-22", 400000, lat=39.97, lon=-75.13,
                sqft=900, type="Condo", zip="19125"),
            row("https://x/4", "9 Ash Street, Philadelphia, PA 19125", "2026-11-21", 900000, lat=39.97, lon=-75.13,
                sqft=200, type="Single Family", zip="19125"),
        ]
        write(self.root, "philadelphia/listings.json", {"asOf": "2026-11-24T00:00:00+00:00", "from": "2026-11-17",
                                                         "through": "2026-11-23", "publishers": {}, "rows": rows})
        write(self.root, "philadelphia/listing-tags.json", {"photoTagging": True, "retentionDays": 30, "listings": [
            {"url": "https://x/2", "urls": ["https://x/2"], "signals": {"as_is": "AS-IS", "renovated": "fully renovated"},
             "description": {"unusual": True},
             "photo": {"findingCount": 3, "credit": "Movoto", "creditUrl": "https://x/2",
                       "findings": [{"type": "water_stain_ceiling", "room": "bedroom", "rooms": 2, "evidence": "stain",
                                     "crops": ["analysis/crops/philadelphia/a.jpg", "analysis/crops/philadelphia/b.jpg"],
                                     "points": [{"x": 0.3, "y": 0.6}, None]},
                                    {"type": "peeling_paint", "room": "kitchen", "rooms": 1, "evidence": "paint", "crops": []}],
                       "coverage": {"rating": "partial", "missing": ["basement"]}, "editing": {}}},
            {"url": "https://x/old", "urls": ["https://x/old"], "inSnapshot": False, "address": "1 Old St, Philadelphia, PA 19125",
             "date": "2026-10-30", "price": 200000, "source": "Weichert", "signals": {}, "compare": {"area": "Fishtown"}},
        ]})

    def tearDown(self):
        self.tmp.cleanup()

    def cards(self, store=None):
        doc = lc.build(self.root, "philadelphia", store, NOW)
        return doc, {c["url"]: c for c in doc["cards"]}

    def test_newest_first_with_pins_only_where_coordinates_exist(self):
        doc, by = self.cards()
        self.assertEqual([c["url"] for c in doc["cards"]], ["https://x/2", "https://x/3", "https://x/4", "https://x/1", "https://x/old"])
        self.assertNotIn("lat", by["https://x/2"])
        self.assertEqual(doc["summary"]["withPin"], 3)
        self.assertEqual((doc["summary"]["withFindings"], doc["summary"]["withLessClearOnly"]), (1, 0))
        self.assertEqual(by["https://x/old"]["inSnapshot"], False)
        self.assertEqual(by["https://x/old"]["area"]["key"], "Fishtown|")

    def test_area_and_sold_comparison(self):
        _, by = self.cards()
        c = by["https://x/1"]
        self.assertEqual(c["area"]["key"], "Fishtown|")
        self.assertEqual(c["sold"]["ppsf12"], 250)
        self.assertAlmostEqual(c["sold"]["vsPpsfPct"], round(100 * (250000 / 1200 / 250 - 1), 1))
        self.assertNotIn("estimate", c)                 # no price model here: the area's figures are not an estimate
        self.assertEqual(c["noEstimate"], lc.NO_ESTIMATE["city"])
        self.assertEqual(by["https://x/2"]["area"]["key"], "Kensington|")   # ZIP code, no coordinates

    def test_implausible_floor_areas_get_no_sqft_comparison(self):
        _, by = self.cards()
        self.assertNotIn("vsPpsfPct", by["https://x/3"]["sold"])     # a condo
        self.assertNotIn("vsPpsfPct", by["https://x/4"]["sold"])     # 200 sq ft for $900k: not believable

    def test_cards_without_an_estimate_say_why(self):
        write(self.root, "philadelphia/model-predictor.json", PREDICTOR)
        store = FakeStore({"P1": {"sqft": "1500", "yb": ""}, "P4": {"sqft": "1500"}},
                          [{"id": "s1", "date": "2025-06-01", "price": "120000", "type": "Single family", "address": "100 Main St",
                            "zip": "19125", "sqft": "1500", "beds": "3", "parcel": "P1"},
                           {"id": "s4", "date": "2025-06-01", "price": "120000", "type": "Single family", "address": "9 Ash St",
                            "zip": "19125", "sqft": "1500", "beds": "3", "parcel": "P4"}])
        doc = json.loads(Path(self.root, "philadelphia/listings.json").read_text())
        doc["rows"].append(row("https://x/9", "11 Birch Street, Philadelphia, PA 19125", "2026-11-20", None, zip="19125",
                               lat=39.97, lon=-75.13))
        write(self.root, "philadelphia/listings.json", doc)
        d, by = self.cards(store)
        self.assertEqual(by["https://x/1"]["estimate"]["kind"], "model")
        self.assertEqual(by["https://x/2"]["noEstimate"], lc.NO_ESTIMATE["no_record"])
        self.assertEqual(by["https://x/3"]["noEstimate"], lc.NO_ESTIMATE["condo"])
        self.assertEqual(by["https://x/4"]["noEstimate"], lc.NO_ESTIMATE["atypical"])     # $900k, over twice the estimate
        self.assertEqual(by["https://x/9"]["noEstimate"], lc.NO_ESTIMATE["price"])
        for c in d["cards"]:                       # every card has an estimate or a reason
            self.assertTrue(("estimate" in c) != ("noEstimate" in c), c["url"])
        self.assertEqual(sum(d["summary"]["noEstimate"].values()), len(d["cards"]) - d["summary"]["modelled"])
        pred = dict(PREDICTOR, log={"Floor area": {"beta": 0.5, "centre": math.log(1200), "missing": 1.96}})
        write(self.root, "philadelphia/model-predictor.json", pred)
        _, by = self.cards(FakeStore({"P1": {"bsmt": "A"}}, [{"id": "s1", "date": "2025-06-01", "price": "120000",
                                       "type": "Single family", "address": "100 Main St", "zip": "19125", "parcel": "P1"}]))
        self.assertEqual(by["https://x/1"]["noEstimate"], lc.NO_ESTIMATE["no_size"])

    def test_items_are_split_into_pluses_and_minuses(self):
        _, by = self.cards()
        c = by["https://x/2"]
        plus, minus = [i["text"] for i in c["plus"]], [i["text"] for i in c["minus"]]
        self.assertIn("Renovated", plus)
        self.assertIn("Sold as-is", minus)
        self.assertIn("Stain on ceiling · 2 rooms", minus)
        self.assertIn("Not shown in photos: basement", minus)
        self.assertFalse(any(i["kind"] == "area" for i in c["plus"] + c["minus"]))   # incidents and price trend: Area tab only
        self.assertFalse(any("incidents" in t.lower() or t.startswith("Prices here") for t in plus + minus))
        self.assertFalse(any("$/sq ft" in t for t in plus + minus))      # dropped: no implied bargain
        self.assertEqual(c["signals"], ["as_is", "renovated"])
        self.assertEqual(c["photo"]["findings"], 3)
        self.assertEqual(c["photo"]["clearFindings"], 3)          # no finding here is low confidence
        self.assertEqual([x["src"] for x in c["photo"]["crops"]], ["analysis/crops/philadelphia/a.jpg", "analysis/crops/philadelphia/b.jpg"])
        self.assertEqual([x["point"] for x in c["photo"]["crops"]], [{"x": 0.3, "y": 0.6}, None])   # parallel to src
        fish = by["https://x/1"]
        self.assertFalse(any(i["kind"] == "area" for i in fish["plus"] + fish["minus"]))
        words = json.dumps([by[u]["plus"] + by[u]["minus"] for u in by]).lower()
        for banned in ("safe", "dangerous", "good area", "bad area"):
            self.assertNotIn(banned, words)

    def test_why_a_card_has_no_photo_findings_or_summary(self):
        tags = json.loads(Path(self.root, "philadelphia/listing-tags.json").read_text())
        tags["listings"] += [{"url": "https://x/1", "urls": ["https://x/1"], "signals": {}, "photoNone": "few"},
                             {"url": "https://x/3", "urls": ["https://x/3"], "signals": {}, "photoNone": "pending"}]
        write(self.root, "philadelphia/listing-tags.json", tags)
        doc, by = self.cards()
        self.assertEqual((by["https://x/1"]["photoNone"], by["https://x/3"]["photoNone"]), ("few", "pending"))
        self.assertNotIn("photoNone", by["https://x/2"])          # findings: no reason
        self.assertNotIn("photoNone", by["https://x/4"])          # no tags entry: the site's plain fallback
        self.assertEqual(doc["summary"]["photoNone"], {"few": 1, "pending": 1})
        self.assertNotIn("summaryNone", by["https://x/1"])        # no summary store read: no reason given
        tags["photoTagging"] = False                              # not a photo place: no reason either
        write(self.root, "philadelphia/listing-tags.json", tags)
        _, by = self.cards()
        self.assertNotIn("photoNone", by["https://x/1"])
        store = self.root / "store"
        write(store, "listing-analysis/summaries/philadelphia.json", {"version": 1, "results": {}})
        doc = lc.build(self.root, "philadelphia", None, NOW, summary_dir=store / "listing-analysis")
        self.assertEqual({c["url"]: c.get("summaryNone") for c in doc["cards"]}["https://x/1"], "none")

    def test_no_photo_items_outside_photo_cities(self):
        tags = json.loads(Path(self.root, "philadelphia/listing-tags.json").read_text())
        tags["photoTagging"] = False
        write(self.root, "philadelphia/listing-tags.json", tags)
        _, by = self.cards()
        self.assertNotIn("photo", by["https://x/2"])
        self.assertNotIn("Stain on ceiling · 2 rooms", [i["text"] for i in by["https://x/2"]["minus"]])

    def test_model_estimate_for_a_matched_parcel(self):
        write(self.root, "philadelphia/model-predictor.json", PREDICTOR)
        store = FakeStore({"P1": {"sqft": "1500", "bsmt": "A", "garage": "1"}},
                          [{"id": "s1", "date": "2025-06-01", "price": "120000", "type": "Single family",
                            "address": "100 Main St", "zip": "19125", "sqft": "1500", "year_built": "", "beds": "3",
                            "parcel": "P1"}])
        doc, by = self.cards(store)
        c = by["https://x/1"]
        e = c["estimate"]
        self.assertEqual(e["kind"], "model")
        self.assertLess(e["low"], e["value"])
        self.assertLess(e["value"], e["high"])
        self.assertIn("Finished basement", [p["label"] for p in e["parts"]])
        self.assertFalse([i for i in c["plus"] + c["minus"] if i["kind"] == "model"])   # factors live in the estimate
        self.assertEqual(c["lastSale"], {"date": "2025-06-01", "price": 120000, "recentResale": True})
        self.assertEqual(doc["summary"]["modelled"], 1)
        self.assertNotIn("estimate", by["https://x/2"])                       # no parcel match: no estimate, and why
        self.assertEqual(by["https://x/2"]["noEstimate"], lc.NO_ESTIMATE["no_record"])

    def test_photo_adjusted_figure_sits_beside_the_estimate(self):
        from unittest import mock
        from engine import photo_condition
        write(self.root, "philadelphia/model-predictor.json", PREDICTOR)
        store = FakeStore({"P1": {"sqft": "1500", "bsmt": "A", "garage": "1"}},
                          [{"id": "s1", "date": "2025-06-01", "price": "120000", "type": "Single family",
                            "address": "100 Main St", "zip": "19125", "sqft": "1500", "year_built": "", "beds": "3",
                            "parcel": "P1"}])
        _, plain = self.cards(store)
        tags = json.loads(Path(self.root, "philadelphia/listing-tags.json").read_text())
        tags["listings"].append({"url": "https://x/1", "urls": ["https://x/1"], "signals": {},
                                 "photo": {"condition": "needs_repair", "rawScore": 20, "score": 20, "findings": [],
                                           "coverage": {"rating": "good", "usefulPhotos": 14}, "editing": {}}})
        write(self.root, "philadelphia/listing-tags.json", tags)
        coef = {"intercept": 0.0, "slope": 0.0, "centre": 12.0, "perTenLog": 0.05, "range": [0, 90],
                "logEstimateRange": [10.0, 15.0], "minUsefulPhotos": 6}
        with mock.patch.object(photo_condition, "load", return_value=coef):
            _, off = self.cards(store)
            with mock.patch.object(lc, "SHOW_PHOTO_ESTIMATE", True):
                doc, by = self.cards(store)
        self.assertNotIn("photo", off["https://x/1"]["estimate"])   # held back unless switched on
        before, e = plain["https://x/1"]["estimate"], by["https://x/1"]["estimate"]
        for k in ("value", "low", "high", "position", "vsPct", "rough", "roughReason"):
            self.assertEqual(e.get(k), before.get(k))         # the current estimate and its tested range untouched
        self.assertNotIn("photo", before)
        self.assertEqual(e["photo"]["condition"], "damage visible in photos")
        self.assertEqual(e["photo"]["pct"], round((math.exp(0.05 * -4) - 1) * 100, 1))
        self.assertLess(e["photo"]["value"], e["value"])
        self.assertEqual(doc["summary"]["withPhotoEstimate"], 1)
        self.assertNotIn("estimate", by["https://x/2"])             # no estimate, no photo figure
        words = json.dumps(e["photo"]).lower()
        for banned in ("bargain", "overpriced", "deal", "under", "over"):
            self.assertNotIn(banned, words)
        tags["photoTagging"] = False                               # not a photo city: none
        write(self.root, "philadelphia/listing-tags.json", tags)
        with mock.patch.object(photo_condition, "load", return_value=coef):
            _, by = self.cards(store)
        self.assertNotIn("photo", by["https://x/1"]["estimate"])

    def test_first_and_last_seen_reach_the_card(self):
        doc = json.loads(Path(self.root, "philadelphia/listings.json").read_text())
        doc["rows"][0].update(firstSeen="2026-11-01T03:00:00+00:00", lastSeen="2026-11-05T03:00:00+00:00")
        write(self.root, "philadelphia/listings.json", doc)
        _, by = self.cards()
        self.assertEqual((by["https://x/1"]["firstSeen"], by["https://x/1"]["lastSeen"]), ("2026-11-01", "2026-11-05"))
        self.assertNotIn("lastSeen", by["https://x/2"])

    def test_detail_files_hold_findings_facts_and_nearby_sales(self):
        write(self.root, "philadelphia/sales.json", {"typeNames": ["Single family", "Condo"], "columns": {
            "date": ["2026-06-01", "2026-07-01", "2026-05-01"], "price": [240000, 260000, 500000],
            "address": ["102 Main St", "100 Main St", "9 Far Rd"], "type": [0, 0, 0], "area": [0, 0, 1],
            "sqft": [1100, 1200, 1500], "lat": [39.9712, 39.9711, 39.99], "lon": [-75.1311, -75.1311, -75.12]}})
        doc = lc.publish(self.root, "philadelphia", now=NOW, log=lambda *_: None)
        by = {c["url"]: c for c in doc["cards"]}
        folder = Path(self.root, "philadelphia/listing-detail")
        self.assertEqual(len(list(folder.glob("*.json"))), len(by))
        d1 = json.loads((folder / f"{by['https://x/1']['detail']}.json").read_text())
        self.assertEqual([c["address"] for c in d1["comps"]], ["102 Main St"])      # its own address is not a comparison
        d2 = json.loads((folder / f"{by['https://x/2']['detail']}.json").read_text())
        self.assertEqual(d2["photo"]["findings"][0]["crops"], ["analysis/crops/philadelphia/a.jpg", "analysis/crops/philadelphia/b.jpg"])
        self.assertEqual(d2["photo"]["findings"][0]["points"], [{"x": 0.3, "y": 0.6}, None])
        self.assertEqual(d2["photo"]["findings"][1]["points"], [])                    # no crops, no points
        self.assertEqual(d2["photo"]["missing"], ["basement"])
        # the tags stay on the card; the listing's words behind them are published nowhere
        self.assertEqual(by["https://x/2"]["signals"], ["as_is", "renovated"])
        self.assertTrue(all("why" not in x for x in by["https://x/2"]["minus"] + by["https://x/2"]["plus"]
                            if x["kind"] == "description"))
        for key in ("quotes", "description", "matches"):
            self.assertNotIn(key, d2)
            self.assertNotIn(key, by["https://x/2"])
        self.assertNotIn("AS-IS", Path(self.root, "philadelphia/listing-cards.json").read_text())
        self.assertEqual(d2["comps"][0]["address"], "9 Far Rd")                       # no pin: the area's latest sales
        self.assertNotIn("_details", json.loads(Path(self.root, "philadelphia/listing-cards.json").read_text()))
        (folder / "stale.json").write_text("{}")
        lc.publish(self.root, "philadelphia", now=NOW, log=lambda *_: None)
        self.assertFalse((folder / "stale.json").exists())

    def test_seeded_homes_get_plain_cards(self):
        doc = json.loads(Path(self.root, "philadelphia/listings.json").read_text())
        doc["rows"].append({"key": "8 PINE ST 19125", "url": "https://x/seed", "address": "8 Pine St, Philadelphia, PA 19125",
                            "date": "2026-11-18", "price": 270000, "source": "Movoto", "sqft": 1100, "beds": 3, "zip": "19125",
                            "lat": 39.971, "lon": -75.131, "seeded": True, "lastSeen": "2026-11-18T01:00:00+00:00",
                            "sources": [{"provider": "movoto", "source": "Movoto", "url": "https://x/seed"}]})
        write(self.root, "philadelphia/listings.json", doc)
        d, by = self.cards()
        c = by["https://x/seed"]
        self.assertEqual(c["noEstimate"], lc.NO_ESTIMATE["city"])
        self.assertNotIn("photo", c)
        self.assertNotIn("signals", c)
        self.assertEqual(c["lastSeen"], "2026-11-18")
        self.assertEqual(d["_details"][c["detail"]]["id"], c["id"])

    def test_publish_writes_the_file_and_skips_cities_without_listings(self):
        doc = lc.publish(self.root, "philadelphia", now=NOW, log=lambda *_: None)
        self.assertEqual(json.loads(Path(self.root, "philadelphia/listing-cards.json").read_text())["summary"], doc["summary"])
        self.assertIsNone(lc.publish(self.root, "nyc", now=NOW, log=lambda *_: None))
        lc.refresh(self.root, ["nyc"], store_dir=None, log=lambda *_: None)   # never raises


def opa_row(p, loc, unit=None, zip_code="19134", cat="SINGLE FAMILY", bdesc="ROW PORCH FRONT", lat=39.99, lng=-75.12, **f):
    """One opa_properties_public row as PHL_BY_LOCATION_SQL selects it."""
    return {"p": p, "loc": loc, "unit": unit, "zip": zip_code, "cat": cat, "bdesc": bdesc, "bdesc_old": "ROW 2 STY MASONRY",
            "lat": lat, "lng": lng,
            "ic": "4", "ec": "4", "baths": 1, "beds": 3, "stories": 2, "sqft": 1100, "lot": 900, "garage": 0, "air": "N",
            "bsmt": "D", "grade": "C", "vw": "I", "fp": 0, "yb": 1925, "mv": 150000, **f}


class FakeCarto:
    """Answers PHL_BY_LOCATION_SQL from {location: [rows]}; records every query. `fail` raises like an unreachable API."""

    def __init__(self, parcels=None, fail=False):
        self.parcels, self.fail, self.queries = parcels or {}, fail, []

    def get_json(self, url, params, headers=None):
        from engine.http import FetchError
        self.queries.append(params["q"])
        if self.fail:
            raise FetchError("phl.carto.com failed after 2 attempts: URLError")
        import re
        q = params["q"]
        exact = re.search(r"location in \((.*)\)$", q)
        if exact:
            return {"rows": [r for loc in re.findall(r"'([^']*)'", exact.group(1)) for r in self.parcels.get(loc, [])]}
        like = lambda pat, text: re.fullmatch(".*".join(map(re.escape, pat.split("%"))), text) is not None
        rows = [r for rs in self.parcels.values() for r in rs]
        conds = re.findall(r"\(zip_code = '(\d{5})' and \(?location like '([^']*)'(?: or location like '([^']*)')?\)?\)", q)
        hit = [r for r in rows if any(r["zip"] == z and (like(a, r["loc"]) or (b and like(b, r["loc"]))) for z, a, b in conds)]
        if q.startswith("select distinct"):           # PHL_STREETS_SQL
            span = lambda loc: loc.partition(" ")[0] if re.fullmatch(r"\d+-\d+", loc.partition(" ")[0]) else None
            return {"rows": [{"zip": z, "street": s, "span": n} for z, s, n in
                             sorted({(r["zip"], r["loc"].partition(" ")[2], span(r["loc"])) for r in hit}, key=str)]}
        return {"rows": hit}

    def exact(self):
        return [q for q in self.queries if "location in (" in q]


class RootedStore(FakeStore):
    def __init__(self, root, lookup=None, rows=None):
        super().__init__(lookup or {}, rows or [])
        self.root = str(root)


class AddressLookupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = RootedStore(self.tmp.name)
        self.today = "2026-11-24"

    def tearDown(self):
        self.tmp.cleanup()

    def records(self, client, addresses, today=None, log=None):
        return lc.AddressRecords(self.store, "philadelphia", client, today or self.today,
                                 log or (lambda *_: None)).prepare(addresses)

    def test_locations_are_built_strictly_and_hostile_text_is_never_sent(self):
        from engine.characteristics import phl_location, phl_records_by_location
        key = lambda a: lc.normalize_address(a, "philadelphia")
        self.assertEqual(phl_location(key("946 N 2nd St #3 Philadelphia, PA 19123")), "946 N 2ND ST")
        self.assertEqual(phl_location(key("1214 South 21st Street, Philadelphia, PA 19146")), "1214 S 21ST ST")
        self.assertEqual(phl_location(key("40 W 11th St")), "40 W 11TH ST")
        self.assertEqual(phl_location(key("5 E 103rd St")), "5 E 103RD ST")
        for hostile in ["1 Main St'); DROP TABLE opa_properties_public;-- , Philadelphia, PA 19125",
                        "7 '||pg_sleep(9)||' St", "12 O'Neil St", "3 Elm St\u0000 or 1=1", "9 Ash St; select owner_1"]:
            self.assertIsNone(phl_location(key(hostile)), hostile)
        client = FakeCarto()
        with self.assertRaises(ValueError):
            phl_records_by_location(client, ["1 MAIN ST') OR ('1'='1"])
        self.assertEqual(client.queries, [])
        recs = self.records(client, ["1 Main St'); DROP TABLE opa_properties_public;--", "100 Main Street, Philadelphia, PA 19125"])
        self.assertEqual(len(client.exact()), 1)
        q = client.queries[0]
        self.assertIn("location in ('100 MAIN ST')", q)
        self.assertNotIn("DROP", q)
        for banned in ("owner", "mailing"):
            self.assertNotIn(banned, q.lower())
        self.assertIn("ST_Y(the_geom) lat, ST_X(the_geom) lng", q)      # the parcel's position, for a pin
        self.assertNotIn("category_code_description in", q)            # every category: a pin needs no record
        self.assertEqual(recs.match("1 Main St'); DROP TABLE opa_properties_public;--"), (None, None))

    def test_addresses_are_batched_into_few_queries(self):
        client = FakeCarto({"5 OAK ST": [opa_row("P5", "5 OAK ST")]})
        addresses = [f"{n} Oak Street, Philadelphia, PA 19134" for n in range(1, 251)] + ["5 Oak St, Philadelphia, PA 19134"]
        recs = self.records(client, addresses)
        self.assertEqual(len(client.exact()), 3)                     # 250 distinct addresses, 100 per query
        sale, record = recs.match("5 Oak St, Philadelphia, PA 19134")
        self.assertIsNone(sale)
        self.assertEqual((record["sqft"], record["form"], record["type"]), ("1100", "Row", "Single family"))

    def test_ambiguous_addresses_and_condos_do_not_match(self):
        client = FakeCarto({
            "7 ELM ST": [opa_row("A1", "7 ELM ST", zip_code="19125"), opa_row("A2", "7 ELM ST", zip_code="19134")],
            "9 ASH ST": [opa_row("C1", "9 ASH ST", unit="2", bdesc="RES CONDO 3 STY MASON"),
                         opa_row("C2", "9 ASH ST", unit="3", bdesc="RES CONDO 3 STY MASON")],
            "11 FIR ST": [opa_row("F1", "11 FIR ST", unit="1"), opa_row("F2", "11 FIR ST", unit="2")],
        })
        recs = self.records(client, ["7 Elm St", "9 Ash St #2", "11 Fir St"])
        self.assertEqual(recs.match("7 Elm St"), (None, None))                         # two parcels, no ZIP to choose
        self.assertEqual(recs.match("7 Elm St, Philadelphia, PA 19134")[1]["type"], "Single family")   # the ZIP decides
        self.assertEqual(recs.match("9 Ash St #2"), (None, None))                      # a condo: the model has none
        self.assertEqual(recs.match("11 Fir St"), (None, None))                        # units only: which one?
        self.assertIsNotNone(recs.match("11 Fir St #2")[1])
        self.assertEqual(recs.why_not("7 Elm St"), "several")
        self.assertEqual(recs.why_not("9 Ash St #2"), "record_condo")
        self.assertEqual(recs.why_not("9 Ash St"), "record_condo")                    # the building's units
        self.assertEqual(recs.why_not("11 Fir St"), "several")                         # homes, but which unit?
        self.assertEqual(recs.why_not("11 Fir St #3"), "no_unit")                      # a unit the building has not
        self.assertEqual(recs.why_not("40 Nowhere St"), "no_record")                   # never looked up
        lot = self.records(FakeCarto({"1 LOT ST": [opa_row("V1", "1 LOT ST", cat="VACANT LAND")]}), ["1 Lot St"])
        self.assertEqual(lot.why_not("1 Lot St"), "not_home")

    def test_answers_are_cached_including_no_parcel_and_refreshed_after_30_days(self):
        client = FakeCarto({"5 OAK ST": [opa_row("P5", "5 OAK ST")]})
        self.records(client, ["5 Oak St", "77 Nowhere Ave"])
        self.assertEqual(len(client.queries), 1)
        cached = json.loads(Path(self.tmp.name, "_lookups", "philadelphia_address_records.json").read_text())["addresses"]
        self.assertEqual(cached["77 NOWHERE AVE"], {"v": lc.ADDRESS_CACHE_VERSION, "fetched": self.today, "parcels": []})
        again = FakeCarto(fail=True)                     # a second run asks nothing it already knows
        recs = self.records(again, ["5 Oak St", "77 Nowhere Ave"], log=self.fail)
        self.assertEqual(again.queries, [])
        self.assertIsNotNone(recs.match("5 Oak St")[1])
        later = FakeCarto({})
        self.records(later, ["5 Oak St", "77 Nowhere Ave"], today="2026-12-25")
        self.assertEqual(len(later.queries), 1)
        self.assertIn("'5 OAK ST'", later.queries[0])

    def test_entries_cached_before_positions_are_asked_again_once(self):
        path = Path(self.tmp.name, "_lookups", "philadelphia_address_records.json")
        write(self.tmp.name, "_lookups/philadelphia_address_records.json", {"addresses": {
            "5 OAK ST": {"fetched": self.today, "parcels": [{"p": "P5", "location": "5 OAK ST", "unit": "", "zip": "19134",
                                                             "type": "Single family", "rec": {"sqft": "1100"}}]},
            "77 NOWHERE AVE": {"fetched": self.today, "parcels": []}}})
        client = FakeCarto({"5 OAK ST": [opa_row("P5", "5 OAK ST")]})
        recs = self.records(client, ["5 Oak St", "77 Nowhere Ave"])
        self.assertEqual(len(client.queries), 1)
        self.assertIn("'5 OAK ST'", client.queries[0])
        self.assertIn("'77 NOWHERE AVE'", client.queries[0])
        self.assertEqual(recs.position("5 Oak St"), (39.99, -75.12))
        self.assertEqual(json.loads(path.read_text())["addresses"]["5 OAK ST"]["v"], lc.ADDRESS_CACHE_VERSION)
        again = FakeCarto(fail=True)
        self.records(again, ["5 Oak St", "77 Nowhere Ave"], log=self.fail)   # now current: nothing asked
        self.assertEqual(again.queries, [])

    def test_positions_come_from_any_category_and_are_guarded(self):
        bounds = (39.86, 40.14, -75.29, -74.95)
        client = FakeCarto({
            "1 LOT ST": [opa_row("V1", "1 LOT ST", cat="VACANT LAND", lat=39.98, lng=-75.15)],
            "9 ASH ST": [opa_row("C1", "9 ASH ST", unit="2", bdesc="RES CONDO", lat=39.97, lng=-75.13),
                         opa_row("C2", "9 ASH ST", unit="3", bdesc="RES CONDO", lat=39.9702, lng=-75.1302)],
            "4 FAR ST": [opa_row("F1", "4 FAR ST", zip_code="19134", lat=39.99, lng=-75.12),
                         opa_row("F2", "4 FAR ST", zip_code="19111", lat=40.08, lng=-75.05)],
            "6 OUT ST": [opa_row("O1", "6 OUT ST", lat=40.5, lng=-75.12)],
            "8 NONE ST": [opa_row("N1", "8 NONE ST", lat=None, lng=None)],
        })
        recs = self.records(client, ["1 Lot St", "9 Ash St #2", "4 Far St", "6 Out St", "8 None St"])
        self.assertEqual(recs.position("1 Lot St", bounds=bounds), (39.98, -75.15))       # vacant land: a pin, no record
        self.assertEqual(recs.match("1 Lot St"), (None, None))
        self.assertEqual(recs.position("9 Ash St #2", bounds=bounds), (39.97, -75.13))    # a condo: its own unit
        self.assertEqual(recs.match("9 Ash St #2"), (None, None))                          # ... but still no estimate
        lat, lon = recs.position("9 Ash St", bounds=bounds)                                # no unit: the building
        self.assertAlmostEqual(lat, 39.9701)
        self.assertIsNone(recs.position("4 Far St", bounds=bounds))                        # two places: which one?
        self.assertEqual(recs.position("4 Far St, Philadelphia, PA 19134", bounds=bounds), (39.99, -75.12))   # ZIP decides
        self.assertIsNone(recs.position("4 Far St", "19125", bounds))                      # a parcel in another ZIP
        self.assertIsNone(recs.position("6 Out St", bounds=bounds))                        # outside the city
        self.assertIsNone(recs.position("8 None St", bounds=bounds))                       # no position recorded

    def test_record_only_features_match_the_sale_path(self):
        from engine.characteristics import CITIES
        cfg = CITIES["philadelphia"]
        rec = lc.AddressRecords(self.store, "philadelphia", FakeCarto({"5 OAK ST": [opa_row("P5", "5 OAK ST")]}),
                                self.today, lambda *_: None).prepare(["5 Oak St"]).match("5 Oak St")[1]
        sale = {"type": "Single family", "sqft": "1100", "year_built": "1925", "beds": "3", "date": "2020-01-01"}
        self.assertEqual(lc.model_features(cfg, None, rec, self.today), lc.model_features(cfg, sale, rec, self.today))
        self.assertEqual(lc.model_features(cfg, None, rec, self.today)["Age at sale"], "100-124 yrs")    # today's age
        self.assertIsNone(lc.model_features(cfg, None, {k: v for k, v in rec.items() if k != "type"}, self.today))


class NearLookupTests(unittest.TestCase):
    """The second try: an address the exact query misses, found by house number and street name in the listing's ZIP."""
    setUp, tearDown, records = AddressLookupTests.setUp, AddressLookupTests.tearDown, AddressLookupTests.records

    def test_a_direction_the_city_does_not_use_or_leaves_out(self):
        client = FakeCarto({
            "4815 HOWELL ST": [opa_row("H1", "4815 HOWELL ST", zip_code="19135")],
            "5219 E ROOSEVELT BLVD": [opa_row("R1", "5219 E ROOSEVELT BLVD", zip_code="19124")],
            "1421 S 21ST ST": [opa_row("S1", "1421 S 21ST ST", zip_code="19146")],
            "1421 N 21ST ST": [opa_row("N1", "1421 N 21ST ST", zip_code="19121")],
        })
        recs = self.records(client, ["4815 E  Howell St, Philadelphia, PA 19135", "5219 Roosevelt Blvd, Philadelphia, PA 19124",
                                     ("1421 21st Street, Philadelphia, PA 19146", "19146"), "1421 21st Street"])
        self.assertEqual(recs.match("4815 E  Howell St, Philadelphia, PA 19135")[1]["type"], "Single family")
        self.assertIsNotNone(recs.match("5219 Roosevelt Blvd, Philadelphia, PA 19124")[1])
        self.assertIsNotNone(recs.match("1421 21st Street, Philadelphia, PA 19146")[1])   # the ZIP picks S 21st
        self.assertEqual(recs.match("1421 21st Street"), (None, None))                    # no ZIP: N or S? no match
        self.assertEqual(recs.position("4815 E Howell St, Philadelphia, PA 19135"), (39.99, -75.12))   # a pin too
        self.assertIsNone(recs.position("4815 E Howell St, Philadelphia, PA 19111"))
        near = [q for q in client.queries if "location in (" not in q]
        self.assertTrue(near and all("zip_code = '" in q for q in near))
        self.assertNotIn("1421 21ST", " ".join(near))                                      # no ZIP: never asked

    def test_another_suffix_or_one_letter_off(self):
        client = FakeCarto({
            "5502 BELMAR ST": [opa_row("B1", "5502 BELMAR ST", zip_code="19143")],
            "3006 VICE ADMIRALS WAY": [opa_row("V1", "3006 VICE ADMIRALS WAY", zip_code="19125")],
            "2536 BONNAFFON ST": [opa_row("O1", "2536 BONNAFFON ST", zip_code="19142")],
        })
        recs = self.records(client, ["5502 Belmar Ter, Philadelphia, PA 19143", "3006 Vice Admiral Way, Philadelphia, PA 19125",
                                     "2536 Bonaffon St, Philadelphia, PA 19142"])
        for a in ("5502 Belmar Ter, Philadelphia, PA 19143", "3006 Vice Admiral Way, Philadelphia, PA 19125",
                  "2536 Bonaffon St, Philadelphia, PA 19142"):
            self.assertIsNotNone(recs.match(a)[1], a)
        from engine.characteristics import one_letter_off
        self.assertFalse(one_letter_off("21ST", "31ST"))          # digits: another street
        self.assertFalse(one_letter_off("ELM", "ELMS"))           # too short to tell
        self.assertFalse(one_letter_off("MASTER", "FASTER"))      # the first letter must agree
        self.assertFalse(one_letter_off("BONAFFON", "BONNAFFONS"))
        self.assertFalse(one_letter_off("CLIFTON", "CLINTON"))     # a changed letter: real street pairs
        self.assertFalse(one_letter_off("HARMER", "HARPER"))
        self.assertFalse(one_letter_off("CENTENNIAL SQ E", "CENTENNIAL SQ"))   # a trailing direction is not spelling
        self.assertFalse(one_letter_off("CENTENNIAL SQ E", "CENTENNIAL SQ N"))
        self.assertTrue(one_letter_off("VICE ADMIRAL", "VICE ADMIRALS"))

    def test_never_crosses_to_another_street(self):
        client = FakeCarto({
            # both a Windsor St and a Windsor Ave answer at 5909 in the ZIP: which one?
            "5909 WINDSOR ST": [opa_row("W1", "5909 WINDSOR ST", zip_code="19143")],
            "5909 WINDSOR PL": [opa_row("W2", "5909 WINDSOR PL", zip_code="19143")],
            # the listing's own street (Oak Ave) exists in the ZIP: 12 Oak St is a different home
            "12 OAK ST": [opa_row("K1", "12 OAK ST", zip_code="19134")],
            "14 OAK AVE": [opa_row("K2", "14 OAK AVE", zip_code="19134")],
            # one letter off, but the listing's spelling is a street of its own in the ZIP
            "20 MAPLES ST": [opa_row("M1", "20 MAPLES ST", zip_code="19134")],
            "22 MAPLE ST": [opa_row("M2", "22 MAPLE ST", zip_code="19134")],
            # the right street and number, in another ZIP
            "30 BIRCH ST": [opa_row("Z1", "30 BIRCH ST", zip_code="19125")],
        })
        recs = self.records(client, ["5909 Windsor Ave, Philadelphia, PA 19143", "12 Oak Ave, Philadelphia, PA 19134",
                                     "20 Maple St, Philadelphia, PA 19134", "30 W Birch St, Philadelphia, PA 19134"])
        for a in ("5909 Windsor Ave, Philadelphia, PA 19143", "12 Oak Ave, Philadelphia, PA 19134",
                  "20 Maple St, Philadelphia, PA 19134", "30 W Birch St, Philadelphia, PA 19134"):
            self.assertEqual(recs.match(a), (None, None), a)
            self.assertEqual(recs.why_not(a), "no_record", a)
            self.assertIsNone(recs.position(a), a)

    def test_ranges(self):
        client = FakeCarto({
            "5116-18 WAKEFIELD ST": [opa_row("G1", "5116-18 WAKEFIELD ST", zip_code="19144", cat="MULTI FAMILY")],
            "1001-13 CHESTNUT ST": [opa_row("C1", "1001-13 CHESTNUT ST", unit="601E", zip_code="19107", bdesc="RES CONDO 5+ STY"),
                                    opa_row("C2", "1001-13 CHESTNUT ST", unit="602E", zip_code="19107", bdesc="RES CONDO 5+ STY")],
            "2342-44 E CUMBERLAND ST": [opa_row("U1", "2342-44 E CUMBERLAND ST", zip_code="19125", cat="MULTI FAMILY")],
            "3029-33 JANNEY ST": [opa_row("J1", "3029-33 JANNEY ST", zip_code="19134")],
        })
        recs = self.records(client, ["5116-18 Wakefield St, Philadelphia, PA 19144", "1001 13 Chestnut St #601E Philadelphia, PA 19107",
                                     "2342 E Cumberland St Philadelphia, PA 19125", "3029-31 Janney St, Philadelphia, PA 19134"])
        self.assertEqual(recs.match("5116-18 Wakefield St, Philadelphia, PA 19144")[1]["type"], "Multi-family")
        self.assertEqual(recs.why_not("1001 13 Chestnut St #601E Philadelphia, PA 19107"), "record_condo")
        self.assertEqual(recs.match("1001 13 Chestnut St #601E Philadelphia, PA 19107"), (None, None))
        # 2342 lies under 2342-44, which may hold more than the listed home: never priced, whatever the kinds
        cumberland = "2342 E Cumberland St Philadelphia, PA 19125"
        self.assertEqual(recs.match(cumberland), (None, None))
        self.assertEqual(recs.why_not(cumberland), "span")
        self.assertIsNotNone(recs.position(cumberland))                   # ... but it still gives a pin
        self.assertEqual(recs.match("3029-31 Janney St, Philadelphia, PA 19134"), (None, None))   # another range

    def test_the_street_named_south_and_garbage(self):
        client = FakeCarto({"2002 SOUTH ST": [opa_row("S2", "2002 SOUTH ST", zip_code="19146", cat="MIXED USE")],
                            "1601-03 S 2ND ST": [opa_row("D1", "1601-03 S 2ND ST", zip_code="19148")]})
        recs = self.records(client, ["2002 South St Philadelphia, PA 19146", "1601 S 03 S 2nd St Philadelphia, PA 19148"])
        self.assertIn("'2002 SOUTH ST'", client.queries[0])                 # found by the exact query
        self.assertEqual(recs.why_not("2002 South St Philadelphia, PA 19146"), "not_home")
        self.assertEqual(recs.match("1601 S 03 S 2nd St Philadelphia, PA 19148"), (None, None))
        self.assertEqual(recs.why_not(", Philadelphia, PA 19134"), "no_address")
        self.assertEqual(recs.why_not("[Address not provided], Philadelphia, PA 19134"), "no_address")

    def test_hostile_text_never_reaches_the_second_query(self):
        from engine.characteristics import phl_records_near, phl_streets_near
        client = FakeCarto()
        for bad in [("1", "OAK%", "19134"), ("1", "OAK", "1913'"), ("1 OR 1", "OAK", "19134"), ("1", "O_K", "19134"),
                    ("1", "OAK') or ('1'='1", "19134")]:
            with self.assertRaises(ValueError):
                phl_records_near(client, [bad])
            if bad[0] == "1":
                with self.assertRaises(ValueError):
                    phl_streets_near(client, [bad[1:]])
        self.assertEqual(client.queries, [])
        client = FakeCarto({"4815 HOWELL ST": [opa_row("H1", "4815 HOWELL ST", zip_code="19135")]})
        recs = self.records(client, [("9 E Howell St", "1913'"), "4815 E Howell St, Philadelphia, PA 19135"])
        self.assertIsNotNone(recs.match("4815 E Howell St, Philadelphia, PA 19135")[1])   # one bad ZIP stops nothing
        self.assertNotIn("1913'", " ".join(client.queries))

    def test_the_answer_is_cached_by_zip_and_a_failure_is_asked_again(self):
        client = FakeCarto({"4815 HOWELL ST": [opa_row("H1", "4815 HOWELL ST", zip_code="19135")]})
        self.records(client, ["4815 E Howell St, Philadelphia, PA 19135"])
        cached = json.loads(Path(self.tmp.name, "_lookups", "philadelphia_address_records.json").read_text())["addresses"]
        self.assertEqual([p["p"] for p in cached["4815 E HOWELL ST"]["near"]["19135"]["parcels"]], ["H1"])
        again = FakeCarto(fail=True)
        recs = self.records(again, ["4815 E Howell St, Philadelphia, PA 19135"], log=self.fail)
        self.assertEqual(again.queries, [])
        self.assertIsNotNone(recs.match("4815 E Howell St, Philadelphia, PA 19135")[1])

        class NearFails(FakeCarto):
            def get_json(self, url, params, headers=None):
                if "location in (" not in params["q"]:
                    from engine.http import FetchError
                    raise FetchError("phl.carto.com failed")
                return super().get_json(url, params, headers)
        logs = []
        recs = self.records(NearFails({}), ["9 E Howell St, Philadelphia, PA 19135"], log=logs.append)
        self.assertEqual(len(logs), 1)
        self.assertEqual(recs.match("9 E Howell St, Philadelphia, PA 19135"), (None, None))
        cached = json.loads(Path(self.tmp.name, "_lookups", "philadelphia_address_records.json").read_text())["addresses"]
        self.assertNotIn("near", cached["9 E HOWELL ST"])               # not answered: asked again next time


class NearAuditTests(unittest.TestCase):
    """The audit's findings: every way the second try could take a wrong parcel, and the guard against each."""
    setUp, tearDown, records = AddressLookupTests.setUp, AddressLookupTests.tearDown, AddressLookupTests.records

    def cached(self):
        path = Path(self.tmp.name, "_lookups", "philadelphia_address_records.json")
        return json.loads(path.read_text())["addresses"] if path.exists() else {}

    def loudon(self):
        # 19120 has 111 E and 111 W Loudon St; the E parcel is absent from the answers
        return {"111 W LOUDON ST": [opa_row("W1", "111 W LOUDON ST", zip_code="19120")],
                "113 E LOUDON ST": [opa_row("E3", "113 E LOUDON ST", zip_code="19120")]}

    def test_1_a_street_list_that_cannot_be_read_takes_nothing_and_caches_nothing(self):
        address = "111 E Loudon St, Philadelphia, PA 19120"
        recs = self.records(FakeCarto(self.loudon()), [address])                     # a good answer: E and W, refused
        self.assertEqual(recs.match(address), (None, None))
        for bad in ({"rows": []}, {"rows": [{"zipcode": "x"}]}, {"rows": [{"zip": 19120, "street": "W LOUDON ST"}]},
                    {"rows": None}, ["x"]):
            class Bad(FakeCarto):
                def get_json(self, url, params, headers=None, bad=bad):
                    if params["q"].startswith("select distinct"):
                        self.queries.append(params["q"])
                        return bad
                    return super().get_json(url, params, headers)
            self.tmp.cleanup(); self.tmp = tempfile.TemporaryDirectory(); self.store = RootedStore(self.tmp.name)
            logs = []
            recs = self.records(Bad(self.loudon()), [address], log=logs.append)
            self.assertEqual(recs.match(address), (None, None), bad)
            self.assertEqual(len(logs), 1, bad)
            self.assertNotIn("near", self.cached().get("111 E LOUDON ST", {}), bad)  # asked again next time

    def test_1_parcel_rows_that_cannot_be_read_raise(self):
        from engine.characteristics import _phl_parcels
        from engine.http import FetchError
        for rows in ([1], [None], [{"p": None, "loc": "1 A ST"}], [{"p": "1", "loc": 5}], [{"p": "1", "loc": " "}]):
            with self.assertRaises(FetchError):
                _phl_parcels(rows)

        class Garbage(FakeCarto):
            def get_json(self, url, params, headers=None):
                if "location in (" not in params["q"]:
                    self.queries.append(params["q"])
                    return {"rows": [1, None, {"p": None}]}
                return super().get_json(url, params, headers)
        logs = []
        self.records(Garbage({}), ["4815 E Howell St, Philadelphia, PA 19135"], log=logs.append)
        self.assertEqual(len(logs), 1)
        self.assertNotIn("near", self.cached()["4815 E HOWELL ST"])             # not cached as "no match"

    def test_2_a_range_on_the_other_side_holding_the_number_is_a_rival(self):
        client = FakeCarto({"209 E TABOR RD": [opa_row("T1", "209 E TABOR RD", zip_code="19120")],
                            "207-09 W TABOR RD": [opa_row("T2", "207-09 W TABOR RD", zip_code="19120")],
                            "316 E CLARKSON AVE": [opa_row("C1", "316 E CLARKSON AVE", zip_code="19120")],
                            "312-18 W CLARKSON AVE": [opa_row("C2", "312-18 W CLARKSON AVE", zip_code="19120")],
                            "315-17 W CLARKSON AVE": [opa_row("C3", "315-17 W CLARKSON AVE", zip_code="19120")]})
        recs = self.records(client, ["209 Tabor Rd, Philadelphia, PA 19120", "316 Clarkson Ave, Philadelphia, PA 19120"])
        self.assertEqual(recs.match("209 Tabor Rd, Philadelphia, PA 19120"), (None, None))
        self.assertEqual(recs.match("316 Clarkson Ave, Philadelphia, PA 19120"), (None, None))
        from engine.characteristics import _covers
        self.assertTrue(_covers("207-09", 209))
        self.assertTrue(_covers("312-18", 316))
        self.assertFalse(_covers("315-17", 316))       # the other side of the street
        self.assertFalse(_covers("207-09", 207))       # its own first number: a range starting with it

    def test_4_a_differently_printed_street_is_refused_when_the_zip_has_two_of_that_name(self):
        # 50 Mill St: the city has only 50 W MILL ST, but 19120 also has an E Mill St: which one is it?
        client = FakeCarto({"50 W MILL ST": [opa_row("M1", "50 W MILL ST", zip_code="19120")],
                            "12 E MILL ST": [opa_row("M2", "12 E MILL ST", zip_code="19120")],
                            "60 DALE AVE": [opa_row("D1", "60 DALE AVE", zip_code="19120")],
                            "14 DALE ST": [opa_row("D2", "14 DALE ST", zip_code="19120")]})
        recs = self.records(client, ["50 Mill St, Philadelphia, PA 19120", "60 Dale Ter, Philadelphia, PA 19120"])
        self.assertEqual(recs.match("50 Mill St, Philadelphia, PA 19120"), (None, None))
        self.assertEqual(recs.match("60 Dale Ter, Philadelphia, PA 19120"), (None, None))   # Dale Ave or Dale St?

    def test_5_a_match_far_from_the_publishers_coordinates_is_refused(self):
        client = FakeCarto({"4815 HOWELL ST": [opa_row("H1", "4815 HOWELL ST", zip_code="19135", lat=40.0157, lng=-75.0592)],
                            "4817 HOWELL ST": [opa_row("H2", "4817 HOWELL ST", zip_code="19135", lat=None, lng=None)]})
        a, b = "4815 E Howell St, Philadelphia, PA 19135", "4817 E Howell St, Philadelphia, PA 19135"
        recs = self.records(client, [a, b])
        self.assertIsNotNone(recs.match(a, point=(40.0158, -75.0593))[1])          # ~15 m
        self.assertIsNotNone(recs.match(a)[1])                                     # no coordinates: no check
        self.assertEqual(recs.match(a, point=(40.0175, -75.0592)), (None, None))   # ~200 m
        self.assertEqual(recs.why_not(a, point=(40.0175, -75.0592)), "no_record")
        self.assertEqual(recs.match(b, point=(40.0158, -75.0593)), (None, None))   # the parcel has no position
        self.assertIsNotNone(recs.match(b)[1])

    def test_5_an_exact_parcel_in_another_zip(self):
        client = FakeCarto({
            # Gates St runs through 19127 and 19128; 252 is 19128 to the city, 19127 to the publisher
            "252 GATES ST": [opa_row("G1", "252 GATES ST", zip_code="19128", lat=40.0301, lng=-75.2201)],
            "200 GATES ST": [opa_row("G2", "200 GATES ST", zip_code="19127")],
            # 1317 N 22nd St is in 19121; the listing's ZIP, 19146, holds 1317 S 22ND ST and no N 22nd St
            "1317 N 22ND ST": [opa_row("N1", "1317 N 22ND ST", zip_code="19121")],
            "1317 S 22ND ST": [opa_row("S1", "1317 S 22ND ST", zip_code="19146")],
            # 9 Fern St: in 19111 to the city; the listing's ZIP has no Fern St at all
            "9 FERN ST": [opa_row("F1", "9 FERN ST", zip_code="19111")],
        })
        gates, north, fern = ("252 Gates St, Philadelphia, PA 19127", "1317 N 22nd St, Philadelphia, PA 19146",
                              "9 Fern St, Philadelphia, PA 19134")
        recs = self.records(client, [gates, north, fern])
        self.assertIsNotNone(recs.match(gates)[1])
        self.assertIsNotNone(recs.match(gates, point=(40.0302, -75.2202))[1])
        self.assertEqual(recs.match(gates, point=(40.0401, -75.2201)), (None, None))   # 1 km away
        self.assertEqual(recs.match(north), (None, None))
        self.assertEqual(recs.why_not(north), "no_record")
        self.assertEqual(recs.match(fern), (None, None))
        self.assertIsNotNone(recs.match("252 Gates St")[1])                             # no ZIP given: as before

    def test_6_a_range_the_listing_did_not_give_is_never_priced(self):
        client = FakeCarto({"2020-24 N BAMBREY ST": [opa_row("B1", "2020-24 N BAMBREY ST", zip_code="19121", cat="MULTI FAMILY")]})
        recs = self.records(client, ["2020 N Bambrey St, Philadelphia, PA 19121"])
        self.assertEqual(recs.match("2020 N Bambrey St, Philadelphia, PA 19121"), (None, None))
        self.assertEqual(recs.why_not("2020 N Bambrey St, Philadelphia, PA 19121"), "span")


class ExactNearCoordinatesTests(unittest.TestCase):
    """Exact matches against the publisher's coordinates: checked only when both positions are known."""
    setUp, tearDown, records = AddressLookupTests.setUp, AddressLookupTests.tearDown, AddressLookupTests.records

    def test_the_city_record_path(self):
        client = FakeCarto({"5 OAK ST": [opa_row("P5", "5 OAK ST", lat=39.99, lng=-75.12)],
                            "7 OAK ST": [opa_row("P7", "7 OAK ST", lat=None, lng=None, cat="VACANT LAND")],
                            "8 OAK ST": [opa_row("P8", "8 OAK ST", lat=None, lng=None)]})
        recs = self.records(client, ["5 Oak St, Philadelphia, PA 19134", "7 Oak St, Philadelphia, PA 19134",
                                     "8 Oak St, Philadelphia, PA 19134"])
        a = "5 Oak St, Philadelphia, PA 19134"
        self.assertIsNotNone(recs.match(a, point=(39.9905, -75.1205))[1])          # ~70 m: kept
        self.assertEqual(recs.match(a, point=(39.9925, -75.12)), (None, None))     # ~280 m: another home
        self.assertEqual(recs.why_not(a, point=(39.9925, -75.12)), "no_record")
        self.assertIsNotNone(recs.match(a)[1])                                     # no coordinates: as before
        self.assertIsNotNone(recs.match("8 Oak St, Philadelphia, PA 19134", point=(40.05, -75.0))[1])  # no position
        self.assertEqual(recs.why_not("7 Oak St, Philadelphia, PA 19134", point=(40.05, -75.0)), "not_home")

    def test_the_stored_sales_path(self):
        store = FakeStore({"P1": {"sqft": "1500"}, "P2": {"sqft": "1500"}},
                          [{"id": "s1", "date": "2025-06-01", "price": "1", "address": "100 Main St", "zip": "19125",
                            "lat": "39.97", "lon": "-75.13", "parcel": "P1"},
                           {"id": "s2", "date": "2025-06-01", "price": "1", "address": "102 Main St", "zip": "19125",
                            "lat": "", "lon": "", "parcel": "P2"}])
        idx = lc.ParcelIndex(store, "philadelphia")
        self.assertIsNotNone(idx.match("100 Main St", "19125", (39.9702, -75.1302))[1])   # ~30 m
        self.assertEqual(idx.match("100 Main St", "19125", (39.98, -75.13)), (None, None))  # ~1.1 km
        self.assertIsNotNone(idx.match("100 Main St", "19125")[1])                         # no coordinates
        self.assertIsNotNone(idx.match("102 Main St", "19125", (39.98, -75.13))[1])        # no recorded position


class NoEstimateReasonTests(unittest.TestCase):
    """The reason a home gets no estimate says what the city's records showed, when they showed it plainly."""
    setUp, tearDown, records = AddressLookupTests.setUp, AddressLookupTests.tearDown, AddressLookupTests.records

    def test_each_reason(self):
        client = FakeCarto({
            # E Wildey St runs through 19125, but nothing stands at 239 (241-43 holds 241 and 243, not 239)
            "237 E WILDEY ST": [opa_row("W7", "237 E WILDEY ST", zip_code="19125")],
            "241-43 E WILDEY ST": [opa_row("W1", "241-43 E WILDEY ST", zip_code="19125")],
            # an apartment building with no unit records
            "1900-34 JOHN F KENNEDY BLVD": [opa_row("J1", "1900-34 JOHN F KENNEDY BLVD", zip_code="19103", cat="MULTI FAMILY")],
            # seven unit parcels, and the listing names none
            "1724 N MARSHALL ST": [opa_row(f"M{u}", "1724 N MARSHALL ST", unit=u, zip_code="19122") for u in "ABC"],
            "2342-44 E CUMBERLAND ST": [opa_row("U1", "2342-44 E CUMBERLAND ST", zip_code="19125", cat="MULTI FAMILY")],
            "5 OAK ST": [opa_row("P5", "5 OAK ST", zip_code="19134", lat=39.99, lng=-75.12)],
        })
        a = {"wildey": "239 E Wildey St, Philadelphia, PA 19125", "jfk": "1900 John F Kennedy Blvd #803 Philadelphia, PA 19103",
             "marshall": "1724 N Marshall St, Philadelphia, PA 19122", "cumberland": "2342 E Cumberland St Philadelphia, PA 19125",
             "oak": "5 Oak St, Philadelphia, PA 19134", "elm": "9 Elm St, Philadelphia, PA 19134",
             "nozip": "239 E Wildey St"}
        recs = self.records(client, list(a.values()))
        self.assertEqual(recs.why_not(a["wildey"]), "no_parcel")
        self.assertEqual(recs.why_not(a["jfk"]), "no_unit")
        self.assertEqual(recs.why_not(a["marshall"]), "several")
        self.assertEqual(recs.why_not(a["cumberland"]), "span")
        self.assertEqual(recs.why_not(a["oak"], point=(39.995, -75.12)), "no_record")     # far from the map point
        self.assertEqual(recs.why_not(a["elm"]), "no_record")        # no Elm St in the ZIP: a misprint? can't tell
        self.assertEqual(recs.why_not(a["nozip"]), "no_record")      # no ZIP: the second try was never asked
        self.assertEqual(recs.why_not("1 Never Asked St, Philadelphia, PA 19134"), "no_record")
        failed = lc.AddressRecords(RootedStore(self.tmp.name + "/x"), "philadelphia", FakeCarto(fail=True), self.today,
                                   lambda *_: None).prepare([a["wildey"]])
        self.assertEqual(failed.why_not(a["wildey"]), "no_record")                       # the lookup failed
        for k in ("no_parcel", "no_unit", "span", "no_record", "no_address", "several"):
            self.assertLessEqual(len(lc.NO_ESTIMATE[k].split()), 8, k)


class AddressBuildTests(unittest.TestCase):
    """The card build with the lookup: 5 Oak St (Kensington) has not sold within the stored sales."""
    setUp, tearDown = BuildTests.setUp, BuildTests.tearDown

    def build_with(self, client, logs=None):
        write(self.root, "philadelphia/model-predictor.json", dict(PREDICTOR, areas={"Fishtown|": 0.3, "Kensington|": -0.4}))
        store = RootedStore(Path(self.root, "store"), {"P1": {"sqft": "1500"}},
                            [{"id": "s1", "date": "2025-06-01", "price": "120000", "type": "Single family",
                              "address": "100 Main St", "zip": "19125", "sqft": "1500", "year_built": "", "beds": "3",
                              "parcel": "P1"}])
        doc = lc.build(self.root, "philadelphia", store, NOW, client=client, log=(logs.append if logs is not None else print))
        return doc, {c["url"]: c for c in doc["cards"]}

    def test_a_home_with_no_recorded_sale_is_priced_from_its_record(self):
        client = FakeCarto({"5 OAK ST": [opa_row("P5", "5 OAK ST", bsmt="A")]})
        doc, by = self.build_with(client)
        c = by["https://x/2"]
        self.assertEqual(c["estimate"]["kind"], "model")
        self.assertIn("Finished basement", [p["label"] for p in c["estimate"]["parts"]])
        self.assertEqual(c["estimate"]["area"]["name"], "Kensington")
        self.assertNotIn("lastSale", c)                                  # it has none, and the card does not claim one
        loose = {"low", "high", "vsPct", "position", "rough", "roughReason"}
        self.assertEqual(set(c["estimate"]) - loose, set(by["https://x/1"]["estimate"]) - loose)   # the shape the site reads
        self.assertEqual(by["https://x/1"]["lastSale"]["date"], "2025-06-01")            # the sold home is unchanged
        self.assertEqual(doc["summary"]["estimates"]["model"], 2)
        q = " ".join(client.queries)
        self.assertNotIn("100 MAIN ST", q)            # matched to a recorded sale already: not asked
        self.assertNotIn("7 ELM ST", q)               # a condo listing: the model has no condos, so not asked

    def test_a_listing_without_coordinates_gets_the_parcels_position(self):
        client = FakeCarto({"5 OAK ST": [opa_row("P5", "5 OAK ST", lat=39.991, lng=-75.121)]})
        doc, by = self.build_with(client)
        c = by["https://x/2"]
        self.assertEqual((c["lat"], c["lon"], c["pinFrom"]), (39.991, -75.121, "parcel"))
        self.assertEqual((by["https://x/1"]["lat"], by["https://x/1"]["lon"]), (39.971, -75.131))   # the publisher's
        self.assertNotIn("pinFrom", by["https://x/1"])
        self.assertNotIn("pinFrom", by["https://x/3"])
        self.assertEqual(doc["summary"]["withPin"], 4)

    def test_publisher_coordinates_far_from_the_place_are_not_a_pin(self):
        sf = {"lat": 37.7342, "lon": -122.3825}
        self.assertEqual(lc.publisher_position(sf, "san-francisco"), (37.7342, -122.3825))
        wrong = {"lat": -38.052521, "lon": 145.358453}      # a San Francisco street geocoded to Australia
        self.assertEqual(lc.publisher_position(wrong, "san-francisco"), (None, None))
        self.assertEqual(lc.publisher_position(wrong), (-38.052521, 145.358453))   # no place given: range check only
        self.assertEqual(lc.publisher_position({"lat": 37.45, "lon": -121.47}, "alameda"), (37.45, -121.47))

    def test_a_recorded_sales_position_comes_before_the_parcels(self):
        write(self.root, "philadelphia/listings.json", {"asOf": "2026-11-24T00:00:00+00:00", "rows": [
            row("https://x/1", "100 Main Street, Philadelphia, PA 19125", "2026-11-20", 250000, zip="19125"),
            row("https://x/5", "200 Main Street, Philadelphia, PA 19125", "2026-11-20", 250000, zip="19125"),
            row("https://x/6", "300 Main Street, Philadelphia, PA 19125", "2026-11-20", 250000, zip="19125",
                lat=39.9702, lon=-75.1302)]})   # ~30 m from its sale
        client = FakeCarto({"100 MAIN ST": [opa_row("P1", "100 MAIN ST", zip_code="19125", lat=39.9, lng=-75.2)],
                            "200 MAIN ST": [opa_row("P2", "200 MAIN ST", zip_code="19125", lat=39.9, lng=-75.2)],
                            "300 MAIN ST": [opa_row("P3", "300 MAIN ST", zip_code="19125", lat=39.9, lng=-75.2)]})
        sales = [{"id": "s1", "date": "2025-06-01", "price": "120000", "type": "Single family", "address": "100 Main St",
                  "zip": "19125", "lat": "39.97123", "lon": "-75.13456", "parcel": "P1"},
                 {"id": "s2", "date": "2025-06-01", "price": "120000", "type": "Single family", "address": "200 Main St",
                  "zip": "19125", "lat": "41.5", "lon": "-75.13456", "parcel": "P2"},       # outside the city
                 {"id": "s3", "date": "2025-06-01", "price": "120000", "type": "Single family", "address": "300 Main St",
                  "zip": "19125", "lat": "39.97", "lon": "-75.13", "parcel": "P3"}]
        write(self.root, "philadelphia/model-predictor.json", PREDICTOR)
        store = RootedStore(Path(self.root, "store"), {k: {"sqft": "1500"} for k in ("P1", "P2", "P3")}, sales)
        doc = lc.build(self.root, "philadelphia", store, NOW, client=client, log=self.fail)
        by = {c["url"]: c for c in doc["cards"]}
        self.assertEqual((by["https://x/1"]["lat"], by["https://x/1"]["pinFrom"]), (39.97123, "sale"))
        self.assertEqual((by["https://x/5"]["lat"], by["https://x/5"]["pinFrom"]), (39.9, "parcel"))   # sale rejected
        self.assertEqual((by["https://x/6"]["lat"], by["https://x/6"]["lon"]), (39.9702, -75.1302))  # publisher wins
        self.assertNotIn("pinFrom", by["https://x/6"])
        q = " ".join(client.queries)
        self.assertNotIn("100 MAIN ST", q)            # its recorded sale gave both the record and the pin
        self.assertIn("200 MAIN ST", q)
        self.assertNotIn("300 MAIN ST", q)

    def test_the_fallback_position_places_the_home_in_its_boundary_area(self):
        square = lambda x, y: [[[x, y], [x + 0.02, y], [x + 0.02, y + 0.02], [x, y + 0.02], [x, y]]]
        write(self.root, "store/bounds.geojson", {"type": "FeatureCollection", "features": [
            {"type": "Feature", "properties": {"MAPNAME": "Fishtown"}, "geometry": {"type": "Polygon", "coordinates": square(-75.14, 39.96)}},
            {"type": "Feature", "properties": {"MAPNAME": "Kensington"}, "geometry": {"type": "Polygon", "coordinates": square(-75.13, 39.98)}}]})
        RootedStore.boundary_path = lambda self, city: str(Path(self.root, "bounds.geojson"))
        try:
            # 5 Oak St lists ZIP 19134 (Kensington); its parcel is in that ZIP but inside the Fishtown polygon
            doc, by = self.build_with(FakeCarto({"5 OAK ST": [opa_row("P5", "5 OAK ST", lat=39.97, lng=-75.13)]}))
        finally:
            del RootedStore.boundary_path
        c = by["https://x/2"]
        self.assertEqual(c["pinFrom"], "parcel")
        self.assertEqual((c["area"]["name"], c["area"]["mapping"]), ("Fishtown", "boundary"))

    def test_the_second_try_prices_a_home_and_a_listing_without_an_address_says_so(self):
        write(self.root, "philadelphia/listings.json", {"asOf": "2026-11-24T00:00:00+00:00", "rows": [
            row("https://x/7", "4815 E Oak St, Philadelphia, PA 19134", "2026-11-20", 150000, sqft=1100, type="Twin", zip="19134"),
            row("https://x/8", ", Philadelphia, PA 19134", "2026-11-20", 150000, type="Twin", zip="19134"),
            row("https://x/9", "4817 E Oak St, Philadelphia, PA 19134", "2026-11-20", 150000, sqft=1100, type="Twin", zip="19134")]})
        client = FakeCarto({"4815 OAK ST": [opa_row("P7", "4815 OAK ST", lat=39.99, lng=-75.12)],
                            "4817 OAK ST": [opa_row("P9", "4817 OAK ST", cat="VACANT LAND")]})
        doc, by = self.build_with(client)
        self.assertEqual(by["https://x/7"]["estimate"]["kind"], "model")
        self.assertEqual(by["https://x/7"]["pinFrom"], "parcel")
        self.assertEqual(by["https://x/8"]["noEstimate"], lc.NO_ESTIMATE["no_address"])
        self.assertEqual(by["https://x/9"]["noEstimate"], lc.NO_ESTIMATE["not_home"])     # the usual rules still apply

    def test_the_publishers_coordinates_reach_the_match(self):
        write(self.root, "philadelphia/listings.json", {"asOf": "2026-11-24T00:00:00+00:00", "rows": [
            row("https://x/7", "4815 E Oak St, Philadelphia, PA 19134", "2026-11-20", 150000, sqft=1100, type="Twin",
                zip="19134", lat=39.995, lon=-75.12)]})                         # ~550 m from the parcel
        doc, by = self.build_with(FakeCarto({"4815 OAK ST": [opa_row("P7", "4815 OAK ST", lat=39.99, lng=-75.12)]}))
        self.assertEqual(by["https://x/7"]["noEstimate"], lc.NO_ESTIMATE["no_record"])

    def test_a_network_failure_keeps_todays_cards(self):
        logs = []
        doc, by = self.build_with(FakeCarto(fail=True), logs)
        self.assertNotIn("lat", by["https://x/2"])
        self.assertNotIn("pinFrom", by["https://x/2"])
        self.assertEqual(doc["summary"]["withPin"], 3)
        self.assertEqual(by["https://x/2"]["noEstimate"], lc.NO_ESTIMATE["no_record"])
        self.assertEqual(by["https://x/1"]["estimate"]["kind"], "model")
        self.assertEqual(len(logs), 1)
        self.assertIn("not looked up", logs[0])
        self.assertNotIn("carto", logs[0])          # the public log: the error's class and code, never its message
        self.assertFalse(Path(self.root, "store", "_lookups", "philadelphia_address_records.json").exists())


if __name__ == "__main__":
    unittest.main()


class StoreSalesTests(unittest.TestCase):
    """The card's last sale: the same address among the store's recorded sales, however old; one home only; never a
    price inferred from a tax roll."""

    def test_latest_sale_of_the_same_home(self):
        sales = [{"date": "2014-03-02", "price": 185000, "address": "12 Pine St", "zip": "60614", "parcel": "P1"},
                 {"date": "2021-06-01", "price": 240000, "address": "12 Pine St", "zip": "60614", "parcel": "P1"},
                 {"date": "2022-01-01", "price": 300000, "address": "14 Pine St", "zip": "60614", "parcel": "P2"},
                 {"date": "2023-01-01", "price": 410000, "address": "20 Oak St Unit 2", "zip": "60614"},
                 {"date": "2023-02-01", "price": 420000, "address": "20 Oak St Unit 3", "zip": "60614"},
                 {"date": "2024-01-01", "price": 900000, "address": "30 Elm St", "zip": "60614", "price_source": "tax roll"},
                 {"date": "2023-10-03", "price": 1230000, "address": "48 Stanhope St", "zip": "60614"}]
        rows = [{"address": "12 Pine St, Chicago, IL 60614", "zip": "60614"}, {"address": "20 Oak St, Chicago, IL 60614"},
                {"address": "20 Oak St #3, Chicago, IL 60614"}, {"address": "30 Elm St, Chicago, IL 60614"},
                {"address": "99 Nowhere Rd, Chicago, IL 60614"}, {"address": "48 Stanhope St #1F, Chicago, IL 60614"}]
        idx = lc.StoreSales(FakeStore({}, sales), "chicago", rows)
        self.assertEqual(idx.match(rows[0])["price"], 240000)                  # the latest of its sales
        self.assertIsNone(idx.match(rows[1]))                                  # no unit: not any one unit's sale
        self.assertEqual(idx.match(rows[2])["price"], 420000)                  # its own unit
        self.assertIsNone(idx.match(rows[3]))                                  # a tax-roll price is not a sale
        self.assertIsNone(idx.match(rows[4]))
        self.assertIsNone(idx.match(rows[5]))                                  # a building sale is not this unit's
        # the publisher's coordinates far from the recorded sale: another home
        sales[1].update(lat=41.92, lon=-87.65)
        self.assertIsNone(lc.StoreSales(FakeStore({}, sales), "chicago", rows).match(rows[0], (41.80, -87.60)))


class FactTests(unittest.TestCase):
    """The detail panel's "From the listing": listing_summary's facts, within 30 days of the list date, not taken down,
    minus facts that only repeat the card's own fields; never the description or a phrase of it."""
    CARD = {"id": "K", "url": "https://m.test/a", "source": "Movoto", "date": "2026-11-20", "links": [], "price": 450000,
            "facts": {"beds": 3, "baths": 2, "sqft": 1712, "type": "Single Family", "homeType": "Single family"}}
    ROW = {"key": "K", "url": "https://m.test/a", "zip": "19125",
           "description": "Sold as-is. New roof 2023. 3 beds, 2 baths, 1,712 sq ft, built 1925. Cash only."}

    def ctx(self, facts, **extra):
        from engine import listing_summary as ls
        results = {"K": {"hash": ls.text_hash(ls.description_of(self.ROW)), "facts": facts}}
        return {"today": "2026-11-26", "removals": set(), "summaries": results, **extra}

    def test_facts_in_kind_order_with_card_repeats_dropped(self):
        facts = [{"text": "Two-car garage", "kind": "feature"}, {"text": "3 beds, 2 baths", "kind": "feature"},
                 {"text": "1,712 sq ft", "kind": "feature"}, {"text": "About 1,700 sq ft above grade", "kind": "feature"},
                 {"text": "Built 1925", "kind": "feature"}, {"text": "Single-family home", "kind": "feature"},
                 {"text": "ZIP 19125", "kind": "location"}, {"text": "Asking $450,000", "kind": "terms"},
                 {"text": "New roof 2023", "kind": "update"}, {"text": "Sold as-is", "kind": "issue"},
                 {"text": "3 beds plus den", "kind": "feature"}, {"text": "4 bedrooms", "kind": "feature"}]
        out, dropped = lc.published_facts(self.CARD, self.ROW, self.ctx(facts), year_built=1925)
        self.assertEqual([f["text"] for f in out], ["Sold as-is", "New roof 2023", "Two-car garage",
                                                    "About 1,700 sq ft above grade", "3 beds plus den", "4 bedrooms"])
        self.assertEqual(dropped, 6)
        # a bare year built is under the importance bar either way (the building's age as context)
        out, _ = lc.published_facts(self.CARD, self.ROW, self.ctx([{"text": "Built 1925", "kind": "feature"}]))
        self.assertEqual(out, [])
        out, _ = lc.published_facts(self.CARD, self.ROW, self.ctx([{"text": "Built 1925, gut renovated 2020", "kind": "update"}]), 1925)
        self.assertEqual(len(out), 1)

    def test_ceiling_keeps_problems_and_terms(self):
        facts = ([{"text": f"Term {i} fee ${i}0", "kind": "terms"} for i in range(1, 7)]
                 + [{"text": "Fire damage in kitchen", "kind": "issue"}]
                 + [{"text": f"Feature number {i} garage", "kind": "feature"} for i in range(1, 6)]
                 + [{"text": "Stainless appliances", "kind": "feature"}])
        out, dropped = lc.published_facts(self.CARD, self.ROW, self.ctx(facts))
        self.assertEqual([f["kind"] for f in out], ["issue"] + ["terms"] * 6 + ["feature"])
        self.assertEqual(dropped, 5)                  # 4 features over the ceiling, 1 trivia

    def test_window_takedown_changed_text_and_limits(self):
        facts = [{"text": "Sold as-is", "kind": "issue"}]
        self.assertEqual(len(lc.published_facts(self.CARD, self.ROW, self.ctx(facts))[0]), 1)
        self.assertEqual(lc.published_facts({**self.CARD, "date": "2026-10-01"}, self.ROW, self.ctx(facts))[0], [])
        self.assertEqual(lc.published_facts(self.CARD, self.ROW, self.ctx(facts, removals={"movoto"}))[0], [])
        self.assertEqual(lc.published_facts(self.CARD, self.ROW, self.ctx(facts, removals={"https://m.test/a"}))[0], [])
        changed = {**self.ROW, "description": self.ROW["description"] + " Price improved."}
        # a stored record stays the listing's when its text changes (listing_summary: read once, owner 2026-12-15)
        self.assertEqual(len(lc.published_facts(self.CARD, changed, self.ctx(facts))[0]), 1)
        self.assertEqual(lc.published_facts(self.CARD, self.ROW, {**self.ctx(facts), "summaries": {}})[0], [])
        bad = [{"text": "word " * 17, "kind": "feature"}, {"text": "x" * 111, "kind": "feature"},
               {"text": "Odd kind", "kind": "opinion"}, {"text": "", "kind": "issue"}, "Sold as-is"]
        self.assertEqual(lc.published_facts(self.CARD, self.ROW, self.ctx(bad))[0], [])

    def test_signal_items_from_names_only(self):
        plus, minus, _ = lc.signal_items({"new_roof": "2019", "as_is": True})
        self.assertEqual([x["text"] for x in plus + minus][:1], ["New roof 2019"])
        self.assertEqual(len(plus + minus), 2)

    def test_card_summary_is_the_stored_one_or_none(self):
        from engine import listing_summary as ls
        card = {**self.CARD, "address": "1641 Conlyn St, Philadelphia, PA 19141", "area": {"name": "Germantown"}}
        facts = [{"text": "Sold as-is", "kind": "issue"}, {"text": "New roof 2023", "kind": "update"}]
        ctx = self.ctx(facts, city="philadelphia")
        key = ls.text_hash(ls.description_of(self.ROW))
        ok = "House sold as-is with a new roof from 2023."
        ctx["summaries"]["K"] = {"hash": key, "facts": facts, "summary": ok}
        self.assertEqual(lc.card_summary(card, self.ROW, ctx, facts), ok)
        # a stored summary naming the neighbourhood, the street or the city is not shown, and none is built from the facts
        for named in ("House in Germantown sold as-is.", "House on Conlyn sold as-is.", "Philadelphia house, as-is."):
            ctx["summaries"]["K"]["summary"] = named
            self.assertIsNone(lc.card_summary(card, self.ROW, ctx, facts))
        ctx["summaries"]["K"].pop("summary")                           # none stored: none shown, never a list of facts
        self.assertIsNone(lc.card_summary(card, self.ROW, ctx, facts))
        written = "This house is sold as-is. It had a new roof in 2023."  # the second pass's sentences are shown as stored
        ctx["summaries"]["K"].update(summary=written, summaryFrom="facts")
        self.assertEqual(lc.card_summary(card, self.ROW, ctx, facts), written)
        ctx["summaries"]["K"].pop("summary")
        self.assertIsNone(lc.card_summary(card, self.ROW, ctx, []))     # no published fact: no summary
        self.assertIsNone(lc.card_summary({**card, "date": "2026-10-01"}, self.ROW, ctx, facts))   # past the window

    def test_summary_none_says_why_and_only_pending_waits_for_a_run(self):
        from engine import listing_summary as ls
        key = ls.text_hash(ls.description_of(self.ROW))
        ctx = lambda rec=None, **extra: {"today": "2026-11-26", "removals": set(), "summaryStore": True,
                                         "summaries": {"K": rec} if rec else {}, **extra}
        cur = {"hash": key, "promptVersion": ls.PROMPT_VERSION}
        why = lambda rec=None, card=self.CARD, row=self.ROW, **extra: lc.summary_none(card, row, ctx(rec, **extra))
        self.assertEqual(why(), "pending")                                              # not read yet
        self.assertEqual(why({**cur, "hash": "old"}), "pending")       # from a blurb, page text now: its one upgrade
        self.assertEqual(why({**cur, "promptVersion": "listing-facts-v1", "facts": []}), "pending")   # asked again
        self.assertEqual(why({**cur, "facts": []}), "empty")                           # read, nothing kept
        facts = [{"text": "Sold as-is", "kind": "issue"}]
        self.assertEqual(why({**cur, "facts": facts}), "pending")                      # second pass not tried yet
        self.assertEqual(why({**cur, "facts": facts, "rewriteVersion": ls.REWRITE_VERSION}), "checks")
        self.assertEqual(why({**cur, "facts": facts, "summary": "House in Germantown."}), "checks")   # left out
        self.assertEqual(why(row={**self.ROW, "description": ""}), "none")
        self.assertEqual(why(row={**self.ROW, "description": "Coming Soon"}), "short")
        self.assertEqual(why(card={**self.CARD, "date": "2026-10-01"}), "old")
        self.assertEqual(why(removals={"movoto"}), "removed")
        self.assertIsNone(lc.summary_none(self.CARD, self.ROW, {**ctx(), "summaryStore": False}))   # no store read
        self.assertEqual(set(lc.SUMMARY_NONE), {"removed", "none", "short", "old", "empty", "checks", "pending"})

    def test_summary_none_is_pending_only_when_the_summary_run_would_ask(self):
        from engine import listing_summary as ls
        ctx = lambda rec: {"today": "2026-11-26", "removals": set(), "summaryStore": True, "summaries": {"K": rec}}
        why = lambda rec, row=self.ROW: lc.summary_none(self.CARD, row, ctx(rec))
        before = "The page text this record was read from, before the listing changed it."
        page = {"hash": ls.text_hash(before), "fullText": True, "fullHash": ls.text_hash(before),
                "fullChars": len(before), "promptVersion": ls.PROMPT_VERSION, "at": "2026-12-10T00:00:00+00:00"}
        facts = [{"text": "Sold as-is", "kind": "issue"}]
        # read from page text, its text changed since: kept, never read again, so never "pending"
        self.assertEqual(why({**page, "facts": facts, "rewriteVersion": ls.REWRITE_VERSION}), "checks")
        self.assertEqual(why({**page, "facts": []}), "empty")
        self.assertEqual(why({**page, "facts": [], "fullChars": 40}), "pending")   # no fact, a much longer text: once
        self.assertEqual(why({**page, "facts": [], "promptVersion": "listing-facts-v1"}), "empty")   # no version re-ask
        self.assertEqual(why({**page, "facts": facts, "promptVersion": "listing-facts-v1"}), "checks")
        # a blurb's record with a blurb that changes: kept; with the page text come: its one upgrade
        blurb = {**page, "fullText": False, "facts": facts, "rewriteVersion": ls.REWRITE_VERSION}
        only_blurb = {**self.ROW, "description": "", "summary": "Listed 4 days ago at $450,000, sold as-is, cash only."}
        self.assertEqual(why(blurb, only_blurb), "checks")
        self.assertEqual(why(blurb), "pending")
        self.assertEqual(why({**blurb, "upgraded": True}), "checks")
        # the summary run agrees: it would ask exactly the "pending" ones
        self.assertFalse(ls.read_due({"K": {**page, "facts": facts}}, self.ROW))
        self.assertTrue(ls.read_due({"K": blurb}, self.ROW))

    def test_repeats_card_is_conservative(self):
        shown = lc.shown_values(self.CARD, self.ROW, 1925)
        for text in ("3 bedrooms", "Three beds", "2 baths", "3 bed / 2 bath", "1,712 square feet", "Built in 1925",
                     "Single family", "$450K", "19125"):
            self.assertTrue(lc.repeats_card(text, shown), text)
        places = lc.shown_values({**self.CARD, "area": {"name": "Rockridge · Oakland"}}, self.ROW, None, "philadelphia")
        for text in ("In Rockridge neighborhood", "Located in Philadelphia", "Oakland"):
            self.assertTrue(lc.repeats_card(text, places), text)
        self.assertFalse(lc.repeats_card("Two blocks from Rockridge BART", places))
        for text in ("4 beds", "2 full baths, 1 half bath", "1,712 sq ft plus basement", "Built 1925, gut renovated 2020",
                     "Lot 2,000 sq ft", "Price cut to $430,000", "Two-family home", "Garage", "Corner lot"):
            self.assertFalse(lc.repeats_card(text, shown), text)

    def test_detail_file_gets_facts_from_the_store(self):
        from engine import listing_summary as ls
        with tempfile.TemporaryDirectory() as tmp:
            root, summaries = Path(tmp, "site"), Path(tmp, "store", "listing-analysis")
            text = "Sold as-is. Cash only. Tenant in place until June."
            rows = [row("https://x/1", "100 Main Street, Philadelphia, PA 19125", "2026-11-20", 250000, sqft=1200, beds=3,
                        description=text)]
            write(root, "philadelphia/listings.json", {"asOf": "2026-11-24T00:00:00+00:00", "rows": rows})
            ls.save_store(summaries, "philadelphia", {rows[0]["key"]: {"hash": ls.text_hash(text), "facts": [
                {"text": "Tenant in place until June", "kind": "terms"}, {"text": "Sold as-is", "kind": "issue"},
                {"text": "3 bedrooms", "kind": "feature"}], "summary": "Three-bedroom home sold as-is with a tenant in place."}})
            doc = lc.publish(root, "philadelphia", now=NOW, log=lambda *_: None, summary_dir=summaries)
            d = json.loads((root / "philadelphia" / "listing-detail" / f"{doc['cards'][0]['detail']}.json").read_text())
            self.assertEqual(d["facts"], [{"text": "Sold as-is", "kind": "issue"},
                                          {"text": "Tenant in place until June", "kind": "terms"}])
            self.assertNotIn("description", d)
            self.assertEqual(doc["summary"]["withFacts"], 1)
            self.assertEqual(doc["cards"][0]["summary"], "Three-bedroom home sold as-is with a tenant in place.")
            self.assertEqual(doc["summary"]["withSummary"], 1)
            # past the 30-day window: neither facts nor summary
            late = lc.build(root, "philadelphia", now=NOW + timedelta(days=40), summary_dir=summaries)
            self.assertNotIn("summary", late["cards"][0])
            self.assertFalse(any(d.get("facts") for d in late["_details"].values()))
            published = "".join(p.read_text() for p in root.rglob("*.json") if p.name != "listings.json")
            self.assertNotIn("Cash only", published)
            # the default place: <store>/listing-analysis
            self.assertEqual(lc.summary_dir_for(RootedStore(str(Path(tmp, "store")))), summaries)

    def test_remove_description_strips_facts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, removals = Path(tmp, "site"), Path(tmp, "removals.txt")
            (root / "philadelphia" / "listing-detail").mkdir(parents=True)
            lc.write_json(root / "philadelphia" / "listing-cards.json",
                          {"cards": [{"id": "k", "url": "https://m.test/a", "links": [], "detail": "d1", "summary": "Sold as-is."}]})
            lc.write_json(root / "philadelphia" / "listing-detail" / "d1.json",
                          {"id": "k", "facts": [{"text": "Sold as-is", "kind": "issue"}], "description": "x", "matches": []})
            self.assertEqual(lc.remove_description(root, "https://m.test/a", path=removals, log=lambda *_: None), 2)
            self.assertEqual(json.loads((root / "philadelphia" / "listing-detail" / "d1.json").read_text()), {"id": "k"})
            self.assertNotIn("summary", json.loads((root / "philadelphia" / "listing-cards.json").read_text())["cards"][0])
            self.assertEqual(lc.read_removals(removals), {"https://m.test/a"})

    def test_remove_description_strips_the_headline(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp, "site")
            (root / "philadelphia").mkdir(parents=True)
            lc.write_json(root / "philadelphia" / "listing-cards.json",
                          {"cards": [{"id": "k", "url": "https://m.test/a", "links": [], "headline": "Sold as-is"}]})
            lc.remove_description(root, "https://m.test/a", path=Path(tmp, "removals.txt"), log=lambda *_: None)
            self.assertNotIn("headline", json.loads((root / "philadelphia" / "listing-cards.json").read_text())["cards"][0])


class NonHomeTests(unittest.TestCase):
    """Commercial property, land, boat slips, parking or garage spaces and storage get no card (NON_HOME_TYPES), by the
    publisher's type, matched case-insensitively; every home type, "Other" and a row with no type keep theirs."""
    OUT = ("Commercial", "COMMERCIAL", "Lots and Land", "Lots & Land", "lots-and-land", "Land", "Vacant Land", "Lot",
           "Lots", "Boatslips", "Boat Slip", "boat slips", "Boatslip", "Parking", "Parking Space", "parking spaces",
           "Garage Space", "Garage Spaces", "Storage", "  storage  ")
    IN = ("Single Family", "Residential - Single Family", "Condo", "Condominium", "Co-Op", "Stock Cooperative",
          "Multi Family", "Multiple Unit (2-4)", "Townhouse", "Townhouse (2-Story)", "Interior Row/Townhouse",
          "Manufactured Home", "Manufactured In Park", "Other", "", None)

    def test_types(self):
        for kind in self.OUT:
            self.assertTrue(lc.non_home({"type": kind}), kind)
        for kind in self.IN:
            self.assertFalse(lc.non_home({"type": kind}), kind)
        self.assertFalse(lc.non_home({}))

    def test_build_leaves_them_out(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            kinds = self.IN + ("Commercial", "Lots and Land", "Boatslips", "parking space", "Storage")
            rows = [row(f"https://x/{i}", f"{i + 1} Main Street, Philadelphia, PA 19125", "2026-11-20", 250000,
                        **({"type": k} if k is not None else {})) for i, k in enumerate(kinds)]
            write(root, "philadelphia/listings.json", {"asOf": "2026-11-24T00:00:00+00:00", "rows": rows})
            # a non-home's stored tags past the snapshot do not bring it back as a card of its own
            write(root, "philadelphia/listing-tags.json", {"listings": [
                {"url": rows[-1]["url"], "urls": [rows[-1]["url"]], "inSnapshot": False, "address": rows[-1]["address"],
                 "date": "2026-11-20", "price": 175, "source": "Weichert", "signals": {}}]})
            doc = lc.build(root, "philadelphia", now=NOW)
        kept = sorted(c["facts"].get("type") or "" for c in doc["cards"])
        self.assertEqual(kept, sorted(k or "" for k in self.IN))
        self.assertEqual(doc["summary"]["cards"], len(self.IN))
        self.assertEqual(set(doc["_details"]), {c["detail"] for c in doc["cards"]})

    def test_tags_past_the_snapshot(self):
        """A home known only from its stored tags (no longer in listings.json): a non-home stays out, a home keeps its card."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write(root, "philadelphia/listings.json", {"asOf": "2026-11-24T00:00:00+00:00", "rows": []})
            write(root, "philadelphia/listing-tags.json", {"listings": [
                {"url": f"https://x/{k}", "urls": [f"https://x/{k}"], "inSnapshot": False, "type": k,
                 "address": f"{i + 1} Main Street, Philadelphia, PA 19125", "date": "2026-11-20", "price": 40000,
                 "source": "Weichert", "signals": {}} for i, k in enumerate(("Lots and Land", "Townhouse"))]})
            doc = lc.build(root, "philadelphia", now=NOW)
        self.assertEqual([c["url"] for c in doc["cards"]], ["https://x/Townhouse"])
        self.assertEqual(doc["cards"][0]["facts"]["type"], "Townhouse")


class HeadlineTests(unittest.TestCase):
    """The written headline (listing_summary's headline pass): on the card only while SHOW_HEADLINE is on, under the
    same window and takedowns as the facts, never naming the street, the area or the city."""
    TEXT = "Sold as-is. Three units with a garage. Cash only."

    def build(self, headline="Three units, sold as-is", days=0, removals=None, show=None):
        from engine import listing_summary as ls
        with tempfile.TemporaryDirectory() as tmp:
            root, summaries = Path(tmp, "site"), Path(tmp, "store", "listing-analysis")
            rows = [row("https://x/1", "100 Main Street, Philadelphia, PA 19125", "2026-11-20", 250000, sqft=1200, beds=3,
                        description=self.TEXT)]
            write(root, "philadelphia/listings.json", {"asOf": "2026-11-24T00:00:00+00:00", "rows": rows})
            ls.save_store(summaries, "philadelphia", {rows[0]["key"]: {
                "hash": ls.text_hash(self.TEXT), "facts": [{"text": "Sold as-is", "kind": "issue"},
                                                           {"text": "Three units", "kind": "terms"}],
                "headline": headline, "headlineVersion": ls.HEADLINE_VERSION}})
            patches = [mock.patch.object(lc, "SHOW_HEADLINE", show)] if show is not None else []
            if removals:
                Path(tmp, "removals.txt").write_text(removals + "\n")
                patches.append(mock.patch.object(lc, "DESCRIPTION_REMOVALS", Path(tmp, "removals.txt")))
            with contextlib.ExitStack() as stack:
                for p in patches:
                    stack.enter_context(p)
                return lc.build(root, "philadelphia", now=NOW + timedelta(days=days), summary_dir=summaries)

    def test_headline_on_by_default(self):
        self.assertTrue(lc.SHOW_HEADLINE)
        self.assertEqual(self.build()["cards"][0]["headline"], "Three units, sold as-is")

    def test_headline_off(self):
        doc = self.build(show=False)
        self.assertNotIn("headline", doc["cards"][0])
        self.assertEqual(doc["summary"]["withHeadline"], 0)

    def test_headline_on(self):
        doc = self.build(show=True)
        self.assertEqual(doc["cards"][0]["headline"], "Three units, sold as-is")
        self.assertEqual(doc["summary"]["withHeadline"], 1)

    def test_headline_window(self):
        self.assertNotIn("headline", self.build(show=True, days=lc.DESCRIPTION_DAYS + 10)["cards"][0])
        self.assertNotIn("headline", self.build(show=True, removals="https://x/1")["cards"][0])

    def test_headline_names_place_dropped(self):
        card = {"id": "K", "url": "https://m.test/a", "source": "Movoto", "date": "2026-11-20", "links": [],
                "address": "1641 Conlyn St, Philadelphia, PA 19141", "area": {"name": "Germantown"}}
        rowk = {"key": "K", "url": "https://m.test/a", "description": self.TEXT}
        from engine import listing_summary as ls
        rec = {"hash": ls.text_hash(self.TEXT), "facts": [{"text": "Sold as-is", "kind": "issue"}]}
        ctx = {"today": "2026-11-26", "removals": set(), "city": "philadelphia", "summaries": {"K": rec}}
        for named in ("Germantown house, sold as-is", "Conlyn row house, sold as-is", "Philadelphia house, sold as-is"):
            rec["headline"] = named
            self.assertIsNone(lc.card_headline(card, rowk, ctx), named)
        rec["headline"] = "Row house, sold as-is"
        self.assertEqual(lc.card_headline(card, rowk, ctx), "Row house, sold as-is")
        self.assertIsNone(lc.card_headline({**card, "date": "2026-10-01"}, rowk, ctx))   # past the window
        self.assertEqual(lc.card_headline(card, {**rowk, "description": self.TEXT + " New."}, ctx),
                         "Row house, sold as-is")                                   # text changed: still shown

    def test_a_composed_headline_may_be_longer(self):
        card = {"id": "K", "url": "https://m.test/a", "source": "Movoto", "date": "2026-11-20", "links": [],
                "address": "1641 Conlyn St, Philadelphia, PA 19141"}
        rowk = {"key": "K", "url": "https://m.test/a", "description": self.TEXT}
        from engine import listing_summary as ls
        long = "No interior access allowed at this time, sold as-is"
        rec = {"hash": ls.text_hash(self.TEXT), "facts": [{"text": "Sold as-is", "kind": "issue"}], "headline": long}
        ctx = {"today": "2026-11-26", "removals": set(), "city": "philadelphia", "summaries": {"K": rec}}
        self.assertIsNone(lc.card_headline(card, rowk, ctx))             # a model headline: at most 6 words, 48 chars
        rec["headlineBy"] = "facts"
        self.assertEqual(lc.card_headline(card, rowk, ctx), long)         # composed from facts: up to 10 words, 72
        rec["headline"] = long + ", three units, garage and a deck"
        self.assertIsNone(lc.card_headline(card, rowk, ctx))


class ClearFindingTests(unittest.TestCase):
    """A low-confidence finding (lowConfidence, or confidence under LOW_CONFIDENCE) stays in the files with its flag but
    never counts in a headline: clearFindings, the minus items and summary.withFindings use clear findings only."""
    PHOTO = {"findingCount": 4, "credit": "Movoto", "coverage": {"rating": "good"}, "editing": {},
             "findings": [{"type": "water_stain_ceiling", "room": "bedroom", "rooms": 2, "confidence": 0.8,
                           "lowConfidence": False, "evidence": "ring", "crops": ["c/a.jpg"]},
                          {"type": "water_stain_ceiling", "room": "kitchen", "rooms": 1, "confidence": 0.4,
                           "lowConfidence": True, "evidence": "faucet", "crops": ["c/b.jpg"]},
                          {"type": "peeling_paint", "room": "kitchen", "rooms": 1, "confidence": 0.5,
                           "evidence": "paint", "crops": ["c/c.jpg"]}]}   # no flag: told by its confidence

    def test_counts_and_items_use_clear_findings(self):
        out, minus = lc.photo_summary(self.PHOTO)
        self.assertEqual(out["findings"], 4)                     # every published finding, as before
        self.assertEqual(out["clearFindings"], 2)                # the bedroom stain, seen in two rooms
        self.assertFalse(out["allLow"])
        self.assertEqual([x["low"] for x in out["crops"]], [False, True, True])   # crops keep the flag
        texts = [m["text"] for m in minus]
        self.assertIn("Stain on ceiling · 2 rooms", texts)
        self.assertFalse(any(t.startswith("Peeling paint") for t in texts))
        self.assertNotIn("faucet", json.dumps(minus))

    def test_all_less_clear_counts_none(self):
        photo = dict(self.PHOTO, findings=self.PHOTO["findings"][1:], findingCount=2)
        out, minus = lc.photo_summary(photo)
        self.assertEqual((out["findings"], out["clearFindings"], out["allLow"]), (2, 0, True))
        self.assertFalse([m for m in minus if m["text"].startswith(("Stain", "Peeling"))])
        self.assertEqual(lc.clear_finding_count(None), 0)


class FindingPlacesTests(unittest.TestCase):
    def test_places_published_and_checked(self):
        f = {"room": "bedroom", "crops": ["a", "b", "c"],
             "places": [{"room": "bedroom", "n": 1, "crops": [0, 2]}, {"room": "bedroom", "n": None, "unsure": True,
                                                                        "crops": [1, 7]}]}
        self.assertEqual(lc.finding_places(f), [{"room": "bedroom", "n": 1, "crops": [0, 2]},
                                                {"room": "bedroom", "n": None, "unsure": True, "crops": [1]}])

    def test_tags_without_places(self):
        # older tags: one place; a bedroom or bathroom is not known to be the only one
        self.assertEqual(lc.finding_places({"room": "bedroom", "crops": ["a", "b"]}),
                         [{"room": "bedroom", "n": None, "unsure": True, "crops": [0, 1]}])
        self.assertEqual(lc.finding_places({"room": "living_room", "crops": ["a"]}),
                         [{"room": "living room", "n": None, "crops": [0]}])
