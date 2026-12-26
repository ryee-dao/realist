"""San Francisco and Alameda County listing readers (MLSListings, the Luxury Presence brokerage sites) and their
wiring. Every page here is a small hand-made fixture, never a saved publisher page."""
import json
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

from engine import listing_cards as lc
from engine import live_listings as ll
from engine.listing_sources import bay_area, luxury_presence, mlslistings
from engine.listing_sources.browser import BrowserSession
from engine.listing_sources.pages import CITIES, Blocked, InactiveListing, Page

NOW = datetime(2026, 12, 3, 20, tzinfo=timezone.utc)
ZONE = ZoneInfo("America/Los_Angeles")


def card(path, address, price, status="Active", days=0, kind="Condominium", facts=(("1", "Bd"), ("1", "Ba"), ("860", "Sq Ft"))):
    items = "".join(f'<span><strong class="info-item-value d-block">{v}</strong>\n'
                    f'<span class="info-item-label d-block">{label}</span></span>' for v, label in facts)
    return (f'<!-- Listing Result Card -->\n<div class="listing-card"><a class="search-nav-link" href="{path}">img</a>'
            f'<h5 class="card-title font-weight-bold listing-address"><a class="search-nav-link" href="{path}" '
            f'title="{address}" aria-label="{address}">{address}</a></h5>'
            f'<h6><strong class="listing-price d-block">${price}</strong>'
            f'<span class="listing-status status-marker status-active">{status}</span>'
            f'<span class="listing-dom-block">{days} Days on Site</span></h6>'
            f'<div class="listing-info listing-type mb-25">\n   {kind}\n</div>{items}'
            f'<div class="listing-broker"><span>Broker:</span>\n<strong class="d-block">Some Realty</strong></div></div>')


def results(city, *cards, next_page=None):
    slug, criteria = mlslistings.CRITERIA[city]
    link = f'<a href="/Search/Result/{slug}/{next_page}?view=list&amp;criteria={criteria}">Next</a>' if next_page else ""
    return Page("<html><body>" + "".join(cards) + link + "</body></html>")


MD = """<html><body>
<!-- llm:section=metadata -->
<pre style="display:none">
---
listing_id: SF1
status: {status}
price: 895000
beds: 2
baths_full: 1
baths_half: 1
sqft_living: 900
address: "1 Main St"
city: San Francisco
state: CA
zip: 94110
county: "{county}"
lat: 37.75
lng: -122.42
---
</pre>
<!-- /llm:section -->
</body></html>"""


def lp_page(**listing):
    base = {"__typename": "MlsListing", "mlsStatus": "Active", "lpSaleLease": "SALE", "feedId": "bridge_sfar",
            "city": "San Francisco", "stateOrProvince": "CA", "postalCode": "94131", "listPrice": 1500000,
            "lpListingOnMarketTimestamp": "2026-11-20T00:00:00.000Z", "lpDisplayAddress": "771 Corbett Avenue",
            "unitNumber": None, "lpPropertyType": "HOUSE", "bedroomsTotal": 3, "lpCalculatedBath": 2,
            "legacy": {"livingArea": 1800}, "latitude": 37.754, "longitude": -122.442, "listOfficeName": "Some Realty",
            "publicRemarks": "Long remarks about the home, kept in the harvest only.",
            "lpPhotos": [{"photoUrl": "https://photos.example/1.jpg"}]}
    base.update(listing)
    data = {"props": {"pageProps": {"__APOLLO_STATE__": {"ROOT_QUERY": {}, 'MlsListing:{"displayId":"x"}': base}}}}
    return Page(f'<html><script id="__NEXT_DATA__" type="application/json">{json.dumps(data)}</script></html>')


def sitemap(host, entries):
    body = "".join(f"<url><loc>{host}/home-search/listings/{slug}</loc><lastmod>{day}</lastmod></url>" for slug, day in entries)
    return Page(f'<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{body}</urlset>')


