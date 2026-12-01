#!/usr/bin/env python3
"""Do the AI's photo findings on sold homes explain the gap between the sale price and the site's estimate?

    python3 tools/photo_effects.py --results /home/node/.devstate/realist-training/results --store store
    python3 tools/photo_effects.py --results DIR --store store --out DIR --seed 7 --folds 10 --boot 2000
    python3 tools/photo_effects.py --only analysis/frozen-572/homes.csv --out analysis/split-572   # same homes again
    python3 tools/photo_effects.py --blind            # pre-registered blind test: fit on frozen-572, score the rest
    python3 tools/photo_effects.py --out analysis/split-572 --publish engine/photo_effects.json

Analysis only. Reads the tagger's private results (one JSON per sold home) and the harvest store; writes only to
``--out`` (default /home/node/.devstate/realist-training/analysis, outside the repository): photo_effects.json (every
number below), photo_effects.txt (the same as a readable report) and homes.csv (per-home residuals and held-out
predictions; private, it holds parcels and prices). Nothing is written inside the repository, except by
``--publish PATH``: that reads the finished report in ``--out`` (no refit) and writes only aggregates (run date, number
of homes, typical error before/after, plain-language effects) for the site, e.g. engine/photo_effects.json.
Standard library only.

The estimate
    The site prices a home with engine/model.py's "features + neighbourhood + sale quarter" regression (the
    coefficients listing_cards.py reads from model-predictor.json), fitted on every modelled sale. Those sales include
    the tagged homes, so here the same model is refitted on every modelled sale EXCEPT the tagged ones (leave-them-out),
    and each tagged home is priced from its property record with the quarter effect of its own sale quarter (learnt
    from the other sales of that quarter). The in-sample estimate (the published fit) is computed too, to show how
    much the leak would have mattered.

Target and robustness
    r = log(salePrice / estimate). Homes whose r lies more than TRIM robust SDs (1.4826 x MAD) from the median are left
    out of every fit (decided inside each training fold from that fold's homes only) but are still scored.

Sampling
    Homes were drawn in equal numbers per sale-price band, i.e. selected on the outcome. Fits are weighted by inverse
    sampling probability (band share of the sampling frame / band share of the tagged homes) so they describe the
    frame's mix of sales, and every error is also reported per band.

Photo model (ridge = a normal prior centred on zero; small groups are shrunk most)
    r ~ a + b * (log estimate - mean) + publisher + gallery size + one-hot level of each scalar tag
          + one indicator per verified defect type (types on fewer than RARE_MIN homes pooled)
    Every level of a tag gets its own column (no dropped level), the intercept and the log-estimate slope are not
    penalised, everything else is, with one penalty chosen by inner cross-validation. Effects are reported as the
    contrast with the tag's most common level, in %, with bootstrap intervals.

Defects
    A home counts once per verified defect type however many findings of it there are; withheld findings never.
    "Other damage" is also fitted split into sub-groups by keyword rules on the tagger's note (DAMAGE_GROUPS), in a
    second fit with the same penalty that replaces the single column; its sub-groups are published as parts.

Checks
    Every effect gets a p-value and a Benjamini-Hochberg q-value over the findings shown to readers. The selection
    check draws the sample's per-band counts from all frame sales (no photos) to measure how much re-levelling gain
    the band design alone can produce. --weights listed reweights to homes with a findable listing instead of all
    recorded sales (band_weights).

Validation
    K folds stratified by band. Methods scored on held-out homes: the current estimate; "recalibrated" (only a + b
    * log estimate, so any gain from simply re-levelling the estimate is not credited to the photos); the photo
    model; the photo model with tags valued by their confidence; the condition score alone; and, as a ceiling that
    may not be used, the list price. Median absolute % error with stratified bootstrap intervals, and the paired
    bootstrap interval of the difference.
"""
import argparse
import csv
import glob
import json
import math
import os
import random
import re
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.model import PRICE_BANDS, accumulate, cholesky, chol_solve, median  # noqa: E402

DEFAULT_RESULTS = "/home/node/.devstate/realist-training/results"
DEFAULT_OUT = "/home/node/.devstate/realist-training/analysis"
CITY = "philadelphia"
TRIM = 3.0
RARE_MIN = 15                 # defect types seen (verified) on fewer homes than this are pooled into one column
LAMBDAS = [0.3, 1, 3, 10, 30, 100, 300]
INNER_FOLDS = 4
HIGH_CONF = 0.7               # a tag at or above this confidence counts as "high confidence"
TAGS = ["condition", "renovation", "kitchen_finish", "bath_finish", "staging", "exterior_condition", "photo_set_quality"]
CONDITION_ORDINAL = {"new_or_fully_renovated": 90, "updated": 75, "maintained_original": 60, "dated": 45,
                     "needs_repair": 25, "distressed": 10}     # listing_analysis.CONDITION_BASE
GALLERY_BINS = [(0, 15, "under 15"), (15, 30, "15-29"), (30, 45, "30-44"), (45, 10 ** 6, "45+")]
BANDS = [b[2] for b in PRICE_BANDS]
OTHER = "other_damage"
POOLED = "rare types (pooled)"
# "Other damage" split by the tagger's note, first matching rule wins (settled by reading every verified note of the
# 572 homes of the first fit; no AI call, so later homes get the same treatment). Order matters: outside work first
# (a crumbling front step is a step, not masonry), then marks, walls opened up, masonry, missing or covered-up parts,
# stains and wear. A group may appear twice: an early narrow rule and a later broad one.
DAMAGE_GROUPS = [
    ("outside", r"\bsteps?\b|patio|(?<!tub )\bdeck\b|porch|\bshed\b|fascia|\broof|parapet|cornice|pediment|canopy|"
                r"siding|shingle|retaining|parking|\bslabs?\b|\byard\b"),
    ("marks", r"graffiti|wallpaper|wall ?covering|scuff|smudge|gouge|spatter|paint spots|writing|\bmarks?\b|\bnicks?\b"),
    ("missing", r"\bstuds?\b|unfinished|no finished|removed|opened to"),     # bare or opened-up walls, before plaster
    ("masonry", r"plaster|stucco|parg(ed|ing)|mortar|masonry|brick|crumbl"),
    ("missing", r"boarded|plywood|sheeting|plastic|covered (with|by)|boards behind|\bbare\b(?! concrete)|unfinished|"
                r"\bstuds?\b|missing|removed|no cover|no door|absent|\bholes?\b|opening|exposed|\bopen\b|detached|"
                r"hanging|broken|backsplash"),
    ("stains", r"stain|grime|dirt|greas|discolou?r|rust|chipped|\bworn\b|peel|laminate|enamel|residue|specks|charred|"
               r"(dark|brown|reddish) (patch|spot|streak|mark)|cracked mirror"),
]
DAMAGE_REMAINDER = "other"
DAMAGE_LABELS = {"outside": "Worn steps, porches or decks", "marks": "Scuffs, marks or torn wallpaper",
                 "masonry": "Crumbling plaster or masonry", "missing": "Missing, open or boarded-up parts",
                 "stains": "Stained or worn fixtures", DAMAGE_REMAINDER: "Anything else"}
_DAMAGE_RX = [(g, re.compile(rx)) for g, rx in DAMAGE_GROUPS]


def band_of(price):
    return next(label for lo, hi, label in PRICE_BANDS if lo <= price < hi)


# ---------------------------------------------------------------------------- maths (pure, tested)

def robust_keep(values, k=TRIM):
    """Mask of values within k robust SDs (1.4826 x MAD) of the median, and (centre, scale)."""
    centre = median(values)
    scale = 1.4826 * median([abs(v - centre) for v in values])
    if not scale:
        return [True] * len(values), (centre, scale)
    return [abs(v - centre) <= k * scale for v in values], (centre, scale)


def fold_split(keys, strata, k, seed):
    """Fold number per item: within each stratum the items (sorted by key, then shuffled with the seed) are dealt
    round-robin, so every fold holds a near-equal share of every stratum. Independent of input order."""
    rand = random.Random(seed)
    by = defaultdict(list)
    for i, (key, s) in enumerate(zip(keys, strata)):
        by[s].append((key, i))
    folds = [0] * len(keys)
    offset = 0
    for s in sorted(by):
        items = sorted(by[s])
        rand.shuffle(items)
        for j, (_, i) in enumerate(items):
            folds[i] = (j + offset) % k
        offset += len(items)       # the next stratum starts where this one stopped, so fold sizes stay balanced
    return folds


def ridge(rows, y, w, p, lam, penalty):
    """Weighted ridge: minimise sum w (y - x b)^2 + lam * sum penalty_j b_j^2. rows: sparse [(col, value)] sorted.

    penalty_j is a per-column multiplier (0 = unpenalised). A tiny diagonal keeps an empty column solvable."""
    a = accumulate(rows, p, w)
    xy = [0.0] * p
    for nz, yi, wi in zip(rows, y, w):
        for c, v in nz:
            xy[c] += wi * v * yi
    for j in range(p):
        a[j][j] += lam * penalty[j] + 1e-9
    low = cholesky(a)
    if low is None:
        raise ValueError("ridge system is not positive definite")
    return chol_solve(low, xy)


def dot(nz, beta):
    return sum(beta[c] * v for c, v in nz)


def weighted_median(values, weights):
    pairs = sorted(zip(values, weights))
    total = sum(weights)
    run = 0.0
    for v, wt in pairs:
        run += wt
        if run >= total / 2:
            return v
    return pairs[-1][0] if pairs else None


def ape(err):
    """Absolute % error from a log error (log predicted - log price)."""
    return abs(math.exp(err) - 1)


def mdape(errs, weights=None):
    if not errs:
        return None
    a = [ape(e) for e in errs]
    return (weighted_median(a, weights) if weights else median(a)) * 100


def pct(b):
    return (math.exp(b) - 1) * 100


def percentile(sorted_vals, q):
    if not sorted_vals:
        return None
    i = min(len(sorted_vals) - 1, max(0, int(round(q * (len(sorted_vals) - 1)))))
    return sorted_vals[i]


def boot_p(draws):
    """Two-sided bootstrap p-value for 'the effect is zero': twice the smaller tail share, (k + 1) / (B + 1) so a
    finite number of draws never claims p = 0."""
    if not draws:
        return None
    below = sum(1 for d in draws if d <= 0)
    above = sum(1 for d in draws if d >= 0)
    return min(1.0, 2 * (min(below, above) + 1) / (len(draws) + 1))


def bh_qvalues(ps):
    """Benjamini-Hochberg adjusted p-values (q-values), same order as ``ps``; None stays None."""
    idx = sorted((i for i, p in enumerate(ps) if p is not None), key=lambda i: ps[i])
    m = len(idx)
    q = [None] * len(ps)
    run = 1.0
    for rank in range(m, 0, -1):
        i = idx[rank - 1]
        run = min(run, ps[i] * m / rank)
        q[i] = run
    return q


def damage_group(note):
    """Sub-group of an "other damage" finding from its note (DAMAGE_GROUPS, first match wins)."""
    text = (note or "").lower()
    return next((g for g, rx in _DAMAGE_RX if rx.search(text)), DAMAGE_REMAINDER)


# ---------------------------------------------------------------------------- data

def load_results(results_dir):
    """Tagged homes, read tolerantly (the tagger may be mid-write). Returns (homes, unreadable count)."""
    homes, bad = [], 0
    for f in sorted(glob.glob(os.path.join(results_dir, "*.json"))):
        try:
            with open(f, encoding="utf-8") as fh:
                d = json.load(fh)
            if not isinstance(d, dict) or not d.get("salePrice") or not isinstance(d.get("tags"), dict):
                raise ValueError
            homes.append(d)
        except (OSError, ValueError):
            bad += 1
    return homes, bad


