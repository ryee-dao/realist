"""Listing watch: reads/events logs, removal and gap rules, relists, de-duplication, health, the rental reader.

Every page and listing here is invented (no publisher content): "Example St", MLS numbers "TEST...", host h.test."""
import copy
import gzip
import json
from contextlib import contextmanager
import math
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError

from engine import listing_watch as lw
from engine import live_listings as feed
from engine import runlog
from engine.listing_sources import coldwell_banker, compass, human, ocf, pages, remax, trulia, zillow
from engine.listing_sources.pages import Blocked, Page

REPO = Path(__file__).resolve().parents[2]
CITY, MODE = "philadelphia", "rent"
CM = f"{CITY}/{MODE}"


def at(day, hour=15):
    """Noon-ish in Philadelphia on 2026-12-<day> (UTC 15:00 = 10:00 EST)."""
    return datetime(2026, 12, 1, hour, tzinfo=timezone.utc) + timedelta(days=day - 1)


def listing(n, price=1500, mls=True, unit=None, status="Active", **extra):
    row = {"id": f"P{n}", "address": f"{100 + n} Example St{' #' + unit if unit else ''}, Philadelphia, PA 19103",
           "zip": "19103", "price": price, "beds": 2, "status": status, **extra}
    if mls:
        row["mls"] = f"TEST{n:04d}"
    return row


