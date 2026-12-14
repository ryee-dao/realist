"""Norfolk's police incidents, placed by block (engine/sources/norfolk_incidents.py). Hand-made rows only."""
import unittest
from collections import Counter

from engine import analytics, context
from engine.sources import FormatChanged
from engine.sources import norfolk_incidents as ni


def addr(number, street, lat, lon, zone):
    return {"house_number": str(number), "full_street_name": street, "parcel_centroid_latitude": str(lat),
            "parcel_centroid_longitude": str(lon), "police_car_district": zone}


# 400 Granby St: one short block in district 124. 800 Little Creek Rd: the east side in 224, the west side in 225,
# 300 m apart. 1200 Military Hwy: north and south, 2 km apart, both in 124 (a long "block" with no direction given).
ROWS = [
    addr(401, "GRANBY STREET", 36.8500, -76.2900, "124"), addr(420, "GRANBY STREET", 36.8505, -76.2900, "124"),
    addr(420, "GRANBY STREET", 36.8505, -76.2900, "124"),                       # a second unit: the same point
    addr(801, "E LITTLE CREEK ROAD", 36.9200, -76.2400, "224"), addr(850, "E LITTLE CREEK ROAD", 36.9202, -76.2400, "224"),
    addr(810, "W LITTLE CREEK ROAD", 36.9200, -76.2433, "225"),
    addr(1201, "N MILITARY HIGHWAY", 36.8700, -76.2000, "124"), addr(1210, "S MILITARY HIGHWAY", 36.8520, -76.2000, "124"),
    addr("", "NOWHERE STREET", 36.80, -76.30, "124"),                           # no house number: not a block
]


class StreetTests(unittest.TestCase):
    def test_suffixes_are_written_one_way(self):
        for text in ("GRANBY STREET", "GRANBY ST", "granby st."):
            self.assertEqual(ni.street_key(text), ("", "GRANBY ST"))
        self.assertEqual(ni.street_key("HAMPTON BL"), ("", "HAMPTON BLVD"))
        self.assertEqual(ni.street_key("COLLEY AV"), ("", "COLLEY AVE"))
        self.assertEqual(ni.street_key("INTERSTATE PKY"), ni.street_key("INTERSTATE PARKWAY"))
        self.assertEqual(ni.street_key("BAYVIEW CRT"), ("", "BAYVIEW CT"))

    def test_a_doubled_suffix_is_written_once(self):
        self.assertEqual(ni.street_key("TIDEWATER DR DR"), ("", "TIDEWATER DR"))
        self.assertEqual(ni.street_key("E LITTLE CREEK ROAD ROAD"), ("E", "LITTLE CREEK RD"))

    def test_the_direction_is_kept_apart(self):
        self.assertEqual(ni.street_key("EAST TANNERS CREEK DRIVE"), ("E", "TANNERS CREEK DR"))
        self.assertEqual(ni.street_key("W 21ST STREET"), ("W", "21ST ST"))
        self.assertEqual(ni.street_key("WEST AV"), ("", "WEST AVE"))           # a street named West
        self.assertEqual(ni.street_key("SOUTH MAIN ST"), ni.street_key("S MAIN STREET"))

    def test_hundred_blocks(self):
        self.assertEqual([ni.block_number(v) for v in ("400", "412", 1250.0, " 0", "", None, "A")], [4, 4, 12, 0, None, None, None])