def estimates(store_dir, homes, log=print):
    """Leave-them-out and in-sample log estimates per home (by saleId). Returns ({saleId: {...}}, info)."""
    from engine import analytics, model
    from engine.characteristics import CITIES, lookup_name
    from engine.store import Store

    t0 = time.time()
    store = Store(str(store_dir))
    cfg = CITIES[CITY]
    rows = analytics.load(store, CITY)
    lookup = store.read_lookup(lookup_name(CITY))
    records, _ = model.records_from(rows, lookup, cfg)
    records.sort(key=lambda r: r["date"])
    tagged = {h.get("saleId") for h in homes}
    rest = [r for r in records if r["id"] not in tagged]
    mine = [r for r in records if r["id"] in tagged]
    log(f"  store: {len(records):,} modelled sales, {len(mine)} of the tagged homes among them ({time.time() - t0:.0f}s)")
    out_fit = model.fit(model.Design(cfg["spec"], rest), rest, robust=False)
    in_fit = model.fit(model.Design(cfg["spec"], records), records, robust=False)
    loo = model.predict(out_fit, mine)
    ins = model.predict(in_fit, mine)
    unseen = sum(1 for r in mine if r["period"] not in out_fit["design"].periods)
    log(f"  model refitted without them ({out_fit['n']:,} sales, {out_fit['trimmed']:,} trimmed by the engine), "
        f"{time.time() - t0:.0f}s")
    est = {r["id"]: {"loo": a, "in": b, "period": r["period"], "y": r["y"]} for r, a, b in zip(mine, loo, ins)}
    frame, sales = frame_bands(store_dir)
    ids = {s["id"] for s in sales}
    frame_recs = [r for r in rest if r["id"] in ids]
    population = [{"y": r["y"], "logest": p} for r, p in zip(frame_recs, model.predict(out_fit, frame_recs))]
    info = {"modelledSales": len(records), "fitSales": out_fit["n"], "fitTrimmed": out_fit["trimmed"],
            "fitRmse": round(out_fit["rmse"], 4), "unseenQuarter": unseen, "frameBands": frame}
    return est, info, population


def frame_bands(store_dir):
    """Sales per price band in the sampling frame engine/sold_photos.py drew from (latest sale per parcel, last year),
    and the frame's sales."""
    from engine.sold_photos import recorded_sales
    sales, since, until = recorded_sales(store_dir)
    c = Counter(band_of(s["price"]) for s in sales)
    return {"since": since, "until": until, "counts": {b: c.get(b, 0) for b in BANDS}}, sales


def attempts_by_band(rates):
    """Homes the downloader tried per band (found or not), from match_rates()'s Movoto state; {} when unknown."""
    out = Counter()
    for key, n in (rates.get("state") or {}).items():
        band, _, _ = key.partition("|")
        out[band] += n
    return dict(out)


def match_rates(train_dir):
    """Download outcome per band from the downloader's state files (read-only); {} when unreadable."""
    out = defaultdict(Counter)
    for name in ("state.json", "state-trulia.json"):
        try:
            with open(os.path.join(train_dir, name), encoding="utf-8") as fh:
                st = json.load(fh)
        except (OSError, ValueError):
            continue
        for h in (st.get("homes") or {}).values():
            if isinstance(h, dict) and h.get("band"):
                out[name.split(".")[0]][(h["band"], h.get("status"))] += 1
    return {k: {f"{b}|{s}": n for (b, s), n in sorted(v.items())} for k, v in out.items()}


# ---------------------------------------------------------------------------- features

def tag_value(home, tag):
    t = (home.get("tags") or {}).get(tag) or {}
    v = t.get("value") or "not_visible"
    try:
        c = float(t.get("confidence"))
    except (TypeError, ValueError):
        c = 0.0
    return v, c


def verified_types(home, split=False):
    """Verified defect types of a home, as a set: three verified findings of one type count once; withheld ones not
    at all. With ``split`` "other damage" is replaced by its sub-groups ("other_damage:masonry", ...), each once."""
    out = set()
    for d in (home.get("tags") or {}).get("defects") or []:
        if d.get("status") != "verified":
            continue
        t = d.get("type")
        out.add(f"{OTHER}:{damage_group(d.get('note'))}" if split and t == OTHER else t)
    return out


def gallery_bin(n):
    n = n or 0
    return next(label for lo, hi, label in GALLERY_BINS if lo <= n < hi)


PHOTO_MODES = ("photo", "photo_conf", "photo_split")


class Layout:
    """Column layout of the photo model, decided from X only (never from prices), so it can be fixed for all folds."""

    def __init__(self, homes, mode="photo"):
        self.mode = mode
        self.split = mode == "photo_split"
        self.names, self.group, self.penalty = [], [], []
        self.col = {}
        self.counts = {}
        self.known, self.rare = set(), set()
        self._add("Intercept", "control", 0.0)
        self._add("log estimate", "control", 0.0)
        if mode in PHOTO_MODES:
            self._add("publisher=Trulia", "Publisher", 1.0)
            for _, _, label in GALLERY_BINS:
                self._add(f"gallery={label}", "Gallery size (photos published)", 1.0)
            for tag in TAGS:
                c = Counter(tag_value(h, tag)[0] for h in homes)
                self.counts[tag] = c
                for level, _ in sorted(c.items(), key=lambda kv: (-kv[1], kv[0])):
                    self._add(f"{tag}={level}", tag, 1.0)
            types = Counter(t for h in homes for t in verified_types(h, self.split))
            self.known = set(types)
            # sub-groups of "other damage" keep their own column whatever their size (they are what is asked about)
            self.rare = {t for t, n in types.items() if n < RARE_MIN and not t.startswith(OTHER + ":")}
            self.defect_counts = Counter()
            for t, n in types.items():
                self.defect_counts[POOLED if t in self.rare else t] += n
            for t in sorted(self.defect_counts, key=lambda t: -self.defect_counts[t]):
                self._add(f"defect={t}", "Verified defect", 1.0)
        elif mode == "score":
            self._add("condition score (per 10 pts)", "Condition score", 1.0)
        elif mode == "list":
            self._add("log list/estimate", "List price", 1.0)
        self.p = len(self.names)

    def _add(self, name, group, pen):
        self.col[name] = len(self.names)
        self.names.append(name)
        self.group.append(group)
        self.penalty.append(pen)

    def row(self, home, logest_c):
        nz = {0: 1.0, 1: logest_c}
        if self.mode in PHOTO_MODES:
            if home.get("publisher") == "Trulia":
                nz[self.col["publisher=Trulia"]] = 1.0
            nz[self.col[f"gallery={gallery_bin(home.get('galleryCount'))}"]] = 1.0
            for tag in TAGS:
                v, c = tag_value(home, tag)
                j = self.col.get(f"{tag}={v}")
                if j is not None:      # a level the fitting homes never had adds nothing
                    nz[j] = c if self.mode == "photo_conf" else 1.0
            for t in verified_types(home, self.split):
                # a type the fitting homes never had is rare by definition: it goes to the pooled column
                j = self.col.get(f"defect={POOLED if t in self.rare or t not in self.known else t}")
                if j is not None:
                    nz[j] = 1.0
        elif self.mode == "score":
            s = home.get("conditionScore")
            nz[2] = (s - 60) / 10 if isinstance(s, (int, float)) else 0.0
        elif self.mode == "list":
            nz[2] = home["_loglist"] if home.get("_loglist") is not None else 0.0
        return sorted(nz.items())


# ---------------------------------------------------------------------------- fitting

def band_weights(sample_counts, frame_counts, how="frame", attempts=None):
    """Sampling weight per band, scaled so the weights of the sample's homes sum to the number of homes.

    frame:  frame share / sample share, i.e. the mix of all recorded sales in the frame (the first fit's choice);
    listed: frame sales / homes the downloader tried, i.e. 1 / P(a home of the band was tried). A tried home is kept
            when a listing with photos was found, so this describes the mix of homes that HAVE a findable listing -
            the homes the photos can ever be used on - assuming that within a band the tried homes are a random
            draw (engine/sold_photos.spread: random within ZIP, ZIPs in proportion to their sales);
    none:   every home 1."""
    n = sum(sample_counts.values()) or 1
    if how == "none":
        return {b: 1.0 for b in sample_counts}
    if how == "listed":
        if not attempts or any(not attempts.get(b) for b in sample_counts):
            raise ValueError("listed weights need the downloader's attempts for every band")
        raw = {b: frame_counts.get(b, 0) / attempts[b] for b in sample_counts}
    else:
        tot_f = sum(frame_counts.values()) or 1
        raw = {b: (frame_counts.get(b, 0) / tot_f) / (k / n) if frame_counts.get(b) else 1.0
               for b, k in sample_counts.items()}
        return raw
    scale = n / sum(raw[b] * k for b, k in sample_counts.items())
    return {b: v * scale for b, v in raw.items()}


def prepare(homes, est, frame_counts, how="frame", attempts=None):
    """Attach estimate, residual, band and sampling weight to each home with an estimate; returns (kept, missing)."""
    kept, missing = [], []
    for h in homes:
        e = est.get(h.get("saleId"))
        if e is None:
            missing.append(h.get("home"))
            continue
        h = dict(h)
        h["_logest"] = e["loo"]
        h["_logest_in"] = e["in"]
        h["_y"] = math.log(h["salePrice"])
        h["_r"] = h["_y"] - e["loo"]
        h["_band"] = band_of(h["salePrice"])
        lp = h.get("listPrice")
        h["_loglist"] = math.log(lp) - e["loo"] if isinstance(lp, (int, float)) and lp > 0 else None
        kept.append(h)
    reweight(kept, frame_counts, how, attempts)
    return kept, missing


def reweight(homes, frame_counts, how="frame", attempts=None):
    """Set each home's sampling weight ``_w`` from its band's share of these homes (band_weights)."""
    wb = band_weights(Counter(h["_band"] for h in homes), frame_counts, how, attempts)
    for h in homes:
        h["_w"] = wb[h["_band"]]
    return wb


def fit_model(layout, homes, lam, weighted=True, centre=None):
    """Ridge fit on the given homes (all assumed kept). Returns (beta, centre of log estimate)."""
    if centre is None:
        ws = [h["_w"] if weighted else 1.0 for h in homes]
        centre = sum(h["_logest"] * w for h, w in zip(homes, ws)) / sum(ws)
    rows = [layout.row(h, h["_logest"] - centre) for h in homes]
    y = [h["_r"] for h in homes]
    w = [h["_w"] if weighted else 1.0 for h in homes]
    return ridge(rows, y, w, layout.p, lam, layout.penalty), centre


def predict_r(layout, beta, centre, home):
    return dot(layout.row(home, home["_logest"] - centre), beta)


def trimmed(homes, rule=None):
    """Homes within TRIM robust SDs of the median residual of these homes, or of a fixed ``rule`` (centre, scale)
    learnt elsewhere (the blind test applies the fitting homes' rule)."""
    if rule is None:
        keep, _ = robust_keep([h["_r"] for h in homes])
    else:
        centre, scale = rule
        keep = [not scale or abs(h["_r"] - centre) <= TRIM * scale for h in homes]
    return [h for h, k in zip(homes, keep) if k]


def choose_lambda(layout, homes, seed, weighted=True):
    """Penalty with the lowest weighted mean absolute held-out error over INNER_FOLDS folds of these homes."""
    if all(p == 0 for p in layout.penalty) or len(homes) < 4 * INNER_FOLDS:
        return LAMBDAS[0]
    folds = fold_split([h["home"] for h in homes], [h["_band"] for h in homes], INNER_FOLDS, seed)
    best = None
    for lam in LAMBDAS:
        loss = wsum = 0.0
        for f in range(INNER_FOLDS):
            tr = trimmed([h for h, g in zip(homes, folds) if g != f])
            beta, c = fit_model(layout, tr, lam, weighted)
            for h, g in zip(homes, folds):
                if g == f:
                    w = h["_w"] if weighted else 1.0
                    loss += w * abs(h["_r"] - predict_r(layout, beta, c, h))
                    wsum += w
        loss /= wsum
        if best is None or loss < best[0] - 1e-12:
            best = (loss, lam)
    return best[1]


