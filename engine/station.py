"""Harvest stations: the for-sale listing harvest runs in more than one place, each site read by one of them at a time.

    python3 -m engine.station plan                                   which station reads which site, and where
    python3 -m engine.station run --station home --workdir DIR       a station's job (resumable; touch DIR/STOP to stop)
    python3 -m engine.station run --station home --workdir DIR --dry-run
                                                                     everything but requests to listing sites and the push
    python3 -m engine.station absorb --stations DIR --output harvested-listings
                                                                     GitHub: take in the other stations' latest results
    python3 -m engine.station export --output harvested-listings --to store/stations/github
                                                                     GitHub (the Data pipeline): its own cool-downs, sealed
    python3 -m engine.station check DIR --station home              the public guard over one station's folder

A station is a place the harvest runs: `github` (the hosted runners, .github/workflows/listings.yml, HOSTED) and `home`
(a plain local job on the owner's machine). `home` is the primary reader of every for-sale site in every place
(PRIMARY_STATION); `github` is the standby. ASSIGNMENTS, below, can pin a site to a station by hand (one line). Adding a
station adds no requests: while a station is fresh, its sites are read there only.

Only the for-sale harvest moves. Sold reading (`--mode sold`, the Data pipeline), the rental watch, the photo jobs, the
summaries and publishing stay on GitHub. The Data pipeline runs `absorb` too before its listing reads, so they follow
the same rule; and in a place with no sold reader (where a sold run would read for sale instead) its sold run reads
nothing at all while a station is fresh (live_listings.SALE_FALLBACK_HELD), and reads for sale as before when none is.

The standby rule (`skipped`). Each GitHub harvest first runs `absorb`, then leaves alone, per place, the sites a station
says it reads there (its drop's site list), as long as that station delivered within STALE_HOURS (8.5: it runs every
RUN_EVERY_HOURS, 8, so one missed run is enough for GitHub to step in). A site the station does not read (not
assigned to it, or not readable with its transport: without the browser a station reads only the plain-HTTP sites) is
read by GitHub as usual. When the station is stale (off, or its drop cannot be opened) GitHub reads every site again
on its normal schedule; and while it stays stale, the schedule watchdog (.github/scripts/watchdog.py) starts a GitHub
harvest whenever none ran for RUN_EVERY_HOURS, so the cloud keeps reading every ~8 hours, not only at its cron slots.
Per-site staleness by "last good read" is not used: each run reads one site per place (the rotation), so a healthy
site is read only every few runs. A site in STANDBY_NEVER is never read by GitHub (it refuses GitHub's address:
reading it there would only earn a refusal that then rests it at home too).

Refusals and stations (the ethics line). A refusal is recorded by the station that met it and rests the site there
under the normal cool-down. A site that refuses its station is NOT handed to another station to get around it: a
resting site stays in the station's site list, so GitHub keeps leaving it alone while the station is fresh; and every
cool-down travels both ways, slot for slot, so the two addresses behave as one station: the station's cool-downs (search
and backfill) ride in its drop and are copied into GitHub's record (absorb, also from a stale drop), and GitHub's own
(its standby reads, the pipeline's sold reads, its backfill) are sealed by the Data pipeline into
stations/github/drop.tgz.gpg (`export`) and copied into the station's record before each run. A rest is never
shortened and never longer than the longest cool-down (COOL_DOWN_HOURS from now). There is no automatic failover on a
refusal, no proxy pool and no address rotation. Moving a site between stations is a hand-made, committed change.

How results travel. GitHub keeps its harvest output in the sealed Actions cache, which no other machine can write.
A station keeps its output in its own working folder (outside the repository) and, after each run, delivers to the
public `data` branch only, under stations/<name>/:
  heartbeat.json   when it last delivered, and counts; never a site's name, a link or any text
  <20 hex>.gpg     one sealed file per part of its results, named by a keyed hash (the station key) of the part, so
                   the names say nothing: each site's snapshot per place, the backfill pages read since the previous
                   delivery per place (kept BACKFILL_KEEP_DAYS), and its state (cool-downs, backfill pace, per-site
                   records, the sites it reads per place). Each is an xz tar sealed with gpg (AES-256) exactly as the
                   Actions cache is. A part is rewritten only when its content changed, so an unchanged site adds
                   nothing to the branch's history.
Each station writes only its own folder, with an ordinary (never forced) commit on top of the latest `data`, fetching
and retrying when the push is rejected; `data` history is never rewritten. Before each push the station runs the same
publish guards the pipeline runs plus this module's own check (`check_folder`).

`absorb` opens each part it has not opened before (ABSORBED keeps their digests), copies in the snapshots of the
station's sites (newer than GitHub's own only; a drop cannot touch another station's sites), its backfill pages (newer
wins), its cool-downs and its per-site records (for the source status and the reader repair), and records which
stations it took in. A part that cannot be opened means the station is not taken in this run: GitHub reads its sites.

Overlap. A site is read by GitHub and by its station in the same period only while a station that was stale comes
back: its first delivery and GitHub's next run (at most one GitHub run). Each reads at its normal pace. To keep that
small, GitHub's drop also carries, per place, when GitHub last read each of the station's sites, for reads in the last
OTHER_READ_HOURS (`export`); the station leaves alone, per place, a site GitHub read that recently and after its own
last read there (note_recent, RECENT, `skipped`). GitHub needs no such rule: a station's reads are always older than
STALE_HOURS when GitHub reads its sites. What remains: a GitHub run that starts while a late station run is still
reading (the station's delivery comes at the end of its run), and a GitHub read not yet exported (the Data pipeline
exports after each harvest).

The GitHub token: pushes use the machine's own git credential helper. This module never reads, prints, logs or stores a
token. The station key (REALIST_STATION_KEY, see read_key) comes from the environment or a station-key file (owner-readable
only) and is handed to gpg through a pipe, never on a command line, in a log or in a file this module writes.
"""
import argparse
import fcntl
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import live_listings as feed
from . import runlog

# ---- the table: which station reads which site ---------------------------------------------------------------------
HOSTED = "github"            # the hosted harvest: the standby, and the only station that is not a local job
PRIMARY_STATION = "home"     # reads every for-sale site not listed in ASSIGNMENTS
STATIONS = (HOSTED, PRIMARY_STATION)
# site key -> station, hand-made only (see the module docstring); never changed by code, never on a refusal.
# One line pins a site, e.g. "trulia": "github" leaves it to the hosted harvest alone.
ASSIGNMENTS = {}
# Sites GitHub never reads, not even as the standby: they refuse its runners' addresses.
STANDBY_NEVER = {"movoto": "answers 403 to GitHub's runners in all three of its places"}
STALE_HOURS = 8.5       # a station whose last delivery is older than this is off: GitHub reads its sites again
                        # (one missed run is enough: the station delivers every RUN_EVERY_HOURS, a run takes ~15 min)
CLOCK_SKEW_HOURS = 1    # a delivery dated further ahead than this is not believed (a wrong clock would else keep it fresh)
RUN_EVERY_HOURS = 8     # the job's own schedule: three for-sale runs a day, like the hosted harvest
OTHER_READ_HOURS = 4    # a station coming back leaves alone, per place, a site GitHub read this recently (note_recent)
# The station's backfill budget: the hosted harvest's own (listings.yml BACKFILL; a test keeps the two equal).
# Philadelphia first. How hard each site is leaned on is BACKFILL_PACE in live_listings, per site (platform) and
# place: at a station's address a site starts on its slowest row and earns its way up (live_listings.PACE_START_SLOW).
BACKFILL = "philadelphia=60,chicago=15,nyc=15,san-francisco=10,alameda=10,norfolk=10"
BACKFILL_KEEP_DAYS = 7  # a delivery's new backfill pages stay on the branch this long (GitHub takes them in sooner)

