#!/usr/bin/env python3
"""Stress test of the written headlines (engine/listing_summary.py headline pass, HEADLINE_VERSION): pick a sample,
then write a review sheet a person reads row by row. No model calls: the headlines themselves come from a run of the
headline pass on a copy of the summary store.

    python3 tools/headline_stress.py sample --cache-dir COPY --keys KEYS.json [--per-city 26] [--hoa N] [--gaps N]
    (run the headline pass on COPY for the keys in KEYS.json, saving the run's report items to ITEMS.json)
    python3 tools/headline_stress.py sheet --cache-dir COPY --keys KEYS.json [--items ITEMS.json] --out SHEET.md

``sample`` takes, per listing city, the listings the headline pass would ask (``headline_pending``: current facts,
within HEADLINE_DAYS of the list date): first up to ``--hoa`` with an HOA, fee or assessment fact (``has_hoa``) and up
to ``--gaps`` that hit a pattern the v5 rules changed (``hits_gap``), then problem homes (any HEADLINE_MUST term, condition terms first) up to
half the sample, the rest at random (fixed seed), and prints how many current listings the pass holds back unasked
(a must-not-miss term the safety net missed, or one no sent fact states): those always show the plain headline.
``sheet`` writes, for each sampled listing, its headline (or why it has none), the terms it had to say, its checked
facts, its safety-net terms and its description, and prints the counts per city. The sheet holds publisher text: it
belongs in a scratch folder, never in the repository or on the site.

Outcome, 2026-12-14 (fact-headline-v1, sonnet, store copy, 26 listings a city, 61 with a problem or sale term):
122 of 130 written; read row by row: 106 right, 0 wrong, 0 judging, 16 misleading. 8 got none (2 "a sentence",
3 "must-not-miss term absent", 3 "empty"). The misleading ones come mostly from must-not-miss terms that fire on
harmless words and force the headline to lead with them ("virtually staged" photos, "fire-rated" facade, a
"post-fire" historic district, "tenants pay" utilities, a "structural beam newly installed" while the home needs
substantial renovation), from problems no term catches ("taken down to studs", "needs substantial renovation"), and
from trivial leads or dropped qualifiers ("paid by seller"). Per the plan, misleading ones mean a rule change and a
rerun: SHOW_HEADLINE stays off. Full report: .superpowers/sdd/2026-12-14-realist-redesign/task-11-report.md.

Run 2, 2026-12-14 (fact-headline-v3; the same 130 plus 20 new problem homes; v4 landed during the review and was
checked by code only): 137 of 150 written; 121 right, 0 wrong, 0 judging, 16 misleading. 13 got none (3 "a
sentence", 3 "must-not-miss term absent", 3 "empty", 2 "too long", 1 "added words", 1 held back unasked). Of the
first run's 16 misleading rows, 11 are fixed or now get the plain headline. The deal-first lead brought a new kind
of trivial lead (what the HOA fee or assessment includes, pets, furniture, a seller-paid flip tax). Other cases: a
fact cut so that it loses its subject ("Tenant pays $6,000 a month" for a restaurant unit), "fire sprinklers" taken
as fire, "requires full renovation" not counted as a problem, "must be sold together with the adjacent home" not a
term, and a must rule that is met by the milder of two condition problems. SHOW_HEADLINE stays off.

Run 3 (fact-headline-v5: the owner's HOA note and the gaps above) oversamples HOA facts and those patterns
(``--hoa``, ``--gaps``); its sheet goes to an independent judge. Judged: 150 written, 141 right, 7 misleading, 2 wrong;
10 withheld, all needless.

Run 4 (fact-headline-v6: that judge's gaps) also says which path wrote each headline (``path``: the combined facts
call, the separate pass, or carried over from v5 by code).
"""
import argparse
import json
import random
import re
import sys
from collections import Counter
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine import listing_summary as ls  # noqa: E402

CITIES = ("philadelphia", "nyc", "chicago", "san-francisco", "alameda")
PER_CITY = 26
SEED = 11
# Wordings the v5 rules changed (structural words, "requires renovation", sprinklers, sold together, trivial leads,
# a unit's or a store's own terms): listings with one are oversampled so the judge sees the new rules at work.
GAP = re.compile(r"\b(?:bow(?:ed|ing)|lean(?:s|ing)|shift(?:ed|ing)|collaps\w*|sister(?:ed|ing)|"
                 r"requir\w* (?:\w+ ){0,2}(?:renovation|repairs?|rehab\w*)|sprinklers?|sold together|pets?|furniture|"
                 r"furnish\w*|includ\w*|restaurant|retail|storefront|commercial)\b", re.I)


