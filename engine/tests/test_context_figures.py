"""Incident, rent and listing figures after the context audit (2026-11-26): official-outline catchments, the 1-year
incident change against the usual swing, rents that are never averaged where the two sources disagree, the ZIP-share
of an area's rent, and the price-cut share's floor."""
import datetime as dt
import json
import math
import os
import tempfile
import unittest

from engine import analytics, context, rents, stats
from engine.sources import Context
from engine.store import Store


class SwingTrendTests(unittest.TestCase):
    def test_the_raw_change_is_kept_whatever_the_judgement(self):
        self.assertEqual(stats.swing_trend(800, 1000, 0.14), ("flat", None))        # within the usual swing...
        self.assertEqual(stats.raw_change(800, 1000), -20.0)                         # ...but the change itself is shown
        self.assertEqual(stats.raw_change(1062, 1000), 6.2)
        self.assertIsNone(stats.raw_change(9, 30))                                  # under 10 on a side: too few to tell
        self.assertIsNone(stats.raw_change(30, 9))

    def test_a_change_shows_only_beyond_the_usual_swing(self):
        # usual swing 0.14 (about 14% a year beyond chance, Philadelphia's): a 25% fall on 2,000 incidents is beyond
        # it, 20% on 1,000 is not; with chance alone (0) both are
        self.assertEqual(stats.swing_trend(1500, 2000, 0.14), ("down", -25.0))
        self.assertEqual(stats.swing_trend(800, 1000, 0.14), ("flat", None))
        self.assertEqual(stats.swing_trend(800, 1000, 0.0), ("down", -20.0))
        self.assertEqual(stats.swing_trend(900, 1000, 0.14), ("flat", None))     # -10%: an ordinary year
        self.assertEqual(stats.swing_trend(900, 1000, 0.0)[0], "down")           # ...though not by chance alone
        # small areas need a bigger change (chance grows), large ones never go below the usual swing
        self.assertEqual(stats.swing_trend(60, 40, 0.14), ("flat", None))        # +50% on 40 incidents
        self.assertEqual(stats.swing_trend(80, 40, 0.14), ("up", 100.0))         # +100% on 40 incidents
        self.assertEqual(stats.swing_trend(17000, 20000, 0.14), ("flat", None))  # -15% on 20,000
        self.assertEqual(stats.swing_trend(17000, 20000, 0.0)[0], "down")
        self.assertEqual(stats.swing_trend(9, 30, 0.0), ("flat", None))          # under 10 on a side: never shown
        self.assertEqual(stats.swing_trend(100, 100, None), ("flat", None))

    def test_the_citys_change_is_taken_out(self):
        # an area falling with its city has not moved differently from it; one standing still while the city falls
        # 30% has, and what is shown is still its own change
        city = math.log(0.7)
        self.assertEqual(stats.swing_trend(700, 1000, 0.14), ("down", -30.0))
        self.assertEqual(stats.swing_trend(700, 1000, 0.14, city=city), ("flat", None))
        self.assertEqual(stats.swing_trend(1020, 1000, 0.14, city=city), ("up", 2.0))
        self.assertEqual(stats.swing_trend(1000, 1000, 0.14, city=city), ("flat", None))   # no change of its own to show

    def test_city_change_over_areas_with_enough_incidents(self):
        self.assertAlmostEqual(stats.city_change([(150, 100), (50, 100), (5, 100)]), math.log(200 / 200))
        self.assertAlmostEqual(stats.city_change([(300, 200), (100, 200)]), math.log(400 / 400))
        self.assertAlmostEqual(stats.city_change([(900, 1000), (90, 100)]), math.log(0.9))
        self.assertIsNone(stats.city_change([(5, 5)]))

    def test_bigger_swing_means_fewer_changes(self):
        pairs = [(c, 500) for c in range(300, 701, 10)]
        shown = lambda s: sum(stats.swing_trend(c, p, s)[0] != "flat" for c, p in pairs)   # noqa: E731
        self.assertGreater(shown(0.0), shown(0.1))
        self.assertGreater(shown(0.1), shown(0.2))


