"""The reader repair job's plain-code parts (engine/repair/candidates.py, fetch.py, job.py): the candidate rule, the
memory, the paced one-time fetch, the locked-down Claude call and the PR text. Every fixture here is hand-made; no
test makes a request."""
import gzip
import json
import os
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from engine.repair import candidates as cand
from engine.repair import fetch as fetching
from engine.repair import job

NOW = datetime(2026, 3, 10, 15, 0, tzinfo=timezone.utc)


def rec(site, failures=3, error="Missing published page data (__NEXT_DATA__)", kind="for_sale", city="philadelphia",
        **more):
    return cand.record(kind, site, city, {"failures": failures, "lastError": error,
                                          "failingSince": "2026-03-08T12:00:00+00:00", **more})


def github(site):
    return "home" if site == "movoto" else "github"


class RefusalWordsTest(unittest.TestCase):
    def test_refusals(self):
        for text in ("HTTP 403 from https://x.example/a", "HTTP 429 from https://x.example/a",
                     "Bot-check page from https://x.example/", "Empty HTTP 202 (bot check) from https://x.example/",
                     "robots.txt disallows https://x.example/a", "robots.txt asks for 120 s between requests",
                     "captcha required", "an empty or near-empty page", "Access denied"):
            self.assertTrue(cand.is_refusal(text), text)

    def test_breaks(self):
        for text in ("Missing published page data (__NEXT_DATA__)", "no listings dated in the last 7 days",
                     "'listPrice'", "Expecting value: line 1 column 1 (char 0)"):
            self.assertFalse(cand.is_refusal(text), text)
            self.assertFalse(cand.is_network(text), text)

    def test_network(self):
        for text in ("<urlopen error timed out>", "HTTP 503 from x", "Remote end closed connection without response"):
            self.assertTrue(cand.is_network(text), text)

    def test_error_class_never_holds_a_link(self):
        self.assertEqual(cand.error_class("no listings dated in the last 7 days"),
                         "no listings found in the harvest window")
        self.assertNotIn("http", cand.error_class("weird thing at https://x.example/a"))


class VerdictTest(unittest.TestCase):
    def test_candidate(self):
        self.assertEqual(cand.verdict(rec("a"), NOW), (True, ""))

    def test_not_candidates(self):
        cases = [(rec("a", failures=2), "needs 3"), (rec("a", error="HTTP 403 from x"), "refusal"),
                 (rec("a", coolUntil="2026-03-11T00:00:00+00:00"), "cooling"), (rec("a", blocks=1), "refused"),
                 (rec("a", error=""), "no error"), (rec("a", error="timed out"), "network")]
        for r, word in cases:
            ok, why = cand.verdict(r, NOW)
            self.assertFalse(ok)
            self.assertIn(word, why)
        self.assertFalse(cand.verdict(rec("a"), NOW, station="home")[0])
        self.assertFalse(cand.verdict(rec("a"), NOW, paused=True)[0])

    def test_an_old_cool_down_does_not_block(self):
        self.assertTrue(cand.verdict(rec("a", coolUntil="2026-03-01T00:00:00+00:00"), NOW)[0])


class PickTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = cand.Store(Path(self.tmp.name) / "s.json")

    def tearDown(self):
        self.tmp.cleanup()

    def pick(self, records, branches=(), **kw):
        return cand.pick(records, NOW, self.store, list(branches) if branches is not None else None, github, **kw)

    def test_one_site_most_failures_first(self):
        choice, decisions = self.pick([rec("a", failures=3), rec("b", failures=5)])
        self.assertEqual(choice["site"], "b")
        self.assertIn(("a", "also a candidate; one site per run"), decisions)

    def test_any_refusal_or_cool_down_of_a_site_rules_it_out(self):
        records = [rec("a", failures=5), rec("a", kind="sold", error="HTTP 429 from x", failures=1)]
        self.assertIsNone(self.pick(records)[0])
        records = [rec("a", failures=5), rec("a", city="nyc", failures=0, coolUntil="2026-03-11T00:00:00+00:00")]
        self.assertIsNone(self.pick(records)[0])

    def test_a_rental_site_is_named_by_its_watch_code(self):
        with mock.patch.dict(os.environ, {"REALIST_CACHE_KEY": "test-key"}):
            from engine.listing_watch import keyed_code
            code = f"rent_{keyed_code('zillow').lower()}"
            records = [rec("zillow", kind="rent", failures=4, error="no listings kept"),
                       rec("ocf", kind="rent", failures=1, error="no listings kept")]
            choice, decisions = self.pick(records)
            self.assertEqual((choice["site"], choice["label"]), ("zillow", code))
            names = {name for name, _ in decisions}
            self.assertIn(code, names)
            self.assertFalse(names & {"zillow", "ocf"})
            self.assertIsNone(self.pick(records, branches=[f"reader-repair/{code}"])[0])   # its PR is open
            with tempfile.TemporaryDirectory() as tmp:   # the PR's title and branch name use the code
                sel, out = Path(tmp, "sel.json"), Path(tmp, "meta.json")
                job.write_json(sel, {**choice, "target": "reader:zillow", "errorClass": "x"})
                job.meta_step(mock.Mock(selection=sel, out=out))
                meta = json.loads(out.read_text())
            self.assertEqual(meta["site"], code)
            report = {**REPORT, "target": "reader:zillow",
                      "files": [{"path": "engine/listing_sources/zillow/__init__.py", "status": "modified"}]}
            title = job.pr_title(job._clean_meta(meta, report))
            self.assertIn(code, title)
            self.assertNotIn("zillow", title.lower())
            self.assertNotIn("--source zillow", job.pr_body(report, meta))

    def test_other_station_paused_and_open_pr(self):
        self.assertIsNone(self.pick([rec("movoto")])[0])
        self.assertIsNone(self.pick([rec("a")], paused={"a"})[0])
        self.assertIsNone(self.pick([rec("a")], branches=["reader-repair/a"])[0])
        self.assertIsNone(self.pick([rec("a")], branches=None)[0])   # PRs could not be listed: fail closed

    def test_by_hand(self):
        self.assertEqual(self.pick([rec("a", failures=1)], requested="a")[0]["site"], "a")
        self.assertIsNone(self.pick([rec("a", failures=1, error="HTTP 403 from x")], requested="a")[0])
        self.assertIsNone(self.pick([], requested="a")[0])
        self.assertEqual(self.pick([rec("a"), rec("b", failures=9)], requested="a")[0]["site"], "a")

    def test_limits(self):
        choice, _ = self.pick([rec("a")])
        breakage = cand.breakage_of(choice)
        self.store.note_attempt("a", breakage, NOW - timedelta(hours=2))
        self.assertIsNone(self.pick([rec("a")])[0])                      # one attempt per 24 h
        self.store.site("a")["lastAttemptAt"] = (NOW - timedelta(hours=25)).isoformat()
        self.assertEqual(self.pick([rec("a")])[0]["site"], "a")          # the marker expires on its own
        for _ in range(2):
            self.store.note_attempt("a", breakage, NOW - timedelta(hours=30))
        _, decisions = self.pick([rec("a")])
        self.assertTrue(any("needs a person" in why for _, why in decisions))
        newer = rec("a", failingSince="2026-03-09T00:00:00+00:00")   # a new breakage starts a new count
        self.assertEqual(self.pick([newer])[0]["site"], "a")

    def test_refused_rest(self):
        self.store.note("a", NOW, "fetch", "refused", rest_hours=24)
        self.assertIsNone(self.pick([rec("a")])[0])


class StoreTest(unittest.TestCase):
    def test_damaged_and_atomic(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "s.json"
            path.write_text("{broken")
            self.assertTrue(cand.Store(path).damaged)
            store = cand.Store(Path(tmp) / "new.json")
            store.note_attempt("a", "b", NOW)
            self.assertEqual(json.loads((Path(tmp) / "new.json").read_text())["sites"]["a"]["attempts"], 1)
            self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()), ["new.json", "s.json"])


class RecordsTest(unittest.TestCase):
    def test_harvest_records(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "philadelphia").mkdir()
            (Path(tmp) / "philadelphia" / "harvest-state.json").write_text(json.dumps({"publishers": {
                "a": {"failures": 3, "lastError": "x"}, "a:sold": {"failures": 1}, "a:rent": {"failures": 9}}}))
            (Path(tmp) / "nyc").mkdir()
            (Path(tmp) / "nyc" / "harvest-state.json").write_text("[broken")
            records, problems = cand.harvest_records(tmp, ["philadelphia", "nyc", "chicago"])
        self.assertEqual(sorted((r["site"], r["kind"]) for r in records), [("a", "for_sale"), ("a", "sold")])
        self.assertEqual(problems, ["nyc: harvest state unreadable"])

    def test_watch_records_carry_the_host_cool_down(self):
        sources = {"watch:z:rent": {"failures": 4, "lastError": "no listings kept"},
                   "host:z": {"coolUntil": "2026-03-12T00:00:00+00:00"}, "watch:y:for_sale": {"failures": 9}}
        records = cand.watch_records(sources, lambda key: "philadelphia")
        self.assertEqual([(r["site"], r["kind"], r["coolUntil"]) for r in records],
                         [("z", "rent", "2026-03-12T00:00:00+00:00")])

    def test_peek_watch_sources_latest_wins(self):
        with tempfile.TemporaryDirectory() as tmp:
            seg = Path(tmp) / "segments" / "2026-03"
            seg.mkdir(parents=True)
            for name, failures, at in (("a.json.gz", 1, "2026-03-01T00:00:00+00:00"),
                                       ("b.json.gz", 4, "2026-03-09T00:00:00+00:00")):
                with gzip.open(seg / name, "wt") as f:
                    json.dump({"sources": {"watch:z:rent": {"failures": failures, "updatedAt": at}}}, f)
            (seg / "c.json.gz").write_bytes(b"not gzip")
            self.assertEqual(cand.peek_watch_sources(tmp)["watch:z:rent"]["failures"], 4)


