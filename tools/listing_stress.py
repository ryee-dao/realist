#!/usr/bin/env python3
"""Stress test of what the New listings page says about each home: the estimate, its range, "% under / over",
the +/- factors, the "Most under estimate" sort, and their NYC / Chicago stand-ins.

    python3 tools/listing_stress.py                      # everything (Philadelphia model parts take ~2 minutes)
    python3 tools/listing_stress.py --skip-other-cities  # Philadelphia only

Audit only. Reads the harvest store (same loading as engine/analytics.py + engine/model.py), the built site data under
web/public/data, and the private sold-home training set (tagger results: listPrice, salePrice, photo tags). Writes
only to --out (default /home/node/.devstate/realist-training/analysis/listings): listing_stress.json and
listing_stress.txt. Neither holds an address, URL or description. Standard library only.

What the estimate shown on a listing is (engine/listing_cards.py)
    "features + neighbourhood + sale quarter" fitted on every modelled sale but those followed by a resale within
    three years (engine/model.py clean_fit); a listing is priced from today's property
    record with the average quarter effect of the last two complete quarters (no growth assumed after them). The
    "Usually within +-X%" and the low-high range use the published backtest's typical error for the price band of the
    ESTIMATE, from a table whose bands are ranges of SALE price, quarter-aligned (test-period level removed).

How it is tested here (the user's view, no test-period information)
    For each quarter end C (CUTS), fit on sales dated <= C only, take the average effect of the last two quarters
    <= C, and price every sale in the 6 months after C from its record. The shown error and range are then applied
    exactly as listing_cards.py applies them (nice() rounding, band_error() lookup in the published predictor).

Choice / confirmation split (fixed before any number was looked at)
    CHOICE_CUTS (sales Jul 2025 - Mar 2026) are the only data used to choose an honest range or a withholding rule;
    CONFIRM_CUT (sales Apr - Oct 2026) is scored once with those rules frozen. The choice code never reads it.

The "below estimate" question (sold homes with both list and sale price)
    Each tagged sold home is priced as the site would have priced it on its list date: fit through the latest quarter
    end at least LAG_MONTHS before the list month (the site's "complete months" currently lag ~4 months), level of
    the last two quarters of that fit. Then: when the asking price was X% under that estimate, did the home sell above
    its asking price, near the estimate, or at/below asking? And did it have problems the record does not show?
"""
import argparse
import bisect
import datetime as dt
import glob
import json
import math
import os
import random
import statistics
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for p in (str(ROOT), str(ROOT / "tools")):
    if p not in sys.path:
        sys.path.insert(0, p)

from engine import model as M  # noqa: E402
from engine import listing_cards as LC  # noqa: E402

OUT = "/home/node/.devstate/realist-training/analysis/listings"
RESULTS = "/home/node/.devstate/realist-training/results"
DATA = ROOT / "web" / "public" / "data"
CUTS = ["2024-12-31", "2025-03-31", "2025-06-30", "2025-09-30", "2025-12-31", "2026-03-31"]
CHOICE_CUTS = ["2025-06-30", "2025-09-30"]
CONFIRM_CUT = "2026-03-31"
HORIZON_MONTHS = 6
LAG_MONTHS = 4
LEVEL_N = 2
GAP_BINS = [(-1e9, -20, "20%+ under"), (-20, -10, "10-20% under"), (-10, -5, "5-10% under"), (-5, 5, "within 5%"),
            (5, 10, "5-10% over"), (10, 20, "10-20% over"), (20, 1e9, "20%+ over")]
EST_BANDS = M.PRICE_BANDS
BAD_CONDITION = {"needs_repair", "distressed"}
BAD_SIGNALS = {"as_is", "needs_work", "investor_special", "disclosed_damage", "cash_only", "distressed_sale",
               "no_repairs_or_inspections", "financing_limited"}


# ---- small pure helpers (tools/tests/test_listing_stress.py) -----------------------------------------------------

def add_months(date, n):
    y, m = int(date[:4]), int(date[5:7]) - 1 + n
    y, m = y + m // 12, m % 12 + 1
    last = [31, 29 if y % 4 == 0 and (y % 100 or y % 400 == 0) else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][m - 1]
    return f"{y:04d}-{m:02d}-{min(int(date[8:10]), last):02d}"


def cut_for(list_date, cuts=CUTS, lag=LAG_MONTHS):
    """The latest quarter end the site's model could have used on list_date: <= the end of the month `lag` months
    before the list month. None when no cut is early enough."""
    limit = add_months(list_date[:8] + "01", -lag)
    limit = add_months(limit, 1)                       # first day of the month after the last complete month
    ok = [c for c in cuts if c < limit]
    return ok[-1] if ok else None


def gap_bin(pct, bins=GAP_BINS):
    for lo, hi, label in bins:          # upper end inclusive, as the card's "<= -10%" filter
        if lo < pct <= hi:
            return label
    return bins[-1][2]


def quantile(sorted_vals, q):
    if not sorted_vals:
        return None
    pos = q * (len(sorted_vals) - 1)
    lo = int(math.floor(pos))
    hi = min(lo + 1, len(sorted_vals) - 1)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo)


def summary(ratios):
    """ratios: sale / estimate. Typical miss, share within 10/20%, median ratio and the 10-90 / 25-75 spreads."""
    n = len(ratios)
    if not n:
        return {"n": 0}
    s = sorted(ratios)
    ape = sorted(abs(r - 1) for r in s)
    return {"n": n, "mdape": round(quantile(ape, 0.5) * 100, 1),
            "within10": round(sum(1 for a in ape if a <= 0.10) / n * 100, 1),
            "within20": round(sum(1 for a in ape if a <= 0.20) / n * 100, 1),
            "median": round((quantile(s, 0.5) - 1) * 100, 1),
            "p10": round((quantile(s, 0.1) - 1) * 100, 1), "p25": round((quantile(s, 0.25) - 1) * 100, 1),
            "p75": round((quantile(s, 0.75) - 1) * 100, 1), "p90": round((quantile(s, 0.9) - 1) * 100, 1)}


def share(flags):
    flags = list(flags)
    return round(sum(1 for f in flags if f) / len(flags) * 100, 1) if flags else None


