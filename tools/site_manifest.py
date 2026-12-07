"""The published data folder's file list (data/manifest.json), so the pipeline's fast path can copy it from the live site.

    python tools/site_manifest.py write  DIR            write DIR/manifest.json: path, size and sha256 of every file
    python tools/site_manifest.py verify DIR            exit 1 unless DIR holds exactly the files its manifest lists
    python tools/site_manifest.py fetch  SITE_URL DEST  download SITE_URL/data/ into the new folder DEST, checked
                                                        against the manifest; exit 1 (and no DEST) on any problem

The site has no directory listing, so the full pipeline writes this list just before it builds the site. A fast run
(a push that changes only page code) downloads the manifest and every file it names from the live site, checks each
file's size and sha256, and only then uses the copy; a missing manifest, a missing or changed file, or any download
error fails the fetch, and the pipeline then takes the full path instead. Standard library only.
"""
import hashlib
import json
import os
import shutil
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

NAME = "manifest.json"
VERSION = 1
REQUIRED = ("index.json",)          # the site cannot start without it
MAX_TOTAL_BYTES = 2_000_000_000     # sanity bound for a fetched copy
ATTEMPTS, WAIT_SECONDS, WORKERS, TIMEOUT = 3, 5, 16, 120


class ManifestError(Exception):
    pass


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _files(root):
    root = Path(root)
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*")
                  if p.is_file() and p.relative_to(root).as_posix() != NAME)


def build(root):
    """The manifest for folder `root` (a dict)."""
    root = Path(root)
    files = [{"path": rel, "size": (root / rel).stat().st_size, "sha256": _sha256(root / rel)} for rel in _files(root)]
    return {"version": VERSION, "generatedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "run": os.environ.get("GITHUB_RUN_ID", ""), "commit": os.environ.get("GITHUB_SHA", ""),
            "count": len(files), "bytes": sum(f["size"] for f in files), "files": files}


def write(root):
    root = Path(root)
    if not root.is_dir():
        raise ManifestError(f"{root} is not a folder")
    manifest = build(root)
    tmp = root / f".{NAME}.tmp"
    tmp.write_text(json.dumps(manifest, separators=(",", ":")) + "\n")
    tmp.replace(root / NAME)
    return manifest


def safe_path(rel):
    """True for a plain relative path inside the folder (no absolute path, '..', backslash or empty part)."""
    if not isinstance(rel, str) or not rel or rel.startswith("/") or "\\" in rel or rel == NAME:
        return False
    parts = rel.split("/")
    return all(p not in ("", ".", "..") for p in parts) and not any(ch in rel for ch in "?#\x00")


def parse(data):
    """The manifest's file list from its bytes, checked; raises ManifestError."""
    try:
        manifest = json.loads(data)
    except (ValueError, UnicodeDecodeError) as e:
        raise ManifestError(f"manifest is not JSON ({e})")
    if not isinstance(manifest, dict) or manifest.get("version") != VERSION or not isinstance(manifest.get("files"), list):
        raise ManifestError("manifest has an unknown format")
    files, seen = [], set()
    for f in manifest["files"]:
        if not isinstance(f, dict):
            raise ManifestError("manifest entry is not an object")
        rel, size, digest = f.get("path"), f.get("size"), f.get("sha256")
        if not safe_path(rel):
            raise ManifestError(f"unsafe path in manifest: {rel!r}")
        if rel in seen:
            raise ManifestError(f"duplicate path in manifest: {rel}")
        if not isinstance(size, int) or size < 0 or not isinstance(digest, str) or len(digest) != 64:
            raise ManifestError(f"bad size or checksum for {rel}")
        seen.add(rel)
        files.append({"path": rel, "size": size, "sha256": digest.lower()})
    if manifest.get("count") is not None and manifest["count"] != len(files):
        raise ManifestError(f"manifest says {manifest['count']} files but lists {len(files)}")
    missing = [r for r in REQUIRED if r not in seen]
    if missing:
        raise ManifestError(f"manifest lacks {', '.join(missing)}")
    if sum(f["size"] for f in files) > MAX_TOTAL_BYTES:
        raise ManifestError("manifest lists more data than expected")
    return files


