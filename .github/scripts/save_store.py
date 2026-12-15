"""Save this job's part of the analysis store to the `data` branch without losing anyone else's writes.

    python3 .github/scripts/save_store.py STORE --message TEXT --path P [--path P ...] [--skip P ...]

Two workflows write listing-analysis/ on the data branch, at the same time: Listing summaries (summaries/, every few
minutes' work) and Photo tags (everything else, runs of up to 80+ minutes). Each clones the branch when it starts
and saves when it ends, so the branch has usually moved on by then. This saves ONLY what this job changed:

1. The change set is fixed once: every file under the given paths (minus --skip) that differs between the clone's
   HEAD (what the job started from: the BASE) and the working tree. A file the job did not change is never written,
   so a stale copy in this clone can never overwrite a newer one the other workflow saved meanwhile.
2. Each attempt fetches the branch tip, lays the change set over the TIP's tree (a private index; the working tree
   is not touched) and pushes the new commit as a fast-forward (never --force). If someone pushed in between, the
   push is refused and the next attempt starts again from the new tip. Nothing is ever rebased or reset.
3. Files with one owner (summaries/<city>.json: Listing summaries; <city>.json, crops/, tag-history/, ...: Photo
   tags) take this job's version. The two files both write are merged three ways (base, ours, tip):
     usage-ledger.jsonl   by line (counted, so equal lines both count): the lines this job added are added to the
                          tip's, the lines it dropped (entries over 8 days old) are dropped from the tip's, every
                          other tip line stays; sorted by "at"
                          (stable), so decide_mode's newest-last reading of limit hits keeps its meaning
     repair-health.json   by record: only the components:<key> records this job changed (added, changed or removed)
                          are applied to the tip's document; Photo tags owns photos.analyse:*, Listing summaries owns
                          summary:*, so neither can undo the other's

When it pushed a commit it writes `saved=true` to $GITHUB_OUTPUT (when set), and with --note PATH also
`noted=true` when that commit changed a file under PATH, so a later step can follow up only on such a save
(listing-summaries.yml starts the site build, after a run the schedule watchdog started, when summaries/ changed).

So whatever order the two saves land in, and however often one is refused, the branch ends with both jobs' writes
(engine/tests/test_save_store.py runs both orders and a push race on real repositories). Standard library only.
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
LEDGER = "listing-analysis/usage-ledger.jsonl"
HEALTH = "listing-analysis/repair-health.json"
BRANCH = "data"


def _lines(text):
    return [line for line in (text or "").splitlines() if line.strip()]


def _at(line):
    try:
        entry = json.loads(line)
        return str(entry.get("at", "")) if isinstance(entry, dict) else ""
    except ValueError:
        return ""


def merge_ledger(base, ours, tip):
    """The tip's ledger plus the lines this job added, minus the lines this job pruned; sorted by "at" (stable).

    Counted as multisets: one run stamps all its summary calls with the run's start time, so two of its lines can be
    the same text and both count. A line already added to the tip (a push that landed though it was reported as
    failed) is not added twice."""
    if ours is None:     # this job removed the file: keep the other writer's
        return tip
    b, o, t = Counter(_lines(base)), _lines(ours), _lines(tip)
    dropped = b - Counter(o)
    todo = Counter(o) - b - (Counter(t) - b)
    out = []
    for line in t:
        if dropped[line]:
            dropped[line] -= 1
        else:
            out.append(line)
    for line in o:
        if todo[line]:
            todo[line] -= 1
            out.append(line)
    out.sort(key=_at)
    return "".join(line + "\n" for line in out)


def _health(text):
    try:
        doc = json.loads(text or "")
        if isinstance(doc, dict) and isinstance(doc.get("components"), dict):
            return doc
    except ValueError:
        pass
    return None


def merge_health(base, ours, tip):
    """The tip's health document with only the records this job added, changed or removed applied to it."""
    mine = _health(ours)
    if mine is None:     # removed or damaged here: keep the other writer's
        return tip
    before = (_health(base) or {}).get("components") or {}
    doc = _health(tip) or {"version": 1, "components": {}}
    for key in sorted(set(before) | set(mine["components"])):
        if before.get(key) != mine["components"].get(key):
            if key in mine["components"]:
                doc["components"][key] = mine["components"][key]
            else:
                doc["components"].pop(key, None)
    return json.dumps(doc, indent=1, sort_keys=True) + "\n"    # engine/ai_health.py write()


SHARED = {LEDGER: merge_ledger, HEALTH: merge_health}


