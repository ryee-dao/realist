"""One log vocabulary for every job: one line shape, fixed components, fixed failure kinds and reason codes.

    [component] place site stage OUTCOME kind/reason key=value ...
    [harvest.sale] philadelphia movoto search REFUSED refused/http_403 pages=1 until=2026-12-09T12:23Z

Every field has a fixed place; a field that does not apply is "-". OUTCOME is one of OUTCOMES. kind/reason is "-" on
a plain OK line. The key=value pairs are counts, durations and dates only, plus a few short details an exception
carries that are ours and never private (`facts`: the module a failed import missed, an OS error's errno name).

The logs are public (a public repository's workflow logs and step summaries), so a line never holds a listing or
photo link, a URL path, an address, description or page text, or an exception's message (which can quote a link):
`classify` turns an exception into (kind, reason) and only those codes, and the exception's class name for our own
faults, are written. Every field and value is checked against a narrow token shape (TOKEN); anything else is replaced
by "?". Rental sites are named by the rental watch's code (listing_watch.Watch.code), never by name: the caller passes
the code as `site`.

Not verbose: `event` does not print at once. Identical events (same component, place, site, stage, outcome, kind and
reason) are folded into one line, their numbers added and `x=N` counting failures; `flush` prints the folded lines
(each job flushes at its natural boundaries: a place, a stage, the end of the run). Successes are counted the same
way, so a stage that read 30 pages prints one OK line with pages=30. REALIST_LOG_DETAIL=1 also prints per-item lines
(`detail`), at once and unfolded; off by default.

End of a run (`summary`, also at exit once `begin` was called): a markdown table per component to
$GITHUB_STEP_SUMMARY, and run-report.json (REALIST_RUN_REPORT, or $RUNNER_TEMP/run-report.json in GitHub Actions):
component -> place -> site -> {events: {"stage OUTCOME": n}, failures: {"kind/reason": n}, counts, until}. Several
jobs of one workflow job add to the same file; the workflow uploads it as a short-lived artifact so a person or an
AI can read one small file instead of the whole log.
"""
import atexit
import errno
import json
import os
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

COMPONENTS = ("harvest.sale", "harvest.sold", "harvest.rent", "backfill", "photos.fetch", "photos.analyse", "summary",
              "station", "repair", "publish")
OUTCOMES = ("OK", "PARTIAL", "SKIPPED", "REFUSED", "FAILED")
# kind -> its reason codes. `internal` takes the exception's class name. `limit` is not a failure: our own budget,
# cap or schedule left something for later.
KINDS = {
    "refused": ("http_403", "http_429", "captcha", "robots_disallow", "robots_unreadable", "crawl_delay", "cooling_down",
                "soft_block"),
    "server": ("http_5xx", "timeout", "no_answer", "other_http"),
    "navigation": ("redirect", "gone", "browser_launch", "browser_page", "element_missing", "script_only"),
    "parse": ("missing_payload", "missing_field", "zero_rows", "out_of_window", "bad_payload", "not_image", "too_large",
              "empty_page"),
    "ai": ("cli_error", "usage_limit", "timeout", "unreadable_answer", "no_structured_answer", "unavailable"),
    "data": ("guard", "validation", "bad_url", "no_photos"),
    "internal": (),
    "limit": ("budget", "cap", "time_limit", "not_reached", "paused", "station"),
}
WORDS = {   # plain words for summaries and pull request text
    "http_403": "the site answered 403 (forbidden)", "http_429": "the site answered 429 (too many requests)",
    "captcha": "a bot check or captcha page", "robots_disallow": "robots.txt disallows it",
    "robots_unreadable": "robots.txt could not be read", "crawl_delay": "robots.txt asks for too long a delay",
    "cooling_down": "resting after an earlier refusal",
    "soft_block": "an empty page the site gave as a refusal (bot check, challenge, or the front page empty too)",
    "http_5xx": "a server error (5xx)", "timeout": "timed out",
    "no_answer": "no answer (network)", "other_http": "another HTTP error", "redirect": "the page redirects",
    "gone": "the page or photo is gone (404/410)", "browser_launch": "the browser did not start",
    "browser_page": "the browser page failed or closed", "element_missing": "a page element never appeared",
    "script_only": "the page is now a script-only shell (it needs the browser)",
    "empty_page": "an empty page whose cause is unclear",
    "missing_payload": "the page's data block is missing", "missing_field": "a field the reader expects is gone",
    "zero_rows": "no listings on the page", "out_of_window": "no listings in the date window",
    "bad_payload": "the page's data no longer parses", "not_image": "not an image", "too_large": "too large",
    "cli_error": "the AI command failed", "usage_limit": "the AI usage limit", "unreadable_answer": "an unreadable answer",
    "no_structured_answer": "no structured answer", "unavailable": "the AI command is unavailable",
    "guard": "a publish guard check failed", "validation": "a check on the result failed",
    "bad_url": "not a public https link", "no_photos": "no photo could be loaded", "budget": "the run's budget",
    "cap": "a per-site or per-host cap", "time_limit": "the run's time limit", "not_reached": "not reached this run",
    "paused": "paused", "station": "read by another station",
}
TOKEN = re.compile(r"[A-Za-z0-9_.:+-]{1,64}")
DETAIL_ENV, REPORT_ENV, QUIET_ENV = "REALIST_LOG_DETAIL", "REALIST_RUN_REPORT", "REALIST_LOG_QUIET"
MAX_TABLE_ROWS = 80

