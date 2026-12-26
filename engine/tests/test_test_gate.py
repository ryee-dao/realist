"""The pipeline's test step (.github/scripts/test_gate.py): a test that fails with no change to the code does not stop
the build, a change that fails a test does; and the owner's issue."""
import contextlib
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("test_gate", ROOT / ".github/scripts/test_gate.py")
tg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tg)

WF = ROOT / ".github" / "workflows"
NOW = datetime(2026, 12, 24, 5, 38, tzinfo=timezone.utc)
PHOTO = "test_listing_analysis.LocateTests.test_backfill_cli_then_publish"     # the test of 2026-12-24
PASSED = {"key": "k1", "commit": "9311ff43aa", "passedAt": "2026-12-24T01:22:16+00:00"}

SAMPLE = '''
import unittest


class T(unittest.TestCase):
    def test_ok(self):
        pass

    def test_fails(self):
        """With a description line."""
        self.assertEqual(1, 2)

    def test_errors(self):
        raise KeyError("photo")

    def test_parts(self):
        for i in range(3):
            with self.subTest(i=i):
                self.assertNotEqual(i, 1)
'''


def unittest_output(source, verbose=True):
    with tempfile.TemporaryDirectory() as tmp:
        Path(tmp, "test_sample.py").write_text(source)
        done = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", tmp] + (["-v"] if verbose else []),
                              capture_output=True, text=True)
        return done.returncode, (done.stdout + done.stderr).splitlines()


class ReadRunTests(unittest.TestCase):
    def test_the_failing_tests_of_a_real_run_are_read(self):
        for verbose in (True, False):
            code, lines = unittest_output(SAMPLE, verbose)
            self.assertNotEqual(code, 0)
            self.assertEqual(tg.read_run(lines),
                             ["test_sample.T.test_errors", "test_sample.T.test_fails", "test_sample.T.test_parts"])

    def test_a_test_file_that_does_not_load_is_named_as_such(self):
        _, lines = unittest_output("import no_such_module_anywhere\n")
        self.assertEqual(tg.read_run(lines), [tg.NOT_LOADED + ".test_sample"])

    def test_output_that_does_not_add_up_is_not_read(self):
        head = f"ERROR: test_backfill_cli_then_publish ({PHOTO})"
        self.assertEqual(tg.read_run([head, "FAILED (errors=1, skipped=5)"]), [PHOTO])      # the run of 2026-12-24
        self.assertIsNone(tg.read_run([head, "FAILED (errors=2)"]))           # a failure it did not see
        self.assertIsNone(tg.read_run([head]))                                # no last line: the run was cut short
        self.assertIsNone(tg.read_run(["Traceback (most recent call last):", "MemoryError"]))
        self.assertIsNone(tg.read_run(["FAILED (errors=1)"]))


