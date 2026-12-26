"""Reader repair: which site, if any, needs a repair, and the job's memory of its attempts.

Failure records come from every reader kind that keeps one per site:
  for_sale, sold  the harvest's <listings>/<city>/harvest-state.json (sealed Actions cache): slot "<key>" and
                  "<key>:sold", each with failures (consecutive failed runs), lastError, coolUntil, blocks, failingSince
  rent            the rental watch's sources in its vault (data branch, encrypted; opened by watch-vault.sh): slot
                  "watch:<key>:rent" (the same fields) and "host:<key>" (a refusal any reader met at the host)
Not covered (no per-site run-after-run failure record exists): the backfill's gallery and description page reads
(only the last run's counts), the photo hold's image hosts (no reader code to repair: they serve images) and the
local sold-photo downloaders (they do not run in the cloud).

The candidate rule (`verdict`): a site is a candidate when one of its slots has failed CANDIDATE_FAILURES (3) runs in
a row with an error that is not a refusal. Never a candidate: any refusal (HTTP 403/429, a bot check or captcha, an
empty 202, robots.txt disallowing or unreadable, a Crawl-delay too long; an empty page met by the repair's own read
is investigated instead: engine/repair/investigate.py), any active
cool-down of any of its slots, an earlier refusal it has not read well since, a network or server error (a fix cannot
help), a paused site, or a site GitHub's address may not read (engine/station.py repair_station: STANDBY_NEVER, it
refuses GitHub's runners; the repair job runs and fetches there). "A refusal" and "a network or server error" are the
run log's one definition (engine/runlog.py classify: is_refusal, is_transient), the same the harvest's lines use.

Stations (engine/station.py). The home station reads the for-sale sites; GitHub's harvest takes in its per-site records
(failures, last error, cool-downs) for the sites it reads, so the harvest state here shows a failure whichever station
met it, and a cool-down from either station (copied both ways) keeps the site out: the repair's fetch from GitHub's
address happens only for a site resting nowhere.

The AI jobs (`ai_records`, `pick_ai`): the photo analysis and the listing summaries keep a health record between
their hourly runs (engine/ai_health.py). A component is a candidate after ai_health.CANDIDATE_RUNS (3) failing runs in
a row with one lasting code; a temporary code (a usage limit, a timeout, the command unavailable) never is. Same
limits as readers; one target per run overall (job.select keeps the longer streak). `ai_report_only` names breaks the
editable answer code cannot fix: those are only reported ("needs a person").

Names in public text: a site read by the rental watch is named by its rental watch code (`label`, "rent_" and the
watch's code in lower case: engine/listing_watch.py keyed_code), never by its key, in logs, the branch name and the PR
title and text, as the rental watch names it in its own logs. Other sites keep their key.

The memory (`Store`, a small JSON file in its own Actions cache, written atomically): per site, the last attempt, the
breakage it was for (the failing slot's failingSince) and how many attempts that breakage has had; a rest after our
own read was refused. Limits: one site per run, one attempt per site per ATTEMPT_HOURS (24), at most
MAX_ATTEMPTS (3) per breakage (after that only "needs a person"), never while a reader-repair/<site> PR is open. An
attempt counts only once the Claude call starts, so a run that stops earlier (a refusal, a crash, a missing secret)
never uses one up, and a stale marker can never block a site for longer than ATTEMPT_HOURS.
"""
import json
import os
import re
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .. import runlog

CANDIDATE_FAILURES = 3
ATTEMPT_HOURS = 24
MAX_ATTEMPTS = 3
REFUSED_REST_HOURS = 24
KINDS = ("for_sale", "sold", "rent")
BRANCH_PREFIX = "reader-repair/"
SELF = "self"
TESTS = "tests"                  # the engine tests (gate.TESTS_TARGET): its site key, branch reader-repair/tests
TESTS_MAX = 10                   # as many failing tests as the pipeline lets through (test_gate.py OUTSIDE_MAX)
TEST_ID = re.compile(r"test_[a-z0-9_]{1,60}(?:\.[A-Za-z_][A-Za-z0-9_]{0,120}){1,2}")

REFUSAL = runlog.REFUSAL_TEXT    # the run log's words (engine/runlog.py), one definition for every job
NETWORK = runlog.NETWORK_TEXT
_LOCAL_CODES = {}                # rental codes without REALIST_CACHE_KEY (local runs, the canary): A, B, ... by first use


