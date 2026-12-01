#!/usr/bin/env python3
"""Local review tool: hand-check the AI's photo findings, one picture at a time.

    python3 tools/review_findings.py                 # serve on http://localhost:3003 (binds 0.0.0.0)
    python3 tools/review_findings.py --report        # print counts, a calibration table and the comments
    python3 tools/review_findings.py --source training --training-dir DIR

For each finding the page shows the picture, the AI's label, item, room, its one-line note and its confidence, and asks
"Real" / "Not real" / "Can't tell" with an optional comment. Answers are appended to a JSONL file outside the repo
(ANSWERS, default /home/node/.devstate/realist-training/review/answers.jsonl); the latest row for a finding wins, so
going back and answering again is an undo. Nothing here is published; the page makes no outside requests (images are
fetched by this script, cached, and served from it).

Finding identity
    ``key`` is a hash of the finding's stored content (listing URL, type, item, room, evidence, confidence, image
    names), so a re-tag or a re-cut crop produces a new key and is asked again, while an unchanged finding keeps its
    answer across data refreshes and re-sampling.

Sampling (``sample``)
    The pool is split by confidence bucket (BUCKETS), then by defect type. Places in the queue are handed out one at a
    time to the least-filled bucket (so buckets get roughly equal numbers where data allows), and inside a bucket to
    the least-filled defect type (so every type appears). Findings already answered are kept first. The pick inside
    each cell and the final order are random with a fixed seed; the order is then spread so one listing's findings
    do not sit next to each other.

Standard library only. No shell calls.
"""
import argparse
import hashlib
import html
import json
import os
import random
import re
import secrets
import sys
import threading
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HOME = Path("/home/node/.devstate/realist-training")
REVIEW_DIR = HOME / "review"
ANSWERS = REVIEW_DIR / "answers.jsonl"
CACHE = REVIEW_DIR / "cache"
LIVE_BASE = "https://ryandao.dev/realist/data"
USER_AGENT = "Mozilla/5.0 (compatible; review-tool/1.0)"
MAX_DOWNLOAD = 25 * 1024 * 1024
DEFAULT_N = 300
DEFAULT_SEED = 7
ANSWER_VALUES = ("real", "not_real", "cant_tell")
MAX_COMMENT = 2000

# Confidence buckets: (low inclusive, high exclusive, label). Findings with no confidence go to "none".
BUCKETS = [(0.0, 0.4, "<40%"), (0.4, 0.55, "40-54%"), (0.55, 0.7, "55-69%"), (0.7, 0.85, "70-84%"),
           (0.85, 1.0001, "85%+")]
NO_CONF = "none"

_NAME = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
_CITY = re.compile(r"^[a-z0-9-]{1,40}$")


# ------------------------------------------------------------------------------------------------ pure helpers
def bucket(conf):
    """The BUCKETS label for a confidence in [0, 1], or NO_CONF."""
    if type(conf) not in (int, float):
        return NO_CONF
    for lo, hi, label in BUCKETS:
        if lo <= conf < hi:
            return label
    return BUCKETS[-1][2] if conf >= 1 else BUCKETS[0][2]


def bucket_order():
    return [b[2] for b in BUCKETS] + [NO_CONF]


def content_key(source, listing_url, f, images):
    """A stable hash of what was stored for one finding; changes when the finding is re-tagged or re-cropped."""
    blob = json.dumps({"s": source, "u": listing_url or "", "t": f.get("type"), "i": f.get("item"),
                       "r": f.get("room"), "e": f.get("evidence"), "c": f.get("confidence"),
                       "img": list(images)}, sort_keys=True, ensure_ascii=True)
    return hashlib.sha256(blob.encode()).hexdigest()[:24]


def url_hash(url):
    return hashlib.sha256((url or "").encode()).hexdigest()[:16]


def _least_filled(levels, avail, order):
    """The key with spare items and the lowest level (ties broken by ``order``), or None."""
    best = None
    for k in order:
        if avail.get(k, 0) > 0 and (best is None or levels[k] < levels[best]):
            best = k
    return best