class DecideTests(unittest.TestCase):
    def decide(self, passed, failing=None, key="k1", record=PASSED):
        return tg.decide(passed, failing, key, record, NOW, commit="abc")

    def test_a_pass_records_the_files_once(self):
        state, _, save = self.decide(True, record=None)
        self.assertEqual((state, save), ("passed", {"key": "k1", "commit": "abc", "passedAt": "2026-12-24T05:38:00+00:00"}))
        self.assertEqual(self.decide(True)[::2], ("passed", None))            # the same files: nothing is written
        self.assertEqual(self.decide(True, key="k2")[2]["key"], "k2")
        self.assertEqual(self.decide(True, key=None)[::2], ("passed", None))

    def test_the_test_of_2026_12_24_would_not_have_stopped_the_build(self):
        state, why, save = self.decide(False, [PHOTO])
        self.assertEqual(state, "outside")
        self.assertIn("passed their tests on 2026-12-24", why)
        self.assertEqual(save, dict(PASSED, outside={"since": "2026-12-24T05:38:00+00:00", "tests": [PHOTO]}))
        # the next run: nothing new to write, the first day kept; a second such test is added
        self.assertEqual(self.decide(False, [PHOTO], record=save)[::2], ("outside", None))
        state, _, more = self.decide(False, ["a.B.c"], record=save)
        self.assertEqual((state, more["outside"]), ("outside", {"since": save["outside"]["since"],
                                                              "tests": sorted([PHOTO, "a.B.c"])}))

    def test_passing_again_clears_it(self):
        failing = dict(PASSED, outside={"since": "2026-12-24T05:38:00+00:00", "tests": [PHOTO]})
        state, _, save = self.decide(True, record=failing)
        self.assertEqual((state, "outside" in save, save["commit"]), ("recovered", False, "abc"))

    def test_a_change_that_fails_a_test_stops_the_build(self):
        state, why, save = self.decide(False, ["a.B.c"], key="k2")
        self.assertEqual((state, save), ("failed", None))
        self.assertIn("a.B.c", why)

    def test_a_change_made_while_a_dated_test_fails_is_judged_on_its_own_failures(self):
        failing = dict(PASSED, outside={"since": "2026-12-24T05:38:00+00:00", "tests": [PHOTO]})
        self.assertEqual(self.decide(False, [PHOTO], key="k2", record=failing)[::2], ("outside", None))
        state, why, _ = self.decide(False, [PHOTO, "a.B.c"], key="k2", record=failing)
        self.assertEqual(state, "failed")
        self.assertIn("a.B.c", why)
        self.assertNotIn(PHOTO, why)

    def test_any_doubt_stops_the_build(self):
        self.assertEqual(self.decide(False, [PHOTO], record=None)[0], "failed")           # never passed, as far as known
        self.assertEqual(self.decide(False, [PHOTO], record={"passedAt": "x"})[0], "failed")
        self.assertEqual(self.decide(False, [PHOTO], record=["k1"])[0], "failed")
        self.assertEqual(self.decide(False, [PHOTO], key=None)[0], "failed")              # the files could not be read
        self.assertEqual(self.decide(False, None)[0], "failed")                           # the output could not be read
        self.assertEqual(self.decide(False, [tg.NOT_LOADED + ".test_rents"])[0], "failed")
        many = [f"a.B.test_{i}" for i in range(tg.OUTSIDE_MAX + 1)]
        self.assertEqual(self.decide(False, many[:-1])[0], "outside")
        state, why, _ = self.decide(False, many)
        self.assertEqual(state, "failed")
        self.assertIn("too many", why)


class KeyTests(unittest.TestCase):
    TREE = ("100644 blob aaa\tengine/model.py\n100644 blob bbb\tweb/src/App.tsx\n"
            "100644 blob ccc\t.github/workflows/pipeline.yml\n100644 blob ddd\tweb/public/data/x.json\n")

    def test_page_code_is_not_part_of_the_key(self):
        key = tg.code_key(self.TREE)
        self.assertEqual(key, tg.code_key(self.TREE.replace("bbb", "eee")))               # a page changed
        for was in ("aaa", "ccc", "ddd"):                                                # anything else did
            self.assertNotEqual(key, tg.code_key(self.TREE.replace(was, "fff")), was)
        self.assertNotEqual(key, tg.code_key(self.TREE + "100644 blob ggg\tengine/tests/test_new.py\n"))
        with self.assertRaises(ValueError):
            tg.code_key("")

    def test_a_folder_that_is_no_checkout_has_no_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(tg.tree_key(tmp))