def now_utc():
    return datetime.now(timezone.utc)


def _when(text):
    try:
        when = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def is_refusal(text):
    return runlog.is_refusal(text or "")


def is_network(text):
    return runlog.is_transient(text or "")


def label(site, kind=None):
    """The site's name in public text: a rental site (kind "rent") by the rental watch's code, lower case, as
    "rent_<code>" (the same keyed code the watch logs; without REALIST_CACHE_KEY a letter in order of first use, as
    the watch does locally); any other site by its key."""
    if kind != "rent" or site == SELF:
        return site
    from ..listing_watch import code_name, keyed_code
    code = keyed_code(site)
    if not code:
        code = _LOCAL_CODES.setdefault(site, code_name(len(_LOCAL_CODES)))
    return f"rent_{code.lower()}"


def faces(site, recs):
    """The labels a site's site-wide decisions are logged under: its key for its for-sale and sold records, its
    rental code for its rental records (one decision line each), so a log never ties the two together."""
    return sorted({label(site, r["kind"]) for r in recs}) or [site]


def error_class(text):
    """The last error in fixed words, for logs and the PR (the raw text can hold a link, so it never leaves the job)."""
    text = text or ""
    if is_refusal(text):
        return "refusal"
    if is_network(text):
        return "network or server error"
    rules = (("no listings dated", "no listings found in the harvest window"),
             ("no listings kept", "every listing on the page was left out"),
             ("missing published page data", "the page's data block is missing"),
             (r"missing .*listings", "no listing links found on the page"),
             ("redirected", "the page now redirects"),
             ("size limit", "the page is larger than the reader accepts"),
             (r"json|expecting value|decode", "the page's data no longer parses"),
             (r"keyerror|^'[^']*'$|key", "a field the reader expects is gone"),
             (r"nonetype|attribute", "a part of the page the reader expects is gone"))
    for pattern, words in rules:
        if re.search(pattern, text, re.I):
            return words
    return "the page did not parse"


# ---- records --------------------------------------------------------------------------------------------------------

def record(kind, site, city, rec, host_cool=None):
    """One failure record in the shape the rule reads."""
    rec = rec if isinstance(rec, dict) else {}
    return {"kind": kind, "site": site, "city": city, "failures": int(rec.get("failures") or 0),
            "lastError": str(rec.get("lastError") or ""), "coolUntil": max(str(rec.get("coolUntil") or ""),
                                                                           str(host_cool or "")) or None,
            "blocks": int(rec.get("blocks") or 0), "failingSince": rec.get("failingSince"),
            "lastSuccessAt": rec.get("lastSuccessAt")}


def harvest_records(listings, cities):
    """Records from each place's harvest-state.json. Returns (records, problems: places whose file was unreadable)."""
    out, problems = [], []
    for city in cities:
        path = Path(listings) / city / "harvest-state.json"
        if not path.is_file():
            continue
        try:
            state = json.loads(path.read_text())
            publishers = state.get("publishers") or {}
            if not isinstance(publishers, dict):
                raise ValueError("publishers is not an object")
        except (ValueError, OSError, AttributeError):
            problems.append(f"{city}: harvest state unreadable")
            continue
        for slot, rec in publishers.items():
            key, _, mode = str(slot).partition(":")
            kind = mode or "for_sale"
            if kind in ("for_sale", "sold"):
                out.append(record(kind, key, city, rec))
    return out, problems


def watch_records(sources, city_of):
    """Records from the rental watch's source slots ({slot: record}); `city_of(key)` -> the place it reads."""
    out = []
    hosts = {slot.split(":", 1)[1]: (rec or {}).get("coolUntil") for slot, rec in sources.items()
             if str(slot).startswith("host:") and isinstance(rec, dict)}
    for slot, rec in sources.items():
        parts = str(slot).split(":")
        if len(parts) == 3 and parts[0] == "watch" and parts[2] == "rent":
            city = city_of(parts[1])
            if city:
                out.append(record("rent", parts[1], city, rec, hosts.get(parts[1])))
    return out