# ---------------------------------------------------------------------------- validation

METHODS = [("current", None), ("recalibrated", "recal"), ("photo", "photo"), ("photo_conf", "photo_conf"),
           ("photo_split", "photo_split"), ("score", "score"), ("list_ceiling", "list")]
METHOD_NAMES = {"current": "Current estimate", "recalibrated": "Estimate re-levelled (no photos)",
                "photo": "Photo-adjusted", "photo_conf": "Photo-adjusted, tags valued by confidence",
                "photo_split": "Photo-adjusted, other damage split",
                "score": "Condition score only", "list_ceiling": "List price (ceiling, not usable)"}


def cross_validate(homes, k, seed, log=print):
    """Held-out log-price predictions per method: {method: [pred per home]}, the folds, and the chosen penalties."""
    folds = fold_split([h["home"] for h in homes], [h["_band"] for h in homes], k, seed)
    layouts = {m: Layout(homes, mode) for m, mode in METHODS if mode}
    preds = {m: [None] * len(homes) for m, _ in METHODS}
    lams = defaultdict(list)
    for f in range(k):
        train = [h for h, g in zip(homes, folds) if g != f]
        tr = trimmed(train)
        for m, mode in METHODS:
            idx = [i for i, g in enumerate(folds) if g == f]
            if mode is None:
                for i in idx:
                    preds[m][i] = homes[i]["_logest"]
                continue
            lay = layouts[m]
            src = [h for h in tr if h.get("_loglist") is not None] if mode == "list" else tr
            if mode == "photo_split":
                lam = lams["photo"][-1]          # the photo model's penalty: the split is the only difference
            else:
                lam = choose_lambda(lay, train if mode != "list" else [h for h in train if h.get("_loglist") is not None],
                                    seed + f) if mode in PHOTO_MODES + ("score", "list") else LAMBDAS[0]
            lams[m].append(lam)
            beta, c = fit_model(lay, src, lam)
            for i in idx:
                h = homes[i]
                if mode == "list" and h.get("_loglist") is None:
                    preds[m][i] = h["_logest"]
                else:
                    preds[m][i] = h["_logest"] + predict_r(lay, beta, c, h)
        log(f"  fold {f + 1}/{k} done")
    return preds, folds, {m: Counter(v).most_common() for m, v in lams.items()}


def score_table(homes, preds, boot, seed):
    """MdAPE per method, overall (unweighted and weighted) and per band, with stratified bootstrap intervals for the
    level and for each method's difference from the current estimate and from the re-levelled one."""
    rand = random.Random(seed)
    errs = {m: [p - h["_y"] for p, h in zip(v, homes)] for m, v in preds.items()}
    by_band = defaultdict(list)
    for i, h in enumerate(homes):
        by_band[h["_band"]].append(i)
    w = [h["_w"] for h in homes]

    def stat(idx, m, weighted=False):
        e = [errs[m][i] for i in idx]
        return mdape(e, [w[i] for i in idx] if weighted else None)

    groups = [("All (sample mix)", list(range(len(homes))), False), ("All (frame mix, weighted)", list(range(len(homes))), True)]
    groups += [(b, by_band[b], False) for b in BANDS if by_band.get(b)]
    samples = []
    for _ in range(boot):
        draw = {b: [rand.choice(ix) for _ in ix] for b, ix in by_band.items()}
        samples.append(draw)
    out = []
    for label, idx, weighted in groups:
        row = {"group": label, "n": len(idx), "methods": {}}
        bs = defaultdict(list)
        for draw in samples:
            sidx = [i for b in BANDS for i in draw.get(b, [])] if label.startswith("All") else draw[label]
            vals = {m: stat(sidx, m, weighted) for m in preds}
            for m in preds:
                bs[m].append(vals[m])
                bs[m + "-current"].append(vals[m] - vals["current"])
                bs[m + "-recalibrated"].append(vals[m] - vals["recalibrated"])
        for m in preds:
            v = stat(idx, m, weighted)
            ci = sorted(bs[m])
            d1, d2 = sorted(bs[m + "-current"]), sorted(bs[m + "-recalibrated"])
            row["methods"][m] = {
                "mdape": round(v, 1), "lo": round(percentile(ci, 0.025), 1), "hi": round(percentile(ci, 0.975), 1),
                "vsCurrent": [round(v - stat(idx, "current", weighted), 1), round(percentile(d1, 0.025), 1), round(percentile(d1, 0.975), 1)],
                "vsRecal": [round(v - stat(idx, "recalibrated", weighted), 1), round(percentile(d2, 0.025), 1), round(percentile(d2, 0.975), 1)],
                "within10": round(sum(1 for i in idx if ape(errs[m][i]) <= 0.10) / len(idx) * 100, 1),
            }
        out.append(row)
    return out


# ---------------------------------------------------------------------------- effects

def in_family(row):
    """Whether an effects row is one of the findings shown to readers (and so counted in the multiple-comparison
    family): not a control, the publisher, a reference level, a 'not visible' level, or a level on few homes."""
    return not (row.get("reference") or row["group"] in ("control", "Publisher") or row["name"].endswith("=not_visible")
                or (row.get("n") or 0) < PUBLISH_MIN_N or row.get("shrunkPct") is None)


def effects(homes, layout, lam, boot, seed, weighted=True, rule=None, centre=None, refs=None):
    """Shrunken and nearly-unshrunk contrasts per column (vs the tag's most common level), with bootstrap intervals.

    The bootstrap resamples homes within band (as drawn) and refits with the penalty, trimming and centre held
    fixed, so its intervals leave out the (small) uncertainty of those choices. ``p`` is the two-sided bootstrap
    p-value (normal approximation with the bootstrap standard error; ``pBoot`` the percentile version) and ``q``
    its Benjamini-Hochberg adjustment over the findings readers see (in_family). ``rule``,
    ``centre`` and ``refs`` (group -> reference column name) fix those choices from other homes (blind test)."""
    tr = trimmed(homes, rule)
    beta, c = fit_model(layout, tr, lam, weighted, centre=centre)
    raw, _ = fit_model(layout, tr, 0.01, weighted, centre=c)
    rand = random.Random(seed)
    by_band = defaultdict(list)
    for h in tr:
        by_band[h["_band"]].append(h)
    draws = []
    for _ in range(boot):
        sample = [rand.choice(v) for b in sorted(by_band) for v in [by_band[b]] for _ in v]
        try:
            draws.append(fit_model(layout, sample, lam, weighted, centre=c)[0])
        except ValueError:
            continue
    n_col = Counter()
    for h in tr:
        for j, v in layout.row(h, 0.0):
            if v:
                n_col[j] += 1
    ref = {}
    if refs is not None:
        ref = {g: layout.col[name] for g, name in refs.items() if name in layout.col}
    else:
        for j, g in enumerate(layout.group):
            if g in TAGS and g not in ref:
                ref[g] = j                  # columns of a tag are laid out most common first
            if g == "Gallery size (photos published)" and g not in ref:
                ref[g] = max((jj for jj, gg in enumerate(layout.group) if gg == g), key=lambda jj: n_col[jj])
    rows = []
    for j, name in enumerate(layout.names):
        if j == 0:
            continue
        r0 = ref.get(layout.group[j])
        if r0 == j:
            rows.append({"name": name, "group": layout.group[j], "n": n_col[j], "reference": True})
            continue
        base = (lambda b: b[j] - (b[r0] if r0 is not None else 0.0))
        bs = sorted(base(b) for b in draws)
        unit = math.log(2) if name == "log estimate" else 1.0
        mean = sum(bs) / len(bs) if bs else None
        rows.append({"name": name, "group": layout.group[j], "n": n_col[j],
                     "shrunkPct": round(pct(base(beta) * unit), 1), "rawPct": round(pct(base(raw) * unit), 1),
                     "lo": round(pct(percentile(bs, 0.025) * unit), 1) if bs else None,
                     "hi": round(pct(percentile(bs, 0.975) * unit), 1) if bs else None,
                     "excludesZero": bool(bs) and (percentile(bs, 0.025) > 0 or percentile(bs, 0.975) < 0),
                     "log": base(beta) * unit,
                     "se": math.sqrt(sum((v - mean) ** 2 for v in bs) / (len(bs) - 1)) * unit if len(bs) > 1 else None,
                     "pBoot": round(boot_p(bs), 4) if bs else None})
        se = rows[-1]["se"]
        # Wald p from the bootstrap spread: the percentile p above cannot go below 2 / (draws + 1), too coarse for a
        # false-discovery correction over ~35 findings with a few hundred draws
        rows[-1]["p"] = round(2 * (1 - norm_cdf(abs(rows[-1]["log"]) / se)), 5) if se else None
    fam = [i for i, r in enumerate(rows) if in_family(r)]
    for i, q in zip(fam, bh_qvalues([rows[i]["p"] for i in fam])):
        rows[i]["q"] = round(q, 4) if q is not None else None
    refs_out = {g: layout.names[j] for g, j in ref.items()}
    return {"lambda": lam, "nFit": len(tr), "centre": c, "refs": refs_out, "rows": rows,
            "family": len(fam), "clearInFamily": sum(1 for i in fam if rows[i]["excludesZero"]),
            "clearAfterFdr": sum(1 for i in fam if rows[i]["excludesZero"] and (rows[i].get("q") or 1) < 0.05)}


def confidence_check(homes, boot, seed):
    """Condition (ordinal, per 10 points of listing_analysis's condition base) slope for high- vs low-confidence tags,
    and the same for exterior condition (good=2, fair=1, poor=0). Weighted, trimmed, bootstrap intervals."""
    tr = [h for h in trimmed(homes)]
    out = {}
    specs = {"condition": (lambda v: CONDITION_ORDINAL.get(v, None), 10.0, "per 10 points of the condition scale"),
             "exterior_condition": (lambda v: {"good": 2, "fair": 1, "poor": 0}.get(v), 1.0, "per step good/fair/poor")}
    rand = random.Random(seed)
    for tag, (fn, scale, unit) in specs.items():
        sub = [h for h in tr if fn(tag_value(h, tag)[0]) is not None]
        if len(sub) < 30:
            continue
        vals = [fn(tag_value(h, tag)[0]) / scale for h in sub]
        mean_v = sum(vals) / len(vals)
        centre = sum(h["_logest"] for h in sub) / len(sub)

        def design(hs):
            rows, y, w = [], [], []
            for h in hs:
                v = fn(tag_value(h, tag)[0]) / scale - mean_v
                hi = tag_value(h, tag)[1] >= HIGH_CONF
                rows.append([(0, 1.0), (1, h["_logest"] - centre), (2, 1.0 if hi else 0.0),
                             (3, 0.0 if hi else v), (4, v if hi else 0.0)])
                y.append(h["_r"])
                w.append(h["_w"])
            return rows, y, w

        def solve(hs):
            rows, y, w = design(hs)
            return ridge(rows, y, w, 5, 1e-6, [0] * 5)

        b = solve(sub)
        draws = []
        for _ in range(boot):
            try:
                draws.append(solve([rand.choice(sub) for _ in sub]))
            except ValueError:
                pass
        q = lambda xs: [round(pct(percentile(sorted(xs), 0.025)), 1), round(pct(percentile(sorted(xs), 0.975)), 1)]
        n_hi = sum(1 for h in sub if tag_value(h, tag)[1] >= HIGH_CONF)
        out[tag] = {"unit": unit, "nLow": len(sub) - n_hi, "nHigh": n_hi,
                    "lowConfPct": round(pct(b[3]), 1), "lowCI": q([d[3] for d in draws]),
                    "highConfPct": round(pct(b[4]), 1), "highCI": q([d[4] for d in draws]),
                    "diffCI": q([d[4] - d[3] for d in draws])}
    return out