# ---- classification: the one definition of "a refusal" and "a break" ------------------------------------------------

# Text rules, for exceptions and for stored error text (a harvest-state lastError). A refusal is never worked around.
REFUSAL_TEXT = re.compile(
    r"\bHTTP (?:403|429)\b|\b(?:403|429)\b|forbidden|too many requests|bot[- ]?check|captcha|challenge|"
    r"empty http 202|\b202\b|robots\.txt|robots|crawl-?delay|between requests|access denied|(?<!connection )refus|blocked|"
    r"empty page|near-empty|empty response|pardon our interruption|are you a robot|just a moment|"
    r"attention required|verify you are human|rate.?limit", re.I)
NETWORK_TEXT = re.compile(
    r"timed? ?out|timeout|connection (?:reset|refused|aborted|closed)|remote end closed|name or service not known|"
    r"temporary failure in name resolution|getaddrinfo|ssl|certificate|\bHTTP 5\d\d\b|\b50[0234]\b|"
    r"network is unreachable|no route to host|browser has been closed|target closed|net::err", re.I)
AI_TEXT = re.compile(r"claude -p|codex exec|no structured output|usage limit", re.I)


def _refusal_reason(text):
    low = text.lower()
    if "robots" in low or "crawl" in low or "between requests" in low:
        if "crawl" in low or "between requests" in low:
            return "crawl_delay"
        return "robots_unreadable" if re.search(r"unreadable|not usable|not served|web page", low) else "robots_disallow"
    if re.search(r"\b429\b|too many requests|rate.?limit", low):
        return "http_429"
    if re.search(r"\b403\b|forbidden|access denied", low):
        return "http_403"
    return "captcha"


def _network_reason(text):
    low = text.lower()
    if re.search(r"browser has been closed|target closed", low):
        return "navigation", "browser_page"
    if re.search(r"timed? ?out|timeout", low):
        return "server", "timeout"
    if re.search(r"\bHTTP 5\d\d\b|\b50[0234]\b", text):
        return "server", "http_5xx"
    return "server", "no_answer"


def _ai_reason(text):
    low = text.lower()
    if "usage limit" in low:
        return "ai", "usage_limit"
    if "no structured output" in low:
        return "ai", "no_structured_answer"
    if re.search(r"timed? ?out", low):
        return "ai", "timeout"
    return "ai", "cli_error"