def ols_slope(xs, ys):
    n = len(xs)
    if n < 3:
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx if sxx else None


def boot_slope(xs, ys, draws=1000, seed=7):
    rng = random.Random(seed)
    n = len(xs)
    out = []
    for _ in range(draws):
        idx = [rng.randrange(n) for _ in range(n)]
        b = ols_slope([xs[i] for i in idx], [ys[i] for i in idx])
        if b is not None:
            out.append(b)
    out.sort()
    return (round(quantile(out, 0.025), 3), round(quantile(out, 0.975), 3)) if out else (None, None)


def shown(predictor, est_value):
    """What the card shows for a model estimate: rounded value, "+-X%" and the low-high range (listing_cards.py)."""
    value = LC.nice(est_value)
    err, band = LC.band_error(predictor, "model", value)
    k = 1 + err / 100 if err is not None else None
    return {"value": value, "err": err, "band": band,
            "low": LC.nice(value / k) if k else None, "high": LC.nice(value * k) if k else None}


def band_label(v):
    for lo, hi, label in EST_BANDS:
        if lo <= v < hi:
            return label
    return EST_BANDS[-1][2]


# ---- the model, fitted as of a date ----------------------------------------------------------------------------

def fit_as_of(data, cut, log):
    train = [r for r in data["records"] if r["date"] <= cut]
    t0 = time.time()
    # the engine's own fit: each sale followed by a resale within three years (up to the cut) left out
    base, _, _ = M.clean_fit(data["cfg"]["spec"], train, until=cut)
    te = M.time_effects(base)
    qs = base["design"].periods[-LEVEL_N:]
    level = sum(te[q] for q in qs) / len(qs)
    by_area = defaultdict(list)
    for r in train:
        by_area[r["area"]].append(r["date"])
    log(f"  fit through {cut}: {len(train):,} sales, level {qs}, {time.time() - t0:.0f}s")
    return {"cut": cut, "model": base, "level": level, "levelQuarters": qs, "areaDates": by_area}


def price_with(fitted, recs):
    return [math.exp(p) for p in M.predict(fitted["model"], recs, period_effect=fitted["level"])]


def area_volume(fitted, area, cut):
    dates = fitted["areaDates"].get(area) or []
    year_ago = add_months(cut, -12)
    recent = sum(1 for d in dates if d > year_ago)
    last = max(dates) if dates else None
    return len(dates), recent, last


def volume_label(total, recent):
    if total < M.MIN_AREA:
        return "area pooled (<30 sales ever)"
    return "under 30 sales last yr" if recent < 30 else "30-99 last yr" if recent < 100 else "100+ last yr"


def test_rows(data, fitted, predictor):
    """Every sale in the HORIZON after the cut, priced the way a listing is priced, with what the card would show."""
    cut = fitted["cut"]
    end = add_months(cut, HORIZON_MONTHS)
    test = [r for r in data["records"] if cut < r["date"] <= end]
    preds = price_with(fitted, test)
    train_parcels = {r["parcel"] for r in data["records"] if r["date"] <= cut and r["parcel"]}
    out = []
    for r, est in zip(test, preds):
        s = shown(predictor, est)
        total, recent, _ = area_volume(fitted, r["area"], cut)
        f = r["f"]
        missing = [k for k in ("Floor area", "Interior condition", "Exterior condition", "Age at sale", "Bedrooms")
                   if f.get(k) is None]
        out.append({"cut": cut, "date": r["date"], "price": r["price"], "est": est, "shown": s["value"],
                    "err": s["err"], "low": s["low"], "high": s["high"], "type": r["type"],
                    "estBand": band_label(s["value"]), "volume": volume_label(total, recent),
                    "missing": missing, "interior": f.get("Interior condition"),
                    "repeat": r["parcel"] in train_parcels, "sqft": r.get("sqft"), "area": r["area"]})
    return out


def accuracy_block(rows):
    """Errors as a visitor meets them, on the homes that would get a number (asking > 2x estimate is withheld; the
    sale price stands in for the asking price, which the training set shows is within ~3% of it for half of homes)."""
    shown_rows = [x for x in rows if x["price"] <= LC.ATYPICAL_RATIO * x["shown"]]
    ratio = lambda x: x["price"] / x["shown"]
    res = {"all": summary([ratio(x) for x in rows]), "shownOnly": summary([ratio(x) for x in shown_rows]),
           "withheldShare": round((1 - len(shown_rows) / len(rows)) * 100, 1) if rows else None}
    res["inShownRange"] = share(x["low"] <= x["price"] <= x["high"] for x in shown_rows if x["low"])
    res["withinShownError"] = share(abs(ratio(x) - 1) * 100 <= x["err"] for x in shown_rows if x["err"] is not None)
    # if every seller asked exactly what the home later sold for, how often would the card still cry "under"?
    vs = [(x["price"] / x["shown"] - 1) * 100 for x in shown_rows]
    res["fairAskFlagged"] = {"under10": share(v <= -10 for v in vs), "under20": share(v <= -20 for v in vs),
                             "over10": share(v >= 10 for v in vs), "colourWithin": res["withinShownError"]}
    groups = {
        "estimate band": lambda x: x["estBand"], "home type": lambda x: x["type"], "area sales": lambda x: x["volume"],
        "record": lambda x: ("floor area missing" if "Floor area" in x["missing"] else
                             "condition missing" if "Interior condition" in x["missing"] else
                             "other field missing" if x["missing"] else "complete"),
        "interior condition (record)": lambda x: x["interior"] or "Not recorded",
        "earlier sale of same home in data": lambda x: "yes" if x["repeat"] else "no",
    }
    res["by"] = {}
    for name, fn in groups.items():
        g = defaultdict(list)
        for x in shown_rows:
            g[fn(x)].append(x)
        order = [b[2] for b in EST_BANDS] if name == "estimate band" else sorted(g, key=lambda k: -len(g[k]))
        res["by"][name] = [{"label": k, **summary([ratio(x) for x in g[k]]),
                            "inShownRange": share(x["low"] <= x["price"] <= x["high"] for x in g[k] if x["low"]),
                            "shownErr": statistics.median([x["err"] for x in g[k] if x["err"] is not None] or [0])}
                           for k in order if g.get(k)]
    return res