def descriptive(homes):
    """Median residual of the current estimate by condition tag within each band (confounding view)."""
    cells = defaultdict(list)
    for h in homes:
        cells[(h["_band"], tag_value(h, "condition")[0])].append(h["_r"])
    levels = sorted({k[1] for k in cells}, key=lambda v: -CONDITION_ORDINAL.get(v, -1))
    return {"levels": levels, "rows": [{"band": b, **{lv: [len(cells[(b, lv)]), round(pct(median(cells[(b, lv)])), 1)]
                                                      for lv in levels if cells.get((b, lv))}} for b in BANDS]}


# ---------------------------------------------------------------------------- audit checks

def selection_check(population, sample_counts, seed, sims=40, folds=10):
    """How much of the re-levelling gain can choosing homes by sale-price band produce on its own?

    ``population``: every frame sale the estimate can price, as {"y", "logest"} (the estimate was fitted on them,
    which barely matters at 140,000 sales). Draw the sample's per-band counts from it ``sims`` times, re-level by
    ``folds``-fold CV exactly as for the tagged homes, and compare the sample's apparent gain with the gain the same
    line gives on the whole frame. No photos are involved, so any gain on the sample beyond the frame's is the
    artefact of the design."""
    rand = random.Random(seed)
    pool = defaultdict(list)
    for p in population:
        pool[band_of(round(math.exp(p["y"])))].append(p)
    frame_counts = {b: len(v) for b, v in pool.items()}
    everyone = [{"_logest": p["logest"], "_y": p["y"], "_r": p["y"] - p["logest"], "_w": 1.0} for p in population]
    lay = Layout([], "recal")
    beta, c = fit_model(lay, trimmed(everyone), LAMBDAS[0], weighted=False)
    pop_cur = mdape([h["_logest"] - h["_y"] for h in everyone])
    out = {"frameSales": len(population), "sims": sims, "populationSlopePct": round(pct(beta[1] * math.log(2)), 1),
           "populationCurrent": round(pop_cur, 1),
           "populationRelevelled": round(mdape([h["_logest"] + predict_r(lay, beta, c, h) - h["_y"] for h in everyone]), 1)}
    acc = defaultdict(list)
    for s in range(sims):
        sample = []
        for b, n in sample_counts.items():
            if pool.get(b):
                for p in rand.sample(pool[b], min(n, len(pool[b]))):
                    sample.append({"home": f"s{len(sample)}", "_band": b, "_logest": p["logest"], "_y": p["y"],
                                   "_r": p["y"] - p["logest"]})
        reweight(sample, frame_counts)
        fold_of = fold_split([h["home"] for h in sample], [h["_band"] for h in sample], folds, seed + s)
        for weighted in (False, True):
            pred = [None] * len(sample)
            for f in range(folds):
                be, ce = fit_model(lay, trimmed([h for h, g in zip(sample, fold_of) if g != f]), LAMBDAS[0], weighted)
                for i, g in enumerate(fold_of):
                    if g == f:
                        pred[i] = sample[i]["_logest"] + predict_r(lay, be, ce, sample[i])
            be, ce = fit_model(lay, trimmed(sample), LAMBDAS[0], weighted)
            w = [h["_w"] for h in sample]
            key = "weighted" if weighted else "unweighted"
            cur = [h["_logest"] - h["_y"] for h in sample]
            rel = [p - h["_y"] for p, h in zip(pred, sample)]
            acc[key + "Slope"].append(pct(be[1] * math.log(2)))
            acc[key + "GainSample"].append(mdape(cur) - mdape(rel))
            acc[key + "GainFrameMix"].append(mdape(cur, w) - mdape(rel, w))
            acc[key + "GainPopulation"].append(pop_cur - mdape([h["_logest"] + predict_r(lay, be, ce, h) - h["_y"]
                                                                for h in everyone]))
    for k, v in acc.items():
        v = sorted(v)
        out[k] = [round(sum(v) / len(v), 2), round(percentile(v, 0.05), 2), round(percentile(v, 0.95), 2)]
    return out


def damage_summary(homes):
    """Verified "other damage" findings per sub-group: findings, homes, share left in the remainder."""
    notes, owners = Counter(), defaultdict(set)
    for h in homes:
        for d in (h.get("tags") or {}).get("defects") or []:
            if d.get("type") == OTHER and d.get("status") == "verified":
                g = damage_group(d.get("note"))
                notes[g] += 1
                owners[g].add(h.get("home"))
    total, any_home = sum(notes.values()), set().union(*owners.values()) if owners else set()
    groups = list(dict.fromkeys([g for g, _ in DAMAGE_GROUPS] + [DAMAGE_REMAINDER]))
    return {"findings": total, "homes": len(any_home),
            "groups": {g: {"label": DAMAGE_LABELS[g], "findings": notes[g], "homes": len(owners[g])} for g in groups},
            "remainderShareFindings": round(100 * notes[DAMAGE_REMAINDER] / total, 1) if total else None,
            "homesInSeveralGroups": sum(1 for hm in any_home if sum(hm in owners[g] for g in groups) > 1)}


# ---------------------------------------------------------------------------- report

def _effects_table(L, ef, title):
    L.append("")
    L.append(f"{title}; ridge penalty {ef['lambda']}, n={ef['nFit']}")
    L.append(f"  {'column':<48} {'n':>4} {'shrunk':>7} {'raw':>7}  95% interval        p      q(BH)")
    for r in ef["rows"]:
        if r.get("reference"):
            L.append(f"  {r['name']:<48} {r['n']:>4}  (reference)")
            continue
        star = " *" if r["excludesZero"] else "  "
        pq = f"  {r['p']:.3f}" if r.get("p") is not None else ""
        pq += f"  {r['q']:.3f}" if r.get("q") is not None else ""
        lo = f"{r['lo']:+.1f}" if r.get("lo") is not None else "n/a"
        hi = f"{r['hi']:+.1f}" if r.get("hi") is not None else "n/a"
        L.append(f"  {r['name']:<48} {r['n']:>4} {r['shrunkPct']:+7.1f} {r['rawPct']:+7.1f}  [{lo}, {hi}]{star}{pq}")
    if "family" in ef:
        L.append(f"  findings shown to readers: {ef['family']}; clear (95% interval excludes zero): {ef['clearInFamily']} "
                 f"(about {0.05 * ef['family']:.1f} expected by chance alone if none were real); "
                 f"still clear after a Benjamini-Hochberg 5% false-discovery correction: {ef['clearAfterFdr']}")


def render(rep):
    L = []
    s = rep["sample"]
    L.append("PHOTO FINDINGS vs SALE PRICE - first measurement")
    L.append(f"run {rep['ranAt']}  seed {rep['seed']}  folds {rep['folds']}  bootstrap {rep['boot']}  "
             f"weights {rep.get('weighting', 'frame')}")
    L.append("")
    L.append(f"Homes: {s['files']} result files, {s['unreadable']} unreadable, {s['noEstimate']} without an estimate, "
             f"{s['n']} analysed; {s['trimmed']} trimmed from fits (|robust z| > {TRIM:g}: "
             f"{s['trimmedLow']} far below, {s['trimmedHigh']} far above the estimate)")
    L.append("Per band (tagged / frame sales / weight): " + "; ".join(
        f"{b} {s['byBand'].get(b, 0)}/{rep['estimate']['frameBands']['counts'].get(b, 0)}/{s['weights'].get(b, 0):.2f}" for b in BANDS))
    L.append(f"Publisher: {s['publishers']}")
    e = rep["estimate"]
    L.append("")
    L.append(f"Estimate: features + neighbourhood + sale quarter, refitted on {e['fitSales']:,} sales without the tagged homes; "
             f"own sale quarter's effect. In-sample vs leave-out estimate: median |diff| {e['leakMedianPct']}%, "
             f"max {e['leakMaxPct']}%; current-estimate MdAPE in-sample {e['inSampleMdape']}% vs leave-out {e['looMdape']}%.")
    L.append(f"Median residual by band (sale/estimate - 1): " + "; ".join(f"{b} {v:+.1f}%" for b, v in e["medianResidualByBand"].items()))
    L.append("  (within a band these are partly mechanical: a band is a range of SALE prices)")
    L.append("")
    L.append(f"OUT-OF-SAMPLE median absolute % error (held-out homes; 95% bootstrap interval; diff vs current [CI]; diff vs re-levelled [CI])")
    for row in rep["validation"]:
        L.append(f"  {row['group']}  n={row['n']}")
        for m, v in row["methods"].items():
            L.append(f"    {METHOD_NAMES[m]:<45} {v['mdape']:5.1f}  [{v['lo']:.1f}, {v['hi']:.1f}]   "
                     f"vs current {v['vsCurrent'][0]:+.1f} [{v['vsCurrent'][1]:+.1f}, {v['vsCurrent'][2]:+.1f}]   "
                     f"vs re-levelled {v['vsRecal'][0]:+.1f} [{v['vsRecal'][1]:+.1f}, {v['vsRecal'][2]:+.1f}]   within10 {v['within10']}%")
    L.append(f"  penalties chosen per fold: {rep['lambdas']}")
    titles = [("effects", f"EFFECTS (weighted: {rep.get('weighting', 'frame')} mix, trimmed; % on price vs the tag's most common level)"),
              ("effectsUnweighted", "EFFECTS, unweighted (sensitivity)"),
              ("effectsSplit", "EFFECTS with other damage split into sub-groups (weighted as above)")]
    for key, title in titles:
        if rep.get(key):
            _effects_table(L, rep[key], title)
    L.append("  (* = interval excludes zero; 'log estimate' is % per +100% of the estimate; p = two-sided p-value from "
             "the bootstrap standard error, q = its Benjamini-Hochberg adjustment over the findings shown to readers)")
    od = rep.get("otherDamage")
    if od:
        L.append("")
        L.append(f"OTHER DAMAGE split by the note (keyword rules, first match wins): {od['findings']} verified findings on "
                 f"{od['homes']} homes; {od['homesInSeveralGroups']} homes fall in more than one sub-group; "
                 f"{od['remainderShareFindings']}% of findings left in the remainder")
        for g, v in od["groups"].items():
            L.append(f"  {g:<8} {v['label']:<36} findings {v['findings']:>4}  homes {v['homes']:>4}")
    sc = rep.get("selectionCheck")
    if sc:
        L.append("")
        L.append(f"SELECTION CHECK: {sc['sims']} samples with the tagged homes' per-band counts drawn from the "
                 f"{sc['frameSales']:,} frame sales (no photos). Mean [5%, 95%] over samples, MdAPE points gained by "
                 f"re-levelling (current minus re-levelled):")
        L.append(f"  on the whole frame (re-levelled on the frame itself): {sc['populationCurrent']} -> "
                 f"{sc['populationRelevelled']}; frame slope {sc['populationSlopePct']:+.1f}% per doubling")
        for key in ("unweighted", "weighted"):
            L.append(f"  fit {key:<10}: slope {sc[key + 'Slope']} %/doubling; apparent gain on the sample "
                     f"{sc[key + 'GainSample']}, frame-mix weighted {sc[key + 'GainFrameMix']}; "
                     f"real gain on the whole frame {sc[key + 'GainPopulation']}")
    L.append("")
    L.append(f"CONFIDENCE: slope of the tag for low (<{HIGH_CONF}) vs high confidence tags")
    for tag, c in rep["confidence"].items():
        L.append(f"  {tag} ({c['unit']}): low n={c['nLow']} {c['lowConfPct']:+.1f}% {c['lowCI']}; "
                 f"high n={c['nHigh']} {c['highConfPct']:+.1f}% {c['highCI']}; high-low {c['diffCI']}")
    L.append("")
    L.append("CONFOUNDING VIEW: median residual of the current estimate by condition tag within band  (n, %)")
    d = rep["descriptive"]
    for r in d["rows"]:
        L.append(f"  {r['band']:<12} " + "  ".join(f"{lv}:{r[lv][0]}/{r[lv][1]:+.0f}" for lv in d["levels"] if lv in r))
    if rep.get("matchRates"):
        L.append("")
        L.append(f"Download outcomes by band (selection into the sample): {rep['matchRates']}")
    return "\n".join(L) + "\n"