def _texts(facts):
    return [str(f.get("text") or "") for f in facts or [] if isinstance(f, dict)]


def has_hoa(facts):
    """True when a fact states an HOA, association fee, assessment, common charges or a co-op's maintenance."""
    return any(ls._HOA.search(ls._norm(t)) for t in _texts(facts))


def hits_gap(facts):
    """True when a fact has a wording the v5 rules changed (GAP), or a second term sits beside a condition term
    (occupancy, or an unpermitted part beside another condition)."""
    if any(GAP.search(t) for t in _texts(facts)):
        return True
    must = set(ls.headline_must(facts))
    cond = must & ls.HEADLINE_CONDITION
    return bool(cond and (must & {"occupancy", "tenant_occupied"} or ("unpermitted" in cond and len(cond) > 1)))


def load(output, cache_dir, city):
    """(homes, store records) for ``city``, as the headline pass sees them."""
    run = ls.CityRun(output, city, cache_dir=cache_dir, dry_run=True, headlines=True, log=lambda m: None)
    return run.homes, run.results


def held_back(homes, results, today):
    """Counter of why current listings with facts, inside the headline window, are never asked (so never get a
    written headline): the reasons ``headline_pending`` leaves them out for."""
    out = Counter()
    for h in homes:
        r = ls._current(results, h)
        if not (r and r.get("facts") and r.get("promptVersion") == ls.PROMPT_VERSION):
            continue
        if (ls._posted(h) or today) < today - ls.timedelta(days=ls.HEADLINE_DAYS):
            continue
        net = r.get("safetyNet") if isinstance(r.get("safetyNet"), dict) else {}
        if set(net.get("missed") or []) & ls._MISSED_SKIP:
            out["safety net missed a problem or sale term"] += 1
        elif not ls._sayable(r["facts"], h, ls.headline_must(r["facts"], net.get("covered") or [])):
            out["a term no sent fact states"] += 1
    return out


