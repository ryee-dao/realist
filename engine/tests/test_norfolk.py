"""Norfolk: sales rebuilt from the city's yearly assessment files (engine/sources/norfolk.py).

Hand-made rows only: a fake Socrata portal answers each file's query with a few rows."""
import datetime as dt
import re
import tempfile
import unittest

from engine.http import FetchError
from engine.schema import CONDO, MULTI, SINGLE, Normalizer
from engine.sources import Context
from engine.sources import norfolk as nf
from engine.store import Store

TODAY = dt.date(2026, 12, 10)
FY25, FY26, FY27 = "g7sg-tivf", "m5ya-5grb", nf.CURRENT


def row(parcel, doc, date, price, use="Single Family - Detached", gpin="1429794678", ext="R01", living="1500",
        number="100", street="GRANBY", kind="ST", unit=None, zip_="23505", assessed="300000", cls=None):
    return {"parcel_id": parcel, "gpin": gpin, "extension": ext, "property_street_number": number,
            "property_street_name": street, "property_street_type": kind, "unit_number": unit, "property_zip": zip_,
            "property_use": use, "property_class_description": cls, "living": living, "yb": "1925",
            "current_total_value": assessed,
            "transfer_date": f"{date}T00:00:00.000", "consideration": str(price), "document_number": doc}


ROBOTS = "User-agent: *\nCrawl-delay: 1\nDisallow: /browse?*&q=\n"
PLACES = [{"gpin": "1429794678", "parcel_centroid_latitude": "36.9137", "parcel_centroid_longitude": "-76.2950"},
          {"gpin": "1429794678", "parcel_centroid_latitude": "36.9138", "parcel_centroid_longitude": "-76.2951"},
          {"gpin": "1540202439", "parcel_centroid_latitude": "36.9150", "parcel_centroid_longitude": "-76.2445"}]


class FakePortal:
    """data.norfolk.gov: robots.txt, the current file's update stamp, the sales files and the address file."""

    def __init__(self, files, stamp=100, robots=ROBOTS, table=(), refuse_table=None):
        self.files, self.stamp, self.robots, self.table, self.refuse_table = files, stamp, robots, list(table), refuse_table
        self.stats, self.slowed, self.queries, self.table_queries = {"requests": 0}, {}, [], []

    def slow_host(self, host, seconds):
        self.slowed[host] = seconds

    def get_bytes(self, url):
        self.stats["requests"] += 1
        if nf.RECORDS_HOST in url:                       # the map server has no robots.txt
            raise FetchError(f"{nf.RECORDS_HOST} returned 404: not found")
        if isinstance(self.robots, int):
            raise FetchError(f"{nf.HOST} returned {self.robots}: no")
        return self.robots.encode()

    def get_json(self, url, params):
        self.stats["requests"] += 1
        if "/api/views/" in url:
            return {"rowsUpdatedAt": self.stamp}
        if "MapServer" in url:
            self.table_queries.append((url, dict(params)))
            if self.refuse_table and self.refuse_table in url:
                return {"error": {"code": 403, "message": "not allowed"}}
            last = int(re.search(r"OBJECTID > (-?\d+)", params["where"]).group(1))
            rows = [r for r in self.table if r["OBJECTID"] > last][:2]
            return {"features": [{"attributes": r} for r in rows], "exceededTransferLimit": len(rows) == 2}
        dataset = re.search(r"/resource/([\w-]+)\.json", url).group(1)
        q = params["$query"]
        self.queries.append(q)
        if dataset == nf.ADDRESSES:
            rows = PLACES
        else:
            since = re.search(r"transfer_date >= '([\d-]+)'", q).group(1)
            rows = [r for r in self.files.get(dataset, []) if r["transfer_date"][:10] >= since]
        offset = int(re.search(r"offset (\d+)", q).group(1))
        return rows[offset:offset + 50000]


def ctx(root, client, full=True, state=None, since="2019-01-01"):
    return Context(client=client, store=Store(root), state=state if state is not None else {}, since=since,
                   full=full, today=TODAY, log=lambda m: None)


def stored(root):
    return {r["id"]: r for r in Store(root).iter_rows(nf.CITY)}