class PlaceTests(unittest.TestCase):
    def test_places_are_decided_by_zip_and_town_not_one_town_name(self):
        self.assertTrue(bay_area.in_place("san-francisco", "94110", "San Francisco"))
        self.assertFalse(bay_area.in_place("san-francisco", "94014", "Daly City"))
        self.assertFalse(bay_area.in_place("san-francisco", "94128", "San Francisco"))   # the airport, San Mateo County
        self.assertTrue(bay_area.in_place("alameda", "94707", "Berkeley"))
        self.assertFalse(bay_area.in_place("alameda", "94707", "Kensington"))            # Contra Costa County
        self.assertTrue(bay_area.in_place("alameda", "94546", "Castro Valley"))
        self.assertFalse(bay_area.in_place("alameda", "94596", "Walnut Creek"))
        self.assertFalse(bay_area.in_place("alameda", "94501", "Alameda", state="NV"))

    def test_the_places_have_pacific_time_and_only_local_readers(self):
        self.assertEqual(CITIES["san-francisco"][2], "America/Los_Angeles")
        self.assertEqual(CITIES["alameda"][2], "America/Los_Angeles")
        for mode in ll.MODES:
            for city in ("san-francisco", "alameda"):
                self.assertTrue(set(ll.eligible(city, mode)) <= {"mlslistings", "vanguard", "corcoran_icon", "red_oak"})
        self.assertEqual(ll.eligible("san-francisco"), ["mlslistings", "vanguard", "corcoran_icon"])
        self.assertEqual(ll.eligible("alameda"), ["mlslistings", "corcoran_icon", "red_oak"])
        for key, source in ll.PROVIDERS.items():   # every reader names its cities: none falls back to all of them
            self.assertTrue(hasattr(source, "PATHS"), key)

    def test_the_cities_get_cards(self):
        self.assertIn("san-francisco", lc.CITY_IDS)
        self.assertIn("alameda", lc.CITY_IDS)


class MlsListingsTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(mlslistings, "today_in", lambda zone: date(2026, 12, 3))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_search_keeps_active_homes_in_the_place_with_dates_from_days_on_site(self):
        page = results("san-francisco",
                       card("/property/sf1/1-main-st-san-francisco-ca-94110/11", "1 Main St #2,  San Francisco, CA 94110", "895,000"),
                       card("/property/sf2/2-oak-st-san-francisco-ca-94122/12", "2 Oak St, San Francisco, CA 94122", "1,250,000",
                            days=3, kind="Single Family Residence", facts=(("3", "Bd"), ("2/1", "Ba"), ("1,615", "Sq Ft"),
                                                                           ("3,184", "Sq Ft Lot"))),
                       card("/property/sf3/3-elm-st-san-francisco-ca-94103/13", "3 Elm St, San Francisco, CA 94103", "2,000,000",
                            kind="Commercial Sale"),
                       card("/property/ml4/4-pine-st-daly-city-ca-94014/14", "4 Pine St, Daly City, CA 94014", "900,000"),
                       card("/property/sf5/5-fir-st-san-francisco-ca-94110/15", "5 Fir St, San Francisco, CA 94110", "700,000",
                            status="Pending"))
        rows = mlslistings.search(page, "san-francisco", ZONE)
        self.assertEqual([r["address"] for r in rows], ["1 Main St #2, San Francisco, CA 94110", "2 Oak St, San Francisco, CA 94122"])
        first, second = rows
        self.assertEqual(first["url"], "https://www.mlslistings.com/property/sf1/1-main-st-san-francisco-ca-94110/11")
        self.assertEqual((first["date"], first["price"], first["beds"], first["baths"], first["sqft"], first["zip"]),
                         ("2026-12-03", 895000, 1, 1, 860, "94110"))
        self.assertEqual((second["date"], second["baths"], second["sqft"], second["type"]),
                         ("2026-11-30", 2.5, 1615, "Single Family Residence"))
        self.assertEqual(first["photos"], [])              # no photo links are kept
        self.assertNotIn("description", first)

    def test_alameda_drops_homes_over_the_county_line(self):
        page = results("alameda",
                       card("/property/eb1/1-a-st-berkeley-ca-94707/1", "1 A St, Berkeley, CA 94707", "1,100,000"),
                       card("/property/eb2/2-b-st-kensington-ca-94707/2", "2 B St, Kensington, CA 94707", "1,400,000"),
                       card("/property/eb3/3-c-st-walnut-creek-ca-94596/3", "3 C St, Walnut Creek, CA 94596", "900,000"),
                       card("/property/eb4/4-d-st-oakland-ca-94611/4", "4 D St, Oakland, CA 94611", "1,000,000"))
        self.assertEqual([r["address"] for r in mlslistings.search(page, "alameda", ZONE)],
                         ["1 A St, Berkeley, CA 94707", "4 D St, Oakland, CA 94611"])

    def test_property_page_markdown_view_gives_coordinates_and_status(self):
        url = "https://www.mlslistings.com/property/sf1/1-main-st-san-francisco-ca-94110/11"
        self.assertEqual(mlslistings.detail_url(url), "https://www.mlslistings.com/property/sf1/1-main-st-san-francisco-ca-94110?view=md")
        got = mlslistings.detail(Page(MD.format(status="Active", county="San Francisco County")), url)
        self.assertEqual(got, {"beds": 2, "baths": 1.5, "sqft": 900, "lat": 37.75, "lon": -122.42, "zip": "94110"})
        with self.assertRaises(InactiveListing):
            mlslistings.detail(Page(MD.format(status="Sold", county="San Francisco County")), url)
        with self.assertRaises(InactiveListing):
            mlslistings.detail(Page(MD.format(status="Active", county="San Mateo County")), url)
        with self.assertRaises(ValueError):
            mlslistings.detail(Page("<html>no block</html>"), url)

    def test_harvest_follows_linked_pages_slowly_with_the_plain_fetch(self):
        pages = {mlslistings.search_url("san-francisco", 1): results(
                     "san-francisco", card("/property/sf1/1-main-st-san-francisco-ca-94110/11",
                                           "1 Main St, San Francisco, CA 94110", "895,000"), next_page=2),
                 mlslistings.search_url("san-francisco", 2): results(
                     "san-francisco", card("/property/sf2/2-oak-st-san-francisco-ca-94122/12",
                                           "2 Oak St, San Francisco, CA 94122", "995,000", days=1))}
        loaded, pauses = [], []
        load = lambda url: loaded.append(url) or pages[url]
        got = ll.read_source(mlslistings, "san-francisco", NOW, load, pauses.append)
        self.assertEqual(loaded, list(pages))
        self.assertEqual(len(got["rows"]), 2)
        self.assertTrue(all(3 <= p <= 5 for p in pauses), pauses)

    def test_a_refusal_stops_the_source_for_the_run(self):
        def load(url):
            raise Blocked(f"HTTP 403 from {url}", 403)
        publishers = {}
        out = ll.collect("san-francisco", NOW, publishers, {}, requested="mlslistings", load=load, pause=lambda s: None)
        self.assertEqual(out["status"], "unavailable")
        self.assertEqual(publishers["mlslistings"]["blocks"], 1)
        self.assertTrue(publishers["mlslistings"]["coolUntil"] > NOW.isoformat())

    def test_details_use_the_markdown_view_and_a_small_budget(self):
        rows = [{"url": f"https://www.mlslistings.com/property/sf{i}/{i}-main-st-san-francisco-ca-94110/{i}",
                 "date": "2026-12-01", "price": 900000} for i in range(mlslistings.DETAIL_LIMIT + 5)]
        snapshot = {"provider": "mlslistings", "rows": rows}
        loaded = []

        def load(url):
            loaded.append(url)
            n = url.split("/property/sf", 1)[1].split("/", 1)[0]
            return Page(MD.format(status="Active", county="San Francisco County").replace("SF1", f"SF{n}"))
        ll.enrich(snapshot, {}, NOW, 20, load, lambda s: None)
        self.assertEqual(len(loaded), mlslistings.DETAIL_LIMIT)
        self.assertTrue(all(u.endswith("?view=md") for u in loaded))
        self.assertEqual(sum(1 for r in rows if r.get("lat")), mlslistings.DETAIL_LIMIT)

    def test_the_browser_transport_is_never_used_for_plain_http_sources(self):
        browser = BrowserSession.__new__(BrowserSession)
        self.assertIs(ll.loader_for(mlslistings, browser), ll.fetch)
        self.assertIs(ll.loader_for(luxury_presence.VANGUARD, browser), ll.fetch)
        self.assertIs(ll.loader_for(ll.PROVIDERS["movoto"], browser), browser)
        custom = lambda url: None
        self.assertIs(ll.loader_for(mlslistings, custom), custom)


