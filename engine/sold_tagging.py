"""Tag the sold-home training set (engine/sold_photos.py downloads) with the production photo tagger. Standard library.

    python3 -m engine.sold_tagging                  tag every downloaded home (resumes; waits for the downloader)
    python3 -m engine.sold_tagging --workers 3      homes tagged at a time (default 3; 1 past the slow-down mark)
    python3 -m engine.sold_tagging --limit 5        tag at most 5 more homes, then stop
    python3 -m engine.sold_tagging --status         progress, time, calls and plan usage per home
    python3 -m engine.sold_tagging --stop           ask a running tagger to finish its current homes and exit

Same labels as live
    Each home goes through ``listing_analysis.analyse_photos`` exactly as a live listing does: the same prompt
    (PROMPT_VERSION), model (DEFAULT_MODEL), photos per call, random photo labels, strict validation, find pass, crops,
    crop check and withholding. The only differences: the photos come from the home's folder instead of a publisher
    (``home_row`` gives the tagger the full gallery length and the downloader picked the same ``choose_photos``
    positions, so the prompt reads "24 of 50 in the gallery" as it would live), and Claude tags every home (no Codex
    share: Codex is logged in here, but a local run can refresh and rotate that ChatGPT login, which may be the one
    the production CODEX_AUTH_JSON secret was seeded from). Crops are cut by whatever ``load_cropper`` finds (Pillow, else ImageMagick).

Where things go (all under --dir, outside the repository)
    results/<home>.json     one home: sale and list facts from home.json, backend, model, promptVersion, timings, call
                            counts, token usage, the plan usage the CLI reported, and the validated tags with every
                            photo and defect referenced by its stable photo id (home.json ``photos[].id``) and file.
                            Each defect has ``status`` "verified" (a checked crop of a checked photo, as published live)
                            or "withheld" with ``withheldReason`` (listing_analysis.WITHHELD_REASONS).
    crops/<home>/           crops of verified defects only (others are deleted after the home is tagged).
    tagging/                state.json (failures, plan usage seen, mode), usage-ledger.jsonl (production's ledger
                            format), sold-tagging.pid, sold-tagging.log when launched with nohup, STOP (see --stop).

Resuming
    A home is done when results/<home>.json exists; it is never tagged again. A home interrupted mid-tagging (killed
    process) has no result and is tagged again from the start. A home that fails (no structured output, unreadable
    photos) is retried once in a later pass, then left out and listed in state.json. New homes are picked up as the
    downloader finishes them (home.json written); with nothing to do the tagger polls; it exits when the downloader
    (sold-photos.pid) is no longer running and every finished home is tagged or given up.

Plan usage (the same guards as production, plus a share kept free for the owner)
    The plan usage the CLI reports with every call (rate-limit events: 5-hour and weekly utilization, reset times) is
    logged to the ledger after each home. ``listing_analysis.decide_mode`` reads that ledger exactly as the production
    run does: past its slow-down marks (SLOW_5H 60% / SLOW_7D 75%) only one home is tagged at a time, and after a
    usage-limit stop it waits for the reported reset (COOL_DOWN_HOURS when none is given). On top of that this tagger
    pauses itself at ``--stop-5h`` / ``--stop-7d`` until the window's reported reset, and at ``--per-day`` homes per
    rolling 24 hours, so the training run never uses the plan up. Pauses end by themselves: no human needed.
"""
import argparse
import json
import os
import signal
import sys
import threading
import time
from collections import Counter
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import listing_analysis as la

TRAIN_DIR = Path("/home/node/.devstate/realist-training")
SCHEME = "sold-photo:"            # pseudo photo URLs handed to analyse_photos: sold-photo:<gallery position>
DEFAULT_WORKERS = 3
POLL_SECONDS = 60
MAX_ATTEMPTS = 2                  # a home that fails this many times is left out
STOP_5H = 0.85                    # pause until the 5-hour window resets (production slows at 60%)
STOP_7D = 0.70                    # pause until the weekly window resets (production slows at 75%)
PROBE_HOURS = 1                   # a pause with no reported reset time is re-tried after this long
RUNNER_TAG = "engine.sold_tagging"