class PlacementTests(unittest.TestCase):
    def setUp(self):
        self.blocks = ni.build_blocks(ROWS)

    def test_units_at_one_point_count_once(self):
        self.assertEqual(len(self.blocks[(4, "GRANBY ST")]), 2)
        self.assertNotIn((0, "NOWHERE ST"), self.blocks)

    def test_a_block_in_one_district_is_placed_at_its_centre(self):
        (lat, lon), why = ni.place(self.blocks, "400", "GRANBY ST", "124")
        self.assertIsNone(why)
        self.assertAlmostEqual(lat, 36.85025)
        self.assertAlmostEqual(lon, -76.29)

    def test_the_incident_district_picks_the_points_of_a_block_that_spans_two(self):
        (lat, lon), _ = ni.place(self.blocks, "800", "LITTLE CREEK ROAD", "225")    # no direction given
        self.assertEqual((lat, lon), (36.92, -76.2433))
        (lat, lon), _ = ni.place(self.blocks, "800", "LITTLE CREEK ROAD", "224")
        self.assertAlmostEqual(lon, -76.24)

    def test_a_given_direction_picks_that_side(self):
        (lat, lon), _ = ni.place(self.blocks, "800", "W LITTLE CREEK ROAD ROAD", "")
        self.assertEqual((lat, lon), (36.92, -76.2433))

    def test_a_short_block_is_placed_whatever_the_district(self):
        point, why = ni.place(self.blocks, "400", "GRANBY STREET", "137")      # another district, one short block
        self.assertIsNotNone(point)
        point, why = ni.place(self.blocks, "400", "GRANBY STREET", "")
        self.assertIsNotNone(point)

    def test_a_long_block_outside_the_incident_district_is_left_out(self):
        self.assertEqual(ni.place(self.blocks, "1200", "MILITARY HIGHWAY", "NORF"), (None, "district not on a long block"))
        self.assertEqual(ni.place(self.blocks, "800", "LITTLE CREEK ROAD", "235"), (None, "district not on a long block"))
        # the direction makes it one short block again
        self.assertIsNotNone(ni.place(self.blocks, "1200", "N MILITARY HIGHWAY", "")[0])

    def test_nothing_is_guessed(self):
        self.assertEqual(ni.place(self.blocks, "", "GRANBY ST", "124"), (None, "no block number"))
        self.assertEqual(ni.place(self.blocks, "400", "", "124"), (None, "no street"))
        self.assertEqual(ni.place(self.blocks, "500", "GRANBY ST", "124"), (None, "block not in the address file"))
        self.assertEqual(ni.place(self.blocks, "400", "GRANBY AVE", "124"), (None, "block not in the address file"))


class OffenceTests(unittest.TestCase):
    def test_part_one_offences(self):
        self.assertEqual(ni.classify("HOMICIDE"), ("homicide", None))
        self.assertEqual(ni.classify("FORCIBLE SODOMY"), ("rape", None))
        self.assertEqual(ni.classify("ROBBERY - CARJACKING"), ("robbery", None))
        self.assertEqual(ni.classify("DOMESTIC-AGGRAVATED ASSAULT"), ("aggravated_assault", None))
        self.assertEqual(ni.classify("SHOOT INTO OCCUPIED DWELLING"), ("aggravated_assault", None))
        self.assertEqual(ni.classify("BRANDISHING FIREARM"), ("aggravated_assault", None))

    def test_property_kinds(self):
        self.assertEqual(ni.classify("BURGLARY - RESIDENCE"), ("burglary", "burglary_home"))
        self.assertEqual(ni.classify("BURGLARY - NONRESIDENCE"), ("burglary", "burglary_other"))
        self.assertEqual(ni.classify("LARCENY - PARTS FROM AUTO"), ("larceny", "from_vehicle"))
        self.assertEqual(ni.classify("SHOPLIFTING & CONCEALMENT"), ("larceny", "retail"))
        self.assertEqual(ni.classify("LARCENY - OF BICYCLE"), ("larceny", "theft_other"))
        self.assertEqual(ni.classify("STOLEN VEHICLE"), ("vehicle_theft", "vehicle_theft"))
        self.assertEqual(ni.classify("ARSON"), ("arson", "arson"))

    def test_lesser_and_non_index_offences_are_not_counted(self):
        for name in ("SIMPLE ASSAULT", "DOMESTIC-SIMPLE ASSAULT", "AGGRAVATED SEXUAL BATTERY", "JUSTIFIABLE HOMICIDE",
                     "NEGLIGENT MANSLAUGHTER", "RECOVERED VEHICLE- STOLEN OTHER JURISDICTION", "VANDALISM",
                     "FRAUD, FALSE PRETENSES", "HIT & RUN - PROPERTY", "RECKLESS USE OF FIREARM", "FIRE BOMBING",
                     "TAMPERING WITH AUTO", "POSSESS STOLEN PROPERTY", None, ""):
            self.assertIsNone(ni.classify(name), name)

    def test_every_name_is_classed_once(self):
        self.assertFalse(set(ni.COUNTED) & ni.NOT_COUNTED)
        self.assertEqual({g for g, _ in ni.COUNTED.values()}, set(ni.VIOLENT + ni.PROPERTY))
        for group, kind in ni.COUNTED.values():
            self.assertEqual(kind is None, group in ni.VIOLENT)
            self.assertTrue(kind is None or kind in context.PROPERTY_KINDS)

    def test_a_new_name_that_reads_like_a_counted_offence_is_caught(self):
        self.assertEqual(ni.unknown_counted(["ROBBERY - BANK", "LITTERING", "VANDALISM", "HOMICIDE"]), ["ROBBERY - BANK"])


