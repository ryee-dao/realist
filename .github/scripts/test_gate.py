"""The pipeline's engine tests stop a build when a change broke them, not when the calendar did.

    python .github/scripts/test_gate.py run STORE     the Data pipeline's "Engine tests" step: run the tests, decide,
                                                       keep the record in STORE/build-state/tests.json (data branch)
    python .github/scripts/test_gate.py alert         open, update or close the owner's issue (reads its environment)
    python .github/scripts/test_gate.py alert --dry-run    only print what it would do

Why. The tests run before every full build so that a change that breaks the engine is never published. But a test can
start failing with no change at all: on 2026-12-24 a test whose fixture was listed on a fixed date passed the 30-day
retention on the real clock, and every build stopped for two and a half days (51 runs) though nothing had changed.

The rule (decide). Each run that passes records the KEY of the files it tested: a hash of every tracked file that is
not page code (tools/deploy_mode.py is_page_code, the same line the fast path draws), paths and git blob ids only.
When the tests fail:

  - the key is the recorded one (the same files passed before): the cause is outside the code, so the build goes on
    with a ::warning::, the failing tests are recorded as `outside`, and the alert job opens an issue (state outside);
  - the key changed, but every failing test was already failing from outside before the change: the same;
  - anything else stops the build as before (state failed): a change that fails a test, files with no passing
    record, a test file that cannot be loaded, a run that gave no result, or more than OUTSIDE_MAX failing tests
    (a dated fixture fails a test or two; that many at once means something larger changed, e.g. the runner).

When they pass again the record is cleared and the issue closed (state recovered). Any doubt (no key, no record, an
unreadable record, output it cannot read) stops the build: the build goes on only when the same files are known to
have passed. The companion check (.github/scripts/clock_check.py) finds such tests before their date comes.

Standard library only. `alert` needs GITHUB_TOKEN (issues: write) and GITHUB_REPOSITORY, and reads KIND (outside or
clock), ITEMS (JSON: the failing tests, [] to close) and optionally NOTE and RUN_URL.
"""
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RECORD = "build-state/tests.json"
TESTS = [sys.executable, "-m", "unittest", "discover", "-s", "engine/tests", "-v"]
OUTSIDE_MAX = 10          # more failing tests than this on unchanged files is not a dated fixture: stop
NOT_LOADED = "unittest.loader._FailedTest"     # a test file that could not be imported
API = "https://api.github.com"
TITLES = {"outside": "Engine tests fail though the code did not change (the site still publishes)",
          "clock": "Engine tests that will start failing on a coming date"}
MARK = "<!-- test-gate: %s -->"


# --- the key and the record ------------------------------------------------------------------------------------------