def _text_rules(text):
    """(kind, reason) from words, or None. Order: the AI command's own words, a refusal, a network fault, the rest."""
    if AI_TEXT.search(text):
        return _ai_reason(text)
    if REFUSAL_TEXT.search(text):
        return "refused", _refusal_reason(text)
    if NETWORK_TEXT.search(text):
        return _network_reason(text)
    low = text.lower()
    rules = ((r"no listings dated|date window|in the last \d+ days", ("parse", "out_of_window")),
             (r"no listings|zero rows|no rows|missing .*listings", ("parse", "zero_rows")),
             (r"missing published page data|missing .*payload|page data", ("parse", "missing_payload")),
             (r"no photos could be downloaded", ("data", "no_photos")),
             (r"redirect", ("navigation", "redirect")),
             (r"executable doesn't exist|browsertype\.launch|failed to launch", ("navigation", "browser_launch")),
             (r"waiting for (?:locator|selector)|element", ("navigation", "element_missing")),
             (r"browser read failed|browser api call failed|navigation response", ("navigation", "browser_page")),
             (r"size limit|too large", ("parse", "too_large")),
             (r"not an image|image format|unsupported image", ("parse", "not_image")),
             (r"not https|not a url|public address|local name|https urls", ("data", "bad_url")),
             (r"\bmissing\b", ("parse", "missing_field")),
             (r"json|expecting value|decode", ("parse", "bad_payload")),
             (r"\bhttp (?:error )?(?:4\d\d)\b", ("server", "other_http")))
    for pattern, verdict in rules:
        if re.search(pattern, low):
            return verdict
    return None


def _names(exc):
    return {c.__name__ for c in type(exc).__mro__}


def classify(error, ai=False):
    """(kind, reason) for an exception or a stored error text; None for None. `ai`: an unknown ValueError is the AI's
    answer failing our checks (ai/unreadable_answer) rather than a page that no longer parses."""
    if error is None:
        return None
    if not isinstance(error, BaseException):
        text = str(error)
        return _text_rules(text) or (("ai", "unreadable_answer") if ai else ("parse", "bad_payload"))
    names = _names(error)
    code = getattr(error, "code", None)
    if "Blocked" in names:
        return "refused", {403: "http_403", 429: "http_429"}.get(code, "captcha")
    if "CrawlDelayTooLong" in names:
        return "refused", "crawl_delay"
    if "UsageLimit" in names:
        return "ai", "usage_limit"
    if "BackendUnavailable" in names:
        return "ai", "unavailable"
    if "HTTPError" in names and isinstance(code, int):
        if code in (403, 429):
            return "refused", f"http_{code}"
        if code in (404, 410):
            return "navigation", "gone"
        return "server", "http_5xx" if 500 <= code < 600 else "other_http"
    if "TimeoutExpired" in names:
        return ("ai" if ai else "server"), "timeout"
    if "TimeoutError" in names or "timeout" in names:   # a browser's wait for an element is a page-shape problem
        return ("navigation", "element_missing") if re.search(r"waiting for", str(error), re.I) else ("server", "timeout")
    if "JSONDecodeError" in names:
        return "parse", "bad_payload"
    if "UnsafeURL" in names:
        return "data", "bad_url"
    if "NotSameHome" in names:
        return "navigation", "gone"
    if names & {"KeyError", "IndexError", "TypeError", "AttributeError"}:
        return "parse", "missing_field"
    found = _text_rules(str(error))
    if found:
        return found
    if names & {"OSError", "HTTPException", "ConnectionError"}:
        return "server", "no_answer"
    if "ValueError" in names:
        return ("ai", "unreadable_answer") if ai else ("parse", "bad_payload")
    return "internal", type(error).__name__


# A short detail some exceptions carry that is ours, not a page's, and never private: the module an import missed
# (ModuleNotFoundError/ImportError: `module=patchright`) and an OS error's symbolic errno (`errno=ENOSPC`; not for an
# HTTP error, whose status the reason code already gives). Each is checked against a strict shape; anything else is
# left out. Never the exception's text, and no KeyError key (it can come from a page's own data).
MODULE_NAME = re.compile(r"[A-Za-z0-9_.]{1,60}")


