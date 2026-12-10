"""Norfolk listing readers (the two Sierra Interactive brokerage sites) and their wiring. Every page here is a small
hand-made fixture with invented addresses and text, never a saved publisher page."""
import json
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

from engine import live_listings as ll
from engine import station
from engine.listing_sources import hampton_roads, publishing, sierra
from engine.listing_sources.browser import BrowserSession
from engine.listing_sources.pages import CITIES, Blocked, InactiveListing, Page
from engine.photo_hold import Robots
from engine.repair import gate

NOW = datetime(2026, 12, 10, 15, tzinfo=timezone.utc)
ZONE = ZoneInfo("America/New_York")
TREG, CRUSH = sierra.TREG.HOST, sierra.CRUSH.HOST
# the shape of the two sites' robots.txt (read live on 2026-12-10), cut down
ROBOTS = """User-agent: AhrefsBot
Crawl-Delay: 85
Disallow: /sist/

User-agent: *
Crawl-delay: 5
Allow: /res/includes/*.js
Disallow: /res/includes/
Disallow: /sist/
Disallow: /property-search/sist_ajax/
Disallow: /property-search/market-update/
"""


def card(n, street, where, price, mls, path=None, info=(("3", "Beds"), ("2", "Baths"), ("1,400", "Sq.Ft."))):
    path = path or f"/property/{n}-example-st/pid-{n}/"
    items = "".join(f'<div>\n<div class="si-listing__info-value">\n<span>{v}</span>\n</div>\n'
                    f'<div class="si-listing__info-label">\n{label}\n</div>\n</div>' for v, label in info)
    return (f'<div class="si-listings-column">\n<div id="lw{n}" class="si-listing" data-url="{path}" data-offset="{n}">'
            f'<button class="si-listing__like" data-mlsid="{n}" data-mlsregionid="78" data-price="{price}" '
            f'data-mls="{mls}"></button><a href="{path}" class="js-listing-detail"><div class="si-listing__title">'
            f'<div class="si-listing__title-main">{street}</div>\n'
            f'<div class="si-listing__title-description">{where}</div></div></a>'
            f'<div class="si-listing__content"><div class="si-listing__neighborhood"><span '
            f'class="si-listing__neighborhood-place">Some Park</span></div><div class="si-listing__info">{items}</div>'
            f'<div class="si-listing__footer"><div>MLS #: {mls}</div></div></div></div></div>')


def results(*cards, sort="datelisted desc", pager=""):
    return Page('<html><body><div class="js-lw-panel" data-searchid="1">'
                f'<input type="hidden" name="sortby" value="{sort}" /></div>' + "".join(cards) + pager
                + "</body></html>")


def own_page(url="https://www.treg.com/property/1-example-st/pid-1/", mls="10000001", status="Active", kind="Detached",
             street="1 Example St", town="Norfolk", zip_code="23508", posted="2026-12-08", price="350000",
             remarks="An invented description of a home, long enough to count as full text for the engine.",
             description_tag='<div class="si-ld-description js-listing-description">'):
    listing = [{"@context": "https://schema.org", "@type": "RealEstateListing", "url": url, "datePosted": posted},
               {"@context": "https://schema.org/", "@type": ["Product", "House"], "name": f"{street} {town}",
                "address": {"@type": "PostalAddress", "streetAddress": street, "addressLocality": town,
                            "addressRegion": "VA", "postalCode": zip_code},
                "geo": {"latitude": 36.87, "longitude": -76.29},
                "image": f"https://cdn.listingphotos.sierrastatic.com/large/v2/78/78_{mls}_01.jpg",
                "numberOfBedrooms": 3, "numberOfBathroomsTotal": 2,
                "floorSize": {"@type": "QuantitativeValue", "value": 1400, "unitCode": "FTK"},
                "offers": {"@type": "Offer", "priceCurrency": "USD", "price": price}}]
    org = {"@context": "https://schema.org", "@graph": [{"@type": "Organization", "name": "Some Office",
                                                          "address": {"streetAddress": "9 Office Rd"}}]}
    gallery = "".join(f'<img src="https://cdn.listingphotos.sierrastatic.com/{size}/v2/78/78_{mls}_{n:02d}.jpg">'
                      for n in (2, 1, 3) for size in ("large", "pics3x"))
    nearby = '<img src="https://cdn.listingphotos.sierrastatic.com/large/v3/78/78_99999999_01.jpg">'
    return Page(f'<html><head><title>{street} {town} VA {zip_code} | MLS# {mls}</title>'
                f'<script type="application/ld+json">{json.dumps(org)}</script>'
                f'<script type="application/ld+json">{json.dumps(listing)}</script></head><body>'
                f'<script>var x = {{ listingClass: "1",\n listingStatus: "{status}",\n listType: "1",\n'
                f' listTypeDescrip: "{kind}",\n price: {price} }};</script>{gallery}{nearby}'
                f'{description_tag}\n  {remarks}\n</div></body></html>')