def read_list(path):
    """Home ids from a homes.csv written by an earlier run (its "home" column)."""
    with open(path, newline="", encoding="utf-8") as f:
        return {r["home"] for r in csv.DictReader(f)}


def run(results_dir, store_dir, out_dir, folds=10, seed=20261126, boot=1000, eff_boot=300, log=print,
        weighting="frame", only=None, sims=40):
    t0 = time.time()
    homes, bad = load_results(results_dir)
    if only is not None:
        homes = [h for h in homes if h.get("home") in only]
        log(f"  restricted to the {len(homes)} homes of the given list ({len(only)} listed)")
    log(f"  {len(homes)} tagged homes read, {bad} unreadable")
    est, info, population = estimates(store_dir, homes, log)
    rates = match_rates(str(Path(results_dir).parent))
    data, missing = prepare(homes, est, info["frameBands"]["counts"], weighting, attempts_by_band(rates))
    keep, (centre, scale) = robust_keep([h["_r"] for h in data])
    low = sum(1 for h, k in zip(data, keep) if not k and h["_r"] < centre)
    leak = sorted(abs(pct(h["_logest_in"] - h["_logest"])) for h in data)
    info.update(leakMedianPct=round(median(leak), 2), leakMaxPct=round(leak[-1], 2),
                inSampleMdape=round(mdape([h["_logest_in"] - h["_y"] for h in data]), 1),
                looMdape=round(mdape([h["_logest"] - h["_y"] for h in data]), 1),
                medianResidualByBand={b: round(pct(median([h["_r"] for h in data if h["_band"] == b])), 1)
                                      for b in BANDS if any(h["_band"] == b for h in data)})
    preds, fold_of, lams = cross_validate(data, folds, seed, log)
    log("  scoring")
    val = score_table(data, preds, boot, seed)
    log("  effects")
    lay = Layout(data, "photo")
    lam = choose_lambda(lay, data, seed)
    eff = effects(data, lay, lam, eff_boot, seed)
    lam_u = choose_lambda(lay, data, seed, weighted=False)
    eff_u = effects(data, lay, lam_u, eff_boot, seed, weighted=False)
    lay_s = Layout(data, "photo_split")
    eff_s = effects(data, lay_s, lam, eff_boot, seed)          # same penalty as the main fit
    conf = confidence_check(data, eff_boot, seed)
    log("  selection check")
    selection = selection_check(population, dict(Counter(h["_band"] for h in data)), seed, sims) if sims else None
    wb = {}
    for h in data:
        wb[h["_band"]] = h["_w"]
    rep = {
        "ranAt": time.strftime("%Y-%m-%d %H:%M"), "seed": seed, "folds": folds, "boot": boot, "weighting": weighting,
        "sample": {"files": len(homes) + bad, "unreadable": bad, "noEstimate": len(missing), "n": len(data),
                   "trimmed": len(data) - sum(keep), "trimmedLow": low, "trimmedHigh": len(data) - sum(keep) - low,
                   "trimRule": f"|r - median| > {TRIM} x 1.4826 x MAD (centre {centre:.3f}, scale {scale:.3f})",
                   "byBand": dict(Counter(h["_band"] for h in data)), "weights": wb,
                   "publishers": dict(Counter(h.get("publisher") for h in data))},
        "estimate": info, "validation": val, "lambdas": lams, "effects": eff, "effectsUnweighted": eff_u,
        "effectsSplit": eff_s, "otherDamage": damage_summary(data), "selectionCheck": selection,
        "confidence": conf, "descriptive": descriptive(data), "matchRates": rates,
    }
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "photo_effects.json"), "w", encoding="utf-8") as f:
        json.dump(rep, f, indent=1)
    text = render(rep)
    with open(os.path.join(out_dir, "photo_effects.txt"), "w", encoding="utf-8") as f:
        f.write(text)
    with open(os.path.join(out_dir, "homes.csv"), "w", newline="", encoding="utf-8") as f:
        wr = csv.writer(f)
        wr.writerow(["home", "band", "salePrice", "estimate", "estimateInSample", "residualPct", "trimmed", "fold", "weight"]
                    + [f"pred_{m}" for m in preds])
        for i, (h, k) in enumerate(zip(data, keep)):
            wr.writerow([h["home"], h["_band"], h["salePrice"], round(math.exp(h["_logest"])), round(math.exp(h["_logest_in"])),
                         round(pct(h["_r"]), 1), int(not k), fold_of[i], round(h["_w"], 3)]
                        + [round(math.exp(preds[m][i])) for m in preds])
    log(f"  done in {time.time() - t0:.0f}s; written to {out_dir}")
    return rep, text


# ---------------------------------------------------------------------------- publishable aggregate

GROUP_LABELS = {"Gallery size (photos published)": "Photos", "condition": "Condition", "renovation": "Updates",
                "kitchen_finish": "Kitchen", "bath_finish": "Bathrooms", "staging": "Furnishing",
                "exterior_condition": "Outside", "photo_set_quality": "Photos", "Verified defect": "Problems seen"}
LEVEL_LABELS = {
    "gallery=under 15": "Fewer than 15 photos", "gallery=15-29": "15 to 29 photos", "gallery=30-44": "30 to 44 photos",
    "gallery=45+": "45 or more photos",
    "condition=new_or_fully_renovated": "New or fully renovated", "condition=updated": "Updated",
    "condition=maintained_original": "Well kept, original", "condition=dated": "Dated",
    "condition=needs_repair": "Needs repair", "condition=distressed": "Distressed",
    "renovation=full_recent": "Fully renovated recently", "renovation=partial": "Partly updated",
    "renovation=cosmetic_only": "Cosmetic updates only", "renovation=none_visible": "No updates seen",
    "kitchen_finish=high_end": "High-end kitchen", "kitchen_finish=mid_range": "Mid-range kitchen",
    "kitchen_finish=basic": "Basic kitchen", "kitchen_finish=dated": "Dated kitchen",
    "kitchen_finish=damaged_or_missing": "Kitchen damaged or missing",
    "bath_finish=high_end": "High-end bathroom", "bath_finish=mid_range": "Mid-range bathroom",
    "bath_finish=basic": "Basic bathroom", "bath_finish=dated": "Dated bathroom",
    "bath_finish=damaged_or_missing": "Bathroom damaged or missing",
    "staging=staged": "Staged for sale", "staging=furnished_occupied": "Lived-in, furnished",
    "staging=mixed": "Partly furnished", "staging=vacant_empty": "Empty",
    "exterior_condition=good": "Outside in good shape", "exterior_condition=fair": "Outside in fair shape",
    "exterior_condition=poor": "Outside in poor shape",
    "photo_set_quality=professional": "Professional photos", "photo_set_quality=adequate": "Non-professional photos",
    "photo_set_quality=poor": "Poor photos",
    "defect=exposed_wiring": "Exposed wiring", "defect=other_damage": "Other damage",
    "defect=damaged_ceiling_or_drywall": "Damaged ceiling or walls", "defect=damaged_flooring": "Damaged floors",
    "defect=debris_or_cleanout_needed": "Needs a clean-out", "defect=peeling_paint": "Peeling paint",
    "defect=water_stain_wall": "Water stains on walls", "defect=water_stain_ceiling": "Water stains on ceiling",
    "defect=structural_cracks": "Cracks in walls or foundation", "defect=rare types (pooled)": "Rarer problems",
}
PUBLISH_MIN_N = 10


def plain_label(name):
    """Plain-language label for an effect column; unknown levels fall back to the level with spaces."""
    return LEVEL_LABELS.get(name) or name.split("=", 1)[-1].replace("_", " ").capitalize()


def survives(row, alpha=0.05):
    """Clear for readers: the 95% interval excludes zero and the BH-adjusted q-value is below `alpha`."""
    q = row.get("q")
    return bool(row.get("excludesZero")) and q is not None and q < alpha


def publishable(rep):
    """Aggregates only, for the site: no homes, addresses, parcels, URLs, publisher names or descriptions.

    Drops the control columns, the publisher column, 'not visible' levels and effects on fewer than PUBLISH_MIN_N
    homes. Each effect is the shrunken % against the tag's most common level (``vs``); ``clear`` when the 95%
    bootstrap interval excludes zero AND the finding survives the Benjamini-Hochberg 5% correction over the findings
    shown (q < 0.05 in its own fit), so about 35 findings tested at once do not pass chance hits off as clear.
    Clear effects first, largest first. "Other damage" carries ``parts``: its sub-groups from the fit where they
    replace it (effectsSplit), same rules. ``error.levelled`` is the error of the estimate re-levelled without
    photos, so a reader can see how much of the gain the photos themselves add; ``error.score`` the error with the
    single overall condition score in place of the detailed findings."""
    ef = rep["effects"]
    refs = {r["group"]: plain_label(r["name"]) for r in ef["rows"] if r.get("reference")}
    rows = []
    for r in ef["rows"]:
        name, group = r["name"], r["group"]
        if name.startswith("publisher") or not in_family(r):
            continue
        rows.append({"label": plain_label(name), "group": GROUP_LABELS.get(group, group), "n": r["n"],
                     "pct": r["shrunkPct"], "lo": r["lo"], "hi": r["hi"], "clear": survives(r),
                     **({"vs": refs[group]} if group in refs else {})})
    parts = []
    for r in (rep.get("effectsSplit") or {}).get("rows") or []:
        if r["name"].startswith(f"defect={OTHER}:") and in_family(r):
            parts.append({"label": DAMAGE_LABELS.get(r["name"].split(":", 1)[1], "Anything else"), "n": r["n"],
                          "pct": r["shrunkPct"], "lo": r["lo"], "hi": r["hi"], "clear": survives(r)})
    parts.sort(key=lambda e: (not e["clear"], -abs(e["pct"])))
    parent = next((e for e in rows if e["label"] == plain_label(f"defect={OTHER}")), None)
    if parent is not None and parts:
        parent["parts"] = parts
    rows.sort(key=lambda e: (not e["clear"], -abs(e["pct"])))
    overall = next(v for v in rep["validation"] if v["group"] == "All (sample mix)")["methods"]
    fb = rep.get("estimate", {}).get("frameBands", {})
    return {"city": CITY, "ranAt": rep["ranAt"][:10], "homes": rep["sample"]["n"],
            "salesFrom": fb.get("since"), "salesTo": fb.get("until"),
            "error": {"before": overall["current"]["mdape"],
                      **({"levelled": overall["recalibrated"]["mdape"]} if "recalibrated" in overall else {}),
                      "after": overall["photo"]["mdape"],
                      **({"score": overall["score"]["mdape"]} if "score" in overall else {})},
            "sampling": "even across sale-price bands", "effects": rows}


def publish(out_dir, path):
    with open(os.path.join(out_dir, "photo_effects.json"), encoding="utf-8") as f:
        agg = publishable(json.load(f))
    with open(path, "w", encoding="utf-8") as f:
        json.dump(agg, f, indent=1)
        f.write("\n")
    return agg


# ---------------------------------------------------------------------------- blind test