SQUARE = lambda name, x0, y0, x1, y1: {   # noqa: E731
    "type": "Feature", "properties": {"community": name},
    "geometry": {"type": "Polygon", "coordinates": [[[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]]}}


class CatchmentTests(unittest.TestCase):
    def test_outlines_decide_and_points_outside_count_nowhere(self):
        with tempfile.TemporaryDirectory() as d:
            store = Store(d)
            os.makedirs(os.path.join(d, "_lookups"))
            with open(store.boundary_path("chicago"), "w") as f:
                json.dump({"features": [SQUARE("AUSTIN", -87.80, 41.86, -87.74, 41.92), SQUARE("OHARE", -87.95, 41.95, -87.80, 42.02)]}, f)
            areas = [{"key": "Austin|"}, {"key": "Ohare|"}]
            geo = {"Austin|": {"centre": (41.89, -87.76), "radius": 3}, "Ohare|": {"centre": (41.98, -87.90), "radius": 2}}
            catch = analytics.make_catchment(store, "chicago", areas, geo)
            self.assertEqual(catch.kind, "outlines")
            self.assertEqual(catch((41.89, -87.77)), "Austin|")
            self.assertEqual(catch((41.99, -87.85)), "Ohare|")
            self.assertIsNone(catch((41.89, -87.79 - 0.02)))     # Oak Park, just over the city line: nearer Austin's centre
            nearest = analytics.make_catchment(store, "nyc", areas, geo)   # no outlines held for New York
            self.assertEqual(nearest.kind, "nearest")
            self.assertEqual(nearest((41.89, -87.79 - 0.02)), "Austin|")

    def test_outline_names_match_keys_whatever_the_case(self):
        self.assertEqual(analytics.outline_key("MCKINLEY PARK", ["Mckinley Park|", "Loop|"]), "Mckinley Park|")
        self.assertIsNone(analytics.outline_key("Nowhere", ["Loop|"]))


class RentTests(unittest.TestCase):
    paid = {"value": 1000, "reliable": True, "year": 2024}

    def test_agreeing_figures_are_averaged_where_allowed(self):
        self.assertEqual(rents.blend(1200, self.paid, 1.0)["basis"], "blend")
        b = rents.blend(1200, self.paid, 1.0, average=False)        # New York: never averaged
        self.assertEqual((b["rent"], b["basis"], b["low"], b["high"], b["paidToday"]), (1200, "asking", 1000, 1200, 1000))

    def test_disagreeing_figures_are_shown_side_by_side(self):
        b = rents.blend(1600, self.paid, 1.0)
        self.assertEqual((b["rent"], b["basis"], b["disagree"], b["low"], b["high"]), (1600, "asking", True, 1000, 1600))

    def test_zip_share(self):
        # the area sold 10 of its ZIP's 100 homes (weight 10) and 5 of 5 in another (weight 5)
        self.assertEqual(analytics.rent_zip_share({"A": 10, "B": 5}, {"A": 100, "B": 5}), round((10 / 15 * 0.1 + 5 / 15 * 1) * 100))
        self.assertIsNone(analytics.rent_zip_share({"A": 3}, {}))


class ListingFloorTests(unittest.TestCase):
    def rec(self, active):
        return {"month": "2026-10", "active": str(active), "active_prev": "", "new": "", "new_prev": "", "price": "", "price_prev": "",
                "cut": "0.3", "cut_prev": "0.2"}

    def test_price_cut_share_under_50_listings_is_shown_as_a_small_sample(self):
        f = analytics.listing_figures({"A": 1}, {"A": self.rec(49)})
        self.assertEqual(f["active"], 49)
        self.assertAlmostEqual(f["priceCutShare"], 30.0)
        self.assertIn("priceCutShare", f["thin"])
        g = analytics.listing_figures({"A": 1}, {"A": self.rec(50)})
        self.assertEqual(g["priceCutShare"], 30.0)
        self.assertNotIn("priceCutShare", g.get("thin", []))


class ListingCardGuardTests(unittest.TestCase):
    """The Neighborhoods "Homes for sale" card after its audit (2026-12-14): each figure rounded once, on the page, from
    the unrounded value; no change on a thin year-ago base; the newly listed share worked out from unrounded counts."""

    @staticmethod
    def rec(active, active_prev="", new="", cut="", cut_prev=""):
        return {"month": "2026-10", "active": str(active), "active_prev": str(active_prev), "new": str(new), "new_prev": "",
                "price": "", "price_prev": "", "cut": str(cut), "cut_prev": str(cut_prev)}

    def test_the_change_in_homes_for_sale_is_not_rounded_in_the_engine(self):
        f = analytics.listing_figures({"A": 1}, {"A": self.rec(1046, 1001.3)})    # (1046 / 1001.3 - 1) = 4.464%
        self.assertAlmostEqual(f["activeYoY"], (1046 / 1001.3 - 1) * 100)         # the page shows "Up 4%", never 5%
        self.assertEqual(f["active"], 1046)

    def test_the_price_cut_share_is_not_rounded_in_the_engine(self):
        f = analytics.listing_figures({"A": 1}, {"A": self.rec(60, cut="0.27459")})
        self.assertAlmostEqual(f["priceCutShare"], 27.459)                        # the page shows 27%, never 28%

    def test_change_on_a_year_ago_base_under_20_homes_is_a_small_sample(self):
        # Eastwick: its ZIPs held 15 homes for sale a year ago; the area is shown 25 now
        f = analytics.listing_figures({"A": 1}, {"A": self.rec(25, 15)})
        self.assertAlmostEqual(f["activeYoY"], (25 / 15 - 1) * 100)
        self.assertIn("activeYoY", f["thin"])
        g = analytics.listing_figures({"A": 1}, {"A": self.rec(25, 20)})
        self.assertAlmostEqual(g["activeYoY"], 25.0)
        self.assertNotIn("thin", g)

    def test_no_change_without_a_year_ago_count_or_on_a_zero_base(self):
        self.assertIsNone(analytics.listing_figures({"A": 1}, {"A": self.rec(25)})["activeYoY"])
        self.assertIsNone(analytics.listing_figures({"A": 1}, {"A": self.rec(25, 0)})["activeYoY"])

    def test_the_base_is_the_zips_own_count_not_the_shared_out_one(self):
        # the area has a tenth of its ZIP's sales: 4 of the ZIP's 40 homes a year ago are shared to it, but the base is 40
        f = analytics.listing_figures({"A": 1}, {"A": self.rec(50, 40)}, {"A": 10})
        self.assertAlmostEqual(f["activeYoY"], 25.0)
        g = analytics.listing_figures({"A": 10}, {"A": self.rec(50, 19)}, {"A": 10})
        self.assertIn("activeYoY", g["thin"])

    def test_newly_listed_share_from_unrounded_counts(self):
        # shared out: 100 * 0.13 = 13 for sale and 42.25 * 0.13 = 5.4925 newly listed, 5 shown; 5.4925 / 13 = 42.25%
        f = analytics.listing_figures({"A": 13}, {"A": self.rec(100, new="42.25")}, {"A": 100})
        self.assertEqual((f["active"], f["newListings"]), (13, 5))
        self.assertAlmostEqual(f["newShare"], 0.4225)                             # not 5 / 13 = 38%

    def test_newly_listed_share_only_over_zips_with_both_counts(self):
        # B has homes for sale but no newly listed figure: its 100 for sale stay in the count shown, not in the share
        f = analytics.listing_figures({"A": 8, "B": 2}, {"A": self.rec(100, new=30), "B": self.rec(100)})
        self.assertEqual((f["active"], f["newListings"]), (200, 30))
        self.assertAlmostEqual(f["newShare"], 0.3)                                # not 30 / 200 = 15%

    def test_newly_listed_share_under_10_homes_for_sale_is_a_small_sample_and_none_above_all_of_them(self):
        f = analytics.listing_figures({"A": 1}, {"A": self.rec(9, new=3)})
        self.assertAlmostEqual(f["newShare"], 3 / 9)
        self.assertIn("newShare", f["thin"])
        self.assertAlmostEqual(analytics.listing_figures({"A": 1}, {"A": self.rec(10, new=3)})["newShare"], 0.3)
        self.assertIsNone(analytics.listing_figures({"A": 1}, {"A": self.rec(10, new=11)})["newShare"])

    def test_the_price_cut_floor_counts_every_zip_for_sale_not_only_those_with_newly_listed(self):
        # A: 30 for sale with a newly listed count; B: 30 for sale without one. 60 for sale in all: not a small sample
        f = analytics.listing_figures({"A": 1, "B": 1}, {"A": self.rec(30, new=5, cut="0.2"), "B": self.rec(30, cut="0.2")})
        self.assertAlmostEqual(f["priceCutShare"], 20.0)
        self.assertNotIn("thin", f)
        self.assertIsNone(analytics.listing_figures({"A": 1}, {"A": self.rec(10)})["newShare"])

    def test_price_cut_minimum_on_the_unrounded_count(self):
        # 49.6 homes for sale shows as 50, but falls short of the 50-listing minimum: a small sample
        f = analytics.listing_figures({"A": 496}, {"A": self.rec(100, cut="0.3")}, {"A": 1000})
        self.assertEqual(f["active"], 50)
        self.assertEqual(f["thin"], ["priceCutShare"])

    def test_price_cut_change_without_50_listings_in_both_months_is_a_small_sample(self):
        f = analytics.listing_figures({"A": 1}, {"A": self.rec(60, 40, cut="0.3", cut_prev="0.2")})
        self.assertAlmostEqual(f["priceCutShare"], 30.0)
        self.assertEqual(f["priceCutShareYoY"], 10.0)
        self.assertEqual(f["thin"], ["priceCutShareYoY"])                         # 40 for sale a year ago
        g = analytics.listing_figures({"A": 1}, {"A": self.rec(40, 60, cut="0.3", cut_prev="0.2")})
        self.assertEqual(sorted(g["thin"]), ["priceCutShare", "priceCutShareYoY"])   # 40 for sale now
        g = analytics.listing_figures({"A": 1}, {"A": self.rec(60, 50, cut="0.3", cut_prev="0.2")})
        self.assertEqual(g["priceCutShareYoY"], 10.0)
        self.assertNotIn("thin", g)
        h = analytics.listing_figures({"A": 1}, {"A": self.rec(60, cut="0.3", cut_prev="0.2")})
        self.assertIsNone(h["priceCutShareYoY"])                                  # no year-ago count at all


class CrimeHarvestTests(unittest.TestCase):
    def run_harvest(self, city):
        asked = []

        class Client:
            stats = {"requests": 0}

            def get_json(self, url, params):
                q = params.get("$query") or params.get("q")
                if "max(" in q:
                    return [{"d": "2026-09-30T00:00:00"}] if "$query" in params else {"rows": [{"d": "2026-09-30"}]}
                start = q.split(">= '")[1][:10]
                asked.append(start)
                return [{"la": "40.7", "lo": "-73.9", "o": "ROBBERY", "n": "3"}, {"la": "40.7", "lo": "-73.9", "o": "BURGLARY", "n": "2"}] \
                    if q.startswith("select round") and "offset 0" in q and "qgea" not in url else []

        with tempfile.TemporaryDirectory() as d:
            store, state = Store(d), {}
            ctx = Context(client=Client(), store=store, state=state, since="", full=False, today=dt.date(2026, 11, 26))
            context.harvest_crime(ctx, city, {"fetched": 0, "kept": 0, "rejected": {}})
            return store.read_lookup(f"{city}_crime"), state, asked

    def test_new_york_change_ends_three_months_early(self):
        cells, state, asked = self.run_harvest("nyc")
        self.assertEqual((state["crime_through"], state["crime_change_through"]), ("2026-09", "2026-06"))
        self.assertEqual(sorted(set(asked)), ["2024-07-01", "2024-10-01", "2025-07-01", "2025-10-01"])
        c = cells["40.700,-73.900"]
        self.assertEqual((c["violent_cur"], c["property_cur"], c["change_cur"], c["change_prev"]), ("3", "2", "5", "5"))

    def test_a_future_incident_date_does_not_move_the_windows(self):
        # one record dated next year (a typo) must not slide the 12-month windows past the data
        class Client:
            stats = {"requests": 0}

            def get_json(self, url, params):
                q = params.get("$query") or params.get("q")
                return [{"d": "2027-03-15T00:00:00"}] if "max(" in q else []

        with tempfile.TemporaryDirectory() as d:
            state = {}
            ctx = Context(client=Client(), store=Store(d), state=state, since="", full=False, today=dt.date(2026, 11, 26))
            context.harvest_crime(ctx, "chicago", {"fetched": 0, "kept": 0, "rejected": {}})
        self.assertEqual(state["crime_through"], "2026-10")          # the last complete month before today

    def test_property_kinds_are_kept_beside_the_total(self):
        class Client:
            stats = {"requests": 0}

            def get_json(self, url, params):
                q = params.get("$query") or params.get("q")
                if "max(" in q:
                    return [{"d": "2026-10-31T00:00:00"}]
                if not ("offset 0" in q and "case(" in q):
                    return []
                return [{"la": "41.8", "lo": "-87.6", "o": "02", "k": "theft_other", "n": "4"},
                        {"la": "41.8", "lo": "-87.6", "o": "05", "k": "burglary_home", "n": "3"},
                        {"la": "41.8", "lo": "-87.6", "o": "06", "k": "retail", "n": "5"},
                        {"la": "41.8", "lo": "-87.6", "o": "06", "k": "something new", "n": "2"}]

        with tempfile.TemporaryDirectory() as d:
            store = Store(d)
            ctx = Context(client=Client(), store=store, state={}, since="", full=False, today=dt.date(2026, 11, 30))
            context.harvest_crime(ctx, "chicago", {"fetched": 0, "kept": 0, "rejected": {}})
            c = store.read_lookup("chicago_crime")["41.800,-87.600"]
        self.assertEqual(c["violent_cur"], "4")
        self.assertEqual((c["property_cur"], c["burglary_home_cur"], c["retail_cur"], c["theft_other_cur"]), ("10", "3", "5", "2"))
        self.assertEqual(sum(int(c[f"{k}_cur"]) for k in context.PROPERTY_KINDS), 10)

    def test_a_kind_a_city_cannot_tell_apart_is_blank(self):
        spec = context.CRIME["philadelphia"]
        self.assertNotIn("retail", context.kinds_held(spec))          # retail theft sits inside "Thefts"
        self.assertEqual(context.property_kind(spec, {"o": "Thefts", "k": "retail"}), "theft_other")
        self.assertIsNone(context.property_kind(spec, {"o": "Rape", "k": "theft_other"}))
        self.assertTrue(context.kind_case(spec).startswith("case when text_general_code = 'Burglary Residential' then 'burglary_home'"))
        self.assertTrue(context.kind_case(context.CRIME["nyc"]).startswith("case(ofns_desc = 'BURGLARY' and pd_desc like"))
        self.assertTrue(context.kind_case(context.CRIME["nyc"]).endswith(", true, 'theft_other')"))


class PropertyRateTests(unittest.TestCase):
    """Property incidents per 1,000 residents, graded in every city (worker weighting tested and dropped:
    analysis/property-v2/preregistration-k.md, addendum); the per-kind counts stay in the store only; the grade floor
    is a frozen constant per city."""

    def build(self, city, jobs=None, cells=None, groups=None):
        with tempfile.TemporaryDirectory() as d:
            store = Store(d)
            store.write_lookup(f"{city}_population", groups or {"g1": {"lat": 40.0, "lon": -75.0, "pop": 4000},
                                                                "g2": {"lat": 40.1, "lon": -75.1, "pop": 2000}}, ["lat", "lon", "pop"])
            cells = cells or {"40.000,-75.000": {"violent_cur": 40, "property_cur": 300, "violent_prev": 40, "property_prev": 300,
                                                 "change_cur": "", "change_prev": "", "burglary_home_cur": 20, "theft_other_cur": 280},
                              "40.100,-75.100": {"violent_cur": 10, "property_cur": 100, "violent_prev": 10, "property_prev": 100,
                                                 "change_cur": "", "change_prev": "", "burglary_home_cur": 4, "theft_other_cur": 96}}
            store.write_lookup(f"{city}_crime", cells, context.CRIME_COLUMNS)
            if jobs:
                store.write_lookup(f"{city}_jobs", jobs, context.JOBS_COLUMNS)
            areas = [{"key": k} for k in sorted({f"A{i}|" for i in range(len(groups))} if groups else {"A|", "B|"})]
            centres = {"A|": (40.0, -75.0), "B|": (40.1, -75.1)}
            if groups:
                centres = {f"A{i}|": (g["lat"], g["lon"]) for i, g in enumerate(groups.values())}
            geo = {k: {"centre": c, "radius": 1.0, "zips": {}} for k, c in centres.items()}
            ctx = analytics.add_context(store, city, areas, geo, [], None)
        return {a["key"]: a for a in areas}, ctx

    def test_property_is_per_resident_and_ignores_jobs(self):
        self.assertFalse(hasattr(analytics, "PROPERTY_WORKER_WEIGHT"))
        jobs = {"b1": {"lat": 40.0, "lon": -75.0, "jobs": 6000, "year": 2023}, "b2": {"lat": 40.1, "lon": -75.1, "jobs": 0, "year": 2023}}
        for city in ("philadelphia", "nyc", "chicago"):
            for held in (jobs, None):                                                                  # a jobs lookup changes nothing
                areas, ctx = self.build(city, jobs=held)
                self.assertEqual(areas["A|"]["propertyRaw"], 75.0)                                     # 300 / 4,000
                self.assertEqual(areas["B|"]["propertyRaw"], 50.0)
                self.assertEqual(areas["A|"]["violentRaw"], 10.0)
                self.assertEqual(ctx["propertyRate"], 66.7)                                            # 400 / 6,000
                self.assertNotIn("propertyWorkerWeight", ctx)
                self.assertNotIn("workers", areas["A|"])
                self.assertFalse(any(k.startswith(("homeTheft", "burglary")) for k in areas["A|"]))   # kinds are not published

    def test_harvest_makes_no_jobs_request(self):
        import inspect
        self.assertNotIn("harvest_jobs", inspect.getsource(context.harvest))

    def test_the_floor_is_a_frozen_constant(self):
        self.assertEqual(analytics.PROPERTY_FLOOR, {"philadelphia": 150, "nyc": 75, "chicago": 20, "san-francisco": 75,
                                                    "alameda": 20, "norfolk": 150})
        for city in ("philadelphia", "nyc", "chicago"):
            areas, ctx = self.build(city)
            self.assertEqual(ctx["propertyMin"], analytics.PROPERTY_FLOOR[city])
            self.assertTrue(all(a["propertyMin"] == analytics.PROPERTY_FLOOR[city] for a in areas.values()))

    def test_expected_count_is_residents_times_the_overall_rate(self):
        areas, ctx = self.build("philadelphia")
        a, b = areas["A|"], areas["B|"]
        self.assertEqual((a["violentExpected"], b["violentExpected"]), (33.3, 16.7))        # 4,000 and 2,000 x 50 / 6,000
        self.assertEqual((a["propertyExpected"], b["propertyExpected"]), (266.7, 133.3))    # x 400 / 6,000
        self.assertEqual(a["violentExpected"] + b["violentExpected"], 50)                    # sums back to the city's count
        # an area's own count does not move its expected count: only its size does
        cells = {"40.000,-75.000": {"violent_cur": 40, "property_cur": 300, "violent_prev": 40, "property_prev": 300, "change_cur": "", "change_prev": ""},
                 "40.100,-75.100": {"violent_cur": 0, "property_cur": 0, "violent_prev": 1, "property_prev": 2, "change_cur": "", "change_prev": ""}}
        areas, _ = self.build("philadelphia", cells=cells)
        self.assertEqual(areas["B|"]["violentExpected"], round(2000 * 40 / 6000, 1))
        self.assertIsNone(areas["B|"]["violentRate"])                                       # no incidents: no rate, as before

    def test_no_expected_count_without_enough_residents(self):
        groups = {"g1": {"lat": 40.0, "lon": -75.0, "pop": 4000}, "g2": {"lat": 40.1, "lon": -75.1, "pop": 1500}}
        areas, _ = self.build("philadelphia", groups=groups)
        small = areas["A1|"]
        self.assertEqual(small["residents"], 1500)
        self.assertIsNone(small["violentExpected"])
        self.assertIsNone(small["propertyExpected"])
        self.assertIsNone(small["violentRate"])
        self.assertEqual(areas["A0|"]["violentExpected"], 40.0)                              # the only rated area: its own rate
        self.assertEqual(analytics.expected_count(0, 0.01), None)
        self.assertEqual(analytics.expected_count(35000, None), None)

    def test_city_totals_are_the_counts_the_city_rate_is_computed_from(self):
        # a listed area under the resident floor has no count of its own on the page, but counts in the city rate:
        # the tile's count is the rate's own (50 over 5,500 residents), not the sum of the rated areas' counts (40)
        groups = {"g1": {"lat": 40.0, "lon": -75.0, "pop": 4000}, "g2": {"lat": 40.1, "lon": -75.1, "pop": 1500}}
        areas, ctx = self.build("philadelphia", groups=groups)
        self.assertEqual((ctx["violentTotal"], ctx["propertyTotal"]), (50, 400))
        self.assertEqual(ctx["violentRate"], round(ctx["violentTotal"] / 5500 * 1000, 1))
        self.assertEqual(ctx["propertyRate"], round(ctx["propertyTotal"] / 5500 * 1000, 1))
        self.assertEqual(sum(a.get("violentCount") or 0 for a in areas.values() if a.get("violentRate") is not None), 40)
        areas, ctx = self.build("philadelphia")                                              # every area rated: the same sum
        self.assertEqual((ctx["violentTotal"], ctx["propertyTotal"]), (50, 400))

    def test_a_city_can_mark_no_area_up_or_down(self):
        # CRIME[city]["area_trend"] False (Norfolk): every area neutral, its raw change still published; the city's own
        # change keeps its test; the context says so, for the site to drop the change map
        from unittest import mock
        cells = {"40.000,-75.000": {"violent_cur": 40, "property_cur": 600, "violent_prev": 40, "property_prev": 200,
                                    "change_cur": "", "change_prev": ""},
                 "40.100,-75.100": {"violent_cur": 10, "property_cur": 100, "violent_prev": 10, "property_prev": 390,
                                    "change_cur": "", "change_prev": ""}}
        areas, ctx = self.build("philadelphia", cells=cells)
        self.assertEqual((areas["A|"]["crimeTrend"], areas["B|"]["crimeTrend"]), ("up", "down"))   # marked as usual
        self.assertNotIn("crimeAreaTrend", ctx)
        spec = {**context.CRIME["philadelphia"], "area_trend": False}
        with mock.patch.dict(context.CRIME, {"philadelphia": spec}):
            off, octx = self.build("philadelphia", cells=cells)
        for k in ("A|", "B|"):
            self.assertEqual((off[k]["crimeTrend"], off[k]["crimeYoY"]), ("flat", None))
            self.assertEqual(off[k]["crimeChange"], areas[k]["crimeChange"])                  # the raw change is kept
        self.assertEqual(off["A|"]["crimeChange"], 166.7)
        self.assertIs(octx["crimeAreaTrend"], False)
        self.assertEqual((octx["crimeTrend"], octx["crimeChange"]), (ctx["crimeTrend"], ctx["crimeChange"]))
        self.assertTrue(context.CRIME["norfolk"]["area_trend"] is False)
        self.assertTrue(all("area_trend" not in s for c, s in context.CRIME.items() if c != "norfolk"))

    def test_no_incident_on_the_year_shows_no_rate(self):
        cells = {"40.000,-75.000": {"violent_cur": 40, "property_cur": 300, "violent_prev": 40, "property_prev": 300, "change_cur": "", "change_prev": ""},
                 "40.100,-75.100": {"violent_cur": 0, "property_cur": 0, "violent_prev": 1, "property_prev": 2, "change_cur": "", "change_prev": ""}}
        areas, _ = self.build("philadelphia", cells=cells)
        b = areas["B|"]
        self.assertEqual((b["propertyCount"], b["propertyRate"], b["propertyRaw"]), (0, None, None))
        self.assertEqual((b["violentCount"], b["violentRate"], b["violentRaw"]), (0, None, None))
        self.assertIsNotNone(areas["A|"]["propertyRate"])

    def test_grade_floor_rule(self):
        # kept for tools: one area's 90% range crosses two grade cut points at 20 incidents but not at 300
        self.assertEqual(stats.grade_floor([300, 400, 500, 600, 700], [10000] * 5), 20)
        self.assertIsNone(stats.grade_floor([0, 0, 0], [1000, 1000, 1000]))


class IncidentGridTests(unittest.TestCase):
    def test_philadelphia_counts_on_a_finer_grid_and_pages(self):
        self.assertEqual((context.cell_of(context.CRIME["philadelphia"]), context.cell_of(context.CRIME["nyc"]),
                          context.cell_of(context.CRIME["chicago"])), (1000, 200, 200))
        asked = []

        class Client:
            def get_json(self, url, params):
                asked.append(params["q"])
                n = len(asked)
                return {"rows": [{"la": "39.951", "lo": "-75.163", "o": "Thefts", "k": "theft_other", "n": "1"}] * (context.PAGE if n == 1 else 3)}

        rows = list(context._crime_cells(Client(), context.CRIME["philadelphia"], "2025-01-01", "2026-01-01"))
        self.assertEqual(len(rows), context.PAGE + 3)
        self.assertIn("*1000)/1000 la", asked[0])
        self.assertIn(f"limit {context.PAGE} offset 0", asked[0])
        self.assertIn(f"offset {context.PAGE}", asked[1])

    def test_the_map_grid_sums_fine_cells_into_500_m_cells(self):
        with tempfile.TemporaryDirectory() as d:
            store = Store(d)
            blank = {"violent_cur": 0, "property_cur": 0, "violent_prev": 0, "property_prev": 0, "change_cur": "", "change_prev": ""}
            store.write_lookup("philadelphia_crime", {"39.951,-75.161": {**blank, "violent_cur": 2, "property_cur": 5},
                                                      "39.949,-75.159": {**blank, "violent_cur": 1, "property_prev": 4}},
                               context.CRIME_COLUMNS)
            out = analytics.build_grid(store, "philadelphia", [], "2026-01", lambda p: None, {})
        self.assertEqual((out["lat"], out["lon"], out["violent"], out["property"], out["before"]), ([39.95], [-75.16], [3], [5], [4]))


class HalfSampleSpreadTests(unittest.TestCase):
    def test_real_spread_is_found_without_a_noise_model_and_is_repeatable(self):
        import random
        rnd = random.Random(1)
        samples = []
        for i in range(60):
            shift = rnd.gauss(0, 0.1)                         # real spread 0.1 (variance 0.01)
            samples.append(([rnd.lognormvariate(12 + shift, 0.4) for _ in range(200)], [rnd.lognormvariate(12, 0.4) for _ in range(200)]))
        a = stats.half_sample_spread(samples, splits=50)
        self.assertAlmostEqual(a, 0.01, delta=0.004)
        self.assertEqual(a, stats.half_sample_spread([(list(reversed(x)), y) for x, y in samples], splits=50))
        self.assertIsNone(stats.half_sample_spread(samples[:1]))
        flat = [([rnd.lognormvariate(12, 0.4) for _ in range(40)], [rnd.lognormvariate(12, 0.4) for _ in range(40)]) for _ in range(60)]
        self.assertLess(stats.half_sample_spread(flat, splits=50), 0.003)


if __name__ == "__main__":
    unittest.main()
