"""Reader repair: the gate. Plain code that judges a drafted patch without trusting what the drafter says about it.

    python -m engine.repair.gate judge --target reader:<folder> --patch P --pages DIR --report R [--repo .]
        every check below, in order; writes the report (counts and fixed words only, never page text)
    python -m engine.repair.gate recheck --target T --patch P --report R
        the privileged PR job's re-check of the vetted patch (static checks only: it never runs patched code)
    python -m engine.repair.gate secrets --patch P [--env NAME ...]
        exit 1 when the patch holds a credential (a known shape, or the value of an environment variable named)
    python -m engine.repair.gate sanity --pages DIR --out FILE
        INSIDE THE SANDBOX ONLY: the patched reader over the saved pages (replayed, no request); rows to FILE
    python -m engine.repair.gate ai-sanity --evidence DIR --out FILE
        INSIDE THE SANDBOX ONLY: the saved failing AI output replayed through the patched answer-reading code and the
        job's own checks, then the publish guard (engine/photo_hold.py check_published); counts to FILE

The gate is never editable by the repair job (PROTECTED; the workflow and the sandbox script too): a job that could
rewrite its own gate would not be safe. Its own process imports nothing from the engine, so judging a patch never
loads patched code; the patched code runs only in `sanity` and in the unit suite, both inside
.github/scripts/repair-sandbox.sh (in the cloud: another user, no network, an empty environment, a copy of the tree).

Order, static first (none of these runs patched code, so a patch cannot game them):
  1. paths      the diff touches only the target's paths (a reader: engine/listing_sources/<folder>/** and
                engine/tests/**; the repair job itself: SELF_EDITABLE; an AI job, ai:photos.analyse or ai:summary:
                AI_EDITABLE and engine/tests/**; the engine tests, "tests": the test modules engine/tests/**.py and
                nothing they test), never PROTECTED; text files only, no symlink, no mode change, no binary
  2. secrets    no credential shapes in the added lines
  3. leak       no run of LEAK_RUN (40) characters of the saved pages' prose or listing links, and no street address
                from them, in the added lines (markup and key names are fine: fixtures must be hand-made)
  4. weakening  existing test files: no test method removed, no assertion removed or changed, no new skip; existing
                non-Python test files untouched; a changed existing test file is named in the PR; no test module
                (new or changed) gains a hook into the runner (load_tests, assignments into unittest, sys, builtins)
  4a. dates     (the engine tests) no added line holds a calendar date the file did not hold before: a test that
                fails because the calendar passed a date in it is given a clock of its own, not a newer date that
                fails again later
  4b. purity    (AI targets) engine/ai_answers.py still parses and stays pure: imports json and re only, no import
                from, no exec/eval/open/getattr-style builtins, no dunder attribute; so a patch there cannot reach the
                prompts, the checks or the publishing rules in the big files
Then, in the sandbox:
  5. suite      python3 -m unittest discover -s engine/tests -q passes
  6. sanity     the patched reader on the saved pages returns at least MIN_ROWS rows (1 for a reader that reads
                listing pages, of which one was saved), MIN_WELL_FORMED of them with a price, an address in the right
                place and (for sale and sold) a date, and MIN_IN_WINDOW of the dated rows inside the harvest's window
                (the repair job itself and the engine tests: the canary run passes; an AI job: the saved failing
                output, replayed through
                the job's own code path with the patch, gives a well-formed record that passes the publish guard;
                no AI call is made)
Results 5 and 6 come from running the patch, so a hostile patch could fake them; 1-4 and the owner's review cannot be.
"""
import argparse
import ast
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from html import unescape
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SANDBOX = ".github/scripts/repair-sandbox.sh"

# Never changed by the job, whatever the target: the gate, the package's import-free __init__, the workflows and
# scripts, the canary's hand-made fixtures and the gate's own tests.
PROTECTED = ("engine/repair/gate.py", "engine/repair/__init__.py", ".github/", "engine/tests/repair_canary/",
             "engine/tests/test_repair_gate.py",
             # the refusal rules of the empty-page investigation, the AI evidence call and the AI health record
             "engine/repair/investigate.py", "engine/repair/evidence.py", "engine/ai_health.py")
# What a repair of the repair job may change (target "self"): the non-gate parts only.
SELF_EDITABLE = ("engine/repair/candidates.py", "engine/repair/fetch.py", "engine/repair/job.py",
                 "engine/tests/test_repair_job.py")
# AI jobs (engine/ai_health.py components): the answer-reading code only; never the big files that hold the prompts,
# the checks and the publishing rules (engine/listing_analysis.py, engine/listing_summary.py).
AI_TARGETS = {"ai:photos.analyse": "photos.analyse", "ai:summary": "summary"}
AI_EDITABLE = ("engine/ai_answers.py",)
# The engine tests themselves (target "tests"): tests that fail though no code changed, named by the Data pipeline's
# record (.github/scripts/test_gate.py). Test modules only: never the code they test, never a fixture file.
TESTS_TARGET = "tests"
PURE_IMPORTS = {"json", "re"}
IMPURE_NAMES = {"exec", "eval", "compile", "__import__", "open", "globals", "locals", "vars", "setattr", "getattr",
                "delattr", "breakpoint", "input", "memoryview", "__builtins__", "__loader__", "__spec__", "importlib"}
TEST_DIR = "engine/tests/"
FOLDER = re.compile(r"^[a-z][a-z0-9_]{1,40}$")
TEXT_SUFFIXES = (".py", ".json", ".html", ".txt", ".xml", ".csv")
LEAK_RUN = 40
MIN_ROWS, MIN_ROWS_DETAIL = 3, 1
MIN_WELL_FORMED, MIN_IN_WINDOW = 0.8, 0.5
SUITE_TIMEOUT, SANITY_TIMEOUT, CANARY_TIMEOUT = 25 * 60, 5 * 60, 30 * 60
MAX_PATCH_BYTES = 400_000
# ZIP prefixes of each place, for "an address in the right place" (a row without a ZIP needs the state's letters).
CITY_ZIPS = {"philadelphia": ("191",), "nyc": ("100", "101", "102", "103", "104", "110", "111", "112", "113", "114", "116"),
             "chicago": ("606", "607", "608"), "san-francisco": ("940", "941"), "alameda": ("945", "946", "947"),
             "norfolk": ("235",)}
