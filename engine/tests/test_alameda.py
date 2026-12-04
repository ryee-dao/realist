"""Alameda County: recorded prices from the transfer list, earlier ones inferred from the tax rolls
(engine/sources/alameda.py), and the ArcGIS reading behind them (engine/http.py).

Hand-made rows only: a few parcels on two rolls and a short transfer list, served by a fake ArcGIS host."""
import datetime as dt
import json
import os
import re
import tempfile
import unittest
import urllib.parse
from unittest import mock

from engine import analytics
from engine.cities import CITIES
from engine.http import FetchError, arcgis_json, arcgis_pages, arcgis_post_rows
from engine.schema import CONDO, MULTI, ROLL_PRICE, SINGLE, Normalizer
from engine.sources import Context
from engine.sources import alameda as ala
from engine.store import Store

TODAY = dt.date(2026, 12, 3)
MS = lambda d: int(dt.datetime.fromisoformat(d).replace(tzinfo=dt.timezone.utc).timestamp() * 1000)   # noqa: E731


class CodeTests(unittest.TestCase):
    def test_use_codes_read_the_same_from_numbers_and_text(self):
        self.assertEqual([ala.use_code(v) for v in (1100, "1100", 500, "0500", 7300.0, " 2200 ")],
                         ["1100", "1100", "0500", "0500", "7300", "2200"])

    def test_home_types(self):
        self.assertEqual([ala.home_type(c) for c in ("1100", "1500", "7305", "2200", "2502", "1850")],
                         [SINGLE, SINGLE, CONDO, MULTI, MULTI, MULTI])

    def test_left_out_codes(self):
        # vacant land, restricted ("RI") and common-area ("CA") codes, co-ops, 5+ units, live/work, commercial
        for code in ("1000", "1140", "7340", "7390", "1890", "7400", "7700", "7301", "3100", "1160"):
            self.assertIsNone(ala.home_type(code), code)

    def test_dates_from_epoch_milliseconds_and_date_only_fields(self):
        self.assertEqual(ala.day(MS("2026-03-31T00:00:00")), "2026-03-31")
        self.assertEqual(ala.day("2017-06-21"), "2017-06-21")
        self.assertEqual(ala.day(None), "")

    def test_zip_and_address(self):
        self.assertEqual(ala.zip5(94611), "94611")
        self.assertEqual(ala.zip5("94611-1234"), "94611")
        self.assertEqual(ala.zip5(""), "")
        self.assertEqual(ala.street_address("485", "  ", "8TH   ", "ST  ", unit="  12 "), "485 8th St #12")

    def test_web_mercator_centroid(self):
        lat, lon = ala.mercator_to_lat_lon(-13612305.79, 4557425.53)     # a parcel in North Oakland
        self.assertAlmostEqual(lat, 37.8441, places=3)
        self.assertAlmostEqual(lon, -122.2817, places=3)


def transfer(apn, prefix, series, price, date="2025-05-02", use="1100", parcels="1", zip_cd="94611", city="OAKLAND"):
    return {"apn": f"{apn}   ", "use_cd": use, "street_num": "485", "pre_dir": "  ", "street_name": "PARK   ", "street_suffix": "BLVD",
            "post_dir": "", "unit_desig": "", "unit_num": "", "city_name": f"{city}      ", "zip_cd": zip_cd,
            "doc_dt": MS(f"{date}T00:00:00"), "doc_prefix": prefix, "doc_series": series,
            "value_from_trans_tax": f"{price}" if price else "          ", "doc_parcel_count": parcels}


class TransferTests(unittest.TestCase):
    def test_one_row_per_document_and_parcel(self):
        rows = [transfer("1-2-3", "2025", "100", 900000)] * 3 + [transfer("1-2-3", "2025", "101", 0)]
        folded = ala.fold_transfers(rows)
        self.assertEqual(sorted(folded), [("1-2-3", "2025", "100"), ("1-2-3", "2025", "101")])

    def test_a_priced_single_parcel_home_is_a_recorded_sale(self):
        norm = Normalizer(TODAY)
        key = ("1-2-3", "2025", "100")
        sale = ala.normalize_transfer(norm, key, transfer("1-2-3", "2025", "100", 900000))
        self.assertEqual((sale["id"], sale["date"], sale["price"], sale["type"], sale["zip"], sale["area"], sale["group"],
                          sale["price_source"], sale["address"]),
                         ("doc-2025-100-1-2-3", "2025-05-02", 900000, SINGLE, "94611", "Oakland", "94611", "", "485 Park Blvd"))

    def test_several_parcels_or_a_non_home_are_left_out(self):
        norm = Normalizer(TODAY)
        self.assertIsNone(ala.normalize_transfer(norm, ("1", "2025", "1"), transfer("1", "2025", "1", 900000, parcels="2")))
        self.assertIsNone(ala.normalize_transfer(norm, ("1", "2025", "2"), transfer("1", "2025", "2", 900000, use="3100")))
        self.assertEqual(norm.rejected, {ala.R_SEVERAL: 1, ala.R_NOT_HOME: 1})


