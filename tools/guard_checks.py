#!/usr/bin/env python3
"""Guard checks on the real built data: fail loudly when a published figure has gone wrong.

    python3 tools/guard_checks.py                                   # web/public/data and store/ under the repo
    python3 tools/guard_checks.py --data web/public/data --store store
    python3 tools/guard_checks.py --chicago-reference /path/to/chicago_pop_mine.json

The unit tests check the engine's code on toy data; nothing there fails when a real-world result is off. This script
reads the published JSON (web/public/data/index.json and <city>/*.json) and, for two checks, the local store (read
only: every write the store offers is blocked), runs each check, prints one line per check

    PASS|FAIL|SKIP  <check>  <plain message with the actual numbers>

and exits 1 if any check fails (0 otherwise). A check whose input file or field is missing FAILS ("missing"); it is
SKIPPED only where the data genuinely does not exist (e.g. the optional Chicago per-area reference was not given).

It is NOT wired into the GitHub workflows (.github/workflows is off limits for this tool); run it by hand after a
build. Standard library only. Writes nothing.

Checks
  1  Chicago residents: the residents assigned to community areas add up to the 2020 Census city total; with
     --chicago-reference, no area is far from an independent per-area count (an old bug put 51,799 in Forest Glen
     against a true ~19,596).
  2  Philadelphia price model (model.json): "Rehabbed" interiors sell above "Average"; the typical error is recorded
     by interior rating and no rating's error is more than about twice the overall; the 8-in-10 sale range holds for
     75-85% of the confirmation sales.
     2d: the condo section (model.json "condo", engine/condos.py): its two ratios, the pooled ratio, the window's
     sale count and newest sale recounted from the store's condo lookups with this script's own loop (not the
     engine's code), at the section's own estimate date; and a section marked "ok" really has 30+ sales in the window
     and a 10th-newest sale within 9 months. SKIPPED only when neither model.json nor the store holds any condo data.
     2e: every priced condo card's value is its unit's city value x the ratio it states (the cards' rounding), that
     ratio is the cards' condo block's for its group, and the block agrees with model.json when both have one date.
  3  Photo effects (philadelphia/photo-effects.json): headline errors present, with and without the homes under
     $100k; every finding has a valid status (clear / not confirmed on new homes / not clear), the count of clear
     ones is plausible, and each clear one's unseen-homes range excludes zero on the side of its shown size; the
     blind-test counts (fitted / tested homes) present.
  4  Areas (every city in index.json): a 5-year change is shown exactly when both 12-month windows have at least
     engine GROWTH5_MIN_SALES sales (both recounted from the store); no area tiered with fewer than two of the tier's
     parts present (the counting rule is read from web/src/lib/grades.ts); every shown change lies inside its range
     with a weight from 0 to 1; the ranges, weights and cityGrowth.spread5 rebuilt from the store with the engine's
     own growth5 / growth5_weights match the published ones within rounding.
     4d uses the real spread from seeded half-samples (stats.half_sample_spread), as build_city does.
     4e: the 1-year change the same way: range ordered around it, change1yWeight from 0 to 1 exactly where it is
     shown, ranges, weights and cityGrowth.spread1 rebuilt from the store (analytics.growth1_noise / growth1_range /
     growth5_weights, the real spread from seeded half-samples, stats.half_sample_spread), and
     change1ySales / change5ySales (published for every area) equal to the thinner window's recount.
     4f: every published 5-year and 1-year change carries a weight from 0 to 1, and no weight sits without a change.
     4g: the stated noise of both changes (the engine's bootstrap, stats.boot_log_median_se) is calibrated: over 20
     seeded random half-samples of each window's sales, the halves' figures differ by what the stated noise predicts
     (empirical / stated from 0.85 to 1.15, per horizon).
  5  Incidents (every city): no incident change flagged beyond the usual swing (crimeTrend up/down) rests on counts
     below the engine's floor (stats.swing_trend min_each), and every area's always-shown change (crimeChange) is the
     raw change recounted from the store, none below that floor; with the engine's own catchments. A city that marks
     no area (engine CRIME[city]["area_trend"] False: Norfolk) shows no area up or down and carries crimeAreaTrend false.
  6  Property incidents (every city): each published property count recounts from the store with the engine's
     catchments; the raw rate is count / residents x 1,000 (none on a count of 0), with no worker weight or worker count
     published; the grade floor in the context and on each area is the city's frozen constant (150 / 75 / 20); the jobs
     lookup (kept in the store for the analysis, unused by the build) holds only block, point, total jobs and year; each
     rated area's expected counts (violentExpected, propertyExpected) are its residents x the rate across rated areas;
     the site fills a grade where the area's own or expected count reaches the floor (gradeShown: hollow only for a
     small area with few incidents) and draws it hollow below (gradeHollow, Areas and Find areas), and Find areas scores every area on
     its shrunk rate's percentile (no fixed 50).
  7  Lot drawings (every city with <city>/listing-lots.json, engine/lot_drawings.py): every drawing's id is a card in
     the same city's listing-cards.json, and the file is at most 1.5 MB. SKIPPED where no drawings were built.
"""
import argparse
import contextlib
import gzip
import inspect
import io
import json
import math
import os
import random
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine import analytics as A  # noqa: E402
from engine import stats as S      # noqa: E402

# ---- tolerances (each wide enough not to fail on ordinary drift) -------------------------------------------------

CHICAGO_CENSUS_2020 = 2746388       # Census 2020 City of Chicago total (an independent point-in-polygon count of the
                                    # 77 outlines gave 2,750,142: block groups straddle the city line)
CITY_POP_TOLERANCE = 0.02           # block-group centres either side of the city line move the sum by well under 1%
AREA_POP_REL_TOLERANCE = 0.10       # a per-area recount by another method moves a few % at most; the old bug was 2.6x
AREA_POP_ABS_TOLERANCE = 1000       # small areas (Burnside ~2,500) may move a few hundred residents from one block group
REHAB_MIN_PCT = 0.0                 # a rehabbed interior selling at or below an average one would contradict every market
ERROR_RATIO_MAX = 2.0               # a rating whose typical error is over twice the overall is priced by guesswork
ERROR_MIN_COUNT = 100               # below 100 test sales a rating's median error is itself too noisy to judge
RANGE_HELD_LOW, RANGE_HELD_HIGH = 75.0, 85.0   # an 8-in-10 range should hold for ~80%; +-5 points covers sampling
                                               # noise on ~7,500 sales (~0.5 pt) plus market drift after the cut
PHOTO_ERROR_MAX = 100.0             # a typical miss (median absolute % error) of 100% or more is not an estimate
PHOTO_CLEAR_MAX_SHARE = 0.75        # after a 5% false-discovery correction on ~1,000 homes, most effects stay unclear;
                                    # three in four or more "clear" would mean the correction was not applied
NOISE_RATIO_LOW, NOISE_RATIO_HIGH = 0.85, 1.15   # stated growth noise against random half-samples (4g): the full
                                                 # review found 0.93-1.0; 20 quick splits move the ratio ~2-3%
NOISE_SPLITS = 20                   # seeded half-sample splits behind 4g
TIER_MIN_PARTS = 2                  # a tier from one figure is that figure's grade dressed up as a blend
LOTS_MAX_BYTES = 1_500_000          # a city's lot drawings load after its list; past this they would slow the page
MAX_EXAMPLES = 5                    # failures listed per line; the rest are counted

CITIES_ORDER = ("philadelphia", "nyc", "chicago")


class Missing(Exception):
    """An input file or field the check needs is missing."""


# ---- small helpers -----------------------------------------------------------------------------------------------

def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _examples(items):
    items = list(items)
    head = "; ".join(items[:MAX_EXAMPLES])
    return head + (f"; and {len(items) - MAX_EXAMPLES} more" if len(items) > MAX_EXAMPLES else "")


def _note(notes, text):
    if notes is not None:
        notes.append(text)


# ---- 1. Chicago residents ----------------------------------------------------------------------------------------

def check_city_residents(areas, city_total=CHICAGO_CENSUS_2020, tolerance=CITY_POP_TOLERANCE, context_residents=None,
                         notes=None):
    """Residents assigned to areas (areas.json "residents") must add up to the census city total within `tolerance`.
    `context_residents`: index.json context.residents, which must agree with the sum."""
    fails = []
    have = [a for a in areas if _num(a.get("residents"))]
    if not have:
        return ["missing: no area carries a residents figure"]
    total = sum(a["residents"] for a in have)
    off = total / city_total - 1
    _note(notes, f"{total:,} residents in {len(have)} areas vs census {city_total:,} ({off * 100:+.2f}%, limit "
                 f"+-{tolerance * 100:.0f}%)")
    if abs(off) > tolerance:
        fails.append(f"areas hold {total:,} residents, {off * 100:+.1f}% off the census total {city_total:,}")
    if context_residents is not None and context_residents != total:
        fails.append(f"index.json says {context_residents:,} residents but the areas add up to {total:,}")
    if len(have) < len(areas):
        fails.append(f"{len(areas) - len(have)} of {len(areas)} areas have no residents figure")
    return fails


