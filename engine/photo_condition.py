"""Photo-adjusted estimate for a Philadelphia listing from its overall condition score. Standard library only.

The adjustment is the condition-score model of the photo blind test (tools/photo_effects.py, comparison P3), fitted
on the 572 frozen sold homes only and published as aggregates in engine/photo_condition.json
(``tools/photo_effects.py --followup`` then ``--publish-condition``). It is never refitted on the homes it was
tested on:

    log(price / estimate) = intercept + slope x (log estimate - centre) + perTenLog x (score - 60) / 10

The whole tested model is applied, its level and log-estimate slope included. The score's effect alone (level left
out) was scored on the same unseen homes and made their error worse: the score's coefficient is net of the slope
fitted beside it, so it cannot be used without it.

The score is listing_analysis.condition_score(tags) with no coverage cap and no facts, every finding counted, as on
the sold homes (the listing's ``rawScore``). Refused (no adjusted figure) when the photos give no overall condition,
when fewer than ``minUsefulPhotos`` useful photos were read, or when the score or the estimate lies outside the range
the fit saw.
"""
import json
import math
from pathlib import Path

COEF_PATH = Path(__file__).with_name("photo_condition.json")
WORDS = {"new_or_fully_renovated": "renovated", "updated": "updated", "maintained_original": "well kept", "dated": "dated",
         "needs_repair": "damage visible in photos", "distressed": "heavy damage visible in photos"}   # as web/src/components/listingParts.tsx
NEEDED = ("intercept", "slope", "centre", "perTenLog")


def load(path=None):
    """The published coefficients, or None when absent or unusable."""
    try:
        coef = json.loads(Path(path or COEF_PATH).read_text())
    except (OSError, ValueError):
        return None
    ok = (isinstance(coef, dict) and all(type(coef.get(k)) in (int, float) for k in NEEDED)
          and all(isinstance(coef.get(k), list) and len(coef[k]) == 2 for k in ("range", "logEstimateRange")))
    return coef if ok else None


def adjustment(photo, coef, estimate):
    """(result, None) or (None, reason) for one listing: its compact photo record (listing-tags.json ``photo``) and
    the current estimate in dollars.

    result: {"log", "pct", "score", "condition"}; reason: "no coefficients", "no condition", "few photos",
    "outside"."""
    if not coef:
        return None, "no coefficients"
    photo = photo or {}
    score, condition = photo.get("rawScore"), photo.get("condition")
    if condition not in WORDS or type(score) not in (int, float) or type(estimate) not in (int, float) or estimate <= 0:
        return None, "no condition"
    useful = (photo.get("coverage") or {}).get("usefulPhotos")
    if type(useful) is not int or useful < coef.get("minUsefulPhotos", 6):
        return None, "few photos"
    logest = math.log(estimate)
    if not coef["range"][0] <= score <= coef["range"][1] or not coef["logEstimateRange"][0] <= logest <= coef["logEstimateRange"][1]:
        return None, "outside"
    log = coef["intercept"] + coef["slope"] * (logest - coef["centre"]) + coef["perTenLog"] * (score - 60) / 10
    return {"log": log, "pct": round((math.exp(log) - 1) * 100, 1), "score": score, "condition": WORDS[condition]}, None