def held(total, date="", code="1100", zip_code="94611", city="Oakland"):
    return ala.Held(total, date, code, "1 Main St", city, zip_code)


class DetectionTests(unittest.TestCase):
    def judged(self, prev, cur, year=2025, factor=1.02):
        return dict(ala.detect(prev, cur, year, factor))

    def test_a_new_value_with_a_transfer_that_year_is_a_sale(self):
        self.assertEqual(self.judged({"A": held(500_000)}, {"A": held(1_200_000, "2024-08-15")}), {"A": None})

    def test_a_transfer_without_a_new_value_is_not(self):
        # a trust or spouse transfer: the value moved by the factor only (within 0.2%)
        self.assertEqual(self.judged({"A": held(500_000)}, {"A": held(510_400, "2024-08-15")}), {"A": ala.R_NO_CHANGE})

    def test_ownership_share_is_never_asked(self):
        self.assertNotIn("own", ala.Held.__slots__)

    def test_other_years_new_parcels_and_second_sales(self):
        prev = {"B": held(500_000, "2024-02-01"), "C": held(400_000)}
        cur = {"A": held(900_000, "2024-03-01"), "B": held(900_000, "2024-09-01"), "C": held(800_000, "2023-06-01")}
        self.assertEqual(self.judged(prev, cur), {"A": ala.R_NEW_PARCEL, "B": ala.R_TWICE})

    def test_a_document_on_several_parcels_is_not_a_sale(self):
        prev, cur = {"A": held(500_000)}, {"A": held(900_000, "2024-08-15")}
        cur["A"].doc = "2024-77"
        self.assertEqual(dict(ala.detect(prev, cur, 2025, 1.02, frozenset({"2024-77"}))), {"A": ala.R_SEVERAL})
        self.assertEqual(dict(ala.detect(prev, cur, 2025, 1.02, frozenset({"2024-78"}))), {"A": None})

    def test_document_numbers(self):
        self.assertEqual(ala.document({"Latest_Document_Prefix": "2024", "Latest_Document_Series": "123456"}), "2024-123456")
        self.assertEqual(ala.document({"Latest_Document_Prefix": "", "Latest_Document_Series": "000000"}), "")

    def test_factor_from_the_years_transfers(self):
        prev = {str(i): held(100_000 + i * 1000) for i in range(30)}
        cur = {k: held(round(v.total * 1.01036), "2020-03-01") for k, v in prev.items()}
        cur["0"] = held(900_000, "2020-03-01")
        self.assertAlmostEqual(ala.roll_factor(prev, cur), 1.01036, places=4)

    def test_inferred_price_and_marking(self):
        norm = Normalizer(TODAY)
        spring = ala.normalize_inferred(norm, "A", held(1_020_000, "2024-04-02"), 1.02)
        autumn = ala.normalize_inferred(norm, "B", held(1_020_000, "2024-10-02", code="7300"), 1.02)
        self.assertEqual((spring["price"], spring["price_source"], spring["id"]), (1_000_000, ROLL_PRICE, "roll-A-2024-04-02"))
        self.assertEqual((autumn["price"], autumn["type"], autumn["group"]), (1_020_000, CONDO, "94611"))


def row(id, date, price, type=SINGLE, parcel="", source="", key="Oakland|94611"):
    return {"id": id, "date": date, "month": date[:7], "price": price, "type": type, "parcel": parcel or id, "source": source,
            "key": key}


