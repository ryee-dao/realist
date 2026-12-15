import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from tools import build_gate as bg

NOW = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)
TREE = "\n".join([
    "100644 blob aaa1\tlisting-analysis/philadelphia.json",
    "100644 blob bbb1\tlisting-analysis/crops/philadelphia/x.jpg",
    "100644 blob ccc1\tlisting-analysis/summaries/nyc.json",
    "100644 blob ddd1\tlisting-analysis/usage-ledger.jsonl",
    "100644 blob eee1\tlisting-analysis/repair-health.json",
    "100644 blob fff1\tlisting-analysis/tag-history/philadelphia.jsonl",
    "100644 blob 0001\tlisting-analysis/comparisons/philadelphia.json",
])


class KeyTests(unittest.TestCase):
    def test_only_what_the_site_reads_counts(self):
        key = bg.site_key(TREE)
        for name in ("usage-ledger.jsonl", "repair-health.json", "tag-history/philadelphia.jsonl",
                     "comparisons/philadelphia.json"):
            changed = TREE.replace(f"\tlisting-analysis/{name}", f"\tlisting-analysis/{name}").replace(
                next(l for l in TREE.splitlines() if l.endswith(name)).split()[2], "9999")
            self.assertEqual(bg.site_key(changed), key, name)
        self.assertNotEqual(bg.site_key(TREE.replace("aaa1", "aaa2")), key)            # a photo tag changed
        self.assertNotEqual(bg.site_key(TREE.replace("ccc1", "ccc2")), key)            # a summary changed
        self.assertNotEqual(bg.site_key(TREE + "\n100644 blob 1234\tlisting-analysis/crops/philadelphia/y.jpg"), key)
        self.assertEqual(bg.site_key("\n".join(reversed(TREE.splitlines()))), key)     # order does not matter


class DecideTests(unittest.TestCase):
    marker = {"key": "k1", "builtAt": (NOW - timedelta(hours=2)).isoformat()}

    def test_photo_tags_with_nothing_new_skips(self):
        build, why = bg.decide("workflow_run", "Photo tags", "success", self.marker, "k1", NOW)
        self.assertFalse(build)
        self.assertIn("nothing the site shows changed", why)

    def test_listing_summaries_are_gated_the_same_way(self):
        self.assertFalse(bg.decide("workflow_run", "Listing summaries", "success", self.marker, "k1", NOW)[0])
        self.assertTrue(bg.decide("workflow_run", "Listing summaries", "success", self.marker, "k2", NOW)[0])
        self.assertTrue(bg.decide("workflow_run", "Listing summaries", "failure", self.marker, "k2", NOW)[0])
        self.assertFalse(bg.decide("workflow_run", "Listing summaries", "cancelled", self.marker, "k2", NOW)[0])
        old = dict(self.marker, builtAt=(NOW - timedelta(hours=bg.MAX_AGE_HOURS)).isoformat())
        self.assertTrue(bg.decide("workflow_run", "Listing summaries", "success", old, "k1", NOW)[0])

    def test_a_run_that_replaced_a_waiting_one_still_builds_its_changes(self):
        # the harvest's rebuild read the branch (k1) before the summaries landed (k2); the summaries' waiting rebuild
        # is replaced by a later Photo tags run with nothing of its own: it compares with the build, so it builds
        self.assertTrue(bg.decide("workflow_run", "Photo tags", "success", self.marker, "k2", NOW)[0])

    def test_photo_tags_with_a_change_builds(self):
        self.assertTrue(bg.decide("workflow_run", "Photo tags", "success", self.marker, "k2", NOW)[0])

    def test_every_other_start_builds(self):
        for event, trigger in (("push", None), ("schedule", None), ("workflow_dispatch", None),
                               ("workflow_run", "Harvest live listings")):
            self.assertTrue(bg.decide(event, trigger, "success", self.marker, "k1", NOW)[0], (event, trigger))

    def test_a_summaries_run_that_dispatched_the_pipeline_is_gated_like_its_workflow_run(self):
        # a run the watchdog started (workflow token) starts no workflow_run; it dispatches with `after` instead
        self.assertFalse(bg.decide("workflow_dispatch", "Listing summaries", "", self.marker, "k1", NOW)[0])
        self.assertTrue(bg.decide("workflow_dispatch", "Listing summaries", "", self.marker, "k2", NOW)[0])
        self.assertTrue(bg.decide("workflow_dispatch", "none", "", self.marker, "k1", NOW)[0])    # a manual run

    def test_stale_missing_or_unreadable_builds(self):
        old = dict(self.marker, builtAt=(NOW - timedelta(hours=bg.MAX_AGE_HOURS)).isoformat())
        self.assertTrue(bg.decide("workflow_run", "Photo tags", "success", old, "k1", NOW)[0])
        self.assertTrue(bg.decide("workflow_run", "Photo tags", "success", None, "k1", NOW)[0])
        self.assertTrue(bg.decide("workflow_run", "Photo tags", "success", {"key": "k1", "builtAt": "x"}, "k1", NOW)[0])
        self.assertTrue(bg.decide("workflow_run", "Photo tags", "success", self.marker, None, NOW)[0])

    def test_a_failed_tagging_run_builds_only_what_it_saved(self):
        self.assertTrue(bg.decide("workflow_run", "Photo tags", "failure", self.marker, "k2", NOW)[0])
        self.assertFalse(bg.decide("workflow_run", "Photo tags", "failure", self.marker, "k1", NOW)[0])
        self.assertFalse(bg.decide("workflow_run", "Photo tags", "cancelled", self.marker, "k2", NOW)[0])


