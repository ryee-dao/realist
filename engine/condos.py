"""Condo estimates for Philadelphia listing cards: the city's assessed value, adjusted to recent condo sales.
Standard library only.

The rule, exactly as tested (every number in engine/condo_rule.json, which names the analysis files):

  estimate = the unit's CERTIFIED market value for the tax year of the estimate date x ratio
  ratio    = median(sale price / that sale's unit's certified value for the SAME tax year) over the matched condo sales
             in the 12 months ending 60 days before the estimate date (recording lag). Two ratios: buildings of 5+
             storeys (the unit's building code holds "5+") and all others; a group with fewer than 30 sales in the
             window takes the pooled ratio. The median is taken on logs (exp(median(log ratio))), as the tested
             reference implementation does: for an even count it is the geometric mean of the two middle ratios.
  none     when the estimate is under $200,000, when the unit has no certified value for that tax year, or when the
             listing cannot be matched to exactly one condo unit record (engine/listing_cards.py).
  range    the 10th-90th percentile of sale / estimate by estimate band ($200-350k, $350-600k, $600k+) over the
             latest full sales year (Aug 1 - Jul 31) that ended at least 60 days before the estimate date, every sale
             scored with this same rule as of the 15th of its sale month; sales over twice their estimate are left
             out; a band with fewer than 50 sales takes the pooled range.

Staleness (the city's deed table has not been refreshed since August 2026): the published section carries the date of
the newest sale in the ratio window and the window's sale count, and there is NO condo estimate when the window holds
fewer than 30 sales, when its 10th-newest sale (the staleness clock: one late straggler cannot keep stale data
"fresh") is more than 9 months before the estimate date, or when the range year holds fewer than 50 scored sales. At a tax-year change the ratio is measured against the new year's values (that is
the rule): in January it works once the city has published the new year's values, and until then no unit has a
value for that year, so no condo gets an estimate.

Harvest (harvest(), one context job, at most weekly or when a new tax year appears): three paged pulls from the
city's Carto API, stored as three lookups APART from the house sales, so house trends, the house model and every
house figure are untouched:
  <city>_condo_units   every unit whose building code is RES CONDO: location, unit, ZIP, building code, floor
                       area, bedrooms, bathrooms (no owner or mailing field is requested);
  <city>_condo_values  certified market value per tax year from 2018 ("2025:410000;2026:415000"), condo units only;
  <city>_condo_sales   recorded deeds matched to a unit as the study matched them (match_deeds): the deed's parcel
                       number, else street address + unit, else the house number inside a building's range of
                       numbers + unit (exactly one candidate); price >= $10,000 (<= $100M), single-property deeds,
                       one row per document, a repeat filing (same unit and price within 90 days) dropped.
All three are written only when all three pulls succeed; a failed pull keeps the previous lookups (or none: condos
then simply get no estimate) and never blocks the build.
"""
import bisect
import datetime as dt
import json
import math
import re
from collections import Counter, defaultdict
from pathlib import Path

from .http import FetchError

RULE_PATH = Path(__file__).with_name("condo_rule.json")
RULE = json.loads(RULE_PATH.read_text())

API = "https://phl.carto.com/api/v2/sql"
PAGE = 10000                 # rows per request (the study's pulls)
REFRESH_DAYS = 7             # re-pulled at most weekly, or at once when a new tax year appears
FIRST_YEAR = "2018"          # deeds and certified values from this year on (the study's pull)
MAX_PRICE = 100_000_000

UNITS_SQL = """
select parcel_number p, location, unit, zip_code zip, building_code_description bdesc, total_livable_area sqft,
       number_of_bedrooms beds, number_of_bathrooms baths
from opa_properties_public where building_code_description like 'RES CONDO%' and parcel_number > '{last}'
order by parcel_number limit {page}
"""
DEEDS_SQL = """
select document_id::text || '-' || cartodb_id::text k, document_id doc, display_date, street_address, unit_num,
       total_consideration price, property_count pc, opa_account_num opa
from rtt_summary where document_type = 'DEED' and display_date >= '{first}-01-01'
 and ((unit_num is not null and unit_num <> '') or opa_account_num like '888%')
 and document_id::text || '-' || cartodb_id::text > '{last}'
order by 1 limit {page}
"""
VALUES_SQL = """
select a.parcel_number p, string_agg(a.year || ':' || round(a.market_value), ';' order by a.year) v
from assessments a where a.year >= '{first}' and a.parcel_number > '{last}'
 and a.parcel_number in (select parcel_number from opa_properties_public where building_code_description like 'RES CONDO%')
group by 1 order by 1 limit {page}
"""
UNIT_COLUMNS = ["location", "unit", "zip", "bdesc", "sqft", "beds", "baths"]
SALE_COLUMNS = ["date", "price", "parcel", "how"]
CURSOR_OK = re.compile(r"[0-9A-Za-z-]{1,60}")


