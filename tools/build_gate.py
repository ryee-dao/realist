"""Rebuild or not: does this Data pipeline run, started by a Photo tags or Listing summaries run, have anything new?

    python tools/build_gate.py key STORE            print the site-input key of the data-branch clone in STORE
    python tools/build_gate.py decide STORE         in the pipeline's gate job (reads its environment, writes build=
                                                     and reason= to $GITHUB_OUTPUT)
    python tools/build_gate.py mark STORE KEY       write STORE/build-state/site-build.json after a build that read KEY

The hourly Photo tags and Listing summaries workflows commit to the data branch only when their part of the store
changed (.github/scripts/save_store.py), but the usage ledger and the AI health file change on most runs without
anything the site shows changing.
`workflow_run` cannot read the triggering run's outputs, so the signal is the data branch itself: the KEY is a hash of
the listing-analysis/ tree (file paths and git blob ids, read with `git ls-tree`, no file content) without the files no
page reads (NOT_SITE). Each full build records the key it read in build-state/site-build.json on the data branch;
the next run started by one of them (GATED) compares that with the branch's key now and skips the build when they
are equal. It compares with the last recorded BUILD, not with what its own trigger wrote, so a run that replaced a
waiting one in the pipeline's concurrency group still builds whatever the replaced one would have (pipeline.yml).

Build (and any doubt) unless ALL of these hold:
  - the run was started by a "Photo tags" or "Listing summaries" run that finished, failed or not (its store is saved
    either way; a push, the daily schedule, a manual run or a listings harvest always builds: a harvest brings new
    listings through the listings cache, which this key does not see), or by such a run dispatching the pipeline in
    place of its workflow_run (TRIGGER from the pipeline's `after` input: a run the workflow token started starts no
    workflow_run, so the Listing summaries workflow starts the pipeline itself when it saved something);
  - the last recorded build is under MAX_AGE_HOURS old (so nothing stays stale for long if this signal is ever wrong);
  - the key it recorded equals the key now.
Never fails: on an error it says build.
"""
import hashlib
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ANALYSIS = "listing-analysis"
# Files under listing-analysis/ that no page reads: the usage ledger, the AI jobs' health, the tag history for the
# backtest, and the backend comparisons (README "Listing tags"). Everything else there counts (photo tags, crops,
# summaries...).
NOT_SITE = ("usage-ledger.jsonl", "repair-health.json", "tag-history/", "comparisons/")
MARKER = "build-state/site-build.json"
MAX_AGE_HOURS = 20
PHOTO_TAGS = "Photo tags"
SUMMARIES = "Listing summaries"
GATED = (PHOTO_TAGS, SUMMARIES)     # workflows whose finishing starts a rebuild only when the site's inputs changed


def site_key(ls_tree):
    """sha256 of the `git ls-tree -r HEAD -- listing-analysis` lines that reach the site (sorted, NOT_SITE left out)."""
    keep = []
    for line in ls_tree.splitlines():
        meta, _, path = line.partition("\t")
        if not path.startswith(ANALYSIS + "/"):
            continue
        rel = path[len(ANALYSIS) + 1:]
        if any(rel == n or (n.endswith("/") and rel.startswith(n)) for n in NOT_SITE):
            continue
        keep.append(f"{meta.split()[-1] if meta.split() else ''} {path}")
    return hashlib.sha256("\n".join(sorted(keep)).encode()).hexdigest()


def store_key(store):
    out = subprocess.run(["git", "-C", str(store), "ls-tree", "-r", "HEAD", "--", ANALYSIS],
                         capture_output=True, text=True, check=True).stdout
    return site_key(out)


def decide(event, trigger, conclusion, marker, key_now, now):
    """(build: bool, reason). ``marker``: the recorded build ({"key", "builtAt"}) or None. A workflow_dispatch whose
    ``trigger`` (the `after` input) is a GATED workflow is that workflow's finished run, as its workflow_run would be."""
    if event == "workflow_dispatch" and trigger in GATED:
        event, conclusion = "workflow_run", conclusion or "success"
    if event != "workflow_run":
        return True, f"{event or 'unknown'} run"
    if trigger not in GATED:
        return True, f"started by {trigger or 'an unknown workflow'}"
    if conclusion not in ("success", "failure"):   # a failed run may still have saved its store: compared below
        return False, f"the {trigger} run did not finish ({conclusion or 'unknown'})"
    if not isinstance(marker, dict) or not marker.get("key") or not marker.get("builtAt"):
        return True, "no record of the last build"
    try:
        built = datetime.fromisoformat(str(marker["builtAt"]))
    except ValueError:
        return True, "the last build's record is unreadable"
    if built.tzinfo is None or now - built >= timedelta(hours=MAX_AGE_HOURS):
        return True, f"the last build is {MAX_AGE_HOURS} hours old or more"
    if not key_now:
        return True, "the data branch could not be read"
    if marker["key"] != key_now:
        return True, "what the site shows changed since the last build"
    return False, f"nothing the site shows changed since the build of {marker['builtAt'][:16]}Z ({trigger} run)"


def read_marker(store):
    try:
        out = subprocess.run(["git", "-C", str(store), "show", f"HEAD:{MARKER}"], capture_output=True, text=True,
                             check=True).stdout
        return json.loads(out)
    except (subprocess.CalledProcessError, ValueError, OSError):
        return None


def main(argv):
    now = datetime.now(timezone.utc)
    if len(argv) >= 2 and argv[0] == "key":
        print(store_key(argv[1]))
        return 0
    if len(argv) >= 3 and argv[0] == "mark":
        path = Path(argv[1]) / MARKER
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"key": argv[2], "builtAt": now.isoformat(timespec="seconds")}) + "\n")
        return 0
    if len(argv) >= 2 and argv[0] == "decide":
        env = os.environ
        try:
            key_now = store_key(argv[1]) if Path(argv[1], ".git").exists() else None
            build, reason = decide(env.get("EVENT"), env.get("TRIGGER"), env.get("CONCLUSION"),
                                   read_marker(argv[1]) if key_now else None, key_now, now)
        except Exception as exc:   # never stops the pipeline: any doubt builds
            build, reason = True, f"could not decide ({type(exc).__name__})"
        print(f"build={'true' if build else 'false'}: {reason}")
        if env.get("GITHUB_OUTPUT"):
            with open(env["GITHUB_OUTPUT"], "a") as f:
                f.write(f"build={'true' if build else 'false'}\nreason={reason}\n")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
