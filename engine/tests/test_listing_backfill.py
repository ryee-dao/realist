"""The harvest's backfill (engine/live_listings.py): finishing homes already shown. Hand-made fixtures only."""
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from engine import listing_analysis, listing_summary
from engine import live_listings as feed
from engine.listing_sources.pages import Blocked, InactiveListing

NOW = datetime(2026, 12, 8, 15, tzinfo=timezone.utc)
TEXT = "A made-up full description of a test home with enough words to count as full text for the summariser."
PHOTOS = [f"https://img.example/{n}.jpg" for n in range(6)]


def source(name, detail=None, **extra):
    """A fake publisher module: a detail-page reader for Philadelphia."""
    return SimpleNamespace(NAME=name, PATHS={"philadelphia": "/"},
                           detail=detail or (lambda page, url: {"description": TEXT, "photos": PHOTOS}), **extra)


def entry(provider, url, **fields):
    return {"provider": provider, "url": url, "asOf": "2026-12-07T00:00:00+00:00", **fields}


def home(key, date, *entries, **fields):
    return {"key": key, "url": entries[0]["url"], "address": key, "date": date, "price": 300000,
            "sources": list(entries), **fields}


class Loader:
    """load(url): records every request; `answers` maps a URL (or "*") to a page or an exception to raise."""

    def __init__(self, answers=None):
        self.calls, self.answers = [], answers or {}

    def __call__(self, url):
        self.calls.append(url)
        answer = self.answers.get(url, self.answers.get("*", "page"))
        if isinstance(answer, Exception):
            raise answer
        return answer


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "philadelphia").mkdir()
        self.providers = {"alpha": source("Alpha"), "beta": source("Beta"), "trulia": source("Trulia")}
        stack = [patch.dict(feed.PROVIDERS, self.providers, clear=True), patch.dict(feed.PAUSED, {}, clear=True),
                 patch.dict(feed.SOURCE_CONFIDENCE, {"alpha": 2, "beta": 2, "trulia": 2}),
                 patch.dict(os.environ, {"REALIST_LISTING_TRANSPORT": "patchright"})]
        for p in stack:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)

    def run_backfill(self, rows, budget=10, per_source=None, load=None, state=None, publishers=None, now=NOW, **kw):
        state = {} if state is None else state
        publishers = {} if publishers is None else publishers
        inactive = []
        lines = []
        counts = feed.backfill(self.root, "philadelphia", rows, publishers, state, now, budget, per_source,
                               load or Loader(), lambda _: None, None, inactive, log=lines.append, **kw)
        return counts, state, publishers, inactive, lines


class CandidateTests(Base):
    def test_selection_and_order(self):
        rows = [
            home("old", "2026-10-01", entry("alpha", "a/old")),                                   # outside the window
            home("done", "2026-12-07", entry("alpha", "a/done"), photos=PHOTOS, description=TEXT),  # complete
            home("text-only", "2026-12-07", entry("alpha", "a/1"), photos=PHOTOS),                  # no description
            home("both-old", "2026-11-20", entry("alpha", "a/2")),                                  # missing both
            home("both-new", "2026-12-06", entry("trulia", "t/3", summary="A cut-off blurb...")),   # blurb only
            home("placeholder", "2026-12-05", entry("alpha", "a/4"), photos=PHOTOS,
                 description="No Description was included with this property."),
            home("gallery", "2026-12-08", entry("alpha", "a/5"), photos=PHOTOS[:1], description=TEXT),
        ]
        order = [c["row"]["key"] for c in feed.backfill_candidates(rows, "philadelphia", NOW)]
        self.assertEqual(order, ["both-new", "both-old", "gallery", "text-only", "placeholder"])

    def test_blurb_and_placeholder_are_not_full_text(self):
        self.assertFalse(feed.full_text("No Description was included with this property."))
        self.assertFalse(feed.full_text("Coming Soon"))
        self.assertTrue(feed.full_text(TEXT))

    def test_a_copy_read_from_its_own_page_is_not_opened_again(self):
        rows = [home("h", "2026-12-07", entry("alpha", "a/1", detailRead=True, photos=PHOTOS[:1]))]
        counts, *_ = self.run_backfill(rows)
        self.assertEqual((counts["read"], counts["nothing"]), (0, 1))


class BudgetTests(Base):
    def rows(self, n, provider):
        return [home(f"{provider}{i}", "2026-12-07", entry(provider, f"{provider}/{i}")) for i in range(n)]

    def test_budget_and_per_source_cap(self):
        load = Loader()
        counts, *_ = self.run_backfill(self.rows(5, "alpha") + self.rows(5, "beta"), budget=6, per_source=2, load=load)
        self.assertEqual(len(load.calls), 4)   # two each: the cap binds before the budget
        self.assertEqual(counts["readBySource"], {"alpha": 2, "beta": 2})
        self.assertEqual(counts["waiting"]["cap"], 6)
        counts, *_ = self.run_backfill(self.rows(5, "alpha") + self.rows(5, "beta"), budget=3, per_source=2,
                                       load=Loader(), state={})
        self.assertEqual(counts["requests"], 3)
        self.assertEqual(counts["waiting"]["budget"] + counts["waiting"]["cap"], 7)

    def test_default_cap_is_half_the_budget(self):
        load = Loader()
        counts, *_ = self.run_backfill(self.rows(10, "alpha"), budget=6, load=load)
        self.assertEqual((len(load.calls), counts["perSource"]), (3, 3))

    def test_gallery_page_counts_against_the_budget(self):
        self.providers["alpha"] = source("Alpha", detail=lambda page, url: {"description": TEXT, "galleryUrl": url + "/g"},
                                         gallery=lambda page: PHOTOS)
        feed.PROVIDERS.update(self.providers)
        load = Loader()
        counts, *_ = self.run_backfill(self.rows(3, "alpha"), budget=3, per_source=3, load=load)
        # a home is opened only with room for its gallery page too: the third request is left unused
        self.assertEqual(load.calls, ["alpha/0", "alpha/0/g"])
        self.assertEqual((counts["requests"], counts["remaining"]), (2, 2))


