"""The reader repair gate (engine/repair/gate.py): path gate, secrets, leak check, test-weakening check, sanity rules.
Every fixture here is hand-made."""
import json
import tempfile
import unittest
from pathlib import Path

from engine.repair import gate

ADD_READER = """diff --git a/engine/listing_sources/northrop/__init__.py b/engine/listing_sources/northrop/__init__.py
index 1111111..2222222 100644
--- a/engine/listing_sources/northrop/__init__.py
+++ b/engine/listing_sources/northrop/__init__.py
@@ -1,2 +1,3 @@
 A = 1
-B = 2
+B = 3
+C = 4
diff --git a/engine/tests/test_new_shape.py b/engine/tests/test_new_shape.py
new file mode 100644
index 0000000..3333333
--- /dev/null
+++ b/engine/tests/test_new_shape.py
@@ -0,0 +1,2 @@
+import unittest
+++X = 1
"""


def one_file(path, added, status="added", mode="100644"):
    head = f"diff --git a/{path} b/{path}\n"
    head += f"new file mode {mode}\n--- /dev/null\n" if status == "added" else f"--- a/{path}\n"
    return head + f"+++ b/{path}\n@@ -0,0 +1,{len(added)} @@\n" + "".join(f"+{line}\n" for line in added)


class DiffTest(unittest.TestCase):
    def test_parse(self):
        changes = gate.parse_diff(ADD_READER)
        self.assertEqual([c.path for c in changes], ["engine/listing_sources/northrop/__init__.py",
                                                     "engine/tests/test_new_shape.py"])
        self.assertEqual((changes[0].added, changes[0].removed), (["B = 3", "C = 4"], ["B = 2"]))
        self.assertEqual(changes[1].status, "added")
        self.assertEqual(changes[1].added, ["import unittest", "++X = 1"])   # an added line starting "++" is content

    def test_unreadable_diffs_raise(self):
        with self.assertRaises(ValueError):
            gate.parse_diff("garbage\n" + ADD_READER)
        with self.assertRaises(ValueError):
            gate.parse_diff('diff --git "a/x y" "b/x y"\n')

    def test_odd_headers_are_kept_for_the_path_check(self):
        diff = "diff --git a/engine/tests/x.py b/engine/tests/x.py\nold mode 100644\nnew mode 100755\n"
        problems = gate.check_paths(gate.parse_diff(diff), "reader:northrop")
        self.assertTrue(any("mode change" in p for p in problems))
        link = one_file("engine/tests/link.py", ["target"], mode="120000")
        self.assertTrue(gate.check_paths(gate.parse_diff(link), "reader:northrop"))

    def test_an_existing_symlink_changed_is_refused(self):
        # a modified file's mode shows only on its index line
        diff = ("diff --git a/engine/tests/link.py b/engine/tests/link.py\nindex 1111111..2222222 120000\n"
                "--- a/engine/tests/link.py\n+++ b/engine/tests/link.py\n@@ -1 +1 @@\n-a\n+../../.github/x\n")
        self.assertTrue(any("mode 120000" in p for p in gate.check_paths(gate.parse_diff(diff), "reader:northrop")))

    def test_rename_names_must_match_the_header(self):
        # git apply renames by the "rename from/to" lines: a header naming allowed paths must not hide others
        diff = ("diff --git a/engine/tests/a.py b/engine/tests/b.py\nsimilarity index 100%\n"
                "rename from .github/workflows/pipeline.yml\nrename to engine/tests/b.py\n")
        problems = gate.check_paths(gate.parse_diff(diff), "reader:northrop")
        self.assertTrue(any("rename names differ" in p for p in problems))
        honest = ("diff --git a/engine/tests/a.py b/engine/tests/b.py\nsimilarity index 100%\n"
                  "rename from engine/tests/a.py\nrename to engine/tests/b.py\n")
        self.assertEqual(gate.check_paths(gate.parse_diff(honest), "reader:northrop"), [])