class WatchCase(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("REALIST_CACHE_KEY", None)
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.watch = lw.Watch(self.dir)

    def full(self, when, rows, source="src", total=None, pages_read=1, filler=True, **kw):
        """A full read; 20 steady filler listings keep the totals realistic (a drop from 2 listings to 1 would be
        a 50% change in the reported total, which is rightly not a clean read)."""
        rows = list(rows) + ([{**listing(500 + n), "id": f"{source}-F{n}"} for n in range(20)] if filler else [])
        total = len(rows) if total is None else total
        return self.watch.record_read(source, CITY, MODE, "full", when, when + timedelta(minutes=10), rows,
                                      kw.pop("pages_expected", 1), pages_read, total, **kw)

    def mine(self):
        return {k for k in self.watch.records[CM] if not k.startswith("mls:TEST05")}

    def rec(self, mls_n):
        return self.watch.records[CM][f"mls:TEST{mls_n:04d}"]

    def types(self, key):
        return [e["type"] for e in self.watch.events if e["key"] == key]


class RemovalTests(WatchCase):
    def test_worked_example_removed_after_two_clean_reads_on_different_days(self):
        a, b = listing(1), listing(2)
        self.full(at(1), [a, b])                       # day 1: both listed
        self.full(at(2), [a])                          # day 2: B missing once -> pending
        self.assertEqual(self.rec(2)["status"], "pending")
        self.full(at(2, 20), [a])                      # same day again: does not count twice
        self.assertEqual(self.rec(2)["misses"]["src"], [lw._iso(at(2))])
        self.watch.record_read("src", CITY, MODE, "full", at(3), at(3), (), None, 0, None, refusal="403")
        self.assertEqual(self.rec(2)["status"], "pending")   # a refused read neither counts nor resets
        self.full(at(4), [a])                          # day 4: second clean miss on another day -> removed
        b_rec = self.rec(2)
        self.assertEqual(b_rec["status"], "removed")
        self.assertEqual(b_rec["removedBetween"], [lw._iso(at(1)), lw._iso(at(2))])
        self.assertEqual(self.types("mls:TEST0002"), ["first_seen", "absent_clean", "absent_clean", "removed"])
        view = self.watch.listing_view(CM, b_rec)
        self.assertEqual(view["daysListed"], 1)        # only day 1: first seen = last seen
        self.assertEqual(view["censored"], {"left": True, "right": False})
        self.assertEqual(self.rec(1)["status"], "active")

    def test_after_a_gap_the_removal_is_the_whole_interval(self):
        a, b = listing(1), listing(2)
        self.full(at(1), [a, b])
        for day in range(2, 9):                        # a week the source refuses every read
            self.watch.record_read("src", CITY, MODE, "full", at(day), at(day), (), None, 0, None, refusal="429")
        self.full(at(9), [a])
        self.full(at(10), [a])
        self.assertEqual(self.rec(2)["removedBetween"], [lw._iso(at(1)), lw._iso(at(9))])
        # days listed for A count only days with a clean read: 1, 9 and 10, not the refused week
        self.assertEqual(self.watch.listing_view(CM, self.rec(1))["daysListed"], 3)

    def test_never_removed_while_the_only_source_is_unreadable_or_partial(self):
        self.full(at(1), [listing(1)])
        for day in range(2, 30):
            self.watch.record_read("src", CITY, MODE, "full", at(day), at(day), (), 3, 1, 1, error="timeout")
            self.full(at(day, 18), [], pages_read=1, pages_expected=3)   # pages short: partial
        self.assertEqual(self.rec(1)["status"], "active")
        self.assertTrue(all(r["outcome"] != "clean" for r in self.watch.reads[1:]))

    def test_incremental_and_sample_reads_never_show_absence(self):
        self.full(at(1), [listing(1), listing(2)])
        for day in (2, 3, 4):
            self.watch.record_read("src", CITY, MODE, "incremental", at(day), at(day), [listing(1)], 1, 1, 2)
        self.assertEqual(self.rec(2)["status"], "active")

    def test_seen_again_while_pending_returns_to_active(self):
        self.full(at(1), [listing(1), listing(2)])
        self.full(at(2), [listing(1)])
        self.full(at(3), [listing(1), listing(2)])
        self.assertEqual(self.rec(2)["status"], "active")
        self.assertEqual(self.rec(2)["misses"], {})
        self.assertIn("status_change", self.types("mls:TEST0002"))
        self.full(at(4), [listing(1)])
        self.assertEqual(self.rec(2)["status"], "pending")   # the streak started again

    def test_every_source_that_had_it_must_confirm(self):
        mine, theirs = listing(1), {**listing(1, mls=False), "id": "other-7"}   # same address and unit, no MLS
        self.full(at(1), [mine], source="x")
        self.full(at(1), [theirs], source="y")
        self.assertEqual(self.mine(), {"mls:TEST0001"})   # one listing across sources
        rec = self.rec(1)
        self.assertEqual(set(rec["lastSeen"]), {"x", "y"})
        self.full(at(2), [], source="x")
        self.full(at(3), [], source="x")
        self.assertEqual(rec["status"], "pending")         # x confirmed, y has not
        self.full(at(4), [], source="y")
        self.full(at(5), [], source="y")
        self.assertEqual(rec["status"], "removed")
        self.assertEqual(rec["removedBetween"], [lw._iso(at(1)), lw._iso(at(2))])


class CleanReadTests(WatchCase):
    def test_outcomes(self):
        rows = [listing(n) for n in range(10)]
        self.full = lambda *a, **kw: WatchCase.full(self, *a, filler=False, **kw)
        self.assertEqual(self.full(at(1), rows)["outcome"], "clean")
        self.assertEqual(self.full(at(2), rows, pages_expected=2)["why"], "sweep did not reach the last page")
        self.assertEqual(self.full(at(3), rows, total=20)["why"], "fewer listings than the reported total")
        self.assertEqual(self.full(at(4), rows[:7])["why"], "total off the recent baseline")   # 7 vs 10
        self.assertEqual(self.full(at(5), rows[:9], total=10)["outcome"], "partial")          # 9 of 10: not enough
        self.assertEqual(self.full(at(5, 18), rows, total_end=11)["why"], "total changed during the sweep")
        refused = self.watch.record_read("src", CITY, MODE, "full", at(6), at(6), (), None, 0, None, refusal="403")
        self.assertEqual((refused["outcome"], refused["refusal"]), ("refused", "403"))
        nf = self.watch.record_read("src", CITY, MODE, "full", at(7), at(7), (), None, 0, None, not_found=True)
        self.assertEqual(nf["outcome"], "not_found")
        self.assertEqual(self.watch.record_read("src", CITY, MODE, "full", at(8), at(8))["outcome"], "failed")
        keys = {"source", "city", "mode", "scope", "start", "end", "pagesExpected", "pagesRead", "rowsSeen",
                "total", "outcome", "refusal"}
        self.assertTrue(keys <= set(self.watch.reads[0]))


class HistoryTests(WatchCase):
    def test_price_and_status_history(self):
        self.full(at(1), [listing(1, price=2000, status="Coming Soon")])
        self.full(at(2), [listing(1, price=1900)])
        self.full(at(3), [listing(1, price=1900)])
        rec = self.rec(1)
        self.assertEqual(rec["prices"], [["2026-12-01", 2000], ["2026-12-02", 1900]])
        change = next(e for e in self.watch.events if e["type"] == "price_change")
        self.assertEqual((change["old"], change["new"]), (2000, 1900))
        status = next(e for e in self.watch.events if e["type"] == "status_change")
        self.assertEqual((status["field"], status["old"], status["new"]), ("status", "Coming Soon", "Active"))

    def test_relist_under_a_new_number_within_30_days(self):
        self.full(at(1), [listing(1, unit="2"), listing(5)])
        self.full(at(2), [listing(5)])
        self.full(at(3), [listing(5)])
        self.assertEqual(self.rec(1)["status"], "removed")
        new = {**listing(1, unit="2"), "id": "P99", "mls": "TEST0099", "price": 1400}
        self.full(at(10), [listing(5), new])
        rec = self.rec(99)
        self.assertEqual(rec["relistOf"], "mls:TEST0001")
        relist = next(e for e in self.watch.events if e["type"] == "relisted")
        self.assertEqual((relist["old"], relist["newMls"]), ("mls:TEST0001", "TEST0099"))
        # past 30 days the same address is simply a new listing
        self.full(at(11), [listing(5)])
        self.full(at(12), [listing(5)])
        later = {**listing(1, unit="2"), "id": "P77", "mls": "TEST0077"}
        self.full(at(12) + timedelta(days=31), [listing(5), later])
        self.assertIsNone(self.rec(77)["relistOf"])

    def test_same_number_back_after_removal_is_a_relist_of_itself(self):
        self.full(at(1), [listing(1), listing(2)])
        self.full(at(2), [listing(2)])
        self.full(at(3), [listing(2)])
        self.full(at(5), [listing(1), listing(2)])
        rec = self.rec(1)
        self.assertEqual(rec["status"], "active")
        self.assertEqual(rec["removals"], [[lw._iso(at(1)), lw._iso(at(2))]])

    def test_a_different_unit_or_number_at_one_address_is_another_listing(self):
        self.full(at(1), [listing(1, unit="1"), {**listing(2, unit="2"), "address": listing(1, unit="2")["address"]}])
        self.assertEqual(len(self.mine()), 2)
        same_address = {**listing(3), "address": listing(1, unit="1")["address"]}   # same address+unit, other MLS
        self.full(at(2), [listing(1, unit="1"), listing(2, unit="2"), same_address])
        self.assertEqual(len(self.mine()), 3)


class StorageTests(WatchCase):
    def test_segments_are_append_only_and_replay_to_the_same_state(self):
        self.full(at(1), [listing(1), listing(2)])
        first = self.watch.commit(at(1))
        before = first.read_bytes()
        self.full(at(2), [listing(1)])
        second = self.watch.commit(at(2))
        self.assertIsNone(self.watch.commit(at(2)))      # nothing new: no segment
        self.assertEqual(first.read_bytes(), before)
        self.assertNotEqual(first, second)
        again = lw.Watch(self.dir)
        self.assertEqual(again.records, self.watch.records)
        self.assertEqual(again.reads, self.watch.reads)
        self.assertEqual(again.events, self.watch.events)
        self.assertEqual(again.codes, {"src": "A"})
        with gzip.open(second, "rt") as f:
            seg = json.load(f)
        self.assertEqual(seg["version"], 2)
        self.assertEqual({r["id"] for r in seg["reads"][0]["rows"]} & {"P1", "P2"}, {"P1"})   # raw input, not state
        self.assertNotIn("/", second.name.replace(".json.gz", ""))
        self.assertRegex(second.name, r"^\d{8}T\d{6}Z-[0-9a-f]{8}\.json\.gz$")   # a timestamp only

    def test_views(self):
        self.full(at(1), [listing(1)], filler=False)
        out = self.dir / "views"
        self.watch.write_views(out)
        state = json.loads((out / "state" / "philadelphia-rent.json").read_text())
        row, = state["listings"]
        for field in ("key", "mls", "address", "unit", "beds", "firstSeen", "lastSeen", "prices", "removedBetween",
                      "pending", "censored", "daysListed"):
            self.assertIn(field, row)
        self.assertEqual(len((out / "reads.jsonl").read_text().splitlines()), 1)
        self.assertEqual(len((out / "events.jsonl").read_text().splitlines()), 1)

    def test_vault_round_trip_is_encrypted_and_refuses_without_key(self):
        script = REPO / ".github/scripts/watch-vault.sh"
        self.full(at(1), [listing(1)])
        self.watch.commit(at(1))
        env = {k: v for k, v in os.environ.items() if k != "REALIST_CACHE_KEY"}
        vault = self.dir / "vault"
        result = subprocess.run(["bash", str(script), "seal", str(self.dir), str(vault)], env=env,
                                capture_output=True, text=True, cwd=REPO)
        self.assertNotEqual(result.returncode, 0)          # never an unencrypted fallback
        self.assertFalse(vault.exists())
        if not shutil.which("gpg"):
            self.skipTest("gpg not installed")
        home = tempfile.mkdtemp(prefix="g", dir="/tmp" if os.path.isdir("/tmp") else None)   # short agent socket path
        self.addCleanup(shutil.rmtree, home, True)
        os.chmod(home, 0o700)
        # the cheapest passphrase hashing gpg allows: the same script and format, without ~1 s of key stretching per file
        Path(home, "gpg.conf").write_text("s2k-count 65536\n")
        env.update(REALIST_CACHE_KEY="test-only-key", GNUPGHOME=home)
        sealed = subprocess.run(["bash", str(script), "seal", str(self.dir), str(vault)], env=env,
                                capture_output=True, text=True, cwd=REPO)
        self.addCleanup(subprocess.run, ["gpgconf", "--kill", "gpg-agent"], env=env, capture_output=True)
        if sealed.returncode != 0:
            self.skipTest("gpg cannot run here: " + sealed.stderr.strip()[-120:])
        files = sorted(p.relative_to(vault).as_posix() for p in vault.rglob("*.gpg"))
        self.assertEqual(len(files), 2)
        self.assertEqual(files[1], "key-check.gpg")
        for f in vault.rglob("*.gpg"):
            self.assertNotIn(b"Example", f.read_bytes())
        restored = self.dir / "restored"
        opened = subprocess.run(["bash", str(script), "open", str(vault), str(restored)], env=env,
                                capture_output=True, text=True, cwd=REPO)
        self.assertEqual(opened.returncode, 0, opened.stderr)
        self.assertEqual(lw.Watch(restored).records, self.watch.records)
        # a wrong key can neither open nor add to the vault
        wrong = {**env, "REALIST_CACHE_KEY": "not-the-key"}
        self.full(at(2), [listing(1)])
        self.watch.commit(at(2))
        for args in (["seal", str(self.dir), str(vault)], ["open", str(vault), str(self.dir / "w2")]):
            result = subprocess.run(["bash", str(script), *args], env=wrong, capture_output=True, text=True, cwd=REPO)
            self.assertNotEqual(result.returncode, 0, args)
        self.assertEqual(len(list(vault.rglob("*.gpg"))), 2)
        # a damaged segment is skipped (quarantined) with a warning; the rest still opens
        (vault / "2026-12" / "20261202T000000Z-00000000.json.gz.gpg").write_bytes(b"damaged")
        opened = subprocess.run(["bash", str(script), "open", str(vault), str(self.dir / "w3")], env=env,
                                capture_output=True, text=True, cwd=REPO)
        self.assertEqual(opened.returncode, 0, opened.stderr)
        self.assertIn("skipped 1", opened.stdout)
        self.assertEqual((self.dir / "w3" / "skipped.txt").read_text().split(), ["20261202T000000Z-00000000.json.gz"])
        self.assertIsNone(lw.compact(self.dir / "w3", at(60)))   # a run that skipped a file never compacts
        # after compaction, open takes the snapshot plus every segment it does not list, whatever the month
        self.assertIsNotNone(lw.compact(self.dir, at(40)))
        late = lw.Watch(self.dir / "late")
        late.record_read("src", CITY, MODE, "incremental", at(3), at(3), [listing(7)], 1, 1, 21)
        late_path = late.commit(at(3))   # a December segment written after the snapshot
        (self.dir / "segments" / "2026-12").mkdir(parents=True, exist_ok=True)
        late_path.rename(self.dir / "segments" / "2026-12" / late_path.name)
        (vault / "2026-12" / "20261202T000000Z-00000000.json.gz.gpg").unlink()
        sealed = subprocess.run(["bash", str(script), "seal", str(self.dir), str(vault)], env=env,
                                capture_output=True, text=True, cwd=REPO)
        self.assertEqual(sealed.returncode, 0, sealed.stderr)
        fresh = self.dir / "fresh"
        opened = subprocess.run(["bash", str(script), "open", str(vault), str(fresh)], env=env,
                                capture_output=True, text=True, cwd=REPO)
        self.assertEqual(opened.returncode, 0, opened.stderr)
        self.assertEqual(sorted(p.name for p in fresh.glob("segments/*/*")), [late_path.name])
        self.assertEqual(lw.Watch(fresh).records, lw.Watch(self.dir).records)


class HealthTests(WatchCase):
    def test_summary_uses_codes_and_windows(self):
        for day in range(1, 11):
            self.full(at(day), [listing(n) for n in range(10)], source="coldwell_banker")
        self.watch.record_read("coldwell_banker", CITY, MODE, "full", at(11), at(11), (), None, 0, None, refusal="403")
        self.watch.set_source("watch:coldwell_banker:rent", at(11), coolUntil=lw._iso(at(11) + timedelta(hours=12)))
        doc = lw.health(self.watch, at(11, 18))
        entry, = doc["sources"]
        self.assertEqual((entry["source"], entry["cleanDays7"], entry["cleanDays30"]), ("A", 6, 10))
        self.assertEqual(entry["lastOutcome"], "refused")
        self.assertIsNotNone(entry["coolUntil"])
        text = json.dumps(doc)
        self.assertEqual(lw.check_public(text), [])
        self.assertNotIn("coldwell", text.lower())
        self.assertTrue(lw.check_public('{"source": "Coldwell Banker Realty"}'))
        with patch.dict(os.environ, {"REALIST_CACHE_KEY": "k1"}):
            keyed = lw.health(self.watch, at(11, 18))["sources"][0]["source"]
            self.assertRegex(keyed, r"^[A-Z2-7]{4}$")
            self.assertEqual(lw.Watch(self.dir).code("coldwell_banker"), keyed)   # the same in every writer
        with patch.dict(os.environ, {"REALIST_CACHE_KEY": "k2"}):
            self.assertNotEqual(lw.health(self.watch, at(11, 18))["sources"][0]["source"], keyed)
        self.assertTrue(lw.check_public('{"x": "https://h.test/"}'))

    def test_warnings(self):
        for day in range(1, 8):
            self.full(at(day), [listing(n) for n in range(10)])
        self.full(at(8), [listing(1)], filler=False, total=6)
        entry, = lw.health(self.watch, at(8, 18))["sources"]
        self.assertTrue(any("median" in w for w in entry["warnings"]), entry)   # 6 vs a 7-day median of 30
        sparse = lw.Watch(self.dir / "sparse")
        for day in (1, 9, 10):
            sparse.record_read("src", CITY, MODE, "full", at(day), at(day), [listing(1)], 1, 1, 1)
        entry, = lw.health(sparse, at(10, 18))["sources"]
        self.assertIn("read cleanly on 2 of the last 7 days", entry["warnings"])


# ---- the rental reader ---------------------------------------------------------------------------------------

def fake_source(pages_by_number, per_page=2):
    def watch_page(page, city, mode):
        return page
    return SimpleNamespace(NAME="Fake", HOST="https://h.test", WATCH={"rent": {"paths": {CITY: "/r/"}, "perPage": per_page}},
                           watch_url=lambda city, mode, n: f"https://h.test/r/p{n}", watch_page=watch_page)


def index(rows, total, last=None):
    return {"rows": rows, "total": total, "perPage": 2, "lastPage": last}


class AllowAll:
    def __init__(self, delay=None, deny=()):
        self.delay, self.deny = delay, deny

    def allowed(self, url):
        return not any(url.startswith(d) for d in self.deny)

    def crawl_delay(self, url):
        return self.delay


class ReaderTests(WatchCase):
    def run_reader(self, site, scope="auto", robots=None, when=None):
        calls, pauses = [], []

        def load(url):
            calls.append(url)
            item = site.get(int(url.rsplit("p", 1)[1]), index([], None))   # past the end: an empty page
            if isinstance(item, Exception):
                raise item
            return item
        with patch.dict(lw.PROVIDERS, {"fake": fake_source(site)}):
            read = lw.watch_source(self.watch, "fake", CITY, MODE, load=load, pause=pauses.append,
                                   robots=robots or AllowAll(), scope=scope, clock=lambda: when or at(1), log=lambda _: None)
        return read, calls, pauses

    def test_full_sweep_then_incremental_stops_at_known_listings(self):
        site = {1: index([listing(1), listing(2)], 6), 2: index([listing(3), listing(4)], 6), 3: index([listing(5), listing(6)], 6)}
        read, calls, pauses = self.run_reader(site)
        # read on to the empty page 4: never stops at a page count computed from page 1
        self.assertEqual((read["scope"], read["outcome"], read["pagesRead"], read["pagesExpected"]), ("full", "clean", 4, 4))
        self.assertEqual(pauses, [lw.WATCH_INTERVAL] * 3)   # one request at a time, spaced
        # next day: one new listing on page 1, pinned "Coming Soon" rows ignored; page 2 is all known -> stop
        site = {1: index([listing(9, status="Coming Soon", pinned=True), listing(7)], 6),
                2: index([listing(1), listing(2)], 6), 3: index([listing(3), listing(4)], 6)}
        read, calls, _ = self.run_reader(site, when=at(2))
        self.assertEqual((read["scope"], read["outcome"], read["pagesRead"]), ("incremental", "clean", 2))
        self.assertEqual(len(calls), 2)
        self.assertEqual(lw.plan_scope(self.watch, "fake", CITY, MODE, at(8, 16)), "full")   # weekly sweep due

    def test_refusal_stops_and_starts_the_cool_down(self):
        site = {1: index([listing(1), listing(2)], 6), 2: Blocked("HTTP 429", 429), 3: index([listing(5)], 6)}
        read, calls, _ = self.run_reader(site)
        self.assertEqual((read["outcome"], read["refusal"]), ("refused", "429"))
        self.assertEqual(len(calls), 2)
        cool = self.watch.sources["watch:fake:rent"]["coolUntil"]
        self.assertEqual(cool, (at(1) + timedelta(hours=feed.COOL_DOWN_HOURS[0])).isoformat())
        self.assertEqual(self.watch.sources["host:fake"]["coolUntil"], cool)   # shared with the for-sale reader
        again, calls, _ = self.run_reader(site, when=at(1, 20))
        self.assertIsNone(again)
        self.assertEqual(calls, [])
        self.assertEqual(self.rec(1)["status"], "active")   # rows seen before the refusal are kept

    def test_bot_check_page_and_404(self):
        read, _, _ = self.run_reader({1: Blocked("Bot-check page", 200)})
        self.assertEqual(read["refusal"], "200")
        fresh = lw.Watch(self.dir / "b")
        self.watch = fresh
        read, _, _ = self.run_reader({1: HTTPError("https://h.test/r/p1", 404, "nf", {}, None)})
        self.assertEqual(read["outcome"], "not_found")

    def test_crawl_delay_and_robots(self):
        site = {1: index([listing(1), listing(2)], 4), 2: index([listing(3), listing(4)], 4)}
        _, _, pauses = self.run_reader(site, robots=AllowAll(delay=12))
        self.assertEqual(pauses, [12, 12])
        self.watch = lw.Watch(self.dir / "r")
        read, calls, _ = self.run_reader(site, robots=AllowAll(deny=("https://h.test/r/p2",)))
        self.assertEqual((read["outcome"], read["refusal"], calls), ("refused", "robots", ["https://h.test/r/p1"]))

    def test_parse_error_mid_sweep_is_partial(self):
        site = {1: index([listing(1), listing(2)], 6), 2: ValueError("Unexpected rental card")}
        read, _, _ = self.run_reader(site)
        self.assertEqual((read["outcome"], read["pagesRead"]), ("partial", 1))

    def test_reader_supports_plain_http_and_browser_sources(self):
        self.assertIs(lw.watch_source.__defaults__[0], pages.fetch)
        self.assertEqual(set(lw.watch_sources(CITY, "rent")),
                         {"coldwell_banker", "ocf", "compass", "remax", "trulia", "zillow"})
        self.assertNotIn("ocf", feed.PROVIDERS)   # watch-only: the for-sale harvester never reads it
        self.assertNotIn("rent", coldwell_banker.__dict__.get("MODES", ("for_sale",)))   # the harvester never reads it
        self.assertTrue(compass.WATCH["rent"]["sample"])
        self.assertEqual(compass.WATCH["rent"]["absentReads"], 0)   # a sample never blocks a removal
        self.assertTrue(zillow.WATCH["rent"]["sample"])
        self.assertEqual(zillow.WATCH["rent"]["absentReads"], 0)
        self.assertEqual(zillow.watch_url(CITY, "rent", 1), "https://www.zillow.com/philadelphia-pa/rentals/")
        self.assertEqual(zillow.watch_url(CITY, "rent", 2), "https://www.zillow.com/philadelphia-pa/rentals/2_p/")
        self.assertEqual(zillow.WATCH["rent"]["maxPages"], 24)
        self.assertGreaterEqual(coldwell_banker.WATCH["rent"]["interval"], 10)
        self.assertEqual(coldwell_banker.WATCH["rent"]["restEvery"], 25)
        self.assertGreaterEqual(ocf.WATCH["rent"]["interval"], 8)


# ---- the rental index adapter, on a hand-made page ---------------------------------------------------------------

def card(pid, mls, street, unit, zip_code, price, kind, status, beds=2, baths=1, sqft="1,000", lat="39.95", lng="-75.16"):
    unit_html = f'<span class="unit-number">#{unit}&nbsp;</span>' if unit else ""
    price_html = f'<div class="price-normal">${price}</div>' if price else ""
    badge = f'<span class="property-status-indicator-text" data-mlsid="{mls}">{status}</span>' if status == "Coming Soon" else ""
    beds_html = f'<li class="beds"><div class="val">{beds}</div><div class="lbl">Beds</div></li>' if beds else ""
    return (f'<div class="property-snapshot-psr-panel" id="s" data-pid="{pid}" data-lat="{lat}" data-lng="{lng}" '
            f'data-detailurl="/pa/philadelphia/{pid}-example/pid_{pid}/" role="group">{badge}'
            f'<span class="street-address-unit"><span class="street-address">{street}&nbsp;</span>{unit_html}</span>'
            f'<span class="city-st-zip city-zip-space">Philadelphia, PA {zip_code}</span>'
            f'<div class="price">{price_html}</div><div class="description-summary"><ul><li>{kind}</li><li>{status}</li>'
            f'<li>MLS # {mls}</li><li class="updated-info">Updated 1 hour ago</li></ul></div>'
            f'<ul class="highlights">{beds_html}<li class="total-bath"><div class="val">{baths}</div></li>'
            f'<li class="sq.-ft."><div class="val">{sqft}</div></li></ul></div>')


def rental_page(cards, total, last=3, items=None):
    ld = {"@context": "https://schema.org", "@graph": [{"@type": "CollectionPage", "mainEntity": {
        "@type": "ItemList", "numberOfItems": len(cards) if items is None else items}}]}
    return Page(f'<script type="application/ld+json">{json.dumps(ld)}</script>'
                f'<div class="total-result-count" data-count="{total}">{total} Results</div>' + "".join(cards)
                + f'<a href="/pa/philadelphia/rentals/p_2/">2</a><a href="/pa/philadelphia/rentals/p_{last}/">{last}</a>')


class RentalAdapterTests(unittest.TestCase):
    def test_cards(self):
        page = rental_page([card("9001", "TEST0001", "10 Example St", "2ND FLOOR", "19103", "1,850", "Condo", "Coming Soon"),
                            card("9002", "TEST0002", "[Address not provided]", None, "19104", None, "Rental", "Active",
                                 beds=None, lat="0", lng="0")], 50)
        result = coldwell_banker.watch_page(page, CITY, MODE)
        self.assertEqual((result["total"], result["lastPage"], "perPage" in result), (50, 3, False))
        first, second = result["rows"]
        self.assertEqual(first, {"id": "9001", "mls": "TEST0001",
                                 "url": "https://www.coldwellbankerhomes.com/pa/philadelphia/9001-example/pid_9001/",
                                 "address": "10 Example St #2ND FLOOR, Philadelphia, PA 19103", "unit": "2ND FLOOR",
                                 "price": 1850, "status": "Coming Soon", "badge": "Coming Soon", "pinned": True,
                                 "beds": 2, "baths": 1, "sqft": 1000, "type": "Condo", "lat": 39.95, "lon": -75.16,
                                 "zip": "19103", "updatedAgo": 3600})
        self.assertEqual(feed.home_key(first["address"]), "10 EXAMPLE ST #2ND 19103")
        self.assertEqual((second["address"], second["price"], second["pinned"], "lat" in second, "beds" in second),
                         (None, None, False, False, False))
        self.assertEqual(coldwell_banker.watch_url(CITY, MODE, 1), coldwell_banker.HOST + "/pa/philadelphia/rentals/")
        self.assertEqual(coldwell_banker.watch_url(CITY, MODE, 4), coldwell_banker.HOST + "/pa/philadelphia/rentals/p_4/")

    def test_a_card_filed_under_another_town_is_read(self):
        other = card("9003", "TEST0003", "12 Example St", None, "19147", "1,400", "Townhouse", "Active").replace(
            "/pa/philadelphia/9003-example/", "/pa/example-town/9003-example/")
        result = coldwell_banker.watch_page(rental_page([other], 5), CITY, MODE)
        self.assertEqual((result["rows"][0]["id"], result["rows"][0]["price"]), ("9003", 1400))
        elsewhere = other.replace("/pa/example-town/", "/nj/example-town/")
        with self.assertRaises(ValueError):
            coldwell_banker.watch_page(rental_page([elsewhere], 5), CITY, MODE)

    def test_shape_changes_are_parse_errors(self):
        with self.assertRaises(ValueError):
            coldwell_banker.watch_page(Page("<html>no count</html>"), CITY, MODE)
        page = rental_page([card("9001", "TEST0001", "10 Example St", None, "19103", "1,850", "Condo", "Active")], 5, items=24)
        with self.assertRaises(ValueError):
            coldwell_banker.watch_page(page, CITY, MODE)


# ---- the sampled Trulia rental read, on hand-made page data (invented homes, no publisher content) -----------------

def trulia_card(n, **over):
    card = {"url": f"/home/{100 + n}-example-st-philadelphia-pa-19103--{9000 + n}",
            "location": {"streetAddress": f"{100 + n} Example St", "stateCode": "PA", "zipCode": "19103",
                         "fullLocation": f"{100 + n} Example St, Philadelphia, PA 19103"},
            "price": {"currencyCode": "USD", "price": 1500 + n, "formattedPrice": f"${1500 + n:,}/mo"},
            "currentStatus": {"isActiveForRent": True}}
    for key, value in over.items():
        if value is None:
            card.pop(key, None)
        else:
            card[key] = value
    return card


def trulia_page(homes):
    return Page(f'<script type="application/json" id="__NEXT_DATA__">'
                f'{json.dumps({"props": {"searchData": {"homes": homes}}})}</script>')


class TruliaWatchTests(WatchCase):
    def test_declared_like_the_other_sampled_sources(self):
        spec = trulia.WATCH["rent"]
        self.assertEqual((spec["sample"], spec["absentReads"]), (True, 0))   # never proves absence
        self.assertLessEqual(spec["maxPages"], zillow.WATCH["rent"]["maxPages"])
        self.assertGreaterEqual(spec["interval"], 60)
        self.assertEqual(trulia.watch_url(CITY, MODE, 1), "https://www.trulia.com/for_rent/Philadelphia,PA/")
        self.assertEqual(trulia.watch_url(CITY, MODE, 3), "https://www.trulia.com/for_rent/Philadelphia,PA/3_p/")
        self.assertIn("trulia", lw.BROWSER_SOURCES)
        self.assertIn("trulia", feed.PAUSED)   # plain HTTP refused it: the watch reads it only with the browser

    def test_rows_need_no_list_date_and_keep_a_rent_range(self):
        homes = [trulia_card(1),
                 trulia_card(2, price={"formattedPrice": "$1,450 - $2,300/mo"}),
                 trulia_card(3, price={"currencyCode": "USD"}),
                 trulia_card(4, activeForRentListing={"dateListed": "2026-11-28T14:00:00Z"})]
        got = trulia.watch_page(trulia_page(homes), CITY, MODE)
        one, two, three, four = got["rows"]
        self.assertEqual((one["price"], one["zip"], one["status"]), (1501, "19103", "Active"))
        self.assertEqual(one["id"], one["url"])
        self.assertTrue(one["url"].startswith("https://www.trulia.com/home/"))
        self.assertNotIn("listedAt", one)
        self.assertEqual((two["priceLow"], two["priceHigh"], "price" in two), (1450, 2300, False))
        self.assertNotIn("price", three)                                    # no rent: still a sighting
        self.assertEqual(four["listedAt"], "2026-11-28T14:00:00Z")
        self.assertEqual((got["dropped"]["noDate"], got["dropped"]["noPrice"]), (3, 1))
        self.assertEqual((got["hasNext"], got["cards"], got["total"]), (True, 4, None))

    def test_a_misread_rent_is_no_rent(self):
        row, = trulia.watch_page(trulia_page([trulia_card(1, price={"formattedPrice": "$1.8K/mo"})]), CITY, MODE)["rows"]
        self.assertNotIn("price", row)
        self.assertNotIn("priceLow", row)
        euro, = trulia.watch_page(trulia_page([trulia_card(1, price={"currencyCode": "EUR", "price": 1500})]),
                                  CITY, MODE)["rows"]
        self.assertNotIn("price", euro)

    def test_every_left_out_card_is_counted(self):
        homes = [trulia_card(1),
                 "not a card",
                 trulia_card(2, url="https://elsewhere.test/home/2"),
                 trulia_card(3, url=None),
                 trulia_card(4, location={"stateCode": "PA"}),
                 trulia_card(5, location={"streetAddress": "105 Example St", "stateCode": "NJ",
                                          "fullLocation": "105 Example St, Example, NJ 08000"}),
                 trulia_card(6, currentStatus={"isActiveForRent": False}),
                 trulia_card(7, fullTags=[{"formattedName": "Pending"}])]
        got = trulia.watch_page(trulia_page(homes), CITY, MODE)
        self.assertEqual(len(got["rows"]), 1)
        self.assertEqual({k: v for k, v in got["dropped"].items() if v},
                         {"notHome": 1, "badPath": 2, "noAddress": 1, "wrongState": 1, "notActive": 2, "noDate": 1})
        empty = trulia.watch_page(trulia_page([]), CITY, MODE)
        self.assertEqual((empty["rows"], empty["hasNext"], empty["dropped"]["zeroHomes"]), ([], False, 1))
        with self.assertRaises(ValueError):
            trulia.watch_page(Page('<script type="application/json" id="__NEXT_DATA__">{"props": {}}</script>'),
                              CITY, MODE)

    def run_trulia(self, site, max_pages=None):
        calls, pauses, logs = [], [], []

        def load(url):
            calls.append(url)
            number = int(url.rstrip("/").rsplit("/", 1)[1].split("_")[0]) if url.endswith("_p/") else 1
            item = site.get(number, trulia_page([]))
            if isinstance(item, Exception):
                raise item
            return item
        read = lw.watch_source(self.watch, "trulia", CITY, MODE, load=load, pause=pauses.append, robots=AllowAll(),
                               clock=lambda: at(1), log=logs.append, max_pages=max_pages)
        return read, calls, pauses, logs

    def test_a_sampled_read_logs_and_keeps_its_drop_counts(self):
        site = {n: trulia_page([trulia_card(10 * n + k) for k in range(3)]
                               + [trulia_card(10 * n + 9, currentStatus={"isActiveForRent": False})])
                for n in range(1, 4)}
        read, calls, pauses, logs = self.run_trulia(site, max_pages=3)
        self.assertEqual((read["scope"], read["outcome"], read["pagesRead"], read["rowsSeen"]), ("sample", "clean", 3, 9))
        self.assertEqual(len(calls), 3)                    # the page cap
        self.assertEqual(len(pauses), 2)                   # one request at a time, spaced
        self.assertTrue(all(p >= 60 for p in pauses))
        line = logs[-1]
        self.assertIn(" OK - pages=3 listings=9", line)   # a run-log line (engine/runlog.py)
        self.assertIn("cards=12", line)
        self.assertIn("notActive=3", line)
        self.assertIn("noDate=9", line)
        self.assertNotIn("noPrice", line)                  # zero counts are left out
        self.assertNotIn("trulia", line.lower())           # the log names the source by its code only
        private = self.watch.sources["watch:trulia:rent"]["lastDropped"]
        self.assertEqual((private["cards"], private["notActive"], private["noDate"]), (12, 3, 9))
        doc = lw.health(self.watch, at(1, 18), {"rent"})
        self.assertEqual(lw.check_public(json.dumps(doc)), [])   # the public file keeps codes only
        self.assertNotIn("lastDropped", json.dumps(doc))

    def test_every_card_left_out_is_not_a_clean_read(self):
        site = {1: trulia_page([trulia_card(1, currentStatus={"isActiveForRent": False})])}
        read, _, _, logs = self.run_trulia(site)
        self.assertEqual((read["outcome"], read["why"], read["rowsSeen"]), ("partial", "no listings kept", 0))
        self.assertIn("PARTIAL parse/zero_rows", logs[-1])
        self.assertIn("notActive=1", logs[-1])
        read, _, _, logs = self.run_trulia({1: trulia_page([])})
        self.assertEqual(read["outcome"], "partial")
        self.assertIn("zeroHomes=1", logs[-1])

    def test_a_refusal_stops_and_cools_down_every_reader_of_the_host(self):
        site = {1: trulia_page([trulia_card(1)]), 2: Blocked("HTTP 403", 403)}
        read, calls, _, _ = self.run_trulia(site)
        self.assertEqual((read["outcome"], read["refusal"], len(calls)), ("refused", "403", 2))
        self.assertTrue(self.watch.sources["host:trulia"]["coolUntil"])   # the for-sale harvest pauses it too


class ForSaleHookTests(WatchCase):
    def candidate(self):
        return {"rows": [{"url": "https://h.test/home/1", "address": "1 Example St, Philadelphia, PA 19103",
                          "price": 300000, "zip": "19103", "date": "2026-11-30"}], "pages": 1, "interrupted": False,
                "error": None}

    def test_for_sale_reads_are_logged_as_samples_after_the_harvest(self):
        buffer = feed.WatchBuffer(self.dir)
        hook = buffer.recorder(CITY, at(1))
        hook("weichert", "for_sale", self.candidate(), None, {})
        hook("movoto", "for_sale", None, Blocked("HTTP 403", 403), {"coolUntil": lw._iso(at(2))})
        hook("trulia", "rent", self.candidate(), None, {})   # other modes are not logged by the harvester
        self.assertEqual(list((self.dir).glob("segments/*/*")), [])   # nothing touches the watch during the harvest
        buffer.apply(at(1))
        watch = lw.Watch(self.dir)
        ok, refused = watch.reads
        self.assertEqual((ok["scope"], ok["outcome"], ok["mode"]), ("sample", "clean", "for_sale"))
        self.assertEqual((refused["outcome"], refused["refusal"]), ("refused", "403"))
        self.assertEqual(len(watch.records[f"{CITY}/for_sale"]), 1)
        self.assertEqual(watch.sources["host:movoto"]["coolUntil"], lw._iso(at(2)))
        self.assertEqual(feed.WatchBuffer(self.dir).host_cooldowns(at(1, 18)), {"movoto": lw._iso(at(2))})
        out = self.dir / "harvest"
        (out / CITY).mkdir(parents=True)
        (out / CITY / "harvest-state.json").write_text(json.dumps(
            {"publishers": {"movoto": {"coolUntil": lw._iso(at(2))}, "trulia:rent": {"coolUntil": lw._iso(at(3))}}}))
        cools = lw.harvest_cooldowns(out)
        # the retired rental harvest's old slot is ignored: its cool-down is not the rental watch's
        self.assertEqual(cools, {("movoto", CITY, "for_sale"): lw._iso(at(2))})
        entries = {e["source"]: e for e in lw.health(watch, at(1, 18), {"for_sale"}, cooldowns=cools)["sources"]}
        self.assertEqual(entries[watch.code("movoto")]["coolUntil"], lw._iso(at(2)))

    def test_a_watch_failure_never_fails_the_harvest(self):
        (self.dir / "segments").write_text("not a directory")   # the watch cannot load
        buffer = feed.WatchBuffer(self.dir)
        with patch("sys.stdout") as out:
            self.assertEqual(buffer.host_cooldowns(at(1)), {})
            buffer.recorder(CITY, at(1))("weichert", "for_sale", self.candidate(), None, {})
            buffer.apply(at(1))
            buffer.recorder(CITY, at(1))("weichert", "for_sale", {"rows": [None]}, None, {})   # a bad row too
            runlog.flush()
        printed = "".join(str(c.args[0]) for c in out.write.call_args_list if c.args)
        # logged once, one run-log line (engine/runlog.py) naming no source and no path
        self.assertEqual(len(re.findall(r"\[harvest\.sale\] \S+ - watch FAILED internal/", printed)), 1)
        self.assertNotIn(str(self.dir), printed)
        self.assertNotIn("segments", printed)

    def test_cooling_host_from_the_rental_reader_pauses_the_for_sale_reader(self):
        self.watch.set_source("host:everyhome", at(1), coolUntil=lw._iso(at(3)))
        self.watch.commit(at(1))
        root = self.dir / "out"
        with patch.object(feed, "collect", wraps=feed.collect) as collect, \
                patch.object(feed, "merge_city", return_value={"homes": 0, "entries": 0, "publishers": {}}):
            feed.publish(root, CITY, None, 0, now=at(2), load=lambda u: (_ for _ in ()).throw(OSError("offline")),
                         pause=lambda s: None, watch=feed.WatchBuffer(self.dir))
        publishers = collect.call_args.args[2]
        self.assertEqual(publishers["everyhome"]["coolUntil"], lw._iso(at(3)))
        self.assertNotIn("everyhome", [k for k in publishers if publishers[k].get("lastAttemptAt") == at(2).isoformat()])

    def test_the_retired_rental_harvest_slot_is_dropped_from_the_state(self):
        root = self.dir / "out"
        (root / CITY).mkdir(parents=True)
        (root / CITY / "harvest-state.json").write_text(json.dumps({"publishers": {
            "trulia:rent": {"failures": 4, "blocks": 1, "coolUntil": lw._iso(at(9))},
            "movoto": {"lastSuccessAt": lw._iso(at(1))}}}))
        with patch.object(feed, "merge_city", return_value={"homes": 0, "entries": 0, "publishers": {}}):
            feed.publish(root, CITY, None, 0, now=at(2), load=lambda u: (_ for _ in ()).throw(OSError("offline")),
                         pause=lambda s: None)
        state = json.loads((root / CITY / "harvest-state.json").read_text())
        self.assertNotIn("trulia:rent", state["publishers"])
        self.assertIn("movoto", state["publishers"])
        self.assertFalse(any(n.get("mode") == "rent" for n in state["attention"]))


class ReviewRegressionTests(WatchCase):
    """The independent review's cases (scratchpad watch-review/t1, t2b, t5), each now refused or handled."""

    def bare(self, when, rows, total, scope="full", source="s", **kw):
        return self.watch.record_read(source, CITY, MODE, scope, when, when, rows, 5, 5, total, **kw)

    def statuses(self):
        return [r["status"] for r in self.watch.records[CM].values()]

    def test_a_sweep_short_of_the_total_never_removes(self):   # t1 A
        rows = [listing(n) for n in range(100)]
        self.bare(at(1), rows, 100)
        for day in (8, 15):
            self.assertEqual(self.bare(at(day), rows[:86], 100)["why"], "fewer listings than the reported total")
        self.assertEqual(self.statuses().count("removed"), 0)
        self.assertEqual(self.statuses().count("pending"), 0)

    def test_misses_need_twenty_hours_as_well_as_another_date(self):   # t1 B
        rows = [listing(n) for n in range(100)]
        self.bare(at(1), rows, 100)
        self.bare(at(2, 4) + timedelta(minutes=55), rows[:95], 95)   # 23:55 local
        self.bare(at(2, 5) + timedelta(minutes=15), rows[:95], 95)   # 00:15 local, the next date
        self.assertEqual(self.statuses().count("removed"), 0)
        self.assertEqual(len(self.rec(99)["misses"]["s"]), 1)
        self.bare(at(3, 6), rows[:95], 95)                           # 25 h later: counts
        self.assertEqual(self.statuses().count("removed"), 5)

    def test_the_baseline_moves_after_consistent_reads_but_not_for_a_one_off(self):   # t1 C, G
        rows = [listing(n) for n in range(130)]
        for day in (1, 2, 3):
            self.bare(at(day), rows[:100], 100)
        outcomes = [self.bare(at(d), rows[:24], 130, scope="incremental")["outcome"] for d in (4, 5, 6, 7)]
        self.assertEqual(outcomes, ["partial", "partial", "clean", "clean"])   # a new level after 3 reads on 3 days
        self.watch = lw.Watch(self.dir / "g")
        self.bare(at(1), [], 0)
        self.assertEqual(self.bare(at(2), rows[:100], 100)["outcome"], "partial")   # a one-off jump from 0
        self.assertEqual(self.bare(at(3), rows[:3], 3)["outcome"], "partial")

    def test_two_sources_that_disagree_on_price_are_not_a_price_change(self):   # t1 D
        for day in range(1, 7):
            src = "x" if day % 2 else "y"
            self.watch.record_read(src, CITY, "for_sale", "sample", at(day), at(day),
                                   [{"id": f"u-{src}", "address": "5 Example St, Philadelphia, PA 19103",
                                     "price": 300000 if src == "x" else 299900}], 1, 1)
        rec, = self.watch.records[f"{CITY}/for_sale"].values()
        self.assertEqual(rec["prices"], [["2026-12-01", 300000]])
        self.assertEqual(rec["sourcePrices"]["y"], [["2026-12-02", 299900]])
        self.assertFalse([e for e in self.watch.events if e["type"] == "price_change"])
        # y then really changes its price: that is the listing's price now
        self.watch.record_read("y", CITY, "for_sale", "sample", at(8), at(8),
                               [{"id": "u-y", "address": "5 Example St, Philadelphia, PA 19103", "price": 289000}], 1, 1)
        self.assertEqual(rec["prices"][-1], ["2026-12-08", 289000])
        change, = [e for e in self.watch.events if e["type"] == "price_change"]
        self.assertEqual((change["old"], change["new"], change["source"]), (300000, 289000, "y"))

    def test_left_censoring_first_sweep_source_date_and_position(self):   # t1 E
        rows = [listing(n) for n in range(100)]
        first = self.bare(at(1), rows[:85], 100)   # 85 of 100: neither clean nor counting
        self.assertEqual((first["outcome"], first["counts"]), ("partial", False))
        self.bare(at(8), rows, 100)
        rec = self.watch.records[CM]["mls:TEST0095"]
        self.assertEqual((rec["leftCensored"], rec["censorBasis"]), (True, "first sweep"))
        # after a clean sweep: a newcomer at the top is new; one behind pre-watch listings is older than the watch
        late = [listing(200)] + rows[:50] + [listing(201)] + rows[50:]
        self.bare(at(15), late, 102)
        self.assertEqual(self.watch.records[CM]["mls:TEST0200"]["leftCensored"], False)
        self.assertEqual((self.watch.records[CM]["mls:TEST0201"]["leftCensored"],
                          self.watch.records[CM]["mls:TEST0201"]["censorBasis"]), (True, "position"))
        hinted = [listing(202, updatedAt=lw._iso(at(1) - timedelta(days=3)))] + late
        self.bare(at(16), hinted, 103)
        self.assertEqual(self.watch.records[CM]["mls:TEST0202"]["censorBasis"], "source date")
        self.watch.record_read("q", CITY, "for_sale", "sample", at(1), at(1), [listing(1, mls=False)], 1, 1)
        self.watch.record_read("q", CITY, "for_sale", "sample", at(2), at(2), [listing(2, mls=False)], 1, 1)
        self.assertEqual(self.watch.records[f"{CITY}/for_sale"]["home:102 EXAMPLE ST 19103"]["leftCensored"], "unknown")

    def test_relist_without_a_listing_service_number(self):   # t1 F
        rows = [listing(n, mls=False) for n in range(10, 100)]
        a = listing(1, mls=False)
        self.bare(at(1), [a] + rows, 91)
        self.bare(at(2), rows, 90)
        self.bare(at(3), rows, 90)
        self.bare(at(5), [{**a, "id": "NEW"}] + rows, 91)
        recs = {k: r for k, r in self.watch.records[CM].items() if k.startswith("home:101 EXAMPLE")}
        self.assertEqual({k: (r["status"], r["relistOf"]) for k, r in recs.items()},
                         {"home:101 EXAMPLE ST 19103": ("removed", None),
                          "home:101 EXAMPLE ST 19103 ~2": ("active", "home:101 EXAMPLE ST 19103")})

    def test_days_listed_excludes_the_off_market_gap(self):
        self.full(at(1), [listing(1), listing(2)])
        self.full(at(2), [listing(2)])
        self.full(at(3), [listing(2)])
        for day in range(4, 9):
            self.full(at(day), [listing(2)])
        self.full(at(9), [listing(1), listing(2)])        # the same number back after removal
        self.full(at(10), [listing(1), listing(2)])
        view = self.watch.listing_view(CM, self.rec(1))
        self.assertEqual(view["daysListed"], 3)             # days 1, 9 and 10; not 2-8
        self.assertEqual(len(self.rec(1)["spans"]), 2)

    def test_a_late_segment_is_replayed_in_time_order_and_a_corrupt_one_is_skipped(self):   # t5
        t = at(1)
        self.watch.record_read("s", CITY, MODE, "full", t, t, [{"id": "1", "price": 1000}], 1, 1, 1)
        self.watch.commit(t)
        self.watch.record_read("s", CITY, MODE, "full", t + timedelta(days=1), t, [{"id": "1", "price": 1200}], 1, 1, 1)
        p2 = self.watch.commit(t + timedelta(days=1))
        hidden = p2.with_suffix(".hide")
        p2.rename(hidden)
        stale = lw.Watch(self.dir)   # a writer that never saw p2
        stale.record_read("s", CITY, MODE, "incremental", t + timedelta(days=2), t, [{"id": "1", "price": 1000}], 1, 1, 1)
        stale.commit(t + timedelta(days=2))
        hidden.rename(p2)
        (p2.parent / "20261231T000000Z-deadbeef.json.gz").write_bytes(b"\x1f\x8bgarbage")
        warnings = []
        replay = lw.Watch(self.dir, warn=warnings.append)
        rec, = replay.records[CM].values()
        self.assertEqual([p for _, p in rec["prices"]], [1000, 1200, 1000])   # no roll-back
        self.assertEqual(replay.quarantined, ["20261231T000000Z-deadbeef.json.gz"])
        self.assertTrue(warnings and "/" not in warnings[0])

    def test_compaction_folds_old_months_and_replays_the_same(self):
        for day in range(1, 6):
            self.full(at(day), [listing(1), listing(2, price=1500 + day)])
            self.watch.commit(at(day))
        self.full(at(40), [listing(1), listing(2)])         # January
        self.watch.commit(at(40))
        before = lw.Watch(self.dir)
        snap = lw.compact(self.dir, at(40))
        self.assertIsNotNone(snap)
        self.assertEqual(len(list(self.dir.glob("segments/2026-12/*"))), 0)   # folded into the snapshot
        after = lw.Watch(self.dir)
        self.assertEqual((after.records, after.reads, after.events), (before.records, before.reads, before.events))
        self.assertIsNone(lw.compact(self.dir, at(41)))                       # once per month

    def test_mid_sweep_insertion_and_page_size_are_detected_by_the_reader(self):   # t2b
        state = {"list": list(range(1000, 952, -1)), "insert": None}

        def watch_page(n, city, mode):
            if n == 2 and state["insert"] and state["list"][0] != state["insert"]:
                state["list"] = [state["insert"]] + state["list"]   # a rental listed during the sweep
            rows = [{"id": f"P{i}", "mls": f"T{i:05d}", "price": 1500} for i in state["list"][(n - 1) * 30:n * 30]]
            return {"rows": rows, "total": len(state["list"]), "lastPage": 1}   # a wrong page-count hint
        src = SimpleNamespace(NAME="Fake", HOST="https://h.test", WATCH={"rent": {"paths": {CITY: "/r/"}}},
                              watch_url=lambda c, m, n: n, watch_page=watch_page)
        with patch.dict(lw.PROVIDERS, {"fake": src}):
            read = lambda d: lw.watch_source(self.watch, "fake", CITY, MODE, load=lambda u: u, pause=lambda s: None,
                                             scope="full", clock=lambda: at(d), log=lambda t: None)
            first = read(1)
            self.assertEqual((first["outcome"], first["rowsSeen"], first["pagesRead"]), ("clean", 48, 2))   # 30 + 18
            state["insert"] = 2000
            second = read(8)
            self.assertEqual((second["outcome"], second["why"]), ("partial", "total changed during the sweep"))
            state["insert"] = None
            del state["list"][-1]   # the oldest really leaves
            for day in (15, 16):
                read(day)
        statuses = {k: r["status"] for k, r in self.watch.records[CM].items()}
        self.assertEqual([k for k, v in statuses.items() if v == "removed"], ["mls:T00953"])

    def test_crawl_delay_cap_budget_and_saved_attempt(self):
        site = {n: index([listing(2 * n), listing(2 * n + 1)], 20) for n in range(1, 11)}
        with patch.dict(lw.PROVIDERS, {"fake": fake_source(site)}):
            calls = []
            read = lw.watch_source(self.watch, "fake", CITY, MODE, load=calls.append, robots=AllowAll(delay=math.inf),
                                   clock=lambda: at(1), log=lambda t: None)
            self.assertEqual((read["outcome"], read["refusal"], calls), ("refused", "crawl-delay", []))
            ticks = iter(range(0, 10_000, 100))
            read = lw.watch_source(self.watch, "fake", CITY, MODE, load=lambda u: site[int(u.rsplit("p", 1)[1])],
                                   pause=lambda s: None, robots=AllowAll(delay=30), clock=lambda: at(2),
                                   log=lambda t: None, budget=450, monotonic=lambda: next(ticks))
        self.assertEqual((read["outcome"], read["why"]), ("partial", "time budget"))
        replay = lw.Watch(self.dir)   # the attempt was saved before the sweep began
        self.assertTrue(any(seg for seg in self.dir.glob("segments/*/*")))
        self.assertEqual(replay.sources["watch:fake:rent"]["fullAttemptAt"], lw._iso(at(2)))
        self.assertEqual(lw.plan_scope(replay, "fake", CITY, MODE, at(2, 20)), "incremental")
        with self.assertRaises(feed.CrawlDelayTooLong):
            feed.gap(AllowAll(delay=math.inf), "https://h.test/", 1)
        self.assertEqual(feed.gap(AllowAll(delay=60), "https://h.test/", 1), 60)

    def test_logs_and_errors_name_no_source_or_link(self):
        lines = []
        site = {1: index([listing(1)], 1), 2: OSError("https://www.coldwellbankerhomes.com/x refused")}
        with patch.dict(lw.PROVIDERS, {"coldwell_banker": fake_source(site)}):
            lw.watch_source(self.watch, "coldwell_banker", CITY, MODE,
                            load=lambda u: site[int(u.rsplit("p", 1)[1])] if not isinstance(site[int(u.rsplit("p", 1)[1])], Exception) else (_ for _ in ()).throw(site[2]),
                            pause=lambda s: None, clock=lambda: at(1), log=lines.append, scope="full")
        text = " ".join(lines)
        self.assertEqual(lw.check_public(text), [])
        with patch("sys.stderr") as err, patch.object(lw, "_run", side_effect=KeyError("coldwell_banker")):
            self.assertEqual(lw.main(["views", "--watch", str(self.dir), "--out", str(self.dir / "v")]), 1)
        printed = "".join(str(c.args[0]) for c in err.write.call_args_list if c.args)
        self.assertIn("listing watch views: stopped (KeyError)", printed)
        self.assertEqual(lw.check_public(printed), [])


class SecondReviewTests(WatchCase):
    """The second review (watch-review/t6, t7, churn, mem): items A-F."""

    def sweep(self, when, rows, total_start, total_end=None, source="s", **kw):
        return self.watch.record_read(source, CITY, MODE, "full", when, when, rows, 5, 5, total_start,
                                      total_end=total_end, **kw)

    def test_a_sweeps_count_with_a_small_slack_and_clean_stays_strict(self):
        rows = [listing(n) for n in range(100)]
        self.sweep(at(1), rows, 100)
        churned = self.sweep(at(4), rows[:99], 100, 101)   # one listing skipped by a page shift, totals moved
        self.assertEqual((churned["outcome"], churned["counts"]), ("partial", True))
        short = self.sweep(at(5), rows[:89], 100)          # 11 short of the total: does not count
        self.assertEqual(short["counts"], False)
        unfinished = self.watch.record_read("s", CITY, MODE, "full", at(6), at(6), rows[:99], 6, 5, 100)
        self.assertEqual(unfinished["counts"], False)      # did not reach the end of the results
        self.assertEqual(self.rec(99)["status"], "pending")
        self.sweep(at(8), rows[:99], 100, 99)              # a second counting sweep 20+ hours later: removed
        self.assertEqual(self.rec(99)["status"], "removed")
        entry, = lw.health(self.watch, at(8, 18))["sources"]
        self.assertEqual(entry["cleanDays7"], 0)           # the health file keeps the strict flag
        # days listed count days with a clean read or a sweep that counts: 1, 4 and 8 (not the short sweeps)
        self.assertEqual(self.watch.listing_view(CM, self.rec(1))["daysListed"], 3)

    def test_a_schedule_monday_and_thursday_with_next_day_retry(self):
        rows = [listing(n) for n in range(30)]
        monday = datetime(2026, 12, 7, 15, tzinfo=timezone.utc)   # a Monday
        plan = lambda when: lw.plan_scope(self.watch, "s", CITY, MODE, when)
        self.assertEqual(plan(monday), "full")             # nothing has counted yet
        self.sweep(monday, rows[:10], 30)                  # did not count
        self.assertEqual(plan(monday + timedelta(hours=5)), "incremental")   # not within 20 hours of an attempt
        self.assertEqual(plan(monday + timedelta(days=1)), "full")           # retried Tuesday
        self.sweep(monday + timedelta(days=1), rows, 30)                     # counts
        self.assertEqual([plan(monday + timedelta(days=d)) for d in (2, 3)], ["incremental", "full"])   # Wed, Thu
        self.sweep(monday + timedelta(days=3), rows, 30)                     # Thursday's sweep counts
        self.assertEqual([plan(monday + timedelta(days=d)) for d in (4, 5, 6, 7)],
                         ["incremental", "incremental", "incremental", "full"])   # Fri-Sun, then Monday

    def test_c_late_full_reads_never_crash_replay(self):   # t6
        rows = [listing(n) for n in range(100)]
        oct_ = lambda d: datetime(2026, 10, d, 15, tzinfo=timezone.utc)
        self.sweep(oct_(1), rows, 100)
        self.watch.commit(oct_(1))
        self.sweep(oct_(20), rows, 100)
        self.watch.commit(oct_(20))
        self.assertIsNotNone(lw.compact(self.dir, datetime(2026, 11, 9, tzinfo=timezone.utc)))
        for d in (5, 6):   # stale writers' sweeps from before the snapshot's last read, missing listings 0-4
            stale = lw.Watch(self.dir / f"stale{d}")
            stale.sweep = None
            stale.record_read("s", CITY, MODE, "full", oct_(d), oct_(d), rows[5:], 5, 5, 95)
            path = stale.commit(oct_(d))
            target = self.dir / "segments" / path.parent.name / path.name
            target.parent.mkdir(parents=True, exist_ok=True)
            path.rename(target)
        replay = lw.Watch(self.dir)
        self.assertEqual(replay.late, 2)
        self.assertEqual(replay.failed, 0)
        self.assertEqual({replay.records[CM][f"mls:TEST{n:04d}"]["status"] for n in range(5)}, {"active"})
        # and any ordering of the segments replays without raising
        for order in (sorted, lambda xs: sorted(xs, reverse=True)):
            with patch.object(lw.Watch, "_segments", lambda self, o=order: o((self.root / "segments").glob("*/*.json.gz"))):
                lw.Watch(self.dir)

    def test_b_open_uses_the_snapshot_list_and_no_compaction_after_a_skip(self):
        for day in range(1, 4):
            self.full(at(day), [listing(1)])
            self.watch.commit(at(day))
        snap = lw.compact(self.dir, at(40))
        self.assertIsNotNone(snap)
        # a damaged newer snapshot: the loader falls back to the newest one that parses
        (self.dir / "snapshots" / "2027-02-ffffffff.json.gz").write_bytes(b"not gzip")
        warnings = []
        replay = lw.Watch(self.dir, warn=warnings.append)
        self.assertEqual(replay.snapshot_name, snap.name)
        self.assertEqual(replay.quarantined, ["2027-02-ffffffff.json.gz"])
        with patch("sys.stdout"):
            self.assertEqual(lw.main(["snapshot-covers", str(snap)]), 0)
        # anything skipped (here, or by the vault script in skipped.txt) blocks compaction
        (self.dir / "snapshots" / "2027-02-ffffffff.json.gz").unlink()
        self.full(at(41), [listing(1)])
        self.watch.commit(at(41))
        (self.dir / "skipped.txt").write_text("20270101T000000Z-00000000.json.gz\n")
        self.assertIsNone(lw.compact(self.dir, at(75)))
        (self.dir / "skipped.txt").write_text("")
        self.assertIsNotNone(lw.compact(self.dir, at(75)))
        self.assertEqual(len(list(self.dir.glob("snapshots/*.json.gz"))), 1)   # superseded snapshot deleted
        self.assertNotIn("compact", feed.WatchBuffer.apply.__code__.co_names)  # the harvest never compacts

    def test_d_archive_moves_long_gone_listings_out_of_the_live_state(self):
        self.full(at(1), [listing(1), listing(2)])
        self.full(at(2), [listing(2)])
        self.full(at(3), [listing(2)])
        self.watch.commit(at(3))
        for day in (100, 101):
            self.full(at(day), [listing(2)])
            self.watch.commit(at(day))
        self.assertIsNotNone(lw.compact(self.dir, at(140)))
        live = lw.Watch(self.dir)
        self.assertNotIn("mls:TEST0001", live.records[CM])
        self.assertIn("mls:TEST0002", live.records[CM])
        archive, = self.dir.glob("archive/*.json.gz")
        with gzip.open(archive, "rt") as f:
            kept = json.load(f)
        self.assertIn("mls:TEST0001", kept["records"][CM])
        self.assertEqual({e["type"] for e in kept["events"]}, {"first_seen", "absent_clean", "removed"})

    def test_e_a_crawl_delay_the_sweep_cannot_finish_is_refused_up_front(self):
        site = {n: index([listing(2 * n), listing(2 * n + 1)], 200, ) for n in range(1, 101)}
        for n in site:
            site[n]["hasNext"] = n < 100
        with patch.dict(lw.PROVIDERS, {"fake": fake_source(site)}):
            calls = []

            def load(url):
                calls.append(url)
                return site[int(url.rsplit("p", 1)[1])]
            read = lw.watch_source(self.watch, "fake", CITY, MODE, load=load, pause=lambda s: None,
                                   robots=AllowAll(delay=30), clock=lambda: at(1), log=lambda t: None, budget=600)
            self.assertEqual((read["refusal"], len(calls)), ("crawl-delay", 1))   # 100 pages x 30 s > 10 minutes
            calls.clear()
            read = lw.watch_source(self.watch, "fake", CITY, MODE, load=load, pause=lambda s: None,
                                   robots=AllowAll(delay=30), clock=lambda: at(2), log=lambda t: None, budget=600)
        refused = [r for r in self.watch.reads if r["refusal"] == "crawl-delay"]
        self.assertEqual(len(refused), 2)                  # day 2: refused before any request ...
        self.assertEqual(read["scope"], "incremental")     # ... and the newest pages read instead
        self.assertEqual(calls[0], "https://h.test/r/p1")

    def test_f_the_end_comes_from_the_pages_own_pagination(self):
        pinned = [listing(90 + n, status="Coming Soon", pinned=True) for n in range(3)]
        site = {1: {**index(pinned + [listing(1), listing(2)], 7), "hasNext": True},   # page 1 carries 3 extra cards
                2: {**index([listing(3), listing(4)], 7), "hasNext": False}}
        with patch.dict(lw.PROVIDERS, {"fake": fake_source(site)}):
            calls = []
            read = lw.watch_source(self.watch, "fake", CITY, MODE, load=lambda u: calls.append(u) or site[int(u.rsplit("p", 1)[1])],
                                   pause=lambda s: None, clock=lambda: at(1), log=lambda t: None)
        self.assertEqual((read["reachedEnd"], read["pagesRead"], read["counts"], len(calls)), (True, 2, True, 2))

    def test_d_memory_stays_bounded(self):   # mem.py, scaled down
        import resource
        t = at(1)
        for d in range(5):
            rows = [{"id": f"u{d}-{i}", "address": f"{d * 1000 + i} Example St, Philadelphia, PA 19103", "price": 300000 + i}
                    for i in range(1000)]
            self.watch.record_read("s", CITY, "for_sale", "sample", t + timedelta(days=d), t + timedelta(days=d), rows, 1, 1)
        self.watch.commit(t + timedelta(days=5))
        before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        lw.Watch(self.dir)
        self.assertLess(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - before, 200_000)   # KB


# ---- the second rental source, on hand-made pages -------------------------------------------------------------

DETAILS = '<p class="unit-details">{}</p>'


def ocf_card(slug, title, price, avail="Now", hood="Example Hill", details="<span>2</span> bds | <span>1</span> ba",
             building=False, featured=False):
    kind = "buildings" if building else "rentals"
    return (f'<a class="rental{" building" if building else ""}" href="https://www.ocfrealty.com/{kind}/{slug}/">'
            f'<div class="rental-image">{"<span class=featured-text>Featured</span>" if featured else ""}</div>'
            f'<div class="rental-info"><div class="unit-deets"><h5 class="unit-address">{title}</h5>'
            f'<p class="unit-neighborhood">{hood}{" - View Building" if building else ""}</p>'
            f'{"" if building else DETAILS.format(details)}</div>'
            f'<div class="bottom-bar-deets"><p class="unit-price">{price}</p><p class="unit-avail">Available: {avail}</p>'
            f'</div></div></a>')


def ocf_page(cards, page, pages, per_page=3):
    return Page('<form action="/rentals/" method="GET" id="page-params">' + "".join(cards)
                + f'<select name="per-page"><option value="{per_page}" selected>{per_page}/page</option></select>'
                + f'<p>Viewing page {page} of {pages}</p></form>')


class OcfAdapterTests(unittest.TestCase):
    def test_cards_ranges_buildings_and_pagination(self):
        page = ocf_page([ocf_card("example-lofts", "Example Lofts: 10 Example St", "$1450 - 1990/mo", building=True,
                                  featured=True),
                         ocf_card("12-example-st-unit-2", "12 Example St, Unit 2", "$2,295/mo", avail="Jan 2",
                                  details="<span>3</span> bds | <span>2</span> ba | <span>1</span> hba | <span>1500</span> sqft"),
                         ocf_card("14-example-st-commercial", "14 Example St, Commercial", "$1,500/mo", details="")], 1, 2)
        result = ocf.watch_page(page, CITY, MODE)
        self.assertEqual((result["total"], result["hasNext"], result["pageCount"]), (None, True, 2))
        building, unit, shop = result["rows"]
        self.assertEqual(building, {"id": "/buildings/example-lofts/", "url": "https://www.ocfrealty.com/buildings/example-lofts/",
                                    "address": "10 Example St, Philadelphia, PA", "kind": "building",
                                    "neighborhood": "Example Hill", "available": "Now", "pinned": True,
                                    "priceLow": 1450, "priceHigh": 1990})
        self.assertEqual((unit["kind"], unit["unit"], unit["price"], unit["beds"], unit["baths"], unit["sqft"],
                          unit["available"]), ("unit", "2", 2295, 3, 2.5, 1500, "Jan 2"))
        self.assertEqual(feed.home_key(unit["address"]), "12 EXAMPLE ST #2")
        self.assertEqual(shop["kind"], "commercial")
        self.assertEqual(ocf.watch_url(CITY, MODE, 1), "https://www.ocfrealty.com/rentals/")
        self.assertEqual(ocf.watch_url(CITY, MODE, 3), "https://www.ocfrealty.com/rentals/?page=3")
        self.assertFalse(ocf.watch_page(ocf_page([ocf_card("a", "1 Example St", "$900/mo")], 2, 2), CITY, MODE)["hasNext"])

    def test_shape_changes_are_parse_errors(self):
        with self.assertRaises(ValueError):
            ocf.watch_page(Page("<html>no pagination</html>"), CITY, MODE)
        with self.assertRaises(ValueError):   # a page before the last with fewer cards than it says it holds
            ocf.watch_page(ocf_page([ocf_card("a", "1 Example St", "$900/mo")], 1, 2), CITY, MODE)


class OcfWatchTests(WatchCase):
    def site(self, units):
        """Pages of 3 cards over the given (slug, title, price) units, plus one building card on page 1."""
        cards = [ocf_card("example-lofts", "Example Lofts: 10 Example St", "$1500 - 1800/mo", building=True, featured=True)]
        cards += [ocf_card(slug, title, price) for slug, title, price in units]
        pages = [cards[i:i + 3] for i in range(0, len(cards), 3)]
        return {n + 1: ocf_page(p, n + 1, len(pages)) for n, p in enumerate(pages)}

    def read(self, site, when, zip_lookup=None):
        calls, pauses = [], []

        def load(url):
            calls.append(url)
            return site[int(url.split("page=")[1]) if "page=" in url else 1]
        read = lw.watch_source(self.watch, "ocf", CITY, MODE, load=load, pause=pauses.append, robots=AllowAll(),
                               clock=lambda: when, log=lambda t: None, zip_lookup=zip_lookup)
        return read, calls, pauses

    def units(self, n, skip=()):
        return [(f"{20 + i}-example-st-unit-1", f"{20 + i} Example St, Unit 1", f"${1000 + i}/mo") for i in range(n) if i not in skip]

    def test_every_run_is_a_full_sweep_and_counts_with_a_small_slack(self):
        read, calls, pauses = self.read(self.site(self.units(59)), at(1))   # 60 cards over 20 pages
        self.assertEqual((read["scope"], read["counts"], read["pagesRead"], len(calls)), ("full", True, 20, 20))
        self.assertTrue(all(p >= 3.75 for p in pauses))   # OCF's 5 s interval with 25% jitter
        self.assertEqual(lw.plan_scope(self.watch, "ocf", CITY, MODE, at(1, 18)), "full")   # every run
        read, _, _ = self.read(self.site(self.units(59, skip={3})), at(2))   # one gone
        self.assertTrue(read["counts"])
        read, _, _ = self.read(self.site(self.units(59, skip={3, 4, 5})), at(3))   # stock wanders: still counts
        self.assertTrue(read["counts"])
        rec = self.watch.records[CM]["home:23 EXAMPLE ST #1"]
        self.assertEqual(rec["status"], "pending")   # this source needs three counting sweeps without it
        self.read(self.site(self.units(59, skip={3})), at(4, 20))
        self.assertEqual(rec["status"], "removed")
        self.assertEqual(rec["removedBetween"], [lw._iso(at(1)), lw._iso(at(2))])
        read, _, _ = self.read(self.site(self.units(20)), at(6))   # under half the recent level: a broken read
        self.assertFalse(read["counts"])
        self.assertEqual(self.watch.records[CM]["home:70 EXAMPLE ST #1"]["status"], "active")
        self.assertEqual(self.watch.records[CM]["home:70 EXAMPLE ST #1"]["misses"], {})

    def test_ranges_buildings_and_merging_with_the_other_source_by_zip(self):
        zips = {"20 Example St, Unit 1, Philadelphia, PA": "19103"}
        self.read(self.site(self.units(2)), at(1), zip_lookup=lambda a: zips.get(a))
        # the other source lists 20 Example St #1 with its ZIP and an MLS number: one listing
        self.watch.record_read("coldwell_banker", CITY, MODE, "incremental", at(1, 18), at(1, 18),
                               [{"id": "9", "mls": "TEST0009", "address": "20 Example St #1, Philadelphia, PA 19103",
                                 "zip": "19103", "price": 1000}], 1, 1, 1)
        keys = set(self.watch.records[CM])
        self.assertIn("home:20 EXAMPLE ST #1 19103", keys)
        merged = self.watch.records[CM]["home:20 EXAMPLE ST #1 19103"]
        self.assertEqual(set(merged["lastSeen"]), {"ocf", "coldwell_banker"})
        self.assertIn("home:21 EXAMPLE ST #1", keys)   # no ZIP found: kept apart, not guessed
        building = self.watch.records[CM]["id:ocf:/buildings/example-lofts/"]
        self.assertEqual((building["kind"], building["placeKey"], building["prices"]), ("building", "10 EXAMPLE ST", []))
        self.assertEqual(building["rentRanges"]["ocf"], [["2026-12-01", 1500, 1800]])
        site = self.site(self.units(2))
        site[1] = ocf_page([ocf_card("example-lofts", "Example Lofts: 10 Example St", "$1550 - 1900/mo", building=True)]
                           + [ocf_card(s, t, p) for s, t, p in self.units(2)], 1, 1, per_page=3)
        self.read(site, at(2))
        self.assertEqual(building["rentRanges"]["ocf"][-1], ["2026-12-02", 1550, 1900])
        self.assertFalse([e for e in self.watch.events if e["type"] == "price_change"])   # a range is not a unit price

    def test_zip_lookup_uses_only_unambiguous_city_records(self):
        store = self.dir / "store"
        (store / "_lookups").mkdir(parents=True)
        (store / "_lookups" / "philadelphia_address_records.json").write_text(json.dumps({"addresses": {
            "20 EXAMPLE ST": {"parcels": [{"zip": "19103"}, {"zip": "19103-1234"}]},
            "30 EXAMPLE ST": {"parcels": [{"zip": "19103"}, {"zip": "19104"}]}}}))
        lookup = lw.zip_lookup_from(store, CITY)
        self.assertEqual(lookup("20 Example St, Unit 1, Philadelphia, PA"), "19103")
        self.assertIsNone(lookup("30 Example St, Philadelphia, PA"))   # two ZIPs: no guess
        self.assertIsNone(lookup("40 Example St, Philadelphia, PA"))
        self.assertIsNone(lw.zip_lookup_from(self.dir / "nowhere", CITY))


class ThirdReviewTests(WatchCase):
    """The third review (watch-review/r3_sweep, r3_ocf, r3_late, r3_archive, r3_growth): items 1-7."""

    def test_1_small_source_counts_while_stock_wanders_and_floors_a_broken_read(self):   # r3_ocf
        import random
        rng = random.Random(5)
        stock, nxt = list(range(70)), 70
        row = lambda i: {"id": f"/rentals/u{i}/", "address": f"{i} Example St, Philadelphia, PA", "kind": "unit", "price": 1500}
        live_removed, stalls = 0, 0
        for d in range(120):
            for _ in range(rng.randint(0, 4)):
                stock.insert(0, nxt)
                nxt += 1
            stock = [x for x in stock if rng.random() > 2 / 70]
            if d == 30:
                stock = stock[:-5]
            when = at(1) + timedelta(days=d)
            read = self.watch.record_read("ocf", CITY, MODE, "full", when, when, [row(i) for i in stock], 5, 5, None,
                                          reached_end=True, slack={"share": 0.02, "min": 1}, absent_reads=3)
            stalls += not read["counts"]
        live = {f"/rentals/u{i}/" for i in stock}
        live_removed = sum(r["status"] == "removed" and r["ids"]["ocf"] in live for r in self.watch.records[CM].values())
        self.assertEqual((stalls, live_removed), (0, 0))
        broken = self.watch.record_read("ocf", CITY, MODE, "full", at(200), at(200), [row(i) for i in stock[:20]], 5, 5,
                                        None, reached_end=True, slack={"share": 0.02, "min": 1}, absent_reads=3)
        self.assertFalse(broken["counts"])   # under half the recent level of complete sweeps
        self.assertEqual(ocf.WATCH["rent"]["absentReads"], 3)

    def test_2_a_late_read_never_changes_price_status_or_removal(self):   # r3_late
        oct_ = lambda d: datetime(2026, 10, d, 15, tzinfo=timezone.utc)
        stale = lw.Watch(self.dir / "stale")
        stale.record_read("x", CITY, MODE, "sample", oct_(3), oct_(3), [listing(1, price=1000)], 1, 1)
        stale.record_read("y", CITY, "for_sale", "sample", oct_(3), oct_(3),
                          [{"id": "u", "address": "5 Example St, Philadelphia, PA 19103", "price": 300000}], 1, 1)
        late = stale.commit(oct_(3))
        rows = [listing(n, price=1000) for n in range(1, 40)]
        for when, rs in ((oct_(1), rows), (oct_(10), [listing(1, price=1200)] + rows[1:]), (oct_(20), rows[1:]), (oct_(24), rows[1:])):
            self.watch.record_read("x", CITY, MODE, "full", when, when, rs, 2, 2, len(rs))
            self.watch.commit(when)
        for when, price in ((oct_(2), 300000), (oct_(11), 290000)):
            self.watch.record_read("y", CITY, "for_sale", "sample", when, when,
                                   [{"id": "u", "address": "5 Example St, Philadelphia, PA 19103", "price": price}], 1, 1)
            self.watch.commit(when)
        lw.compact(self.dir, datetime(2026, 11, 9, tzinfo=timezone.utc))
        (self.dir / "segments" / "2026-10").mkdir(parents=True, exist_ok=True)
        late.rename(self.dir / "segments" / "2026-10" / late.name)
        replay = lw.Watch(self.dir)
        rec = replay.records[CM]["mls:TEST0001"]
        self.assertEqual((rec["status"], [p for _, p in rec["prices"]]), ("removed", [1000, 1200]))
        sale, = replay.records[f"{CITY}/for_sale"].values()
        self.assertEqual([p for _, p in sale["prices"]], [300000, 290000])
        self.assertEqual(replay.late, 2)

    def test_3_only_removed_listings_are_archived_and_a_resighting_restores_history(self):   # r3_archive
        rows = [listing(n) for n in range(1, 30)]
        aug = lambda m, d: datetime(2026, m, d, 15, tzinfo=timezone.utc)
        self.watch.record_read("s", CITY, MODE, "full", aug(8, 1), aug(8, 1), rows, 1, 1, 29)
        self.watch.record_read("s", CITY, MODE, "full", aug(8, 5), aug(8, 5), rows[1:], 1, 1, 28)
        self.watch.record_read("s", CITY, MODE, "full", aug(8, 9), aug(8, 9), rows[1:], 1, 1, 28)
        self.watch.commit(aug(8, 9))
        for m, d in ((9, 1), (10, 1), (10, 20)):   # the only source refuses from September on
            self.watch.record_read("s", CITY, MODE, "full", aug(m, d), aug(m, d), (), None, 0, None, refusal="403")
            self.watch.commit(aug(m, d))
        self.assertIsNotNone(lw.compact(self.dir, aug(11, 9)))
        live = lw.Watch(self.dir)
        self.assertNotIn("mls:TEST0001", live.records[CM])   # removed on Aug 9, past the window: archived
        self.assertIn("mls:TEST0001", live.archived[CM])
        self.assertEqual(live.records[CM]["mls:TEST0002"]["status"], "active")   # never removed: stays live
        view = live.listing_view(CM, live.records[CM]["mls:TEST0002"])
        self.assertTrue(view["stale"])
        live.record_read("s", CITY, MODE, "full", aug(11, 12), aug(11, 12), rows, 1, 1, 29)
        back, kept = live.records[CM]["mls:TEST0001"], live.records[CM]["mls:TEST0002"]
        self.assertEqual((back["firstSeen"], back["removals"]), (lw._iso(aug(8, 1)), [[lw._iso(aug(8, 1)), lw._iso(aug(8, 5))]]))
        self.assertEqual(kept["firstSeen"], lw._iso(aug(8, 1)))
        self.assertNotIn("mls:TEST0001", live.archived[CM])
        # a new number at an archived listing's address and unit: linked as a relist (history stays archived)
        other = lw.Watch(self.dir)
        new = {**listing(1), "id": "P900", "mls": "TEST0900"}
        other.record_read("s", CITY, MODE, "full", aug(11, 13), aug(11, 13), [new] + rows[1:], 1, 1, 29)
        self.assertEqual(other.records[CM]["mls:TEST0900"]["relistOf"], "mls:TEST0001")

    def test_4_units_merge_only_on_the_same_full_unit(self):
        key = lambda a: lw._home_key(a, "19103")
        self.assertNotEqual(key("12 Example St, Unit 2 Rear, Philadelphia, PA"), key("12 Example St #2 Front, Philadelphia, PA"))
        self.assertEqual(key("12 Example St, Unit 02, Philadelphia, PA"), key("12 Example St #2, Philadelphia, PA 19103"))
        self.assertIsNone(key("12 Example St, Unit 1 & 2, Philadelphia, PA"))
        self.assertIsNone(key("12 Example St #1-2, Philadelphia, PA"))
        self.assertEqual(feed.home_key("12 Example St, Unit 2 Rear, Philadelphia, PA 19103"), "12 EXAMPLE ST #2 19103")  # unchanged
        self.watch.record_read("a", CITY, MODE, "incremental", at(1), at(1),
                               [{"id": "1", "address": "12 Example St, Unit 2 Rear, Philadelphia, PA", "zip": "19103", "price": 900}], 1, 1, 1)
        self.watch.record_read("b", CITY, MODE, "incremental", at(1), at(1),
                               [{"id": "2", "address": "12 Example St #2 Front, Philadelphia, PA 19103", "zip": "19103", "price": 950},
                                {"id": "3", "address": "12 Example St, Unit 1 & 2, Philadelphia, PA", "zip": "19103", "price": 1900}], 1, 1, 2)
        self.assertEqual(len(self.watch.records[CM]), 3)

    def test_5_exactly_one_compactor(self):
        rent = (REPO / ".github/workflows/rent-watch.yml").read_text()
        pipe = (REPO / ".github/workflows/pipeline.yml").read_text()
        self.assertIn("vars.REALIST_RENT_WATCH == 'on'", rent.split("Compact old months")[1].split("run:")[0])
        self.assertIn('if [ "$RENT_WATCH" != on ]; then', pipe)
        self.assertIn("listing_watch compact", pipe)

    def test_6_unreadable_file_is_quarantined_after_three_runs_and_reads_apply_atomically(self):
        for day in range(1, 4):
            self.full(at(day), [listing(1)])
            self.watch.commit(at(day))
        bad = self.dir / "segments" / "2026-12" / "20261204T000000Z-00000000.json.gz"
        bad.write_bytes(b"not gzip")
        for run in range(3):
            self.assertIsNone(lw.compact(self.dir, at(40)))   # blocked while not yet quarantined
            w = lw.Watch(self.dir, warn=lambda t: None)
            w.note_unreadable(at(40 + run))
            w.commit(at(40 + run))
        warnings = []
        snap = lw.compact(self.dir, at(43), warn=warnings.append)
        self.assertIsNotNone(snap)
        self.assertTrue(bad.exists())   # left out of the snapshot: every run still tries it and warns
        later = lw.Watch(self.dir, warn=warnings.append)
        later.note_unreadable(at(44))
        self.assertTrue(any("quarantined" in w for w in warnings))
        # a read that fails halfway leaves nothing behind
        before = copy.deepcopy(later.records)
        events, reads = len(later.events), len(later.reads)
        rows = [listing(1, price=777), {"id": "boom", "address": ["not", "text"]}]   # fails after row 1 changed
        self.assertIsNone(later.record_read("src", CITY, MODE, "full", at(45), at(45), rows, 1, 1, 2))
        self.assertEqual((later.records, len(later.events), len(later.reads)), (before, events, reads))

    def test_7_promotion_cards_are_ignored_and_malformed_rentals_rejected(self):
        promo = '<a class="rental promo" href="https://www.ocfrealty.com/landlords/">List with us</a>'
        page = ocf_page([promo, ocf_card("a", "1 Example St", "$900/mo"), ocf_card("b", "2 Example St", "$950/mo")], 1, 2)
        self.assertEqual([r["id"] for r in ocf.watch_page(page, CITY, MODE)["rows"]], ["/rentals/a/", "/rentals/b/"])
        broken = '<a class="rental" href="https://www.ocfrealty.com/rentals/c/"><h5>3 Example St</h5></a>'   # no rent
        with self.assertRaises(ValueError):
            ocf.watch_page(ocf_page([broken, ocf_card("a", "1 Example St", "$900/mo"),
                                     ocf_card("b", "2 Example St", "$950/mo")], 1, 2), CITY, MODE)

    def test_r3_sweep_main_source_at_high_churn(self):   # r3_sweep, scaled down
        import random
        rng = random.Random(3)
        site = {"lst": list(range(480)), "nxt": 480}

        def churn(n):
            for _ in range(n):
                site["lst"].insert(0, site["nxt"])
                site["nxt"] += 1
                del site["lst"][rng.randrange(len(site["lst"]))]

        def page(n):
            churn(rng.randint(0, 1))   # listings come and go during the sweep
            rows = site["lst"][(n - 1) * 24:n * 24]
            return {"rows": [{"id": str(i), "mls": f"T{i}", "price": 1500} for i in rows], "total": len(site["lst"]),
                    "hasNext": n * 24 < len(site["lst"])}
        src = SimpleNamespace(WATCH={"rent": {"paths": {CITY: "/r/"}}}, watch_url=lambda c, m, n: n,
                              watch_page=lambda p, c, m: page(p))
        when = datetime(2027, 1, 4, 13, 41, tzinfo=timezone.utc)
        full = counted = 0
        with patch.dict(lw.WATCH_ONLY, {"fake": src}):
            for d in range(42):
                churn(24)
                read = lw.watch_source(self.watch, "fake", CITY, MODE, load=lambda u: u, pause=lambda s: None,
                                       clock=lambda: when, log=lambda t: None, budget=10 ** 9)
                if read["scope"] == "full":
                    full, counted = full + 1, counted + bool(read["counts"])
                when += timedelta(days=1)
        live = set(map(str, site["lst"]))
        wrong = [k for k, r in self.watch.records[CM].items() if r["status"] == "removed" and r["ids"]["fake"] in live]
        self.assertEqual((counted, wrong), (full, []))
        self.assertGreaterEqual(full, 12)

    def test_r3_growth_for_sale_only(self):   # r3_growth, scaled down: replay stays quick
        import time as clock
        t0 = datetime(2027, 1, 1, 0, 23, tzinfo=timezone.utc)
        for d in range(10):
            when = t0 + timedelta(days=d)
            self.watch.record_read(f"s{d % 3}", CITY, "for_sale", "sample", when, when,
                                   [{"id": f"u{i}", "address": f"{i} Example St, Philadelphia, PA 19103", "price": 300000}
                                    for i in range(d * 25, d * 25 + 400)], 2, 2)
            self.watch.commit(when)
        start = clock.monotonic()
        replay = lw.Watch(self.dir)
        self.assertLess(clock.monotonic() - start, 10)
        self.assertEqual(sum(len(v) for v in replay.records.values()), 625)


class FourthReviewTests(WatchCase):
    """The fourth review (watch-review/r4_arch, r4_quar, r4_load)."""

    def ocf_sweep(self, when, extra):
        filler = [{"id": f"/rentals/f{i}/", "address": f"{200 + i} Other St, Philadelphia, PA 19103", "zip": "19103",
                   "kind": "unit", "price": 1000} for i in range(30)]
        self.watch.record_read("ocf", CITY, MODE, "full", when, when, extra + filler, 2, 2, None, reached_end=True,
                               slack={"share": 0.02, "min": 1}, absent_reads=3)
        self.watch.commit(when)

    def test_archived_keys_are_never_reused_or_overwritten(self):   # r4_arch
        day = lambda m, d: datetime(2026, m, d, 15, tzinfo=timezone.utc)
        a1 = {"id": "/rentals/a1/", "address": "10 Example St, Unit 2, Philadelphia, PA 19103", "zip": "19103",
              "kind": "unit", "price": 1500}
        a2 = {**a1, "id": "/rentals/a2/", "price": 1700}
        for when, extra in ((day(7, 1), [a1]), (day(7, 2), []), (day(7, 3), []), (day(7, 4), []), (day(8, 1), []), (day(8, 15), [])):
            self.ocf_sweep(when, extra)
        self.assertIsNotNone(lw.compact(self.dir, day(9, 9)))
        self.watch = lw.Watch(self.dir)
        old = "home:10 EXAMPLE ST #2 19103"
        self.assertIn(old, self.watch.archived[CM])
        self.ocf_sweep(day(9, 12), [a2])   # a new id at the same address and unit
        new = next(k for k, r in self.watch.records[CM].items() if r["ids"].get("ocf") == "/rentals/a2/")
        self.assertNotEqual(new, old)
        self.assertEqual(self.watch.records[CM][new]["relistOf"], old)
        self.ocf_sweep(day(9, 13), [a1, a2])   # the old id comes back too: restored, nothing overwritten
        replay = lw.Watch(self.dir)
        by_id = {r["ids"]["ocf"]: r for r in replay.records[CM].values() if "EXAMPLE" in r["key"]}
        self.assertEqual(by_id["/rentals/a1/"]["prices"][0], ["2026-07-01", 1500])
        self.assertEqual(by_id["/rentals/a2/"]["prices"], [["2026-09-12", 1700]])
        self.assertTrue(all(r["relistOf"] != r["key"] for r in replay.records[CM].values()))
        # a restore whose key is live again comes back under a fresh key, and the live link follows it
        w = lw.Watch(self.dir)
        w.archived[CM] = {"k1": {"file": "x", "ids": {"ocf": "/rentals/z/"}}}
        w.records[CM]["k1"] = {**by_id["/rentals/a2/"], "key": "k1"}
        w._archive_cache["x"] = {"records": {CM: {"k1": {**by_id["/rentals/a1/"], "key": "k1"}}}}
        restored = w._restore(CM, "k1")
        self.assertNotEqual(restored["key"], "k1")
        self.assertEqual(w.records[CM]["k1"]["ids"]["ocf"], "/rentals/a2/")

    def test_archive_lookup_is_indexed(self):   # r4_load: one lookup per row, not a scan of every pointer
        self.watch.archived[CM] = {f"mls:A{i}": {"file": "f", "mls": f"A{i}", "homeKey": f"{i} X ST 19103",
                                                 "ids": {"s": f"id{i}"}} for i in range(20000)}
        import time as clock
        start = clock.monotonic()
        for i in range(5000):
            self.assertEqual(self.watch._archived_match(CM, "s", {"id": f"none{i}"}, None, f"{i} X ST 19103"),
                             (f"mls:A{i}", False))
        self.assertEqual(self.watch._archived_match(CM, "s", {"id": "id7"}, None, None), ("mls:A7", True))
        self.assertLess(clock.monotonic() - start, 2)

    def test_a_file_readable_again_after_compaction_is_held_not_applied_lossily(self):   # r4_quar
        rows = lambda p=1000: [listing(n, price=p if n == 1 else 1000) for n in range(5)]
        oct_ = lambda d: datetime(2026, 10, d, 15, tzinfo=timezone.utc)
        self.full(oct_(1), rows())
        self.watch.commit(oct_(1))
        self.watch.record_read("src", CITY, MODE, "incremental", oct_(5), oct_(5), [listing(1, price=1300)], 1, 1, 25)
        good = self.watch.commit(oct_(5))
        self.full(oct_(9), rows())
        self.watch.commit(oct_(9))
        saved = good.read_bytes()
        good.write_bytes(b"\x1f\x8bbroken")
        nov = lambda d, h=15: datetime(2026, 11, d, h, tzinfo=timezone.utc)
        for h in (1, 9, 20):   # three runs on one day count once
            w = lw.Watch(self.dir, warn=lambda t: None)
            w.note_unreadable(nov(1, h))
            w.commit(nov(1, h))
        self.assertEqual(lw.Watch(self.dir, warn=lambda t: None).sources[f"file:{good.name}"]["failures"], 1)
        self.assertIsNone(lw.compact(self.dir, nov(9), warn=lambda t: None))
        for d in (2, 3):
            w = lw.Watch(self.dir, warn=lambda t: None)
            w.note_unreadable(nov(d))
            w.commit(nov(d))
        self.assertIsNotNone(lw.compact(self.dir, nov(9), warn=lambda t: None))   # quarantined on the third day
        good.write_bytes(saved)   # readable again
        warnings = []
        w = lw.Watch(self.dir, warn=warnings.append)
        self.assertEqual(w.held, [good.name])
        self.assertEqual([p for _, p in w.records[CM]["mls:TEST0001"]["prices"]], [1000])   # not applied lossily
        w.note_unreadable(nov(10))
        self.assertTrue(any("held out" in t for t in warnings))
        w.record_read("src", CITY, MODE, "incremental", datetime(2026, 12, 2, 15, tzinfo=timezone.utc),
                      datetime(2026, 12, 2, 15, tzinfo=timezone.utc), [listing(2)], 1, 1, 25)
        w.commit(datetime(2026, 12, 2, 15, tzinfo=timezone.utc))
        self.assertIsNotNone(lw.compact(self.dir, datetime(2026, 12, 9, tzinfo=timezone.utc), warn=lambda t: None))
        self.assertTrue(good.exists())   # never folded into a snapshot
        self.assertNotIn(good.name, lw.Watch(self.dir, warn=lambda t: None).covers)

    def test_a_floor_is_not_a_unit_number(self):
        key = lambda a: lw._home_key(a, "19103")
        self.assertNotEqual(key("12 Example St, Fl 2, Philadelphia, PA"), key("12 Example St #2, Philadelphia, PA"))
        self.assertEqual(key("12 Example St, Fl 2, Philadelphia, PA"), key("12 Example St #2ND FLOOR, Philadelphia, PA"))
        self.assertEqual(key("100 Floral Ave, Philadelphia, PA"), "100 FLORAL AVE 19103")


class BrowserAndApiSourceTests(WatchCase):
    """The rental sources added after the plain-HTTP reader: Compass (sampled API), RE/MAX (full MLS pages) and
    Zillow (full partitioned pages), plus the generic API/custom-session hooks and the sample-source removal rule."""

    @staticmethod
    def compass_payload(price=2400, coming=False):
        residence = {"address": {"streetAddress": "12 Example St, Unit 2", "addressLocality": "Philadelphia",
                                 "addressRegion": "PA", "postalCode": "19103"},
                     "geo": {"latitude": "39.95", "longitude": "-75.17"}}
        product = {"offers": {"price": str(price), "availability": "https://schema.org/InStock"}}
        badges = [{"displayText": "Compass Coming Soon"}] if coming else []
        return {"lolResults": {"totalItems": 3869, "data": [{"listing": {
            "listingIdSHA": "123", "pageLink": "/homedetails/12-Example-St-Unit-2-Philadelphia-PA-19103/123_lid/",
            "title": f"${price:,}", "badges": {"cornerBadges": badges},
            "subStats": [{"title": "beds", "subtitle": "2"}, {"title": "baths", "subtitle": "1"},
                         {"title": "sqft", "subtitle": "1,200"}],
            "structuredData": {"singleFamilyResidence": json.dumps(residence), "product": json.dumps(product)},
            "location": {"latitude": 39.95, "longitude": -75.17}}}]}}

    def test_compass_rental_api_rows_and_sample_scope(self):
        parsed = compass.watch_json(self.compass_payload(coming=True), CITY, MODE, 1)
        self.assertEqual((parsed["total"], parsed["hasNext"], len(parsed["rows"])), (3869, True, 1))
        row = parsed["rows"][0]
        self.assertEqual((row["price"], row["beds"], row["baths"], row["sqft"]), (2400, 2, 1, 1200))
        self.assertEqual((row["status"], row["pinned"]), ("Coming Soon", True))
        self.assertEqual(row["zip"], "19103")
        self.assertFalse(compass.watch_json(self.compass_payload(), CITY, MODE, 9)["hasNext"])
        self.assertEqual(lw.plan_scope(self.watch, "compass", CITY, MODE, at(1)), "sample")
        self.assertEqual(compass.WATCH["rent"]["absentReads"], 0)

    @staticmethod
    def remax_page(items, total):
        obj = {"@type": "CollectionPage", "mainEntity": {
            "@type": "ItemList", "numberOfItems": total,
            "itemListElement": [{"@type": "ListItem", "item": item} for item in items]}}
        return Page('<script type="application/ld+json">' + json.dumps(obj) + "</script>")

    def test_remax_page_rows_and_mls(self):
        item = {"url": "https://www.remax.com/pa/philadelphia/home-details/12-example/1/M/PAPH123",
                "identifier": {"@type": "PropertyValue", "name": "MLS®", "value": "PAPH123"},
                "offers": {"price": 2100, "availability": "https://schema.org/InStock", "itemOffered": {
                    "@type": "Apartment", "address": {"streetAddress": "12 EXAMPLE ST #2",
                    "addressLocality": "PHILADELPHIA", "addressRegion": "PA", "postalCode": "19103"},
                    "numberOfBedrooms": 2, "numberOfBathroomsTotal": 1,
                    "floorSize": {"@type": "QuantitativeValue", "value": 900}}}}
        parsed = remax.watch_page(self.remax_page([item], 25), CITY, MODE)
        self.assertEqual((parsed["total"], parsed["hasNext"], len(parsed["rows"])), (25, False, 1))
        row = parsed["rows"][0]
        self.assertEqual((row["id"], row["mls"], row["price"], row["beds"], row["baths"], row["sqft"]),
                         ("PAPH123", "PAPH123", 2100, 2, 1, 900))
        self.assertEqual(remax.zip_url(CITY, "19146"),
                         "https://www.remax.com/homes-for-rent/pa/philadelphia/zip/19146")

    @staticmethod
    def zillow_page(items, total):
        data = {"props": {"pageProps": {"searchPageState": {"cat1": {
            "searchResults": {"listResults": items}, "searchList": {"totalResultCount": total}}}}}}
        return Page('<script id="__NEXT_DATA__" type="application/json">' + json.dumps(data) + "</script>")

    def test_zillow_page_rows_and_building_range(self):
        unit = {"zpid": 1, "detailUrl": "/homedetails/12-Example-St/1_zpid/", "address": "12 Example St, Philadelphia, PA 19103",
                "addressZipcode": "19103", "unformattedPrice": 1900, "beds": 2, "baths": 1, "area": 900,
                "latLong": {"latitude": 39.95, "longitude": -75.17}}
        building = {"zpid": 2, "detailUrl": "/apartments/philadelphia-pa/example/2/", "address": "14 Example St, Philadelphia, PA",
                    "isBuilding": True, "units": [{"price": "$1,500+"}, {"price": "$2,100+"}]}
        parsed = zillow.watch_page(self.zillow_page([unit, building], 212), CITY, MODE)
        self.assertEqual((parsed["total"], len(parsed["rows"])), (212, 2))
        self.assertEqual((parsed["rows"][0]["price"], parsed["rows"][0]["zip"]), (1900, "19103"))
        self.assertEqual((parsed["rows"][1]["kind"], parsed["rows"][1]["priceLow"], parsed["rows"][1]["priceHigh"]),
                         ("building", 1500, 2100))
        self.assertEqual(zillow.partition_url(CITY, "19146", "house,townhouse_type", None, 2),
                         "https://www.zillow.com/homes/for_rent/Philadelphia-PA-19146/house,townhouse_type/2_p/")

    def test_generic_api_reader_mints_the_page_then_calls_the_endpoint(self):
        calls = []

        class Loader:
            def __init__(self):
                self.payloads = [{"rows": [listing(1)], "total": 1, "hasNext": False}]

            def __call__(self, url):
                calls.append(("page", url))
                return Page("<html></html>")

            def wait(self, milliseconds):
                calls.append(("wait", milliseconds))

            def json(self, url, **kwargs):
                calls.append(("json", url, kwargs.get("method")))
                return self.payloads.pop(0)

        source = SimpleNamespace(
            NAME="Api", HOST="https://h.test", API_METHOD="POST", API_WAIT_MS=100,
            WATCH={"rent": {"paths": {CITY: "/r/"}, "api": True}},
            watch_url=lambda city, mode, n: "https://h.test/r/",
            watch_api_url=lambda city, mode, n: f"https://h.test/api/{n}",
            watch_api_body=lambda city, mode, n: "{}",
            watch_api_headers=lambda page, city, mode, n: {"X-Test": "1"},
            watch_json=lambda payload, city, mode, n: payload)
        loader = Loader()
        with patch.dict(lw.PROVIDERS, {"fake": source}):
            read = lw.watch_source(self.watch, "fake", CITY, MODE, load=loader, pause=lambda s: None,
                                   robots=AllowAll(), clock=lambda: at(1), log=lambda _: None)
        self.assertEqual((read["outcome"], read["rowsSeen"], read["pagesRead"]), ("clean", 1, 1))
        self.assertEqual(calls[0], ("page", "https://h.test/r/"))
        self.assertIn(("json", "https://h.test/api/1", "POST"), calls)

    def test_custom_session_reader_and_total(self):
        source = SimpleNamespace(
            NAME="Session", HOST="https://h.test", WATCH={"rent": {"paths": {CITY: "/r/"}}},
            watch_url=lambda city, mode, n: "https://h.test/r/",
            watch_session=lambda **kwargs: {"pages": [{"rows": [listing(1)], "total": 1, "hasNext": False}],
                                            "total": 1, "refusal": None, "error": None, "why": None,
                                            "notFound": False, "reachedEnd": True, "expected": 1})
        with patch.dict(lw.PROVIDERS, {"fake": source}):
            read = lw.watch_source(self.watch, "fake", CITY, MODE, load=lambda url: url, pause=lambda s: None,
                                   robots=AllowAll(), clock=lambda: at(1), log=lambda _: None, scope="full")
        self.assertEqual((read["outcome"], read["rowsSeen"], read["total"], read["counts"]), ("clean", 1, 1, True))

    def test_a_sample_source_never_blocks_a_full_source_removal(self):
        self.full(at(1), [listing(1)])
        self.watch.record_read("sample", CITY, MODE, "sample", at(1), at(1), [listing(1)], 1, 1, 1,
                               absent_reads=0)
        self.full(at(2), [])
        self.full(at(3), [])
        self.assertEqual(self.rec(1)["status"], "removed")


class RunIsolationTests(WatchCase):
    def run_read(self, reader, sources, *extra):
        os.environ.pop("REALIST_LISTING_TRANSPORT", None)
        os.environ.pop("REALIST_RENT_WATCH_SOURCES", None)
        with patch.object(lw, "watch_sources", lambda city, mode: sources), patch.object(lw, "watch_source", reader):
            return lw.main(["read", "--watch", str(self.dir), "--city", CITY, "--mode", MODE, *extra])

    def test_a_fault_in_a_later_source_keeps_the_earlier_read(self):
        def reader(watch, key, city, mode, **kw):
            if key == "second":
                raise RuntimeError("browser gone")
            watch.record_read(key, CITY, MODE, "full", at(1), at(1), [listing(1)], 1, 1, 1)

        self.assertEqual(self.run_read(reader, ["first", "second", "third"]), 0)
        read = {r["source"] for r in lw.Watch(self.dir).reads}
        self.assertEqual(read, {"first", "third"})
        self.assertGreaterEqual(len(list((self.dir / "segments").rglob("*.json.gz"))), 2)   # saved source by source

    def test_the_run_time_limit_leaves_later_sources_for_the_next_run(self):
        seen = []

        def reader(watch, key, city, mode, budget=None, **kw):
            seen.append((key, budget))

        with patch.object(lw.time, "monotonic", side_effect=[0, 0, 1700, 1750]):
            self.run_read(reader, ["first", "second", "third"], "--budget-minutes", "20", "--total-minutes", "30")
        self.assertEqual(seen, [("first", 1200)])   # 100 s and 50 s left are under the minimum: not read

    def run_with_browser(self, reader, sources, browser_sources="compass,remax", fallback=None):
        session = object()
        self.calls = calls = []

        @contextmanager
        def loader():
            calls.append("browser")
            yield session

        env = {"REALIST_LISTING_TRANSPORT": "patchright", "REALIST_RENT_WATCH_BROWSER_SOURCES": browser_sources}
        if fallback is not None:
            env["REALIST_RENT_WATCH_FALLBACK"] = fallback
        os.environ.pop("REALIST_RENT_WATCH_SOURCES", None)
        os.environ.pop("REALIST_RENT_WATCH_FALLBACK", None)
        with patch.dict(os.environ, env), \
                patch.object(lw, "watch_sources", lambda city, mode: sources), \
                patch.object(lw, "watch_source", reader), \
                patch("engine.listing_sources.browser.browser_loader", loader):
            code = lw.main(["read", "--watch", str(self.dir), "--city", CITY, "--mode", MODE])
        return code, calls, session

    def test_plain_sources_stay_plain_and_browser_sources_use_the_session(self):
        def reader(watch, key, city, mode, **kw):
            self.calls.append((key, kw.get("load")))
            return {"outcome": "clean"}

        code, calls, session = self.run_with_browser(reader, ["coldwell_banker", "compass"])
        self.assertEqual(code, 0)
        self.assertEqual(calls[0][0], "coldwell_banker")
        self.assertIsInstance(calls[0][1], pages.Session)
        self.assertEqual(calls[1:], ["browser", ("compass", session)])

    def test_a_technical_failure_retries_with_the_browser(self):
        def reader(watch, key, city, mode, **kw):
            self.calls.append((key, kw.get("load")))
            return {"outcome": "failed"} if isinstance(kw.get("load"), pages.Session) else {"outcome": "clean"}

        code, calls, session = self.run_with_browser(reader, ["coldwell_banker"], browser_sources="compass")
        self.assertEqual(code, 0)
        self.assertEqual(calls[0][0], "coldwell_banker")
        self.assertIsInstance(calls[0][1], pages.Session)
        self.assertEqual(calls[1:], ["browser", ("coldwell_banker", session)])

    def test_a_refusal_does_not_retry_by_default(self):
        def reader(watch, key, city, mode, **kw):
            self.calls.append((key, kw.get("load")))
            return {"outcome": "refused"}

        code, calls, _ = self.run_with_browser(reader, ["coldwell_banker"], browser_sources="compass")
        self.assertEqual(code, 0)
        self.assertEqual(calls[0][0], "coldwell_banker")
        self.assertIsInstance(calls[0][1], pages.Session)

    def test_always_retries_a_refusal_only_when_explicitly_enabled(self):
        def reader(watch, key, city, mode, **kw):
            self.calls.append((key, kw.get("load")))
            return {"outcome": "refused"} if isinstance(kw.get("load"), pages.Session) else {"outcome": "clean"}

        code, calls, session = self.run_with_browser(reader, ["coldwell_banker"], browser_sources="compass",
                                                     fallback="always")
        self.assertEqual(code, 0)
        self.assertEqual(calls[0][0], "coldwell_banker")
        self.assertIsInstance(calls[0][1], pages.Session)
        self.assertEqual(calls[1:], ["browser", ("coldwell_banker", session)])

    def test_an_unset_variable_keeps_the_default_browser_sources(self):
        def reader(watch, key, city, mode, **kw):
            self.calls.append((key, kw.get("load")))
            return {"outcome": "clean"}

        code, calls, session = self.run_with_browser(reader, ["coldwell_banker", "trulia", "zillow"], browser_sources="")
        self.assertEqual(code, 0)
        self.assertIsInstance(calls[0][1], pages.Session)
        self.assertEqual([c for c in calls[1:] if c != "browser"], [("trulia", session), ("zillow", session)])

    def test_a_source_paused_for_plain_http_is_never_read_plain(self):
        def reader(watch, key, city, mode, **kw):
            self.calls.append((key, kw.get("load")))
            return {"outcome": "clean"}

        code, calls, session = self.run_with_browser(reader, ["trulia"], browser_sources="compass")
        self.assertEqual((code, calls), (0, ["browser", ("trulia", session)]))
        self.calls = []
        with patch("sys.stdout") as out:
            self.assertEqual(self.run_read(reader, ["trulia"]), 0)   # no browser transport: not read at all
        self.assertEqual(self.calls, [])
        printed = "".join(str(c.args[0]) for c in out.write.call_args_list if c.args)
        self.assertIn("read SKIPPED limit/paused", printed)   # needs the browser transport
        self.assertNotIn("trulia", printed.lower())


class SessionTests(unittest.TestCase):
    def test_session_defaults_to_the_honest_ua(self):
        honest = pages.Session()
        self.assertEqual(honest.user_agent, pages.USER_AGENT)
        self.assertNotIn("Sec-Fetch-Mode", honest.headers)
        stealth = pages.Session(user_agent=pages.STEALTH_USER_AGENT)
        self.assertIn("Mozilla/5.0", stealth.headers["User-Agent"])
        self.assertIn("Sec-Fetch-Mode", stealth.headers)

    def test_rent_user_agent_is_honest_by_default_and_rotates_only_on_request(self):
        with patch.dict(os.environ, {"REALIST_RENT_HTTP_UA": ""}):
            self.assertEqual(pages.rent_user_agent("coldwell_banker"), pages.USER_AGENT)
        with patch.dict(os.environ, {"REALIST_RENT_HTTP_UA": "honest"}):
            self.assertEqual(pages.rent_user_agent("coldwell_banker"), pages.USER_AGENT)
        with patch.dict(os.environ, {"REALIST_RENT_HTTP_UA": "rotate"}):
            self.assertIn(pages.rent_user_agent("coldwell_banker"), pages.STEALTH_USER_AGENTS)

    def test_rent_user_agent_rotation_can_differ_across_sources(self):
        with patch.dict(os.environ, {"REALIST_RENT_HTTP_UA": "rotate"}):
            agents = {pages.rent_user_agent(f"source-{n}") for n in range(20)}
        self.assertTrue(agents <= set(pages.STEALTH_USER_AGENTS))
        self.assertGreater(len(agents), 1)

    def test_tls_identities_are_fixed_and_known(self):
        self.assertIn("chrome", pages.TLS_IDENTITIES)
        self.assertIn("safari", pages.TLS_IDENTITIES)
        with self.assertRaises(ValueError):
            pages.TlsSession(impersonate="not-a-browser")


class FallbackTests(unittest.TestCase):
    def test_technical_fallback_does_not_bypass_a_refusal(self):
        failed = {"outcome": "failed"}
        refused = {"outcome": "refused"}
        self.assertEqual(lw.fallback_reason(failed, None, "technical"), "technical")
        self.assertIsNone(lw.fallback_reason(refused, None, "technical"))
        self.assertEqual(lw.fallback_reason(refused, None, "always"), "refusal")
        self.assertIsNone(lw.fallback_reason({"outcome": "clean"}, None, "always"))
        self.assertIsNone(lw.fallback_reason(None, None, "technical"))   # cooling down after an earlier refusal
        # a sweep refused part-way (a refusal recorded beside its error) is not a technical fault
        self.assertIsNone(lw.fallback_reason({"outcome": "partial", "error": "x", "refusal": "429"}, None, "technical"))
        self.assertIsNone(lw.fallback_reason(failed, None, "off"))
        self.assertIsNone(lw.fallback_reason({"outcome": "partial"}, None, "technical"))   # page cap
        self.assertEqual(lw.fallback_reason({"outcome": "partial", "error": "parse"}, None, "technical"),
                         "technical")
        self.assertIsNone(lw.fallback_reason({"outcome": "partial", "error": "time budget"}, None, "technical"))

    def test_a_blocked_exception_is_a_refusal_not_a_technical_fault(self):
        exc = Blocked("HTTP 403", 403)
        self.assertIsNone(lw.fallback_reason(None, exc, "technical"))
        self.assertEqual(lw.fallback_reason(None, exc, "always"), "refusal")
        self.assertEqual(lw.fallback_reason(None, OSError("network"), "technical"), "technical")


class HumanPacingTests(unittest.TestCase):
    def test_delay_is_jittered_and_never_negative(self):
        seen = []
        human.delay(seen.append, 2.0, 0.5)
        self.assertEqual(len(seen), 1)
        self.assertGreaterEqual(seen[0], 1.0)
        self.assertLessEqual(seen[0], 3.0)
        human.delay(seen.append, 0, 0.5)
        self.assertEqual(len(seen), 1)

    def test_click_moves_the_pointer_before_clicking(self):
        calls = []

        class Page:
            class Mouse:
                def move(self, x, y, steps):
                    calls.append(("move", x, y, steps))

                def wheel(self, x, y):
                    calls.append(("wheel", x, y))

            mouse = Mouse()

            def wait_for_timeout(self, ms):
                calls.append(("wait", ms))

        class Locator:
            def scroll_into_view_if_needed(self, timeout):
                calls.append(("scroll", timeout))

            def bounding_box(self):
                return {"x": 10, "y": 20, "width": 40, "height": 20}

            def hover(self):
                calls.append(("hover",))

            def click(self):
                calls.append(("click",))

        class Session:
            page = Page()

            def wait(self, ms):
                calls.append(("session-wait", ms))

        human.click(Session(), Locator())
        kinds = [call[0] for call in calls]
        self.assertIn("move", kinds)
        self.assertIn("hover", kinds)
        self.assertEqual(kinds[-1], "click")
        self.assertLess(kinds.index("move"), kinds.index("click"))


if __name__ == "__main__":
    unittest.main()