class FakePage:
    def __init__(self, html):
        self.html = html
        self.links = set()


BIG = "<html><body>" + "<p>" + "word " * 120 + "</p>" * 1 + "<div>" + "x" * 1500 + "</div></body></html>"


class RecorderTest(unittest.TestCase):
    def test_budget_one_search_one_listing_one_answer(self):
        calls = []

        class Inner:
            def __call__(self, url):
                calls.append(url)
                return FakePage(BIG)

            def json(self, url, **kw):
                calls.append(url)
                return {"rows": [1]}

        with tempfile.TemporaryDirectory() as tmp:
            r = fetching.Recorder(Inner(), tmp, "https://x.example/search", True)
            r("https://x.example/search")
            r("https://x.example/search")                     # served from what was saved: no new request
            r("https://x.example/listing/1")
            with self.assertRaises(fetching.NotSaved):
                r("https://x.example/listing/2")
            with self.assertRaises(fetching.NotSaved):
                r("https://other.example/")
            r.json("https://x.example/api")
            with self.assertRaises(fetching.NotSaved):
                r.json("https://x.example/api?page=2")
            self.assertEqual(calls, ["https://x.example/search", "https://x.example/listing/1", "https://x.example/api"])
            self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()), ["01-search.html", "02-listing.html",
                                                                          "03-json.json"])

    def test_an_empty_page_stops_the_reader_and_is_kept_for_the_investigation(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = fetching.Recorder(lambda url: FakePage("<html></html>"), tmp, "https://x.example/s", False)
            with self.assertRaises(fetching.EmptyPage):
                r("https://x.example/s")
            self.assertEqual(r.empty, ("https://x.example/s", "<html></html>"))
            self.assertEqual(list(Path(tmp).iterdir()), [])   # nothing saved for the draft
            self.assertFalse(hasattr(r, "json"))
            self.assertFalse(hasattr(r, "page"))

    def test_the_browser_page_is_looked_up_live(self):
        class Session:
            page = None

            def __call__(self, url):
                self.page = "opened"
                return FakePage(BIG)
        with tempfile.TemporaryDirectory() as tmp:
            r = fetching.Recorder(Session(), tmp, "https://x.example/s", False)
            r("https://x.example/s")
            self.assertEqual(r.page, "opened")
            self.assertTrue(fetching.is_refusal_exc(fetching.Refused("x")))


class FakeRobots:
    def __init__(self, allowed=True, delay=None, unreadable=()):
        self._allowed, self._delay, self.unreadable = allowed, delay, set(unreadable)

    def allowed(self, url):
        return self._allowed

    def crawl_delay(self, url):
        return self._delay


class FetchTest(unittest.TestCase):
    SELECTION = {"site": "northrop", "city": "philadelphia", "kind": "for_sale"}

    def run_fetch(self, robots, load=None):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch("engine.listing_sources.pages.fetch", load or (lambda url: FakePage(BIG))):
            return fetching.fetch(self.SELECTION, tmp, NOW, robots, "http", pause=lambda s: None, log=lambda t: None)

    def test_robots_refusals_stop_before_any_request(self):
        def never(url):
            raise AssertionError("no request may be made")
        self.assertEqual(self.run_fetch(FakeRobots(allowed=False), never)["why"], "robots.txt disallows")
        self.assertEqual(self.run_fetch(FakeRobots(allowed=False, unreadable={"thegroup.northroprealty.com"}),
                                        never)["why"], "robots.txt unreadable")
        self.assertEqual(self.run_fetch(FakeRobots(delay=600), never)["outcome"], "refused")

    def test_a_refusal_stops(self):
        from engine.listing_sources.pages import Blocked

        def refuse(url):
            raise Blocked("HTTP 403 from " + url, 403)
        self.assertEqual(self.run_fetch(FakeRobots(), refuse), {"outcome": "refused", "why": "HTTP 403", "counts": {"search": 1}})

    def test_a_broken_page_is_saved(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch("engine.listing_sources.pages.fetch",
                                                              lambda url: FakePage(BIG)):
            out = fetching.fetch(self.SELECTION, tmp, NOW, FakeRobots(), "http", pause=lambda s: None,
                                 log=lambda t: None)
            manifest = json.loads((Path(tmp) / "manifest.json").read_text())
        self.assertEqual(out["outcome"], "saved")
        self.assertEqual((manifest["kind"], manifest["transport"], len(manifest["entries"])), ("for_sale", "plain", 1))


class ClaudeCallTest(unittest.TestCase):
    READER = {"target": "reader:northrop", "folder": "northrop", "site": "northrop", "kind": "for_sale",
              "city": "philadelphia", "failures": 3, "lastError": "Missing x", "breakage": "b"}

    def test_command_is_locked_down(self):
        cmd = job.claude_command(self.READER, "/tmp/pages")
        joined = " ".join(cmd)
        for flag in ("--restricted", "--safe-mode", "--strict-mcp-config", "--no-session-persistence", "dontAsk"):
            self.assertIn(flag, cmd)
        self.assertIn("Edit(./engine/listing_sources/northrop/**)", cmd)
        self.assertIn("Bash(bash .github/scripts/repair-sandbox.sh tests *)", cmd)
        self.assertNotIn("Bash(*)", joined)
        self.assertFalse([a for a in cmd if a.startswith(("Edit(", "Write(")) and
                          not a.startswith(("Edit(./engine/listing_sources/northrop/", "Write(./engine/listing_sources/northrop/",
                                            "Edit(./engine/tests/", "Write(./engine/tests/"))])
        self.assertIn("untrusted", job.INSTRUCTIONS.lower())
        selfcmd = job.claude_command({"target": "self"}, None)
        self.assertIn("Edit(./engine/repair/job.py)", selfcmd)
        self.assertNotIn("Edit(./engine/repair/gate.py)", selfcmd)

    def test_environment_holds_no_other_secret(self):
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_OAUTH_TOKEN": "t", "GITHUB_TOKEN": "g", "GH_TOKEN": "g",
                                          "REALIST_CACHE_KEY": "k", "ACTIONS_RUNTIME_TOKEN": "r"}):
            env = job.claude_env("/tmp/h")
        self.assertEqual(env["CLAUDE_CODE_OAUTH_TOKEN"], "t")
        self.assertFalse({"GITHUB_TOKEN", "GH_TOKEN", "REALIST_CACHE_KEY", "ACTIONS_RUNTIME_TOKEN"} & set(env))

    def test_classify(self):
        self.assertEqual(job.classify_cli(0, '{"result": "done", "num_turns": 3}', "")[0], "ok")
        self.assertEqual(job.classify_cli(1, '{"is_error": true, "result": "usage limit reached|1764000000"}', "")[0],
                         "usage limit")
        self.assertEqual(job.classify_cli(1, "", "Not logged in")[0], "not logged in")
        self.assertEqual(job.classify_cli(1, "", "boom")[0], "cli error")

    def step(self, tmp, env, run, which="/usr/bin/claude"):
        repo = Path(tmp) / "repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        (repo / "a.txt").write_text("a\n")
        subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "b"],
                       check=True)
        sel = Path(tmp) / "sel.json"
        sel.write_text(json.dumps(self.READER))
        args = mock.Mock(selection=sel, pages=None, store=Path(tmp) / "store.json", patch=Path(tmp) / "p.diff",
                         repo=repo, model="sonnet", minutes=1, canary_log=None)
        base = Path(tmp) / "base"   # the copy of the code the step runs from (the workflow's $RUNNER_TEMP/base)
        (base / "engine" / "repair").mkdir(parents=True)
        (base / "engine" / "repair" / "gate.py").write_text("# the gate\n")
        (Path(tmp) / "github_env").write_text("")
        with mock.patch.dict(os.environ, env, clear=False), mock.patch("shutil.which", lambda name: which), \
                mock.patch.dict(os.environ, {"GITHUB_OUTPUT": str(Path(tmp) / "out"),
                                             "GITHUB_ENV": str(Path(tmp) / "github_env")}), \
                mock.patch.object(job, "ROOT", base):
            self.code = job.claude_step(args, run=run)
        return cand.Store(args.store), (Path(tmp) / "out").read_text(), repo, args

    def test_no_token_no_attempt(self):
        with tempfile.TemporaryDirectory() as tmp:
            store, out, _, _ = self.step(tmp, {"CLAUDE_CODE_OAUTH_TOKEN": ""}, run=None)
        self.assertIn("drafted=no", out)
        self.assertEqual(store.doc["sites"], {})

    def test_a_drafted_change_and_a_credential_in_it(self):
        def edit(text):
            def run(cmd, input, cwd, env, **kw):
                (Path(cwd) / "engine_change.txt").write_text(text)
                return subprocess.CompletedProcess(cmd, 0, '{"result": "ok", "num_turns": 4}', "")
            return run
        with tempfile.TemporaryDirectory() as tmp:
            store, out, _, args = self.step(tmp, {"CLAUDE_CODE_OAUTH_TOKEN": "secret-token-value-123"},
                                            edit("fixed\n"))
            self.assertIn("drafted=yes", out)
            self.assertIn("+fixed", args.patch.read_text())
            self.assertEqual(store.doc["sites"]["northrop"]["attempts"], 1)
        with tempfile.TemporaryDirectory() as tmp:
            store, out, repo, args = self.step(tmp, {"CLAUDE_CODE_OAUTH_TOKEN": "secret-token-value-123"},
                                               edit("leak secret-token-value-123\n"))
            self.assertIn("drafted=no", out)
            self.assertFalse(args.patch.exists())

    def test_a_session_that_writes_outside_its_paths_stops_the_run(self):
        # whatever slipped past its permissions: its own code (run by the gate next), git's settings, the runner's
        # environment file for the next steps
        def writes(where):
            def run(cmd, input, cwd, env, **kw):
                (Path(cwd) / "engine_change.txt").write_text("fixed\n")
                target = where(Path(cwd))
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("planted\n")
                return subprocess.CompletedProcess(cmd, 0, '{"result": "ok"}', "")
            return run
        for where in (lambda repo: repo.parent / "base" / "engine" / "repair" / "gate.py",
                      lambda repo: repo.parent / "base" / "engine" / "repair" / "__pycache__" / "gate.cpython-312.pyc",
                      lambda repo: repo / ".git" / "config",
                      lambda repo: repo / ".git" / "hooks" / "post-index-change",
                      lambda repo: repo.parent / "github_env"):
            with tempfile.TemporaryDirectory() as tmp:
                store, out, repo, args = self.step(tmp, {"CLAUDE_CODE_OAUTH_TOKEN": "secret-token-value-123"},
                                                   writes(where))
                self.assertIn("drafted=no", out)
                self.assertEqual(self.code, 1)
                self.assertFalse(args.patch.exists())
                self.assertEqual((Path(tmp) / "github_env").read_text(), "")   # never reaches the next steps
                self.assertEqual(store.doc["sites"]["northrop"]["lastOutcome"], "changed files outside its reach")


