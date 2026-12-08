"""San Francisco and Alameda County: photo links and remarks from the local readers, the capped photo hold, and the
per-source publish switch (engine/listing_sources/publishing.py). Every fixture here is hand-made."""
import json
import shutil
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path

from engine import listing_analysis as la
from engine import listing_cards as lc
from engine import live_listings as ll
from engine.listing_sources import mlslistings, publishing
from engine.listing_sources.pages import Page
from engine.photo_hold import PhotoHold, Robots
from engine.tests.test_listing_analysis import FakeBackend, good_tags, ok

NOW = datetime(2026, 12, 3, 18, tzinfo=timezone.utc)
JPEG = b"\xff\xd8\xff\xe0" + b"\0" * 200

MD = """<html><head><script type="application/ld&#x2B;json">
{"@context":"https://schema.org","@type":"RealEstateListing","name":"10 Test Way","image":
 ["https://media.example/a/1.jpg","https://media.example/a/2.jpg","http://plain.example/3.jpg","https://media.example/a/1.jpg"]}
</script></head><body>
<!-- llm:section=metadata -->
<pre style="display:none">
---
listing_id: EB9
status: Active
beds: 0
baths_full: 0
sqft_living: 3000
zip: 94121
county: "San Francisco County"
lat: 37.77
lng: -122.50
---
</pre>
<!-- /llm:section -->
<!-- llm:section=remarks -->
<h2 id="remarks">Remarks</h2>
<p>Three flats sold as-is &amp; vacant. Needs TLC.</p>
<!-- /llm:section -->
<!-- llm:section=property-units -->
<h2 id="property-units">Property Units</h2>
<table><thead><tr><th># Buildings</th><th># Total Units</th></tr></thead><tbody><tr><td>1</td><td>3</td></tr></tbody></table>
<h3 id="unit-details">Unit Details</h3>
<table>
<thead><tr><th>Unit #</th><th>Sq Ft</th><th>Beds</th><th>Baths</th><th>Rent</th></tr></thead>
<tbody>
<tr><td>1</td><td>–</td><td>2</td><td>1/0</td><td>–</td></tr>
<tr><td>2</td><td>–</td><td>3</td><td>1/0</td><td>$3,000</td></tr>
<tr><td>3</td><td>–</td><td>1</td><td>1/0</td><td>–</td></tr>
</tbody></table>
<!-- /llm:section -->
</body></html>"""


class ReaderTests(unittest.TestCase):
    def test_markdown_view_gives_photo_links_remarks_and_unit_beds(self):
        got = mlslistings.detail(Page(MD), "https://www.mlslistings.com/property/eb9/10-test-way-san-francisco-ca-94121/9")
        self.assertEqual(got["photos"], ["https://media.example/a/1.jpg", "https://media.example/a/2.jpg"])
        self.assertEqual(got["description"], "Three flats sold as-is & vacant. Needs TLC.")
        self.assertEqual(got["beds"], 6)                      # 2 + 3 + 1 over the unit table; the summary says 0
        self.assertNotIn("baths", got)                        # "0" full baths is not a fact
        self.assertEqual((got["lat"], got["lon"]), (37.77, -122.5))
        # a unit with no bedroom figure: no total rather than a wrong one
        self.assertIsNone(mlslistings.unit_beds(MD.replace("<td>3</td><td>1/0</td><td>$3,000</td>",
                                                           "<td>–</td><td>1/0</td><td>$3,000</td>")))


class StrictRobots:
    """A robots reader for the hold: answers per host from `files` (text, or an HTTP status for an error)."""

    def __init__(self, files):
        self.files, self.asked = files, []

    def __call__(self, url):
        self.asked.append(url)
        answer = self.files[url.split("/")[2]]
        if isinstance(answer, int):
            raise urllib.error.HTTPError(url, answer, "nope", {}, None)
        return answer


class Clock:
    def __init__(self):
        self.t, self.calls = 1000.0, []

    def sleep(self, s):
        self.t += s

    def now(self):
        return self.t


def items(host, listings=6, photos=12):
    return [{"url": f"https://site.example/{n}", "date": f"2026-12-{9 - n:02d}", "source": "Vanguard Properties",
             "photoUrls": [f"https://{host}/{n}/{i}.jpg" for i in range(photos)]} for n in range(listings)]


class CappedHoldTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.hold = PhotoHold(Path(self.tmp, "hold"))

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def fetch(self, its, files, loader, clock=None, now=NOW, **kw):
        clock = clock or Clock()
        reader = StrictRobots(files)
        report = self.hold.fetch("alameda", its, loader=loader, robots=Robots(reader, strict=True), now=now,
                                 log=lambda *_: None, strict_robots=True, sleep=clock.sleep, clock=clock.now, **kw)
        return report, reader

    def test_no_robots_file_means_no_rules_and_is_read_at_the_slow_pace(self):
        # the owner's rule of 2026-12-03, as for every other place: 404 or 410 on robots.txt = no rules
        clock, times = Clock(), []

        def loader(url):
            times.append(clock.t)
            return JPEG, "jpg"
        for status in (404, 410):
            shutil.rmtree(self.hold.root, ignore_errors=True)
            times.clear()
            report, reader = self.fetch(items("img.example", 2, 3), {"img.example": status}, loader, clock=clock,
                                        host_gap=8.0, host_jitter=4.0)
            self.assertEqual((report["photos"], report["hostRequests"]), (6, {"img.example": 6}))
            self.assertEqual((report["robotsRefused"], len(reader.asked)), ([], 1))   # asked once a run
            self.assertTrue(all(b - a >= 8.0 for a, b in zip(times, times[1:])))
            hosts = json.loads((self.hold.root / "hosts.json").read_text())
            self.assertNotIn("robotsUnreadableUntil", hosts["img.example"])

    def test_a_robots_file_that_is_refused_or_not_a_text_file_keeps_the_host_unread_for_a_week(self):
        def loader(url):
            raise AssertionError("photo requested from a host whose robots.txt was refused")
        bot_check = "<!DOCTYPE html><html><head><title>Just a moment...</title></head><body>captcha</body></html>"
        for answer in (400, 401, 403, 429, 500, 503, bot_check):
            shutil.rmtree(self.hold.root, ignore_errors=True)
            report, reader = self.fetch(items("img.example", 2, 3), {"img.example": answer}, loader)
            self.assertEqual((report["photos"], report["hostRequests"]), (0, {}), answer)
            self.assertEqual(report["robotsRefused"], ["img.example"])
            self.assertEqual(len(reader.asked), 1)
            # within ROBOTS_RECHECK_DAYS the verdict is remembered: robots.txt is not even asked again
            report, reader = self.fetch(items("img.example", 2, 3), {"img.example": answer}, loader,
                                        now=NOW + timedelta(days=6))
            self.assertEqual((reader.asked, report["photos"]), ([], 0))
            report, reader = self.fetch(items("img.example", 2, 3), {"img.example": answer}, loader,
                                        now=NOW + timedelta(days=8))
            self.assertEqual(len(reader.asked), 1)
        # a readable file is obeyed: disallowed paths are not read
        shutil.rmtree(self.hold.root, ignore_errors=True)
        report, _ = self.fetch(items("img.example", 1, 3), {"img.example": "User-agent: *\nDisallow: /0/\n"}, loader)
        self.assertEqual((report["photos"], report["hostRequests"]), (0, {}))

    def test_any_failure_on_a_photo_but_gone_stops_the_host_for_the_cool_down(self):
        ok_file = {"img.example": "User-agent: *\nAllow: /\n"}
        for failure in (403, 429, 401, 500, ValueError("not an image: text/html"), OSError("timed out")):
            shutil.rmtree(self.hold.root, ignore_errors=True)
            asked = []

            def loader(url):
                asked.append(url)
                if isinstance(failure, int):
                    raise urllib.error.HTTPError(url, failure, "no", {}, None)
                raise failure
            report, _ = self.fetch(items("img.example", 2, 3), ok_file, loader)
            self.assertEqual((len(asked), report["stoppedHosts"]), (1, ["img.example"]), failure)
            hosts = json.loads((self.hold.root / "hosts.json").read_text())
            self.assertEqual(hosts["img.example"]["coolUntil"][:10], "2026-12-04")
            asked.clear()
            self.fetch(items("img.example", 2, 3), ok_file, loader, now=NOW + timedelta(hours=12))
            self.assertEqual(asked, [])                                          # still cooling: not asked again
        # a photo that is gone (404) is skipped; the host is still read
        shutil.rmtree(self.hold.root, ignore_errors=True)

        def gone_first(url):
            if url.endswith("/0/0.jpg"):
                raise urllib.error.HTTPError(url, 404, "gone", {}, None)
            return JPEG, "jpg"
        report, _ = self.fetch(items("img.example", 1, 3), ok_file, gone_first)
        self.assertEqual((report["photos"], report["stoppedHosts"]), (2, []))
        report, _ = self.fetch(items("img.example", 1, 3), ok_file, gone_first)      # the gone photo: never asked again
        self.assertEqual(report["hostRequests"], {})

    def test_listings_on_a_host_left_alone_do_not_take_the_run_s_places(self):
        def loader(url):
            if "/b." in url:
                raise AssertionError("asked a host that refused robots.txt")
            return JPEG, "jpg"
        refused = [{**it, "url": it["url"] + "b", "photoUrls": [u.replace("img.example", "b.example").replace(".jpg", "/b.jpg")
                                                                for u in it["photoUrls"]]} for it in items("b.example", 3, 2)]
        files = {"img.example": "", "b.example": 400}
        self.fetch(refused[:1], files, loader)                     # b.example refuses robots.txt: remembered a week
        report, _ = self.fetch(refused + items("img.example", 2, 2), files, loader, listing_limit=2)
        self.assertEqual((report["photos"], report["unreachable"]), (4, 3))

    def test_gap_jitter_per_host_cap_and_crawl_delay(self):
        clock, times = Clock(), []

        def loader(url):
            times.append(clock.t)
            return JPEG, "jpg"
        report, _ = self.fetch(items("img.example", 6, 12), {"img.example": "User-agent: *\nAllow: /\n"}, loader,
                               clock=clock, host_gap=8.0, host_jitter=4.0, host_cap=48)
        self.assertEqual((report["photos"], report["hostRequests"]), (48, {"img.example": 48}))
        self.assertEqual(report["capReached"], ["img.example"])
        gaps = [b - a for a, b in zip(times, times[1:])]
        self.assertTrue(all(8.0 <= g <= 12.0 for g in gaps), gaps)
        self.assertGreater(len({round(g, 3) for g in gaps}), 1)              # jitter, not a fixed beat
        # newest listings first: the four filled are the four newest
        ready = [it["url"] for it in items("img.example", 6, 12)
                 if self.hold.ready("alameda", it["url"], it["photoUrls"])]
        self.assertEqual(ready, [f"https://site.example/{n}" for n in range(4)])
        # a run later: nothing already held is asked again
        times.clear()
        report, _ = self.fetch(items("img.example", 6, 12), {"img.example": "User-agent: *\nAllow: /\n"}, loader,
                               clock=clock, host_gap=8.0, host_jitter=4.0, host_cap=48)
        self.assertEqual(report["photos"], 24)
        # Crawl-delay longer than the gap wins; one over the maximum means the host is not read
        shutil.rmtree(self.hold.root)
        times.clear()
        self.fetch(items("img.example", 1, 4), {"img.example": "User-agent: *\nCrawl-delay: 20\n"}, loader,
                   clock=clock, host_gap=8.0, host_jitter=4.0, host_cap=48)
        self.assertTrue(all(b - a >= 20 for a, b in zip(times, times[1:])))
        shutil.rmtree(self.hold.root)
        times.clear()
        report, _ = self.fetch(items("img.example", 1, 4), {"img.example": "User-agent: *\nCrawl-delay: 600\n"},
                               loader, clock=clock, host_gap=8.0, host_cap=48)
        self.assertEqual((times, report["stoppedHosts"]), ([], ["img.example"]))


    def test_a_longer_wanted_list_keeps_held_photos_and_never_overwrites_them(self):
        """Six photos held from a listing, then the same listing wanted at 24: the six are not asked again, and no
        new photo is written over a file one of them still uses."""
        gallery = [f"https://img.example/0/{i}.jpg" for i in range(40)]
        six = [gallery[i] for i in la.choose_photos(gallery, 6)]
        full = [gallery[i] for i in la.choose_photos(gallery, 24)]
        asked = []

        def loader(url):
            asked.append(url)
            return JPEG + url.encode(), "jpg"
        robots = {"img.example": "User-agent: *\nAllow: /\n"}
        self.fetch([{"url": "https://site.example/0", "date": "2026-12-03", "photoUrls": six}], robots, loader)
        asked.clear()
        report, _ = self.fetch([{"url": "https://site.example/0", "date": "2026-12-03", "photoUrls": full}], robots, loader)
        self.assertEqual(sorted(asked), sorted(u for u in full if u not in six))
        self.assertTrue(self.hold.ready("alameda", "https://site.example/0", full + six))
        for u in full + six:   # every held file still holds its own photo
            self.assertEqual(self.hold.held("alameda", "https://site.example/0", u).read_bytes(), JPEG + u.encode())