def facts(error):
    """{field: value} of the safe details above for an exception (empty for anything else)."""
    if not isinstance(error, BaseException):
        return {}
    names, out = _names(error), {}
    if "ImportError" in names:
        name = getattr(error, "name", None)
        if isinstance(name, str) and MODULE_NAME.fullmatch(name):
            out["module"] = name
    if isinstance(error, OSError) and "HTTPError" not in names and isinstance(error.errno, int) \
            and error.errno in errno.errorcode:
        out["errno"] = errno.errorcode[error.errno]
    return out


def is_refusal(error):
    """True when the site (or its robots.txt) declined: back off, never repair, never work around it."""
    found = classify(error)
    return bool(found) and found[0] == "refused"


def is_transient(error):
    """True for a network or server fault (a reader fix cannot help): server errors, timeouts, no answer, a browser
    that closed. For stored text exactly NETWORK_TEXT."""
    if error is None:
        return False
    if not isinstance(error, BaseException):
        return bool(NETWORK_TEXT.search(str(error)))
    kind, reason = classify(error)
    return kind == "server" or reason == "browser_page"


def code(kind, reason):
    return f"{kind}/{reason}" if kind else "-"


def words(reason):
    return WORDS.get(reason, str(reason).replace("_", " "))


# ---- the log --------------------------------------------------------------------------------------------------------

def _unit_test_run():
    """True in a unit-test process (python -m unittest, pytest): there the jobs' lines are only test fixtures, and in
    a workflow's log they would read as real events and real annotations (REALIST_LOG_QUIET=1/0 decides instead)."""
    chosen = os.environ.get(QUIET_ENV, "")
    if chosen in ("0", "1"):
        return chosen == "1"
    spec = getattr(sys.modules.get("__main__"), "__spec__", None)
    return (getattr(spec, "name", None) or "").split(".")[0] in ("unittest", "pytest")


# Lines for the job's log (the run log's own and `say`'s) are muted in a unit-test run while standard output is the
# process's own: a test that captures them (contextlib.redirect_stdout, or a RunLog with its own `out`) still gets them.
QUIET = _unit_test_run()


def muted(out=None):
    return out is None and QUIET and sys.stdout is sys.__stdout__


def say(text):
    """Print one line for the job's log (a GitHub annotation, a guard's finding): as print, but muted in unit tests
    (QUIET) unless the test captures standard output."""
    if not muted():
        print(text, flush=True)


def _token(value):
    if value is None or value == "":
        return "-"
    text = str(value)
    return text if TOKEN.fullmatch(text) else "?"


def _value(key, value):
    """A count, duration or date; anything else becomes "?" (never free text)."""
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return round(value, 2) if isinstance(value, float) else value
    if isinstance(value, datetime):
        value = value.astimezone(timezone.utc).isoformat()
    text = str(value)
    if re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:Z|[+-]\d\d:\d\d)?", text):
        try:   # dates to the minute, in UTC (a date with another offset is converted, not relabelled)
            at = datetime.fromisoformat(text.replace("Z", "+00:00"))
            if at.tzinfo is not None:
                text = at.astimezone(timezone.utc).isoformat()
        except ValueError:
            pass
        return text[:16] + "Z"
    return text if TOKEN.fullmatch(text) else "?"


def _fmt(v):
    return f"{v:g}" if isinstance(v, float) else str(v)


