"""engine/last_sales.py: the latest recorded sale of a listed address, for the card's "Last sold" line only.
Hand-made records only: nothing here was downloaded."""
import json
import tempfile
import unittest
from pathlib import Path

from engine import last_sales as ls

TODAY = "2026-12-07"


def parcel(p="123456700", loc="1214 S 21ST ST", unit=None, zip_code="19146", cat="SINGLE FAMILY", sale_date=None,
           price=None, bp=None, lat=39.94, lng=-75.18):
    return {"p": p, "loc": loc, "unit": unit, "zip": zip_code, "cat": cat, "sale_date": sale_date, "sale_price": price,
            "bp": bp, "lat": lat, "lng": lng}


def deed(doc, date, price, opa="123456700", address="1214 S 21ST ST", kind="DEED", pc=1, unit=None, zip_code="19146"):
    return {"document_id": doc, "document_type": kind, "display_date": date, "total_consideration": price,
            "property_count": pc, "opa_account_num": opa, "street_address": address, "unit_num": unit,
            "zip_code": zip_code}


class SharedRules(unittest.TestCase):
    def test_nominal_prices_placeholder_dates_and_old_years_do_not_count(self):
        self.assertTrue(ls.qualifies("2004-05-06", 150000, TODAY))
        for price in (0, 1, 10, 100, 9999, None, 200_000_000):
            self.assertFalse(ls.qualifies("2004-05-06", price, TODAY), price)
        for date in ("1900-01-01", "1999-01-01", "1949-12-31", "0182-02-06", "", "2027-03-01"):
            self.assertFalse(ls.qualifies(date, 150000, TODAY), date)
        # Cook County dates older sales to the month: 2006-01-01 is January 2006, a real sale
        self.assertTrue(ls.qualifies("2006-01-01", 165000, TODAY))
        # a placeholder date is never shown, but it is still a later transfer with a price
        self.assertTrue(ls.real("1999-01-01", 150000, TODAY))
        rows = [{"pin": "1", "class": "203", "sale_date": d, "sale_price": p, "is_multisale": False,
                 "sale_filter_deed_type": False, "sale_filter_same_sale_within_365": False}
                for d, p in (("2005-02-01T00:00:00.000", "117000"), ("2006-01-01T00:00:00.000", "165000"))]
        self.assertEqual(ls._latest(ls.chicago_sales(rows, TODAY))["price"], 165000)

    def test_two_prices_on_the_last_day_give_nothing(self):
        self.assertIsNone(ls._latest([{"date": "2010-01-02", "price": 1}, {"date": "2010-01-02", "price": 2}]))
        self.assertEqual(ls._latest([{"date": "2009-01-02", "price": 1}, {"date": "2010-01-02", "price": 2}])["price"], 2)

    def test_address_key_needs_a_house_number_and_a_zip(self):
        self.assertEqual(ls.address_key({"address": "1214 S 21st St #2B Philadelphia, PA 19146"}, "philadelphia"),
                         ("1214", "S 21 ST", "2B", "19146"))
        self.assertIsNone(ls.address_key({"address": "S 21st St Philadelphia, PA"}, "philadelphia"))
        self.assertIsNone(ls.address_key({"address": "1214 S 21st St"}, "philadelphia"))


