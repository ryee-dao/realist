import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError
from zoneinfo import ZoneInfo

from engine import live_listings as feed
from engine.listing_sources import atproperties, coldwell_banker, compass, everyhome, movoto, northrop, onekey, pages, trulia, weichert
from engine.listing_sources.pages import Blocked, InactiveListing, Page


def state(script_id, payload):
    return Page(f'<script type="application/json" id="{script_id}">{json.dumps(payload)}</script>')


def schema(*objects):
    return ''.join(f'<script type="application/ld+json">{json.dumps(o)}</script>' for o in objects)


def flight(payload):
    """A Next.js app-router page streaming `payload` in two self.__next_f.push chunks, as OneKey does."""
    text = "8:" + json.dumps(payload)
    half = len(text) // 2
    return "".join(f"<script>self.__next_f.push([1,{json.dumps(part)}])</script>" for part in (text[:half], text[half:]))


class SourceTests(unittest.TestCase):
    now = datetime(2026, 11, 24, 2, tzinfo=timezone.utc)
    zone = ZoneInfo("America/Chicago")

    def test_trulia_date_and_gallery(self):
        img = trulia.HOST + "/pictures/photo.jpg"
        home = {"url": "/home/123", "location": {"streetAddress": "123 Main", "fullLocation": "123 Main, Chicago", "stateCode": "IL"},
                "price": {"currencyCode": "USD", "price": 200000}, "activeListing": {"dateListed": "2026-11-24T01:10:00Z"},
                "currentStatus": {"isActiveForSale": True}, "media": {"photos": [{"url": {"large": img}}]},
                "description": {"value": "An enclosed porch."}}
        page = state("__NEXT_DATA__", {"props": {"searchData": {"homes": [home]}, "homeDetails": home}})
        row, = trulia.search(page, "chicago", self.zone)
        self.assertEqual(row["date"], "2026-11-23")
        self.assertEqual(trulia.detail(page, row["url"]), {"description": "An enclosed porch.", "photos": [img]})

    def test_trulia_rentals_are_not_harvested(self):
        self.assertNotIn("rent", trulia.MODES)
        self.assertNotIn("rent", feed.MODES)
        self.assertEqual(feed.eligible("philadelphia", "rent"), [])

    def test_trulia_sold_mode_marks_the_date_unknown(self):
        home = {"url": "/home/123", "location": {"streetAddress": "123 Main", "fullLocation": "123 Main, Chicago, IL",
                                                  "stateCode": "IL"},
                "price": {"currencyCode": "USD", "price": 300000},
                "currentStatus": {"isRecentlySold": True}, "media": {"photos": []}}
        page = state("__NEXT_DATA__", {"props": {"searchData": {"homes": [home]}}})
        row, = trulia.search(page, "chicago", self.zone, "sold")
        self.assertTrue(row["dateUnknown"])
        self.assertNotIn("date", row)
        self.assertEqual(trulia.search_url("chicago", 2, "sold"), trulia.HOST + "/sold/Chicago,IL/2_p/")

    def test_compass_search_json_marks_the_date_unknown(self):
        payload = {"lolResults": {"data": [{"listing": {
            "pageLink": "/homedetails/1-A-St-Philadelphia-PA-19147/abc_pid/", "title": "$300,000",
            "media": [{"originalUrl": "https://www.compass.com/m/0/x/origin.jpg"}],
            "subStats": [{"title": "beds", "subtitle": "2"}, {"title": "baths", "subtitle": "1"},
                         {"title": "sqft", "subtitle": "900"}],
            "structuredData": {
                "singleFamilyResidence": json.dumps({"address": {"streetAddress": "1 A St", "addressLocality": "Philadelphia",
                                                                  "addressRegion": "PA", "postalCode": "19147"},
                                                      "geo": {"latitude": "39.9", "longitude": "-75.1"}}),
                "product": json.dumps({"description": "A home", "offers": {"price": "300000",
                                                                            "availability": "https://schema.org/InStock"}})},
        }}]}}
        row, = compass.search_json(payload, "philadelphia", self.zone)
        self.assertEqual((row["price"], row["zip"], row["beds"], row["dateUnknown"]), (300000, "19147", 2, True))
        self.assertEqual(row["photos"], ["https://www.compass.com/m/0/x/origin.jpg"])

    def test_movoto_filters_facts_and_detail_identity(self):
        row = {"status": "Active", "path": "chicago-il/example/", "listDate": "2026-11-23 00:00:00", "listPrice": 300000,
               "bed": 3, "bath": 0, "sqftTotal": 1450, "propertyTypeDisplayName": "Townhouse",
               "geo": {"city": "Chicago", "state": "IL", "formatAddress": "123 Main, Chicago", "lat": 41.9, "lng": -87.7, "zipcode": "60614"}}
        page = state("__INITIAL_STATE__", {"pageData": {"listings": [row, dict(row, isRentals=True), dict(row, isSold=True)]}})
        result, = movoto.search(page, "chicago", self.zone)
        # A zero bath count is Movoto's placeholder for an empty MLS field.
        self.assertEqual({k: result[k] for k in ("beds", "sqft", "type", "lat", "lon", "zip")},
                         {"beds": 3, "sqft": 1450, "type": "Townhouse", "lat": 41.9, "lon": -87.7, "zip": "60614"})
        self.assertNotIn("baths", result)
        with self.assertRaises(ValueError):
            movoto.detail(state("__INITIAL_STATE__", {"pageData": row}), result["url"] + "other")

    def test_broker_detail_dates_and_facts(self):
        url = weichert.HOST + "/123/"
        offer = {"price": 200000, "url": url, "priceCurrency": "USD", "availability": "inStock"}
        data = schema({"@type": "Residence", "name": "123 Main", "description": "Condo for sale", "address": {"postalCode": "19115"}},
                      {"@type": "Product", "offers": offer})
        sizes = ''.join(f'<span class="pdp-listingLabel propertySizeDetails">{k}<span class="listingFeatureCountDisplay '
                        f'propertySizeDetailsLabels">{v}</span></span>' for k, v in (("Bedrooms", 4), ("Baths", "3.0"), (" Sq ", " 1,667 ")))
        html = (data + '<span class=property-info-status><span></span>Active</span><tr><td>11/20/2026<td>$200,000<td><td>Listed Price</table>'
                + sizes + '<meta itemprop=latitude content=40.0894><meta itemprop=longitude content=-75.0292>'
                + '<p class=listing-type-label>Property Type</div><div class=col-xs-6><span class=listing-feature-value-display> Townhouse </span>')
        self.assertIsNone(weichert.property_row(Page(html.replace("Condo for sale", "Boatslips for sale")), url))
        row = weichert.property_row(Page(html), url)
        self.assertEqual(row["date"], "2026-11-20")
        self.assertEqual({k: row[k] for k in feed.FACT_FIELDS},
                         {"beds": 4, "baths": 3, "sqft": 1667, "type": "Townhouse", "lat": 40.0894, "lon": -75.0292, "zip": "19115"})
        self.assertIsNone(weichert.property_row(Page(html.replace("Listed Price", "Price Change")), url))
        url = coldwell_banker.HOST + "/pa/philadelphia/property/pid_123/"
        residence = {"@type": "SingleFamilyResidence", "numberOfBedrooms": 2, "numberOfBathroomsTotal": 1, "floorSize": {"value": "840"},
                     "geo": {"latitude": 39.94, "longitude": -75.17}, "address": {"postalCode": "19146"},
                     "amenityFeature": [{"name": "Structure Type", "value": "Interior Row/Townhouse"}]}
        home = {"@type": ["Product", "RealEstateListing"], "name": "123 Main", "url": url, "datePosted": "2026-11-20",
                "offers": dict(offer, availability="https://schema.org/InStock"), "mainEntity": residence}
        self.assertIsNone(coldwell_banker.property_row(Page(schema(home)), url))
        row = coldwell_banker.property_row(Page(schema(home) + '<li><strong>Status: </strong> Active</li>'), url)
        self.assertEqual(row["date"], "2026-11-20")
        self.assertEqual((row["beds"], row["sqft"], row["type"], row["zip"]), (2, 840, "Interior Row/Townhouse", "19146"))

    def test_everyhome_only_eligible_city_and_published_photos(self):
        self.assertNotIn("everyhome", feed.eligible("nyc"))
        url = "https://bright-media01.prd.brightmls.com/example.jpg"
        self.assertEqual(everyhome.gallery(Page(f"<img src='{url}' alt='image1'/>")), [url])
        home = everyhome.HOST + "/Home/1-Main-Street-Philadelphia-Pennsylvania-19127"
        cells = "".join(f"<div class='detl col-xs-6'>{k}</div><div class='detl col-xs-6'>{v}</div>"
                        for k, v in (("Bedrooms", 4), ("Full Baths", 2), ("Partial Baths", 1), ("Interior SqFt", "2,520")))
        page = Page(f"<meta property='og:url' content='{home}'><p class='descript'>Porch &amp; yard</p>{cells}"
                    "<div class='x'>Lattitude : 40.03</div><div class='x'>Longitude : -75.22</div>")
        detail = everyhome.detail(page, home)
        self.assertEqual((detail["description"], detail["beds"], detail["baths"], detail["sqft"], detail["lat"]), ("Porch & yard", 4, 2.5, 2520, 40.03))

    def test_atproperties_search_and_detail(self):
        url = atproperties.HOST + "/12813435/220-s-green-street-4s-chicago-illinois-60607-nei"
        home = {"isActive": True, "status": "New", "listingUrl": url, "fullAddress": "220 S Green Street #4S, Chicago, IL 60607",
                "city": "Chicago", "state": "Illinois", "zip": "60607", "rawPrice": 2249000, "listDate": "2026-11-21 06:00:00",
                "imageUrl": "https://d229qcohg01jma.cloudfront.net/MRED/12/813/435/1.jpg", "bedrooms": 4, "bathrooms": "3.2",
                "sqft": "3,878", "type": "Condo", "lat": 41.878, "lng": -87.648, "brokerReciprocity": {"officeName": None}}
        others = [dict(home, status="Contingent"), dict(home, status="Coming Soon", isActive=False), dict(home, city="Winnetka"),
                  dict(home, listDate="2026-11-21 05:59:00")]
        html = ("<script>\n    $app.load('listingSearch', {\n        searchId: 339626,\n        searchResults: "
                + json.dumps([home] + others) + ",\n        sortBy: {}\n    });\n</script>")
        rows = atproperties.search(Page(html), "chicago", self.zone)
        self.assertEqual([r["date"] for r in rows], ["2026-11-21", "2026-11-20"])  # listDate is UTC
        self.assertEqual((rows[0]["baths"], rows[0]["sqft"], rows[0]["zip"]), (4, 3878, "60607"))
        # the JSON endpoint: same rows, plus the page's CSRF/site-context headers
        self.assertEqual([r["url"] for r in atproperties.search_json({"data": [home]}, "chicago", self.zone)], [url])
        self.assertIsNone(atproperties.api_url("chicago", 2))
        self.assertEqual(json.loads(atproperties.api_body("chicago", 1))["requestID"], 1)
        meta = Page('<meta name="csrf-token" content="abc"><meta name="x-site-context-id" content="9">')
        headers = atproperties.api_headers(meta, "chicago", 1)
        self.assertEqual((headers["X-CSRF-Token"], headers["X-Site-Context-Id"]), ("abc", "9"))
        gallery = [{"url": f"https://resources.atproperties.com/images/MRED/12/813/435/x/{n}.jpg"} for n in (1, 2)]
        detail_page = Page("<script>\n    $app.load('listingDetails', {\n        agent: {\"bio\": \"Her listing: 40 homes\"},\n"
                           "        listing: " + json.dumps(dict(home, description="A penthouse.", images=gallery)) + ",\n    });\n</script>")
        detail = atproperties.detail(detail_page, url)
        self.assertEqual((detail["description"], len(detail["photos"])), ("A penthouse.", 2))
        with self.assertRaises(InactiveListing):
            atproperties.detail(Page(detail_page.html.replace('"status": "New"', '"status": "Pending"')), url)

    def test_onekey_search_and_detail(self):
        path = "/home-details/7-park-ave-unit-142-new-york-manhattan-ny-10016/cjAsMJl3fKK"
        home = {"BUPI": "cjAsMJl3fKK", "DisplayName": "7 Park Ave Unit 142, New York (manhattan), NY 10016",
                "Computed": {"OnMarketDate": "2026-11-23T00:00:00.000Z", "PropertySaleType": ["Sale"], "PropertyCategory": ["Residential"],
                             "BathroomsTotalInteger": 1},
                "Images": ["https://bpp.mlsgrid.com/images/KEY1/a.jpeg", "https://bpp.mlsgrid.com/images/KEY1/b.jpeg"],
                "Listing": {"StandardStatus": "Active", "MlsStatus": "Active", "Price": {"ListPrice": 375000},
                            "AgentOffice": {"ListOffice": {"ListOfficeName": "ERealty Advisors Inc"}}},
                "LocationPoint": {"lat": 40.747, "lon": -73.981}, "PropertySubType": "Stock Cooperative",
                "Structure": {"BedroomsTotal": 0, "LivingArea": 402}}
        pending = dict(home, BUPI="p2", Listing=dict(home["Listing"], StandardStatus="Pending"))
        nassau = dict(home, BUPI="n3", DisplayName="1 Main St, Elmont, NY 11003")
        results = {"@type": "SearchResultsPage", "mainEntity": {"itemListElement": [
            {"url": "https://onekeymls.com" + path}, {"url": "https://onekeymls.com/home-details/x/p2"}, {"url": "https://onekeymls.com/home-details/y/n3"}]}}
        page = Page(schema({"@graph": [results]}) + flight({"initialProperties": [home, pending, nassau], "initialTotalCount": 3}))
        row, = onekey.search(page, "nyc", ZoneInfo("America/New_York"))
        self.assertEqual((row["url"], row["date"], row["beds"], row["sqft"], row["zip"], len(row["photos"])),
                         (onekey.HOST + path, "2026-11-23", 0, 402, "10016", 2))
        self.assertEqual(onekey.search_url("nyc", 1), onekey.HOST + "/homes-for-sale/new-york-ny")
        self.assertIsNone(onekey.search_url("nyc", len(onekey.AREAS["nyc"]) + 1))
        offered = {"description": "7 Park Ave - Residential in New York, NY. A prewar studio. View on OneKey® MLS."}
        listing = {"@type": "RealEstateListing", "url": "https://onekeymls.com" + path,
                   "offers": {"availability": "https://schema.org/InStock", "itemOffered": offered}}
        self.assertEqual(onekey.detail(Page(schema(listing)), row["url"]), {"description": "A prewar studio."})
        listing["offers"]["availability"] = "https://schema.org/SoldOut"
        with self.assertRaises(InactiveListing):
            onekey.detail(Page(schema(listing)), row["url"])