class PlaceTests(unittest.TestCase):
    def test_norfolk_is_decided_by_zip_and_town(self):
        self.assertTrue(hampton_roads.in_place("norfolk", "23508", "Norfolk"))
        self.assertTrue(hampton_roads.in_place("norfolk", "23518-1234", "NORFOLK", "Virginia"))
        self.assertFalse(hampton_roads.in_place("norfolk", "23502", "Virginia Beach"))   # a ZIP over the city line
        self.assertFalse(hampton_roads.in_place("norfolk", "23320", "Chesapeake"))
        self.assertFalse(hampton_roads.in_place("norfolk", "23704", "Portsmouth"))
        self.assertFalse(hampton_roads.in_place("norfolk", "23454", "Norfolk"))          # a Virginia Beach code
        self.assertFalse(hampton_roads.in_place("norfolk", "23521", "Norfolk"))          # the base, Virginia Beach
        self.assertFalse(hampton_roads.in_place("norfolk", "23508", "Norfolk", "NC"))
        self.assertFalse(hampton_roads.in_place("alameda", "23508", "Norfolk"))
        self.assertEqual(hampton_roads.address_parts("Norfolk, VA 23508"), ("Norfolk", "VA", "23508"))

    def test_norfolk_has_eastern_time_and_only_its_local_readers(self):
        self.assertEqual(CITIES["norfolk"], ("Norfolk", "VA", "America/New_York"))
        for mode in ll.MODES:
            self.assertTrue(set(ll.eligible("norfolk", mode)) <= {"treg", "crush"})
        self.assertEqual(ll.eligible("norfolk"), ["treg"])                 # Crush waits for a newest-first link
        with mock.patch.dict(ll.PAUSED, {}, clear=True):
            self.assertEqual(ll.eligible("norfolk"), ["treg", "crush"])
        for city in CITIES:
            if city != "norfolk":
                self.assertFalse({"treg", "crush"} & set(ll.eligible(city)), city)
        self.assertEqual(ll.PLATFORMS["sierra"], ("treg", "crush"))

    def test_wiring_backfill_station_repair_and_publish_switch(self):
        self.assertIn("norfolk=10", station.BACKFILL)
        self.assertEqual(ll.parse_budget(station.BACKFILL)["norfolk"], 10)
        self.assertEqual(ll.PLATFORM_BACKFILL_PAGES["sierra"], 2)
        self.assertEqual(station.station_of("treg"), "home")
        self.assertTrue(station.http_only("treg") and station.http_only("crush"))
        self.assertTrue(ll.backfill_reader("treg") and ll.backfill_reader("crush"))
        self.assertEqual(publishing.setting("treg", "norfolk"), publishing.PUBLISH)
        self.assertEqual(publishing.key_of("https://www.wesellhamptonroadsva.com/x"), "crush")
        self.assertTrue(gate.in_place({"address": "1 Example St, Norfolk, VA 23508"}, "norfolk"))
        self.assertFalse(gate.in_place({"address": "1 Example St, Virginia Beach, VA 23454"}, "norfolk"))

    def test_the_browser_transport_is_never_used(self):
        browser = BrowserSession.__new__(BrowserSession)
        self.assertIs(ll.loader_for(sierra.TREG, browser), ll.fetch)
        self.assertIs(ll.loader_for(sierra.CRUSH, browser), ll.fetch)