class PhiladelphiaTests(unittest.TestCase):
    key = ("1214", "S 21 ST", "", "19146")

    def test_the_one_parcel_at_the_address_zip_and_unit(self):
        p = parcel()
        self.assertIs(ls.phl_parcel_for(self.key, [p, parcel(p="9", zip_code="19103")])[0], p)
        self.assertIsNone(ls.phl_parcel_for(self.key, [parcel(zip_code="19103")])[0])
        units = [parcel(p="1", unit="0601E"), parcel(p="2", unit="0602")]
        # a listing without a unit at a building with units gets nothing; its own unit matches in full
        self.assertEqual(ls.phl_parcel_for(self.key, units)[1], "building with units; the listing gives none")
        self.assertEqual(ls.phl_parcel_for(("1214", "S 21 ST", "601E", "19146"), units)[0]["p"], "1")
        self.assertIsNone(ls.phl_parcel_for(("1214", "S 21 ST", "601", "19146"), units)[0])
        self.assertIsNone(ls.phl_parcel_for(self.key, [parcel(cat="MIXED USE")])[0])

    def test_latest_plain_deed_of_one_property(self):
        deeds = [deed(1, "2004-03-02T10:00:00Z", 85000), deed(2, "2011-06-01T08:00:00Z", 1),
                 deed(3, "2012-06-01T08:00:00Z", 90000, kind="DEED SHERIFF"),
                 deed(4, "2013-06-01T08:00:00Z", 400000, pc=3), deed(5, "2009-07-01T08:00:00Z", 120000)]
        # a later sheriff's deed and a deed of several properties, each with a real price: the home changed hands
        # since its last market sale, so it gets nothing rather than the older sale
        a = ls.phl_decide(parcel(sale_date="2013-06-01T04:00:00Z", price=400000, bp="4"), deeds, set(), TODAY)
        self.assertIsNone(a["sale"])
        # the latest such transfer is kept as what it is, its price only because it is labelled the whole deed's,
        # with the ordinary sale before it
        self.assertEqual(a["transfer"], {"date": "2013-06-01", "price": 400000, "kind": "multi", "ref": "deed 4"})
        self.assertEqual(a["before"]["date"], "2009-07-01")
        a = ls.phl_decide(parcel(), deeds[:4] + [deeds[4]] + [deed(8, "2014-06-01T08:00:00Z", 4000, kind="SHERIFF'S DEED")],
                          set(), TODAY)
        self.assertEqual(a["transfer"], {"date": "2014-06-01", "price": None, "kind": "sheriff", "ref": "deed 8"})
        a = ls.phl_decide(parcel(), [deed(9, "2014-06-01T08:00:00Z", 45000, kind="DEED SHERIFF")], set(), TODAY)
        self.assertEqual((a["transfer"]["price"], a.get("before")), (45000, None))      # a sheriff's sale, no sale before
        a = ls.phl_decide(parcel(), [deed(9, "2014-06-01T08:00:00Z", 45000, kind="DEED MISCELLANEOUS")], set(), TODAY)
        self.assertEqual((a["transfer"]["kind"], a["transfer"]["price"]), ("other", None))   # no price for an unnamed one
        # earlier ones (and a later $1 transfer) do not matter
        deeds = [deeds[0], deeds[1], deeds[4], deed(6, "2001-06-01T08:00:00Z", 90000, kind="DEED SHERIFF")]
        a = ls.phl_decide(parcel(sale_date="2011-06-01T04:00:00Z", price=1, bp="2"), deeds, set(), TODAY)
        self.assertEqual(a["sale"], {"date": "2009-07-01", "price": 120000, "ref": "deed 5"})

    def test_deed_times_are_read_as_philadelphia_days(self):
        a = ls.phl_decide(parcel(bp="7"), [deed(7, "2025-02-05T04:33:02Z", 346500)], set(), TODAY)
        self.assertEqual(a["sale"]["date"], "2025-02-04")

    def test_property_record_before_the_deed_file(self):
        p = parcel(sale_date="1987-08-07T04:00:00Z", price=59000, bp="0855122")
        self.assertEqual(ls.phl_decide(p, [], set(), TODAY)["sale"]["date"], "1987-08-07")
        # a nominal latest sale hides any earlier price: nothing
        self.assertIsNone(ls.phl_decide(parcel(sale_date="1987-08-07T04:00:00Z", price=1, bp="1"), [], set(), TODAY)["sale"])
        # a deed shared with other parcels: not a price for this home
        self.assertIsNone(ls.phl_decide(p, [], {("0855122", "1987-08-07", 59000)}, TODAY)["sale"])

    def test_newer_unconfirmed_record_sale_leaves_the_home_without_an_answer(self):
        p = parcel(sale_date="2026-10-01T04:00:00Z", price=300000, bp="99")
        a = ls.phl_decide(p, [deed(1, "2004-03-02T10:00:00Z", 85000)], set(), TODAY)
        self.assertIsNone(a["sale"])
        # ...but a later nominal transfer on the record does not
        p = parcel(sale_date="2020-10-01T04:00:00Z", price=1, bp="99")
        self.assertEqual(ls.phl_decide(p, [deed(1, "2004-03-02T10:00:00Z", 85000)], set(), TODAY)["sale"]["price"], 85000)

    def test_deeds_that_disagree_about_the_home(self):
        p = parcel()
        own, odd = ls.phl_deeds_of(p, [
            deed(1, "2004-03-02T10:00:00Z", 85000),                              # linked and at the address
            deed(2, "2005-03-02T10:00:00Z", 85000, opa=None),                    # at the address, not linked
            deed(3, "2006-03-02T10:00:00Z", 85000, opa=None, address="1216 S 21ST ST"),     # another home
            deed(4, "2026-05-18T10:00:00Z", 111100, opa="999999999"),            # this address, another parcel
            deed(5, "2007-03-02T10:00:00Z", 85000, opa=None, address="1214 S 21ST ST UNIT 2")])   # a unit
        self.assertEqual([d["document_id"] for d in own], [1, 2])
        self.assertEqual([d["document_id"] for d in odd], [4])
        self.assertIsNone(ls.phl_decide(p, own, set(), TODAY, odd)["sale"])
        self.assertEqual(ls.phl_decide(p, own, set(), TODAY, [])["sale"]["date"], "2005-03-02")


