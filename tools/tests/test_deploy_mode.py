import contextlib
import io
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from tools import deploy_mode as D

A, B = "a" * 40, "b" * 40


class Classify(unittest.TestCase):
    def test_page_code(self):
        for p in ("web/src/pages/Home.tsx", "web/index.html", "web/public/favicon.svg", "web/public/theme.js",
                  "web/package.json", "web/package-lock.json", "web/vite.config.ts", "web/tsconfig.json",
                  "web/src/lib/grades.test.mjs"):
            self.assertTrue(D.is_page_code(p), p)

    def test_not_page_code(self):
        for p in ("engine/analytics.py", "tools/check_explore.py", ".github/workflows/pipeline.yml", "README.md",
                  "web/public/data/index.json", "web/public/data", "web/dist/index.html", "web/node_modules/x/y.js",
                  "web", "web/", "webx/src/a.ts", "/web/src/a.ts", "web/../engine/x.py", "", "engine/tests/test_x.py"):
            self.assertFalse(D.is_page_code(p), p)

    def test_classify(self):
        self.assertEqual(D.classify(["web/src/a.tsx", "web/index.html"])[0], D.FAST)
        mode, reason = D.classify(["web/src/a.tsx", "engine/x.py"])
        self.assertEqual(mode, D.FULL)
        self.assertIn("engine/x.py", reason)
        self.assertEqual(D.classify([])[0], D.FULL)
        self.assertEqual(D.classify(["", "  "])[0], D.FULL)


class FakeGit:
    """Answers the git calls decide() makes; `fail` names subcommands that exit 1."""

    def __init__(self, net="", each="", fail=(), shallow=True):
        self.net, self.each, self.fail, self.shallow, self.calls = net, each, set(fail), shallow, []

    def __call__(self, args, token=None):
        self.calls.append(args)
        sub = args[0]
        if sub in self.fail:
            return 1, ""
        if sub == "rev-parse":
            return 0, "true\n" if self.shallow else "false\n"
        if sub == "diff":
            return 0, self.net
        if sub == "log":
            return 0, self.each
        if sub == "rev-list":
            return 0, "2\n"
        return 0, ""


class Decide(unittest.TestCase):
    def test_other_events_are_full(self):
        for event in ("schedule", "workflow_run", "workflow_dispatch", "", "pull_request"):
            git = FakeGit(net="web/src/a.tsx\n")
            self.assertEqual(D.decide(event, A, B, "false", git=git)[0], D.FULL, event)
            self.assertEqual(git.calls, [])

    def test_web_only_push_is_fast(self):
        git = FakeGit(net="web/src/a.tsx\n", each="web/src/a.tsx\nweb/index.html\n")
        mode, reason = D.decide("push", A, B, "false", git=git)
        self.assertEqual(mode, D.FAST, reason)
        fetch = next(c for c in git.calls if c[0] == "fetch")
        self.assertIn("--unshallow", fetch)
        self.assertEqual(fetch[-2:], [B, A])

    def test_any_commit_touching_engine_is_full(self):
        # net change is page code only (the engine edit was reverted), but one commit touched the engine
        git = FakeGit(net="web/src/a.tsx\n", each="engine/x.py\nweb/src/a.tsx\nengine/x.py\n")
        self.assertEqual(D.decide("push", A, B, "false", git=git)[0], D.FULL)

    def test_net_change_counts_too(self):
        git = FakeGit(net="engine/x.py\n", each="")
        self.assertEqual(D.decide("push", A, B, "false", git=git)[0], D.FULL)

    def test_fallbacks(self):
        page = dict(net="web/src/a.tsx\n", each="web/src/a.tsx\n")
        self.assertEqual(D.decide("push", A, B, "true", git=FakeGit(**page)), (D.FULL, "force-push"))
        self.assertEqual(D.decide("push", "0" * 40, B, "false", git=FakeGit(**page))[0], D.FULL)
        self.assertEqual(D.decide("push", "", B, "false", git=FakeGit(**page))[0], D.FULL)
        self.assertEqual(D.decide("push", A, "", "false", git=FakeGit(**page))[0], D.FULL)
        for sub in ("fetch", "cat-file", "merge-base", "diff", "log"):
            self.assertEqual(D.decide("push", A, B, "false", git=FakeGit(fail=[sub], **page))[0], D.FULL, sub)
        self.assertEqual(D.decide("push", A, B, "false", git=FakeGit(net="", each=""))[0], D.FULL)

    def test_not_shallow_skips_unshallow(self):
        git = FakeGit(net="web/src/a.tsx\n", shallow=False)
        D.decide("push", A, B, "false", git=git)
        self.assertNotIn("--unshallow", next(c for c in git.calls if c[0] == "fetch"))

    def test_main_never_fails_and_writes_output(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "out"
            env = {"EVENT": "schedule", "GITHUB_OUTPUT": str(out)}
            old = {k: os.environ.get(k) for k in env}
            os.environ.update(env)
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(D.main([]), 0)
            finally:
                for k, v in old.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v
            text = out.read_text()
            self.assertIn("mode=full\n", text)
            self.assertIn("reason=a schedule run always takes the full path\n", text)


class RealGit(unittest.TestCase):
    """decide() against a throwaway repository and a clone of it (origin), with real git."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.up, self.work = root / "up", root / "work"
        self.env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                    "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}
        self.sh(["git", "init", "-q", "-b", "main", str(self.up)])
        self.sh(["git", "-C", str(self.up), "config", "uploadpack.allowFilter", "true"])
        self.sh(["git", "-C", str(self.up), "config", "uploadpack.allowAnySHA1InWant", "true"])

    def tearDown(self):
        self.tmp.cleanup()

    def sh(self, args, cwd=None):
        return subprocess.run(args, cwd=cwd, env=self.env, check=True, capture_output=True, text=True).stdout

    def commit(self, *paths):
        for p in paths:
            f = self.up / p
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(f.read_text() + "x" if f.exists() else "x")
        self.sh(["git", "add", "-A"], cwd=self.up)
        self.sh(["git", "commit", "-q", "-m", "c"], cwd=self.up)
        return self.sh(["git", "rev-parse", "HEAD"], cwd=self.up).strip()

    def decide(self, before, after):
        self.sh(["git", "clone", "-q", "--depth", "1", f"file://{self.up}", str(self.work)])

        def git(args, token=None):
            r = subprocess.run(["git", "-C", str(self.work)] + args, env=self.env, capture_output=True, text=True)
            return r.returncode, r.stdout
        return D.decide("push", before, after, "false", git=git)

    def test_history(self):
        base = self.commit("engine/a.py", "web/src/a.tsx")
        self.commit("web/src/a.tsx")
        after = self.commit("web/index.html")
        mode, reason = self.decide(base, after)
        self.assertEqual(mode, D.FAST, reason)

    def test_middle_commit_outside_web(self):
        base = self.commit("engine/a.py", "web/src/a.tsx")
        self.commit("engine/a.py")
        after = self.commit("web/src/a.tsx")
        self.assertEqual(self.decide(base, after)[0], D.FULL)

    def test_not_ancestor(self):
        base = self.commit("web/src/a.tsx")
        other = self.commit("web/src/b.tsx")
        self.sh(["git", "reset", "-q", "--hard", base], cwd=self.up)
        after = self.commit("web/src/c.tsx")
        self.assertEqual(self.decide(other, after)[0], D.FULL)

    def test_unknown_base(self):
        after = self.commit("web/src/a.tsx")
        self.assertEqual(self.decide("1234567" * 5 + "12345", after)[0], D.FULL)


if __name__ == "__main__":
    unittest.main()
