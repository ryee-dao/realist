import json
import tempfile
import unittest
import urllib.error
from datetime import date, datetime, timezone
from pathlib import Path

from engine import sold_photos as sp
from engine.listing_sources.pages import Blocked, Page

NOW = datetime(2026, 11, 26, 12, tzinfo=timezone.utc)
JPEG = b"\xff\xd8\xff\xe0" + b"\0" * 100
HOST = "https://www.movoto.com/"
PID_URL = HOST + "philadelphia-pa/1928-e-lehigh-ave-philadelphia-pa-19125/pid_xs28ue3vlh/"
OLD_URL = HOST + "philadelphia-pa/1928-e-lehigh-ave-philadelphia-pa-19125-310_paph1/"
OTHER_URL = HOST + "philadelphia-pa/22-main-st-philadelphia-pa-19147/pid_abc/"


def sale(**kw):
    base = {"id": "doc-1", "parcel": "311000100", "date": "2026-10-30", "price": 240500, "type": "Single family",
            "address": "1928 E Lehigh Ave", "zip": "19125"}
    base.update(kw)
    base.setdefault("key", sp.home_key(base["address"], base["zip"]))
    return base


def page_data(url=PID_URL, mls="PAPH2667068", n=5, **kw):
    photos = [{"index": i, "sequenceNum": n - i, "url": f"https://pi.movoto.com/p/310/{mls}_0_x{i}.webp"} for i in range(n)]
    data = {"path": url[len(HOST):], "status": "Closed", "isSold": True, "isRentals": False,
            "geo": {"city": "Philadelphia", "state": "PA", "formatAddress": "1928 E Lehigh Ave Philadelphia, PA 19125",
                    "zipcode": "19125"},
            "soldDate": "2026-10-30 00:00:00", "closePrice": 240500, "listDate": "2026-09-03 00:00:00",
            "listPrice": 249000, "mlsNumber": mls, "photoCount": n, "propertyTypeDisplayName": "Townhouse",
            "description": "Nice home", "categorizedPhotos": [{"photos": photos[:2]}, {"photos": photos[2:]}]}
    data.update(kw)
    return data


def page(data):
    return Page('<script type="application/json" id="__INITIAL_STATE__">' + json.dumps({"pageData": data}) + "</script>")


def sitemap(urls):
    rows = "".join(f"<url><loc>{u}</loc><lastmod>{m}</lastmod></url>" for u, m in urls)
    return f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{rows}</urlset>'.encode()


INDEX = (b'<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
         b"<sitemap><loc>https://www.movoto.com/ssl/detail-offmarkethouses/pa_1.xml.gz</loc></sitemap>"
         b"<sitemap><loc>https://www.movoto.com/ssl/detail-offmarkethouses/ny_1.xml.gz</loc></sitemap></sitemapindex>")


class AllowAll:
    def __init__(self, deny=()):
        self.deny = deny

    def allowed(self, url):
        return not any(url.startswith(d) for d in self.deny)


class Fakes:
    def __init__(self, pages):
        self.pages, self.requests = pages, []
        self.image_error = None

    def load_page(self, url):
        self.requests.append(url)
        value = self.pages[url]
        if isinstance(value, Exception):
            raise value
        return page(value)

    def load_bytes(self, url):
        self.requests.append(url)
        if url == sp.SITEMAP_INDEX:
            return INDEX
        return sitemap([(PID_URL, "2026-10-31"), (OLD_URL, "2026-11-01"), (OTHER_URL, "2026-10-01")])

    def load_image(self, url):
        self.requests.append(url)
        if self.image_error and url.endswith(self.image_error[0]):
            raise self.image_error[1]
        return JPEG + url.encode(), "jpg"


def downloader(root, fakes, **kw):
    return sp.Downloader(root, load_page=fakes.load_page, load_bytes=fakes.load_bytes, load_image=fakes.load_image,
                         robots=kw.pop("robots", AllowAll()), pause=lambda s: None, now=lambda: NOW, **kw)


