"""No Philadelphia or Norfolk home waits long for its summary or its photo findings: checked at every site build.

    python .github/scripts/fill_check.py check DATA STORE   the Data pipeline's "Fill check" step: read the cards just
                                                            built (DATA/<place>/listing-cards.json), keep the record
                                                            in STORE/build-state/fill.json (data branch)
    python .github/scripts/fill_check.py alert              open, update or close the owner's issue (its environment)
    python .github/scripts/fill_check.py alert --dry-run    only print what it would do

Why. A new home's card is filled by two other workflows (Listing summaries, Photo tags), each on its own timer, with
its own caps, on a plan with usage limits. Nothing measured whether they kept up, so a home could sit unfilled for
days and only a visitor would notice.

The rule. A card says why it has no summary or no photo findings (listing_cards: summaryNone, photoNone). Every code
but "pending" is final for the listing as harvested (the publisher gave no description, fewer than three photos, the
AI found no fact that passed the checks). "pending" means our own work is still owed. Each build records, per home
and kind, the first build that showed it pending (`since`), and drops it when it no longer is. A home pending for
more than HOURS is late. The clock starts at the first build that showed it waiting, not the day the home was
first seen: a home listed days ago whose gallery was only read today has been owed its findings since today.

  state ok         nothing is waiting
  state waiting    homes are waiting, none longer than HOURS
  state late       at least one is: a ::warning:: on the run, and the fill-alert job opens (or rewrites) one issue
  state recovered  the build before this one was late and this one is not: the alert job closes the issue

A place whose cards cannot be read keeps its record as it was and is not judged in that build. The check never fails
a build. The record holds card ids and times only (both already public on the site).

Standard library only. `alert` needs GITHUB_TOKEN (issues: write) and GITHUB_REPOSITORY, and reads ITEMS (JSON: what
is late, [] to close) and optionally NOTE and RUN_URL; the issue itself is kept by test_gate.py's `alert`.
"""
import importlib.util
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

RECORD = "build-state/fill.json"
PLACES = {"philadelphia": "Philadelphia", "norfolk": "Norfolk"}
# card field that says why the home has none -> what is owed, in the issue's words
KINDS = {"summaryNone": "a summary", "photoNone": "photo findings"}
PENDING = "pending"
HOURS = 8        # a home may wait this long (a night harvest at about 1 am Eastern is due by mid-morning)
TITLE = "Philadelphia or Norfolk homes have waited too long for their summary or photo findings"


