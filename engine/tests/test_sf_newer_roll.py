"""San Francisco: the newer roll from sf.gov, set against DataSF's newest roll (engine/sources/sf_newer_roll.py).

Hand-made fixtures only: a few parcels on two rolls, and a tiny spreadsheet written here."""
import datetime as dt
import io
import tempfile
import unittest
import zipfile

from engine.http import FetchError
from engine.sources import Context
from engine.sources import sf_newer_roll as nr
from engine.sources.san_francisco import Held
from engine.store import Store

TODAY = dt.date(2026, 12, 2)


def held(total, date="", cls="D", area="Mission"):
    return Held(total=total, date=date, own=1.0, **{"class": cls}, location="0000 0748 NORTH POINT         ST0000",
                area=area, sqft=1500, yb=1925, beds=3, lat=37.76, lon=-122.42)


def sheet(rows):
    """A minimal .xlsx: inline strings, the header row first."""
    def cell(ref, value):
        return f'<c r="{ref}" t="inlineStr"><is><t>{value}</t></is></c>' if value is not None else ""
    cols = [chr(65 + i) for i in range(len(rows[0]))]
    body = "".join(f'<row r="{n}">' + "".join(cell(f"{c}{n}", v) for c, v in zip(cols, r)) + "</row>"
                   for n, r in enumerate(rows, start=1))
    xml = ('<?xml version="1.0" encoding="UTF-8"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
           f"<sheetData>{body}</sheetData></worksheet>")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("xl/worksheets/sheet1.xml", xml)
    return buf.getvalue()


HEADER = ["PROPLOC", "RP1PRCLID", "PropertyType", "ComplexType", "YRBLT", "BEDS", "SQFT", "ROLLYEAR", "RECURRSALD",
          "RP1IMPVAL", "RP1LNDVAL"]


class DateTests(unittest.TestCase):
    def test_yymmdd(self):
        self.assertEqual(nr.sale_date("250914", 2026), "2025-09-14")
        self.assertEqual(nr.sale_date("90514", 2026), "2009-05-14")      # a leading zero lost in the spreadsheet
        self.assertEqual(nr.sale_date("991231", 2026), "1999-12-31")
        self.assertEqual(nr.sale_date("0", 2026), "")
        self.assertEqual(nr.sale_date("251399", 2026), "")


class ListingTests(unittest.TestCase):
    def test_newest_file_on_the_file_host(self):
        html = ('<a href="https://media.api.sf.gov/documents/2025.06.09_SF_ASR_Secured_Roll_Data_2024-2025.xlsx">'
                '<a href="https://media.api.sf.gov/documents/2026.09.15_SF_ASR_Secured_Roll_Data_2026-2027.xlsx">'
                '<a href="https://api.sf.gov/documents/9/2027.01.01_SF_ASR_Secured_Roll_Data_2027-2028.xlsx">')
        self.assertEqual(nr.newest_file(html),
                         ("https://media.api.sf.gov/documents/2026.09.15_SF_ASR_Secured_Roll_Data_2026-2027.xlsx", 2026))
        self.assertIsNone(nr.newest_file("<p>nothing here</p>"))


class SheetTests(unittest.TestCase):
    def test_rows_join_to_the_datasf_roll(self):
        data = sheet([HEADER,
                      ["0000 0748 NORTH POINT ST0001", "0001 001", "Single Family Residence", None, "1925", "3", "1500", "26", "250310", "400000", "620000"],
                      ["", "0001 002", "Single Family Residence", "Condo", "2001", "2", "900", "26", "0", "300000", "212000"],
                      ["", "0001 003", "Multi Family Residence", None, "1910", "0", "3000", "26", "0", "1", "1"],
                      ["", "0001 004", "Retail", None, "1910", "0", "0", "26", "0", "1", "1"]])
        prev = {"0001001": held(500_000), "0001002": held(500_000, cls="D"), "0009009": held(1)}
        cur, join = nr.read_roll(nr.xlsx_rows(data), prev, 2026)
        self.assertEqual(sorted(cur), ["0001001", "0001002"])
        self.assertEqual((cur["0001001"]["total"], cur["0001001"]["date"], cur["0001001"]["class"], cur["0001001"]["area"]),
                         (1_020_000, "2025-03-10", "D", "Mission"))
        self.assertEqual(join["type differs"], 1)                 # a dwelling there, a condo here
        self.assertEqual(join["residential, not a DataSF home"], 1)
        self.assertEqual(join["DataSF homes not on the file"], 1)

    def test_a_changed_layout_stops_the_read(self):
        with self.assertRaises(FetchError):
            list(nr.xlsx_rows(sheet([["PROPLOC", "APN"], ["x", "y"]])))