CITY_STATE = {"philadelphia": "PA", "nyc": "NY", "chicago": "IL", "san-francisco": "CA", "alameda": "CA",
              "norfolk": "VA"}
SECRET_SHAPES = re.compile(r"sk-ant-[A-Za-z0-9_\-]{8,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
                           r"|-----BEGIN [A-Z ]*PRIVATE KEY|AKIA[0-9A-Z]{16}|xox[abprs]-[A-Za-z0-9-]{10,}")
ADDRESS = re.compile(r"\b\d{1,6}\s+(?:[NSEW]\.?\s+)?(?:[A-Za-z0-9.'-]+\s+){0,4}?(?:St|Street|Ave|Avenue|Rd|Road|Dr|"
                     r"Drive|Ln|Lane|Blvd|Boulevard|Ct|Court|Pl|Place|Way|Ter|Terrace|Pkwy|Parkway|Sq|Square|Cir|"
                     r"Circle|Hwy|Row|Walk)\b", re.I)
LISTING_LINK = re.compile(r"https?://[^\s]+/[^/?#\s]*\d[^/?#\s]*-[^/?#\s]*")
WORD = re.compile(r"\(?(?:[A-Za-z][A-Za-z']*|[\d$][\d,.$%]*)[.,;:!?)]?")
ROW_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


# ---- the diff --------------------------------------------------------------------------------------------------

class Change:
    """One file in a unified git diff."""

    def __init__(self, path, old_path):
        self.path, self.old_path = path, old_path
        self.status = "modified"
        self.added, self.removed = [], []
        self.binary = False
        self.odd = []          # header lines the gate does not accept (mode changes, symlinks, copies)

    def __repr__(self):
        return f"Change({self.path!r}, {self.status}, +{len(self.added)} -{len(self.removed)})"


def parse_diff(text):
    """[Change] from `git diff` text. Raises ValueError on anything it cannot read safely."""
    changes, cur, in_hunks = [], None, False
    for line in text.split("\n"):
        if line.startswith("diff --git "):
            m = re.fullmatch(r"diff --git a/(\S+) b/(\S+)", line)
            if not m:
                raise ValueError("a file name the gate cannot read (quoted or with spaces)")
            cur, in_hunks = Change(m[2], m[1]), False
            changes.append(cur)
            continue
        if cur is None:
            if line.strip():
                raise ValueError("text before the first file of the diff")
            continue
        if not in_hunks:
            if line.startswith("@@"):
                in_hunks = True
            elif line.startswith("new file mode "):
                cur.status = "added"
                if line.split()[-1] != "100644":
                    cur.odd.append("new file is not a plain file (mode " + line.split()[-1] + ")")
            elif line.startswith("deleted file mode "):
                cur.status = "deleted"
            elif line.startswith(("old mode ", "new mode ")):
                cur.odd.append("file mode change")
            elif line.startswith("rename from ") or line.startswith("rename to "):
                cur.status = "renamed"
                # git apply takes a rename's names from these lines, not from the "diff --git" line the path check
                # reads: they must say the same
                named = line.split(" ", 2)[2]
                if named != (cur.old_path if line.startswith("rename from ") else cur.path):
                    cur.odd.append("rename names differ from the diff header")
            elif line.startswith(("copy from ", "copy to ")):
                cur.odd.append("file copy")
            elif line.startswith(("Binary files ", "GIT binary patch")):
                cur.binary = True
            elif line.startswith("index ") and len(line.split()) == 3 and line.split()[2] != "100644":
                cur.odd.append("not a plain file (mode " + line.split()[2] + ")")   # e.g. an existing symlink changed
            elif line.startswith(("index ", "--- ", "+++ ", "similarity index ", "dissimilarity index ")) or not line:
                pass
            else:
                raise ValueError("an unknown diff header line")
            continue
        if line.startswith("@@"):
            continue
        if line.startswith("+"):
            cur.added.append(line[1:])
        elif line.startswith("-"):
            cur.removed.append(line[1:])
        elif line.startswith((" ", "\\")) or not line:
            pass
        else:
            raise ValueError("an unknown diff line")
    return changes


def target_folder(target):
    """'reader:<folder>' -> folder; 'self', 'tests' or an AI target -> None. ValueError for anything else."""
    if target in ("self", TESTS_TARGET) or target in AI_TARGETS:
        return None
    kind, _, folder = str(target).partition(":")
    if kind != "reader" or not FOLDER.fullmatch(folder):
        raise ValueError(f"unknown repair target {target!r}")
    return folder


def protected(path):
    return any(path == p or (p.endswith("/") and path.startswith(p)) for p in PROTECTED)


def path_allowed(path, target):
    """True when a repair for `target` may create, change or delete `path`."""
    if (not path or path.startswith("/") or "\\" in path or "//" in path or any(part in ("", ".", "..")
                                                                                   for part in path.split("/"))):
        return False
    if protected(path) or "/.git" in "/" + path:
        return False
    if target in AI_TARGETS:
        return path in AI_EDITABLE or (path.startswith(TEST_DIR) and path.endswith(TEXT_SUFFIXES))
    if target == TESTS_TARGET:
        return path.startswith(TEST_DIR) and path.endswith(".py")
    folder = target_folder(target)
    if folder is None:
        return path in SELF_EDITABLE
    if path.startswith(f"engine/listing_sources/{folder}/"):
        return path.endswith(TEXT_SUFFIXES)
    if path.startswith(TEST_DIR):
        return path.endswith(TEXT_SUFFIXES)
    return False


def check_paths(changes, target):
    problems = []
    if not changes:
        return ["the patch changes nothing"]
    for c in changes:
        for path in {c.path, c.old_path}:
            if not path_allowed(path, target):
                problems.append(f"{path}: outside what this repair may change")
        if c.binary:
            problems.append(f"{c.path}: binary change")
        for odd in c.odd:
            problems.append(f"{c.path}: {odd}")
    return sorted(set(problems))