FROZEN_LIST = "/home/node/.devstate/realist-training/analysis/frozen-572/homes.csv"
BLIND_OUT = "/home/node/.devstate/realist-training/analysis/blind"
BLIND_FULL_N = 300        # from this many blind homes on, "no gain" (point estimate >= 0) counts as a fail
BLIND_MIN_LEVEL = 10      # an effect is checked for replication only with at least this many blind homes in it
PREREGISTRATION = f"""PRE-REGISTERED BLIND TEST (written into tools/photo_effects.py on 2026-11-26, before any blind home was scored)

Fitting homes: exactly those in {FROZEN_LIST} (the 572 homes of the first fit). Everything is learnt from them
alone: coefficients, ridge penalty (inner cross-validation), trimming rule, sampling weights, reference levels,
rare-type pooling and the other-damage sub-group columns. Blind homes: every tagged home with an estimate that is
NOT in that list. Their estimate comes from the engine's model refitted with every tagged home (fitting and blind)
left out, so no blind sale informs its own estimate. Blind homes are scored, never fitted, except in the
replication refit (R1), which uses blind homes only.

Error measure: median absolute % error (MdAPE) on the blind homes, sample mix (decisive) and weighted to the
frame mix (secondary). Paired difference = MdAPE(A) - MdAPE(B) on the same homes; 95% interval from
{{boot}} stratified (by band) bootstrap draws of the blind homes.

Rule for each comparison: PASS if the paired interval lies wholly below zero; FAIL if it lies wholly above zero,
or if there are at least {BLIND_FULL_N} blind homes and the point estimate is zero or above; otherwise
INCONCLUSIVE.
  P1 (primary)   photo-adjusted vs re-levelled estimate (what the photos add beyond fixing the overall level)
  P2             photo-adjusted vs current estimate
  P3             condition score only vs re-levelled estimate
  P4             re-levelled vs current estimate (is the level fix itself real on new homes?)
  P5             photo-adjusted with other damage split vs photo-adjusted (does the split help? expected: no
                 detectable difference)
Replication (R1): for each finding that is clear (95% interval excludes zero) in the fit on the fitting homes and
is held by at least {BLIND_MIN_LEVEL} blind homes, refit the same model on the blind homes alone (same columns,
penalty, trimming rule, centre and reference levels) and record sign agreement, whether the blind estimate lies
inside the fitting interval, and whether the blind interval excludes zero (same sign = replicated, opposite sign =
contradicted). R1 PASS if the number agreeing in sign is significant against a coin flip (one-sided binomial
p < 0.05); FAIL if fewer than half agree with at least 5 checked; otherwise INCONCLUSIVE. With few blind homes
most checks are expected to be INCONCLUSIVE; the approximate power of each check is reported.
Fewer than 100 blind homes: the whole result is labelled PRELIMINARY."""


def verdict(point, lo, hi, n):
    """Pre-registered rule for one paired comparison (see PREREGISTRATION)."""
    if hi < 0:
        return "PASS"
    if lo > 0 or (n >= BLIND_FULL_N and point >= 0):
        return "FAIL"
    return "INCONCLUSIVE"


def binom_tail(k, m, p=0.5):
    """P(X >= k) for X ~ Binomial(m, p)."""
    return sum(math.comb(m, i) * p ** i * (1 - p) ** (m - i) for i in range(k, m + 1))


def norm_cdf(z):
    return 0.5 * (1 + math.erf(z / math.sqrt(2)))


def power_two_sided(effect, se):
    """Approximate chance that a two-sided 5% test on an estimate with standard error ``se`` detects ``effect``."""
    if not se:
        return None
    z = abs(effect) / se
    return norm_cdf(z - 1.96) + norm_cdf(-z - 1.96)


def fit_fixed(train, seed):
    """Every method's model fitted on the fitting homes only: {method: (layout, penalty, beta, centre)}."""
    out = {}
    for m, mode in METHODS:
        if mode is None:
            continue
        src = [h for h in train if h.get("_loglist") is not None] if mode == "list" else train
        lay = Layout(train, mode)
        if mode == "photo_split":
            lam = out["photo"][1]                # the photo model's penalty: the split is the only difference
        else:
            lam = choose_lambda(lay, src, seed) if mode in PHOTO_MODES + ("score", "list") else LAMBDAS[0]
        beta, c = fit_model(lay, trimmed(src), lam)
        out[m] = (lay, lam, beta, c)
    return out


def predict_fixed(fits, homes):
    """Log-price predictions per method for homes the models never saw."""
    preds = {"current": [h["_logest"] for h in homes]}
    for m, mode in METHODS:
        if mode is None:
            continue
        lay, _, beta, c = fits[m]
        preds[m] = [h["_logest"] if mode == "list" and h.get("_loglist") is None
                    else h["_logest"] + predict_r(lay, beta, c, h) for h in homes]
    return {m: preds[m] for m, _ in METHODS}


def replication(ref, blind_eff, frozen_clear=()):
    """Per finding clear in the fitting homes' fit: the blind refit's verdict (see PREREGISTRATION, R1)."""
    by = {r["name"]: r for r in blind_eff["rows"]}
    checks = []
    for r in ref["rows"]:
        if not in_family(r) or not r["excludesZero"]:
            continue
        b = by.get(r["name"]) or {}
        n = b.get("n") or 0
        row = {"name": r["name"], "label": plain_label(r["name"]) if ":" not in r["name"]
               else DAMAGE_LABELS.get(r["name"].split(":", 1)[1], r["name"]),
               "fitPct": r["shrunkPct"], "fitLo": r["lo"], "fitHi": r["hi"], "blindN": n,
               "inFrozenFile": r["name"] in frozen_clear}
        if n >= BLIND_MIN_LEVEL and b.get("shrunkPct") is not None:
            agree = (b["log"] > 0) == (r["log"] > 0) and b["log"] != 0
            row.update(blindPct=b["shrunkPct"], blindLo=b["lo"], blindHi=b["hi"], signAgrees=agree,
                       insideFitInterval=r["lo"] <= b["shrunkPct"] <= r["hi"],
                       replicated=bool(b["excludesZero"]) and agree, contradicted=bool(b["excludesZero"]) and not agree,
                       power=round(power_two_sided(r["log"], b.get("se")) or 0, 2))
        checks.append(row)
    tested = [c for c in checks if "signAgrees" in c]
    k, m = sum(c["signAgrees"] for c in tested), len(tested)
    p = binom_tail(k, m) if m else None
    v = ("PASS" if m and p < 0.05 else "FAIL" if m >= 5 and k < m / 2 else "INCONCLUSIVE")
    return {"checks": checks, "tested": m, "agree": k, "binomialP": round(p, 4) if p is not None else None, "verdict": v}


def run_blind(results_dir, store_dir, out_dir, train_list=FROZEN_LIST, seed=20261126, boot=1000, eff_boot=300,
              weighting="frame", log=print):
    t0 = time.time()
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "preregistration.txt"), "w", encoding="utf-8") as f:
        f.write(PREREGISTRATION.replace("{boot}", str(boot)) + "\n")
    train_ids = read_list(train_list)
    homes, bad = load_results(results_dir)
    log(f"  {len(homes)} tagged homes read, {bad} unreadable; {len(train_ids)} fitting homes listed")
    est, info, _ = estimates(store_dir, homes, log)
    rates = match_rates(str(Path(results_dir).parent))
    attempts, frame_counts = attempts_by_band(rates), info["frameBands"]["counts"]
    train, _ = prepare([h for h in homes if h.get("home") in train_ids], est, frame_counts, weighting, attempts)
    blind, missing = prepare([h for h in homes if h.get("home") not in train_ids], est, frame_counts, weighting, attempts)
    _, rule = robust_keep([h["_r"] for h in train])
    log(f"  {len(train)} fitting homes, {len(blind)} blind homes ({len(missing)} without an estimate)")
    fits = fit_fixed(train, seed)
    preds = predict_fixed(fits, blind)
    val = score_table(blind, preds, boot, seed) if blind else []
    n = len(blind)
    comparisons = {"P1": ("photo", "vsRecal"), "P2": ("photo", "vsCurrent"), "P3": ("score", "vsRecal"),
                   "P4": ("recalibrated", "vsCurrent")}
    verdicts = {}
    if val:
        for mix in ("All (sample mix)", "All (frame mix, weighted)"):
            row = next(v for v in val if v["group"] == mix)["methods"]
            verdicts[mix] = {k: {"diff": row[m][key], "verdict": verdict(*row[m][key], n)} for k, (m, key) in comparisons.items()}
        # P5: split vs unsplit, paired on the same draws
        verdicts["P5"] = paired_diff(blind, preds, "photo_split", "photo", boot, seed)
        verdicts["P5"]["verdict"] = verdict(*verdicts["P5"]["diff"], n)
    frozen_clear = set()
    frozen_file = os.path.join(os.path.dirname(train_list), "photo_effects.json")
    if os.path.exists(frozen_file):
        with open(frozen_file, encoding="utf-8") as f:
            frozen_clear = {r["name"] for r in json.load(f)["effects"]["rows"] if in_family(r) and r["excludesZero"]}
    reps = {}
    for m in ("photo", "photo_split"):
        lay, lam, _, c = fits[m]
        ref = effects(train, lay, lam, eff_boot, seed)
        be = effects(blind, lay, lam, eff_boot, seed, rule=rule, centre=c, refs=ref["refs"]) if len(blind) > 2 else {"rows": []}
        reps[m] = replication(ref, be, frozen_clear)
    rep = {"ranAt": time.strftime("%Y-%m-%d %H:%M"), "seed": seed, "boot": boot, "weighting": weighting,
           "preliminary": n < 100, "fitting": len(train), "blind": n, "noEstimate": len(missing),
           "blindByBand": dict(Counter(h["_band"] for h in blind)), "trimRule": list(rule),
           "penalties": {m: f[1] for m, f in fits.items()}, "validation": val, "verdicts": verdicts,
           "replication": reps, "estimate": info}
    with open(os.path.join(out_dir, "blind.json"), "w", encoding="utf-8") as f:
        json.dump(rep, f, indent=1)
    text = render_blind(rep, boot)
    with open(os.path.join(out_dir, "blind.txt"), "w", encoding="utf-8") as f:
        f.write(text)
    with open(os.path.join(out_dir, "homes.csv"), "w", newline="", encoding="utf-8") as f:
        wr = csv.writer(f)
        wr.writerow(["home", "band", "salePrice", "estimate", "weight"] + [f"pred_{m}" for m in preds])
        for i, h in enumerate(blind):
            wr.writerow([h["home"], h["_band"], h["salePrice"], round(math.exp(h["_logest"])), round(h["_w"], 3)]
                        + [round(math.exp(preds[m][i])) for m in preds])
    log(f"  done in {time.time() - t0:.0f}s; written to {out_dir}")
    return rep, text


def paired_diff(homes, preds, a, b, boot, seed):
    """MdAPE(a) - MdAPE(b) on the same homes, with a band-stratified paired bootstrap interval."""
    rand = random.Random(seed + 1)
    ea = [p - h["_y"] for p, h in zip(preds[a], homes)]
    eb = [p - h["_y"] for p, h in zip(preds[b], homes)]
    by = defaultdict(list)
    for i, h in enumerate(homes):
        by[h["_band"]].append(i)
    ds = []
    for _ in range(boot):
        idx = [rand.choice(v) for k in sorted(by) for v in [by[k]] for _ in v]
        ds.append(mdape([ea[i] for i in idx]) - mdape([eb[i] for i in idx]))
    ds.sort()
    return {"diff": [round(mdape(ea) - mdape(eb), 1), round(percentile(ds, 0.025), 1), round(percentile(ds, 0.975), 1)]}