class NewYorkTests(unittest.TestCase):
    def test_queens_numbers_are_asked_both_ways(self):
        self.assertIn("86-15", ls._nyc_numbers("8615"))
        self.assertEqual(ls._nyc_numbers("98"), ["98"])

    def test_lot_kinds(self):
        self.assertEqual(ls.nyc_kind({"bldgclass": "A1", "lot": "31"}), "Single family")
        self.assertEqual(ls.nyc_kind({"bldgclass": "R4", "lot": "7501"}), "Condo")
        self.assertEqual(ls.nyc_kind({"bldgclass": "D4", "lot": "1"}), "Co-op")
        self.assertIsNone(ls.nyc_kind({"bldgclass": "C2", "lot": "1"}))

    def test_one_lot_at_the_address(self):
        lots = [{"bbl": "1", "address": "86-15 125 STREET", "zipcode": "11418"},
                {"bbl": "2", "address": "86-15 127 STREET", "zipcode": "11418"}]
        self.assertEqual(ls.nyc_lot_for(("8615", "125 ST", "", "11418"), lots)[0]["bbl"], "1")
        self.assertIsNone(ls.nyc_lot_for(("8615", "125 ST", "", "11419"), lots)[0])

    def test_deed_of_one_whole_home_lot(self):
        legal = {"borough": "4", "block": "9279", "lot": "112", "property_type": "D1"}
        legals = {"A": [legal], "B": [legal, {**legal, "lot": "113"}], "C": [{**legal, "property_type": "OF"}],
                  "D": [{**legal, "partial_lot": "P"}], "E": [legal], "F": [legal]}
        masters = [{"document_id": "A", "doc_type": "DEED", "document_date": "2005-04-01T00:00:00.000", "document_amt": "400000"},
                   {"document_id": "B", "doc_type": "DEED", "document_date": "2010-04-01T00:00:00.000", "document_amt": "900000"},
                   {"document_id": "C", "doc_type": "DEED", "document_date": "2011-04-01T00:00:00.000", "document_amt": "900000"},
                   {"document_id": "D", "doc_type": "DEED", "document_date": "2012-04-01T00:00:00.000", "document_amt": "900000"},
                   {"document_id": "E", "doc_type": "DEED", "document_date": "2013-04-01T00:00:00.000", "document_amt": "10"},
                   {"document_id": "F", "doc_type": "DEED, LE", "document_date": "2014-04-01T00:00:00.000", "document_amt": "900000"}]
        later = []
        found = ls.nyc_deed_sales("4-9279-112", legals, masters, TODAY, later)
        self.assertEqual([(f["date"], f["price"]) for f in found], [("2005-04-01", 400000)])
        self.assertEqual(sorted((t["date"], t["kind"]) for t in later),
                         [("2010-04-01", "multi"), ("2011-04-01", "nonhome"), ("2012-04-01", "partial"),
                          ("2014-04-01", "other")])

    def test_coop_sales_match_the_apartment(self):
        rows = [{"borough": "1", "block": "1879", "lot": "36", "address": "200 WEST 108 STREET, 7D", "apartment_number": "7D",
                 "building_class_category": "10 COOPS - ELEVATOR APARTMENTS", "sale_price": "470000",
                 "sale_date": "2017-09-03T00:00:00.000"},
                {"borough": "1", "block": "1879", "lot": "36", "address": "200 WEST 108 STREET, 7E", "apartment_number": "7E",
                 "building_class_category": "10 COOPS - ELEVATOR APARTMENTS", "sale_price": "520000",
                 "sale_date": "2018-09-03T00:00:00.000"}]
        found = ls.nyc_coop_sales(("200", "W 108 ST", "7D", "10025"), rows, TODAY)
        self.assertEqual([f["price"] for f in found], [470000])
        self.assertEqual(ls.nyc_coop_sales(("200", "W 108 ST", "", "10025"), rows, TODAY), [])


