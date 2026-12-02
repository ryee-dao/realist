"""Listing source status: one public file saying which listing sources are running, down or paused.

    python -m engine.source_status build --listings harvested-listings [--health rent.json] \
        [--previous <the status file or health file as it stood before, or its URL>] --out listing-sources.json
    python -m engine.source_status check listing-sources.json
    python -m engine.source_status down listing-sources.json|https://site/data/listing-sources.json [--kind rent] [--any]

`build` reads the for-sale harvester's <listings>/<city>/harvest-state.json (for sale, sold and rentals) and, when
given, the rental watcher's public health summary (engine/listing_watch.py `health`), and writes one entry per source
per kind:

  {"code", "kind": "for_sale"|"sold"|"rent", "status": "up"|"down"|"paused",
   "reason": null|"refused"|"failing"|"no recent read", "since", "lastGood", "retryAfter", "new": true|false}

`new` is true for a down entry whose code and kind were not down in the previous status (`--previous`: the file the
live site served before this build, or, for the rental watch, the health file as it stood before the run; a health
file is turned into a status as of its own generatedAt). With no readable previous status (first deploy, a failed
fetch) every down entry is new: it flags once, or once more after a failed fetch, which is acceptable. A source that
recovers and goes down again is new again. Entries that are not down always have `new: false`.

Sources are named only by their opaque code (listing_watch.keyed_code: a keyed hash with REALIST_CACHE_KEY, the same
code the watcher's health files use, so one source has one code everywhere; without the key, local runs only, the
harvest's sources get lower-case letters and are not matched with the health file's upper-case ones). The file is
refused if it would name a source or hold a link (`check`).

A source is DOWN (conservatively, so one bad read is not an outage) when, in any city:
  * harvest: it is cooling down after a refusal, or it was refused and has not read well since ("refused"); or it
    failed ATTENTION_FAILURES (3) times in a row ("failing"; live_listings.attention uses the same threshold);
  * rental watcher: it is cooling down, or its latest read was refused ("refused") or failed outright ("failing"; a
    plain-read failure has already been retried with the browser by then); or it has had no clean read for
    NO_CLEAN_READ_DAYS ("no recent read").
A deliberately paused source (live_listings.PAUSED) is "paused", never down. Sources never tried are left out.

`down` prints one GitHub `::error::` annotation per NEWLY down source (code, kind, since when, why) and exits 1 when
there is one; a source that was already down gets a `::warning::` line (coded, with since when) and does not fail
the run. `--any` restores "fail on any down source" for manual use. An entry without `new` (an older file) counts as
new. It never fails for a file it cannot read (a warning instead): that is not a source outage.
"""
import argparse
import json
import re
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

KINDS = ("for_sale", "sold", "rent")
KIND_WORDS = {"for_sale": "for sale", "sold": "sold", "rent": "rentals"}
STATUSES = ("up", "down", "paused")
REASONS = ("refused", "failing", "no recent read")
# The watcher's health file counts clean days in a 7-day window and warns below MIN_CLEAN_DAYS (4) of them. None in
# that whole window is an outage, not churn: it spans both weekly full sweeps (SWEEP_WEEKDAYS, Monday and Thursday)
# and at least five daily incremental reads, and a sweep that does not count is retried the next day.
NO_CLEAN_READ_DAYS = 7
FIELDS = ("code", "kind", "status", "reason", "since", "lastGood", "retryAfter", "new")
CODE = re.compile(r"^[A-Za-z0-9]{1,8}$")
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:\d{2})$")
ATTEMPTS, WAIT_SECONDS = 4, 20
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _iso(when):
    return when.astimezone(timezone.utc).isoformat(timespec="seconds")


def _when(text):
    try:
        when = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def _norm(text):
    when = _when(text) if text else None
    return _iso(when) if when else None


# ---- per reader ------------------------------------------------------------------------------------------------