class KeyTests(unittest.TestCase):
    def test_padded_and_numeric_parcel_ids_are_one_parcel(self):
        self.assertEqual({nf.parcel_key("00027000"), nf.parcel_key("27000"), nf.parcel_key(27000)}, {"27000"})

    def test_trailing_spaces_in_document_numbers_are_dropped(self):
        self.assertEqual(nf.doc_key("180014970 "), nf.doc_key("180014970"))

    def test_the_fy23_copy_names_its_columns_differently(self):
        self.assertIn("finished_living_area as living", nf.sales_select("yvpm-8aid"))
        self.assertIn("residential_finished_living as living", nf.sales_select(FY27))


class OwnerColumnTests(unittest.TestCase):
    def test_no_query_names_an_owner_grantor_or_grantee_column(self):
        for _, dataset in nf.YEARLY + [("FY27", FY27)]:
            self.assertNotRegex(nf.sales_select(dataset).lower(), r"owner|grantor|grantee|legal|\*")
        with tempfile.TemporaryDirectory() as root:
            client = FakePortal({FY27: [row("100", "250000001", "2025-03-01", 300_000)]})
            nf.harvest(ctx(root, client))
            self.assertTrue(client.queries)
            for q in client.queries:
                self.assertTrue(q.startswith("select ") and "*" not in q.split(" where ")[0])
                self.assertNotRegex(q.lower(), r"owner|grantor|grantee")


class RuleTests(unittest.TestCase):
    def judge(self, files, root):
        nf.harvest(ctx(root, FakePortal(files)))
        return stored(root)

    def test_a_document_on_two_parcels_is_left_out(self):
        with tempfile.TemporaryDirectory() as root:
            got = self.judge({FY27: [row("100", "250000001", "2025-03-01", 600_000),
                                     row("101", "250000001", "2025-03-01", 600_000),
                                     row("102", "250000002", "2025-04-01", 250_000)]}, root)
            self.assertEqual(sorted(got), ["250000002-102"])

    def test_a_document_shared_only_in_an_older_copy_is_still_left_out(self):
        with tempfile.TemporaryDirectory() as root:
            # FY26 shows the package sale on two parcels; by FY27 one of them has sold again
            got = self.judge({FY26: [row("100", "250000001", "2025-03-01", 600_000), row("101", "250000001", "2025-03-01", 600_000)],
                              FY27: [row("100", "250000001", "2025-03-01", 600_000), row("101", "260000009", "2026-05-01", 400_000)]}, root)
            self.assertEqual(sorted(got), ["260000009-101"])

    def test_one_parcels_building_rows_do_not_make_a_shared_document(self):
        with tempfile.TemporaryDirectory() as root:
            got = self.judge({FY27: [row("100", "250000001", "2025-03-01", 500_000, ext="R01", living="1500"),
                                     row("100", "250000001", "2025-03-01", 500_000, ext="R02", living="600")]}, root)
            self.assertEqual(list(got), ["250000001-100"])
            sale = got["250000001-100"]
            # two houses on one parcel, sold for one price: multi-family, their living areas added
            self.assertEqual((sale["type"], sale["sqft"]), (MULTI, "2100"))

    def test_zero_and_token_prices_are_left_out(self):
        with tempfile.TemporaryDirectory() as root:
            got = self.judge({FY27: [row("100", "250000001", "2025-03-01", 0), row("101", "250000002", "2025-03-01", 5_000),
                                     row("102", "250000003", "2025-03-01", 10_000, assessed="15000")]}, root)
            self.assertEqual(sorted(got), ["250000003-102"])

    def test_non_home_uses_are_left_out(self):
        norm = Normalizer(TODAY)
        rec = lambda uses: {"parcel": "1", "doc": "2", "gpin": "", "date": "2025-01-01", "price": 300_000, "address": "",  # noqa: E731
                            "zip": "", "uses": uses, "living": 0, "yb": None, "assessed": None}
        self.assertIsNone(nf.normalize(norm, rec(["Vacant Land"]), {}, set()))
        self.assertIsNone(nf.normalize(norm, rec(["Single Family - Detached", "Commercial"]), {}, set()))
        self.assertEqual(norm.rejected[nf.R_MIXED], 1)
        self.assertEqual(nf.normalize(norm, rec(["Condominium"]), {}, set())["type"], CONDO)
        self.assertEqual(nf.home_type(["Single Family - Attached"]), SINGLE)