class WorkflowTests(unittest.TestCase):
    """pipeline.yml gates exactly the workflows build_gate.py gates, and keeps idle runs out of its concurrency group."""
    text = (Path(__file__).resolve().parents[2] / ".github/workflows/pipeline.yml").read_text()

    def test_every_gated_workflow_triggers_the_pipeline_and_reads_the_data_branch(self):
        triggers = self.text[self.text.index("  workflow_run:"):]
        triggers = triggers[:triggers.index("\n\n")]
        gate = self.text[self.text.index("  gate:"):self.text.index("\n  run:")]
        for name in bg.GATED:
            self.assertIn(f'"{name}"', triggers)
            self.assertIn(f"github.event.workflow_run.name == '{name}'", gate)
            self.assertIn(f'[ "$TRIGGER" = "{name}" ]', gate)
        # a dispatch in place of a workflow_run (the `after` input) reads the data branch and is gated the same way
        self.assertIn("TRIGGER: ${{ github.event.workflow_run.name || inputs.after }}", gate)
        self.assertIn('{ [ "$EVENT" = workflow_run ] || [ "$EVENT" = workflow_dispatch ]; }', gate)

    def test_the_after_input_rebuilds_from_the_store_and_is_not_the_daily_run(self):
        head = self.text[:self.text.index("\npermissions:")]
        self.assertIn("      after:\n", head)
        self.assertIn("        type: choice\n        options: [none, Listing summaries]\n        default: none", head)
        self.assertIn("run-name: ${{ inputs.after == 'Listing summaries' && 'Data pipeline (after Listing summaries)'",
                      head)
        build = self.text[self.text.index("- name: Harvest, validate and build analytics"):]
        build = build[:build.index("\n      - name:")]
        self.assertIn("AFTER_RUN: ${{ inputs.after }}", build)
        self.assertIn('if [ "$EVENT" = "workflow_run" ] || [ "$AFTER_RUN" = "Listing summaries" ]; then', build)
        self.assertNotIn("inputs.", build[build.index("run: |"):])        # inputs reach the script only by env
        sold = self.text[self.text.index("- name: Refresh the sold listing feed"):]
        self.assertIn("inputs.after != 'Listing summaries'", sold[:sold.index("run: |")])

    def test_idle_runs_get_a_group_of_their_own(self):
        group = self.text[self.text.index("\nconcurrency:"):self.text.index("\njobs:")]
        self.assertIn("cancel-in-progress: false", group)
        self.assertIn("format('pipeline-idle-{0}', github.run_id) || 'pipeline'", group)
        for name in bg.GATED:      # the same failed runs the gate job looks at stay in the group
            self.assertIn(f"github.event.workflow_run.name == '{name}'", group)
        try:
            import yaml
        except ImportError:
            return
        doc = yaml.safe_load(self.text)
        self.assertTrue(doc["concurrency"]["group"].startswith("${{ ") and doc["concurrency"]["group"].endswith(" }}"))
        self.assertEqual(sorted(doc[True]["workflow_run"]["workflows"]),
                         sorted(["Harvest live listings", *bg.GATED]))


class StoreTests(unittest.TestCase):
    """The commands on a real git repository: key, mark, then decide through the environment."""

    def git(self, *args):
        subprocess.run(["git", "-C", self.store, *args], check=True, capture_output=True)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = self.tmp.name
        self.git("init", "-q", "-b", "data")
        self.git("config", "user.email", "t@example.test")
        self.git("config", "user.name", "t")
        Path(self.store, "listing-analysis").mkdir()
        Path(self.store, "listing-analysis", "philadelphia.json").write_text("{}")
        Path(self.store, "listing-analysis", "usage-ledger.jsonl").write_text("")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "one")

    def tearDown(self):
        self.tmp.cleanup()

    def decide(self):
        out = Path(self.store, "out.txt")
        env = dict(os.environ, EVENT="workflow_run", TRIGGER="Photo tags", CONCLUSION="success", GITHUB_OUTPUT=str(out))
        subprocess.run([sys.executable, bg.__file__, "decide", self.store], env=env, check=True, capture_output=True)
        lines = dict(l.split("=", 1) for l in out.read_text().splitlines())
        out.unlink()
        return lines["build"]

    def commit(self, name, text):
        Path(self.store, "listing-analysis", name).write_text(text)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", name)

    def test_round_trip(self):
        self.assertEqual(self.decide(), "true")                     # no record of a build yet
        key = bg.store_key(self.store)
        self.assertEqual(bg.main(["mark", self.store, key]), 0)
        self.git("add", "build-state")
        self.git("commit", "-q", "-m", "build")
        self.assertEqual(json.loads(Path(self.store, bg.MARKER).read_text())["key"], key)
        self.commit("usage-ledger.jsonl", '{"at": "now"}\n')        # only the ledger changed
        self.assertEqual(self.decide(), "false")
        self.commit("philadelphia.json", '{"results": {}}')         # a photo tag changed
        self.assertEqual(self.decide(), "true")

    def test_no_clone_builds(self):
        out = Path(self.tmp.name) / "o.txt"
        env = dict(os.environ, EVENT="workflow_run", TRIGGER="Photo tags", CONCLUSION="success", GITHUB_OUTPUT=str(out))
        subprocess.run([sys.executable, bg.__file__, "decide", str(Path(self.tmp.name) / "missing")], env=env,
                       check=True, capture_output=True)
        self.assertIn("build=true", out.read_text())


if __name__ == "__main__":
    unittest.main()
