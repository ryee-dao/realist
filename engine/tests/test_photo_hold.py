import json
import os
import shutil
import subprocess
import tempfile
import unittest
import unittest.mock
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path

from engine import listing_analysis as la
from engine import runlog
from engine.photo_hold import MANIFEST, PhotoHold, Robots, check_published, log_report
from engine.tests.test_listing_analysis import FakeBackend, good_tags, ok, png, write_city

NOW = datetime(2026, 11, 24, 12, tzinfo=timezone.utc)
JPEG = b"\xff\xd8\xff\xe0" + b"\0" * 200


class AllowAll:
    def allowed(self, url):
        return True


def item(url="https://a.test/1", n=4, host="img.test", source="Movoto", date="2026-11-23"):
    return {"url": url, "photoUrls": [f"https://{host}/{url[-1]}-{i}.jpg" for i in range(n)], "source": source,
            "date": date, "address": "1 Main St"}


def report_text(city, rep, closed=None):
    """The run-log lines log_report prints for a fetch report (a fresh run log, so nothing else is in it)."""
    out = []
    log = runlog.RunLog(out=type("Out", (), {"write": lambda self, t: out.append(t), "flush": lambda self: None})(),
                        env={})
    with unittest.mock.patch.object(runlog, "LOG", log):
        log_report(city, rep, closed)
    return "".join(out)


def http_error(code):
    return urllib.error.HTTPError("https://img.test/x", code, "refused", {}, None)


class FetchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.hold = PhotoHold(Path(self.tmp, "hold"))
        self.logs = []

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def fetch(self, items, loader, **kw):
        kw.setdefault("now", NOW)
        return self.hold.fetch("philadelphia", items, loader=loader, robots=kw.pop("robots", AllowAll()),
                               log=self.logs.append, **kw)

    def test_resume_after_partial_download(self):
        calls, failed = [], []

        def flaky(url):
            calls.append(url)
            if url.endswith("-2.jpg") and not failed:
                failed.append(url)
                raise OSError("connection reset")
            return JPEG, "jpg"
        it = item()
        first = self.fetch([it], flaky)
        self.assertEqual((first["photos"], first["ready"], first["failures"]), (3, 0, 1))
        self.assertFalse(self.hold.ready("philadelphia", it["url"], it["photoUrls"]))
        m = self.hold.manifest("philadelphia", it["url"])
        self.assertEqual(m["photos"][it["photoUrls"][2]]["failures"], 1)
        calls.clear()
        second = self.fetch([it], flaky)
        self.assertEqual(calls, [it["photoUrls"][2]])            # only the missing photo
        self.assertEqual((second["photos"], second["ready"]), (1, 1))
        self.assertTrue(self.hold.ready("philadelphia", it["url"], it["photoUrls"]))

    def test_refusal_stops_the_host_and_cools_down(self):
        calls = []

        def refuse(url):
            calls.append(url)
            if "img.test" in url:
                raise http_error(403)
            return JPEG, "jpg"
        a, b = item("https://a.test/1"), item("https://a.test/2", host="other.test")
        rep = self.fetch([a, b], refuse)
        self.assertEqual(rep["stoppedHosts"], ["img.test"])
        self.assertEqual(sum("img.test" in c for c in calls), 1)  # no retry around the refusal
        self.assertEqual(rep["ready"], 1)                          # the other host still served its photos
        hosts = json.loads(Path(self.tmp, "hold", "hosts.json").read_text())
        self.assertEqual(hosts["img.test"]["coolUntil"][:10], "2026-11-25")
        calls.clear()
        self.fetch([a], refuse, now=NOW + timedelta(hours=12))     # still cooling down: not asked again
        self.assertEqual(calls, [])
        self.fetch([a], refuse, now=NOW + timedelta(days=2))       # second refusal: 3 days
        hosts = json.loads(Path(self.tmp, "hold", "hosts.json").read_text())
        self.assertEqual(hosts["img.test"]["coolUntil"][:10], "2026-11-29")
        self.assertIn("img.test photo REFUSED refused/http_403 until=", self.logs[0])   # a run-log line

    def test_robots_disabled_source_and_budget(self):
        robots = Robots(read=lambda url: "User-agent: *\nDisallow: /\n")
        rep = self.fetch([item()], lambda u: (JPEG, "jpg"), robots=robots)
        # nothing it may ask for: passed over with its reason, not queued, not counted as failures
        self.assertEqual((rep["photos"], rep["listings"], rep["failures"]), (0, 0, 0))
        self.assertEqual(rep["passedOver"], {"refused/robots_disallow": 1})
        missing = Robots(read=lambda url: "")                      # no robots.txt: allowed
        self.assertTrue(missing.allowed("https://img.test/a.jpg"))

        def broken(url):
            raise OSError("timeout")
        self.assertFalse(Robots(read=broken).allowed("https://img.test/a.jpg"))   # unreadable: not allowed
        la.PHOTO_DISABLED_SOURCES.add("everyhome")                 # a publisher switched off is never fetched
        self.addCleanup(la.PHOTO_DISABLED_SOURCES.discard, "everyhome")
        rep = self.fetch([item(source="EveryHome")], lambda u: (JPEG, "jpg"))
        self.assertEqual((rep["listings"], rep["skipped"]), (0, 1))
        rep = self.fetch([item("https://a.test/3"), item("https://a.test/4")], lambda u: (JPEG, "jpg"),
                         byte_budget=len(JPEG) * 5)
        self.assertTrue(rep["budgetReached"])
        self.assertEqual(rep["photos"], 5)

    def test_shrunk_on_save_or_original_kept(self):
        it = item(n=1)
        self.fetch([it], lambda u: (b"\x89PNG\r\n\x1a\n" + b"\0" * 999, "png"), shrink=lambda path: JPEG[:50])
        path = self.hold.held("philadelphia", it["url"], it["photoUrls"][0])
        self.assertEqual((path.suffix, path.stat().st_size), (".jpg", 50))
        other = item("https://a.test/9", n=1)
        self.fetch([other], lambda u: (b"\x89PNG\r\n\x1a\n" + b"\0" * 999, "png"))
        self.assertEqual(self.hold.held("philadelphia", other["url"], other["photoUrls"][0]).suffix, ".png")

    def test_expiry_cap_and_takedown(self):
        items = [item(f"https://a.test/{i}", date=d) for i, d in enumerate(["2026-11-23", "2026-10-01", "2026-11-20"])]
        self.fetch(items, lambda u: (JPEG, "jpg"))
        self.fetch([item("https://a.test/7")], lambda u: (JPEG, "jpg"), now=NOW - timedelta(days=15))
        active = {"https://a.test/0": "2026-11-23", "https://a.test/1": "2026-10-01", "https://a.test/7": "2026-11-22"}
        gone = self.hold.expire("philadelphia", active, NOW, log=self.logs.append)
        # 1: over 30 days past its list date; 2: no longer listed; 7: held 15 days untagged
        self.assertEqual(gone, 3)
        self.assertEqual([m["url"] for _, _, m in self.hold.listings()], ["https://a.test/0"])
        # size cap: oldest listing first
        capped = PhotoHold(Path(self.tmp, "capped"))
        for i, when in enumerate([NOW - timedelta(hours=3), NOW - timedelta(hours=1)]):
            capped.fetch("philadelphia", [item(f"https://b.test/{i}")], loader=lambda u: (JPEG, "jpg"),
                         robots=AllowAll(), now=when, log=self.logs.append)
        capped.max_bytes = capped.size() - 1
        self.assertEqual(capped.enforce_cap(log=self.logs.append), 1)
        self.assertEqual([m["url"] for _, _, m in capped.listings()], ["https://b.test/1"])
        # takedown by publisher or URL
        self.fetch([item("https://a.test/5", source="Weichert"), item("https://a.test/6", source="Movoto")],
                   lambda u: (JPEG, "jpg"))
        self.assertEqual(self.hold.purge_where("philadelphia", source="weichert"), 1)
        self.assertEqual(self.hold.purge_where("philadelphia", url="https://a.test/6"), 1)
        self.hold.purge_all()
        self.assertFalse(Path(self.tmp, "hold").exists())


