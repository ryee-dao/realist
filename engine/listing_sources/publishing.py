"""Which listing sources may be published, per place. Standard library only.

    python3 -m engine.listing_sources.publishing                       the switch as it stands
    python3 -m engine.listing_sources.publishing --check DIR [DIR...]  public guard: exit 1 if a withheld source shows

Every listing source is published by default. A source set to LOCAL for a place is built on the owner's machine
(local harvest, cards, analysis, all under git-ignored folders) but nothing derived from it reaches the public site or
the public `data` branch: no card, no listing-detail file, no photo tag or defect crop, no description tag, no seed
row, no count or source-status entry. In a public build (GitHub Actions, or REALIST_PUBLIC_BUILD=1) such a source is
also never harvested, so its pages are not even read.

How it is applied (each layer on its own would be enough; together they make a slip unlikely):
  - live_listings.eligible:   a withheld source is never read in a public build;
  - live_listings.public_view: merged listings are rebuilt from the other sources' copies only (facts, description,
    photos, dates), and the withheld source's publisher entry and counts are dropped; used by merge_city in a public
    build and always by the listing seed export/import (the seed lives on the public branch);
  - listing_analysis / listing_cards read listings through public_view in a public build, and drop analysis records
    (photo tags, crops) whose photos came from a withheld source;
  - source_status leaves withheld sources out of the public status file;
  - check_public (below, and the seed script) fails on any file under the public folders that names a withheld
    source's site, key, name or listing links.
"""
import argparse
import json
import os
import re
import sys
from pathlib import Path

PUBLISH, LOCAL = "publish", "local"

# Per source, per place. Anything not listed here is PUBLISH.
SWITCH = {
    # MLSListings' listing pages say the information is "for personal, non-commercial use by the viewer and may not
    # be redistributed without explicit authorization", and its llms.txt says "Reproduction or redistribution of
    # listing content requires explicit authorization". Built locally only until the owner decided, on 2026-12-03, to
    # publish from it in both places (same rules as every source: no photo links or full photos, crops only, full
    # descriptions only in the site's listing-detail files). Set a place to LOCAL to withdraw it there: the next
    # public build then carries nothing from it.
    "mlslistings": {"san-francisco": PUBLISH, "alameda": PUBLISH},
    # Norfolk's two brokerage sites (engine/listing_sources/sierra): published like the Bay Area brokerages, listed
    # here only so that either can be withdrawn with one word (LOCAL) if its owner asks.
    "treg": {"norfolk": PUBLISH},
    "crush": {"norfolk": PUBLISH},
}

# What identifies a source in a public file: its harvester key, its display name and its site's host.
IDENTITY = {
    "mlslistings": {"names": ("MLSListings",), "hosts": ("mlslistings.com",)},
    "treg": {"names": ("TREG", "The Real Estate Group"), "hosts": ("treg.com",)},
    "crush": {"names": ("Crush Real Estate Group",), "hosts": ("wesellhamptonroadsva.com",)},
}


# Tests set this (engine/tests/__init__.py) so their results do not depend on where they run; None in real use.
OVERRIDE = None


def public_build():
    """True in a build whose outputs are published: GitHub Actions, or REALIST_PUBLIC_BUILD=1 (the seed script)."""
    if OVERRIDE is not None:
        return OVERRIDE
    flag = os.environ.get("REALIST_PUBLIC_BUILD", "").strip().lower()
    if flag in ("0", "false", "no"):
        return os.environ.get("GITHUB_ACTIONS") == "true"   # cannot be switched off inside Actions
    return flag in ("1", "true", "yes") or os.environ.get("GITHUB_ACTIONS") == "true"


def _norm(text):
    return re.sub(r"[^a-z0-9]", "", str(text or "").lower())


def key_of(source):
    """The harvester key for a key, a display name ("MLSListings") or a listing URL; None when not a switched source."""
    text = str(source or "")
    n = _norm(text)
    for key, ident in IDENTITY.items():
        if n == _norm(key) or n in {_norm(x) for x in ident["names"]}:
            return key
        if any(re.search(r"(^|[/.@])" + re.escape(h) + r"(?=[/:?#]|$)", text, re.I) for h in ident["hosts"]):
            return key
    return _norm(text) if text in SWITCH else None


def setting(source, city):
    key = key_of(source)
    return (SWITCH.get(key) or {}).get(city, PUBLISH) if key else PUBLISH


def withheld(source, city, public=None):
    """True when this source's material must be left out of what is built now for `city`."""
    public = public_build() if public is None else public
    return bool(public) and setting(source, city) != PUBLISH