def bay_rows():
    return [{"url": f"https://vanguardproperties.com/home-search/listings/8540{n}-{n}-Oak-Street",
             "address": f"{n} Oak Street, San Francisco, CA 94117", "zip": "94117", "date": f"2026-12-0{n}",
             "price": 1_000_000 + n, "source": "Vanguard Properties", "description": "Sold as-is.",
             "photos": [f"https://media.example/{n}/{i}.jpg" for i in range(20)]} for n in (1, 2)]


class CappedTaggingTests(unittest.TestCase):
    def test_tags_only_from_held_photos_as_many_as_philadelphia_once_newest_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "san-francisco").mkdir()
            (root / "san-francisco" / "new-listings.json").write_text(json.dumps({"status": "ready", "rows": bay_rows()}))
            hold = PhotoHold(root / "hold")
            _, plan = la.analyse_city(root, "san-francisco", dry_run=True, now=NOW, log=lambda *_: None)
            self.assertEqual([p["url"][-14:] for p in plan["planned"]], ["85402-2-Oak-Street"[-14:], "85401-1-Oak-Street"[-14:]])
            # the same photos per listing as Philadelphia: all 20 of a 20-photo gallery (up to 24), in calls of 12
            self.assertTrue(all(len(p["photoUrls"]) == 20 and p["calls"] == 2 for p in plan["planned"]))
            # only the newest listing's photos are held
            hold.fetch("san-francisco", plan["planned"][:1], loader=lambda u: (JPEG, "jpg"),
                       robots=type("A", (), {"allowed": lambda s, u: True, "crawl_delay": lambda s, u: None})(),
                       now=NOW, log=lambda *_: None)

            def publisher(url):
                raise AssertionError("a capped place read a photo from the publisher")
            backend = FakeBackend([ok(good_tags(12)), ok(good_tags(8))])
            doc, report = la.analyse_city(root, "san-francisco", backend=backend, loader=publisher, cropper=None,
                                          hold=hold, now=NOW, log=lambda *_: None)
            self.assertEqual(report["tagged"], 1)
            self.assertEqual(len(backend.prompts), 2)                 # 20 photos: two calls of up to 12
            store = json.loads((root / "analysis" / "san-francisco.json").read_text())["results"]
            self.assertEqual([(len(r["positions"]), r["photosPerListing"]) for r in store.values()], [(20, 24)])
            self.assertTrue(doc["photoTagging"])
            # the gallery changes: a capped place never re-tags (so never re-reads) a tagged listing
            rows = bay_rows()
            rows[1]["photos"] = rows[1]["photos"][::-1]
            (root / "san-francisco" / "new-listings.json").write_text(json.dumps({"status": "ready", "rows": rows}))
            _, plan = la.analyse_city(root, "san-francisco", dry_run=True, now=NOW, log=lambda *_: None)
            self.assertEqual([p["url"] for p in plan["planned"]], [rows[0]["url"]])
            backend = FakeBackend([])
            _, report = la.analyse_city(root, "san-francisco", backend=backend, loader=publisher, cropper=None,
                                        hold=hold, now=NOW, log=lambda *_: None)
            self.assertEqual((report["tagged"], backend.prompts), (0, []))   # the other listing's photos are not held

    def test_a_listing_whose_photo_host_serves_no_usable_robots_file_says_so(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "san-francisco").mkdir()
            rows = bay_rows()
            rows[1]["photos"] = [f"https://closed.example/2/{i}.jpg" for i in range(20)]
            rows.append({**rows[0], "url": "https://vanguardproperties.com/x/3", "address": "3 Oak Street, San Francisco, CA 94117",
                         "photos": rows[0]["photos"][:2]})
            rows.append({**rows[0], "url": "https://vanguardproperties.com/x/4", "address": "4 Oak Street, San Francisco, CA 94117",
                         "date": "2026-10-01"})
            (root / "san-francisco" / "new-listings.json").write_text(json.dumps({"status": "ready", "rows": rows}))
            hold = PhotoHold(root / "hold")
            later = (NOW + timedelta(days=7)).isoformat()
            (root / "hold").mkdir()
            (root / "hold" / "hosts.json").write_text(json.dumps({"closed.example": {"robotsUnreadableUntil": later},
                                                                 "media.example": {}}))
            self.assertEqual(hold.closed("san-francisco", rows[1]["url"], rows[1]["photos"], NOW), "robots")
            self.assertIsNone(hold.closed("san-francisco", rows[0]["url"], rows[0]["photos"], NOW))
            self.assertEqual(list(hold.closed_hosts(NOW)), ["closed.example"])
            doc, _ = la.analyse_city(root, "san-francisco", backend=FakeBackend([]), loader=lambda u: 1 / 0, cropper=None,
                                     hold=hold, now=NOW, log=lambda *_: None)
            why = {r["address"][0]: r.get("photoNone") for r in doc["listings"]}
            self.assertEqual(why, {"1": "pending", "2": "robots", "3": "few", "4": "old"})
            self.assertEqual(doc["summary"]["photoNone"], {"few": 1, "old": 1, "pending": 1, "robots": 1})
            store = json.loads((root / "analysis" / "san-francisco.json").read_text())
            self.assertEqual(store["notRead"], {rows[1]["url"]: "robots"})
            # a build without the hold (the site's own, --no-photos) reads the verdict from the store and keeps it
            doc, _ = la.analyse_city(root, "san-francisco", now=NOW, log=lambda *_: None)
            self.assertEqual({r["url"]: r.get("photoNone") for r in doc["listings"]}[rows[1]["url"]], "robots")
            la.write_store(root / "analysis" / "san-francisco.json", store["results"])
            self.assertEqual(json.loads((root / "analysis" / "san-francisco.json").read_text())["notRead"], store["notRead"])
            # the verdict expires: the listing is waiting again
            doc, _ = la.analyse_city(root, "san-francisco", backend=FakeBackend([]), loader=lambda u: 1 / 0, cropper=None,
                                     hold=hold, now=NOW + timedelta(days=8), log=lambda *_: None)
            self.assertNotIn("notRead", json.loads((root / "analysis" / "san-francisco.json").read_text()))

    def test_a_record_made_under_the_six_photo_cap_is_re_tagged_once_at_the_full_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "san-francisco").mkdir()
            rows = bay_rows()
            rows[1]["photos"] = rows[1]["photos"][:5]          # a five-photo gallery: six photos already saw it all
            (root / "san-francisco" / "new-listings.json").write_text(json.dumps({"status": "ready", "rows": rows}))
            subjects = {r["url"]: la.photo_subject(r) for r in rows}
            old = {r["url"]: {"key": la.cache_key(subjects[r["url"]], la.DEFAULT_MODEL), "model": la.DEFAULT_MODEL,
                              "promptVersion": la.PROMPT_VERSION, "positions": la.choose_photos(r["photos"], 6),
                              "url": r["url"], "address": r["address"], "date": r["date"],
                              "tags": la.validate_tags(good_tags(2), 2)} for r in rows}
            (root / "analysis").mkdir()
            (root / "analysis" / "san-francisco.json").write_text(json.dumps({"results": old}))
            self.assertEqual(la.needs_full_retag(old[rows[0]["url"]], subjects[rows[0]["url"]], 24),
                             "re-tag: looked at 6 photos, now 20")
            self.assertIsNone(la.needs_full_retag(old[rows[1]["url"]], subjects[rows[1]["url"]], 24))
            self.assertIsNone(la.needs_full_retag(dict(old[rows[0]["url"]], photosPerListing=24),
                                                  subjects[rows[0]["url"]], 24))
            _, plan = la.analyse_city(root, "san-francisco", dry_run=True, now=NOW, log=lambda *_: None)
            self.assertEqual([(p["url"], len(p["photoUrls"])) for p in plan["planned"]], [(rows[0]["url"], 20)])
            hold = PhotoHold(root / "hold")
            hold.fetch("san-francisco", plan["planned"], loader=lambda u: (JPEG, "jpg"),
                       robots=type("A", (), {"allowed": lambda s, u: True, "crawl_delay": lambda s, u: None})(),
                       now=NOW, log=lambda *_: None)

            def publisher(url):
                raise AssertionError("a capped place read a photo from the publisher")
            backend = FakeBackend([ok(good_tags(12)), ok(good_tags(8))])
            _, report = la.analyse_city(root, "san-francisco", backend=backend, loader=publisher, cropper=None,
                                        hold=hold, now=NOW, log=lambda *_: None)
            self.assertEqual((report["tagged"], len(backend.prompts)), (1, 2))
            store = json.loads((root / "analysis" / "san-francisco.json").read_text())["results"]
            self.assertEqual((len(store[rows[0]["url"]]["positions"]), store[rows[0]["url"]]["photosPerListing"]), (20, 24))
            # once is all: a run later plans nothing, even if a photo had been missing
            _, plan = la.analyse_city(root, "san-francisco", dry_run=True, now=NOW, log=lambda *_: None)
            self.assertEqual(plan["planned"], [])

    def test_a_new_listing_comes_before_a_one_time_re_tag(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "san-francisco").mkdir()
            rows = bay_rows()            # row 2 is newer, row 1 is the old 6-photo record
            (root / "san-francisco" / "new-listings.json").write_text(json.dumps({"status": "ready", "rows": rows[::-1]}))
            r = rows[1]
            (root / "analysis").mkdir()
            (root / "analysis" / "san-francisco.json").write_text(json.dumps({"results": {r["url"]: {
                "key": la.cache_key(la.photo_subject(r), la.DEFAULT_MODEL), "model": la.DEFAULT_MODEL,
                "promptVersion": la.PROMPT_VERSION, "positions": la.choose_photos(r["photos"], 6), "url": r["url"],
                "tags": la.validate_tags(good_tags(2), 2)}}}))
            rows[0]["date"] = "2026-11-20"   # the untagged listing is older, and still goes first
            (root / "san-francisco" / "new-listings.json").write_text(json.dumps({"status": "ready", "rows": rows}))
            _, plan = la.analyse_city(root, "san-francisco", dry_run=True, now=NOW, log=lambda *_: None)
            self.assertEqual([p["url"] for p in plan["planned"]], [rows[0]["url"], rows[1]["url"]])

    def test_photos_gone_at_the_host_do_not_hold_a_listing_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "san-francisco").mkdir()
            rows = bay_rows()[:1]
            (root / "san-francisco" / "new-listings.json").write_text(json.dumps({"status": "ready", "rows": rows}))
            _, plan = la.analyse_city(root, "san-francisco", dry_run=True, now=NOW, log=lambda *_: None)
            gone = set(plan["planned"][0]["photoUrls"][-2:])

            def loader(url):
                if url in gone:
                    raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
                return JPEG, "jpg"
            hold = PhotoHold(root / "hold")
            hold.fetch("san-francisco", plan["planned"], loader=loader, strict_robots=True,
                       robots=type("A", (), {"allowed": lambda s, u: True, "crawl_delay": lambda s, u: None,
                                             "unreadable": set()})(), now=NOW, log=lambda *_: None)
            self.assertEqual(hold.settled("san-francisco", rows[0]["url"], plan["planned"][0]["photoUrls"]), (18, True))
            subject = la.photo_subject(rows[0])
            self.assertTrue(la.capped_ready(hold, "san-francisco", rows[0]["url"], subject, 24))
            # a one-time re-tag only replaces a record that looked at fewer photos than are held now
            self.assertTrue(la.capped_ready(hold, "san-francisco", rows[0]["url"], subject, 24, {"positions": list(range(6))}))
            self.assertFalse(la.capped_ready(hold, "san-francisco", rows[0]["url"], subject, 24, {"positions": list(range(18))}))

            def publisher(url):
                raise AssertionError("a capped place read a photo from the publisher")
            backend = FakeBackend([ok(good_tags(12)), ok(good_tags(6))])
            _, report = la.analyse_city(root, "san-francisco", backend=backend, loader=publisher, cropper=None,
                                        hold=hold, now=NOW, log=lambda *_: None)
            self.assertEqual(report["tagged"], 1)

    def test_a_place_with_nothing_analysed_does_not_claim_photo_analysis(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "alameda").mkdir()
            (root / "alameda" / "new-listings.json").write_text(json.dumps({"status": "ready", "rows": bay_rows()}))
            doc, _ = la.analyse_city(root, "alameda", now=NOW, log=lambda *_: None)
            self.assertFalse(doc["photoTagging"])
            self.assertEqual(sum(1 for r in doc["listings"] if "as_is" in r["signals"]), 2)   # description tags still


