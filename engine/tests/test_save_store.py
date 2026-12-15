"""The two writers of listing-analysis/ on the data branch (.github/scripts/save_store.py): neither loses the other's
writes, whichever saves first, and a refused push is retried on the new tip. Real git repositories, no network."""
import importlib.util
import json
import os
import subprocess
import tempfile
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("save_store", ROOT / ".github/scripts/save_store.py")
ss = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ss)

ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.test", "GIT_COMMITTER_NAME": "t",
       "GIT_COMMITTER_EMAIL": "t@example.test"}
SUMMARIES = ["listing-analysis/summaries", ss.LEDGER, ss.HEALTH]


def entry(at, kind="x"):
    return json.dumps({"at": at, "backend": "claude", "kind": kind, "calls": 1}, separators=(",", ":"))


def health(**records):
    return json.dumps({"version": 1, "components": records}, indent=1, sort_keys=True) + "\n"


def quiet(*a, **k):
    pass


class MergeTests(unittest.TestCase):
    def test_ledger_keeps_both_sides_additions_and_honours_pruning(self):
        old, a, b, c = entry("2026-12-01T00:00:00+00:00"), entry("2026-12-09T01:00:00+00:00"), \
            entry("2026-12-09T02:00:00+00:00", "summary"), entry("2026-12-09T03:00:00+00:00", "photo")
        base = old + "\n" + a + "\n"
        ours = a + "\n" + c + "\n"                        # pruned `old`, appended `c`
        tip = old + "\n" + a + "\n" + b + "\n"            # the other writer appended `b`
        self.assertEqual(ss.merge_ledger(base, ours, tip), "\n".join([a, b, c]) + "\n")
        later = entry("2026-12-09T02:30:00+00:00")       # sorted by time, whatever order the saves land in
        self.assertEqual(ss.merge_ledger("", later + "\n", c + "\n"), later + "\n" + c + "\n")
        self.assertEqual(ss.merge_ledger(base, None, tip), tip)
        twice = a + "\n" + c + "\n" + c + "\n"            # two calls of one run, stamped alike: both count
        self.assertEqual(ss.merge_ledger(base, twice, tip).count(c), 2)
        landed = ss.merge_ledger(base, twice, tip)        # already on the tip (a push reported as failed): not again
        self.assertEqual(ss.merge_ledger(base, twice, landed), landed)
        self.assertEqual(ss.merge_ledger(None, a + "\n", None), a + "\n")

    def test_health_applies_only_this_jobs_records(self):
        base = health(**{"photos.analyse:philadelphia": {"streak": 1}, "summary:-": {"streak": 2}})
        ours = health(**{"photos.analyse:philadelphia": {"streak": 2}, "summary:-": {"streak": 2}})   # photo job
        tip = health(**{"photos.analyse:philadelphia": {"streak": 1}})                               # summary healed
        merged = json.loads(ss.merge_health(base, ours, tip))["components"]
        self.assertEqual(merged, {"photos.analyse:philadelphia": {"streak": 2}})
        healed = health(**{"summary:-": {"streak": 2}})                                          # photo job healed
        self.assertEqual(json.loads(ss.merge_health(base, healed, tip))["components"], {})
        self.assertEqual(ss.merge_health(base, "{damaged", tip), tip)
        self.assertEqual(json.loads(ss.merge_health(None, ours, "{damaged"))["components"],
                         json.loads(ours)["components"])