class RefusalTests(Base):
    def test_refusal_ends_that_source_for_the_run_and_rests_its_backfill_only(self):
        rows = [home(f"a{i}", "2026-12-07", entry("alpha", f"alpha/{i}")) for i in range(3)] + \
               [home(f"b{i}", "2026-12-06", entry("beta", f"beta/{i}")) for i in range(2)]
        load = Loader({f"alpha/{i}": Blocked("HTTP 403", 403) for i in range(3)})
        counts, state, publishers, _, lines = self.run_backfill(rows, load=load)
        self.assertEqual([u for u in load.calls if u.startswith("alpha")], ["alpha/0"])   # never retried around it
        self.assertEqual(len([u for u in load.calls if u.startswith("beta")]), 2)
        self.assertEqual(counts["refused"], {"alpha": {"403": 1}})
        # the search reading's cool-down is untouched; the backfill has its own rest and a strike
        self.assertNotIn("alpha", publishers)
        self.assertEqual(feed.rotation("philadelphia", publishers, NOW + timedelta(hours=1))[:1], ["alpha"])
        pace = state["backfill"]["pace"]["alpha"]
        self.assertEqual(pace["strikes"], 1)
        self.assertEqual(pace["restUntil"], (NOW + timedelta(hours=feed.BACKFILL_PACE[1][2])).isoformat())
        # the next run, inside the backfill's rest, opens no alpha page
        load = Loader()
        self.run_backfill(rows, load=load, state=state, publishers=publishers, now=NOW + timedelta(hours=1))
        self.assertFalse([u for u in load.calls if u.startswith("alpha")])

    def test_robots_refusal_ends_the_source_without_a_request(self):
        class Robots:
            def allowed(self, url):
                return not url.startswith("alpha")

        rows = [home(f"a{i}", "2026-12-07", entry("alpha", f"alpha/{i}")) for i in range(2)]
        load = Loader()
        counts = feed.backfill(self.root, "philadelphia", rows, {}, {}, NOW, 10, None, load, lambda _: None, Robots(),
                               [], log=lambda _: None)
        self.assertEqual(load.calls, [])
        self.assertEqual(counts["refused"], {"alpha": {"robots": 1}})

    def test_paused_source_stays_paused(self):
        rows = [home("t", "2026-12-07", entry("trulia", "trulia/1"))]
        with patch.dict(feed.PAUSED, {"trulia": "paused"}), patch.dict(os.environ, {"REALIST_LISTING_TRANSPORT": "http"}):
            load = Loader()
            counts, *_ = self.run_backfill(rows, load=load)
        self.assertEqual((load.calls, counts["waiting"]["resting"]), ([], 1))

    def test_off_market_page_marks_the_home_and_is_not_retried(self):
        rows = [home("h", "2026-12-07", entry("alpha", "alpha/1"))]
        counts, state, _, inactive, _ = self.run_backfill(rows, load=Loader({"*": InactiveListing("sold")}))
        self.assertEqual((inactive, counts["offMarket"]), (["alpha/1"], 1))
        self.assertTrue(state["backfill"]["pages"]["alpha/1"]["done"])


