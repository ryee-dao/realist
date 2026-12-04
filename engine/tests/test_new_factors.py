"""Context factors for San Francisco and Alameda County: the incident readers, the town catchments, the ZIP placement,
the year-matched rent and the area names. Every fixture here is hand-made."""
import json
import os
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from engine import analytics, context, rents
from engine.cities import CITIES
from engine.sources import alameda, alameda_incidents as inc
from engine.store import Store

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tools import alameda_area_names as names  # noqa: E402


def square(name, x0, y0, x1, y1, key="BASENAME"):
    return {"type": "Feature", "properties": {key: name},
            "geometry": {"type": "Polygon", "coordinates": [[[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]]}}


class StubClient:
    """Answers get_json from a list of canned pages, recording each call."""
    def __init__(self, pages):
        self.pages, self.calls = list(pages), []
        self.robots_done = {"data.oaklandca.gov", "services7.arcgis.com"}

    def get_json(self, url, params):
        self.calls.append((url, dict(params)))
        return self.pages.pop(0)


class SanFranciscoIncidentTests(unittest.TestCase):
    def test_each_incident_once_under_its_most_serious_offence(self):
        q = context.dedupe_query(context.CRIME["san-francisco"], "2025-01-01", "2026-01-01", 200, 50000, 0)
        inner, outer = q.split(" |> ")
        self.assertIn("group by incident_number", inner)            # one row per incident
        # an initial report's offence flags 2, a supplement-only one 1; the incident is classed on its initial reports
        # when they carry a counted offence (src 2), else on its supplements (src 1)
        self.assertIn("(report_type_code in ('II', 'VI')) and (incident_category = 'Rape'), 2, incident_category = 'Rape', 1", inner)
        self.assertIn(" as src", inner)
        self.assertNotIn("and report_type_code in", inner.split(" where ")[1])   # supplements are read too
        self.assertIn("latitude is not null", inner)
        # the offence is the first flag set, in the hierarchy's order: violent before property
        order = [k for k, _ in context.CRIME["san-francisco"]["offences"]]
        self.assertEqual(order[:4], context.CRIME["san-francisco"]["violent"])
        self.assertLess(outer.index("o_homicide >= src"), outer.index("o_larceny >= src"))
        self.assertEqual(context.cell_of(context.CRIME["san-francisco"]), 1000)    # ~100 m cells (small neighbourhoods)
        self.assertIn("count(*) as n group by la, lo, o, k", outer)
        self.assertIn("limit 50000 offset 0", outer)

    def test_recovered_out_of_town_vehicles_are_not_thefts(self):
        cond = dict(context.SF_OFFENCES)["vehicle_theft"]
        self.assertIn("!= 'Vehicle, Recovered, Stolen outside SF'", cond)
        self.assertNotIn("Battery", " ".join(c for _, c in context.SF_OFFENCES))   # simple assault is not counted


class MultiDepartmentTests(unittest.TestCase):
    def test_one_window_ends_at_the_earliest_department_less_its_lag(self):
        spec = {"kind": "multi", "agencies": [
            {"latest": lambda c: "2026-11-30T17:00:00", "lag": 3},     # complete November, less 3 months: August
            {"latest": lambda c: "2026-11-29", "lag": 0}]}             # November incomplete: October
        self.assertEqual(context._max_date(None, spec), "2026-08-31")
        self.assertEqual(context.windows("2026-08-31")["cur"], ("2025-09-01", "2026-09-01"))

    def test_alameda_counts_property_only_in_two_towns(self):
        spec = context.CRIME["alameda"]
        self.assertEqual(spec["violent"], [])
        self.assertEqual(spec["covers"], ["Oakland", "Berkeley"])
        self.assertEqual(analytics.PROPERTY_FLOOR["alameda"], 20)     # the frozen rule on the corrected areas, 2026-12-03


class OaklandTests(unittest.TestCase):
    def row(self, case, ct, desc="", lon=-122.27, lat=37.80):
        return {"casenumber": case, "crimetype": ct, "description": desc,
                "location": {"type": "Point", "coordinates": [lon, lat]}}

    def test_a_case_counts_once_and_a_violent_case_is_not_property(self):
        page = [self.row("1", "PETTY THEFT"), self.row("1", "GRAND THEFT"),        # one case, two charges
                self.row("2", "ROBBERY"), self.row("2", "PETTY THEFT"),             # violent wins: not property
                self.row("3", "HOMICIDE", "SC UNEXPLAINED DEATH"),                  # a death investigation: nothing
                self.row("4", "BURG - AUTO"), self.row("5", "VANDALISM")]
        cells = inc.oakland_cells(StubClient([page]), {}, "2025-01-01", "2026-01-01", 1000)
        got = Counter()
        for c in cells:
            got[(c["o"], c["k"])] += c["n"]
        self.assertEqual(got, Counter({("larceny", "theft_other"): 1, ("larceny", "from_vehicle"): 1}))
        self.assertTrue(inc.oak_violent("HOMICIDE", "MURDER"))
        self.assertFalse(inc.oak_violent("HOMICIDE", "SC UNEXPLAINED DEATH"))

    def test_no_address_is_requested(self):
        client = StubClient([[]])
        inc.oakland_cases(client, "2025-01-01", "2026-01-01")
        self.assertNotIn("address", client.calls[0][1]["$select"])


class BerkeleyTests(unittest.TestCase):
    def test_withheld_locations_are_not_placed_and_full_address_is_never_asked(self):
        feats = [{"attributes": {"Case_Number": "A", "Incident_Type": "Burglary Residential", "Statute": "PC 459", "lat": 37.87, "lon": -122.27}},
                 {"attributes": {"Case_Number": "B", "Incident_Type": "Theft from Auto", "Statute": "PC 487", "lat": -361, "lon": -361}},
                 {"attributes": {"Case_Number": "C", "Incident_Type": "Theft Felony (over $950)", "Statute": "PC 211", "lat": 37.87, "lon": -122.27}}]
        client = StubClient([{"features": feats}])
        with patch("engine.http.arcgis_json", lambda c, url, params: c.get_json(url, params)):
            cells = inc.berkeley_cells(client, {}, "2025-01-01", "2026-01-01", 1000)
        self.assertNotIn("Full_Address", client.calls[0][1]["outFields"])
        self.assertEqual([(c["o"], c["k"], c["n"]) for c in cells], [("burglary", "burglary_home", 1)])   # B unplaced, C a robbery

    def test_aggravated_assault_statutes(self):
        self.assertTrue(inc.bk_violent_statute("PC 245(A)(1)", "ADW NOT FIREARM"))
        self.assertFalse(inc.bk_violent_statute("PC 242", "BATTERY - SIMPLE"))
        self.assertTrue(inc.bk_violent_statute("PC 243(D)", "BATTERY W/SERIOUS INJURY - SIMPLE"))   # always aggravated

    def test_pacific_midnight(self):
        self.assertEqual(inc._ts("2025-01-01"), "2025-01-01 08:00:00")
        self.assertEqual(inc._ts("2025-07-01"), "2025-07-01 07:00:00")


class TownCatchmentTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.store = Store(self.dir.name)
        os.makedirs(os.path.join(self.dir.name, "_lookups"))
        with open(analytics.places_path(self.store, "alameda"), "w") as f:
            json.dump({"type": "FeatureCollection", "features": [square("Oakland", 0, 0, 1, 1), square("Piedmont", 1, 0, 2, 1)]}, f)

    def test_a_point_counts_only_in_its_own_town(self):
        areas = [{"key": "Oakland 94611|"}, {"key": "Piedmont|"}, {"key": "San Lorenzo|"}]
        geo = {"Oakland 94611|": {"centre": (0.5, 0.2), "radius": 1}, "Piedmont|": {"centre": (0.5, 1.9), "radius": 1},
               "San Lorenzo|": {"centre": (5.0, 5.0), "radius": 0.6}}
        catch = analytics.make_catchment(self.store, "alameda", areas, geo)
        self.assertEqual(catch.kind, "places")
        self.assertEqual(catch((0.5, 0.95)), "Oakland 94611|")       # nearer Piedmont's centre, but inside Oakland
        self.assertEqual(catch((0.5, 1.05)), "Piedmont|")
        self.assertIsNone(catch((3.0, 3.0)))                         # unincorporated, far from any unincorporated area
        self.assertEqual(catch((5.0, 5.001)), "San Lorenzo|")

    def test_only_covered_towns_get_incident_figures(self):
        covered = analytics.incident_cover("alameda")
        self.assertTrue(covered("Oakland 94611|"))
        self.assertTrue(covered("Berkeley 94702|"))
        self.assertFalse(covered("Piedmont|"))
        self.assertFalse(covered("Castro Valley 94546|"))
        self.assertTrue(analytics.incident_cover("philadelphia")("Anything|"))


class ZipPlacementTests(unittest.TestCase):
    def test_sales_without_a_zip_get_the_outline_they_fall_in(self):
        with tempfile.TemporaryDirectory() as d:
            store = Store(d)
            os.makedirs(os.path.join(d, "_lookups"))
            with open(context.zip_outline_path(store, "san-francisco"), "w") as f:
                json.dump({"features": [square("94110", 0, 0, 1, 1, "zip_code")]}, f)
            rows = [{"zip": "", "lat": 0.5, "lon": 0.5, "parcel": "p1"}, {"zip": "", "lat": 5.0, "lon": 5.0, "parcel": "p2"},
                    {"zip": "94122", "lat": 0.5, "lon": 0.5, "parcel": "p3"}, {"zip": "", "lat": None, "lon": None, "parcel": "p4"}]
            analytics.place_zips(store, "san-francisco", CITIES["san-francisco"], rows)
            self.assertEqual([r["zip"] for r in rows], ["94110", "", "94122", ""])
            self.assertEqual(store.read_lookup("san-francisco_zip")["p1"]["zip"], "94110")   # cached per parcel


class YearRentTests(unittest.TestCase):
    ZORI = {"94110": {"rent": "5000", "annual": "2023:3500;2024:3600;2025:3900"},
            "94122": {"rent": "4200", "annual": "2024:3000"}}

    def test_a_past_years_rent_for_a_past_years_prices(self):
        self.assertEqual(rents.asking_in({"94110": 3, "94122": 1}, self.ZORI, 2024), round((3600 * 3 + 3000) / 4))
        self.assertIsNone(rents.asking_in({"94110": 1, "99999": 3}, self.ZORI, 2024))        # under half covered
        self.assertAlmostEqual(rents.year_factor({"94110": 1}, self.ZORI, 2023, 2024), 3600 / 3500)

    def test_the_price_year_is_one_calendar_year_or_none(self):
        cfg = {"yield_rent_year": "price"}
        self.assertEqual(analytics.price_year(cfg, [{"month": "2024-01"}, {"month": "2024-12"}]), 2024)
        self.assertIsNone(analytics.price_year(cfg, [{"month": "2024-06"}, {"month": "2025-05"}]))
        self.assertIsNone(analytics.price_year({}, [{"month": "2024-01"}]))
        self.assertTrue(CITIES["san-francisco"]["rent_yield"] and CITIES["alameda"]["rent_yield"])


class AreaNameTests(unittest.TestCase):
    def test_one_name_two_names_or_the_plain_label(self):
        self.assertEqual(names.choose([("Rockridge", 0.57), ("Shafter", 0.15)]), ["Rockridge"])
        self.assertEqual(names.choose([("Bushrod", 0.37), ("Temescal", 0.21)]), ["Bushrod", "Temescal"])
        self.assertEqual(names.choose([("A", 0.24), ("B", 0.14)]), [])          # two hold too little together
        self.assertEqual(names.choose([("A", 0.30), ("B", 0.18)]), [])          # under half together: plain label
        self.assertEqual(names.choose([("A", 0.30), ("B", 0.20)]), ["A", "B"])  # exactly half is enough
        self.assertEqual(names.choose([("A", 0.40), ("B", 0.12)]), [])          # the second too small to name
        self.assertEqual(names.merged("Upper Rockridge", {"Rockridge", "Upper Rockridge"}), "Rockridge")
        self.assertEqual(names.merged("Upper Diamond", {"Upper Diamond", "Dimond"}), "Upper Diamond")
        self.assertEqual(names.merged("Berekley Hills", set()), "Berkeley Hills")

    def locator(self, *squares):
        d = tempfile.mkdtemp()
        path = os.path.join(d, "outlines.geojson")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"type": "FeatureCollection", "features": [square(*s, key="Name") for s in squares]}, f)
        return names.Locator(path, "Name")

    def test_a_sales_heavy_corner_does_not_win_the_name(self):
        loc = self.locator(("Corner", 0, 0, 0.002, 0.01), ("Wide", 0.002, 0, 0.05, 0.01))
        # 30 homes on one block of Corner (a busy condo block), one home on each of 10 blocks of Wide
        pts = [(0.0011, 0.0011 + i * 1e-6) for i in range(30)] + [(0.0011, 0.004 + i * 0.003) for i in range(10)]
        out = names.name_areas({"Oakland 94600": pts}, {"Oakland": loc})["Oakland 94600"]
        self.assertEqual(out["name"], "Wide")                     # by homes counted one each, Corner would hold 75%
        self.assertEqual(out["parts"], [["Wide", 91], ["Corner", 9]])
        self.assertEqual(out["located"], 40)

    def test_a_repeated_name_stays_only_on_the_area_holding_most_of_it(self):
        loc = self.locator(("Same", 0, 0, 0.05, 0.01))
        pts = lambda n, lat: [(lat, 0.002 + i * 0.003) for i in range(n)]   # noqa: E731
        out = names.name_areas({"Oakland 94601": pts(8, 0.0011), "Oakland 94602": pts(3, 0.0051)}, {"Oakland": loc})
        self.assertEqual(out["Oakland 94601"]["name"], "Same")
        self.assertIsNone(out["Oakland 94602"]["name"])
        self.assertTrue(out["Oakland 94602"]["clash"])
        # across towns too; losing one part of a two-part name loses the name; an exact tie names neither
        kept = names.unique({"Berkeley 94705": (["Elmwood", "Claremont"], {"Elmwood": 5, "Claremont": 3}),
                             "Oakland 94705": (["Claremont"], {"Claremont": 4})})
        self.assertEqual(kept, {"Berkeley 94705": [], "Oakland 94705": ["Claremont"]})
        self.assertEqual(names.unique({"A": (["X"], {"X": 2}), "B": (["X"], {"X": 2})}), {"A": [], "B": []})

    def test_under_half_keeps_the_plain_label(self):
        loc = self.locator(*[(n, 0, i * 0.002, 0.05, (i + 1) * 0.002) for i, n in enumerate("ABCDE")])
        row = lambda n, lat: [(lat, 0.002 + i * 0.003) for i in range(n)]   # noqa: E731
        pts = row(5, 0.0011) + row(4, 0.0031) + row(4, 0.0051) + row(4, 0.0071) + row(3, 0.0091)
        out = names.name_areas({"Oakland 94603": pts}, {"Oakland": loc})
        self.assertEqual(out["Oakland 94603"]["parts"][:2], [["A", 25], ["B", 20]])
        self.assertIsNone(out["Oakland 94603"]["name"])            # 25% + 20% passed the old 40% rule, not half
        self.assertNotIn("clash", out["Oakland 94603"])

    def test_compass_and_edge_labels(self):
        self.assertEqual(names.compass_labels("Dublin", {"Dublin 94568": (37.7, -121.9)}), {"Dublin 94568": "Dublin"})
        # two: the compass point between their centres (north-south here: 3 km apart north-south, 0.4 km east-west)
        self.assertEqual(names.compass_labels("Livermore", {"L 94550": (37.674, -121.762), "L 94551": (37.701, -121.766)}),
                         {"L 94550": "South Livermore", "L 94551": "North Livermore"})
        # about as far apart both ways: the diagonal
        self.assertEqual(names.compass_labels("Pleasanton", {"P 94566": (37.662, -121.870), "P 94588": (37.684, -121.899)}),
                         {"P 94566": "Southeast Pleasanton", "P 94588": "Northwest Pleasanton"})
        # three: in order along the axis they spread furthest on
        self.assertEqual(names.compass_labels("Castro Valley", {"a": (37.702, -122.080), "b": (37.706, -122.038),
                                                                "c": (37.705, -122.110)}),
                         {"a": "Central Castro Valley", "b": "East Castro Valley", "c": "West Castro Valley"})
        with self.assertRaises(ValueError):
            names.compass_labels("T", {k: (37.7 + i / 100, -122) for i, k in enumerate("abcd")})
        # slivers: their point from the town's centre; a second on the same point is the farther "Far" one
        self.assertEqual(names.edge_labels("Castro Valley", (37.70, -122.08), {"x": (37.68, -122.06), "y": (37.66, -122.04),
                                                                               "z": (37.72, -122.08)}),
                         {"x": "Southeast edge of Castro Valley", "y": "Far southeast edge of Castro Valley",
                          "z": "North edge of Castro Valley"})
        self.assertEqual(names.clean("Northgate/Waverly"), "Northgate-Waverly")
        self.assertEqual(names.clean("Upper Diamond"), "Upper Dimond")

    def test_every_area_gets_a_name_without_its_zip(self):
        loc = self.locator(("A", 0, 0, 0.01, 0.01), ("B", 0.01, 0, 0.02, 0.01), ("C", 0.02, 0, 0.03, 0.01),
                           ("Fremont", 0.03, 0, 0.04, 0.01), ("D", 0.04, 0, 0.05, 0.01))
        col = lambda n, lon: [(0.0005 + i * 0.0011, lon) for i in range(n)]   # noqa: E731
        pts = {"Oakland 94601": col(8, 0.005),                                     # all A: the majority name
               # A 30%, Fremont 30%, B 20%, D 20%: no majority name (A is 94601's), Fremont is a town: B and D
               "Oakland 94602": col(3, 0.007) + col(3, 0.035) + col(2, 0.015) + col(2, 0.045),
               "Oakland 94604": col(2, 0.038),                                     # only Fremont: used, as nothing else
               "Oakland 94603": [(0.05, 0.02), (0.0511, 0.02)],                    # outside every outline: an edge
               "Dublin 94568": [(0.3, 0.3), (0.31, 0.3)],                          # a town's only area
               "Livermore 94550": [(0.3, 0.6)], "Livermore 94551": [(0.35, 0.6)]}  # no outlines: compass
        out = names.label_areas(pts, {"Oakland": loc})
        self.assertEqual({a: (v["label"], v["rule"]) for a, v in out.items()},
                         {"Oakland 94601": ("A · Oakland", "majority"), "Oakland 94602": ("B & D · Oakland", "largest"),
                          "Oakland 94604": ("Fremont · Oakland", "largest"), "Oakland 94603": ("North edge of Oakland", "edge"),
                          "Dublin 94568": ("Dublin", "town"), "Livermore 94550": ("South Livermore", "compass"),
                          "Livermore 94551": ("North Livermore", "compass")})
        self.assertEqual(out["Oakland 94602"]["named"], ["B", "D"])
        self.assertEqual(out["Oakland 94602"]["parts"], [["A", 30], ["Fremont", 30], ["B", 20], ["D", 20]])
        self.assertNotIn("parts", out["Dublin 94568"])

    def test_shown_names_keep_the_keys_and_are_unique(self):
        shown = alameda.area_names()
        self.assertEqual(shown.get("Oakland 94618"), "Rockridge · Oakland")
        self.assertEqual(shown.get("Dublin 94568"), "Dublin")
        self.assertEqual(len(set(shown.values())), len(shown))
        for key, name in shown.items():
            self.assertNotRegex(name, r"\b9\d{4}\b", key)              # no shown name holds a ZIP code
        doc = alameda._names_doc()["areas"]
        parts = [p for v in doc.values() for p in v.get("named", [])]
        self.assertEqual(len(set(parts)), len(parts))               # no neighbourhood names two areas
        self.assertEqual(set(alameda.area_name_parts()), {k for k, v in doc.items() if v.get("named")})
        self.assertEqual(alameda.area_town("Castro Valley 94546|"), "Castro Valley")
        self.assertEqual(alameda.area_town("San Lorenzo|"), "San Lorenzo")
        for src in alameda.name_sources():
            self.assertIn("licence", src)


if __name__ == "__main__":
    unittest.main()