class RobotsTests(unittest.TestCase):
    def robots(self):
        return Robots(read=lambda url: ROBOTS)

    def test_search_and_own_pages_are_allowed_and_the_ajax_paths_are_not(self):
        robots = self.robots()
        for url in (sierra.TREG.search_url("norfolk", 1), sierra.TREG.search_url("norfolk", 2),
                    sierra.CRUSH.search_url("norfolk", 1), f"{TREG}/property/1-example-st/pid-1/",
                    f"{CRUSH}/property-search/detail/78/10000001/1-example-st-norfolk-va-23508/"):
            self.assertTrue(robots.allowed(url), url)
        for url in (f"{TREG}/sist/x", f"{CRUSH}/property-search/sist_ajax/list", f"{TREG}/res/includes/a.php"):
            self.assertFalse(robots.allowed(url), url)
            with self.assertRaises(ValueError):
                ll.check_robots(robots, url)

    def test_the_crawl_delay_is_a_floor_under_the_readers_own_gap(self):
        robots = self.robots()
        url = sierra.TREG.search_url("norfolk", 1)
        self.assertEqual(ll.gap(robots, url, 1), 5)                     # a shorter own gap is raised to 5 s
        self.assertEqual(ll.gap(robots, url, 9), 9)
        self.assertGreaterEqual(sierra.Site.REQUEST_INTERVAL, sierra.CRAWL_DELAY)   # 5 s even without robots
        pauses = []
        pages = {url: results(card(1, "1 Example St", "Norfolk, VA 23508", 350000, "10000001"),
                              card(2, "2 Example St", "Norfolk, VA 23508", 360000, "10000002"))}

        def load(u):
            return pages.get(u) or own_page(u, mls="1000000" + u.split("pid-")[1][0],
                                            street=f"{u.split('pid-')[1][0]} Example St")
        with mock.patch.object(sierra.Site, "REQUEST_INTERVAL", 1), mock.patch.object(sierra.Site, "JITTER", 0):
            got = ll.read_source(sierra.TREG, "norfolk", NOW, load, pauses.append, robots=robots)
        self.assertEqual(len(got["rows"]), 2)
        self.assertTrue(pauses and all(p >= 5 for p in pauses), pauses)