def harvest_verdict(record, now):
    """(status, reason, since, lastGood, retryAfter) for one harvest-state.json publisher record."""
    from .live_listings import ATTENTION_FAILURES
    cool = _when(record.get("coolUntil")) if record.get("coolUntil") else None
    cooling = cool is not None and cool > now
    since, good = _norm(record.get("failingSince")), _norm(record.get("lastSuccessAt"))
    if cooling:
        return "down", "refused", since, good, _iso(cool)
    if (record.get("failures") or 0) >= ATTENTION_FAILURES:
        return "down", "failing", since, good, None
    if (record.get("blocks") or 0) > 0:   # refused, cool-down over, not read well since
        return "down", "refused", since, good, None
    return "up", None, None, good, None


def health_verdict(entry, now):
    """The same for one entry of the rental watcher's public health file."""
    cool = _when(entry.get("coolUntil")) if entry.get("coolUntil") else None
    good, last = _norm(entry.get("lastClean")), _norm(entry.get("lastRead"))
    if cool is not None and cool > now:
        return "down", "refused", last, good, _iso(cool)
    if entry.get("lastOutcome") == "refused":
        return "down", "refused", last, good, None
    if entry.get("lastOutcome") == "failed":
        return "down", "failing", last, good, None
    start = _when(entry.get("lastClean") or entry.get("firstRead") or "")
    if start is not None and now - start > timedelta(days=NO_CLEAN_READ_DAYS):
        return "down", "no recent read", _iso(start + timedelta(days=NO_CLEAN_READ_DAYS)), good, None
    return "up", None, None, good, None


def _combine(verdicts):
    """One source in one kind, seen in several cities or by several readers: down if any reader says down."""
    down = [v for v in verdicts if v[0] == "down"]
    goods = [v[3] for v in verdicts if v[3]]
    good = max(goods) if goods else None
    if down:
        reason = min((v[1] for v in down), key=REASONS.index)
        sinces = [v[2] for v in down if v[2]]
        retries = [v[4] for v in down if v[4]]
        return "down", reason, min(sinces) if sinces else None, good, max(retries) if retries else None
    if all(v[0] == "paused" for v in verdicts):
        return "paused", None, None, good, None
    return "up", None, None, good, None


# ---- build -----------------------------------------------------------------------------------------------------

def build(listings=None, health_docs=(), now=None, previous=None):
    """`previous`: the status before this build (a status doc), or None when there is none to compare with."""
    from .listing_sources.pages import CITIES
    from .listing_watch import all_sources, code_name, keyed_code
    from .live_listings import MODES, PROVIDERS, eligible, paused_publishers, publisher_record, source_modes

    now = now or datetime.now(timezone.utc)
    order = sorted(all_sources())

    def code(key):
        return keyed_code(key) or code_name(order.index(key)).lower()

    seen = {}   # (code, kind) -> [verdict, ...]
    paused = paused_publishers()
    if listings is not None:
        for city in CITIES:
            try:
                state = json.loads((Path(listings) / city / "harvest-state.json").read_text())
            except (OSError, ValueError):
                state = {}
            publishers = state.get("publishers") if isinstance(state.get("publishers"), dict) else {}
            for mode in MODES:
                for key in eligible(city, mode):
                    record = publisher_record(publishers, key, mode)
                    if isinstance(record, dict) and record:   # never tried: left out
                        seen.setdefault((code(key), mode), []).append(harvest_verdict(record, now))
            for key in paused:
                source = PROVIDERS.get(key)
                if source is not None and city in getattr(source, "PATHS", CITIES):
                    for mode in source_modes(source):
                        record = publisher_record(publishers, key, mode)
                        good = _norm(record.get("lastSuccessAt")) if isinstance(record, dict) else None
                        seen.setdefault((code(key), mode), []).append(("paused", None, None, good, None))
    for doc in health_docs:
        for entry in (doc or {}).get("sources") or []:
            if isinstance(entry, dict) and entry.get("mode") in KINDS and CODE.match(str(entry.get("source") or "")):
                seen.setdefault((entry["source"], entry["mode"]), []).append(health_verdict(entry, now))
    was_down = down_set(previous)
    rows = []
    for (code_, kind), verdicts in sorted(seen.items(), key=lambda kv: (KINDS.index(kv[0][1]), kv[0][0])):
        status, reason, since, good, retry = _combine(verdicts)
        rows.append({"code": code_, "kind": kind, "status": status, "reason": reason, "since": since,
                     "lastGood": good, "retryAfter": retry,
                     "new": status == "down" and (was_down is None or (code_, kind) not in was_down)})
    return {"generatedAt": _iso(now), "noCleanReadDays": NO_CLEAN_READ_DAYS, "sources": rows}