FOLDER = "stations"     # on the data branch
HEARTBEAT, DROP = "heartbeat.json", "drop.tgz.gpg"   # DROP: GitHub's exported cool-downs (and a station's older format)
UNIT = re.compile(r"[0-9a-f]{20}\.gpg")              # one sealed part of a station's results
ABSORBED = "stations-absorbed.json"
RECENT = "stations-recent.json"   # in a station's output: GitHub's recent reads of its sites (note_recent)
HEARTBEAT_FIELDS = ("station", "schema", "deliveredAt", "places", "snapshots", "rests")
SNAPSHOT_NAMES = ("new-listings.json", "new-sold-listings.json")
RESTS = "rests.json"    # the state part: cool-downs, backfill pace, per-site records, the sites read per place
DROP_MAX_BYTES = 64_000_000   # per file in a drop, and for all of a station's parts together
MEMBER = re.compile(r"sources/([a-z_]+)/([a-z-]+)/(new-listings\.json|new-sold-listings\.json)")
# the station's backfill reads of its own sites' pages, per place: all of them (older format) or those new at one delivery
OVERLAY = re.compile(r"backfill/([a-z-]+)(?:/(\d{8}T\d{4}))?\.json")
PUSH_ATTEMPTS = 4
# a run-log line (engine/runlog.py) whose outcome is not OK
RUNLOG_PROBLEM = re.compile(r"^(?:::warning::)?\[[a-z.]+\] \S+ \S+ \S+ (?:PARTIAL|SKIPPED|REFUSED|FAILED) ")
# publisher record fields that are not copied between stations (the stored error text never leaves the sealed copies
# either way; it is copied only inside the encrypted drop, as GitHub's own cache holds it)
RECORD_SKIP = ("restedFor",)


def now_utc():
    return datetime.now(timezone.utc)


def station_of(key):
    return ASSIGNMENTS.get(key, PRIMARY_STATION)


def sites_of(station):
    return sorted(k for k in feed.PROVIDERS if station_of(k) == station)


def places_of(station):
    return [c for c in feed.CITIES if any(c in getattr(feed.PROVIDERS[k], "PATHS", feed.CITIES) for k in sites_of(station))]


def http_only(key):
    return bool(getattr(feed.PROVIDERS.get(key), "HTTP_ONLY", False))


def readable(station, transport):
    """The sites `station` reads with `transport`. A local station reads a browser site only with the browser
    transport (the hosted harvest reads them so; over plain HTTP several answer with a bot check, which would rest
    the site everywhere): without it, only the plain-HTTP sites (HTTP_ONLY)."""
    sites = sites_of(station)
    if station != HOSTED and transport != "patchright":
        sites = [k for k in sites if http_only(k)]
    return sites


def sites_read(station, transport):
    """{place: [sites]} the station reads there with `transport` (as live_listings.eligible would, in a public build)."""
    paused = set(feed.PAUSED) - ({"trulia"} if transport == "patchright" else set())
    out = {}
    for city in feed.CITIES:
        keys = [k for k in readable(station, transport)
                if city in getattr(feed.PROVIDERS[k], "PATHS", feed.CITIES)
                and "for_sale" in feed.source_modes(feed.PROVIDERS[k]) and k not in paused
                and not feed.publishing.withheld(k, city, True)]
        if keys:
            out[city] = keys
    return out


def repair_station(key):
    """The station the reader repair treats a site as read by: `github` when GitHub's address may read it (the repair
    job fetches from there), else the site's own station (STANDBY_NEVER: it refuses GitHub's runners)."""
    return HOSTED if station_of(key) == HOSTED or key not in STANDBY_NEVER else station_of(key)


def fresh(delivered_at, now):
    """True when a delivery is under STALE_HOURS old (and not dated in the future: see CLOCK_SKEW_HOURS)."""
    try:
        at = datetime.fromisoformat(delivered_at)
        return now - timedelta(hours=STALE_HOURS) < at <= now + timedelta(hours=CLOCK_SKEW_HOURS)
    except (TypeError, ValueError):
        return False


def _when(text):
    try:
        at = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    return at if at.tzinfo else None


def last_read(record):
    """The latest read of a site in a place by a harvest-state record: its in-depth read or its light read."""
    times = [t for t in (_when(record.get("lastAttemptAt")), _when(record.get("lightAt"))) if t]
    return max(times) if times else None


def read_lately(at, now):
    """True when a read at `at` (a datetime) is under OTHER_READ_HOURS old (and not dated in the future)."""
    return at is not None and now - timedelta(hours=OTHER_READ_HOURS) < at <= now + timedelta(hours=CLOCK_SKEW_HOURS)


def recent_reads(output, now):
    """{(place, site)} GitHub read lately, after this station's own last read there (RECENT, from note_recent)."""
    out = set()
    for item in feed.read_snapshot(Path(output) / RECENT).get("reads") or []:
        if (isinstance(item, list) and len(item) == 3 and item[0] in feed.CITIES and item[1] in feed.PROVIDERS
                and read_lately(_when(item[2]), now)):
            out.add((item[0], item[1]))
    return out


def read_absorbed(output):
    return feed.read_snapshot(Path(output) / ABSORBED).get("stations") or {}


def taken_fresh(output, now):
    """{station: its record} for each station other than GitHub that the last absorb took in and whose delivery is
    still under STALE_HOURS old: while one is, GitHub stands back (skipped; and the sold run reads no for-sale
    fallback: live_listings.SALE_FALLBACK_HELD)."""
    return {name: record for name, record in read_absorbed(output).items()
            if name in STATIONS and name != HOSTED and isinstance(record, dict)
            and fresh(record.get("deliveredAt"), now)}


def skipped(station, output, now, transport=None):
    """What `station` must not read this run, for live_listings.STATION_SKIP: site keys (everywhere) and (place,
    site) pairs. A local station leaves out every site it does not read with its transport. GitHub leaves out
    STANDBY_NEVER and, per place, the sites each station its last absorb took in reads there, while that station's
    last delivery is under STALE_HOURS old (a site resting there after a refusal included). A local station also
    leaves out, per place, a site GitHub read in the last OTHER_READ_HOURS after the station's own last read there
    (recent_reads: GitHub stood in while the station was away)."""
    if station not in STATIONS:
        raise ValueError(f"unknown station {station!r}; known: {', '.join(STATIONS)}")
    if station != HOSTED:
        mine = readable(station, transport or feed.transport_name())
        return {k for k in feed.PROVIDERS if k not in mine} | recent_reads(output, now)
    out = {k for k in STANDBY_NEVER if station_of(k) != HOSTED}
    for name, record in taken_fresh(output, now).items():
        sites = record.get("sites")
        if not isinstance(sites, dict):   # a drop from before per-place lists: every site assigned to it, everywhere
            out |= {k for k in feed.PROVIDERS if station_of(k) == name}
            continue
        for city, keys in sites.items():
            if city in feed.CITIES and isinstance(keys, list):
                out |= {(city, k) for k in keys if k in feed.PROVIDERS and station_of(k) == name}
    return out