def peek_watch_sources(root):
    """{slot: record} from an opened rental watch directory, without replaying it: the newest snapshot's sources, then
    every segment's, the latest `updatedAt` winning. Unreadable files are skipped."""
    import gzip
    root, found = Path(root), {}
    files = sorted((root / "snapshots").glob("*.json.gz"))[-1:] + sorted((root / "segments").glob("*/*.json.gz"))
    for path in files:
        try:
            with gzip.open(path, "rt") as f:
                data = json.load(f)
        except (OSError, ValueError, EOFError):
            continue
        sources = (data.get("state") or {}).get("sources") or data.get("sources") or {}
        for slot, rec in sources.items():
            if isinstance(rec, dict) and str(rec.get("updatedAt") or "") >= str((found.get(slot) or {}).get("updatedAt") or ""):
                found[slot] = rec
    return found


# ---- the rule -------------------------------------------------------------------------------------------------------

def verdict(rec, now, station="github", paused=False, threshold=CANDIDATE_FAILURES):
    """(True, "") for a candidate slot, else (False, why) in plain words."""
    if station != "github":
        return False, f"read by the {station} station"
    if paused:
        return False, "paused"
    cool = _when(rec.get("coolUntil")) if rec.get("coolUntil") else None
    if cool and cool > now:
        return False, "cooling down after a refusal"
    if rec.get("blocks"):
        return False, "refused earlier and not read well since"
    if rec.get("failures", 0) < threshold:
        return False, f"{rec.get('failures', 0)} failed run(s) in a row (needs {threshold})"
    if not rec.get("lastError"):
        return False, "no error recorded"
    if is_refusal(rec["lastError"]):
        return False, "the last error is a refusal"
    if is_network(rec["lastError"]):
        return False, "the last error is a network or server error"
    return True, ""


def breakage_of(rec):
    return f"{rec['kind']}:{rec['city']}:{rec.get('failingSince') or rec.get('lastSuccessAt') or 'unknown'}"


def pick(records, now, store, open_branches, station_of, paused=(), requested=None):
    """(choice or None, decisions). One site at most. `open_branches`: the head branches of open PRs, or None when
    they could not be listed (then nothing is picked: fail closed). `requested`: a site named by hand (the failure
    count is not required, every other rule is). Decisions are (label, why): a rental site is named by its code
    (`label`); the choice carries its "label" too."""
    decisions = []
    if open_branches is None:
        return None, [("*", "open pull requests could not be listed; no repair this run")]
    by_site = {}
    for rec in records:
        by_site.setdefault(rec["site"], []).append(rec)
    if requested and requested not in by_site:
        by_site[requested] = []
    ranked = []
    for site in sorted(by_site):
        if requested and site != requested:
            continue
        recs = by_site[site]
        names = faces(site, recs)

        def every(why):
            decisions.extend((name, why) for name in names)
        station = station_of(site)
        if station != "github":
            every(f"read by the {station} station only (GitHub's address may not read it)")
            continue
        if site in paused:
            every("paused")
            continue
        cooling = [r for r in recs if r.get("coolUntil") and (_when(r["coolUntil"]) or now) > now]
        if cooling:
            every("cooling down after a refusal (some place or mode)")
            continue
        if any(is_refusal(r["lastError"]) or r.get("blocks") for r in recs if r["failures"]):
            every("refused somewhere and not read well since")
            continue
        why = store.blocked(site, now)
        if why:
            every(why)
            continue
        if any(f"{BRANCH_PREFIX}{name}" in open_branches for name in names + [site]):
            every("a repair pull request is already open")
            continue
        good = []
        for r in recs:
            ok, reason = verdict(r, now, threshold=1 if requested else CANDIDATE_FAILURES)
            if ok:
                good.append(r)
            elif r["failures"]:
                decisions.append((label(site, r["kind"]), f"{r['kind']} in {r['city']}: {reason}"))
        if not good and requested and not any(r["failures"] for r in recs):
            every("named by hand, but it has no failed read on record")
            continue
        if not good:
            continue
        best = max(good, key=lambda r: (r["failures"], -KINDS.index(r["kind"]), r["city"]))
        if store.attempts_for(site, breakage_of(best)) >= MAX_ATTEMPTS:
            decisions.append((label(site, best["kind"]), f"{MAX_ATTEMPTS} repairs drafted for this breakage already: "
                                                         "needs a person"))
            continue
        ranked.append({**best, "label": label(site, best["kind"])})
    if not ranked:
        return None, decisions
    choice = max(ranked, key=lambda r: (r["failures"], -KINDS.index(r["kind"]), r["site"]))
    for r in ranked:
        if r is not choice:
            decisions.append((r["label"], "also a candidate; one site per run"))
    decisions.append((choice["label"], f"chosen: {choice['kind']} in {choice['city']}, {choice['failures']} failed runs, "
                                       f"{error_class(choice['lastError'])}"))
    return choice, decisions