def honest_ranges(choice_rows):
    """From the CHOICE rows only: per estimate band, the sale/estimate ratios that hold the middle 50% and 80%."""
    g = defaultdict(list)
    for x in choice_rows:
        if x["price"] <= LC.ATYPICAL_RATIO * x["shown"]:
            g[x["estBand"]].append(x["price"] / x["shown"])
    out = {}
    for band, v in g.items():
        v.sort()
        out[band] = {"n": len(v), "q10": quantile(v, 0.1), "q25": quantile(v, 0.25), "q50": quantile(v, 0.5),
                     "q75": quantile(v, 0.75), "q90": quantile(v, 0.9)}
    return out


def confirm_ranges(ranges, rows):
    """The frozen choice-set ranges applied to the confirmation rows: share of sales inside each."""
    g = defaultdict(list)
    for x in rows:
        if x["price"] <= LC.ATYPICAL_RATIO * x["shown"]:
            g[x["estBand"]].append(x["price"] / x["shown"])
    out = []
    for band in [b[2] for b in EST_BANDS]:
        r, v = ranges.get(band), g.get(band)
        if not r or not v:
            continue
        out.append({"band": band, "n": len(v),
                    "range50": [round((r["q25"] - 1) * 100), round((r["q75"] - 1) * 100)],
                    "in50": share(r["q25"] <= z <= r["q75"] for z in v),
                    "range80": [round((r["q10"] - 1) * 100), round((r["q90"] - 1) * 100)],
                    "in80": share(r["q10"] <= z <= r["q90"] for z in v),
                    "middle": round((r["q50"] - 1) * 100), "confirmMiddle": round((quantile(sorted(v), 0.5) - 1) * 100)})
    return out


# ---- $/sq ft against size ----------------------------------------------------------------------------------------

def ppsf_size_check(data, cut, rows):
    """The card's "$/sq ft N% under sold homes here" item and the ppsf estimate assume price grows in step with floor
    area. On later sales: share given the "+ $/sq ft under" item by size against the area's typical size, and the
    model's miss for the same homes (did they really sell cheap?)."""
    year_ago = add_months(cut, -12)
    by_area = defaultdict(list)
    for r in data["records"]:
        if year_ago < r["date"] <= cut and r.get("sqft"):
            by_area[r["area"]].append((r["price"] / r["sqft"], r["sqft"]))
    med = {a: (statistics.median(p for p, _ in v), statistics.median(s for _, s in v)) for a, v in by_area.items() if len(v) >= 10}
    g = defaultdict(list)
    for x in rows:
        if not x["sqft"] or x["area"] not in med:
            continue
        ppsf, size = med[x["area"]]
        rel = x["sqft"] / size
        label = "under 0.75x area's typical size" if rel < 0.75 else "0.75-1.33x" if rel <= 4 / 3 else "over 1.33x"
        vs = x["price"] / x["sqft"] / ppsf - 1
        g[label].append({"plus": vs <= -0.10, "minus": vs >= 0.10, "ppsfRatio": x["price"] / (ppsf * x["sqft"]),
                         "modelRatio": x["price"] / x["shown"]})
    return [{"size": k, "n": len(v), "plusItem": share(z["plus"] for z in v), "minusItem": share(z["minus"] for z in v),
             "ppsfEstimate": summary([z["ppsfRatio"] for z in v]), "modelEstimate": summary([z["modelRatio"] for z in v])}
            for k, v in sorted(g.items())]


# ---- the "below estimate" question ---------------------------------------------------------------------------------

def load_results(path):
    homes = []
    bad = 0
    for f in sorted(glob.glob(os.path.join(path, "*.json"))):
        try:
            d = json.loads(Path(f).read_text())
        except (OSError, ValueError):
            bad += 1
            continue
        if isinstance(d, dict) and d.get("listPrice") and d.get("salePrice") and d.get("listDate") and d.get("saleId"):
            homes.append(d)
    return homes, bad


def deal_rows(data, fits, homes, predictor):
    by_id = {r["id"]: r for r in data["records"]}
    out, skipped = [], Counter()
    for h in homes:
        r = by_id.get(h["saleId"])
        if r is None:
            skipped["no modelled sale"] += 1
            continue
        cut = cut_for(h["listDate"])
        if cut is None or cut not in fits:
            skipped["list date too early"] += 1
            continue
        est = price_with(fits[cut], [r])[0]
        s = shown(predictor, est)
        tags = h.get("tags") or {}
        cond = (tags.get("condition") or {}).get("value")
        defects = (h.get("defectCounts") or {}).get("verified") or 0
        sig = set((h.get("signals") or {}).keys())
        lp, sp = h["listPrice"], h["salePrice"]
        out.append({"cut": cut, "list": lp, "sale": sp, "est": s["value"], "err": s["err"],
                    "gap": (lp / s["value"] - 1) * 100, "saleVsList": (sp / lp - 1) * 100,
                    "saleVsEst": (sp / s["value"] - 1) * 100, "condition": cond, "defects": defects,
                    "badSignal": bool(sig & BAD_SIGNALS), "renovated": bool(sig & {"renovated", "new_construction"}),
                    "score": h.get("conditionScore"), "saleBand": band_label(sp), "estBand": band_label(s["value"]),
                    "withheld": lp > LC.ATYPICAL_RATIO * s["value"], "interior": r["f"].get("Interior condition")})
    return out, dict(skipped)