# ---- the key and the seal (gpg, the same format as .github/scripts/sealed-cache.sh) -------------------------------

def read_key(workdir=None):
    """The key the stations seal their deliveries with: REALIST_STATION_KEY from the environment, else
    <workdir>/station-key, else ~/realist-station/station-key (each file refused unless only its owner can read it).

    It is a key of its own, so a station's machine never holds REALIST_CACHE_KEY, which also opens the rental
    history and the listing cache. Where no station key is set, the older arrangement still works: REALIST_CACHE_KEY
    from the environment or a `cache-key` file in the same two folders. Both sides must hold the same key; if they
    do not, the delivery does not open and GitHub reads every site itself."""
    for variable, name in (("REALIST_STATION_KEY", "station-key"), ("REALIST_CACHE_KEY", "cache-key")):
        key = os.environ.get(variable, "")
        if key:
            return key
        paths = ([Path(workdir) / name] if workdir is not None else []) + [Path.home() / "realist-station" / name]
        for path in paths:
            if not path.is_file():
                continue
            if path.stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO):
                raise PermissionError(f"{path} must be readable by its owner only (chmod 600)")
            found = path.read_text().strip()
            if found:
                return found
    return None


def _gpg(args, data, key, tries=2):
    """gpg with the key on a pipe (never a command line); no passphrase cache, so a wrong key always fails. A failed
    call is tried once more (gpg's agent can stumble when started), then raises ValueError."""
    for attempt in range(tries):
        read_end, write_end = os.pipe()
        os.write(write_end, key.encode())
        os.close(write_end)
        try:
            done = subprocess.run(["gpg", "--batch", "--quiet", "--yes", "--no-tty", "--no-symkey-cache",
                                   "--pinentry-mode", "loopback", "--passphrase-fd", str(read_end)] + args,
                                  input=data, capture_output=True, pass_fds=(read_end,), timeout=300)
        finally:
            os.close(read_end)
        if done.returncode == 0:
            return done.stdout
        if b"bad session key" in done.stderr or b"decryption failed" in done.stderr:
            break   # the wrong key: trying again changes nothing
    raise ValueError("gpg failed (wrong key or damaged file)")


S2K_COUNT = "65011712"   # gpg's largest key-stretching count, given here so gpg never asks its agent to calibrate one


def seal(data, key):
    # the content is already xz-compressed (pack): gpg's own compression would only cost time
    return _gpg(["--symmetric", "--cipher-algo", "AES256", "--compress-algo", "none", "--s2k-count", S2K_COUNT,
                 "--output", "-"], data, key)


def unseal(data, key):
    return _gpg(["--decrypt", "--output", "-"], data, key)


def looks_sealed(data):
    """An OpenPGP symmetric-key packet first (old format tag 3: 0x8c-0x8f, new format: 0xc3), never plain text."""
    return bool(data) and (data[0] in (0x8C, 0x8D, 0x8E, 0x8F, 0xC3))


def unit_name(logical, key):
    """The public file name of one part: a keyed hash of its name in the drop, so the branch never says which site or
    place a part holds."""
    return hmac.new(key.encode(), logical.encode(), hashlib.sha256).hexdigest()[:20] + ".gpg"


# ---- the drop -------------------------------------------------------------------------------------------------------

def _active(until, now):
    return isinstance(until, str) and until > now.isoformat()


def drop_files(output, station, transport="patchright", since=None, now=None):
    """{path in the drop: bytes}: the snapshots of the sites it reads with `transport`, the backfill pages of those
    sites read after `since` (all with None) per place, and RESTS (its state: cool-downs and records of all its sites,
    so a rest follows a site even when the station no longer reads it)."""
    output, files, now = Path(output), {}, now or now_utc()
    mine, reading = set(sites_of(station)), set(readable(station, transport))
    for key in sorted(reading):
        for city in feed.CITIES:
            for name in SNAPSHOT_NAMES:
                path = output / "sources" / key / city / name
                if path.is_file():
                    files[f"sources/{key}/{city}/{name}"] = path.read_bytes()
    rests, records, paces = {}, {}, {}
    stamp = f"{now:%Y%m%dT%H%M}"
    for city in feed.CITIES:
        state = feed.read_snapshot(output / city / "harvest-state.json")
        for slot, record in (state.get("publishers") or {}).items():
            if slot.split(":")[0] not in mine or not isinstance(record, dict):
                continue
            records.setdefault(city, {})[slot] = {k: v for k, v in record.items() if k not in RECORD_SKIP}
            if record.get("coolUntil"):
                rests.setdefault(city, {})[slot] = {"coolUntil": record["coolUntil"], "blocks": record.get("blocks") or 0}
        pace = (state.get("backfill") or {}).get("pace") or {}
        mine_pace = {k: r for k, r in pace.items() if isinstance(r, dict) and
                     any(feed.pace_key(s) == k for s in mine)}
        if mine_pace:
            paces[city] = mine_pace
        pages = (feed.read_snapshot(output / city / feed.BACKFILL_FILE).get("pages") or {})
        new = {u: d for u, d in pages.items() if isinstance(d, dict) and d.get("provider") in reading
               and (since is None or str(d.get("readAt") or "") > since)}
        if new:
            files[f"backfill/{city}/{stamp}.json"] = json.dumps({"pages": new}, sort_keys=True).encode()
    files[RESTS] = json.dumps({"station": station, "rests": rests, "records": records, "pace": paces,
                               "sites": sites_read(station, transport)}, sort_keys=True).encode()
    return files


def newest_read(files):
    """The latest readAt among the backfill pages in `files` (the next delivery sends only pages read after it)."""
    newest = ""
    for path, data in files.items():
        if OVERLAY.fullmatch(path):
            for d in (json.loads(data).get("pages") or {}).values():
                newest = max(newest, str(d.get("readAt") or ""))
    return newest or None


def pack(files):
    """An xz tar of `files` that is byte-identical for identical contents (fixed times, owners and order)."""
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:xz", preset=9) as tar:
        for name in sorted(files):
            info = tarfile.TarInfo(name)
            info.size, info.mtime, info.mode = len(files[name]), 0, 0o600
            tar.addfile(info, io.BytesIO(files[name]))
    return raw.getvalue()


def unpack(data, limit=None):
    """{path: bytes} from a drop's tar (xz, or gzip in the older format), keeping only regular files named like a
    snapshot, a backfill part or the rests file. `limit`: bytes still allowed (DROP_MAX_BYTES by default)."""
    out, total, limit = {}, 0, DROP_MAX_BYTES if limit is None else limit
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as tar:
        for member in tar:   # read into memory only, never extracted to disk: a name cannot point outside
            if not member.isfile() or member.size > DROP_MAX_BYTES:
                continue
            if member.name == RESTS or MEMBER.fullmatch(member.name) or OVERLAY.fullmatch(member.name):
                total += member.size
                if total > limit:
                    raise ValueError("the drop is larger than DROP_MAX_BYTES")
                out[member.name] = tar.extractfile(member).read()
    return out


def digest(data):
    return hashlib.sha256(data).hexdigest()


# ---- the public guard ----------------------------------------------------------------------------------------------