class TregTests(unittest.TestCase):
    """TREG: search cards carry no date, so a few of the newest homes' own pages are read (datePosted)."""

    def setUp(self):
        self.site = sierra.PropertySite("TREG", TREG, {"norfolk": "/norfolk-real-estate/"})

    def test_card_links_keep_page_order_and_leave_out_neighbouring_cities(self):
        page = results(card(1, "1 Example St", "Norfolk, VA 23508", 350000, "10000001"),
                       card(2, "2 Sample Ave", "Virginia Beach, VA 23502", 410000, "10000002"),
                       card(3, "3 Test Ln", "Chesapeake, VA 23320", 300000, "10000003"),
                       card(4, "4 Model Rd #2", "Norfolk, VA 23502", 199000, "10000004"))
        self.assertEqual(self.site.detail_links(page, "norfolk"),
                         [f"{TREG}/property/1-example-st/pid-1/", f"{TREG}/property/4-example-st/pid-4/"])
        found = sierra.cards(page.html, TREG)[3]
        self.assertEqual((found["street"], found["mls"], found["price"], found["zip"], found["info"]["sq.ft."]),
                         ("4 Model Rd #2", "10000004", 199000, "23502", "1,400"))
        with self.assertRaises(ValueError):
            sierra.cards("<html>a maintenance page</html>", TREG)

    def test_own_page_gives_the_date_facts_remarks_and_this_homes_photos_only(self):
        url = f"{TREG}/property/1-example-st/pid-1/"
        row = self.site.property_row(own_page(url), url, "norfolk")
        self.assertEqual({k: row[k] for k in ("source", "url", "address", "price", "date", "beds", "baths", "sqft",
                                              "type", "lat", "lon", "zip")},
                         {"source": "TREG", "url": url, "address": "1 Example St, Norfolk, VA 23508", "price": 350000,
                          "date": "2026-12-08", "beds": 3, "baths": 2, "sqft": 1400, "type": "Detached", "lat": 36.87,
                          "lon": -76.29, "zip": "23508"})
        self.assertEqual(row["photos"], [f"https://cdn.listingphotos.sierrastatic.com/large/v2/78/78_10000001_{n:02d}.jpg"
                                         for n in (1, 2, 3)])        # gallery order, one size, no nearby home's photo
        self.assertTrue(row["description"].startswith("An invented description"))

    def test_a_half_bath_counted_as_a_whole_one_is_read_from_the_remarks(self):
        url = f"{TREG}/property/1-example-st/pid-1/"

        def baths(total, remarks):
            page = own_page(url, remarks=remarks).html.replace('"numberOfBathroomsTotal": 2',
                                                              f'"numberOfBathroomsTotal": {total}')
            return self.site.property_row(Page(page), url, "norfolk")["baths"]
        self.assertEqual(baths(4, "An invented 3-bedroom, 3.5-bath townhome with a long enough description."), 3.5)
        self.assertEqual(baths(3, "Invented: 2 full baths and 1 half bath, with a long enough description here."), 2.5)
        self.assertEqual(baths(4, "An invented home with 2.5 baths in the text but four on the page, oddly."), 4)
        self.assertEqual(baths(2, "An invented home whose description says nothing about the bathrooms."), 2)
        self.assertEqual(sierra.bath_count(None, "3.5 baths"), None)

    def test_an_attached_home_is_typed_by_its_text(self):
        from engine.listing_analysis import infer_type
        row = {"type": "Attached", "address": "1 Example St, Norfolk, VA 23508"}
        self.assertEqual(infer_type({**row, "description": "An end-unit townhome with an HOA."}, "norfolk"),
                         "Single family")
        self.assertEqual(infer_type({**row, "description": "A second-floor condo with an HOA."}, "norfolk"), "Condo")
        self.assertEqual(infer_type({**row, "description": "A home with an HOA."}, "norfolk"), "Condo")   # as before

    def test_own_pages_not_open_or_not_in_the_place_give_no_row(self):
        url = f"{TREG}/property/1-example-st/pid-1/"
        for page in (own_page(status="Pending"), own_page(status="Under Contract"), own_page(kind="Land"),
                     own_page(kind="Residential Rental"), own_page(town="Virginia Beach", zip_code="23454"),
                     own_page(town="Portsmouth", zip_code="23704"), own_page(posted=""), own_page(price="0")):
            self.assertIsNone(self.site.property_row(page, url, "norfolk"))
        with self.assertRaises(ValueError):
            self.site.property_row(Page("<html><title>Something else</title></html>"), url, "norfolk")

    def test_homes_read_before_are_reused_while_the_card_price_holds_and_reads_are_capped(self):
        cards = [card(n, f"{n} Example St", "Norfolk, VA 23508", 300000 + n, f"1000000{n}") for n in range(1, 10)]
        search = self.site.search_url("norfolk", 1)
        kept = f"{TREG}/property/1-example-st/pid-1/"
        repriced = f"{TREG}/property/2-example-st/pid-2/"
        previous = {"rows": [{"url": kept, "address": "1 Example St, Norfolk, VA 23508", "price": 300001,
                              "date": "2026-12-07", "detailAt": "2026-12-09T10:00:00+00:00", "source": "TREG"},
                             {"url": repriced, "address": "2 Example St, Norfolk, VA 23508", "price": 999999,
                              "date": "2026-12-07", "detailAt": "2026-12-09T10:00:00+00:00", "source": "TREG"}]}
        loaded = []

        def load(url):
            loaded.append(url)
            if url == search:
                return results(*cards)
            n = url.split("pid-")[1][0]
            return own_page(url, mls=f"1000000{n}", street=f"{n} Example St", price=str(300000 + int(n)))
        got = ll.read_source(self.site, "norfolk", NOW, load, lambda s: None, previous=previous)
        opened = loaded[1:]
        self.assertNotIn(kept, opened)
        self.assertIn(repriced, opened)
        self.assertEqual(len(opened), self.site.PROPERTY_LIMIT)
        self.assertEqual(got["detailsRead"], self.site.PROPERTY_LIMIT)
        self.assertIn(kept, [r["url"] for r in got["rows"]])
        self.assertTrue(got["partial"])
        light = ll.read_source(self.site, "norfolk", NOW, load, lambda s: None, previous=previous, light=True)
        self.assertEqual(light["detailsRead"], ll.LIGHT_PROPERTIES)