class PaceTests(Base):
    """BACKFILL_PACE: a refusal slows a site's backfill and rests it; clean runs earn the pace back slowly."""

    def rows(self, n, provider, date="2026-12-07"):
        return [home(f"{provider}{i}", date, entry(provider, f"{provider}/{i}")) for i in range(n)]

    def test_no_refusal_keeps_todays_pace(self):
        load, waits = Loader(), []
        counts = feed.backfill(self.root, "philadelphia", self.rows(8, "alpha"), {}, {}, NOW, 12, None, load,
                               waits.append, None, [], log=lambda _: None)
        self.assertEqual(len(load.calls), 6)          # half the budget, as before
        self.assertEqual(set(waits), {1})            # the reader's own gap (1 s by default)
        self.assertEqual(counts["slowed"], {})

    def test_a_struck_site_gets_fewer_pages_and_a_longer_gap(self):
        state = {"backfill": {"pace": {"alpha": {"strikes": 1}}}}
        load, waits = Loader(), []
        feed.backfill(self.root, "philadelphia", self.rows(20, "alpha"), {}, state, NOW, 40, None, load, waits.append,
                      None, [], log=lambda _: None)
        self.assertEqual(len(load.calls), 5)          # a quarter of 20
        self.assertEqual(set(waits), {2})
        for strikes, pages in ((2, 2), (3, 1), (7, 1)):
            state = {"backfill": {"pace": {"alpha": {"strikes": strikes}}}}
            load = Loader()
            feed.backfill(self.root, "philadelphia", self.rows(20, "alpha"), {}, state, NOW, 40, None, load,
                          lambda _: None, None, [], log=lambda _: None)
            self.assertEqual(len(load.calls), pages, strikes)

    def test_strikes_grow_with_refusals_and_ease_after_clean_runs(self):
        rows = self.rows(10, "alpha")
        state, now = {}, NOW
        for strikes in (1, 2, 3, 3):
            self.run_backfill(rows, load=Loader({"*": Blocked("HTTP 429", 429)}), state=state, now=now)
            self.assertEqual(state["backfill"]["pace"]["alpha"]["strikes"], strikes)
            state["backfill"]["pace"]["alpha"]["restUntil"] = ""   # as if its rest were over
            state["backfill"]["pages"] = {}
            now += timedelta(hours=1)
        for run in range(feed.BACKFILL_EASE_RUNS):
            self.run_backfill(rows, state=state, now=now + timedelta(hours=run))
        self.assertEqual(state["backfill"]["pace"]["alpha"]["strikes"], 2)
        # a run that opened nothing on the site is not a clean run
        self.run_backfill([], state=state, now=now + timedelta(hours=5))
        self.assertEqual(state["backfill"]["pace"]["alpha"]["clean"], 0)

    def test_a_site_back_at_no_strikes_is_forgotten(self):
        state = {"backfill": {"pace": {"alpha": {"strikes": 1, "clean": feed.BACKFILL_EASE_RUNS - 1,
                                                 "restUntil": (NOW - timedelta(hours=1)).isoformat()}}}}
        self.run_backfill(self.rows(2, "alpha"), state=state)
        self.assertEqual(state["backfill"]["pace"], {})

    def test_platform_sites_share_one_small_allowance_and_one_pace(self):
        for key in ("vanguard", "corcoran_icon", "red_oak"):
            self.providers[key] = source(key)
        feed.PROVIDERS.update(self.providers)
        rows = [home(f"{k}{i}", "2026-12-07", entry(k, f"{k}/{i}")) for k in ("vanguard", "corcoran_icon", "red_oak")
                for i in range(3)]
        load = Loader()
        self.run_backfill(rows, budget=20, load=load)
        self.assertEqual(len(load.calls), feed.PLATFORM_BACKFILL_PAGES["luxury_presence"])
        # a refusal at one rests the backfill of all three, and none of their search reading
        load = Loader({"*": Blocked("HTTP 429", 429)})
        counts, state, publishers, _, _ = self.run_backfill(rows, budget=20, load=load, state={})
        self.assertEqual(len(load.calls), 1)
        self.assertEqual(list(state["backfill"]["pace"]), ["luxury_presence"])
        self.assertEqual(publishers, {})
        load = Loader()
        self.run_backfill(rows, budget=20, load=load, state=state, now=NOW + timedelta(hours=2))
        self.assertEqual(load.calls, [])

    def test_a_platform_pace_carries_to_the_other_places(self):
        (self.root / "alameda").mkdir()
        feed.write_snapshot(self.root / "alameda" / "harvest-state.json", {"backfill": {"pace": {
            "luxury_presence": {"strikes": 2, "restUntil": (NOW + timedelta(hours=3)).isoformat()},
            "alpha": {"strikes": 3, "restUntil": (NOW + timedelta(hours=3)).isoformat()}}}})
        pace = {}
        feed.share_backfill_pace(self.root, "philadelphia", pace)
        self.assertEqual(list(pace), ["luxury_presence"])   # a single site's pace stays in its own place
        self.assertEqual(pace["luxury_presence"]["strikes"], 2)

    def test_a_platform_eased_in_one_place_is_not_pushed_back_by_another(self):
        # alameda only copied san-francisco's strikes (older code kept no refusal date with a copy) and never opens
        # the platform's pages itself; san-francisco eased one strike off after clean runs
        refused_at = (NOW - timedelta(days=3)).isoformat()
        for city in ("alameda", "san-francisco"):
            (self.root / city).mkdir()
        feed.write_snapshot(self.root / "alameda" / "harvest-state.json", {"backfill": {"pace": {
            "luxury_presence": {"strikes": 2, "clean": 0}}}})
        sf = {"luxury_presence": {"strikes": 1, "clean": 0, "lastRefusalAt": refused_at}}
        feed.share_backfill_pace(self.root, "san-francisco", sf)
        self.assertEqual(sf["luxury_presence"]["strikes"], 1)
        feed.write_snapshot(self.root / "san-francisco" / "harvest-state.json", {"backfill": {"pace": sf}})
        alameda = {"luxury_presence": {"strikes": 2, "clean": 0}}
        feed.share_backfill_pace(self.root, "alameda", alameda)
        self.assertEqual((alameda["luxury_presence"]["strikes"], alameda["luxury_presence"]["lastRefusalAt"]),
                         (1, refused_at))
        # back at no strikes, the platform's record is kept (so the other places follow) ...
        sf["luxury_presence"].update(strikes=0)
        feed.pace_clean_runs(sf, set(), set(), NOW)
        self.assertEqual(sf["luxury_presence"]["strikes"], 0)
        feed.write_snapshot(self.root / "san-francisco" / "harvest-state.json", {"backfill": {"pace": sf}})
        feed.share_backfill_pace(self.root, "alameda", alameda)
        self.assertEqual(alameda["luxury_presence"]["strikes"], 0)
        # ... and a newer refusal anywhere still carries its strikes everywhere
        later = {"luxury_presence": {"strikes": 2, "lastRefusalAt": NOW.isoformat()}}
        feed.write_snapshot(self.root / "alameda" / "harvest-state.json", {"backfill": {"pace": later}})
        feed.share_backfill_pace(self.root, "san-francisco", sf)
        self.assertEqual(sf["luxury_presence"]["strikes"], 2)

    def test_a_gallery_reader_at_the_last_strike_still_opens_one_home(self):
        # a home costs two pages there (its gallery is a second page); "one page a run" must still fit one home, or
        # the site could never have a clean run and would stay at the last strike for good
        self.providers["alpha"] = source("Alpha", detail=lambda page, url: {"description": TEXT, "galleryUrl": url + "/g"},
                                         gallery=lambda page: PHOTOS)
        feed.PROVIDERS.update(self.providers)
        state = {"backfill": {"pace": {"alpha": {"strikes": 3, "clean": feed.BACKFILL_EASE_RUNS - 1}}}}
        load = Loader()
        self.run_backfill(self.rows(5, "alpha"), budget=40, load=load, state=state)
        self.assertEqual(load.calls, ["alpha/0", "alpha/0/g"])
        self.assertEqual(state["backfill"]["pace"]["alpha"]["strikes"], 2)   # a clean run: one strike off
        self.assertEqual(feed.pace_allowance({}, "alpha", 0, 2), 0)          # an explicit zero stays zero

    def test_a_refusal_in_the_sites_sold_reading_rests_its_backfill(self):
        load = Loader()
        publishers = {"alpha:sold": {"coolUntil": (NOW + timedelta(hours=6)).isoformat(), "blocks": 1}}
        self.run_backfill(self.rows(2, "alpha"), load=load, publishers=publishers)
        self.assertEqual(load.calls, [])

    def test_more_backfill_strikes_rank_a_site_later(self):
        rows = [home("h", "2026-12-07", entry("trulia", "trulia/1"), entry("alpha", "alpha/1"))]
        load = Loader()
        self.run_backfill(rows, load=load, state={"backfill": {"pace": {"trulia": {"strikes": 1}}}})
        self.assertEqual(load.calls, ["alpha/1"])

    def test_log_line_names_slowed_sites_by_strikes(self):
        _, _, _, _, lines = self.run_backfill(self.rows(1, "alpha"),
                                              state={"backfill": {"pace": {"alpha": {"strikes": 2}}}})
        self.assertIn("slowed: alpha 2 strikes", lines[-1])


