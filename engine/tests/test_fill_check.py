"""The pipeline's fill check (.github/scripts/fill_check.py): a Philadelphia or Norfolk home still waiting for its
summary or photo findings is timed from the first build that showed it waiting; more than HOURS is late, and the
owner's issue says so."""
import contextlib
import importlib.util
import io
import json
import re
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("fill_check", ROOT / ".github/scripts/fill_check.py")
fc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fc)

from engine.tests.test_test_gate import Issues   # noqa: E402  the same stand-in for the issues API

WF = ROOT / ".github" / "workflows"
NIGHT = datetime(2026, 12, 27, 6, 35, tzinfo=timezone.utc)    # the build after the night harvest (1:35 am Eastern)


def card(i, **why):
    return {"id": f"h{i}", "address": f"{i} Main St", "firstSeen": "2026-12-27", **why}


class Site:
    """A built data folder and a store, in a temporary directory."""

    def __enter__(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data, self.store = Path(self.tmp.name, "data"), Path(self.tmp.name, "store")
        return self

    def __exit__(self, *exc):
        self.tmp.cleanup()

    def build(self, now, **places):
        """One site build: write each place's cards, run the check, keep its record (as the pipeline does)."""
        for place, cards in places.items():
            Path(self.data, place).mkdir(parents=True, exist_ok=True)
            Path(self.data, place, "listing-cards.json").write_text(json.dumps({"city": place, "cards": cards}))
        out = Path(self.tmp.name, "out")
        out.write_text("")
        with contextlib.redirect_stdout(io.StringIO()) as printed:
            code = fc.run(self.data, self.store, now, env={"GITHUB_OUTPUT": str(out)})
        got = dict(line.split("=", 1) for line in out.read_text().splitlines())
        return code, got["state"], json.loads(got["items"]), got["note"], printed.getvalue()

    def record(self):
        return json.loads(Path(self.store, fc.RECORD).read_text())


class CheckTests(unittest.TestCase):
    def test_only_pending_counts_and_the_clock_starts_at_the_first_build_that_showed_it(self):
        final = [card(1, photoNone="few"), card(2, photoNone="none", summaryNone="empty"), card(3, summaryNone="short"),
                 card(4, photoNone="old"), card(5, photoNone="robots"), card(6)]
        with Site() as site:
            self.assertEqual(site.build(NIGHT, philadelphia=final, norfolk=[])[1], "ok")   # every reason there is final
            new = final + [card(7, photoNone="pending", summaryNone="pending"), card(8, photoNone="pending")]
            code, state, items, note, printed = site.build(NIGHT, philadelphia=new, norfolk=[card(1, summaryNone="pending")])
            self.assertEqual((code, state, items, note), (0, "waiting", [], ""))
            self.assertIn("[fill] philadelphia: 8 cards, 1 waiting for a summary (longest 0.0 h), "
                          "2 waiting for photo findings (longest 0.0 h)", printed)
            self.assertEqual(site.record()["places"]["philadelphia"],
                             {"summaryNone": {"h7": NIGHT.isoformat()},
                              "photoNone": {"h7": NIGHT.isoformat(), "h8": NIGHT.isoformat()}})
            # three hours on: the summary is written, home 8 is tagged, home 7 still waits; a home listed days ago
            # whose gallery was only read now starts its own clock now, whatever its first-seen date
            later = NIGHT + timedelta(hours=3)
            late_gallery = dict(card(9, photoNone="pending"), firstSeen="2026-12-20")
            _, state, _, _, _ = site.build(later, philadelphia=final + [card(7, photoNone="pending"), card(8), late_gallery],
                                           norfolk=[card(1)])
            self.assertEqual(state, "waiting")
            self.assertEqual(site.record()["places"], {
                "philadelphia": {"summaryNone": {}, "photoNone": {"h7": NIGHT.isoformat(), "h9": later.isoformat()}},
                "norfolk": {"summaryNone": {}, "photoNone": {}}})

    def test_more_than_eight_hours_is_late_then_recovered_then_ok(self):
        waiting = [card(7, photoNone="pending"), card(8, photoNone="pending", summaryNone="pending")]
        with Site() as site:
            site.build(NIGHT, philadelphia=waiting, norfolk=[card(1, summaryNone="pending")])
            at = NIGHT + timedelta(hours=fc.HOURS)                                       # exactly the limit: not late
            self.assertEqual(site.build(at, philadelphia=waiting, norfolk=[])[1], "waiting")
            at += timedelta(hours=2, minutes=30)
            fresh = card(9, photoNone="pending")                                         # arrived since: not late
            code, state, items, note, printed = site.build(at, philadelphia=waiting[:1] + [card(8, summaryNone="pending"), fresh],
                                                           norfolk=[])
            self.assertEqual((code, state), (0, "late"))                                 # the build is never failed
            self.assertEqual(items, ["Philadelphia: a summary", "Philadelphia: photo findings"])
            self.assertEqual(note, "Philadelphia: 1 of 1 waiting homes have waited more than 8 hours for a summary "
                                   "(longest 10 h); Philadelphia: 1 of 2 waiting homes have waited more than 8 hours "
                                   "for photo findings (longest 10 h)")
            self.assertIn(f"::warning::Fill check: {note}", printed)
            self.assertTrue(site.record()["late"])
            self.assertEqual(site.build(at + timedelta(hours=1), philadelphia=[card(7), card(8), fresh], norfolk=[])[1],
                             "recovered")                                                # closes the issue, once
            self.assertEqual(site.build(at + timedelta(hours=2), philadelphia=[card(7), card(8), fresh], norfolk=[])[1],
                             "waiting")
            self.assertEqual(site.build(at + timedelta(hours=3), philadelphia=[card(9)], norfolk=[])[1], "ok")

    def test_only_the_two_places_are_judged_and_unreadable_cards_keep_the_record(self):
        with Site() as site:
            site.build(NIGHT, philadelphia=[card(7, photoNone="pending")], norfolk=[],
                       nyc=[card(1, photoNone="pending", summaryNone="pending")])
            self.assertEqual(sorted(site.record()["places"]), ["norfolk", "philadelphia"])
            Path(site.data, "philadelphia", "listing-cards.json").write_text("{not json")
            _, state, items, _, printed = site.build(NIGHT + timedelta(hours=20), norfolk=[])
            self.assertEqual((state, items), ("waiting", []))                            # not judged, so not late
            self.assertIn("philadelphia: cards not readable; not judged in this build", printed)
            self.assertEqual(site.record()["places"]["philadelphia"]["photoNone"], {"h7": NIGHT.isoformat()})
            # readable again, still pending: its clock never stopped
            self.assertEqual(site.build(NIGHT + timedelta(hours=21), philadelphia=[card(7, photoNone="pending")])[1], "late")

    def test_a_record_that_cannot_be_read_starts_the_clocks_again(self):
        with Site() as site:
            Path(site.store, "build-state").mkdir(parents=True)
            for text in ("{broken", "[]", json.dumps({"places": {"philadelphia": {"photoNone": {"h7": "yesterday"}}}}),
                         json.dumps({"places": {"philadelphia": {"photoNone": {"h7": (NIGHT + timedelta(days=2)).isoformat()}}}})):
                Path(site.store, fc.RECORD).write_text(text)
                self.assertEqual(site.build(NIGHT, philadelphia=[card(7, photoNone="pending")], norfolk=[])[1], "waiting")
                self.assertEqual(site.record()["places"]["philadelphia"]["photoNone"], {"h7": NIGHT.isoformat()})

    def test_the_codes_are_the_engines(self):
        from engine import listing_analysis, listing_cards
        self.assertIn(fc.PENDING, listing_analysis.PHOTO_NONE)
        self.assertIn(fc.PENDING, listing_cards.SUMMARY_NONE)
        source = Path(ROOT, "engine", "listing_cards.py").read_text()
        for field in fc.KINDS:
            self.assertIn(f'card["{field}"] = ', source)
        self.assertLessEqual(set(fc.PLACES), set(listing_analysis.PHOTO_CITIES))


class AlertTests(unittest.TestCase):
    def test_one_issue_of_its_own_opened_kept_in_step_and_closed(self):
        gate = fc.test_gate()
        api = Issues({"number": 31, "state": "open", "title": gate.TITLE, "body": ""})    # the tests' issue: not ours
        kw = dict(title=fc.TITLE, write=fc.body, back="No home is waiting that long any more", log=lambda m: None)
        items = ["Philadelphia: photo findings"]
        self.assertEqual(gate.alert([], api, **kw), "none")
        self.assertEqual(gate.alert(items, api, "Philadelphia: 3 of 9 waiting homes ...", "https://x/run/1", **kw), "opened")
        issue = api.issues[-1]
        self.assertEqual(issue["title"], fc.TITLE)
        for text in ("- Philadelphia: photo findings\n", "At that build: Philadelphia: 3 of 9 waiting homes", "(https://x/run/1)",
                     "more than 8 hours", "photo tagging mode slow", "CLAUDE_CODE_OAUTH_TOKEN", "closes itself"):
            self.assertIn(text, issue["body"])
        self.assertEqual(gate.alert(items, api, "other counts", "https://x/run/2", **kw), "unchanged")   # no noise per build
        self.assertEqual(gate.alert(items + ["Norfolk: a summary"], api, **kw), "updated")
        self.assertIn("- Norfolk: a summary\n", issue["body"])
        self.assertEqual(gate.alert([], api, **kw), "closed")
        self.assertEqual((issue["state"], api.issues[0]["state"]), ("closed", "open"))
        self.assertEqual(api.calls[-2:], [("POST", "/41/comments"), ("PATCH", "/41")])


class WorkflowTests(unittest.TestCase):
    PIPELINE = (WF / "pipeline.yml").read_text()

    def job(self, name):
        return re.search(rf"^  {name}:\n(.*?)(?=^  [\w-]+:\n|\Z)", self.PIPELINE, re.S | re.M)[1]

    def test_the_pipeline_checks_the_cards_it_built_and_saves_the_record(self):
        run = self.job("run")
        self.assertIn("      - id: fill\n        name: Fill check\n        if: steps.mode.outputs.mode != 'fast'\n"
                      "        continue-on-error: true\n"
                      "        run: python .github/scripts/fill_check.py check web/public/data store\n", run)
        self.assertIn("      fill: ${{ steps.fill.outputs.state }}", run)
        self.assertLess(run.index("python -m engine.listing_cards"), run.index("name: Fill check"))       # the cards
        self.assertLess(run.index("name: Fill check"), run.index("name: Record what this build read"))    # the save
        self.assertIn("git add build-state", run[run.index("name: Record what this build read"):])
        self.assertTrue(fc.RECORD.startswith("build-state/"))

    def test_the_issue_job_can_write_issues_and_nothing_else(self):
        job = self.job("fill-alert")
        self.assertIn("    needs: run\n", job)
        self.assertEqual(sorted(re.findall(r"^      ([a-z-]+): (?:read|write)", job, re.M)), ["contents", "issues"])
        self.assertIn("python3 .github/scripts/fill_check.py alert", job)
        for name in ("fill_check.py", "test_gate.py"):                       # the two files the script is made of
            self.assertIn(f"            .github/scripts/{name}\n", job)
        self.assertNotIn("pip install", job)
        self.assertNotIn("${{ needs", job[job.index("run: "):])              # values reach the script through env only
        self.assertIn("needs.run.outputs.fill == 'late' || needs.run.outputs.fill == 'recovered'", job)


if __name__ == "__main__":
    unittest.main()