class MergeTests(unittest.TestCase):
    def test_one_sale_in_every_copy_is_stored_once_with_the_newest_figures(self):
        with tempfile.TemporaryDirectory() as root:
            files = {FY25: [row("00027000", "240000005 ", "2024-06-03", 310_000)],
                     FY26: [row("27000", "240000005", "2024-06-03", 310_000)],
                     # the newest copy corrected the price
                     FY27: [row("27000", "240000005", "2024-06-03", 315_000)]}
            nf.harvest(ctx(root, FakePortal(files)))
            got = stored(root)
            self.assertEqual(list(got), ["240000005-27000"])
            self.assertEqual(got["240000005-27000"]["price"], "315000")

    def test_a_resold_home_keeps_both_sales(self):
        with tempfile.TemporaryDirectory() as root:
            files = {FY25: [row("27000", "240000005", "2024-06-03", 310_000)],
                     FY27: [row("27000", "260000010", "2026-07-01", 360_000)]}
            nf.harvest(ctx(root, FakePortal(files)))
            self.assertEqual(sorted(stored(root)), ["240000005-27000", "260000010-27000"])

    def test_a_sale_filed_again_under_another_document_counts_once(self):
        with tempfile.TemporaryDirectory() as root:
            files = {FY26: [row("27000", "250018460", "2025-09-20", 175_000)],
                     FY27: [row("27000", "250018462", "2025-09-22", 175_000)]}
            nf.harvest(ctx(root, FakePortal(files)))
            self.assertEqual(list(stored(root)), ["250018462-27000"])

    def test_two_sales_at_one_price_far_apart_are_two_sales(self):
        drop = nf.same_sale([("a", "1", "2024-01-05", 200_000, 0), ("b", "1", "2025-03-01", 200_000, 1)])
        self.assertEqual(drop, set())

    def test_an_incremental_run_catches_a_sale_stored_under_its_old_document(self):
        with tempfile.TemporaryDirectory() as root:
            state = {}
            nf.harvest(ctx(root, FakePortal({FY27: [row("27000", "260018460", "2026-09-20", 175_000)]}, stamp=1), state=state))
            later = FakePortal({FY27: [row("27000", "260018462", "2026-09-21", 175_000)]}, stamp=2)
            nf.harvest(ctx(root, later, full=False, state=state, since="2026-04-14"))
            self.assertEqual(list(stored(root)), ["260018462-27000"])

    def test_an_incremental_run_removes_a_sale_now_priced_at_zero_but_keeps_resold_history(self):
        with tempfile.TemporaryDirectory() as root:
            state = {}
            nf.harvest(ctx(root, FakePortal({FY26: [row("5", "250000001", "2025-01-10", 200_000)],
                                             FY27: [row("27000", "260000001", "2026-06-01", 300_000),
                                                    row("5", "260000002", "2026-05-01", 250_000)]}, stamp=1), state=state))
            # the current file now shows the June sale at $0; parcel 5's 2025 sale is no longer in it (resold)
            later = FakePortal({FY27: [row("27000", "260000001", "2026-06-01", 0), row("5", "260000002", "2026-05-01", 250_000)]}, stamp=2)
            nf.harvest(ctx(root, later, full=False, state=state, since="2026-04-14"))
            self.assertEqual(sorted(stored(root)), ["250000001-5", "260000002-5"])

    def test_an_unchanged_current_file_is_not_read_again(self):
        with tempfile.TemporaryDirectory() as root:
            state = {}
            nf.harvest(ctx(root, FakePortal({FY27: [row("1", "2", "2026-06-01", 300_000)]}, stamp=7), state=state))
            again = FakePortal({}, stamp=7)
            c = ctx(root, again, full=False, state=state, since="2026-04-14")
            nf.harvest(c)
            self.assertEqual(c.reports[-1]["skipped"], "source unchanged since last pull")
            self.assertFalse(again.queries)