class TwoWritersTests(unittest.TestCase):
    """A Photo tags run and a Listing summaries run both clone the branch, work, and save in either order."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.old_env = {k: os.environ.get(k) for k in ENV}
        os.environ.update(ENV)
        self.addCleanup(lambda: [os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
                                 for k, v in self.old_env.items()])
        t = Path(self.tmp.name)
        self.remote = t / "remote.git"
        self.git(t, "init", "-q", "--bare", "-b", "data", str(self.remote))
        seed = t / "seed"
        self.git(t, "clone", "-q", self.url, str(seed))
        self.git(seed, "checkout", "-q", "-b", "data")
        self.write(seed, "listing-analysis/philadelphia.json", '{"tags": 1}')
        self.write(seed, "listing-analysis/summaries/nyc.json", '{"v": 1}')
        self.write(seed, ss.LEDGER, entry("2026-12-01T00:00:00+00:00") + "\n" + entry("2026-12-09T00:00:00+00:00") + "\n")
        self.write(seed, ss.HEALTH, health(**{"photos.analyse:philadelphia": {"streak": 1}, "summary:-": {"streak": 1}}))
        self.write(seed, "listing-seed/x.json", "{}")
        self.git(seed, "add", "-A")
        self.git(seed, "commit", "-q", "-m", "seed")
        self.git(seed, "push", "-q", "origin", "data")

    @property
    def url(self):
        return "file://" + str(self.remote)

    def git(self, cwd, *args):
        return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True,
                              text=True).stdout

    def write(self, root, rel, text):
        p = Path(root, rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def append(self, root, rel, text):
        with open(Path(root, rel), "a") as f:
            f.write(text)

    def clone(self, name):
        path = Path(self.tmp.name, name)
        self.git(self.tmp.name, "clone", "-q", "--depth", "1", "--branch", "data", self.url, str(path))
        return path

    def photo_job(self):
        """Clones, then (later) tags: its own files, one ledger line, its own health record."""
        store = self.clone("photo")
        self.write(store, "listing-analysis/philadelphia.json", '{"tags": 2}')
        self.write(store, "listing-analysis/crops/philadelphia/a.jpg", "jpg")
        self.append(store, ss.LEDGER, entry("2026-12-09T03:00:00+00:00", "photo") + "\n")
        self.write(store, ss.HEALTH, health(**{"photos.analyse:philadelphia": {"streak": 2}, "summary:-": {"streak": 1}}))
        return store

    def summary_job(self):
        store = self.clone("summaries")
        self.write(store, "listing-analysis/summaries/nyc.json", '{"v": 2}')
        self.write(store, "listing-analysis/summaries/chicago.json", '{"v": 1}')
        self.append(store, ss.LEDGER, entry("2026-12-09T02:00:00+00:00", "summary") + "\n")
        self.write(store, ss.HEALTH, health(**{"photos.analyse:philadelphia": {"streak": 1}}))   # summary healed
        return store

    def save_photo(self, store, **kw):
        return ss.save(store, ["listing-analysis"], ["listing-analysis/summaries"], "Photo tags", pause=0, log=quiet, **kw)

    def save_summaries(self, store, **kw):
        return ss.save(store, SUMMARIES, (), "Listing summaries", pause=0, log=quiet, **kw)

    def branch(self, rel):
        res = subprocess.run(["git", "--git-dir", str(self.remote), "show", f"data:{rel}"], capture_output=True, text=True)
        return res.stdout if res.returncode == 0 else None

    def assert_both_kept(self):
        self.assertEqual(self.branch("listing-analysis/philadelphia.json"), '{"tags": 2}')
        self.assertEqual(self.branch("listing-analysis/crops/philadelphia/a.jpg"), "jpg")
        self.assertEqual(self.branch("listing-analysis/summaries/nyc.json"), '{"v": 2}')
        self.assertEqual(self.branch("listing-analysis/summaries/chicago.json"), '{"v": 1}')
        self.assertEqual(self.branch("listing-seed/x.json"), "{}")                      # nobody's: untouched
        ledger = self.branch(ss.LEDGER)
        self.assertIn('"kind":"summary"', ledger)
        self.assertIn('"kind":"photo"', ledger)
        self.assertEqual(ledger.count('"2026-12-09T00:00:00+00:00"'), 1)
        self.assertEqual([json.loads(l)["at"] for l in ledger.splitlines()],
                         sorted(json.loads(l)["at"] for l in ledger.splitlines()))
        self.assertEqual(json.loads(self.branch(ss.HEALTH))["components"],
                         {"photos.analyse:philadelphia": {"streak": 2}})
        log = self.git(self.tmp.name, "--git-dir", str(self.remote), "log", "--format=%s", "data")
        self.assertEqual(log.split(), ["Photo", "tags", "Listing", "summaries", "seed"]
                         if log.startswith("Photo") else ["Listing", "summaries", "Photo", "tags", "seed"])

    def test_the_long_photo_run_saves_after_the_summaries(self):
        photo = self.photo_job()                 # cloned first: its nyc.json is the old one
        summaries = self.summary_job()
        self.assertTrue(self.save_summaries(summaries))
        self.assertTrue(self.save_photo(photo))  # must not bring back the old nyc.json, the old ledger or health
        self.assert_both_kept()

    def test_the_summaries_save_after_the_photo_run(self):
        summaries = self.summary_job()
        photo = self.photo_job()
        self.assertTrue(self.save_photo(photo))
        self.assertTrue(self.save_summaries(summaries))
        self.assert_both_kept()

    def test_a_push_refused_because_the_other_writer_landed_first_is_retried_on_the_new_tip(self):
        photo, summaries = self.photo_job(), self.summary_job()
        attempts = []

        def race(attempt):   # between the photo job's fetch and its push, the summaries land
            attempts.append(attempt)
            if attempt == 1:
                self.assertTrue(self.save_summaries(summaries))

        self.assertTrue(self.save_photo(photo, before_push=race))
        self.assertEqual(attempts, [1, 2])
        self.assert_both_kept()

    def test_nothing_changed_saves_nothing_and_a_repeat_is_a_no_op(self):
        store = self.clone("idle")
        head = self.git(self.tmp.name, "--git-dir", str(self.remote), "rev-parse", "data")
        self.assertTrue(self.save_summaries(store))
        summaries = self.summary_job()
        self.assertTrue(self.save_summaries(summaries))
        self.assertTrue(self.save_summaries(summaries))   # same changes again: the branch already holds them
        log = self.git(self.tmp.name, "--git-dir", str(self.remote), "log", "--format=%s", "data")
        self.assertEqual(log.split(), ["Listing", "summaries", "seed"])
        self.assertNotEqual(head, self.git(self.tmp.name, "--git-dir", str(self.remote), "rev-parse", "data"))

    def test_a_push_says_saved_in_the_step_outputs(self):
        out = Path(self.tmp.name, "github-output")
        out.write_text("")
        env = dict(os.environ, GITHUB_OUTPUT=str(out))
        note = "listing-analysis/summaries"
        with unittest.mock.patch.dict(os.environ, env):
            self.assertTrue(self.save_summaries(self.clone("idle"), note=note))      # nothing changed: nothing said
            self.assertEqual(out.read_text(), "")
            ledger_only = self.clone("ledger")                                         # only the usage ledger
            self.append(ledger_only, ss.LEDGER, entry("2026-12-09T01:00:00+00:00", "summary") + "\n")
            self.assertTrue(self.save_summaries(ledger_only, note=note))
            self.assertEqual(out.read_text(), "saved=true\n")
            out.write_text("")
            self.assertTrue(self.save_summaries(self.summary_job(), note=note))
        self.assertEqual(out.read_text(), "saved=true\nnoted=true\n")

    def test_the_photo_job_never_saves_summaries_and_a_deletion_is_saved(self):
        photo = self.clone("photo")
        self.write(photo, "listing-analysis/summaries/nyc.json", '{"v": "stray"}')
        Path(photo, "listing-analysis/philadelphia.json").unlink()
        self.assertTrue(self.save_photo(photo))
        self.assertEqual(self.branch("listing-analysis/summaries/nyc.json"), '{"v": 1}')
        self.assertIsNone(self.branch("listing-analysis/philadelphia.json"))

    def test_a_new_branch_is_created_when_there_is_none(self):
        empty = Path(self.tmp.name, "empty.git")
        self.git(self.tmp.name, "init", "-q", "--bare", "-b", "data", str(empty))
        store = Path(self.tmp.name, "fresh")
        store.mkdir()
        self.git(store, "init", "-q", "-b", "data")
        self.git(store, "remote", "add", "origin", "file://" + str(empty))
        self.write(store, "listing-analysis/summaries/nyc.json", "{}")
        self.assertTrue(self.save_summaries(store))
        self.assertIn("listing-analysis/summaries/nyc.json",
                      self.git(self.tmp.name, "--git-dir", str(empty), "ls-tree", "-r", "--name-only", "data"))


if __name__ == "__main__":
    unittest.main()