def identity_words():
    """Words that would name a listing site: every reader's key and display name."""
    words = set(feed.PROVIDERS)
    words |= {str(getattr(m, "NAME", "")).lower() for m in feed.PROVIDERS.values() if getattr(m, "NAME", "")}
    return {w for w in words if len(w) >= 3}


def check_folder(folder, station):
    """Problems (strings) with one station's folder before it is pushed to the public data branch. A reading station's
    folder holds its heartbeat and sealed parts; GitHub's holds only its sealed cool-downs (DROP)."""
    folder, problems = Path(folder), []
    if not folder.is_dir():
        return [f"{folder}: missing"]
    allowed = (lambda n: n == DROP) if station == HOSTED else (lambda n: n in (HEARTBEAT, DROP) or UNIT.fullmatch(n))
    for f in sorted(p for p in folder.rglob("*")):
        rel = f.relative_to(folder).as_posix()
        if f.is_symlink() or f.is_dir() or (f.is_file() and not allowed(rel)):
            problems.append(f"{folder}/{rel}: not allowed in a station folder (only {HEARTBEAT} and sealed parts)")
        elif rel != HEARTBEAT and f.is_file() and not looks_sealed(f.read_bytes()[:1]):
            problems.append(f"{folder}/{rel}: not encrypted")
    beat = folder / HEARTBEAT
    if station != HOSTED and not beat.is_file():
        problems.append(f"{folder}/{HEARTBEAT}: missing")
    elif beat.is_file():
        text = beat.read_text(errors="replace")
        try:
            doc = json.loads(text)
        except ValueError:
            doc = None
        if not isinstance(doc, dict) or set(doc) - set(HEARTBEAT_FIELDS) or doc.get("station") != station:
            problems.append(f"{folder}/{HEARTBEAT}: unexpected fields or station")
        lowered = text.lower()
        named = sorted(w for w in identity_words() if re.search(r"\b" + re.escape(w) + r"\b", lowered))
        if named or "http" in lowered or "/" in lowered:
            problems.append(f"{folder}/{HEARTBEAT}: names a site or holds a link")
    # the pipeline's own guards, over the same folder
    from . import photo_hold
    from .listing_sources import publishing
    problems += photo_hold.check_published(folder)
    problems += publishing.check_public([folder], sorted({c for p in publishing.SWITCH.values() for c in p}), True)
    return problems


# ---- GitHub's side: take in the other stations' drops -------------------------------------------------------------

def open_folder(folder, key, seen=()):
    """({path: bytes} from every sealed file in `folder` not in `seen` (digests), the digests opened, failures)."""
    files, opened, failed, total = {}, [], 0, 0
    for path in sorted(p for p in Path(folder).glob("*.gpg") if p.name == DROP or UNIT.fullmatch(p.name)):
        data = path.read_bytes()
        d = digest(data)
        if d in seen:
            continue
        try:
            part = unpack(unseal(data, key), DROP_MAX_BYTES - total)
        except (ValueError, OSError, tarfile.TarError, EOFError, subprocess.TimeoutExpired):
            failed += 1
            continue
        total += sum(len(v) for v in part.values())
        files.update(part)
        opened.append(d)
    return files, opened, failed


def absorb(stations_dir, output, now=None, key=None, log=print):
    """Take in each station's parts not opened before: its sites' snapshots (when newer), backfill pages, cool-downs
    and per-site records, and GitHub's own exported cool-downs; write <output>/ABSORBED. A station is taken in (GitHub
    then leaves its sites alone) only when its heartbeat is fresh and every part opens. Returns {station: record}."""
    now, output, stations_dir = now or now_utc(), Path(output), Path(stations_dir)
    key = key if key is not None else read_key()
    before = feed.read_snapshot(output / ABSORBED)
    seen = {n: set(v) for n, v in (before.get("seen") or {}).items() if isinstance(v, list)}
    old = before.get("sites") or {}
    taken, copied, record_sites = {}, [], {}
    if key and (stations_dir / HOSTED / DROP).is_file():   # GitHub's own cool-downs from the pipeline (export)
        files, opened, failed = open_folder(stations_dir / HOSTED, key, seen.get(HOSTED, ()))
        rested = apply_rests(output, HOSTED, set(feed.PROVIDERS), files.get(RESTS), now) if files else 0
        rested += apply_pace(output, set(feed.PROVIDERS), files.get(RESTS), now) if files else 0
        seen[HOSTED] = set(opened) or seen.get(HOSTED, set())
        if files or failed:
            log(_line("FAILED" if failed else "OK", "data" if failed else None, "validation" if failed else None,
                      HOSTED, "absorb", rests=rested))
    for name in STATIONS:
        if name == HOSTED:
            continue
        folder = stations_dir / name
        beat = feed.read_snapshot(folder / HEARTBEAT)
        if not beat:
            continue
        if not key:
            log(_line("SKIPPED", "data", "validation", name, "absorb", noKey=1))
            continue
        files, opened, failed = open_folder(folder, key, seen.get(name, ()))
        present = {digest(p.read_bytes()) for p in folder.glob("*.gpg")}
        seen[name] = (seen.get(name, set()) & present) | set(opened)
        mine = set(sites_of(name))
        snaps = kept = 0
        for path, data in files.items():
            match = MEMBER.fullmatch(path)
            if not match or match[1] not in mine or match[2] not in feed.CITIES:
                continue   # a drop carries only its own station's sites; anything else is ignored
            try:
                theirs = json.loads(data)
            except ValueError:
                continue
            target = output / path
            ours = feed.read_snapshot(target)
            if isinstance(theirs, dict) and str(theirs.get("asOf") or "") > str(ours.get("asOf") or ""):
                feed.write_snapshot(target, theirs)
                snaps += 1
                copied.append([match[1], match[2]])
            else:
                kept += 1
        filled = sum(merge_overlay(output, m[1], mine, data) for path, data in sorted(files.items())
                     if (m := OVERLAY.fullmatch(path)) and m[1] in feed.CITIES)
        # cool-downs are taken from any drop that opens, fresh or stale: a rest only ever lengthens GitHub's own
        records = apply_records(output, name, mine, files.get(RESTS), now)
        rested = apply_rests(output, name, mine, files.get(RESTS), now)
        rested += apply_pace(output, mine, files.get(RESTS), now)
        sites = _sites(files.get(RESTS))
        if sites is None:
            sites = old.get(name)   # the state part was opened before and has not changed
        record_sites[name] = sites
        if failed:
            log(_line("FAILED", "data", "validation", name, "absorb", parts=failed))
            continue
        if not fresh(beat.get("deliveredAt"), now):
            # each line: the station's name in the site field; GitHub reads its sites as usual unless it is taken in
            log(_line("SKIPPED", None, None, name, "absorb", stale=1, delivered=beat.get("deliveredAt"), rests=rested))
            continue
        taken[name] = {"deliveredAt": beat["deliveredAt"], "absorbedAt": now.isoformat(), "sites": sites}
        log(_line("OK", None, None, name, "absorb", delivered=beat["deliveredAt"], snapshots=snaps, oursNewer=kept,
                  backfillPages=filled, rests=rested, records=records,
                  sitesLeft=sum(len(v) for v in (sites or {}).values()) if isinstance(sites, dict) else len(mine)))
    feed.write_snapshot(output / ABSORBED, {"at": now.isoformat(), "stations": taken, "copied": copied,
                                            "sites": {k: v for k, v in record_sites.items() if v is not None},
                                            "seen": {n: sorted(v) for n, v in seen.items()}})
    return taken