class ChicagoTests(unittest.TestCase):
    rows = [{"pin": "17102020780000", "prop_address_full": "680 N LAKE SHORE DR", "prop_address_zipcode_1": "60611"},
            {"pin": "17102020631088", "prop_address_full": "680 N LAKE SHORE DR 1001", "prop_address_zipcode_1": "60611"},
            {"pin": "25052150010000", "prop_address_full": "9911 S PEORIA ST", "prop_address_zipcode_1": "60643"}]

    def test_strict_unit_and_zip(self):
        self.assertEqual(ls.chicago_pin_for(("680", "N LAKE SHORE DR", "1001", "60611"), self.rows)[0], "17102020631088")
        self.assertIsNone(ls.chicago_pin_for(("680", "N LAKE SHORE DR", "", "60611"), self.rows)[0])
        self.assertEqual(ls.chicago_pin_for(("9911", "S PEORIA ST", "", "60643"), self.rows)[0], "25052150010000")
        self.assertIsNone(ls.chicago_pin_for(("9911", "S PEORIA ST", "", "60620"), self.rows)[0])

    def test_assessor_flags(self):
        base = {"pin": "1", "class": "203", "sale_date": "2005-06-01T00:00:00.000", "sale_price": "250000", "doc_no": "9",
                "is_multisale": False, "sale_filter_deed_type": False, "sale_filter_same_sale_within_365": False}
        rows = [base, {**base, "sale_date": "2010-06-01T00:00:00.000", "is_multisale": True},
                {**base, "sale_date": "2011-06-01T00:00:00.000", "sale_filter_deed_type": True},
                {**base, "sale_date": "2012-06-01T00:00:00.000", "sale_filter_same_sale_within_365": True},
                {**base, "sale_date": "2013-06-01T00:00:00.000", "class": "590"},
                {**base, "sale_date": "2014-06-01T00:00:00.000", "sale_price": "1"},
                {**base, "sale_date": "1999-01-01T00:00:00.000"}]
        later = []
        self.assertEqual([s["date"] for s in ls.chicago_sales(rows, TODAY, later)], ["2005-06-01"])
        # later sales with a price that fail a rule (a repeat of one sale aside) mean the home changed hands since
        # a placeholder date too (never shown: the card says the records are unclear)
        self.assertEqual(sorted((t["date"], t["kind"]) for t in later),
                         [("1999-01-01", "undated"), ("2010-06-01", "multi"), ("2011-06-01", "other"), ("2013-06-01", "nonhome")])
        self.assertEqual(ls._blocked({"date": "2005-06-01"}, later)["date"], "2013-06-01")
        self.assertIsNone(ls._blocked({"date": "2014-06-01"}, later))
        rows[2] = {**rows[2], "deed_type": "Quit claim"}
        later = []
        ls.chicago_sales(rows, TODAY, later)
        self.assertIn(("2011-06-01", "quitclaim"), [(t["date"], t["kind"]) for t in later])