REPORT = {"ok": True, "target": "reader:northrop", "checks": {k: "pass" for k in
                                                               ("paths", "secrets", "leak", "weakening", "suite", "sanity")},
          "files": [{"path": "engine/listing_sources/northrop/__init__.py", "status": "modified", "added": 3, "removed": 1},
                    {"path": "engine/tests/test_northrop_repair.py", "status": "added", "added": 20, "removed": 0}],
          "changedTests": [], "loosening": [], "suite": {"ran": 990, "ok": True}, "sanity": {"rows": 1, "wellFormed": 1},
          "sandbox": "full"}
META = {"target": "reader:northrop", "site": "northrop", "kind": "for_sale", "city": "philadelphia", "failures": 4,
        "errorClass": "no listing links found on the page", "before": {"rows": 0}}


class PullRequestTextTest(unittest.TestCase):
    def test_body(self):
        body = job.pr_body(REPORT, META)
        self.assertTrue(body.rstrip().endswith(job.PR_FOOTER))
        for words in ("no listing links found on the page", "| After | 1 | 1 | 0 |", "990 tests, sandbox: full",
                      "What to check before merging", "`engine/tests/test_northrop_repair.py`"):
            self.assertIn(words, body)

    def test_only_known_values_reach_the_text(self):
        body = job.pr_body(REPORT, {**META, "errorClass": "Missing data at https://x.example/listing/12-a-st"})
        self.assertNotIn("x.example", body)
        with self.assertRaises(ValueError):
            job.pr_body(REPORT, {**META, "target": "reader:compass"})
        with self.assertRaises(ValueError):
            job.pr_body({**REPORT, "files": [{"path": "engine/live_listings.py"}]}, META)
        with self.assertRaises(ValueError):
            job.pr_body(REPORT, {**META, "site": "North Rop"})

    def test_self_repair_is_labelled(self):
        report = {**REPORT, "target": "self", "files": [{"path": "engine/repair/job.py", "status": "modified"}]}
        body = job.pr_body(report, {"target": "self", "site": "self", "kind": "self", "errorClass":
                                    "the repair job's canary failed"})
        self.assertIn("touches the repair job itself", body)
        self.assertTrue(job.pr_title({"target": "self"}).startswith("Repair job"))