def log(message):
    print(f"{datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')} {message}", flush=True)


def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return default


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(data, separators=(",", ":"), allow_nan=False))
    os.replace(tmp, path)


def process_alive(pid_file, marker):
    """True when the PID in ``pid_file`` is a running process whose command line contains ``marker``."""
    try:
        pid = int(Path(pid_file).read_text().split()[0])
        cmd = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
    except (OSError, ValueError, IndexError):
        return False
    return marker in cmd


# ---------------------------------------------------------------------------- one home

def finished_homes(root):
    """Home folder names whose download is complete (home.json written), in name order."""
    return sorted(d.name for d in (Path(root) / "homes").iterdir() if (d / "home.json").is_file()) \
        if (Path(root) / "homes").is_dir() else []


def home_row(home_dir, home):
    """(row for analyse_photos, loader). The row's gallery has the publisher's gallery length, so ``choose_photos``
    picks the positions the downloader picked (it used the same function and k) and the prompt counts the gallery
    as live. A photo that was not downloaded fails to load and is left out, as an unavailable photo is live. Falls
    back to just the downloaded photos when the positions do not line up."""
    by_pos = {p["position"]: p for p in home["photos"]}
    count = int(home.get("galleryCount") or 0)
    chosen = set(la.choose_photos(list(range(count)), la.PHOTOS_PER_LISTING)) if count else set()
    positions = list(range(count)) if set(by_pos) <= chosen else sorted(by_pos)
    home_dir = Path(home_dir).resolve()

    def loader(url):
        if not url.startswith(SCHEME):
            raise ValueError("not a training photo")
        rec = by_pos.get(int(url[len(SCHEME):]))
        if rec is None:
            raise ValueError("not downloaded")
        path = (home_dir / rec["file"]).resolve()
        if path.parent != home_dir:
            raise ValueError("photo outside its home folder")
        body = path.read_bytes()
        kind = la.sniff_image(body)
        if not kind:
            raise ValueError("unsupported image format")
        return body, kind[1]

    row = {"url": home.get("url") or f"training:{home_dir.name}", "address": home.get("listingAddress") or home.get("address"),
           "date": home.get("listDate"), "price": home.get("listPrice"), "source": home.get("publisher"),
           "description": home.get("description") or "", "photos": [f"{SCHEME}{p}" for p in positions]}
    return row, loader


FACTS = ("parcel", "saleId", "address", "zip", "type", "saleDate", "salePrice", "soldDate", "soldPrice", "listDate",
         "listPrice", "propertyType", "mls", "url", "publisher", "galleryCount", "photoCount")


def windows_of(rate_limits):
    """{"five_hour"|"seven_day": {"utilization": 0-1, "resetsAt": epoch or None}} from a record's ``rateLimits``."""
    seen = {la._window_name(k): v for k, v in (rate_limits or {}).items() if la._window_name(k) and isinstance(v, dict)}
    seen.update(la.rate_limit_windows((rate_limits or {}).values()))
    out = {}
    for name in ("five_hour", "seven_day"):
        w = seen.get(name)
        if w and la._utilization(w) is not None:
            reset = w.get("resetsAt", w.get("resets_at"))
            out[name] = {"utilization": la._utilization(w), "resetsAt": reset if type(reset) in (int, float) else None}
    return out


