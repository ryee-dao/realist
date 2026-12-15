import base64
import importlib.util
import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from engine import station

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("watchdog", ROOT / ".github/scripts/watchdog.py")
wd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wd)


def at(text):
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc)


def run(created, conclusion="success", event="schedule", status="completed", ended=None, title="Harvest live listings"):
    return {"created_at": created + "Z", "conclusion": conclusion, "event": event, "status": status,
            "updated_at": (ended or created) + "Z", "display_title": title}


HOUR = timedelta(hours=1)


class WatchdogTest(unittest.TestCase):
    def test_slots(self):
        self.assertEqual(wd.latest_slot("23 0,12,16,20 * * *", at("2026-11-25T21:00")), at("2026-11-25T20:23"))
        self.assertEqual(wd.latest_slot("23 0,12,16,20 * * *", at("2026-11-25T00:10")), at("2026-11-24T20:23"))
        self.assertEqual(wd.latest_slot("41 */2 * * *", at("2026-11-25T22:41")), at("2026-11-25T22:41"))
        self.assertEqual(wd.latest_slot("17 9 * * *", at("2026-11-25T09:00")), at("2026-11-24T09:17"))
        with self.assertRaises(ValueError):
            wd.latest_slot("0 0 * * 1", at("2026-11-25T09:00"))

    def test_every_watched_workflow_has_a_daily_schedule(self):
        for name in wd.WORKFLOWS:
            lines = wd.crons((ROOT / ".github/workflows" / name).read_text())
            self.assertTrue(lines, name)
            for line in lines:
                wd.latest_slot(line, at("2026-11-25T12:00"))

    def test_the_listing_summaries_are_watched_every_hour(self):
        self.assertIn("listing-summaries.yml", wd.WORKFLOWS)
        self.assertEqual(wd.WORKFLOWS["listing-summaries.yml"], ())   # a run after a harvest counts for the slot
        lines = wd.crons((ROOT / ".github/workflows/listing-summaries.yml").read_text())
        self.assertEqual(lines, ["11 * * * *"])
        now = at("2026-12-10T01:45") - wd.GRACE
        slot = max(wd.latest_slot(c, now) for c in lines)
        self.assertEqual(slot, at("2026-12-10T01:11"))
        self.assertEqual(wd.decide([], slot), "start")                                          # skipped: restarted
        self.assertEqual(wd.decide([run("2026-12-10T01:13:00", event="workflow_run")], slot), "ok")
        self.assertEqual(wd.decide([run("2026-12-10T01:13:00", status="in_progress")], slot), "wait")

    def test_decide(self):
        slot = at("2026-11-25T20:41")
        old = run("2026-11-25T16:04:59")
        self.assertEqual(wd.decide([old], slot), "start")                                  # skipped
        self.assertEqual(wd.decide([run("2026-11-25T21:50:00"), old], slot), "ok")         # late but ran
        self.assertEqual(wd.decide([run("2026-11-25T20:45:00", None, status="queued"), old], slot), "wait")
        self.assertEqual(wd.decide([run("2026-11-25T20:45:00", "failure"), old], slot), "start")
        self.assertEqual(wd.decide([run("2026-11-25T20:4%d:00" % i, "failure") for i in (5, 6, 7)], slot), "stop")
        rebuild = run("2026-11-25T21:00:00", event="workflow_run")
        self.assertEqual(wd.decide([rebuild], slot, ("workflow_run",)), "start")           # a rebuild is not the harvest
        self.assertEqual(wd.decide([rebuild], slot), "ok")
        # a rebuild the summaries dispatched in place of its workflow_run (pipeline.yml `after`) is not the daily run
        after = run("2026-11-25T21:00:00", event="workflow_dispatch", title="Data pipeline (after Listing summaries)")
        self.assertEqual(wd.decide([after], slot, ("workflow_run",)), "start")
        self.assertEqual(wd.decide([run("2026-11-25T21:00:00", event="workflow_dispatch", title="Data pipeline")],
                                   slot, ("workflow_run",)), "ok")
        pipeline = (ROOT / ".github/workflows/pipeline.yml").read_text()
        self.assertIn("'Data pipeline (after Listing summaries)'", pipeline)
        self.assertIn(wd.AFTER_TITLE + "Listing summaries)", pipeline)


