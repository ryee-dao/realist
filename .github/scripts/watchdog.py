"""Start a scheduled workflow again when GitHub skipped its slot, or when its run failed; and start the listings
harvest when the home station has gone quiet.

GitHub drops or delays scheduled runs without notice. For each workflow listed below this reads the cron line from
the workflow file itself, finds the latest slot that is at least GRACE old, and looks at the runs made since then:

  a run succeeded, or one is still queued or running   -> nothing to do
  no run at all since the slot                         -> start one
  every run since the slot failed                      -> start one (at most TRIES runs per slot)

The workflows in RETRY (the listings harvest, photo tags, listing summaries) retry a failure more slowly instead: when
their latest finished run failed (failure, timed out or cancelled), one more run is started RETRY_AFTER (1 hour) after
it ended, and after RETRIES (3) retries in a row that all failed, none until a slot comes round (decide).

The home station (engine/station.py) is the listings harvest's primary reader; GitHub stands in while home is stale.
GitHub's own harvest would only stand in at its cron slots, which are up to 12 hours apart and often skipped. So each
time this runs it reads home's public heartbeat (stations/home/heartbeat.json on the data branch: a delivery time and
counts, readable without the station key) and, while home is stale by the engine's own rule (station.fresh,
STALE_HOURS), starts a for-sale harvest when none started since home went stale or in the last RUN_EVERY_HOURS,
whichever is later, and none is queued or running (home_due). So while home stays down the cloud reads about every
8 hours; once home delivers again, this stops.

Standard library only (engine.station is too). Needs GITHUB_TOKEN (actions: write, contents: read) and
GITHUB_REPOSITORY; --dry-run only prints.
"""
import base64
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

GRACE = timedelta(minutes=30)     # how late a slot may be before it counts as skipped
TRIES = 3                         # runs per slot, counting GitHub's own
# file -> run events that do NOT count as that slot's run (a rebuild after a harvest is not the daily harvest)
# reader-repair.yml: its daily slot is the canary (the repair job's self-check); a run after a harvest or a push is not it
# listing-summaries.yml: hourly at :11; a run after a harvest counts for the slot (it did the same work), as for photo tags
WORKFLOWS = {"listings.yml": (), "photo-tags.yml": (), "listing-summaries.yml": (), "pipeline.yml": ("workflow_run",),
             "reader-repair.yml": ("workflow_run", "push")}
API = "https://api.github.com"
RETRY = {"listings.yml", "photo-tags.yml", "listing-summaries.yml"}
RETRY_AFTER = timedelta(hours=1)  # a failed run is retried this long after it ended
RETRIES = 3                       # retries in a row; after that, only the slots
FAILED = ("failure", "timed_out", "cancelled")
HARVEST = "listings.yml"          # the for-sale harvest the home station stands in front of
FOR_SALE_TITLE = "(for sale)"     # listings.yml run-name of a run started with mode for_sale
# pipeline.yml run-name of a rebuild another workflow dispatched in place of its workflow_run (the `after` input): it
# counts as the workflow_run it stands in for
AFTER_TITLE = "(after "
HEARTBEAT = "stations/home/heartbeat.json"   # on the data branch (engine/station.py: FOLDER, PRIMARY_STATION, HEARTBEAT)


def station():
    """engine/station.py, for its staleness rule and schedule (imported here: the numbers live there only)."""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from engine import station as module
    return module


def _at(text):
    return datetime.fromisoformat(str(text).replace("Z", "+00:00"))


def _field(text, top):
    """One cron field (a number list, * or */n) as a sorted list of values below `top`."""
    if text == "*":
        return list(range(top))
    if m := re.fullmatch(r"\*/(\d+)", text):
        return list(range(0, top, int(m[1])))
    if re.fullmatch(r"\d+(,\d+)*", text):
        return sorted({int(v) for v in text.split(",") if int(v) < top})
    raise ValueError(f"cron field not understood: {text}")


def crons(workflow_text):
    return re.findall(r"^\s*-\s*cron:\s*[\"']([^\"']+)[\"']", workflow_text, re.M)


def latest_slot(cron, now):
    """The newest time this daily cron line fired at or before `now` (UTC)."""
    minute, hour, *rest = cron.split()
    if rest != ["*", "*", "*"]:
        raise ValueError(f"only daily schedules are watched: {cron}")
    for back in (0, 1):
        day = (now - timedelta(days=back)).replace(hour=0, minute=0, second=0, microsecond=0)
        slots = [day + timedelta(hours=h, minutes=m) for h in _field(hour, 24) for m in _field(minute, 60)]
        if past := [s for s in slots if s <= now]:
            return max(past)
    raise ValueError(f"no slot found for {cron}")


def failed_in_a_row(runs):
    """How many of the newest finished runs (skipped ones aside) failed, timed out or were cancelled, in a row."""
    done = sorted((r for r in runs if r["status"] == "completed" and r["conclusion"] != "skipped"),
                  key=lambda r: r["created_at"], reverse=True)
    n = 0
    for r in done:
        if r["conclusion"] not in FAILED:
            break
        n += 1
    return n, (done[0] if done else None)


def _event(run):
    """The run's event; "workflow_run" for a rebuild dispatched in place of one (AFTER_TITLE in its title)."""
    return "workflow_run" if AFTER_TITLE in str(run.get("display_title") or "") else run["event"]


