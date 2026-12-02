"""The condo rule (engine/condos.py), its harvest, and condo listings on the cards (engine/listing_cards.py), on
hand-made fixtures. Every rule of condo_rule.json has a test: the floor, a missing value, unit matching, staleness, the
tax-year change, the pooled fallback under 30, the range bands."""
import datetime as dt
import json
import math
import tempfile
import unittest
from pathlib import Path

from engine import condos as C
from engine import listing_cards as lc
from engine import model
from engine.tests.test_listing_cards import (AREAS, NOW, PREDICTOR, BuildTests, FakeCarto, RootedStore, opa_row, row,
                                             write)

HIGH, LOW = "RES CONDO 5+ STY MASONRY", "RES CONDO 3 STY MASONRY"
RATIOS = (0.8, 1.0, 1.2)
# per month, sale k = 0..11: k < 6 in 5+ storey buildings; ratio RATIOS[k % 3]; value by k (three bands, the top thin)
VALUE_OF = {0: 250_000, 1: 250_000, 2: 250_000, 3: 400_000, 4: 400_000, 5: 400_000,
            6: 250_000, 7: 250_000, 8: 250_000, 9: 400_000, 10: 400_000, 11: 700_000}


def months(first, last):
    y, m = first
    while (y, m) <= last:
        yield y, m
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)


def fixture(first=(2024, 6), last=(2026, 11), next_year=1.25, with_next=True, extra=()):
    """(units, values, sales) lookups as the harvest stores them: 12 sales a month (sale k on day k + 1), each in its
    own unit, every unit's certified value the same 2024-2026 (2027: x next_year). Each window's median ratio is
    exactly 1.0. `extra`: more (year, month, k, ratio, value, building code) sales, sale k on day k % 28 + 1."""
    units, values, sales = {}, {}, {}
    rows = [(y, m, k, RATIOS[k % 3], VALUE_OF[k], HIGH if k < 6 else LOW) for y, m in months(first, last) for k in range(12)]
    for y, m, k, ratio, value, bdesc in list(rows) + list(extra):
        p = f"P{y}{m:02d}{k:04d}"
        units[p] = {"location": f"{k + 1} TEST ST", "unit": f"{m}{k}", "zip": "19103", "bdesc": bdesc, "sqft": "900",
                    "beds": "2", "baths": "1"}
        years = {2024: value, 2025: value, 2026: value, **({2027: value * next_year} if with_next else {})}
        values[p] = {"mv": ";".join(f"{yr}:{round(v)}" for yr, v in years.items())}
        sales[f"D{p}"] = {"date": f"{y}-{m:02d}-{k % 28 + 1:02d}", "price": str(round(value * ratio)), "parcel": p,
                          "how": "street address + unit"}
    return units, values, sales


class LookupStore(RootedStore):
    """A store whose condo lookups are the given ones (and whose house lookups are the test file's)."""

    def __init__(self, root, condo, lookup=None, rows=None):
        super().__init__(root, lookup, rows)
        self.condo = dict(zip(("units", "values", "sales"), condo))

    def read_lookup(self, name):
        for k, v in self.condo.items():
            if name == f"philadelphia_condo_{k}":
                return v
        return super().read_lookup(name)


def condos_of(lookups):
    return C.Condos.from_store(LookupStore("/nonexistent", lookups), "philadelphia")