def pick(pending, n, seed, quotas=()):
    """Keys of ``n`` listings from ``pending`` ([(home, facts, must)]): first, for each (test of the facts, count) in
    ``quotas``, up to that many at random that pass it; then problem homes, those with a condition term before the
    rest, up to half of ``n``; then the others at random. Deterministic for a seed."""
    rng = random.Random(seed)
    chosen = []
    for test, count in quotas:
        hits = [x for x in pending if x not in chosen and test(x[1])]
        rng.shuffle(hits)
        chosen += hits[:max(0, min(count, n - len(chosen)))]
    problem = [x for x in pending if x[2] and x not in chosen]
    rng.shuffle(problem)
    problem.sort(key=lambda x: not (set(x[2]) & ls.HEADLINE_CONDITION))   # stable: condition terms first
    chosen += problem[:max(0, min(len(problem), n // 2 - len(chosen)))]
    rest = [x for x in pending if x not in chosen]
    rng.shuffle(rest)
    chosen += rest[:n - len(chosen)]
    return [ls.listing_key(h) for h, _, _ in chosen]


def rows_for(city, keys, homes, results, items=None, version=None):
    """One review row per sampled key: what the sheet shows. ``version``: the HEADLINE_VERSION the run wrote (default
    today's), so a sheet can still be read after the rules moved on."""
    version = version or ls.HEADLINE_VERSION
    by_key = {ls.listing_key(h): h for h in homes}
    items = items or {}
    out = []
    for k in keys:
        h, r = by_key.get(k), results.get(k) or {}
        if h is None:
            continue
        net = r.get("safetyNet") if isinstance(r.get("safetyNet"), dict) else {}
        must = ls.headline_must(r.get("facts") or [], net.get("covered") or [])
        item = items.get(k) or {}
        written = r.get("headline") if r.get("headlineVersion") == version else None
        out.append({
            "city": city, "key": k, "home": ls.headline_home_word(h, r.get("facts") or []), "headline": written,
            "path": ("combined call" if r.get("headlineFrom") == "facts" else
                     f"carried over from {r['headlineCarried']}" if r.get("headlineCarried") else "separate pass"),
            "why": None if written else (item.get("headlineWhy") or (
                "rejected" if r.get("headlineVersion") == version else "not tried")),
            "raw": item.get("headlineRaw") or [], "must": list(must), "required": list(ls._required(must)),
            "covered": list(net.get("covered") or []), "missed": list(net.get("missed") or []),
            "facts": [f"{f.get('text')} ({f.get('kind')})" for f in r.get("facts") or []],
            "description": ls.description_of(h)})
    return out


def counts(rows):
    """{city: {"sampled", "written", "problem", "none": {reason: n}}}."""
    out = {}
    for row in rows:
        c = out.setdefault(row["city"], {"sampled": 0, "written": 0, "problem": 0, "none": Counter()})
        c["sampled"] += 1
        c["problem"] += bool(row["must"])
        if row["headline"]:
            c["written"] += 1
        else:
            c["none"][row["why"]] += 1
    return out


def sheet(rows):
    """The review sheet as markdown, one section per listing."""
    lines = ["# Headline review sheet", "",
             "Mark each headline right, wrong (states something the facts do not), misleading (true but hides a "
             "problem or leads with a trivial fact) or judging (opinion about the home or area).", ""]
    for i, row in enumerate(rows, 1):
        lines += [f"## {i}. {row['city']} {row['key']}", "",
                  f"- Headline: {row['headline'] or '(none: ' + str(row['why']) + ')'}",
                  f"- Home word: {row['home']}",
                  f"- Path: {row.get('path') or 'separate pass'}",
                  f"- Must say one of: {', '.join(row['required']) or '-'} (terms: {', '.join(row['must']) or '-'})",
                  f"- Safety net: covered {', '.join(row['covered']) or '-'}; missed {', '.join(row['missed']) or '-'}"]
        if row["raw"]:
            lines.append("- Model answers: " + " | ".join(str(a) for a in row["raw"]))
        lines += ["- Facts:"] + [f"  - {f}" for f in row["facts"]]
        lines += ["- Description:", "", "  > " + row["description"].replace("\n", " "), ""]
    return "\n".join(lines) + "\n"


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("sample", "sheet"):
        s = sub.add_parser(name)
        s.add_argument("--output", type=Path, default=ROOT / "web/public/data")
        s.add_argument("--cache-dir", type=Path, required=True, help="a COPY of the summary store's parent folder")
        s.add_argument("--keys", type=Path, required=True)
        s.add_argument("--today", type=date.fromisoformat, default=date.today())
    sub.choices["sample"].add_argument("--per-city", type=int, default=PER_CITY)
    sub.choices["sample"].add_argument("--seed", type=int, default=SEED)
    sub.choices["sample"].add_argument("--hoa", type=int, default=0, help="per city, listings with an HOA fact first")
    sub.choices["sample"].add_argument("--gaps", type=int, default=0, help="per city, then listings hitting GAP")
    sub.choices["sheet"].add_argument("--items", type=Path, help="the run's report items, by key (why and raw)")
    sub.choices["sheet"].add_argument("--out", type=Path, required=True)
    sub.choices["sheet"].add_argument("--version", help="the HEADLINE_VERSION the run wrote (default: today's)")
    a = p.parse_args(argv)
    if a.cmd == "sample":
        keys = {}
        for city in CITIES:
            homes, results = load(a.output, a.cache_dir, city)
            pending = ls.headline_pending(homes, results, a.today)
            keys[city] = pick(pending, a.per_city, a.seed + CITIES.index(city), ((has_hoa, a.hoa), (hits_gap, a.gaps)))
            got = [x for x in pending if ls.listing_key(x[0]) in set(keys[city])]
            print(f"{city}: {len(pending)} would be asked, {sum(1 for x in pending if x[2])} with a problem or sale "
                  f"term; sampled {len(keys[city])} ({sum(has_hoa(x[1]) for x in got)} HOA, "
                  f"{sum(hits_gap(x[1]) for x in got)} gap); held back unasked: {dict(held_back(homes, results, a.today))}")
        a.keys.write_text(json.dumps(keys, indent=1))
        return 0
    keys = json.loads(a.keys.read_text())
    items = json.loads(a.items.read_text()) if a.items else {}
    rows = []
    for city in CITIES:
        homes, results = load(a.output, a.cache_dir, city)
        rows += rows_for(city, keys.get(city) or [], homes, results, items, a.version)
    a.out.write_text(sheet(rows))
    for city, c in counts(rows).items():
        print(f"{city}: {c['sampled']} sampled ({c['problem']} with a problem or sale term), {c['written']} written, "
              f"none: {dict(c['none'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
