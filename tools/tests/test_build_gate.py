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
        self.assertIn("changed nothing", why)

    def test_photo_tags_with_a_change_builds(self):
        self.assertTrue(bg.decide("workflow_run", "Photo tags", "success", self.marker, "k2", NOW)[0])

    def test_every_other_start_builds(self):
        for event, trigger in (("push", None), ("schedule", None), ("workflow_dispatch", None),
                               ("workflow_run", "Harvest live listings")):
            self.assertTrue(bg.decide(event, trigger, "success", self.marker, "k1", NOW)[0], (event, trigger))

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