def check_secrets(changes, values=()):
    problems = []
    values = [v for v in values if v and len(v) >= 8]
    for c in changes:
        text = "\n".join(c.added)
        if SECRET_SHAPES.search(text) or any(v in text for v in values):
            problems.append(f"{c.path}: holds something shaped like a credential")
    return problems


# ---- leak check: no publisher text in the patch ------------------------------------------------------------------

def _norm(text):
    return re.sub(r"\s+", " ", unescape(text)).strip().casefold()


def prose(fragment):
    tokens = fragment.split()
    return len(tokens) >= 5 and sum(1 for t in tokens if WORD.fullmatch(t)) / len(tokens) >= 0.6


def page_fragments(raw):
    """Pieces of a saved page that are publisher text: prose (descriptions, remarks), listing links, addresses.
    Markup, class names and JSON keys are not: a fix may need them."""
    pieces = re.split(r'[<>"{}\[\]]|\\"|\\u003[cCeE]|&quot;|&#34;|\\n', raw)
    long_text, addresses = set(), set()
    for piece in pieces:
        flat = re.sub(r"\s+", " ", unescape(piece)).strip()
        if len(flat) >= LEAK_RUN and (prose(flat) or LISTING_LINK.search(flat)):
            long_text.add(flat.casefold())
        for m in ADDRESS.finditer(flat):
            if len(m[0]) >= 8:
                addresses.add(_norm(m[0]))
    return long_text, addresses


def page_windows(pages_dir):
    """(set of LEAK_RUN-character windows of the pages' publisher text, set of addresses)."""
    windows, addresses = set(), set()
    for path in sorted(Path(pages_dir).glob("*")):
        if path.name == "manifest.json" or not path.is_file():
            continue
        text, found = page_fragments(path.read_text(errors="replace"))
        addresses |= found
        for fragment in text:
            windows.update(fragment[i:i + LEAK_RUN] for i in range(len(fragment) - LEAK_RUN + 1))
    return windows, addresses


def _added_views(lines):
    """The added text as the gate compares it: whitespace collapsed and case folded, once as written and once with
    adjacent string literals joined ("abc " "def" -> "abc def")."""
    text = _norm("\n".join(lines))
    joined = re.sub(r"[\"']\s*\+?\s*[\"']", "", text)
    return (text, joined) if joined != text else (text,)


def check_leaks(changes, pages_dir, base_text=""):
    """Problems (file and count only, never the text) when the added lines hold page text not already in the repo."""
    windows, addresses = page_windows(pages_dir)
    base = _norm(base_text)
    problems = []
    for c in changes:
        hits = set()
        for view in _added_views(c.added):
            for i in range(len(view) - LEAK_RUN + 1):
                w = view[i:i + LEAK_RUN]
                if w in windows and w not in base:
                    hits.add(i)
            hits |= {a for a in addresses if a in view and a not in base}
        if hits:
            problems.append(f"{c.path}: holds text copied from the saved pages ({len(hits)} matches)")
    return problems


# ---- test weakening ------------------------------------------------------------------------------------------------

def test_inventory(source):
    """{qualified test name: {"asserts": Counter, "decorators": set, "skips": n}} of one test module."""
    tree = ast.parse(source)
    out = {}

    def scan(fn, qual, extra=()):
        asserts, skips = Counter(), 0
        for node in ast.walk(fn):
            if isinstance(node, ast.Assert):
                asserts[ast.unparse(node)] += 1
            elif isinstance(node, ast.Call):
                name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
                if name.startswith("assert") or name == "fail":
                    asserts[ast.unparse(node)] += 1
                if "skip" in name.lower():
                    skips += 1
        out[qual] = {"asserts": asserts, "skips": skips,
                     "decorators": {ast.unparse(d) for d in fn.decorator_list} | set(extra)}

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
            scan(node, node.name)
        elif isinstance(node, ast.ClassDef):
            class_decorators = {ast.unparse(d) for d in node.decorator_list}
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and (
                        item.name.startswith("test") or item.name in ("setUp", "setUpClass", "tearDown")):
                    scan(item, f"{node.name}.{item.name}", class_decorators)
    return out


def check_weakening(path, base_source, new_source):
    """Problems when a changed existing test module loses a test, an assertion, or gains a skip."""
    try:
        base = test_inventory(base_source)
    except SyntaxError:
        return []   # the base did not parse: nothing to compare (the suite will say more)
    try:
        new = test_inventory(new_source)
    except SyntaxError:
        return [f"{path}: no longer parses"]
    problems = []
    for qual, was in base.items():
        now = new.get(qual)
        if now is None:
            problems.append(f"{path}: removes {qual}")
            continue
        lost = was["asserts"] - now["asserts"]
        if lost:
            problems.append(f"{path}: {qual} loses or changes {sum(lost.values())} assertion(s)")
        if now["skips"] > was["skips"]:
            problems.append(f"{path}: {qual} gains a skip")
        added = now["decorators"] - was["decorators"]
        if any(re.search(r"skip|expectedFailure", d, re.I) for d in added):
            problems.append(f"{path}: {qual} gains a skip decorator")
    return problems


def check_tests(changes, base_file):
    """(problems, names of existing test files changed). base_file(path) -> its base text, or None when new."""
    problems, changed = [], []
    for c in changes:
        for path in {c.path, c.old_path}:
            if not path.startswith(TEST_DIR):
                continue
            base = base_file(path)
            if base is None:
                continue   # a new file: additions only, nothing to weaken
            if c.status in ("deleted", "renamed"):
                problems.append(f"{path}: an existing test file is deleted or renamed")
                continue
            if not path.endswith(".py"):
                problems.append(f"{path}: an existing test fixture is changed (add a new one instead)")
                continue
            if c.removed:
                changed.append(path)
    return problems, sorted(set(changed))


RUNNER_ROOTS = {"unittest", "TestCase", "builtins", "__builtins__", "sys"}