class JudgeTests(unittest.TestCase):
    def test_priced_pending_and_left_out(self):
        prev = {"A": held(500_000), "B": held(500_000, "2019-01-01"), "C": held(500_000), "D": held(500_000),
                "E": held(500_000, "2010-01-01"), "F": held(500_000, "2025-06-01")}
        cur = {"A": held(1_200_000, "2025-08-01"),      # value reset, 2025 sale: priced
               "B": held(510_000, "2025-03-01"),        # 2025 sale, old value carried forward: pending
               "C": held(510_000, "2026-04-02"),        # refreshed 2026 date, old value: pending
               "D": held(900_000, "2026-04-02"),        # refreshed 2026 date, value changed: left out
               "E": held(510_000, "2010-01-01"),        # no sale since
               "F": held(510_000, "2025-02-01")}        # DataSF already shows a later date: dates disagree, left out
        got = dict(nr.judge(prev, cur, 2026, 1.02))
        self.assertEqual(got, {"A": nr.PRICED, "B": nr.PENDING, "C": nr.PENDING})
        rows = nr.to_rows(prev, cur, got.items(), 2026, 1.02)
        self.assertEqual(rows["A"]["price"], 1_200_000)          # a July-December sale: the total as it stands
        self.assertEqual(rows["B"]["price"], "")
        summary = nr.summarise(rows, 2026)
        self.assertEqual((summary["priced"], summary["pending"], summary["resetShare"]), (1, {"2025": 1, "2026": 1}, 50.0))