def deal_block(rows, ranges=None):
    def stats(v):
        if not v:
            return {"n": 0}
        return {"n": len(v),
                "soldAboveAsk": share(x["saleVsList"] > 0.5 for x in v),
                "soldAtOrBelowAsk": share(x["saleVsList"] <= 0.5 for x in v),
                "medianSaleVsAsk": round(statistics.median(x["saleVsList"] for x in v), 1),
                "medianSaleVsEst": round(statistics.median(x["saleVsEst"] for x in v), 1),
                "medianAskVsEst": round(statistics.median(x["gap"] for x in v), 1),
                "soldNearerEstimate": share(abs(x["sale"] - x["est"]) < abs(x["sale"] - x["list"]) for x in v),
                "badConditionPhotos": share(x["condition"] in BAD_CONDITION for x in v),
                "badWordsInAd": share(x["badSignal"] for x in v),
                "eitherProblem": share(x["condition"] in BAD_CONDITION or x["badSignal"] for x in v),
                "renovatedInAd": share(x["renovated"] for x in v),
                "medianConditionScore": statistics.median([x["score"] for x in v if x["score"] is not None] or [0]),
                "medianVerifiedDefects": statistics.median(x["defects"] for x in v)}
    shown_rows = [x for x in rows if not x["withheld"]]
    res = {"n": len(rows), "withheld": len(rows) - len(shown_rows), "all": stats(shown_rows),
           "byGap": [{"gap": label, **stats([x for x in shown_rows if gap_bin(x["gap"]) == label])} for _, _, label in GAP_BINS]}
    for th in (5, 10, 20):
        under = [x for x in shown_rows if x["gap"] <= -th]
        rest = [x for x in shown_rows if x["gap"] > -th]
        res[f"under{th}"] = {"flagged": stats(under), "others": stats(rest)}
    # does the estimate add anything to the asking price? log(sale/list) on log(estimate/list)
    xs = [math.log(x["est"] / x["list"]) for x in shown_rows]
    ys = [math.log(x["sale"] / x["list"]) for x in shown_rows]
    res["slope"] = {"value": round(ols_slope(xs, ys), 3) if len(xs) > 2 else None, "ci95": boot_slope(xs, ys)}
    res["listPriceAsEstimate"] = summary([x["sale"] / x["list"] for x in shown_rows])
    res["siteEstimate"] = summary([x["sale"] / x["est"] for x in shown_rows])
    res["byRecordInterior"] = {k: stats([x for x in shown_rows if (x["interior"] or "Not recorded") == k])
                               for k in sorted({x["interior"] or "Not recorded" for x in shown_rows})}
    if ranges:   # "under" only when the asking price is below the low end of the frozen 8-in-10 range
        low = lambda x: (ranges.get(x["estBand"]) or {}).get("q10")
        below = [x for x in shown_rows if low(x) and x["list"] < low(x) * x["est"]]
        res["belowHonestRange"] = {"flagged": stats(below), "others": stats([x for x in shown_rows if x not in below])}
    res["bySaleBand"] = []
    for band in [b[2] for b in EST_BANDS]:
        v = [x for x in shown_rows if x["estBand"] == band]
        u = [x for x in v if x["gap"] <= -10]
        res["bySaleBand"].append({"estimateBand": band, "n": len(v), "under10": stats(u), "others": stats([x for x in v if x["gap"] > -10])})
    return res


# ---- the live cards --------------------------------------------------------------------------------------------

def rebuild_cards(store_dir, city="philadelphia", log=print):
    """listing_cards.build() as the site runs it (no network), capturing each modelled home's record and features."""
    from engine.store import Store
    captured = {}
    orig_mf, orig_cf = LC.model_features, LC.card_for

    def mf(cfg, sale, record, today):
        f = orig_mf(cfg, sale, record, today)
        captured["last"] = (sale, record, f)
        return f

    def cf(row, ctx):
        captured.pop("last", None)
        c = orig_cf(row, ctx)
        c["_audit"] = {"row": row, "model": captured.get("last")}
        return c

    LC.model_features, LC.card_for = mf, cf
    try:
        doc = LC.build(DATA, city, Store(store_dir), client=None, log=log)
    finally:
        LC.model_features, LC.card_for = orig_mf, orig_cf
    return doc


def bed_level(n):
    if n is None:
        return None
    n = int(n)
    return "5+" if n >= 5 else str(n) if n >= 1 else None


def mismatch_block(doc, published):
    """Listing facts against the city record the estimate is built from, and how far the asking price sits from the
    estimate in each case (asking ~ sale, so this is mostly estimate error)."""
    pub = {c["id"]: c for c in published.get("cards") or []}
    same = sum(1 for c in doc["cards"] if (c.get("estimate") or {}).get("value") == (pub.get(c["id"], {}).get("estimate") or {}).get("value"))
    rows = []
    for c in doc["cards"]:
        e = c.get("estimate")
        m = (c.get("_audit") or {}).get("model")
        if not m or not m[2] or not c.get("price"):
            continue
        f = m[2]
        rec_sqft = math.exp(f["Floor area"]) if f.get("Floor area") is not None else None
        lst = c["facts"]
        flags = []
        if lst.get("sqft") and rec_sqft and abs(math.log(lst["sqft"] / rec_sqft)) > math.log(1.25):
            flags.append("floor area differs >25%")
        if lst.get("beds") is not None and f.get("Bedrooms") and bed_level(lst["beds"]) and bed_level(lst["beds"]) != f["Bedrooms"]:
            flags.append("bedrooms differ")
        if lst.get("homeType") in ("Single family", "Multi-family") and f.get("Home type") and lst["homeType"] != f["Home type"]:
            flags.append("home type differs")
        # what the model would have said (even when the card withholds the number)
        est = LC.model_estimate(published_predictor(), f, c["area"]["key"], c["area"]["name"]) if c.get("area") else None
        if not est:
            continue
        rows.append({"flags": flags, "ratio": c["price"] / LC.nice(est["value"]), "shown": e is not None and e.get("kind") == "model",
                     "sqftRatio": (lst["sqft"] / rec_sqft) if lst.get("sqft") and rec_sqft else None})
    g = defaultdict(list)
    for x in rows:
        g["agree" if not x["flags"] else "any disagreement"].append(x)
        for fl in x["flags"]:
            g[fl].append(x)
    out = {"rebuiltMatchesPublished": f"{same} of {len(doc['cards'])} cards same estimate value", "n": len(rows),
           "groups": {k: {"n": len(v), "askVsEstimate": summary([x["ratio"] for x in v]),
                          "withheldByCard": share(not x["shown"] for x in v)} for k, v in g.items()}}
    # sqft direction: listing bigger than record -> asking above estimate?
    big = [x for x in rows if x["sqftRatio"] and x["sqftRatio"] > 1.25]
    small = [x for x in rows if x["sqftRatio"] and x["sqftRatio"] < 0.8]
    out["listingBigger"] = summary([x["ratio"] for x in big])
    out["listingSmaller"] = summary([x["ratio"] for x in small])
    return out


_PRED = {}


