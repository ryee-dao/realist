"""Harvest stations (engine/station.py). Hand-made fixtures only; no request to any listing site."""
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from engine import live_listings as feed
from engine import station

NOW = datetime(2026, 12, 8, 15, tzinfo=timezone.utc)
KEY = "a-made-up-test-key-not-a-secret"
HAS_GPG = shutil.which("gpg") is not None and shutil.which("git") is not None
ROOT = Path(__file__).resolve().parents[2]
BROWSER_SITES = sorted(k for k in feed.PROVIDERS if not station.http_only(k))
PLAIN_SITES = sorted(k for k in feed.PROVIDERS if station.http_only(k))


def fast_seal(data, key):
    """station.seal with gpg's cheapest passphrase hashing: the same gpg and format, without the ~1 s of key
    stretching per call that made this module slow. test_seal_round_trip_and_wrong_key keeps the real one."""
    return station._gpg(["--symmetric", "--cipher-algo", "AES256", "--compress-algo", "none", "--s2k-count", "65536",
                         "--output", "-"], data, key)


REAL_SEAL = station.seal


def setUpModule():
    patcher = patch.object(station, "seal", fast_seal)
    patcher.start()
    unittest.addModuleCleanup(patcher.stop)
    # gpg in a home of its own (a short path: the agent's socket lives there), so the tests never depend on the
    # machine's own agent or on HOME being set (the repair gate runs the suite in an empty environment)
    home = tempfile.mkdtemp(prefix="g", dir="/tmp" if os.path.isdir("/tmp") else None)
    os.chmod(home, 0o700)
    env = patch.dict(os.environ, {"GNUPGHOME": home})
    env.start()
    unittest.addModuleCleanup(shutil.rmtree, home, True)
    unittest.addModuleCleanup(subprocess.run, ["gpgconf", "--kill", "gpg-agent"], env={**os.environ, "GNUPGHOME": home},
                              capture_output=True)
    unittest.addModuleCleanup(env.stop)


def snapshot(as_of, n=1, provider="movoto"):
    return {"status": "ready", "asOf": as_of.isoformat(), "provider": provider,
            "rows": [{"url": f"https://example.test/{i}", "address": f"{i} Test St", "price": 100000 + i,
                      "date": "2026-12-07"} for i in range(n)]}


def put(root, rel, doc):
    path = Path(root) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc))
    return path


def absorbed(out, sites, delivered=NOW - timedelta(hours=2)):
    put(out, station.ABSORBED, {"stations": {"home": {"deliveredAt": delivered.isoformat(), "sites": sites}}})


class TableTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = Path(self.tmp.name)

    def test_home_reads_every_site_and_one_line_can_pin_a_site_to_github(self):
        self.assertEqual(station.sites_of("home"), sorted(feed.PROVIDERS))
        self.assertEqual(station.sites_of("github"), [])
        self.assertEqual(station.places_of("home"), list(feed.CITIES))
        self.assertEqual(station.places_of("home")[0], "philadelphia")   # Philadelphia first
        with patch.dict(station.ASSIGNMENTS, {"trulia": "github"}):
            self.assertEqual(station.sites_of("github"), ["trulia"])
            self.assertNotIn("trulia", station.sites_of("home"))
            self.assertEqual(station.skipped("github", self.out, NOW), {"movoto"})

    def test_without_the_browser_home_reads_only_the_plain_http_sites(self):
        self.assertEqual(station.readable("home", "patchright"), sorted(feed.PROVIDERS))
        self.assertEqual(station.readable("home", "http"), PLAIN_SITES)
        self.assertEqual(station.skipped("home", self.out, NOW, "http"), set(BROWSER_SITES))
        self.assertEqual(station.skipped("home", self.out, NOW, "patchright"), set())
        sites = station.sites_read("home", "http")
        self.assertEqual(sorted(sites), ["alameda", "norfolk", "san-francisco"])
        self.assertEqual(sites["norfolk"], ["treg"])   # Crush is paused (live_listings.PAUSED)
        self.assertNotIn("trulia", sum(station.sites_read("home", "http").values(), []))
        self.assertIn("trulia", station.sites_read("home", "patchright")["chicago"])
        with self.assertRaises(ValueError):
            station.skipped("elsewhere", self.out, NOW)

    def test_github_leaves_out_per_place_what_a_fresh_home_reads(self):
        self.assertEqual(station.skipped("github", self.out, NOW), {"movoto"})   # STANDBY_NEVER only
        absorbed(self.out, {"nyc": ["weichert", "movoto"], "chicago": ["trulia"]})
        self.assertEqual(station.skipped("github", self.out, NOW),
                         {"movoto", ("nyc", "weichert"), ("nyc", "movoto"), ("chicago", "trulia")})
        stale = NOW + timedelta(hours=station.STALE_HOURS)
        self.assertEqual(station.skipped("github", self.out, stale), {"movoto"})   # home went quiet: GitHub reads
        absorbed(self.out, "all")   # a drop from before per-place lists: every site of the station
        self.assertEqual(station.skipped("github", self.out, NOW), set(feed.PROVIDERS))

    def test_the_window_fits_the_schedule(self):
        self.assertGreater(station.STALE_HOURS, station.RUN_EVERY_HOURS)
        self.assertLessEqual(station.STALE_HOURS, station.RUN_EVERY_HOURS + 2)
        # one missed home run is enough: a delivery 9 h old (the next run was due at 8 h) is stale, 8 h 15 min is not
        self.assertFalse(station.fresh((NOW - timedelta(hours=9)).isoformat(), NOW))
        self.assertTrue(station.fresh((NOW - timedelta(hours=8, minutes=15)).isoformat(), NOW))
        self.assertLess(station.OTHER_READ_HOURS, station.RUN_EVERY_HOURS)

    def test_a_delivery_dated_in_the_future_is_not_fresh(self):
        # a station whose clock runs ahead (or a hand-edited heartbeat) must not keep GitHub off its sites for good
        self.assertTrue(station.fresh((NOW + timedelta(minutes=30)).isoformat(), NOW))
        self.assertFalse(station.fresh((NOW + timedelta(days=30)).isoformat(), NOW))
        self.assertFalse(station.fresh("2026-12-08T15:00:00", NOW))                 # no time zone: not believed
        self.assertFalse(station.fresh(None, NOW))

    def test_station_skip_leaves_a_for_sale_site_out_per_place_and_never_the_sold_reading(self):
        self.assertIn("weichert", feed.eligible("chicago"))
        with patch.object(feed, "STATION_SKIP", {("chicago", "weichert"), "trulia"}):
            self.assertNotIn("weichert", feed.eligible("chicago"))
            self.assertNotIn("weichert", feed.rotation("chicago", {}, NOW))
            self.assertIn("weichert", feed.eligible("nyc"))
            self.assertEqual(feed.eligible("chicago", "sold"), ["trulia"])   # sold stays on GitHub

    def test_taken_fresh_names_only_a_fresh_station_other_than_github(self):
        self.assertEqual(station.taken_fresh(self.out, NOW), {})
        absorbed(self.out, {"san-francisco": ["mlslistings"]})
        self.assertEqual(list(station.taken_fresh(self.out, NOW)), ["home"])
        self.assertEqual(station.taken_fresh(self.out, NOW + timedelta(hours=station.STALE_HOURS)), {})
        put(self.out, station.ABSORBED, {"stations": {"github": {"deliveredAt": NOW.isoformat()},
                                                      "elsewhere": {"deliveredAt": NOW.isoformat()}}})
        self.assertEqual(station.taken_fresh(self.out, NOW), {})

    def test_the_sold_run_reads_no_for_sale_site_where_there_is_no_sold_reader_while_home_is_fresh(self):
        # the Data pipeline's sold run (--mode sold --store, --station github): the Bay Area has no sold reader, so
        # the run would read for sale there; while home is fresh it reads nothing there at all
        store = self.out / "store"
        self.assertEqual(feed.eligible("san-francisco", "sold"), [])
        self.assertEqual(feed.eligible("philadelphia", "sold"), ["trulia"])

        def no_request(*args, **kwargs):
            raise AssertionError("a listing site was asked while the home station is fresh")

        with patch.object(feed, "SALE_FALLBACK_HELD", {"home"}):
            self.assertTrue(feed.sale_fallback_held("san-francisco", "sold", store))
            self.assertTrue(feed.sale_fallback_held("alameda", "sold", store))
            self.assertFalse(feed.sale_fallback_held("philadelphia", "sold", store))   # sold stays on GitHub
            self.assertFalse(feed.sale_fallback_held("san-francisco", "for_sale", store))
            self.assertFalse(feed.sale_fallback_held("san-francisco", "sold", None))   # the harvest: standby rule
            for city in ("san-francisco", "alameda"):
                self.assertFalse(feed.publish(self.out, city, None, 20, now=NOW, load=no_request,
                                              pause=lambda s: None, mode="sold", store=store))
                self.assertFalse((self.out / city).exists())   # nothing read, nothing written
        self.assertFalse(feed.sale_fallback_held("san-francisco", "sold", store))   # nothing fresh: the fallback

    def test_a_sold_run_falls_back_to_for_sale_only_for_the_sites_home_leaves_to_github(self):
        # home stale: today's fallback (every for-sale site but STANDBY_NEVER); home fresh: none of its sites, in any
        # path a for-sale read takes (the deep read's rotation, the light reads, the backfill)
        self.assertEqual(feed.resolve_mode("san-francisco", "sold", self.out), "for_sale")
        absorbed(self.out, {"san-francisco": feed.eligible("san-francisco")})
        with patch.object(feed, "STATION_SKIP", station.skipped("github", self.out, NOW)):
            self.assertEqual(feed.rotation("san-francisco", {}, NOW, mode="for_sale"), [])
            self.assertEqual(feed.light_order("san-francisco", {}, NOW), ([], []))
            self.assertIn("trulia", feed.eligible("philadelphia", "sold"))
        stale = NOW + timedelta(hours=station.STALE_HOURS)
        with patch.object(feed, "STATION_SKIP", station.skipped("github", self.out, stale)):
            self.assertEqual(sorted(feed.rotation("san-francisco", {}, stale, mode="for_sale")),
                             sorted(feed.eligible("san-francisco")))

    def test_the_data_pipeline_takes_in_the_stations_before_any_listing_read(self):
        text = (ROOT / ".github" / "workflows" / "pipeline.yml").read_text()
        absorb = text.index("python -m engine.station absorb")
        reads = [m.start() for m in re.finditer(r"python -m engine\.live_listings (?!--import-seed|--export-seed)", text)]
        self.assertTrue(reads)
        self.assertLess(absorb, min(reads))
        self.assertTrue(all("--station github" in text[r:text.index("\n", r)] for r in reads))
        step = text[text.index("- name: Take in the other stations' results"):absorb]
        self.assertIn("REALIST_STATION_KEY: ${{ secrets.REALIST_STATION_KEY }}", step)
        self.assertIn("REALIST_CACHE_KEY: ${{ secrets.REALIST_CACHE_KEY }}", step)
        sold = text[text.index("- name: Refresh the sold listing feed"):]
        sold = sold[:sold.index("\n      - ")]
        self.assertIn("requirements-browser.txt", sold)   # the sold readers need the browser driver
        self.assertIn('python -c "import patchright" 2>/dev/null ||', sold)   # installed once only

    def test_the_station_backfill_budget_is_the_hosted_one(self):
        text = (ROOT / ".github" / "workflows" / "listings.yml").read_text()
        self.assertIn(f"BACKFILL: {station.BACKFILL}\n", text)
        self.assertEqual(list(feed.parse_budget(station.BACKFILL))[0], "philadelphia")

    def test_the_repair_treats_a_site_as_githubs_unless_github_may_not_read_it(self):
        self.assertEqual(station.repair_station("weichert"), "github")
        self.assertEqual(station.repair_station("movoto"), "home")


class DropTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = Path(self.tmp.name)

    def test_drop_holds_only_the_stations_sites_their_state_and_the_sites_it_reads(self):
        put(self.out, "sources/movoto/chicago/new-listings.json", snapshot(NOW))
        put(self.out, "sources/weichert/philadelphia/new-listings.json", snapshot(NOW))
        put(self.out, "chicago/harvest-state.json", {"publishers": {
            "movoto": {"coolUntil": (NOW + timedelta(hours=12)).isoformat(), "blocks": 1, "lastError": "HTTP 403",
                       "lastAttemptAt": NOW.isoformat(), "restedFor": "x"},
            "weichert": {"coolUntil": (NOW + timedelta(hours=12)).isoformat(), "blocks": 1}},
            "backfill": {"pace": {"movoto": {"strikes": 3}, "weichert": {"strikes": 1}}}})
        with patch.dict(station.ASSIGNMENTS, {"weichert": "github"}):
            files = station.drop_files(self.out, "home", "patchright", now=NOW)
        self.assertEqual(sorted(files), [station.RESTS, "sources/movoto/chicago/new-listings.json"])
        doc = json.loads(files[station.RESTS])
        self.assertEqual(list(doc["rests"]), ["chicago"])
        self.assertEqual(list(doc["rests"]["chicago"]), ["movoto"])
        self.assertNotIn("lastError", doc["rests"]["chicago"]["movoto"])
        self.assertEqual(list(doc["records"]["chicago"]), ["movoto"])
        self.assertNotIn("restedFor", doc["records"]["chicago"]["movoto"])
        self.assertEqual(doc["pace"], {"chicago": {"movoto": {"strikes": 3}}})
        self.assertNotIn("weichert", doc["sites"]["chicago"])
        self.assertIn("movoto", doc["sites"]["chicago"])

    def test_without_the_browser_the_drop_carries_only_what_the_station_reads_but_every_rest(self):
        put(self.out, "sources/movoto/nyc/new-listings.json", snapshot(NOW))
        put(self.out, "sources/mlslistings/alameda/new-listings.json", snapshot(NOW, 1, "mlslistings"))
        put(self.out, "nyc/harvest-state.json", {"publishers": {"movoto": {"coolUntil": NOW.isoformat()}}})
        files = station.drop_files(self.out, "home", "http", now=NOW)
        self.assertEqual(sorted(files), [station.RESTS, "sources/mlslistings/alameda/new-listings.json"])
        doc = json.loads(files[station.RESTS])
        self.assertIn("movoto", doc["rests"]["nyc"])
        self.assertEqual(sorted(doc["sites"]), ["alameda", "norfolk", "san-francisco"])

    def test_drop_carries_only_backfill_pages_read_since_the_last_delivery(self):
        old, new = (NOW - timedelta(days=1)).isoformat(), NOW.isoformat()
        put(self.out, f"nyc/{feed.BACKFILL_FILE}", {"pages": {
            "https://example.test/m": {"provider": "movoto", "readAt": new, "photos": ["x"]},
            "https://example.test/o": {"provider": "movoto", "readAt": old},
            "https://example.test/g": {"provider": "weichert", "readAt": new}}})
        with patch.dict(station.ASSIGNMENTS, {"weichert": "github"}):
            first = station.drop_files(self.out, "home", now=NOW)
            later = station.drop_files(self.out, "home", since=old, now=NOW)
            none = station.drop_files(self.out, "home", since=new, now=NOW)
        name = f"backfill/nyc/{NOW:%Y%m%dT%H%M}.json"
        self.assertEqual(sorted(json.loads(first[name])["pages"]), ["https://example.test/m", "https://example.test/o"])
        self.assertEqual(list(json.loads(later[name])["pages"]), ["https://example.test/m"])
        self.assertNotIn(name, none)
        self.assertEqual(station.newest_read(first), new)

    def test_part_names_are_keyed_and_say_nothing(self):
        a = station.unit_name("sources/movoto/nyc/new-listings.json", KEY)
        self.assertTrue(station.UNIT.fullmatch(a))
        self.assertNotEqual(a, station.unit_name("sources/movoto/nyc/new-listings.json", "another key"))
        self.assertNotEqual(a, station.unit_name("sources/movoto/chicago/new-listings.json", KEY))

    def test_pack_is_repeatable_and_unpack_keeps_only_known_names(self):
        files = {"sources/movoto/nyc/new-listings.json": b"{}", station.RESTS: b"{}",
                 "backfill/nyc/20261208T1500.json": b"{}", "backfill/nyc.json": b"{}"}
        self.assertEqual(station.pack(files), station.pack(dict(reversed(list(files.items())))))
        odd = {**files, "../escape.json": b"x", "sources/movoto/nyc/other.json": b"x", "notes.txt": b"x",
               "/sources/movoto/nyc/new-listings.json": b"x", "sources/movoto/nyc/../nyc/new-listings.json": b"x",
               "backfill/nyc/../x.json": b"x"}
        self.assertEqual(sorted(station.unpack(station.pack(odd))), sorted(files))

    def test_unpack_reads_the_older_gzip_drops(self):
        import gzip, io, tarfile
        raw = io.BytesIO()
        with tarfile.open(fileobj=raw, mode="w") as tar:
            info = tarfile.TarInfo(station.RESTS)
            info.size = 2
            tar.addfile(info, io.BytesIO(b"{}"))
        self.assertEqual(station.unpack(gzip.compress(raw.getvalue())), {station.RESTS: b"{}"})

    def test_unpack_refuses_a_drop_larger_than_the_limit_in_all(self):
        files = {f"sources/movoto/{c}/new-listings.json": b"x" * 600 for c in ("nyc", "chicago")}
        with patch.object(station, "DROP_MAX_BYTES", 1000):
            with self.assertRaises(ValueError):
                station.unpack(station.pack(files))

    @unittest.skipUnless(HAS_GPG, "gpg not installed")
    def test_seal_round_trip_and_wrong_key(self):
        data = station.pack({station.RESTS: b"{}"})
        sealed = REAL_SEAL(data, KEY)
        self.assertTrue(station.looks_sealed(sealed))
        self.assertFalse(station.looks_sealed(data))
        self.assertEqual(station.unseal(sealed, KEY), data)
        with self.assertRaises(ValueError):
            station.unseal(sealed, "another key")

    def test_key_file_must_be_private_and_the_home_folder_is_a_fallback(self):
        path = self.out / "cache-key"
        path.write_text(KEY)
        os.chmod(path, 0o644)
        with patch.dict(os.environ, {"REALIST_CACHE_KEY": "", "REALIST_STATION_KEY": ""}), \
                patch.object(Path, "home", lambda: self.out / "h"):
            with self.assertRaises(PermissionError):
                station.read_key(self.out)
            os.chmod(path, 0o600)
            self.assertEqual(station.read_key(self.out), KEY)
            self.assertIsNone(station.read_key(self.out / "elsewhere"))
            home = self.out / "h" / "realist-station"
            home.mkdir(parents=True)
            (home / "cache-key").write_text("from-home\n")
            os.chmod(home / "cache-key", 0o600)
            self.assertEqual(station.read_key(self.out / "elsewhere"), "from-home")
            # the station's own key wins over the cache key, from a file and from the environment
            (self.out / "station-key").write_text("own-key\n")
            os.chmod(self.out / "station-key", 0o600)
            self.assertEqual(station.read_key(self.out), "own-key")
            with patch.dict(os.environ, {"REALIST_STATION_KEY": "from-env", "REALIST_CACHE_KEY": "cache"}):
                self.assertEqual(station.read_key(self.out), "from-env")