def sample(items, n=DEFAULT_N, seed=DEFAULT_SEED, keep=()):
    """A review queue of up to ``n`` items, stratified by confidence bucket then defect type (see module doc).

    ``items`` are dicts with at least ``key``, ``type``, ``confidence`` and ``listing``; ``keep`` is a set of keys
    (already answered) taken first. Deterministic for a given pool, n, seed and keep."""
    rng = random.Random(seed)
    seen, pool = set(), []
    for it in sorted(items, key=lambda x: x["key"]):          # input order must not change the result
        if it["key"] not in seen:
            seen.add(it["key"])
            pool.append(it)
    keep = set(keep)
    kept = [it for it in pool if it["key"] in keep]
    if len(kept) > n:
        kept = rng.sample(kept, n)
    kept_keys = {it["key"] for it in kept}
    cells = defaultdict(lambda: defaultdict(list))             # bucket -> type -> unpicked items
    blevel, tlevel = Counter(), defaultdict(Counter)
    for it in pool:
        b, t = bucket(it.get("confidence")), it.get("type") or "?"
        if it["key"] in kept_keys:
            blevel[b] += 1
            tlevel[b][t] += 1
        else:
            cells[b][t].append(it)
    for b in cells:
        for t in cells[b]:
            rng.shuffle(cells[b][t])
    border = [b for b in bucket_order() if b in cells or b in blevel]
    rng.shuffle(border)
    torder = {b: sorted(set(cells[b]) | set(tlevel[b])) for b in border}
    for b in torder:
        rng.shuffle(torder[b])
    picked = list(kept)
    while len(picked) < n:
        bavail = {b: sum(len(v) for v in cells[b].values()) for b in border}
        b = _least_filled(blevel, bavail, border)
        if b is None:
            break
        t = _least_filled(tlevel[b], {t: len(cells[b][t]) for t in torder[b]}, torder[b])
        picked.append(cells[b][t].pop())
        blevel[b] += 1
        tlevel[b][t] += 1
    rng.shuffle(picked)
    return spread(picked)


def spread(items, field="listing"):
    """Reorder so no two neighbours share ``field`` where possible (greedy, keeps the order otherwise)."""
    rest, out = list(items), []
    while rest:
        last = out[-1].get(field) if out else object()
        i = next((j for j, it in enumerate(rest) if it.get(field) != last), 0)
        out.append(rest.pop(i))
    return out


# ------------------------------------------------------------------------------------------------ answer log
class AnswerLog:
    """Append-only JSONL of answers. ``latest`` maps finding key -> its newest row (later rows win)."""

    def __init__(self, path):
        self.path = Path(path)
        self.lock = threading.Lock()
        self.latest = {}
        self.bad = 0
        if self.path.exists():
            with self.path.open(encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        row = json.loads(line)
                    except ValueError:
                        self.bad += 1
                        continue
                    if isinstance(row, dict) and isinstance(row.get("key"), str):
                        self.latest[row["key"]] = row

    def answered(self):
        """Keys whose newest row is a real answer (not cleared)."""
        return {k for k, r in self.latest.items() if r.get("answer") in ANSWER_VALUES}

    def append(self, row):
        with self.lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            self.latest[row["key"]] = row
        return row


def answer_row(item, answer, comment, now=None):
    """The JSONL row for one answer to one queue item."""
    if answer not in ANSWER_VALUES + ("clear",):
        raise ValueError("bad answer")
    comment = (comment or "").strip()[:MAX_COMMENT]
    return {"at": (now or datetime.now(timezone.utc)).isoformat(timespec="seconds"), "key": item["key"],
            "source": item["source"], "listing": item["listing"], "listingId": item.get("listingId"),
            "urlHash": item.get("urlHash"), "index": item.get("index"), "type": item.get("type"),
            "label": item.get("label"), "item": item.get("item"), "room": item.get("room"),
            "confidence": item.get("confidence"), "backend": item.get("backend"), "model": item.get("model"),
            "promptVersion": item.get("promptVersion"), "images": [im["name"] for im in item["images"]],
            "answer": answer, "comment": comment}


# ------------------------------------------------------------------------------------------------ report
def report(rows):
    """Text report from the latest answer per finding: counts, share real by type and by confidence bucket, comments.
    ``rows`` is an iterable of answer rows in file order."""
    latest = {}
    for r in rows:
        if isinstance(r, dict) and r.get("key"):
            latest[r["key"]] = r
    rows = [r for r in latest.values() if r.get("answer") in ANSWER_VALUES]
    out = [f"Answers: {len(rows)}  (" + ", ".join(f"{a} {sum(1 for r in rows if r['answer'] == a)}"
                                                for a in ANSWER_VALUES) + ")"]
    by_src = Counter(r.get("source") for r in rows)
    out.append("By source: " + (", ".join(f"{k} {v}" for k, v in sorted(by_src.items(), key=str)) or "-"))

    def table(title, groups, order=None):
        out.append("")
        out.append(f"{title:<34} {'n':>4} {'real':>5} {'not':>5} {'?':>4} {'AI conf':>8} {'share real':>10}")
        keys = order or sorted(groups, key=lambda k: (-len(groups[k]), str(k)))
        for k in keys:
            g = groups.get(k) or []
            if not g:
                continue
            real = sum(1 for r in g if r["answer"] == "real")
            nope = sum(1 for r in g if r["answer"] == "not_real")
            cant = sum(1 for r in g if r["answer"] == "cant_tell")
            confs = [r["confidence"] for r in g if type(r.get("confidence")) in (int, float)]
            mean = f"{sum(confs) / len(confs):.2f}" if confs else "-"
            share = f"{real / (real + nope):.0%}" if real + nope else "-"
            out.append(f"{str(k)[:34]:<34} {len(g):>4} {real:>5} {nope:>5} {cant:>4} {mean:>8} {share:>10}")

    by_bucket, by_type = defaultdict(list), defaultdict(list)
    for r in rows:
        by_bucket[bucket(r.get("confidence"))].append(r)
        by_type[r.get("type") or "?"].append(r)
    table("Confidence bucket (calibration)", by_bucket, bucket_order())
    table("Defect type", by_type)
    out.append("")
    out.append("share real = real / (real + not real); can't tell is left out.")
    com = sorted((r for r in rows if r.get("comment")), key=lambda r: r.get("at") or "")
    out.append("")
    out.append(f"Comments ({len(com)}):")
    for r in com:
        conf = r.get("confidence")
        conf = f"{conf:.2f}" if type(conf) in (int, float) else "-"
        out.append(f"- [{r['answer']}] {r.get('label') or r.get('type')} ({r.get('room') or '-'}, conf {conf}) "
                   f"{r.get('listingId') or r.get('listing')}: {r['comment']}")
    return "\n".join(out)


def read_rows(path):
    path = Path(path)
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(line))
        except ValueError:
            pass
    return rows