def render_blind(rep, boot):
    L = [("PRELIMINARY - " if rep["preliminary"] else "") + "BLIND TEST of the photo model",
         f"run {rep['ranAt']}  seed {rep['seed']}  bootstrap {rep['boot']}  weights {rep['weighting']}", "",
         PREREGISTRATION.replace("{boot}", str(boot)), "",
         f"Fitting homes {rep['fitting']}; blind homes {rep['blind']} ({rep['noEstimate']} without an estimate); "
         f"blind per band: " + "; ".join(f"{b} {rep['blindByBand'].get(b, 0)}" for b in BANDS),
         f"Trimming rule from the fitting homes: centre {rep['trimRule'][0]:.3f}, scale {rep['trimRule'][1]:.3f}; "
         f"penalties {rep['penalties']}", ""]
    if not rep["validation"]:
        L.append("No blind homes yet.")
        return "\n".join(L) + "\n"
    L.append("BLIND median absolute % error (95% bootstrap interval; paired diff vs current [CI]; vs re-levelled [CI])")
    for row in rep["validation"]:
        L.append(f"  {row['group']}  n={row['n']}")
        for m, v in row["methods"].items():
            L.append(f"    {METHOD_NAMES[m]:<45} {v['mdape']:5.1f}  [{v['lo']:.1f}, {v['hi']:.1f}]   "
                     f"vs current {v['vsCurrent'][0]:+.1f} [{v['vsCurrent'][1]:+.1f}, {v['vsCurrent'][2]:+.1f}]   "
                     f"vs re-levelled {v['vsRecal'][0]:+.1f} [{v['vsRecal'][1]:+.1f}, {v['vsRecal'][2]:+.1f}]")
    L.append("")
    L.append("VERDICTS (pre-registered rules above)")
    for mix in ("All (sample mix)", "All (frame mix, weighted)"):
        tag = "decisive" if "sample" in mix else "secondary"
        for k, v in rep["verdicts"].get(mix, {}).items():
            d = v["diff"]
            L.append(f"  {k} [{mix}, {tag}]  diff {d[0]:+.1f} [{d[1]:+.1f}, {d[2]:+.1f}]  -> {v['verdict']}")
    if "P5" in rep["verdicts"]:
        d = rep["verdicts"]["P5"]["diff"]
        L.append(f"  P5 [split vs unsplit, sample mix]  diff {d[0]:+.1f} [{d[1]:+.1f}, {d[2]:+.1f}]  -> {rep['verdicts']['P5']['verdict']}")
    for m, title in (("photo", "REPLICATION (R1) of findings clear in the fit"), ("photo_split", "REPLICATION, other-damage sub-groups model")):
        r = rep["replication"][m]
        L.append("")
        L.append(f"{title}: {r['agree']} of {r['tested']} checked agree in sign (binomial p {r['binomialP']}) -> {r['verdict']}")
        for c in r["checks"]:
            head = f"  {c['label']:<34} fit {c['fitPct']:+6.1f} [{c['fitLo']:+.1f}, {c['fitHi']:+.1f}]  blind n {c['blindN']:>3}"
            if "signAgrees" in c:
                head += (f"  blind {c['blindPct']:+6.1f} [{c['blindLo']:+.1f}, {c['blindHi']:+.1f}]  sign {'same' if c['signAgrees'] else 'OPPOSITE'}"
                         f"  inside fit interval {'yes' if c['insideFitInterval'] else 'no'}"
                         f"  {'REPLICATED' if c['replicated'] else 'CONTRADICTED' if c['contradicted'] else 'inconclusive'}"
                         f"  power ~{c['power']:.0%}")
            else:
                head += "  too few blind homes to check"
            L.append(head + ("" if c["inFrozenFile"] else "  (not clear in the frozen-572 file)"))
    L.append("")
    L.append("Power: chance a blind refit of this size would show the fitted effect as clear, if the fitted effect were "
             "the truth (normal approximation from the blind bootstrap spread). The blind refit uses the fitting homes' "
             "penalty, which shrinks a small blind sample's estimates towards zero, so sign checks are the robust part.")
    return "\n".join(L) + "\n"


# ---------------------------------------------------------------------------- after the blind test
#
# Two follow-ups, neither of which fits anything on the blind homes:
#   1. the condition-score model exactly as P3 tested it (fitted on the frozen homes, level and log-estimate slope
#      included), turned into an adjustment the listing cards can apply. The score's relative effect alone (centred on
#      the fitting homes' mean score, level left out) was scored first and made the blind homes' error worse
#      (``relativeOnly`` in the report), because the score's coefficient is net of the slope fitted beside it; the
#      card therefore uses the whole tested model, the one P3 passed. Both are scored on the blind homes with frozen
#      coefficients (no refit); neither scoring was pre-registered beyond P3 and the table's "vs current" column.
#   2. each finding's sign in the fitting homes' fit and in the blind homes' own refit (R1's two fits, every column),
#      for the site's display rule (publishable_checked).

FOLLOWUP_OUT = "/home/node/.devstate/realist-training/analysis/followup"
BLIND_LIST = os.path.join(BLIND_OUT, "homes.csv")
SCORE_MIN_USEFUL = 6          # listing_analysis.COVERAGE_THIN_PHOTOS: fewer useful photos than this is "thin"


def score_x(score):
    """The score column of the score model (Layout.row): (score - 60) / 10."""
    return (score - 60) / 10


def condition_adjustment(train, seed):
    """The P3 model refitted exactly as fit_fixed fits it: log(sale / estimate) = b0 + b1 x (log estimate - centre)
    + b2 x (score - 60) / 10. Returns its coefficients, the sampling-weighted mean score of the trimmed fitting homes,
    and the score and log-estimate ranges among them (what the fit saw)."""
    lay = Layout(train, "score")
    lam = choose_lambda(lay, train, seed)
    tr = trimmed(train)
    beta, c = fit_model(lay, tr, lam)
    scored = [h for h in tr if isinstance(h.get("conditionScore"), (int, float))]
    wsum = sum(h["_w"] for h in scored)
    mean = sum(h["_w"] * h["conditionScore"] for h in scored) / wsum
    return {"lambda": lam, "beta": beta, "centre": c, "perTenLog": beta[2], "meanScore": mean,
            "range": [min(h["conditionScore"] for h in scored), max(h["conditionScore"] for h in scored)],
            "logEstimateRange": [min(h["_logest"] for h in scored), max(h["_logest"] for h in scored)],
            "n": len(tr), "nScored": len(scored), "layout": lay}


def useful_photos(home):
    """Useful photos of a sold home's tagged set, as listing_analysis.coverage counts them."""
    from engine.listing_analysis import NOT_EVIDENCE
    return sum(1 for p in (home.get("tags") or {}).get("photos") or []
               if p.get("room") not in NOT_EVIDENCE and p.get("quality") != "not_loaded")


def refused(adj, home):
    """Why the card would give this home no adjusted figure, or None (same rules as engine/photo_condition.py)."""
    s = home.get("conditionScore")
    if not isinstance(s, (int, float)):
        return "noScore"
    if useful_photos(home) < SCORE_MIN_USEFUL:
        return "fewPhotos"
    lo, hi = adj["logEstimateRange"]
    if not adj["range"][0] <= s <= adj["range"][1] or not lo <= home["_logest"] <= hi:
        return "outside"
    return None


def adjusted_log(adj, home, relative_only=False):
    """Log adjustment for one home under the card's rules (the whole P3 model), or None when the card refuses it.
    ``relative_only``: the score's effect around the mean score alone, no level or slope (scored, not used)."""
    if refused(adj, home):
        return None
    b0, b1, b2 = adj["beta"]
    s = home["conditionScore"]
    if relative_only:
        return b2 * (s - adj["meanScore"]) / 10
    return b0 + b1 * (home["_logest"] - adj["centre"]) + b2 * score_x(s)


def run_followup(results_dir, store_dir, out_dir, train_list=FROZEN_LIST, blind_list=BLIND_LIST, seed=20261126,
                 boot=1000, eff_boot=300, weighting="frame", log=print, reuse_signs=False):
    t0 = time.time()
    train_ids, blind_ids = read_list(train_list), read_list(blind_list)
    homes, bad = load_results(results_dir)
    homes = [h for h in homes if h.get("home") in train_ids | blind_ids]       # the blind run's homes, no later ones
    log(f"  {len(homes)} homes of the blind test read ({len(train_ids)} fitting, {len(blind_ids)} blind listed)")
    est, info, _ = estimates(store_dir, homes, log)
    rates = match_rates(str(Path(results_dir).parent))
    attempts, frame_counts = attempts_by_band(rates), info["frameBands"]["counts"]
    train, _ = prepare([h for h in homes if h.get("home") in train_ids], est, frame_counts, weighting, attempts)
    blind, _ = prepare([h for h in homes if h.get("home") in blind_ids], est, frame_counts, weighting, attempts)
    _, rule = robust_keep([h["_r"] for h in train])

    # 1. the P3 model, checked against the blind run's own predictions
    adj = condition_adjustment(train, seed)
    lay = adj.pop("layout")
    pred_score = [h["_logest"] + predict_r(lay, adj["beta"], adj["centre"], h) for h in blind]
    with open(blind_list, newline="", encoding="utf-8") as f:
        old = {r["home"]: float(r["pred_score"]) for r in csv.DictReader(f)}
    worst = max(abs(math.exp(p) - old[h["home"]]) for p, h in zip(pred_score, blind))
    log(f"  P3 model refitted: penalty {adj['lambda']}, {adj['perTenLog']:+.4f} log per 10 points; largest gap to the "
        f"blind run's predictions ${worst:,.0f}")
    logs = [adjusted_log(adj, h) for h in blind]
    rel = [adjusted_log(adj, h, relative_only=True) for h in blind]
    preds = {"current": [h["_logest"] for h in blind],
             "card": [h["_logest"] + (x or 0.0) for h, x in zip(blind, logs)],
             "relativeOnly": [h["_logest"] + (x or 0.0) for h, x in zip(blind, rel)], "score": pred_score}
    used = [i for i, x in enumerate(logs) if x is not None]
    sub = [blind[i] for i in used]
    sub_preds = {m: [v[i] for i in used] for m, v in preds.items()}
    level = lambda v, hs: round(mdape([p - h["_y"] for p, h in zip(v, hs)]), 1)
    wlevel = lambda v, hs: round(mdape([p - h["_y"] for p, h in zip(v, hs)], [h["_w"] for h in hs]), 1)
    evaluation = {
        "all": {"n": len(blind), **{m: level(v, blind) for m, v in preds.items()},
                "cardVsCurrent": paired_diff(blind, preds, "card", "current", boot, seed)["diff"],
                "relativeOnlyVsCurrent": paired_diff(blind, preds, "relativeOnly", "current", boot, seed)["diff"]},
        "adjusted": {"n": len(sub), **{m: level(v, sub) for m, v in sub_preds.items()},
                     "weighted": {m: wlevel(v, sub) for m, v in sub_preds.items()},
                     "cardVsCurrent": paired_diff(sub, sub_preds, "card", "current", boot, seed)["diff"],
                     "relativeOnlyVsCurrent": paired_diff(sub, sub_preds, "relativeOnly", "current", boot, seed)["diff"]},
        "byBand": {},
        "refused": dict(Counter(refused(adj, h) for h in blind if refused(adj, h))),
        "spreadPct": [round(pct(min(logs[i] for i in used)), 1), round(pct(max(logs[i] for i in used)), 1)],
        "quartilesPct": [round(pct(percentile(sorted(logs[i] for i in used), q)), 1) for q in (0.25, 0.5, 0.75)],
    }
    for b in BANDS:
        ix = [i for i in used if blind[i]["_band"] == b]
        if ix:
            evaluation["byBand"][b] = {"n": len(ix), **{m: round(mdape([v[i] - blind[i]["_y"] for i in ix]), 1)
                                                         for m, v in preds.items()}}

    # 2. every finding's size and 95% range in the fitting homes' fit and in the blind homes' own refit (as R1, all
    #    columns). The blind refit keeps the fitting homes' penalty, trimming rule, centre and reference levels, as R1
    #    pre-registered: its penalty is never chosen on the blind homes (a choice there would move which ranges
    #    exclude zero; see analysis/check-rules/report.txt).
    signs = {}
    prior = os.path.join(out_dir, "followup.json")
    if reuse_signs and os.path.exists(prior):      # same homes, same seed: the signs do not change; skip the refits
        with open(prior, encoding="utf-8") as f:
            signs = json.load(f)["signs"]
    for m in ("photo", "photo_split") if not signs else ():
        layp = Layout(train, m)
        lam = choose_lambda(Layout(train, "photo"), train, seed)       # the split fit takes the photo model's penalty
        _, c = fit_model(layp, trimmed(train), lam)
        ref = effects(train, layp, lam, eff_boot, seed)
        be = effects(blind, layp, lam, eff_boot, seed, rule=rule, centre=c, refs=ref["refs"])
        by = {x["name"]: x for x in be["rows"]}
        signs[m] = {x["name"]: {"fit": x.get("shrunkPct"), "fitLo": x.get("lo"), "fitHi": x.get("hi"),
                                "blind": (by.get(x["name"]) or {}).get("shrunkPct"),
                                "blindLo": (by.get(x["name"]) or {}).get("lo"),
                                "blindHi": (by.get(x["name"]) or {}).get("hi"),
                                "blindExcludesZero": bool((by.get(x["name"]) or {}).get("excludesZero")),
                                "blindN": (by.get(x["name"]) or {}).get("n")}
                    for x in ref["rows"] if not x.get("reference") and x.get("shrunkPct") is not None}
    rep = {"ranAt": time.strftime("%Y-%m-%d %H:%M"), "seed": seed, "boot": boot, "fitting": len(train),
           "blind": len(blind), "condition": {**adj, "worstGapToBlindRun": round(worst, 2)},
           "conditionBlind": evaluation, "signs": signs}
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "followup.json"), "w", encoding="utf-8") as f:
        json.dump(rep, f, indent=1)
    log(f"  done in {time.time() - t0:.0f}s; written to {out_dir}")
    return rep