class RetryTest(unittest.TestCase):
    """The listings harvest, photo tags and summaries: a failed run is retried an hour after it ended, 3 times."""
    slot = at("2026-12-11T12:23")
    now = at("2026-12-11T15:00")

    def decide(self, runs, now=None):
        return wd.decide(runs, self.slot, (), now or self.now, retry=True)

    def test_the_watched_ones(self):
        self.assertEqual(wd.RETRY, {"listings.yml", "photo-tags.yml", "listing-summaries.yml"})
        self.assertTrue(wd.RETRY <= set(wd.WORKFLOWS))
        self.assertEqual((wd.RETRY_AFTER, wd.RETRIES), (HOUR, 3))

    def test_a_failure_waits_an_hour_then_is_retried(self):
        failed = run("2026-12-11T14:00:00", "failure", ended="2026-12-11T14:30:00")
        self.assertEqual(self.decide([failed]), "wait")                                # ended 30 minutes ago
        self.assertEqual(self.decide([failed], at("2026-12-11T15:31")), "start")       # over an hour
        for how in ("timed_out", "cancelled"):
            self.assertEqual(self.decide([dict(failed, conclusion=how)], at("2026-12-11T15:31")), "start")
        self.assertEqual(self.decide([failed, run("2026-12-11T12:30:00")], at("2026-12-11T15:31")), "start")

    def test_three_retries_in_a_row_then_only_the_slots(self):
        times = ("14:50", "13:40", "12:30")
        three = [run(f"2026-12-11T{t}:00", "failure") for t in times]          # the first failure and 2 retries
        self.assertEqual(self.decide(three, at("2026-12-11T16:00")), "start")       # the third retry
        four = [run("2026-12-11T16:00:00", "failure")] + three
        self.assertEqual(self.decide(four, at("2026-12-11T18:00")), "stop")
        self.assertEqual(wd.decide(four, at("2027-01-01T00:23"), (), at("2027-01-01T01:00"), True), "start")  # next slot skipped
        self.assertEqual(self.decide([run("2026-12-11T17:00:00")] + four), "ok")   # a success ends the streak
        self.assertEqual(self.decide([run("2026-12-11T16:00:00", status="in_progress", conclusion=None)] + three), "wait")

    def test_a_skipped_slot_is_still_started_at_once(self):
        self.assertEqual(self.decide([run("2026-12-11T08:00:00")]), "start")
        self.assertEqual(self.decide([run("2026-12-11T12:25:00")]), "ok")


class HomeTest(unittest.TestCase):
    """While the home station is stale, the cloud reads about every RUN_EVERY_HOURS on its own."""
    now = at("2026-12-11T06:00")

    def beat(self, hours_ago):
        return {"station": "home", "deliveredAt": (self.now - timedelta(hours=hours_ago)).isoformat()}

    def due(self, beat, runs):
        return wd.home_due(beat, runs, self.now)

    def test_the_rule_is_the_engines(self):
        self.assertEqual(wd.station().STALE_HOURS, station.STALE_HOURS)
        self.assertEqual(self.due(self.beat(station.STALE_HOURS - 0.1), []), "fresh")
        self.assertEqual(self.due(self.beat(station.STALE_HOURS + 0.1), []), "start")

    def test_fresh_home_no_harvest(self):
        self.assertEqual(self.due(self.beat(2), []), "fresh")
        self.assertEqual(self.due(self.beat(9.4), []), "start")    # the 2026-12-11 01:42 case: 9.4 h, read nothing

    def test_stale_home_and_no_recent_run_starts_one(self):
        self.assertEqual(self.due(self.beat(12), [run("2026-12-10T21:30:00")]), "start")   # 8.5 h ago
        self.assertEqual(self.due(None, []), "start")                                       # never delivered

    def test_a_run_since_home_went_stale_or_in_the_last_8_hours_is_enough(self):
        self.assertEqual(self.due(self.beat(10), [run("2026-12-11T05:00:00", "failure")]), "ran")   # a failure counts
        # home went stale 1.5 h ago (delivered 10 h ago); a run 3 h ago, while home was still fresh, read nothing of it
        self.assertEqual(self.due(self.beat(10), [run("2026-12-11T03:00:00")]), "start")
        self.assertEqual(self.due(self.beat(30), [run("2026-12-11T03:00:00")]), "ran")    # stale long ago: 8 h rule
        self.assertEqual(self.due(None, [run("2026-12-10T23:00:00")]), "ran")

    def test_a_run_in_progress_waits(self):
        self.assertEqual(self.due(self.beat(12), [run("2026-12-11T05:50:00", None, status="queued")]), "wait")

    def test_a_sold_run_is_not_a_for_sale_read(self):
        now = at("2026-12-11T20:00")
        beat = {"deliveredAt": (now - timedelta(hours=20)).isoformat()}
        self.assertEqual(wd.home_due(beat, [run("2026-12-11T16:24:00")], now), "start")
        forced = run("2026-12-11T16:05:00", title="Harvest live listings (for sale)")
        self.assertEqual(wd.home_due(beat, [forced], now), "ran")

    def test_the_heartbeat_is_read_from_the_data_branch_without_the_network(self):
        doc = {"station": "home", "deliveredAt": "2026-12-11T05:00:00+00:00"}
        answer = {"content": base64.b64encode(json.dumps(doc).encode()).decode()}
        with patch.object(wd, "_call", return_value=answer) as call:
            self.assertEqual(wd.read_heartbeat("owner/repo", "t"), doc)
        self.assertIn("contents/stations/home/heartbeat.json?ref=data", call.call_args[0][0])
        self.assertEqual(wd.HEARTBEAT, f"{station.FOLDER}/{station.PRIMARY_STATION}/{station.HEARTBEAT}")

    def test_the_harvest_workflow_takes_a_for_sale_mode(self):
        text = (ROOT / ".github/workflows/listings.yml").read_text()
        self.assertIn("options: [auto, for_sale]", text)
        self.assertIn('--mode "$MODE"', text)
        self.assertIn(f"'Harvest live listings {wd.FOR_SALE_TITLE}'", text)


if __name__ == "__main__":
    unittest.main()