class PrepareTests(unittest.TestCase):
    def test_recorded_prices_from_the_first_recorded_day_and_inferred_before(self):
        rows = [row("r1", "2024-04-01", 900_000), row("i1", "2024-03-20", 800_000, source=ROLL_PRICE),
                row("i2", "2024-05-01", 850_000, source=ROLL_PRICE), row("i3", "2023-06-01", 700_000, source=ROLL_PRICE)]
        self.assertEqual([r["id"] for r in ala.prepare_rows(rows)], ["r1", "i1", "i3"])

    def test_an_inferred_sale_of_a_parcel_and_month_with_a_recorded_one_goes(self):
        rows = [row("r1", "2024-05-01", 900_000, parcel="P"), row("r0", "2024-03-03", 900_000, parcel="Q"),
                row("i1", "2024-03-01", 880_000, parcel="Q", source=ROLL_PRICE)]
        self.assertEqual([r["id"] for r in ala.prepare_rows(rows)], ["r1", "r0"])

    def test_inferred_prices_can_be_limited_to_some_home_types(self):
        rows = [row("r1", "2024-04-01", 900_000), row("i1", "2023-01-01", 500_000, CONDO, source=ROLL_PRICE),
                row("i2", "2023-01-01", 800_000, source=ROLL_PRICE)]
        self.assertEqual([r["id"] for r in ala.prepare_rows(rows, roll_types={SINGLE})], ["r1", "i2"])

    def test_one_document_under_two_parcel_ids_is_one_sale(self):
        rows = [{"id": "doc-2025-7-1-1-1", "date": "2025-05-02", "month": "2025-05", "parcel": "1-1-1", "source": "",
                 "area": "Oakland", "zip": "94611", "key": "Oakland|94611", "lat": None, "type": SINGLE, "price": 9},
                {"id": "doc-2025-7-1-1-9", "date": "2025-05-02", "month": "2025-05", "parcel": "1-1-9", "source": "",
                 "area": "Oakland", "zip": "94611", "key": "Oakland|94611", "lat": 37.8, "type": SINGLE, "price": 9},
                {"id": "doc-2025-8-1-1-2", "date": "2025-05-02", "month": "2025-05", "parcel": "1-1-2", "source": "",
                 "area": "Oakland", "zip": "94611", "key": "Oakland|94611", "lat": None, "type": SINGLE, "price": 9}]
        self.assertEqual([r["id"] for r in ala.prepare_rows(rows)], ["doc-2025-7-1-1-9", "doc-2025-8-1-1-2"])

    def test_the_list_is_dated_by_its_last_edit(self):
        self.assertEqual(ala.list_as_of({"transfers_edited": 1793909008712}), "2026-11-05")
        self.assertIsNone(ala.list_as_of({}))

    def test_area_keys(self):
        rows = [row("a", "2024-05-01", 1, key="Oakland|94611"), row("b", "2024-05-01", 1, key="Piedmont|94611"),
                row("c", "2024-05-01", 1, key="Oakland|")]
        self.assertEqual([r["key"] for r in ala.prepare_rows(rows)], ["Oakland 94611|", "Piedmont|", ""])

    def test_price_check_compares_both_over_the_months_both_cover(self):
        rows = [row(f"r{i}", "2024-06-01", 1_000_000 + i, parcel=f"P{i}") for i in range(30)]
        rows += [row(f"i{i}", "2024-06-01", 960_000 + i, parcel=f"P{i}", source=ROLL_PRICE) for i in range(25)]
        rows += [row("old", "2023-01-01", 10, source=ROLL_PRICE)]            # before the list: not compared
        check = ala.price_check(rows)
        year = next(y for y in check["byYear"] if y["key"] == [SINGLE, "2024"])
        self.assertEqual((year["inferred"], year["recorded"], year["gap"]), (25, 30, -4.0))
        self.assertEqual(check["homes"][SINGLE], {"inferred": 25, "matched": 25, "matchedPct": 100.0, "within2": 0.0, "within5": 100.0})
        self.assertIsNone(ala.price_check([row("r", "2024-06-01", 1)]))
        self.assertTrue(any(y["key"] == ["All homes", "2024"] and y["gap"] == -4.0 for y in check["byYear"]))


# ---- a fake ArcGIS host ------------------------------------------------------------------------------------------
def meta(fields, edited=1):
    return {"objectIdField": "OBJECTID", "maxRecordCount": 2,
            "fields": [{"name": "OBJECTID", "type": "esriFieldTypeOID"}] + [{"name": n, "type": t} for n, t in fields.items()],
            "editingInfo": {"dataLastEditDate": edited}}


def roll_row(oid, parcel, total, date, code="1100", doc=None):
    return {"OBJECTID": oid, "Print_Parcel": parcel, "Land": total // 2, "Imps": total - total // 2, "Latest_Document_Date": date,
            "Latest_Document_Prefix": "2024", "Latest_Document_Series": doc or f"{oid}{parcel[-1]}", "Use_Code": code, "Situs_Street_Number": "10", "Situs_Street_Name": "ELM ST", "Situs_Unit": "", "Situs_City": "BERKELEY",
            "Situs_Zip": "94703"}