def withheld_sources(city, public=None):
    """Keys withheld for `city` in this build."""
    public = public_build() if public is None else public
    return {k for k, places in SWITCH.items() if public and places.get(city, PUBLISH) != PUBLISH}


def entry_withheld(entry, city, public=None):
    """A merged row's per-publisher entry (provider key, source name, url) belongs to a withheld source."""
    if not isinstance(entry, dict):
        return False
    return any(withheld(x, city, public) for x in (entry.get("provider"), entry.get("source"), entry.get("url")) if x)


def row_withheld(row, city, public=None):
    """A listing row (or an analysis record) that comes from a withheld source by its own source, link or gallery."""
    if not isinstance(row, dict):
        return False
    own = (row.get("provider"), row.get("source"), row.get("url"), row.get("photoListingUrl"))
    return any(withheld(x, city, public) for x in own if x)


# ---------------------------------------------------------------------------- public guard

def _patterns(city):
    out = []
    for key in SWITCH:
        if (SWITCH[key] or {}).get(city, PUBLISH) == PUBLISH:
            continue
        ident = IDENTITY.get(key, {"names": (), "hosts": ()})
        out.append((key, re.compile("|".join([re.escape(h) for h in ident["hosts"]]
                                              + [r"\b" + re.escape(n) + r"\b" for n in ident["names"]]
                                              + [r'"' + re.escape(key) + r'"', r"/" + re.escape(key) + r"/"]), re.I)))
    return out


def check_public(roots, cities, scan_all=False):
    """Problems (strings) for any file under `roots` that carries a source withheld for one of `cities`.

    A file is checked for a city when its path names the city (a folder or a file stem: <city>/..., crops/<city>/,
    listing-seed/<city>.json, sources/<key>/<city>/...); with `scan_all`, every file is checked against every city's
    withheld sources (for shared files such as listing-sources.json). A withheld source's own snapshot folder
    (sources/<key>/...) is a problem wherever it appears."""
    problems = []
    for root in [Path(r) for r in roots]:
        if not root.exists():
            continue
        files = [root] if root.is_file() else sorted(p for p in root.rglob("*") if p.is_file())
        for f in files:
            rel = f.relative_to(root).as_posix() if root.is_dir() else f.name
            parts = set(re.split(r"[/.]", rel))
            for city in cities:
                pats = _patterns(city)
                if not pats or not (scan_all or city in parts):
                    continue
                for key, _ in pats:
                    if f"sources/{key}/" in f"/{rel}" or rel.startswith(f"sources/{key}/"):
                        problems.append(f"{root}/{rel}: snapshot of {key}, withheld for {city}")
                if f.suffix.lower() not in (".json", ".jsonl", ".csv", ".txt", ".md", ".html", ".js", ".gz"):
                    continue
                if f.stat().st_size > 60_000_000:
                    problems.append(f"{root}/{rel}: too large to check")
                    continue
                data = f.read_bytes()
                if f.suffix.lower() == ".gz":
                    import gzip
                    try:
                        data = gzip.decompress(data)
                    except OSError:
                        continue
                text = data.decode("utf-8", "replace")
                for key, pattern in pats:
                    hit = pattern.search(text)
                    if hit:
                        problems.append(f"{root}/{rel}: mentions {hit[0]!r} ({key} is withheld for {city})")
    return sorted(set(problems))


def describe():
    lines = []
    for key, places in SWITCH.items():
        for city, value in sorted(places.items()):
            lines.append(f"{key} in {city}: {'published' if value == PUBLISH else 'built locally only, not published'}")
    return lines


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--check", nargs="+", metavar="DIR", help="public folders or files to check")
    parser.add_argument("--city", action="append", help="places to check (default: every place in the switch)")
    parser.add_argument("--all", action="store_true", help="check every file against every place, not only files "
                                                           "whose path names the place")
    args = parser.parse_args(argv)
    for line in describe():
        print(line)
    if not args.check:
        return 0
    cities = args.city or sorted({c for places in SWITCH.values() for c in places})
    problems = check_public(args.check, cities, args.all)
    from .. import runlog
    for p in problems:
        runlog.say(f"::error::{p}" if os.environ.get("GITHUB_ACTIONS") else p)
    runlog.event("publish", None, *(("data", "guard") if problems else (None, None)), stage="sources",
                 problems=len(problems), folders=len(args.check))
    runlog.summary()
    return 1 if problems else 0


if __name__ == "__main__":
    from .. import runlog
    runlog.begin()
    sys.exit(main())