def is_page_code(path):
    spec = importlib.util.spec_from_file_location("deploy_mode", ROOT / "tools" / "deploy_mode.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.is_page_code(path)


def code_key(ls_tree, page=None):
    """sha256 of the `git ls-tree -r HEAD` lines of every file that is not page code (blob ids and paths, sorted)."""
    page = page or is_page_code
    keep = []
    for line in ls_tree.splitlines():
        meta, _, path = line.partition("\t")
        if path and not page(path):
            keep.append(f"{meta.split()[-1]} {path}")
    if not keep:
        raise ValueError("no files")
    return hashlib.sha256("\n".join(sorted(keep)).encode()).hexdigest()


def tree_key(repo="."):
    """The key of the checkout in `repo`, or None when it cannot be read (then nothing is excused)."""
    try:
        out = subprocess.run(["git", "-C", str(repo), "ls-tree", "-r", "HEAD"], capture_output=True, text=True,
                             check=True).stdout
        return code_key(out)
    except Exception:
        return None


def read_record(store):
    try:
        doc = json.loads(Path(store, RECORD).read_text())
        return doc if isinstance(doc, dict) else None
    except (OSError, ValueError):
        return None


# --- reading the test run ---------------------------------------------------------------------------------------------

HEAD = re.compile(r"^(?:ERROR|FAIL|UNEXPECTED SUCCESS): \S+ \(([\w.]+)\)")
TOTALS = re.compile(r"^FAILED \((.*)\)\s*$")


def read_run(lines):
    """(failing test ids, sorted and unique; or None when the output does not add up). unittest prints one
    "ERROR: name (id)" or "FAIL: name (id)" block per failure and a last line "FAILED (failures=1, errors=2)"; the
    two must agree, or the run is not understood (a crash, a changed format) and nothing is excused."""
    heads, total = [], None
    for line in lines:
        if m := HEAD.match(line):
            heads.append(m[1])
        elif m := TOTALS.match(line):
            counts = dict(re.findall(r"(failures|errors|unexpected successes)=(\d+)", m[1]))
            total = sum(int(v) for v in counts.values())
    if not heads or total != len(heads):
        return None
    return sorted(set(heads))


# --- the rule ---------------------------------------------------------------------------------------------------------

def decide(passed, failing, key, record, now, commit=""):
    """(state, reason, record to save or None to leave it). ``failing``: read_run's ids (None: not understood).
    States: passed, recovered (passed, after failing from outside), outside (failing, the build goes on), failed."""
    stamp = now.isoformat(timespec="seconds")
    record = record if isinstance(record, dict) else {}
    was = record.get("outside") if isinstance(record.get("outside"), dict) else None
    known = sorted({str(t) for t in (was or {}).get("tests") or []})
    if passed:
        if not key:
            return "passed", "passed (the files' key could not be read, so nothing is recorded)", None
        fresh = {"key": key, "commit": commit, "passedAt": stamp}
        if was:
            return "recovered", "passed again", fresh
        if record.get("key") == key:
            return "passed", "passed", None
        return "passed", "passed; these files are recorded", fresh
    if not key:
        return "failed", "the tests failed, and the files' key could not be read", None
    if not record.get("key"):
        return "failed", "the tests failed, and there is no record that these files ever passed", None
    if failing is None:
        return "failed", "the test run failed in a way that could not be read", None
    if any(t.startswith(NOT_LOADED) for t in failing):
        return "failed", "a test file could not be loaded", None
    since = (was or {}).get("since") or stamp
    if record["key"] == key:
        tests = sorted(set(known) | set(failing))
        if len(tests) > OUTSIDE_MAX:
            return "failed", (f"{len(tests)} tests fail on files that passed before: too many for a dated test "
                              f"(at most {OUTSIDE_MAX} are let through)"), None
        why = f"the same files passed their tests on {str(record.get('passedAt'))[:10]}"
    else:
        new = sorted(set(failing) - set(known))
        if new:
            return "failed", "failing since the files changed: " + ", ".join(new), None
        tests, why = known, "the files changed, but every failing test was already failing before the change"
    saved = dict(record, outside={"since": since, "tests": tests})
    return "outside", why, (saved if saved != record else None)


# --- the pipeline step ------------------------------------------------------------------------------------------------

def run_tests(command=None, echo=print):
    """Run the tests, their output passed through line by line. (exit code, output lines). The tests do not get the
    step's output and summary files: some write to them when they are set, and the lines below must be the only ones."""
    lines = []
    env = {k: v for k, v in os.environ.items() if k not in ("GITHUB_OUTPUT", "GITHUB_STEP_SUMMARY")}
    with subprocess.Popen(command or TESTS, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                          errors="replace", env=env) as proc:
        for line in proc.stdout:
            line = line.rstrip("\n")
            lines.append(line)
            echo(line)
    return proc.returncode, lines


def run(store, command=None, now=None, env=None, repo="."):
    env = os.environ if env is None else env
    now = now or datetime.now(timezone.utc)
    code, lines = run_tests(command)
    passed = code == 0
    try:
        key, record = tree_key(repo), read_record(store)
        failing = None if passed else read_run(lines)
        state, reason, save = decide(passed, failing, key, record, now, env.get("GITHUB_SHA", ""))
    except Exception as exc:      # any doubt: the tests' own verdict stands
        failing, record, save = None, None, None
        state, reason = ("passed" if passed else "failed"), f"could not decide ({type(exc).__name__})"
    if save is not None and Path(store).is_dir():
        try:
            path = Path(store, RECORD)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(save, indent=1, sort_keys=True) + "\n")
        except OSError as exc:
            print(f"::warning::The tests' record was not written ({type(exc).__name__})")
    outside = ((save or record or {}).get("outside") or {}) if state == "outside" else {}
    tests = outside.get("tests") or []
    if state == "outside":
        print(f"::warning::Engine tests: {len(tests)} failing, not from a change ({reason}). The build goes on; "
              f"fix: {', '.join(tests)}")
    elif state == "failed":
        print(f"::error::Engine tests: {reason}")
    else:
        print(f"Engine tests: {reason}")
    if env.get("GITHUB_OUTPUT"):
        note = f"{reason} (commit {str((record or {}).get('commit'))[:7]})" if state == "outside" else reason
        with open(env["GITHUB_OUTPUT"], "a") as f:
            f.write(f"state={state}\nfailing={json.dumps(tests)}\nnote={note}\n")
    if state == "outside" and env.get("GITHUB_STEP_SUMMARY"):
        with open(env["GITHUB_STEP_SUMMARY"], "a") as f:
            f.write("### Engine tests fail, but not from a change\n\n" + reason[:1].upper() + reason[1:] +
                    f". Failing since {str(outside.get('since'))[:10]}; the build went on.\n\n" +
                    "".join(f"- `{t}`\n" for t in tests))
    return 1 if state == "failed" else 0