class RuleTests(unittest.TestCase):
    def setUp(self):
        self.c = condos_of(fixture())

    def test_two_ratios_window_and_counts(self):
        r = self.c.ratios(dt.date(2026, 12, 2))
        self.assertEqual((r["from"], r["to"]), (dt.date(2025, 10, 3), dt.date(2026, 10, 3)))   # from exclusive
        self.assertEqual(r["n"], 12 * 12)
        self.assertEqual(r["newest"], dt.date(2026, 10, 3))         # Oct 4-12 2026 fall after the window
        self.assertEqual({g: (x["n"], round(x["ratio"], 9)) for g, x in r["groups"].items()},
                         {"high": (72, 1.0), "other": (72, 1.0)})
        s = self.c.section(dt.date(2026, 12, 2))
        self.assertEqual((s["status"], s["sales"], s["newestSale"], s["window"]),
                         ("ok", 144, "2026-10-03", {"from": "2025-10-04", "to": "2026-10-03"}))

    def test_median_of_logs_and_the_group_split(self):
        extra = [(2026, 5, 20 + i, 1.5, 300_000, HIGH) for i in range(200)]       # many dear high-rise sales
        c = condos_of(fixture(extra=extra))
        r = c.ratios(dt.date(2026, 12, 2))
        self.assertAlmostEqual(r["groups"]["high"]["ratio"], 1.5)               # 200 of 272 at 1.5
        self.assertAlmostEqual(r["groups"]["other"]["ratio"], 1.0)
        self.assertGreater(r["pooled"], 1.0)
        self.assertEqual(c.ratio_for("P2025010000", dt.date(2026, 12, 2)), r["groups"]["high"]["ratio"])
        self.assertEqual(c.ratio_for("P2025010006", dt.date(2026, 12, 2)), r["groups"]["other"]["ratio"])

    def test_pooled_fallback_under_30(self):
        when = dt.date(2026, 12, 2)
        base = [(2026, 5, k, 1.0, 300_000, LOW) for k in range(40)]
        units, values, sales = fixture(first=(2026, 5), last=(2026, 4), extra=base +
                                       [(2026, 6, k, 1.5, 300_000, HIGH) for k in range(29)])
        c = condos_of((units, values, sales))
        r = c.ratios(when)
        self.assertEqual((r["groups"]["high"]["n"], r["groups"]["high"]["ratio"]), (29, None))
        self.assertAlmostEqual(r["pooled"], 1.0)                                  # 40 at 1.0, 29 at 1.5
        self.assertAlmostEqual(c.ratio_for("P2026060000", when), 1.0)              # a 5+ storey unit takes the pooled
        self.assertFalse(c.section(when)["ratios"]["high"]["own"])
        c30 = condos_of(fixture(first=(2026, 5), last=(2026, 4), extra=base +
                                [(2026, 6, k, 1.5, 300_000, HIGH) for k in range(30)]))
        self.assertAlmostEqual(c30.ratio_for("P2026060000", when), 1.5)            # 30: its own
        self.assertTrue(c30.section(when)["ratios"]["high"]["own"])

    def test_floor_and_missing_value(self):
        when = dt.date(2026, 12, 2)
        units, values, sales = fixture()
        units["CHEAP"] = dict(units["P2025010006"])
        values["CHEAP"] = {"mv": "2025:250000;2026:199000"}
        units["NOVAL"] = dict(units["P2025010006"])
        values["NOVAL"] = {"mv": "2025:250000;2026:5000"}                         # under $10,000: not a value
        units["OK"] = dict(units["P2025010006"])
        values["OK"] = {"mv": "2026:200000"}
        c = condos_of((units, values, sales))
        self.assertEqual(c.price("CHEAP", when), (None, "condo_low"))
        self.assertEqual(c.price("NOVAL", when), (None, "condo_value"))
        self.assertEqual(c.price("NOT A UNIT", when), (None, "condo_value"))
        got, why = c.price("OK", when)
        self.assertIsNone(why)
        self.assertAlmostEqual(got["value"], 200_000)                              # exactly the floor: estimated
        self.assertEqual((got["cityValue"], got["taxYear"], got["group"]), (200_000, 2026, "other"))
        self.assertEqual((round(got["low"], 6), round(got["high"], 6)), (0.8, 1.2))

    def test_staleness(self):
        c = condos_of(fixture(last=(2026, 2)))                                      # sales stop in February 2026
        r = c.ratios(dt.date(2026, 11, 20))
        self.assertEqual((r["newest"], r["clock"]), (dt.date(2026, 2, 12), dt.date(2026, 2, 3)))   # 10th newest: Feb 3
        self.assertEqual(c.status(dt.date(2026, 11, 3)), "ok")                      # 9 months to the day
        self.assertEqual(c.status(dt.date(2026, 11, 4)), "stale")
        self.assertEqual(c.price("P2026020006", dt.date(2026, 11, 4)), (None, "condo_stale"))
        s = c.section(dt.date(2026, 11, 4))
        self.assertEqual((s["status"], s["newestSale"], s["clockSale"], s["sales"]), ("stale", "2026-02-12", "2026-02-03", 12 * 5 + 7))
        # a few late stragglers do not restart the clock: nine sales in August 2026, still stale
        late = condos_of(fixture(last=(2026, 2), extra=[(2026, 8, 10 + i, 1.0, 300_000, LOW) for i in range(9)]))
        self.assertEqual(late.ratios(dt.date(2026, 11, 20))["newest"], dt.date(2026, 8, 19))
        self.assertEqual(late.status(dt.date(2026, 11, 20)), "stale")       # clock: Feb 12
        tenth = condos_of(fixture(last=(2026, 2), extra=[(2026, 8, 10 + i, 1.0, 300_000, LOW) for i in range(10)]))
        self.assertEqual(tenth.status(dt.date(2026, 11, 20)), "ok")                  # ten recent sales: fresh

    def test_window_under_30_sales(self):
        c = condos_of(fixture(first=(2024, 6), last=(2025, 7),
                              extra=[(2026, 5, k, 1.0, 300_000, LOW) for k in range(29)]))
        when = dt.date(2026, 12, 2)                                                 # 29 sales, newest May 2026
        self.assertEqual(c.ratios(when)["n"], 29)
        self.assertEqual(c.status(when), "few")
        self.assertEqual(c.price("P2026050000", when), (None, "condo_few"))

    def test_tax_year_change(self):
        jan = dt.date(2027, 1, 10)
        c = condos_of(fixture())
        r = c.ratios(jan)
        self.assertEqual(r["taxYear"], 2027)
        self.assertAlmostEqual(r["pooled"], 1 / 1.25)                              # prices over the NEW year's values
        got, _ = c.price("P2025010006", jan)
        self.assertAlmostEqual(got["value"], 250_000)                              # 312,500 x 0.8
        self.assertEqual(got["taxYear"], 2027)
        self.assertAlmostEqual(c.ratios(dt.date(2026, 12, 31))["pooled"], 1.0)    # December: still 2026's
        stale_values = condos_of(fixture(with_next=False))                         # the city has not published 2027
        self.assertEqual(stale_values.status(jan), "values")
        self.assertEqual(stale_values.price("P2025010006", jan), (None, "condo_value"))
        self.assertEqual(stale_values.section(jan)["sales"], 0)

    def test_range_bands_and_year(self):
        extra = [(2026, 1, 20, 3.0, 250_000, LOW)]                                 # over twice its estimate
        c = condos_of(fixture(extra=extra))
        rng = c.ranges(dt.date(2026, 12, 2))
        self.assertEqual((rng["from"], rng["to"]), ("2025-08-01", "2026-07-31"))
        by = {b["label"]: b for b in rng["bands"]}
        self.assertEqual(by["$200k-350k"]["n"], 72)                                 # the 3.0 sale is left out
        self.assertEqual(by["$350k-600k"]["n"], 60)
        self.assertEqual((by["$600k+"]["n"], by["$600k+"]["pooled"]), (12, True))   # under 50: the pooled range
        self.assertEqual((by["$600k+"]["low"], by["$600k+"]["high"]), (rng["pooled"]["low"], rng["pooled"]["high"]))
        self.assertFalse(by["$200k-350k"]["pooled"])
        self.assertAlmostEqual(by["$200k-350k"]["low"], 0.8)
        self.assertAlmostEqual(by["$200k-350k"]["high"], 1.2)
        self.assertEqual(rng["pooled"]["n"], 144)
        # the year must have ended 60 days before the estimate date
        self.assertEqual(c.ranges(dt.date(2026, 9, 28))["to"], "2025-07-31")
        self.assertEqual(c.ranges(dt.date(2026, 9, 29))["to"], "2026-07-31")
        self.assertAlmostEqual(C._qt([1, 2, 3, 4], 0.1), 1.3)                       # linear interpolation
        self.assertEqual(C.band_of(199_999), None)
        self.assertEqual(C.band_of(350_000), "$350k-600k")
        self.assertEqual(C.band_of(600_000), "$600k+")

    def test_sales_are_scored_as_of_the_15th_of_their_month(self):
        c = condos_of(fixture())
        s = {"d": dt.date(2026, 3, 2), "parcel": "P2026030006", "price": 200_000, "doc": "x"}
        self.assertAlmostEqual(c.sale_estimate(s), 250_000)
        self.assertEqual(c.ratios(dt.date(2026, 3, 15))["to"], dt.date(2026, 1, 14))

    def test_the_rule_file_holds_the_tested_numbers(self):
        r = C.RULE
        self.assertEqual((r["minEstimate"], r["lagDays"], r["windowDays"], r["minGroup"], r["minWindowSales"],
                          r["maxAgeMonths"], r["highRise"]), (200_000, 60, 365, 30, 30, 9, "5+"))
        self.assertEqual((r["range"]["q"], r["range"]["atypical"], r["range"]["minBand"]), ([0.1, 0.9], 2.0, 50))
        years = {y["year"]: (y["mdape"], y["within20"], y["held"], y["coverage"], y["n"], y["matched"])
                 for y in r["walkForward"]["years"]}
        self.assertEqual(years, {"2022-23": (11.0, 75.4, 78.1, 70.8, 967, 1365), "2023-24": (11.1, 76.6, 81.5, 74.7, 900, 1205),
                                 "2024-25": (10.1, 78.3, 78.2, 76.7, 973, 1268), "2025-26": (9.6, 78.0, 79.0, 79.8, 1049, 1315)})
        self.assertEqual((min(y["naive"] for y in r["walkForward"]["years"]), max(y["naive"] for y in r["walkForward"]["years"])),
                         (14.8, 17.5))

    def test_ratio_recomputed_from_the_stored_sales(self):
        """The published ratio is the median of price / tax-year value over the stored window's sales, recomputed
        here in the plainest way."""
        units, values, sales = fixture(extra=[(2026, 4, 30 + i, 1.0 + i / 100, 300_000, HIGH) for i in range(7)])
        when = dt.date(2026, 12, 2)
        s = condos_of((units, values, sales)).section(when)
        got = {"high": [], "other": []}
        for r in sales.values():
            if "2025-10-03" < r["date"] <= "2026-10-03":
                v = dict(x.split(":") for x in values[r["parcel"]]["mv"].split(";"))["2026"]
                got["high" if "5+" in units[r["parcel"]]["bdesc"] else "other"].append(float(r["price"]) / float(v))
        for g, xs in got.items():
            xs.sort()
            n = len(xs)
            med = xs[n // 2] if n % 2 else math.sqrt(xs[n // 2 - 1] * xs[n // 2])
            self.assertAlmostEqual(s["ratios"][g]["ratio"], med, places=6)
            self.assertEqual(s["ratios"][g]["n"], n)


class MatchDeedTests(unittest.TestCase):
    UNITS = {"888000001": {"location": "1500 CHESTNUT ST", "unit": "0601E"},
             "888000002": {"location": "2101-17 CHESTNUT ST", "unit": "316"},
             "888000003": {"location": "2101-17 CHESTNUT ST", "unit": "317"},
             "888000004": {"location": "100 PINE ST", "unit": "1"},
             "888000005": {"location": "100 PINE ST", "unit": "01"}}       # two records normalise to one unit

    def deed(self, doc, street, unit, price=300_000, date="2025-05-01", pc=1, opa=None):
        return {"doc": doc, "display_date": date + "T00:00:00Z", "street_address": street, "unit_num": unit,
                "price": price, "pc": pc, "opa": opa}

    def test_each_matching_rule_and_filter(self):
        deeds = [self.deed(1, "1500 CHESTNUT ST", "601-E"),                  # address + unit
                 self.deed(2, "2105 CHESTNUT ST", "316"),                    # number inside the building's range
                 self.deed(3, "9 ELSEWHERE AVE", None, opa="888000003"),    # the deed's parcel number
                 self.deed(4, "100 PINE ST", "1"),                           # two unit records: none
                 self.deed(5, "1500 CHESTNUT ST", "601E", price=9_999),      # nominal
                 self.deed(6, "1500 CHESTNUT ST", "601E", pc=2),             # several properties
                 self.deed(1, "1500 CHESTNUT ST", "601E", date="2025-06-01"),   # the same document again
                 self.deed(7, "1500 CHESTNUT ST", "601E", date="2025-06-15"),   # same unit and price within 90 days
                 self.deed(8, "1500 CHESTNUT ST", None),                     # no unit, no condo parcel
                 self.deed(9, "1500 CHESTNUT ST", "999")]                    # no such unit
        sales, rep = C.match_deeds(self.UNITS, deeds)
        self.assertEqual([(s["doc"], s["parcel"], s["how"]) for s in sales],
                         [("1", "888000001", "street address + unit"),
                          ("2", "888000002", "house number in building range + unit"),
                          ("3", "888000003", "parcel number on deed")])
        self.assertEqual(rep["drops"], {"address+unit matches several units": 1, "nominal price (under $10,000)": 1,
                                        "deed covers several properties": 1, "same document seen again": 1,
                                        "same unit, same price within 90 days (duplicate filing)": 1,
                                        "no unit and no condo parcel": 1, "no matching condo unit record": 1})


class FakeCondoClient:
    """Answers the condo harvest's four queries; `fail` names a table whose query raises."""

    def __init__(self, fail=None, year="2027"):
        self.fail, self.year, self.queries = fail, year, []
        self.stats = {"requests": 0}

    def get_json(self, url, params, headers=None):
        from engine.http import FetchError
        q = params["q"]
        self.queries.append(q)
        if self.fail and self.fail in q:
            raise FetchError("unreachable")
        if q.startswith("select max(year)"):
            return {"rows": [{"y": self.year}]}
        if "from rtt_summary" in q:
            return {"rows": [{"k": "1-1", "doc": 1, "display_date": "2026-05-01T00:00:00Z", "street_address": "1500 CHESTNUT ST",
                              "unit_num": "601E", "price": 300000, "pc": 1, "opa": None}]}
        if "from assessments" in q:
            return {"rows": [{"p": "888000001", "v": "2025:290000;2026:300000"}, {"p": "OTHER", "v": "2026:1"}]}
        return {"rows": [{"p": "888000001", "location": "1500 CHESTNUT ST", "unit": "0601E", "zip": "19102",
                          "bdesc": HIGH, "sqft": 900, "beds": 2, "baths": 1, "owner_1": "never kept"}]}


class HarvestTests(unittest.TestCase):
    def setUp(self):
        from engine.sources import Context
        from engine.store import Store
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(self.tmp.name)
        self.ctx = lambda client, state=None: Context(client=client, store=self.store, state=state if state is not None else {},
                                                      since="", full=False, today=dt.date(2026, 12, 2), log=lambda *_: None)

    def tearDown(self):
        self.tmp.cleanup()

    def report(self):
        return {"fetched": 0, "kept": 0, "new": 0, "updated": 0, "unchanged": 0, "rejected": {}, "skipped": None}

    def test_three_lookups_apart_from_the_house_sales(self):
        from engine.characteristics import CITIES
        job = [fn for name, _, fn in CITIES["philadelphia"]["jobs"] if name.startswith("Condo")][0]
        state, rep = {}, self.report()
        job(self.ctx(FakeCondoClient(), state), rep)
        self.assertEqual(self.store.read_lookup("philadelphia_condo_units")["888000001"]["bdesc"], HIGH)
        self.assertNotIn("owner_1", self.store.read_lookup("philadelphia_condo_units")["888000001"])
        self.assertEqual(self.store.read_lookup("philadelphia_condo_values"), {"888000001": {"key": "888000001", "mv": "2025:290000;2026:300000"}})
        self.assertEqual(self.store.read_lookup("philadelphia_condo_sales")["1"]["parcel"], "888000001")
        self.assertEqual(self.store.months("philadelphia"), [])                     # no house sale touched
        self.assertEqual((rep["kept"], state["condo_pulled"], state["condo_tax_year"]), (1, "2026-12-02", "2027"))
        rep2, client = self.report(), FakeCondoClient()
        job(self.ctx(client, state), rep2)                                         # fresh: skipped
        self.assertTrue(rep2["skipped"])
        self.assertEqual(len(client.queries), 1)
        rep3, client = self.report(), FakeCondoClient(year="2028")                 # a new tax year: pulled again
        job(self.ctx(client, state), rep3)
        self.assertIsNone(rep3["skipped"])

    def test_a_failed_pull_writes_nothing_and_never_raises_past_the_context_job(self):
        from engine import context
        for table in ("from rtt_summary", "from assessments", "building_code_description like"):
            with self.subTest(table=table):
                with self.assertRaises(Exception):
                    C.harvest(self.ctx(FakeCondoClient(fail=table)), self.report())
                self.assertEqual(self.store.read_lookup("philadelphia_condo_units"), {})
        # it runs among the context jobs, whose failures are reported and never stop the sales data or the build
        self.assertIn("harvest_condos", [fn.__name__ for _, _, fn in
                                         __import__("engine.characteristics", fromlist=["CITIES"]).CITIES["philadelphia"]["jobs"]])
        self.assertIn("characteristics.CITIES.get(city, {}).get(\"jobs\"", Path(context.__file__).read_text())

    def test_a_hostile_cursor_is_refused(self):
        class Paging(FakeCondoClient):
            def get_json(self, url, params, headers=None):
                if "from opa_properties_public where building_code" in params["q"]:
                    return {"rows": [{"p": "x' or '1'='1"}] * C.PAGE}
                return super().get_json(url, params, headers)
        from engine.http import FetchError
        with self.assertRaises(FetchError):
            C.harvest(self.ctx(Paging()), self.report())


class CondoCardTests(unittest.TestCase):
    """Condo listings on the cards: matched to exactly one unit, priced with the rule, or told why not."""
    setUp, tearDown = BuildTests.setUp, BuildTests.tearDown

    def build(self, listing_rows, parcels, lookups=None, client=None):
        write(self.root, "philadelphia/listings.json", {"asOf": "2026-11-24T00:00:00+00:00", "rows": listing_rows})
        write(self.root, "philadelphia/model-predictor.json", PREDICTOR)
        lookups = lookups or fixture()
        store = LookupStore(Path(self.root, "store"), lookups)
        doc = lc.build(self.root, "philadelphia", store, NOW, client=client or FakeCarto(parcels), log=self.fail)
        return doc, {c["url"]: c for c in doc["cards"]}

    def lookups_with(self, units):
        u, v, s = fixture()
        for p, (bdesc, value, extra) in units.items():
            u[p] = {"location": "", "unit": "", "zip": "19103", "bdesc": bdesc, "sqft": "900", "beds": "2", "baths": "1", **extra}
            v[p] = {"mv": f"2025:{value};2026:{value}"}
        return u, v, s

    def test_a_condo_listing_is_priced_with_its_range(self):
        lookups = self.lookups_with({"C1": (HIGH, 380_000, {}), "C2": (LOW, 150_000, {}), "C3": (LOW, 380_000, {"sqft": "1500"})})
        parcels = {"1500 CHESTNUT ST": [opa_row("C1", "1500 CHESTNUT ST", unit="0601E", zip_code="19102", bdesc=HIGH, lat=39.95, lng=-75.166),
                                        opa_row("C2", "1500 CHESTNUT ST", unit="0602E", zip_code="19102", bdesc=HIGH, lat=39.95, lng=-75.166),
                                        opa_row("C3", "1500 CHESTNUT ST", unit="0603E", zip_code="19102", bdesc=HIGH, lat=39.95, lng=-75.166)]}
        rows = [row("https://c/1", "1500 Chestnut St #601-E, Philadelphia, PA 19102", "2026-11-20", 400_000, type="Condo", zip="19102", sqft=900),
                row("https://c/2", "1500 Chestnut St #602E, Philadelphia, PA 19102", "2026-11-20", 160_000, type="Condo", zip="19102"),
                row("https://c/3", "1500 Chestnut St #603E, Philadelphia, PA 19102", "2026-11-20", 400_000, type="Condo", zip="19102", sqft=900),
                row("https://c/4", "1500 Chestnut St #601E, Philadelphia, PA 19102", "2026-11-20", 900_000, type="Condo", zip="19102"),
                # a publisher printing "Townhouse" for a unit the city records as a condo
                row("https://c/5", "1500 Chestnut St #601E, Philadelphia, PA 19102", "2026-11-20", 390_000, type="Townhouse", zip="19102")]
        doc, by = self.build(rows, parcels, lookups)
        e = by["https://c/1"]["estimate"]
        self.assertEqual((e["kind"], e["value"], e["cityValue"], e["taxYear"], e["adjustPct"], e["highRise"]),
                         ("condo", 380_000, 380_000, 2026, 0.0, True))
        self.assertEqual((e["low"], e["high"], e["position"], e["vsPct"]), (305_000, 455_000, "in", 5.3))
        self.assertNotIn("parts", e)                                               # no house-model drivers
        self.assertEqual(by["https://c/2"]["noEstimate"], "Condo estimate would fall below our tested range")
        self.assertEqual(e["ratio"], 1.0)
        r = by["https://c/3"]["estimate"]                                          # 900 sq ft listed, 1,500 recorded
        self.assertEqual((r["rough"], r["roughReason"], r["compare"]["differ"]), (True, lc.ROUGH["mismatch"], ["sqft"]))
        self.assertNotIn("low", r)
        self.assertEqual(by["https://c/4"]["noEstimate"], lc.NO_ESTIMATE["atypical"])   # asking over twice
        t = by["https://c/5"]["estimate"]
        self.assertEqual((t["kind"], t["value"], t["compare"]["differ"], t.get("rough")), ("condo", 380_000, ["type"], None))
        self.assertEqual(doc["summary"]["condo"]["estimates"], 3)
        self.assertEqual(doc["condo"]["status"], "ok")
        self.assertNotIn("walkForward", doc["condo"])

    def test_unit_matching_never_guesses(self):
        lookups = self.lookups_with({p: (LOW, 380_000, {}) for p in ("A1", "A2", "R1", "T1", "F1")})
        parcels = {
            "200 LOCUST ST": [opa_row("A1", "200 LOCUST ST", unit="1", zip_code="19106", bdesc=LOW),
                              opa_row("A2", "200 LOCUST ST", unit="2", zip_code="19106", bdesc=LOW)],
            "101-11 ARCH ST": [opa_row("R1", "101-11 ARCH ST", unit="2I", zip_code="19106", bdesc=LOW, lat=39.952, lng=-75.142)],
            "30 QUINCE CT": [opa_row("T1", "30 QUINCE CT", zip_code="19106", bdesc=LOW)],
            "300 FAR ST": [opa_row("F1", "300 FAR ST", unit="5", zip_code="19106", bdesc=LOW, lat=39.95, lng=-75.15)],
            "400 FLAT ST": [opa_row("H1", "400 FLAT ST", unit="5", zip_code="19106", bdesc="ROW CONV/APT 3 STY MAS")],
        }
        a = lambda u, addr, **kw: row(f"https://u/{u}", addr, "2026-11-20", 400_000, type="Condo", zip="19106", **kw)
        rows = [a(1, "200 Locust St #2, Philadelphia, PA 19106"),
                a(2, "200 Locust St, Philadelphia, PA 19106"),                    # no unit: never priced
                a(3, "200 Locust St #36-2, Philadelphia, PA 19106"),              # not unit 2
                a(4, "101 Arch St #2I, Philadelphia, PA 19106"),                  # the building's range of numbers
                a(5, "30 Quince Ct, Philadelphia, PA 19106"),                     # a lone unit record with no unit: still none
                a(6, "300 Far St #5, Philadelphia, PA 19106", lat=39.951, lon=-75.15),   # ~110 m from the parcel
                a(7, "400 Flat St #5, Philadelphia, PA 19106"),                   # a unit record, not a condo
                a(8, "9 Nowhere St #5, Philadelphia, PA 19106")]
        doc, by = self.build(rows, parcels, lookups)
        self.assertEqual(by["https://u/1"]["estimate"]["kind"], "condo")
        self.assertEqual(by["https://u/2"]["noEstimate"], "Listing gives no unit number")
        self.assertEqual(by["https://u/3"]["noEstimate"], lc.NO_ESTIMATE["no_unit"])
        self.assertEqual(by["https://u/4"]["estimate"]["kind"], "condo")
        self.assertEqual(by["https://u/5"]["noEstimate"], "Listing gives no unit number")
        self.assertEqual(by["https://u/6"]["noEstimate"], lc.NO_ESTIMATE["no_record"])
        self.assertEqual(by["https://u/7"]["noEstimate"], "City record is not a condo unit")
        self.assertEqual(by["https://u/8"]["noEstimate"], lc.NO_ESTIMATE["no_record"])
        self.assertNotEqual(lc.NO_ESTIMATE["condo_no_unit"], lc.NO_ESTIMATE["no_unit"])

    def test_stale_data_and_missing_values_say_so(self):
        parcels = {"1500 CHESTNUT ST": [opa_row("C1", "1500 CHESTNUT ST", unit="1", zip_code="19102", bdesc=HIGH)]}
        rows = [row("https://c/1", "1500 Chestnut St #1, Philadelphia, PA 19102", "2026-11-20", 400_000, type="Condo", zip="19102")]
        u, v, s = fixture(last=(2026, 1))
        u["C1"] = dict(u["P2025010000"])
        v["C1"] = {"mv": "2026:380000"}
        doc, by = self.build(rows, parcels, (u, v, s))
        self.assertEqual(by["https://c/1"]["noEstimate"], "Condo sales data too old to estimate")
        self.assertEqual(doc["condo"]["status"], "stale")
        u, v, s = fixture()
        u["C1"] = dict(u["P2025010000"])
        v["C1"] = {"mv": "2025:380000"}
        doc, by = self.build(rows, parcels, (u, v, s))
        self.assertEqual(by["https://c/1"]["noEstimate"], "No city value for this condo unit")

    def test_without_condo_data_nothing_changes(self):
        """No condo lookups (never harvested, or a failed first pull): condo listings are not even looked up, as
        before, and say "Condos are not estimated"."""
        rows = [row("https://c/1", "1500 Chestnut St #1, Philadelphia, PA 19125", "2026-11-20", 400_000, type="Condo", zip="19125",
                    lat=39.97, lon=-75.13)]                       # a pin of its own: nothing to look up for one
        client = FakeCarto({})
        doc, by = self.build(rows, {}, ({}, {}, {}), client=client)
        self.assertEqual(by["https://c/1"]["noEstimate"], "Condos are not estimated")
        self.assertNotIn("CHESTNUT", " ".join(client.queries))
        self.assertNotIn("condo", doc)
        self.assertNotIn("condo", doc["summary"])

    def test_reasons_are_short_and_name_no_number(self):
        for k in ("condo_no_unit", "not_condo", "condo_low", "condo_value", "condo_stale", "condo_few"):
            self.assertLessEqual(len(lc.NO_ESTIMATE[k].split()), 8, k)
            self.assertNotRegex(lc.NO_ESTIMATE[k], r"\d")


class ModelSectionTests(unittest.TestCase):
    def test_the_condo_section_is_added_beside_unchanged_house_figures(self):
        """write_city with and without condo lookups: every file identical but model.json's added "condo"."""
        fake = ({"modelled": 1, "latestSale": "2026-10-01", "backtest": {"methods": [], "byBand": [], "saleRanges": None},
                 "seconds": 0.0}, {"rows": []})
        real = model.analyse
        model.analyse = lambda *a, extras=None, **k: (extras.update(predictor={"intercept": 1.0}) or (json.loads(json.dumps(fake[0])), fake[1]))
        try:
            outs = []
            for lookups in (({}, {}, {}), fixture()):
                with tempfile.TemporaryDirectory() as out:
                    store = LookupStore("/nonexistent", lookups, {"P1": {"sqft": "1000"}})
                    model.write_city(store, "philadelphia", [], out, "2026-10", log=lambda *_: None)
                    outs.append({f: json.loads(Path(out, "philadelphia", f).read_text())
                                 for f in ("model.json", "model-residuals.json", "model-predictor.json")})
        finally:
            model.analyse = real
        without, with_ = outs
        self.assertNotIn("condo", without["model.json"])
        cs = with_["model.json"].pop("condo")
        self.assertEqual(with_, without)
        self.assertEqual((cs["basis"], cs["minEstimate"], len(cs["walkForward"]["years"])),
                         ("City's assessed value, adjusted to recent condo sales", 200_000, 4))


if __name__ == "__main__":
    unittest.main()