def _sites(raw):
    try:
        sites = json.loads(raw).get("sites") if raw else None
    except (ValueError, AttributeError):
        return None
    if isinstance(sites, dict) or raw is None:
        return sites
    return "all"   # a state part from before per-place lists: every site assigned to the station (`skipped`)


def _line(outcome, kind, reason, name, stage, error=None, **counts):
    """A run-log line for a station (engine/runlog.py): counted for the run report, returned for the caller's log."""
    runlog.event("station", outcome, kind, reason, "", name, stage, quiet=True, **counts)   # no place: "-"
    text = runlog.text("station", outcome, kind, reason, "", name, stage, **counts)
    return text + (f" error={error}" if error and runlog.TOKEN.fullmatch(error) else "")


def merge_overlay(output, city, mine, raw):
    """Add a station's backfill reads of its own sites' pages to <city>/BACKFILL_FILE (newer read wins), so the
    merge lays them over those homes as it does GitHub's own. Returns the pages added or replaced."""
    try:
        theirs = (json.loads(raw).get("pages") or {})
    except (ValueError, AttributeError):
        return 0
    if not isinstance(theirs, dict):
        return 0
    path = Path(output) / city / feed.BACKFILL_FILE
    doc = feed.read_snapshot(path)
    pages, n = doc.setdefault("pages", {}), 0
    for url, got in theirs.items():
        if not isinstance(got, dict) or got.get("provider") not in mine:
            continue
        if str(got.get("readAt") or "") > str((pages.get(url) or {}).get("readAt") or ""):
            pages[url] = got
            n += 1
    if n:
        doc.update(city=city, pages=pages)
        feed.write_snapshot(path, doc)
    return n


def _doc(raw):
    try:
        doc = json.loads(raw or b"{}")
    except ValueError:
        return {}
    return doc if isinstance(doc, dict) else {}


def _longest(now):
    return ((now or now_utc()) + timedelta(hours=max(feed.COOL_DOWN_HOURS))).isoformat()


def apply_rests(output, station, mine, raw, now=None):
    """A refusal follows the site: another station's cool-down is copied into this output's record, slot for slot
    (never shortening one). A cool-down is taken as at most the longest the harvest ever gives (COOL_DOWN_HOURS from
    now), so a wrong clock or a damaged drop cannot rest a site for good. Returns the slots changed."""
    doc = _doc(raw)
    if not isinstance(doc.get("rests") or {}, dict):
        return 0
    longest = _longest(now)
    n = 0
    for city, slots in (doc.get("rests") or {}).items():
        if city not in feed.CITIES or not isinstance(slots, dict):
            continue
        path = Path(output) / city / "harvest-state.json"
        state = feed.read_snapshot(path)
        publishers = state.setdefault("publishers", {})
        changed = False
        for slot, rest in slots.items():
            if slot.split(":")[0] not in mine or not isinstance(rest, dict):
                continue
            until = min(str(rest.get("coolUntil") or ""), longest)
            blocks = rest.get("blocks") if isinstance(rest.get("blocks"), int) else 0
            record = publishers.setdefault(slot, {})
            if until > (record.get("coolUntil") or ""):
                record["coolUntil"] = until
                record["blocks"] = max(int(record.get("blocks") or 0), blocks)
                record["restedFor"] = f"refused at the {station} station"
                changed, n = True, n + 1
        if changed:
            feed.write_snapshot(path, state)
    return n


def apply_pace(output, mine, raw, now=None):
    """The backfill's own rests follow the site too: a pace record resting longer elsewhere (a refusal met by that
    station's backfill) is copied with its strikes (never fewer) and rest (capped like apply_rests)."""
    doc = _doc(raw)
    paces = doc.get("pace") if isinstance(doc.get("pace"), dict) else {}
    keys = {feed.pace_key(k) for k in mine}
    longest, n = _longest(now), 0
    for city, pace in paces.items():
        if city not in feed.CITIES or not isinstance(pace, dict):
            continue
        path = Path(output) / city / "harvest-state.json"
        state = feed.read_snapshot(path)
        ours = state.setdefault("backfill", {}).setdefault("pace", {})
        changed = False
        for name, theirs in pace.items():
            if name not in keys or not isinstance(theirs, dict):
                continue
            until = min(str(theirs.get("restUntil") or ""), longest)
            record = ours.setdefault(name, {})
            if until > str(record.get("restUntil") or "") and until > (now or now_utc()).isoformat():
                strikes = theirs.get("strikes") if isinstance(theirs.get("strikes"), int) else 0
                record.update(restUntil=until, strikes=min(max(int(record.get("strikes") or 0), strikes),
                                                           len(feed.BACKFILL_PACE) - 1), clean=0,
                              lastRefusalAt=max(str(record.get("lastRefusalAt") or ""),
                                                str(theirs.get("lastRefusalAt") or "")))
                changed, n = True, n + 1
            if not record:
                ours.pop(name)
        if changed:
            feed.write_snapshot(path, state)
    return n


def apply_records(output, station, mine, raw, now=None):
    """A station's per-site search records (last attempt, last good read, failures and the error, cool-down) replace
    GitHub's for its own sites when they are newer, so the source status and the reader repair see the station's
    reading, and GitHub's rotation carries on where the station left off if it has to stand in. A cool-down is never
    shortened. Returns the records replaced."""
    doc = _doc(raw)
    records = doc.get("records") if isinstance(doc.get("records"), dict) else {}
    longest, n = _longest(now), 0
    for city, slots in records.items():
        if city not in feed.CITIES or not isinstance(slots, dict):
            continue
        path = Path(output) / city / "harvest-state.json"
        state = feed.read_snapshot(path)
        publishers = state.setdefault("publishers", {})
        changed = False
        for slot, theirs in slots.items():
            if slot.split(":")[0] not in mine or not isinstance(theirs, dict):
                continue
            ours = publishers.get(slot) or {}
            if (max(str(theirs.get("lastAttemptAt") or ""), str(theirs.get("lightAt") or ""))
                    <= max(str(ours.get("lastAttemptAt") or ""), str(ours.get("lightAt") or ""))):
                continue   # a light read (live_listings.read_light) is a newer record too
            new = {k: v for k, v in theirs.items() if k not in RECORD_SKIP}
            their_cool = min(str(theirs.get("coolUntil") or ""), longest)
            our_cool = str(ours.get("coolUntil") or "")
            new["coolUntil"] = max(their_cool, our_cool) or None
            their_blocks = new.get("blocks") if isinstance(new.get("blocks"), int) else 0
            if _active(our_cool, now or now_utc()) and our_cool >= their_cool:   # our own rest stays, as it was
                new["blocks"] = max(int(ours.get("blocks") or 0), their_blocks)
                if ours.get("restedFor"):
                    new["restedFor"] = ours["restedFor"]
            else:
                new["blocks"] = their_blocks
                if _active(their_cool, now or now_utc()):
                    new["restedFor"] = f"refused at the {station} station"
            publishers[slot] = new
            changed, n = True, n + 1
        if changed:
            feed.write_snapshot(path, state)
    return n