class LuxuryPresenceTests(unittest.TestCase):
    HOST = "https://vanguardproperties.com"

    def test_sitemap_links_are_the_place_feed_changed_recently_newest_first(self):
        site = luxury_presence.Site("Test", self.HOST, ("san-francisco",))
        page = sitemap(self.HOST, [("8540111-1-Main-Street", "2026-11-20"), ("8540222-2-Oak-Street", "2026-12-02"),
                                   ("5102333-3-Elm-Street", "2026-12-02"), ("8540444-4-Old-Street", "2026-09-01")])
        self.assertEqual(site.detail_links(page, "san-francisco", NOW),
                         [f"{self.HOST}/home-search/listings/8540222-2-Oak-Street",
                          f"{self.HOST}/home-search/listings/8540111-1-Main-Street"])

    def test_listing_pages_give_facts_photo_links_and_remarks_for_the_harvest_only(self):
        site = luxury_presence.VANGUARD
        url = f"{self.HOST}/home-search/listings/8540111-771-Corbett-Avenue"
        row = site.property_row(lp_page(), url, "san-francisco")
        self.assertEqual({k: row[k] for k in ("address", "price", "date", "beds", "baths", "sqft", "lat", "zip", "type")},
                         {"address": "771 Corbett Avenue, San Francisco, CA 94131", "price": 1500000, "date": "2026-11-20",
                          "beds": 3, "baths": 2, "sqft": 1800, "lat": 37.754, "zip": "94131", "type": "House"})
        self.assertEqual(row["photos"], ["https://photos.example/1.jpg"])     # snapshot only, for the photo hold
        self.assertEqual(row["description"], "Long remarks about the home, kept in the harvest only.")
        bad = site.property_row(lp_page(lpPhotos=[{"photoUrl": "http://plain.example/1.jpg"}, {"x": 1}],
                                        publicRemarks="  "), url, "san-francisco")
        self.assertEqual(bad["photos"], [])
        self.assertNotIn("description", bad)
        self.assertEqual(site.property_row(lp_page(unitNumber="5"), url, "san-francisco")["address"],
                         "771 Corbett Avenue #5, San Francisco, CA 94131")

    def test_listing_pages_outside_the_place_or_off_the_market_give_no_row(self):
        site, url = luxury_presence.CORCORAN_ICON, "https://corcoranicon.com/home-search/listings/5102-1-A-St"
        self.assertIsNone(site.property_row(lp_page(mlsStatus="Pending"), url, "san-francisco"))
        self.assertIsNone(site.property_row(lp_page(city="Daly City", postalCode="94014"), url, "san-francisco"))
        self.assertIsNone(site.property_row(lp_page(feedId="ca_ebrd"), url, "san-francisco"))
        self.assertIsNone(site.property_row(lp_page(feedId="ca_ebrd", city="Kensington", postalCode="94707"), url, "alameda"))
        self.assertIsNone(site.property_row(lp_page(lpPropertyType="LAND", feedId="ca_ebrd", city="Oakland",
                                                    postalCode="94611"), url, "alameda"))
        self.assertIsNotNone(site.property_row(lp_page(feedId="ca_ebrd", city="Oakland", postalCode="94611"), url, "alameda"))

    def test_unchanged_pages_are_reused_and_reads_are_capped(self):
        site = luxury_presence.Site("Test", self.HOST, ("san-francisco",))
        links = site.detail_links    # the harvester gives it no clock: by the real one the sitemap days pass the lookback
        site.detail_links = lambda page, city: links(page, city, NOW)
        entries = [(f"8540{i:03d}-{i}-Main-Street", "2026-12-0" + str(1 + i % 2)) for i in range(15)]
        urls = {f"{self.HOST}/home-search/listings/{slug}": day for slug, day in entries}
        known = next(u for u, d in urls.items() if d == "2026-12-01")
        skipped = next(u for u, d in urls.items() if d == "2026-12-01" and u != known)
        previous = {"rows": [{"url": known, "address": "0 Main Street, San Francisco, CA 94131", "price": 1000000,
                              "date": "2026-11-28", "detailAt": "2026-12-02T10:00:00+00:00", "source": "Test"}],
                    "checked": {skipped: "2026-12-02T10:00:00+00:00"}}
        loaded = []

        def load(url):
            loaded.append(url)
            if url.endswith(".xml"):
                return sitemap(self.HOST, entries)
            return lp_page(lpDisplayAddress=url.rsplit("-", 2)[-2] + " Main Street")
        got = ll.read_source(site, "san-francisco", NOW, load, lambda s: None, previous=previous)
        pages = [u for u in loaded if not u.endswith(".xml")]
        self.assertEqual(len(pages), site.PROPERTY_LIMIT)
        self.assertNotIn(known, pages)
        self.assertNotIn(skipped, pages)
        self.assertIn(known, [r["url"] for r in got["rows"]])
        self.assertEqual(got["detailsRead"], site.PROPERTY_LIMIT)
        self.assertIn(skipped, got["checked"])

    def test_one_refusal_rests_every_site_on_the_platform_in_every_place(self):
        """A 429 from any of the three brokerage sites (one platform) rests all three, in both places, for the
        engine's usual cool-down; nothing on the platform is asked again in that run or the next place's run."""
        hosts = {"vanguardproperties.com", "corcoranicon.com", "redoakrealty.com"}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(ll.publishing, "OVERRIDE", False):
            root = Path(tmp)
            asked = []

            def load(url):
                host = url.split("/")[2]
                asked.append(host)
                if host in hosts:
                    raise Blocked(f"HTTP 429 from {url}", 429)
                raise OSError("the other source is down too")    # so the platform's sites are tried
            for city in ("san-francisco", "alameda"):
                ll.publish(root, city, None, 0, now=NOW, load=load, pause=lambda s: None)
            on_platform = [h for h in asked if h in hosts]
            self.assertEqual(len(on_platform), 1, asked)          # one refusal, then no other site on it is asked
            for city in ("san-francisco", "alameda"):
                state = json.loads((root / city / "harvest-state.json").read_text())["publishers"]
                for key in ll.PLATFORMS["luxury_presence"]:
                    if city in luxury_presence.__dict__[{"vanguard": "VANGUARD", "corcoran_icon": "CORCORAN_ICON",
                                                         "red_oak": "RED_OAK"}[key]].PATHS:
                        self.assertEqual(state[key]["coolUntil"], "2026-12-04T08:00:00+00:00", (city, key))
                self.assertIsNone(state.get("mlslistings", {}).get("coolUntil"))
            # twelve hours later the cool-down is over: one polite attempt; a second refusal rests all three for the
            # next, longer step (24 hours)
            asked.clear()
            ll.publish(root, "alameda", None, 0, now=NOW.replace(day=4, hour=9), load=load, pause=lambda s: None)
            self.assertEqual(len([h for h in asked if h in hosts]), 1)
            state = json.loads((root / "alameda" / "harvest-state.json").read_text())["publishers"]
            self.assertEqual({state[k]["coolUntil"] for k in ("corcoran_icon", "red_oak")}, {"2026-12-05T09:00:00+00:00"})