# ------------------------------------------------------------------------------------------------ fetching
def fetch(url, dest, refresh=False):
    """Download ``url`` to ``dest`` unless cached (or ``refresh``). Returns the path. Only https to the live base."""
    dest = Path(dest)
    if dest.exists() and not refresh:
        return dest
    if not url.startswith(LIVE_BASE + "/"):
        raise ValueError(f"refusing to fetch {url!r}")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=30) as resp:
        body = resp.read(MAX_DOWNLOAD + 1)
    if len(body) > MAX_DOWNLOAD:
        raise ValueError(f"{url} is too large")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    tmp.write_bytes(body)
    os.replace(tmp, dest)
    return dest


# ------------------------------------------------------------------------------------------------ sources
# Every source returns items of this shape (``images[].file`` is the local path, ``remote`` an optional URL to fetch
# it from; neither is sent to the page):
#   {key, source, listing, listingId, urlHash, index, type, label, item, room, evidence, confidence,
#    backend, model, promptVersion, images: [{name, src, file, remote, box, point}]}

def load_live(city="philadelphia", cache=CACHE, refresh=False, log=print):
    """Findings published on the live site: <city>/listing-cards.json -> each card's listing-detail/<name>.json ->
    every finding that has at least one crop (crops are the pictures; findings without one are skipped).
    The published detail has per-finding ``confidence`` but no backend, model or prompt version."""
    if not _CITY.match(city):
        raise ValueError("bad city")
    cache = Path(cache) / "live" / city
    cards = json.loads(fetch(f"{LIVE_BASE}/{city}/listing-cards.json", cache / "listing-cards.json",
                             refresh).read_text(encoding="utf-8"))
    want = [c for c in cards.get("cards") or [] if (c.get("photo") or {}).get("findings")
            and isinstance(c.get("detail"), str) and _NAME.match(c["detail"])]

    def one(c):
        try:
            p = fetch(f"{LIVE_BASE}/{city}/listing-detail/{c['detail']}.json", cache / "detail" / f"{c['detail']}.json",
                      refresh)
            return c, json.loads(p.read_text(encoding="utf-8"))
        except Exception as e:                                  # one bad file must not stop the tool
            log(f"  skip {c['detail']}: {e}")
            return c, None

    with ThreadPoolExecutor(8) as ex:
        pairs = list(ex.map(one, want))
    crop_re = re.compile(rf"^analysis/crops/{re.escape(city)}/([A-Za-z0-9_-]{{1,80}})\.jpg$")
    items, no_pic = [], 0
    for c, d in pairs:
        if not d:
            continue
        for idx, f in enumerate((d.get("photo") or {}).get("findings") or []):
            imgs = []
            for j, src in enumerate(f.get("crops") or []):
                m = crop_re.match(src) if isinstance(src, str) else None
                if not m:
                    continue
                points = f.get("points") or []
                pt = points[j] if j < len(points) else None
                imgs.append({"name": m.group(1), "src": f"/img/live/{city}/{m.group(1)}.jpg",
                             "file": str(cache / "crops" / f"{m.group(1)}.jpg"), "remote": f"{LIVE_BASE}/{src}",
                             "box": None, "point": _point(pt)})
            if not imgs:
                no_pic += 1
                continue
            items.append({
                "key": content_key("live", c.get("url"), f, [im["name"] for im in imgs]), "source": "live",
                "listing": c["detail"], "listingId": c.get("id"), "urlHash": url_hash(c.get("url")), "index": idx,
                "type": f.get("type"), "label": f.get("label") or _pretty(f.get("type")), "item": f.get("item"),
                "room": f.get("room"), "evidence": f.get("evidence"), "confidence": _conf(f.get("confidence")),
                "backend": f.get("backend"), "model": f.get("model"), "promptVersion": f.get("promptVersion"),
                "images": imgs})
    log(f"live: {len(pairs)} listings with findings, {len(items)} findings with a picture, {no_pic} without")
    return items