class FetchAuditTests(unittest.TestCase):
    """The fetch report says, per image host and per listing, why photos were not fetched (hand-made loaders)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.hold = PhotoHold(Path(self.tmp, "hold"))
        self.logs = []

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def fetch(self, items, loader, robots=None, **kw):
        kw.setdefault("now", NOW)
        return self.hold.fetch("philadelphia", items, loader=loader, robots=robots or AllowAll(),
                               log=self.logs.append, **kw)

    def test_held_listings_and_robots_refused_hosts_do_not_take_places(self):
        # the Philadelphia case: listings already held, and listings whose only host will not serve robots.txt
        held = [item(f"https://a.test/{i}", host="ok.test") for i in range(3)]
        self.fetch(held, lambda u: (JPEG, "jpg"))
        robots_asked = []

        def robots_read(url):
            robots_asked.append(url)
            if "blocked.test" in url:
                raise http_error(403)
            return ""
        doomed = [item(f"https://b.test/{i}", host="blocked.test") for i in range(2)]
        fresh = item("https://c.test/1", host="ok.test")

        def loader(url):
            if "blocked.test" in url:
                raise AssertionError("asked a host whose robots.txt was not usable")
            return JPEG, "jpg"
        for run in range(2):    # every run: the same answer, and the doomed listings never queued
            robots_asked.clear()
            rep = self.fetch(held + doomed + [fresh], loader, robots=Robots(read=robots_read), listing_limit=2)
            # run 1 fetches the fresh listing (the held ones take no place); run 2 finds it held too
            self.assertEqual((rep["listings"], rep["alreadyHeld"]), (1 - run, 3 + run))
            self.assertEqual((rep["unreachable"], rep["failures"]), (2, 0))
            self.assertEqual(rep["passedOver"], {"refused/robots_unreadable": 2})
            self.assertEqual(sum("blocked.test" in u for u in robots_asked), 1)   # robots.txt read once a run
            self.assertEqual(rep["robotsRefused"], ["blocked.test"])
        text = report_text("philadelphia", rep)
        self.assertIn("[photos.fetch] philadelphia - listings OK - queued=0", text)
        self.assertIn(" held=4 passedOver=2 ", text)
        self.assertIn("[photos.fetch] philadelphia - listing SKIPPED refused/robots_unreadable listings=2", text)

    def test_per_host_reasons_and_listing_outcomes(self):
        def loader(url):
            if "slow.test" in url:
                raise OSError("timed out reading https://slow.test/secret/path.jpg")
            if url.endswith("/1-0.jpg"):
                raise urllib.error.HTTPError(url, 404, "gone", {}, None)
            if url.endswith("/1-1.jpg"):
                raise urllib.error.HTTPError(url, 500, "fault", {}, None)
            if url.endswith("/1-2.jpg"):
                raise ValueError("not an image: text/html")
            return JPEG, "jpg"
        a = item("https://a.test/1", host="img.test")          # 3 failures, 1 fetched: partly held
        b = item("https://a.test/2", host="slow.test")         # nothing held: timeouts
        c = item("https://a.test/3", host="img.test")          # completed
        rep = self.fetch([a, b, c], loader)
        self.assertEqual(rep["hosts"]["img.test"], {
            "wanted": 8, "fetched": 5,
            "notFetched": {"navigation/gone": 1, "server/http_5xx": 1, "parse/not_image": 1}})
        self.assertEqual(rep["hosts"]["slow.test"], {"wanted": 4, "fetched": 0,
                                                     "notFetched": {"server/timeout": 4}})
        out = rep["outcomes"]
        self.assertEqual((out["completed"], out["partly"], out["nothing"]), (1, 1, 1))
        self.assertEqual(out["nothingWhy"], {"server/timeout": 1})
        self.assertEqual(sum(out["partlyWhy"].values()), 1)
        self.assertEqual(rep["failures"], 7)
        text = report_text("philadelphia", rep)
        self.assertIn("[photos.fetch] philadelphia img.test photo OK - wanted=8 fetched=5 requests=8", text)
        self.assertIn("[photos.fetch] philadelphia img.test photo FAILED server/http_5xx photos=1", text)
        self.assertIn("[photos.fetch] philadelphia img.test photo FAILED navigation/gone photos=1", text)
        self.assertIn("[photos.fetch] philadelphia slow.test photo FAILED server/timeout photos=4", text)
        self.assertIn("[photos.fetch] philadelphia - listing FAILED server/timeout listings=1", text)
        for private in ("https://", "/1-0.jpg", "secret", "Main St", "a.test"):
            self.assertNotIn(private, text)
        # a gone photo is never asked again, in every place; the next run fetches only what can still come
        asked = []

        def again(url):
            asked.append(url)
            return loader(url)
        rep = self.fetch([a], again)
        self.assertNotIn(a["photoUrls"][0], asked)
        self.assertEqual(rep["hosts"]["img.test"]["notFetched"]["navigation/gone"], 1)

    def test_only_gone_photos_missing_is_passed_over(self):
        def loader(url):
            if url.endswith("-0.jpg"):
                raise urllib.error.HTTPError(url, 410, "gone", {}, None)
            return JPEG, "jpg"
        it = item()
        self.fetch([it], loader)
        rep = self.fetch([it], lambda u: self.fail("asked again"))
        self.assertEqual((rep["listings"], rep["passedOver"]), (0, {"navigation/gone": 1}))

    def test_refusal_cooling_cap_and_budget_reasons(self):
        def loader(url):
            if url.endswith("/1-1.jpg"):
                raise http_error(429)
            return JPEG, "jpg"
        rep = self.fetch([item("https://a.test/1"), item("https://a.test/2", host="capped.test", n=3)], loader,
                         host_cap=2)
        self.assertEqual(rep["hosts"]["img.test"]["notFetched"], {"refused/http_429": 1, "refused/cooling_down": 2})
        self.assertEqual(rep["hosts"]["capped.test"]["notFetched"], {"limit/cap": 1})
        self.assertIn("[photos.fetch] philadelphia img.test photo REFUSED refused/http_429 until=2026-11-25T12:00Z",
                      self.logs[0])
        text = report_text("philadelphia", rep)
        self.assertIn("img.test photo SKIPPED refused/cooling_down photos=2", text)
        self.assertIn("capped.test photo SKIPPED limit/cap photos=1", text)
        # the next run: the host cooling down passes the listing over; the host's line has the date
        rep = self.fetch([item("https://a.test/1")], loader, now=NOW + timedelta(hours=1))
        self.assertEqual(rep["passedOver"], {"refused/cooling_down": 1})
        text = report_text("philadelphia", rep, self.hold.closed_host_codes(NOW + timedelta(hours=1)))
        self.assertIn("img.test host SKIPPED refused/cooling_down until=2026-11-25T12:00Z", text)
        rep = self.fetch([item("https://a.test/4", host="big.test")], loader, byte_budget=len(JPEG) * 2)
        self.assertEqual(rep["hosts"]["big.test"]["notFetched"], {"limit/budget": 1})
        self.assertIn("budgetReached=1", report_text("philadelphia", rep))

    def test_listings_on_a_host_at_its_cap_do_not_take_places(self):
        # three listings on one capped host, then one on another host: once the host has its photos for the run, its
        # later listings are passed over (they could get nothing) instead of using up the run's places
        items = [item(f"https://a.test/{i}", host="capped.test", n=2) for i in range(3)]
        items.append(item("https://b.test/9", host="other.test", n=2))
        rep = self.fetch(items, lambda u: (JPEG, "jpg"), host_cap=2, listing_limit=2)
        self.assertEqual((rep["listings"], rep["ready"]), (2, 2))   # the first capped listing and the other host's
        self.assertEqual(rep["passedOver"], {"limit/cap": 2})
        self.assertEqual(rep["capReached"], ["capped.test"])
        self.assertTrue(self.hold.ready("philadelphia", items[3]["url"], items[3]["photoUrls"]))
        out = rep["outcomes"]
        self.assertEqual(sum(out[k] for k in ("completed", "partly", "nothing")), rep["listings"])
        self.assertEqual(rep["listings"] + rep["alreadyHeld"] + rep["unreachable"] + rep["skipped"]
                         + rep["notReached"], len(items))   # every listing of the queue is accounted for once

    def test_a_refusal_is_counted_once_in_the_run_report(self):
        def loader(url):
            raise http_error(403)
        log = runlog.RunLog(out=open(os.devnull, "w"), env={})
        self.addCleanup(log.out.close)
        with unittest.mock.patch.object(runlog, "LOG", log):
            rep = self.fetch([item()], loader)
            log_report("philadelphia", rep)
            doc = log.report()
        self.assertEqual(doc["photos.fetch"]["philadelphia"]["img.test"]["failures"],
                         {"refused/http_403": 1, "refused/cooling_down": 1})   # one refusal, then 3 photos resting
        self.assertIn("img.test photo REFUSED refused/http_403", self.logs[0])  # still said at once

    def test_held_loader_never_asks_the_publisher_for_a_gone_photo(self):
        it = item(n=3)

        def loader(url):
            if url.endswith("-0.jpg"):
                raise http_error(404)
            return JPEG, "jpg"
        self.fetch([it], loader)
        asked = []
        load = self.hold.loader("philadelphia", it["url"], lambda u: asked.append(u) or (JPEG, "jpg"))
        with self.assertRaises(urllib.error.HTTPError) as caught:
            load(it["photoUrls"][0])
        self.assertEqual(runlog.classify(caught.exception), ("navigation", "gone"))
        self.assertEqual(load(it["photoUrls"][1])[1], "jpg")     # held
        self.assertEqual(asked, [])

    def test_step_summary_and_run_report_are_written_only_when_asked(self):
        summary, report = Path(self.tmp, "summary.md"), Path(self.tmp, "run-report.json")
        rep = self.fetch([item()], lambda u: (JPEG, "jpg"))
        for env, written in (({}, False), ({"GITHUB_STEP_SUMMARY": str(summary), "REALIST_RUN_REPORT": str(report)},
                                           True)):
            log = runlog.RunLog(out=open(os.devnull, "w"), env=env)
            self.addCleanup(log.out.close)
            log.begun = True   # as after runlog.begin() in a job's entry point
            with unittest.mock.patch.object(runlog, "LOG", log):
                log_report("philadelphia", rep)
                log.summary()
            self.assertEqual((summary.exists(), report.exists()), (written, written))
        text = summary.read_text()
        self.assertIn("#### photos.fetch", text)
        self.assertIn("| philadelphia | img.test | photo | OK | - | 1 | wanted=4 fetched=4 requests=4 |", text)
        doc = json.loads(report.read_text())
        self.assertEqual(doc["components"]["photos.fetch"]["philadelphia"]["img.test"]["counts"]["fetched"], 4)


class FailureWordsTests(unittest.TestCase):
    def test_end_of_run_failure_kinds(self):
        # the tagger's and the summariser's failed calls use the run log's one vocabulary (engine/runlog.py)
        classify = lambda exc: runlog.classify(exc, ai=True)
        self.assertEqual(classify(ValueError("no photos could be downloaded")), ("data", "no_photos"))
        self.assertEqual(classify(ValueError("claude -p timed out after 600s")), ("ai", "timeout"))
        self.assertEqual(classify(ValueError("claude -p failed: boom")), ("ai", "cli_error"))
        self.assertEqual(classify(ValueError("no structured output (the model may have declined)")),
                         ("ai", "no_structured_answer"))
        self.assertEqual(classify(ValueError("expected a list")), ("ai", "unreadable_answer"))
        self.assertEqual(classify(OSError("disk full")), ("server", "no_answer"))


class TaggerTests(unittest.TestCase):
    def rows(self):
        return [{"url": "https://a.test/h", "address": "1 Main St Philadelphia, PA 19123", "date": "2026-11-23",
                 "price": 300000, "source": "Movoto", "photos": [f"https://img.test/h-{i}.jpg" for i in range(4)],
                 "description": "Sold as-is."}]

    def test_tagger_prefers_held_photos_and_deletes_them_after(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_city(root, "philadelphia", self.rows())
            hold = PhotoHold(root / "hold")
            _, plan = la.analyse_city(root, "philadelphia", dry_run=True, now=NOW, log=lambda *_: None)
            self.assertEqual(plan["planned"][0]["photoUrls"], self.rows()[0]["photos"])
            hold.fetch("philadelphia", plan["planned"], loader=lambda u: (JPEG, "jpg"), robots=AllowAll(), now=NOW,
                       log=lambda *_: None)

            def publisher(url):
                raise AssertionError("fetched from the publisher although the photo was held")
            backend = FakeBackend([ok(good_tags(4))])
            doc, report = la.analyse_city(root, "philadelphia", backend=backend, loader=publisher, cropper=None,
                                          hold=hold, now=NOW, log=lambda *_: None)
            self.assertEqual(report["tagged"], 1)
            self.assertEqual(len(backend.seen_files[0]), 4)   # the four held photos, under their labels
            self.assertEqual(list(hold.listings()), [])                # deleted once tagged and cropped
            store = json.loads((root / "analysis" / "philadelphia.json").read_text())
            self.assertNotIn("photoUrls", json.dumps(store))

    def test_falls_back_to_publisher_for_missing_photos(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_city(root, "philadelphia", self.rows())
            hold = PhotoHold(root / "hold")
            fetched = []
            la.analyse_city(root, "philadelphia", backend=FakeBackend([ok(good_tags(4))]),
                            loader=lambda u: fetched.append(u) or (JPEG, "jpg"), cropper=None, hold=hold, now=NOW,
                            log=lambda *_: None)
            self.assertEqual(len(fetched), 4)

    def test_takedown_purges_held_photos(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_city(root, "philadelphia", self.rows())
            hold = PhotoHold(root / "hold")
            hold.fetch("philadelphia", [item("https://a.test/h", source="Movoto")], loader=lambda u: (JPEG, "jpg"),
                       robots=AllowAll(), now=NOW, log=lambda *_: None)
            with unittest.mock.patch("sys.stdout"):
                la.main(["--city", "philadelphia", "--output", tmp, "--remove-crops-source", "movoto",
                         "--photo-hold", str(root / "hold")])
            self.assertEqual(list(hold.listings()), [])


@unittest.skipUnless(shutil.which("convert") and shutil.which("identify"), "ImageMagick not installed")
class ShrunkCropTests(unittest.TestCase):
    def test_crop_from_shrunk_image_matches_the_box(self):
        with tempfile.TemporaryDirectory() as tmp:
            big = Path(tmp, "photo.png")
            big.write_bytes(png(2000, 1000))
            # paint a solid red block over the box x 0.5-0.7, y 0.2-0.6 of the original
            subprocess.run(["convert", f"png:{big}", "-fill", "#ff0000", "-draw", "rectangle 1000,200 1399,599",
                            f"png:{big}"], check=True)
            shrunk = Path(tmp, "held.jpg")
            shrunk.write_bytes(la.magick_shrinker(shutil.which("convert"))(big))
            size = subprocess.run(["identify", "-format", "%w %h", f"jpeg:{shrunk}"], capture_output=True, text=True)
            self.assertEqual(size.stdout.strip(), "1024 512")
            box = {"x": 0.5, "y": 0.2, "w": 0.2, "h": 0.4}             # what the model would report on the held image
            crop = Path(tmp, "crop.jpg")
            crop.write_bytes(la.magick_cropper(shutil.which("convert"))(shrunk, box))
            size = subprocess.run(["identify", "-format", "%w %h", f"jpeg:{crop}"], capture_output=True, text=True)
            self.assertEqual(size.stdout.strip(), "205 205")             # 0.2 x 1024, 0.4 x 512
            pixel = subprocess.run(["convert", f"jpeg:{crop}", "-format", "%[fx:int(255*p{100,100}.r)] "
                                    "%[fx:int(255*p{100,100}.g)]", "info:"], capture_output=True, text=True)
            r, g = map(int, pixel.stdout.split())
            self.assertGreater(r, 200)
            self.assertLess(g, 60)                                        # the crop shows the red block


class GuardTests(unittest.TestCase):
    def test_publish_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            hold = PhotoHold(root / "hold")
            hold.fetch("philadelphia", [item()], loader=lambda u: (JPEG + b"x", "jpg"), robots=AllowAll(), now=NOW,
                       log=lambda *_: None)
            public, store = root / "public", root / "listing-analysis"
            (public / "analysis" / "crops" / "philadelphia").mkdir(parents=True)
            (public / "analysis" / "crops" / "philadelphia" / "c.jpg").write_bytes(b"\xff\xd8\xffcrop")
            (store / "crops" / "philadelphia").mkdir(parents=True)
            (store / "philadelphia.json").write_text(json.dumps({"results": {"u": {"positions": [0, 3]}}}))
            self.assertEqual(check_published(public, stores=[store], hold_root=root / "hold"), [])
            held_file = next((root / "hold").rglob("p00.jpg"))
            shutil.copy(held_file, public / "analysis" / "crops" / "philadelphia" / "leak.jpg")
            shutil.copy(held_file, public / "photo.jpg")
            shutil.copy(next((root / "hold").rglob(MANIFEST)), store / MANIFEST)
            (store / "philadelphia.json").write_text(json.dumps({"results": {"u": {"photoUrls": ["https://x.test/a.jpg"]}}}))
            problems = "\n".join(check_published(public, stores=[store], hold_root=root / "hold"))
            for text in ("leak.jpg: identical to a held photo", "photo.jpg: image outside a crops folder",
                         "hold-manifest.json: photo-hold manifest", "philadelphia.json: contains publisher photo URLs"):
                self.assertIn(text, problems)

    def test_the_health_record_in_the_store_is_checked(self):
        # engine/ai_health.py writes repair-health.json into the analysis store (the public data branch): what it
        # writes passes the guard, and the guard reads it like any other store file
        from engine import ai_health
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp, "listing-analysis")
            tracker = ai_health.Tracker()
            for _ in range(3):
                tracker.note_error("photos.analyse", "philadelphia", KeyError("https://x.test/a.jpg"))
            tracker.save(store)
            health = store / ai_health.FILE
            self.assertEqual(json.loads(health.read_text())["components"]["photos.analyse:philadelphia"]["code"],
                             "parse/missing_field")
            self.assertNotIn("x.test", health.read_text())
            self.assertEqual(check_published(stores=[store], hold_root=Path(tmp, "hold")), [])
            health.write_text(json.dumps({"components": {"summary:-": {"description": "Lovely home",
                                                                       "seen": "https://x.test/a.jpg"}}}))
            problems = "\n".join(check_published(stores=[store], hold_root=Path(tmp, "hold")))
            self.assertIn("repair-health.json: contains publisher photo URLs", problems)
            self.assertIn("repair-health.json: publisher description", problems)

    def test_real_trees_are_clean(self):
        # what the deploy path ships, as present in this checkout
        for public in ("web/public/data",):
            if Path(public).is_dir():
                self.assertEqual(check_published(public), [])


if __name__ == "__main__":
    unittest.main()


class DescriptionGuardTests(unittest.TestCase):
    def test_no_description_anywhere(self):
        from engine.photo_hold import check_published
        with tempfile.TemporaryDirectory() as tmp:
            site, store = Path(tmp, "site"), Path(tmp, "store")
            (site / "philadelphia" / "listing-detail").mkdir(parents=True)
            store.mkdir()
            hold = Path(tmp, "hold")
            ok = {"id": "x", "facts": [{"text": "Sold as-is", "kind": "issue"}, {"text": "New roof 2023", "kind": "update"}]}
            (site / "philadelphia" / "listing-detail" / "a.json").write_text(json.dumps(ok))
            (site / "philadelphia" / "listing-cards.json").write_text(json.dumps({"cards": [{"facts": {"beds": 3}}]}))
            (store / "summaries").mkdir()
            (store / "summaries" / "philadelphia.json").write_text(json.dumps({"results": {"k": ok}}))
            self.assertEqual(check_published(site, stores=[store], hold_root=hold), [])
            # a description: in a detail file too, on the site or in a store
            (site / "philadelphia" / "listing-detail" / "b.json").write_text(json.dumps({"id": "y", "description": "Sold as-is."}))
            (site / "philadelphia" / "listing-cards.json").write_text(json.dumps({"cards": [{"description": "Sold as-is."}]}))
            (store / "philadelphia.json").write_text(json.dumps({"x": {"description": "Sold as-is."}}))
            problems = check_published(site, stores=[store], hold_root=hold)
            self.assertEqual(sum("description" in p for p in problems), 3)
            # the harvester's raw snapshots (deleted before publishing) are not checked for it
            (site / "philadelphia" / "listings.json").write_text(json.dumps({"rows": [{"description": "Sold as-is."}]}))
            self.assertFalse(any("listings.json" in p for p in check_published(site, hold_root=hold)))
            # description statistics (an object, not text) are fine anywhere
            (site / "philadelphia" / "listing-cards.json").write_text(json.dumps({"description": {"words": 3}}))
            self.assertFalse(any("listing-cards" in p for p in check_published(site, hold_root=hold)))
            # a detail file with a photo URL is still a problem
            (site / "philadelphia" / "listing-detail" / "b.json").write_text(json.dumps({"id": "y", "u": "https://img.test/1.jpg"}))
            self.assertTrue(any("b.json" in p and "photo URLs" in p for p in check_published(site, hold_root=hold)))

    def test_quotes_and_long_facts(self):
        from engine.photo_hold import check_published
        with tempfile.TemporaryDirectory() as tmp:
            site, store = Path(tmp, "site"), Path(tmp, "store")
            (site / "philadelphia" / "listing-detail").mkdir(parents=True)
            store.mkdir()
            hold = Path(tmp, "hold")
            (site / "philadelphia" / "listing-detail" / "a.json").write_text(json.dumps(
                {"id": "x", "quotes": [{"signal": "as_is", "quote": "AS-IS"}]}))
            (store / "summaries.json").write_text(json.dumps({"results": {"k": {"facts": [
                {"text": "Sold as-is", "kind": "issue", "quote": "sold strictly as-is"}]}}}))
            problems = check_published(site, stores=[store], hold_root=hold)
            self.assertEqual(sum("quote field" in p for p in problems), 2)
            long_ = {"id": "x", "facts": [{"text": " ".join(["word"] * 17), "kind": "feature"},
                                          {"text": "x" * 111, "kind": "issue"},
                                          {"text": "Two-car garage", "kind": "feature"}]}
            (site / "philadelphia" / "listing-detail" / "a.json").write_text(json.dumps(long_))
            (store / "summaries.json").write_text("{}")
            problems = check_published(site, stores=[store], hold_root=hold)
            self.assertEqual(problems, [f"{site}/philadelphia/listing-detail/a.json: 2 listing facts longer than the summariser allows"])

    def test_card_summary_only_on_cards(self):
        from engine.photo_hold import check_published
        with tempfile.TemporaryDirectory() as tmp:
            site, store = Path(tmp, "site"), Path(tmp, "store")
            (site / "philadelphia" / "listing-detail").mkdir(parents=True)
            (store / "summaries").mkdir(parents=True)
            hold = Path(tmp, "hold")
            cards = {"summary": {"cards": 1}, "cards": [{"id": "x", "summary": "Row house sold as-is with a tenant in place."}]}
            (site / "philadelphia" / "listing-cards.json").write_text(json.dumps(cards))
            (store / "summaries" / "philadelphia.json").write_text(json.dumps({"results": {"x": {"summary": "Sold as-is."}}}))
            self.assertEqual(check_published(site, stores=[store], hold_root=hold), [])
            (site / "philadelphia" / "listing-detail" / "a.json").write_text(json.dumps({"id": "x", "summary": "Sold as-is."}))
            (site / "status.json").write_text(json.dumps({"summary": "Sold as-is."}))
            (store / "philadelphia.json").write_text(json.dumps({"x": {"summary": "Sold as-is."}}))
            problems = check_published(site, stores=[store], hold_root=hold)
            self.assertEqual(sum("text summary outside" in p for p in problems), 3)
            cards["cards"][0]["summary"] = " ".join(["word"] * 60)
            (site / "philadelphia" / "listing-cards.json").write_text(json.dumps(cards))
            self.assertTrue(any("1 card summaries longer" in p for p in check_published(site, hold_root=hold)))