class RunLog:
    def __init__(self, out=None, env=None):
        self.out = out
        self.env = os.environ if env is None else env
        self.pending = {}   # key -> {"n", "counts"} since the last flush
        self.totals = {}    # key -> {"n", "counts"} since the last summary
        self.place = None
        self.begun = False

    # -- events
    def _key(self, component, outcome, kind, reason, place, site, stage):
        if component not in COMPONENTS:
            raise ValueError(f"unknown component {component!r}")
        if outcome is None:
            outcome = "OK" if not kind else "REFUSED" if kind == "refused" else "SKIPPED" if kind == "limit" else "FAILED"
        if outcome not in OUTCOMES:
            raise ValueError(f"unknown outcome {outcome!r}")
        if kind is not None and kind not in KINDS:
            raise ValueError(f"unknown kind {kind!r}")
        if kind and kind != "internal" and reason not in KINDS[kind]:
            raise ValueError(f"unknown reason {reason!r} for {kind}")
        place = place if place is not None else self.place
        return (component, _token(place), _token(site), _token(stage), outcome,
                f"{kind}/{_token(reason)}" if kind else "-")

    def event(self, component, outcome=None, kind=None, reason=None, place=None, site=None, stage=None, error=None,
              warn=False, quiet=False, ai=False, **counts):
        """Count one event. `error` (an exception or stored text) fills kind/reason through `classify` (`ai`: an AI
        pass's error) unless they are given, and adds the exception's safe details (`facts`: e.g. module=patchright).
        `warn`: the line is also a warning annotation in GitHub Actions. `quiet`: counted for the summary and the run
        report but not printed (a job whose own summary line already says it)."""
        if error is not None and kind is None:
            kind, reason = classify(error, ai)
        counts = {**facts(error), **counts}
        key = self._key(component, outcome, kind, reason, place, site, stage)
        for bucket in ((self.totals,) if quiet else (self.pending, self.totals)):
            entry = bucket.setdefault(key, {"n": 0, "counts": {}})
            entry["n"] += 1
            entry["warn"] = entry.get("warn") or warn
            for k, v in counts.items():
                if v is None or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,30}", k):
                    continue
                v = _value(k, v)
                old = entry["counts"].get(k)
                if isinstance(v, (int, float)) and isinstance(old, (int, float)):
                    entry["counts"][k] = old + v
                elif isinstance(v, str) and isinstance(old, str):
                    entry["counts"][k] = max(old, v)   # dates: the latest
                else:
                    entry["counts"][k] = v
        return key

    def line(self, key, entry):
        component, place, site, stage, outcome, kc = key
        parts = [f"[{component}]", place, site, stage, outcome, kc]
        parts += [f"{k}={_fmt(v)}" for k, v in entry["counts"].items()]
        if entry["n"] > 1 and outcome != "OK":
            parts.append(f"x={entry['n']}")
        prefix = "::warning::" if entry.get("warn") and self.env.get("GITHUB_ACTIONS") else ""
        return prefix + " ".join(parts)

    def _print(self, text):
        if not muted(self.out):
            print(text, file=self.out or sys.stdout, flush=True)

    def flush(self):
        """Print the folded lines counted since the last flush, in the order first seen."""
        for key, entry in self.pending.items():
            self._print(self.line(key, entry))
        self.pending = {}

    def text(self, component, outcome=None, kind=None, reason=None, place=None, site=None, stage=None, **counts):
        """One line in the shape, not counted and not printed (for a job that writes its own log file)."""
        key = self._key(component, outcome, kind, reason, place, site, stage)
        return self.line(key, {"n": 1, "counts": {k: _value(k, v) for k, v in counts.items() if v is not None}})

    def detail(self, component, outcome=None, kind=None, reason=None, place=None, site=None, stage=None, error=None,
               ai=False, **counts):
        """A per-item line, printed at once, only with REALIST_LOG_DETAIL=1; never counted."""
        if self.env.get(DETAIL_ENV, "") not in ("1", "true", "yes"):
            return
        if error is not None and kind is None:
            kind, reason = classify(error, ai)
        counts = {**facts(error), **counts}
        key = self._key(component, outcome, kind, reason, place, site, stage)
        entry = {"n": 1, "counts": {k: _value(k, v) for k, v in counts.items() if v is not None}}
        self._print(self.line(key, entry))

    # -- end of run
    def begin(self):
        """Called by a job's entry point: its end-of-run summary is written, at exit too."""
        if not self.begun:
            self.begun = True
            atexit.register(self.summary)

    def report_path(self):
        path = self.env.get(REPORT_ENV)
        if path:
            return Path(path)
        if self.env.get("GITHUB_ACTIONS") and self.env.get("RUNNER_TEMP"):
            return Path(self.env["RUNNER_TEMP"]) / "run-report.json"
        return None

    def report(self, totals=None):
        """component -> place -> site -> {events, failures, counts, until} from `totals` (default: this run's)."""
        doc = {}
        for (component, place, site, stage, outcome, kc), entry in (totals or self.totals).items():
            slot = doc.setdefault(component, {}).setdefault(place, {}).setdefault(site, {})
            events = slot.setdefault("events", {})
            events[f"{stage} {outcome}"] = events.get(f"{stage} {outcome}", 0) + entry["n"]
            if kc != "-":
                failures = slot.setdefault("failures", {})
                failures[kc] = failures.get(kc, 0) + entry["n"]
            for k, v in entry["counts"].items():
                if k == "until" and isinstance(v, str):
                    slot["until"] = max(slot.get("until") or "", v)
                elif isinstance(v, (int, float)):
                    counts = slot.setdefault("counts", {})
                    counts[k] = counts.get(k, 0) + v
        return doc

    def markdown(self):
        rows = []
        by_component = {}
        for key, entry in self.totals.items():
            by_component.setdefault(key[0], []).append((key, entry))
        for component in COMPONENTS:
            entries = by_component.get(component)
            if not entries:
                continue
            rows += [f"#### {component}", "", "| Place | Site | Stage | Outcome | Kind/reason | Times | Numbers |",
                     "|---|---|---|---|---|---:|---|"]
            for (_, place, site, stage, outcome, kc), entry in entries[:MAX_TABLE_ROWS]:
                numbers = " ".join(f"{k}={_fmt(v)}" for k, v in entry["counts"].items()) or "-"
                rows.append(f"| {place} | {site} | {stage} | {outcome} | {kc} | {entry['n']} | {numbers} |")
            if len(entries) > MAX_TABLE_ROWS:
                rows.append(f"| ... | {len(entries) - MAX_TABLE_ROWS} more rows in run-report.json | | | | | |")
            rows.append("")
        return "\n".join(rows)

    def summary(self):
        """Flush, then (after `begin`) add this run's table to $GITHUB_STEP_SUMMARY and its counts to the run report.
        Returns this run's report. Safe to call more than once: each call writes only what came since the last."""
        self.flush()
        doc = self.report()
        if self.begun and self.totals:
            path = self.env.get("GITHUB_STEP_SUMMARY")
            if path:
                try:
                    with open(path, "a", encoding="utf-8") as f:
                        f.write(self.markdown() + "\n")
                except OSError:
                    pass
            target = self.report_path()
            if target:
                try:
                    write_report(target, doc)
                except OSError:
                    pass
        self.totals = {}
        return doc