# ---------------------------------------------------------------------------- the publish switch

MLS = "https://www.mlslistings.com/property/{}/x/1"
VAN = "https://vanguardproperties.com/home-search/listings/8540{}-x"


def snapshot(provider, name, rows):
    return {"status": "ready", "source": name, "provider": provider, "asOf": "2026-12-03T12:00:00+00:00",
            "pages": 3, "partial": True, "rows": rows}


def harvest(root, with_mls):
    """Three homes: A only on MLSListings, B on both, C only on Vanguard."""
    city = "san-francisco"
    rows_mls = [
        {"url": MLS.format("sfa"), "address": "1 Ash St, San Francisco, CA 94110", "zip": "94110", "date": "2026-12-01",
         "price": 900000, "source": "MLSListings", "beds": 2, "lat": 37.75, "lon": -122.42,
         "description": "Sold as-is, cash only.", "photos": ["https://media.example/a/1.jpg"] * 1},
        {"url": MLS.format("sfb"), "address": "2 Birch St, San Francisco, CA 94110", "zip": "94110", "date": "2026-11-28",
         "price": 1200000, "source": "MLSListings", "beds": 4, "sqft": 2100, "lat": 37.751, "lon": -122.421,
         "description": "Estate sale. Needs TLC throughout.", "photos": [f"https://media.example/b/{i}.jpg" for i in range(9)]}]
    rows_van = [
        {"url": VAN.format(2), "address": "2 Birch St, San Francisco, CA 94110", "zip": "94110", "date": "2026-11-30",
         "price": 1200000, "source": "Vanguard Properties", "beds": 3, "description": "Charming home.",
         "photos": ["https://media.example/v2/1.jpg"]},
        {"url": VAN.format(3), "address": "3 Cedar St, San Francisco, CA 94110", "zip": "94110", "date": "2026-12-02",
         "price": 1500000, "source": "Vanguard Properties", "beds": 3, "lat": 37.752, "lon": -122.43,
         "description": "New roof 2024.", "photos": []}]
    for provider, name, rows in (("mlslistings", "MLSListings", rows_mls), ("vanguard", "Vanguard Properties", rows_van)):
        if provider == "mlslistings" and not with_mls:
            continue
        path = root / "sources" / provider / city / "new-listings.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(snapshot(provider, name, rows)))
    (root / city).mkdir(parents=True, exist_ok=True)
    state = {"publishers": {"vanguard": {"lastSuccessAt": "2026-12-03T12:00:00+00:00", "lastRows": 2}}}
    if with_mls:
        state["publishers"]["mlslistings"] = {"lastSuccessAt": "2026-12-03T12:00:00+00:00", "lastRows": 2}
    (root / city / "harvest-state.json").write_text(json.dumps(state))