def runner_hooks(source):
    """Counter of the ways a test module can change the test run itself rather than test the code: a load_tests
    hook, or an assignment (or setattr/delattr) into unittest, TestCase, builtins or sys (sys.modules too). A new
    one could make the whole suite pass without running it."""
    found = Counter()
    tree = ast.parse(source)
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "load_tests":
            found["load_tests"] += 1

    def root(node):
        while isinstance(node, (ast.Attribute, ast.Subscript)):
            node = node.value
        return node.id if isinstance(node, ast.Name) else None
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.Delete)):
            targets = node.targets
        elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
            targets = [node.target]
        elif isinstance(node, ast.Call) and getattr(node.func, "id", "") in ("setattr", "delattr") and node.args:
            targets = [ast.Attribute(value=node.args[0], attr="?")]
        else:
            continue
        for t in targets:
            if isinstance(t, (ast.Attribute, ast.Subscript)) and root(t) in RUNNER_ROOTS:
                found[f"changes {root(t)}"] += 1
    return found


def check_existing_tests(changes, base_file, new_file):
    """check_tests plus the method-by-method comparison, plus no new runner hook (runner_hooks) in any added or
    changed test module. new_file(path) -> the patched text."""
    problems, changed = check_tests(changes, base_file)
    for c in changes:
        if c.path.startswith(TEST_DIR) and c.path.endswith(".py") and c.status != "deleted":
            base = base_file(c.path)
            if base is not None and c.status == "modified":
                problems += check_weakening(c.path, base, new_file(c.path) or "")
            try:
                added = runner_hooks(new_file(c.path) or "") - runner_hooks(base or "")
            except SyntaxError:
                continue   # a module that does not parse fails the suite (or check_weakening said so)
            if added:
                problems.append(f"{c.path}: changes how the tests run ({', '.join(sorted(added))})")
    return problems, changed


DATE_TEXT = re.compile(r"(?<!\d)(20\d\d)-(\d\d)-(\d\d)(?!\d)")
DATE_CALL = re.compile(r"\b(?:datetime|date)\(\s*(20\d\d)\s*,\s*(\d{1,2})\s*,\s*(\d{1,2})\b")


def dates_in(text):
    """The calendar dates written in a piece of Python: "2026-11-23", date(2026, 11, 23), datetime(2026, 11, 23, ...)."""
    return {tuple(int(v) for v in m.groups()) for rule in (DATE_TEXT, DATE_CALL) for m in rule.finditer(text)}


def check_dates(changes, base_file):
    """Problems when a changed existing test module gains a calendar date it did not hold (the engine tests target).
    A test that fails because the calendar passed a date in it is repaired by giving it a clock (one of its own
    dates); a newer date would only fail again later."""
    problems = []
    for c in changes:
        base = base_file(c.path) if c.path.startswith(TEST_DIR) else None
        if base is None:
            continue   # a new file: nothing in it can make an existing test pass
        new = sorted(dates_in("\n".join(c.added)) - dates_in(base))
        if new:
            problems.append(f"{c.path}: adds {len(new)} calendar date(s) the file did not hold "
                            f"({', '.join('%04d-%02d-%02d' % d for d in new[:3])}): give the test a clock, not new dates")
    return problems


def check_purity(changes, new_file):
    """Problems when the AI target's editable module stops being pure (see PURE_IMPORTS, IMPURE_NAMES)."""
    problems = []
    for c in changes:
        for path in {c.path, c.old_path}:
            if path not in AI_EDITABLE:
                continue
            if c.status in ("deleted", "renamed"):
                problems.append(f"{path}: deleted or renamed")
                continue
            source = new_file(path)
            try:
                tree = ast.parse(source or "")
            except SyntaxError:
                problems.append(f"{path}: does not parse")
                continue
            modules = {a.asname or a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
            for node in ast.walk(tree):
                # json and re are shared by the whole process: `re.search = ...` here would change every check and
                # the publish guard too, so nothing may be assigned into (or deleted from) an imported module
                targets = (node.targets if isinstance(node, (ast.Assign, ast.Delete)) else
                           [node.target] if isinstance(node, (ast.AugAssign, ast.AnnAssign)) else [])
                for t in targets:
                    while isinstance(t, (ast.Attribute, ast.Subscript)):
                        t = t.value
                        if isinstance(t, ast.Name) and t.id in modules:
                            problems.append(f"{path}: changes the {t.id} module")
                if isinstance(node, ast.Import) and {a.name for a in node.names} - PURE_IMPORTS:
                    problems.append(f"{path}: imports something other than json and re")
                elif isinstance(node, ast.ImportFrom):
                    problems.append(f"{path}: uses 'from ... import'")
                elif isinstance(node, ast.Name) and node.id in IMPURE_NAMES:
                    problems.append(f"{path}: uses {node.id}")
                elif isinstance(node, ast.Attribute) and node.attr.startswith("__"):
                    problems.append(f"{path}: reaches a dunder attribute")
    return sorted(set(problems))


def loosening_hints(changes, folder):
    """Removed reader lines that mention a status, place or price check: not a rejection, a 'look here' for the PR."""
    words = re.compile(r"rent|coming|soon|pending|contingent|status|active|sold|price|city|valid_|PATHS|state", re.I)
    out = []
    for c in changes:
        if folder and c.path.startswith(f"engine/listing_sources/{folder}/"):
            n = sum(1 for line in c.removed if words.search(line))
            if n:
                out.append({"path": c.path, "lines": n})
    return out


# ---- the sandbox ---------------------------------------------------------------------------------------------------

SKIP_DIRS = {".git", "__pycache__", "node_modules", ".home", ".tmp", "_out", "_pages"}


def copy_tree(repo, dest):
    """The checkout's files (tracked and untracked, ignored ones left out; never .git) into `dest`. A copy without
    git (inside the sandbox) is copied whole, less SKIP_DIRS."""
    done = subprocess.run(["git", "-C", str(repo), "ls-files", "-co", "--exclude-standard", "-z"], capture_output=True)
    if done.returncode == 0 and (Path(repo) / ".git").exists():
        listed = done.stdout.decode().split("\0")
    else:
        listed = [p.relative_to(repo).as_posix() for p in Path(repo).rglob("*")
                  if p.is_file() and not SKIP_DIRS & set(p.relative_to(repo).parts)]
    for rel in filter(None, listed):
        src = Path(repo) / rel
        if src.is_symlink() or not src.is_file():
            continue
        target = Path(dest) / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, target)