MS = lambda day: int(dt.datetime.fromisoformat(day).replace(tzinfo=dt.timezone.utc).timestamp() * 1000)  # noqa: E731


def table_row(oid, parcel, slots=(), cls=510, beds=3, fbaths=2, hbaths=1, ext="R01", bldg=1):
    """One row of the assessor's table: the parcel id space-padded as served; slots newest first."""
    row = {"OBJECTID": oid, "LRSN": oid, "Parcel_id": f"{parcel:<26}", "extension": ext, "improvement_id": "D  ",
           "extbldgnum": bldg, "property_class": cls, "bedrooms": beds, "full_baths": fbaths, "half_baths": hbaths,
           "finish_living_area": 1500, "dwelling_year_built": 1950, "dwelling_Condition": "AV", "Grade": "Avg ",
           "story_height": "2.0 ", "mkt_house_type": "21 Older convent'l 2/2+ story", "Total1": 300000}
    for i, (doc, day, price, tt, deed) in enumerate(slots, 1):
        row.update({f"DocNum{i}": f"{doc} ", f"Pxfer_date{i}": MS(day), f"consideration{i}": price,
                    f"TransType{i}": f"{tt} ", f"deedtype{i}": deed})
    return row


class AssessorTableTests(unittest.TestCase):
    def run_with(self, files, table, root, **kw):
        client = FakePortal(files, table=table, **kw)
        c = ctx(root, client)
        nf.harvest(c)
        return stored(root), client, c

    def test_the_table_is_read_with_named_fields_only(self):
        self.assertNotRegex(nf.RECORD_FIELDS.lower(), r"owner|own_|grantee|image|sketch|\*")
        with tempfile.TemporaryDirectory() as root:
            _, client, _ = self.run_with({FY27: [row("100", "250000001", "2025-03-01", 300_000)]},
                                         [table_row(1, "100", [("250000001", "2025-03-01", 300_000, "S", "BS")])], root)
            self.assertTrue(client.table_queries)
            for _, params in client.table_queries:
                self.assertNotRegex(params["outFields"].lower(), r"owner|grantee|image|sketch|\*")
            self.assertEqual(client.slowed[nf.RECORDS_HOST], nf.RECORDS_PACE)

    def test_padded_parcel_ids_join_and_give_bedrooms(self):
        with tempfile.TemporaryDirectory() as root:
            got, _, _ = self.run_with({FY27: [row("00000100", "250000001", "2025-03-01", 300_000)]},
                                      [table_row(1, "100", [("250000001", "2025-03-01", 300_000, "S", "BS")], beds=4)], root)
            self.assertEqual(got["250000001-100"]["beds"], "4")
            held = Store(root).read_lookup(nf.CHAR_LOOKUP)["100"]
            self.assertEqual((held["fbaths"], held["hbaths"]), ("2", "1"))

    def test_foreclosure_gift_and_excluded_deeds_are_left_out(self):
        with tempfile.TemporaryDirectory() as root:
            files = {FY27: [row("1", "250000001", "2025-03-01", 150_000), row("2", "250000002", "2025-03-01", 200_000),
                            row("3", "250000003", "2025-03-01", 250_000), row("4", "250000004", "2025-03-01", 300_000),
                            row("5", "250000005", "2025-03-01", 320_000)]}
            table = [table_row(1, "1", [("250000001", "2025-03-01", 150_000, "S", "FT")]),
                     table_row(2, "2", [("250000002", "2025-03-01", 200_000, "S", "DG")]),
                     table_row(3, "3", [("250000003", "2025-03-01", 250_000, "X", "BS")]),
                     table_row(4, "4", [("250000004", "2025-03-01", 300_000, "S", "BS")]),
                     table_row(5, "5", [("250000005", "2025-03-01", 320_000, "S", "DA")])]
            got, _, c = self.run_with(files, table, root)
            self.assertEqual(sorted(got), ["250000004-4", "250000005-5"])
            rejected = c.reports[0]["rejected"]
            self.assertEqual((rejected[nf.R_FORCED], rejected[nf.R_NOT_SALE], rejected[nf.R_EXCLUDED]), (1, 1, 1))

    def test_a_sale_in_both_the_files_and_the_table_counts_once(self):
        with tempfile.TemporaryDirectory() as root:
            got, _, _ = self.run_with({FY26: [row("100", "250000001", "2025-03-01", 300_000)],
                                       FY27: [row("100", "250000001", "2025-03-01", 300_000)]},
                                      [table_row(1, "100", [("250000001", "2025-03-01", 300_000, "S", "BS")]),
                                       table_row(2, "100", [("250000001", "2025-03-01", 300_000, "S", "BS")], ext="R02", bldg=2)], root)
            self.assertEqual(list(got), ["250000001-100"])

    def test_a_sale_the_yearly_files_missed_is_recovered(self):
        with tempfile.TemporaryDirectory() as root:
            # bought in March, resold in November: the files kept only the resale
            got, _, c = self.run_with({FY27: [row("100", "250000009", "2025-11-20", 400_000)]},
                                      [table_row(1, "100", [("250000009", "2025-11-20", 400_000, "S", "BS"),
                                                            ("250000001", "2025-03-01", 210_000, "S", "BS")])], root)
            self.assertEqual(sorted(got), ["250000001-100", "250000009-100"])
            self.assertEqual(got["250000001-100"]["address"], "100 Granby St")
            self.assertEqual(c.reports[-1]["kept"], 1)

    def test_both_legs_of_a_flip_are_kept_from_the_table(self):
        with tempfile.TemporaryDirectory() as root:
            # two slot-only sales weeks apart at different prices: neither drops the other
            got, _, _ = self.run_with({FY27: [row("100", "260014446", "2026-09-27", 380_000)]},
                                      [table_row(1, "100", [("260014446", "2026-09-27", 380_000, "S", "BS"),
                                                            ("260014431", "2026-08-20", 290_000, "S", "BS"),
                                                            ("260014421", "2026-07-24", 255_500, "S", "BS")])], root)
            self.assertEqual(sorted(got), ["260014421-100", "260014431-100", "260014446-100"])

    def test_a_deed_refiled_in_the_table_under_another_number_counts_once(self):
        with tempfile.TemporaryDirectory() as root:
            got, _, _ = self.run_with({FY27: [row("100", "260014001", "2026-07-20", 675_000)]},
                                      [table_row(1, "100", [("260014001", "2026-07-20", 675_000, "S", "BS"),
                                                            ("260011564", "2026-07-02", 675_000, "S", "BS")])], root)
            self.assertEqual(list(got), ["260014001-100"])

    def test_a_yearly_sale_with_no_slot_is_checked_against_that_years_assessment(self):
        with tempfile.TemporaryDirectory() as root:
            # no slot for either sale: 120k against a 300k assessment the year it sold is left out; 280k is kept,
            # even though the parcel's assessment has since risen
            got, _, c = self.run_with({FY25: [row("1", "240000001", "2024-05-01", 120_000, assessed="300000"),
                                              row("2", "240000002", "2024-05-01", 280_000, assessed="300000")],
                                       FY27: [row("2", "240000002", "2024-05-01", 280_000, assessed="900000")]},
                                      [table_row(1, "9")], root)
            self.assertEqual(sorted(got), ["240000002-2"])
            self.assertEqual(c.reports[0]["rejected"][nf.R_LOW], 1)

    def test_a_same_day_double_closing_counts_once(self):
        with tempfile.TemporaryDirectory() as root:
            got, _, _ = self.run_with({FY27: [row("100", "260014446", "2026-07-24", 273_250)]},
                                      [table_row(1, "100", [("260014446", "2026-07-24", 273_250, "S", "BS"),
                                                            ("260014421", "2026-07-24", 255_500, "S", "BS")])], root)
            self.assertEqual(list(got), ["260014446-100"])

    def test_the_stored_assessment_is_todays_for_every_sale(self):
        with tempfile.TemporaryDirectory() as root:
            # an old sale last seen in an old copy carries that copy's value there; the store gets today's
            got, _, _ = self.run_with({FY25: [row("1", "240000001", "2024-05-01", 280_000, assessed="250000")]},
                                      [table_row(1, "1", [("240000001", "2024-05-01", 280_000, "S", "BS")])], root)
            self.assertEqual(got["240000001-1"]["assessed"], "300000")

    def test_a_layout_change_stops_before_anything_is_stored(self):
        with tempfile.TemporaryDirectory() as root:
            files = {"7tu9-2ytx": [row(str(100 + i), f"21000000{i}", "2021-06-01", 250_000, use="Brand new label")
                                   for i in range(150)],
                     FY27: [row("900", "260000001", "2026-06-01", 300_000)]}
            with self.assertRaises(nf.FormatChanged):
                nf.harvest(ctx(root, FakePortal(files)))
            self.assertEqual(stored(root), {})

    def test_a_refused_table_stops_without_trying_the_other_service_and_sales_still_land(self):
        with tempfile.TemporaryDirectory() as root:
            got, client, _ = self.run_with({FY27: [row("100", "250000001", "2025-03-01", 300_000)]},
                                           [table_row(1, "100")], root, refuse_table="AIR_Basemap2284")
            self.assertEqual(list(got), ["250000001-100"])
            self.assertFalse(any("AIR_Basemap/" in u for u, _ in client.table_queries))

    def test_a_local_file_replaces_the_network_read(self):
        import json
        import os
        from unittest import mock
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, "rows.jsonl")
            with open(path, "w") as f:
                f.write(json.dumps(table_row(1, "100", [("250000001", "2025-03-01", 300_000, "S", "FT")])) + "\n")
            with mock.patch.dict(os.environ, {nf.RECORDS_FILE_ENV: path}):
                got, client, _ = self.run_with({FY27: [row("100", "250000001", "2025-03-01", 300_000)]}, [], os.path.join(root, "s"))
            self.assertEqual(got, {})
            self.assertFalse(client.table_queries)