def build_result(name, home, record, crop_dir, crops_kept):
    """The training result for one home from analyse_photos' record: photo and defect references by photo id."""
    by_pos = {p["position"]: p for p in home["photos"]}
    used = record["positions"]                         # analyse_photos' photo numbers -> gallery positions
    tags = record["tags"]

    def ref(index):
        if type(index) is not int or not 0 <= index < len(used):
            return {"photoId": None, "file": None, "position": None}
        p = by_pos.get(used[index]) or {}
        return {"photoId": p.get("id"), "file": p.get("file"), "position": used[index]}

    rooms = {p["index"]: p["room"] for p in tags["photos"]}
    photos = [dict(p, **ref(p["index"])) for p in tags["photos"]]
    defects = []
    for d in tags["defects"]:
        reason = la.withheld_reason(d, crop_exists=lambda n: Path(crop_dir, n).is_file())
        out = {"type": d["type"], "item": d.get("item"), "room": rooms.get(d["photo_index"]), "note": d.get("evidence"),
               "confidence": d.get("confidence"), "box": d.get("box"), "photo_index": d["photo_index"],
               **ref(d["photo_index"]), "photoCheck": d.get("photoCheck"), "status": "withheld" if reason else "verified",
               "withheldReason": reason, "withheldText": la.WITHHELD_REASONS.get(reason) if reason else None,
               "crop": d.get("crop") if not reason and d.get("crop") in crops_kept else None,
               "mark": d.get("mark"), "point": d.get("point"), "shown": d.get("shown"),
               "findTried": bool(d.get("findTried"))}
        if d.get("claimedRoom"):
            out["claimedRoom"] = d["claimedRoom"]
        defects.append(out)
    extras = {key: [dict(x, **ref(x.get("photo_index"))) for x in tags.get(key) or []]
              for key in ("staging_labels", "edit_suspicions")}
    pairs = [dict(x, emptyPhotoId=ref(x["empty_photo"])["photoId"], furnishedPhotoId=ref(x["furnished_photo"])["photoId"])
             for x in tags.get("same_room_empty_and_furnished") or []]
    scalars = {k: tags[k] for k in la._SCALAR_TAGS}
    status = Counter(d["status"] for d in defects)
    tag_calls = record["calls"] - record.get("locateCalls", 0) - record.get("findCalls", 0)
    return {
        "home": name, **{k: home.get(k) for k in FACTS},
        "backend": record.get("backend"), "model": record.get("model"), "servedBy": record.get("servedBy"),
        "promptVersion": la.PROMPT_VERSION, "analysedAt": record.get("analysedAt"),
        "seconds": record.get("seconds"),
        "calls": {"total": record["calls"], "tag": tag_calls, "find": record.get("findCalls", 0),
                  "locate": record.get("locateCalls", 0)},
        "usage": record.get("usage"), "apiEquivalentUsd": record.get("apiEquivalentUsd"),
        "planUsage": windows_of(record.get("rateLimits")),
        "photosTagged": len(used), "repairs": record.get("repairs") or [],
        "defectCounts": {"total": len(defects), "verified": status["verified"], "withheld": status["withheld"],
                         "withheldBy": dict(Counter(d["withheldReason"] for d in defects if d["withheldReason"]))},
        "signals": la.text_signals(home.get("description") or ""),
        "conditionScore": la.condition_score(tags),
        "tags": {**scalars, "photos": photos, "defects": defects,
                 "description_claims": tags.get("description_claims") or [], **extras,
                 "same_room_empty_and_furnished": pairs},
    }