class SelectStepTest(unittest.TestCase):
    def test_damaged_memory_drafts_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "s.json"
            store.write_text("{nope")
            args = mock.Mock(store=store, out=Path(tmp) / "sel.json", listings=None, watch=None, open_branches=None,
                             site="", target="auto")
            with mock.patch.dict(os.environ, {"GITHUB_OUTPUT": str(Path(tmp) / "o"), "GITHUB_STEP_SUMMARY": ""}):
                job.select(args)
            self.assertIn("site=\n", (Path(tmp) / "o").read_text())
            self.assertFalse(cand.Store(store).damaged)
            self.assertFalse((Path(tmp) / "sel.json").exists())

    def test_open_branches_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "b.txt"
            path.write_text("ERROR\n")
            self.assertIsNone(job.read_open_branches(path))
            path.write_text("reader-repair/a\nmain\n")
            self.assertEqual(job.read_open_branches(path), ["reader-repair/a", "main"])
            self.assertIsNone(job.read_open_branches(Path(tmp) / "missing.txt"))

    def test_folder_of(self):
        self.assertEqual(job.folder_of("northrop"), "northrop")
        self.assertEqual(job.folder_of("vanguard"), "luxury_presence")
        self.assertEqual(job.folder_of("zillow"), "zillow")
        self.assertIsNone(job.folder_of("nope"))