class LabelTests(unittest.TestCase):
    FY22_LABELS = [("S/F Detached", "510 S/F Detached"), ("S/F Detached =2 but <3 Sty", "513 S/F Detached =2 but <3 Sty"),
                   ("S/F Attached (Townhome)", "511 S/F Attached (Townhome)"), ("Res Duplex Designed", "520 Res Duplex Designed"),
                   ("Res 2-4 Condo Designed", "550 Res 2-4 Condo Designed"), ("Res Fourplex Designed", "540 Res Fourplex Designed")]

    def test_fy22_labels_are_homes_by_class_code(self):
        want = [SINGLE, SINGLE, SINGLE, MULTI, CONDO, MULTI]
        for (use, cls), kind in zip(self.FY22_LABELS, want):
            self.assertEqual(nf.home_type([use], [nf.class_code(cls)]), kind, use)
        self.assertIsNone(nf.home_type(["Condo Boat Slip"], [nf.class_code("559 Condo Boat Slip")]))
        self.assertIsNone(nf.home_type(["Residential Vacant lot"], [nf.class_code("500 Residential Vacant lot")]))

    def test_a_sale_last_seen_in_the_fy22_copy_is_kept(self):
        with tempfile.TemporaryDirectory() as root:
            fy22 = "7tu9-2ytx"
            files = {fy22: [row(str(100 + i), f"21000000{i}", "2021-06-01", 250_000 + i, use=u, cls=c)
                            for i, (u, c) in enumerate(self.FY22_LABELS)]}
            nf.harvest(ctx(root, FakePortal(files)))
            self.assertEqual(len(stored(root)), 6)

    def test_a_copy_whose_labels_cannot_be_read_stops_the_harvest(self):
        with tempfile.TemporaryDirectory() as root:
            files = {"7tu9-2ytx": [row(str(100 + i), f"21000000{i}", "2021-06-01", 250_000, use="Brand new label")
                                   for i in range(150)]}
            with self.assertRaises(nf.FormatChanged):
                nf.harvest(ctx(root, FakePortal(files)))