class PublishTests(unittest.TestCase):
    def test_counts_by_month_area_and_the_priced_homes(self):
        with tempfile.TemporaryDirectory() as root:
            store = Store(root)
            rows = {f"P{i}": {"status": nr.PENDING, "date": f"2025-0{1 + i % 3}-10", "price": "", "type": "Condo",
                              "address": "1 Main St", "area": "Mission" if i < 12 else "Seacliff"} for i in range(14)}
            rows["Q"] = {"status": nr.PENDING, "date": "2027-01-01", "area": "Mission", "price": "", "type": "Condo", "address": ""}
            rows["R"] = {"status": nr.PRICED, "date": "2025-05-01", "price": "1500000", "type": "Single family",
                         "address": "2 Main St", "area": "Mission", "sqft": "1000"}
            store.write_lookup(nr.LOOKUP, rows, nr.LOOKUP_COLUMNS)
            out = nr.publish(store, {"newer_roll": {"lienYear": 2026, "resetShare": 7.0}}, {"Mission": "Mission|", "Seacliff": "Seacliff|"},
                             TODAY.isoformat())
            self.assertEqual(out["pending"]["total"], 14)             # a sale dated after today is not counted
            self.assertEqual(out["pending"]["byYear"], {"2025": 14})
            self.assertEqual(out["datesThrough"], "2025-03-10")
            self.assertEqual(out["pending"]["areas"][0], {"key": "Mission|", "pending": 12, "few": False, "byYear": {"2025": 12}})
            self.assertEqual(out["pending"]["areas"][1], {"key": "Seacliff|", "pending": None, "few": True, "byYear": None})
            self.assertEqual([(s["price"], s["key"]) for s in out["priced"]["sales"]], [(1_500_000, "Mission|")])

    def test_nothing_stored_nothing_published(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertIsNone(nr.publish(Store(root), {}, {}, TODAY.isoformat()))


class RobotsClient:
    def __init__(self, www="User-agent: *\nDisallow: /health\n", media=None, page=b"<p>no files</p>"):
        self.www, self.media, self.page = www, media, page
        self.slowed, self.asked = {}, []

    def slow_host(self, host, seconds):
        self.slowed[host] = max(seconds, self.slowed.get(host, 0))

    def head(self, url):
        self.asked.append(url)
        return {"etag": "x"}

    def get_bytes(self, url):
        self.asked.append(url)
        if url.startswith("https://www.sf.gov/robots"):
            return self.www.encode()
        if url.startswith("https://media.api.sf.gov/robots"):
            if self.media is None:
                raise FetchError("media.api.sf.gov returned 403: Access Denied")
            return self.media.encode()
        if url == nr.LISTING:
            return self.page
        raise AssertionError(url)


class RobotsTests(unittest.TestCase):
    def ctx(self, client):
        return Context(client=client, store=None, state={}, since="2025-01-01", full=False, today=TODAY, log=lambda m: None)

    def test_absent_robots_on_the_file_host_means_no_rules(self):
        nr.check_robots(self.ctx(RobotsClient()))

    def test_a_readable_robots_file_sets_the_pace(self):
        client = RobotsClient(www="User-agent: *\nCrawl-delay: 5\nDisallow: /health\n")
        nr.check_robots(self.ctx(client))
        self.assertEqual(client.slowed, {"www.sf.gov": 5, "media.api.sf.gov": nr.PACE})
        with self.assertRaises(FetchError):     # a delay over a minute: the host is left alone
            nr.check_robots(self.ctx(RobotsClient(www="User-agent: *\nCrawl-delay: 120\n")))

    def test_a_robots_error_other_than_a_refusal_to_serve_it_stops(self):
        class Busy(RobotsClient):
            def get_bytes(self, url):
                if url.startswith("https://media.api.sf.gov/robots"):
                    raise FetchError("media.api.sf.gov returned 503: busy")
                return super().get_bytes(url)
        with self.assertRaises(FetchError):
            nr.check_robots(self.ctx(Busy()))

    def test_only_roll_file_links_on_the_file_host_are_followed(self):
        self.assertTrue(nr.follow_link("https://media.api.sf.gov/documents/2026.09.15_SF_ASR_Secured_Roll_Data_2026-2027.xlsx"))
        for bad in ("https://api.sf.gov/documents/Secured_Roll_Data_2026-2027.xlsx",
                    "http://media.api.sf.gov/documents/Secured_Roll_Data_2026-2027.xlsx",
                    "https://media.api.sf.gov.evil.test/documents/Secured_Roll_Data_2026-2027.xlsx"):
            with self.assertRaises(FetchError):
                nr.follow_link(bad)
        # newest_file takes only media.api.sf.gov links from the page, never api.sf.gov ones
        page = ('<a href="https://api.sf.gov/documents/x_Secured_Roll_Data_2027-2028.xlsx">a</a>'
                '<a href="https://media.api.sf.gov/documents/y_Secured_Roll_Data_2026-2027.xlsx">b</a>')
        self.assertEqual(nr.newest_file(page), ("https://media.api.sf.gov/documents/y_Secured_Roll_Data_2026-2027.xlsx", 2026))

    def test_api_sf_gov_is_never_requested(self):
        page = ('<a href="https://api.sf.gov/documents/x_Secured_Roll_Data_2027-2028.xlsx">a</a>'
                '<a href="https://media.api.sf.gov/documents/y_Secured_Roll_Data_2026-2027.xlsx">b</a>').encode()
        with tempfile.TemporaryDirectory() as root:
            client = RobotsClient(page=page)
            ctx = Context(client=client, store=Store(root), state={}, since="2025-01-01", full=False, today=TODAY,
                          log=lambda m: None)
            nr.harvest(ctx, 2025, lambda y: {})      # the file itself is not served here: the read fails, quietly
            hosts = {u.split("/")[2] for u in client.asked}
            self.assertEqual(hosts, {"www.sf.gov", "media.api.sf.gov"})
            self.assertIn("https://media.api.sf.gov/documents/y_Secured_Roll_Data_2026-2027.xlsx", client.asked)

    def test_a_refusal_on_either_host_stops(self):
        with self.assertRaises(FetchError):
            nr.check_robots(self.ctx(RobotsClient(www="User-agent: *\nDisallow: /\n")))
        with self.assertRaises(FetchError):
            nr.check_robots(self.ctx(RobotsClient(media="User-agent: *\nDisallow: /documents/\n")))

    def test_harvest_never_raises_and_keeps_the_stored_result(self):
        with tempfile.TemporaryDirectory() as root:
            store = Store(root)
            store.write_lookup(nr.LOOKUP, {"A": {"status": nr.PENDING, "date": "2025-01-01"}}, nr.LOOKUP_COLUMNS)
            ctx = Context(client=RobotsClient(www="User-agent: *\nDisallow: /\n"), store=store, state={}, since="2025-01-01",
                          full=False, today=TODAY, log=lambda m: None)
            self.assertIsNone(nr.harvest(ctx, 2025, lambda y: {}))
            self.assertIn("disallows", ctx.state["newer_roll"]["error"])
            self.assertEqual(list(store.read_lookup(nr.LOOKUP)), ["A"])
            ctx.client = RobotsClient()
            self.assertIsNone(nr.harvest(ctx, 2025, lambda y: {}))
            self.assertEqual(ctx.state["newer_roll"]["error"], "the listing page links no roll spreadsheet")


if __name__ == "__main__":
    unittest.main()