def down_set(previous):
    """{(code, kind)} down in a previous status doc; None when there is no usable previous status."""
    if not isinstance(previous, dict) or not isinstance(previous.get("sources"), list):
        return None
    return {(r.get("code"), r.get("kind")) for r in previous["sources"] if isinstance(r, dict) and r.get("status") == "down"}


def previous_status(doc):
    """A previous status doc from what --previous held: a status file as is, or a health file built into a status as
    of its own generatedAt (so its "no recent read" verdicts are those it had then). None when unusable."""
    if not isinstance(doc, dict) or not isinstance(doc.get("sources"), list):
        return None
    if all(isinstance(r, dict) and "status" in r for r in doc["sources"]):
        return doc
    when = _when(doc.get("generatedAt") or "")
    return build(None, [doc], when) if when else None


def load_previous(target, fetch=None):
    """The previous status from a file or URL, or None (with a note) when it cannot be read."""
    try:
        if str(target).startswith(("https://", "http://")):
            doc = (fetch or (lambda url: _fetch(url, attempts=2)))(str(target))
        else:
            doc = json.loads(Path(target).read_text())
    except (OSError, ValueError) as exc:
        print(f"listing sources: no previous status ({type(exc).__name__}); every down source counts as new",
              file=sys.stderr)
        return None
    found = previous_status(doc)
    if found is None:
        print("listing sources: previous status unusable; every down source counts as new", file=sys.stderr)
    return found


# ---- check -----------------------------------------------------------------------------------------------------

def problems(text):
    """What would make this file unsafe or wrong to publish: a source name, host or link (listing_watch.check_public),
    or any field or value outside the fixed shape above."""
    from .listing_watch import check_public
    found = list(check_public(text))
    try:
        doc = json.loads(text)
    except ValueError:
        return found + ["not JSON"]
    if not isinstance(doc, dict) or set(doc) - {"generatedAt", "noCleanReadDays", "sources"} \
            or not isinstance(doc.get("sources"), list):
        return found + ["unexpected top-level shape"]
    for row in doc["sources"]:
        if not isinstance(row, dict) or set(row) != set(FIELDS):
            found.append("unexpected entry fields")
            continue
        if not CODE.match(str(row["code"])):
            found.append("a code that is not a short code")
        if row["kind"] not in KINDS or row["status"] not in STATUSES or row["reason"] not in REASONS + (None,):
            found.append("unexpected kind, status or reason")
        if not isinstance(row["new"], bool) or (row["new"] and row["status"] != "down"):
            found.append("new is not a yes/no for a down source")
        for field in ("since", "lastGood", "retryAfter"):
            if row[field] is not None and not DATE.match(str(row[field])):
                found.append(f"{field} is not a date")
    return found


# ---- down ------------------------------------------------------------------------------------------------------

def _day(text):
    when = _when(text) if text else None
    if when is None:
        return None
    when = when.astimezone(timezone.utc)
    return f"{MONTHS[when.month - 1]} {when.day}, {when.year} {when:%H:%M} UTC"


def down_lines(doc, kinds=None):
    """(new, text) per down source: plain annotation text with codes only (anything not shaped like a code is not
    printed). An entry without `new` (an older file) counts as new."""
    lines = []
    for row in (doc or {}).get("sources") or []:
        if not isinstance(row, dict) or row.get("status") != "down" or row.get("kind") not in KINDS:
            continue
        if kinds and row["kind"] not in kinds:
            continue
        code = str(row.get("code") or "")
        code = code if CODE.match(code) else "?"
        since = _day(row.get("since"))
        new = row.get("new") is not False
        state = "went down" if new else "is still down"
        head = f"Listing source {code} ({KIND_WORDS[row['kind']]}) {state}" + (f", since {since}" if since else "")
        reason = row.get("reason")
        if reason == "refused":
            retry = _day(row.get("retryAfter"))
            why = "the site declined our read; " + (f"next try after {retry}" if retry else "it is tried again on its next turn")
        elif reason == "failing":
            why = "its reads keep failing"
        else:
            why = f"no good read in {NO_CLEAN_READ_DAYS} days"
        good = _day(row.get("lastGood"))
        lines.append((new, f"{head}: {why}. Last good read: {good or 'none recorded'}. The rest of the pipeline carried on."))
    return lines