def note_recent(output, mine, raw, now):
    """From GitHub's drop (`reads`): the places and sites among `mine` GitHub read in the last OTHER_READ_HOURS and
    after this station's own last read there (its own reads, copied into GitHub's record by absorb, carry the same
    time, so they never count). Written to <output>/RECENT for `skipped`, replacing the last run's. Returns the
    number of (place, site) pairs."""
    doc = _doc(raw)
    reads = doc.get("reads") if isinstance(doc.get("reads"), dict) else {}
    out = []
    for city, sites in sorted(reads.items()):
        if city not in feed.CITIES or not isinstance(sites, dict):
            continue
        publishers = feed.read_snapshot(Path(output) / city / "harvest-state.json").get("publishers") or {}
        for key, text in sorted(sites.items()):
            at = _when(text) if isinstance(text, str) else None
            if key not in mine or not read_lately(at, now):
                continue
            ours = last_read(publishers.get(key) if isinstance(publishers.get(key), dict) else {})
            if ours is None or at > ours:
                out.append([city, key, at.isoformat()])
    feed.write_snapshot(Path(output) / RECENT, {"at": now.isoformat(), "reads": out})
    return len(out)


def export_rests(output, folder, key, now=None):
    """The Data pipeline (GitHub): its own active cool-downs (search, sold, backfill) of the sites another station
    reads, sealed into <folder>/DROP for that station (and for GitHub's next harvest: the pipeline's sold reading is
    not kept in the listings cache). Also, per place, the last for-sale read of each such site in the last
    OTHER_READ_HOURS (`reads`, for note_recent; a station's own reads copied in by absorb are among them and are told
    apart there). Rewritten only when the content changes. Returns True when the file changed."""
    now, output, folder = now or now_utc(), Path(output), Path(folder)
    others = {k for k in feed.PROVIDERS if station_of(k) != HOSTED}
    rests, paces, reads = {}, {}, {}
    for city in feed.CITIES:
        state = feed.read_snapshot(output / city / "harvest-state.json")
        for slot, record in (state.get("publishers") or {}).items():
            if slot.split(":")[0] in others and isinstance(record, dict) and _active(record.get("coolUntil"), now):
                rests.setdefault(city, {})[slot] = {"coolUntil": record["coolUntil"],
                                                    "blocks": int(record.get("blocks") or 0)}
            if slot in others and isinstance(record, dict) and read_lately(last_read(record), now):   # for sale only
                reads.setdefault(city, {})[slot] = last_read(record).isoformat()
        for name, record in ((state.get("backfill") or {}).get("pace") or {}).items():
            if (isinstance(record, dict) and _active(record.get("restUntil"), now)
                    and any(feed.pace_key(k) == name for k in others)):
                paces.setdefault(city, {})[name] = {k: record.get(k) for k in ("restUntil", "strikes", "lastRefusalAt")}
    doc = {"station": HOSTED, "rests": rests, "pace": paces}
    if reads:
        doc["reads"] = reads
    files = {RESTS: json.dumps(doc, sort_keys=True).encode()}
    path = folder / DROP
    if path.is_file():
        try:
            if unpack(unseal(path.read_bytes(), key)) == files:
                return False
        except (ValueError, OSError, tarfile.TarError, EOFError, subprocess.TimeoutExpired):
            pass   # unreadable: written anew
    folder.mkdir(parents=True, exist_ok=True)
    path.write_bytes(seal(pack(files), key))
    problems = check_folder(folder, HOSTED)
    if problems:
        path.unlink()
        raise RuntimeError("the publish guard refused GitHub's station folder: " + "; ".join(problems))
    return True


# ---- the transport --------------------------------------------------------------------------------------------------

def browser_python(workdir=None):
    """A Python that can run the browser transport (it imports patchright), or None. Tried in order:
    REALIST_STATION_PYTHON, <workdir>/venv, ~/realist-station/venv, this Python."""
    candidates = [os.environ.get("REALIST_STATION_PYTHON")]
    if workdir is not None:
        candidates.append(Path(workdir) / "venv" / "bin" / "python")
    candidates += [Path.home() / "realist-station" / "venv" / "bin" / "python", sys.executable]
    for c in candidates:
        if not c or not Path(c).is_file():
            continue
        try:
            if subprocess.run([str(c), "-c", "import patchright"], capture_output=True, timeout=60).returncode == 0:
                return str(c)
        except (OSError, subprocess.TimeoutExpired):
            continue
    return None


def default_transport(workdir=None):
    return "patchright" if browser_python(workdir) else "http"


# ---- a station's job ------------------------------------------------------------------------------------------------