class RunTests(unittest.TestCase):
    """The step itself, on a small repository with one test that fails from a date on."""
    TEST = ("import os, unittest\n\n\nclass T(unittest.TestCase):\n    def test_dated(self):\n"
            "        self.assertNotIn('GITHUB_OUTPUT', os.environ)\n"       # the step's files are not the tests'
            "        self.assertNotIn('GITHUB_STEP_SUMMARY', os.environ)\n"
            "        self.assertFalse(os.path.exists(os.environ['GATE_FLAG']))\n")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo, self.store, self.flag = Path(tmp.name, "repo"), Path(tmp.name, "store"), Path(tmp.name, "flag")
        (self.repo / "t").mkdir(parents=True)
        self.store.mkdir()
        (self.repo / "t" / "test_dated.py").write_text(self.TEST)
        self.git("init", "-q")
        self.commit()
        self.out = Path(tmp.name, "out")

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@t", *args], check=True,
                       capture_output=True)

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-qm", "c")

    def run_step(self):
        self.out.write_text("")
        env = {"GITHUB_OUTPUT": str(self.out), "GITHUB_SHA": "abc"}
        command = [sys.executable, "-c",
                   "import os, sys, unittest; os.environ['GATE_FLAG'] = sys.argv[1]; "
                   "unittest.main(module=None, argv=['x', 'discover', '-s', sys.argv[2], '-v'])",
                   str(self.flag), str(self.repo / "t")]
        with contextlib.redirect_stdout(io.StringIO()), mock.patch.dict(
                os.environ, {"GITHUB_OUTPUT": str(self.out), "GITHUB_STEP_SUMMARY": str(self.out)}):
            code = tg.run(self.store, command=command, now=NOW, env=env, repo=self.repo)
        return code, dict(line.split("=", 1) for line in self.out.read_text().splitlines())

    def test_the_build_goes_on_when_the_date_comes_and_stops_for_a_change(self):
        code, out = self.run_step()
        self.assertEqual((code, out["state"], out["failing"]), (0, "passed", "[]"))
        record = json.loads((self.store / tg.RECORD).read_text())
        self.assertEqual((record["commit"], record["key"]), ("abc", tg.tree_key(self.repo)))
        self.assertRegex(record["key"], r"^[0-9a-f]{64}$")
        self.flag.write_text("the date came")                        # nothing in the repository changed
        code, out = self.run_step()
        self.assertEqual((code, out["state"], json.loads(out["failing"])), (0, "outside", ["test_dated.T.test_dated"]))
        self.assertIn("passed their tests on 2026-12-24", out["note"])
        self.assertEqual(json.loads((self.store / tg.RECORD).read_text())["outside"]["tests"], ["test_dated.T.test_dated"])
        (self.repo / "t" / "test_more.py").write_text(self.TEST.replace("assertFalse", "assertTrue"))
        self.commit()                                                # a change that adds no failing test
        self.assertEqual(self.run_step()[1]["state"], "outside")
        (self.repo / "t" / "test_more.py").write_text(self.TEST.replace("test_dated", "test_new"))
        self.commit()                                                # a change that fails a test of its own
        code, out = self.run_step()
        self.assertEqual((code, out["state"]), (1, "failed"))
        self.assertIn("test_more.T.test_new", out["note"])
        self.flag.unlink()                                           # fixed
        code, out = self.run_step()
        self.assertEqual((code, out["state"]), (0, "recovered"))
        self.assertNotIn("outside", json.loads((self.store / tg.RECORD).read_text()))

    def test_with_no_record_a_failure_stops_the_build(self):
        self.flag.write_text("x")
        self.assertEqual(self.run_step()[0], 1)
        self.assertFalse((self.store / tg.RECORD).exists())


class Issues:
    """The repository's issues, as the API gives and takes them."""

    def __init__(self, *issues):
        self.issues, self.calls = list(issues), []

    def __call__(self, method, path, payload):
        self.calls.append((method, path))
        if method == "GET":
            return [i for i in self.issues if i["state"] == "open"]
        if method == "POST" and path == "":
            self.issues.append({"number": 40 + len(self.issues), "state": "open", **payload})
        elif method == "PATCH":
            next(i for i in self.issues if f"/{i['number']}" == path).update(payload)
        return {}


class AlertTests(unittest.TestCase):
    def test_one_issue_opened_kept_in_step_and_closed(self):
        api = Issues({"number": 24, "state": "open", "title": "Fix map view", "body": ""},
                     {"number": 30, "state": "open", "title": tg.TITLES["outside"], "body": "", "pull_request": {}})
        log = []
        self.assertEqual(tg.alert("outside", [], api, log=log.append), "none")
        self.assertEqual(tg.alert("outside", [PHOTO], api, "the same files passed", "https://x/run/1", log=log.append),
                         "opened")
        issue = api.issues[-1]
        self.assertEqual(issue["title"], tg.TITLES["outside"])
        self.assertIn(f"- `{PHOTO}`", issue["body"])
        self.assertIn("still built and published", issue["body"])
        self.assertIn("(https://x/run/1)", issue["body"])
        self.assertEqual(tg.alert("outside", [PHOTO], api, "another run's note", "https://x/run/2", log=log.append),
                         "unchanged")
        self.assertEqual(tg.alert("outside", [PHOTO, "a.B.c"], api, log=log.append), "updated")
        self.assertIn("- `a.B.c`", issue["body"])
        self.assertEqual(tg.alert("clock", [], api, log=log.append), "none")           # the other kind's issue is its own
        self.assertEqual(tg.alert("outside", [], api, log=log.append), "closed")
        self.assertEqual(issue["state"], "closed")
        self.assertEqual([i["state"] for i in api.issues[:2]], ["open", "open"])       # nobody else's issue is touched

    def test_the_clock_issue_names_each_test_and_its_date(self):
        api = Issues()
        tg.alert("clock", [["a.B.c", "2027-01-02"]], api, log=lambda m: None)
        self.assertEqual(api.issues[0]["title"], tg.TITLES["clock"])
        self.assertIn("- `a.B.c` from 2027-01-02", api.issues[0]["body"])

    def test_a_dry_run_writes_nothing(self):
        api = Issues()
        self.assertEqual(tg.alert("outside", [PHOTO], api, dry=True, log=lambda m: None), "opened")
        self.assertEqual(api.calls, [("GET", "?state=open&per_page=100")])