def run_sandboxed(repo, cmd, timeout, extra=None):
    """Run `cmd` (a list) in a copy of `repo` inside .github/scripts/repair-sandbox.sh. `extra`: {name in the copy:
    source dir} copied in too. Returns (returncode, output text, sandbox level, copy dir) - the caller removes it."""
    work = Path(tempfile.mkdtemp(prefix="repair-sandbox-"))
    tree = work / "tree"
    copy_tree(repo, tree)
    for name, src in (extra or {}).items():
        shutil.copytree(src, tree / name)
    (tree / "_out").mkdir()
    script = ROOT / SANDBOX   # always the gate's own copy, never the patched tree's
    if os.environ.get("REALIST_REPAIR_IN_SANDBOX") == "1":   # already inside one (the canary judging a self-repair)
        # the sandbox's empty environment never carries REQUIRE, so both set means the marker was planted (for
        # example through $GITHUB_ENV) to skip the sandbox: refuse, as when no sandbox is available
        if os.environ.get("REALIST_REPAIR_REQUIRE_SANDBOX") == "1":
            return 97, "repair-sandbox: an 'inside the sandbox' marker where a sandbox is required", "none", work
        full = [*cmd]
        level = "inside"
    else:
        full = ["bash", str(ROOT / SANDBOX), "run", str(tree), str(int(timeout)), "--", *cmd]
        level = None
    if not script.is_file():
        return 99, "sandbox script missing", "none", work
    try:
        done = subprocess.run(full, cwd=tree, capture_output=True, text=True, timeout=timeout + 60,
                              env=None if level == "inside" else {"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                                                                  "REALIST_REPAIR_REQUIRE_SANDBOX":
                                                                      os.environ.get("REALIST_REPAIR_REQUIRE_SANDBOX", "")})
        out = (done.stdout or "") + (done.stderr or "")
        code = done.returncode
    except subprocess.TimeoutExpired:
        out, code = "timed out", 124
    if level is None:
        m = re.search(r"repair-sandbox: level=(\w+)", out)
        level = m[1] if m else "unknown"
    return code, out, level, work


def suite_result(output, code):
    ran = re.findall(r"^Ran (\d+) tests?", output, re.M)
    # unittest's own counts only ("failures=1, errors=2"): the output comes from patched code and the words reach
    # the public step summary
    failed = re.search(r"FAILED \(((?:[a-z_]+=\d+(?:, )?){1,4})\)", output)
    return {"ran": int(ran[-1]) if ran else 0, "ok": code == 0 and bool(ran) and re.search(r"^OK\b", output, re.M) is not None,
            "failures": failed[1] if failed else ("" if code == 0 else f"exit {code}")}


# ---- the sanity read (patched code: inside the sandbox only) ------------------------------------------------------

class NotSaved(ValueError):
    """A page the repair job did not save: the replay never makes a request. Code 404 so a reader skips it."""
    code = 404


def replay_loader(pages_dir, manifest):
    """A loader over the saved pages: the same interface as the harvest's (plain fetch, or the browser session with
    .json when the pages were read with the browser)."""
    from ..listing_sources.pages import Page
    pages, payloads = {}, {}
    for e in manifest.get("entries") or []:
        path = Path(pages_dir) / Path(e["file"]).name
        if e.get("kind") == "json":
            payloads[(e["url"], (e.get("method") or "GET").upper())] = json.loads(path.read_text())
        else:
            pages[e["url"]] = path.read_text(errors="replace")

    class Plain:
        def __call__(self, url):
            if url not in pages:
                raise NotSaved("page not saved")
            return Page(pages[url])

        def wait(self, milliseconds):
            return None

    class Browser(Plain):
        def json(self, url, page_url=None, method="GET", headers=None, body=None):
            key = (url, (method or "GET").upper())
            if key not in payloads:
                raise NotSaved("response not saved")
            return json.loads(json.dumps(payloads[key]))

    return Browser() if manifest.get("transport") == "browser" else Plain()


def resolve_source(site, module=None):
    import importlib
    if module:
        return importlib.import_module(f"engine.listing_sources.{module}")
    from .. import listing_watch, live_listings
    return live_listings.PROVIDERS.get(site) or listing_watch.all_sources()[site]


def _slim(row):
    return {"price": row.get("price"), "address": row.get("address") if isinstance(row.get("address"), str) else None,
            "date": row.get("date"), "zip": row.get("zip"), "url": bool(row.get("url"))}


def sanity(pages_dir):
    """The patched reader over the saved pages, the way the harvest calls it, with no request. Rows slimmed."""
    from datetime import datetime
    pages_dir = Path(pages_dir)
    manifest = json.loads((pages_dir / "manifest.json").read_text())
    kind, site, city = manifest["kind"], manifest["site"], manifest["city"]
    mode = manifest.get("mode") or ("rent" if kind == "rent" else kind)
    now = datetime.fromisoformat(manifest["savedAt"])
    source = resolve_source(site, manifest.get("module"))
    load = replay_loader(pages_dir, manifest)
    out = {"kind": kind, "city": city, "rows": [], "count": 0, "skipped": {}, "error": None,
           "detail": hasattr(source, "detail_links")}
    try:
        if kind in ("for_sale", "sold"):
            from .. import live_listings
            read = live_listings.read_source(source, city, now, load, lambda seconds: None, mode, None)
            rows, out["skipped"] = read["rows"], read.get("skipped") or {}
            if read.get("error") is not None and not rows:
                out["error"] = type(read["error"]).__name__
        else:
            from .. import listing_watch
            seen = []
            with tempfile.TemporaryDirectory() as tmp:
                watch = listing_watch.Watch(tmp, warn=lambda text: None)
                record = watch.record_read

                def keep(*args, **kwargs):
                    seen.append(list(args[6]) if len(args) > 6 else list(kwargs.get("rows") or []))
                    return record(*args, **kwargs)
                watch.record_read = keep
                read = listing_watch.watch_source(watch, site, city, mode, load=load, pause=lambda s: None,
                                                  robots=None, scope="incremental", clock=lambda: now,
                                                  log=lambda text: None, max_pages=1, ignore_cooling=True)
            rows = seen[-1] if seen else []
            if read and read.get("outcome") in ("refused", "failed") and not rows:
                out["error"] = str(read.get("outcome"))
    except Exception as exc:   # the reader's fault on these pages is the answer, not a crash of the gate
        rows, out["error"] = [], type(exc).__name__
    out["count"] = len(rows)
    out["rows"] = [_slim(r) for r in rows[:300] if isinstance(r, dict)]
    return out


