"""Listing source status (engine/source_status.py): who is up, down or paused, the public check, and the flag CLI.
Every fixture here is hand-made."""
import contextlib
import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from engine import source_status as ss
from engine.listing_watch import keyed_code
from engine.live_listings import note_failure, note_success
from engine.listing_sources.pages import Blocked

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
KEY = {"REALIST_CACHE_KEY": "test-only-key", "REALIST_LISTING_TRANSPORT": "patchright"}


def write_state(root, city, publishers):
    path = Path(root) / city / "harvest-state.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"updatedAt": "2026-12-02T00:00:00+00:00", "publishers": publishers}))


def rows(doc, city="philadelphia"):
    return {(r["code"], r["kind"]): r for r in doc["sources"] if r["city"] == city}


class BuildTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.root = Path(self.dir.name)
        self.env = patch.dict(os.environ, KEY)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.addCleanup(self.dir.cleanup)
        # these tests count rows: leave out Norfolk's paused site (test_a_paused_site_shows_as_paused_in_its_place)
        from engine import live_listings
        self.paused = patch.dict(live_listings.PAUSED, {k: v for k, v in live_listings.PAUSED.items() if k != "crush"},
                                 clear=True)
        self.paused.start()
        self.addCleanup(self.paused.stop)

    def build(self, health=(), city="philadelphia"):
        return rows(ss.build(self.root, health, NOW), city)

    def test_up_cooling_failing_and_a_blip(self):
        write_state(self.root, "philadelphia", {
            "movoto": {"lastSuccessAt": "2026-12-02T01:00:00+00:00", "failures": 0},
            "weichert": {"failures": 1, "blocks": 1, "coolUntil": "2026-12-03T00:00:00+00:00",
                         "failingSince": "2026-12-01T12:00:00+00:00", "lastSuccessAt": "2026-11-30T12:00:00+00:00"},
            "everyhome": {"failures": 3, "failingSince": "2026-11-29T00:00:00+00:00"},
            "northrop": {"failures": 2, "failingSince": "2026-12-01T00:00:00+00:00",
                         "lastSuccessAt": "2026-11-30T00:00:00+00:00"},
        })
        got = self.build()
        up = got[(keyed_code("movoto"), "for_sale")]
        self.assertEqual((up["status"], up["reason"], up["lastGood"]), ("up", None, "2026-12-02T01:00:00+00:00"))
        cool = got[(keyed_code("weichert"), "for_sale")]
        self.assertEqual((cool["status"], cool["reason"], cool["since"], cool["retryAfter"]),
                         ("down", "refused", "2026-12-01T12:00:00+00:00", "2026-12-03T00:00:00+00:00"))
        failing = got[(keyed_code("everyhome"), "for_sale")]
        self.assertEqual((failing["status"], failing["reason"], failing["since"], failing["lastGood"]),
                         ("down", "failing", "2026-11-29T00:00:00+00:00", None))
        self.assertEqual(got[(keyed_code("northrop"), "for_sale")]["status"], "up")   # two failures: a blip
        self.assertNotIn((keyed_code("atproperties"), "for_sale"), got)              # never tried: left out

    def test_refused_stays_down_until_a_good_read_after_the_wait(self):
        write_state(self.root, "philadelphia", {"movoto": {"failures": 1, "blocks": 1,
                                                           "coolUntil": "2026-12-02T06:00:00+00:00"}})
        row = self.build()[(keyed_code("movoto"), "for_sale")]
        self.assertEqual((row["status"], row["reason"], row["retryAfter"]), ("down", "refused", None))

    def test_each_city_has_its_own_row(self):
        write_state(self.root, "philadelphia", {"weichert": {"failures": 4}})
        write_state(self.root, "nyc", {"weichert": {"lastSuccessAt": "2026-12-02T03:00:00+00:00"}})
        health = {"sources": [
            {"source": "AAAA", "city": "chicago", "mode": "rent", "lastOutcome": "failed", "coolUntil": None,
             "lastRead": "2026-12-02T09:00:00+00:00", "lastClean": "2026-12-01T09:00:00+00:00"},
            {"source": "AAAA", "city": "nyc", "mode": "rent", "lastOutcome": "clean", "coolUntil": None,
             "lastRead": "2026-12-02T09:00:00+00:00", "lastClean": "2026-12-02T09:00:00+00:00"},
            {"source": "AAAA", "city": "Not A City", "mode": "rent", "lastOutcome": "failed"}]}
        doc = ss.build(self.root, [health], NOW)
        phl, nyc, chi = (rows(doc, c) for c in ("philadelphia", "nyc", "chicago"))
        code = keyed_code("weichert")
        self.assertEqual((phl[(code, "for_sale")]["status"], phl[(code, "for_sale")]["reason"],
                          phl[(code, "for_sale")]["lastGood"]), ("down", "failing", None))
        self.assertEqual((nyc[(code, "for_sale")]["status"], nyc[(code, "for_sale")]["lastGood"]),
                         ("up", "2026-12-02T03:00:00+00:00"))
        self.assertNotIn((code, "for_sale"), chi)                         # never tried there: left out
        self.assertEqual((chi[("AAAA", "rent")]["status"], nyc[("AAAA", "rent")]["status"]), ("down", "up"))
        self.assertEqual({r["city"] for r in doc["sources"]}, {"philadelphia", "nyc", "chicago"})
        self.assertEqual([r["city"] for r in doc["sources"]][:1], ["philadelphia"])   # cities in site order
        self.assertEqual(ss.problems(json.dumps(doc)), [])

    def test_a_source_that_never_yielded_for_a_place_is_left_out(self):
        # tried, read without an error, but never a listing for this place: not this place's source
        write_state(self.root, "philadelphia", {
            "movoto": {"lastAttemptAt": "2026-12-02T01:00:00+00:00", "lastMode": "for_sale"},
            "weichert": {"lastAttemptAt": "2026-12-02T01:00:00+00:00", "lastSuccessAt": "2026-12-02T01:00:00+00:00",
                         "lastRows": 6}})
        got = self.build()
        self.assertNotIn((keyed_code("movoto"), "for_sale"), got)
        self.assertEqual(got[(keyed_code("weichert"), "for_sale")]["status"], "up")
        # once it fails three times it shows as down (a source gone quiet is not hidden)
        write_state(self.root, "philadelphia", {"movoto": {"lastAttemptAt": "2026-12-02T01:00:00+00:00", "failures": 3}})
        self.assertEqual(self.build()[(keyed_code("movoto"), "for_sale")]["status"], "down")

    def test_paused_is_not_down(self):
        write_state(self.root, "philadelphia", {"trulia": {"failures": 9, "blocks": 9}})
        with patch.dict(os.environ, {"REALIST_LISTING_TRANSPORT": "http"}):   # trulia is paused on plain HTTP
            got = self.build()
        for kind in ("for_sale", "sold"):
            self.assertEqual(got[(keyed_code("trulia"), kind)]["status"], "paused")
            self.assertIsNone(got[(keyed_code("trulia"), kind)]["reason"])
        self.assertNotIn((keyed_code("trulia"), "rent"), got)   # rentals are no longer harvested

    def test_a_retired_rental_harvest_slot_is_not_shown(self):
        # an old cache still holds the rental harvest's slot, refused and cooling: it is not listed, so never "down"
        write_state(self.root, "philadelphia", {"trulia": {"lastSuccessAt": "2026-12-01T00:00:00+00:00"},
                                                "trulia:rent": {"failures": 5, "blocks": 2,
                                                                "coolUntil": "2026-12-09T00:00:00+00:00"}})
        with patch.dict(os.environ, {"REALIST_LISTING_TRANSPORT": "patchright"}):
            got = self.build()
        self.assertEqual(got[(keyed_code("trulia"), "for_sale")]["status"], "up")
        self.assertNotIn((keyed_code("trulia"), "rent"), got)

    def test_one_source_one_code_across_kinds_and_readers(self):
        write_state(self.root, "philadelphia", {
            "trulia": {"lastSuccessAt": "2026-12-01T00:00:00+00:00"},
            "trulia:sold": {"lastSuccessAt": "2026-12-01T16:00:00+00:00"},
            "coldwell_banker": {"lastSuccessAt": "2026-12-01T00:00:00+00:00"},
        })
        health = {"sources": [{"source": keyed_code("coldwell_banker"), "city": "philadelphia", "mode": "rent",
                               "lastOutcome": "refused", "lastRead": "2026-12-02T09:00:00+00:00",
                               "lastClean": "2026-11-30T09:00:00+00:00", "coolUntil": "2026-12-02T21:00:00+00:00",
                               "cleanDays7": 3, "warnings": []}]}
        got = self.build([health])
        trulia = keyed_code("trulia")
        self.assertEqual({got[(trulia, "for_sale")]["code"], got[(trulia, "sold")]["code"]}, {trulia})
        cb = keyed_code("coldwell_banker")
        self.assertEqual(got[(cb, "for_sale")]["status"], "up")
        rent = got[(cb, "rent")]
        self.assertEqual((rent["status"], rent["reason"], rent["since"], rent["retryAfter"]),
                         ("down", "refused", "2026-12-02T09:00:00+00:00", "2026-12-02T21:00:00+00:00"))

    def test_same_code_without_the_key_too(self):
        write_state(self.root, "philadelphia", {"trulia": {"lastSuccessAt": "2026-12-01T00:00:00+00:00"},
                                                "trulia:rent": {"failures": 5}})
        with patch.dict(os.environ, {"REALIST_CACHE_KEY": ""}):
            got = ss.build(self.root, (), NOW)["sources"]
        codes = {r["code"] for r in got}
        self.assertEqual(len(codes), 1)
        self.assertTrue(codes.pop().islower())   # never matched with the watcher's upper-case local codes

    def test_rentals_refused_failed_stale_and_fine(self):
        def entry(code, **fields):
            return {"source": code, "city": "philadelphia", "mode": "rent", "cleanDays7": 0, "warnings": [],
                    "coolUntil": None, "lastOutcome": "partial", "lastRead": "2026-12-02T09:00:00+00:00", **fields}
        health = {"sources": [
            entry("AAAA", lastOutcome="refused", lastClean="2026-12-01T09:00:00+00:00"),
            entry("BBBB", lastOutcome="failed", lastClean="2026-12-01T09:00:00+00:00"),
            entry("CCCC", lastClean="2026-11-24T09:00:00+00:00", firstRead="2026-10-01T09:00:00+00:00"),
            entry("DDDD", lastClean="2026-11-27T09:00:00+00:00"),
            entry("EEEE", lastClean=None, firstRead="2026-11-20T09:00:00+00:00"),
            entry("FFFF", lastClean=None, firstRead="2026-11-30T09:00:00+00:00"),   # new: not a week yet
            entry("GGGG", lastClean=None),                                         # older file, no firstRead
        ]}
        got = rows(ss.build(None, [health], NOW))
        self.assertEqual(got[("AAAA", "rent")]["reason"], "refused")
        self.assertEqual(got[("BBBB", "rent")]["reason"], "failing")
        stale = got[("CCCC", "rent")]
        self.assertEqual((stale["status"], stale["reason"], stale["since"], stale["lastGood"]),
                         ("down", "no recent read", "2026-12-01T09:00:00+00:00", "2026-11-24T09:00:00+00:00"))
        self.assertEqual(got[("DDDD", "rent")]["status"], "up")
        self.assertEqual(got[("EEEE", "rent")]["reason"], "no recent read")
        self.assertEqual(got[("FFFF", "rent")]["status"], "up")
        self.assertEqual(got[("GGGG", "rent")]["status"], "up")

    def test_a_paused_site_shows_as_paused_in_its_place(self):
        self.paused.stop()
        got = self.build(city="norfolk")
        self.assertEqual(got[(keyed_code("crush"), "for_sale")]["status"], "paused")
        self.paused.start()

    def test_no_health_file_and_no_listings(self):
        write_state(self.root, "philadelphia", {"movoto": {"lastSuccessAt": "2026-12-01T00:00:00+00:00"}})
        out = self.root / "out" / "listing-sources.json"
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(ss.main(["build", "--listings", str(self.root), "--health",
                                      str(self.root / "missing.json"), "--out", str(out)]), 0)
        doc = json.loads(out.read_text())
        self.assertEqual([r["status"] for r in doc["sources"]], ["up"])
        self.assertEqual(ss.problems(out.read_text()), [])
        self.assertEqual(ss.build(None, (), NOW)["sources"], [])
        self.assertEqual(ss.build(self.root / "nothing-here", (), NOW)["sources"], [])