class WorkflowTests(unittest.TestCase):
    PIPELINE = (WF / "pipeline.yml").read_text()
    CLOCK = (WF / "clock-check.yml").read_text()

    def job(self, text, name):
        return re.search(rf"^  {name}:\n(.*?)(?=^  [\w-]+:\n|\Z)", text, re.S | re.M)[1]

    def test_the_pipeline_runs_its_tests_through_the_gate(self):
        self.assertIn("      - id: tests\n        name: Engine tests\n        if: steps.mode.outputs.mode != 'fast'\n"
                      "        run: python .github/scripts/test_gate.py run store\n", self.PIPELINE)
        self.assertNotIn("unittest discover", self.PIPELINE)
        self.assertEqual(tg.TESTS[1:], ["-m", "unittest", "discover", "-s", "engine/tests", "-v"])
        run = self.job(self.PIPELINE, "run")
        self.assertIn("      tests: ${{ steps.tests.outputs.state }}", run)
        self.assertLess(run.index("Check out the harvest store"), run.index("name: Engine tests"))   # the record's home
        self.assertLess(run.index("name: Engine tests"), run.index("name: Save the harvest store"))  # and its save

    def test_the_issue_jobs_can_write_issues_and_nothing_else(self):
        for text, needs in ((self.PIPELINE, "run"), (self.CLOCK, "check")):
            job = self.job(text, "tests-alert")
            self.assertIn(f"    needs: {needs}\n", job)
            self.assertIn("    permissions:\n      contents: read", job)
            self.assertEqual(sorted(re.findall(r"^      ([a-z-]+): (?:read|write)", job, re.M)), ["contents", "issues"])
            self.assertIn("python3 .github/scripts/test_gate.py alert", job)
            self.assertNotIn("pip install", job)                      # no outside package runs with the issues token
            self.assertNotIn("${{ needs", job[job.index("run: "):])   # values reach the script through env only
        alert = self.job(self.PIPELINE, "tests-alert")
        self.assertIn("needs.run.outputs.tests == 'outside' || needs.run.outputs.tests == 'recovered'", alert)

    def test_the_clock_check_is_pinned_and_can_never_stop_a_build(self):
        self.assertIn("permissions: {}", self.CLOCK)
        check = self.job(self.CLOCK, "check")
        self.assertEqual(re.findall(r"^      ([a-z-]+): (?:read|write)", check, re.M), ["contents"])
        self.assertIn("pip install --require-hashes -r .github/scripts/requirements-clock.txt", check)
        pinned = {}
        for f in WF.glob("*.yml"):
            if f.name != "clock-check.yml":
                for action, sha in re.findall(r"uses: ([\w./-]+)@([0-9a-f]{40})", f.read_text()):
                    pinned.setdefault(action, set()).add(sha)
        uses = re.findall(r"uses: (\S+)", self.CLOCK)
        self.assertTrue(uses)
        for u in uses:
            action, _, sha = u.partition("@")
            self.assertIn(sha, pinned.get(action, ()), u)              # the same SHA the other workflows use
        for f in WF.glob("*.yml"):                                     # nothing waits for it or is started by it
            if f.name != "clock-check.yml":
                self.assertNotIn("Test clock check", f.read_text(), f.name)
        for line in (ROOT / ".github/scripts/requirements-clock.txt").read_text().splitlines():
            if line.strip() and not line.startswith("#"):
                self.assertRegex(line, r"^[\w.-]+==[\w.]+ --hash=sha256:[0-9a-f]{64}$")


if __name__ == "__main__":
    unittest.main()