class FakeClient:
    def __init__(self):
        self.calls = 0

    def get_json(self, url, params, headers=None):
        self.calls += 1
        raise AssertionError("no request expected")


class CacheTests(unittest.TestCase):
    def test_cached_answers_are_used_and_checked(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = type("S", (), {"root": tmp})()
            path = Path(tmp, "_lookups", "philadelphia_last_sales.json")
            path.parent.mkdir()
            path.write_text(json.dumps({"v": ls.CACHE_VERSION, "addresses": {
                "1214|S 21 ST||19146": {"fetched": "2026-12-01", "sale": {"date": "1987-08-07", "price": 59000},
                                        "lat": 39.94, "lon": -75.18},
                "1216|S 21 ST||19146": {"fetched": "2026-12-01", "sale": {"date": "1987-08-07", "price": 5}},
                "1218|S 21 ST||19146": {"fetched": "2025-01-01", "sale": {"date": "1987-08-07", "price": 59000}}}}))
            client = FakeClient()
            idx = ls.LastSales(store, "philadelphia", None, TODAY).prepare([{"address": "1214 S 21st St", "zip": "19146"}])
            row = {"address": "1214 S 21st St Philadelphia, PA 19146"}
            self.assertEqual(idx.match(row), {"date": "1987-08-07", "price": 59000})
            self.assertIsNone(idx.match(row, (40.05, -75.18)))                   # far from the publisher's pin
            self.assertIsNone(idx.match({"address": "1216 S 21st St Philadelphia, PA 19146"}))   # a bad entry is dropped
            self.assertIsNone(idx.match({"address": "1218 S 21st St Philadelphia, PA 19146"}))   # too old: asked again
            ls.LastSales(store, "philadelphia", client, TODAY).prepare([row])
            self.assertEqual(client.calls, 0)                                    # answered from the cache

    def test_a_failed_lookup_is_logged_and_not_cached(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = type("S", (), {"root": tmp})()
            logs = []

            class Down:
                def get_json(self, *a, **k):
                    from engine.http import FetchError
                    raise FetchError("phl.carto.com returned 400: where location in ('1214 S 21ST ST')")
            idx = ls.LastSales(store, "philadelphia", Down(), TODAY, logs.append).prepare(
                [{"address": "1214 S 21st St Philadelphia, PA 19146"}])
            self.assertTrue(idx.failed and logs)
            # the public log gets the error's class and code, never its message (it can quote the asked addresses)
            self.assertNotIn("21ST", " ".join(logs) + idx.failed)
            self.assertIn("FetchError", logs[0])
            self.assertFalse(Path(tmp, "_lookups", "philadelphia_last_sales.json").exists())


class CardTests(unittest.TestCase):
    """The card build reads the cache for lastSale only: the store's sale first, the records' when the store has none
    or a later one is recorded; nothing else on the card changes."""

    def test_build(self):
        from engine import listing_cards as lc
        from engine.tests import test_listing_cards as t
        case = t.BuildTests("setUp")
        case.setUp()
        try:
            root = case.root
            store = t.RootedStore(Path(root, "store"), {"P1": {"sqft": "1500"}},
                                  [{"id": "s1", "date": "2025-06-01", "price": "120000", "type": "Single family",
                                    "address": "100 Main St", "zip": "19125", "sqft": "1500", "year_built": "",
                                    "beds": "3", "parcel": "P1"}])
            t.write(root, "philadelphia/model-predictor.json", t.PREDICTOR)
            before = {c["url"]: c for c in lc.build(root, "philadelphia", store, t.NOW, client=None,
                                                     log=lambda *_: None)["cards"]}
            t.write(Path(root, "store"), "_lookups/philadelphia_last_sales.json", {"v": ls.CACHE_VERSION, "addresses": {
                "5|OAK ST||19134": {"fetched": "2026-11-20", "sale": {"date": "1994-09-26", "price": 61500}},
                "100|MAIN ST||19125": {"fetched": "2026-11-20", "sale": {"date": "2004-01-02", "price": 90000}},
                "9|ASH ST||19125": {"fetched": "2026-11-20", "sale": {"date": "2026-08-06", "price": 600000}},
                "7|ELM ST|2|19125": {"fetched": "2026-11-20", "sale": None, "why": "no qualifying recorded sale"}}})
            after = {c["url"]: c for c in lc.build(root, "philadelphia", store, t.NOW, client=None,
                                                    log=lambda *_: None)["cards"]}
            self.assertEqual(after["https://x/2"]["lastSale"], {"date": "1994-09-26", "price": 61500})
            self.assertEqual(after["https://x/1"]["lastSale"]["date"], "2025-06-01")     # the store's later sale stays
            # a later recorded sale than the store holds; the recent-resale flag applies to it as before ($900k asked)
            self.assertEqual(after["https://x/4"]["lastSale"], {"date": "2026-08-06", "price": 600000, "recentResale": True})
            self.assertNotIn("lastSale", after["https://x/3"])
            self.assertEqual(after["https://x/3"]["lastSaleNone"], "none")             # why it has none
            ours = ("lastSale", "lastSaleNone", "lastTransfer")
            for url, c in after.items():                                               # only our fields differ
                self.assertEqual({k: v for k, v in c.items() if k not in ours},
                                 {k: v for k, v in before[url].items() if k not in ours})
        finally:
            case.tearDown()


class CardFieldTests(unittest.TestCase):
    class History:
        def __init__(self, entries):
            self.entries = entries

        def entry(self, row):
            return self.entries.get(row["address"])

        def near(self, row, point=None):
            return self.entry(row)

    def fields(self, address, last=None, entries=None, city="philadelphia"):
        return ls.card_fields({"address": address}, city, last, self.History(entries or {}))

    def test_transfer_after_the_sale(self):
        a = "1214 S 21st St Philadelphia, PA 19146"
        t = {"date": "2025-03-04", "price": 45000, "kind": "sheriff", "ref": "deed 1"}
        sale = {"date": "2014-04-02", "price": 62000}
        out = self.fields(a, sale, {a: {"sale": None, "transfer": t, "before": None}})
        self.assertEqual(out, {"lastTransfer": {"date": "2025-03-04", "price": 45000, "kind": "sheriff",
                                                "before": sale}})
        # a store sale later than the transfer stays the last sale
        self.assertEqual(self.fields(a, {"date": "2026-01-02", "price": 99000}, {a: {"sale": None, "transfer": t}}),
                         {"lastSale": {"date": "2026-01-02", "price": 99000}})

    def test_reason_codes(self):
        a = "1214 S 21st St Philadelphia, PA 19146"
        self.assertEqual(self.fields(a, entries={a: {"sale": None, "why": "no qualifying recorded sale"}}),
                         {"lastSaleNone": "none"})
        self.assertEqual(self.fields(a, entries={a: {"sale": None, "why": "no property record at this address"}}),
                         {"lastSaleNone": "address"})
        self.assertEqual(self.fields(a, entries={a: {"sale": None, "why": "no deed names this unit"}}),
                         {"lastSaleNone": "unit"})
        self.assertEqual(self.fields(a), {"lastSaleNone": "unchecked"})
        self.assertEqual(self.fields("S 21st St Philadelphia, PA"), {"lastSaleNone": "address"})
        self.assertEqual(ls.card_fields({"address": a}, "san-francisco", None), {"lastSaleNone": "price"})
        self.assertEqual(set(ls.WHY_CODE.values()) | {"address", "price", "unchecked"}, set(ls.NONE_CODES))


if __name__ == "__main__":
    unittest.main()
