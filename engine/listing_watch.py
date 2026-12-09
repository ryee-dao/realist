"""Listing watch: every listing's history (asking price over time, days listed, removal) and every source read's health.

Source-agnostic. Readers report each read of a source (`Watch.record_read`) with the rows it saw. The watch keeps

  reads    one row per read: source, city, mode (for_sale / rent / sold), scope (full / incremental / sample), start
           and end time, pages expected and read, rows seen, the totals the source reported at the start and end, and
           the outcome: clean / partial / refused / failed / not_found (with the refusal code when refused).
  events   first_seen, price_change (old/new listing price), status_change (a source's status text, or the watch's
           own pending -> active), absent_clean, removed, relisted.
  records  current state per city and mode: one record per listing with its key, listing-service (MLS) number, address
           and unit, facts, first seen and last seen per source, asking price per source and the listing's price
           history, status (active / pending / removed), `removedBetween: [last seen, first clean read without it]`,
           listed spans, and left/right censoring.

State is derived, never stored as the truth: the raw input of every read (its rows) is kept, and records, events and
outcomes are the replay of all reads in time order. A writer that started from stale state therefore cannot roll
history back, and segments arriving late are simply applied in their place in time. A monthly snapshot (compaction)
stores the replayed state up to a month boundary so replay stays short.

Sweeps that count, and clean reads. A full sweep COUNTS FOR ABSENCES when it read through to the end of the results
(no next page, or an empty or repeated page; never a page count computed from page 1), nothing was refused or failed to
parse, it saw at least min(total at start, total at end) - SWEEP_SLACK listings, and the total agrees with the recent
baseline (the median of recent clean totals, which moves to a new level after NEW_LEVEL_READS consistent reads on 2+
days). The outcome "clean" is stricter and is used only for the health file: an unchanged total and every listing seen
(at realistic churn most sweeps count but only a minority are clean). An incremental read is clean when it reached a
page of known listings or the end. Sightings and price changes from any read are kept.

Rules:
  * a listing is absent only after ABSENT_READS sweeps that count, without it, on different local days and at least
    MISS_MIN_HOURS apart, from every source that had it; incremental and sampled reads never show absence, so a listing
    whose only source is unreadable is never marked removed; a late-arriving read never counts a miss for a listing
    seen after it;
  * the removal is the interval [last seen, first clean read without it]; after a gap in reading it spans the gap;
  * days listed count only days with a clean read of one of its sources inside its listed spans (an off-market gap
    between a removal and a relist is not counted);
  * one listing across sources: the MLS number first, then the source's listing id, then live_listings.home_key;
  * the same address and unit back within RELIST_DAYS after a removal under a new MLS number (or, with no MLS number,
    a new listing id) is a relist: a new record with `relistOf`;
  * each source keeps its own asking-price history; the listing's price is the value of the source that changed its
    price most recently (with no change yet, the source that listed it first), so two sources that simply disagree
    never produce a price_change;
  * left-censoring (already listed when watching began): listings in the source's first clean full sweep; later
    newcomers when the source's own date hint (listed/updated) is before the watch began, or when their position in a
    newest-first read is behind a listing already known to predate the watch; "unknown" for sampled reads without a
    hint.

Storage: <watch>/segments/<YYYY-MM>/<stamp>-<id>.json.gz (one per run, append-only), <watch>/snapshots/
<YYYY-MM>-<id>.json.gz (state up to that month, with its own list of included segments) and <watch>/archive/ (listings
not seen for ARCHIVE_DAYS, moved out of the live state at compaction). .github/scripts/watch-vault.sh encrypts them
onto the data branch with REALIST_CACHE_KEY. A file that cannot be read is skipped with a warning; a run that skipped
anything does not compact. Replay never raises: a read that fails to apply is skipped and reported.
`health` writes the only public file: per source code (keyed hash, never the name), city and mode, counts of clean
days, dates and cool-downs.

The rental reader (`watch_source`, the `read` command) reads server-rendered indexes over plain HTTP. The plain
sources use `listing_sources.pages.Session` (cookie jar, referer, honest `Realist/2.0` UA by default; opt-in
`REALIST_RENT_HTTP_UA=rotate` or a specific string, and `REALIST_RENT_HTTP_TLS=chrome` for a curl_cffi TLS fingerprint
with one fixed matching browser identity), and can use the shared Patchright browser session for a source whose own
UI/API needs it (Compass rentals, RE/MAX, Trulia,
Zillow). `REALIST_LISTING_TRANSPORT=patchright` selects the browser; the
`--source` option reads one source at a time for staging and diagnosis. One request at a time, the source's interval
(or WATCH_INTERVAL) or the robots.txt Crawl-delay if longer; a Crawl-delay over MAX_CRAWL_DELAY means the source is
not read (refused "crawl-delay"). A 403/429/bot-check stops the read and starts the cool-down, shared with the
for-sale harvester for that host. A source that only publishes a sample of its index declares `sample`: it is always
read as a sample and sets `absentReads` to 0, so it adds price history and cross-checks but never blocks another
source's removal. Sweeps have a time budget; a full sweep's attempt is saved before it starts, so a killed sweep still
counts as tried.
"""
import argparse
import base64
import copy
import functools
import gzip
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import statistics
import sys
import time
from datetime import datetime, timedelta, timezone
from html import unescape
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError
from zoneinfo import ZoneInfo

from .listing_sources import human, ocf, remax, zillow
from .listing_sources.pages import CITIES, Blocked, Session, TlsSession, fetch, rent_user_agent, valid_price
from .live_listings import (MODES as HARVEST_MODES, PAUSED, PROVIDERS, SOURCE_ERRORS, _address_parts, home_key,
                            note_failure, note_success)
from .robots import MAX_CRAWL_DELAY
from . import runlog

VERSION = 2
SCOPES = ("full", "incremental", "sample")
OUTCOMES = ("clean", "partial", "refused", "failed", "not_found")
EVENT_TYPES = ("first_seen", "price_change", "status_change", "absent_clean", "removed", "relisted")
TOTAL_TOLERANCE = 0.15    # a reported total within 15% of the baseline (median of recent clean totals)
MEDIAN_READS = 7
NEW_LEVEL_READS = 3       # this many consecutive consistent totals, on 2+ days, move the baseline
ABSENT_READS = 2
MIN_SOURCE_BUDGET = 120   # seconds: with less of the run's time limit left, a source waits for the next run
MISS_MIN_HOURS = 20       # counted misses are on different local days and at least this far apart
SWEEP_SLACK = 10          # a sweep counts for absences if it saw at least min(total at start, at end) - this
SWEEP_WEEKDAYS = (0, 3)   # full sweeps on Monday and Thursday (local); a sweep that does not count is retried daily
RELIST_DAYS = 30
INCREMENTAL_MAX_PAGES = 20
FULL_MAX_PAGES = 400
WATCH_INTERVAL = 5.0
SWEEP_BUDGET = 30 * 60    # seconds a read may take; the workflow step times out later than this
ROWS_DROP = 0.30
MIN_CLEAN_DAYS = 4
COMPACT_LAG_DAYS = 7      # a month is compacted once this many days of the next month have passed
SAMPLE_ARCHIVE_DAYS = 180  # sampled-only (for-sale) listings unseen this long are archived (restored if seen again)
QUARANTINE_RUNS = 3       # a file unreadable on this many runs stops blocking compaction (and is warned about)
STALE_DAYS = 45           # a listing never removed but unseen this long is flagged stale
ARCHIVE_DAYS = 45         # listings not seen for this long (past the 30-day relist window) leave the live state;
                          # their records and events go to archive/
FACTS = ("address", "unit", "zip", "beds", "baths", "sqft", "type", "lat", "lon", "kind", "neighborhood", "available")
ROW_FIELDS = ("id", "mls", "url", "price", "priceLow", "priceHigh", "status", "pinned", "rank", "listedAt",
              "updatedAt") + FACTS
# Sources read only by the watch (not for-sale publishers, so not in live_listings.PROVIDERS).
WATCH_ONLY = {"ocf": ocf, "remax": remax, "zillow": zillow}
# Read with the shared browser session unless REALIST_RENT_WATCH_BROWSER_SOURCES says otherwise.
BROWSER_SOURCES = ("compass", "remax", "trulia", "zillow")


def source_module(key):
    return PROVIDERS.get(key) or WATCH_ONLY[key]


def all_sources():
    return {**WATCH_ONLY, **PROVIDERS}


def _iso(when):
    return when.astimezone(timezone.utc).isoformat(timespec="seconds")


def _when(text):
    return datetime.fromisoformat(text)


def local_day(text, city):
    return _when(text).astimezone(ZoneInfo(CITIES[city][2])).date().isoformat()


def keyed_code(source):
    """The source's public code when REALIST_CACHE_KEY is set (every hosted run): a keyed hash, the same in every file
    and workflow, not reversible from the public repo. None without the key."""
    secret = os.environ.get("REALIST_CACHE_KEY")
    if not secret:
        return None
    digest = hmac.new(secret.encode(), b"listing-watch source code:" + source.encode(), hashlib.sha256).digest()
    return base64.b32encode(digest).decode()[:4]


def code_name(n):
    """0 -> A, 25 -> Z, 26 -> AA: source codes in order of first appearance (only when no key is set: local runs)."""
    name = ""
    n += 1
    while n:
        n, rest = divmod(n - 1, 26)
        name = chr(65 + rest) + name
    return name


UNIT_TEXT = re.compile(r"(?:#|\b(?:UNIT|APT|APARTMENT|STE|SUITE)\b\.?)\s*([^,]+)", re.I)
COMPOUND_UNIT = re.compile(r"&|\bAND\b|/|\d\s*-\s*\d|\+", re.I)
FLOOR = re.compile(r"\b(?:FL|FLR|FLOOR)\b\.?\s*(\d+)|\b(\d+)(?:ST|ND|RD|TH)?\s+(?:FL|FLR|FLOOR)\b", re.I)


