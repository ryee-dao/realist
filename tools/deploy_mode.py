"""Fast or full: may this pipeline run skip the harvest and reuse the data the live site already serves?

    python tools/deploy_mode.py              in the Data pipeline (reads its environment, writes mode= and reason=)
    python tools/deploy_mode.py --paths a b  classify these paths only (prints fast or full)

Fast only for a push whose every changed file is page code: under web/ but not web/public/data/ (which the pipeline
builds). Everything else, and anything this script cannot establish for certain, is full:
  - any event other than a push (schedule, workflow_run, manual run);
  - a force-push, a new branch (no previous commit), or a previous commit that cannot be fetched or is not an
    ancestor of the pushed one;
  - any changed file outside page code, in any commit of the push or in the push's net change;
  - no changed files found, or any error.
Never fails: on an error it reports full.
"""
import base64
import os
import subprocess
import sys

FAST, FULL = "fast", "full"
PAGE_ROOT = "web/"
NOT_PAGE = ("web/public/data/", "web/dist/", "web/node_modules/")   # built output and installed packages, not code


def is_page_code(path):
    """True for a repository path that only changes the site's page code (sources, static assets, web build config)."""
    p = path.strip()
    if not p or p.startswith("/") or "\\" in p or ".." in p.split("/"):
        return False
    if not p.startswith(PAGE_ROOT) or p == PAGE_ROOT:
        return False
    if p.rstrip("/") in [n.rstrip("/") for n in NOT_PAGE]:
        return False
    return not p.startswith(NOT_PAGE)


def classify(paths):
    """(mode, reason) for a set of changed paths."""
    paths = sorted({p.strip() for p in paths if p and p.strip()})
    if not paths:
        return FULL, "no changed files found"
    other = [p for p in paths if not is_page_code(p)]
    if other:
        shown = ", ".join(other[:5]) + (f" and {len(other) - 5} more" if len(other) > 5 else "")
        return FULL, f"{len(other)} of {len(paths)} changed files are not page code ({shown})"
    return FAST, f"all {len(paths)} changed files are page code under web/"


def _git(args, token=None):
    cmd = ["git"]
    if token:
        auth = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        cmd += ["-c", f"http.https://github.com/.extraheader=AUTHORIZATION: basic {auth}"]
    result = subprocess.run(cmd + args, capture_output=True, text=True)
    return result.returncode, result.stdout


def decide(event, before, after, forced, git=_git, token=None):
    """(mode, reason) for this run. `git(args, token=None)` returns (exit code, stdout)."""
    if event != "push":
        return FULL, f"a {event or 'unknown'} run always takes the full path"
    if str(forced).lower() == "true":
        return FULL, "force-push"
    if not after:
        return FULL, "pushed commit unknown"
    if not before or set(before) == {"0"}:
        return FULL, "new branch or no previous commit"
    shallow = git(["rev-parse", "--is-shallow-repository"])[1].strip() == "true"
    # Commits and trees only (no file contents): enough to list changed paths.
    fetch = ["fetch", "--quiet", "--no-tags", "--filter=blob:none"] + (["--unshallow"] if shallow else [])
    if git(fetch + ["origin", after, before], token=token)[0] != 0:
        return FULL, "could not fetch the previous and pushed commits"
    for sha in (before, after):
        if git(["cat-file", "-e", f"{sha}^{{commit}}"])[0] != 0:
            return FULL, f"commit {sha[:12]} not found"
    if git(["merge-base", "--is-ancestor", before, after])[0] != 0:
        return FULL, "previous commit is not an ancestor of the pushed one"
    code1, net = git(["diff", "--name-only", "--no-renames", before, after])
    code2, each = git(["log", "--format=", "--name-only", "--no-renames", f"{before}..{after}"])
    if code1 != 0 or code2 != 0:
        return FULL, "could not list the changed files"
    mode, reason = classify(net.splitlines() + each.splitlines())
    count = git(["rev-list", "--count", f"{before}..{after}"])[1].strip() or "?"
    return mode, f"{reason}; {count} commit(s) {before[:7]}..{after[:7]}"


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["--paths"]:
        mode, reason = classify(argv[1:])
        print(f"{mode}: {reason}")
        return 0
    env = os.environ
    try:
        mode, reason = decide(env.get("EVENT", ""), env.get("BEFORE", ""), env.get("AFTER", ""),
                              env.get("FORCED", ""), token=env.get("GH_TOKEN") or None)
    except Exception as e:   # any surprise means full
        mode, reason = FULL, f"could not decide ({type(e).__name__}: {e})"
    reason = reason.replace("\n", " ").replace("\r", " ")
    print(f"Pipeline mode: {mode} ({reason})")
    out = env.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a") as fh:
            fh.write(f"mode={mode}\nreason={reason}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