class FakeArcGIS:
    """Two rolls (2024 as numbers and epoch dates, 2025 as text), a transfer list and the parcel layer; pages of 2."""

    def __init__(self, robots=None, transfers=None, refuse=False):
        self.robots, self.refuse = robots, refuse
        self.stats, self.slowed, self.posts = {"requests": 0}, {}, []
        self.transfers = transfers if transfers is not None else [
            {**transfer("1-1-1", "2025", "7", 1_000_000), "OBJECTID": 1},
            {**transfer("1-1-1", "2025", "7", 1_000_000), "OBJECTID": 2},             # the seller's copy
            {**transfer("1-1-2", "2025", "8", 0), "OBJECTID": 3}]
        self.rolls = {
            2024: [roll_row(1, "9-9-1", 500_000, MS("2010-01-01T00:00:00"), 1100), roll_row(2, "9-9-2", 400_000, None, 7300),
                   roll_row(3, "9-9-3", 300_000, MS("2001-01-01T00:00:00"), 1100), roll_row(4, "9-9-4", 200_000, None, 7300)],
            2025: [roll_row(1, "9-9-1", 510_000, "2024-05-01"), roll_row(2, "9-9-2", 900_000, "2024-09-01", "7300"),
                   roll_row(3, "9-9-3", 306_000, "2001-01-01"),
                   # a new value on a document shared with a common-area parcel (not a home): not a sale
                   roll_row(4, "9-9-4", 700_000, "2024-07-01", "7300", doc="555"), roll_row(5, "9-9-5", 0, "2024-07-01", "7390", doc="555")]}
        self.parcels = [{"APN": "9-9-2", "CENTROID_X": -13612305.79, "CENTROID_Y": 4557425.53, "SitusCity": "ASHLAND", "SitusZip": "94578"},
                        {"APN": "1-1-1", "CENTROID_X": -13612305.79, "CENTROID_Y": 4557425.53, "SitusCity": "OAKLAND", "SitusZip": "94611"}]

    def slow_host(self, host, seconds):
        self.slowed[host] = seconds

    def get_bytes(self, url):
        if self.robots is None:
            raise FetchError(f"{ala.HOST} returned 403: Invalid URL")
        if isinstance(self.robots, int):
            raise FetchError(f"{ala.HOST} returned {self.robots}: busy")
        return self.robots.encode()

    def layer_rows(self, url):
        if ala.TRANSFERS in url:
            return self.transfers
        if ala.PARCELS in url:
            return self.parcels
        return self.rolls[int(re.search(r"Roll_(\d{4})_to", url).group(1))]

    def get_json(self, url, params):
        self.stats["requests"] += 1
        if url == ala.BASE:
            return {"services": [{"name": ala.roll_service(y)} for y in (2024, 2025)] + [{"name": ala.TRANSFERS}]}
        if url.endswith("/FeatureServer"):
            return {"tables": [{"id": 1}]} if ala.TRANSFERS in url else {"layers": [{"id": 0}]}
        if not url.endswith("/query"):
            if "Roll_2024" in url:
                return meta({"Use_Code": "esriFieldTypeInteger", "Latest_Document_Date": "esriFieldTypeDate"})
            return meta({"Use_Code": "esriFieldTypeString"})
        if self.refuse:
            return {"error": {"code": 403, "message": "You do not have permissions"}}
        where = params["where"]
        last = int(re.search(r"OBJECTID > (-?\d+)", where).group(1))
        rows = [r for r in self.layer_rows(url) if r["OBJECTID"] > last]
        years = re.search(r"DATE '(\d{4})-01-01' AND Latest_Document_Date < DATE '(\d{4})", where)
        if years:
            rows = [r for r in rows if str(r["Latest_Document_Date"] or "")[:4] == years.group(1)]
        return {"features": [{"attributes": r} for r in rows[:2]], "exceededTransferLimit": len(rows) > 2}

    def post_json(self, url, form):
        self.stats["requests"] += 1
        self.posts.append(form["where"])
        key, values = re.match(r"(\w+) IN \((.*)\)", form["where"]).groups()
        wanted = set(re.findall(r"'([^']*)'", values))
        return {"features": [{"attributes": r} for r in self.layer_rows(url) if r.get(key) in wanted]}