# ---- the AI jobs (photo analysis, listing summaries) ---------------------------------------------------------------

def ai_rec(streak=3, code="ai/no_structured_answer", **more):
    return {"streak": streak, "code": code, "since": "2026-03-10T09:41:00+00:00", "calls": 6, "failed": 6, **more}


SUMMARY_ANSWER = {"listings": [{"id": "AJ", "facts": [{"fact": "New roof in 2024", "kind": "update",
                                                         "quote": "a new roof put on in 2024"}],
                                "summary": "Two-bedroom brick rowhome with a new roof from 2024."}]}


def cli(stdout="", stderr="", code=0, calls=None):
    def run(cmd, **kwargs):
        if calls is not None:
            calls.append(cmd)
        return subprocess.CompletedProcess(cmd, code, stdout, stderr)
    return run


class AiCandidateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = cand.Store(Path(self.tmp.name) / "s.json")

    def tearDown(self):
        self.tmp.cleanup()

    def records(self, **recs):
        return cand.ai_records({"components": recs})

    def test_records_skip_unknown_and_malformed(self):
        recs = self.records(**{"photos.analyse:philadelphia": ai_rec(), "summary:-": ai_rec(code="ai/cli_error"),
                               "harvest.sale:x": ai_rec(), "photos.analyse:nyc": "junk",
                               "summary:y": ai_rec(code="http://x.example/a")})
        self.assertEqual([(r["site"], r["place"], r["code"]) for r in recs],
                         [("ai_photos", "philadelphia", "ai/no_structured_answer"), ("ai_summary", None, "ai/cli_error"),
                          ("ai_summary", "y", "")])
        self.assertEqual(cand.ai_records(None), [])

    def test_verdict(self):
        ok = lambda **r: cand.ai_verdict({"failures": 3, "code": "ai/cli_error", **r})
        self.assertEqual(ok(), (True, ""))
        for code in ("ai/usage_limit", "ai/timeout", "ai/unavailable"):
            self.assertIn("temporary", ok(code=code)[1])                 # never a candidate
        self.assertIn("needs 3", ok(failures=2)[1])
        self.assertFalse(ok(code="")[0])

    def test_report_only(self):
        self.assertIn("validate_tags", cand.ai_report_only({"component": "photos.analyse",
                                                             "code": "ai/unreadable_answer"}))
        self.assertIsNone(cand.ai_report_only({"component": "summary", "code": "ai/unreadable_answer"}))
        self.assertIsNone(cand.ai_report_only({"component": "photos.analyse", "code": "ai/no_structured_answer"}))
        self.assertIn("outside", cand.ai_report_only({"component": "summary", "code": "internal/KeyError",
                                                      "where": "elsewhere"}))
        self.assertIsNone(cand.ai_report_only({"component": "summary", "code": "internal/KeyError", "where": "answers"}))

    def test_limits(self):
        recs = self.records(**{"photos.analyse:philadelphia": ai_rec()})
        choice, _ = cand.pick_ai(recs, NOW, self.store, [])
        self.assertEqual((choice["site"], choice["label"]), ("ai_photos", "ai_photos"))
        self.assertIsNone(cand.pick_ai(recs, NOW, self.store, None)[0])                       # PRs not listed
        self.assertIsNone(cand.pick_ai(recs, NOW, self.store, ["reader-repair/ai_photos"])[0])   # its PR is open
        breakage = cand.ai_breakage(choice)
        self.store.note_attempt("ai_photos", breakage, NOW - timedelta(hours=2))
        self.assertIsNone(cand.pick_ai(recs, NOW, self.store, [])[0])                         # 24 h
        for _ in range(2):
            self.store.note_attempt("ai_photos", breakage, NOW - timedelta(hours=30))
        _, decisions = cand.pick_ai(recs, NOW, self.store, [])
        self.assertTrue(any("needs a person" in why for _, why in decisions))
        self.assertIsNone(cand.pick_ai(self.records(**{"summary:-": ai_rec(1)}), NOW, self.store, [])[0])
        self.assertEqual(cand.pick_ai(self.records(**{"summary:-": ai_rec(1)}), NOW, self.store, [],
                                      requested="ai_summary")[0]["site"], "ai_summary")       # by hand