class FetchTests(unittest.TestCase):
    class Response(BytesIO):
        def __init__(self, body, url, status=200):
            super().__init__(body)
            self.url, self.status = url, status

    def test_refusals_are_reported_as_blocked(self):
        url = "https://example.com/homes"
        refusals = [HTTPError(url, 403, "Forbidden", {}, None), HTTPError(url, 429, "Too Many Requests", {}, None),
                    self.Response(b"", url, 202), self.Response(b"<html><title>Just a moment...</title></html>", url)]
        for refusal in refusals:
            effect = {"side_effect": refusal} if isinstance(refusal, Exception) else {"return_value": refusal}
            with patch.object(pages, "urlopen", **effect), self.assertRaises(Blocked):
                pages.fetch(url)
        with patch.object(pages, "urlopen", side_effect=HTTPError(url, 404, "Not Found", {}, None)), self.assertRaises(HTTPError) as caught:
            pages.fetch(url)
        self.assertNotIsInstance(caught.exception, Blocked)
        with patch.object(pages, "urlopen", return_value=self.Response(b"<a href='/p-2/'>next</a>", url)):
            self.assertIn("/p-2/", pages.fetch(url).links)


def home(url, date="2026-11-23", price=300000, address="123 Main St, Chicago, IL 60614", **extra):
    return {"url": url, "address": address, "date": date, "price": price, "source": url.split("/")[2], "photos": [], **extra}


class ReadSourceTests(unittest.TestCase):
    now = datetime(2026, 11, 24, 15, tzinfo=timezone.utc)

    def test_single_page_search_is_read_once(self):
        card = ("<div class='thumb col-lg-3'><a data-stat='A' data-address='1 Main Street, Philadelphia, PA 19127'></a>"
                "Listed on Nov 23, 2026<a href='https://www.everyhome.com/Home/1-Main' class='p'>$300,000</a></div>")
        html = f"<a href='{everyhome.search_url('philadelphia', 1)}'>search</a>" + card
        calls = []
        result = feed.read_source(everyhome, "philadelphia", self.now, lambda url: calls.append(url) or Page(html), lambda _: None)
        self.assertEqual((len(calls), result["pages"], result["partial"], len(result["rows"])), (1, 1, True, 1))
        self.assertEqual(result["rows"][0]["zip"], "19127")