def valid_price(value):   # the same rule as listing_sources.pages.valid_price, kept here so the gate imports nothing
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def in_place(row, city):
    zips = CITY_ZIPS.get(city)
    address = row.get("address") or ""
    found = re.findall(r"\b(\d{5})(?:-\d{4})?\b\s*$", address) or ([str(row["zip"])] if row.get("zip") else [])
    if zips and found:
        return found[-1].startswith(zips)
    state = CITY_STATE.get(city)
    return bool(state and re.search(rf"\b{state}\b", address))


def row_ok(row, city, kind):
    if not valid_price(row.get("price")) or not isinstance(row.get("address"), str) or len(row["address"]) < 5:
        return False
    if not in_place(row, city):
        return False
    if kind != "rent" and not (isinstance(row.get("date"), str) and ROW_DATE.fullmatch(row["date"])):
        return False
    return bool(row.get("url"))


def error_name(value):
    """A sanity result's error as the gate repeats it: an error class name, or "other". The result comes from patched
    code and its words reach the public step summary and the PR, so free text never passes."""
    if not value:
        return None
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,60}", value) else "other"


def check_rows(result, city=None, kind=None):
    """(problems, figures) for a sanity result."""
    city, kind = city or result.get("city"), kind or result.get("kind")
    rows, count = result.get("rows") or [], int(result.get("count") or 0)
    need = MIN_ROWS_DETAIL if result.get("detail") else MIN_ROWS
    good = sum(1 for r in rows if row_ok(r, city, kind))
    out_of_window = int((result.get("skipped") or {}).get("date") or 0)
    dated = count + out_of_window
    figures = {"rows": count, "wellFormed": good, "outOfWindow": out_of_window, "needed": need,
               "error": error_name(result.get("error"))}
    problems = []
    if count < need:
        problems.append(f"the reader returned {count} rows on the saved pages (needs {need})")
    elif good < MIN_WELL_FORMED * min(count, len(rows)):
        problems.append(f"only {good} of {min(count, len(rows))} rows have a price, an address in {city} and a date")
    if kind != "rent" and dated and count / dated < MIN_IN_WINDOW:
        problems.append(f"only {count} of {dated} dated rows are inside the harvest window")
    return problems, figures


# ---- the AI replay (patched code: inside the sandbox only) ------------------------------------------------------

def replay_run(evidence_dir, manifest):
    """A stand-in for subprocess.run that answers every call with the saved output (no AI call, no process)."""
    files = {e.get("stream"): Path(evidence_dir) / Path(e["file"]).name for e in manifest.get("entries") or []}
    stdout = files["stdout"].read_text(errors="replace") if "stdout" in files else ""
    stderr = files["stderr"].read_text(errors="replace") if "stderr" in files else ""
    code = manifest.get("returncode") if isinstance(manifest.get("returncode"), int) else 1

    def run(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, code, stdout, stderr)
    return run


def ai_sanity(evidence_dir):
    """The saved failing output through the patched answer-reading code and the job's own checks (validate_tags, or
    the fact and summary checks), then the publish guard over the record as the job would store and publish it."""
    evidence_dir = Path(evidence_dir)
    manifest = json.loads((evidence_dir / "manifest.json").read_text())
    component, given = manifest.get("component"), manifest.get("input") or {}
    out = {"component": component, "records": 0, "wellFormed": 0, "guardProblems": 0, "error": None}
    run = replay_run(evidence_dir, manifest)
    with tempfile.TemporaryDirectory() as tmp:
        site, store = Path(tmp) / "site", Path(tmp) / "store"
        try:
            from .. import photo_hold
            if component == "photos.analyse":
                from .. import listing_analysis as la

                class Replay(la.ClaudeCLI):
                    def available(self):
                        return True
                row, labels = dict(given["row"]), list(given["labels"])
                record = la.analyse_photos(row, Replay(model=la.DEFAULT_MODEL, run=run), len(labels),
                                           loader=lambda url: (b"\x89PNG\r\n\x1a\n", "png"), crop_dir=None,
                                           cropper=None, compare=False, labeller=lambda n: labels[:n])
                out["records"] = 1
                tags = record.get("tags") or {}
                out["wellFormed"] = int((tags.get("condition") or {}).get("value") in la.CONDITIONS
                                        and isinstance(tags.get("photos"), list) and isinstance(tags.get("defects"), list))
                la.scrub_record(record)
                (store).mkdir(parents=True)
                (store / "philadelphia.json").write_text(json.dumps({"results": {row["url"]: record}}))
                crops = site / "philadelphia" / "analysis" / "crops" / "philadelphia"
                crops.mkdir(parents=True)
                compact = la._compact_photo(record, "philadelphia", crops, {}, len(labels), "")
                (site / "philadelphia" / "listing-tags.json").write_text(json.dumps(
                    {"listings": [{"url": row["url"], "photo": compact}]}))
                problems = photo_hold.check_published(site, stores=[store], hold_root=Path(tmp) / "no-hold")
            else:
                from .. import listing_summary as ls

                class Replay(ls.SummaryCLI):
                    def available(self):
                        return True
                labels = list(given["labels"])
                ls.photo_labels = lambda n, rand=None: labels[:n]
                home, text = dict(given["home"]), str(given["text"])
                asker = ls.Asker(Replay(model=ls.MODEL, run=run), 1, None, log=lambda *a: None)
                got = ls.summarise([(home, text)], asker, reask_max=0, log=lambda *a: None)
                entry = got.get(0)
                if entry is not None:
                    out["records"] = 1
                    facts = entry.get("facts")
                    out["wellFormed"] = int(isinstance(facts, list) and all(
                        isinstance(f, dict) and isinstance(f.get("text"), str) and f.get("kind") in ls.KINDS
                        for f in facts) and isinstance(entry.get("summary") or "", str)
                        and bool(facts or entry.get("summary")))
                    rec = {"hash": ls.text_hash(text), "facts": facts or [],
                           **({"summary": entry["summary"]} if entry.get("summary") else {}),
                           "model": ls.MODEL, "promptVersion": ls.PROMPT_VERSION, "url": home.get("url")}
                    ls.save_store(store, "philadelphia", {ls.listing_key(home): rec})
                problems = photo_hold.check_published(stores=[store], hold_root=Path(tmp) / "no-hold")
            out["guardProblems"] = len(problems)
        except Exception as exc:   # the patched code's fault on the saved output is the answer
            out["error"] = type(exc).__name__
    return out