@functools.lru_cache(maxsize=100_000)
def _home_key(address, zip_code):
    """The watch's address key: live_listings.home_key's number, street and ZIP, with the FULL unit ("2 REAR", not
    "2"), so "2 Rear" and "2 Front" stay two homes. None when the unit is compound or ambiguous ("1 & 2", "1-2"): such
    a listing is never merged with another by address. home_key itself is unchanged for the for-sale code."""
    parts = _address_parts(address, zip_code)
    if parts is None:
        return None
    number, street, _, unit, zip_code = parts
    text = unescape(address)
    floor = FLOOR.search(text)
    found = UNIT_TEXT.search(text)
    if floor:   # a floor ("Fl 2", "2nd Floor") is another kind of unit than a unit number ("#2"): "FL 2"
        if found and COMPOUND_UNIT.search(found[1]):
            return None
        unit = f"FL {(floor[1] or floor[2]).lstrip('0') or '0'}"
    elif found:
        if COMPOUND_UNIT.search(found[1]):
            return None
        tokens = [t.lstrip("0") or "0" for t in re.sub(r"[^A-Z0-9 ]", " ", found[1].upper()).split()]
        unit = " ".join(tokens) or unit
    return " ".join([number] + street) + (f" #{unit}" if unit else "") + (f" {zip_code}" if zip_code else "")


def _mls(value):
    text = re.sub(r"\s+", "", str(value or "")).upper()
    return text or None


def _read_gz(path):
    strings = {}

    def shared(pairs):   # one object per repeated short string (keys, timestamps, codes): much less memory
        return {strings.setdefault(k, k): strings.setdefault(v, v) if type(v) is str and len(v) <= 64 else v
                for k, v in pairs}
    with gzip.open(path, "rt") as f:
        data = json.load(f, object_pairs_hook=shared)
    if not isinstance(data, dict):
        raise ValueError("not a watch file")
    return data