class PlaceTests(unittest.TestCase):
    def test_sales_join_their_parcel_point_by_gpin(self):
        with tempfile.TemporaryDirectory() as root:
            files = {FY27: [row("100", "250000001", "2025-03-01", 300_000, gpin=1540202439),          # a number
                            row("101", "250000002", "2025-03-01", 300_000, gpin="9999999999")]}       # not in the file
            nf.harvest(ctx(root, FakePortal(files)))
            got = stored(root)
            self.assertEqual((got["250000001-100"]["lat"], got["250000001-100"]["lon"]), ("36.915", "-76.2445"))
            self.assertEqual(got["250000002-101"]["lat"], "")

    def test_condo_units_share_their_buildings_point(self):
        with tempfile.TemporaryDirectory() as root:
            files = {FY27: [row("315002", "250017409", "2025-09-25", 335_000, use="Condominium", unit="2"),
                            row("315014", "260000293", "2026-01-07", 345_000, use="Condominium", unit="8")]}
            nf.harvest(ctx(root, FakePortal(files)))
            got = stored(root)
            points = {(r["lat"], r["lon"]) for r in got.values()}
            self.assertEqual(points, {("36.9137", "-76.295")})          # the GPIN's first centroid
            self.assertEqual(got["250017409-315002"]["address"], "100 Granby St #2")