class RotationTests(unittest.TestCase):
    now = datetime(2026, 11, 24, 15, tzinfo=timezone.utc)

    def test_every_publisher_gets_a_turn_before_any_repeats(self):
        publishers, order = {}, []
        names = feed.eligible("chicago")
        for run in range(2 * len(names)):
            when = self.now + timedelta(hours=6 * run)
            with patch.object(feed, "read_source", side_effect=lambda source, *a: {
                    "source": source.NAME, "pages": 1, "partial": False, "interrupted": False, "error": None, "rows": [home("https://x/1")]}):
                order.append(feed.collect("chicago", when, publishers, {})["provider"])
        self.assertEqual(order, names + names)
        self.assertIn("trulia", names)   # headful Patchright is the default transport
        self.assertEqual(publishers["movoto"]["failures"], 0)
        with patch.dict("os.environ", {"REALIST_LISTING_TRANSPORT": "http"}):
            self.assertNotIn("trulia", feed.eligible("chicago"))

    def test_failover_records_failure_and_staleness(self):
        publishers = {}
        source = {"rows": [home("https://x/1")], "source": "Weichert", "pages": 1, "partial": False, "interrupted": False, "error": None}
        with patch.object(feed, "read_source", side_effect=[ValueError("no search page"), source]):
            result = feed.collect("philadelphia", self.now, publishers, {})
        self.assertEqual(result["provider"], "weichert")
        self.assertEqual((publishers["movoto"]["failures"], publishers["movoto"]["lastError"]), (1, "no search page"))
        self.assertEqual(publishers["weichert"]["lastSuccessAt"], self.now.isoformat())
        # Movoto failed and Weichert was read, so the next run starts with the publishers not yet tried.
        self.assertEqual(feed.rotation("philadelphia", publishers, self.now)[:2], ["coldwell_banker", "everyhome"])
        with patch.object(feed, "read_source", side_effect=OSError("offline")):
            stale = feed.collect("philadelphia", self.now, publishers, result)
        self.assertTrue(stale["stale"])
        self.assertEqual((stale["asOf"], stale["rows"]), (result["asOf"], result["rows"]))

    def test_refusals_cool_down_for_twelve_twenty_four_then_seventy_two_hours(self):
        publishers = {}
        for hours in (12, 24, 72, 168):
            with patch.object(feed, "read_source", side_effect=Blocked("HTTP 403", 403)):
                feed.collect("nyc", self.now, publishers, {}, requested="onekey")
            until = datetime.fromisoformat(publishers["onekey"]["coolUntil"])
            self.assertEqual(until - self.now, timedelta(hours=hours))
        self.assertNotIn("onekey", feed.rotation("nyc", publishers, self.now + timedelta(days=6)))
        self.assertIn("onekey", feed.rotation("nyc", publishers, self.now + timedelta(days=7)))
        note, = [n for n in feed.attention("nyc", publishers, self.now) if n["provider"] == "onekey"]
        self.assertEqual((note["failures"], note["lastError"]), (4, "HTTP 403"))
        feed.note_success(publishers["onekey"], self.now, 5)
        self.assertEqual((publishers["onekey"]["blocks"], publishers["onekey"]["coolUntil"]), (0, None))

    def test_state_persists_between_runs(self):
        pages_by_url = {movoto.search_url("chicago", 1): "movoto", weichert.search_url("chicago", 1): "weichert"}

        def load(url):
            if pages_by_url.get(url) == "movoto":
                raise Blocked("HTTP 429", 429)
            raise ValueError("no fixture")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertFalse(feed.publish(root, "chicago", None, 0, now=self.now, load=load, pause=lambda _: None))
            saved = json.loads((root / "chicago" / "harvest-state.json").read_text())["publishers"]
            self.assertEqual(set(saved), set(feed.eligible("chicago")))  # every publisher failed, so each was tried
            self.assertTrue(saved["movoto"]["coolUntil"] > self.now.isoformat())
            later = self.now + timedelta(hours=6)
            with patch.object(feed, "read_source", side_effect=ValueError("still down")) as read:
                feed.publish(root, "chicago", None, 0, now=later, load=load, pause=lambda _: None)
            self.assertNotIn(movoto, [call.args[0] for call in read.call_args_list])
            snapshot = json.loads((root / "chicago" / "new-listings.json").read_text())
            self.assertEqual(snapshot["status"], "unavailable")
            self.assertIn("movoto", [n["provider"] for n in snapshot["attention"]])


class EnrichTests(unittest.TestCase):
    now = datetime(2026, 11, 24, 2, tzinfo=timezone.utc)

    def test_details_are_reused_and_new_listings_are_prioritized(self):
        cached = {"url": "existing", "date": "2026-11-23", "price": 200000, "description": "Porch", "beds": 0,
                  "photos": ["photo"], "detailAt": self.now.isoformat()}
        snapshot = {"provider": "movoto", "rows": [{k: cached[k] for k in ("url", "date", "price")}]}
        feed.enrich(snapshot, {"rows": [cached]}, self.now, 1, load=lambda _: self.fail("unexpected request"))
        self.assertEqual((snapshot["rows"][0]["description"], snapshot["rows"][0]["beds"]), ("Porch", 0))

    def test_a_fault_on_one_listing_skips_only_that_listing(self):
        snapshot = {"provider": "movoto", "rows": [{"url": f"u{n}", "date": "2026-11-23", "price": 1} for n in range(3)]}
        calls = []

        def load(url):
            calls.append(url)
            raise RuntimeError("unexpected")

        self.assertIsNone(feed.enrich(snapshot, {}, self.now, 3, load=load, pause=lambda _: None))
        self.assertEqual(len(calls), 3)

    def test_refusal_stops_details(self):
        snapshot = {"provider": "movoto", "rows": [{"url": f"u{n}", "date": "2026-11-23", "price": 1} for n in range(3)]}
        calls = []

        def load(url):
            calls.append(url)
            raise Blocked("HTTP 403", 403)

        self.assertIsInstance(feed.enrich(snapshot, {}, self.now, 3, load=load, pause=lambda _: None), Blocked)
        self.assertEqual(len(calls), 1)


class HeldCompleteTests(unittest.TestCase):
    """Own pages are opened only for homes that what every site already holds leaves without a description or a
    gallery (live_listings.held_complete); the run's detail budget is the same, it just goes to homes that need it."""
    now = datetime(2026, 11, 24, 2, tzinfo=timezone.utc)
    TEXT = "A made-up full description of a test home, long enough to count as a usable description here."

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        held = [{"url": "a/full", "address": "1 Test St, Chicago, IL 60601", "zip": "60601", "price": 300000,
                 "date": "2026-11-23", "description": self.TEXT, "photos": ["p1", "p2", "p3"], "source": "Weichert"},
                {"url": "a/text", "address": "2 Test St, Chicago, IL 60601", "zip": "60601", "price": 300000,
                 "date": "2026-11-23", "description": self.TEXT, "photos": ["p1"], "source": "Weichert"}]
        feed.write_snapshot(self.root / "sources" / "weichert" / "chicago" / "new-listings.json",
                            {"status": "ready", "asOf": (self.now - timedelta(hours=10)).isoformat(),
                             "source": "Weichert", "rows": held})

    def snapshot(self):
        rows = [{"url": f"b/{n}", "address": f"{n} Test St, Chicago, IL 60601", "zip": "60601", "price": 300000,
                 "date": "2026-11-23"} for n in (1, 2, 3)]
        return {"provider": "movoto", "city": "chicago", "rows": rows}

    def run_enrich(self, limit):
        snapshot, calls = self.snapshot(), []

        def load(url):
            calls.append(url)
            raise RuntimeError("no page here")

        complete = feed.held_complete(self.root, "chicago", self.now)
        feed.enrich(snapshot, {}, self.now, limit, load=load, pause=lambda _: None, complete=complete)
        opened = [r["url"] for r in snapshot["rows"] if r.get("detailAttemptAt")]
        return opened, calls

    def test_a_home_another_site_filled_is_not_opened_and_a_gallery_less_one_is(self):
        opened, calls = self.run_enrich(limit=20)
        # 1 Test St has text and a gallery from the other site; 2 Test St has text but no gallery; 3 is unknown
        self.assertEqual(opened, ["b/2", "b/3"])
        self.assertEqual(len(calls), 2)

    def test_the_budget_moves_to_the_next_home_and_never_grows(self):
        opened, calls = self.run_enrich(limit=1)
        self.assertEqual((opened, len(calls)), (["b/2"], 1))
        snapshot, calls = self.snapshot(), []
        feed.enrich(snapshot, {}, self.now, 1, load=lambda url: calls.append(url) or (_ for _ in ()).throw(
            RuntimeError("no page")), pause=lambda _: None)
        self.assertEqual(len(calls), 1)   # without the test: the same one request, to the first home

    def test_a_backfill_read_counts_as_held(self):
        feed.write_snapshot(self.root / "chicago" / feed.BACKFILL_FILE, {"pages": {"a/text": {
            "provider": "weichert", "readAt": self.now.isoformat(), "photos": ["g1", "g2", "g3", "g4"]}}})
        opened, _ = self.run_enrich(limit=20)
        self.assertEqual(opened, ["b/3"])