def load_training(root, log=print):
    """Findings from the sold-home training set (engine/sold_tagging.py), one review item per defect.

        <root>/results/<home>.json   {"home", "url", "backend", "model", "promptVersion", "tags": {"photos": [...],
                                     "defects": [{type, item, room, note, confidence, box {x, y, w, h} or null,
                                     photoId, file, status "verified"|"withheld", withheldReason, ...}]}}
        <root>/homes/<home>/<file>   the downloaded photo a defect names (``file``)

    Each defect with a photo file becomes an item showing the full photo with its box drawn on it (no box: the photo
    alone). Verified and withheld defects are both included, so the check's own judgement can be reviewed;
    ``status`` and ``withheldReason`` ride on the item but are not sent to the page (``public``)."""
    root = Path(root)
    items = []
    for res in sorted((root / "results").glob("*.json")):
        listing = res.stem
        if not _NAME.match(listing):
            continue
        try:
            rec = json.loads(res.read_text(encoding="utf-8"))
        except ValueError:
            log(f"  skip {res.name}: not JSON")
            continue
        tags = rec.get("tags") if isinstance(rec, dict) and isinstance(rec.get("tags"), dict) else {}
        pdir = (root / "homes" / listing).resolve()
        for idx, d in enumerate(tags.get("defects") or []):
            if not isinstance(d, dict):
                continue
            fname = d.get("file")
            if not isinstance(fname, str) or not re.match(r"^[A-Za-z0-9_.-]{1,120}$", fname):
                continue
            path = (pdir / fname).resolve()
            if path.parent != pdir or not path.is_file():
                continue
            img = {"name": f"{listing}/{fname}", "src": f"/img/training/{listing}/{urllib.parse.quote(fname)}",
                   "file": str(path), "remote": None, "box": _boxval(d.get("box")), "point": None}
            f = {"type": d.get("type"), "item": d.get("item"), "room": d.get("room"), "evidence": d.get("note"),
                 "confidence": d.get("confidence")}
            items.append({
                "key": content_key("training", rec.get("url") or listing, f, [img["name"]]), "source": "training",
                "listing": listing, "listingId": rec.get("home") or listing, "urlHash": url_hash(rec.get("url")),
                "index": idx, "type": d.get("type"), "label": _pretty(d.get("type")), "item": d.get("item"),
                "room": str(d.get("room") or "").replace("_", " ") or None, "evidence": d.get("note"),
                "confidence": _conf(d.get("confidence")), "backend": rec.get("backend"), "model": rec.get("model"),
                "promptVersion": rec.get("promptVersion"), "status": d.get("status"),
                "withheldReason": d.get("withheldReason"), "images": [img]})
    log(f"training: {len(items)} findings with a photo under {root}")
    return items


def _pretty(t):
    t = str(t or "?").replace("_", " ")
    return t[:1].upper() + t[1:]


def _conf(v):
    return float(v) if type(v) in (int, float) and 0 <= v <= 1 else None


def _point(p):
    if isinstance(p, dict) and all(type(p.get(k)) in (int, float) and 0 <= p[k] <= 1 for k in "xy"):
        return {"x": p["x"], "y": p["y"]}
    return None


def _boxval(b):
    if isinstance(b, dict) and all(type(b.get(k)) in (int, float) for k in "xywh"):
        x, y, w, h = (min(1.0, max(0.0, float(b[k]))) for k in "xywh")
        return {"x": x, "y": y, "w": min(w, 1 - x), "h": min(h, 1 - y)}
    return None