# --- the owner's issue ------------------------------------------------------------------------------------------------

def body(kind, items, note="", run_url=""):
    """The issue text. ``items``: test ids (outside) or [id, first failing date] pairs (clock)."""
    listed = "".join(f"- `{i[0]}` from {i[1]}\n" if isinstance(i, list) else f"- `{i}`\n" for i in items)
    seen = f" ([run]({run_url}))" if run_url else ""
    if kind == "outside":
        text = ("The Data pipeline's engine tests are failing" + seen + ", but not because of a change"
                + (f": {note}" if note else "") + ". The cause is outside the code, most often a date written into "
                "a test that the calendar has now passed. **The pipeline did not stop: the site is still built and "
                "published.**\n\nFailing:\n" + listed +
                "\nTo fix: give the test a fixed clock instead of the real one (README, \"Tests and the "
                "calendar\"). Until then any change that fails another test still stops the build.\n")
    else:
        text = ("These engine tests pass today and fail with the clock moved forward" + seen + ". From the date shown, "
                "each would fail in the Data pipeline with no change to the code.\n\n" + listed +
                "\nTo fix: give the test a fixed clock instead of the real one (README, \"Tests and the "
                "calendar\"). To see one fail: `python .github/scripts/clock_check.py --at DATE --only TEST`.\n")
    return text + "\nThis issue is kept by `.github/scripts/test_gate.py` and closes itself when the list is empty.\n\n" \
        + MARK % json.dumps(items, sort_keys=True)


def alert(kind, items, call, note="", run_url="", dry=False, log=print):
    """Keep the one open issue titled TITLES[kind] in step with ``items``: open it, rewrite it when the list
    changed (with a comment), close it when the list is empty. ``call(method, path, body)`` is the API for the
    repository's issues. Returns what it did: opened, updated, closed, unchanged or none."""
    title = TITLES[kind]
    found = [i for i in call("GET", "?state=open&per_page=100", None)
             if i.get("title") == title and "pull_request" not in i]
    issue = found[0] if found else None
    if not items:
        if not issue:
            return "none"
        log(f"closing issue #{issue['number']}")
        if not dry:
            call("POST", f"/{issue['number']}/comments",
                 {"body": "The engine tests pass" + (" on every coming date checked" if kind == "clock" else " again")
                  + (f" ([run]({run_url}))." if run_url else ".")})
            call("PATCH", f"/{issue['number']}", {"state": "closed"})
        return "closed"
    text = body(kind, items, note, run_url)
    if not issue:
        log(f"opening an issue: {title}\n{text}")
        if not dry:
            call("POST", "", {"title": title, "body": text})
        return "opened"
    if MARK % json.dumps(items, sort_keys=True) in str(issue.get("body") or ""):
        return "unchanged"
    log(f"updating issue #{issue['number']}\n{text}")
    if not dry:
        call("PATCH", f"/{issue['number']}", {"body": text})
        call("POST", f"/{issue['number']}/comments", {"body": "The list of tests changed; see above."})
    return "updated"


def issues_api(repo, token):
    def call(method, path, payload):
        req = urllib.request.Request(f"{API}/repos/{repo}/issues{path}", method=method,
                                     data=json.dumps(payload).encode() if payload is not None else None,
                                     headers={"Authorization": f"Bearer {token}", "User-Agent": "realist-test-gate",
                                              "Accept": "application/vnd.github+json"})
        with urllib.request.urlopen(req, timeout=30) as res:
            raw = res.read()
        return json.loads(raw) if raw else {}
    return call


def main(argv):
    if len(argv) >= 2 and argv[0] == "run":
        return run(argv[1])
    if argv and argv[0] == "alert":
        env = os.environ
        items = json.loads(env.get("ITEMS") or "[]")
        if env.get("KIND") not in TITLES or not isinstance(items, list):
            print("::error::alert: KIND or ITEMS not understood")
            return 1
        did = alert(env["KIND"], items, issues_api(env["GITHUB_REPOSITORY"], env["GITHUB_TOKEN"]),
                    env.get("NOTE", ""), env.get("RUN_URL", ""), dry="--dry-run" in argv)
        print(f"issue: {did}" + (" (dry run: nothing was written)" if "--dry-run" in argv else ""))
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