def merge(old, new):
    """Add `new` (a report's components) into `old` in place: counts summed, the latest `until` kept."""
    for component, places in new.items():
        for place, sites in places.items():
            for site, slot in sites.items():
                mine = old.setdefault(component, {}).setdefault(place, {}).setdefault(site, {})
                for field in ("events", "failures", "counts"):
                    for k, v in (slot.get(field) or {}).items():
                        mine.setdefault(field, {})[k] = mine.get(field, {}).get(k, 0) + v
                if slot.get("until"):
                    mine["until"] = max(mine.get("until") or "", slot["until"])
    return old


def write_report(path, components):
    path = Path(path)
    try:
        doc = json.loads(path.read_text())
        if not isinstance(doc, dict) or not isinstance(doc.get("components"), dict):
            raise ValueError
    except (OSError, ValueError):
        doc = {"version": 1, "components": {}}
    merge(doc["components"], components)
    doc["updatedAt"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".run-report-")
    with os.fdopen(fd, "w") as f:
        json.dump(doc, f, separators=(",", ":"), sort_keys=True)
    os.replace(tmp, path)


LOG = RunLog()


def event(*args, **kwargs):
    return LOG.event(*args, **kwargs)


def detail(*args, **kwargs):
    return LOG.detail(*args, **kwargs)


def text(*args, **kwargs):
    return LOG.text(*args, **kwargs)


def flush():
    LOG.flush()


def summary():
    return LOG.summary()


def begin():
    LOG.begin()


def set_place(place):
    """The place later events default to (a job working one place at a time)."""
    LOG.place = place