class CrushTests(unittest.TestCase):
    """Crush: newest-first cards print "Days on Site", so the list date comes from the card."""

    def setUp(self):
        patcher = mock.patch.object(sierra, "today_in", lambda zone: date(2026, 12, 10))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.site = sierra.CRUSH

    def crush_card(self, n, street, where, price, days, info=None):
        info = info or (("3", "Beds"), ("2", "Baths"), ("1,400", "Sq.Ft."), ("1990", "Year Built"),
                        (str(days), "Days on Site"), (f"1000000{n}", "MLS"))
        return card(n, street, where, price, f"1000000{n}", path=f"/property-search/detail/78/1000000{n}/{n}-x/",
                    info=info)

    def test_cards_are_dated_by_days_on_site_and_kept_only_in_the_place(self):
        page = results(self.crush_card(1, "1 Example St", "Norfolk, VA 23508", 350000, 0),
                       self.crush_card(2, "2 Sample Ave #B6", "Norfolk, VA 23505", 155000, 15),
                       self.crush_card(3, "3 Test Ln", "Chesapeake, VA 23320", 300000, 1),
                       self.crush_card(4, "4 Lot Rd", "Norfolk, VA 23513", 90000, 2,
                                       info=(("0.25", "Acres"), ("2", "Days on Site"))),
                       self.crush_card(5, "5 Model Rd", "Norfolk, VA 23502", 280000, 3, info=(("3", "Beds"),)))
        rows = self.site.search(page, "norfolk", ZONE)
        self.assertEqual([(r["address"], r["date"]) for r in rows],
                         [("1 Example St, Norfolk, VA 23508", "2026-12-10"),
                          ("2 Sample Ave #B6, Norfolk, VA 23505", "2026-11-25")])
        first = rows[0]
        self.assertEqual((first["url"], first["price"], first["beds"], first["baths"], first["sqft"], first["zip"],
                          first["source"]),
                         (f"{CRUSH}/property-search/detail/78/10000001/1-x/", 350000, 3, 2, 1400, "23508",
                          "Crush Real Estate Group"))
        self.assertEqual(first["photos"], [])
        self.assertNotIn("description", first)

    def test_a_page_not_sorted_newest_first_is_never_read_as_if_it_were(self):
        page = results(self.crush_card(1, "1 Example St", "Norfolk, VA 23508", 350000, 0), sort="price asc")
        with self.assertRaises(ValueError):
            self.site.search(page, "norfolk", ZONE)

    def test_search_pages_follow_the_pager_and_stop_past_the_window(self):
        first, second = self.site.search_url("norfolk", 1), self.site.search_url("norfolk", 2)
        self.assertTrue(second.endswith("&pg=2"))
        pager = f'<a href="{second[len(CRUSH):].replace("&", "&amp;")}">2</a>'
        pages = {first: results(self.crush_card(1, "1 Example St", "Norfolk, VA 23508", 350000, 1), pager=pager),
                 second: results(self.crush_card(2, "2 Example St", "Norfolk, VA 23508", 360000, 9))}
        loaded = []
        with mock.patch.dict(ll.PAUSED, {}, clear=True):
            got = ll.read_source(self.site, "norfolk", NOW, lambda u: loaded.append(u) or pages[u], lambda s: None)
        self.assertEqual(loaded, [first, second])
        self.assertEqual(len(got["rows"]), 1)
        self.assertEqual(got["skipped"]["date"], 1)

    def test_own_page_adds_details_and_says_when_a_home_is_off_the_market(self):
        url = f"{CRUSH}/property-search/detail/78/10000001/1-example-st/"
        got = self.site.detail(own_page(url, description_tag='<div id="description" class="text-sm" data-x>'), url)
        self.assertEqual({k: got[k] for k in ("beds", "baths", "sqft", "type", "lat", "lon", "zip")},
                         {"beds": 3, "baths": 2, "sqft": 1400, "type": "Detached", "lat": 36.87, "lon": -76.29,
                          "zip": "23508"})
        self.assertEqual(len(got["photos"]), 3)
        self.assertTrue(got["description"].startswith("An invented description"))
        for page in (own_page(url, status="Pending"), own_page(url, town="Virginia Beach", zip_code="23454")):
            with self.assertRaises(InactiveListing):
                self.site.detail(page, url)

    def test_details_use_a_small_budget(self):
        rows = [{"url": f"{CRUSH}/property-search/detail/78/1000000{i}/x/", "date": "2026-12-09", "price": 300000}
                for i in range(9)]
        loaded = []

        def load(url):
            loaded.append(url)
            return own_page(url, mls=url.split("/78/")[1].split("/")[0])
        ll.enrich({"provider": "crush", "rows": rows}, {}, NOW, 20, load, lambda s: None)
        self.assertEqual(len(loaded), self.site.DETAIL_LIMIT)
        self.assertEqual(sum(1 for r in rows if r.get("lat")), self.site.DETAIL_LIMIT)