def analysis_store(store, with_mls):
    """Stored photo tags: one from MLSListings' gallery (home A), one from Vanguard's (home C), each with a crop."""
    city = "san-francisco"
    def record(url, source, crop):
        tags = good_tags(2)
        tags["defects"] = [{"type": "water_stain_ceiling", "photo_index": 1, "gallery_position": 1, "confidence": 0.9,
                            "evidence": "stain", "room": "kitchen", "room_id": "kitchen-1", "crop": crop,
                            "cropChecked": True, "shown": True, "photoCheck": "ok", "pointVersion": 1, "point": None}]
        return {"url": url, "address": "x", "date": "2026-12-01", "price": 1, "source": source, "tags": tags,
                "positions": [0, 1], "photoListingUrl": url, "promptVersion": la.PROMPT_VERSION, "model": "haiku",
                "analysedAt": NOW.isoformat(), "galleryCount": 2, "facts": {}}
    results = {VAN.format(3): record(VAN.format(3), "Vanguard Properties", "c" * 20 + ".jpg")}
    crops = store / "crops" / city
    crops.mkdir(parents=True, exist_ok=True)
    (crops / ("c" * 20 + ".jpg")).write_bytes(JPEG + b"C")
    if with_mls:
        results[MLS.format("sfa")] = record(MLS.format("sfa"), "MLSListings", "a" * 20 + ".jpg")
        (crops / ("a" * 20 + ".jpg")).write_bytes(JPEG + b"A")
    (store / f"{city}.json").write_text(json.dumps({"version": 1, "results": results}))