class PathGateTest(unittest.TestCase):
    def test_reader_target(self):
        ok = gate.path_allowed
        self.assertTrue(ok("engine/listing_sources/northrop/__init__.py", "reader:northrop"))
        self.assertTrue(ok("engine/tests/test_northrop_repair.py", "reader:northrop"))
        self.assertTrue(ok("engine/tests/fixtures_x.json", "reader:northrop"))
        for bad in ("engine/listing_sources/compass/__init__.py", "engine/live_listings.py", ".github/workflows/x.yml",
                    "engine/repair/gate.py", "engine/repair/job.py", "engine/tests/test_repair_gate.py",
                    "engine/tests/repair_canary/canary_page.html", "engine/tests/../live_listings.py",
                    "/etc/passwd", "engine/listing_sources/northrop/logo.png", "engine/tests/.git/config",
                    "README.md"):
            self.assertFalse(ok(bad, "reader:northrop"), bad)

    def test_self_target_never_reaches_the_gate(self):
        self.assertTrue(gate.path_allowed("engine/repair/job.py", "self"))
        self.assertTrue(gate.path_allowed("engine/tests/test_repair_job.py", "self"))
        for bad in ("engine/repair/gate.py", "engine/repair/__init__.py", ".github/scripts/repair-sandbox.sh",
                    ".github/workflows/reader-repair.yml", "engine/tests/test_repair_gate.py",
                    "engine/tests/repair_canary/canary_fix.diff", "engine/listing_sources/northrop/__init__.py"):
            self.assertFalse(gate.path_allowed(bad, "self"), bad)

    def test_unknown_targets_are_refused(self):
        for target in ("reader:", "reader:../x", "writer:northrop", "reader:North"):
            with self.assertRaises(ValueError):
                gate.target_folder(target)

    def test_check_paths(self):
        changes = gate.parse_diff(ADD_READER)
        self.assertEqual(gate.check_paths(changes, "reader:northrop"), [])
        self.assertTrue(gate.check_paths(changes, "reader:compass"))
        self.assertEqual(gate.check_paths([], "reader:northrop"), ["the patch changes nothing"])
        outside = gate.parse_diff(one_file("engine/sitecustomize.py", ["x = 1"]))
        self.assertTrue(gate.check_paths(outside, "reader:northrop"))


class SecretsTest(unittest.TestCase):
    def test_shapes_and_values(self):
        clean = gate.parse_diff(one_file("engine/tests/a.py", ["X = 'hello'"]))
        self.assertEqual(gate.check_secrets(clean), [])
        shaped = gate.parse_diff(one_file("engine/tests/a.py", ["X = 'sk-ant-oat01-abcdefghijklmnop'"]))
        self.assertTrue(gate.check_secrets(shaped))
        token = gate.parse_diff(one_file("engine/tests/a.py", ["X = 'plainlookingvalue123'"]))
        self.assertTrue(gate.check_secrets(token, ["plainlookingvalue123"]))
        self.assertEqual(gate.check_secrets(token, ["", "short"]), [])


PAGE = """<html><head><meta property="og:description" content="Charming invented cottage with a slate roof and a
rose arbor beside the gate, close to the fictional park."></head><body>
<div class="card-wrapper flex items-center justify-between px-4 listing-card__price--large">x</div>
<a href="https://homes.example/listing/77-fernbrake-sample-dr-19104/">77 Fernbrake Sample Dr</a>
<script type="application/json" id="data">{"remarks": "A second invented sentence that is long enough to be prose for the check.",
"listPrice": 410000}</script></body></html>"""


class LeakTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.pages = Path(self.tmp.name)
        (self.pages / "01-search.html").write_text(PAGE)
        (self.pages / "manifest.json").write_text(json.dumps({"entries": []}))

    def tearDown(self):
        self.tmp.cleanup()

    def leaks(self, lines, base=""):
        return gate.check_leaks(gate.parse_diff(one_file("engine/tests/test_x.py", lines)), self.pages, base)

    def test_prose_is_caught(self):
        self.assertTrue(self.leaks(['TEXT = "Charming invented cottage with a slate roof and a rose arbor"']))
        self.assertTrue(self.leaks(['REMARKS = "A second invented sentence that is long enough to be prose"']))

    def test_prose_split_over_string_literals_is_caught(self):
        self.assertTrue(self.leaks(['TEXT = ("Charming invented cottage with a slate "', '"roof and a rose arbor")']))

    def test_addresses_and_listing_links_are_caught(self):
        self.assertTrue(self.leaks(['ADDRESS = "77 Fernbrake Sample Dr, Philadelphia"']))
        self.assertTrue(self.leaks(['URL = "https://homes.example/listing/77-fernbrake-sample-dr-19104/"']))

    def test_structure_is_fine(self):
        self.assertEqual(self.leaks(['CARD = "card-wrapper flex items-center justify-between px-4 listing-card__price--large"',
                                     'KEY = "listPrice"', 'SCRIPT = \'<script type="application/json" id="data">\'',
                                     'ADDRESS = "1 Sample Q St, Philadelphia, PA 19106"']), [])

    def test_text_already_in_the_repo_is_not_a_new_leak(self):
        line = 'URL = "https://homes.example/listing/77-fernbrake-sample-dr-19104/"'
        self.assertEqual(self.leaks([line], base=line), [])

    def test_the_message_never_holds_the_text(self):
        problems = self.leaks(['TEXT = "Charming invented cottage with a slate roof and a rose arbor"'])
        self.assertNotIn("cottage", " ".join(problems).lower())


BASE_TEST = '''import unittest


class ReaderTest(unittest.TestCase):
    def test_status(self):
        rows = parse("x")
        self.assertEqual(len(rows), 1)
        self.assertNotIn("rent", rows[0]["url"])
        assert rows

    def test_price(self):
        self.assertGreater(parse("x")[0]["price"], 0)
'''