class StubClient:
    def __init__(self, pages):
        self.pages, self.calls = list(pages), []
        self.robots_done = {ni.HOST}
        self.norfolk_blocks = ni.build_blocks(ROWS)

    def get_json(self, url, params):
        self.calls.append((url, dict(params)))
        return self.pages.pop(0)


class ReaderTests(unittest.TestCase):
    def test_grid_rows_and_a_reason_for_each_one_left_out(self):
        names = [{"offense": "HOMICIDE", "n": "1"}, {"offense": "ROBBERY - INDIVIDUAL", "n": "1"}]
        page = [{"offense": "ROBBERY - INDIVIDUAL", "streetno": "400", "street": "GRANBY ST", "zone": "124"},
                *[{"offense": "SHOPLIFTING & CONCEALMENT", "streetno": "400", "street": "GRANBY STREET", "zone": "124"}] * 5,
                {"offense": "STOLEN VEHICLE", "streetno": "1200", "street": "MILITARY HWY", "zone": "NORF"}]
        rows = ni.cells(StubClient([names, page]), {}, "2025-12-01", "2026-12-01", 1000)
        got = {(r["la"], r["lo"], r["o"], r["k"]): r["n"] for r in rows if r["la"] is not None}
        self.assertEqual(got, {(36.85, -76.29, "robbery", "theft_other"): 1, (36.85, -76.29, "larceny", "retail"): 5})
        self.assertEqual([r["why"] for r in rows if r["la"] is None], ["not placed: district not on a long block"])

    def test_the_query_names_its_columns_and_counted_offences_only(self):
        client = StubClient([[{"offense": "HOMICIDE"}], []])
        ni.cells(client, {}, "2025-12-01", "2026-12-01", 1000)
        q = client.calls[1][1]["$query"]
        self.assertTrue(q.startswith("select inci_id, offense, streetno, street, zone where date_occu >= '2025-12-01'"))
        self.assertIn("'BRANDISHING FIREARM'", q)
        self.assertNotIn("'SIMPLE ASSAULT'", q)

    def test_an_unclassed_offence_name_stops_the_read(self):
        client = StubClient([[{"offense": "ROBBERY - BANK"}]])
        with self.assertRaises(FormatChanged):
            ni.cells(client, {}, "2025-12-01", "2026-12-01", 1000)

    def test_a_collapse_in_the_placed_share_stops_the_read(self):
        page = [{"offense": "STOLEN VEHICLE", "streetno": "9900", "street": "GRANBY ST", "zone": "124"}] * 9 + \
               [{"offense": "STOLEN VEHICLE", "streetno": "400", "street": "GRANBY ST", "zone": "124"}]
        with self.assertRaises(FormatChanged):
            ni.cells(StubClient([[], page]), {}, "2025-12-01", "2026-12-01", 1000)