def check_ai(result):
    """(problems, figures) for an AI replay."""
    figures = {"records": int(result.get("records") or 0), "wellFormed": int(result.get("wellFormed") or 0),
               "guardProblems": int(result.get("guardProblems") or 0), "error": error_name(result.get("error"))}
    problems = []
    if figures["error"]:
        problems.append(f"the replay of the saved output failed ({figures['error']})")
    elif figures["records"] < 1:
        problems.append("the replay of the saved output gave no record")
    elif figures["wellFormed"] < figures["records"]:
        problems.append("the replayed record is not well formed")
    if figures["guardProblems"]:
        problems.append(f"the publish guard found {figures['guardProblems']} problem(s) in the replayed record")
    return problems, figures


# ---- judge ---------------------------------------------------------------------------------------------------------

def _git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)


def base_reader(repo, ref):
    def read(path):
        done = _git(repo, "show", f"{ref}:{path}")
        return done.stdout if done.returncode == 0 else None
    return read


def static_checks(changes, target, base_file, new_file, pages_dir=None, secrets=(), repo=ROOT):
    """Steps 1-4. Returns (problems by check, changed tests, loosening hints)."""
    folder = target_folder(target)
    results = {"paths": check_paths(changes, target), "secrets": check_secrets(changes, secrets)}
    if pages_dir is not None:
        base_text = "\n".join(t for t in (base_file(c.path) for c in changes) if t)
        if folder:   # text the reader already holds (its host, its paths) is not a new leak
            reader = Path(repo) / "engine" / "listing_sources" / folder
            base_text += "\n" + "\n".join(base_file(p.relative_to(repo).as_posix()) or ""
                                          for p in sorted(reader.rglob("*.py")) if p.is_file())
        results["leak"] = check_leaks(changes, pages_dir, base_text)
    weak, changed = check_existing_tests(changes, base_file, new_file)
    results["weakening"] = weak
    if target == TESTS_TARGET:
        results["dates"] = check_dates(changes, base_file)
    if target in AI_TARGETS:
        results["purity"] = check_purity(changes, new_file)
    return results, changed, loosening_hints(changes, folder)


def judge(repo, target, patch_path, pages_dir, base_ref="HEAD", canary_cmd=None):
    """The whole gate over the patch applied in `repo`'s working tree (base: `base_ref`). Returns the report."""
    repo = Path(repo).resolve()
    report = {"target": target, "ok": False, "checks": {}, "problems": [], "files": [], "changedTests": [],
              "loosening": [], "suite": None, "sanity": None, "sandbox": None}
    raw = Path(patch_path).read_bytes()
    if len(raw) > MAX_PATCH_BYTES:
        report["problems"].append("the patch is too large to review")
        return report
    text = raw.decode("utf-8", "replace")
    try:
        changes = parse_diff(text)
    except ValueError as exc:
        report["problems"].append(f"the patch could not be read: {exc}")
        return report
    report["files"] = [{"path": c.path, "status": c.status, "added": len(c.added), "removed": len(c.removed)}
                       for c in changes]
    base_file = base_reader(repo, base_ref)

    def new_file(path):
        p = repo / path
        return p.read_text(errors="replace") if p.is_file() else None

    # the working tree must hold exactly this patch (nothing else changed, nothing left out)
    _git(repo, "add", "-A", "-N")
    now_diff = _git(repo, "diff", "--binary", base_ref).stdout
    if now_diff.strip() != text.strip():
        report["problems"].append("the working tree does not match the patch")
        return report
    results, changed, hints = static_checks(changes, target, base_file, new_file,
                                            pages_dir if target not in ("self", TESTS_TARGET) else None, repo=repo)
    report["checks"] = {name: ("pass" if not found else "fail") for name, found in results.items()}
    report["changedTests"], report["loosening"] = changed, hints
    for found in results.values():
        report["problems"] += found
    if report["problems"]:
        return report   # no patched code runs for a patch that failed a static check
    code, out, level, work = run_sandboxed(repo, ["python3", "-m", "unittest", "discover", "-s", "engine/tests", "-q"],
                                           SUITE_TIMEOUT)
    try:
        report["sandbox"] = level
        report["suite"] = suite_result(out, code)
        report["checks"]["suite"] = "pass" if report["suite"]["ok"] else "fail"
        if code == 97 or (os.environ.get("REALIST_REPAIR_REQUIRE_SANDBOX") == "1" and level != "full"):
            report["problems"].append("no sandbox here, and this run requires one: patched code was not run")
            return report
        if not report["suite"]["ok"]:
            report["problems"].append(f"the unit suite failed ({report['suite']['failures'] or 'no result'})")
            return report
    finally:
        shutil.rmtree(work, ignore_errors=True)
    canary = target in ("self", TESTS_TARGET)   # both were picked because the canary fails: it must pass again
    if canary:
        cmd, timeout, extra = canary_cmd or ["python3", "-m", "engine.repair.job", "canary"], CANARY_TIMEOUT, None
    elif target in AI_TARGETS:
        cmd = ["python3", "-m", "engine.repair.gate", "ai-sanity", "--evidence", "_pages", "--out", "_out/sanity.json"]
        timeout, extra = SANITY_TIMEOUT, {"_pages": pages_dir}
    else:
        cmd = ["python3", "-m", "engine.repair.gate", "sanity", "--pages", "_pages", "--out", "_out/sanity.json"]
        timeout, extra = SANITY_TIMEOUT, {"_pages": pages_dir}
    code, out, level, work = run_sandboxed(repo, cmd, timeout, extra)
    try:
        if canary:
            report["sanity"] = {"canary": "pass" if code == 0 else "fail"}
            report["checks"]["sanity"] = report["sanity"]["canary"]
            if code != 0:
                report["problems"].append("the canary still fails with this patch")
        else:
            out_file = work / "tree" / "_out" / "sanity.json"
            try:
                result = json.loads(out_file.read_text()[:5_000_000]) if out_file.is_file() else {}
            except ValueError:
                result = {}
            if not result:
                report["checks"]["sanity"] = "fail"
                report["problems"].append(f"the sanity read did not finish (exit {code})")
            else:
                problems, figures = check_ai(result) if target in AI_TARGETS else check_rows(result)
                report["sanity"] = figures
                report["checks"]["sanity"] = "fail" if problems else "pass"
                report["problems"] += problems
    finally:
        shutil.rmtree(work, ignore_errors=True)
    report["ok"] = not report["problems"]
    return report