def tag_home(root, name, backend, cropper, now=None):
    """Tag one downloaded home and write results/<name>.json. Returns the result. UsageLimit and
    BackendUnavailable propagate (nothing is written: the home is tagged again later); ValueError/OSError mean the
    home failed."""
    root = Path(root)
    home_dir = root / "homes" / name
    home = read_json(home_dir / "home.json")
    if not isinstance(home, dict) or not home.get("photos"):
        raise ValueError("home.json missing or without photos")
    row, loader = home_row(home_dir, home)
    crop_dir = root / "crops" / name
    record = la.analyse_photos(row, backend, la.PHOTOS_PER_LISTING, loader, crop_dir, cropper, la.PHOTOS_PER_CALL,
                               la.CROP_MIN_CONFIDENCE, checker=None)
    record.update(model=la.backend_model(backend), analysedAt=(now or datetime.now(timezone.utc)).isoformat())
    # keep only crops of verified findings (the review tool shows the full photo with its box for the rest)
    keep = {d["crop"] for d in record["tags"]["defects"]
            if d.get("crop") and la.withheld_reason(d, crop_exists=lambda n: Path(crop_dir, n).is_file()) is None}
    if crop_dir.is_dir():
        for f in crop_dir.iterdir():
            if f.name not in keep:
                f.unlink(missing_ok=True)
        if not any(crop_dir.iterdir()):
            crop_dir.rmdir()
    result = build_result(name, home, record, crop_dir, keep)
    write_json(root / "results" / f"{name}.json", result)
    return result, record


# ---------------------------------------------------------------------------- pacing

def latest_windows(entries, now):
    """The most recent plan usage reported per window whose reset time has not passed."""
    out = {}
    for e in entries:
        for name, w in windows_of(e.get("rateLimits")).items():
            if w["resetsAt"] and w["resetsAt"] <= now.timestamp():
                continue
            out[name] = dict(w, at=e.get("at"))
    return out


def decide(entries, now, tagged_at=(), *, stop_5h=STOP_5H, stop_7d=STOP_7D, per_day=0):
    """("normal" | "slow" | "pause", until or None, reason). ``entries``: this tagger's ledger; ``tagged_at``: the
    times homes were tagged (for --per-day)."""
    mode, why = la.decide_mode(entries, now)
    if mode == "stop":
        return "pause", now + timedelta(minutes=10), why          # re-asked every 10 minutes until the reset
    windows = latest_windows(entries, now)
    for name, stop, label in (("five_hour", stop_5h, "5-hour"), ("seven_day", stop_7d, "weekly")):
        w = windows.get(name)
        if w and stop and w["utilization"] >= stop:
            until = (datetime.fromtimestamp(w["resetsAt"], timezone.utc) if w["resetsAt"]
                     else now + timedelta(hours=PROBE_HOURS))
            return "pause", until, f"{label} plan usage {100 * w['utilization']:.0f}% reached this tagger's stop at {100 * stop:.0f}%"
    if per_day:
        recent = sorted(t for t in tagged_at if t > now - timedelta(hours=24))
        if len(recent) >= per_day:
            return "pause", recent[len(recent) - per_day] + timedelta(hours=24), f"daily budget of {per_day} homes reached"
    return mode, None, why


# ---------------------------------------------------------------------------- the run