class HarvestTests(unittest.TestCase):
    def ctx(self, root, client, state=None, full=True):
        return Context(client=client, store=Store(root), state=state if state is not None else {}, since="2019-01-01",
                       full=full, today=TODAY, log=lambda m: None)

    def test_harvest_stores_recorded_and_inferred_sales(self):
        with tempfile.TemporaryDirectory() as root:
            client = FakeArcGIS()
            ctx = self.ctx(root, client)
            ala.harvest(ctx)
            rows = {r["id"]: r for r in ctx.store.iter_rows(ala.CITY)}
            self.assertEqual(sorted(rows), ["doc-2025-7-1-1-1", "roll-9-9-2-2024-09-01"])
            rec, inf = rows["doc-2025-7-1-1-1"], rows["roll-9-9-2-2024-09-01"]
            self.assertEqual((rec["price"], rec["price_source"], rec["lat"][:5]), ("1000000", "", "37.84"))
            # the area is the parcel's today (the roll named it Berkeley 94703); the sale keeps its own ZIP
            self.assertEqual((inf["price"], inf["price_source"], inf["type"], inf["zip"], inf["area"], inf["group"]),
                             ("900000", ROLL_PRICE, CONDO, "94703", "Ashland", "94578"))
            self.assertEqual(ctx.state["rolls"]["2025"]["factor"], 1.02)
            self.assertEqual(client.slowed[ala.HOST], ala.PACE)
            # the earlier roll was asked only for the year's transferred parcels
            self.assertTrue(any("9-9-1" in w and "Print_Parcel" in w for w in client.posts))

    def test_no_owner_names_are_requested(self):
        for fields in (ala.TRANSFER_FIELDS, ala.ROLL_FIELDS, ala.PREV_FIELDS):
            self.assertNotRegex(fields.lower(), r"name_type|owner|attention|mailing|\bname\b")

    def test_recorded_sales_stay_when_the_list_rolls_on(self):
        with tempfile.TemporaryDirectory() as root:
            state = {}
            ala.harvest(self.ctx(root, FakeArcGIS(), state))
            later = FakeArcGIS(transfers=[{**transfer("1-1-5", "2026", "3", 1_200_000, date="2026-03-01"), "OBJECTID": 9}])
            ala.harvest(self.ctx(root, later, state, full=False))
            ids = {r["id"] for r in Store(root).iter_rows(ala.CITY)}
            self.assertIn("doc-2025-7-1-1-1", ids)                 # gone from the list, kept in the store
            self.assertIn("doc-2026-3-1-1-5", ids)
            # the rolls were unchanged: not read again
            self.assertEqual(state["rolls"]["2025"]["sales"], 1)

    def test_a_sale_withdrawn_inside_the_lists_window_goes(self):
        with tempfile.TemporaryDirectory() as root:
            state = {}
            first = FakeArcGIS(transfers=[{**transfer("1-1-1", "2025", "7", 1_000_000), "OBJECTID": 1},
                                          {**transfer("1-1-3", "2025", "8", 800_000, date="2025-06-01"), "OBJECTID": 2},
                                          {**transfer("1-1-6", "2024", "5", 700_000, date="2024-04-03"), "OBJECTID": 3}])
            ala.harvest(self.ctx(root, first, state))
            # later: the list starts in 2025; 1-1-3's price was blanked (not a sale after all); 1-1-1 is unchanged
            later = FakeArcGIS(transfers=[{**transfer("1-1-1", "2025", "7", 1_000_000), "OBJECTID": 1},
                                          {**transfer("1-1-3", "2025", "8", 0, date="2025-06-01"), "OBJECTID": 2},
                                          {**transfer("1-1-4", "2025", "9", 900_000, date="2025-04-01"), "OBJECTID": 3}])
            ctx = self.ctx(root, later, state, full=False)
            ala.harvest(ctx)
            ids = {r["id"] for r in Store(root).iter_rows(ala.CITY)}
            self.assertNotIn("doc-2025-8-1-1-3", ids)               # withdrawn inside the window: gone
            self.assertIn("doc-2024-5-1-1-6", ids)                  # older than the window: rolled out, kept
            self.assertIn("doc-2025-7-1-1-1", ids)
            self.assertIn("doc-2025-9-1-1-4", ids)

    def test_a_short_list_read_removes_nothing(self):
        with tempfile.TemporaryDirectory() as root:
            state = {}
            many = [{**transfer(f"1-1-{i}", "2025", str(10 + i), 900_000 + i), "OBJECTID": i} for i in range(1, 7)]
            ala.harvest(self.ctx(root, FakeArcGIS(transfers=many), state))
            ala.harvest(self.ctx(root, FakeArcGIS(transfers=many[:2]), state, full=False))
            self.assertEqual(len(list(Store(root).iter_rows(ala.CITY))), 6 + 1)     # 6 recorded + 1 inferred

    def test_a_rebuild_keeps_recorded_sales_that_left_the_list(self):
        from engine.__main__ import wipe_for_rebuild
        with tempfile.TemporaryDirectory() as root:
            state = {}
            ala.harvest(self.ctx(root, FakeArcGIS(), state))
            Store(root).upsert("philadelphia", [{"id": "x", "date": "2025-01-02", "price": 1, "type": SINGLE}])
            with mock.patch("engine.__main__.log"):
                wipe_for_rebuild(root, [ala.CITY, "philadelphia"])
            self.assertFalse(os.path.exists(os.path.join(root, "philadelphia")))      # other cities start again
            # the full re-pull (a rebuild runs the harvest in full) finds a list that has rolled on
            later = FakeArcGIS(transfers=[{**transfer("1-1-5", "2026", "3", 1_200_000, date="2026-03-01"), "OBJECTID": 9}])
            ala.harvest(self.ctx(root, later, {}, full=True))
            store = Store(root)
            self.assertIn("doc-2025-7-1-1-1", {r["id"] for r in store.iter_rows(ala.CITY)})
            # and the site's build still uses it
            with mock.patch.object(ala, "locate", lambda ctx, sales: 0):
                rows = analytics.load(store, ala.CITY)
            self.assertIn("doc-2025-7-1-1-1", {r["id"] for r in rows})

    def test_a_robots_403_means_no_rules_but_a_server_error_stops(self):
        with tempfile.TemporaryDirectory() as root:
            ala.check_robots(self.ctx(root, FakeArcGIS()))
            with self.assertRaises(FetchError):
                ala.check_robots(self.ctx(root, FakeArcGIS(robots=503)))
            with self.assertRaises(FetchError):
                ala.check_robots(self.ctx(root, FakeArcGIS(robots="User-agent: *\nDisallow: /\n")))

    def test_a_refusal_stops_the_harvest(self):
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaises(FetchError):
                ala.harvest(self.ctx(root, FakeArcGIS(refuse=True)))