class Folder:
    """Write a station's drop the way Job.deliver does: one sealed part per file, keyed names, and a heartbeat."""

    @staticmethod
    def deliver(folder, files, delivered=NOW, key=KEY):
        folder.mkdir(parents=True, exist_ok=True)
        for f in folder.glob("*.gpg"):
            f.unlink()
        for logical, data in files.items():
            (folder / station.unit_name(logical, key)).write_bytes(station.seal(station.pack({logical: data}), key))
        put(folder, station.HEARTBEAT, {"station": "home", "schema": 2, "deliveredAt": delivered.isoformat()})


@unittest.skipUnless(HAS_GPG, "gpg not installed")
class AbsorbTests(unittest.TestCase):
    """GitHub's side: a station's drop is taken in for its own sites only; a refusal follows the site."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.home_out, self.stations, self.gh = base / "home", base / "stations", base / "github"
        self.lines = []

    def deliver(self, delivered=NOW, files=None):
        files = files if files is not None else station.drop_files(self.home_out, "home", "patchright", now=NOW)
        Folder.deliver(self.stations / "home", files, delivered)

    def absorb(self, now=NOW, key=KEY):
        return station.absorb(self.stations, self.gh, now, key, log=self.lines.append)

    def publishers(self, city):
        return json.loads((self.gh / city / "harvest-state.json").read_text())["publishers"]

    def test_newer_snapshots_of_its_own_sites_are_taken_in(self):
        put(self.home_out, "sources/movoto/philadelphia/new-listings.json", snapshot(NOW, 3))
        put(self.gh, "sources/movoto/philadelphia/new-listings.json", snapshot(NOW - timedelta(days=2), 1))
        put(self.gh, "sources/movoto/nyc/new-listings.json", snapshot(NOW + timedelta(hours=1), 1))
        put(self.home_out, "sources/movoto/nyc/new-listings.json", snapshot(NOW, 2))
        self.deliver()
        taken = self.absorb(NOW + timedelta(hours=1))
        self.assertEqual(list(taken), ["home"])
        got = json.loads((self.gh / "sources/movoto/philadelphia/new-listings.json").read_text())
        self.assertEqual(len(got["rows"]), 3)
        kept = json.loads((self.gh / "sources/movoto/nyc/new-listings.json").read_text())
        self.assertEqual(len(kept["rows"]), 1)   # GitHub's own copy was newer
        leave = station.skipped("github", self.gh, NOW + timedelta(hours=1))
        self.assertIn(("chicago", "weichert"), leave)
        self.assertIn(("san-francisco", "mlslistings"), leave)
        doc = json.loads((self.gh / station.ABSORBED).read_text())
        self.assertEqual(doc["copied"], [["movoto", "philadelphia"]])

    def test_the_listing_watch_logs_what_another_station_read(self):
        put(self.home_out, "sources/weichert/nyc/new-listings.json", snapshot(NOW, 2, "weichert"))
        self.deliver()
        self.absorb()
        watch = feed.WatchBuffer(self.gh / "watch")
        watch.record_absorbed(self.gh)
        self.assertEqual([(c["source"], c["city"], len(c["rows"])) for c in watch.calls], [("weichert", "nyc", 2)])
        self.assertEqual(watch.calls[0]["started"], NOW)

    def test_parts_already_taken_in_are_not_opened_again(self):
        put(self.home_out, "sources/movoto/nyc/new-listings.json", snapshot(NOW, 2))
        self.deliver()
        self.absorb()
        with patch.object(station, "unseal", side_effect=AssertionError("opened again")):
            taken = self.absorb(NOW + timedelta(hours=1))
        self.assertEqual(list(taken), ["home"])   # still taken in: its site list is remembered
        self.assertIn(("nyc", "movoto"), station.skipped("github", self.gh, NOW + timedelta(hours=1)))

    def test_backfill_reads_are_merged_newer_first(self):
        old, new = (NOW - timedelta(days=1)).isoformat(), NOW.isoformat()
        put(self.gh, f"nyc/{feed.BACKFILL_FILE}", {"pages": {"u1": {"provider": "movoto", "readAt": new, "n": "ours"},
                                                             "u2": {"provider": "movoto", "readAt": old, "n": "ours"}}})
        first = {"pages": {"u1": {"provider": "movoto", "readAt": old, "n": "theirs"},
                           "u2": {"provider": "movoto", "readAt": new, "n": "theirs"}}}
        second = {"pages": {"u3": {"provider": "movoto", "readAt": new, "n": "theirs"},
                            "u4": {"provider": "weichert", "readAt": new, "n": "theirs"}}}
        with patch.dict(station.ASSIGNMENTS, {"weichert": "github"}):
            self.deliver(files={"backfill/nyc/20261207T1500.json": json.dumps(first).encode(),
                                "backfill/nyc/20261208T1500.json": json.dumps(second).encode(), station.RESTS: b"{}"})
            self.absorb()
        pages = json.loads((self.gh / "nyc" / feed.BACKFILL_FILE).read_text())["pages"]
        self.assertEqual({u: d["n"] for u, d in pages.items()}, {"u1": "ours", "u2": "theirs", "u3": "theirs"})

    def test_a_drop_cannot_touch_another_stations_sites(self):
        files = {"sources/weichert/philadelphia/new-listings.json": json.dumps(snapshot(NOW)).encode(),
                 station.RESTS: json.dumps({"rests": {"philadelphia": {"weichert": {"coolUntil": "2099-01-01"}}},
                                            "records": {"philadelphia": {"weichert": {"lastAttemptAt": "2099"}}},
                                            "sites": {"philadelphia": ["weichert"]}}).encode()}
        with patch.dict(station.ASSIGNMENTS, {"weichert": "github"}):
            self.deliver(files=files)
            self.absorb()
            self.assertFalse((self.gh / "sources/weichert").exists())
            self.assertFalse((self.gh / "philadelphia/harvest-state.json").exists())
            self.assertNotIn(("philadelphia", "weichert"), station.skipped("github", self.gh, NOW))

    def test_a_site_resting_at_a_fresh_home_is_not_stale_and_github_does_not_pick_it_up(self):
        until = (NOW + timedelta(hours=24)).isoformat()
        put(self.home_out, "chicago/harvest-state.json", {"publishers": {"weichert": {
            "coolUntil": until, "blocks": 2, "lastAttemptAt": NOW.isoformat(), "failures": 1}}})
        put(self.gh, "chicago/harvest-state.json", {"publishers": {"weichert": {"coolUntil": "", "blocks": 0},
                                                                   "trulia": {"lastAttemptAt": "x"}}})
        self.deliver()
        self.absorb()
        record = self.publishers("chicago")["weichert"]
        self.assertEqual((record["coolUntil"], record["blocks"]), (until, 2))
        self.assertIn("home", record["restedFor"])
        # home is running (fresh) though refused: the resting site stays in its list, GitHub does not step in
        self.assertIn(("chicago", "weichert"), station.skipped("github", self.gh, NOW))
        # home goes quiet: GitHub reads its sites again, but this one only after the rest home earned
        later = NOW + timedelta(hours=station.STALE_HOURS + 1)
        self.assertNotIn(("chicago", "weichert"), station.skipped("github", self.gh, later))
        self.assertNotIn("weichert", feed.rotation("chicago", self.publishers("chicago"), NOW + timedelta(hours=23)))
        self.assertIn("weichert", feed.rotation("chicago", self.publishers("chicago"), NOW + timedelta(hours=25)))

    def test_a_stale_drop_still_brings_its_rests(self):
        until = (NOW + timedelta(hours=72)).isoformat()
        put(self.home_out, "nyc/harvest-state.json", {"publishers": {"onekey": {"coolUntil": until, "blocks": 3}},
                                                      "backfill": {"pace": {"weichert": {
                                                          "strikes": 3, "restUntil": until}}}})
        self.deliver(delivered=NOW - timedelta(hours=station.STALE_HOURS + 2))
        self.assertEqual(self.absorb(), {})
        self.assertEqual(self.publishers("nyc")["onekey"]["coolUntil"], until)
        pace = json.loads((self.gh / "nyc/harvest-state.json").read_text())["backfill"]["pace"]
        self.assertEqual((pace["weichert"]["restUntil"], pace["weichert"]["strikes"]), (until, 3))
        self.assertTrue(feed.pace_resting(pace, "weichert", NOW))

    def test_a_rest_is_never_shortened(self):
        longer = (NOW + timedelta(days=7)).isoformat()
        put(self.home_out, "nyc/harvest-state.json", {"publishers": {"movoto": {
            "coolUntil": NOW.isoformat(), "lastAttemptAt": NOW.isoformat(), "lastSuccessAt": NOW.isoformat()}}})
        put(self.gh, "nyc/harvest-state.json", {"publishers": {"movoto": {"coolUntil": longer, "blocks": 4}}})
        self.deliver()
        self.absorb()
        record = self.publishers("nyc")["movoto"]
        self.assertEqual((record["coolUntil"], record["blocks"]), (longer, 4))
        self.assertEqual(record["lastSuccessAt"], NOW.isoformat())   # the record itself is the station's

    def test_records_follow_the_newer_attempt_for_the_status_and_the_repair(self):
        put(self.home_out, "chicago/harvest-state.json", {"publishers": {"coldwell_banker": {
            "lastAttemptAt": NOW.isoformat(), "failures": 3, "failingSince": "2026-12-07T00:00:00+00:00",
            "lastError": "missing listings", "blocks": 0}}})
        put(self.gh, "chicago/harvest-state.json", {"publishers": {
            "coldwell_banker": {"lastAttemptAt": "2026-12-01T00:00:00+00:00", "lastSuccessAt": "2026-12-01"},
            "atproperties": {"lastAttemptAt": "2099-01-01T00:00:00+00:00", "failures": 0}}})
        self.deliver()
        self.absorb()
        record = self.publishers("chicago")["coldwell_banker"]
        self.assertEqual((record["failures"], record["lastError"]), (3, "missing listings"))
        from engine.repair import candidates as cand
        recs, _ = cand.harvest_records(self.gh, ["chicago"])
        self.assertTrue(cand.verdict(next(r for r in recs if r["site"] == "coldwell_banker"), NOW)[0])
        self.assertEqual(self.publishers("chicago")["atproperties"]["failures"], 0)   # GitHub's was newer

    def test_a_light_read_failure_at_the_station_reaches_the_status_and_the_repair(self):
        # a light read (live_listings.read_light) sets lightAt, not lastAttemptAt: its failure is a newer record too
        put(self.home_out, "chicago/harvest-state.json", {"publishers": {"urban": {
            "lastAttemptAt": "2026-12-01T00:00:00+00:00", "lightAt": NOW.isoformat(), "failures": 1, "lightFailures": 1,
            "failingSince": NOW.isoformat(), "lastError": "Missing Chicago property links", "blocks": 0}}})
        put(self.gh, "chicago/harvest-state.json", {"publishers": {
            "urban": {"lastAttemptAt": "2026-12-01T00:00:00+00:00", "lastSuccessAt": "2026-12-01T00:00:00+00:00"}}})
        self.deliver()
        self.absorb()
        record = self.publishers("chicago")["urban"]
        self.assertEqual((record["failures"], record["lightAt"]), (1, NOW.isoformat()))

    def test_a_rest_from_a_drop_is_capped_and_a_damaged_rests_file_is_ignored(self):
        # a station with a wrong clock (or a damaged drop) cannot rest a site at GitHub for longer than any refusal earns
        files = {station.RESTS: json.dumps({"rests": {"nyc": {"movoto": {"coolUntil": "2099-01-01T00:00:00+00:00",
                                                                         "blocks": "many"}}}}).encode()}
        self.deliver(files=files)
        self.absorb()
        record = self.publishers("nyc")["movoto"]
        longest = NOW + timedelta(hours=max(feed.COOL_DOWN_HOURS))
        self.assertEqual((record["coolUntil"], record["blocks"]), (longest.isoformat(), 0))
        for raw in (b"[]", b'{"rests": []}', b'{"rests": {"nyc": []}}', b"not json", b'{"records": []}',
                    b'{"pace": {"nyc": []}}'):
            self.assertEqual(station.apply_rests(self.gh, "home", {"movoto"}, raw, NOW), 0, raw)
            self.assertEqual(station.apply_pace(self.gh, {"movoto"}, raw, NOW), 0, raw)
            self.assertEqual(station.apply_records(self.gh, "home", {"movoto"}, raw, NOW), 0, raw)
            self.assertEqual(station.merge_overlay(self.gh, "nyc", {"movoto"}, raw.replace(b"rests", b"pages")), 0)

    def test_stale_station_wrong_key_or_no_key_is_not_taken_in(self):
        put(self.home_out, "sources/movoto/nyc/new-listings.json", snapshot(NOW))
        self.deliver(delivered=NOW - timedelta(hours=station.STALE_HOURS + 1))
        self.assertEqual(self.absorb(), {})
        self.assertEqual(station.skipped("github", self.gh, NOW), {"movoto"})
        shutil.rmtree(self.gh)
        self.deliver()
        self.assertEqual(self.absorb(key="wrong"), {})
        self.assertEqual(self.absorb(key=""), {})
        self.assertEqual(station.skipped("github", self.gh, NOW), {"movoto"})
        self.assertFalse((self.gh / "sources/movoto").exists())
        # run-log lines (engine/runlog.py): stale, then a drop the wrong key cannot open, then no key
        self.assertTrue(any(line.startswith("[station] - home absorb SKIPPED - stale=1") for line in self.lines))
        self.assertTrue(any(line.startswith("[station] - home absorb FAILED data/validation") for line in self.lines))
        self.assertTrue(any(line.startswith("[station] - home absorb SKIPPED data/validation noKey=1")
                            for line in self.lines))

    def test_a_drop_in_the_older_single_file_format_is_still_taken_in(self):
        put(self.home_out, "sources/movoto/nyc/new-listings.json", snapshot(NOW, 2))
        folder = self.stations / "home"
        folder.mkdir(parents=True)
        files = {"sources/movoto/nyc/new-listings.json": json.dumps(snapshot(NOW, 2)).encode(),
                 station.RESTS: json.dumps({"station": "home", "rests": {}}).encode()}
        (folder / station.DROP).write_bytes(station.seal(station.pack(files), KEY))
        put(folder, station.HEARTBEAT, {"station": "home", "schema": 1, "deliveredAt": NOW.isoformat()})
        self.assertEqual(list(self.absorb()), ["home"])
        self.assertEqual(station.skipped("github", self.gh, NOW), set(feed.PROVIDERS))


@unittest.skipUnless(HAS_GPG, "gpg not installed")
class ExportTests(unittest.TestCase):
    """GitHub's own cool-downs (its standby reads, the pipeline's sold reading, its backfill) travel to the station."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.gh, self.folder = self.base / "github", self.base / "data" / "stations" / "github"
        until = (NOW + timedelta(hours=12)).isoformat()
        put(self.gh, "chicago/harvest-state.json", {"publishers": {
            "trulia:sold": {"coolUntil": until, "blocks": 1, "lastError": "HTTP 403 https://example.test/x"},
            "weichert": {"coolUntil": (NOW - timedelta(hours=1)).isoformat(), "blocks": 1}},
            "backfill": {"pace": {"everyhome": {"restUntil": until, "strikes": 1}}}})
        self.until = until

    def test_only_active_rests_are_sealed_and_an_unchanged_file_is_not_rewritten(self):
        self.assertTrue(station.export_rests(self.gh, self.folder, KEY, NOW))
        first = (self.folder / station.DROP).read_bytes()
        self.assertEqual(sorted(p.name for p in self.folder.iterdir()), [station.DROP])
        self.assertEqual(station.check_folder(self.folder, "github"), [])
        doc = json.loads(station.unpack(station.unseal(first, KEY))[station.RESTS])
        self.assertEqual(doc["rests"], {"chicago": {"trulia:sold": {"coolUntil": self.until, "blocks": 1}}})
        self.assertNotIn("lastError", json.dumps(doc))
        self.assertFalse(station.export_rests(self.gh, self.folder, KEY, NOW))
        self.assertEqual((self.folder / station.DROP).read_bytes(), first)

    def test_the_station_takes_githubs_rests_so_its_backfill_rests_too(self):
        station.export_rests(self.gh, self.folder, KEY, NOW)
        (self.base / "repo").mkdir()
        job = station.Job("home", self.base / "work", self.base / "repo", transport="http",
                          log_to=open(os.devnull, "w"))
        self.addCleanup(job.log_to.close)
        job.worktree = self.base / "data"
        self.assertEqual(job.take_in_hosted(KEY, NOW), 2)
        state = json.loads((job.output / "chicago" / "harvest-state.json").read_text())
        self.assertEqual(state["publishers"]["trulia:sold"]["coolUntil"], self.until)
        self.assertIn("github", state["publishers"]["trulia:sold"]["restedFor"])
        self.assertTrue(feed.pace_resting(state["backfill"]["pace"], "everyhome", NOW))
        # the station's search reading keeps its own slot (as within one station); its backfill of trulia rests
        self.assertIn("trulia", feed.rotation("chicago", state["publishers"], NOW))

    def test_a_station_coming_back_leaves_alone_what_github_read_lately(self):
        hour = timedelta(hours=1)
        mine = (NOW - 30 * timedelta(minutes=1)).isoformat()   # home's own light read, copied into GitHub's record
        put(self.gh, "nyc/harvest-state.json", {"publishers": {
            "weichert": {"lastAttemptAt": (NOW - hour).isoformat()},                 # GitHub stood in an hour ago
            "urban": {"lightAt": mine},
            "atproperties": {"lastAttemptAt": (NOW - 6 * hour).isoformat()},        # too long ago to matter
            "trulia:sold": {"lastAttemptAt": (NOW - hour).isoformat()}}})           # sold reading: never counted
        station.export_rests(self.gh, self.folder, KEY, NOW)
        doc = json.loads(station.unpack(station.unseal((self.folder / station.DROP).read_bytes(), KEY))[station.RESTS])
        self.assertEqual(sorted(doc["reads"]["nyc"]), ["urban", "weichert"])
        self.assertEqual(station.check_folder(self.folder, "github"), [])
        (self.base / "repo").mkdir()
        job = station.Job("home", self.base / "work", self.base / "repo", transport="patchright",
                          log_to=open(os.devnull, "w"))
        self.addCleanup(job.log_to.close)
        job.worktree = self.base / "data"
        put(job.output, "nyc/harvest-state.json", {"publishers": {
            "weichert": {"lastAttemptAt": (NOW - 9 * hour).isoformat()}, "urban": {"lightAt": mine}}})
        job.take_in_hosted(KEY, NOW)
        self.assertEqual(station.skipped("home", job.output, NOW, "patchright"), {("nyc", "weichert")})
        self.assertEqual(station.skipped("home", job.output, NOW + 3 * hour, "patchright"), set())  # 4 h after
        (self.folder / station.DROP).unlink()   # no drop next time: the last run's list does not carry over
        job.take_in_hosted(KEY, NOW)
        self.assertFalse((job.output / station.RECENT).exists())
        self.assertEqual(station.skipped("home", job.output, NOW, "patchright"), set())

    def test_github_takes_its_own_exported_rests_back(self):
        station.export_rests(self.gh, self.folder, KEY, NOW)
        fresh = self.base / "next-run"
        station.absorb(self.folder.parent, fresh, NOW, KEY, log=lambda _: None)
        state = json.loads((fresh / "chicago" / "harvest-state.json").read_text())
        self.assertEqual(state["publishers"]["trulia:sold"]["coolUntil"], self.until)