class Runner:
    def __init__(self, root=TRAIN_DIR, *, backend=None, cropper=None, workers=DEFAULT_WORKERS, limit=None,
                 stop_5h=STOP_5H, stop_7d=STOP_7D, per_day=0, poll=POLL_SECONDS, sleep=time.sleep,
                 clock=lambda: datetime.now(timezone.utc), downloader_alive=None, tag=tag_home):
        self.root = Path(root)
        self.dir = self.root / "tagging"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.backend, self.cropper, self.workers, self.limit = backend, cropper, workers, limit
        self.stop_5h, self.stop_7d, self.per_day, self.poll = stop_5h, stop_7d, per_day, poll
        self.sleep, self.clock, self.tag = sleep, clock, tag
        self.downloader_alive = downloader_alive or (lambda: process_alive(self.root / "sold-photos.pid", "sold_photos"))
        self.state_path, self.ledger_path = self.dir / "state.json", self.dir / "usage-ledger.jsonl"
        self.state = read_json(self.state_path, None) or {}
        self.state.setdefault("failures", {})
        self.lock = threading.Lock()
        self.stopping = False

    def save(self):
        with self.lock:
            write_json(self.state_path, self.state)

    def done(self):
        return {p.stem for p in (self.root / "results").glob("*.json")} if (self.root / "results").is_dir() else set()

    def pending(self, running, this_pass):
        done = self.done()
        out = []
        for name in finished_homes(self.root):
            fail = self.state["failures"].get(name) or {}
            if name in done or name in running or fail.get("attempts", 0) >= MAX_ATTEMPTS or name in this_pass:
                continue
            out.append(name)
        return out

    def tagged_times(self):
        times = []
        for p in (self.root / "results").glob("*.json") if (self.root / "results").is_dir() else []:
            at = (read_json(p) or {}).get("analysedAt")
            try:
                times.append(datetime.fromisoformat(at))
            except (TypeError, ValueError):
                pass
        return times

    def ledger(self, entry):
        with self.lock:
            la.ledger_append(self.ledger_path, entry, self.clock())

    def one(self, name):
        """Tag one home in a worker thread. Returns (name, outcome, detail)."""
        started = self.clock()
        try:
            result, record = self.tag(self.root, name, self.backend, self.cropper, now=started)
        except la.UsageLimit as exc:
            self.ledger({"at": self.clock().isoformat(), "backend": "claude", "calls": 0, "limitHit": True,
                         "resetsAt": exc.resets_at, "message": str(exc)[:200], "home": name})
            return name, "limit", str(exc)
        except la.BackendUnavailable as exc:
            return name, "unavailable", str(exc)
        except (ValueError, OSError) as exc:
            with self.lock:
                f = self.state["failures"].setdefault(name, {"attempts": 0})
                f.update(attempts=f["attempts"] + 1, last=str(exc)[:300], at=self.clock().isoformat())
            self.save()
            return name, "failed", str(exc)
        u = record.get("usage") or {}
        self.ledger({"at": self.clock().isoformat(), "backend": "claude", "calls": record["calls"],
                     "input": u.get("input_tokens", 0) + u.get("cache_read_input_tokens", 0)
                     + u.get("cache_creation_input_tokens", 0), "output": u.get("output_tokens", 0),
                     "usd": record.get("apiEquivalentUsd") or 0, "rateLimits": record.get("rateLimits") or {},
                     "home": name, "seconds": record.get("seconds")})
        return name, "tagged", result

    def run(self):
        """Tag until everything downloaded is tagged and the downloader has finished, --limit is reached, a stop is
        asked for, or the login fails. Returns an exit code."""
        stop_file = self.dir / "STOP"
        stop_file.unlink(missing_ok=True)
        started_n, failed_this_pass, running, last_note, exit_code = 0, set(), {}, None, 0
        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            while True:
                if stop_file.exists() and not self.stopping:
                    self.stopping = True
                    log("stop asked for: finishing the homes in progress")
                now = self.clock()
                mode, until, why = decide(la.ledger_read(self.ledger_path, now), now, self.tagged_times(),
                                          stop_5h=self.stop_5h, stop_7d=self.stop_7d, per_day=self.per_day)
                allowed = {"normal": self.workers, "slow": 1, "pause": 0}[mode]
                note = (mode, why if mode != "normal" else None)
                if note != last_note:
                    log(f"mode {mode}: {why}" + (f"; waiting until {until.isoformat()[:16]}Z" if until else ""))
                    last_note = note
                with self.lock:
                    self.state.update(mode=mode, modeReason=why, pausedUntil=until.isoformat() if until else None,
                                      updatedAt=now.isoformat(), pid=os.getpid(), workers=self.workers)
                self.save()
                queue = self.pending(running.values(), failed_this_pass)
                while (not self.stopping and len(running) < allowed and queue
                       and (self.limit is None or started_n < self.limit)):
                    name = queue.pop(0)
                    log(f"start {name} ({len(running) + 1} running, mode {mode})")
                    running[pool.submit(self.one, name)] = name
                    started_n += 1
                if not running:
                    if self.stopping:
                        log("stopped on request")
                        break
                    if self.limit is not None and started_n >= self.limit:
                        log(f"--limit {self.limit} reached")
                        break
                    if not queue and failed_this_pass:
                        failed_this_pass.clear()       # another pass for homes that failed fewer than MAX_ATTEMPTS
                        continue
                    if not queue and not self.downloader_alive():
                        log("everything downloaded is tagged and the downloader has finished")
                        break
                    self.sleep(self.poll if until is None else max(1.0, min(self.poll, (until - now).total_seconds())))
                    continue
                finished, _ = wait(list(running), timeout=self.poll, return_when=FIRST_COMPLETED)
                for fut in finished:
                    name = running.pop(fut)
                    _, outcome, detail = fut.result()
                    if outcome == "tagged":
                        c = detail["defectCounts"]
                        plan = detail["planUsage"]
                        log(f"done {name}: {detail['seconds']:.0f} s, {detail['calls']['total']} calls "
                            f"(tag {detail['calls']['tag']}, find {detail['calls']['find']}, locate {detail['calls']['locate']}), "
                            f"{c['total']} defects ({c['verified']} verified, {c['withheld']} withheld {c['withheldBy'] or ''}), "
                            f"API-equivalent ${detail['apiEquivalentUsd'] or 0:.4f}, plan "
                            + ", ".join(f"{k} {100 * v['utilization']:.0f}%" for k, v in plan.items()))
                    elif outcome == "limit":
                        log(f"usage limit while tagging {name} (it will be tagged again): {detail}")
                    elif outcome == "unavailable":
                        log(f"Claude is unavailable ({detail}); stopping. Log in again, then restart.")
                        self.stopping, exit_code = True, 2
                    else:
                        failed_this_pass.add(name)
                        log(f"failed {name}: {detail}")
        with self.lock:
            self.state.update(mode="exited", pid=None, updatedAt=self.clock().isoformat())
        self.save()
        return exit_code