class RobotsTests(unittest.TestCase):
    def test_crawl_delay_is_obeyed(self):
        with tempfile.TemporaryDirectory() as root:
            client = FakePortal({FY27: []}, robots="User-agent: *\nCrawl-delay: 3\n")
            nf.harvest(ctx(root, client))
            self.assertEqual(client.slowed[nf.HOST], 3)

    def test_a_disallowed_api_or_unreadable_robots_stops_the_harvest(self):
        with tempfile.TemporaryDirectory() as root:
            for robots in ("User-agent: *\nDisallow: /resource/\n", 429):
                client = FakePortal({FY27: [row("1", "2", "2026-06-01", 300_000)]}, robots=robots)
                with self.assertRaises(FetchError):
                    nf.harvest(ctx(root, client))
                self.assertFalse(client.queries)

    def test_the_map_host_is_listed_for_its_two_public_folders_only(self):
        from engine.robots import GOVERNMENT_DATA_HOSTS, _listed_as
        self.assertIsNotNone(_listed_as(GOVERNMENT_DATA_HOSTS, "gisshare.norfolk.gov",
                                        ["/pubserver/rest/services/OpenData/Planning/FeatureServer/2/query"]))
        self.assertIsNone(_listed_as(GOVERNMENT_DATA_HOSTS, "gisshare.norfolk.gov",
                                     ["/server/rest/services/Utilities/Geometry/GeometryServer"]))


class CityTests(unittest.TestCase):
    def test_norfolk_incidents_by_block_and_its_own_county_figures(self):
        from engine import context
        self.assertEqual(context.CRIME["norfolk"]["kind"], "custom")   # placed by block (norfolk_incidents.py)
        self.assertEqual(context.ATTENTION_ZIP3["norfolk"], ("235",))
        self.assertEqual(context.COUNTIES["norfolk"]["fips"], [("51", "710")])

    def test_district_names_read_in_ordinary_case(self):
        names = nf.area_names()
        self.assertEqual(len(names), 87)
        self.assertEqual(names["EAST 21st STREET / MONTICELLO"], "East 21st Street / Monticello")
        self.assertEqual(names["LAMBERTS POINT / ODU"], "Lamberts Point / ODU")


if __name__ == "__main__":
    unittest.main()


class SharedFixTests(unittest.TestCase):
    """Fixes the Norfolk audit made in shared code (2026-12-10)."""

    def test_census_release_with_a_missing_table_falls_back_a_year(self):
        from engine import context

        class Heads:
            def head(self, url):
                if "acsdt5y2026" in url or "acsdt5y2025-b25031" in url:
                    raise FetchError("www2.census.gov returned 401: <!DOCTYPE html>")
                return {"last-modified": "x"}
        c = Context(client=Heads(), store=None, state={}, since="", full=False, today=TODAY, log=lambda m: None)
        self.assertEqual(context._acs_latest(c, None)[0], 2024)

    def test_context_failures_are_logged_as_codes_not_page_text(self):
        from engine.context import failure_code
        code = failure_code(FetchError("www2.census.gov returned 401: <!DOCTYPE html PUBLIC ...>"))
        self.assertEqual(code, "server/other_http, HTTP 401")
        self.assertNotIn("DOCTYPE", failure_code(FetchError("census: unexpected response {'error': 503}")))

    def test_blind_comparables_come_from_the_training_period_only(self):
        from engine import model
        recs = [{"date": d, "ord": dt.date.fromisoformat(d).toordinal(), "lat": 36.9, "lon": -76.2, "type": SINGLE}
                for d in ["2024-01-0%d" % i for i in range(1, 8)] + ["2025-02-0%d" % i for i in range(1, 8)]]
        everything = model.nearby_sales(recs)
        blind = model.nearby_sales(recs, until="2024-12-31")
        self.assertTrue(any(j >= 7 for j in everything[-1]))
        self.assertTrue(all(j < 7 for c in blind for j in c))