class SpecTests(unittest.TestCase):
    def test_norfolk_entry(self):
        spec = context.CRIME["norfolk"]
        self.assertEqual(spec["kind"], "custom")
        self.assertEqual(context.cell_of(spec), 100000)     # kept at the block point, not a ~100 m cell centre
        self.assertEqual(spec["link"], "https://data.norfolk.gov/d/r7bn-2egr")
        self.assertEqual(spec["swing"], context.SWING_NORFOLK)
        self.assertEqual(spec["lag"], 3)                    # late reports: the change ends 3 months earlier
        self.assertIn("norfolk", analytics.PROPERTY_FLOOR)
        held = context.kinds_held(spec)
        self.assertEqual(held, ["burglary_home", "burglary_other", "vehicle_theft", "from_vehicle", "retail", "theft_other", "arson"])

    def test_cell_keys_keep_the_grid_precision(self):
        self.assertEqual(context.cell_key(39.95, -75.165), "39.950,-75.165")           # 1/200 and 1/1000: 3 decimals
        self.assertEqual(context.cell_key(39.951, -75.165, 1000), "39.951,-75.165")
        self.assertEqual(context.cell_key(36.850251, -76.290004, 100000), "36.85025,-76.29000")

    def test_the_violent_note_carries_the_measured_share(self):
        self.assertEqual(analytics.violent_note("norfolk", {"crime_unplaced": {"violent": 8.96}}), "About 9% can't be placed")
        self.assertIsNone(analytics.violent_note("norfolk", {}))                      # no count held: no note
        self.assertEqual(analytics.violent_note("san-francisco", {}), context.CRIME["san-francisco"]["violent_note"])
        self.assertIsNone(analytics.violent_note("nyc", {}))

    def test_the_latest_date_comes_from_the_reader(self):
        spec = {"kind": "custom", "latest": lambda client: "2026-12-12T00:00:00.000"}
        self.assertEqual(context._max_date(None, spec), "2026-12-12T00:00:00.000")

    def test_left_out_incidents_are_counted_as_rejected_with_their_reason(self):
        class Ctx:
            client, today, state = None, __import__("datetime").date(2026, 12, 12), {}

            class store:
                written = {}

                @classmethod
                def write_lookup(cls, name, cells, cols):
                    cls.written[name] = cells
        rows = [{"la": 36.85, "lo": -76.29, "o": "larceny", "k": "retail", "n": 3},
                {"la": None, "lo": None, "o": "larceny", "k": "retail", "n": 1, "why": "not placed: no street"}]
        spec = {"kind": "custom", "latest": lambda c: "2026-11-30", "cells": lambda c, s, a, b, cell: rows,
                "violent": ni.VIOLENT, "property": ni.PROPERTY, "kinds": context.CRIME["norfolk"]["kinds"]}
        report = {"fetched": 0, "kept": 0, "rejected": {}}
        old = context.CRIME.get("test-city")
        context.CRIME["test-city"] = spec
        try:
            context.harvest_crime(Ctx, "test-city", report)
        finally:
            context.CRIME.pop("test-city") if old is None else context.CRIME.__setitem__("test-city", old)
        self.assertEqual(report, {"fetched": 8, "kept": 6, "rejected": {"not placed: no street": 2}})   # two windows
        self.assertEqual(Ctx.state["crime_unplaced"], {"violent": None, "property": 25.0, "all": 25.0})
        rows.pop()                                          # every incident placed (as every other city): no share kept
        context.CRIME["test-city"] = spec
        try:
            context.harvest_crime(Ctx, "test-city", {"fetched": 0, "kept": 0, "rejected": {}})
        finally:
            context.CRIME.pop("test-city")
        self.assertNotIn("crime_unplaced", Ctx.state)
        cell = Ctx.store.written["test-city_crime"]["36.850,-76.290"]
        self.assertEqual((cell["property_cur"], cell["retail_cur"], cell["violent_cur"]), (3, 3, 0))



class ChangeWithoutTests(unittest.TestCase):
    """Norfolk's 1-year change leaves shoplifting out (CRIME["norfolk"]["change_without"]); rates keep it."""

    def harvest(self, spec):
        class Ctx:
            client, today, state = None, __import__("datetime").date(2026, 12, 12), {}

            class store:
                written = {}

                @classmethod
                def write_lookup(cls, name, cells, cols):
                    cls.written[name] = cells
        context.CRIME["test-city"] = spec
        try:
            context.harvest_crime(Ctx, "test-city", {"fetched": 0, "kept": 0, "rejected": {}})
        finally:
            context.CRIME.pop("test-city")
        return Ctx.store.written["test-city_crime"]["36.850,-76.290"]

    def spec(self, **extra):
        rows = [{"la": 36.85, "lo": -76.29, "o": "larceny", "k": "retail", "n": 5},
                {"la": 36.85, "lo": -76.29, "o": "larceny", "k": "from_vehicle", "n": 2},
                {"la": 36.85, "lo": -76.29, "o": "robbery", "k": "theft_other", "n": 1}]
        return {"kind": "custom", "latest": lambda c: "2026-11-30", "cells": lambda c, s, a, b, cell: rows, "lag": 3,
                "violent": ni.VIOLENT, "property": ni.PROPERTY, "kinds": context.CRIME["norfolk"]["kinds"], **extra}

    def test_norfolk_leaves_shoplifting_out_of_the_change_only(self):
        self.assertEqual(context.CRIME["norfolk"]["change_without"], ["retail"])
        cell = self.harvest(self.spec(change_without=["retail"]))
        self.assertEqual((cell["change_cur"], cell["change_prev"]), (3, 3))          # robbery + thefts from vehicles
        self.assertEqual((cell["property_cur"], cell["retail_cur"], cell["violent_cur"]), (7, 5, 1))   # rates keep it

    def test_without_the_key_every_incident_counts(self):
        cell = self.harvest(self.spec())
        self.assertEqual((cell["change_cur"], cell["change_prev"]), (8, 8))

    def test_only_norfolk_has_the_key_and_every_kind_has_words(self):
        self.assertEqual([c for c, s in context.CRIME.items() if s.get("change_without")], ["norfolk"])
        self.assertEqual(set(context.KIND_WORDS), set(context.PROPERTY_KINDS))


if __name__ == "__main__":
    unittest.main()