# ------------------------------------------------------------------------------------------------ server
def public(item, log):
    """What the page gets for one item: no file paths, no prices, no estimates."""
    row = log.latest.get(item["key"]) or {}
    ans = row.get("answer") if row.get("answer") in ANSWER_VALUES else None
    return {"key": item["key"], "label": item.get("label"), "item": item.get("item"), "room": item.get("room"),
            "evidence": item.get("evidence"), "confidence": item.get("confidence"), "source": item["source"],
            "images": [{"src": im["src"], "box": im["box"], "point": im["point"]} for im in item["images"]],
            "answer": ans, "comment": row.get("comment") if ans else ""}


class App:
    def __init__(self, queue, log, allow_hosts=()):
        self.queue = queue
        self.by_key = {it["key"]: it for it in queue}
        self.images = {im["src"]: im for it in queue for im in it["images"]}
        self.log = log
        self.token = secrets.token_urlsafe(24)
        self.allow_hosts = set(allow_hosts)
        self.fetch_lock = threading.Lock()

    def host_ok(self, host):
        host = (host or "").strip().lower()
        h = host[1:].split("]")[0] if host.startswith("[") else host.rsplit(":", 1)[0]
        return (h in ("localhost", "::1") or h in self.allow_hosts or h.endswith(".localhost")
                or re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", h) is not None)

    def image_bytes(self, src):
        im = self.images.get(src)
        if not im:
            return None
        p = Path(im["file"])
        if not p.exists() and im.get("remote"):
            with self.fetch_lock:
                fetch(im["remote"], p)
        return p.read_bytes() if p.exists() else None


def make_handler(app):
    class Handler(BaseHTTPRequestHandler):
        server_version = "review"
        sys_version = ""

        def log_message(self, fmt, *args):
            pass

        def _send(self, code, body, ctype, extra=None):
            if isinstance(body, str):
                body = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-store" if not ctype.startswith("image/") else "private, max-age=86400")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code, obj):
            self._send(code, json.dumps(obj), "application/json; charset=utf-8")

        def do_GET(self):
            if not app.host_ok(self.headers.get("Host")):
                return self._send(403, "bad host", "text/plain")
            path = urllib.parse.urlsplit(self.path).path
            if path == "/":
                nonce = secrets.token_urlsafe(16)
                csp = (f"default-src 'none'; img-src 'self'; style-src 'nonce-{nonce}'; script-src 'nonce-{nonce}'; "
                       "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
                page = PAGE.replace("__NONCE__", nonce).replace("__TOKEN__", html.escape(app.token))
                return self._send(200, page, "text/html; charset=utf-8", {"Content-Security-Policy": csp,
                                                                         "X-Frame-Options": "DENY"})
            if path == "/favicon.ico":
                return self._send(204, b"", "text/plain")
            if path == "/api/queue":
                return self._json(200, {"items": [public(it, app.log) for it in app.queue]})
            if path.startswith("/img/"):
                try:
                    body = app.image_bytes(path)
                except Exception:
                    body = None
                if body is None:
                    return self._send(404, "not found", "text/plain")
                return self._send(200, body, "image/jpeg" if path.lower().endswith((".jpg", ".jpeg")) else
                                  "image/png" if path.lower().endswith(".png") else "image/webp"
                                  if path.lower().endswith(".webp") else "application/octet-stream")
            return self._send(404, "not found", "text/plain")

        def do_POST(self):
            if not app.host_ok(self.headers.get("Host")):
                return self._send(403, "bad host", "text/plain")
            if urllib.parse.urlsplit(self.path).path != "/api/answer":
                return self._send(404, "not found", "text/plain")
            if (self.headers.get("X-Review-Token") != app.token
                    or not (self.headers.get("Content-Type") or "").startswith("application/json")):
                return self._json(403, {"error": "forbidden"})
            try:
                n = int(self.headers.get("Content-Length") or 0)
                if n <= 0 or n > 16384:
                    raise ValueError
                body = json.loads(self.rfile.read(n))
                item = app.by_key[body["key"]]
                row = answer_row(item, body["answer"], body.get("comment") if isinstance(body.get("comment"), str)
                                 else "")
            except (ValueError, KeyError, TypeError):
                return self._json(400, {"error": "bad request"})
            app.log.append(row)
            return self._json(200, {"ok": True, "answer": row["answer"] if row["answer"] in ANSWER_VALUES else None})

        def do_PUT(self):
            self._send(405, "method not allowed", "text/plain")

        do_DELETE = do_PATCH = do_PUT

    return Handler


PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>Photo check</title>
<style nonce="__NONCE__">
:root{color-scheme:dark;--bg:#0d1117;--panel:#161b22;--line:#2a313c;--text:#e6edf3;--muted:#8b949e;
  --real:#2ea043;--not:#da3633;--cant:#6e7681;--accent:#58a6ff}
*{box-sizing:border-box}
[hidden]{display:none!important}
html,body{margin:0;background:var(--bg);color:var(--text);font:15px/1.4 system-ui,-apple-system,"Segoe UI",sans-serif}
body{padding:env(safe-area-inset-top,0) 0 env(safe-area-inset-bottom,0)}
.wrap{max-width:900px;margin:0 auto;padding:10px 16px 20px;display:flex;flex-direction:column;gap:10px;min-height:100vh}
header{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
header h1{font-size:16px;margin:0;font-weight:600}
.count{color:var(--muted);font-variant-numeric:tabular-nums}
.bar{flex:1 1 120px;height:6px;background:var(--line);border-radius:3px;overflow:hidden;min-width:80px}
.bar i{display:block;height:100%;background:var(--accent);width:0}
.nav{display:flex;gap:6px}
.nav button{background:var(--panel);color:var(--text);border:1px solid var(--line);border-radius:8px;
  padding:6px 12px;font:inherit;cursor:pointer}
.nav button:disabled{opacity:.4;cursor:default}
.stage{background:#000;border:1px solid var(--line);border-radius:10px;display:flex;align-items:center;
  justify-content:center;height:min(58vh,620px);overflow:hidden;position:relative}
.pic{position:relative;display:inline-block;line-height:0;max-width:100%;max-height:100%}
.pic img{display:block;width:100%;height:100%}
.box{position:absolute;border:3px solid #ffd33d;border-radius:3px;box-shadow:0 0 0 1px #000;pointer-events:none}
.dot{position:absolute;width:30px;height:30px;margin:-15px 0 0 -15px;border:3px solid #ffd33d;border-radius:50%;
  box-shadow:0 0 0 1px #000;pointer-events:none}
.nobox .box,.nobox .dot{display:none}
.thumbs{display:flex;gap:6px;flex-wrap:wrap}
.thumbs button{padding:0;border:2px solid var(--line);border-radius:6px;background:none;cursor:pointer;line-height:0}
.thumbs button[aria-current=true]{border-color:var(--accent)}
.thumbs img{width:56px;height:56px;object-fit:cover;border-radius:4px}
.info{display:flex;flex-direction:column;gap:2px}
.label{font-size:20px;font-weight:600}
.meta{color:var(--muted)}
.note{margin-top:2px}
.conf{color:var(--muted);font-variant-numeric:tabular-nums}
.answers{display:grid;grid-template-columns:repeat(3,1fr);gap:8px}
.answers button{min-height:58px;border:0;border-radius:10px;color:#fff;font-family:inherit;font-size:17px;font-weight:600;line-height:1.2;
  cursor:pointer;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:2px;
  outline-offset:3px}
.answers button small{font-weight:400;opacity:.75;font-size:12px}
.b-real{background:var(--real)}.b-not{background:var(--not)}.b-cant{background:var(--cant)}
.answers button.on{outline:3px solid #fff}
textarea{width:100%;min-height:44px;resize:vertical;background:var(--panel);color:var(--text);border:1px solid var(--line);
  border-radius:8px;padding:8px 10px;font:inherit}
.tools{display:flex;gap:14px;align-items:center;flex-wrap:wrap;color:var(--muted);font-size:13px}
.tools label{display:flex;gap:6px;align-items:center;cursor:pointer}
.keys{margin-left:auto}
.msg{color:var(--muted);text-align:center;padding:40px 0}
.err{color:#ff7b72}
.nav{margin-left:auto}
@media (max-width:520px){.wrap{padding:8px 12px 16px}.stage{height:46vh}.bar{order:9;flex-basis:100%}
  .label{font-size:18px}.keys{display:none}.answers button{min-height:62px}}
</style></head><body>
<div class="wrap">
  <header>
    <h1>Photo check</h1>
    <span class="count" id="count">…</span>
    <div class="bar"><i id="bar"></i></div>
    <div class="nav"><button id="prev" title="Back (←)">← Back</button><button id="next" title="Next (→)">Next →</button></div>
  </header>
  <div id="main" hidden>
    <div class="stage" id="stage"><div class="pic" id="pic"><img id="img" alt=""></div></div>
    <div class="thumbs" id="thumbs" hidden></div>
    <div class="info">
      <div class="label" id="label"></div>
      <div class="meta" id="meta"></div>
      <div class="note" id="note"></div>
      <div class="conf" id="conf"></div>
    </div>
    <div class="answers">
      <button class="b-real" data-a="real">Real<small>1</small></button>
      <button class="b-not" data-a="not_real">Not real<small>2</small></button>
      <button class="b-cant" data-a="cant_tell">Can't tell<small>3</small></button>
    </div>
    <textarea id="comment" maxlength="2000" placeholder="Comment (optional) — what is it really?"></textarea>
    <div class="tools">
      <label id="boxwrap" hidden><input type="checkbox" id="showbox" checked> Show mark (B)</label>
      <span id="status"></span>
      <span class="keys">1 Real · 2 Not real · 3 Can't tell · C comment · ← back</span>
    </div>
  </div>
  <div class="msg" id="msg">Loading…</div>
</div>
<script nonce="__NONCE__">
"use strict";
const TOKEN = "__TOKEN__";
const $ = (id) => document.getElementById(id);
let items = [], at = 0, pic = 0;
const answeredCount = () => items.filter((x) => x.answer).length;
function pct(c) { return Math.round(c * 100) + "%"; }
function firstOpen(from) {
  for (let i = from; i < items.length; i++) if (!items[i].answer) return i;
  for (let i = 0; i < from; i++) if (!items[i].answer) return i;
  return -1;
}
function progress() {
  const n = answeredCount();
  $("count").textContent = n + " of " + items.length;
  $("bar").style.width = (items.length ? 100 * n / items.length : 0) + "%";
}
function marks(im) {
  const p = $("pic");
  p.querySelectorAll(".box,.dot").forEach((e) => e.remove());
  let any = false;
  if (im.box) {
    const d = document.createElement("div"); d.className = "box";
    d.style.left = im.box.x * 100 + "%"; d.style.top = im.box.y * 100 + "%";
    d.style.width = im.box.w * 100 + "%"; d.style.height = im.box.h * 100 + "%";
    p.appendChild(d); any = true;
  }
  if (im.point) {
    const d = document.createElement("div"); d.className = "dot";
    d.style.left = im.point.x * 100 + "%"; d.style.top = im.point.y * 100 + "%";
    p.appendChild(d); any = true;
  }
  return any;
}
function fit() {
  const img = $("img"), st = $("stage");
  if (!img.naturalWidth) return;
  const s = Math.min((st.clientWidth - 2) / img.naturalWidth, (st.clientHeight - 2) / img.naturalHeight);
  $("pic").style.width = Math.floor(img.naturalWidth * s) + "px";
  $("pic").style.height = Math.floor(img.naturalHeight * s) + "px";
}
$("img").addEventListener("load", fit);
window.addEventListener("resize", fit);
function showPic(i) {
  const it = items[at]; pic = i;
  const im = it.images[i];
  $("img").src = im.src;
  $("img").alt = it.label || "photo";
  const any = it.images.some((x) => x.box || x.point);
  $("boxwrap").hidden = !any;
  marks(im);
  $("thumbs").querySelectorAll("button").forEach((b, j) => b.setAttribute("aria-current", j === i ? "true" : "false"));
}
function render() {
  progress();
  if (!items.length) { $("main").hidden = true; $("msg").hidden = false; $("msg").textContent = "Nothing to review."; return; }
  if (at < 0) {
    $("main").hidden = true; $("msg").hidden = false;
    $("msg").textContent = "All done. Use ← Back to change an answer.";
    $("prev").disabled = false; $("next").disabled = true;
    return;
  }
  $("main").hidden = false; $("msg").hidden = true;
  const it = items[at];
  $("label").textContent = it.label || "";
  const inLabel = it.item && (it.label || "").toLowerCase().includes(it.item.toLowerCase());
  $("meta").textContent = [inLabel ? null : it.item, it.room].filter(Boolean).join(" · ");
  $("note").textContent = it.evidence || "";
  $("conf").textContent = it.confidence == null ? "AI sure: not given" : "AI sure: " + pct(it.confidence);
  $("comment").value = it.comment || "";
  document.querySelectorAll(".answers button").forEach((b) => b.classList.toggle("on", b.dataset.a === it.answer));
  const th = $("thumbs"); th.textContent = "";
  if (it.images.length > 1) {
    it.images.forEach((im, j) => {
      const b = document.createElement("button"); b.type = "button"; b.title = "Picture " + (j + 1);
      const t = document.createElement("img"); t.src = im.src; t.alt = "";
      b.appendChild(t); b.addEventListener("click", () => showPic(j)); th.appendChild(b);
    });
  }
  th.hidden = it.images.length < 2;
  showPic(0);
  $("status").textContent = (at + 1) + " / " + items.length + (it.answer ? " · answered" : "");
  $("prev").disabled = at === 0; $("next").disabled = at >= items.length - 1;
  const nx = items[at + 1]; if (nx) { const pre = new Image(); pre.src = nx.images[0].src; }
}
async function answer(a) {
  if (at < 0) return;
  const it = items[at];
  const comment = $("comment").value;
  $("status").textContent = "Saving…";
  try {
    const r = await fetch("/api/answer", { method: "POST", headers: { "Content-Type": "application/json", "X-Review-Token": TOKEN },
      body: JSON.stringify({ key: it.key, answer: a, comment }) });
    if (!r.ok) throw new Error("HTTP " + r.status);
    it.answer = a; it.comment = comment.trim();
    const nxt = firstOpen(at + 1);
    at = nxt === -1 ? -1 : nxt;
    $("comment").blur();
    render();
  } catch (e) {
    $("status").textContent = "Not saved: " + e.message; $("status").className = "err";
    setTimeout(() => { $("status").className = ""; }, 3000);
  }
}
function go(d) {
  if (at < 0) { at = items.length - 1; render(); return; }
  const n = at + d; if (n >= 0 && n < items.length) { at = n; render(); }
}
document.querySelectorAll(".answers button").forEach((b) => b.addEventListener("click", () => answer(b.dataset.a)));
$("prev").addEventListener("click", () => go(-1));
$("next").addEventListener("click", () => go(1));
$("showbox").addEventListener("change", (e) => $("pic").classList.toggle("nobox", !e.target.checked));
document.addEventListener("keydown", (e) => {
  if (e.target === $("comment")) {
    if (e.key === "Escape") $("comment").blur();
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); $("comment").blur(); }
    return;
  }
  if (e.ctrlKey || e.metaKey || e.altKey) return;
  const k = e.key;
  if (k === "1") answer("real");
  else if (k === "2") answer("not_real");
  else if (k === "3") answer("cant_tell");
  else if (k === "c" || k === "C") { e.preventDefault(); $("comment").focus(); }
  else if (k === "b" || k === "B") { const s = $("showbox"); s.checked = !s.checked; s.dispatchEvent(new Event("change")); }
  else if (k === "Backspace" || k === "ArrowLeft") { e.preventDefault(); go(-1); }
  else if (k === "ArrowRight") go(1);
});
fetch("/api/queue").then((r) => r.json()).then((d) => {
  items = d.items || [];
  at = items.length ? firstOpen(0) : 0;
  render();
}).catch((e) => { $("msg").textContent = "Could not load: " + e.message; $("msg").className = "msg err"; });
</script></body></html>
"""


# ------------------------------------------------------------------------------------------------ main
def build_queue(args, log, out=print):
    items = []
    if args.source in ("live", "both"):
        items += load_live(args.city, args.cache, args.refresh, log=out)
    if args.source in ("training", "both"):
        items += load_training(args.training_dir, log=out)
    queue = sample(items, args.n, args.seed, keep=log.answered())
    have = sum(1 for it in queue if it["key"] in log.answered())
    stale = len(log.answered() - {it["key"] for it in items})
    by_b = Counter(bucket(it["confidence"]) for it in queue)
    out(f"queue: {len(queue)} of {len(items)} findings, {have} already answered"
        + (f", {stale} older answers no longer match any finding (kept in the file)" if stale else ""))
    out("  by confidence: " + ", ".join(f"{b} {by_b[b]}" for b in bucket_order() if by_b[b]))
    out(f"  defect types: {len({it['type'] for it in queue})} of {len({it['type'] for it in items})}")
    return queue


def main(argv=None):
    ap = argparse.ArgumentParser(description="Hand-check AI photo findings (local only).")
    ap.add_argument("--port", type=int, default=3003)
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--allow-host", action="append", default=[], help="extra Host header names to accept")
    ap.add_argument("--n", type=int, default=DEFAULT_N, help="queue size (default %(default)s)")
    ap.add_argument("--seed", type=int, default=DEFAULT_SEED)
    ap.add_argument("--source", choices=("live", "training", "both"), default="live")
    ap.add_argument("--city", default="philadelphia")
    ap.add_argument("--training-dir", default=str(HOME))
    ap.add_argument("--cache", default=str(CACHE))
    ap.add_argument("--answers", default=str(ANSWERS))
    ap.add_argument("--refresh", action="store_true", help="re-download the live data (crops stay cached)")
    ap.add_argument("--report", action="store_true", help="print the report from the answers file and exit")
    args = ap.parse_args(argv)
    if args.report:
        print(report(read_rows(args.answers)))
        return 0
    sys.stdout.reconfigure(line_buffering=True)
    log = AnswerLog(args.answers)
    queue = build_queue(args, log)
    app = App(queue, log, args.allow_host)
    srv = ThreadingHTTPServer((args.host, args.port), make_handler(app))
    print(f"answers: {args.answers}")
    print(f"open http://localhost:{args.port}/   (Ctrl+C to stop)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