@unittest.skipUnless(HAS_GPG, "gpg not installed")
class GuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name) / "home"
        Folder.deliver(self.folder, {station.RESTS: b"{}", "sources/movoto/nyc/new-listings.json": b"{}"})
        self.beat = {"station": "home", "schema": 2, "deliveredAt": NOW.isoformat(), "places": 3, "snapshots": 3,
                     "rests": 0}
        put(self.folder, station.HEARTBEAT, self.beat)

    def test_a_good_folder_passes(self):
        self.assertEqual(station.check_folder(self.folder, "home"), [])

    def test_extra_files_plain_parts_and_talkative_heartbeats_fail(self):
        put(self.folder, "sources/movoto/nyc/new-listings.json", snapshot(NOW))
        self.assertTrue(station.check_folder(self.folder, "home"))
        shutil.rmtree(self.folder / "sources")
        (self.folder / "movoto-nyc.gpg").write_bytes(station.seal(b"x", KEY))   # a name that is not a keyed hash
        self.assertTrue(station.check_folder(self.folder, "home"))
        (self.folder / "movoto-nyc.gpg").unlink()
        part = next(self.folder.glob("*.gpg"))
        part.write_bytes(station.pack({station.RESTS: b"{}"}))
        self.assertTrue(any("not encrypted" in p for p in station.check_folder(self.folder, "home")))
        part.write_bytes(station.seal(b"x", KEY))
        for extra in ({"site": "movoto"}, {"lastError": "https://example.test/blocked"},
                      {"description": "A made-up description."}):
            put(self.folder, station.HEARTBEAT, {**self.beat, **extra})
            self.assertTrue(station.check_folder(self.folder, "home"), extra)
        put(self.folder, station.HEARTBEAT, {**self.beat, "station": "github"})
        self.assertTrue(station.check_folder(self.folder, "home"))

    def test_githubs_folder_holds_its_sealed_rests_only(self):
        gh = Path(self.tmp.name) / "github"
        gh.mkdir()
        (gh / station.DROP).write_bytes(station.seal(b"x", KEY))
        self.assertEqual(station.check_folder(gh, "github"), [])
        shutil.copy(next(self.folder.glob("*.gpg")), gh)
        self.assertTrue(station.check_folder(gh, "github"))

    def test_a_held_photo_fails_through_the_pipelines_own_guard(self):
        (self.folder / "p01.jpg").write_bytes(b"\xff\xd8\xff" + b"0" * 100)
        problems = station.check_folder(self.folder, "home")
        self.assertTrue(any("image outside a crops folder" in p for p in problems))