def recheck(target, patch_path, report_path, repo="."):
    """The PR job's own look at the vetted patch, from the base tree, without running any of it."""
    repo = Path(repo).resolve()
    problems = []
    raw = Path(patch_path).read_bytes()
    try:
        report = json.loads(Path(report_path).read_text())
        changes = parse_diff(raw.decode("utf-8"))
    except (ValueError, OSError, UnicodeDecodeError) as exc:
        return [f"the patch or its report could not be read ({type(exc).__name__})"]
    if len(raw) > MAX_PATCH_BYTES:
        problems.append("the patch is too large to review")
    if not isinstance(report, dict) or report.get("ok") is not True or report.get("target") != target:
        problems.append("the report does not say this patch passed the gate for this target")
    listed = {f.get("path") for f in report.get("files") or [] if isinstance(f, dict)}
    if listed != {c.path for c in changes}:
        problems.append("the report's files differ from the patch's")

    def base_file(path):
        p = repo / path
        return p.read_text(errors="replace") if p.is_file() else None

    # the patched texts, from the base files and the patch in a scratch folder (the checkout is not touched)
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["git", "init", "-q", tmp], capture_output=True)   # its own root, whatever folder holds it
        for c in changes:
            for path in {c.path, c.old_path}:
                src = repo / path
                if path_allowed(path, target) and src.is_file():
                    (Path(tmp) / path).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(src, Path(tmp) / path)
        applied = subprocess.run(["git", "apply", "-"], cwd=tmp, input=raw, capture_output=True)
        if applied.returncode != 0:
            problems.append("the patch does not apply to the base")

        def new_file(path):
            p = Path(tmp) / path
            return p.read_text(errors="replace") if p.is_file() else None

        results, _, _ = static_checks(changes, target, base_file, new_file, repo=repo)
    for found in results.values():
        problems += found
    return problems


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    j = sub.add_parser("judge")
    j.add_argument("--target", required=True)
    j.add_argument("--patch", required=True, type=Path)
    j.add_argument("--pages", type=Path)
    j.add_argument("--report", required=True, type=Path)
    j.add_argument("--repo", type=Path, default=Path("."))
    j.add_argument("--base", default="HEAD")
    r = sub.add_parser("recheck")
    r.add_argument("--target", required=True)
    r.add_argument("--patch", required=True, type=Path)
    r.add_argument("--report", required=True, type=Path)
    r.add_argument("--repo", type=Path, default=Path("."))
    s = sub.add_parser("secrets")
    s.add_argument("--patch", required=True, type=Path)
    s.add_argument("--env", action="append", default=[])
    sa = sub.add_parser("sanity")
    sa.add_argument("--pages", required=True, type=Path)
    sa.add_argument("--out", required=True, type=Path)
    ai = sub.add_parser("ai-sanity")
    ai.add_argument("--evidence", required=True, type=Path)
    ai.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    if args.cmd == "sanity":
        args.out.write_text(json.dumps(sanity(args.pages)))
        return 0
    if args.cmd == "ai-sanity":
        args.out.write_text(json.dumps(ai_sanity(args.evidence)))
        return 0
    if args.cmd == "secrets":
        try:
            changes = parse_diff(args.patch.read_text())
        except (ValueError, OSError):
            print("secrets: the patch could not be read")
            return 1
        found = check_secrets(changes, [os.environ.get(n, "") for n in args.env])
        for p in found:
            print(f"secrets: {p}")
        return 1 if found else 0
    if args.cmd == "recheck":
        problems = recheck(args.target, args.patch, args.report, args.repo)
        for p in problems:
            print(f"recheck: {p}")
        print("recheck: " + ("FAILED" if problems else "passed"))
        return 1 if problems else 0
    try:
        report = judge(args.repo, args.target, args.patch, args.pages, args.base)
    except Exception as exc:   # fail closed: any fault in the gate is a failed gate
        report = {"target": args.target, "ok": False, "problems": [f"the gate itself failed ({type(exc).__name__})"]}
    args.report.write_text(json.dumps(report, indent=1, sort_keys=True))
    for name, verdict in (report.get("checks") or {}).items():
        print(f"gate: {name}: {verdict}")
    for p in report.get("problems") or []:
        print(f"gate: problem: {p}")
    print(f"gate: {'PASSED' if report.get('ok') else 'FAILED'}")
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