class ResidualPinTests(unittest.TestCase):
    """model-residuals.json (read by the photo analysis) must not move with the blind-test change: its comparables are
    every earlier sale, taken straight after the fit, exactly as before 2026-12-10."""

    def synthetic(self):
        import random
        rnd = random.Random(7)
        rows, lookup = [], {}
        start = dt.date(2021, 1, 1)
        for i in range(900):
            day = start + dt.timedelta(days=int(i * 2.1))
            area = f"A{i % 3}|"
            sqft = rnd.randint(900, 2600)
            parcel = str(1000 + i)
            lookup[parcel] = {"beds": str(rnd.randint(2, 4)), "fbaths": str(rnd.randint(1, 3)), "hbaths": str(rnd.randint(0, 1)),
                              "sqft": str(sqft), "yb": str(rnd.randint(1920, 2010)), "cond": rnd.choice(["AV", "G", "F"]),
                              "grade": rnd.choice(["Avg", "Good", "Fair"]), "stories": rnd.choice(["1.0", "2.0"]),
                              "house": rnd.choice(["11 Older", "41 Newer", "61 Newer"]), "cls": "510", "total": str(sqft * 150)}
            price = int(sqft * 150 * (1 + 0.0002 * i) * (1.1 if area == "A1|" else 1) * rnd.uniform(0.85, 1.15))
            rows.append({"id": str(i), "date": day.isoformat(), "price": price, "type": SINGLE, "key": area, "parcel": parcel,
                         "sqft": sqft, "lat": 36.85 + (i % 3) * 0.01 + rnd.uniform(0, 0.005), "lon": -76.25 + rnd.uniform(0, 0.005),
                         "yb": None, "beds": None})
        return rows, lookup

    def test_residuals_ignore_the_blind_comparables(self):
        from unittest import mock
        from engine import model as M
        from engine.characteristics import CITIES as CC
        rows, lookup = self.synthetic()
        _, blind = M.analyse([dict(r) for r in rows], lookup, CC["norfolk"], None, log=lambda m: None)
        real = M.nearby_sales
        with mock.patch.object(M, "nearby_sales", lambda records, k=M.NEAR_K, until=None: real(records, k)):
            _, leaky = M.analyse([dict(r) for r in rows], lookup, CC["norfolk"], None, log=lambda m: None)
        self.assertTrue(blind["id"])
        self.assertEqual(blind, leaky)


class LastSoldReasonTests(unittest.TestCase):
    def test_an_unmatched_street_is_not_called_unsold(self):
        from engine import last_sales
        with tempfile.TemporaryDirectory() as root:
            store = Store(root)
            store.upsert("norfolk", [{"id": "1", "date": "2024-01-02", "price": 300000, "type": SINGLE,
                                      "address": "100 Granby St", "zip": "23505", "parcel": "1"}])
            store.upsert("alameda", [{"id": "1", "date": "2024-06-02", "price": 900000, "type": SINGLE,
                                      "address": "100 Elm St", "zip": "94611", "parcel": "1"}])
            asks = [{"address": "120 Granby St", "zip": "23505"}, {"address": "7 N Lexan Cres", "zip": "23508"}]
            r = last_sales.StoreReasons(store, "norfolk", asks)
            self.assertEqual([r.code(a) for a in asks], ["none", "address"])
            other = [{"address": "7 Oak Rd", "zip": "94611"}]
            self.assertEqual(last_sales.StoreReasons(store, "alameda", other).code(other[0]), "none")   # unchanged