def test_gate():
    """test_gate.py (beside this file), for the issue code the two checks share."""
    spec = importlib.util.spec_from_file_location("test_gate", Path(__file__).with_name("test_gate.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _at(text):
    try:
        at = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return at if at.tzinfo else None


def read_cards(data, place):
    """The place's cards as built, or None when the file is not there or not the expected shape."""
    try:
        doc = json.loads(Path(data, place, "listing-cards.json").read_text())
    except (OSError, ValueError):
        return None
    cards = doc.get("cards") if isinstance(doc, dict) else None
    return cards if isinstance(cards, list) else None


def read_record(store):
    try:
        doc = json.loads(Path(store, RECORD).read_text())
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def waiting(cards, before, now):
    """{field: {card id: since}} for one place: pending homes, each with the time it was first seen pending
    (``before``: the same from the last build; an entry not understood starts again now)."""
    out = {field: {} for field in KINDS}
    for card in cards:
        if not isinstance(card, dict) or not card.get("id"):
            continue
        for field in KINDS:
            if card.get(field) == PENDING:
                old = (before.get(field) or {}).get(str(card["id"])) if isinstance(before.get(field), dict) else None
                out[field][str(card["id"])] = old if _at(old) and _at(old) <= now else now.isoformat()
    return out


def check(data, store, now=None):
    """(state, items, note, record, lines). ``items``: what is late, as stable names ("Philadelphia: photo findings");
    ``note``: the same with this build's counts; ``lines``: one line a place for the run log."""
    now = now or datetime.now(timezone.utc)
    old = read_record(store)
    places, items, notes, lines = {}, [], [], []
    for place, label in PLACES.items():
        before = (old.get("places") or {}).get(place)
        before = before if isinstance(before, dict) else {}
        cards = read_cards(data, place)
        if cards is None:
            places[place] = before
            lines.append(f"{place}: cards not readable; not judged in this build")
            continue
        places[place] = waiting(cards, before, now)
        parts = []
        for field, owed in KINDS.items():
            since = [_at(v) for v in places[place][field].values()]
            hours = [(now - s) / timedelta(hours=1) for s in since]
            late = [h for h in hours if h > HOURS]
            parts.append(f"{len(hours)} waiting for {owed}" + (f" (longest {max(hours):.1f} h)" if hours else ""))
            if late:
                items.append(f"{label}: {owed}")
                notes.append(f"{label}: {len(late)} of {len(hours)} waiting homes have waited more than {HOURS} hours "
                             f"for {owed} (longest {max(late):.0f} h)")
        lines.append(f"{place}: {len(cards)} cards, " + ", ".join(parts))
    state = "late" if items else "recovered" if old.get("late") else \
        "waiting" if any(v for p in places.values() for v in p.values()) else "ok"
    record = {"checkedAt": now.isoformat(), "hours": HOURS, "late": bool(items), "places": places}
    return state, items, "; ".join(notes), record, lines


def run(data, store, now=None, env=None):
    env = os.environ if env is None else env
    state, items, note, record, lines = check(data, store, now)
    path = Path(store, RECORD)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=1, sort_keys=True) + "\n")
    for line in lines:
        print(f"[fill] {line}")
    if state == "late":
        print(f"::warning::Fill check: {note}")
    print(f"fill check: {state}")
    if env.get("GITHUB_OUTPUT"):
        with open(env["GITHUB_OUTPUT"], "a") as f:
            f.write(f"state={state}\nitems={json.dumps(items)}\nnote={note}\n")
    return 0


def body(items, note="", run_url=""):
    seen = f" ([build]({run_url}))" if run_url else ""
    listed = "".join(f"- {i}\n" for i in items)
    text = (f"At the latest site build{seen}, homes on the site had been waiting more than {HOURS} hours for:\n"
            + listed + (f"\nAt that build: {note}.\n" if note else "") +
            "\nThese are homes the harvest brought in with a description or at least three photos, so the work is "
            "ours to do and has not been done. The usual causes, each named in the run log of the workflow that "
            "does the work (Listing summaries, Photo tags):\n"
            "- `photo tagging mode slow`: the Claude plan is past 60% of its 5-hour or 75% of its weekly limit, so "
            "only a few priority homes are tagged a run;\n"
            "- `usage limit` or `ai/unavailable`: the plan's limit was reached, or the sign-in token has expired "
            "(renew `CLAUDE_CODE_OAUTH_TOKEN`);\n"
            "- `time budget ... reached`: more homes were queued than one run does; later runs carry on;\n"
            "- no recent run at all: GitHub skipped the timers (the Schedule watchdog starts them again).\n")
    return (text + "\nThis issue is kept by `.github/scripts/fill_check.py` and closes itself at the first build "
            "with no home waiting that long.\n\n" + test_gate().MARK % json.dumps(items, sort_keys=True))


def main(argv):
    if len(argv) >= 3 and argv[0] == "check":
        return run(argv[1], argv[2])
    if argv and argv[0] == "alert":
        env, gate = os.environ, test_gate()
        items = json.loads(env.get("ITEMS") or "[]")
        if not isinstance(items, list) or not all(isinstance(i, str) for i in items):
            print("::error::alert: ITEMS not understood")
            return 1
        did = gate.alert(items, gate.issues_api(env["GITHUB_REPOSITORY"], env["GITHUB_TOKEN"]), env.get("NOTE", ""),
                         env.get("RUN_URL", ""), dry="--dry-run" in argv, title=TITLE, write=body,
                         back="No home is waiting that long any more",
                         changed="What is late changed; see above.")
        print(f"issue: {did}" + (" (dry run: nothing was written)" if "--dry-run" in argv else ""))
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