# ---------------------------------------------------------------------------- status

def summarize(root):
    root = Path(root)
    results = [r for r in (read_json(p) for p in sorted((root / "results").glob("*.json"))) if isinstance(r, dict)] \
        if (root / "results").is_dir() else []
    state = read_json(root / "tagging" / "state.json", {}) or {}
    homes = finished_homes(root)
    n = len(results)
    out = {"downloaded": len(homes), "tagged": n,
           "failed": {k: v for k, v in (state.get("failures") or {}).items() if v.get("attempts", 0) >= MAX_ATTEMPTS},
           "retrying": sum(1 for v in (state.get("failures") or {}).values() if v.get("attempts", 0) < MAX_ATTEMPTS),
           "mode": state.get("mode"), "modeReason": state.get("modeReason"), "pausedUntil": state.get("pausedUntil"),
           "running": process_alive(root / "tagging" / "sold-tagging.pid", RUNNER_TAG),
           "downloaderRunning": process_alive(root / "sold-photos.pid", "sold_photos")}
    if not n:
        return out
    tot = Counter()
    for r in results:
        tot.update(r["defectCounts"].get("withheldBy") or {})
    defects = sum(r["defectCounts"]["total"] for r in results)
    verified = sum(r["defectCounts"]["verified"] for r in results)
    week = [(r["analysedAt"], r["planUsage"]["seven_day"]["utilization"]) for r in results
            if (r.get("planUsage") or {}).get("seven_day")]
    week.sort()
    out.update(
        secondsPerHome=round(sum(r["seconds"] or 0 for r in results) / n, 1),
        callsPerHome=round(sum(r["calls"]["total"] for r in results) / n, 2),
        tagCallsPerHome=round(sum(r["calls"]["tag"] for r in results) / n, 2),
        findCallsPerHome=round(sum(r["calls"]["find"] for r in results) / n, 2),
        locateCallsPerHome=round(sum(r["calls"]["locate"] for r in results) / n, 2),
        apiEquivalentUsdPerHome=round(sum(r.get("apiEquivalentUsd") or 0 for r in results) / n, 4),
        tokensPerHome={k: round(sum((r.get("usage") or {}).get(k, 0) for r in results) / n)
                       for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")},
        defects=defects, verified=verified, withheld=defects - verified, withheldBy=dict(tot),
        verifiedShare=round(verified / defects, 3) if defects else None,
        weeklyPlanFirstLast=[week[0], week[-1]] if week else None,
        first=min(r["analysedAt"] for r in results), last=max(r["analysedAt"] for r in results))
    return out


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--dir", default=str(TRAIN_DIR), help="training data folder (outside the repository)")
    parser.add_argument("--workers", type=int, default=DEFAULT_WORKERS, help="homes tagged at a time (1-8)")
    parser.add_argument("--limit", type=int, help="tag at most this many more homes, then stop")
    parser.add_argument("--per-day", type=int, default=0, help="at most this many homes per rolling 24 hours (0 = no cap)")
    parser.add_argument("--stop-5h", type=float, default=STOP_5H, help="pause at this 5-hour plan usage until it resets")
    parser.add_argument("--stop-7d", type=float, default=STOP_7D, help="pause at this weekly plan usage until it resets")
    parser.add_argument("--poll", type=float, default=POLL_SECONDS, help="seconds between checks when idle")
    parser.add_argument("--status", action="store_true", help="print progress and exit")
    parser.add_argument("--stop", action="store_true", help="ask the running tagger to finish its homes and exit")
    args = parser.parse_args(argv)
    root = Path(args.dir).expanduser().resolve()
    repo = Path(__file__).resolve().parent.parent
    if root == repo or repo in root.parents:
        raise SystemExit("--dir must be outside the repository: publisher data is never written inside it")
    if args.status:
        print(json.dumps(summarize(root), indent=1))
        return 0
    pid_file = root / "tagging" / "sold-tagging.pid"
    if args.stop:
        (root / "tagging").mkdir(parents=True, exist_ok=True)
        (root / "tagging" / "STOP").write_text("stop\n")
        print("asked the tagger to stop after its current homes" if process_alive(pid_file, RUNNER_TAG)
              else "no tagger is running (STOP left for the next start to clear)")
        return 0
    if not 1 <= args.workers <= 8:
        parser.error("--workers must be 1-8")
    if process_alive(pid_file, RUNNER_TAG) and int(pid_file.read_text().split()[0]) != os.getpid():
        raise SystemExit(f"a tagger is already running (PID {pid_file.read_text().strip()})")
    pid_file.parent.mkdir(parents=True, exist_ok=True)
    pid_file.write_text(f"{os.getpid()}\n")
    backend = la.ClaudeCLI(model=la.DEFAULT_MODEL)
    if not backend.available():
        raise SystemExit("claude is not installed")
    cropper = la.load_cropper()
    if cropper is None:
        raise SystemExit("no Pillow or ImageMagick: crops (and so verification) are impossible")
    runner = Runner(root, backend=backend, cropper=cropper, workers=args.workers, limit=args.limit,
                    stop_5h=args.stop_5h, stop_7d=args.stop_7d, per_day=args.per_day, poll=args.poll)
    signal.signal(signal.SIGTERM, lambda *_: (root / "tagging" / "STOP").write_text("sigterm\n"))
    log(f"sold-home tagging: {la.PROMPT_VERSION}, model {la.DEFAULT_MODEL}, {args.workers} workers, "
        f"stop at 5-hour {100 * args.stop_5h:.0f}% / weekly {100 * args.stop_7d:.0f}%"
        + (f", at most {args.per_day} homes a day" if args.per_day else ""))
    try:
        return runner.run()
    finally:
        if pid_file.exists() and pid_file.read_text().split()[:1] == [str(os.getpid())]:
            pid_file.unlink()


if __name__ == "__main__":
    sys.exit(main())