def check_area_residents(areas, reference, rel=AREA_POP_REL_TOLERANCE, abs_tol=AREA_POP_ABS_TOLERANCE, notes=None):
    """Each area's residents against an independent per-area count {AREA NAME: residents} (names matched ignoring
    case). An area fails when it is off by more than both `rel` and `abs_tol`; an area on one side only fails too."""
    ref = {k.strip().lower(): v for k, v in reference.items()}
    fails, worst = [], (0.0, None)
    seen = set()
    for a in areas:
        name = (a.get("name") or "").strip().lower()
        seen.add(name)
        if name not in ref:
            fails.append(f"{a.get('name')} is not in the reference")
            continue
        mine, theirs = a.get("residents"), ref[name]
        if not _num(mine):
            fails.append(f"{a.get('name')} has no residents figure (reference {theirs:,})")
            continue
        diff = mine - theirs
        rel_off = abs(diff) / theirs if theirs else math.inf
        if rel_off > worst[0]:
            worst = (rel_off, f"{a.get('name')} {mine:,} vs {theirs:,}")
        if rel_off > rel and abs(diff) > abs_tol:
            fails.append(f"{a.get('name')} has {mine:,} residents, reference {theirs:,} ({rel_off * 100:.0f}% off)")
    for k in sorted(set(ref) - seen):
        fails.append(f"{k.title()} is in the reference but not in areas.json")
    _note(notes, f"{len(areas)} areas compared, largest gap {worst[0] * 100:.1f}% ({worst[1]}); limit "
                 f"{rel * 100:.0f}% and {abs_tol:,} residents")
    return fails


# ---- 2. Price model ----------------------------------------------------------------------------------------------

def _driver(model, name):
    for d in model.get("drivers") or []:
        if d.get("name") == name:
            return d
    return None


def check_rehab_effect(model, notes=None):
    """Interior condition "Rehabbed" must sell above "Average" (pct of Rehabbed minus pct of Average > REHAB_MIN_PCT)."""
    d = _driver(model, "Interior condition")
    if d is None:
        return ["missing: no 'Interior condition' driver in model.json"]
    levels = {lv.get("level"): lv for lv in d.get("levels") or []}
    if "Rehabbed" not in levels or "Average" not in levels:
        return [f"missing: Interior condition levels lack {'Rehabbed' if 'Rehabbed' not in levels else 'Average'}"]
    reh, avg = levels["Rehabbed"].get("pct"), levels["Average"].get("pct")
    if not (_num(reh) and _num(avg)):
        return ["missing: Rehabbed or Average has no pct"]
    gap = reh - avg
    _note(notes, f"Rehabbed {reh:+.1f}% vs Average {avg:+.1f}% (reference level: {d.get('ref')}), gap {gap:+.1f} points")
    return [] if gap > REHAB_MIN_PCT else [f"Rehabbed interiors priced {gap:+.1f}% against Average: should be above"]


ERROR_BY_INTERIOR_KEYS = ("byInterior",)   # engine/model.py backtest(): [{label, n, model: {n, mdape, ...}, ...}]


def _overall_error(model):
    for m in (model.get("backtest") or {}).get("methods") or []:
        if m.get("id") == "model":
            return (m.get("aligned") or {}).get("mdape")
    return None


def _error_rows(block):
    """[(label, n, mdape)] from a list of {label, n, model:{mdape}} or a dict {label: {n, mdape}|{model:{...}}}."""
    items = block.items() if isinstance(block, dict) else ((r.get("label") or r.get("level"), r) for r in block)
    out = []
    for label, r in items:
        score = r.get("model") if isinstance(r.get("model"), dict) else r
        out.append((label, score.get("n", r.get("n")), score.get("mdape")))
    return out


def check_error_by_interior(model, ratio_max=ERROR_RATIO_MAX, min_count=ERROR_MIN_COUNT, notes=None):
    """The back-test's typical error (median absolute % error) must be recorded by interior rating, and no rating with
    `min_count`+ test sales may exceed `ratio_max` x the overall (backtest.methods[id=model].aligned.mdape)."""
    bt = model.get("backtest") or {}
    block = next((bt[k] for k in ERROR_BY_INTERIOR_KEYS if bt.get(k)), None)
    if block is None:
        held = (bt.get("saleRanges") or {}).get("confirmByInterior")
        extra = " (only the sale range's hold rate is kept by rating: saleRanges.confirmByInterior)" if held else ""
        return [f"not recorded: model.json has no typical error by interior rating (looked for backtest."
                f"{'/'.join(ERROR_BY_INTERIOR_KEYS)}){extra}"]
    overall = _overall_error(model)
    if not _num(overall):
        return ["missing: no overall model error (backtest.methods id=model aligned.mdape)"]
    rows = _error_rows(block)
    judged = [(lb, n, e) for lb, n, e in rows if _num(n) and n >= min_count and _num(e)]
    fails = [f"{lb}: typical error {e:.1f}% is {e / overall:.1f}x the overall {overall:.1f}% ({n:,} sales)"
             for lb, n, e in judged if e > ratio_max * overall]
    worst = max(judged, key=lambda t: t[2], default=None)
    _note(notes, f"overall {overall:.1f}%; {len(judged)} ratings with {min_count}+ sales judged"
                 + (f", worst {worst[0]} {worst[2]:.1f}%" if worst else "") + f"; limit {ratio_max:.1f}x")
    if not judged:
        fails.append(f"no interior rating has {min_count}+ test sales with an error")
    return fails


def check_sale_range_held(model, low=RANGE_HELD_LOW, high=RANGE_HELD_HIGH, notes=None):
    """The 8-in-10 sale range must hold for between `low` and `high` % of confirmation sales
    (backtest.saleRanges.confirm.held)."""
    conf = ((model.get("backtest") or {}).get("saleRanges") or {}).get("confirm") or {}
    held, n = conf.get("held"), conf.get("n")
    if not _num(held):
        return ["missing: backtest.saleRanges.confirm.held"]
    _note(notes, f"held for {held:.1f}% of {n:,} confirmation sales (limits {low:.0f}-{high:.0f}%)" if _num(n)
          else f"held for {held:.1f}% (limits {low:.0f}-{high:.0f}%)")
    return [] if low <= held <= high else [f"8-in-10 range held for {held:.1f}% of confirmation sales, outside {low:.0f}-{high:.0f}%"]


CONDO_RATIO_TOLERANCE = 1e-5         # the section rounds its ratios to 6 decimals