def lookup_names(city):
    return {"units": f"{city}_condo_units", "values": f"{city}_condo_values", "sales": f"{city}_condo_sales"}


# ---- matching deeds to units (scripts/build.py of the study, unchanged) ---------------------------------------------

SUFFIX = {"BLVD": "BLV", "AVENUE": "AVE", "STREET": "ST", "ROAD": "RD", "PIKE": "PK", "LANE": "LN", "DRIVE": "DR",
          "PLACE": "PL", "SQUARE": "SQ", "TERRACE": "TER", "WALK": "WLK", "COURT": "CT"}


def norm_addr(s):
    s = re.sub(r"\s+", " ", (s or "").upper().strip())
    s = re.sub(r"\s+(UNIT|APT|STE|#)\s*.*$", "", s)
    return " ".join(SUFFIX.get(t, t) for t in s.split(" "))


def norm_unit(s):
    s = re.sub(r"^(UNIT|APT|STE|NO\.?|#)\s*", "", (s or "").upper().strip())
    s = re.sub(r"[\s#\-]", "", s)
    return s.lstrip("0") or s


def split_num(addr):
    """(2101, 2117, 'CHESTNUT ST') for '2101-17 CHESTNUT ST'; None if no leading number."""
    m = re.match(r"^(\d+)(?:-(\d+))?[A-Z]?\s+(.*)$", addr)
    if not m:
        return None
    lo, hi, street = m.group(1), m.group(2), m.group(3)
    if hi:
        hi = lo[: max(0, len(lo) - len(hi))] + hi
        if int(hi) < int(lo):
            hi = lo
    else:
        hi = lo
    return int(lo), int(hi), street


def match_deeds(units, deeds):
    """Recorded deeds -> matched condo sales, as the study built them. `units`: {parcel: {"location", "unit"}};
    `deeds`: rows in the pull's order (document id - cartodb id). Returns (sales sorted by date and document,
    {"drops": Counter, "match": Counter})."""
    rep = {"drops": Counter(), "match": Counter()}
    exact, by_street = {}, defaultdict(list)
    for p, u in units.items():
        a, un = norm_addr(u.get("location")), norm_unit(u.get("unit"))
        exact.setdefault((a, un), []).append(p)
        sp = split_num(a)
        if sp:
            by_street[(sp[2], un)].append((sp[0], sp[1], p))
    seen, kept = set(), []
    for d in deeds:
        doc = str(d.get("doc"))
        if doc in seen:
            rep["drops"]["same document seen again"] += 1
            continue
        seen.add(doc)
        price = d.get("price")
        if (d.get("pc") or 1) > 1:
            rep["drops"]["deed covers several properties"] += 1
            continue
        if price is None or price < RULE["minPrice"]:
            rep["drops"]["nominal price (under $10,000)"] += 1
            continue
        if price > MAX_PRICE:
            rep["drops"]["price above $100M"] += 1
            continue
        p, how = None, None
        if d.get("opa") and d["opa"] in units:
            p, how = d["opa"], "parcel number on deed"
        else:
            a, un = norm_addr(d.get("street_address")), norm_unit(d.get("unit_num"))
            if not un:
                rep["drops"]["no unit and no condo parcel"] += 1
                continue
            c = exact.get((a, un), [])
            if len(c) == 1:
                p, how = c[0], "street address + unit"
            elif len(c) > 1:
                rep["drops"]["address+unit matches several units"] += 1
                continue
            else:
                sp = split_num(a)
                cand = [q for lo, hi, q in by_street.get((sp[2], un), []) if lo <= sp[0] <= hi or sp[0] <= lo <= sp[1]] if sp else []
                if len(cand) == 1:
                    p, how = cand[0], "house number in building range + unit"
                elif len(cand) > 1:
                    rep["drops"]["range match ambiguous"] += 1
                    continue
        if not p:
            rep["drops"]["no matching condo unit record"] += 1
            continue
        rep["match"][how] += 1
        kept.append({"doc": doc, "date": str(d.get("display_date") or "")[:10], "price": int(price), "parcel": p, "how": how})
    kept.sort(key=lambda r: (r["parcel"], r["date"]))
    final, last = [], {}
    for r in kept:
        prev = last.get(r["parcel"])
        if prev and prev["price"] == r["price"] and (dt.date.fromisoformat(r["date"]) - dt.date.fromisoformat(prev["date"])).days <= 90:
            rep["drops"]["same unit, same price within 90 days (duplicate filing)"] += 1
            continue
        last[r["parcel"]] = r
        final.append(r)
    final.sort(key=lambda r: (r["date"], r["doc"]))
    return final, rep