class ParsingTests(unittest.TestCase):
    def test_slug_address(self):
        self.assertEqual(sp.slug_address(OLD_URL), ("1928 e lehigh ave", "19125"))
        self.assertEqual(sp.slug_address(HOST + "philadelphia-pa/1130-n-front-st-apt-a24-philadelphia-pa-19123-310_paph2/"),
                         ("1130 n front st apt a24", "19123"))
        self.assertIsNone(sp.slug_address(HOST + "malvern-pa/1-a-st-malvern-pa-19355/pid_x/"))

    def test_urls_pid_first_then_newest_and_suffix_tolerant(self):
        by_key, by_core = sp.index_entries([(OLD_URL, "2026-11-01"), (PID_URL, "2026-10-31"), (OTHER_URL, "x")])
        self.assertEqual(sp.urls_for(sale(), by_key, by_core), [PID_URL, OLD_URL])
        self.assertEqual(sp.urls_for(sale(address="1928 E Lehigh St"), by_key, by_core), [PID_URL, OLD_URL])
        self.assertEqual(sp.urls_for(sale(address="1930 E Lehigh Ave"), by_key, by_core), [])

    def test_gallery_in_publisher_order(self):
        urls = sp.gallery(page_data(n=4))
        self.assertEqual([u[-7:] for u in urls], ["x3.webp", "x2.webp", "x1.webp", "x0.webp"])

    def test_not_sold_or_other_property_is_doubtful(self):
        with self.assertRaises(sp.Doubtful):
            sp.sold_listing(page(page_data(status="Active", isSold=False)), PID_URL)
        with self.assertRaises(sp.Doubtful):
            sp.sold_listing(page(page_data()), OLD_URL)


class MatchTests(unittest.TestCase):
    def listing(self, **kw):
        return sp.sold_listing(page(page_data(**kw)), PID_URL)

    def test_consistent_sale_matches(self):
        self.assertIsNone(sp.check_match(sale(), self.listing()))
        self.assertIsNone(sp.check_match(sale(date="2026-11-05", price=241000), self.listing()))

    def test_doubtful_matches_are_refused(self):
        cases = {"days apart": self.listing(soldDate="2026-08-01 00:00:00"),
                 "sold price": self.listing(closePrice=200000),
                 "no sold date": self.listing(soldDate=None),
                 "no sold price": self.listing(closePrice=None),
                 "list date": self.listing(listDate="2024-01-01 00:00:00"),
                 "differs": self.listing(geo={"city": "Philadelphia", "state": "PA", "zipcode": "19125",
                                              "formatAddress": "1930 E Lehigh Ave Philadelphia, PA 19125"})}
        for words, listing in cases.items():
            self.assertIn(words, sp.check_match(sale(), listing))
        bad = self.listing()
        bad["photos"][1] = "https://pi.movoto.com/p/310/PAPH9_0_z.webp"
        self.assertIn("MLS", sp.check_match(sale(), bad))
        self.assertIn("only 2 photos", sp.check_match(sale(), self.listing(n=2)))


class SpreadTests(unittest.TestCase):
    def test_every_band_gets_turns(self):
        sales = [sale(id=f"d{i}", price=p, zip=z) for i, (p, z) in
                 enumerate([(50_000, "19139")] * 5 + [(150_000, "19124")] * 5 + [(900_000, "19103")] * 2)]
        order = sp.spread(sales)
        self.assertEqual(len(order), 12)
        self.assertEqual({sp.band_of(s["price"]) for s in order[:3]}, {"Under $100k", "$100k-200k", "$600k+"})


class DownloadTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())

    def test_downloads_matched_home_and_resumes(self):
        fakes = Fakes({PID_URL: page_data(n=30)})
        dl = downloader(self.root, fakes)
        with self.assertRaises(sp.Stop):
            dl.run([sale()])
        state = json.loads((self.root / "state.json").read_text())
        self.assertEqual(state["homes"]["doc-1"]["status"], "done")
        home = json.loads((self.root / "homes" / "311000100-2026-10-30" / "home.json").read_text())
        self.assertEqual(home["photoCount"], 24)            # PHOTOS_PER_LISTING of a 30-photo gallery
        self.assertEqual((home["galleryCount"], home["soldPrice"], home["listPrice"], home["listDate"]),
                         (30, 240500, 249000, "2026-09-03"))
        first = home["photos"][0]
        self.assertTrue(first["id"].startswith("00-") and first["url"].endswith("x29.webp"))   # sequence order
        self.assertTrue((self.root / "homes" / "311000100-2026-10-30" / first["file"]).exists())
        self.assertFalse((self.root / "homes" / "311000100-2026-10-30" / "partial.json").exists())
        before = len(fakes.requests)
        with self.assertRaises(sp.Stop):
            downloader(self.root, fakes).run([sale()])
        self.assertEqual(len(fakes.requests), before)       # nothing fetched again

    def test_doubtful_match_is_skipped_with_reason(self):
        fakes = Fakes({PID_URL: page_data(closePrice=199000), OLD_URL: urllib.error.HTTPError(OLD_URL, 404, "", {}, None)})
        with self.assertRaises(sp.Stop):
            downloader(self.root, fakes).run([sale()])
        h = json.loads((self.root / "state.json").read_text())["homes"]["doc-1"]
        self.assertEqual(h["status"], "skip")
        self.assertIn("sold price", h["reason"])
        self.assertFalse(any("pi.movoto.com" in u for u in fakes.requests))

    def test_page_refusal_stops_and_cools_down(self):
        fakes = Fakes({PID_URL: Blocked("HTTP 429", 429)})
        with self.assertRaises(sp.Stop) as stop:
            downloader(self.root, fakes).run([sale(), sale(id="doc-2", address="22 Main St", zip="19147")])
        self.assertIn("refused", str(stop.exception))
        self.assertNotIn(OTHER_URL, fakes.requests)           # nothing after the refusal
        state = json.loads((self.root / "state.json").read_text())
        self.assertEqual(state["site"]["movoto"]["coolUntil"][:10], "2026-11-27")
        self.assertNotIn("doc-1", state["homes"])            # left pending, not marked
        before = len(fakes.requests)
        with self.assertRaises(sp.Stop) as again:
            downloader(self.root, fakes).run([sale()])
        self.assertIn("cooling down", str(again.exception))
        self.assertEqual(len(fakes.requests), before)

    def test_photo_refusal_stops(self):
        fakes = Fakes({PID_URL: page_data(n=5)})
        fakes.image_error = ("x2.webp", urllib.error.HTTPError("u", 403, "no", {}, None))
        with self.assertRaises(sp.Stop):
            downloader(self.root, fakes).run([sale()])
        state = json.loads((self.root / "state.json").read_text())
        self.assertTrue(state["site"]["movoto"]["coolUntil"])
        self.assertNotIn("doc-1", state["homes"])

    def test_network_error_leaves_home_partial_and_resume_fetches_only_missing(self):
        fakes = Fakes({PID_URL: page_data(n=5)})
        fakes.image_error = ("x1.webp", urllib.error.URLError("timed out"))
        dl = downloader(self.root, fakes)
        with self.assertRaises(sp.Stop):
            dl.run([sale()])
        self.assertNotIn("doc-1", dl.state["homes"])
        partial = json.loads((self.root / "homes" / "311000100-2026-10-30" / "partial.json").read_text())
        self.assertEqual(len(partial["photos"]), 3)          # x4, x3, x2 came before x1
        fakes.image_error = None
        fakes.requests.clear()
        with self.assertRaises(sp.Stop):
            downloader(self.root, fakes).run([sale()])
        self.assertEqual([u[-7:] for u in fakes.requests if "pi.movoto" in u], ["x1.webp", "x0.webp"])

    def test_robots_disallow_skips(self):
        fakes = Fakes({PID_URL: page_data()})
        with self.assertRaises(sp.Stop):
            downloader(self.root, fakes, robots=AllowAll(deny=("https://www.movoto.com/philadelphia-pa/",))).run([sale()])
        h = json.loads((self.root / "state.json").read_text())["homes"]["doc-1"]
        self.assertIn("robots", h["reason"])

    def test_target_and_size_cap(self):
        fakes = Fakes({PID_URL: page_data()})
        with self.assertRaises(sp.Stop) as stop:
            downloader(self.root, fakes, max_bytes=0).run([sale()])
        self.assertIn("size cap", str(stop.exception))

    def test_dir_inside_repo_refused(self):
        with self.assertRaises(SystemExit):
            sp.main(["--dir", str(Path(sp.__file__).parent / "x"), "--status"])


if __name__ == "__main__":
    unittest.main()