class Store:
    def __init__(self, root, index):
        self.root, self.env = str(root), dict(os.environ, GIT_INDEX_FILE=str(index))

    def git(self, *args, data=None, check=True, index=True):
        res = subprocess.run(["git", "-C", self.root, *args], input=data, capture_output=True,
                             env=self.env if index else None, check=False)
        if check and res.returncode:
            raise RuntimeError(f"git {args[0]} failed: {res.stderr.decode(errors='replace').strip()[:300]}")
        return res

    def out(self, *args, **kw):
        return self.git(*args, **kw).stdout.decode().strip()

    def show(self, commit, path):
        if not commit:
            return None
        res = self.git("cat-file", "blob", f"{commit}:{path}", check=False)
        return res.stdout.decode() if res.returncode == 0 else None

    def changes(self, base, paths, skip):
        """{path: (mode, blob) or None (deleted)}: what this job changed under ``paths`` (not ``skip``) since base."""
        def present(p):
            return Path(self.root, p).exists() or (base and self.git("cat-file", "-e", f"{base}:{p}", check=False)
                                                   .returncode == 0)
        specs = [p for p in paths if present(p)]
        if not specs:
            return {}
        specs += [f":(exclude){p}" for p in skip]
        self.git("read-tree", base or "--empty")
        self.git("add", "-A", "--", *specs)
        names = self.out("diff", "--cached", "--name-status", "--no-renames", "-z", base or EMPTY_TREE, "--", *specs)
        parts = [p for p in names.split("\0") if p]
        staged = {}
        for row in self.out("ls-files", "-s", "-z", "--", *specs).split("\0"):
            if row:
                meta, _, path = row.partition("\t")
                mode, blob = meta.split()[:2]
                staged[path] = (mode, blob)
        return {path: None if status == "D" else staged[path] for status, path in zip(parts[::2], parts[1::2])}

    def tip(self):
        """The branch tip on the remote now (fetched), or None while the branch does not exist."""
        if self.git("ls-remote", "--exit-code", "--heads", "origin", BRANCH, check=False, index=False).returncode:
            return None
        self.git("fetch", "-q", "origin", BRANCH, index=False)
        return self.out("rev-parse", "FETCH_HEAD", index=False)

    def commit_over(self, tip, base, changes, message):
        """A commit on top of ``tip`` with ``changes`` laid over its tree; None when that changes nothing."""
        self.git("read-tree", tip or "--empty")
        info = []
        for path, entry in sorted(changes.items()):
            if path in SHARED:
                ours = None if entry is None else self.git("cat-file", "blob", entry[1]).stdout.decode()
                merged = SHARED[path](self.show(base, path), ours, self.show(tip, path))
                if merged is None:
                    continue
                blob = self.out("hash-object", "-w", "--stdin", data=merged.encode())
                info.append(f"100644 {blob}\t{path}")
            elif entry is None:
                info.append(f"0 {'0' * 40}\t{path}")
            else:
                info.append(f"{entry[0]} {entry[1]}\t{path}")
        if info:
            self.git("update-index", "--index-info", data=("\n".join(info) + "\n").encode())
        tree = self.out("write-tree")
        if tree == (self.out("rev-parse", f"{tip}^{{tree}}") if tip else EMPTY_TREE):
            return None
        return self.out("commit-tree", tree, *(["-p", tip] if tip else []), "-m", message)

    def push(self, commit):
        return self.git("push", "-q", "origin", f"{commit}:refs/heads/{BRANCH}", check=False, index=False).returncode == 0


def save(root, paths, skip=(), message="Analysis store", attempts=5, pause=10, log=print, before_push=None, note=None):
    """Save this job's changes under ``paths`` to the data branch. True when saved (or nothing to save)."""
    with tempfile.TemporaryDirectory() as tmp:
        store = Store(root, Path(tmp) / "index")
        res = store.git("rev-parse", "-q", "--verify", "HEAD", check=False, index=False)
        base = res.stdout.decode().strip() if res.returncode == 0 else None
        changes = store.changes(base, paths, skip)
        if not changes:
            log("Nothing changed in this job's part of the store.")
            return True
        log(f"{len(changes)} files changed in this job's part of the store.")
        for attempt in range(1, attempts + 1):
            try:
                tip = store.tip()
                commit = store.commit_over(tip, base, changes, message)
                if commit is None:
                    log("The branch already holds these changes.")
                    return True
                if before_push:
                    before_push(attempt)
                if store.push(commit):
                    log(f"Saved to the {BRANCH} branch (attempt {attempt}).")
                    if os.environ.get("GITHUB_OUTPUT"):
                        noted = note and any(p == note or p.startswith(note.rstrip("/") + "/") for p in changes)
                        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
                            f.write("saved=true\n" + ("noted=true\n" if noted else ""))
                    return True
                log(f"The {BRANCH} branch moved on; trying again on its new tip.")
            except RuntimeError as err:
                log(f"::warning::Attempt {attempt}: {err}")
            if attempt < attempts:
                time.sleep(pause * attempt)
    return False


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("store", help="the clone of the data branch the job worked in")
    parser.add_argument("--message", required=True)
    parser.add_argument("--path", action="append", required=True, help="a path this job writes (repeatable)")
    parser.add_argument("--skip", action="append", default=[], help="a path under --path it never saves (repeatable)")
    parser.add_argument("--note", help="say noted=true in the step outputs when a saved file is under this path")
    parser.add_argument("--attempts", type=int, default=5)
    parser.add_argument("--pause", type=float, default=10, help="seconds before the second attempt (then x2, x3...)")
    args = parser.parse_args(argv)
    for name, value in (("GIT_AUTHOR_NAME", "realist-pipeline"), ("GIT_AUTHOR_EMAIL", "actions@users.noreply.github.com")):
        os.environ.setdefault(name, value)
        os.environ.setdefault(name.replace("AUTHOR", "COMMITTER"), value)
    if save(args.store, args.path, args.skip, args.message, args.attempts, args.pause, note=args.note):
        return 0
    print(f"::error::Could not save the store to the {BRANCH} branch after {args.attempts} attempts")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