def verify(root):
    """Problems (strings) if `root` does not hold exactly the files its manifest lists, at the listed size and sha256."""
    root = Path(root)
    try:
        files = parse((root / NAME).read_bytes())
    except FileNotFoundError:
        return [f"{root}/{NAME} missing"]
    except ManifestError as e:
        return [str(e)]
    problems = []
    listed = {f["path"]: f for f in files}
    present = set(_files(root))
    for rel in sorted(set(listed) - present):
        problems.append(f"missing: {rel}")
    for rel in sorted(present - set(listed)):
        problems.append(f"not in the manifest: {rel}")
    for rel in sorted(set(listed) & present):
        f, p = listed[rel], root / rel
        if p.stat().st_size != f["size"] or _sha256(p) != f["sha256"]:
            problems.append(f"changed: {rel}")
    return problems


def _get(url):
    request = urllib.request.Request(url, headers={"User-Agent": "realist-pipeline/1.0", "Cache-Control": "no-cache",
                                                   "Accept-Encoding": "identity"})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        if response.headers.get("Content-Encoding", "identity") not in ("identity", ""):
            raise ManifestError(f"unexpected encoding for {url}")
        return response.read()


def _get_checked(url, size, digest, get=_get, wait=WAIT_SECONDS):
    """The bytes at `url`, retried until they match `size` and `digest` (a deploy can take a minute to reach every
    server); raises ManifestError after the last attempt."""
    last = ""
    for attempt in range(1, ATTEMPTS + 1):
        try:
            data = get(url)
            if len(data) == size and hashlib.sha256(data).hexdigest() == digest:
                return data
            last = f"got {len(data)} bytes that do not match the manifest"
        except Exception as e:   # network or HTTP error
            last = f"{type(e).__name__}: {e}"
        if attempt < ATTEMPTS:
            time.sleep(wait * attempt)
    raise ManifestError(last)


def fetch(site, dest, get=_get, wait=WAIT_SECONDS):
    """Copy the live site's data folder into `dest` (must not exist), checked file by file; returns the file count.
    On any problem raises ManifestError and leaves no `dest` behind."""
    dest = Path(dest)
    if dest.exists():
        raise ManifestError(f"{dest} already exists")
    base = site.rstrip("/") + "/data/"
    nonce = f"{os.environ.get('GITHUB_RUN_ID', '')}-{time.time_ns()}"
    raw = None
    for attempt in range(1, ATTEMPTS + 1):
        try:
            raw = get(f"{base}{NAME}?run={nonce}")
            break
        except Exception as e:
            if attempt == ATTEMPTS:
                raise ManifestError(f"could not read the live manifest ({type(e).__name__}: {e})")
            time.sleep(wait * attempt)
    files = parse(raw)
    staging = Path(tempfile.mkdtemp(prefix=".fetch-", dir=dest.parent))
    try:
        def one(f):
            url = f"{base}{urllib.parse.quote(f['path'], safe='/')}?v={f['sha256'][:16]}"
            try:
                data = _get_checked(url, f["size"], f["sha256"], get=get, wait=wait)
            except ManifestError as e:
                raise ManifestError(f"{f['path']}: {e}")
            target = staging / f["path"]
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)

        pool = ThreadPoolExecutor(WORKERS)
        try:
            for future in as_completed([pool.submit(one, f) for f in files]):
                future.result()   # the first failure stops the fetch
        finally:
            pool.shutdown(wait=True, cancel_futures=True)
        (staging / NAME).write_bytes(raw)
        problems = verify(staging)
        if problems:
            raise ManifestError(f"copy does not match the manifest: {'; '.join(problems[:5])}")
        staging.rename(dest)
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
    return len(files)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    cmd = argv[0] if argv else ""
    try:
        if cmd == "write" and len(argv) == 2:
            m = write(argv[1])
            print(f"manifest: {m['count']} files, {m['bytes'] / 1e6:.1f} MB under {argv[1]}")
            return 0
        if cmd == "verify" and len(argv) == 2:
            problems = verify(argv[1])
            for p in problems[:50]:
                print(f"::error::{p}" if os.environ.get("GITHUB_ACTIONS") else p)
            if problems:
                print(f"{len(problems)} problem(s): {argv[1]} does not match its manifest")
                return 1
            print(f"{argv[1]} matches its manifest")
            return 0
        if cmd == "fetch" and len(argv) == 3:
            n = fetch(argv[1], argv[2])
            print(f"fetched {n} files from {argv[1].rstrip('/')}/data/, all matching the manifest")
            return 0
    except Exception as e:   # ManifestError, or a disk or network error: the caller falls back to the full path
        print(f"::warning::{e}" if os.environ.get("GITHUB_ACTIONS") else e)
        return 1
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