class ArcGISTests(unittest.TestCase):
    layer = {"url": "https://h/x/FeatureServer/0", "oid": "OBJECTID", "max": 2, "types": {}, "edited": 1}

    def test_keyset_pages(self):
        client = FakeArcGIS()
        rows = list(arcgis_pages(client, {**self.layer, "url": f"{ala.BASE}/{ala.roll_service(2025)}/FeatureServer/0"},
                                 "Print_Parcel", "1=1"))
        self.assertEqual([r["OBJECTID"] for r in rows], [1, 2, 3, 4, 5])

    def test_batches_never_exceed_a_page(self):
        client = FakeArcGIS()
        list(arcgis_post_rows(client, {**self.layer, "url": f"{ala.BASE}/{ala.PARCELS}/FeatureServer/0"}, "APN", "APN",
                              ["a", "b", "c", "o'k"], batch=1000))
        self.assertEqual(len(client.posts), 2)
        self.assertIn("'o''k'", client.posts[1])                   # quoted, never pasted raw

    def test_errors_inside_a_response_are_retried_then_raised(self):
        class Busy:
            calls = 0

            def get_json(self, url, params):
                Busy.calls += 1
                return {"error": {"code": 500, "message": "busy"}}
        with self.assertRaises(FetchError):
            arcgis_json(Busy(), "u", {}, pause=lambda s: None)
        self.assertEqual(Busy.calls, 4)

    def test_the_socrata_token_goes_only_to_the_listed_socrata_portals(self):
        from engine.http import SOCRATA_HOSTS, Client
        seen = {}

        class Resp:
            headers = {}

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self, n):
                return b"{}"

        def opener(req, timeout):
            seen[urllib.parse.urlsplit(req.full_url).netloc] = dict(req.header_items())
            return Resp()
        others = ["https://services5.arcgis.com/x/query", "https://phl.carto.com/api/v2/sql", "https://www.sf.gov/x",
                  "https://media.api.sf.gov/documents/x", "https://files.zillowstatic.com/x.csv", "https://api.census.gov/x",
                  "https://example.test/x", "https://data.cityofnewyork.us.evil.test/x", "https://data.cityofnewyork.us:8443/x"]
        with mock.patch.dict(os.environ, {"SOCRATA_APP_TOKEN": "t0ken"}), mock.patch("urllib.request.urlopen", opener):
            client = Client(min_interval=0)
            for url in others + [f"https://{h}/resource/x.json" for h in SOCRATA_HOSTS]:
                client.get_json(url, {"f": "json"})
        for url in others:
            host = urllib.parse.urlsplit(url).netloc
            self.assertNotIn("X-app-token", seen[host], host)
            self.assertNotIn("t0ken", str(seen[host]))
        for host in SOCRATA_HOSTS:
            self.assertEqual(seen[host]["X-app-token"], "t0ken")