class StationPaceTests(Base):
    """At a station's own address (live_listings.PACE_START_SLOW, engine/station.py) the backfill earns its pace per
    site through BACKFILL_PACE: one mechanism, no separate ramp."""
    rows = PaceTests.rows

    def setUp(self):
        super().setUp()
        p = patch.object(feed, "PACE_START_SLOW", True)
        p.start()
        self.addCleanup(p.stop)

    def test_a_site_new_at_the_address_starts_on_the_slowest_row_and_eases_up(self):
        load = Loader()
        counts, state, *_ = self.run_backfill(self.rows(20, "alpha"), budget=40, load=load)
        self.assertEqual(len(load.calls), 1)                      # one page a run to start
        last = len(feed.BACKFILL_PACE) - 1
        self.assertEqual(state["backfill"]["pace"]["alpha"]["strikes"], last)
        for run in range(1, feed.BACKFILL_EASE_RUNS * last + 1):
            state["backfill"]["pages"] = {}
            self.run_backfill(self.rows(20, "alpha"), budget=40, state=state, now=NOW + timedelta(hours=8 * run))
        self.assertEqual(state["backfill"]["pace"]["alpha"]["strikes"], 0)
        self.assertIn("alpha", state["backfill"]["pace"])          # kept at full pace: "no record" means new here
        load = Loader()
        state["backfill"]["pages"] = {}
        self.run_backfill(self.rows(20, "alpha"), budget=40, load=load, state=state, now=NOW + timedelta(days=5))
        self.assertEqual(len(load.calls), 20)                     # the usual allowance: half of the budget

    def test_a_refusal_resets_only_that_site_and_its_rest_grows(self):
        rows = self.rows(6, "alpha") + self.rows(6, "beta", date="2026-12-06")
        state = {"backfill": {"pace": {"alpha": {"strikes": 0, "clean": 0}, "beta": {"strikes": 0, "clean": 0}}}}
        load = Loader({f"alpha/{i}": Blocked("HTTP 429", 429) for i in range(6)})
        self.run_backfill(rows, budget=12, load=load, state=state)
        alpha, beta = state["backfill"]["pace"]["alpha"], state["backfill"]["pace"]["beta"]
        self.assertEqual((alpha["strikes"], alpha["refusals"]), (len(feed.BACKFILL_PACE) - 1, 1))
        self.assertEqual(alpha["restUntil"], (NOW + timedelta(hours=feed.BACKFILL_PACE[1][2])).isoformat())
        self.assertEqual(beta["strikes"], 0)                       # the other site keeps its pace
        self.assertEqual(sum(c.startswith("beta/") for c in load.calls), 6)
        alpha["restUntil"] = ""
        state["backfill"]["pages"] = {}
        later = NOW + timedelta(days=2)
        self.run_backfill(rows, budget=12, load=Loader({"*": Blocked("HTTP 429", 429)}), state=state, now=later)
        self.assertEqual(state["backfill"]["pace"]["alpha"]["restUntil"],
                         (later + timedelta(hours=feed.BACKFILL_PACE[2][2])).isoformat())

    def test_the_hosted_harvest_keeps_its_pace_as_before(self):
        with patch.object(feed, "PACE_START_SLOW", False):
            load = Loader()
            counts, state, *_ = self.run_backfill(self.rows(20, "alpha"), budget=40, load=load)
            self.assertEqual((len(load.calls), state["backfill"]["pace"]), (20, {}))


class NoAnswerTests(Base):
    """A page that times out (or gets no answer) leaves that site, and its platform, alone for the rest of the run's
    backfill. It is not a refusal: no strike, no rest, and the search reading is untouched."""
    rows = PaceTests.rows

    def test_a_timeout_ends_the_site_for_the_run_without_a_strike(self):
        rows = self.rows(4, "alpha") + self.rows(4, "beta", date="2026-12-06")
        load = Loader({f"alpha/{i}": TimeoutError("timed out") for i in range(4)})
        counts, state, publishers, _, _ = self.run_backfill(rows, budget=12, load=load)
        self.assertEqual(sum(c.startswith("alpha/") for c in load.calls), 1)
        self.assertEqual(sum(c.startswith("beta/") for c in load.calls), 4)     # the other site goes on
        self.assertEqual((state["backfill"].get("pace") or {}).get("alpha", {}).get("strikes", 0), 0)
        self.assertEqual(publishers, {})

    def test_a_timeout_on_one_platform_site_ends_both_and_a_station_starts_them_slow(self):
        for key in ("treg", "crush"):
            self.providers[key] = source(key)
        feed.PROVIDERS.update(self.providers)
        rows = [home(f"{k}{i}", "2026-12-07", entry(k, f"{k}/{i}")) for k in ("treg", "crush") for i in range(3)]
        load = Loader({"*": TimeoutError("timed out")})
        self.run_backfill(rows, budget=20, load=load)
        self.assertEqual(len(load.calls), 1)
        with patch.object(feed, "PACE_START_SLOW", True):        # a station's own address: the slowest row first
            load = Loader()
            counts, state, *_ = self.run_backfill(rows, budget=20, load=load, state={})
        self.assertEqual(len(load.calls), 1)
        self.assertEqual(state["backfill"]["pace"]["sierra"]["strikes"], len(feed.BACKFILL_PACE) - 1)