class MergeTests(unittest.TestCase):
    now = datetime(2026, 11, 24, 15, tzinfo=timezone.utc)

    def test_address_keys(self):
        same = [("220 S Green Street #4S, Chicago, IL 60607", "220 South Green St Unit 4S Chicago, IL 60607"),
                ("144 E 84th St Apt 4E New York, NY 10028", "144 East 84th Street #4E, New York, NY 10028"),
                ("84-27 85th Dr, Woodhaven, NY 11421", "8427 85th Drive Woodhaven, NY 11421"),
                ("29 E Meehan Ave Philadelphia, PA 19119", "29 East Meehan Avenue, Philadelphia, PA, 19119"),
                ("7 Park Ave Unit 142, New York (manhattan), NY 10016", "7 PARK AVENUE #142, NEW YORK, NY 10016")]
        for a, b in same:
            self.assertEqual(feed.home_key(a), feed.home_key(b), (a, b))
        self.assertEqual(feed.home_key("2429-31 N Front St 31 Philadelphia, PA 19133"), "2429 N FRONT ST #31 19133")
        self.assertEqual(feed.home_key("1600 Broadway Unit 5, New York, NY 10019"), "1600 BROADWAY #5 10019")
        self.assertNotEqual(feed.home_key("220 S Green St #4S, Chicago, IL 60607"), feed.home_key("220 S Green St #5S, Chicago, IL 60607"))
        self.assertNotEqual(feed.home_key("12 Elm St, Chicago, IL 60614"), feed.home_key("12 Elm St, Chicago, IL 60640"))
        self.assertIsNone(feed.home_key("Lot 5 Main St"))
        # Saint written two ways, a lettered house number against a unit, and a unit after a comma
        self.assertEqual(feed.home_key("1389 St Marks Ave Brooklyn, NY 11233"), feed.home_key("1389 Saint Marks Ave, Brooklyn, NY 11233"))
        self.assertEqual(feed.home_key("271E Signs Rd, Staten Island, NY 10314"), feed.home_key("271 Signs Rd # E Staten Island, NY 10314"))
        self.assertEqual(feed.home_key("2306 W Chicago, Unit 3, Chicago, IL 60622"), "2306 W CHICAGO #3 60622")
        self.assertEqual(feed.street_core("2306 W Chicago, Unit 3, Chicago, IL 60622"), feed.street_core("2306 W Chicago Avenue #3, Chicago, IL 60622"))
        self.assertEqual(feed.home_key("12 Main St, Chicago, IL 60614"), "12 MAIN ST 60614")   # a trailing ST stays the suffix

    def test_ranges_stray_zeros_and_repeated_directions(self):
        same = [("743-747 S  Mildred St, Philadelphia, PA 19147", "743 S Mildred Street, Philadelphia, PA 19147"),
                ("1906 E Allegheny Ave E Philadelphia, PA 19134", "1906 E  Allegheny Ave, Philadelphia, PA 19134"),
                ("2001 Hamilton St #-1516, Philadelphia, PA 19130", "2001 00 Hamilton St #1516 Philadelphia, PA 19130"),
                ("84-27 Parsons Blvd, Queens, NY 11432", "8427 Parsons Boulevard, Jamaica, NY 11432"),
                ("121-61 Flatlands Avenue #3CC, Brooklyn, NY 11207", "12161 Flatlands Ave Unit 3cc, Brooklyn, NY 11207")]
        for a, b in same:
            self.assertEqual(feed.home_key(a), feed.home_key(b), (a, b))
        self.assertEqual(feed.home_key("743-747 S Mildred St Philadelphia, PA 19147"), "743 S MILDRED ST 19147")
        self.assertEqual(feed.home_key("84-27 Parsons Blvd, Queens, NY 11432"), "8427 PARSONS BLVD 11432")
        self.assertEqual(feed.home_key("20-26 N Moore St #4W New York, NY 10013"), "20 N MOORE ST #4W 10013")  # a Manhattan range
        self.assertEqual(feed.home_key("100 W Main St E, Chicago, IL 60601"), "100 W MAIN ST E 60601")  # a different direction stays
        # the key itself never ignores the suffix: Belmar Ter and Belmar St can be two streets
        self.assertNotEqual(feed.home_key("5502 Belmar Ter, Philadelphia, PA 19143"), feed.home_key("5502 Belmar Street, Philadelphia, PA 19143"))
        self.assertEqual(feed.street_core("5502 Belmar Ter, Philadelphia, PA 19143"), feed.street_core("5502 Belmar Street, Philadelphia, PA 19143"))

    def test_same_home_needs_one_price_near_coordinates_and_no_conflicting_publisher(self):
        a = {"price": 200000, "lat": 39.9399, "lon": -75.2260, "sources": [{"provider": "movoto", "url": "m1", "price": 200000}]}
        self.assertTrue(feed.same_home(a, dict(a, sources=[{"provider": "everyhome", "url": "e1", "price": 200000}])))
        self.assertFalse(feed.same_home(a, dict(a, price=215000)))
        self.assertFalse(feed.same_home(a, dict(a, lat=39.9490)))   # about 1 km north
        self.assertTrue(feed.same_home(a, {"price": 200000, "sources": []}))   # no coordinates to compare
        # Movoto lists the other address under another link at another price: two homes
        self.assertFalse(feed.same_home(a, dict(a, sources=[{"provider": "movoto", "url": "m2", "price": 180000},
                                                            {"provider": "everyhome", "url": "e1", "price": 200000}])))

    def test_suffix_variants_are_one_home_at_one_price(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            def snapshot(provider, rows):
                feed.write_snapshot(root / "sources" / provider / "philadelphia" / "new-listings.json",
                                    {"status": "ready", "source": provider, "asOf": self.now.isoformat(), "rows": rows})

            near = {"lat": 39.9399, "lon": -75.2260}
            snapshot("movoto", [
                home("https://movoto/1", price=189000, address="5502 Belmar Ter Philadelphia, PA 19143", photos=["m1"], **near),
                home("https://movoto/2", price=125000, address="5501 Litchfield St Philadelphia, PA 19143"),
                home("https://movoto/3", price=300000, address="12 Elm St Philadelphia, PA 19143"),
                home("https://movoto/4", price=400000, address="9 Oak St Philadelphia, PA 19143", lat=39.9399, lon=-75.2260)])
            snapshot("everyhome", [
                home("https://everyhome/1", price=189000, address="5502 Belmar Street, Philadelphia, PA 19143", photos=["e1", "e2"], **near),
                home("https://everyhome/2", price=125000, address="5501 Litchfield Ave, Philadelphia, PA 19143"),
                home("https://everyhome/3", price=310000, address="12 Elm Ave, Philadelphia, PA 19143"),    # another price
                home("https://everyhome/4", price=400000, address="9 Oak Ter, Philadelphia, PA 19143", lat=39.9490, lon=-75.2260)])
            merged = feed.merge_city(root, "philadelphia", self.now)
        by = {r["key"]: r for r in merged["rows"]}
        self.assertEqual(merged["homes"], 6)
        self.assertEqual(set(by), {"5502 BELMAR ST 19143", "5501 LITCHFIELD AVE 19143", "12 ELM ST 19143", "12 ELM AVE 19143",
                                   "9 OAK ST 19143", "9 OAK TER 19143"})
        belmar = by["5502 BELMAR ST 19143"]
        self.assertEqual({e["url"] for e in belmar["sources"]}, {"https://movoto/1", "https://everyhome/1"})
        self.assertEqual(belmar["photos"], ["e1", "e2"])
        self.assertEqual(len(by["5501 LITCHFIELD AVE 19143"]["sources"]), 2)

    def test_stored_rows_under_old_keys_heal(self):
        stored = [
            {"key": "743747 S MILDRED ST 19147", "url": "https://movoto/747", "address": "743-747 S Mildred St Philadelphia, PA 19147",
             "date": "2026-11-18", "price": 750000, "firstSeen": "2026-11-18T01:00:00+00:00", "lastSeen": "2026-11-20T01:00:00+00:00",
             "sources": [{"provider": "movoto", "url": "https://movoto/747", "price": 750000, "asOf": "2026-11-20T01:00:00+00:00",
                          "address": "743-747 S Mildred St Philadelphia, PA 19147"}]},
            {"key": "743 S MILDRED ST 19147", "url": "https://everyhome/743", "address": "743 S Mildred Street, Philadelphia, PA 19147",
             "date": "2026-11-19", "price": 750000, "firstSeen": "2026-11-19T01:00:00+00:00", "lastSeen": "2026-11-22T01:00:00+00:00",
             "sources": [{"provider": "everyhome", "url": "https://everyhome/743", "price": 750000, "asOf": "2026-11-22T01:00:00+00:00"}]},
            {"key": "5502 BELMAR TER 19143", "url": "https://movoto/b", "address": "5502 Belmar Ter Philadelphia, PA 19143",
             "date": "2026-11-20", "price": 189000, "zip": "19143", "sources": [{"provider": "movoto", "url": "https://movoto/b", "price": 189000}]},
            {"key": "5502 BELMAR ST 19143", "url": "https://everyhome/b", "address": "5502 Belmar Street, Philadelphia, PA 19143",
             "date": "2026-11-21", "price": 189000, "zip": "19143", "sources": [{"provider": "everyhome", "url": "https://everyhome/b", "price": 189000}]},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            feed.write_snapshot(root / "philadelphia" / "listings.json", {"status": "ready", "rows": stored})
            merged = feed.merge_city(root, "philadelphia", self.now)   # nothing read this week: stored rows alone
            self.assertEqual(merged["homes"], 2)
            mildred, = [r for r in merged["rows"] if "MILDRED" in r["key"]]
            self.assertEqual(mildred["key"], "743 S MILDRED ST 19147")
            self.assertEqual({e["url"] for e in mildred["sources"]}, {"https://movoto/747", "https://everyhome/743"})
            self.assertEqual((mildred["date"], mildred["firstSeen"], mildred["lastSeen"]),
                             ("2026-11-18", "2026-11-18T01:00:00+00:00", "2026-11-22T01:00:00+00:00"))
            belmar, = [r for r in merged["rows"] if "BELMAR" in r["key"]]
            self.assertEqual(len(belmar["sources"]), 2)
            # a fresh read of the old-key row is matched to it by URL and keeps its history
            feed.write_snapshot(root / "philadelphia" / "listings.json", {"status": "ready", "rows": stored[:1]})
            feed.write_snapshot(root / "sources" / "movoto" / "philadelphia" / "new-listings.json", {"status": "ready", "source": "Movoto",
                "asOf": self.now.isoformat(), "rows": [home("https://movoto/747", "2026-11-18", 750000, "743-747 S Mildred St Philadelphia, PA 19147")]})
            merged = feed.merge_city(root, "philadelphia", self.now)
        row, = merged["rows"]
        self.assertEqual((row["key"], row["firstSeen"], row["lastSeen"]),
                         ("743 S MILDRED ST 19147", "2026-11-18T01:00:00+00:00", self.now.isoformat()))

    def test_merge_reads_every_publishers_latest_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            def snapshot(provider, as_of, rows):
                feed.write_snapshot(root / "sources" / provider / "chicago" / "new-listings.json",
                                    {"status": "ready", "source": provider, "asOf": as_of.isoformat(), "partial": False, "rows": rows})

            snapshot("movoto", self.now - timedelta(days=2), [
                home("https://movoto/1", "2026-11-20", 310000, "220 S Green St Unit 4S Chicago, IL 60607", photos=["m1"]),
                home("https://movoto/2", "2026-11-10", address="9 Old Rd, Chicago, IL 60601")])  # older, still kept
            snapshot("atproperties", self.now, [
                home("https://at/1", "2026-11-21", 299000, "220 S Green Street #4S, Chicago, IL 60607", photos=["a1", "a2"],
                     description="A penthouse.", beds=4),
                home("https://at/2", "2026-11-22", address="5 Elm St, Chicago, IL 60614"),
                home("https://at/3", "2026-11-22", 412000, address="5 Elm St, Chicago, IL 60614"),   # another unit: its own price
                home("https://at/2b", "2026-11-22", address="5 Elm St, Chicago, IL 60614")])  # at/2 again under another link
            snapshot("weichert", self.now - timedelta(days=8), [home("https://w/1", "2026-11-23", address="1 Oak St, Chicago, IL 60601")])
            merged = feed.merge_city(root, "chicago", self.now)
        self.assertEqual(set(merged["publishers"]), {"movoto", "atproperties"})  # Weichert's snapshot is too old
        self.assertEqual((merged["entries"], merged["homes"]), (5, 4))
        green, = [r for r in merged["rows"] if r["key"] == "220 S GREEN ST #4S 60607"]
        self.assertEqual((green["date"], green["price"], green["url"]), ("2026-11-20", 299000, "https://at/1"))
        self.assertEqual((green["photos"], green["description"], green["beds"]), (["a1", "a2"], "A penthouse.", 4))
        self.assertEqual([e["provider"] for e in green["sources"]], ["atproperties", "movoto"])
        self.assertEqual({e["url"] for e in green["sources"]}, {"https://at/1", "https://movoto/1"})

    def test_homes_accumulate_until_too_old_or_off_the_market(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "sources" / "movoto" / "chicago" / "new-listings.json"

            def run(now, rows, inactive=()):
                feed.write_snapshot(path, {"status": "ready", "source": "Movoto", "asOf": now.isoformat(), "rows": rows})
                merged = feed.merge_city(root, "chicago", now, inactive)
                feed.write_snapshot(root / "chicago" / "listings.json", merged)
                return merged, {r["url"]: r for r in merged["rows"]}

            first = self.now - timedelta(days=40)
            run(first, [home("https://m/a", "2026-10-14", address="1 A St, Chicago, IL 60601", photos=["p1"], description="Nice."),
                        home("https://m/b", "2026-10-14", address="2 B St, Chicago, IL 60601"),
                        home("https://m/c", "2026-10-13", address="3 C St, Chicago, IL 60601")])
            merged, rows = run(self.now - timedelta(days=20), [home("https://m/b", "2026-10-14", address="2 B St, Chicago, IL 60601")])
            self.assertEqual(set(rows), {"https://m/a", "https://m/b", "https://m/c"})   # not seen again is not dropped
            self.assertEqual(rows["https://m/a"]["lastSeen"], first.isoformat())
            self.assertEqual(rows["https://m/b"]["firstSeen"], first.isoformat())
            self.assertEqual(rows["https://m/b"]["lastSeen"], (self.now - timedelta(days=20)).isoformat())
            # now: a property page says C is off the market; A is over 30 days old, so it is slimmed
            merged, rows = run(self.now, [home("https://m/d", "2026-11-23", address="4 D St, Chicago, IL 60601", photos=["p2"])],
                               inactive=["https://m/c"])
            self.assertEqual(set(rows), {"https://m/a", "https://m/b", "https://m/d"})
            self.assertNotIn("photos", rows["https://m/a"])
            self.assertTrue(all("photos" not in e and "description" not in e for e in rows["https://m/a"]["sources"]))
            self.assertEqual(rows["https://m/a"]["description"], "Nice.")
            self.assertEqual(rows["https://m/d"]["photos"], ["p2"])
            self.assertEqual(merged["offMarket"], {"https://m/c": feed.window("chicago", self.now)[1]})
            self.assertEqual(merged["seenThisWeek"], 1)
            # 181 days after A and B were listed they are dropped; D stays
            later = datetime(2027, 4, 14, 2, tzinfo=timezone.utc)
            _, rows = run(later, [])
            self.assertEqual(set(rows), {"https://m/d"})


class SeedTests(unittest.TestCase):
    now = datetime(2026, 11, 24, 15, tzinfo=timezone.utc)

    def local_file(self, root):
        rows = [
            {"key": "1 A ST 60601", "url": "https://m/a", "address": "1 A St, Chicago, IL 60601", "date": "2026-11-20", "price": 300000,
             "source": "Movoto", "photos": ["https://img/1.jpg"], "description": "Lovely home, sold strictly AS-IS.", "summary": "Lovely", "broker": "X Realty",
             "beds": 3, "sqft": 1200, "lat": 41.9, "lon": -87.6, "zip": "60601",
             "firstSeen": "2026-11-20T01:00:00+00:00", "lastSeen": "2026-11-22T01:00:00+00:00",
             "sources": [{"provider": "movoto", "source": "Movoto", "url": "https://m/a", "asOf": "2026-11-22T01:00:00+00:00",
                          "photos": ["https://img/1.jpg"], "description": "Lovely home.", "price": 300000}]},
            {"key": "2 B ST 60601", "url": "https://m/b", "address": "2 B St, Chicago, IL 60601", "date": "2026-11-21", "price": 250000,
             "source": "Movoto", "sources": [{"provider": "movoto", "source": "Movoto", "url": "https://m/b", "asOf": "2026-11-21T01:00:00+00:00"}]},
            {"key": "3 C ST 60601", "url": "https://m/c", "address": "3 C St, Chicago, IL 60601", "date": "2026-04-01", "price": 200000,
             "source": "Movoto", "sources": []},   # listed over 180 days ago
        ]
        feed.write_snapshot(root / "chicago" / "listings.json", {"status": "ready", "rows": rows})

    def test_export_keeps_only_published_facts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, out = Path(tmp, "data"), Path(tmp, "seed")
            self.local_file(root)
            self.assertEqual(feed.export_seed(root, out, self.now, ["chicago"]), {"chicago": 2})
            seed = json.loads((out / "chicago.json").read_text())
        text = json.dumps(seed)
        for banned in ("description", "photos", "summary", "broker", "Lovely", "img/1.jpg", "X Realty", "AS-IS", "strictly"):
            self.assertNotIn(banned, text)
        self.assertEqual(seed["rows"][0]["signals"], {"as_is": True})   # the tag by name, never the phrase it matched
        a = seed["rows"][0]
        self.assertEqual((a["key"], a["price"], a["beds"], a["lat"], a["lastSeen"]), ("1 A ST 60601", 300000, 3, 41.9, "2026-11-22T01:00:00+00:00"))
        self.assertEqual(a["sources"], [{"provider": "movoto", "source": "Movoto", "url": "https://m/a", "asOf": "2026-11-22T01:00:00+00:00"}])
        self.assertEqual(seed["rows"][1]["lastSeen"], "2026-11-21T01:00:00+00:00")   # from the read time when not recorded

    def test_import_adds_never_overwrites_is_idempotent_and_yields_to_a_real_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            local, seed, hosted = Path(tmp, "local"), Path(tmp, "seed"), Path(tmp, "hosted")
            self.local_file(local)
            feed.export_seed(local, seed, self.now, ["chicago"])
            # the hosted store already holds B, read by its harvester at a different price
            feed.write_snapshot(hosted / "chicago" / "listings.json", {"status": "ready", "rows": [
                {"key": "2 B ST 60601", "url": "https://w/b", "address": "2 B Street, Chicago, IL 60601", "date": "2026-11-21",
                 "price": 249000, "source": "Weichert", "sources": [{"provider": "weichert", "url": "https://w/b", "asOf": "2026-11-23T01:00:00+00:00"}]}]})
            self.assertEqual(feed.import_seed(seed, hosted, self.now, ["chicago"]), {"chicago": 1})
            self.assertEqual(feed.import_seed(seed, hosted, self.now, ["chicago"]), {"chicago": 0})
            merged = json.loads((hosted / "chicago" / "listings.json").read_text())
            by = {r["key"]: r for r in merged["rows"]}
            self.assertEqual(by["2 B ST 60601"]["price"], 249000)
            self.assertNotIn("seeded", by["2 B ST 60601"])
            self.assertTrue(by["1 A ST 60601"]["seeded"])
            self.assertEqual(by["1 A ST 60601"]["lastSeen"], "2026-11-22T01:00:00+00:00")
            # an ordinary merge keeps the stub; a later read of A replaces it with the full record
            feed.write_snapshot(hosted / "sources" / "movoto" / "chicago" / "new-listings.json", {"status": "ready", "source": "Movoto",
                "asOf": self.now.isoformat(), "rows": [home("https://m/a", "2026-11-20", 295000, "1 A Street, Chicago, IL 60601", photos=["p"])]})
            merged = feed.merge_city(hosted, "chicago", self.now)
        a, = [r for r in merged["rows"] if r["key"] == "1 A ST 60601"]
        self.assertNotIn("seeded", a)
        self.assertEqual((a["price"], a["photos"], a["firstSeen"]), (295000, ["p"], "2026-11-20T01:00:00+00:00"))
        self.assertEqual(a["lastSeen"], self.now.isoformat())


class ApiAndModeTests(unittest.TestCase):
    now = datetime(2026, 11, 24, 16, tzinfo=timezone.utc)

    def test_scheduled_modes(self):
        for hour, mode in ((0, "for_sale"), (12, "for_sale"), (16, "sold"), (20, "for_sale"), (3, "for_sale")):
            self.assertEqual(feed.scheduled_mode(self.now.replace(hour=hour)), mode)

    def test_api_rows_are_read_through_the_session(self):
        calls = []

        class Load:
            def __call__(self, url):
                return SimpleNamespace(html="")

            def json(self, url, page_url=None, **kwargs):
                calls.append((url, page_url))
                return {"homes": [{"url": "https://x/1", "address": "1 A Street, Chicago, IL 60601",
                                   "date": "2026-11-24", "price": 300000, "source": "X"}]}

        source = SimpleNamespace(NAME="X", PATHS={"chicago": "/"}, MODES=("for_sale",), MAX_PAGES=1, API=True,
                                 api_url=lambda city, number: "https://x/api" if number == 1 else None,
                                 search_url=lambda city, number: "https://x/search",
                                 search_json=lambda payload, city, zone: payload["homes"])
        result = feed.read_source(source, "chicago", self.now, Load(), lambda _: None)
        self.assertEqual((result["transport"], len(result["rows"])), ("api", 1))
        self.assertEqual(calls, [("https://x/api", "https://x/search")])

    def test_robots_refusal_is_a_failure_not_a_page_read(self):
        class Robots:
            def allowed(self, url):
                return False

        with self.assertRaises(ValueError):
            feed.read_source(everyhome, "philadelphia", self.now, lambda url: None, lambda _: None, robots=Robots())

    def test_capture_redacts_credentials(self):
        from engine.listing_sources import browser
        self.assertEqual(browser.redact({"Cookie": "a", "Accept": "b", "X-Api-Key": "c"}),
                         {"Cookie": "<redacted>", "Accept": "b", "X-Api-Key": "<redacted>"})

    def test_day_coverage_stops_after_two_settled_days(self):
        later = datetime(2026, 11, 26, 16, tzinfo=timezone.utc)
        record = {}
        feed.update_days(record, {"days": {"2026-11-24": 5}}, "chicago", later)
        self.assertIsNone(feed.stop_day_for(record))
        feed.update_days(record, {"days": {"2026-11-24": 5}}, "chicago", later)
        self.assertTrue(record["days"]["2026-11-24"]["complete"])
        feed.update_days(record, {"days": {"2026-11-25": 3}}, "chicago", later)
        feed.update_days(record, {"days": {"2026-11-25": 3}}, "chicago", later)
        self.assertEqual(feed.stop_day_for(record), "2026-11-24")
        # a changed count reopens the day
        feed.update_days(record, {"days": {"2026-11-24": 6}}, "chicago", later)
        self.assertFalse(record["days"]["2026-11-24"]["complete"])

    def test_undated_row_borrows_a_date_only_from_the_same_price(self):
        undated = {"provider": "compass", "asOf": "2026-11-24T02:00:00+00:00", "url": "c",
                   "address": "1 A St", "price": 300000, "source": "Compass", "dateUnknown": True}
        dated = {"provider": "trulia", "asOf": "2026-11-24T01:00:00+00:00", "url": "t",
                 "address": "1 A St", "date": "2026-11-23", "price": 300000, "source": "Trulia"}
        row = feed.merge_home("1 A ST", [undated, dated])
        self.assertEqual(row["date"], "2026-11-23")
        self.assertNotIn("dateUnknown", row["sources"][0])
        self.assertIsNone(feed.merge_home("1 A ST", [{"provider": "compass", "asOf": "2026-11-24T02:00:00+00:00",
                                                      "url": "c2", "address": "1 A St", "price": 300000,
                                                      "source": "Compass", "dateUnknown": True}]))

    def test_cooldown_is_per_job_and_site(self):
        publishers = {}
        feed.note_failure(publishers.setdefault(feed.publisher_slot("trulia", "sold"), {}), self.now,
                          Blocked("HTTP 403", 403))
        self.assertIn("trulia:sold", publishers)
        self.assertNotIn("trulia", publishers)
        self.assertTrue(feed.publisher_record(publishers, "trulia", "sold")["coolUntil"])

    def test_field_conflict_prefers_the_more_confident_source(self):
        entries = [
            {"provider": "trulia", "asOf": "2026-11-24T01:00:00+00:00", "url": "u1", "address": "1 A St",
             "date": "2026-11-23", "price": 300000, "source": "Trulia", "beds": 1},
            {"provider": "onekey", "asOf": "2026-11-23T01:00:00+00:00", "url": "u2", "address": "1 A St",
             "date": "2026-11-22", "price": 300000, "source": "OneKey", "beds": 2, "sqft": 900},
        ]
        row = feed.merge_home("1 A ST", entries)
        self.assertEqual((row["beds"], row["sqft"]), (2, 900))

    def test_browser_closed_detection(self):
        self.assertTrue(feed.is_browser_closed(OSError("Browser read failed: Playwright connection closed")))
        self.assertTrue(feed.is_browser_closed(OSError("Target page, context or browser has been closed")))
        self.assertFalse(feed.is_browser_closed(OSError("HTTP 403")))

    def test_headless_default_follows_display(self):
        from engine.listing_sources import browser
        with patch.dict("os.environ", {"DISPLAY": ":99"}, clear=False):
            self.assertFalse(browser.headless_default())
        with patch.dict("os.environ", {}, clear=True):
            self.assertTrue(browser.headless_default())
        with patch.dict("os.environ", {"DISPLAY": ":99", "REALIST_LISTING_HEADLESS": "1"}, clear=False):
            self.assertTrue(browser.headless_default())


def coldwell_results(statuses, next_page=True, badge="Coming Soon"):
    """A hand-made "Newest" results page in Coldwell Banker's shape: one item-list entry and one card per status.
    A pinned "Coming Soon" card wears `badge` in its corner, which is not always "Coming Soon"."""
    base = coldwell_banker.HOST + "/pa/philadelphia/"
    entries = [{"@type": ["Product", "RealEstateListing"], "url": f"{base}{n}-example-st/pid_{9000 + n}/"}
               for n in range(len(statuses))]
    collection = {"@type": "CollectionPage", "mainEntity": {"itemListElement": entries}}
    cards = "".join(
        f'<div class="property-snapshot-psr-panel" data-pid="{9000 + n}" data-detailurl="/pa/philadelphia/{n}-example-st/pid_{9000 + n}/">'
        + (f'<span class="property-status-indicator-text">{badge}</span>' if status == "Coming Soon" else "")
        + f'<div class="description-summary"><ul><li>Townhouse</li><li>{status}</li><li class="updated-info">Updated 2 hours ago</li>'
          f'<li>MLS #TEST{n}</li></ul></div></div>'
        for n, status in enumerate(statuses))
    more = f'<link rel="next" href="{base}p_2/" />' if next_page else ""
    return Page(more + schema(collection) + cards)


class ColdwellBankerPinnedTests(unittest.TestCase):
    """The "Newest" results pin every "Coming Soon" home first; in December 2026 they filled two to three pages."""

    def test_pinned_pages_and_cards_are_skipped(self):
        self.assertEqual(coldwell_banker.detail_links(coldwell_results(["Coming Soon"] * 24), "philadelphia"), [])
        # a pinned home wearing a "Price Reduced" badge is still Coming Soon: the old badge check read all 24
        page = coldwell_results(["Coming Soon"] * 24, badge="Price Reduced")
        self.assertEqual(coldwell_banker.detail_links(page, "philadelphia"), [])

    def test_a_mixed_page_with_few_active_homes_defers_to_the_next_page(self):
        self.assertEqual(coldwell_banker.detail_links(coldwell_results(["Coming Soon"] * 23 + ["Active"]), "philadelphia"), [])
        # ...unless it is the last page
        links = coldwell_banker.detail_links(coldwell_results(["Coming Soon"] * 23 + ["Active"], next_page=False), "philadelphia")
        self.assertEqual([link.rsplit("/", 2)[1] for link in links], ["pid_9023"])

    def test_active_homes_only(self):
        statuses = ["Coming Soon"] * 4 + ["Active"] * 10 + ["Pending"]
        links = coldwell_banker.detail_links(coldwell_results(statuses), "philadelphia")
        self.assertEqual([link.rsplit("/", 2)[1] for link in links], [f"pid_{9000 + n}" for n in range(4, 15)])
        self.assertEqual(len(coldwell_banker.detail_links(coldwell_results(["Active"] * 24), "philadelphia")), 24)

    def test_cards_missing_is_a_break(self):
        page = coldwell_results(["Active"] * 3)
        with self.assertRaises(ValueError):
            coldwell_banker.detail_links(Page(page.html.replace("property-snapshot-psr-panel", "result-card")), "philadelphia")

    def test_read_source_walks_past_the_pinned_pages(self):
        base = coldwell_banker.HOST + "/pa/philadelphia/"
        now = datetime(2026, 12, 8, 15, tzinfo=timezone.utc)
        listing = {"@type": ["Product", "RealEstateListing"], "name": "1 Example St", "datePosted": "2026-12-07T00:00:00-05:00",
                   "offers": {"price": 250000, "priceCurrency": "USD", "availability": "https://schema.org/InStock"}}

        def results(statuses):
            page = coldwell_results(statuses)
            return Page(page.html + f'<a href="{base}p_2/">2</a><a href="{base}p_3/">3</a><a href="{base}p_4/">4</a>')

        pages = {base: results(["Coming Soon"] * 24), base + "p_2/": results(["Coming Soon"] * 24),
                 base + "p_3/": results(["Coming Soon"] * 23 + ["Active"]), base + "p_4/": results(["Active"] * 24)}
        requested = []

        def load(url):
            requested.append(url)
            if url in pages:
                return pages[url]
            return Page(schema(dict(listing, url=url)) + "<li><strong>Status: </strong> Active</li>")

        out = feed.read_source(coldwell_banker, "philadelphia", now, load, lambda s: None)
        self.assertEqual(requested[:4], [base, base + "p_2/", base + "p_3/", base + "p_4/"])
        self.assertEqual((len(out["rows"]), out["error"], out["days"]), (feed.PROPERTY_LIMIT, None, {"2026-12-07": 16}))


class NorthropLinkTests(unittest.TestCase):
    def results(self, *hrefs):
        return Page('<div class="snippet-listings"><div class="teasers">'
                    + "".join(f'<a href="{h}">Listing</a>' for h in hrefs) + "</div></div>")

    def test_absolute_and_relative_links(self):
        page = self.results(northrop.HOST + "/listing/paph9000001-1-example-st-philadelphia-pa-19103/",
                            "/listing/paph9000002-2-example-ave-unit-3-philadelphia-pa-19146/",
                            "/listing/mdbc9000003-3-example-rd-baltimore-md-21201/")
        self.assertEqual(northrop.detail_links(page, "philadelphia"),
                         [northrop.HOST + "/listing/paph9000001-1-example-st-philadelphia-pa-19103/",
                          northrop.HOST + "/listing/paph9000002-2-example-ave-unit-3-philadelphia-pa-19146/"])

    def test_no_philadelphia_links_says_what_the_page_held_in_numbers(self):
        page = self.results("/listing/mdbc9000003-3-example-rd-baltimore-md-21201/")
        with self.assertRaisesRegex(ValueError, r"^Missing Philadelphia listings \(1 listing links, 1 result lists, 0 kB page\)$"):
            northrop.detail_links(page, "philadelphia")

    def test_search_asks_for_homes_for_sale_only(self):
        self.assertIn("search_type=Residential&", northrop.search_url("philadelphia", 1))


class LightReadTests(unittest.TestCase):
    """Every for-sale run reads the newest page of every other eligible site once (live_listings.read_light); the deep
    read of the site whose turn it is, the rotation, the cool-downs and the failure counts stay as they were."""
    now = datetime(2026, 12, 8, 15, tzinfo=timezone.utc)

    def setUp(self):
        feed.LAST_TOUCH.clear()
        self.addCleanup(feed.LAST_TOUCH.clear)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.calls = []

    def fake_read(self, rows=None, fail=None, light_rows=None):
        """read_source as a stand-in: records (site, light) and answers with one home per site, or raises/returns
        `fail[site]` (an exception, or a candidate error when wrapped in a tuple)."""
        def read(source, city, now, load, pause, mode="for_sale", robots=None, stop_day=None, previous=None, light=False):
            key = feed.key_of(source)
            self.calls.append((key, light))
            got = (fail or {}).get(key)
            if isinstance(got, Exception):
                raise got
            made = [home(f"https://{key}.example/{n}", date="2026-12-07", address=f"{n} {key.title()} St, Chicago, IL 60614")
                    for n in range(light_rows if light and light_rows is not None else 1 if rows is None else rows)]
            return {"source": source.NAME, "pages": 1, "partial": True, "interrupted": got is not None,
                    "error": got[0] if isinstance(got, tuple) else None, "skipped": {"date": 0, "price": 0},
                    "transport": "page", "days": {}, "rows": made}
        return read

    def run_place(self, city="chicago", when=None, **kw):
        with patch.object(feed, "read_source", side_effect=kw.pop("read", None) or self.fake_read()):
            return feed.publish(self.root, city, None, kw.pop("details", 0), now=when or self.now,
                                load=lambda url: self.fail("no request in this test"), pause=lambda _: None, **kw)

    def state(self, city="chicago"):
        return json.loads((self.root / city / "harvest-state.json").read_text())["publishers"]

    def test_every_other_site_gets_one_light_read_and_the_turn_site_its_deep_read(self):
        names = feed.eligible("chicago")
        self.run_place()
        self.assertEqual([k for k, light in self.calls if not light], names[:1])
        self.assertEqual(sorted(k for k, light in self.calls if light), sorted(names[1:]))
        self.assertEqual(len(self.calls), len(names))   # nobody read twice
        saved = self.state()
        self.assertEqual(saved[names[0]]["lastAttemptAt"], self.now.isoformat())
        for key in names[1:]:   # a light read is not the site's turn, nor a full read
            self.assertEqual(saved[key]["lightAt"], self.now.isoformat())
            self.assertNotIn("lastAttemptAt", saved[key])
            self.assertNotIn("lastSuccessAt", saved[key])
            self.assertNotIn("days", saved[key])
        merged = json.loads((self.root / "chicago" / "listings.json").read_text())
        self.assertEqual(set(merged["publishers"]), set(names))   # light-read homes are merged like any other

    def test_rotation_order_is_unchanged_by_light_reads(self):
        names = feed.eligible("chicago")
        for run in range(2 * len(names)):
            self.calls.clear()
            self.run_place(when=self.now + timedelta(hours=8 * run))
            self.assertEqual([k for k, light in self.calls if not light], [names[run % len(names)]])

    def test_a_resting_site_is_skipped(self):
        names = feed.eligible("chicago")
        (self.root / "chicago").mkdir(parents=True)
        (self.root / "chicago" / "harvest-state.json").write_text(json.dumps({"publishers": {
            names[2]: {"coolUntil": (self.now + timedelta(hours=5)).isoformat(), "blocks": 1}}}))
        self.run_place()
        self.assertNotIn(names[2], [k for k, _ in self.calls])
        self.assertEqual(len(self.calls), len(names) - 1)

    def test_a_refusal_rests_the_site_and_nothing_asks_it_again(self):
        names = feed.eligible("chicago")
        refused = names[1]
        enriched = []
        real = feed.enrich
        with patch.object(feed, "enrich", side_effect=lambda snap, *a, **k: enriched.append(snap["provider"]) or real(snap, *a, **k)):
            self.run_place(read=self.fake_read(fail={refused: Blocked("HTTP 429", 429)}), details=20)
        self.assertEqual([k for k, _ in self.calls].count(refused), 1)
        self.assertNotIn(refused, enriched)
        record = self.state()[refused]
        self.assertEqual((record["failures"], record["blocks"], record["lightFailures"]), (1, 1, 1))
        self.assertEqual(datetime.fromisoformat(record["coolUntil"]) - self.now, timedelta(hours=feed.COOL_DOWN_HOURS[0]))
        self.assertNotIn("lastAttemptAt", record)
        # next run: still resting, so neither its turn nor a light read touches it
        self.calls.clear()
        self.run_place(when=self.now + timedelta(hours=8))
        self.assertNotIn(refused, [k for k, _ in self.calls])

    def test_a_light_read_failure_counts_once_and_a_light_success_clears_only_a_light_run_of_failures(self):
        names = feed.eligible("chicago")
        broken = names[1]
        self.run_place(read=self.fake_read(fail={broken: ValueError("Missing listing cards")}))
        record = self.state()[broken]
        self.assertEqual((record["failures"], record["lightFailures"], record["lastError"]), (1, 1, "Missing listing cards"))
        self.assertEqual(record["failingSince"], self.now.isoformat())
        # second run: the broken site is the deep read's turn (it was never deep-tried) and fails again there: one more
        self.calls.clear()
        self.run_place(when=self.now + timedelta(hours=8), read=self.fake_read(fail={broken: ValueError("Missing listing cards")}))
        self.assertEqual([k for k, light in self.calls if not light][0], broken)   # then the next site, as always
        self.assertEqual([k for k, _ in self.calls].count(broken), 1)
        self.assertEqual(self.state()[broken]["failures"], 2)
        # a light read that keeps rows does not clear a run a deep read is part of
        self.run_place(when=self.now + timedelta(hours=16))
        self.assertEqual(self.state()[broken]["failures"], 2)
        # ...but clears a run made only of light-read failures
        other = names[2]
        record = {"failures": 2, "lightFailures": 2, "failingSince": self.now.isoformat(), "lastError": "timed out"}
        feed.note_light(record, self.now, 3)
        self.assertEqual((record["failures"], record["failingSince"], record["lastError"]), (0, None, None))
        record = {"failures": 1, "lightFailures": 1, "blocks": 1}
        feed.note_light(record, self.now, 3)
        self.assertEqual(record["failures"], 1)   # a refusal stays until a full read succeeds
        self.assertIsNotNone(other)

    def test_a_readers_fault_on_a_light_read_never_costs_the_deep_read(self):
        names = feed.eligible("chicago")
        self.assertTrue(self.run_place(read=self.fake_read(fail={names[1]: IndexError("list index out of range")})))
        self.assertEqual(json.loads((self.root / "chicago" / "new-listings.json").read_text())["provider"], names[0])
        self.assertEqual(self.state()[names[1]]["failures"], 1)

    def test_a_light_read_that_keeps_no_row_is_not_a_failure(self):
        names = feed.eligible("chicago")
        self.run_place(read=self.fake_read(light_rows=0))
        saved = self.state()
        self.assertEqual(saved[names[0]]["failures"], 0)   # the deep read judges "no listings in the last 7 days"
        for key in names[1:]:
            self.assertEqual((saved[key].get("failures") or 0, saved[key]["lightRows"]), (0, 0))

    def test_named_source_and_sold_runs_read_no_other_site(self):
        with patch.object(feed, "read_source", side_effect=self.fake_read()):
            feed.publish(self.root, "chicago", "weichert", 0, now=self.now, load=lambda u: None, pause=lambda _: None)
        self.assertEqual(self.calls, [("weichert", False)])
        self.calls.clear()
        self.run_place(light=False)
        self.assertEqual([light for _, light in self.calls], [False])

    def test_light_rows_fold_into_the_site_snapshot_and_keep_when_each_home_was_seen(self):
        earlier = self.now - timedelta(days=2)
        previous = {"status": "ready", "asOf": earlier.isoformat(), "provider": "movoto", "source": "Movoto", "pages": 8,
                    "rows": [home("https://m/1", date="2026-12-05"), home("https://m/2", date="2026-12-04"),
                             home("https://m/old", date="2026-11-30", seenAt=(self.now - timedelta(days=8)).isoformat())],
                    "checked": {"https://m/1": earlier.isoformat()}}
        candidate = {"provider": "movoto", "source": "Movoto", "pages": 1, "rows": [home("https://m/1", date="2026-12-05", price=290000),
                                                                                   home("https://m/3", date="2026-12-08")],
                     "checked": {"https://m/3": self.now.isoformat()}}
        out = feed.fold_light(previous, candidate, self.now, {"https://m/2"} - {"https://m/2"})
        seen = {r["url"]: r["seenAt"] for r in out["rows"]}
        self.assertEqual(seen, {"https://m/1": self.now.isoformat(), "https://m/3": self.now.isoformat(),
                                "https://m/2": earlier.isoformat()})   # over a week unseen: dropped
        self.assertEqual((out["asOf"], out["lightAt"], out["pages"]), (earlier.isoformat(), self.now.isoformat(), 8))
        self.assertEqual(set(out["checked"]), {"https://m/1", "https://m/3"})
        self.assertNotIn("https://m/2", {r["url"] for r in feed.fold_light(previous, candidate, self.now, {"https://m/2"})["rows"]})
        # no earlier snapshot: the light read is the site's snapshot, marked partial
        alone = feed.fold_light({}, candidate, self.now)
        self.assertEqual((alone["asOf"], alone["partial"], len(alone["rows"])), (self.now.isoformat(), True, 2))
        # the merge dates each entry by when it was seen, and drops a carried row unseen for a week
        path = self.root / "sources" / "movoto" / "chicago" / "new-listings.json"
        path.parent.mkdir(parents=True)
        stale = dict(previous, asOf=(self.now - timedelta(days=9)).isoformat(),
                     rows=[home("https://m/9", date="2026-12-01"), home("https://m/1", date="2026-12-05", address="9 Other St, Chicago, IL 60614",
                                                                        seenAt=self.now.isoformat())],
                     lightAt=self.now.isoformat())
        path.write_text(json.dumps(stale))
        merged = feed.merge_city(self.root, "chicago", self.now)
        self.assertEqual([r["url"] for r in merged["rows"]], ["https://m/1"])
        self.assertEqual(merged["rows"][0]["lastSeen"], self.now.isoformat())
        self.assertEqual(merged["publishers"]["movoto"]["asOf"], stale["asOf"])   # not shown as freshly read in full

    def test_light_order_spreads_requests_and_caps_the_shared_platform(self):
        order, capped = feed.light_order("san-francisco", {}, self.now, skip=["mlslistings"])
        self.assertEqual((len(order), len(capped)), (1, 1))   # one brokerage of the shared platform a run
        self.assertEqual(set(order + capped), {"vanguard", "corcoran_icon"})
        order, capped = feed.light_order("san-francisco", {}, self.now, skip=["vanguard"])
        self.assertEqual((order, capped), (["mlslistings"], ["corcoran_icon"]))   # the deep read counts
        # least recently read first, deep or light
        publishers = {"vanguard": {"lightAt": self.now.isoformat()}, "corcoran_icon": {"lastAttemptAt": "2026-12-01T00:00:00+00:00"}}
        self.assertEqual(feed.light_order("san-francisco", publishers, self.now, skip=["mlslistings"])[0], ["corcoran_icon"])
        with patch.dict(feed.PLATFORM_LIGHT_READS, {"luxury_presence": 2}):
            order, _ = feed.light_order("alameda", {}, self.now, skip=[])
        self.assertEqual(order, ["mlslistings", "corcoran_icon", "red_oak"][:1] + order[1:])
        self.assertNotEqual(feed.pace_group(order[1]), feed.pace_group(order[0]))

    def test_the_first_light_request_waits_the_readers_gap_after_the_platforms_last_request(self):
        ticks = [100.0]
        waits = []
        feed.touch(["corcoran_icon"], clock=lambda: ticks[0])   # the deep read in San Francisco, just now
        ticks[0] = 103.0
        with patch.object(feed, "interval", return_value=8):
            self.assertEqual(feed.light_wait("red_oak", "https://redoakrealty.com/x", None, clock=lambda: ticks[0]), 5)
            self.assertEqual(feed.light_wait("mlslistings", "https://www.mlslistings.com/x", None, clock=lambda: ticks[0]), 0)
            # in a run: Alameda's deep read is MLSListings, its light read the platform's red_oak, 3 s after the platform
            (self.root / "alameda").mkdir(parents=True)
            (self.root / "alameda" / "harvest-state.json").write_text(json.dumps({"publishers": {
                "corcoran_icon": {"lightAt": (self.now - timedelta(hours=8)).isoformat()}}}))
            with patch.object(feed, "read_source", side_effect=self.fake_read()):
                feed.publish(self.root, "alameda", None, 0, now=self.now, load=lambda u: None, pause=waits.append,
                             clock=lambda: ticks[0])
        self.assertEqual(self.calls, [("mlslistings", False), ("red_oak", True)])
        self.assertEqual(waits[:1], [5])   # the platform was asked 3 s before: red_oak waits the rest of its 8 s

    def test_own_pages_share_one_budget_and_open_a_home_once(self):
        same = "5 Shared St, Chicago, IL 60614"
        a = {"provider": "movoto", "city": "chicago", "rows": [home("https://a/1", date="2026-12-07", address=same)]}
        b = {"provider": "weichert", "city": "chicago", "rows": [home("https://b/1", date="2026-12-07", address=same),
                                                                 home("https://b/2", date="2026-12-07", address="6 Other St, Chicago, IL 60614"),
                                                                 home("https://b/3", date="2026-12-07", address="7 Other St, Chicago, IL 60614")]}
        asked, opened = [], set()
        detail = {"description": "x" * 50, "photos": ["p1", "p2", "p3"]}
        with patch.object(movoto, "detail", return_value=detail, create=True), \
                patch.object(weichert, "detail", return_value=detail, create=True):
            feed.enrich(a, {}, self.now, 20, load=lambda u: asked.append(u) or Page(""), pause=lambda _: None, opened=opened)
            feed.enrich(b, {}, self.now, 1, load=lambda u: asked.append(u) or Page(""), pause=lambda _: None, opened=opened,
                        shared=True)
        self.assertEqual(asked, ["https://a/1", "https://b/2"])   # the shared home once; then the budget left (1)

    def test_a_light_read_opens_its_first_pages_and_only_new_homes(self):
        base = coldwell_banker.HOST + "/pa/philadelphia/"
        listing = {"@type": ["Product", "RealEstateListing"], "name": "1 Example St", "datePosted": "2026-12-07T00:00:00-05:00",
                   "offers": {"price": 250000, "priceCurrency": "USD", "availability": "https://schema.org/InStock"}}

        def results(statuses):
            page = coldwell_results(statuses)
            return Page(page.html + f'<a href="{base}p_2/">2</a><a href="{base}p_3/">3</a><a href="{base}p_4/">4</a>')

        pages = {base: results(["Coming Soon"] * 24), base + "p_2/": results(["Coming Soon"] * 24),
                 base + "p_3/": results(["Coming Soon"] * 4 + ["Active"] * 10), base + "p_4/": results(["Active"] * 24)}
        requested = []

        def load(url):
            requested.append(url)
            return pages.get(url) or Page(schema(dict(listing, url=url)) + "<li><strong>Status: </strong> Active</li>")

        known = f"{base}4-example-st/pid_9004/"
        previous = {"status": "ready", "asOf": self.now.isoformat(),
                    "rows": [dict(home(known, date="2026-12-06"))], "checked": {f"{base}5-example-st/pid_9005/": "2026-12-07"}}
        out = feed.read_source(coldwell_banker, "philadelphia", self.now, load, lambda s: None, previous=previous, light=True)
        self.assertEqual(requested, [base, base + "p_2/", base + "p_3/", f"{base}6-example-st/pid_9006/",
                                     f"{base}7-example-st/pid_9007/"])   # 3 search pages, 2 new homes; 5 requests
        self.assertEqual(sorted(r["url"] for r in out["rows"]), sorted([known, f"{base}6-example-st/pid_9006/",
                                                                         f"{base}7-example-st/pid_9007/"]))
        # four pinned pages: the light read stops at its cap with nothing, and that is not an error
        requested.clear()
        pages[base + "p_3/"] = results(["Coming Soon"] * 24)
        out = feed.read_source(coldwell_banker, "philadelphia", self.now, load, lambda s: None, light=True)
        self.assertEqual((len(requested), out["rows"], out["error"]), (3, [], None))
        # a refusal on a new home's page stops the read there
        requested.clear()
        pages[base + "p_3/"] = results(["Coming Soon"] * 4 + ["Active"] * 10)

        def refusing(url):
            if "pid_" in url:
                requested.append(url)
                raise Blocked("HTTP 403", 403)
            return load(url)

        out = feed.read_source(coldwell_banker, "philadelphia", self.now, refusing, lambda s: None, light=True)
        self.assertIsInstance(out["error"], Blocked)
        self.assertEqual(len([u for u in requested if "pid_" in u]), 1)
        self.assertEqual(feed.light_pages(movoto), 1)
        self.assertEqual(feed.light_pages(coldwell_banker), 3)


if __name__ == "__main__":
    unittest.main()