class AiSelectTest(unittest.TestCase):
    def select(self, tmp, doc, listings=None, site=""):
        path = Path(tmp) / "health.json"
        path.write_text(json.dumps(doc))
        args = mock.Mock(store=Path(tmp) / "s.json", out=Path(tmp) / "sel.json", listings=listings, watch=None,
                         open_branches=Path(tmp) / "b.txt", site=site, target="auto", ai_health=path)
        Path(tmp, "b.txt").write_text("main\n")
        out = Path(tmp) / "o"
        with mock.patch.dict(os.environ, {"GITHUB_OUTPUT": str(out), "GITHUB_STEP_SUMMARY": str(Path(tmp) / "sum")}):
            job.select(args)
        return out.read_text(), Path(tmp, "sum").read_text(), json.loads(args.out.read_text()) if args.out.exists() else None

    def test_an_ai_break_is_selected(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, text, sel = self.select(tmp, {"components": {"photos.analyse:philadelphia": ai_rec(4)}})
        self.assertIn("site=ai_photos", out)
        self.assertIn("target=ai:photos.analyse", out)
        self.assertEqual((sel["component"], sel["code"], sel["failures"]), ("photos.analyse", "ai/no_structured_answer", 4))
        self.assertNotIn("http", text)

    def test_report_only_needs_a_person(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, text, sel = self.select(tmp, {"components": {"photos.analyse:philadelphia":
                                                              ai_rec(code="ai/unreadable_answer")}})
        self.assertIn("site=\n", out)
        self.assertIn("needs a person", text)
        self.assertIsNone(sel)

    def test_one_target_per_run_overall(self):
        with tempfile.TemporaryDirectory() as tmp:
            listings = Path(tmp) / "listings"
            (listings / "philadelphia").mkdir(parents=True)
            (listings / "philadelphia" / "harvest-state.json").write_text(json.dumps({"publishers": {
                "northrop": {"failures": 5, "lastError": "Missing published page data (__NEXT_DATA__)",
                             "failingSince": "2026-03-08T12:00:00+00:00"}}}))
            out, text, sel = self.select(tmp, {"components": {"summary:-": ai_rec(3, "ai/cli_error")}}, listings)
        self.assertIn("site=northrop", out)                           # 5 failed runs beat a 3-run streak
        self.assertIn("ai_summary: also a candidate; one target per run", text)


class EvidenceTest(unittest.TestCase):
    from engine.repair import evidence as ev

    def capture(self, component, run):
        with tempfile.TemporaryDirectory() as tmp:
            out = self.ev.capture({"component": component, "target": f"ai:{component}"}, tmp, run=run, check_binary=False)
            files = sorted(p.name for p in Path(tmp).iterdir())
            manifest = json.loads((Path(tmp) / "manifest.json").read_text())
        return out, files, manifest

    def test_reproduced_once_and_kept_privately(self):
        calls = []
        stdout = json.dumps({"type": "result", "is_error": False, "answer": SUMMARY_ANSWER, "usage": {}})
        out, files, manifest = self.capture("summary", cli(stdout, calls=calls))
        self.assertEqual((out["outcome"], out["code"]), ("saved", "ai/no_structured_answer"))
        self.assertEqual(len(calls), 1)
        self.assertEqual(files, ["01-call.stderr.txt", "01-call.stdout.txt", "manifest.json"])
        self.assertEqual((manifest["component"], manifest["calls"], manifest["code"]), ("summary", 1,
                                                                                      "ai/no_structured_answer"))
        self.assertIn("--json-schema", calls[0])                       # the job's own command, flags and schema

    def test_healed_temporary_and_report_only(self):
        good = json.dumps({"type": "result", "is_error": False, "structured_output": SUMMARY_ANSWER, "usage": {}})
        self.assertEqual(self.capture("summary", cli(good))[0]["outcome"], "healed")
        limit = json.dumps({"type": "result", "is_error": True, "result": "You've hit your usage limit|1764000000"})
        self.assertEqual(self.capture("summary", cli(limit, code=1))[0]["outcome"], "temporary")
        flags = self.capture("photos.analyse", cli("", "error: unknown option '--permission-prompts'", 1))[0]
        self.assertEqual((flags["outcome"], flags["code"]), ("report_only", "ai/cli_error"))
        self.assertIn("flags", flags["why"])

    def test_photos_reproduced(self):
        stdout = (Path(__file__).parent / "repair_canary" / "canary_ai_stdout.txt").read_text()
        stdout = stdout.replace('"canary_structured_answer"', '"zz_no_answer_here"')   # a key no reader of answers knows
        out, _, manifest = self.capture("photos.analyse", cli(stdout))
        self.assertEqual((out["outcome"], out["code"]), ("saved", "ai/no_structured_answer"))
        self.assertEqual(manifest["input"]["labels"], list(self.ev.LABELS))

    def test_step_counts_the_attempt_only_after_a_real_call(self):
        with tempfile.TemporaryDirectory() as tmp:
            sel = Path(tmp) / "sel.json"
            job.write_json(sel, {"target": "ai:summary", "site": "ai_summary", "label": "ai_summary", "kind": "ai",
                                 "component": "summary", "breakage": "b", "city": None})
            args = mock.Mock(selection=sel, evidence=Path(tmp) / "ev", store=Path(tmp) / "s.json")
            env = {"GITHUB_OUTPUT": str(Path(tmp) / "o"), "GITHUB_STEP_SUMMARY": ""}
            with mock.patch.dict(os.environ, {**env, "CLAUDE_CODE_OAUTH_TOKEN": ""}):
                job.evidence_step(args)
            self.assertIn("evidence=skipped", Path(tmp, "o").read_text())
            limit = json.dumps({"type": "result", "is_error": True, "result": "usage limit reached"})
            with mock.patch.dict(os.environ, {**env, "CLAUDE_CODE_OAUTH_TOKEN": "t"}), \
                    mock.patch("shutil.which", lambda name: "/usr/bin/claude"):
                job.evidence_step(args, run=cli(limit, code=1))
            self.assertIn("evidence=temporary", Path(tmp, "o").read_text())
            self.assertEqual(cand.Store(args.store).doc["sites"], {})          # a usage limit is not counted
            bad = json.dumps({"type": "result", "is_error": False, "answer": SUMMARY_ANSWER, "usage": {}})
            with mock.patch.dict(os.environ, {**env, "CLAUDE_CODE_OAUTH_TOKEN": "t"}), \
                    mock.patch("shutil.which", lambda name: "/usr/bin/claude"):
                job.evidence_step(args, run=cli(bad))
            self.assertIn("evidence=saved", Path(tmp, "o").read_text())
            self.assertEqual(cand.Store(args.store).doc["sites"]["ai_summary"]["attempts"], 1)


AI_REPORT = {"ok": True, "target": "ai:photos.analyse",
             "checks": {k: "pass" for k in ("paths", "secrets", "leak", "weakening", "purity", "suite", "sanity")},
             "files": [{"path": "engine/ai_answers.py", "status": "modified", "added": 6, "removed": 0},
                       {"path": "engine/tests/test_ai_answers_new.py", "status": "added", "added": 12, "removed": 0}],
             "changedTests": [], "loosening": [], "suite": {"ran": 1080, "ok": True},
             "sanity": {"records": 1, "wellFormed": 1, "guardProblems": 0}, "sandbox": "full"}
AI_META = {"target": "ai:photos.analyse", "site": "ai_photos", "kind": "ai", "component": "photos.analyse",
           "code": "ai/no_structured_answer", "failures": 3, "calls": 6, "failed": 6, "before": {"records": 0}}


class AiCallAndTextTest(unittest.TestCase):
    def test_command_edits_only_the_answer_code(self):
        cmd = job.claude_command({"target": "ai:summary"}, "/tmp/ev")
        edits = [a for a in cmd if a.startswith(("Edit(", "Write("))]
        self.assertEqual(sorted(edits), ["Edit(./engine/ai_answers.py)", "Edit(./engine/tests/**)",
                                         "Write(./engine/ai_answers.py)", "Write(./engine/tests/**)"])
        self.assertIn("UNTRUSTED", cmd[cmd.index("--system-prompt") + 1])

    def test_pr_text(self):
        body = job.pr_body(AI_REPORT, AI_META)
        title = job.pr_title(job._clean_meta(AI_META, AI_REPORT))
        self.assertTrue(title.startswith("Photo analysis repair"))
        self.assertTrue(job.pr_title(job._clean_meta({**AI_META, "target": "ai:summary", "site": "ai_summary",
                                                      "component": "summary"},
                                                     {**AI_REPORT, "target": "ai:summary"})).startswith("Listing summaries"))
        for words in ("3 hourly runs in a row", "`ai/no_structured_answer`", "| After | 1 | 1 | 0 |",
                      "engine/ai_answers.py stays pure", "no prompt, schema, command flag"):
            self.assertIn(words, body)
        self.assertTrue(body.rstrip().endswith(job.PR_FOOTER))
        with self.assertRaises(ValueError):
            job.pr_body({**AI_REPORT, "files": [{"path": "engine/listing_analysis.py"}]}, AI_META)
        with self.assertRaises(ValueError):
            job.pr_body(AI_REPORT, {**AI_META, "site": "ai_summary"})
        odd = job._clean_meta({**AI_META, "code": "see https://x.example/a"}, AI_REPORT)
        self.assertEqual(odd["code"], "?")


if __name__ == "__main__":
    unittest.main()