class NewTest(unittest.TestCase):
    """`new`: down now and not down in the previous status."""
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.root = Path(self.dir.name)

    @staticmethod
    def health(when, city="philadelphia", **outcomes):
        return {"generatedAt": when, "sources": [
            {"source": code, "city": city, "mode": "rent", "lastOutcome": outcome, "coolUntil": None,
             "lastRead": when, "lastClean": "2026-11-30T09:00:00+00:00", "cleanDays7": 2, "warnings": []}
            for code, outcome in outcomes.items()]}

    def status(self, previous=None, **outcomes):
        return {r["code"]: r for r in ss.build(None, [self.health("2026-12-02T09:00:00+00:00", **outcomes)], NOW,
                                               previous)["sources"]}

    def test_new_versus_ongoing(self):
        before = ss.build(None, [self.health("2026-12-01T09:00:00+00:00", AAAA="failed", BBBB="clean")], NOW)
        now = self.status(before, AAAA="failed", BBBB="failed", CCCC="clean")
        self.assertEqual((now["AAAA"]["new"], now["BBBB"]["new"], now["CCCC"]["new"]), (False, True, False))

    def test_new_is_per_city(self):
        before = ss.build(None, [self.health("2026-12-01T09:00:00+00:00", AAAA="failed")], NOW)   # Philadelphia
        now = ss.build(None, [self.health("2026-12-02T09:00:00+00:00", AAAA="failed"),
                              self.health("2026-12-02T09:00:00+00:00", "nyc", AAAA="failed")], NOW, before)
        self.assertEqual({r["city"]: r["new"] for r in now["sources"]}, {"philadelphia": False, "nyc": True})

    # The file the live site serves before the first deploy with cities: one entry per source and kind, no city.
    OLD = {"generatedAt": "2026-12-01T12:00:00+00:00", "noCleanReadDays": 7, "sources": [
        {"code": "AAAA", "kind": "rent", "status": "down", "reason": "failing", "since": None, "lastGood": None,
         "retryAfter": None, "new": True},
        {"code": "AAAA", "kind": "for_sale", "status": "down", "reason": "failing", "since": None, "lastGood": None,
         "retryAfter": None, "new": False},
        {"code": "BBBB", "kind": "rent", "status": "up", "reason": None, "since": None, "lastGood": None,
         "retryAfter": None, "new": False}]}

    def test_an_older_format_previous_carries_over_to_every_city(self):
        now = ss.build(None, [self.health("2026-12-02T09:00:00+00:00", AAAA="failed", BBBB="failed"),
                              self.health("2026-12-02T09:00:00+00:00", "nyc", AAAA="refused", CCCC="failed")],
                       NOW, ss.previous_status(self.OLD))
        got = {(r["code"], r["city"]): r["new"] for r in now["sources"]}
        self.assertEqual(got, {("AAAA", "philadelphia"): False, ("AAAA", "nyc"): False,   # down before: not new
                               ("BBBB", "philadelphia"): True, ("CCCC", "nyc"): True})
        # and the next build, from the new-format file, carries on per city
        later = ss.build(None, [self.health("2026-12-03T09:00:00+00:00", AAAA="failed", BBBB="failed"),
                                self.health("2026-12-03T09:00:00+00:00", "nyc", AAAA="failed", CCCC="failed")],
                         NOW, now)
        self.assertFalse(any(r["new"] for r in later["sources"]))

    def test_no_previous_means_every_down_is_new(self):
        now = self.status(None, AAAA="failed", BBBB="clean")
        self.assertEqual((now["AAAA"]["new"], now["BBBB"]["new"]), (True, False))
        self.assertTrue(self.status({"not": "a status"}, AAAA="failed")["AAAA"]["new"])

    def test_recovered_then_down_again_is_new_again(self):
        first = ss.build(None, [self.health("2026-11-30T09:00:00+00:00", AAAA="failed")], NOW)
        recovered = ss.build(None, [self.health("2026-12-01T09:00:00+00:00", AAAA="clean")], NOW, first)
        again = self.status(recovered, AAAA="refused")
        self.assertEqual(again["AAAA"]["new"], True)

    def test_a_health_file_as_previous_is_judged_as_of_its_own_date(self):
        old = self.health("2026-12-01T09:00:00+00:00", AAAA="failed", BBBB="clean")
        previous = ss.previous_status(old)
        self.assertEqual({r["code"]: r["status"] for r in previous["sources"]}, {"AAAA": "down", "BBBB": "up"})
        now = self.status(previous, AAAA="failed", BBBB="failed")
        self.assertEqual((now["AAAA"]["new"], now["BBBB"]["new"]), (False, True))

    def test_cli_previous_file_missing_file_and_unreachable_url(self):
        before, health, out = self.root / "before.json", self.root / "health.json", self.root / "out.json"
        before.write_text(json.dumps(self.health("2026-12-01T09:00:00+00:00", AAAA="failed")))
        health.write_text(json.dumps(self.health("2026-12-02T09:00:00+00:00", AAAA="failed", BBBB="failed")))

        def built(*previous):
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(ss.main(["build", "--health", str(health), *previous, "--out", str(out)]), 0)
            self.assertEqual(ss.problems(out.read_text()), [])
            return {r["code"]: r["new"] for r in json.loads(out.read_text())["sources"]}
        self.assertEqual(built("--previous", str(before)), {"AAAA": False, "BBBB": True})
        before.write_text(json.dumps(self.OLD))   # the live file in the older format (no city)
        self.assertEqual(built("--previous", str(before)), {"AAAA": False, "BBBB": True})
        self.assertEqual(built("--previous", str(self.root / "missing.json")), {"AAAA": True, "BBBB": True})
        self.assertEqual(built(), {"AAAA": True, "BBBB": True})
        with patch("urllib.request.urlopen", side_effect=OSError("offline")), patch("time.sleep"):
            self.assertEqual(built("--previous", "https://example.org/site/data/listing-sources.json"),
                             {"AAAA": True, "BBBB": True})