def public_outputs(base, with_mls):
    """Run the public part of the pipeline (merge, tags, cards, intake, seed) on a hand-made harvest; return every
    public file (site folder and data-branch folders) by relative path, timestamps removed."""
    city = "san-francisco"
    harvested, site, store = base / "harvested", base / "site", base / "store" / "listing-analysis"
    harvest(harvested, with_mls)
    store.mkdir(parents=True)
    analysis_store(store, with_mls)
    merged = ll.merge_city(harvested, city, NOW)
    ll.write_snapshot(harvested / city / "listings.json", merged)
    (site / city).mkdir(parents=True)
    la.analyse_city(site, city, listings_root=harvested, cache_dir=store, now=NOW, log=lambda *_: None)
    lc.publish(site, city, now=NOW, listings_root=harvested, log=lambda *_: None)
    (site / city / "listing-tags.json").unlink()    # the pipeline does not publish it (an input to the cards)
    ll.export_seed(harvested, base / "store" / "listing-seed", now=NOW, cities=[city])
    out = {}
    for folder in (site, base / "store"):
        for f in sorted(p for p in folder.rglob("*") if p.is_file()):
            rel = f"{folder.name}/{f.relative_to(folder).as_posix()}"
            data = f.read_bytes()
            if f.suffix == ".json":
                doc = json.loads(data)
                strip = lambda d: ({k: strip(v) for k, v in d.items() if k not in ("generatedAt", "exportedAt")}
                                   if isinstance(d, dict) else [strip(x) for x in d] if isinstance(d, list) else d)
                data = json.dumps(strip(doc), sort_keys=True)
            out[rel] = data
    return out