class TryLimitTests(Base):
    def test_empty_page_is_tried_twice_a_day_apart_then_left(self):
        self.providers["alpha"] = source("Alpha", detail=lambda page, url: {})
        feed.PROVIDERS.update(self.providers)
        rows = [home("h", "2026-12-07", entry("alpha", "alpha/1"))]
        state, load = {}, Loader()
        self.run_backfill(rows, load=load, state=state)
        self.run_backfill(rows, load=load, state=state, now=NOW + timedelta(hours=20))   # under a day: waits
        self.assertEqual(len(load.calls), 1)
        self.run_backfill(rows, load=load, state=state, now=NOW + timedelta(hours=25))
        counts, *_ = self.run_backfill(rows, load=load, state=state, now=NOW + timedelta(hours=50))
        self.assertEqual(len(load.calls), 2)
        self.assertEqual(counts["exhausted"], 1)
        self.assertEqual(state["backfill"]["pages"]["alpha/1"]["tries"], 2)

    def test_a_page_that_gave_gallery_and_text_is_never_opened_again(self):
        rows = [home("h", "2026-12-07", entry("alpha", "alpha/1"))]
        counts, state, *_ = self.run_backfill(rows)
        self.assertEqual(counts["filled"]["both"], 1)
        self.assertTrue(state["backfill"]["pages"]["alpha/1"]["done"])
        load = Loader()
        self.run_backfill(rows, load=load, state=state, now=NOW + timedelta(days=3))
        self.assertEqual(load.calls, [])

    def test_state_and_overlay_persist_and_the_merge_keeps_the_result(self):
        rows = [home("1 TEST ST 19100", "2026-12-07", entry("alpha", "alpha/1", photos=PHOTOS[:1]), photos=PHOTOS[:1],
                     firstSeen="2026-12-07T00:00:00+00:00", lastSeen="2026-12-07T00:00:00+00:00")]
        merged = {"status": "ready", "city": "philadelphia", "rows": rows}
        feed.write_snapshot(self.root / "philadelphia" / "listings.json", merged)
        with patch("builtins.print"):
            run = feed.backfill_only(self.root, "philadelphia", NOW, 5, load=Loader(), pause=lambda _: None)
        self.assertEqual(run["filled"]["both"], 1)
        state_text = (self.root / "philadelphia" / "harvest-state.json").read_text()
        self.assertNotIn(TEXT, state_text)   # no description text in the state file
        self.assertEqual(json.loads(state_text)["backfill"]["pages"]["alpha/1"]["tries"], 1)
        row = json.loads((self.root / "philadelphia" / "listings.json").read_text())["rows"][0]
        self.assertEqual((row["description"], len(row["photos"])), (TEXT, len(PHOTOS)))
        self.assertTrue(row["sources"][0]["detailRead"])
        # a later merge (no new reads) keeps what the backfill found
        again = feed.merge_city(self.root, "philadelphia", NOW + timedelta(hours=12))
        self.assertEqual(len(again["rows"][0]["photos"]), len(PHOTOS))

    def test_log_line_has_counts_and_no_text(self):
        rows = [home("h", "2026-12-07", entry("alpha", "alpha/1")), home("g", "2026-12-07", entry("beta", "beta/1"),
                                                                        description=TEXT)]
        counts, _, _, _, lines = self.run_backfill(rows, load=Loader({"beta/1": Blocked("HTTP 429", 429)}))
        line = lines[-1]
        self.assertNotIn(TEXT, line)
        for part in ("candidates 2", "missing both 1", "gallery only 1", "read 2 pages", "filled both 1",
                     "refused beta 429 1", "remaining 1 (resting 1)", "tries exhausted 0"):
            self.assertIn(part, line)

    def test_dry_run_requests_nothing_and_writes_nothing(self):
        rows = [home(f"h{i}", f"2026-12-0{i + 1}", entry("alpha", f"alpha/{i}")) for i in range(4)]
        load = Loader()
        counts, state, *_ = self.run_backfill(rows, budget=2, per_source=2, load=load, dry_run=True)
        self.assertEqual(load.calls, [])
        self.assertEqual([p["key"] for p in counts["plan"]], ["h3", "h2"])
        self.assertEqual(state, {})
        self.assertFalse((self.root / "philadelphia" / feed.BACKFILL_FILE).exists())