def _write_gz(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(data, separators=(",", ":"), sort_keys=True, allow_nan=False).encode()
    with NamedTemporaryFile("wb", dir=path.parent, delete=False) as tmp:
        with gzip.GzipFile(fileobj=tmp, mode="wb", mtime=0) as gz:
            gz.write(raw)
    os.replace(tmp.name, path)


def _copy_record(rec):
    """A copy deep enough to undo any change a read makes (records nest at most dict -> dict/list -> list)."""
    def inner(v):
        if isinstance(v, dict):
            return {k: (list(x) if isinstance(x, list) else dict(x) if isinstance(x, dict) else x) for k, x in v.items()}
        if isinstance(v, list):
            return [list(x) if isinstance(x, list) else x for x in v]
        return v
    return {k: inner(v) for k, v in rec.items()}


class Watch:
    def __init__(self, root, warn=None, upto=None):
        """Load the newest snapshot that opens, then replay every segment it does not list (by its own list of
        included segments, never by month). `upto` ("YYYY-MM") limits replay to segments of earlier months (used only
        by compact)."""
        self.root = Path(root)
        self.warn = warn or (lambda text: print(f"listing watch: {text}", file=sys.stderr))
        self.reads, self.events = [], []
        self.records = {}   # "city/mode" -> {key: record}
        self.sources = {}   # slot -> {"coolUntil", ..., "updatedAt"}; slots "watch:<src>:<mode>" and "host:<src>"
        self.codes = {}     # source key -> code assigned without a key (local runs)
        self.covers = []    # segment names folded into the loaded snapshot
        self.snapshot_name = None
        self.quarantined = []   # files skipped as unreadable, here or when the vault was opened (skipped.txt)
        self.failed = 0         # reads whose replay raised (skipped, never fatal and never half-applied)
        self.failed_segments = []
        self.held = []          # once-unreadable files readable again after their months were compacted
        self.snapshot_cutoff = ""
        self.archived = {}      # "city/mode" -> {key: {"file", "mls", "homeKey", "ids"}}: pointers into archive/
        self.absent_reads = {}  # source -> misses needed (a source's own "absentReads"; default ABSENT_READS)
        self._archive_cache = {}
        self._journal = None
        self.late = 0
        self._indexes = {}
        self._new = self._blank()
        self._load(upto)

    @staticmethod
    def _blank():
        return {"reads": [], "sources": {}, "codes": {}}

    # ---- loading ------------------------------------------------------------------------------------------------
    def _segments(self):
        return sorted((self.root / "segments").glob("*/*.json.gz"))

    def _snapshot(self):
        """The newest snapshot (by name: cutoff month, then id) that opens and parses; older ones are not opened."""
        for path in sorted((self.root / "snapshots").glob("*.json.gz"), reverse=True):
            try:
                snap = _read_gz(path)
                if not isinstance(snap.get("state"), dict) or not isinstance(snap.get("covers"), list):
                    raise ValueError("not a snapshot")
                return path, snap
            except Exception as exc:   # corrupt or truncated: quarantined, fall back to the next newest
                self.quarantined.append(path.name)
                self.warn(f"snapshot {path.name} skipped ({type(exc).__name__})")
        return None, None

    def _load(self, upto=None):
        try:
            skipped = (self.root / "skipped.txt").read_text().split()
        except OSError:
            skipped = []
        self.quarantined.extend(skipped)
        path, snap = self._snapshot()
        if snap:
            state = snap["state"]
            self.reads, self.events = state.get("reads") or [], state.get("events") or []
            self.records, self.sources = state.get("records") or {}, state.get("sources") or {}
            self.archived = state.get("archived") or {}
            self.codes = state.get("codes") or {}
            self.covers, self.snapshot_name = list(snap["covers"]), path.name
            self.snapshot_cutoff = snap.get("cutoff") or ""
            for r in self.reads:
                if r.get("absentReads") is not None:
                    self.absent_reads[r["source"]] = r["absentReads"]
        covered, last = set(self.covers), (self.reads[-1]["start"] if self.reads else "")
        # One segment at a time, in the order they were written (each holds one run's reads, in time order), so only
        # one segment's rows are in memory at once; a segment written late is applied where it arrives, and the
        # absence rules ignore what such a read cannot say (a listing seen after it).
        todo = [p for p in self._segments() if p.name not in covered and not (upto and p.parent.name >= upto)]
        # Segments of months the snapshot already folded come last, once every file record is known.
        folded = [p for p in todo if p.parent.name < self.snapshot_cutoff]
        for path in [p for p in todo if p not in folded] + folded:
            try:
                seg = _read_gz(path)
                reads = sorted((inp for inp in seg.get("reads") or [] if isinstance(inp, dict) and inp.get("start")),
                               key=lambda inp: inp["start"])
            except Exception as exc:   # corrupt or truncated: quarantined, not fatal
                self.quarantined.append(path.name)
                self.warn(f"segment {path.name} skipped ({type(exc).__name__})")
                continue
            if path in folded and f"file:{path.name}" in self.sources:
                # Once unreadable, readable now, but its months were folded into the snapshot without it: applying
                # it as late reads would keep only first sightings. Held out until a full rebuild (see note_unreadable).
                self.held.append(path.name)
                continue
            self.codes.update(seg.get("codes") or {})
            self._merge_sources(seg.get("sources") or {})
            del seg
            for inp in reads:
                if inp["start"] < last:
                    self.late += 1   # older than what was already applied: applied now, out of order
                last = max(last, inp["start"])
                if self._apply_safely(inp) is None and path.name not in self.failed_segments:
                    self.failed_segments.append(path.name)
                inp.pop("rows", None)

    def _merge_sources(self, incoming):
        for slot, record in incoming.items():
            if isinstance(record, dict) and (record.get("updatedAt") or "") >= ((self.sources.get(slot) or {}).get("updatedAt") or ""):
                self.sources[slot] = record

    def unreadable(self):
        """Files this load skipped (undecryptable, unparsable, or with a read that failed to replay)."""
        return sorted(set(self.quarantined) | set(self.failed_segments))

    def note_unreadable(self, now):
        """Count each file that could not be used, once per calendar day; on QUARANTINE_RUNS different days it is
        quarantined: it no longer blocks compaction, and every run warns until someone removes it from the vault.
        A held file (readable again, but its months were compacted without it) is warned about every run too."""
        day = now.astimezone(timezone.utc).date().isoformat()
        for name in self.unreadable():
            record = self.sources.get(f"file:{name}") or {}
            days = sorted(set(record.get("days") or []) | {day})
            if days != record.get("days"):
                self.set_source(f"file:{name}", now, days=days, failures=len(days))
            if len(days) >= QUARANTINE_RUNS:
                self.warn(f"file {name} has been unreadable on {len(days)} days and is quarantined; check it and "
                          "remove it from the vault")
        for name in self.held:
            self.warn(f"file {name} is readable again, but the months it belongs to were compacted without it; it "
                      "is held out (not applied, not compacted) until the history is rebuilt from an earlier snapshot")

    def blocking(self, sources=None):
        """Unreadable files not yet quarantined (they block compaction)."""
        sources = self.sources if sources is None else sources
        return [n for n in self.unreadable()
                if (sources.get(f"file:{n}") or {}).get("failures", 0) < QUARANTINE_RUNS]

    def prune(self):
        """Delete local files the loaded snapshot makes redundant: the segments it includes and older snapshots."""
        covered = set(self.covers)
        for path in self._segments():
            if path.name in covered:
                path.unlink()
        for path in (self.root / "snapshots").glob("*.json.gz"):
            if self.snapshot_name and path.name < self.snapshot_name:
                path.unlink()

    # ---- writing ------------------------------------------------------------------------------------------------
    def dirty(self):
        return any(self._new[k] for k in self._new)

    def commit(self, now=None):
        """Write this run's reads (with their rows), cool-downs and codes as one new segment; returns its path."""
        if not self.dirty():
            return None
        now = now or datetime.now(timezone.utc)
        stamp = now.astimezone(timezone.utc)
        path = self.root / "segments" / stamp.strftime("%Y-%m") / f"{stamp.strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(4)}.json.gz"
        _write_gz(path, {"version": VERSION, "writtenAt": _iso(now), **self._new})
        self._new = self._blank()
        return path

    def code(self, source):
        """The source's opaque public code. With REALIST_CACHE_KEY set (every hosted run) a keyed hash of the source
        key: stable, the same in every writer, not reversible from the public repo. Without it, letters in order of
        first appearance (local runs, tests)."""
        keyed = keyed_code(source)
        if keyed:
            return keyed
        if source not in self.codes:
            self.codes[source] = self._new["codes"][source] = code_name(len(self.codes))
        return self.codes[source]

    def set_source(self, slot, now, **fields):
        record = dict(self.sources.get(slot) or {})
        record.update(fields, updatedAt=_iso(now))
        self.sources[slot] = self._new["sources"][slot] = record
        return record

    def cooling(self, source, mode, now):
        """The cool-down end for this source (its own watch slot, or a refusal any reader saw at the host), or None."""
        ends = [(self.sources.get(slot) or {}).get("coolUntil") or "" for slot in (f"watch:{source}:{mode}", f"host:{source}")]
        end = max(ends)
        return end if end > _iso(now) else None

    # ---- indexes ------------------------------------------------------------------------------------------------
    def _index(self, cm):
        if cm not in self._indexes:
            idx = {"mls": {}, "ids": {}, "home": {}}
            for rec in self.records.get(cm, {}).values():
                self._add_index(idx, rec)
            self._indexes[cm] = idx
        return self._indexes[cm]

    @staticmethod
    def _add_index(idx, rec):
        if rec.get("mls"):
            idx["mls"][rec["mls"]] = rec
        for source, rid in (rec.get("ids") or {}).items():
            idx["ids"][(source, rid)] = rec
        if rec.get("homeKey"):
            bucket = idx["home"].setdefault(rec["homeKey"], [])
            if rec not in bucket:
                bucket.append(rec)

    def known_ids(self, source, city, mode):
        return {rid for rec in self.records.get(f"{city}/{mode}", {}).values() if rec.get("status") != "removed"
                for s, rid in (rec.get("ids") or {}).items() if s == source}

    # ---- reads --------------------------------------------------------------------------------------------------
    def _history(self, read):
        return [r for r in self.reads if r["source"] == read["source"] and r["city"] == read["city"]
                and r["mode"] == read["mode"]]

    def _baseline(self, read, history):
        """(ok, reason) for the reported total against the recent clean totals; the baseline can move."""
        total = read.get("total")
        if not isinstance(total, (int, float)):
            return True, None
        recent = [r["total"] for r in history if r["outcome"] == "clean" and isinstance(r.get("total"), (int, float))]
        recent = recent[-MEDIAN_READS:]
        if not recent:
            return True, None
        median = statistics.median(recent)
        if abs(total - median) <= TOTAL_TOLERANCE * max(median, 1):
            return True, None
        with_totals = [r for r in history if isinstance(r.get("total"), (int, float))
                       and r["outcome"] not in ("refused", "failed", "not_found")][-(NEW_LEVEL_READS - 1):]
        group = [r["total"] for r in with_totals] + [total]
        level = statistics.median(group)
        days = {local_day(r["start"], read["city"]) for r in with_totals} | {local_day(read["start"], read["city"])}
        if (len(group) == NEW_LEVEL_READS and len(days) >= 2
                and all(abs(t - level) <= TOTAL_TOLERANCE * max(level, 1) for t in group)):
            return True, "new level"
        return False, "total off the recent baseline"

    def classify(self, read, history=None):
        history = self._history(read) if history is None else history
        if read.get("refusal"):
            return "refused", "refused"
        if read.get("notFound"):
            return "not_found", "not found"
        if not read.get("pagesRead"):
            return "failed", "no page read"
        if read.get("error"):
            return "partial", read.get("why") or "error"
        total = read.get("total")
        if read["scope"] == "full":
            if not read.get("reachedEnd"):
                return "partial", "sweep did not reach the last page"
            if isinstance(read.get("totalEnd"), (int, float)) and read["totalEnd"] != total:
                return "partial", "total changed during the sweep"
            if isinstance(total, (int, float)) and read["rowsSeen"] < total:
                return "partial", "fewer listings than the reported total"
        elif read.get("pagesExpected") is None or read["pagesRead"] < read["pagesExpected"]:
            return "partial", "pages"
        ok, why = self._baseline(read, history)
        return ("clean", why) if ok else ("partial", why)

    def record_read(self, source, city, mode, scope, started, ended, rows=(), pages_expected=None, pages_read=0,
                    total=None, refusal=None, error=None, not_found=False, total_end=None, reached_end=None, why=None,
                    page_size=None, slack=None, absent_reads=None):
        """Log one read of a source and apply what it saw. `rows` (in the source's order) are dicts with at least `id`
        and optionally mls, url, address, unit, zip, price, beds, baths, sqft, type, lat, lon, status, pinned,
        listedAt/updatedAt (the source's own date hints). For a full sweep, `reached_end` says it read on to a short
        or empty page and `total_end` is the total reported on the last page (defaults: pages read >= expected, and
        the same total)."""
        if mode not in ("for_sale", "rent", "sold") or scope not in SCOPES:
            raise ValueError(f"unknown mode or scope: {mode} {scope}")
        kept = []
        for rank, row in enumerate(rows):
            rid = str(row.get("id") or row.get("url") or "")
            if rid:
                kept.append({**{k: row[k] for k in ROW_FIELDS if row.get(k) not in (None, "")}, "id": rid,
                             "rank": row.get("rank", rank)})
        if reached_end is None:
            reached_end = pages_expected is not None and pages_read >= pages_expected
        inp = {"source": source, "city": city, "mode": mode, "scope": scope, "start": _iso(started), "end": _iso(ended),
               "pagesExpected": pages_expected, "pagesRead": pages_read, "total": total,
               "totalEnd": total if total_end is None else total_end, "reachedEnd": bool(reached_end),
               "refusal": refusal, "error": str(error)[:300] if error else None, "notFound": bool(not_found),
               "why": why, "pageSize": page_size, "slack": slack, "absentReads": absent_reads, "rows": kept}
        self.code(source)   # without a key: letters in order of first appearance, kept in the segments
        read = self._apply_safely(inp)
        if read is not None:   # a read that cannot be applied is not stored (it would fail every replay)
            self._new["reads"].append(inp)
        return read

    def _apply_safely(self, inp):
        """Apply one read completely or not at all: on any error the records, events and reads it touched are put
        back, the error is reported, and None is returned (the raw read stays in its segment)."""
        self._journal = {}
        events, reads = len(self.events), len(self.reads)
        try:
            return self._apply_read(inp)
        except Exception as exc:
            for (cm, key), saved in self._journal.items():
                if cm == "archived":
                    self.archived[key] = saved
                elif saved is None:
                    self.records.get(cm, {}).pop(key, None)
                else:
                    self.records[cm][key] = saved
            del self.events[events:], self.reads[reads:]
            self._indexes.clear()
            self.failed += 1
            self.warn(f"a read was not applied ({type(exc).__name__})")
            return None
        finally:
            self._journal = None

    def _save(self, cm, rec, created=False):
        """Before a record changes: keep a copy so a failing read can be undone."""
        if self._journal is not None and (cm, rec["key"]) not in self._journal:
            self._journal[(cm, rec["key"])] = None if created else _copy_record(rec)

    def _apply_read(self, inp):
        unique = {}
        for row in inp.get("rows") or []:
            unique.setdefault(str(row["id"]), row)
        read = {k: v for k, v in inp.items() if k != "rows"}
        read["rowsSeen"] = len(unique)
        history = self._history(read)
        read["outcome"], read["why"] = self.classify(read, history)
        read["counts"] = self.counts(read, history)
        if read["scope"] == "sample":   # sampled sources never sweep: their first clean read stands in for it
            prior_full = any(r["outcome"] == "clean" for r in history)
        else:
            prior_full = any(r["scope"] == "full" and (r["outcome"] == "clean" or r.get("counts")) for r in history)
        watch_start = history[0]["start"] if history else read["start"]
        self.reads.append(read)
        cm = f"{read['city']}/{read['mode']}"
        self.records.setdefault(cm, {})
        seen, behind_old = set(), False
        for row in sorted(unique.values(), key=lambda r: r.get("rank", 0)):
            rec, created = self._observe(cm, read["source"], row, read["start"])
            seen.add(rec["key"])
            if created:
                rec["leftCensored"], rec["censorBasis"] = self._left(row, read, prior_full, watch_start, behind_old)
            elif not row.get("pinned") and rec.get("leftCensored") is True:
                behind_old = True   # later rows of a newest-first read are older than this pre-watch listing
        if read.get("absentReads") is not None:
            self.absent_reads[read["source"]] = read["absentReads"]
        if read["counts"]:
            self._absences(cm, read["source"], read["start"], seen)
        return read

    def counts(self, read, history):
        """Whether a full sweep counts for absences: it read through to a short, empty, repeated or last page, nothing
        was refused or failed, it saw at least min(total at start, total at end) - SWEEP_SLACK listings, and the total
        agrees with the baseline. Looser than "clean" (which also needs an unchanged total and every listing): at a
        realistic churn the strict rule passes only a minority of sweeps; this one almost all, and a live listing
        skipped by a page shift is very unlikely to be skipped again by the next sweep 20+ hours later."""
        if read["scope"] != "full" or read.get("refusal") or read.get("error") or read.get("notFound"):
            return False
        if not read.get("pagesRead") or not read.get("reachedEnd"):
            return False
        totals = [t for t in (read.get("total"), read.get("totalEnd")) if isinstance(t, (int, float))]
        if totals:
            if read["rowsSeen"] < min(totals) - self.slack(read, min(totals)):
                return False
        else:
            # No stated total (a small source): reading to the stated last page, with every earlier page full (the
            # parser rejects one that is not), is the test. Only a gross floor guards against a broken page: under
            # half the recent level of complete sweeps (counting or not, so the level follows the stock).
            complete = [r["rowsSeen"] for r in history if r["scope"] == "full" and r.get("reachedEnd")
                        and not r.get("error") and not r.get("refusal")][-MEDIAN_READS:]
            if complete and read["rowsSeen"] < 0.5 * statistics.median(complete):
                return False
        return self._baseline(read, history)[0]

    @staticmethod
    def slack(read, level):
        """Listings a counting sweep may miss: SWEEP_SLACK, or a source's own {"share", "min"} (OCF: max(1, 2%))."""
        spec = read.get("slack")
        if isinstance(spec, dict):
            return max(spec.get("min", 1), math.ceil(spec.get("share", 0) * level))
        return SWEEP_SLACK

    @staticmethod
    def _left(row, read, prior_full, watch_start, behind_old):
        if not prior_full:
            return True, "first sweep"
        hint = row.get("listedAt") or row.get("updatedAt")
        if hint:
            if hint < watch_start:
                return True, "source date"
            if row.get("listedAt"):
                return False, "source date"
        if read["scope"] in ("full", "incremental"):
            return (True, "position") if behind_old else (False, "position")
        return "unknown", None

    # ---- listings -----------------------------------------------------------------------------------------------
    def _match(self, cm, source, row, mls, hk):
        idx = self._index(cm)
        if mls and mls in idx["mls"]:
            return idx["mls"][mls]
        rec = idx["ids"].get((source, row["id"]))
        if rec is not None and not (mls and rec.get("mls") and rec["mls"] != mls):
            return rec
        if hk:
            live = [r for r in idx["home"].get(hk, []) if r.get("status") != "removed"
                    and not (mls and r.get("mls") and r["mls"] != mls)
                    and (r.get("ids") or {}).get(source) in (None, row["id"])]
            if live:
                return max(live, key=lambda r: max(r["lastSeen"].values()))
        return None

    def _arch_index(self, cm):
        """Archive pointers by MLS number, (source, listing id) and address key: one lookup per row, not a scan."""
        key = ("archived", cm)
        if key not in self._indexes:
            idx = {"mls": {}, "ids": {}, "home": {}}
            for k, p in (self.archived.get(cm) or {}).items():
                if p.get("mls"):
                    idx["mls"][p["mls"]] = k
                for source, rid in (p.get("ids") or {}).items():
                    idx["ids"][(source, rid)] = k
                if p.get("homeKey"):
                    idx["home"].setdefault(p["homeKey"], k)
            self._indexes[key] = idx
        return self._indexes[key]

    def _archived_match(self, cm, source, row, mls, hk):
        """(archived key, whether it is the same listing): by MLS number or the source's id (the same listing), or
        by address and unit (a relist under a new number); (None, False) when nothing matches."""
        idx = self._arch_index(cm)
        same = (mls and idx["mls"].get(mls)) or idx["ids"].get((source, row["id"]))
        if same:
            return same, True
        return (idx["home"].get(hk), False) if hk else (None, False)

    def _restore(self, cm, key):
        """Bring an archived record back into the live state (its file must be here); None if it is not. When its
        key is live again (another listing took it), it comes back under a fresh key and the live records that
        pointed at the old key point at the restored one."""
        pointer = (self.archived.get(cm) or {}).get(key)
        name = (pointer or {}).get("file")
        if name not in self._archive_cache:
            try:
                self._archive_cache[name] = _read_gz(self.root / "archive" / name)
            except Exception:
                self._archive_cache[name] = None
        record = ((self._archive_cache[name] or {}).get("records") or {}).get(cm, {}).get(key)
        if record is None:
            return None
        record = copy.deepcopy(record)
        live = self.records.setdefault(cm, {})
        fresh = key
        if fresh in live:
            fresh = self._new_key(cm, None, None, None, None, base=key.split(" ~")[0])
            record["key"], record["archivedKey"] = fresh, key
        if self._journal is not None:
            self._journal.setdefault(("archived", cm), copy.deepcopy(self.archived.get(cm) or {}))
            self._journal.setdefault((cm, fresh), None)
        self.archived[cm].pop(key)
        self._indexes.pop(("archived", cm), None)
        for other in live.values():
            if other.get("relistOf") == key and fresh != key:
                self._save(cm, other)
                other["relistOf"] = fresh
        live[fresh] = record
        self._add_index(self._index(cm), record)
        return record

    def _relist_of(self, cm, hk, mls, source, rid, when):
        """A listing at this address and unit, off the market (or pending) within RELIST_DAYS, under another MLS
        number or, without one, another listing id."""
        if not hk:
            return None
        cutoff = _iso(_when(when) - timedelta(days=RELIST_DAYS))
        old = []
        for r in self._index(cm)["home"].get(hk, []):
            if r.get("status") not in ("removed", "pending"):
                continue
            gone = (r.get("removedBetween") or [None])[0] or max(r["lastSeen"].values())
            other = (mls and r.get("mls") != mls) or (not mls and not r.get("mls") and r["ids"].get(source) != rid)
            if gone >= cutoff and other:
                old.append(r)
        return max(old, key=lambda r: max(r["lastSeen"].values()), default=None)

    def _new_key(self, cm, mls, hk, source, rid, base=None):
        """A key no live or archived listing uses."""
        base = base or (f"mls:{mls}" if mls else (f"home:{hk}" if hk else f"id:{source}:{rid}"))
        key, n, recs, archived = base, 1, self.records.setdefault(cm, {}), self.archived.get(cm) or {}
        while key in recs or key in archived:
            n += 1
            key = f"{base} ~{n}"
        return key

    def _event(self, cm, rec_key, kind, when, source=None, **detail):
        city, mode = cm.split("/")
        event = {"key": rec_key, "city": city, "mode": mode, "time": when, "type": kind, **detail}
        if source is not None:
            event["source"] = source
        self.events.append(event)

    @staticmethod
    def listing_price(rec):
        """The value of the source that changed its asking price most recently; with no change yet, the source
        that listed it first."""
        sources = [s for s, history in (rec.get("sourcePrices") or {}).items() if history]
        if not sources:
            return None
        first = rec.get("firstSeenBy") or {}
        changed = rec.get("priceChangedAt") or {}
        best = min(sources, key=lambda s: (first.get(s) or "", s))
        for s in sources:
            if (changed.get(s) or "") > (changed.get(best) or ""):
                best = s
        return rec["sourcePrices"][best][-1][1]

    def _observe(self, cm, source, row, when):
        city = cm.split("/")[0]
        mls = _mls(row.get("mls"))
        hk = _home_key(row.get("address"), row.get("zip")) if row.get("address") else None
        place = None
        if row.get("kind") in ("building", "commercial"):   # a building or a commercial space is not a home:
            place, hk = hk, None                            # never merged with one by address
        rec = self._match(cm, source, row, mls, hk)
        archived = None
        if rec is None and not place:
            archived, same = self._archived_match(cm, source, row, mls, hk)
            if archived and same:
                rec = self._restore(cm, archived)   # the same listing again: its history comes back
        price = row.get("price") if valid_price(row.get("price")) else None
        day = local_day(when, city)
        created = rec is None
        if not created:
            self._save(cm, rec)
            latest_miss = max((m for ms in rec["misses"].values() for m in ms), default="")
            gone = (rec.get("removedBetween") or [None, ""])[1] or ""
            if when < (rec["lastSeen"].get(source) or "") or when < latest_miss or when < gone:
                # A read older than what is already known (a late segment): it may only fill in an earlier first
                # sighting; it never changes the price, the status or a removal.
                rec["firstSeen"] = min(rec["firstSeen"], when)
                rec["firstSeenBy"][source] = min(rec["firstSeenBy"].get(source) or when, when)
                rec["ids"].setdefault(source, row["id"])
                rec["lastSeen"].setdefault(source, when)
                return rec, False
        if created:
            old = self._relist_of(cm, hk, mls, source, row["id"], when)
            key = self._new_key(cm, mls, hk, source, row["id"]) if not place else self._new_key(
                cm, None, None, source, row["id"])
            rec = {"key": key, "mls": mls, "homeKey": hk, "ids": {}, "urls": {}, "firstSeen": when, "lastSeen": {},
                   "firstSeenBy": {}, "sourcePrices": {}, "priceChangedAt": {}, "prices": [], "status": "active",
                   "sourceStatus": {}, "misses": {}, "removedBetween": None, "removals": [], "spans": [[when, None]],
                   "relistOf": (old["key"] if old else archived) if (old and old["key"] or archived) != key else None,
                   "leftCensored": None, "censorBasis": None,
                   **{field: None for field in FACTS}}
            self.records[cm][key] = rec
            self._save(cm, rec, created=True)
            self._event(cm, key, "first_seen", when, source, price=price, mls=mls)
            if old is not None or archived:
                self._event(cm, key, "relisted", when, source, old=old["key"] if old else archived,
                            oldMls=old.get("mls") if old else self.archived[cm][archived].get("mls"), newMls=mls)
        elif rec.get("status") == "removed":
            rec["removals"].append(rec["removedBetween"])
            rec["removedBetween"], rec["status"], rec["misses"] = None, "active", {}
            rec["spans"].append([when, None])
            self._event(cm, rec["key"], "relisted", when, source, old=rec["key"], sameNumber=True)
        elif rec.get("status") == "pending":
            rec["status"], rec["misses"] = "active", {}
            self._event(cm, rec["key"], "status_change", when, source, field="watch", old="pending", new="active")
        else:
            rec["misses"].pop(source, None)
        if mls and not rec.get("mls"):
            rec["mls"] = mls
        if hk and not rec.get("homeKey"):
            rec["homeKey"] = hk
        if place:
            rec["placeKey"] = place
        if row.get("priceLow") is not None:   # a rent range: kept per source, never a unit's price change
            ranges = rec.setdefault("rentRanges", {}).setdefault(source, [])
            span = [row["priceLow"], row.get("priceHigh", row["priceLow"])]
            if not ranges or ranges[-1][1:] != span:
                ranges.append([day] + span)
        rec["ids"][source] = row["id"]
        if row.get("url"):
            rec["urls"][source] = row["url"]
        rec["lastSeen"][source] = max(rec["lastSeen"].get(source) or "", when)
        rec["firstSeenBy"].setdefault(source, when)
        rec["firstSeen"] = min(rec["firstSeen"], when)
        for field in FACTS:
            if row.get(field) not in (None, ""):
                rec[field] = row[field]
        history = rec["sourcePrices"].setdefault(source, [])
        if price is not None and (not history or history[-1][1] != price):
            if history:
                rec["priceChangedAt"][source] = when
            history.append([day, price])
        current = self.listing_price(rec)
        if current is not None and (not rec["prices"] or rec["prices"][-1][1] != current):
            if rec["prices"]:
                self._event(cm, rec["key"], "price_change", when, source, old=rec["prices"][-1][1], new=current)
            rec["prices"].append([day, current])
        status = row.get("status")
        if status and rec["sourceStatus"].get(source) not in (None, status):
            self._event(cm, rec["key"], "status_change", when, source, field="status",
                        old=rec["sourceStatus"][source], new=status)
        if status:
            rec["sourceStatus"][source] = status
        self._add_index(self._index(cm), rec)
        return rec, created

    def _absences(self, cm, source, when, seen):
        city = cm.split("/")[0]
        for rec in self.records.get(cm, {}).values():
            if (rec.get("status") == "removed" or source not in rec["lastSeen"] or rec["key"] in seen
                    or rec["lastSeen"][source] >= when):
                continue   # seen at or after this (late-arriving) read: this read says nothing about it
            self._save(cm, rec)
            misses = rec["misses"].setdefault(source, [])
            if misses and (when <= misses[-1] or local_day(misses[-1], city) == local_day(when, city)
                           or _when(when) - _when(misses[-1]) < timedelta(hours=MISS_MIN_HOURS)):
                continue   # out of order, the same day, or too soon after the last miss: neither counts nor resets
            misses.append(when)
            self._event(cm, rec["key"], "absent_clean", when, source, count=len(misses))
            if rec["status"] == "active":
                rec["status"] = "pending"
            if all(len(rec["misses"].get(s) or []) >= self.absent_reads.get(s, ABSENT_READS) for s in rec["lastSeen"]):
                last = max(rec["lastSeen"].values())
                after = [m for s in rec["lastSeen"] for m in rec["misses"].get(s) or [] if m > last]
                if not after:
                    continue
                first_miss = min(after)
                rec["status"], rec["removedBetween"] = "removed", [last, first_miss]
                rec["spans"][-1][1] = last
                self._event(cm, rec["key"], "removed", when, None, between=[last, first_miss])

    # ---- views --------------------------------------------------------------------------------------------------
    def clean_days(self, source, city, mode, strict=False):
        """Days with a clean read (strict, for health) or a clean read or a sweep that counts (for days listed)."""
        return sorted({local_day(r["start"], city) for r in self.reads if r["source"] == source and r["city"] == city
                       and r["mode"] == mode and (r["outcome"] == "clean" or (not strict and r.get("counts")))})

    def listing_view(self, cm, rec, clean_days=None, latest_read=None):
        """A record as the owner reads it, plus daysListed (clean-read days inside its listed spans) and the censoring
        flags (left: already listed when watching began, true/false/"unknown"; right: not yet removed)."""
        city, mode = cm.split("/")
        last = max(rec["lastSeen"].values())
        spans = [(local_day(a, city), local_day(b or last, city)) for a, b in rec.get("spans") or [[rec["firstSeen"], None]]]
        days = set()
        for source in rec["lastSeen"]:
            for d in (clean_days or {}).get(source) or self.clean_days(source, city, mode):
                if any(a <= d <= b for a, b in spans):
                    days.add(d)
        out = {k: v for k, v in rec.items() if k != "misses"}
        out["price"] = rec["prices"][-1][1] if rec.get("prices") else None
        out["pending"] = rec.get("status") == "pending"
        if latest_read is None:
            latest_read = {}
            for r in self.reads:
                if r["city"] == city and r["mode"] == mode:
                    latest_read[r["source"]] = max(latest_read.get(r["source"], ""), r["start"])
        latest = max([latest_read.get(s, "") for s in rec["lastSeen"]] + [last])
        out["stale"] = rec.get("status") != "removed" and _when(latest) - _when(last) > timedelta(days=STALE_DAYS)
        out["daysListed"] = len(days)
        out["censored"] = {"left": rec.get("leftCensored"), "right": rec.get("status") != "removed"}
        return out

    def write_views(self, out):
        out = Path(out)
        (out / "state").mkdir(parents=True, exist_ok=True)
        for name, rows in (("reads.jsonl", self.reads), ("events.jsonl", self.events)):
            with open(out / name, "w") as f:
                for row in rows:
                    f.write(json.dumps(row, separators=(",", ":")) + "\n")
        for cm, recs in self.records.items():
            city, mode = cm.split("/")
            days = {s: self.clean_days(s, city, mode) for s in {s for r in recs.values() for s in r["lastSeen"]}}
            latest = {}
            for r in self.reads:
                if r["city"] == city and r["mode"] == mode:
                    latest[r["source"]] = max(latest.get(r["source"], ""), r["start"])
            listings = sorted((self.listing_view(cm, r, days, latest) for r in recs.values()),
                              key=lambda r: r["firstSeen"], reverse=True)
            (out / "state" / f"{city}-{mode}.json").write_text(json.dumps(
                {"city": city, "mode": mode, "listings": listings,
                 **{s: sum(r["status"] == s for r in listings) for s in ("active", "pending", "removed")}},
                separators=(",", ":")))


def compact(root, now=None, warn=None):
    """Fold the segments of every month before the last into a new snapshot, once COMPACT_LAG_DAYS of the next month
    have passed. Exactly one workflow compacts (the rental workflow when REALIST_RENT_WATCH is on, else the Data
    pipeline). It replays the previous snapshot and those segments only (one copy in memory), and refuses (returns
    None) while any file is unreadable but not yet quarantined (see Watch.note_unreadable), so history is never folded
    away incomplete; a quarantined file is left out of the snapshot's list, so every later run still tries it and warns.
    Archived (moved with their events to archive/<cutoff>-<id>.json.gz, a pointer kept in the live state so a
    re-sighting restores the history): listings removed more than ARCHIVE_DAYS before the cutoff, and, where the
    listings are only ever sampled (never swept, so never removed), listings unseen for SAMPLE_ARCHIVE_DAYS. A listing
    that was swept and never removed stays live (flagged stale in the views). Folded segments and superseded snapshots
    are then deleted from this directory (the vault keeps its copies). Returns the snapshot path or None."""
    root, now = Path(root), now or datetime.now(timezone.utc)
    warn = warn or (lambda text: print(f"listing watch: {text}", file=sys.stderr))
    cutoff = (now - timedelta(days=COMPACT_LAG_DAYS)).astimezone(timezone.utc).strftime("%Y-%m")
    if any(p.name >= cutoff for p in (root / "snapshots").glob("*.json.gz")):
        return None
    folded = Watch(root, warn, upto=cutoff)
    counts = dict(folded.sources)   # failure counts may sit in segments newer than the months being folded
    for path in folded._segments():
        if path.parent.name >= cutoff:
            try:
                for slot, record in (_read_gz(path).get("sources") or {}).items():
                    if slot.startswith("file:") and (record.get("updatedAt") or "") >= ((counts.get(slot) or {}).get("updatedAt") or ""):
                        counts[slot] = record
            except Exception:
                pass
    if folded.blocking(counts):
        warn("not compacted this run: a file is unreadable (it is quarantined after "
             f"{QUARANTINE_RUNS} runs)")
        return None
    covered, bad = set(folded.covers), set(folded.unreadable()) | set(folded.held)
    old = [p for p in folded._segments() if p.parent.name < cutoff and p.name not in covered and p.name not in bad]
    if not old:
        return None
    start = datetime.fromisoformat(cutoff + "-01T00:00:00+00:00")
    limit, sample_limit = _iso(start - timedelta(days=ARCHIVE_DAYS)), _iso(start - timedelta(days=SAMPLE_ARCHIVE_DAYS))
    swept = {f"{r['city']}/{r['mode']}" for r in folded.reads if r["scope"] != "sample"}
    archived, name = {}, f"{cutoff}-{secrets.token_hex(4)}.json.gz"
    for cm, recs in folded.records.items():
        for key, r in list(recs.items()):
            removed_long_ago = r.get("status") == "removed" and (r.get("removedBetween") or [None, ""])[1] < limit
            sampled_long_ago = cm not in swept and max(r["lastSeen"].values(), default="") < sample_limit
            if removed_long_ago or sampled_long_ago:
                archived.setdefault(cm, {})[key] = recs.pop(key)
                folded.archived.setdefault(cm, {})[key] = {"file": name, "mls": r.get("mls"),
                                                            "homeKey": r.get("homeKey"), "ids": r.get("ids") or {}}
    gone = {(f"{e['city']}/{e['mode']}", e["key"]) for e in folded.events} & {(cm, k) for cm, ks in archived.items() for k in ks}
    events = [e for e in folded.events if (f"{e['city']}/{e['mode']}", e["key"]) not in gone]
    if archived:
        _write_gz(root / "archive" / name,
                  {"version": VERSION, "cutoff": cutoff, "records": archived,
                   "events": [e for e in folded.events if (f"{e['city']}/{e['mode']}", e["key"]) in gone]})
    path = root / "snapshots" / f"{cutoff}-{secrets.token_hex(4)}.json.gz"
    _write_gz(path, {"version": VERSION, "cutoff": cutoff, "writtenAt": _iso(now), "covers": folded.covers + [p.name for p in old],
                     "state": {"reads": folded.reads, "events": events, "records": folded.records,
                               "archived": folded.archived, "sources": folded.sources, "codes": folded.codes}})
    for p in old:
        p.unlink()
    for p in (root / "snapshots").glob("*.json.gz"):
        if p != path:
            p.unlink()   # superseded
    return path


def peek_cooldowns(root):
    """{slot: coolUntil} from a watch directory without replaying it (for the for-sale harvester's start)."""
    root, found = Path(root), {}
    files = sorted((root / "snapshots").glob("*.json.gz"))[-1:] + sorted((root / "segments").glob("*/*.json.gz"))
    for path in files:
        try:
            data = _read_gz(path)
        except (OSError, ValueError, EOFError):
            continue
        sources = (data.get("state") or {}).get("sources") or data.get("sources") or {}
        for slot, record in sources.items():
            if isinstance(record, dict) and record.get("coolUntil"):
                found[slot] = max(found.get(slot) or "", record["coolUntil"])
    return found


# ---- health (the only public output) ---------------------------------------------------------------------------

def _count(read):
    return read["total"] if isinstance(read.get("total"), (int, float)) else read.get("rowsSeen")


def harvest_cooldowns(output):
    """{(source, city, mode): coolUntil} from the for-sale harvester's <output>/<city>/harvest-state.json files."""
    out = {}
    for city in CITIES:
        try:
            state = json.loads((Path(output) / city / "harvest-state.json").read_text())
        except (OSError, ValueError):
            continue
        for slot, record in (state.get("publishers") or {}).items():
            source, _, mode = slot.partition(":")
            if (mode or "for_sale") not in HARVEST_MODES:
                continue   # a retired harvest job ("trulia:rent"): its old cool-down is not this reader's
            if isinstance(record, dict) and record.get("coolUntil"):
                out[(source, city, mode or "for_sale")] = record["coolUntil"]
    return out


def health(watch, now, modes=None, min_clean_days=MIN_CLEAN_DAYS, cooldowns=None):
    """Per source code, city and mode: days read cleanly in the last 7 and 30, last clean read, cool-down, warnings.
    Counts and dates only: no name, link or listing."""
    groups = {}
    for read in watch.reads:
        if not modes or read["mode"] in modes:
            groups.setdefault((read["source"], read["city"], read["mode"]), []).append(read)
    out = []
    for (source, city, mode), reads in sorted(groups.items(), key=lambda kv: (watch.code(kv[0][0]), kv[0][1:])):
        today = now.astimezone(ZoneInfo(CITIES[city][2])).date()
        clean = set(watch.clean_days(source, city, mode, strict=True))
        last7 = {(today - timedelta(days=n)).isoformat() for n in range(7)}
        last30 = {(today - timedelta(days=n)).isoformat() for n in range(30)}
        cleans = [r for r in reads if r["outcome"] == "clean"]
        cool = max(watch.cooling(source, mode, now) or "", (cooldowns or {}).get((source, city, mode)) or "")
        entry = {"source": watch.code(source), "city": city, "mode": mode,
                 "cleanDays7": len(clean & last7), "cleanDays30": len(clean & last30),
                 "lastClean": cleans[-1]["start"] if cleans else None, "firstRead": reads[0]["start"],
                 "lastRead": reads[-1]["start"],
                 "lastOutcome": reads[-1]["outcome"], "coolUntil": cool if cool > _iso(now) else None, "warnings": []}
        if (now - _when(reads[0]["start"])).days >= 7 and entry["cleanDays7"] < min_clean_days:
            entry["warnings"].append(f"read cleanly on {entry['cleanDays7']} of the last 7 days")
        counted = [r for r in reads if r["outcome"] not in ("refused", "failed", "not_found") and _count(r) is not None]
        if counted:
            latest = counted[-1]
            since = _iso(_when(latest["start"]) - timedelta(days=7))
            prior = [_count(r) for r in counted[:-1] if r["start"] >= since and r["scope"] == latest["scope"]]
            if prior:
                median = statistics.median(prior)
                if median and _count(latest) < (1 - ROWS_DROP) * median:
                    entry["warnings"].append(f"rows {_count(latest)} vs 7-day median {median:g}")
        out.append(entry)
    return {"generatedAt": _iso(now), "minCleanDays": min_clean_days, "sources": out}


def check_public(text):
    """Problems that would make a public file unsafe: a source name, host or link."""
    low = text.lower()
    problems = []
    for key, source in all_sources().items():
        names = {key, key.replace("_", " "), key.replace("_", ""), str(getattr(source, "NAME", "")).lower()}
        host = str(getattr(source, "HOST", "")).lower()
        names |= {host.split("://")[-1], host.split("://")[-1].replace("www.", "").split(".")[0]}
        for name in names - {""}:
            if len(name) > 3 and name.lower() in low:
                problems.append(f"names a source ({name})")
    if "http" in low or "www." in low:
        problems.append("contains a link")
    return problems


# ---- the rental reader (plain HTTP, or the shared browser session where a source needs it) ---------------------

def watch_sources(city, mode):
    return [key for key, source in all_sources().items()
            if city in ((getattr(source, "WATCH", {}) or {}).get(mode) or {}).get("paths", {})]


def plan_scope(watch, source, city, mode, now, requested="auto"):
    """Full sweeps on SWEEP_WEEKDAYS (Monday and Thursday, local time), incremental reads otherwise. A scheduled sweep
    that did not count for absences is retried the next day (not within 20 hours of an attempt, which is saved before
    a sweep starts so a killed sweep counts), until one counts or the next scheduled day arrives. A source that only
    publishes a sample of its index is always read as a sample: it can add price history but never shows absence."""
    spec = ((getattr(source_module(source), "WATCH", {}) or {}).get(mode) or {}) if source in all_sources() else {}
    if spec.get("sample"):
        return "sample"
    if requested in ("full", "incremental"):
        return requested
    if spec.get("fullEveryRun"):
        return "full"   # a small source: every run reads it all, so every run can count for absences
    today = now.astimezone(ZoneInfo(CITIES[city][2])).date()
    due = next(today - timedelta(days=n) for n in range(7) if (today - timedelta(days=n)).weekday() in SWEEP_WEEKDAYS)
    fulls = [r for r in watch.reads if r["source"] == source and r["city"] == city and r["mode"] == mode and r["scope"] == "full"]
    if any(r.get("counts") and local_day(r["start"], city) >= due.isoformat() for r in fulls):
        return "incremental"
    attempts = [r["start"] for r in fulls] + [(watch.sources.get(f"watch:{source}:{mode}") or {}).get("fullAttemptAt") or ""]
    if max(attempts) and now - _when(max(attempts)) < timedelta(hours=20):
        return "incremental"
    return "full"


def estimate_pages(watch, source, city, mode):
    """Pages a full sweep should take, from the last read that recorded its page size and total (None if unknown)."""
    for r in reversed(watch.reads):
        if (r["source"], r["city"], r["mode"]) == (source, city, mode) and r.get("pageSize") and isinstance(r.get("total"), int):
            return math.ceil(r["total"] / r["pageSize"])
    return None


def _component(mode):
    return {"rent": "harvest.rent", "sold": "harvest.sold"}.get(mode, "harvest.sale")


def _say(log, mode, outcome, kind, reason, city, code, stage, **counts):
    """One run-log line (engine/runlog.py) through `log`, the source named by its code; counted for the run report."""
    runlog.event(_component(mode), outcome, kind, reason, city, code, stage, quiet=True, **counts)
    log(runlog.text(_component(mode), outcome, kind, reason, city, code, stage, **counts))


REFUSAL_REASONS = {"403": "http_403", "429": "http_429", "robots": "robots_disallow", "crawl-delay": "crawl_delay"}


def read_code(read):
    """(OUTCOME, kind, reason) of a recorded read for the run log."""
    outcome = read.get("outcome")
    if outcome == "clean":
        return "OK", None, None
    if outcome == "refused" or read.get("refusal"):
        return "REFUSED", "refused", REFUSAL_REASONS.get(str(read.get("refusal") or ""), "captcha")
    word = "PARTIAL" if outcome == "partial" else "FAILED"
    if outcome == "not_found":
        return word, "navigation", "gone"
    why, error = read.get("why") or "", read.get("error")
    if "page cap" in why:
        return word, "limit", "cap"
    if why == "time budget" or error == "time budget":
        return word, "limit", "time_limit"
    if error:
        return (word, *runlog.classify(error))
    if outcome == "failed":
        return word, "server", "no_answer"   # no page read
    return word, "data", "validation"        # read, but a check on the result failed (total, pages, end)


def drop_counts(dropped):
    """The drop counts as run-log numbers (counts only, never a listing)."""
    return {k: int(v) for k, v in (dropped or {}).items() if v and re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,30}", str(k))}


def watch_source(watch, key, city, mode, load=fetch, pause=time.sleep, robots=None, scope="auto",
                 clock=lambda: datetime.now(timezone.utc), log=None, budget=SWEEP_BUDGET, monotonic=time.monotonic,
                 zip_lookup=None, max_pages=None, ignore_cooling=False):
    """Read one source's index for a city and mode, one page at a time, and record the read. Returns the read row,
    or None when the source is cooling down after a refusal."""
    log = log or (lambda text: print(text, flush=True))
    source = source_module(key)
    spec = source.WATCH[mode]
    code = watch.code(key)
    started = clock()
    cooling = watch.cooling(key, mode, started)
    if cooling and not ignore_cooling:
        _say(log, mode, "SKIPPED", "refused", "cooling_down", city, code, "read", until=cooling)
        return None
    first_url = source.watch_url(city, mode, 1)
    interval = float(spec.get("interval", WATCH_INTERVAL))
    if robots is not None:
        asked = robots.crawl_delay(first_url)
        if asked is not None and not asked <= MAX_CRAWL_DELAY:
            read = watch.record_read(key, city, mode, "incremental", started, clock(), refusal="crawl-delay",
                                     error=f"robots.txt asks for {asked} s between requests")
            _say(log, mode, "REFUSED", "refused", "crawl_delay", city, code, "read", delay=asked)
            return read
        interval = max(interval, asked or 0)
    scope = plan_scope(watch, key, city, mode, started, scope)
    slot = f"watch:{key}:{mode}"
    estimate = estimate_pages(watch, key, city, mode)
    if scope == "full" and estimate and interval * estimate > budget:
        # The Crawl-delay makes a sweep longer than its budget: refuse the sweep up front (it would only ever be
        # partial), and read the newest pages instead.
        watch.record_read(key, city, mode, "full", started, clock(), refusal="crawl-delay",
                          error="a full sweep cannot finish within the time budget at this Crawl-delay")
        _say(log, mode, "SKIPPED", "limit", "time_limit", city, code, "full", pages=estimate, gap=interval,
             budgetMinutes=budget / 60)
        scope = "incremental"
    if scope == "full":   # saved before the sweep, so a sweep killed by the job timeout still counts as an attempt
        watch.set_source(slot, started, fullAttemptAt=_iso(started))
        watch.commit(started)
    record = dict(watch.sources.get(slot) or {})
    known = watch.known_ids(key, city, mode) if scope == "incremental" else set()
    rows, pages_read, total, total_end, expected, page_size = {}, 0, None, None, None, None
    dropped = {}   # why the source's pages left cards out (a source that reports it: counts only, never a listing)
    refusal = error = why = None
    not_found = reached_end = False
    max_pages = max_pages or spec.get("maxPages") or (FULL_MAX_PAGES if scope == "full" else INCREMENTAL_MAX_PAGES)
    api = bool(spec.get("api") and hasattr(load, "json") and hasattr(source, "watch_api_url")
               and hasattr(source, "watch_json"))
    search_page = source.watch_url(city, mode, 1)
    page = None
    if api:
        if robots is not None and not robots.allowed(search_page):
            refusal, error = "robots", "robots.txt disallows the search page"
        else:
            try:
                page = load(search_page)   # mint the browser session and its token/cookies
                if hasattr(load, "wait") and getattr(source, "API_WAIT_MS", 0):
                    load.wait(source.API_WAIT_MS)
                if hasattr(load, "page"):
                    human.scroll(load.page, 1)
                    human.settle(load)
            except Blocked as exc:
                refusal, error = str(exc.code or "bot-check"), exc
                note_failure(record, started, exc)
            except HTTPError as exc:
                not_found, error = exc.code in (404, 410), exc
            except SOURCE_ERRORS as exc:
                error = exc
    t0 = monotonic()

    def absorb(parsed):
        nonlocal pages_read, total, total_end, page_size
        pages_read += 1
        page_rows = parsed["rows"]
        for reason, n in (parsed.get("dropped") or {}).items():
            dropped[reason] = dropped.get(reason, 0) + int(n or 0)
        if "cards" in parsed:
            dropped["cards"] = dropped.get("cards", 0) + int(parsed["cards"] or 0)
        if total is None:
            total = parsed.get("total")
        total_end = parsed.get("total", total_end)
        fresh = [r for r in page_rows if str(r["id"]) not in rows]
        for row in page_rows:
            rows.setdefault(str(row["id"]), {**row, "rank": len(rows)})
        if page_size is None:
            page_size = len(page_rows)
        return page_rows, fresh

    if hasattr(source, "watch_session") and refusal is None and error is None:
        # A source that drives its own pagination (a browser page that clicks "next", or several partitions read as
        # one sweep). It returns the pages it read and its own refusal/error/end state.
        result = source.watch_session(load=load, city=city, mode=mode, scope=scope, known=known, pause=pause,
                                      robots=robots, interval=interval, budget=budget, monotonic=monotonic, log=log,
                                      max_pages=max_pages)
        for parsed in result.get("pages") or []:
            absorb(parsed)
        if result.get("total") is not None:
            total = result["total"]
        if scope == "incremental":
            total = total_end = None   # a partial pass over partitions has no meaningful whole-index total
        else:
            total_end = total
        refusal = result.get("refusal")
        error = result.get("error")
        why = result.get("why")
        not_found = bool(result.get("notFound"))
        reached_end = bool(result.get("reachedEnd"))
        expected = result.get("expected", pages_read)
        if refusal and result.get("refusalExc") is not None:
            note_failure(record, started, result["refusalExc"])
    else:
        number = 1
        while refusal is None and error is None:
            if number > max_pages:
                if spec.get("sample"):
                    reached_end, expected = True, pages_read
                else:
                    why = "page cap"
                break
            if number > 1 and monotonic() - t0 + interval > budget:
                error, why = "time budget", "time budget"
                break
            url = source.watch_api_url(city, mode, number) if api else source.watch_url(city, mode, number)
            if robots is not None and not robots.allowed(url):
                refusal, error = "robots", f"robots.txt disallows page {number}"
                break
            if number > 1:
                human.delay(pause, interval, spec.get("jitter", 0))
            try:
                if api:
                    payload = load.json(url, page_url=search_page, method=getattr(source, "API_METHOD", "GET"),
                                        headers=source.watch_api_headers(page, city, mode, number),
                                        body=source.watch_api_body(city, mode, number))
                    parsed = source.watch_json(payload, city, mode, number)
                else:
                    parsed = source.watch_page(load(url), city, mode)
            except Blocked as exc:
                refusal, error = str(exc.code or "bot-check"), exc
                note_failure(record, started, exc)   # starts the cool-down (live_listings.COOL_DOWN_HOURS)
                break
            except HTTPError as exc:
                not_found, error = exc.code in (404, 410) and number == 1, exc
                break
            except SOURCE_ERRORS as exc:
                error = exc   # a network error, or a page that did not parse
                break
            page_rows, fresh = absorb(parsed)
            has_next = parsed.get("hasNext")   # the page's own pagination, when the adapter reads it
            if (not page_rows or (number > 1 and not fresh) or has_next is False
                    or (has_next is None and len(page_rows) < page_size)):
                reached_end = True   # no next page, or an empty, repeated or (without pagination) short page
                expected = pages_read
                break
            if scope == "full" and number == 1 and not estimate and isinstance(total, int) and page_rows:
                needed = math.ceil(total / len(page_rows)) - 1
                if interval * needed > budget - (monotonic() - t0):
                    refusal, error = "crawl-delay", "a full sweep cannot finish within the time budget at this Crawl-delay"
                    break
            if scope == "incremental":
                counted = [r for r in page_rows if not r.get("pinned")]
                if counted and all(str(r["id"]) in known for r in counted):
                    expected = pages_read
                    break
            if spec.get("restEvery") and number % int(spec["restEvery"]) == 0:
                human.delay(pause, float(spec.get("restFor", 30)), 0.15)   # a longer pause every N pages
            number += 1
    if expected is None:
        expected = pages_read + 1
    if pages_read and not rows and refusal is None and error is None:
        error, why = "no listings kept", "no listings kept"   # pages read, every card left out: not a clean read
    for row in rows.values():
        if zip_lookup and row.get("address") and not row.get("zip"):
            found = zip_lookup(row["address"])   # only a ZIP the city's records give for that one street address
            if found:
                row["zip"] = found
        ago = row.pop("updatedAgo", None)
        if isinstance(ago, (int, float)):
            row["updatedAt"] = _iso(started - timedelta(seconds=ago))
    if refusal is None and error is None:
        note_success(record, started, len(rows))
    elif refusal is None:
        record["failures"] = record.get("failures", 0) + 1
        record["lastError"] = str(error)[:300]
    if dropped:   # private (the encrypted vault): what the last read left out and why
        record["lastDropped"] = {"at": _iso(started), **dropped}
    watch.set_source(slot, started, **record)
    if refusal not in (None, "robots", "crawl-delay"):   # a refusal by the site: every reader of the host pauses
        watch.set_source(f"host:{key}", started, coolUntil=record.get("coolUntil"))
    read = watch.record_read(key, city, mode, scope, started, clock(), list(rows.values()), expected, pages_read,
                             total, refusal, error, not_found, total_end, reached_end, why, page_size,
                             spec.get("slack"), spec.get("absentReads"))
    if read is None:
        _say(log, mode, "FAILED", "data", "validation", city, code, scope, recorded=0)
        return None
    outcome, kind, reason = read_code(read)
    _say(log, mode, outcome, kind, reason, city, code, scope, pages=pages_read, listings=read["rowsSeen"],
         total=total, **drop_counts(dropped))
    return read


def zip_lookup_from(store, city):
    """A ZIP for a street address from the city records the listing cards already looked up
    (<store>/_lookups/<city>_address_records.json, engine.listing_cards.AddressRecords): only when every record at
    that street address has one and the same ZIP; otherwise None (the listing then stays un-merged). No network."""
    try:
        data = json.loads((Path(store) / "_lookups" / f"{city}_address_records.json").read_text()).get("addresses") or {}
    except (OSError, ValueError, AttributeError):
        return None
    from .listing_analysis import normalize_address

    def lookup(address):
        key = normalize_address(address, city)
        entry = data.get(f"{key[0]} {key[1]}") if key else None
        zips = {str(p.get("zip") or "")[:5] for p in (entry or {}).get("parcels") or [] if isinstance(p, dict)} - {""}
        return zips.pop() if len(zips) == 1 else None
    return lookup


def warn(health_doc):
    prefix = "::warning::" if os.environ.get("GITHUB_ACTIONS") else "warning: "
    for entry in health_doc["sources"]:
        for text in entry["warnings"]:
            print(f"{prefix}listing watch {entry['city']} {entry['mode']} source {entry['source']}: {text}", file=sys.stderr)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    read = sub.add_parser("read", help="read every source that declares a watch for the city and mode")
    read.add_argument("--watch", type=Path, required=True)
    read.add_argument("--city", choices=CITIES, default="philadelphia")
    read.add_argument("--mode", choices=("rent", "for_sale", "sold"), default="rent")
    read.add_argument("--scope", choices=("auto", "incremental", "full"), default="auto")
    read.add_argument("--budget-minutes", type=float, default=SWEEP_BUDGET / 60)
    read.add_argument("--total-minutes", type=float, help="time limit for the whole run, shared by its sources")
    read.add_argument("--source", action="append", help="read only this source (repeatable); default: every source")
    read.add_argument("--max-pages", type=int, help="stop each read after this many pages (a manual diagnostic)")
    read.add_argument("--store", type=Path, help="data-branch checkout, for ZIP codes of addresses that lack one")
    views = sub.add_parser("views", help="write reads.jsonl, events.jsonl and state/<city>-<mode>.json (private)")
    views.add_argument("--watch", type=Path, required=True)
    views.add_argument("--out", type=Path, required=True)
    hl = sub.add_parser("health", help="write the public health summary (source codes only) and print warnings")
    hl.add_argument("--watch", type=Path, required=True)
    hl.add_argument("--out", type=Path, required=True)
    hl.add_argument("--mode", action="append", choices=("rent", "for_sale", "sold"))
    hl.add_argument("--min-clean-days", type=int, default=MIN_CLEAN_DAYS)
    hl.add_argument("--harvest-output", type=Path, help="the for-sale harvester's output, for its cool-downs")
    cp = sub.add_parser("compact", help="fold old months into a snapshot (the rental workflow only: one writer)")
    cp.add_argument("--watch", type=Path, required=True)
    sc = sub.add_parser("snapshot-covers", help="list the segments a snapshot includes (fails if it is not readable)")
    sc.add_argument("file", type=Path)
    chk = sub.add_parser("check-public", help="fail if a public file names a source or holds a link")
    chk.add_argument("files", type=Path, nargs="+")
    args = parser.parse_args(argv)
    try:
        return _run(args)
    except Exception as exc:   # one coded line: a traceback would print module paths that name sources
        print(f"listing watch {args.command}: stopped ({type(exc).__name__})", file=sys.stderr)
        return 1


def event(args, outcome, kind, reason, code, stage, **counts):
    """A run-log line for the read command (engine/runlog.py): the source by its code only."""
    runlog.event(_component(args.mode), outcome, kind, reason, args.city, code, stage, **counts)


def _coded_warn(text):
    prefix = "::warning::" if os.environ.get("GITHUB_ACTIONS") else "warning: "
    print(f"{prefix}listing watch: {text}", file=sys.stderr)


def fallback_reason(read, failure, fallback):
    """Why a plain read should be retried with the browser, or None. `technical` retries a timeout, network or parse
    failure, never a refusal (403/429/bot check, robots.txt), a source still cooling down after one, or a sweep that
    recorded a refusal part-way; `always` (the owner's explicit opt-in) also retries a refusal; `off` never does."""
    if fallback not in ("technical", "always"):
        return None
    if failure is not None:
        return "refusal" if isinstance(failure, Blocked) and fallback == "always" else (
            None if isinstance(failure, Blocked) else "technical")
    if read is None:
        return "refusal" if fallback == "always" else None   # cooling down after an earlier refusal
    outcome = read.get("outcome")
    if outcome == "refused":
        return "refusal" if fallback == "always" else None
    if read.get("refusal") and fallback != "always":
        return None   # refused part-way: not a technical fault
    if outcome == "failed":
        return "technical"
    if outcome == "partial" and read.get("error") and read["error"] != "time budget":
        return "technical"   # a parse/network failure, not a page cap or a changed total
    return None


def _run(args):
    now = datetime.now(timezone.utc)
    if args.command == "read":
        from .photo_hold import Robots
        watch = Watch(args.watch, warn=_coded_warn)
        keys = watch_sources(args.city, args.mode)
        if args.source:
            unknown = sorted(set(args.source) - set(all_sources()))
            if unknown:
                print(f"listing watch: unknown source {unknown[0]}", file=sys.stderr)
                return 2
            keys = [key for key in keys if key in set(args.source)]
        configured = {part.strip() for part in os.environ.get("REALIST_RENT_WATCH_SOURCES", "").split(",")
                      if part.strip()}
        if configured:
            unknown = sorted(configured - set(all_sources()))
            if unknown:
                print(f"listing watch: unknown source in REALIST_RENT_WATCH_SOURCES: {unknown[0]}", file=sys.stderr)
                return 2
            keys = [key for key in keys if key in configured]
        if not keys:
            print(f"listing watch: no source declares a {args.mode} watch for {args.city}", flush=True)
        robots = Robots()
        zips = zip_lookup_from(args.store, args.city) if args.store else None
        transport = os.environ.get("REALIST_LISTING_TRANSPORT", "http").strip().lower()
        browser_available = transport in ("patchright", "browser")
        configured_browser = (os.environ.get("REALIST_RENT_WATCH_BROWSER_SOURCES") or "").strip()
        if not configured_browser:   # unset, or set to nothing (an unset repository variable arrives as "")
            browser_sources = set(BROWSER_SOURCES)
        else:
            browser_sources = {part.strip() for part in configured_browser.split(",") if part.strip()}
            unknown = sorted(browser_sources - set(all_sources()))
            if unknown:
                print(f"listing watch: unknown source in REALIST_RENT_WATCH_BROWSER_SOURCES: {unknown[0]}",
                      file=sys.stderr)
                return 2
        fallback = os.environ.get("REALIST_RENT_WATCH_FALLBACK", "technical").strip().lower()
        if fallback not in ("off", "technical", "always"):
            print(f"listing watch: unknown REALIST_RENT_WATCH_FALLBACK value; using technical", file=sys.stderr)
            fallback = "technical"
        # A source paused for plain HTTP (live_listings.PAUSED: it refused every plain read) is read only with the
        # browser, whatever the variable says; without the browser it is not read, so it cannot earn a cool-down.
        for key in [key for key in keys if key in PAUSED]:
            if browser_available:
                browser_sources.add(key)
            else:   # not read without the browser transport
                event(args, "SKIPPED", "limit", "paused", watch.code(key), "read")
                keys = [k for k in keys if k != key]
        # Plain sources first, then the browser sources. Each is saved on its own, so a browser fault cannot lose
        # the plain sweep. A plain technical failure can be retried with the browser; a refusal only when the owner
        # explicitly selected the `always` fallback.
        plain_keys = [key for key in keys if key not in browser_sources]
        plain_keys.sort(key=lambda key: 0 if key == "coldwell_banker" else 1 if key == "ocf" else 2)
        ordered = plain_keys + [key for key in keys if key in browser_sources]
        deadline = time.monotonic() + args.total_minutes * 60 if args.total_minutes else None
        path = None
        for key in ordered:
            budget = args.budget_minutes * 60
            if deadline is not None:
                budget = min(budget, deadline - time.monotonic())
                if budget < MIN_SOURCE_BUDGET:
                    event(args, "SKIPPED", "limit", "time_limit", watch.code(key), "read")
                    continue
            used_browser = browser_available and key in browser_sources
            read, failure = None, None
            try:
                if used_browser:
                    from .listing_sources.browser import browser_loader
                    with browser_loader() as session:
                        read = watch_source(watch, key, args.city, args.mode, load=session, robots=robots,
                                            scope=args.scope, budget=budget, zip_lookup=zips,
                                            max_pages=args.max_pages)
                else:
                    source = all_sources().get(key)
                    referer = source.watch_url(args.city, args.mode, 1) if source and hasattr(source, "watch_url") else None
                    tls = os.environ.get("REALIST_RENT_HTTP_TLS", "").strip().lower()
                    load = None
                    if tls and tls not in ("off", "none"):
                        try:
                            # A TLS identity uses its own fixed, matching UA; do not mix it with the rotating pool.
                            load = TlsSession(referer=referer, impersonate=tls)
                        except Exception as exc:   # plain HTTP instead
                            event(args, "FAILED", "internal", type(exc).__name__, watch.code(key), "tls")
                    read = watch_source(watch, key, args.city, args.mode,
                                        load=load or Session(referer=referer, user_agent=rent_user_agent(key)),
                                        robots=robots, scope=args.scope, budget=budget, zip_lookup=zips,
                                        max_pages=args.max_pages)
            except Exception as exc:   # the kind and class only: the message can name the source or a link
                failure = exc
                found = runlog.classify(exc)
                event(args, None, *(found if found[0] != "internal" else ("internal", type(exc).__name__)),
                      watch.code(key), "read")
            reason = None if used_browser else fallback_reason(read, failure, fallback)
            if reason:
                if not browser_available:
                    event(args, "SKIPPED", "navigation", "browser_launch", watch.code(key), "fallback")
                else:
                    event(args, "OK", None, None, watch.code(key), "fallback", started=1,
                          refusal=int(reason == "refusal"))
                    if deadline is not None:
                        budget = min(args.budget_minutes * 60, deadline - time.monotonic())
                    if budget < MIN_SOURCE_BUDGET:
                        event(args, "SKIPPED", "limit", "time_limit", watch.code(key), "fallback")
                    else:
                        fallback_scope = read.get("scope") if read else args.scope
                        try:
                            from .listing_sources.browser import browser_loader
                            with browser_loader() as session:
                                watch_source(watch, key, args.city, args.mode, load=session, robots=robots,
                                             scope=fallback_scope, budget=budget, zip_lookup=zips,
                                             max_pages=args.max_pages, ignore_cooling=True)
                        except Exception as exc:
                            found = runlog.classify(exc)
                            event(args, None, *(found if found[0] != "internal" else ("internal", type(exc).__name__)),
                                  watch.code(key), "fallback")
            runlog.flush()
            path = watch.commit() or path
        watch.note_unreadable(datetime.now(timezone.utc))
        path = watch.commit() or path
        print(f"listing watch: {'new segment' if path else 'nothing new'}", flush=True)
        runlog.summary()
        return 0
    if args.command == "compact":
        snap = compact(args.watch, now, warn=_coded_warn)
        print(f"listing watch: {'a month compacted' if snap else 'nothing to compact'}", flush=True)
        return 0
    if args.command == "snapshot-covers":
        snap = _read_gz(args.file)
        if not isinstance(snap.get("state"), dict) or not isinstance(snap.get("covers"), list):
            raise ValueError("not a snapshot")
        print("\n".join(snap["covers"]))
        return 0
    if args.command == "views":
        Watch(args.watch, warn=_coded_warn).write_views(args.out)
        return 0
    if args.command == "health":
        doc = health(Watch(args.watch, warn=_coded_warn), now, set(args.mode or []) or None, args.min_clean_days,
                     harvest_cooldowns(args.harvest_output) if args.harvest_output else None)
        text = json.dumps(doc, indent=1)
        problems = check_public(text)
        if problems:
            print("listing watch: health summary not written (it would name a source or hold a link)", file=sys.stderr)
            return 1
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text + "\n")
        warn(doc)
        return 0
    bad = 0
    for path in args.files:
        if check_public(path.read_text()):
            bad += 1
            print("listing watch: a public file would name a source or hold a link", file=sys.stderr)
    return 1 if bad else 0


if __name__ == "__main__":
    runlog.begin()
    sys.exit(main())