class TimeoutTests(unittest.TestCase):
    """A request that times out ends that site's reading for the run, in every stage, logged as server/timeout."""

    def test_a_timeout_on_an_own_page_ends_the_read_and_counts_one_failed_run(self):
        search = sierra.TREG.search_url("norfolk", 1)
        page = results(*[card(n, f"{n} Example St", "Norfolk, VA 23508", 300000 + n, f"1000000{n}") for n in range(1, 6)])
        loaded = []

        def load(url):
            loaded.append(url)
            if url == search:
                return page
            if "pid-2" in url:
                raise TimeoutError("timed out")
            n = url.split("pid-")[1][0]
            return own_page(url, mls=f"1000000{n}", street=f"{n} Example St")
        publishers = {}
        out = ll.collect("norfolk", NOW, publishers, {}, requested="treg", load=load, pause=lambda s: None)
        self.assertEqual(len(loaded), 3)                      # search, page 1, page 2 (timed out): nothing after
        self.assertEqual(ll.runlog.classify(TimeoutError("timed out")), ("server", "timeout"))
        self.assertTrue(ll.no_answer(TimeoutError("timed out")) and ll.no_answer(OSError("no route")))
        self.assertFalse(ll.no_answer(Blocked("HTTP 429", 429)) or ll.no_answer(ValueError("bad page")))
        record = publishers["treg"]
        self.assertEqual((record["failures"], record.get("coolUntil")), (1, None))   # a failed run, not a rest
        self.assertEqual(out["status"], "ready")              # the home read before the timeout is kept

    def test_own_pages_stop_at_the_first_timeout(self):
        rows = [{"url": f"{CRUSH}/property-search/detail/78/1000000{i}/x/", "date": "2026-12-09", "price": 300000}
                for i in range(4)]
        loaded = []

        def load(url):
            loaded.append(url)
            raise TimeoutError("timed out")
        refused = ll.enrich({"provider": "crush", "rows": rows}, {}, NOW, 20, load, lambda s: None)
        self.assertIsNone(refused)
        self.assertEqual(len(loaded), 1)