class SwitchOutputTests(unittest.TestCase):
    """The same county through December 2025: every change back from it spans the switch (April 2024)."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        store = Store(os.path.join(cls.tmp.name, "store"))
        cls.rows = [r for r in fixture_rows() if r["date"] < "2026-01"]
        store.upsert(ala.CITY, cls.rows)
        cls.out = os.path.join(cls.tmp.name, "out")
        analytics.build_city(store, ala.CITY, cls.out)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def read(self, name):
        with open(os.path.join(self.out, ala.CITY, name)) as f:
            return json.load(f)

    def med(self, est, lo, hi, key=None):
        vals = sorted(r["price"] for r in self.rows if (r["price_source"] == ROLL_PRICE) == est and lo <= r["date"][:7] <= hi
                      and (key is None or r["group"] == key))
        return analytics.quantile(vals, 0.5)

    def test_growth_across_the_switch_is_estimate_to_estimate(self):
        areas = self.read("areas.json")
        self.assertEqual(areas["through"], "2025-12")
        like = analytics.pct_change(self.med(True, "2025-01", "2025-12"), self.med(True, "2020-01", "2020-12"))
        mixed = analytics.pct_change(self.med(False, "2025-01", "2025-12"), self.med(True, "2020-01", "2020-12"))
        self.assertGreater(mixed - like, 2)                 # recorded prices run 3% above the estimates here
        self.assertEqual(areas["cityGrowth"]["median5"], like)
        # 2024 straddles the switch: the 1-year change is 2024 estimates to 2025 estimates
        self.assertEqual(areas["cityGrowth"]["median1"],
                         analytics.pct_change(self.med(True, "2025-01", "2025-12"), self.med(True, "2024-01", "2024-12")))
        oak = next(a for a in areas["areas"] if a["key"] == "Oakland 94611|")
        self.assertEqual(oak["change5y"], analytics.pct_change(round(self.med(True, "2025-01", "2025-12", "94611")),
                                                               round(self.med(True, "2020-01", "2020-12", "94611"))))
        self.assertEqual(oak["change5ySales"], 96)
        # levels stay as shown: the 12-month median is the recorded one
        self.assertEqual(oak["median12"], round(self.med(False, "2025-01", "2025-12", "94611")))
        kpi = self.read("overview.json")["types"]["All homes"]["kpi"]
        self.assertEqual(kpi["median12YoY"], areas["cityGrowth"]["median1"])
        self.assertEqual(kpi["median12"], round(self.med(False, "2025-01", "2025-12")))
        series = self.read("area-series.json")["areas"]["Oakland 94611|"]["kpi"]
        self.assertEqual(series["medianYoY"], oak["medianYoY"])

    def test_no_change_in_the_number_of_sales_spans_the_switch(self):
        self.assertIsNone(self.read("overview.json")["types"]["All homes"]["kpi"]["salesYoY"])
        self.assertTrue(all(a["salesYoY"] is None for a in self.read("areas.json")["areas"]))
        self.assertTrue(all(a["kpi"]["salesYoY"] is None for a in self.read("area-series.json")["areas"].values()))
        sold = self.read("sold.json")                 # July-December 2025 against July-December 2024: both recorded
        self.assertTrue(any(a["salesChange"] is not None for a in sold["areas"]))


class PriceBasisTests(unittest.TestCase):
    def test_which_prices_a_change_uses(self):
        est = [{"month": "2025-12", "key": "A|", "type": SINGLE, "price": 1}]
        b = analytics.PriceBasis("2024-04", est)
        self.assertEqual(b.kind(("2025-01", "2025-12"), ("2024-04", "2024-12")), "shown")    # both recorded
        self.assertEqual(b.kind(("2023-01", "2023-12"), ("2020-01", "2020-12")), "shown")    # both estimated
        self.assertEqual(b.kind(("2025-01", "2025-12"), ("2020-01", "2020-12")), "est")      # across the switch
        self.assertEqual(b.kind(("2025-01", "2025-12"), ("2024-01", "2024-12")), "est")      # one straddles it
        self.assertIsNone(b.kind(("2025-04", "2026-03"), ("2020-04", "2021-03")))          # no estimates for 2026
        self.assertEqual(analytics.PriceBasis().kind(("2025-01", "2025-12"), ("2020-01", "2020-12")), "shown")

    def test_a_repeat_sale_across_the_switch_compares_two_estimates(self):
        def sale(parcel, date, price):
            return {"date": date, "month": date[:7], "price": price, "type": SINGLE, "parcel": parcel, "key": "A|",
                    "address": f"{parcel} Elm St"}
        # shown: estimates before April 2024, recorded after
        rows = [sale("P", "2022-03-01", 800_000), sale("P", "2025-03-01", 1_100_000),
                sale("Q", "2021-05-01", 500_000), sale("Q", "2025-06-01", 700_000),
                sale("R", "2024-05-01", 600_000), sale("R", "2025-09-01", 660_000)]
        # every estimate held, the overlap included (Q's 2025 sale was not on the roll)
        est = [sale("P", "2022-03-01", 800_000), sale("P", "2025-03-04", 1_000_000), sale("Q", "2021-05-01", 500_000),
               sale("R", "2024-05-02", 590_000), sale("R", "2025-09-01", 640_000)]
        pairs, _ = analytics.repeat_pairs(rows, "2025-12", "2024-04", est)
        ratios = sorted(round(__import__("math").exp(p[2]), 4) for p in pairs)
        # P: estimate to estimate (not to the recorded 1.1M); Q: no estimate at the far end, left out; R: both recorded
        self.assertEqual(ratios, [1.1, 1.25])
        pairs, _ = analytics.repeat_pairs(rows, "2025-12")                 # any other city: shown prices
        self.assertEqual(sorted(round(__import__("math").exp(p[2]), 4) for p in pairs), [1.1, 1.375, 1.4])


# ---- the site files ----------------------------------------------------------------------------------------------
def fixture_rows():
    """Recorded sales from April 2024, inferred ones (some overlapping) from 2019; two ZIP areas."""
    norm, rows = Normalizer(TODAY), []
    for year in range(2019, 2027):
        for month in range(1, 13):
            date0 = f"{year}-{month:02d}"
            if date0 > "2026-03":
                break
            for z, zip_code in enumerate(("94611", "94703")):
                for k in range(8):
                    price = 900_000 + (year - 2019) * 30_000 + z * 100_000 + k * 5_000
                    common = dict(date=f"{date0}-{10 + k:02d}", type=SINGLE if k % 3 else CONDO, address=f"{k} Elm St",
                                  zip=zip_code, area="Oakland" if z == 0 else "Berkeley", group=zip_code, lat=37.8, lon=-122.25)
                    if date0 >= "2024-04":
                        rows.append(norm.sale(id=f"doc-{date0}-{z}-{k}", price=price, parcel=f"P{date0}{z}{k}", **common))
                    if date0 < "2026-01":
                        rows.append(norm.sale(id=f"roll-{date0}-{z}-{k}", price=round(price * 0.97), parcel=f"P{date0}{z}{k}",
                                              price_source=ROLL_PRICE, **common))
    return rows


class OutputTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        store = Store(os.path.join(cls.tmp.name, "store"))
        store.upsert(ala.CITY, fixture_rows())
        cls.out = os.path.join(cls.tmp.name, "out")
        cls.facts = analytics.build_city(store, ala.CITY, cls.out)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def read(self, name):
        with open(os.path.join(self.out, ala.CITY, name)) as f:
            return json.load(f)

    def test_files_say_from_when_prices_are_recorded(self):
        for name in ("overview.json", "areas.json", "sales.json", "area-series.json", "sold.json"):
            self.assertEqual(self.read(name)["recordedFrom"], "2024-04-10", name)
        self.assertNotIn("priceSource", self.read("overview.json"))       # not every price is estimated

    def test_inferred_prices_are_used_only_before_the_recorded_ones(self):
        import csv
        import gzip
        with gzip.open(os.path.join(self.out, ala.CITY, "sales.csv.gz"), "rt") as f:
            rows = list(csv.DictReader(f))
        est = [r for r in rows if r["price_source"] == ROLL_PRICE]
        rec = [r for r in rows if r["price_source"] == "recorded"]
        self.assertTrue(est and rec)
        self.assertLess(max(r["date"] for r in est), "2024-04-10")
        self.assertEqual(min(r["date"] for r in rec), "2024-04-10")
        self.assertEqual(len(rows), self.facts["rows"])

    def test_the_comparison_is_published(self):
        check = self.facts["priceCheck"]
        self.assertNotIn("byArea", check)                                    # index.json stays small
        year = next(y for y in check["byYear"] if y["key"] == [SINGLE, "2025"])
        self.assertAlmostEqual(year["gap"], -3.0, delta=0.2)
        full = self.read("price-check.json")
        self.assertTrue(any(a["key"][1] == ala.area_names()["Oakland 94611"] for a in full["byArea"]))

    def test_areas_are_city_and_zip_shown_without_the_zip(self):
        areas = self.read("areas.json")["areas"]
        self.assertEqual({(a["key"], a["group"]) for a in areas}, {("Oakland 94611|", ""), ("Berkeley 94703|", "")})
        shown = ala.area_names()
        self.assertEqual({a["name"] for a in areas}, {shown["Oakland 94611"], shown["Berkeley 94703"]})
        for a in areas:
            self.assertNotRegex(a["name"], r"\b9\d{4}\b")              # the ZIP is shown beside the name, not in it
            self.assertEqual(a["zips"], [a["key"][-6:-1]])

    def test_the_condo_series_starts_at_recorded_prices(self):
        overview = self.read("overview.json")
        months = overview["months"]
        first = months.index("2024-04")
        condo, house, every = (overview["types"][t]["series"]["median"] for t in (CONDO, SINGLE, "All homes"))
        self.assertTrue(all(v is None for v in condo[:first]) and condo[first + 1] is not None)
        self.assertIsNotNone(house[first - 6])
        self.assertIsNotNone(every[first - 6])          # condo estimates still count in the all-homes figures

    def test_changes_with_both_ends_recorded_use_recorded_prices_and_none_without_a_basis(self):
        areas = self.read("areas.json")
        self.assertEqual(areas["through"], "2026-03")
        rows = fixture_rows()
        rec = lambda lo, hi: analytics.quantile(sorted(r["price"] for r in rows if not r["price_source"] and lo <= r["date"][:7] <= hi), 0.5)  # noqa: E731
        self.assertEqual(areas["cityGrowth"]["median1"], analytics.pct_change(rec("2025-04", "2026-03"), rec("2024-04", "2025-03")))
        # five years back from March 2026: the estimates stop in December 2025, so there is no like-for-like change
        self.assertIsNone(areas["cityGrowth"]["median5"])
        self.assertTrue(all(a["change5y"] is None and a["change5ySales"] is None for a in areas["areas"]))

    def test_estimates_in_the_overlap_are_never_shown_or_counted(self):
        overview = self.read("overview.json")
        months = overview["months"]
        counts = overview["types"]["All homes"]["series"]["count"]
        self.assertEqual(counts[months.index("2025-06")], 16)         # recorded sales only, no estimates added
        self.assertEqual(self.read("areas.json")["areas"][0]["sales12"], 96)

    def test_no_size_figures(self):
        self.assertIsNone(self.read("overview.json")["types"]["All homes"]["kpi"]["ppsf"])



if __name__ == "__main__":
    unittest.main()