class FailingSinceTest(unittest.TestCase):
    def test_first_failure_of_a_streak_is_kept_and_a_good_read_clears_it(self):
        record = {}
        note_failure(record, datetime(2026, 12, 1, tzinfo=timezone.utc), ValueError("x"))
        note_failure(record, datetime(2026, 12, 2, tzinfo=timezone.utc), Blocked("403"))
        self.assertEqual(record["failingSince"], "2026-12-01T00:00:00+00:00")
        note_success(record, datetime(2026, 12, 3, tzinfo=timezone.utc), 5)
        self.assertIsNone(record["failingSince"])


class PublicCheckTest(unittest.TestCase):
    def doc(self, **row):
        base = {"code": "K3F2", "kind": "rent", "city": "nyc", "status": "down", "reason": "refused",
                "since": "2026-12-02T09:00:00+00:00", "lastGood": None, "retryAfter": None, "new": True}
        return json.dumps({"generatedAt": "2026-12-02T12:00:00+00:00", "noCleanReadDays": 7,
                           "sources": [{**base, **row}]})

    def test_clean_file_passes(self):
        self.assertEqual(ss.problems(self.doc()), [])

    def test_names_links_and_odd_shapes_fail(self):
        self.assertTrue(ss.problems(self.doc(code="zillow")))
        self.assertTrue(ss.problems(self.doc(reason="Zillow said no")))
        self.assertTrue(ss.problems(self.doc(lastGood="https://example.org")))
        self.assertTrue(ss.problems(self.doc(kind="lofts")))
        self.assertTrue(ss.problems(self.doc(note="anything")))
        self.assertTrue(ss.problems(self.doc(city="atlantis")))
        self.assertTrue(ss.problems(self.doc(city=None)))
        self.assertEqual(ss.problems(self.doc(city="san-francisco")), [])
        self.assertTrue(ss.problems(self.doc(since="yesterday")))
        self.assertTrue(ss.problems(self.doc(new="yes")))
        self.assertTrue(ss.problems(self.doc(status="up", reason=None, new=True)))   # only a down source is new
        self.assertEqual(ss.problems(self.doc(status="up", reason=None, since=None, new=False)), [])
        self.assertTrue(ss.problems("not json"))

    def test_check_command(self):
        with tempfile.TemporaryDirectory() as folder:
            good, bad = Path(folder) / "good.json", Path(folder) / "bad.json"
            good.write_text(self.doc())
            bad.write_text(self.doc(code="remax"))
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(ss.main(["check", str(good)]), 0)
                self.assertEqual(ss.main(["check", str(good), str(bad)]), 1)