class PlatformTests(unittest.TestCase):
    def test_a_refusal_rests_both_sites_on_the_platform_and_nothing_else_is_asked(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(ll.publishing, "OVERRIDE", False), \
                mock.patch.dict(ll.PAUSED, {}, clear=True):
            root, asked = Path(tmp), []

            def load(url):
                asked.append(url)
                raise Blocked(f"HTTP 429 from {url}", 429)
            ll.publish(root, "norfolk", None, 0, now=NOW, load=load, pause=lambda s: None)
            self.assertEqual(len(asked), 1)                       # one refusal, then neither site is asked again
            state = json.loads((root / "norfolk" / "harvest-state.json").read_text())["publishers"]
            self.assertEqual({state[k]["coolUntil"] for k in ("treg", "crush")}, {"2026-12-11T03:00:00+00:00"})
            self.assertEqual(state["treg"]["blocks"], 1)

    def test_a_bot_check_page_is_a_refusal(self):
        publishers = {}
        challenge = "<html><head><title>Just a moment...</title></head></html>"

        def load(url):
            from engine.listing_sources import pages
            if pages.CHALLENGE_TITLES.search(challenge):
                raise Blocked(f"Bot-check page from {url}", 403)
        out = ll.collect("norfolk", NOW, publishers, {}, requested="treg", load=load, pause=lambda s: None)
        self.assertEqual(out["status"], "unavailable")
        self.assertTrue(publishers["treg"]["coolUntil"] > NOW.isoformat())

    def test_one_home_on_both_sites_is_one_home_with_both_credits(self):
        """The two sites show the same MLS listing under the same address: the merge makes it one home, each site
        credited with its own link."""
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(ll.publishing, "OVERRIDE", False):
            root = Path(tmp)
            base = {"address": "2 Sample Ave #B6, Norfolk, VA 23505", "price": 155000, "date": "2026-12-08",
                    "zip": "23505", "beds": 2, "baths": 1}
            for key, name, url, extra in (
                    ("treg", "TREG", f"{TREG}/property/2-sample-ave-b6/pid-7/",
                     {"photos": [f"https://cdn.listingphotos.sierrastatic.com/large/v1/78/78_10000007_{n:02d}.jpg"
                                 for n in (1, 2, 3)], "lat": 36.89, "lon": -76.27}),
                    ("crush", "Crush Real Estate Group", f"{CRUSH}/property-search/detail/78/10000007/2-sample-ave/",
                     {"sqft": 1300})):
                ll.write_snapshot(root / "sources" / key / "norfolk" / "new-listings.json",
                                  {"status": "ready", "asOf": NOW.isoformat(), "source": name, "provider": key,
                                   "rows": [{**base, "url": url, "source": name, **extra}]})
            merged = ll.merge_city(root, "norfolk", NOW)
            self.assertEqual(merged["homes"], 1)
            home = merged["rows"][0]
            self.assertEqual(sorted(e["provider"] for e in home["sources"]), ["crush", "treg"])
            self.assertEqual((home["sqft"], home["lat"], len(home["photos"])), (1300, 36.89, 3))


class PhotoParityTests(unittest.TestCase):
    """Norfolk's photos go through the same capped, strict-robots path as San Francisco's and Alameda County's."""
    HOST = "cdn.listingphotos.sierrastatic.com"
    # the shape of the photo host's robots.txt (read 2026-12-10): comments only, so no rules
    COMMENTS_ONLY = "# As a condition of accessing this website, you agree to abide by content signals.\n# search: ...\n"

    def setUp(self):
        import shutil
        from engine.photo_hold import PhotoHold
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.hold = PhotoHold(Path(self.tmp, "hold"))

    def test_norfolk_is_a_capped_photo_place_with_summaries_and_cards(self):
        from engine import listing_analysis as la, listing_cards as lc, listing_summary as ls
        self.assertIn("norfolk", la.PHOTO_CITIES)
        self.assertIn("norfolk", la.CAPPED_CITIES)
        self.assertIn("norfolk", la.CITY_IDS)
        self.assertIn("norfolk", lc.CITY_IDS)
        self.assertIn("norfolk", ls.CITY_IDS)

    def items(self, listings=2, photos=3):
        return [{"url": f"{TREG}/property/{n}-example-st/pid-{n}/", "date": f"2026-12-0{9 - n}", "source": "TREG",
                 "photoUrls": [f"https://{self.HOST}/large/v1/78/78_1000000{n}_{i:02d}.jpg" for i in range(1, photos + 1)]}
                for n in range(listings)]

    def fetch(self, answer, loader):
        import urllib.error
        asked = []

        def reader(url):
            asked.append(url)
            if isinstance(answer, int):
                raise urllib.error.HTTPError(url, answer, "nope", {}, None)
            return answer
        report = self.hold.fetch("norfolk", self.items(), loader=loader, robots=Robots(reader, strict=True), now=NOW,
                                 log=lambda *_: None, strict_robots=True, sleep=lambda s: None, clock=lambda: 0.0)
        return report, asked

    def test_a_robots_file_with_no_rules_or_none_at_all_lets_the_photos_be_read(self):
        jpeg = b"\xff\xd8\xff\xe0" + b"\0" * 200
        for answer in (self.COMMENTS_ONLY, 404):
            import shutil
            shutil.rmtree(self.hold.root, ignore_errors=True)
            report, asked = self.fetch(answer, lambda url: (jpeg, "jpg"))
            self.assertEqual((report["photos"], report["robotsRefused"], len(asked)), (6, [], 1), answer)

    def test_a_refused_robots_file_or_a_refused_photo_stops_the_host(self):
        import shutil

        def never(url):
            raise AssertionError("photo requested from a host whose robots.txt was refused")
        for answer in (403, 429, "<!DOCTYPE html><title>Just a moment...</title>captcha"):
            shutil.rmtree(self.hold.root, ignore_errors=True)
            report, _ = self.fetch(answer, never)
            self.assertEqual((report["photos"], report["robotsRefused"]), (0, [self.HOST]), answer)
        shutil.rmtree(self.hold.root, ignore_errors=True)
        calls = []

        def refused(url):
            import urllib.error
            calls.append(url)
            raise urllib.error.HTTPError(url, 403, "Forbidden", {}, None)
        report, _ = self.fetch(self.COMMENTS_ONLY, refused)
        self.assertEqual((report["photos"], len(calls)), (0, 1))    # the first refusal stops the host: no retry


if __name__ == "__main__":
    unittest.main()