# ---- the AI jobs: the photo analysis and the listing summaries ------------------------------------------------------

# component -> (repair target, public name: the branch reader-repair/<name>, the PR and the log)
AI_TARGETS = {"photos.analyse": ("ai:photos.analyse", "ai_photos"), "summary": ("ai:summary", "ai_summary")}


def failing_tests(path):
    """(test ids, the day they began to fail) from the Data pipeline's record of its engine tests
    (build-state/tests.json on the data branch, .github/scripts/test_gate.py): the tests that fail though the code
    did not change, which the pipeline lets through. ([], None) when there is no record, nothing fails that way, or
    anything in it is not of the expected shape (an id is a test module, class and method name, nothing else)."""
    try:
        outside = json.loads(Path(path).read_text()).get("outside")
        tests, since = outside["tests"], str(outside["since"])[:10]
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return [], None
    if (not isinstance(tests, list) or not 0 < len(tests) <= TESTS_MAX or not re.fullmatch(r"\d{4}-\d\d-\d\d", since)
            or not all(isinstance(t, str) and TEST_ID.fullmatch(t) for t in tests)):
        return [], None
    return sorted(set(tests)), since
AI_CODE = re.compile(r"(?:ai|internal|parse)/[A-Za-z][A-Za-z0-9_]{0,63}")


def ai_records(doc):
    """Records from the AI jobs' health document (engine/ai_health.py: `repair-health.json` in the analysis store),
    one per component and place: {"kind": "ai", "site": public name, "component", "place", "failures": runs in a row,
    "code", "where", "since", "calls", "failed"}. Unknown or malformed entries are skipped."""
    out = []
    components = doc.get("components") if isinstance(doc, dict) else None
    for key, rec in sorted(components.items()) if isinstance(components, dict) else []:
        component, _, place = str(key).partition(":")
        if component not in AI_TARGETS or not isinstance(rec, dict):
            continue
        try:
            failures, calls, failed = int(rec.get("streak") or 0), int(rec.get("calls") or 0), int(rec.get("failed") or 0)
        except (TypeError, ValueError):
            continue
        code = str(rec.get("code") or "")
        out.append({"kind": "ai", "site": AI_TARGETS[component][1], "component": component,
                    "place": place if place not in ("", "-") else None, "failures": failures,
                    "code": code if AI_CODE.fullmatch(code) else "", "where": rec.get("where") if rec.get("where") in
                    ("answers", "elsewhere") else None, "since": str(rec.get("since") or ""), "calls": calls,
                    "failed": failed})
    return out


def ai_verdict(rec, threshold=None):
    """(True, "") for an AI candidate, else (False, why). Temporary failures (a usage limit, a timeout, the command
    unavailable) heal on their own and are never candidates, nor is anything without a known code."""
    from .. import ai_health
    threshold = ai_health.CANDIDATE_RUNS if threshold is None else threshold
    if not rec.get("code"):
        return False, "no usable failure code"
    if ai_health.is_temporary(rec["code"]):
        return False, f"a temporary failure ({rec['code']}): the next run resumes on its own"
    if rec["failures"] < threshold:
        return False, f"{rec['failures']} failing run(s) in a row (needs {threshold})"
    return True, ""


def ai_report_only(rec):
    """Why a break cannot be drafted within the code the job may edit (engine/ai_answers.py): then only "needs a
    person", with this diagnosis. None when a draft may help."""
    code = rec.get("code") or ""
    if rec.get("component") == "photos.analyse" and (code == "ai/unreadable_answer" or code.startswith("parse/")):
        return "the answers fail the tag checks (validate_tags in engine/listing_analysis.py, not editable by the job)"
    if code.startswith("internal/") and rec.get("where") != "answers":
        return "our own error outside the answer-reading code (engine/ai_answers.py)"
    return None