class CardTests(unittest.TestCase):
    class Store:
        def __init__(self, rows):
            self.rows = rows

        def read_lookup(self, name):
            return {}

        def iter_rows(self, city):
            return iter(self.rows)

        def boundary_path(self, city):
            return "/nonexistent/boundaries.geojson"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def write(self, path, obj):
        p = self.root / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(obj))

    def listing(self, url, address, **facts):
        return {"key": address.upper(), "url": url, "address": address, "date": "2026-12-01", "price": 1200000,
                "source": "MLSListings", "sources": [{"provider": "mlslistings", "source": "MLSListings", "url": url}], **facts}

    def test_san_francisco_cards_are_placed_by_recorded_addresses_without_an_estimate(self):
        self.write("san-francisco/areas.json", {"areas": [
            {"key": "Mission|", "name": "Mission", "lat": 37.76, "lon": -122.42, "zips": [], "median12": 1000000},
            {"key": "Sunset/Parkside|", "name": "Sunset/Parkside", "lat": 37.75, "lon": -122.49, "zips": []}]})
        self.write("san-francisco/listings.json", {"asOf": NOW.isoformat(), "rows": [
            self.listing("https://m/1", "100 Valencia St, San Francisco, CA 94110", beds=2, baths=1, sqft=900, type="Condominium",
                         zip="94110"),
            self.listing("https://m/2", "140 Valencia St, San Francisco, CA 94110", zip="94110"),
            self.listing("https://m/3", "1 Nowhere Ln, San Francisco, CA 94122", zip="94122")]})
        store = self.Store([{"address": "100 Valencia St", "zip": "", "area": "Mission", "group": "", "lat": "37.77", "lon": "-122.422"},
                            {"address": "100 Valencia St #3", "zip": "", "area": "Mission", "group": "", "lat": "37.7701", "lon": "-122.4221"}])
        doc = lc.build(self.root, "san-francisco", store, NOW)
        by = {c["url"]: c for c in doc["cards"]}
        first = by["https://m/1"]
        self.assertEqual(first["noEstimate"], lc.NO_ESTIMATE["city"])
        self.assertEqual(first["facts"], {"beds": 2, "baths": 1, "sqft": 900, "type": "Condominium", "homeType": "Condo"})
        self.assertEqual((first["area"]["key"], first["area"]["mapping"]), ("Mission|", "address-match"))
        self.assertEqual(first["pinFrom"], "parcel")
        self.assertEqual(first["links"], [{"source": "MLSListings", "url": "https://m/1"}])
        self.assertEqual((by["https://m/2"]["area"]["key"], by["https://m/2"]["area"]["mapping"]), ("Mission|", "street-match"))
        self.assertNotIn("lat", by["https://m/2"])
        self.assertNotIn("area", by["https://m/3"])

    def test_alameda_cards_take_the_zip_area_and_the_town_for_a_shared_zip(self):
        self.write("alameda/areas.json", {"areas": [
            {"key": "Oakland 94611|", "name": "Oakland 94611", "lat": 37.83, "lon": -122.21, "zips": ["94611"], "sales12": 500},
            {"key": "Piedmont|", "name": "Piedmont", "lat": 37.82, "lon": -122.23, "zips": ["94611", "94610"], "sales12": 90},
            {"key": "Fremont 94536|", "name": "Fremont 94536", "lat": 37.56, "lon": -122.0, "zips": ["94536"]}]})
        self.write("alameda/listings.json", {"asOf": NOW.isoformat(), "rows": [
            self.listing("https://m/1", "1 Crocker Ave, Piedmont, CA 94611", zip="94611"),
            self.listing("https://m/2", "2 Moraga Ave, Oakland, CA 94611", zip="94611"),
            self.listing("https://m/3", "3 Main St, Fremont, CA 94536", zip="94536")]})
        store = self.Store([{"address": "3 Main St", "zip": "94536", "area": "Fremont", "group": "94536",
                             "lat": "37.56", "lon": "-122.01"}])
        doc = lc.build(self.root, "alameda", store, NOW)
        by = {c["url"]: c for c in doc["cards"]}
        self.assertEqual(by["https://m/1"]["area"]["key"], "Piedmont|")
        self.assertEqual(by["https://m/2"]["area"]["key"], "Oakland 94611|")
        self.assertEqual(by["https://m/3"]["area"]["key"], "Fremont 94536|")
        self.assertEqual((by["https://m/3"]["lat"], by["https://m/3"]["pinFrom"]), (37.56, "parcel"))
        self.assertTrue(all(c["noEstimate"] == lc.NO_ESTIMATE["city"] for c in doc["cards"]))


if __name__ == "__main__":
    unittest.main()