class WeakeningTest(unittest.TestCase):
    def check(self, new):
        return gate.check_weakening("engine/tests/test_reader.py", BASE_TEST, new)

    def test_additions_are_fine(self):
        new = BASE_TEST.replace("        assert rows\n", "        assert rows\n        self.assertTrue(rows[0])\n")
        new += "\n    def test_new_shape(self):\n        self.assertEqual(1, 1)\n"
        self.assertEqual(self.check(new), [])

    def test_removed_method(self):
        self.assertTrue(self.check(BASE_TEST.split("    def test_price")[0]))

    def test_removed_or_changed_assertion(self):
        self.assertTrue(self.check(BASE_TEST.replace('        self.assertNotIn("rent", rows[0]["url"])\n', "")))
        self.assertTrue(self.check(BASE_TEST.replace("assertEqual(len(rows), 1)", "assertEqual(len(rows), 2)")))
        self.assertTrue(self.check(BASE_TEST.replace("        assert rows\n", "")))

    def test_new_skip(self):
        self.assertTrue(self.check(BASE_TEST.replace("    def test_price", "    @unittest.skip('later')\n    def test_price")))
        self.assertTrue(self.check(BASE_TEST.replace("        rows = parse", "        self.skipTest('x')\n        rows = parse")))

    def test_unparsable(self):
        self.assertTrue(self.check("def broken(:\n"))

    def test_existing_files(self):
        base = {"engine/tests/test_reader.py": BASE_TEST, "engine/tests/data.json": "{}"}
        removed = gate.parse_diff("diff --git a/engine/tests/test_reader.py b/engine/tests/test_reader.py\n"
                                  "deleted file mode 100644\n--- a/engine/tests/test_reader.py\n+++ /dev/null\n"
                                  "@@ -1 +0,0 @@\n-import unittest\n")
        problems, _ = gate.check_existing_tests(removed, base.get, lambda p: None)
        self.assertTrue(problems)
        fixture = gate.parse_diff("diff --git a/engine/tests/data.json b/engine/tests/data.json\n--- a/engine/tests/data.json\n"
                                  "+++ b/engine/tests/data.json\n@@ -1 +1 @@\n-{}\n+{\"a\": 1}\n")
        problems, _ = gate.check_existing_tests(fixture, base.get, lambda p: None)
        self.assertTrue(problems)
        new = BASE_TEST.replace("        assert rows\n", "        assert rows  # kept\n")
        edited = gate.parse_diff("diff --git a/engine/tests/test_reader.py b/engine/tests/test_reader.py\n"
                                 "--- a/engine/tests/test_reader.py\n+++ b/engine/tests/test_reader.py\n"
                                 "@@ -9 +9 @@\n-        assert rows\n+        assert rows  # kept\n")
        problems, changed = gate.check_existing_tests(edited, base.get, lambda p: new)
        self.assertEqual((problems, changed), ([], ["engine/tests/test_reader.py"]))

    def test_no_new_hook_into_the_test_runner(self):
        # a test module that rewires unittest could make the whole suite "pass" without running it
        hooks = ("unittest.TestCase.run = lambda self, result=None: None",
                 "setattr(unittest.TestCase, 'run', lambda *a: None)",
                 "import sys\nsys.modules['engine.repair.gate'] = None",
                 "def load_tests(loader, tests, pattern):\n    return unittest.TestSuite()")
        for hook in hooks:
            change = gate.parse_diff(one_file("engine/tests/test_new_shape.py", hook.split("\n")))
            problems, _ = gate.check_existing_tests(change, lambda p: None, lambda p: "import unittest\n" + hook + "\n")
            self.assertTrue(any("changes how the tests run" in p for p in problems), hook)
        # an existing hook kept as it was is not new; an ordinary new test is fine
        base = {"engine/tests/test_reader.py": BASE_TEST + "\nsys.modules['x'] = None\n"}
        edited = gate.parse_diff(one_file("engine/tests/test_reader.py", ["X = 1"], status="modified"))
        problems, _ = gate.check_existing_tests(edited, base.get,
                                                lambda p: base[p] + "\nX = 1\n")
        self.assertEqual(problems, [])

    def test_loosening_hints(self):
        changes = gate.parse_diff(one_file("engine/listing_sources/northrop/__init__.py", ["x"], status="modified")
                                  .replace("+x\n", "-    if status != 'active':\n-        return None\n+x\n"))
        self.assertEqual(gate.loosening_hints(changes, "northrop"),
                         [{"path": "engine/listing_sources/northrop/__init__.py", "lines": 1}])


def rows(n, **over):
    base = {"price": 300000, "address": "1 Sample Q St, Philadelphia, PA 19106", "date": "2026-03-03", "url": True}
    return [{**base, **over} for _ in range(n)]