class Job:
    """One station's resumable job in its working folder (outside the repository):
    output/ (its harvest output: snapshots, harvest-state.json), data/ (a git worktree of the data branch),
    state.json, station.log, harvest.log, STOP, station.pid, station.lock, and optionally cache-key and venv/."""

    def __init__(self, station, workdir, repo, dry_run=False, transport=None, log_to=None):
        if station == HOSTED or station not in STATIONS:
            raise ValueError(f"a local job runs a station other than {HOSTED!r}: one of "
                             f"{', '.join(s for s in STATIONS if s != HOSTED)}")
        self.station, self.dry_run = station, dry_run
        self.workdir, self.repo = Path(workdir).expanduser().resolve(), Path(repo).resolve()
        if self.workdir == self.repo or self.repo in self.workdir.parents:
            raise ValueError("the working folder must be outside the repository")
        self.output, self.worktree = self.workdir / "output", self.workdir / "data"
        self.state_path, self.log_path, self.stop = (self.workdir / "state.json", self.workdir / "station.log",
                                                     self.workdir / "STOP")
        self._transport = transport or os.environ.get("REALIST_LISTING_TRANSPORT") or None
        self._python = None
        self.log_to = log_to
        self.workdir.mkdir(mode=0o700, parents=True, exist_ok=True)   # its output holds publishers' text: owner only

    @property
    def transport(self):
        """patchright when a Python with the browser driver is found (browser_python), else http. Decided once."""
        if self._transport is None or (self._transport == "patchright" and self._python is None):
            found = browser_python(self.workdir) if self._transport != "http" else None
            if self._transport == "patchright" and not found:
                raise RuntimeError("the browser transport was asked for, but no Python here imports patchright")
            self._transport, self._python = ("patchright", found) if found else ("http", sys.executable)
        return self._transport

    @property
    def python(self):
        self.transport
        return self._python or sys.executable

    # -- small helpers
    def log(self, text):
        line = f"{now_utc():%Y-%m-%d %H:%M:%S}Z  {self.station}{' (dry run)' if self.dry_run else ''}  {text}"
        with self.log_path.open("a") as f:
            f.write(line + "\n")
        print(line, file=self.log_to or sys.stdout, flush=True)

    def state(self):
        return feed.read_snapshot(self.state_path)

    def save(self, s):
        feed.write_snapshot(self.state_path, s)

    def git(self, *args, cwd=None, check=True):
        # no token is ever passed or printed: the remote is the repository's own, credentials come from the helper
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
        done = subprocess.run(["git", *args], cwd=cwd or self.worktree, env=env, capture_output=True, text=True,
                              timeout=600)
        if check and done.returncode != 0:
            raise RuntimeError(f"git {args[0]} failed: {scrub(done.stderr)[-300:]}")
        return done

    # -- the data branch worktree
    def sync(self):
        """Fetch `data` (reading GitHub only) and put the worktree on its tip; the worktree holds nothing of ours
        between runs, so this never loses work."""
        self.git("fetch", "--quiet", "origin", "data", cwd=self.repo)
        if not (self.worktree / ".git").exists():
            self.git("worktree", "add", "--quiet", "--detach", str(self.worktree), "origin/data", cwd=self.repo)
        self.git("fetch", "--quiet", "origin", "data")
        self.git("reset", "--quiet", "--hard", "FETCH_HEAD")
        self.git("clean", "--quiet", "-fdx", "--", FOLDER)

    def take_in_hosted(self, key, now):
        """GitHub's own cool-downs (stations/github, from the Data pipeline) into this station's record, slot for
        slot, so a site GitHub's address was refused by (standing in, its sold reading, its backfill) rests here too."""
        path = self.worktree / FOLDER / HOSTED / DROP
        (self.output / RECENT).unlink(missing_ok=True)   # the last run's list never carries over
        if not path.is_file():
            return 0
        try:
            files = unpack(unseal(path.read_bytes(), key))
        except (ValueError, OSError, tarfile.TarError, EOFError, subprocess.TimeoutExpired) as exc:
            self.log(f"GitHub's cool-downs could not be opened ({type(exc).__name__}); none taken in")
            return 0
        mine = set(sites_of(self.station))
        n = apply_rests(self.output, HOSTED, mine, files.get(RESTS), now) + apply_pace(self.output, mine,
                                                                                       files.get(RESTS), now)
        recent = note_recent(self.output, mine, files.get(RESTS), now)
        self.log(f"GitHub's cool-downs taken in: {n} changed; {recent} site-places GitHub read in the last "
                 f"{OTHER_READ_HOURS} h left alone this run")
        return n

    # -- one harvest
    def harvest_command(self):
        cmd = [self.python, "-m", "engine.live_listings", "--mode", "for_sale", "--output", str(self.output),
               "--station", self.station, "--backfill", BACKFILL]
        env = {**os.environ, "REALIST_PUBLIC_BUILD": "1", "REALIST_LISTING_TRANSPORT": self.transport,
               "PYTHONUNBUFFERED": "1"}
        env.pop("REALIST_CACHE_KEY", None)   # the harvest never needs either key
        env.pop("REALIST_STATION_KEY", None)
        display = "no browser"
        if self.transport == "patchright":
            if env.get("REALIST_LISTING_HEADLESS"):
                display = f"REALIST_LISTING_HEADLESS={env['REALIST_LISTING_HEADLESS']}"
            elif shutil.which("xvfb-run"):   # as on GitHub: a real (headful) Chrome on a virtual display
                cmd, env["REALIST_LISTING_HEADLESS"], display = ["xvfb-run", "-a", *cmd], "0", "Chrome under xvfb"
            else:
                env["REALIST_LISTING_HEADLESS"], display = "1", "headless Chrome (no xvfb-run)"
        return cmd, env, display

    def harvest(self):
        cmd, env, _ = self.harvest_command()
        try:
            done = subprocess.run(cmd, cwd=self.repo, env=env, capture_output=True, text=True, timeout=3 * 3600)
            out = done.stdout + done.stderr
        except subprocess.TimeoutExpired:
            out = "harvest timed out after 3 h"
        with (self.workdir / "harvest.log").open("a") as f:
            f.write(f"\n===== {now_utc():%Y-%m-%d %H:%M:%S}Z\n{out}")
        for line in out.splitlines():
            # the harvest's summary lines, and its run-log lines that are not OK (engine/runlog.py)
            if (re.match(r"^[a-z-]+: .* listings via ", line) or re.match(r"^[a-z-]+ backfill: budget", line)
                    or RUNLOG_PROBLEM.match(line)):
                self.log("harvest: " + line.strip()[:240])

    def pace_line(self, now):
        """The backfill pace per place, in counts (live_listings BACKFILL_PACE): sites at full pace, slowed, resting."""
        parts = []
        for city in places_of(self.station):
            pace = (feed.read_snapshot(self.output / city / "harvest-state.json").get("backfill") or {}).get("pace") or {}
            slowed = sum(1 for r in pace.values() if isinstance(r, dict) and int(r.get("strikes") or 0))
            resting = sum(1 for r in pace.values() if isinstance(r, dict) and _active(r.get("restUntil"), now))
            parts.append(f"{city} {len(pace) - slowed} full, {slowed} slowed, {resting} resting")
        return "backfill pace: " + "; ".join(parts)

    def plan(self, now):
        """What the next harvest would try, per place, without any request (rotation and cool-downs only)."""
        feed.STATION_SKIP.clear()
        feed.STATION_SKIP.update(skipped(self.station, self.output, now, self.transport))
        old = os.environ.get("REALIST_LISTING_TRANSPORT")
        os.environ["REALIST_LISTING_TRANSPORT"] = self.transport   # what eligible() leaves out depends on it
        try:
            lines = []
            for city in places_of(self.station):
                publishers = feed.read_snapshot(self.output / city / "harvest-state.json").get("publishers") or {}
                order = feed.rotation(city, publishers, now)
                resting = [k for k in feed.eligible(city) if k not in order]
                lines.append(f"{city}: would read {', '.join(order) or 'nothing'}"
                             + (f" (resting: {', '.join(resting)})" if resting else ""))
            return lines
        finally:
            feed.STATION_SKIP.clear()
            if old is None:
                os.environ.pop("REALIST_LISTING_TRANSPORT", None)
            else:
                os.environ["REALIST_LISTING_TRANSPORT"] = old

    # -- delivery
    def deliver(self, now, key):
        s = self.state()
        files = drop_files(self.output, self.station, self.transport, s.get("backfillSentUntil"), now)
        units = {k: v for k, v in (s.get("units") or {}).items() if isinstance(v, dict)}
        cutoff = (now - timedelta(days=BACKFILL_KEEP_DAYS)).isoformat()
        folder = self.worktree / FOLDER / self.station
        doc = json.loads(files[RESTS])
        rests = len(doc.get("rests") or {})
        snapshots = [p for p in files if p.startswith("sources/")]
        heartbeat = {"station": self.station, "schema": 2, "deliveredAt": now.isoformat(),
                     "places": len({p.split("/")[2] for p in snapshots}), "snapshots": len(snapshots), "rests": rests}
        for attempt in range(1, PUSH_ATTEMPTS + 1):
            self.sync()
            folder.mkdir(parents=True, exist_ok=True)
            desired, written, sizes = {}, 0, 0
            for logical, data in sorted(files.items()):
                name, d = unit_name(logical, key), digest(data)
                desired[name] = {"logical": logical, "digest": d, "at": now.isoformat()}
                if (units.get(logical) or {}).get("digest") == d and (folder / name).is_file():
                    desired[name]["at"] = units[logical].get("at") or now.isoformat()
                    continue
                sealed = seal(pack({logical: data}), key)
                (folder / name).write_bytes(sealed)
                written, sizes = written + 1, sizes + len(sealed)
            # earlier deliveries' backfill pages stay until GitHub has surely taken them in
            for logical, u in units.items():
                if OVERLAY.fullmatch(logical) and logical not in files and str(u.get("at") or "") >= cutoff:
                    name = unit_name(logical, key)
                    if (folder / name).is_file():
                        desired[name] = {"logical": logical, **u}
            removed = 0
            for f in sorted(folder.iterdir()):
                if f.name != HEARTBEAT and f.name not in desired:
                    f.unlink()   # a part no longer produced, older backfill pages, or the older single-file drop
                    removed += 1
            (folder / HEARTBEAT).write_text(json.dumps(heartbeat, indent=1, sort_keys=True) + "\n")
            problems = check_folder(folder, self.station)
            if problems:
                for p in problems:
                    self.log(f"GUARD: {p}")
                raise RuntimeError("the publish guard refused the station folder; nothing was pushed")
            self.git("add", "-A", "--", f"{FOLDER}/{self.station}")
            if self.git("diff", "--cached", "--quiet", check=False).returncode == 0:
                self.log("nothing new to deliver")
                return True
            self.git("-c", f"user.name=realist-station-{self.station}", "-c",
                     "user.email=actions@users.noreply.github.com", "commit", "--quiet", "-m",
                     f"Station {self.station} {now:%Y-%m-%dT%H:%MZ}")
            total = sum((folder / n).stat().st_size for n in desired)
            what = (f"{written} of {len(desired)} parts written ({sizes} bytes; all parts {total} bytes), {removed} "
                    f"removed, {heartbeat['snapshots']} snapshots, {heartbeat['places']} places, {rests} places with "
                    f"a cool-down")
            if self.dry_run:
                self.log(f"would push 1 commit to data: {what}")
                return True
            pushed = self.git("push", "--quiet", "origin", "HEAD:refs/heads/data", check=False)   # never --force
            if pushed.returncode == 0:
                sent = newest_read(files)
                s.update(units={u["logical"]: {"digest": u["digest"], "at": u["at"]} for u in desired.values()},
                         lastDeliveredAt=now.isoformat(),
                         backfillSentUntil=max(filter(None, (sent, s.get("backfillSentUntil"))), default=None))
                self.save(s)
                self.log(f"delivered: {what}")
                return True
            self.log(f"push rejected (attempt {attempt}): {scrub(pushed.stderr)[-200:]}; fetching and trying again")
            time.sleep(10 * attempt)
        self.log("could not push after several attempts; the next run tries again")
        return False

    # -- the loop
    def once(self):
        now = now_utc()
        s = self.state()
        s["lastStartedAt"] = now.isoformat()
        if not self.dry_run:
            self.save(s)       # recorded first: a crash mid-run never causes an early second run
        key = read_key(self.workdir)
        if not key and not self.dry_run:
            self.log("no REALIST_STATION_KEY (environment or station-key file): nothing could be delivered, so no site "
                     "is read; GitHub keeps reading every site")
            return False
        _, _, display = self.harvest_command()
        mine = readable(self.station, self.transport)
        left = sorted(set(sites_of(self.station)) - set(mine))
        self.log(f"transport {self.transport} ({display}); reads {len(mine)} sites"
                 + (f"; left to GitHub without the browser: {', '.join(left)}" if left else ""))
        if not key:
            key = secrets.token_urlsafe(32)   # a throwaway key, never stored: shows the drop's size and the guard
            self.log("no station key here: the dry run seals with a throwaway key")
        self.sync()
        self.take_in_hosted(key, now)
        if self.dry_run:
            for line in self.plan(now):
                self.log("plan: " + line)
        else:
            self.harvest()
            self.log(self.pace_line(now_utc()))
        ok = self.deliver(now_utc(), key)
        if self.dry_run:
            self.github_view(key)
        return ok

    def github_view(self, key):
        """Dry run: what GitHub's next harvest would do with this delivery (absorb into a scratch copy)."""
        with tempfile.TemporaryDirectory() as tmp:
            lines = []
            taken = absorb(self.worktree / FOLDER, tmp, now_utc(), key, log=lines.append)
            for line in lines:
                self.log("github would: " + line)
            leave = skipped(HOSTED, tmp, now_utc())
            everywhere = sorted(k for k in leave if isinstance(k, str))
            pairs = sorted(k for k in leave if isinstance(k, tuple))
            self.log(f"github would leave out: {', '.join(everywhere) or 'no site'} everywhere, and {len(pairs)} "
                     f"site-places (stations taken in: {', '.join(taken) or 'none'})")

    def loop(self):
        with (self.workdir / "station.lock").open("w") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                print("another run of this station holds the lock; stopping", file=sys.stderr)
                return 1
            (self.workdir / "station.pid").write_text(str(os.getpid()))
            self.log(f"job started (pid {os.getpid()}); every {RUN_EVERY_HOURS} h; stop with: touch {self.stop}")
            while not self.stop.exists():
                last = self.state().get("lastStartedAt")
                due = datetime.fromisoformat(last) + timedelta(hours=RUN_EVERY_HOURS) if last else now_utc()
                if now_utc() >= due:
                    try:
                        self.once()
                    except Exception as exc:   # one bad run is logged; the next one tries again
                        self.log(f"run failed: {type(exc).__name__}: {scrub(str(exc))[:300]}")
                    continue
                for _ in range(60):
                    if self.stop.exists():
                        break
                    time.sleep(30)
            self.log("job ended (STOP file)")
        return 0


