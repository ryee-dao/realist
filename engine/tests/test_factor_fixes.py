"""Factor fixes for the two newest places (2026-12-03): Alameda residents and incidents counted by ZIP outline within
their town, and thin rent-index series left out. Every fixture here is hand-made."""
import json
import os
import tempfile
import unittest

from engine import analytics, context
from engine.store import Store


def square(props, x0, y0, x1, y1):
    return {"type": "Feature", "properties": props,
            "geometry": {"type": "Polygon", "coordinates": [[[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]]}}


class ZipCatchmentTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.store = Store(self.dir.name)
        os.makedirs(os.path.join(self.dir.name, "_lookups"))
        # Oakland is x 0..2; Piedmont x 2..3. ZIP 94611 covers x 0..1 and part of Piedmont, 94610 x 1..3, 94613 a corner
        with open(analytics.places_path(self.store, "alameda"), "w") as f:
            json.dump({"type": "FeatureCollection", "features": [square({"BASENAME": "Oakland"}, 0, 0, 2, 1),
                                                                 square({"BASENAME": "Piedmont"}, 2, 0, 3, 1)]}, f)
        with open(analytics.zcta_path(self.store, "alameda"), "w") as f:
            json.dump({"type": "FeatureCollection", "features": [square({"ZCTA5": "94611"}, 0, 0.2, 1, 1),
                                                                 square({"ZCTA5": "94613"}, 0, 0, 1, 0.2),
                                                                 square({"ZCTA5": "94610"}, 1, 0, 3, 1)]}, f)
        self.areas = [{"key": "Oakland 94611|"}, {"key": "Oakland 94610|"}, {"key": "Piedmont|"}]
        # 94611's sales sit at its far corner, near 94610's: by nearest centre most of 94611 would count in 94610
        self.geo = {"Oakland 94611|": {"centre": (0.5, 0.95), "radius": 0.2},
                    "Oakland 94610|": {"centre": (0.5, 1.05), "radius": 0.2},
                    "Piedmont|": {"centre": (0.5, 2.5), "radius": 0.3}}

    def test_a_point_counts_in_its_zip_within_its_town(self):
        catch = analytics.make_catchment(self.store, "alameda", self.areas, self.geo)
        self.assertEqual(catch((0.5, 0.1 + 0.85)), "Oakland 94611|")
        self.assertEqual(catch((0.5, 0.2)), "Oakland 94611|")      # far from 94611's sales, still inside its ZIP
        self.assertEqual(catch((0.5, 1.9)), "Oakland 94610|")
        self.assertEqual(catch((0.5, 2.1)), "Piedmont|")            # in ZIP 94610 but in Piedmont: Piedmont's own area
        self.assertEqual(catch((0.1, 0.9)), "Oakland 94611|")      # ZIP 94613 has no area: the town's nearest area

    def test_without_zip_outlines_the_nearest_area_of_the_town(self):
        os.remove(analytics.zcta_path(self.store, "alameda"))
        catch = analytics.make_catchment(self.store, "alameda", self.areas, self.geo)
        self.assertEqual(catch.kind, "places")
        self.assertEqual(catch((0.5, 0.2)), "Oakland 94611|")
        self.assertEqual(catch((0.5, 1.02)), "Oakland 94610|")      # inside 94611's ZIP, nearer 94610's sales


class ThinRentTests(unittest.TestCase):
    RENTS = {"94502": {"rent": "5250", "rent_prev": "", "months": "2"},
             "94611": {"rent": "2992", "rent_prev": "2668", "months": "130"},
             "94605": {"rent": "2500", "rent_prev": "2400"},             # written before the count was kept
             "94619": {"rent": "2931", "rent_prev": ""}}

    def test_new_places_drop_series_under_a_year(self):
        for city in ("alameda", "san-francisco"):
            self.assertEqual(sorted(analytics.thick_rents(city, self.RENTS)), ["94605", "94611"])

    def test_norfolk_alone_needs_three_years(self):
        rents = {**self.RENTS, "23509": {"rent": "2025", "rent_prev": "1863", "months": "20"},
                 "23503": {"rent": "1637", "rent_prev": "1501", "months": "142"}}
        self.assertEqual(sorted(analytics.thick_rents("norfolk", rents)), ["23503", "94611"])
        for city in ("alameda", "san-francisco"):     # a 20-month series still passes their 12-month rule
            self.assertIn("23509", analytics.thick_rents(city, rents))
        for city in ("philadelphia", "nyc", "chicago"):
            self.assertIs(analytics.thick_rents(city, rents), rents)

    def test_other_cities_unchanged_even_without_a_month_count(self):
        # Philadelphia, New York and Chicago rent files carry no month count: their lookup passes through untouched
        legacy = {"19146": {"rent": "1900", "rent_prev": "1850"}, "19116": {"rent": "1500", "rent_prev": ""},
                  "10462": {"rent": "2100", "rent_prev": "2000", "months": ""}}
        for city in ("philadelphia", "nyc", "chicago"):
            self.assertIs(analytics.thick_rents(city, self.RENTS), self.RENTS)
            self.assertIs(analytics.thick_rents(city, legacy), legacy)

    def test_history_counts_the_unbroken_run_to_the_latest_month(self):
        self.assertEqual(context.history_months([1.0, None, 2.0, 3.0]), 2)
        self.assertEqual(context.history_months([1.0, 2.0, 3.0]), 3)
        self.assertEqual(context.history_months([None, None]), 0)


if __name__ == "__main__":
    unittest.main()
