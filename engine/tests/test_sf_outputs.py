"""San Francisco's site files (engine/analytics.py, engine/area_trends.py): counts that are not market volume and a
provisional newest sale year.

Hand-made sales only: two neighbourhoods, three home types, 2019-2024, more sales in 2024 than in 2023."""
import csv
import datetime as dt
import gzip
import json
import os
import tempfile
import unittest
from unittest import mock

from engine import analytics
from engine.cities import CITIES
from engine.schema import CONDO, MULTI, ROLL_PRICE, SINGLE, Normalizer
from engine.store import Store

CITY = "san-francisco"
TYPES = (SINGLE, CONDO, MULTI)


def fixture_rows():
    norm, rows = Normalizer(dt.date(2026, 12, 2)), []
    for year in range(2019, 2025):
        per_month = 4 if year == 2024 else 3
        for month in range(1, 13):
            for a, area in enumerate(("Mission", "Noe Valley")):
                for t, kind in enumerate(TYPES):
                    for k in range(per_month):
                        price = 900_000 + (year - 2019) * 40_000 + t * 300_000 + a * 50_000 + k * 10_000 + month * 1_000
                        rows.append(norm.sale(
                            id=f"{year}{month}{a}{t}{k}", date=f"{year}-{month:02d}-{10 + k:02d}", price=price, type=kind,
                            address=f"{100 + k} Valencia St", area=area, sqft=1200, lat=37.76, lon=-122.42,
                            parcel=f"{year}{month}{a}{t}{k}", price_source=ROLL_PRICE))
    return rows


class OutputTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        store = Store(os.path.join(cls.tmp.name, "store"))
        store.upsert(CITY, fixture_rows())
        cls.out = os.path.join(cls.tmp.name, "out")
        cls.facts = analytics.build_city(store, CITY, cls.out)
        # the same sales for a city whose counts are market volume and whose newest year is complete
        plain = {k: v for k, v in CITIES[CITY].items() if k not in ("counts_not_volume", "provisional_newest_year")}
        cls.plain_out = os.path.join(cls.tmp.name, "plain")
        with mock.patch.dict(CITIES, {CITY: plain}):
            cls.plain_facts = analytics.build_city(store, CITY, cls.plain_out)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def read(self, name, out=None):
        with open(os.path.join(out or self.out, CITY, name)) as f:
            return json.load(f)

    def area_csv(self, out):
        with gzip.open(os.path.join(out, CITY, "areas.csv.gz"), "rt") as f:
            return list(csv.DictReader(f))


class CountChangeTests(OutputTests):
    def test_no_change_in_the_number_of_sales_is_published(self):
        overview, areas = self.read("overview.json"), self.read("areas.json")
        self.assertTrue(all(t["kpi"]["salesYoY"] is None for t in overview["types"].values()))
        self.assertIsNone(self.facts["kpi"]["salesYoY"])
        self.assertTrue(areas["areas"] and all(a["salesYoY"] is None for a in areas["areas"]))
        series = self.read("area-series.json")["areas"]
        self.assertTrue(all(s["kpi"]["salesYoY"] is None and s["count"] == [] for s in series.values()))
        sold = self.read("sold.json")["areas"]
        self.assertTrue(all(s["pace"] is None and s["salesChange"] is None for s in sold))

    def test_the_same_sales_elsewhere_do_publish_it(self):
        # control: without the city's flags the fixture's 2024 rise in sales shows
        overview = self.read("overview.json", self.plain_out)
        self.assertEqual(overview["types"]["All homes"]["kpi"]["salesYoY"], 33.3)
        self.assertTrue(all(a["salesYoY"] == 33.3 for a in self.read("areas.json", self.plain_out)["areas"]))
        self.assertTrue(any(s["pace"] for s in self.read("sold.json", self.plain_out)["areas"]))

    def test_price_levels_and_their_changes_stay(self):
        kpi = self.read("overview.json")["types"]["All homes"]["kpi"]
        self.assertIsNotNone(kpi["median12"])
        self.assertIsNotNone(kpi["median12YoY"])
        self.assertTrue(all(a["medianYoY"] is not None for a in self.read("areas.json")["areas"]))


class ProvisionalYearTests(OutputTests):
    def test_marked_in_every_file_with_the_price_note(self):
        self.assertEqual(self.facts["provisionalYear"], 2024)
        for name in ("overview.json", "areas.json", "sales.json", "area-series.json", "sold.json", "query.json", "grid.json"):
            meta = self.read(name)
            self.assertEqual((meta["provisionalYear"], meta["priceSource"]), (2024, "tax roll"), name)
            self.assertIn("estimated from San Francisco tax-roll", meta["priceNote"], name)
        self.assertNotIn("provisionalYear", self.read("areas.json", self.plain_out))

    def test_multi_family_medians_withheld_for_the_year(self):
        overview = self.read("overview.json")
        multi, months = overview["types"][MULTI], overview["months"]
        for i, m in enumerate(months):
            for k in ("median", "p25", "p75", "ppsf"):
                if m >= "2024":
                    self.assertIsNone(multi["series"][k][i], (m, k))
                else:
                    self.assertIsNotNone(multi["series"][k][i], (m, k))
        self.assertTrue(all(multi["kpi"][k] is None for k in ("median", "median12", "ppsf12", "median12YoY")))
        self.assertEqual(sum(multi["hist"]["counts"]), 0)
        self.assertEqual(multi["kpi"]["sales12"], 96)      # the type's citywide count stays
        # other types keep theirs; without the flag multi-family does too
        self.assertIsNotNone(overview["types"][CONDO]["kpi"]["median12"])
        self.assertIsNotNone(self.read("overview.json", self.plain_out)["types"][MULTI]["kpi"]["median12"])

    def test_area_level_counts_withheld_for_the_year(self):
        series = self.read("area-series.json")["areas"]
        self.assertTrue(all(s["kpi"]["sales12"] is None and s["kpi"]["salesBefore"] is None for s in series.values()))
        self.assertTrue(all(s["n"] is None and s["nBefore"] is None for s in self.read("sold.json")["areas"]))
        self.assertEqual({r["sales_12m"] for r in self.area_csv(self.out)}, {""})
        self.assertEqual({r["sales_12m"] for r in self.area_csv(self.plain_out)}, {"144"})
        # typical prices stay
        self.assertTrue(all(s["median"] is not None for s in self.read("sold.json")["areas"]))


if __name__ == "__main__":
    unittest.main()