# ---- harvest ----------------------------------------------------------------------------------------------------------

def _paged(client, sql, key, first=FIRST_YEAR):
    """Every row of a keyset-paged query; the cursor is checked before it is put back in the query."""
    last = ""
    while True:
        rows = client.get_json(API, {"q": " ".join(sql.format(first=first, last=last, page=PAGE).split())}).get("rows")
        if not isinstance(rows, list):
            raise FetchError("condo pull: unexpected response")
        yield from rows
        if len(rows) < PAGE:
            return
        last = str(rows[-1].get(key))
        if not CURSOR_OK.fullmatch(last):
            raise FetchError(f"condo pull: unexpected cursor {last[:40]!r}")


def _text(v):
    return "" if v is None else str(v).strip()


def harvest(ctx, report, city="philadelphia"):
    """Pull the condo units, their certified values and the condo deeds; store the three lookups (see the module)."""
    names = lookup_names(city)
    rows = ctx.client.get_json(API, {"q": "select max(year) y from assessments"}).get("rows") or [{}]
    latest = str(rows[0].get("y") or "")
    if not re.fullmatch(r"\d{4}", latest):
        raise FetchError("assessments: unexpected latest tax year")
    pulled = ctx.state.get("condo_pulled")
    fresh = pulled and (ctx.today - dt.date.fromisoformat(pulled)).days < REFRESH_DAYS
    if fresh and latest == ctx.state.get("condo_tax_year") and not ctx.full and ctx.store.read_lookup(names["sales"]):
        report["skipped"] = f"pulled {pulled} (tax year {latest} held); refreshed at most weekly"
        return
    units = {}
    for r in _paged(ctx.client, UNITS_SQL, "p"):
        report["fetched"] += 1
        if r.get("p"):
            units[str(r["p"])] = {c: _text(r.get(c)) for c in UNIT_COLUMNS}
    deeds = []
    for r in _paged(ctx.client, DEEDS_SQL, "k"):
        report["fetched"] += 1
        deeds.append({k: r.get(k) for k in ("doc", "display_date", "street_address", "unit_num", "price", "pc", "opa")})
    sales, rep = match_deeds(units, deeds)
    del deeds
    values = {}
    for r in _paged(ctx.client, VALUES_SQL, "p"):
        report["fetched"] += 1
        if r.get("p") in units:
            values[str(r["p"])] = {"mv": _text(r.get("v"))}
    if not units or not sales or not values:
        raise FetchError(f"condo pull incomplete ({len(units)} units, {len(sales)} sales, {len(values)} valued units)")
    ctx.store.write_lookup(names["units"], units, UNIT_COLUMNS)
    ctx.store.write_lookup(names["values"], values, ["mv"])
    ctx.store.write_lookup(names["sales"], {s["doc"]: s for s in sales}, SALE_COLUMNS)
    report["kept"] = len(sales)
    report["new"] = len(sales)
    report["rejected"] = dict(rep["drops"])
    ctx.state.update(condo_pulled=ctx.today.isoformat(), condo_tax_year=latest)


# ---- the rule ---------------------------------------------------------------------------------------------------------

def _med(v):
    v = sorted(v)
    n = len(v)
    return v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2


def _qt(v, q):
    """Quantile with linear interpolation (the study's)."""
    v = sorted(v)
    pos = q * (len(v) - 1)
    lo = int(math.floor(pos))
    hi = min(lo + 1, len(v) - 1)
    return v[lo] + (v[hi] - v[lo]) * (pos - lo)


def _months_before(d, n):
    """The same day n months earlier (the month's last day where it has fewer days)."""
    y, m = divmod(d.year * 12 + d.month - 1 - n, 12)
    m += 1
    last = (dt.date(y + (m == 12), m % 12 + 1, 1) - dt.timedelta(days=1)).day
    return dt.date(y, m, min(d.day, last))


def parse_values(text):
    """{tax year: certified value} from "2025:410000;2026:415000", values under $10,000 left out."""
    out = {}
    for part in (text or "").split(";"):
        y, _, v = part.partition(":")
        try:
            y, v = int(y), float(v)
        except ValueError:
            continue
        if v >= RULE["minValue"]:
            out[y] = v
    return out