class DownTest(unittest.TestCase):
    DOC = {"generatedAt": "2026-12-02T12:00:00+00:00", "sources": [
        {"code": "K3F2", "kind": "rent", "city": "nyc", "status": "down", "reason": "refused",
         "since": "2026-12-02T09:00:00+00:00",
         "lastGood": "2026-11-30T09:00:00+00:00", "retryAfter": "2026-12-03T09:00:00+00:00", "new": True},
        {"code": "QX7M", "kind": "for_sale", "city": "chicago", "status": "down", "reason": "failing", "since": None,
         "lastGood": None, "retryAfter": None, "new": False},
        {"code": "M2PA", "kind": "for_sale", "city": "nyc", "status": "up", "reason": None, "since": None,
         "lastGood": "2026-12-02T01:00:00+00:00", "retryAfter": None, "new": False},
        {"code": "T9LB", "kind": "sold", "city": "philadelphia", "status": "paused", "reason": None, "since": None, "lastGood": None,
         "retryAfter": None, "new": False}]}

    def run_down(self, doc, *extra):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "listing-sources.json"
            path.write_text(json.dumps(doc))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = ss.main(["down", str(path), *extra])
        return code, out.getvalue()

    def test_newly_down_fails_and_still_down_only_warns(self):
        code, out = self.run_down(self.DOC)
        self.assertEqual(code, 1)
        errors = [line for line in out.splitlines() if line.startswith("::error")]
        warnings = [line for line in out.splitlines() if line.startswith("::warning")]
        self.assertEqual((len(errors), len(warnings)), (1, 1))
        self.assertIn("Listing source K3F2 (rentals, New York City) went down, since Dec 2, 2026 09:00 UTC: the site "
                      "declined our read; next try after Dec 3, 2026 09:00 UTC", errors[0])
        self.assertIn("Listing source QX7M (for sale, Chicago) is still down: its reads keep failing", warnings[0])
        self.assertIn("1 of 4 running, 2 down (1 new), 1 paused", out)
        self.assertIn("  New York City: 1 of 2 running, 1 down (1 new), 0 paused.", out)
        self.assertIn("  Chicago: 0 of 1 running, 1 down (0 new), 0 paused.", out)

    def test_an_older_file_without_cities_still_reads(self):
        doc = {"sources": [{k: v for k, v in r.items() if k != "city"} for r in self.DOC["sources"]]}
        code, out = self.run_down(doc)
        self.assertEqual(code, 1)
        self.assertIn("Listing source K3F2 (rentals) went down", out)
        self.assertNotIn("  ", out.split("Listing sources:")[1])   # no per-city lines

    def test_only_ongoing_down_passes(self):
        doc = {"sources": [r for r in self.DOC["sources"] if r["code"] != "K3F2"]}
        code, out = self.run_down(doc)
        self.assertEqual(code, 0)
        self.assertNotIn("::error", out)
        self.assertIn("::warning title=Listing source still down::", out)

    def test_any_flag_fails_on_any_down(self):
        doc = {"sources": [r for r in self.DOC["sources"] if r["code"] != "K3F2"]}
        code, out = self.run_down(doc, "--any")
        self.assertEqual(code, 1)
        self.assertIn("::error", out)

    def test_an_older_file_without_new_counts_as_new(self):
        doc = {"sources": [{k: v for k, v in self.DOC["sources"][1].items() if k != "new"}]}
        self.assertEqual(self.run_down(doc)[0], 1)

    def test_all_up_or_paused_passes(self):
        doc = {"sources": [r for r in self.DOC["sources"] if r["status"] != "down"]}
        code, out = self.run_down(doc)
        self.assertEqual(code, 0)
        self.assertNotIn("::error", out)

    def test_kind_filter(self):
        self.assertEqual(self.run_down(self.DOC, "--kind", "sold")[0], 0)
        self.assertEqual(self.run_down(self.DOC, "--kind", "rent")[0], 1)
        self.assertEqual(self.run_down(self.DOC, "--kind", "for_sale")[0], 0)   # down, but not new

    def test_unreadable_file_warns_without_failing(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(ss.main(["down", "/nonexistent/listing-sources.json"]), 0)
        self.assertIn("::warning::", out.getvalue())

    def test_reads_the_live_site_with_retries(self):
        calls = []

        def opener(request, timeout):
            calls.append(request.full_url)
            if len(calls) < 3:
                raise OSError("not there yet")
            return contextlib.nullcontext(io.BytesIO(json.dumps(self.DOC).encode()))
        out = io.StringIO()
        with patch("urllib.request.urlopen", opener), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(io.StringIO()):
            code = ss.down("https://example.org/site/data/listing-sources.json",
                           fetch=lambda url: ss._fetch(url, pause=lambda s: None))
        self.assertEqual((code, len(calls)), (1, 3))

    def test_a_code_that_is_not_a_code_is_not_printed(self):
        doc = {"sources": [{**self.DOC["sources"][0], "code": "a name with spaces", "city": "Some Name"}]}
        code, out = self.run_down(doc)
        self.assertEqual(code, 1)
        self.assertIn("Listing source ? (rentals) went down", out)
        self.assertNotIn("a name with spaces", out)
        self.assertNotIn("Some Name", out)


if __name__ == "__main__":
    unittest.main()
