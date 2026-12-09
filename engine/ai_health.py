"""The AI jobs' health between runs: how many runs in a row their calls failed the same way (counts and codes only).

The photo analysis (engine/listing_analysis.py, component "photos.analyse", one record per place) and the listing
summaries (engine/listing_summary.py, component "summary") note every AI call's outcome here as the run log's code
(engine/runlog.py classify: "ai/cli_error", "internal/KeyError", ...) or "ok". At the end of a run `save` judges the
run and updates `repair-health.json` in the job's analysis store (`--cache-dir`: store/listing-analysis on the data
branch, which persists between the hourly runs and which the reader repair job reads):

  failing    at least MIN_CALLS calls and FAILING_SHARE (80%) of them failed with one code, or every call failed with
             one code: with a non-temporary code the record's streak grows by one (a new code starts a new streak at 1)
  temporary  the same, with a temporary code (a usage limit, a timeout, the command unavailable): nothing changes, the
             next hourly run resumes on its own (never a repair candidate)
  healthy    anything else with at least one answered call: the record is removed (the streak resets)
  nothing    no AI call this run (nothing waiting, a budget stop before any call): nothing changes

Only AI calls count: a photo that could not be loaded, an image server's refusal or a budget stop is not one. Our own
exception (`internal/<class>`) is counted with where it happened: "answers" when the traceback passes through
engine/ai_answers.py (the code a repair may change), else "elsewhere". The reader repair job's candidate rule
(engine/repair/candidates.py ai_records) reads the record: CANDIDATE_RUNS (3) failing runs in a row.

The file is written atomically, holds component and place names, codes, counts and dates only (it goes to the public
data branch), and is written only when a record changes. A damaged file starts fresh.
"""
import json
import os
import tempfile
import traceback
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from . import runlog

FILE = "repair-health.json"
COMPONENTS = ("photos.analyse", "summary")
MIN_CALLS = 3
FAILING_SHARE = 0.8
CANDIDATE_RUNS = 3
COUNTED_KINDS = ("ai", "internal", "parse")     # an answer's own problems; data/server/refused/limit are not AI calls
TEMPORARY = ("ai/usage_limit", "ai/timeout", "ai/unavailable")


def is_temporary(code):
    """A failure that heals on its own (the next run resumes): never a repair candidate."""
    return code in TEMPORARY or str(code).split("/")[0] not in COUNTED_KINDS


def key_of(component, place=None):
    if component not in COMPONENTS:
        raise ValueError(f"unknown component {component!r}")
    return f"{component}:{place or '-'}"


def where_of(exc):
    """'answers' when our own exception passed through engine/ai_answers.py, else 'elsewhere'."""
    frames = traceback.extract_tb(exc.__traceback__) if exc is not None and exc.__traceback__ else []
    return "answers" if any(f.filename.replace("\\", "/").endswith("engine/ai_answers.py") for f in frames) else "elsewhere"


def judge(calls):
    """(verdict, code, failed) for one run's Counter of codes ("ok" or "kind/reason")."""
    total = sum(calls.values())
    if not total:
        return "nothing", None, 0
    failures = Counter({c: n for c, n in calls.items() if c != "ok"})
    failed = sum(failures.values())
    if failures:
        code, top = max(sorted(failures.items()), key=lambda kv: kv[1])
        if (total >= MIN_CALLS and top / total >= FAILING_SHARE) or (failed == total and len(failures) == 1):
            return ("temporary" if is_temporary(code) else "failing"), code, failed
    if calls.get("ok"):
        return "healthy", None, failed
    return "nothing", None, failed   # a mix of failures, none predominant, nothing answered: no change


def load(path):
    """The health document ({"version": 1, "components": {key: record}}), fresh when missing or damaged."""
    try:
        doc = json.loads(Path(path).read_text())
        if isinstance(doc, dict) and isinstance(doc.get("components"), dict):
            return doc
    except (OSError, ValueError):
        pass
    return {"version": 1, "components": {}}


def write(path, doc):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".repair-health-")
    with os.fdopen(fd, "w") as f:
        json.dump(doc, f, indent=1, sort_keys=True)
        f.write("\n")
    os.replace(tmp, path)


class Tracker:
    """One run's AI call outcomes, by component and place."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.calls, self.where = {}, {}

    def note(self, component, place=None, found=None, where=None):
        """One AI call: `found` None for an answered call, else (kind, reason). Calls whose kind is not an AI
        answer's (a photo not loaded, a refusal, a budget stop) are not counted."""
        key = key_of(component, place)
        if found and found[0] not in COUNTED_KINDS:
            return
        code = "ok" if not found else runlog.code(*found)
        self.calls.setdefault(key, Counter())[code] += 1
        if found and found[0] == "internal":
            self.where[(key, code)] = where or self.where.get((key, code)) or "elsewhere"

    def note_error(self, component, place, exc):
        """A failed AI call from its exception (the run log's classify, as an AI pass's error)."""
        kind, reason = runlog.classify(exc, ai=True)
        self.note(component, place, (kind, reason), where_of(exc) if kind == "internal" else None)

    def save(self, cache_dir, now=None):
        """Judge this run per component and place and update `<cache_dir>/repair-health.json`. Returns the verdicts
        ({key: verdict}). Never raises: the health record must never fail the job it watches."""
        now = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
        verdicts = {}
        try:
            path = Path(cache_dir) / FILE
            doc = load(path)
            records, changed = doc["components"], False
            for key, calls in sorted(self.calls.items()):
                verdict, code, failed = judge(calls)
                verdicts[key] = verdict
                if verdict == "healthy" and key in records:
                    records.pop(key)
                    changed = True
                elif verdict == "failing":
                    rec = records.get(key) if isinstance(records.get(key), dict) else {}
                    same = rec.get("code") == code
                    streak = rec.get("streak") if type(rec.get("streak")) is int else 0   # a damaged streak counts as none
                    records[key] = {"streak": streak + 1 if same else 1, "code": code,
                                    "since": rec.get("since") if same and rec.get("since") else now, "updatedAt": now,
                                    "calls": sum(calls.values()), "failed": failed,
                                    "where": self.where.get((key, code)) if code.startswith("internal/") else None}
                    changed = True
            if changed:
                write(path, doc)
        except (OSError, ValueError, TypeError):   # a disk fault or a damaged file: the job it watches goes on
            pass
        self.reset()
        return verdicts


TRACKER = Tracker()


def note(component, place=None, found=None, where=None):
    TRACKER.note(component, place, found, where)


def note_error(component, place, exc):
    TRACKER.note_error(component, place, exc)


def save(cache_dir, now=None):
    return TRACKER.save(cache_dir, now)


def reset():
    TRACKER.reset()