def decide(runs, slot, ignore=(), now=None, retry=False):
    """'ok', 'wait', 'start' or 'stop' for the runs (API objects) of one workflow, given its latest due slot.
    With `retry` (RETRY): a failed latest run is retried RETRY_AFTER after it ended, RETRIES times in a row at most."""
    since = [r for r in runs if _event(r) not in ignore and _at(r["created_at"]) >= slot - timedelta(minutes=1)]
    if any(r["status"] != "completed" for r in runs):
        return "wait"                       # anything queued or running will do the work, whatever started it
    counted = [r for r in since if r["conclusion"] != "skipped"]
    if retry:
        streak, latest = failed_in_a_row(runs)
        if not counted:
            return "start"                  # the slot itself was skipped: its run, not a retry
        if streak == 0:
            return "ok"
        if streak > RETRIES:
            return "stop"                   # the first failure and RETRIES retries all failed: the slots take over
        if now - _at(latest.get("updated_at") or latest["created_at"]) < RETRY_AFTER:
            return "wait"
        return "start"
    if any(r["conclusion"] == "success" for r in since):
        return "ok"
    if len(counted) >= TRIES:               # failed, timed out or cancelled
        return "stop"
    return "start"


def home_due(heartbeat, runs, now, st=None):
    """'fresh', 'wait', 'ran' or 'start': whether to start a for-sale harvest because the home station is stale.
    `heartbeat`: home's heartbeat (a dict) or None when it has none. A run counts whatever its outcome (a failed one
    is retried by `decide`); a run started in the hour of the sold slot (live_listings.MODE_BY_HOUR) read sold homes
    and does not count, unless its title says it read for sale (listings.yml run-name: one this check started)."""
    st = st or station()
    delivered = (heartbeat or {}).get("deliveredAt") if isinstance(heartbeat, dict) else None
    if st.fresh(delivered, now):
        return "fresh"
    if any(r["status"] != "completed" for r in runs):
        return "wait"
    since = now - timedelta(hours=st.RUN_EVERY_HOURS)
    try:
        stale_from = _at(delivered) + timedelta(hours=st.STALE_HOURS)
        if stale_from.tzinfo and since < stale_from <= now:
            since = stale_from
    except (TypeError, ValueError):
        pass                                # no heartbeat, or no time in it: home never delivered
    for r in runs:
        at = _at(r.get("run_started_at") or r["created_at"])
        for_sale = str(r.get("display_title") or "").endswith(FOR_SALE_TITLE) or st.feed.scheduled_mode(at) == "for_sale"
        if r["conclusion"] != "skipped" and at >= since and for_sale:
            return "ran"
    return "start"


def read_heartbeat(repo, token):
    """Home's public heartbeat from the data branch, or None when there is none (home never delivered)."""
    try:
        got = _call(f"/repos/{repo}/contents/{HEARTBEAT}?ref=data", token)
    except urllib.error.HTTPError as err:
        if err.code == 404:
            return None
        raise
    doc = json.loads(base64.b64decode(got.get("content") or ""))
    return doc if isinstance(doc, dict) else None


def _call(path, token, body=None):
    req = urllib.request.Request(API + path, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                                          "User-Agent": "realist-watchdog"}, method="POST" if body is not None else "GET")
    with urllib.request.urlopen(req, timeout=30) as res:
        raw = res.read()
    return json.loads(raw) if raw else {}


def main(argv):
    dry = "--dry-run" in argv
    repo, token = os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"]
    ref = os.environ.get("GITHUB_REF_NAME") or "main"
    now = datetime.now(timezone.utc)
    failed = False
    for name, ignore in WORKFLOWS.items():
        try:
            lines = crons(Path(".github/workflows", name).read_text())
            slot = max(latest_slot(c, now - GRACE) for c in lines)
            runs = _call(f"/repos/{repo}/actions/workflows/{name}/runs?per_page=30", token)["workflow_runs"]
            verdict = decide(runs, slot, ignore, now, name in RETRY)
            print(f"{name}: slot {slot:%Y-%m-%d %H:%M} UTC -> {verdict}")
            if verdict == "start":
                print(f"::warning::{name} has no good run for its {slot:%H:%M} UTC slot, or its last run failed over "
                      f"an hour ago; starting one.")
                if not dry:
                    _call(f"/repos/{repo}/actions/workflows/{name}/dispatches", token, {"ref": ref})
            elif verdict == "stop":
                print(f"::error::{name} failed {RETRIES + 1 if name in RETRY else TRIES} times in a row; not retried "
                      f"until the next slot.")
                failed = True
            if name == HARVEST and verdict in ("ok", "stop"):
                failed |= stand_in(repo, token, ref, runs, now, dry)
        except Exception as err:            # one workflow's trouble must not stop the check of the others
            print(f"::error::Could not check {name}: {err}")
            failed = True
    return 1 if failed else 0


def stand_in(repo, token, ref, runs, now, dry):
    """Start a for-sale harvest when the home station is stale and nothing read for it lately (home_due). Returns
    True when the check itself failed."""
    try:
        st = station()
        beat = read_heartbeat(repo, token)
        verdict = home_due(beat, runs, now, st)
        delivered = _at(beat["deliveredAt"]) if beat and beat.get("deliveredAt") else None
        age = f"{(now - delivered).total_seconds() / 3600:.1f}" if delivered else "none"
        print(f"home station: last delivery {age} h ago (stale after {st.STALE_HOURS} h) -> {verdict}")
        if verdict == "start":
            print(f"::warning::The home station is stale and no harvest started in the last {st.RUN_EVERY_HOURS} h "
                  f"or since it went stale; starting a for-sale harvest.")
            if not dry:
                _call(f"/repos/{repo}/actions/workflows/{HARVEST}/dispatches", token,
                      {"ref": ref, "inputs": {"mode": "for_sale"}})
        return False
    except Exception as err:                # the slot checks above stand whatever happens here
        print(f"::error::Could not check the home station: {type(err).__name__}")
        return True


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