class RotationTests(Base):
    """Each incomplete home goes through its sites, fewest recent refusals first, until it is filled."""

    def test_fewest_recent_refusals_first_trulia_included(self):
        rows = [home("h", "2026-12-07", entry("trulia", "trulia/1", summary="Blurb..."), entry("alpha", "alpha/1"))]
        load = Loader()
        self.run_backfill(rows, load=load, publishers={"alpha": {"blocks": 1, "failures": 1}})
        self.assertEqual(load.calls, ["trulia/1"])   # Trulia had no refusals; it filled the home, alpha not needed
        load = Loader()
        self.run_backfill(rows, load=load, publishers={"trulia": {"blocks": 2}}, state={})
        self.assertEqual(load.calls, ["alpha/1"])

    def test_first_site_empty_then_the_second_fills(self):
        self.providers["alpha"] = source("Alpha", detail=lambda page, url: {})
        feed.PROVIDERS.update(self.providers)
        rows = [home("h", "2026-12-07", entry("alpha", "alpha/1"), entry("beta", "beta/1"))]
        load = Loader()
        counts, state, *_ = self.run_backfill(rows, load=load, publishers={"beta": {"failures": 1}})
        self.assertEqual(load.calls, ["alpha/1", "beta/1"])
        self.assertEqual((counts["filled"]["both"], counts["rotated"], counts["empty"]), (1, 1, 0))
        self.assertEqual(state["backfill"]["pages"]["alpha/1"]["result"], "empty")

    def test_first_site_refused_rests_and_the_home_continues_on_the_next(self):
        rows = [home("h1", "2026-12-07", entry("alpha", "alpha/1"), entry("beta", "beta/1")),
                home("h2", "2026-12-06", entry("alpha", "alpha/2"), entry("beta", "beta/2"))]
        load = Loader({"alpha/1": Blocked("HTTP 429", 429)})
        counts, state, publishers, _, _ = self.run_backfill(rows, load=load, publishers={"beta": {"failures": 1}})
        self.assertEqual(load.calls, ["alpha/1", "beta/1", "beta/2"])   # alpha rests for the rest of the run
        self.assertEqual(counts["filled"]["both"], 2)
        self.assertGreater(state["backfill"]["pace"]["alpha"]["restUntil"], NOW.isoformat())

    def test_gallery_from_one_site_and_description_from_another(self):
        self.providers["alpha"] = source("Alpha", detail=lambda page, url: {"photos": PHOTOS})
        self.providers["beta"] = source("Beta", detail=lambda page, url: {"description": TEXT})
        feed.PROVIDERS.update(self.providers)
        rows = [home("1 TEST ST 19100", "2026-12-07", entry("alpha", "alpha/1", source="Alpha"),
                     entry("beta", "beta/1", source="Beta"), firstSeen="2026-12-07T00:00:00+00:00")]
        feed.write_snapshot(self.root / "philadelphia" / "listings.json", {"status": "ready", "rows": rows})
        with patch("builtins.print"):
            run = feed.backfill_only(self.root, "philadelphia", NOW, 10, load=Loader(), pause=lambda _: None)
        self.assertEqual((run["filled"]["gallery"], run["filled"]["description"], run["rotated"]), (1, 1, 1))
        row = json.loads((self.root / "philadelphia" / "listings.json").read_text())["rows"][0]
        self.assertEqual((row["description"], len(row["photos"])), (TEXT, len(PHOTOS)))
        by = {e["provider"]: e for e in row["sources"]}
        self.assertEqual((len(by["alpha"].get("photos") or []), by["beta"].get("description")), (len(PHOTOS), TEXT))
        self.assertEqual(listing_analysis.photo_subject(row)["source"], "Alpha")   # each credited to its own site

    def test_trulia_only_home_opens_trulia(self):
        rows = [home("t", "2026-12-07", entry("trulia", "trulia/1"))]
        load = Loader()
        self.run_backfill(rows, load=load)
        self.assertEqual(load.calls, ["trulia/1"])

    def test_a_resting_site_is_skipped_for_the_next(self):
        rows = [home("h", "2026-12-07", entry("trulia", "trulia/1"), entry("alpha", "alpha/1"))]
        publishers = {"alpha": {"coolUntil": (NOW + timedelta(hours=5)).isoformat()}}
        load = Loader()
        self.run_backfill(rows, load=load, publishers=publishers)
        self.assertEqual(load.calls, ["trulia/1"])


class BuiltLinkTests(Base):
    """Philadelphia: a link built from the street address (EveryHome), opened only when verified to be the home."""

    def setUp(self):
        super().setUp()
        self.seen = []

        def built_url(address, zip_code, city):
            return f"eh/{zip_code}/{address.split()[0]}"

        def same_home(page, address, zip_code, price):
            self.seen.append(page)
            return page != "another home"

        self.providers["everyhome"] = source("EveryHome", built_url=built_url, same_home=same_home)
        feed.PROVIDERS.update(self.providers)

    def rows(self, n=1):
        return [home(f"{i} TEST ST 19100", "2026-12-07", entry("trulia", f"trulia/{i}"), zip="19100")
                for i in range(n)]

    def test_built_link_fills_the_home_and_adds_the_sites_copy(self):
        rows = self.rows()
        load = Loader({"trulia/0": Blocked("HTTP 403", 403)})
        counts, state, *_ = self.run_backfill(rows, load=load)
        self.assertEqual(load.calls, ["trulia/0", "eh/19100/0"])
        self.assertEqual((counts["built"]["opened"], counts["built"]["gave"], counts["filled"]["both"]), (1, 1, 1))
        overlay = json.loads((self.root / "philadelphia" / feed.BACKFILL_FILE).read_text())["pages"]
        feed.apply_backfill(rows, overlay)
        copy = next(e for e in rows[0]["sources"] if e["provider"] == "everyhome")
        self.assertEqual((copy["url"], copy["source"], copy["description"]), ("eh/19100/0", "EveryHome", TEXT))
        self.assertEqual(listing_analysis.photo_subject(rows[0])["photoListingUrl"], "eh/19100/0")

    def test_a_built_link_for_another_home_is_not_used_and_not_a_refusal(self):
        load = Loader({"trulia/0": Blocked("HTTP 403", 403), "*": "another home"})
        counts, state, publishers, *_ = self.run_backfill(self.rows(), load=load)
        self.assertEqual((counts["built"]["notThere"], counts["filled"]["both"]), (1, 0))
        self.assertTrue(state["backfill"]["pages"]["eh/19100/0"]["done"])
        self.assertNotIn("everyhome", publishers)   # no cool-down, no failure recorded

    def test_404s_stop_built_links_after_five_in_a_row(self):
        from urllib.error import HTTPError
        answers = {f"trulia/{i}": Blocked("HTTP 403", 403) for i in range(8)}
        answers["*"] = HTTPError("u", 404, "Not Found", {}, None)
        load = Loader(answers)
        counts, state, publishers, *_ = self.run_backfill(self.rows(8), load=load, budget=40, per_source=40)
        built = [u for u in load.calls if u.startswith("eh/")]
        self.assertEqual(len(built), feed.BUILT_MISSES_IN_A_ROW)
        self.assertTrue(counts["built"]["stopped"])
        self.assertNotIn("everyhome", publishers)
        self.assertEqual(counts["refused"], {"trulia": {"403": 1}})   # Trulia refused once, then rested

    def test_no_built_link_outside_philadelphia_or_for_a_home_the_site_already_lists(self):
        row = home("h", "2026-12-07", entry("everyhome", "eh/real"), zip="19100")
        options, _ = feed.backfill_options({"row": row}, "philadelphia", {}, {})
        self.assertEqual([o["url"] for o in options], ["eh/real"])
        options, _ = feed.backfill_options({"row": self.rows()[0]}, "chicago", {}, {})
        self.assertFalse(any(o["built"] for o in options))