def same_sign(a, b):
    return a is not None and b is not None and a != 0 and b != 0 and (a > 0) == (b > 0)


STATUS_ORDER = {"clear": 0, "unconfirmed": 1, "unclear": 2}
HEADLINE_FLOOR = 100_000     # the headline is also given without the blind homes that sold under this


def finding_status(pooled_row, sign):
    """The site's rule, the same for every finding and part:
    ``clear``        survives Benjamini-Hochberg 5% in the pooled fit AND its 95% range in the blind homes' own refit
                     (``sign``: followup signs, the fitting homes' penalty) excludes zero, pointing the same way;
    ``unconfirmed``  survives the pooled correction, but the unseen homes alone do not bear it out;
    ``unclear``      does not survive the pooled correction."""
    if not survives(pooled_row):
        return "unclear"
    if "blindExcludesZero" not in sign and sign.get("blind") is not None:
        raise ValueError("follow-up signs carry no blind ranges: rerun tools/photo_effects.py --followup")
    ok = bool(sign.get("blindExcludesZero")) and same_sign(pooled_row.get("shrunkPct"), sign.get("blind"))
    return "clear" if ok else "unconfirmed"


def headline(rows, boot=1000, seed=20261126, floor=HEADLINE_FLOOR):
    """Typical error on the blind homes (blind/homes.csv rows): re-levelled and photo-adjusted, for all of them and
    without those sold under ``floor``, with the paired difference (photo minus re-levelled) and its 95% range by the
    blind test's own procedure (score_table, same draws and seed as P1)."""
    def one(rs):
        hs = [{"_y": math.log(float(r["salePrice"])), "_band": r["band"], "_w": float(r["weight"])} for r in rs]
        preds = {m: [math.log(float(r[f"pred_{m}"])) for r in rs] for m in ("current", "recalibrated", "photo")}
        row = next(v for v in score_table(hs, preds, boot, seed) if v["group"] == "All (sample mix)")["methods"]
        return {"homes": len(rs), "levelled": row["recalibrated"]["mdape"], "after": row["photo"]["mdape"],
                "diff": row["photo"]["vsRecal"]}
    return {"all": one(rows), "over": one([r for r in rows if float(r["salePrice"]) >= floor]), "floor": floor}


def publishable_checked(pooled, blind, followup, blind_rows=None):
    """The site's aggregate after the blind test: shown sizes and ranges from the fit on all homes (``pooled``), the
    headline error from the blind homes (fitted on the frozen homes, never on them), and per finding and part a
    ``status`` (finding_status) with ``clear`` = status is clear, plus ``unseen``: its size and range on the unseen
    homes alone. ``blind_rows`` (blind/homes.csv): the headline also without the cheapest unseen homes."""
    agg = publishable(pooled)
    by = {}
    for key, mode in (("effects", "photo"), ("effectsSplit", "photo_split")):
        for r in (pooled.get(key) or {}).get("rows") or []:
            s = followup["signs"][mode].get(r["name"]) or {}
            label = (DAMAGE_LABELS.get(r["name"].split(":", 1)[1], "Anything else") if ":" in r["name"]
                     else plain_label(r["name"]))
            if mode == "photo" or ":" in r["name"]:
                unseen = ({"pct": s["blind"], "lo": s.get("blindLo"), "hi": s.get("blindHi"), "n": s.get("blindN")}
                          if s.get("blind") is not None else None)
                by[(mode, label)] = (finding_status(r, s), unseen)
    key = lambda e: (STATUS_ORDER[e["status"]], -abs(e["pct"]))

    def mark(e, mode):
        e["status"], unseen = by.get((mode, e["label"]), ("unclear", None))
        e["clear"] = e["status"] == "clear"
        if unseen:
            e["unseen"] = unseen
    for e in agg["effects"]:
        mark(e, "photo")
        for p in e.get("parts") or []:
            mark(p, "photo_split")
        if e.get("parts"):
            e["parts"].sort(key=key)
    agg["effects"].sort(key=key)
    overall = next(v for v in blind["validation"] if v["group"] == "All (sample mix)")["methods"]
    agg["error"] = {"before": overall["current"]["mdape"], "levelled": overall["recalibrated"]["mdape"],
                    "after": overall["photo"]["mdape"], "score": overall["score"]["mdape"]}
    if blind_rows:
        h = headline(blind_rows, blind.get("boot", 1000), blind.get("seed", 20261126))
        agg["error"]["diff"] = h["all"]["diff"]
        agg["error"]["over"] = {"floor": h["floor"], **h["over"]}
    agg.update(fitted=blind["fitting"], tested=blind["blind"])      # error measured on the tested (unseen) homes
    return agg


def publish_checked(pooled_dir, path, blind_dir=BLIND_OUT, followup_dir=FOLLOWUP_OUT):
    load = lambda d, n: json.load(open(os.path.join(d, n), encoding="utf-8"))
    with open(os.path.join(blind_dir, "homes.csv"), newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    agg = publishable_checked(load(pooled_dir, "photo_effects.json"), load(blind_dir, "blind.json"),
                              load(followup_dir, "followup.json"), rows)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(agg, f, indent=1)
        f.write("\n")
    return agg


def publishable_condition(followup):
    """The listing cards' condition-score adjustment as aggregates only (engine/photo_condition.py reads it)."""
    c, ev = followup["condition"], followup["conditionBlind"]
    from engine.listing_analysis import CONDITION_BASE
    b0, b1, b2 = c["beta"]
    at = lambda score, logest: round(pct(b0 + b1 * (logest - c["centre"]) + b2 * score_x(score)), 1)
    return {"city": CITY, "ranAt": followup["ranAt"][:10], "fitted": followup["fitting"], "tested": followup["blind"],
            "score": "engine/listing_analysis.condition_score(tags): no coverage cap, no facts, every defect",
            "model": "log(price / estimate) = intercept + slope x (log estimate - centre) + perTen x (score - 60) / 10",
            "intercept": round(b0, 6), "slope": round(b1, 6), "centre": round(c["centre"], 6),
            "perTenLog": round(b2, 6), "range": c["range"],
            "logEstimateRange": [round(c["logEstimateRange"][0], 4), round(c["logEstimateRange"][1], 4)],
            "minUsefulPhotos": SCORE_MIN_USEFUL,
            # % change at a few estimates, for a condition with no findings (its base score)
            "levels": {f"{round(math.exp(L) / 1000)}k": {k: at(v, L) for k, v in CONDITION_BASE.items()}
                       for L in (math.log(150_000), c["centre"], math.log(400_000))},
            "blind": {"homes": ev["adjusted"]["n"], "current": ev["adjusted"]["current"], "adjusted": ev["adjusted"]["card"],
                      "diff": ev["adjusted"]["cardVsCurrent"]}}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--results", default=DEFAULT_RESULTS, help="the tagger's results folder (private)")
    ap.add_argument("--store", default=str(ROOT / "store"), help="harvest store folder")
    ap.add_argument("--out", default=None, help="where to write the analysis (outside the repository; default "
                    f"{DEFAULT_OUT}, or {BLIND_OUT} with --blind)")
    ap.add_argument("--folds", type=int, default=10)
    ap.add_argument("--seed", type=int, default=20261126)
    ap.add_argument("--boot", type=int, default=1000, help="bootstrap draws for the error intervals")
    ap.add_argument("--effect-boot", type=int, default=300, help="bootstrap refits for the effect intervals")
    ap.add_argument("--weights", choices=("frame", "listed", "none"), default="frame",
                    help="sampling weights: mix of all recorded sales (frame), of homes with a findable listing "
                         "(listed), or none")
    ap.add_argument("--only", metavar="CSV", help="analyse only the homes of this homes.csv (e.g. frozen-572/homes.csv)")
    ap.add_argument("--sims", type=int, default=40, help="samples for the selection check (0 = skip)")
    ap.add_argument("--blind", action="store_true",
                    help="fit only on the homes of --train-list and score every other tagged home (pre-registered)")
    ap.add_argument("--train-list", default=FROZEN_LIST, help="homes.csv of the fitting homes for --blind")
    ap.add_argument("--publish", metavar="PATH",
                    help="write the site's aggregate file from the report already in --out (no refit) and stop")
    ap.add_argument("--followup", action="store_true",
                    help=f"after the blind test: the P3 condition-score adjustment and every finding's sign in both "
                         f"samples (no fit on the blind homes); written to --out (default {FOLLOWUP_OUT})")
    ap.add_argument("--reuse-signs", action="store_true", help="--followup: keep the signs of the previous follow-up")
    ap.add_argument("--publish-checked", metavar="PATH",
                    help="write the site's aggregate from the fit on all homes in --out, the blind test and the "
                         "follow-up (no refit) and stop")
    ap.add_argument("--publish-condition", metavar="PATH",
                    help="write the listing cards' condition adjustment from the follow-up in --out and stop")
    a = ap.parse_args(argv)
    out = Path(a.out or (BLIND_OUT if a.blind else FOLLOWUP_OUT if a.followup or a.publish_condition
                         else DEFAULT_OUT)).resolve()
    if a.publish_checked:
        agg = publish_checked(str(out), a.publish_checked)
        st = Counter(e["status"] for e in agg["effects"])
        print(f"  {len(agg['effects'])} effects ({st['clear']} clear, {st['unconfirmed']} not confirmed on the unseen "
              f"homes) written to {a.publish_checked}; error {json.dumps(agg['error'])}")
        return
    if a.publish_condition:
        with open(out / "followup.json", encoding="utf-8") as f:
            agg = publishable_condition(json.load(f))
        with open(a.publish_condition, "w", encoding="utf-8") as f:
            json.dump(agg, f, indent=1)
            f.write("\n")
        print(json.dumps(agg, indent=1))
        return
    if a.followup:
        if ROOT in out.parents or out == ROOT:
            raise SystemExit("--out must be outside the repository")
        rep = run_followup(a.results, a.store, str(out), a.train_list, seed=a.seed, boot=a.boot, eff_boot=a.effect_boot,
                           weighting=a.weights, reuse_signs=a.reuse_signs)
        print(json.dumps({k: rep[k] for k in ("condition", "conditionBlind")}, indent=1))
        return
    if a.publish:
        agg = publish(str(out), a.publish)
        print(f"  {len(agg['effects'])} effects ({sum(e['clear'] for e in agg['effects'])} clear) written to {a.publish}")
        return
    if ROOT in out.parents or out == ROOT:
        raise SystemExit("--out must be outside the repository")
    if a.blind:
        _, text = run_blind(a.results, a.store, str(out), a.train_list, a.seed, a.boot, a.effect_boot, a.weights)
    else:
        only = read_list(a.only) if a.only else None
        _, text = run(a.results, a.store, str(out), a.folds, a.seed, a.boot, a.effect_boot, weighting=a.weights,
                      only=only, sims=a.sims)
    print(text)


if __name__ == "__main__":
    main()