class SanityRulesTest(unittest.TestCase):
    def test_good_rows_pass(self):
        problems, figures = gate.check_rows({"kind": "for_sale", "city": "philadelphia", "rows": rows(4), "count": 4})
        self.assertEqual(problems, [])
        self.assertEqual(figures["wellFormed"], 4)

    def test_too_few_rows(self):
        self.assertTrue(gate.check_rows({"kind": "for_sale", "city": "philadelphia", "rows": rows(2), "count": 2})[0])
        # a reader that reads listing pages: one was saved, so one row is enough
        self.assertEqual(gate.check_rows({"kind": "for_sale", "city": "philadelphia", "rows": rows(1), "count": 1,
                                          "detail": True})[0], [])

    def test_malformed_rows(self):
        for bad in (rows(4, price=0), rows(4, price="300000"), rows(4, date="March 3"), rows(4, address=None),
                    rows(4, address="1 Sample Q St, Chicago, IL 60601"), rows(4, url=False)):
            self.assertTrue(gate.check_rows({"kind": "for_sale", "city": "philadelphia", "rows": bad, "count": 4})[0])

    def test_rentals_need_no_date(self):
        self.assertEqual(gate.check_rows({"kind": "rent", "city": "philadelphia", "rows": rows(3, date=None),
                                          "count": 3})[0], [])

    def test_mostly_inside_the_window(self):
        self.assertTrue(gate.check_rows({"kind": "for_sale", "city": "philadelphia", "rows": rows(3), "count": 3,
                                         "skipped": {"date": 9}})[0])

    def test_place(self):
        self.assertTrue(gate.in_place({"address": "5 Sample Rd, San Francisco, CA 94110"}, "san-francisco"))
        self.assertFalse(gate.in_place({"address": "5 Sample Rd, Oakland, CA 94607"}, "san-francisco"))
        self.assertTrue(gate.in_place({"address": "5 Sample Rd, Philadelphia, PA"}, "philadelphia"))
        self.assertFalse(gate.in_place({"address": "5 Sample Rd"}, "philadelphia"))

    def test_suite_result(self):
        self.assertTrue(gate.suite_result("....\nRan 12 tests in 1.0s\n\nOK\n", 0)["ok"])
        failed = gate.suite_result("Ran 12 tests in 1.0s\n\nFAILED (failures=2)\n", 1)
        self.assertEqual((failed["ok"], failed["failures"]), (False, "failures=2"))
        self.assertFalse(gate.suite_result("", 97)["ok"])
        # the output is patched code's: free text in it never reaches the report (and the public step summary)
        planted = gate.suite_result("Ran 1 test\n\nFAILED (a token or page text here)\n", 1)
        self.assertEqual(planted["failures"], "exit 1")

    def test_sanity_error_is_a_class_name_or_other(self):
        for result, want in (({"error": "KeyError"}, "KeyError"), ({"error": None}, None),
                             ({"error": "text from a page, with spaces"}, "other"), ({"error": {"a": 1}}, "other")):
            self.assertEqual(gate.check_rows({"kind": "for_sale", "city": "philadelphia", **result})[1]["error"], want)
            self.assertEqual(gate.check_ai(result)[1]["error"], want)


class ReplayTest(unittest.TestCase):
    def test_replay_serves_saved_pages_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "01-search.html").write_text("<p>saved</p>")
            Path(tmp, "02-json.json").write_text('{"a": 1}')
            manifest = {"transport": "browser", "entries": [
                {"url": "https://x.example/s", "kind": "page", "file": "01-search.html"},
                {"url": "https://x.example/api", "kind": "json", "file": "02-json.json", "method": "POST"}]}
            load = gate.replay_loader(tmp, manifest)
            self.assertIn("saved", load("https://x.example/s").html)
            self.assertEqual(load.json("https://x.example/api", method="POST"), {"a": 1})
            with self.assertRaises(gate.NotSaved) as err:
                load("https://x.example/other")
            self.assertEqual(err.exception.code, 404)
            self.assertFalse(hasattr(gate.replay_loader(tmp, {**manifest, "transport": "plain"}), "json"))