class EveryHomeLinkTests(unittest.TestCase):
    """The real EveryHome link builder and same-home check, on made-up addresses and a made-up page."""

    def test_links_built_from_each_publishers_address_style(self):
        from engine.listing_sources.everyhome import built_url
        base = "https://www.everyhome.com/Home/"
        cases = {("12 S  9th St #3B, Philadelphia, PA 19100", "19100"): "12-South-9th-Street-Unit-3B",   # Trulia style
                 ("12 S 9Th Street # 3b, Philadelphia, PA, 19100", "19100"): "12-South-9th-Street-Unit-3B",
                 ("40-42 E Test Ave E Philadelphia, PA 19100", "19100"): "40-East-Test-Avenue",          # Movoto style
                 ("7 Example Place B, Philadelphia, PA 19100", "19100"): "7-Example-Place-Unit-B",
                 ("5 W Sample Rd, Philadelphia, PA 19100", "19100"): "5-West-Sample-Road"}
        for (address, zip_code), path in cases.items():
            self.assertEqual(built_url(address, zip_code), f"{base}{path}-Philadelphia-Pennsylvania-19100", address)
        for address in (", Philadelphia, PA 19100", "Test Street, Philadelphia", "12 O'Test St, Philadelphia"):
            self.assertIsNone(built_url(address, "19100"))
        self.assertIsNone(built_url("12 S 9th St", "60600", "chicago"))
        for odd in ("1910?", "19/..", "", None):   # only a ZIP's digits go into the link
            self.assertIsNone(built_url("12 S 9th St", odd), odd)
        self.assertTrue(built_url("12 S 9th St", "19100-1234").endswith("-19100"))

    def test_same_home_needs_number_street_zip_and_a_close_price(self):
        from engine.listing_sources.everyhome import same_home
        from engine.listing_sources.pages import Page
        page = Page('<html><head><meta property="og:title" content="12 South 9th Street, Philadelphia, PA 19100">'
                    '</head><body><h1>12 South 9th Street</h1><div>$250,000</div></body></html>')
        self.assertTrue(same_home(page, "12 S 9th St, Philadelphia, PA 19100", "19100", 255000))
        self.assertFalse(same_home(page, "14 S 9th St, Philadelphia, PA 19100", "19100", 250000))
        self.assertFalse(same_home(page, "12 S 9th St, Philadelphia, PA 19101", "19101", 250000))
        self.assertFalse(same_home(page, "12 S 9th St, Philadelphia, PA 19100", "19100", 400000))


class KeysOptionTests(Base):
    def test_only_the_listed_homes_in_the_listed_order(self):
        rows = [home(f"h{i}", "2026-12-07", entry("alpha", f"alpha/{i}")) for i in range(4)]
        load = Loader()
        counts, *_ = self.run_backfill(rows, load=load, only=["h1", "h3", "missing"])
        self.assertEqual((load.calls, counts["candidates"]), (["alpha/1", "alpha/3"], 2))


class FullTextSummaryTests(unittest.TestCase):
    """A summary made from a home's full own-page text is not displaced by a blurb, nor redone for the same text."""

    def setUp(self):
        self.blurb = "A cut-off blurb about a test home that runs on and on..."
        self.full = home("k", "2026-12-07", entry("everyhome", "e", description=TEXT), description=TEXT)
        own = listing_summary.own_text(self.full)
        self.record = {"hash": listing_summary.text_hash(listing_summary.description_of(self.full)),
                       "fullText": True, "fullHash": listing_summary.text_hash(own),
                       "facts": [{"text": "Sold as-is", "kind": "terms"}], "summary": "The house is sold as-is.",
                       "promptVersion": listing_summary.PROMPT_VERSION, "date": "2026-12-07"}

    def test_a_blurb_or_nothing_keeps_the_full_text_record(self):
        results = {"k": self.record}
        for row in (home("k", "2026-12-07", entry("trulia", "t"), summary=self.blurb),    # the cloud's blurb
                    home("k", "2026-12-07", entry("trulia", "t"))):                         # no text at all
            self.assertIs(listing_summary._current(results, row), self.record)
            self.assertEqual(listing_summary.card_summary_for(results, row), "The house is sold as-is.")
            self.assertEqual(listing_summary.pending([row], results), [])
            self.assertEqual(listing_summary.pending([row], {"k": {**self.record, "promptVersion": "old"}}), [])

    def test_the_same_page_read_again_beside_a_blurb_is_no_change(self):
        row = home("k", "2026-12-07", entry("trulia", "t"), entry("everyhome", "e", description=TEXT),
                   description=TEXT, summary=self.blurb)
        self.assertIs(listing_summary._current({"k": self.record}, row), self.record)
        self.assertEqual(listing_summary.pending([row], {"k": self.record}), [])

    def test_a_different_own_page_text_keeps_the_full_text_record(self):
        # read from its page text with a fact kept: never read again, whatever the text does (owner, 2026-12-15)
        other = TEXT.replace("made-up", "different made-up")
        row = home("k", "2026-12-07", entry("everyhome", "e", description=other), description=other)
        self.assertIs(listing_summary._current({"k": self.record}, row), self.record)
        self.assertEqual(listing_summary.pending([row], {"k": self.record}), [])

    def test_a_blurb_record_is_not_full_text_and_yields_to_full_text(self):
        row = home("k", "2026-12-07", entry("trulia", "t"), summary=self.blurb)
        rec = {"hash": listing_summary.text_hash(self.blurb), "facts": [], "promptVersion": listing_summary.PROMPT_VERSION}
        self.assertIs(listing_summary._current({"k": rec}, row), rec)
        self.assertEqual(listing_summary.own_text(row), "")
        self.assertIsNone(listing_summary._current({"k": rec}, self.full))

    def test_records_written_from_own_page_text_are_marked(self):
        class Backend:
            model = "test"

            def summarise(self, message, **kw):
                out = {"listings": [{"id": x["id"], "facts": [{"text": "Sold as-is", "kind": "terms",
                                                               "quote": "sold as-is"}], "summary": ""}
                                    for x in json.loads(message)["listings"]]}
                return {"structured_output": out, "usage": {}, "total_cost_usd": 0.0, "duration_ms": 1}

            def rewrite(self, message):
                out = {"listings": [{"id": x["id"], "summary": ""} for x in json.loads(message)["listings"]]}
                return {"structured_output": out, "usage": {}, "total_cost_usd": 0.0, "duration_ms": 1}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "philadelphia").mkdir()
            text = TEXT + " Sold as-is."
            rows = [home("full", "2026-12-07", entry("everyhome", "e"), description=text),
                    home("blurb", "2026-12-07", entry("trulia", "t"), summary=self.blurb + " Sold as-is.")]
            (root / "philadelphia" / "listings.json").write_text(json.dumps({"rows": rows}))
            with patch("builtins.print"):
                listing_summary.summarise_city(root, "philadelphia", backend=Backend(), cache_dir=root / "store",
                                               now=NOW, log=lambda m: None, max_calls=4)
            store = listing_summary.load_store(root / "store", "philadelphia")
        self.assertTrue(store["full"].get("fullText"))
        self.assertEqual(store["full"]["fullHash"], listing_summary.text_hash(text))
        self.assertNotIn("fullText", store["blurb"])

    def test_card_reason_follows_the_full_text_record(self):
        from engine import listing_cards
        row = home("k", "2026-12-07", entry("trulia", "t"))
        card = {"date": "2026-12-07", "url": "t", "address": "k"}
        ctx = {"today": "2026-12-08", "removals": set(), "summaryStore": True, "summaries": {"k": self.record}}
        self.assertEqual(listing_cards.summary_none(card, row, ctx), "checks")   # stored (shown unless names a place)
        self.assertEqual(listing_cards.summary_none(card, row, {**ctx, "summaries": {}}), "none")
        self.assertEqual(listing_cards.summary_none({**card, "date": "2026-10-01"}, row, ctx), "old")