def scrub(text):
    """Anything that looks like credentials in a URL is cut before it reaches a log."""
    return re.sub(r"https://[^@\s/]*@", "https://***@", str(text or ""))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("plan", help="the table: which station reads which site, and where")
    run = sub.add_parser("run", help="a station's job")
    run.add_argument("--station", required=True, choices=[s for s in STATIONS if s != HOSTED])
    run.add_argument("--workdir", required=True, type=Path, help="working folder outside the repository")
    run.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[1])
    run.add_argument("--once", action="store_true", help="one run now, then stop")
    run.add_argument("--dry-run", action="store_true",
                     help="no request to any listing site and no push: plan, seal, guard and commit locally only")
    run.add_argument("--transport", choices=("http", "patchright"))
    ab = sub.add_parser("absorb", help="GitHub: take in the other stations' drops")
    ab.add_argument("--stations", required=True, type=Path)
    ab.add_argument("--output", required=True, type=Path)
    ex = sub.add_parser("export", help="GitHub (the Data pipeline): its own cool-downs, sealed for the other stations")
    ex.add_argument("--output", required=True, type=Path)
    ex.add_argument("--to", required=True, type=Path, help="stations/github in a data-branch checkout")
    ck = sub.add_parser("check", help="the public guard over one station's folder")
    ck.add_argument("folder", type=Path)
    ck.add_argument("--station", required=True)
    args = parser.parse_args(argv)
    if args.cmd == "plan":
        for name in STATIONS:
            sites = sites_of(name)
            print(f"{name}: {', '.join(sites) or 'no site of its own'}  (places: {', '.join(places_of(name)) or '-'})")
        print(f"{HOSTED} stands in for a stale station's sites, never for: {', '.join(sorted(STANDBY_NEVER))}")
        return 0
    if args.cmd == "absorb":
        absorb(args.stations, args.output)
        runlog.summary()
        return 0
    if args.cmd == "export":
        key = read_key()
        if not key:
            print("no REALIST_STATION_KEY: nothing exported", file=sys.stderr)
            return 0
        changed = export_rests(args.output, args.to, key)
        print(f"GitHub's cool-downs for the other stations: {'written' if changed else 'unchanged'}")
        return 0
    if args.cmd == "check":
        problems = check_folder(args.folder, args.station)
        for p in problems:
            print(p)
        return 1 if problems else 0
    job = Job(args.station, args.workdir, args.repo, args.dry_run, args.transport)
    if args.once or args.dry_run:
        return 0 if job.once() else 1
    return job.loop()


if __name__ == "__main__":
    runlog.begin()
    sys.exit(main())