class PublishSwitchTests(unittest.TestCase):
    """The owner publishes MLSListings in both places since 2026-12-03; these tests switch it off for San Francisco
    to show that a source can still be withdrawn and then leaves no trace."""

    def setUp(self):
        self.saved = {k: dict(v) for k, v in publishing.SWITCH.items()}
        publishing.SWITCH["mlslistings"]["san-francisco"] = publishing.LOCAL
        publishing.SWITCH["mlslistings"]["alameda"] = publishing.LOCAL

    def tearDown(self):
        publishing.OVERRIDE = False
        publishing.SWITCH.clear()
        publishing.SWITCH.update(self.saved)

    def test_the_switch_as_the_owner_set_it(self):
        publishing.SWITCH.clear()
        publishing.SWITCH.update(self.saved)
        for place in ("san-francisco", "alameda"):
            self.assertEqual(publishing.setting("mlslistings", place), publishing.PUBLISH)
            self.assertFalse(publishing.withheld("mlslistings", place, public=True))
            self.assertEqual(publishing.withheld_sources(place, public=True), set())

    def test_the_switch_when_a_source_is_withdrawn(self):
        self.assertEqual(publishing.setting("mlslistings", "san-francisco"), publishing.LOCAL)
        self.assertEqual(publishing.setting("MLSListings", "alameda"), publishing.LOCAL)
        self.assertEqual(publishing.setting(MLS.format("x"), "alameda"), publishing.LOCAL)
        self.assertEqual(publishing.setting("vanguard", "san-francisco"), publishing.PUBLISH)
        self.assertEqual(publishing.setting("mlslistings", "philadelphia"), publishing.PUBLISH)
        self.assertFalse(publishing.withheld("mlslistings", "alameda", public=False))   # built locally
        self.assertTrue(publishing.withheld("mlslistings", "alameda", public=True))

    def test_a_public_build_never_reads_a_withheld_source(self):
        publishing.OVERRIDE = True
        self.assertNotIn("mlslistings", ll.eligible("san-francisco"))
        self.assertNotIn("mlslistings", ll.eligible("alameda"))
        self.assertEqual(ll.eligible("san-francisco"), ["vanguard", "corcoran_icon"])
        self.assertIn("movoto", ll.eligible("philadelphia"))                     # other places untouched
        publishing.OVERRIDE = False
        self.assertIn("mlslistings", ll.eligible("san-francisco"))

    def test_a_withheld_source_leaves_no_trace_in_public_outputs(self):
        publishing.OVERRIDE = True
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            with_mls = public_outputs(Path(a), True)
            never = public_outputs(Path(b), False)
            # byte for byte what a harvest that never read the source would publish: cards, detail files, intake,
            # tags, crops, the analysis store and the listing seed (counts and source lists included)
            self.assertEqual(sorted(with_mls), sorted(never))
            for rel in with_mls:
                self.assertEqual(with_mls[rel], never[rel], rel)
            self.assertEqual(publishing.check_public([Path(a, "site"), Path(a, "store")], ["san-francisco"], True), [])
            cards = json.loads(Path(a, "site", "san-francisco", "listing-cards.json").read_text())
            self.assertEqual(sorted(c["address"][:9] for c in cards["cards"]), ["2 Birch S", "3 Cedar S"])
            birch = next(c for c in cards["cards"] if c["address"].startswith("2 Birch"))
            self.assertEqual(birch["facts"]["beds"], 3)                         # Vanguard's, not MLSListings' 4
            self.assertNotIn("estate_sale", birch.get("signals", []))           # MLSListings' remarks are not read
            self.assertNotIn("aaaaaaaa", json.dumps(sorted(with_mls)))         # its crop is gone from site and store

    def test_built_locally_the_source_is_there_and_the_guard_sees_it(self):
        publishing.OVERRIDE = False
        with tempfile.TemporaryDirectory() as a:
            out = public_outputs(Path(a), True)
            cards = json.loads(out["site/san-francisco/listing-cards.json"])
            self.assertEqual(len(cards["cards"]), 3)
            problems = publishing.check_public([Path(a, "site"), Path(a, "store")], ["san-francisco"])
            self.assertTrue(any("listing-cards.json" in p for p in problems))
            # the listing seed goes to the public branch, so it is built without the source even locally
            self.assertFalse(any("listing-seed" in p for p in problems))