class MergeTests(unittest.TestCase):
    def test_full_text_and_largest_gallery_win_whatever_comes_first(self):
        trulia = {"provider": "trulia", "asOf": "2026-12-08T00:00:00", "url": "t", "address": "1 A St", "date": "2026-12-07",
                  "price": 1, "source": "Trulia", "photos": PHOTOS[:1], "summary": "Blurb..."}
        other = {"provider": "movoto", "asOf": "2026-12-01T00:00:00", "url": "m", "address": "1 A St",
                 "date": "2026-12-07", "price": 1, "source": "Movoto", "photos": PHOTOS, "description": TEXT}
        stub = {**other, "url": "e", "provider": "everyhome", "source": "EveryHome", "photos": PHOTOS[:2],
                "description": "No Description was included with this property, and this placeholder is long."}
        for entries in ([trulia, other, stub], [stub, other, trulia]):
            row = feed.merge_home("k", [dict(e) for e in entries])
            self.assertEqual((row["description"], len(row["photos"])), (TEXT, len(PHOTOS)))
            subject = listing_analysis.photo_subject(row)
            self.assertEqual((subject["source"], subject["photoListingUrl"]), ("Movoto", "m"))   # credit: the gallery's own

    def test_fresh_search_card_keeps_earlier_full_copy_of_another_source(self):
        old = {"key": "k", "url": "m", "date": "2026-12-01", "price": 1, "photos": PHOTOS, "description": TEXT,
               "firstSeen": "2026-12-01T00:00:00", "lastSeen": "2026-12-01T00:00:00",
               "sources": [{"provider": "movoto", "url": "m", "asOf": "2026-12-01T00:00:00", "photos": PHOTOS,
                            "description": TEXT, "source": "Movoto"}]}
        fresh = {"key": "k", "url": "t", "date": "2026-12-01", "price": 1, "photos": PHOTOS[:1], "description": None,
                 "summary": "Blurb...", "sources": [{"provider": "trulia", "url": "t", "asOf": "2026-12-08T00:00:00",
                                                     "photos": PHOTOS[:1], "summary": "Blurb..."}]}
        row = feed.carry_forward([fresh], [old], {}, "2026-06-01")[0]
        self.assertEqual((row["description"], len(row["photos"])), (TEXT, len(PHOTOS)))
        self.assertEqual({e["provider"] for e in row["sources"]}, {"trulia", "movoto"})


class DownstreamTests(unittest.TestCase):
    def test_longer_text_is_summarised_again_and_gallery_is_queued(self):
        blurb = home("k", "2026-12-07", entry("trulia", "t", summary="A cut-off blurb about a test home that runs on..."))
        blurb.update(summary="A cut-off blurb about a test home that runs on...", photos=PHOTOS[:1])
        text = listing_summary.description_of(blurb)
        results = {"k": {"hash": listing_summary.text_hash(text), "facts": [], "summary": "",
                         "promptVersion": listing_summary.PROMPT_VERSION, "date": "2026-12-07"}}
        self.assertEqual(listing_summary.pending([blurb], results), [])   # the blurb's empty record is current
        feed.apply_backfill([blurb], {"t": {"description": TEXT, "photos": PHOTOS}})
        self.assertEqual([h["key"] for h, _ in listing_summary.pending([blurb], results)], ["k"])
        self.assertGreaterEqual(len(listing_analysis.photo_subject(blurb)["photos"]), listing_analysis.MIN_PHOTOS)
        self.assertEqual(listing_analysis.photo_none(blurb, listing_analysis.photo_subject(blurb), NOW.date()), "pending")


if __name__ == "__main__":
    unittest.main()