def published_predictor():
    if "p" not in _PRED:
        _PRED["p"] = json.loads((DATA / "philadelphia" / "model-predictor.json").read_text())
    return _PRED["p"]


def with_gap(doc_pub):
    """Cards since the honest-range change carry vsPct only where it is shown; the audit measures it on every card."""
    for c in doc_pub.get("cards") or []:
        e = c.get("estimate")
        if e and c.get("price") and e.get("value") and "vsPct" not in e:
            e["vsPct"] = round(100 * (c["price"] / e["value"] - 1), 1)
    return doc_pub


def live_block(doc_pub):
    cards = with_gap(doc_pub)["cards"]
    est = [c for c in cards if c.get("estimate")]
    by_kind = Counter(c["estimate"]["kind"] for c in est)
    top = sorted(est, key=lambda c: c["estimate"]["vsPct"])
    def describe(sub):
        return {"n": len(sub), "kinds": dict(Counter(c["estimate"]["kind"] for c in sub)),
                "shownError": dict(Counter(str(c["estimate"].get("error")) for c in sub)),
                "photoFindings": share((c.get("photo") or {}).get("findings") for c in sub),
                "badWords": share(set(c.get("signals") or []) & BAD_SIGNALS for c in sub),
                "badPhotoCondition": share((c.get("photo") or {}).get("condition") in BAD_CONDITION for c in sub),
                "recordBelowAvgOrWorse": share(any(p["driver"] in ("Interior condition", "Exterior condition") and p["pct"] < -10
                                                   for p in c["estimate"].get("parts") or []) for c in sub),
                "medianVsPct": statistics.median(c["estimate"]["vsPct"] for c in sub) if sub else None}
    vs = [c["estimate"]["vsPct"] for c in est]
    flips = {}
    for th in (5, 10, 20):
        flips[f"under{th}"] = sum(1 for v in vs if v <= -th)
        flips[f"over{th}"] = sum(1 for v in vs if v >= th)
        flips[f"nearUnder{th}"] = sum(1 for v in vs if -th - 2 < v <= -th + 2)
    within = lambda c, d=0: c["estimate"].get("error") is not None and abs(c["estimate"]["vsPct"]) <= c["estimate"]["error"] + d
    flips["within"] = sum(1 for c in est if within(c))
    flips["withinIfErr-5"] = sum(1 for c in est if within(c, -5))
    flips["withinIfErr+5"] = sum(1 for c in est if within(c, 5))
    by_kind_vs = {k: summary([1 + c["estimate"]["vsPct"] / 100 for c in est if c["estimate"]["kind"] == k]) for k in by_kind}
    step = 1.032          # the next level step (2026 Q2+Q3 against Q1+Q2), applied to model estimates only
    moved = [(c, (1 + c["estimate"]["vsPct"] / 100) / (step if c["estimate"]["kind"] == "model" else 1) * 100 - 100) for c in est]
    flips["stepUnder10Flips"] = sum(1 for c, v in moved if (v <= -10) != (c["estimate"]["vsPct"] <= -10))
    flips["stepWithinFlips"] = sum(1 for c, v in moved if c["estimate"].get("error") is not None
                                   and (abs(v) <= c["estimate"]["error"]) != (abs(c["estimate"]["vsPct"]) <= c["estimate"]["error"]))
    top_types = dict(Counter(c["facts"].get("homeType") or c["facts"].get("type") for c in top[:20]))
    return {"cards": len(cards), "withEstimate": len(est), "kinds": dict(by_kind), "byKind": by_kind_vs, "top20Types": top_types,
            "vsPct": summary([1 + v / 100 for v in vs]),
            "top10MostUnder": describe(top[:10]), "top20MostUnder": describe(top[:20]), "rest": describe(top[20:]),
            "thresholds": flips}


def level_step(published_model):
    """The jump every estimate takes when the next quarter completes and the level window moves on."""
    s = {x["q"]: x["pct"] for x in published_model["marketLevel"]["series"]}
    qs = list(s)
    lvl = lambda a, b: (math.log(1 + s[a] / 100) + math.log(1 + s[b] / 100)) / 2
    steps = []
    for i in range(2, len(qs)):
        steps.append({"from": qs[i - 2:i], "to": qs[i - 1:i + 1], "pct": round((math.exp(lvl(qs[i - 1], qs[i]) - lvl(qs[i - 2], qs[i - 1])) - 1) * 100, 1)})
    return steps[-8:]


def churn_block(data, doc, through, log):
    """Build-to-build churn with no new information about the home: refit the listing predictor without the sales of
    the latest 14 days (a stand-in for the previous build's data) and compare each modelled card's estimate."""
    from driver_stress import fit
    latest = data["records"][-1]["date"]
    cut = (dt.date.fromisoformat(latest) - dt.timedelta(days=14)).isoformat()
    preds = {}
    for label, recs in (("all", data["records"]), ("minus14d", [r for r in data["records"] if r["date"] <= cut])):
        t0 = time.time()
        m = fit(data["cfg"]["spec"], recs)
        preds[label] = M.predictor_of(m, through)
        log(f"  churn fit {label}: {time.time() - t0:.0f}s")
    pub = published_predictor()
    diffs, label_flips, check = [], Counter(), []
    for c in doc["cards"]:
        m = (c.get("_audit") or {}).get("model")
        if not m or not m[2] or not c.get("area") or not c.get("price"):
            continue
        a = LC.model_estimate(preds["all"], m[2], c["area"]["key"], c["area"]["name"])
        b = LC.model_estimate(preds["minus14d"], m[2], c["area"]["key"], c["area"]["name"])
        p = LC.model_estimate(pub, m[2], c["area"]["key"], c["area"]["name"])
        if not (a and b and p):
            continue
        check.append(abs(a["value"] / p["value"] - 1) * 100)
        diffs.append(abs(a["value"] / b["value"] - 1) * 100)
        va, vb = c["price"] / LC.nice(a["value"]) * 100 - 100, c["price"] / LC.nice(b["value"]) * 100 - 100
        for th in (10,):
            if (va <= -th) != (vb <= -th):
                label_flips["under10"] += 1
        if round(va) != round(vb):
            label_flips["shownPercentChanged"] += 1
    diffs.sort()
    check.sort()
    return {"refitMatchesPublished": {"medianPct": round(quantile(check, 0.5), 2) if check else None,
                                      "maxPct": round(check[-1], 2) if check else None},
            "n": len(diffs), "medianPct": round(quantile(diffs, 0.5), 2) if diffs else None,
            "p90Pct": round(quantile(diffs, 0.9), 2) if diffs else None, "maxPct": round(diffs[-1], 2) if diffs else None,
            "flips": dict(label_flips)}