class SeedTests(unittest.TestCase):
    def test_the_seed_carries_description_tags_but_never_the_description_or_photo_links(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            harvest(base / "harvested", True)
            merged = ll.merge_city(base / "harvested", "san-francisco", NOW)
            ll.write_snapshot(base / "harvested" / "san-francisco" / "listings.json", merged)
            ll.export_seed(base / "harvested", base / "seed", now=NOW, cities=["san-francisco"])
            text = (base / "seed" / "san-francisco.json").read_text()
            for absent in ('"description"', '"photos"', "media.example", "Needs TLC throughout"):
                self.assertNotIn(absent, text)
            rows = {r["address"][:6]: r for r in json.loads(text)["rows"]}
            self.assertEqual(sorted(rows["1 Ash "]["signals"]), ["as_is", "cash_only"])
            # a hosted build that knows the homes only from the seed still shows their description tags
            ll.import_seed(base / "seed", base / "hosted", now=NOW, cities=["san-francisco"])
            doc, _ = la.analyse_city(base / "hosted", "san-francisco", now=NOW, log=lambda *_: None)
            ash = next(r for r in doc["listings"] if r["address"].startswith("1 Ash"))
            self.assertEqual(sorted(ash["signals"]), ["as_is", "cash_only"])
            self.assertFalse(ash["hasDescription"])


if __name__ == "__main__":
    unittest.main()