def ai_breakage(rec):
    return f"ai:{rec['component']}:{rec['code']}:{rec.get('since') or 'unknown'}"


def pick_ai(records, now, store, open_branches, requested=None):
    """(choice or None, decisions) among the AI components, by the same limits as readers: the 24 h rule, at most
    MAX_ATTEMPTS per breakage, never while its PR is open. `requested`: a public name given by hand (one failing run
    is then enough)."""
    decisions, ranked = [], []
    if open_branches is None:
        return None, [("*", "open pull requests could not be listed; no repair this run")]
    by_site = {}
    for rec in records:
        by_site.setdefault(rec["site"], []).append(rec)
    for site in sorted(by_site):
        if requested and site != requested:
            continue
        recs = by_site[site]
        good = []
        for r in recs:
            ok, why = ai_verdict(r, 1 if requested else None)
            if ok:
                good.append(r)
            elif r["failures"]:
                decisions.append((site, f"{r['component']}{' in ' + r['place'] if r['place'] else ''}: {why}"))
        if not good:
            continue
        why = store.blocked(site, now)
        if why:
            decisions.append((site, why))
            continue
        if f"{BRANCH_PREFIX}{site}" in open_branches:
            decisions.append((site, "a repair pull request is already open"))
            continue
        best = max(good, key=lambda r: (r["failures"], r["calls"], r["place"] or ""))
        if store.attempts_for(site, ai_breakage(best)) >= MAX_ATTEMPTS:
            decisions.append((site, f"{MAX_ATTEMPTS} repairs drafted for this breakage already: needs a person"))
            continue
        ranked.append({**best, "label": site})
    if not ranked:
        return None, decisions
    choice = max(ranked, key=lambda r: (r["failures"], r["site"]))
    for r in ranked:
        if r is not choice:
            decisions.append((r["label"], "also a candidate; one target per run"))
    decisions.append((choice["label"], f"chosen: {choice['component']}, {choice['failures']} failing runs in a row, "
                                       f"{choice['code']}"))
    return choice, decisions


# ---- the job's memory ----------------------------------------------------------------------------------------------

class Store:
    """{"version": 1, "sites": {site: {...}}} in one JSON file, written atomically. A file that cannot be read is
    reported (`damaged`): the job then drafts nothing that run and starts a fresh file, so it cannot loop on it."""

    def __init__(self, path):
        self.path = Path(path)
        self.damaged = False
        self.doc = {"version": 1, "sites": {}}
        if self.path.is_file():
            try:
                doc = json.loads(self.path.read_text())
                if not isinstance(doc, dict) or not isinstance(doc.get("sites"), dict):
                    raise ValueError("not a store")
                self.doc = doc
            except (ValueError, OSError):
                self.damaged = True

    def site(self, site):
        return self.doc["sites"].setdefault(site, {})

    def blocked(self, site, now):
        rec = self.doc["sites"].get(site) or {}
        rest = _when(rec.get("restUntil")) if rec.get("restUntil") else None
        if rest and rest > now:
            return "our own read was refused recently; resting"
        last = _when(rec.get("lastAttemptAt")) if rec.get("lastAttemptAt") else None
        if last and now - last < timedelta(hours=ATTEMPT_HOURS):
            return f"a repair was drafted less than {ATTEMPT_HOURS} h ago"
        return None

    def attempts_for(self, site, breakage):
        rec = self.doc["sites"].get(site) or {}
        return int(rec.get("attempts") or 0) if rec.get("breakage") == breakage else 0

    def note_attempt(self, site, breakage, now):
        rec = self.site(site)
        if rec.get("breakage") != breakage:
            rec["attempts"] = 0
        rec.update(breakage=breakage, attempts=int(rec.get("attempts") or 0) + 1, lastAttemptAt=now.isoformat())
        self.save()

    def note(self, site, now, stage, outcome, rest_hours=None):
        rec = self.site(site)
        rec.update(lastStage=stage, lastOutcome=outcome, updatedAt=now.isoformat())
        if rest_hours:
            rec["restUntil"] = (now + timedelta(hours=rest_hours)).isoformat()
        self.save()

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".store-")
        with os.fdopen(fd, "w") as f:
            json.dump(self.doc, f, indent=1, sort_keys=True)
        os.replace(tmp, self.path)