def factor_block(doc_pub):
    """The model +/- items on cards: how many per card, how often several size-related ones appear together, and how
    much of the headline they explain (they are already inside the estimate)."""
    with_gap(doc_pub)
    per_card = []
    size_words = ("typical", "lot", "bedrooms", "bathrooms", "stories", "bathroom", "bedroom")
    both_cond = 0
    for c in doc_pub["cards"]:
        items = [x for x in c["plus"] + c["minus"] if x["kind"] == "model"]
        if not items:
            continue
        per_card.append(len(items))
        texts = [x["text"] for x in items]
        if any(t.startswith("Interior:") for t in texts) and any(t.startswith("Exterior:") for t in texts):
            both_cond += 1
    counts = Counter(x["text"] for c in doc_pub["cards"] for x in c["plus"] + c["minus"] if x["kind"] == "model")
    mixed = 0
    for c in doc_pub["cards"]:
        e = c.get("estimate") or {}
        if e.get("kind") != "model":
            continue
        sold = [x for x in c["plus"] + c["minus"] if x["kind"] == "sold"]
        if sold and ((e["vsPct"] >= 10 and any(x in c["plus"] for x in sold)) or (e["vsPct"] <= -10 and any(x in c["minus"] for x in sold))):
            mixed += 1
    return {"cardsWithModelItems": len(per_card), "medianItems": statistics.median(per_card) if per_card else 0,
            "interiorAndExteriorBoth": both_cond, "itemCounts": dict(counts.most_common()),
            "ppsfItemContradictsHeadline": mixed}


def other_city(store_dir, city, log):
    """NYC / Chicago: the card's ppsf and area-median stand-ins, backtested the user's way (12 months before the cut,
    sales in the 6 months after), with the card's own plausibility and 2x rules."""
    from engine import analytics
    from engine.store import Store
    rows = analytics.load(Store(store_dir), city)
    res = []
    for cut in (CHOICE_CUTS + [CONFIRM_CUT]):
        start, end = add_months(cut, -12), add_months(cut, HORIZON_MONTHS)
        win = [r for r in rows if start < r["date"] <= cut and r.get("key")]
        by_area = defaultdict(list)
        for r in win:
            by_area[r["key"]].append(r)
        stats = {}
        for k, v in by_area.items():
            if len(v) < 10:
                continue
            pp = [r["ppsf"] for r in v if r.get("ppsf")]
            top = Counter(r["type"] for r in v).most_common(1)[0][0]
            stats[k] = {"ppsf": statistics.median(pp) if len(pp) >= 10 else None,
                        "median": statistics.median(r["price"] for r in v), "top": top}
        pp_r, med_r, med_rows = [], [], Counter()
        for r in rows:
            if not (cut < r["date"] <= end) or r.get("key") not in stats:
                continue
            s = stats[r["key"]]
            if r.get("sqft") and s["ppsf"] and r["type"] not in LC.NO_PPSF_TYPES:
                est = s["ppsf"] * r["sqft"]
                ratio = r["price"] / est
                if LC.PPSF_PLAUSIBLE[0] <= ratio <= LC.PPSF_PLAUSIBLE[1] and r["price"] <= LC.ATYPICAL_RATIO * est:
                    pp_r.append(ratio)
                    continue
            if r["type"] == s["top"] and r["price"] <= LC.ATYPICAL_RATIO * s["median"]:
                med_r.append(r["price"] / s["median"])
                med_rows[r["type"]] += 1
        res.append({"cut": cut, "ppsf": summary(pp_r), "median": summary(med_r), "medianTypes": dict(med_rows)})
        log(f"  {city} {cut}: ppsf n={len(pp_r)}, median n={len(med_r)}")
    return res


def dom_block(city):
    doc = json.loads((DATA / city / "listings.json").read_text())
    rows = [r for r in doc.get("rows") or [] if isinstance(r, dict)]
    asof = (doc.get("asOf") or "")[:10]
    lag = []
    for r in rows:
        if r.get("date") and r.get("firstSeen"):
            lag.append((dt.date.fromisoformat(r["firstSeen"][:10]) - dt.date.fromisoformat(r["date"][:10])).days)
    lag.sort()
    return {"rows": len(rows), "withDate": sum(1 for r in rows if r.get("date")),
            "firstSeenMinusListDate": {"n": len(lag), "negative(listDateAfterFirstSeen)": sum(1 for v in lag if v < 0),
                                       "over30": sum(1 for v in lag if v > 30), "median": quantile(lag, 0.5) if lag else None},
            "asOf": asof}


# ---- the run ---------------------------------------------------------------------------------------------------