class SandboxMarkerTest(unittest.TestCase):
    def test_a_planted_inside_marker_never_skips_a_required_sandbox(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(
                "os.environ", {"REALIST_REPAIR_IN_SANDBOX": "1", "REALIST_REPAIR_REQUIRE_SANDBOX": "1"}), \
                mock.patch.object(gate.subprocess, "run", wraps=gate.subprocess.run) as ran:
            (Path(tmp) / "a.txt").write_text("x")
            code, _, level, work = gate.run_sandboxed(tmp, ["python3", "-c", "print(1)"], 30)
            gate.shutil.rmtree(work, ignore_errors=True)
        self.assertEqual((code, level), (97, "none"))
        self.assertFalse([c for c in ran.call_args_list if c.args and c.args[0][:1] == ["python3"]])

    @unittest.skipIf(bool(gate.shutil.which("sudo")) and gate.subprocess.run(["sudo", "-n", "true"],
                                                                             capture_output=True).returncode == 0,
                     "the full sandbox is available here: the opt-out is never consulted")
    def test_the_opt_out_needs_a_terminal(self):
        # the drafting session has no terminal: a variable in front of its one command cannot drop the sandbox
        # (a tiny repository of its own: the gate runs this suite in a copy without .git)
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("engine/__init__.py", "engine/tests/__init__.py"):
                (Path(tmp) / name).parent.mkdir(parents=True, exist_ok=True)
                (Path(tmp) / name).write_text("")
            (Path(tmp) / "engine/tests/test_x.py").write_text("raise SystemExit('ran outside the sandbox')\n")
            gate.subprocess.run(["git", "init", "-q", tmp], check=True)
            done = gate.subprocess.run(["bash", str(gate.ROOT / gate.SANDBOX), "tests", "engine.tests.test_x"],
                                       cwd=tmp, stdin=gate.subprocess.DEVNULL, capture_output=True, text=True,
                                       timeout=120, env={**gate.os.environ, "REALIST_REPAIR_ALLOW_NO_SANDBOX": "1"})
        self.assertEqual(done.returncode, 97, done.stdout[-300:] + done.stderr[-300:])


class RecheckTest(unittest.TestCase):
    def test_recheck_rejects_a_report_that_did_not_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            patch, report = Path(tmp, "p.diff"), Path(tmp, "r.json")
            patch.write_text(one_file("engine/tests/test_new_shape.py", ["X = 1"]))
            report.write_text(json.dumps({"ok": False, "target": "reader:northrop",
                                          "files": [{"path": "engine/tests/test_new_shape.py"}]}))
            self.assertTrue(gate.recheck("reader:northrop", patch, report, tmp))
            report.write_text(json.dumps({"ok": True, "target": "reader:northrop",
                                          "files": [{"path": "engine/tests/test_new_shape.py"}]}))
            self.assertEqual(gate.recheck("reader:northrop", patch, report, tmp), [])
            report.write_text(json.dumps({"ok": True, "target": "reader:northrop", "files": []}))
            self.assertTrue(gate.recheck("reader:northrop", patch, report, tmp))



class AiTargetTest(unittest.TestCase):
    """The AI targets (ai:photos.analyse, ai:summary): the answer-reading code and the tests only."""

    def test_paths(self):
        for target in gate.AI_TARGETS:
            self.assertTrue(gate.path_allowed("engine/ai_answers.py", target))
            self.assertTrue(gate.path_allowed("engine/tests/test_ai_answers_new.py", target))
            for bad in ("engine/listing_analysis.py", "engine/listing_summary.py", "engine/photo_hold.py",
                        "engine/ai_health.py", "engine/repair/evidence.py", "engine/repair/investigate.py",
                        "engine/listing_sources/publishing.py", "engine/listing_sources/northrop/__init__.py",
                        "engine/repair/gate.py", "engine/tests/repair_canary/canary_ai_stdout.txt",
                        "engine/tests/test_repair_gate.py", ".github/workflows/photo-tags.yml"):
                self.assertFalse(gate.path_allowed(bad, target), (target, bad))
        for target in ("self", "reader:northrop"):
            self.assertFalse(gate.path_allowed("engine/ai_answers.py", target))
            self.assertFalse(gate.path_allowed("engine/repair/investigate.py", target))
        self.assertIsNone(gate.target_folder("ai:summary"))
        with self.assertRaises(ValueError):
            gate.target_folder("ai:listing_analysis")

    def test_purity(self):
        pure = "import json\nimport re\n\n\ndef structured(out):\n    return out.get('x')\n"
        change = gate.Change("engine/ai_answers.py", "engine/ai_answers.py")
        self.assertEqual(gate.check_purity([change], lambda path: pure), [])
        for bad in ("import os\n", "from engine import listing_analysis\n", "x = getattr(json, 'loads')\n",
                    "x = ().__class__\n", "exec('1')\n", "open('/etc/passwd')\n", "def f(:\n"):
            self.assertTrue(gate.check_purity([change], lambda path: pure + bad), bad)
        gone = gate.Change("engine/ai_answers.py", "engine/ai_answers.py")
        gone.status = "deleted"
        self.assertTrue(gate.check_purity([gone], lambda path: None))
        other = gate.Change("engine/tests/test_x.py", "engine/tests/test_x.py")
        self.assertEqual(gate.check_purity([other], lambda path: "import os\n"), [])

    def test_purity_never_changes_the_shared_modules(self):
        # json and re are the whole process's: changing them here would change every check and the publish guard
        pure = "import json\nimport re\n\n\ndef structured(out):\n    return out.get('x')\n"
        change = gate.Change("engine/ai_answers.py", "engine/ai_answers.py")
        for bad in ("re.search = lambda *a, **k: None\n", "json.loads = str\n", "del re.compile\n",
                    "json.decoder.scanstring = None\n", "import re as r\nr.match = None\n"):
            self.assertTrue(any("changes the" in p for p in gate.check_purity([change], lambda path: pure + bad)), bad)
        self.assertEqual(gate.check_purity([change], lambda path: pure + "PATTERN = re.compile('x')\nCACHE = {}\n"
                                                                    "CACHE['a'] = 1\n"), [])

    def test_static_checks_carry_purity_for_ai_targets_only(self):
        changes = gate.parse_diff(one_file("engine/ai_answers.py", ["import os"], status="modified"))
        results, _, _ = gate.static_checks(changes, "ai:summary", lambda p: "", lambda p: "import os\n")
        self.assertTrue(results["purity"])
        results, _, _ = gate.static_checks(gate.parse_diff(one_file("engine/tests/test_x.py", ["X = 1"])),
                                           "reader:northrop", lambda p: None, lambda p: "X = 1\n")
        self.assertNotIn("purity", results)

    def test_leak_check_reads_the_saved_ai_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "01-call.stdout.txt").write_text(json.dumps({"type": "result", "canary_structured_answer": {
                "summary": "An invented sentence about a porch that is long enough to count as prose here."}}))
            Path(tmp, "manifest.json").write_text("{}")
            hit = gate.check_leaks(gate.parse_diff(one_file("engine/tests/test_x.py", [
                'T = "An invented sentence about a porch that is long enough to count"'])), tmp)
            self.assertTrue(hit)

    def test_check_ai(self):
        self.assertEqual(gate.check_ai({"records": 1, "wellFormed": 1, "guardProblems": 0})[0], [])
        for bad in ({"records": 0}, {"records": 1, "wellFormed": 0}, {"records": 1, "wellFormed": 1, "guardProblems": 2},
                    {"error": "ValueError"}):
            self.assertTrue(gate.check_ai(bad)[0], bad)

    def test_replay_never_calls_anything_and_the_guard_runs(self):
        from engine.repair import evidence
        import subprocess
        stdout = (Path(__file__).parent / "repair_canary" / "canary_ai_stdout.txt").read_text()
        good = stdout.replace('"canary_structured_answer"', '"structured_output"')
        with tempfile.TemporaryDirectory() as tmp:
            evidence.capture({"component": "photos.analyse"}, tmp, check_binary=False,
                             run=lambda cmd, **k: subprocess.CompletedProcess(cmd, 0, good, ""))
            result = gate.ai_sanity(tmp)
            self.assertEqual(gate.check_ai(result), ([], {"records": 1, "wellFormed": 1, "guardProblems": 0,
                                                          "error": None}))
            # an answer under a key no reader of answers knows: the replay finds no record
            Path(tmp, "01-call.stdout.txt").write_text(stdout.replace('"canary_structured_answer"', '"zz_no_answer_here"'))
            self.assertTrue(gate.check_ai(gate.ai_sanity(tmp))[0])


if __name__ == "__main__":
    unittest.main()