def _fetch(url, pause=None, attempts=ATTEMPTS):
    pause = pause or time.sleep
    for attempt in range(1, attempts + 1):
        try:
            request = urllib.request.Request(f"{url}?t={time.time_ns()}", headers={
                "User-Agent": "site-check/1.0", "Cache-Control": "no-cache"})
            with urllib.request.urlopen(request, timeout=60) as response:
                return json.loads(response.read())
        except (OSError, ValueError) as exc:
            if attempt == attempts:
                raise
            print(f"status file not readable yet ({type(exc).__name__}); retrying", file=sys.stderr, flush=True)
            pause(WAIT_SECONDS * attempt)


def down(target, kinds=None, fetch=_fetch, any_down=False):
    """Exit status: 1 when a (selected) source newly went down (with any_down: when any is down), else 0. A source
    that was already down is a warning only."""
    try:
        doc = fetch(target) if str(target).startswith(("https://", "http://")) else json.loads(Path(target).read_text())
    except (OSError, ValueError) as exc:
        print(f"::warning::Listing source status not readable ({type(exc).__name__}); nothing checked")
        return 0
    lines = down_lines(doc, kinds)
    failing = 0
    for new, line in lines:
        if new or any_down:
            failing += 1
            print(f"::error title=Listing source down::{line}", flush=True)
        else:
            print(f"::warning title=Listing source still down::{line}", flush=True)
    rows = [r for r in doc.get("sources") or [] if isinstance(r, dict) and (not kinds or r.get("kind") in kinds)]
    up = sum(r.get("status") == "up" for r in rows)
    paused = sum(r.get("status") == "paused" for r in rows)
    newly = sum(new for new, _ in lines)
    print(f"Listing sources: {up} of {len(rows)} running, {len(lines)} down ({newly} new), {paused} paused.", flush=True)
    return 1 if failing else 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    b = sub.add_parser("build", help="write the public status file")
    b.add_argument("--listings", type=Path, help="the harvester's output (with <city>/harvest-state.json)")
    b.add_argument("--health", type=Path, action="append", default=[], help="a watcher health file (repeatable)")
    b.add_argument("--previous", help="the status before this build (a status or health file, or its URL); "
                                      "without it every down source is new")
    b.add_argument("--out", type=Path, required=True)
    c = sub.add_parser("check", help="fail if a status file names a source, holds a link or has an unexpected shape")
    c.add_argument("files", type=Path, nargs="+")
    d = sub.add_parser("down", help="annotate down sources; exit 1 if one newly went down")
    d.add_argument("target", help="a status file, or its URL on the live site")
    d.add_argument("--kind", action="append", choices=KINDS)
    d.add_argument("--any", action="store_true", help="fail on any down source, new or not (manual use)")
    args = parser.parse_args(argv)
    try:
        if args.command == "build":
            docs = []
            for path in args.health:
                try:
                    docs.append(json.loads(path.read_text()))
                except (OSError, ValueError):
                    print("listing sources: a health file was not readable; left out", file=sys.stderr)
            previous = load_previous(args.previous) if args.previous else None
            text = json.dumps(build(args.listings, docs, previous=previous), indent=1)
            if problems(text):
                print("listing sources: status file not written (it would name a source, hold a link or is malformed)",
                      file=sys.stderr)
                return 1
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(text + "\n")
            return 0
        if args.command == "check":
            bad = 0
            for path in args.files:
                if problems(path.read_text()):
                    bad += 1
                    print("listing sources: a status file would name a source, hold a link or is malformed",
                          file=sys.stderr)
            return 1 if bad else 0
        return down(args.target, set(args.kind or []) or None, any_down=args.any)
    except Exception as exc:   # one line: a traceback would print module paths that name sources
        print(f"listing sources {args.command}: stopped ({type(exc).__name__})", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