def band_of(value):
    for lo, hi, label in RULE["range"]["bands"]:
        if value >= lo and (hi is None or value < hi):
            return label
    return None


class Condos:
    """The stored condo units, values and sales, and the rule over them."""

    def __init__(self, units, values, sales):
        self.units = units                    # {parcel: {"bdesc", "sqft", "beds", "baths", ...}}
        self.values = values                  # {parcel: {tax year: value}}
        self.sales = sorted(sales, key=lambda s: (s["d"], s["doc"]))   # {"doc", "d" (date), "price", "parcel"}
        self.dates = [s["d"] for s in self.sales]
        self._ratios, self._ranges = {}, {}

    @classmethod
    def from_store(cls, store, city):
        """None when the city has no condo lookups (never harvested, or not Philadelphia)."""
        names = lookup_names(city)
        units = store.read_lookup(names["units"]) if store is not None else {}
        if not units:
            return None
        values = {p: parse_values(r.get("mv")) for p, r in store.read_lookup(names["values"]).items()}
        sales = []
        for doc, r in store.read_lookup(names["sales"]).items():
            try:
                d, price = dt.date.fromisoformat(r["date"]), float(r["price"])
            except (KeyError, TypeError, ValueError):
                continue
            if r.get("parcel") in units:
                sales.append({"doc": doc, "d": d, "price": price, "parcel": r["parcel"]})
        return cls(units, values, sales) if sales and values else None

    def value(self, parcel, tax_year):
        v = self.values.get(parcel, {}).get(tax_year)
        return v if v and v >= RULE["minValue"] else None

    def group(self, parcel):
        return "high" if RULE["highRise"] in (self.units.get(parcel) or {}).get("bdesc", "") else "other"

    def window(self, a, b):
        """Sales with a < date <= b."""
        return self.sales[bisect.bisect_right(self.dates, a):bisect.bisect_right(self.dates, b)]

    def ratios(self, when):
        """The ratios for an estimate dated `when`: {"taxYear", "from", "to" (the window, from exclusive), "inWindow"
        (sales in it), "n" (those with a certified value for the tax year: the ratio's sales), "newest" (the newest of
        those), "clock" (the staleRank-th newest of those), "pooled", "groups": {g: {"n", "ratio" (None under the group minimum)}}}."""
        if when not in self._ratios:
            ty = when.year
            end = when - dt.timedelta(days=RULE["lagDays"])
            start = end - dt.timedelta(days=RULE["windowDays"])
            by, every, dates = defaultdict(list), [], []
            sales = self.window(start, end)
            for s in sales:
                v = self.value(s["parcel"], ty)
                if v:
                    x = math.log(s["price"] / v)
                    by[self.group(s["parcel"])].append(x)
                    every.append(x)
                    dates.append(s["d"])
            dates.sort(reverse=True)
            k = RULE["staleRank"]
            self._ratios[when] = {
                "taxYear": ty, "from": start, "to": end, "inWindow": len(sales), "n": len(every),
                "newest": dates[0] if dates else None, "clock": dates[k - 1] if len(dates) >= k else None,
                "pooled": math.exp(_med(every)) if every else None,
                "groups": {g: {"n": len(by[g]), "ratio": math.exp(_med(by[g])) if len(by[g]) >= RULE["minGroup"] else None}
                           for g in ("high", "other")}}
        return self._ratios[when]

    def ratio_for(self, parcel, when):
        r = self.ratios(when)
        return r["groups"][self.group(parcel)]["ratio"] or r["pooled"]

    def sale_estimate(self, s):
        """A recorded sale scored with the rule as of the 15th of its sale month (the tested scoring), or None."""
        when = dt.date(s["d"].year, s["d"].month, 15)
        v = self.value(s["parcel"], when.year)
        r = self.ratio_for(s["parcel"], when) if v else None
        e = v * r if r else None
        return e if e and e >= RULE["minEstimate"] else None

    def ranges(self, when):
        """The range table for an estimate dated `when` (see the module), or None when the year holds too few sales."""
        if when not in self._ranges:
            self._ranges[when] = self._range_table(when)
        return self._ranges[when]

    def _range_table(self, when):
        cut = when - dt.timedelta(days=RULE["lagDays"])
        mm, dd = (int(x) for x in RULE["range"]["yearEnds"].split("-"))
        y = cut.year if (cut.month, cut.day) >= (mm, dd) else cut.year - 1
        end, start = dt.date(y, mm, dd), dt.date(y - 1, mm, dd)
        by, pooled = defaultdict(list), []
        for s in self.window(start, end):
            e = self.sale_estimate(s)
            if not e:
                continue
            x = s["price"] / e
            if x > RULE["range"]["atypical"]:
                continue
            by[band_of(e)].append(x)
            pooled.append(x)
        need, (qlo, qhi) = RULE["range"]["minBand"], RULE["range"]["q"]
        if len(pooled) < need:
            return None
        pl = (_qt(pooled, qlo), _qt(pooled, qhi))
        bands = []
        for lo, hi, label in RULE["range"]["bands"]:
            xs = by.get(label, [])
            own = len(xs) >= need
            low, high = (_qt(xs, qlo), _qt(xs, qhi)) if own else pl
            bands.append({"label": label, "min": lo, "max": hi, "low": low, "high": high, "n": len(xs), "pooled": not own})
        return {"from": (start + dt.timedelta(days=1)).isoformat(), "to": end.isoformat(), "bands": bands,
                "pooled": {"low": pl[0], "high": pl[1], "n": len(pooled)}}

    def status(self, when):
        """"ok", or why no condo gets an estimate today: "values" (the window's sales have no certified values for
        this tax year yet), "few" (under 30 sales in the window, or too few to set the range), "stale" (the window's
        10th-newest sale more than 9 months before the estimate date)."""
        r = self.ratios(when)
        if r["n"] < RULE["minWindowSales"]:
            return "values" if r["inWindow"] >= RULE["minWindowSales"] else "few"
        if r["clock"] < _months_before(when, RULE["maxAgeMonths"]):
            return "stale"
        return "ok" if self.ranges(when) else "few"

    def section(self, when):
        """What model.json and listing-cards.json publish about the condo estimates for `when`."""
        r = self.ratios(when)
        rng = self.ranges(when)
        rnd = lambda v: None if v is None else round(v, 6)
        groups = {g: {"ratio": rnd(x["ratio"] or r["pooled"]), "n": x["n"], "own": x["ratio"] is not None}
                  for g, x in r["groups"].items()}
        return {
            "basis": RULE["basis"], "estimateDate": when.isoformat(), "taxYear": r["taxYear"], "status": self.status(when),
            "window": {"from": (r["from"] + dt.timedelta(days=1)).isoformat(), "to": r["to"].isoformat()},
            "sales": r["n"], "salesInWindow": r["inWindow"], "newestSale": r["newest"].isoformat() if r["newest"] else None,
            "clockSale": r["clock"].isoformat() if r["clock"] else None, "clockRank": RULE["staleRank"],
            "ratios": {"high": groups["high"], "other": groups["other"], "pooled": {"ratio": rnd(r["pooled"]), "n": r["n"]}},
            "minEstimate": RULE["minEstimate"], "minWindowSales": RULE["minWindowSales"], "maxAgeMonths": RULE["maxAgeMonths"],
            "ranges": None if not rng else {
                "from": rng["from"], "to": rng["to"], "pooled": {k: rnd(v) if k != "n" else v for k, v in rng["pooled"].items()},
                "bands": [{**b, "low": rnd(b["low"]), "high": rnd(b["high"])} for b in rng["bands"]]},
            "stored": {"units": len(self.units), "sales": len(self.sales),
                       "latestSale": self.sales[-1]["d"].isoformat() if self.sales else None},
            "walkForward": RULE["walkForward"],
        }

    def price(self, parcel, when):
        """({"value", "cityValue", "taxYear", "ratio", "group", "low", "high"}, None) for a unit, or (None, reason):
        "condo_stale" / "condo_few" (no condo is estimated today), "condo_value" (no certified value for the tax
        year), "condo_low" (under the floor)."""
        status = self.status(when)
        if status in ("stale", "few"):
            return None, f"condo_{status}"
        v = self.value(parcel, when.year)
        if not v or status == "values":
            return None, "condo_value"
        ratio = self.ratio_for(parcel, when)
        e = v * ratio
        if e < RULE["minEstimate"]:
            return None, "condo_low"
        b = next(x for x in self.ranges(when)["bands"] if x["label"] == band_of(e))
        return {"value": e, "cityValue": v, "taxYear": when.year, "ratio": ratio, "group": self.group(parcel),
                "low": b["low"], "high": b["high"]}, None


def section(store, city, when):
    """The published condo section for a store, or None without condo lookups."""
    c = Condos.from_store(store, city)
    return c.section(when) if c else None