def run(args, log=print):
    from driver_stress import load
    t0 = time.time()
    rep = {"run": dt.datetime.now().isoformat(timespec="seconds"), "cuts": CUTS, "choiceCuts": CHOICE_CUTS,
           "confirmCut": CONFIRM_CUT, "horizonMonths": HORIZON_MONTHS, "lagMonths": LAG_MONTHS}
    # the error table the cards show: the one their own build used (a table given with --display, else the published
    # predictor's); the report says whether it matches the errors printed on the published cards
    predictor = json.loads(Path(args.display).read_text()) if args.display else published_predictor()
    pub_cards = json.loads((DATA / "philadelphia" / "listing-cards.json").read_text())
    card_errs = sorted({c["estimate"].get("error") for c in pub_cards["cards"] if (c.get("estimate") or {}).get("kind") == "model" and c["estimate"].get("error") is not None})
    table = sorted({b["model"]["mdape"] for b in predictor.get("errorByBand") or []})
    rep["displayTable"] = {"source": args.display or "published model-predictor.json", "bands": table,
                           "cardsShow": card_errs, "matchesCards": set(card_errs) <= set(table)}
    if not rep["displayTable"]["matchesCards"]:
        log(f"  WARNING: the error table {table} is not the one on the published cards {card_errs}; pass --display")
    data = load(args.store, "philadelphia", log)
    fits = {c: fit_as_of(data, c, log) for c in CUTS}

    # 1. the estimate on later sales
    tests = {c: test_rows(data, fits[c], predictor) for c in CHOICE_CUTS + [CONFIRM_CUT]}
    choice = [x for c in CHOICE_CUTS for x in tests[c]]
    rep["accuracy"] = {"choice": accuracy_block(choice), "confirm": accuracy_block(tests[CONFIRM_CUT])}
    ranges = honest_ranges(choice)                       # chosen on CHOICE only, then frozen
    rep["honestRanges"] = {"chosenOn": CHOICE_CUTS, "confirmedOn": CONFIRM_CUT,
                           "table": confirm_ranges(ranges, tests[CONFIRM_CUT]),
                           "choiceSelfCheck": confirm_ranges(ranges, choice)}
    rep["ppsfSize"] = {"choice": ppsf_size_check(data, CHOICE_CUTS[-1], tests[CHOICE_CUTS[-1]]),
                       "confirm": ppsf_size_check(data, CONFIRM_CUT, tests[CONFIRM_CUT])}

    # 2. the "below estimate" question
    homes, bad = load_results(args.results)
    drows, skipped = deal_rows(data, fits, homes, predictor)
    rep["deals"] = {"files": len(homes), "unreadable": bad, "skipped": skipped, **deal_block(drows, ranges)}
    half = sorted(drows, key=lambda x: (x["cut"], x["list"]))
    rep["dealsByCut"] = {c: deal_block([x for x in drows if x["cut"] == c])["under10"] for c in sorted({x["cut"] for x in drows})}
    early = [x for x in half if x["cut"] <= "2025-06-30"]
    late = [x for x in half if x["cut"] > "2025-06-30"]
    rep["dealsHalves"] = {"listedBy2025-10": deal_block(early)["under10"], "listedFrom2025-11": deal_block(late)["under10"]}

    # 3. live cards
    pub = json.loads((DATA / "philadelphia" / "listing-cards.json").read_text())
    rep["live"] = {"philadelphia": live_block(pub)}
    for city in ("nyc", "chicago"):
        rep["live"][city] = live_block(json.loads((DATA / city / "listing-cards.json").read_text()))
    rep["factors"] = factor_block(pub)
    doc = rebuild_cards(args.store, log=log)
    rep["mismatch"] = mismatch_block(doc, pub)
    model_doc = json.loads((DATA / "philadelphia" / "model.json").read_text())
    rep["levelSteps"] = level_step(model_doc)
    rep["churn"] = churn_block(data, doc, predictor.get("through"), log)
    rep["dom"] = {c: dom_block(c) for c in ("philadelphia", "nyc", "chicago")}
    if not args.skip_other_cities:
        rep["otherCities"] = {c: other_city(args.store, c, log) for c in ("nyc", "chicago")}
    rep["seconds"] = round(time.time() - t0)
    return rep


def fmt(s):
    if not s or not s.get("n"):
        return "n=0"
    return (f"n={s['n']:,} typical miss {s['mdape']}%, within 10% {s['within10']}%, within 20% {s['within20']}%, "
            f"middle sale/est {s['median']:+}%, 8 in 10 between {s['p10']:+}% and {s['p90']:+}%")