@unittest.skipUnless(HAS_GPG, "gpg not installed")
class JobTests(unittest.TestCase):
    """A station's delivery against a local bare repository standing in for GitHub (no network)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.remote, self.repo, self.work, self.other = base / "remote.git", base / "repo", base / "work", base / "other"
        git = lambda *a, cwd=base: subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True)
        git("init", "--quiet", "--bare", str(self.remote))
        git("clone", "--quiet", str(self.remote), str(self.repo))
        for args in (("checkout", "--quiet", "-b", "data"),):
            git(*args, cwd=self.repo)
        (self.repo / "listing-seed").mkdir()
        (self.repo / "listing-seed" / "nyc.json").write_text("{}")
        (self.repo / "stations" / "home").mkdir(parents=True)
        (self.repo / "stations" / "home" / station.DROP).write_bytes(b"\x8c an older single-file drop")
        git("add", "-A", cwd=self.repo)
        git("-c", "user.name=t", "-c", "user.email=t@example.test", "commit", "--quiet", "-m", "seed", cwd=self.repo)
        git("push", "--quiet", "origin", "data", cwd=self.repo)
        git("clone", "--quiet", "--branch", "data", str(self.remote), str(self.other))
        self.git = git
        put(self.work / "output", "sources/movoto/nyc/new-listings.json", snapshot(NOW))
        put(self.work / "output", "sources/weichert/nyc/new-listings.json", snapshot(NOW, 2, "weichert"))

    def job(self, dry_run=False):
        job = station.Job("home", self.work, self.repo, dry_run=dry_run, transport="http",
                          log_to=open(os.devnull, "w"))
        job._transport, job._python = "patchright", station.sys.executable   # as if the browser driver were found
        self.addCleanup(job.log_to.close)
        return job

    def remote_files(self):
        out = subprocess.run(["git", "ls-tree", "-r", "data"], cwd=self.remote, capture_output=True,
                             text=True, check=True).stdout
        return {line.split("\t")[1]: line.split()[2] for line in out.splitlines()}

    def parts(self):
        return {p: b for p, b in self.remote_files().items() if p.startswith("stations/home/") and p.endswith(".gpg")}

    def test_delivery_is_an_ordinary_commit_and_retries_after_a_rejected_push(self):
        job = self.job()
        real_push = job.git

        def racing_git(*args, **kw):
            # another writer (the pipeline) pushes between our fetch and our first push
            if args[:1] == ("push",) and not getattr(racing_git, "raced", False):
                racing_git.raced = True
                (self.other / "listing-seed" / "nyc.json").write_text('{"changed": 1}')
                self.git("-c", "user.name=t", "-c", "user.email=t@example.test", "commit", "--quiet", "-am", "pipeline",
                         cwd=self.other)
                self.git("push", "--quiet", "origin", "data", cwd=self.other)
            return real_push(*args, **kw)

        with patch.object(job, "git", side_effect=racing_git), patch.object(station.time, "sleep"):
            self.assertTrue(job.deliver(NOW, KEY))
        files = self.remote_files()
        self.assertIn("listing-seed/nyc.json", files)
        self.assertIn("stations/home/heartbeat.json", files)
        self.assertNotIn("stations/home/drop.tgz.gpg", files)   # the older single file is gone
        names = [p.split("/")[-1] for p in self.parts()]
        self.assertEqual(len(names), 3)   # two snapshots and the state
        self.assertTrue(all(station.UNIT.fullmatch(n) for n in names))
        log = subprocess.run(["git", "log", "--format=%s", "data"], cwd=self.remote, capture_output=True, text=True,
                             check=True).stdout.split("\n")
        self.assertEqual(log[:3], [f"Station home {NOW:%Y-%m-%dT%H:%MZ}", "pipeline", "seed"])   # nothing rewritten
        self.assertIn("lastDeliveredAt", job.state())

    def test_dry_run_commits_locally_and_pushes_nothing(self):
        job = self.job(dry_run=True)
        self.assertTrue(job.deliver(NOW, KEY))
        self.assertEqual(sorted(self.remote_files()), ["listing-seed/nyc.json", "stations/home/drop.tgz.gpg"])
        self.assertNotIn("lastDeliveredAt", job.state())

    def test_only_changed_parts_are_rewritten(self):
        job = self.job()
        job.deliver(NOW, KEY)
        first = self.parts()
        job.deliver(NOW + timedelta(hours=8), KEY)
        self.assertEqual(self.parts(), first)   # nothing changed: only the heartbeat moves
        put(self.work / "output", "sources/weichert/nyc/new-listings.json", snapshot(NOW + timedelta(hours=9), 3,
                                                                                     "weichert"))
        job.deliver(NOW + timedelta(hours=16), KEY)
        changed = {p for p, b in self.parts().items() if first.get(p) != b}
        self.assertEqual(changed, {"stations/home/" + station.unit_name("sources/weichert/nyc/new-listings.json", KEY)})

    def test_backfill_parts_hold_new_pages_and_leave_after_a_week(self):
        job = self.job()
        put(job.output, f"nyc/{feed.BACKFILL_FILE}", {"pages": {"u1": {"provider": "movoto",
                                                                        "readAt": NOW.isoformat()}}})
        job.deliver(NOW, KEY)
        part = "backfill/nyc/" + f"{NOW:%Y%m%dT%H%M}.json"
        name = "stations/home/" + station.unit_name(part, KEY)
        self.assertIn(name, self.parts())
        job.deliver(NOW + timedelta(hours=8), KEY)   # no new page: no new part, the earlier one stays
        self.assertEqual(sum("backfill" in p for p in job.state()["units"]), 1)
        self.assertIn(name, self.parts())
        job.deliver(NOW + timedelta(days=station.BACKFILL_KEEP_DAYS, hours=1), KEY)
        self.assertNotIn(name, self.parts())

    def test_working_folder_inside_the_repository_or_the_hosted_station_is_refused(self):
        with self.assertRaises(ValueError):
            station.Job("home", self.repo / "work", self.repo)
        with self.assertRaises(ValueError):
            station.Job("github", self.work, self.repo)

    def test_no_key_means_no_reading(self):
        job = self.job()
        with patch.dict(os.environ, {"REALIST_CACHE_KEY": "", "REALIST_STATION_KEY": ""}), patch.object(Path, "home", lambda: self.work), \
                patch.object(job, "harvest") as harvest:
            self.assertFalse(job.once())
        harvest.assert_not_called()

    def test_the_working_folder_is_the_owners_only(self):
        job = station.Job("home", self.work.parent / "fresh-work", self.repo, transport="http")
        self.assertEqual(Path(job.workdir).stat().st_mode & 0o077, 0)   # its output holds publishers' text


class TransportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        (self.base / "repo").mkdir()
        for name, code in (("good", 0), ("bad", 1)):
            path = self.base / name
            path.write_text(f"#!/bin/sh\nexit {code}\n")
            path.chmod(0o755)

    def test_the_browser_python_is_found_in_order_and_only_if_it_imports_the_driver(self):
        with patch.object(Path, "home", lambda: self.base / "nohome"), \
                patch.object(station.sys, "executable", str(self.base / "bad")):
            with patch.dict(os.environ, {"REALIST_STATION_PYTHON": str(self.base / "good")}):
                self.assertEqual(station.browser_python(), str(self.base / "good"))
            with patch.dict(os.environ, {"REALIST_STATION_PYTHON": str(self.base / "bad")}):
                self.assertIsNone(station.browser_python())
                self.assertEqual(station.default_transport(), "http")
                venv = self.base / "work" / "venv" / "bin"
                venv.mkdir(parents=True)
                shutil.copy(self.base / "good", venv / "python")
                self.assertEqual(station.browser_python(self.base / "work"), str(venv / "python"))

    def test_the_harvest_runs_the_browser_like_github_does(self):
        job = station.Job("home", self.base / "work", self.base / "repo", transport="patchright")
        with patch.object(station, "browser_python", return_value=str(self.base / "good")), \
                patch.dict(os.environ, {"REALIST_LISTING_HEADLESS": ""}):
            with patch.object(station.shutil, "which", return_value="/usr/bin/xvfb-run"):
                cmd, env, _ = job.harvest_command()
            self.assertEqual(cmd[:3], ["xvfb-run", "-a", str(self.base / "good")])
            self.assertEqual((env["REALIST_LISTING_HEADLESS"], env["REALIST_LISTING_TRANSPORT"]), ("0", "patchright"))
            self.assertIn(station.BACKFILL, cmd)
            self.assertNotIn("REALIST_CACHE_KEY", env)
            with patch.object(station.shutil, "which", return_value=None):
                cmd, env, _ = job.harvest_command()
            self.assertEqual((cmd[0], env["REALIST_LISTING_HEADLESS"]), (str(self.base / "good"), "1"))

    def test_asking_for_the_browser_without_it_fails_and_plain_http_never_looks(self):
        with patch.object(station, "browser_python", return_value=None):
            with self.assertRaises(RuntimeError):
                station.Job("home", self.base / "w1", self.base / "repo", transport="patchright").transport
        with patch.object(station, "browser_python", side_effect=AssertionError("looked")):
            job = station.Job("home", self.base / "w2", self.base / "repo", transport="http")
            self.assertEqual((job.transport, job.python), ("http", station.sys.executable))


if __name__ == "__main__":
    unittest.main()