def condo_recount(units, values, sales, when):
    """The condo ratios for an estimate dated `when` (a date), recounted from the store's three condo lookups
    ({parcel: {"bdesc"}}, {parcel: {"mv": "2025:410000;..."}}, {doc: {"date", "price", "parcel"}}) with a loop of
    its own: window = the 365 days ending 60 days before `when`; each sale's price over its unit's certified value for
    the tax year of `when` (values under $10,000 ignored); exp(median log) per group (5+ storey or not) and pooled."""
    import datetime as dt
    end = when - dt.timedelta(days=60)
    start = end - dt.timedelta(days=365)
    logs, dates = {"high": [], "other": [], "pooled": []}, []
    for r in sales.values():
        d = dt.date.fromisoformat(r["date"])
        if not (start < d <= end) or r["parcel"] not in units:
            continue
        val = None
        for part in (values.get(r["parcel"]) or {}).get("mv", "").split(";"):
            y, _, v = part.partition(":")
            if y == str(when.year) and v and float(v) >= 10000:
                val = float(v)
        if val is None:
            continue
        x = math.log(float(r["price"]) / val)
        logs["high" if "5+" in units[r["parcel"]].get("bdesc", "") else "other"].append(x)
        logs["pooled"].append(x)
        dates.append(d)
    dates.sort(reverse=True)

    def med(v):
        v = sorted(v)
        return None if not v else math.exp(v[len(v) // 2] if len(v) % 2 else (v[len(v) // 2 - 1] + v[len(v) // 2]) / 2)
    return {"n": {k: len(v) for k, v in logs.items()}, "ratio": {k: med(v) for k, v in logs.items()},
            "newest": dates[0].isoformat() if dates else None,
            "clock": dates[9].isoformat() if len(dates) >= 10 else None}      # the staleness clock: 10th newest


def check_condo_ratios(section, recount, notes=None):
    """The published condo section against condo_recount at its estimate date."""
    if not isinstance(section, dict) or not isinstance(section.get("ratios"), dict):
        return ["missing: model.json condo section"]
    fails = []
    pooled = recount["ratio"]["pooled"]
    pub = section["ratios"]
    pairs = [("pooled", pub.get("pooled", {}).get("ratio"), pooled, pub.get("pooled", {}).get("n"), recount["n"]["pooled"])]
    for g in ("high", "other"):
        own = recount["n"][g] >= 30
        pairs.append((g, pub.get(g, {}).get("ratio"), recount["ratio"][g] if own else pooled, pub.get(g, {}).get("n"),
                      recount["n"][g]))
        if pub.get(g, {}).get("own") != own:
            fails.append(f"{g}: published own ratio {pub.get(g, {}).get('own')}, recount says {own}")
    for name, got, want, n_got, n_want in pairs:
        if n_got != n_want:
            fails.append(f"{name}: {n_got} sales published, {n_want} recounted")
        if (got is None) != (want is None) or (got is not None and abs(got - want) > CONDO_RATIO_TOLERANCE):
            fails.append(f"{name} ratio {got} published, {want} recounted")
    if section.get("sales") != recount["n"]["pooled"]:
        fails.append(f"window sales {section.get('sales')} published, {recount['n']['pooled']} recounted")
    if "clockSale" in section and section["clockSale"] != recount["clock"]:
        fails.append(f"10th-newest sale {section['clockSale']} published, {recount['clock']} recounted")
    if section.get("newestSale") != recount["newest"]:
        fails.append(f"newest sale {section.get('newestSale')} published, {recount['newest']} recounted")
    if section.get("status") == "ok":
        import datetime as dt
        when = dt.date.fromisoformat(section["estimateDate"])
        import calendar
        y, m = divmod(when.year * 12 + when.month - 1 - 9, 12)
        oldest = dt.date(y, m + 1, min(when.day, calendar.monthrange(y, m + 1)[1])).isoformat()
        if recount["n"]["pooled"] < 30:
            fails.append(f"status ok with {recount['n']['pooled']} sales in the window (needs 30)")
        if not recount["clock"] or recount["clock"] < oldest:
            fails.append(f"status ok with the 10th-newest sale {recount['clock']} more than 9 months before {when}")
    _note(notes, f"as of {section.get('estimateDate')}: 5+ storey {pub.get('high', {}).get('ratio')} "
                 f"(n {recount['n']['high']}), other {pub.get('other', {}).get('ratio')} (n {recount['n']['other']}), "
                 f"pooled {pub.get('pooled', {}).get('ratio')} (n {recount['n']['pooled']}), newest sale "
                 f"{recount['newest']}, status {section.get('status')}")
    return fails


def _nice(v):
    """The rounding the cards show an estimate with (engine/listing_cards.py nice)."""
    step = 1000 if v < 100_000 else 5000 if v < 1_000_000 else 25_000
    return int(round(v / step) * step)


def check_condo_cards(cards_doc, model_section, notes=None):
    """Every priced condo card: value = nice(its unit's city value x the ratio it used); that ratio is the one the
    cards' condo block publishes for its group (5+ storey or not); and the block's ratios equal model.json's when the
    two were written for the same estimate date (otherwise each card's own stated ratio is what is checked)."""
    block = (cards_doc or {}).get("condo")
    cards = [c for c in (cards_doc or {}).get("cards") or [] if (c.get("estimate") or {}).get("kind") == "condo"]
    if not cards and not block:
        return ("SKIP", "no condo estimates on the cards")
    if not isinstance(block, dict) or not isinstance(block.get("ratios"), dict):
        return ["missing: listing-cards.json condo block"]
    fails = []
    for c in cards:
        e = c["estimate"]
        g = "high" if e.get("highRise") else "other"
        r, cv = e.get("ratio"), e.get("cityValue")
        if not _num(r) or not _num(cv):
            fails.append(f"{c.get('address')}: no ratio or city value on the card")
            continue
        if r != block["ratios"][g]["ratio"]:
            fails.append(f"{c.get('address')}: ratio {r} on the card, {block['ratios'][g]['ratio']} in the condo block")
        if e.get("value") != _nice(cv * r):
            fails.append(f"{c.get('address')}: value {e.get('value')} is not city value {cv} x {r}")
    same_day = isinstance(model_section, dict) and model_section.get("estimateDate") == block.get("estimateDate")
    if same_day:
        for g in ("high", "other", "pooled"):
            if (model_section.get("ratios") or {}).get(g, {}).get("ratio") != block["ratios"][g]["ratio"]:
                fails.append(f"{g} ratio differs between model.json and listing-cards.json on {block['estimateDate']}")
    _note(notes, f"{len(cards)} priced condo cards checked; cards as of {block.get('estimateDate')}, model.json as of "
                 f"{(model_section or {}).get('estimateDate')}" + ("" if same_day else " (different days: each card's stated ratio checked)"))
    return fails


def check_lot_drawings(cards_doc, lots_doc, size, max_bytes=LOTS_MAX_BYTES, notes=None):
    """Every lot drawing belongs to a card in the same city's cards file, and the file is no larger than max_bytes."""
    ids = {c.get("id") for c in (cards_doc or {}).get("cards") or []}
    lots = (lots_doc or {}).get("lots")
    if not isinstance(lots, dict):
        return ["missing: listing-lots.json lots"]
    fails = [f"{k}: a drawing with no card" for k in lots if k not in ids]
    if size > max_bytes:
        fails.append(f"listing-lots.json is {size:,} bytes, over {max_bytes:,}")
    _note(notes, f"{len(lots)} drawings for {len(ids)} cards, {size:,} bytes")
    return fails


# ---- 3. Photo effects --------------------------------------------------------------------------------------------

HEADLINE_KEYS = ("levelled", "after")          # the page's headline pair: re-levelled estimate -> photo-adjusted
HEADLINE_OVER_KEYS = ("floor", "homes", "levelled", "after")   # the same without the unseen homes sold under `floor`


def check_photo_headline(pe, notes=None):
    """The headline typical errors (median absolute %), with and without the unseen homes sold under $100k:
    error.before/levelled/after (and error.diff, the paired difference with its range) and error.over.{floor, homes,
    levelled, after, diff}, each present and plausible; error.over.homes no more than the tested homes."""
    err = pe.get("error")
    if not isinstance(err, dict):
        return ["missing: error"]
    fails = [f"missing: error.{k}" for k in ("before",) + HEADLINE_KEYS if not _num(err.get(k))]
    for k in ("before", "levelled", "after", "score"):
        v = err.get(k)
        if v is not None and _num(v) and not (0 < v < PHOTO_ERROR_MAX):
            fails.append(f"error.{k} = {v} is not a plausible typical error")
    over = err.get("over")
    if not isinstance(over, dict):
        fails.append("missing: error.over (the headline without the homes under $100k)")
        over = {}
    else:
        fails += [f"missing: error.over.{k}" for k in HEADLINE_OVER_KEYS if not _num(over.get(k))]
        for k in HEADLINE_KEYS:
            v = over.get(k)
            if _num(v) and not (0 < v < PHOTO_ERROR_MAX):
                fails.append(f"error.over.{k} = {v} is not a plausible typical error")
        if _num(over.get("homes")) and _num(pe.get("tested")) and over["homes"] > pe["tested"]:
            fails.append(f"error.over.homes {over['homes']:,} exceeds the {pe['tested']:,} tested homes")
    for where, d in (("error.diff", err.get("diff")), ("error.over.diff", over.get("diff"))):
        if not (isinstance(d, list) and len(d) == 3 and all(_num(v) for v in d) and d[1] <= d[0] <= d[2]):
            fails.append(f"missing or malformed: {where} (difference, low, high) = {d}")
    _note(notes, "typical error " + ", ".join(f"{k} {err[k]}%" for k in ("before", "levelled", "after", "score") if _num(err.get(k)))
          + (f"; without homes under ${over['floor']:,.0f} ({over.get('homes')} homes): levelled {over.get('levelled')}%, "
             f"after {over.get('after')}%" if _num(over.get("floor")) else ""))
    return fails


PHOTO_STATUSES = ("clear", "unconfirmed", "unclear")   # clear / not confirmed on the unseen homes / not clear


def _findings(effects):
    """Every finding and every part of one (e.g. the kinds of "Other damage")."""
    for e in effects:
        yield e
        for p in e.get("parts") or []:
            yield p


def _side(v):
    """+1 / -1 for the side of zero a published bound is on, 0 when it is not a number or is on neither.
    A bound rounded to the published 0.1 keeps its sign (round(0.04, 1) is 0.0, round(-0.04, 1) is -0.0), so a 0.0
    lower bound records a value at or above zero and -0.0 an upper bound below it."""
    if not _num(v):
        return 0
    if v == 0:
        return int(math.copysign(1, v))
    return 1 if v > 0 else -1


def _excludes_zero_on(lo, hi, side):
    """True when the range lo..hi lies wholly on `side` (+1 above, -1 below) of zero, by the published bounds."""
    if side == 0 or not (_num(lo) and _num(hi)) or lo > hi:
        return False
    return _side(lo) == 1 if side > 0 else _side(hi) == -1


def check_photo_clear(pe, max_share=PHOTO_CLEAR_MAX_SHARE, notes=None):
    """Every finding (and part) has a status in PHOTO_STATUSES and a `clear` flag equal to status == "clear";
    0 <= clear findings <= findings, at most `max_share` of them; every clear finding's shown range excludes zero and
    its unseen-homes range (unseen.lo..unseen.hi) excludes zero on the same side as its shown size (pct)."""
    effects = pe.get("effects")
    if not isinstance(effects, list):
        return ["missing: effects"]
    if not effects:
        return ["effects is empty"]
    fails, bad_status, bad_flag, crossing, unseen_bad, zero_edge = [], [], [], [], [], []
    for e in _findings(effects):
        label, st = e.get("label"), e.get("status")
        if st not in PHOTO_STATUSES:
            bad_status.append(f"{label} ({st!r})")
            continue
        if e.get("clear") is not (st == "clear"):
            bad_flag.append(f"{label} (status {st}, clear {e.get('clear')})")
        if st != "clear":
            continue
        side = _side(e.get("pct"))
        if not _excludes_zero_on(e.get("lo"), e.get("hi"), side):
            crossing.append(f"{label} ({e.get('pct')}: {e.get('lo')} to {e.get('hi')})")
        u = e.get("unseen") if isinstance(e.get("unseen"), dict) else {}
        if not _excludes_zero_on(u.get("lo"), u.get("hi"), side):
            unseen_bad.append(f"{label} (shown {e.get('pct')}, unseen {u.get('lo')} to {u.get('hi')})")
        elif 0 in (u.get("lo"), u.get("hi")):
            zero_edge.append(label)
    if bad_status:
        fails.append(f"findings without a valid status ({'/'.join(PHOTO_STATUSES)}): " + _examples(bad_status))
    if bad_flag:
        fails.append("clear flag disagrees with status: " + _examples(bad_flag))
    top = [e for e in effects if e.get("status") in PHOTO_STATUSES]
    st = Counter(e["status"] for e in top)
    if st["clear"] > max_share * len(effects):
        fails.append(f"{st['clear']} of {len(effects)} effects marked clear: more than {max_share * 100:.0f}%")
    if crossing:
        fails.append("clear effects whose shown range touches zero: " + _examples(crossing))
    if unseen_bad:
        fails.append("clear effects whose unseen-homes range does not exclude zero on the shown side: " + _examples(unseen_bad))
    _note(notes, f"{len(effects)} effects: {st['clear']} clear, {st['unconfirmed']} not confirmed on new homes, "
                 f"{st['unclear']} not clear (clear limit {max_share * 100:.0f}%)"
          + (f"; unseen range ends at a rounded 0.0 on the shown side for {', '.join(zero_edge)}" if zero_edge else ""))
    return fails


def check_photo_tested(pe, notes=None):
    """homes, fitted and tested present (positive whole numbers) and fitted + tested no more than homes."""
    fails = [f"missing: {k}" for k in ("homes", "fitted", "tested") if not (_num(pe.get(k)) and pe[k] > 0)]
    if fails:
        return fails
    _note(notes, f"{pe['homes']:,} homes: fitted on {pe['fitted']:,}, tested on {pe['tested']:,} unseen")
    if pe["fitted"] + pe["tested"] > pe["homes"]:
        fails.append(f"fitted {pe['fitted']:,} + tested {pe['tested']:,} exceed the {pe['homes']:,} homes")
    return fails


# ---- 4. Areas ----------------------------------------------------------------------------------------------------

def check_growth5_sales(areas, now_counts, old_counts, min_sales, notes=None):
    """change5y is shown exactly when both 12-month windows have at least `min_sales` sales: the latest 12 months
    (`now_counts`) and the 12 months five years earlier (`old_counts`), both {area key: sales} recounted from the
    store. A change shown on too few sales fails, and so does a change hidden although both windows have enough."""
    fails, shown, low_min = [], 0, None
    for a in areas:
        key, has = a.get("key"), a.get("change5y") is not None
        if key not in now_counts or key not in old_counts:
            fails.append(f"{a.get('name')}: no recount for one of the two windows")
            continue
        now, old = now_counts[key], old_counts[key]
        enough = min(now, old) >= min_sales
        if has:
            shown += 1
            low_min = min(now, old) if low_min is None else min(low_min, now, old)
        if has and not enough:
            fails.append(f"{a.get('name')} shows a 5-yr change on {now} sales now and {old} five years back")
        elif enough and not has:
            fails.append(f"{a.get('name')} shows no 5-yr change although {now} sales now and {old} five years back")
    _note(notes, f"{shown} of {len(areas)} areas show a 5-yr change; fewest sales in either window behind one "
                 f"{low_min}; engine minimum {min_sales}")
    return fails


def check_growth5_ranges(areas, notes=None):
    """Where change5y is shown: change5yLow <= change5y <= change5yHigh and 0 <= change5yWeight <= 1. Where it is not:
    no range and no weight either."""
    fails, shown = [], 0
    for a in areas:
        c, lo, hi, w = (a.get(k) for k in ("change5y", "change5yLow", "change5yHigh", "change5yWeight"))
        name = a.get("name")
        if c is None:
            if any(v is not None for v in (lo, hi, w)):
                fails.append(f"{name} has a 5-yr range or weight ({lo} to {hi}, weight {w}) but no 5-yr change")
            continue
        shown += 1
        if not (_num(lo) and _num(hi)):
            fails.append(f"{name}: 5-yr change {c}% has no range ({lo} to {hi})")
        elif not (lo <= c <= hi):
            fails.append(f"{name}: 5-yr change {c}% outside its range {lo} to {hi}")
        if not _num(w):
            fails.append(f"{name}: 5-yr change {c}% has no weight")
        elif not (0 <= w <= 1):
            fails.append(f"{name}: 5-yr weight {w} outside 0 to 1")
    _note(notes, f"{shown} shown 5-yr changes checked for range and weight")
    return fails


def check_growth5_rebuild(areas, city_growth, pairs5, notes=None):
    """Rebuild each area's 5-year change, range and weight and the city's spread5 with the engine's own functions
    (analytics.growth5, analytics.growth5_weights with half-samples) from the store's prices (`pairs5`, change_prices:
    {area key: (prices in the latest 12 months, prices in the 12 months five years earlier) or None}); each must match
    the published figure within its rounding."""
    if not isinstance(city_growth, dict) or "spread5" not in city_growth:
        raise Missing("missing field cityGrowth.spread5")
    copies, noise, samples = [], {}, {}
    for a in areas:
        pair = pairs5.get(a["key"])
        now, old = pair or ([], [])
        fields, noise[a["key"]] = A.growth5(now, old)
        if pair is not None:
            samples[a["key"]] = pair
        copies.append({"key": a["key"], **fields})
    spread = A.growth5_weights(copies, noise, samples=samples)
    tol = {"change5y": 0.05, "change5yLow": 0.05, "change5yHigh": 0.05, "change5yWeight": 0.0005}   # half the last digit
    fails, worst = [], {k: 0.0 for k in tol}
    for a, b in zip(areas, copies):
        for k, t in tol.items():
            mine, theirs = b.get(k), a.get(k)
            if mine is None or theirs is None:
                if mine is not None or theirs is not None:
                    fails.append(f"{a.get('name')} {k}: published {theirs}, rebuilt {mine}")
                continue
            worst[k] = max(worst[k], abs(mine - theirs))
            if abs(mine - theirs) > t + 1e-9:
                fails.append(f"{a.get('name')} {k}: published {theirs}, rebuilt {mine}")
    pub = city_growth.get("spread5")
    if (pub is None) != (spread is None) or (spread is not None and abs(spread - pub) > 0.00005 + 1e-12):
        fails.append(f"cityGrowth.spread5: published {pub}, rebuilt {spread}")
    _note(notes, f"{len(areas)} areas rebuilt from the store; largest gaps " +
                 ", ".join(f"{k[8:] or 'change'} {v:g}" for k, v in worst.items()) + f"; spread5 {pub} vs {spread}")
    return fails


def check_growth1(areas, city_growth, pairs1, pairs5, notes=None):
    """The 1-year change's range and weight (4e): medianYoYLow <= medianYoY <= medianYoYHigh (within rounding) and
    0 <= change1yWeight <= 1 where it is shown, no weight where not; the weights and cityGrowth.spread1 rebuilt with the
    engine's own analytics.growth1_noise / growth5_weights; change1ySales and change5ySales equal to the smaller of the
    two windows' recounted sales (None where the change has no like-for-like basis). `pairs1` / `pairs5`: change_prices
    for the 1-year and 5-year windows."""
    if not isinstance(city_growth, dict) or "spread1" not in city_growth:
        raise Missing("missing field cityGrowth.spread1")
    fails, copies, noise, samples, worst, range_worst = [], [], {}, {}, 0.0, 0.0
    for a in areas:
        k, c, lo, hi, w = a.get("key"), *(a.get(f) for f in ("medianYoY", "medianYoYLow", "medianYoYHigh", "change1yWeight"))
        name = a.get("name")
        if c is None:
            if w is not None:
                fails.append(f"{name} has a 1-yr weight {w} but no 1-yr change")
        else:
            if _num(lo) and _num(hi) and not (lo - 0.05 <= c <= hi + 0.05):
                fails.append(f"{name}: 1-yr change {c}% outside its range {lo} to {hi}")
            if not _num(w) or not (0 <= w <= 1):
                fails.append(f"{name}: 1-yr weight {w} not from 0 to 1")
        p1, p5 = pairs1.get(k), pairs5.get(k)
        now, prev = p1 or ([], [])
        for f, pair in (("change1ySales", p1), ("change5ySales", p5)):      # published whether or not the change is
            want = min(len(pair[0]), len(pair[1])) if pair is not None else None
            if a.get(f) != want:
                fails.append(f"{name} {f}: published {a.get(f)}, recounted {want}")
        noise[k] = A.growth1_noise(now, prev) if c is not None else None
        if p1 is not None:
            samples[k] = p1
        for f, mine in zip(("medianYoYLow", "medianYoYHigh"), A.growth1_range(noise[k])):
            theirs = a.get(f)
            if (mine is None) != (theirs is None) or (mine is not None and abs(mine - theirs) > 0.05 + 1e-9):
                fails.append(f"{name} {f}: published {theirs}, rebuilt {mine}")
            elif mine is not None:
                range_worst = max(range_worst, abs(mine - theirs))
        copies.append({"key": k, "medianYoY": c})
    spread = A.growth5_weights(copies, noise, field="medianYoY", weight_field="change1yWeight", samples=samples)
    for a, b in zip(areas, copies):
        mine, theirs = b.get("change1yWeight"), a.get("change1yWeight")
        if (mine is None) != (theirs is None) or (mine is not None and abs(mine - theirs) > 0.0005 + 1e-9):
            fails.append(f"{a.get('name')} change1yWeight: published {theirs}, rebuilt {mine}")
        elif mine is not None:
            worst = max(worst, abs(mine - theirs))
    pub = city_growth.get("spread1")
    if (pub is None) != (spread is None) or (spread is not None and abs(spread - pub) > 0.00005 + 1e-12):
        fails.append(f"cityGrowth.spread1: published {pub}, rebuilt {spread}")
    _note(notes, f"{sum(a.get('medianYoY') is not None for a in areas)} shown 1-yr changes checked; largest range gap "
                 f"{range_worst:g}, weight gap {worst:g}; spread1 {pub} vs {spread}")
    return fails


def noise_ratio(windows, splits=NOISE_SPLITS, seed=20261130):
    """Empirical / stated noise of a change in median price over areas ({key: (prices now, prices before)}, each window
    with at least 2 prices): each window's sales are split at random into two halves of floor(n/2), the change is worked
    out on each half, and the squared gap between the halves is set against what the engine's stated noise
    (stats.boot_log_median_se of each full window) predicts for it: a median's variance goes as 1/n, so
    E[(gap)^2] = 2 x sum over windows of se^2 x n / half. Returns sqrt(mean over areas of observed / predicted)
    (1 = calibrated) or None for no areas. Seeded: the same answer every run."""
    rnd = random.Random(seed)
    ratios = []
    for k in sorted(windows):
        a, b = sorted(windows[k][0]), sorted(windows[k][1])
        if min(len(a), len(b)) < 4:
            continue
        sa, sb = S.boot_log_median_se(a), S.boot_log_median_se(b)
        if not sa or not sb:
            continue
        ha, hb = len(a) // 2, len(b) // 2
        want = 2 * (sa * sa * len(a) / ha + sb * sb * len(b) / hb)
        got = 0.0
        for _ in range(splits):
            x, y = a[:], b[:]
            rnd.shuffle(x)
            rnd.shuffle(y)
            d1 = math.log(A.quantile(sorted(x[:ha]), 0.5) / A.quantile(sorted(y[:hb]), 0.5))
            d2 = math.log(A.quantile(sorted(x[ha:2 * ha]), 0.5) / A.quantile(sorted(y[hb:2 * hb]), 0.5))
            got += (d1 - d2) ** 2
        ratios.append(got / splits / want)
    return math.sqrt(sum(ratios) / len(ratios)) if ratios else None


def check_noise_calibration(areas, now_prices, prev_prices, old_prices, notes=None, low=NOISE_RATIO_LOW, high=NOISE_RATIO_HIGH):
    """4g: for the areas showing each change, empirical / stated noise (noise_ratio) lies from `low` to `high`."""
    fails, said = [], []
    for label, field, before in (("5-yr", "change5y", old_prices), ("1-yr", "medianYoY", prev_prices)):
        keys = [a["key"] for a in areas if a.get(field) is not None]
        r = noise_ratio({k: (now_prices.get(k, []), before.get(k, [])) for k in keys})
        if r is None:
            continue
        said.append(f"{label} {r:.3f} over {len(keys)} areas")
        if not (low <= r <= high):
            fails.append(f"{label} change: empirical / stated noise {r:.3f}, outside {low} to {high}")
    _note(notes, "empirical / stated noise on seeded half-samples: " + ", ".join(said))
    return fails


GRADES_TS = ROOT / "web" / "src" / "lib" / "grades.ts"
CHEAP_SHARE_RE = re.compile(r"export const CHEAP_SHARE\s*=\s*(\d+(?:\.\d+)?)")
TIER_IDS_RE = re.compile(r"export const TIER_IDS\s*:\s*Graded\[\]\s*=\s*\[([^\]]*)\]")
TIER_RULE_RE = re.compile(r"if\s*\(\s*ps\.length\s*\*\s*(\d+)\s*<\s*TIER_IDS\.length\s*\)\s*return")


def parse_tier_rule(text):
    """(tier ids, k, cheap share) from grades.ts: an area is tiered when (parts present) * k >= len(tier ids).
    Raises Missing when grades.ts no longer has the expected lines."""
    ids, rule, cheap = TIER_IDS_RE.search(text), TIER_RULE_RE.search(text), CHEAP_SHARE_RE.search(text)
    if not ids:
        raise Missing("TIER_IDS not found in grades.ts")
    if not rule:
        raise Missing("the tier's counting rule (ps.length * k < TIER_IDS.length) not found in grades.ts")
    if not cheap:
        raise Missing("CHEAP_SHARE not found in grades.ts")
    return re.findall(r"'([^']+)'", ids.group(1)), int(rule.group(1)), float(cheap.group(1))


def tier_part(a, part, cheap_share):
    """The value grades.ts GRADED gives an area for a tier part (None when the area has no figure)."""
    if part == "change5y":
        v = a.get("change5y")
    elif part == "sales12":
        v = a.get("sales12")
    elif part == "yield":
        v = None if (a.get("under50kShare") or 0) > cheap_share else a.get("yield")
    elif part == "violentRate":
        v = a.get("violentRate")
    else:
        raise Missing(f"unknown tier part '{part}' in grades.ts")
    return v if _num(v) else None


def check_tier_parts(areas, tier_ids, k, cheap_share, min_parts=TIER_MIN_PARTS, notes=None):
    """Mirror grades.ts areaStandings' counting rule only: an area is tiered when (parts present) * k >=
    len(tier_ids). No tiered area may have fewer than `min_parts` parts present."""
    fails, counts = [], Counter()
    for a in areas:
        present = [p for p in tier_ids if tier_part(a, p, cheap_share) is not None]
        tiered = len(present) * k >= len(tier_ids)
        counts[(len(present), tiered)] += 1
        if tiered and len(present) < min_parts:
            fails.append(f"{a.get('name')} gets a tier from {len(present)} part(s): {', '.join(present) or 'none'}")
    tiered = sum(n for (_, t), n in counts.items() if t)
    fewest = min((p for (p, t) in counts if t), default=None)
    _note(notes, f"{tiered} of {len(areas)} areas tiered (parts {', '.join(tier_ids)}); fewest parts behind a tier "
                 f"{fewest}; need {min_parts}")
    return fails


# ---- 5. Incidents ------------------------------------------------------------------------------------------------

def check_incident_floor(areas, counts, floor, min_residents, notes=None):
    """No area may show crimeTrend up/down when either year's incident count (`counts`: {area key: (cur, prev)},
    recounted with the engine's catchments) is below `floor`, or its residents are below `min_residents`."""
    fails, shown, low = [], 0, None
    for a in areas:
        if a.get("key") in counts and a.get("crimeTrend") is not None:     # the raw change is always shown above the floor
            cur, prev = counts[a["key"]]
            want = S.raw_change(cur, prev, floor)
            if a.get("crimeChange") != want:
                fails.append(f"{a.get('name')} shows a change of {a.get('crimeChange')}, the store gives {want} ({prev} -> {cur})")
            if a.get("crimeChangeFewest") != min(cur, prev):
                fails.append(f"{a.get('name')} gives {a.get('crimeChangeFewest')} as its thinner year, the store {min(cur, prev)}")
        trend = a.get("crimeTrend")
        if trend not in ("up", "down"):
            continue
        shown += 1
        if a.get("key") not in counts:
            fails.append(f"{a.get('name')} shows incidents {trend} but has no recount")
            continue
        cur, prev = counts[a["key"]]
        low = min(cur, prev) if low is None else min(low, cur, prev)
        if min(cur, prev) < floor:
            fails.append(f"{a.get('name')} shows incidents {trend} on {prev} -> {cur} incidents")
        if not (_num(a.get("residents")) and a["residents"] >= min_residents):
            fails.append(f"{a.get('name')} shows incidents {trend} with {a.get('residents')} residents")
    _note(notes, f"{shown} of {len(areas)} areas show a change; fewest incidents in either year {low}; floor {floor}")
    return fails


def check_no_area_trend(areas, context):
    """A city whose areas are never marked (engine CRIME[city]["area_trend"] False): no area may show crimeTrend up or
    down or a marked change (crimeYoY), and the context must say so (crimeAreaTrend false) so the site drops the
    change map."""
    fails = [f"{a.get('name')} shows incidents {a['crimeTrend']}" for a in areas if a.get("crimeTrend") in ("up", "down")]
    fails += [f"{a.get('name')} publishes a marked change {a['crimeYoY']}" for a in areas if a.get("crimeYoY") is not None]
    if (context or {}).get("crimeAreaTrend") is not False:
        fails.append("the context does not carry crimeAreaTrend false")
    return fails[:MAX_EXAMPLES]


def incident_trend_agreement(areas, counts, swing):
    """(agreeing, compared): how many published crimeTrend values the recount reproduces (a fidelity note), each area's
    change taken against the city's change over the rated areas, as the engine does."""
    rated = [a for a in areas if a.get("key") in counts and a.get("crimeTrend") is not None]   # None: not rated
    city = S.city_change([counts[a["key"]] for a in rated])
    agree = sum(S.swing_trend(*counts[a["key"]], swing, city=city)[0] == a["crimeTrend"] for a in rated)
    return agree, len(rated)


JOBS_ONLY_COLUMNS = ["key", "lat", "lon", "jobs", "year"]   # the jobs lookup keeps total jobs only (no worker breakdowns)
# Frozen per-city grade floors for property incidents (owner decision on the 2026-11-30 audit). Kept here as well as
# in the engine, so a silent change to either is caught.
PROPERTY_FLOORS = {"philadelphia": 150, "nyc": 75, "chicago": 20, "san-francisco": 75, "alameda": 20, "norfolk": 150}


def check_property(areas, recount, published_floor, context=None, city=None, notes=None):
    """`recount`: {area key: property incidents, latest 12 months} (from the store with the engine's catchments).
    Every published propertyCount must equal the recount and propertyRaw must be count / residents x 1,000 (none where
    the count is 0); no worker weight (context propertyWorkerWeight) or area worker count is published (owner decision
    2026-11-30: residents only); the grade floor in the context and on every rated area must be the city's frozen
    constant (analytics.PROPERTY_FLOOR = PROPERTY_FLOORS)."""
    fails, shown = [], 0
    want_floor = PROPERTY_FLOORS.get(city) if city else published_floor
    if city and A.PROPERTY_FLOOR.get(city) != want_floor:
        fails.append(f"engine floor {A.PROPERTY_FLOOR.get(city)} is not the frozen {want_floor}")
    if published_floor != want_floor:
        fails.append(f"published floor {published_floor} is not the frozen {want_floor}")
    if hasattr(A, "PROPERTY_WORKER_WEIGHT"):
        fails.append("the engine still carries a property worker weight")
    if context and "propertyWorkerWeight" in context:
        fails.append(f"the context still publishes a worker weight ({context['propertyWorkerWeight']!r})")
    rated = [a for a in areas if a.get("propertyCount") is not None]
    graded = 0
    # expected counts: residents x the rate across rated areas (the size test behind a solid or rough grade)
    for kind in ("violent", "property"):
        have = [a for a in rated if a.get(f"{kind}Count") is not None and _num(a.get("residents")) and a["residents"] >= A.MIN_RESIDENTS]
        pop = sum(a["residents"] for a in have)
        if not have or not pop or all(f"{kind}Expected" not in a for a in have):
            if kind == "property" and rated and all("propertyExpected" not in a for a in rated):
                fails.append("no area publishes propertyExpected")
            continue
        m = sum(a[f"{kind}Count"] for a in have) / pop
        for a in have:
            e = a.get(f"{kind}Expected")
            if e is None or abs(e - a["residents"] * m) > 0.051:
                fails.append(f"{a.get('name')} {kind}Expected {e} is not {a['residents']:g} residents x the city rate ({a['residents'] * m:.1f})")
    for a in areas:
        if a.get("workers") is not None:
            fails.append(f"{a.get('name')} publishes a worker count ({a['workers']})")
    for a in rated:
        n = a["propertyCount"]
        shown += 1
        graded += want_floor is not None and max(n, a.get("propertyExpected") or 0) >= want_floor
        if a.get("propertyMin") != published_floor:
            fails.append(f"{a.get('name')} carries floor {a.get('propertyMin')}, not {published_floor}")
        if recount.get(a["key"]) != n:
            fails.append(f"{a.get('name')} shows {n} property incidents, the store recounts {recount.get(a['key'])}")
        res = a.get("residents")
        if not (_num(res) and res >= A.MIN_RESIDENTS):
            fails.append(f"{a.get('name')} shows a property rate with {res} residents")
        elif n == 0:
            if a.get("propertyRaw") is not None or a.get("propertyRate") is not None:
                fails.append(f"{a.get('name')} shows a property rate on 0 incidents (should be N/A)")
        elif a.get("propertyRaw") is None or abs(a["propertyRaw"] - round(n / res * 1000, 1)) > 0.051:
            fails.append(f"{a.get('name')} property rate {a.get('propertyRaw')} is not {n} / {res:g} residents x 1,000")
    _note(notes, f"per 1,000 residents; {shown} areas show a count; floor {published_floor} "
                 f"(frozen {want_floor}); {graded} filled, {shown - graded} hollow")
    return fails


def check_jobs_columns(header, notes=None):
    """The jobs lookup's columns must be exactly block key, point, total jobs and year: no LODES breakdown column."""
    if header is None:
        return []
    extra = [c for c in header if c not in JOBS_ONLY_COLUMNS]
    _note(notes, f"jobs lookup columns {', '.join(header)}")
    return [f"jobs lookup holds column {c} (only {', '.join(JOBS_ONLY_COLUMNS)} are allowed)" for c in extra]


PROPERTY_GRADED_RE = re.compile(r"export const propertyGraded = \(a[^)]*\) =>\s*a\.propertyMin != null && Math\.max\(a\.propertyCount \?\? 0, a\.propertyExpected \?\? 0\) >= a\.propertyMin")
PROPERTY_SHOWN_RE = re.compile(r"if \(id === 'propertyRate'\) return propertyGraded\(a\)")
HOLLOW_RE = re.compile(r"export const gradeHollow = \(a: \w+, id: Graded\) => !gradeShown\(a, id\)")   # any area type name
SCREENER_TS = ROOT / "web" / "src" / "pages" / "Screener.tsx"
SCREENER_HOLLOW_RE = re.compile(r"gradeHollow\(s\.area, id!?\)")
SCREENER_MIDDLE_RE = re.compile(r"pc\[\w+\]\.set\(a\.key, 50\)")


def check_property_floor_in_site(grades_text, screener_text, notes=None):
    """The site fills the property grade only where the area's own or expected count (propertyExpected, its size) reaches its
    published floor (propertyMin, both checked against the engine in check 6) and draws it hollow below (gradeHollow = not gradeShown), in both places that show it; Find
    areas scores every area on the percentile of its (already shrunk) rate, never a fixed middle (50)."""
    fails = []
    if "propertyGraded" not in grades_text:
        raise Missing("propertyGraded not found in grades.ts")
    if not PROPERTY_GRADED_RE.search(grades_text):
        fails.append("grades.ts propertyGraded no longer compares the larger of the area's own and expected count with its propertyMin")
    if not PROPERTY_SHOWN_RE.search(grades_text):
        fails.append("grades.ts gradeShown does not gate the property grade on propertyGraded (Areas table and detail)")
    if not HOLLOW_RE.search(grades_text):
        fails.append("grades.ts gradeHollow is no longer the opposite of gradeShown")
    if not SCREENER_HOLLOW_RE.search(screener_text):
        fails.append("Screener.tsx does not draw a thin grade hollow (Find areas)")
    if SCREENER_MIDDLE_RE.search(screener_text):
        fails.append("Screener.tsx sets a factor's percentile to a fixed 50 instead of its shrunk value (Find areas)")
    _note(notes, "Areas and Find areas fill a property grade where the area's own or expected count reaches its floor, hollow below it")
    return fails


def check_growth_weights(areas, notes=None):
    """Every published 5-year and 1-year change carries a weight from 0 to 1 (the site grades every figure from its
    shrunk percentile), and no weight is published where there is no figure (so no grade can show without one)."""
    fails, n = [], 0
    for a in areas:
        for f, w in (("change5y", "change5yWeight"), ("medianYoY", "change1yWeight")):
            v, wt = a.get(f), a.get(w)
            if v is None and wt is not None:
                fails.append(f"{a.get('name')}: {w} {wt} with no {f}")
            if v is not None:
                n += 1
                if not (_num(wt) and 0 <= wt <= 1):
                    fails.append(f"{a.get('name')}: {f} {v} has weight {wt!r}")
    _note(notes, f"{n} published changes each carry a weight")
    return fails


def property_counts(store, city, areas, rows, through):
    """({area key: property incidents, latest 12 months}, jobs lookup header or None), tallied exactly as
    analytics.add_context does. The jobs lookup is no longer used by the build; only its columns are checked."""
    geo = build_geo(rows, through)
    keyed = [{"key": a["key"]} for a in areas]
    for a in keyed:
        geo.setdefault(a["key"], {"centre": None, "radius": 0.6})
    catch = A.make_catchment(store, city, keyed, geo)
    crime = store.read_lookup(f"{city}_crime")
    if not crime:
        raise Missing(f"missing store lookup {city}_crime")
    tally = Counter()
    for cell, c in crime.items():
        la, lo = cell.split(",")
        key = catch((float(la), float(lo)))
        if key:
            tally[key] += int(c["property_cur"])
    header = None
    path = os.path.join(str(store.root), "_lookups", f"{city}_jobs.csv.gz")
    if os.path.exists(path):
        with gzip.open(path, "rt") as f:
            header = f.readline().strip().split(",")
    return {a["key"]: tally.get(a["key"], 0) for a in areas}, header


# ---- loading the real data ---------------------------------------------------------------------------------------

class ReadOnlyStore:
    """The engine's store with every write blocked."""

    def __init__(self, root):
        from engine.store import Store
        self._s = Store(str(root))

    def __getattr__(self, name):
        if name.startswith(("write", "_write", "upsert", "remove", "append")):
            return lambda *a, **k: None
        return getattr(self._s, name)


def jload(path):
    if not os.path.exists(path):
        raise Missing(f"missing file {os.path.relpath(path, ROOT) if str(path).startswith(str(ROOT)) else path}")
    with open(path) as f:
        return json.load(f)


ESTIMATES = {}   # city -> analytics.load.estimates from the same load as its rows (PriceBasis)


def store_rows(store, city):
    with contextlib.redirect_stdout(io.StringIO()):     # the loader's own progress lines would break one line per check
        rows = A.load(store, city)
        ESTIMATES[city] = list(getattr(A.load, "estimates", None) or [])
    rows.sort(key=lambda r: r["date"])
    return rows


def change_prices(rows, city, through, back, estimates=()):
    """{area key: (prices now, prices `back` months earlier) or None} for each area's change, exactly as
    analytics.build_city takes them: the latest 12 months and the 12 months `back` months earlier, like with like
    (analytics.PriceBasis). In a city with recorded and estimated prices (cfg mixed_prices: Alameda County) a change
    across the day recorded prices begin compares tax-roll `estimates` (analytics.load.estimates) at both ends, and
    None means no like-for-like basis (nothing published); every other city uses the shown prices."""
    recorded_from = (min((r["date"] for r in rows if r["source"] != A.ROLL_PRICE), default=None)
                     if A.CITIES[city].get("mixed_prices") else None)
    pb = A.PriceBasis(recorded_from[:7] if recorded_from else None, estimates if recorded_from else ())
    cur, before = (A.shift(through, -11), through), (A.shift(through, -11 - back), A.shift(through, -back))
    by = defaultdict(list)
    for r in rows:
        if r["key"]:
            by[r["key"]].append(r)
    out = {}
    for key, group in by.items():
        pair = pb.pair([[r for r in group if w[0] <= r["month"] <= w[1]] for w in (cur, before)], (cur, before), key=key)
        out[key] = None if pair is None else tuple([r["price"] for r in w] for w in pair)
    return out


def window_prices(rows, through, back):
    """{area key: [sale prices]} in the 12 months ending `back` months before `through` (0: latest, 60: five years
    back), the windows analytics.build_city uses (cur12, old12)."""
    lo, hi = A.shift(through, -11 - back), A.shift(through, -back)
    out = defaultdict(list)
    for r in rows:
        if r["key"] and lo <= r["month"] <= hi:
            out[r["key"]].append(r["price"])
    return out


def window_counts(rows, through, back):
    """{area key: sales} in the same window as window_prices."""
    return Counter({k: len(v) for k, v in window_prices(rows, through, back).items()})


def build_geo(rows, through):
    """Each area's centre and reach exactly as analytics.build_city computes them (for nearest-centre catchments)."""
    cur12 = (A.shift(through, -11), through)
    by = defaultdict(list)
    for r in rows:
        if r["key"]:            # as build_city: an area's rows include any sales after `through` (a partial month)
            by[r["key"]].append(r)
    geo = {}
    for key, group in by.items():
        if sum(1 for r in group if cur12[0] <= r["month"] <= cur12[1]) < A.AREA_MIN_SALES:
            continue
        located = [r for r in group if r["lat"] is not None and r["month"] >= A.shift(through, -35)]
        centre = (A.median([r["lat"] for r in located]), A.median([r["lon"] for r in located])) if located else None
        spread = sorted(A.km(centre, (r["lat"], r["lon"])) for r in located) if located else []
        geo[key] = {"centre": centre, "radius": max(0.6, A.quantile(spread, 0.9) or 0)}
    return geo


def incident_counts(store, city, areas, rows, through):
    """{area key: (change_cur, change_prev)} exactly as analytics.add_context tallies them."""
    geo = build_geo(rows, through)
    keyed = [{"key": a["key"]} for a in areas]
    for a in keyed:
        geo.setdefault(a["key"], {"centre": None, "radius": 0.6})
    catch = A.make_catchment(store, city, keyed, geo)
    crime = store.read_lookup(f"{city}_crime")
    if not crime:
        raise Missing(f"missing store lookup {city}_crime")
    lagged = any(c.get("change_cur") not in (None, "") for c in crime.values())
    tally = defaultdict(lambda: [0, 0])
    for cell, c in crime.items():
        la, lo = cell.split(",")
        key = catch((float(la), float(lo)))
        if not key:
            continue
        if lagged:
            tally[key][0] += int(c.get("change_cur") or 0)
            tally[key][1] += int(c.get("change_prev") or 0)
        else:
            tally[key][0] += int(c["violent_cur"]) + int(c["property_cur"])
            tally[key][1] += int(c["violent_prev"]) + int(c["property_prev"])
    return {a["key"]: tuple(tally.get(a["key"], (0, 0))) for a in areas}


# ---- running -----------------------------------------------------------------------------------------------------

def run(name, fn, results):
    """Run one check: fn(notes) -> failures. Missing -> FAIL; ("SKIP", reason) -> SKIP."""
    notes = []
    try:
        out = fn(notes)
    except Missing as e:
        results.append(("FAIL", name, str(e)))
        return
    if isinstance(out, tuple) and out and out[0] == "SKIP":
        results.append(("SKIP", name, out[1]))
        return
    msg = "; ".join(notes)
    if out:
        results.append(("FAIL", name, _examples(out) + (f"  [{msg}]" if msg else "")))
    else:
        results.append(("PASS", name, msg))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--data", default=str(ROOT / "web" / "public" / "data"), help="published data folder")
    ap.add_argument("--store", default=str(ROOT / "store"), help="the engine's local data store (read only)")
    ap.add_argument("--chicago-reference", default=None,
                    help="JSON {COMMUNITY AREA: residents} from an independent count, for the per-area check")
    args = ap.parse_args(argv)
    data = Path(args.data)
    results = []

    try:
        index = jload(data / "index.json")
        cities = [c["id"] for c in index.get("cities") or []]
    except Missing as e:
        print(f"FAIL  index  {e}")
        return 1
    ctx_of = {c["id"]: c.get("context") or {} for c in index.get("cities") or []}
    areas_of = {}
    for city in cities:
        try:
            areas_of[city] = jload(data / city / "areas.json")
        except Missing:
            areas_of[city] = None

    def city_areas(city):
        if areas_of.get(city) is None:
            raise Missing(f"missing file {city}/areas.json")
        if not isinstance(areas_of[city].get("areas"), list):
            raise Missing(f"missing field areas in {city}/areas.json")
        return areas_of[city]["areas"]

    # 1. Chicago residents
    def c1a(notes):
        if "chicago" not in cities:
            raise Missing("chicago is not in index.json")
        return check_city_residents(city_areas("chicago"), context_residents=ctx_of["chicago"].get("residents"), notes=notes)

    def c1b(notes):
        if not args.chicago_reference:
            return ("SKIP", "no per-area reference (the repo and store hold block groups only). Supply a JSON file "
                            "{\"COMMUNITY AREA NAME\": 2020 Census residents} covering all 77 Chicago community areas, "
                            "named as in chicago/areas.json (e.g. {\"FOREST GLEN\": 19596, \"BURNSIDE\": 2527}), "
                            "counted independently of this engine, and pass it as --chicago-reference /path/to/file.json")
        return check_area_residents(city_areas("chicago"), jload(args.chicago_reference), notes=notes)
    run("1a chicago residents vs census total", c1a, results)
    run("1b chicago residents per area", c1b, results)

    # 2. Price model
    model_cache = {}

    def model(notes=None):
        if "m" not in model_cache:
            model_cache["m"] = jload(data / "philadelphia" / "model.json")
        return model_cache["m"]
    run("2a model: Rehabbed above Average", lambda n: check_rehab_effect(model(), notes=n), results)
    run("2b model: error by interior rating", lambda n: check_error_by_interior(model(), notes=n), results)
    run("2c model: 8-in-10 range held", lambda n: check_sale_range_held(model(), notes=n), results)

    def c2d(notes):
        import datetime as dt
        section = model().get("condo")
        st = ReadOnlyStore(args.store) if os.path.isdir(args.store) else None
        look = {k: st.read_lookup(f"philadelphia_condo_{k}") if st else {} for k in ("units", "values", "sales")}
        if section is None and not any(look.values()):
            return ("SKIP", "no condo data yet: model.json has no condo section and the store no condo lookups")
        if not all(look.values()):
            raise Missing("missing condo lookups in the store (philadelphia_condo_units / _values / _sales)")
        if not isinstance(section, dict) or not section.get("estimateDate"):
            raise Missing("missing field condo in philadelphia/model.json")
        return check_condo_ratios(section, condo_recount(look["units"], look["values"], look["sales"],
                                                         dt.date.fromisoformat(section["estimateDate"])), notes=notes)
    run("2d model: condo ratios recount", c2d, results)

    def c2e(notes):
        cards_doc = jload(data / "philadelphia" / "listing-cards.json")
        return check_condo_cards(cards_doc, model().get("condo"), notes=notes)
    run("2e cards: condo estimates = city value x ratio", c2e, results)

    # 3. Photo effects
    photo_cache = {}

    def photo():
        if "p" not in photo_cache:
            photo_cache["p"] = jload(data / "philadelphia" / "photo-effects.json")
        return photo_cache["p"]
    run("3a photos: headline errors", lambda n: check_photo_headline(photo(), notes=n), results)
    run("3b photos: clear effects", lambda n: check_photo_clear(photo(), notes=n), results)
    run("3c photos: tested homes", lambda n: check_photo_tested(photo(), notes=n), results)

    # 4 and 5 need the store's rows
    store = ReadOnlyStore(args.store) if os.path.isdir(args.store) else None
    try:
        tier_rule = parse_tier_rule(GRADES_TS.read_text()) if GRADES_TS.exists() else Missing("missing file web/src/lib/grades.ts")
    except Missing as e:
        tier_rule = e
    floor = inspect.signature(S.swing_trend).parameters["min_each"].default
    ordered = [c for c in CITIES_ORDER if c in cities] + [c for c in cities if c not in CITIES_ORDER]
    for city in ordered:
        rows_cache = {}

        def rows(city=city, rows_cache=rows_cache):
            if store is None:
                raise Missing(f"missing store folder {args.store}")
            if "r" not in rows_cache:
                rows_cache["r"] = store_rows(store, city)
                if not rows_cache["r"]:
                    raise Missing(f"no {city} sales in the store")
            return rows_cache["r"]

        def through(city=city):
            t = (areas_of.get(city) or {}).get("through")
            if not t:
                raise Missing(f"missing field through in {city}/areas.json")
            return t

        def pairs(back, city=city, rows_cache=rows_cache):
            """change_prices for this city, cached per horizon (12 or 60 months back)."""
            if back not in rows_cache:
                rows_cache[back] = change_prices(rows(), city, through(), back, ESTIMATES.get(city, ()))
            return rows_cache[back]

        def c4a(notes, city=city):
            areas = city_areas(city)
            olds, nows = window_counts(rows(), through(), 60), window_counts(rows(), through(), 0)
            keys = [a["key"] for a in areas]
            fails = check_growth5_sales(areas, {k: nows.get(k, 0) for k in keys}, {k: olds.get(k, 0) for k in keys},
                                        A.GROWTH5_MIN_SALES, notes=notes)
            same = sum(nows.get(a["key"], 0) == a.get("sales12") for a in areas)
            notes.append(f"store recount matches the published latest-12-month sales for {same} of {len(areas)} areas")
            return fails

        def c4c(notes, city=city):
            return check_growth5_ranges(city_areas(city), notes=notes)

        def c4d(notes, city=city):
            areas = city_areas(city)
            return check_growth5_rebuild(areas, areas_of[city].get("cityGrowth"), pairs(60), notes=notes)

        def c4e(notes, city=city):
            return check_growth1(city_areas(city), areas_of[city].get("cityGrowth"), pairs(12), pairs(60), notes=notes)

        def c4g(notes, city=city):
            return check_noise_calibration(city_areas(city), window_prices(rows(), through(), 0),
                                           window_prices(rows(), through(), 12), window_prices(rows(), through(), 60), notes=notes)

        def c4b(notes, city=city):
            if isinstance(tier_rule, Missing):
                raise tier_rule
            return check_tier_parts(city_areas(city), *tier_rule, notes=notes)

        def c5(notes, city=city):
            areas = city_areas(city)
            if not any("crimeTrend" in a for a in areas):
                raise Missing(f"missing field crimeTrend in {city}/areas.json")
            if not any(a.get("crimeTrend") for a in areas):
                return ("SKIP", f"{city} publishes no incident changes")
            counts = incident_counts(store, city, areas, rows(), through())   # rows() raises Missing without a store
            from engine import context as C
            swing = (C.CRIME.get(city) or {}).get("swing")
            fails = check_incident_floor(areas, counts, floor, A.MIN_RESIDENTS, notes=notes)
            if (C.CRIME.get(city) or {}).get("area_trend", True) is False:   # the city marks no area (Norfolk)
                fails += check_no_area_trend(areas, ctx_of.get(city))
                notes.append("the city marks no area up or down: every area neutral, no change map")
                return fails
            agree, total = incident_trend_agreement(areas, counts, swing)
            notes.append(f"recount reproduces the published trend for {agree} of {total} areas")
            return fails
        run(f"4a {city}: 5-yr change sales", c4a, results)
        run(f"4b {city}: tier parts", c4b, results)
        run(f"4c {city}: 5-yr change range and weight", c4c, results)
        run(f"4d {city}: 5-yr change rebuilt from store", c4d, results)
        run(f"4e {city}: 1-yr change range and weight rebuilt from store", c4e, results)
        run(f"4f {city}: every change has a weight", lambda notes, city=city: check_growth_weights(city_areas(city), notes=notes), results)
        run(f"4g {city}: growth noise calibrated", c4g, results)
        run(f"5  {city}: incident change floor", c5, results)

        def c6(notes, city=city):
            areas = city_areas(city)
            from engine import context as C
            if city not in C.CRIME:      # no incident feed for the place: no rate may be published
                shown = [a["name"] for a in areas if a.get("propertyRate") is not None or a.get("violentRate") is not None]
                return [f"{n}: an incident rate is published with no incident feed" for n in shown[:MAX_EXAMPLES]] or \
                    ("SKIP", f"{city} has no incident feed; no area shows a rate")
            counts, header = property_counts(store, city, areas, rows(), through())
            cx = ctx_of.get(city, {})
            return check_property(areas, counts, cx.get("propertyMin"), context=cx, city=city, notes=notes) + \
                check_jobs_columns(header, notes=notes)
        run(f"6  {city}: property rate recounted", c6, results)

    def c6s(notes):
        for f in (GRADES_TS, SCREENER_TS):
            if not f.exists():
                raise Missing(f"missing file {f.relative_to(ROOT)}")
        return check_property_floor_in_site(GRADES_TS.read_text(), SCREENER_TS.read_text(), notes=notes)
    run("6s property: hollow grade below the floor", c6s, results)

    # 7. Lot drawings
    for city in cities:
        def c7(notes, city=city):
            lots_path = data / city / "listing-lots.json"
            if not lots_path.exists():
                return ("SKIP", f"no lot drawings built for {city}")
            return check_lot_drawings(jload(data / city / "listing-cards.json"), jload(lots_path),
                                      lots_path.stat().st_size, notes=notes)
        run(f"7  {city}: lot drawings", c7, results)

    width = max(len(n) for _, n, _ in results)
    for status, name, msg in results:
        print(f"{status:4}  {name:<{width}}  {msg}")
    failed = sum(s == "FAIL" for s, _, _ in results)
    print(f"\n{len(results)} checks: {sum(s == 'PASS' for s, _, _ in results)} passed, {failed} failed, "
          f"{sum(s == 'SKIP' for s, _, _ in results)} skipped")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