def text_report(rep):
    L = [f"LISTING STRESS TEST - philadelphia (+ nyc, chicago) - {rep['run']}  ({rep['seconds']}s)",
         f"error table used for the card's +-X% and range: {rep['displayTable']}",
         "(record-vs-listing and churn-vs-published use the published predictor; they are only valid when "
         "'rebuiltMatchesPublished' says all cards match)", ""]
    for k in ("choice", "confirm"):
        a = rep["accuracy"][k]
        L.append(f"ESTIMATE ON LATER SALES ({k}: {'cuts ' + ', '.join(rep['choiceCuts']) if k == 'choice' else 'cut ' + rep['confirmCut']}; "
                 f"sales in the {rep['horizonMonths']} months after each cut, priced the listing way)")
        L.append(f"  all:        {fmt(a['all'])}")
        L.append(f"  shown only: {fmt(a['shownOnly'])}  (withheld as >2x: {a['withheldShare']}%)")
        L.append(f"  sale inside the card's low-high range: {a['inShownRange']}%; colour 'within' (|gap| <= shown +-X%): {a['withinShownError']}%")
        L.append(f"  if asking = eventual sale price, card would say: >=10% under {a['fairAskFlagged']['under10']}%, "
                 f">=20% under {a['fairAskFlagged']['under20']}%, >=10% over {a['fairAskFlagged']['over10']}%")
        for name, groups in a["by"].items():
            L.append(f"  by {name}:")
            for g in groups:
                L.append(f"    {g['label']:<34} n={g['n']:>6,} miss {g['mdape']:>5}% (card says +-{g['shownErr']}%), in range {g['inShownRange']}%, "
                         f"middle {g['median']:+}%, 8 in 10 {g['p10']:+}%..{g['p90']:+}%")
        L.append("")
    L.append(f"HONEST RANGES chosen on {rep['honestRanges']['chosenOn']}, confirmed on {rep['honestRanges']['confirmedOn']} (sale vs estimate, %)")
    for r in rep["honestRanges"]["table"]:
        L.append(f"  {r['band']:<12} n={r['n']:>5}  middle half {r['range50']} -> held {r['in50']}%;  8 in 10 {r['range80']} -> held {r['in80']}%;  "
                 f"middle {r['middle']:+} (confirm {r['confirmMiddle']:+})")
    L.append("")
    L.append("$/SQ FT ITEM AND SIZE (later sales; '+ $/sq ft under' needs >=10% under the area's median $/sq ft)")
    for k in ("choice", "confirm"):
        for r in rep["ppsfSize"][k]:
            L.append(f"  {k:<7} {r['size']:<32} n={r['n']:>5} gets '+ under' {r['plusItem']}%, '- over' {r['minusItem']}%; "
                     f"ppsf estimate middle {r['ppsfEstimate']['median']:+}% miss {r['ppsfEstimate']['mdape']}%; model middle {r['modelEstimate']['median']:+}%")
    L.append("")
    d = rep["deals"]
    L.append(f"BELOW ESTIMATE = BARGAIN? sold homes with list and sale price: {d['files']} files, {d['unreadable']} unreadable, skipped {d['skipped']}, "
             f"{d['n']} priced as on their list date, {d['withheld']} withheld (>2x)")
    L.append(f"  site estimate on these homes: {fmt(d['siteEstimate'])}")
    L.append(f"  list price as a guess of the sale: {fmt(d['listPriceAsEstimate'])}")
    L.append(f"  slope of log(sale/list) on log(estimate/list): {d['slope']['value']} (95% {d['slope']['ci95']}); 0 = estimate adds nothing to the asking price, 1 = sale lands on the estimate")
    L.append("  by asking vs estimate:")
    for g in d["byGap"]:
        if g["n"]:
            L.append(f"    {g['gap']:<14} n={g['n']:>4} sold above ask {g['soldAboveAsk']}%, at/below ask {g['soldAtOrBelowAsk']}%, "
                     f"sale vs ask {g['medianSaleVsAsk']:+}%, sale vs est {g['medianSaleVsEst']:+}%, nearer est {g['soldNearerEstimate']}%, "
                     f"problem in photos {g['badConditionPhotos']}% / in ad {g['badWordsInAd']}% / either {g['eitherProblem']}%, renovated {g['renovatedInAd']}%, cond score {g['medianConditionScore']}")
    for th in (5, 10, 20):
        u = d[f"under{th}"]
        L.append(f"  flagged >={th}% under: {u['flagged']['n']} homes, at/below ask {u['flagged'].get('soldAtOrBelowAsk')}% (others {u['others'].get('soldAtOrBelowAsk')}%), "
                 f"sale vs est {u['flagged'].get('medianSaleVsEst')}%, either problem {u['flagged'].get('eitherProblem')}% (others {u['others'].get('eitherProblem')}%)")
    if d.get("belowHonestRange"):
        u = d["belowHonestRange"]
        L.append(f"  flagged only below the frozen 8-in-10 range: {u['flagged']['n']} homes, at/below ask {u['flagged'].get('soldAtOrBelowAsk')}% (others {u['others'].get('soldAtOrBelowAsk')}%), "
                 f"sold above ask {u['flagged'].get('soldAboveAsk')}%, sale vs ask {u['flagged'].get('medianSaleVsAsk')}%, sale vs est {u['flagged'].get('medianSaleVsEst')}%, either problem {u['flagged'].get('eitherProblem')}% (others {u['others'].get('eitherProblem')}%)")
    L.append("  by record interior condition: " + "; ".join(f"{k} n={v['n']} sale vs est {v.get('medianSaleVsEst')}% ask vs est {v.get('medianAskVsEst')}%" for k, v in d["byRecordInterior"].items() if v["n"]))
    L.append("  by estimate band (>=10% under vs others):")
    for b in d["bySaleBand"]:
        L.append(f"    {b['estimateBand']:<12} n={b['n']:>4} under10 n={b['under10']['n']} at/below ask {b['under10'].get('soldAtOrBelowAsk')}% "
                 f"problem {b['under10'].get('eitherProblem')}% | others at/below {b['others'].get('soldAtOrBelowAsk')}% problem {b['others'].get('eitherProblem')}%")
    L.append(f"  halves: " + "; ".join(f"{k}: n={v['flagged']['n']} at/below ask {v['flagged'].get('soldAtOrBelowAsk')}%, problem {v['flagged'].get('eitherProblem')}% (others {v['others'].get('eitherProblem')}%)" for k, v in rep["dealsHalves"].items()))
    L.append("")
    L.append("LIVE CARDS")
    for city, lv in rep["live"].items():
        L.append(f"  {city}: {lv['cards']} cards, {lv['withEstimate']} with a number {lv['kinds']}; asking vs number: {fmt(lv['vsPct'])}")
        for k in ("top10MostUnder", "top20MostUnder", "rest"):
            v = lv[k]
            L.append(f"    {k:<15} n={v['n']} kinds {v['kinds']} shown err {v['shownError']} median gap {v['medianVsPct']}; photo findings {v['photoFindings']}%, "
                     f"problem words {v['badWords']}%, bad photo condition {v['badPhotoCondition']}%, record condition below avg {v['recordBelowAvgOrWorse']}%")
        L.append(f"    thresholds: {lv['thresholds']}")
        L.append(f"    by kind: " + "; ".join(f"{k}: {fmt(v)}" for k, v in lv["byKind"].items()) + f"; top-20 types {lv['top20Types']}")
    L.append(f"  model +/- items: {rep['factors']}")
    L.append(f"  record vs listing: {json.dumps(rep['mismatch'])}")
    L.append(f"  level steps when a quarter completes (all estimates move together): {rep['levelSteps']}")
    L.append(f"  build-to-build churn (refit without the latest 14 days of sales): {rep['churn']}")
    L.append(f"  days on market: {rep['dom']}")
    if rep.get("otherCities"):
        L.append("")
        L.append("NYC / CHICAGO STAND-INS (area $/sq ft x size; area median for the area's commonest type), backtested")
        for city, rs in rep["otherCities"].items():
            for r in rs:
                L.append(f"  {city} cut {r['cut']}: $/sq ft {fmt(r['ppsf'])}")
                L.append(f"  {city} cut {r['cut']}: median  {fmt(r['median'])} types {r['medianTypes']}")
    return "\n".join(L) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--store", default=str(ROOT / "store"))
    ap.add_argument("--results", default=RESULTS)
    ap.add_argument("--out", default=OUT)
    ap.add_argument("--skip-other-cities", action="store_true")
    ap.add_argument("--display", help="JSON with the bands/errorByBand/error the published cards were built with "
                                      "(default: the published model-predictor.json)")
    args = ap.parse_args(argv)
    rep = run(args)
    os.makedirs(args.out, exist_ok=True)
    Path(args.out, "listing_stress.json").write_text(json.dumps(rep, indent=1))
    Path(args.out, "listing_stress.txt").write_text(text_report(rep))
    print(text_report(rep))
    return 0


if __name__ == "__main__":
    sys.exit(main())
