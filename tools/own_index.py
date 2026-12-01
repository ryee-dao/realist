#!/usr/bin/env python3
"""Neighbourhood-grain momentum, tier divergence, and our own all-homes index (analysis only; stdlib only).

Changes nothing in the engine, the site, the store or the built data. Reads the Zillow files under
OUT/raw, the store (read-only) and web/public/data/<city>/areas.json.

Pre-registration: /home/node/.devstate/realist-training/analysis/own-index/preregistration.md

  python3 tools/own_index.py match              # Part 1a: Zillow neighbourhood names -> site areas (+ area ZIP mix)
  python3 tools/own_index.py describe           # Part 1b: how smooth / derived the neighbourhood series are
  python3 tools/own_index.py zillow [B] [RUNS]  # Part 1b/1c tests (neighbourhood momentum, beyond-ZIP, tier divergence)

Part 2 (own index) lives in tools/own_index_phl.py and uses the helpers here.

Design shared with the momentum audit: December origins, signal = 12-month log change (x100), outcome = following
12-month change after a gap (3 months primary) relative to the city's median unit, percentile ranks within each
city-origin, rank correlation pooled over origins, block bootstrap over origins (within city), discovery origins
2001-2016 fix directions, confirmation 2017-2024 gives the verdict, sub-periods 2017-19 / 2020-22 / 2023-24.
"""
import csv
import gzip
import json
import math
import os
import random
import re
import sys
import unicodedata
from collections import Counter, defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = "/home/node/.devstate/realist-training/analysis/own-index"
RAW = os.path.join(OUT, "raw")
NBHD = os.path.join(RAW, "nbhd_mid_3cities.csv.gz")
ZLOW = os.path.join(RAW, "zip_low_3cities.csv.gz")
ZHIGH = os.path.join(RAW, "zip_high_3cities.csv.gz")
ZMID = "/home/node/.devstate/realist-training/analysis/combined-signals/raw/zhvi_zip_3cities.csv.gz"
STORE = os.path.join(ROOT, "store")
WEB = os.path.join(ROOT, "web", "public", "data")
CITIES = ("philadelphia", "nyc", "chicago")
ZCITY = {("PA", "Philadelphia"): "philadelphia", ("NY", "New York"): "nyc", ("IL", "Chicago"): "chicago"}
BOROUGH = {"Kings County": "Brooklyn", "Queens County": "Queens", "Richmond County": "Staten Island",
           "Bronx County": "Bronx", "New York County": "Manhattan"}
SEED = 20261130
DISC = list(range(2001, 2017))
CONF = list(range(2017, 2025))
SUBS = {"2017-19": [2017, 2018, 2019], "2020-22": [2020, 2021, 2022], "2023-24": [2023, 2024]}
GAPS = (0, 3, 6, 12)
LAST = 2026 * 12 + 9          # 2026-10, the last month in the Zillow files
SHORT_FROM = 2005 * 12        # a series whose first value is after Dec 2004 counts as a short history
BAR = 0.15


# ------------------------------------------------------------------------------------------------ small helpers
def mi(s):
    return int(s[:4]) * 12 + int(s[5:7]) - 1


def mstr(i):
    return f"{i // 12}-{i % 12 + 1:02d}"


def dec(y):
    return y * 12 + 11


def median(v):
    s = sorted(v)
    n = len(s)
    return None if n == 0 else (s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2)


def r3(x):
    return None if x is None else round(x, 3)


def pct_ranks(v):
    """Percentile ranks (r - 0.5) / n, ties averaged."""
    n = len(v)
    order = sorted(range(n), key=lambda i: v[i])
    r = [0.0] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and v[order[j + 1]] == v[order[i]]:
            j += 1
        avg = (i + j) / 2 + 1
        for k in range(i, j + 1):
            r[order[k]] = (avg - 0.5) / n
        i = j + 1
    return r


class Cell:
    """One city-origin: percentile ranks of k variables (sufficient statistics), plus the top-minus-bottom fifth of
    the raw outcome (last variable) by the variable `tb_col`."""
    __slots__ = ("n", "s", "c", "tb", "key")

    def __init__(self, cols, outcome_raw=None, tb_col=0, key=None, ranked=False):
        k = len(cols)
        n = len(cols[0])
        ranks = cols if ranked else [pct_ranks(c) for c in cols]
        self.n = n
        self.key = key
        self.s = [sum(c) for c in ranks]
        self.c = [[sum(ranks[a][i] * ranks[b][i] for i in range(n)) for b in range(k)] for a in range(k)]
        self.tb = None
        if outcome_raw is not None:
            top = [outcome_raw[i] for i in range(n) if ranks[tb_col][i] > 0.8]
            bot = [outcome_raw[i] for i in range(n) if ranks[tb_col][i] <= 0.2]
            if top and bot:
                self.tb = sum(top) / len(top) - sum(bot) / len(bot)


def corr_matrix(cells):
    n = sum(c.n for c in cells)
    if not cells or n < 4:
        return None
    k = len(cells[0].s)
    S = [sum(c.s[a] for c in cells) for a in range(k)]
    C = [[sum(c.c[a][b] for c in cells) - S[a] * S[b] / n for b in range(k)] for a in range(k)]
    return [[C[a][b] / math.sqrt(C[a][a] * C[b][b]) if C[a][a] > 0 and C[b][b] > 0 else 0.0 for b in range(k)]
            for a in range(k)]


def rho(cells, a=0, b=-1):
    R = corr_matrix(cells)
    return None if R is None else R[a][b]


def partial(cells, a, b, c):
    """Partial correlation of a and b given c, from the pooled rank correlation matrix."""
    R = corr_matrix(cells)
    if R is None:
        return None
    rab, rac, rbc = R[a][b], R[a][c], R[b][c]
    return (rab - rac * rbc) / math.sqrt(max(1e-12, (1 - rac ** 2) * (1 - rbc ** 2)))


def tb_mean(cells):
    v = [c.tb for c in cells if c.tb is not None]
    return sum(v) / len(v) if v else None


def per_origin_t(vals):
    v = [x for x in vals if x is not None]
    n = len(v)
    if n < 2:
        return None
    m = sum(v) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in v) / (n - 1))
    tq = {1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571, 6: 2.447, 7: 2.365, 8: 2.306, 9: 2.262, 10: 2.228,
          11: 2.201, 12: 2.179, 13: 2.16, 14: 2.145, 15: 2.131}.get(n - 1, 2.0)
    return [round(m, 3), round(m - tq * sd / math.sqrt(n), 3), round(m + tq * sd / math.sqrt(n), 3)]


def boot(groups, fn, B=2000, rng=None):
    """groups: per city, a list of resampling units (origins, or areas); resampled with replacement within each group;
    fn(list of units) -> number. Returns dict point, lo, hi (percentile 95%), p (two-sided, floor 1/(B+1)), se."""
    rng = rng or random.Random(SEED)
    flat = [x for g in groups for x in g]
    point = fn(flat)
    vals = []
    for _ in range(B):
        sample = []
        for g in groups:
            if g:
                sample += [g[rng.randrange(len(g))] for _ in range(len(g))]
        v = fn(sample)
        if v is not None:
            vals.append(v)
    if point is None or not vals:
        return {"point": point, "lo": None, "hi": None, "p": None, "se": None}
    vals.sort()
    lo, hi = vals[int(0.025 * len(vals))], vals[min(len(vals) - 1, int(0.975 * len(vals)))]
    p = max(1 / (B + 1), 2 * min(sum(1 for v in vals if v <= 0), sum(1 for v in vals if v >= 0)) / len(vals))
    m = sum(vals) / len(vals)
    se = math.sqrt(sum((v - m) ** 2 for v in vals) / max(1, len(vals) - 1))
    return {"point": point, "lo": lo, "hi": hi, "p": min(1.0, p), "se": se}


def holm(ps):
    """ps: dict name -> p (None skipped). Holm-adjusted p."""
    items = sorted(((k, p) for k, p in ps.items() if p is not None), key=lambda kv: kv[1])
    m = len(items)
    out, run = {}, 0.0
    for i, (k, p) in enumerate(items):
        run = max(run, min(1.0, (m - i) * p))
        out[k] = run
    return out


def fisher_mde(n):
    """Smallest correlation detected 80% of the time, two-sided 0.05, Fisher z."""
    return None if n <= 4 else math.tanh((1.96 + 0.8416) / math.sqrt(n - 3))


def fmt(b, nd=3):
    if b is None or b.get("point") is None:
        return "n/a"
    lo = "?" if b["lo"] is None else round(b["lo"], nd)
    hi = "?" if b["hi"] is None else round(b["hi"], nd)
    p = "" if b.get("p") is None else f" p {b['p']:.3g}"
    return f"{round(b['point'], nd)} [{lo}, {hi}]{p}"


# ------------------------------------------------------------------------------------------------ Zillow files
def load_zillow(path, kind):
    """city -> {unit: {month index: ln value}}. kind 'nbhd': unit = RegionName (NYC: 'Name|Borough');
    kind 'zip': unit = 5-digit ZIP."""
    out = {c: {} for c in CITIES}
    with gzip.open(path, "rt", newline="", encoding="utf-8") as f:
        rd = csv.reader(f)
        head = next(rd)
        ix = {h: i for i, h in enumerate(head)}
        mcols = [(i, mi(h[:7])) for i, h in enumerate(head) if h[:2] in ("19", "20") and len(h) == 10]
        for r in rd:
            city = ZCITY.get((r[ix["State"]], r[ix["City"]]))
            if not city:
                continue
            name = r[ix["RegionName"]]
            if kind == "zip":
                name = name.zfill(5)
            elif city == "nyc":
                name = f"{name}|{BOROUGH.get(r[ix['CountyName']], r[ix['CountyName']])}"
            s = {}
            for i, m in mcols:
                v = r[i]
                if v not in ("", None):
                    x = float(v)
                    if x > 0:
                        s[m] = math.log(x)
            if s:
                out[city][name] = s
    return out


# ------------------------------------------------------------------------------------------------ name matching
QUALIFIERS = {"north", "south", "east", "west", "central", "upper", "lower", "heights"}


def norm(s):
    """Lower case, accents and punctuation removed, '&' -> 'and', a leading 'the' dropped, spaces collapsed."""
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    s = s.lower().replace("&", " and ")
    s = re.sub(r"['’.]", "", s)
    s = re.sub(r"[^a-z0-9]+", " ", s).strip()
    if s.startswith("the "):
        s = s[4:]
    return s


def tokens(s):
    return tuple(sorted(norm(s).split()))


def match_names(site, zillow):
    """site: {area key: display name}; zillow: list of Zillow names (already restricted to the same city/borough).

    Tiers, in order (the first that applies wins; nothing fuzzy):
      exact      normalised names equal (the key's name part or the display name)
      words      same words in another order ("Mount Airy East" = "East Mount Airy")
      part       the site name is a Zillow name plus a qualifier: "(59-79)", or a trailing -North/Upper/... word
                 (the site area is a part of the Zillow neighbourhood; siblings share its reading)
      ambiguous  a combined site name ("A/B", "A - B", "A-B") whose parts are not one Zillow name: falls back to ZIP
      none       no rule applies: falls back to ZIP
    Returns {area key: {"tier", "zillow": [names]}}."""
    by_norm = defaultdict(list)
    by_tok = defaultdict(list)
    for z in zillow:
        by_norm[norm(z)].append(z)
        by_tok[tokens(z)].append(z)
    out = {}
    for key, disp in site.items():
        names = [key.split("|")[0], disp]
        hit = None
        for nm in names:
            if by_norm.get(norm(nm)):
                hit = ("exact", by_norm[norm(nm)])
                break
        if not hit:
            for nm in names:
                if by_tok.get(tokens(nm)):
                    hit = ("words", by_tok[tokens(nm)])
                    break
        if not hit:
            for nm in names:
                parts = [p for p in re.split(r"\s*/\s*|\s+-\s+", nm) if p.strip()]
                if len(parts) > 1:
                    found = [by_norm[norm(p)][0] for p in parts if by_norm.get(norm(p))]
                    if found:
                        hit = ("ambiguous", found)
                        break
                base = re.sub(r"\s*\(.*\)\s*$", "", nm).strip()
                if base != nm and by_norm.get(norm(base)):
                    hit = ("part", by_norm[norm(base)])
                    break
                if "-" in nm:
                    head, tail = nm.split("-", 1)
                    if by_norm.get(norm(head)):
                        if by_norm.get(norm(tail)):
                            hit = ("ambiguous", by_norm[norm(head)] + by_norm[norm(tail)])
                        else:
                            hit = ("part", by_norm[norm(head)])
                        break
                w = norm(nm).split()
                if len(w) > 1 and w[-1] in QUALIFIERS and by_norm.get(" ".join(w[:-1])):
                    hit = ("part", by_norm[" ".join(w[:-1])])
                    break
        out[key] = {"tier": hit[0] if hit else "none", "zillow": hit[1] if hit else []}
    return out


def edit_distance(a, b):
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


# ------------------------------------------------------------------------------------------------ site areas
def site_areas(city):
    d = json.load(open(os.path.join(WEB, city, "areas.json")))
    return {a["key"]: a["name"] for a in d["areas"]}


def store_files(city):
    base = os.path.join(STORE, city)
    out = []
    for y in sorted(os.listdir(base)):
        if y.isdigit():
            out += [os.path.join(base, y, f) for f in sorted(os.listdir(os.path.join(base, y))) if f.endswith(".csv.gz")]
    return out


def read_lookup(name, cols):
    out = {}
    with gzip.open(os.path.join(STORE, "_lookups", f"{name}.csv.gz"), "rt", encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            out[r["key"]] = tuple(r.get(c, "") for c in cols)
    return out


def iter_sales(city, cols):
    """Unique sales (latest file wins, as the engine's store), yielding tuples of the requested columns. Streams."""
    seen = set()
    for p in reversed(store_files(city)):
        with gzip.open(p, "rt", encoding="utf-8", newline="") as f:
            for r in csv.DictReader(f):
                if r["id"] in seen:
                    continue
                seen.add(r["id"])
                yield tuple(r[c] for c in cols)


def area_zip_mix(city, since="2019-01"):
    """{area key: Counter(zip -> sales)} from the store (Philadelphia: area from the cached neighbourhood lookup)."""
    mix = defaultdict(Counter)
    if city == "philadelphia":
        nb = read_lookup("philadelphia_neighborhood", ["area"])
        for parcel, z, date in iter_sales(city, ["parcel", "zip", "date"]):
            a = nb.get(parcel, ("",))[0]
            if a and z and date >= since:
                mix[f"{a}|"][z[:5]] += 1
    else:
        for area, group, z, date in iter_sales(city, ["area", "group", "zip", "date"]):
            if area and z and date >= since:
                mix[f"{area}|{group}"][z[:5]] += 1
    return mix


# ------------------------------------------------------------------------------------------------ match command
def cmd_match():
    nb = load_zillow(NBHD, "nbhd")
    zp = load_zillow(ZMID, "zip")
    res = {}
    lines = []
    P = lambda *a: (lines.append(" ".join(str(x) for x in a)), print(*a, flush=True))
    for city in CITIES:
        site = site_areas(city)
        mix = area_zip_mix(city)
        names = list(nb[city])
        if city == "nyc":
            m = {}
            for bor in sorted({k.split("|")[1] for k in site}):
                zs = [n.split("|")[0] for n in names if n.split("|")[1] == bor]
                sub = {k: v for k, v in site.items() if k.split("|")[1] == bor}
                for k, v in match_names(sub, zs).items():
                    m[k] = {"tier": v["tier"], "zillow": [f"{z}|{bor}" for z in v["zillow"]]}
        else:
            m = match_names(site, names)
        used = {z for v in m.values() if v["tier"] in ("exact", "words", "part") for z in v["zillow"]}
        unused = sorted(set(names) - used)
        # near misses (reported, never used): an unmatched site name within 2 edits of an unused Zillow name
        near = []
        for k, v in m.items():
            if v["tier"] in ("none", "ambiguous"):
                nk = norm(site[k] if city != "nyc" else k.split("|")[0])
                for z in unused:
                    if city == "nyc" and z.split("|")[1] != k.split("|")[1]:
                        continue
                    d = edit_distance(nk, norm(z.split("|")[0]))
                    if 0 < d <= 2:
                        near.append([k, z, d])
        # plausibility: does the matched neighbourhood's 12-month change track its area's main ZIP better than other
        # ZIPs? (percentile of the main ZIP among all city ZIPs by correlation of 12-month changes, 2005-2026)
        def ch12(s):
            return {t: s[t] - s[t - 12] for t in s if t - 12 in s and t >= 2005 * 12}

        def corr(a, b):
            ks = [t for t in a if t in b]
            if len(ks) < 36:
                return None
            x = [a[t] for t in ks]; y = [b[t] for t in ks]
            mx, my = sum(x) / len(x), sum(y) / len(y)
            sxy = sum((p - mx) * (q - my) for p, q in zip(x, y))
            sxx = sum((p - mx) ** 2 for p in x); syy = sum((q - my) ** 2 for q in y)
            return sxy / math.sqrt(sxx * syy) if sxx > 0 and syy > 0 else None

        zch = {z: ch12(s) for z, s in zp[city].items()}
        areas = {}
        plaus = []
        for k, v in m.items():
            zm = mix.get(k, Counter())
            tot = sum(zm.values())
            main = zm.most_common(1)[0][0] if zm else None
            a = {"name": site[k], "tier": v["tier"], "zillow": v["zillow"], "sales": tot, "main_zip": main,
                 "main_zip_share": round(zm[main] / tot, 3) if main else None,
                 "zips": dict(zm.most_common(6)), "main_zip_in_zillow": main in zp[city]}
            if v["tier"] in ("exact", "words", "part") and main in zch and len(v["zillow"]) == 1:
                nch = ch12(nb[city][v["zillow"][0]])
                cs = {z: corr(nch, c) for z, c in zch.items()}
                cs = {z: c for z, c in cs.items() if c is not None}
                if main in cs and len(cs) > 3:
                    pr = sum(1 for c in cs.values() if c < cs[main]) / (len(cs) - 1)
                    a["main_zip_corr"] = round(cs[main], 3)
                    a["main_zip_corr_pctile"] = round(pr, 3)
                    plaus.append(pr)
            areas[k] = a
        tiers = Counter(v["tier"] for v in m.values())
        zillow_used = Counter(z for v in m.values() if v["tier"] in ("exact", "words", "part") for z in v["zillow"])
        res[city] = {"site_areas": len(site), "zillow_nbhds": len(names), "tiers": dict(tiers),
                     "zillow_matched": len(used), "zillow_unmatched": len(unused),
                     "zillow_shared_by_several_areas": {z: n for z, n in zillow_used.items() if n > 1},
                     "near_misses_not_used": near, "unmatched_zillow": unused,
                     "plausibility_median_pctile": r3(median(plaus)), "plausibility_n": len(plaus),
                     "plausibility_share_top_quarter": r3(sum(1 for p in plaus if p >= 0.75) / len(plaus)) if plaus else None,
                     "areas": areas}
        P(f"== {city}: site areas {len(site)}, Zillow neighbourhoods {len(names)}; tiers {dict(tiers)}")
        P(f"   Zillow neighbourhoods used {len(used)}, unused {len(unused)}; shared by several areas "
          f"{res[city]['zillow_shared_by_several_areas']}")
        P(f"   near misses (NOT used; spelling variants for a human to confirm): {near}")
        P(f"   plausibility (matched neighbourhood vs its area's main ZIP, percentile among city ZIPs by correlation of "
          f"12-month changes): median {res[city]['plausibility_median_pctile']}, share >= 0.75: "
          f"{res[city]['plausibility_share_top_quarter']} (n {len(plaus)})")
        for t in ("part", "ambiguous", "none"):
            P(f"   {t}: " + "; ".join(f"{site[k]} -> {v['zillow']}" if v["zillow"] else site[k]
                                       for k, v in sorted(m.items()) if v["tier"] == t))
        low = [(site[k], a["zillow"], a.get("main_zip_corr_pctile")) for k, a in areas.items()
               if a.get("main_zip_corr_pctile") is not None and a["main_zip_corr_pctile"] < 0.5]
        P(f"   matched pairs whose main ZIP is below the city median by correlation (check by hand): {low}")
    os.makedirs(OUT, exist_ok=True)
    json.dump(res, open(os.path.join(OUT, "matches.json"), "w"), indent=1)
    open(os.path.join(OUT, "match_summary.txt"), "w").write("\n".join(lines) + "\n")


def load_matches():
    return json.load(open(os.path.join(OUT, "matches.json")))


def nbhd_zip(city, matches):
    """Matched Zillow neighbourhood -> (assigned ZIP, tier): the main ZIP (by sales since 2019) of the site area(s) it
    matches; a neighbourhood matched by several areas takes the main ZIP of their pooled sales."""
    pooled = defaultdict(Counter)
    tier = {}
    for k, a in matches[city]["areas"].items():
        if a["tier"] in ("exact", "words", "part"):
            for z in a["zillow"]:
                pooled[z].update(a["zips"])
                tier[z] = a["tier"] if tier.get(z) in (None, a["tier"]) else "part"
    return {z: (c.most_common(1)[0][0], tier[z]) for z, c in pooled.items() if c}


# ------------------------------------------------------------------------------------------------ describe command
def cmd_describe():
    """How smooth / derived the neighbourhood series are. No signal-outcome relationship is computed here."""
    nb = load_zillow(NBHD, "nbhd")
    zp = load_zillow(ZMID, "zip")
    matches = load_matches()
    out = {}
    lines = []
    P = lambda *a: (lines.append(" ".join(str(x) for x in a)), print(*a, flush=True))
    for city in CITIES:
        S = nb[city]
        first = {u: min(s) for u, s in S.items()}
        last = {u: max(s) for u, s in S.items()}
        gaps = {u: (max(s) - min(s) + 1) - len(s) for u, s in S.items()}
        # linear stretches: months where the second difference of ln value is ~0 (straight-line fill)
        lin = {}
        for u, s in S.items():
            ms = sorted(s)
            d2 = [s[ms[i + 1]] - 2 * s[ms[i]] + s[ms[i - 1]] for i in range(1, len(ms) - 1)
                  if ms[i + 1] - ms[i - 1] == 2]
            lin[u] = sum(1 for x in d2 if abs(x) < 1e-7) / len(d2) if d2 else None
        nz = nbhd_zip(city, matches)
        # vs assigned ZIP: correlation and SD of the difference of 12-month changes, Dec 2005 - Oct 2026
        sim, sdd = [], []
        for u, (z, _) in nz.items():
            if z not in zp[city] or u not in S:
                continue
            a, b = S[u], zp[city][z]
            ks = [t for t in range(2005 * 12, LAST + 1) if all(x in a and x in b for x in (t, t - 12))]
            if len(ks) < 36:
                continue
            x = [100 * (a[t] - a[t - 12]) for t in ks]
            y = [100 * (b[t] - b[t - 12]) for t in ks]
            mx, my = sum(x) / len(x), sum(y) / len(y)
            c = sum((p - mx) * (q - my) for p, q in zip(x, y)) / math.sqrt(
                sum((p - mx) ** 2 for p in x) * sum((q - my) ** 2 for q in y))
            sim.append(c)
            sdd.append(math.sqrt(sum((p - q - (mx - my)) ** 2 for p, q in zip(x, y)) / len(x)))
        # pairs of neighbourhoods assigned the same ZIP: correlation of their 12-month changes
        byz = defaultdict(list)
        for u, (z, _) in nz.items():
            if u in S:
                byz[z].append(u)
        pair_c = []
        for z, us in byz.items():
            for i in range(len(us)):
                for j in range(i + 1, len(us)):
                    a, b = S[us[i]], S[us[j]]
                    ks = [t for t in range(2005 * 12, LAST + 1) if all(x in a and x in b for x in (t, t - 12))]
                    if len(ks) < 36:
                        continue
                    x = [a[t] - a[t - 12] for t in ks]; y = [b[t] - b[t - 12] for t in ks]
                    mx, my = sum(x) / len(x), sum(y) / len(y)
                    pair_c.append(sum((p - mx) * (q - my) for p, q in zip(x, y)) / math.sqrt(
                        sum((p - mx) ** 2 for p in x) * sum((q - my) ** 2 for q in y)))
        # cross-section, per December 2017-2024: share of the variance of neighbourhood 12-month change that lies
        # WITHIN assigned ZIPs (neighbourhood minus its ZIP's change) vs between them
        within = []
        for y in CONF:
            t = dec(y)
            rows = [(100 * (S[u][t] - S[u][t - 12]), 100 * (zp[city][z][t] - zp[city][z][t - 12]))
                    for u, (z, _) in nz.items() if u in S and z in zp[city]
                    and all(x in S[u] for x in (t, t - 12)) and all(x in zp[city][z] for x in (t, t - 12))]
            if len(rows) > 5:
                tot = [a for a, _ in rows]
                dif = [a - b for a, b in rows]
                vt = sum((a - sum(tot) / len(tot)) ** 2 for a in tot) / len(tot)
                vd = sum((a - sum(dif) / len(dif)) ** 2 for a in dif) / len(dif)
                within.append(vd / vt if vt > 0 else None)
        within = [w for w in within if w is not None]
        # distinct ZIPs among matched neighbourhoods
        o = {"nbhds": len(S), "first_after_2004": sum(1 for v in first.values() if v >= SHORT_FROM),
             "first_after_2016": sum(1 for v in first.values() if v > dec(2016) - 12),
             "first_after_2023": sum(1 for v in first.values() if v > dec(2023) - 12),
             "ending_before_2026_10": sum(1 for v in last.values() if v < LAST),
             "with_internal_gaps": sum(1 for v in gaps.values() if v > 0),
             "median_linear_share": r3(median([v for v in lin.values() if v is not None])),
             "nbhds_over_10pct_linear": sum(1 for v in lin.values() if v is not None and v > 0.10),
             "matched_with_zip": len(nz), "assigned_zips": len(byz),
             "nbhd_vs_zip_corr_12m_median": r3(median(sim)), "nbhd_vs_zip_corr_ge_0_95": sum(1 for c in sim if c >= 0.95),
             "nbhd_vs_zip_corr_n": len(sim),
             "nbhd_minus_zip_12m_rms_pp_median": r3(median(sdd)),
             "same_zip_pairs": len(pair_c), "same_zip_pair_corr_median": r3(median(pair_c)),
             "same_zip_pairs_corr_ge_0_98": sum(1 for c in pair_c if c >= 0.98),
             "within_zip_variance_share_median_2017_24": r3(median(within)),
             "within_zip_variance_share_by_year": [r3(w) for w in within]}
        out[city] = o
        P(f"== {city}: {o}")
    json.dump(out, open(os.path.join(OUT, "describe.json"), "w"), indent=1)
    open(os.path.join(OUT, "describe_summary.txt"), "w").write("\n".join(lines) + "\n")


# ------------------------------------------------------------------------------------------------ Part 1 tests
def ch(s, a, b):
    return 100 * (s[b] - s[a]) if a in s and b in s else None


def short(s, min_first):
    return min_first is not None and min(s) > min_first


def raw_momentum(S, years, g, min_first=None):
    """Per origin: (year, [M, Y]) over units with signal and outcome; Y relative to the city median unit."""
    out = []
    for y in years:
        t = dec(y)
        if t + g + 12 > LAST:
            continue
        M, Y = [], []
        for u, s in S.items():
            if short(s, min_first):
                continue
            m, o = ch(s, t - 12, t), ch(s, t + g, t + g + 12)
            if m is not None and o is not None:
                M.append(m); Y.append(o)
        if len(M) >= 8:
            mY = median(Y)
            out.append((y, [M, [v - mY for v in Y]]))
    return out


def raw_beyond(S, Z, nz, years, g, min_first=None):
    """Per origin over matched neighbourhoods with an assigned ZIP: (year, [M_zip, M_nbhd, Y_nbhd], [rel S, rel Y]).
    Y_nbhd relative to the median matched neighbourhood; rel = neighbourhood minus its ZIP (signal and outcome)."""
    out = []
    for y in years:
        t = dec(y)
        if t + g + 12 > LAST:
            continue
        rows = []
        for u, (z, _) in nz.items():
            if u not in S or z not in Z or short(S[u], min_first):
                continue
            mn, on = ch(S[u], t - 12, t), ch(S[u], t + g, t + g + 12)
            mz, oz = ch(Z[z], t - 12, t), ch(Z[z], t + g, t + g + 12)
            if None not in (mn, on, mz, oz):
                rows.append((mz, mn, on, oz))
        if len(rows) >= 8:
            mY = median([r[2] for r in rows])
            out.append((y, [[r[0] for r in rows], [r[1] for r in rows], [r[2] - mY for r in rows]],
                        [[r[1] - r[0] for r in rows], [r[2] - r[3] for r in rows]]))
    return out


def raw_tier(Zm, Zl, Zh, years, g, min_first=None):
    """Per origin over ZIPs with mid, low and high series: (year, [M, TD, Y]); TD = low-tier minus high-tier 12-month
    change (pp)."""
    out = []
    for y in years:
        t = dec(y)
        if t + g + 12 > LAST:
            continue
        rows = []
        for z, s in Zm.items():
            if z not in Zl or z not in Zh:
                continue
            if min_first is not None and max(min(s), min(Zl[z]), min(Zh[z])) > min_first:
                continue
            m, o = ch(s, t - 12, t), ch(s, t + g, t + g + 12)
            lo, hi = ch(Zl[z], t - 12, t), ch(Zh[z], t - 12, t)
            if None not in (m, o, lo, hi):
                rows.append((m, lo - hi, o))
        if len(rows) >= 8:
            mY = median([r[2] for r in rows])
            out.append((y, [[r[0] for r in rows], [r[1] for r in rows], [r[2] - mY for r in rows]]))
    return out


def cells_of(raw, tb_col=0, shuffle_col=None, rng=None, idx=1):
    """Cells from raw per-origin rows (column list at position idx); optionally shuffle one column within origin."""
    out = []
    for r in raw:
        cols = [list(c) for c in r[idx]]
        if shuffle_col is not None:
            rng.shuffle(cols[shuffle_col])
        out.append(Cell(cols, cols[-1], tb_col=tb_col, key=r[0]))
    return out


def simple_stats(groups, B, rng, a=0, b=-1, sign=1):
    """groups {city: cells}: oriented rank correlation a->b per city (origin bootstrap) and pooled, tb, per origin."""
    out = {}
    for city, cells in groups.items():
        if not cells:
            continue
        per = {c.key: r3(sign * rho([c], a, b)) for c in cells}
        out[city] = {"rho": boot([cells], lambda c: sign * rho(c, a, b), B, rng),
                     "tb": boot([cells], lambda c: sign * tb_mean(c), B, rng),
                     "origins": len(cells), "n": sum(c.n for c in cells), "t_int": per_origin_t(list(per.values())),
                     "per_origin": per}
    allc = [g for g in groups.values() if g]
    if len(allc) > 1:
        out["pooled"] = {"rho": boot(allc, lambda c: sign * rho(c, a, b), B, rng),
                         "tb": boot(allc, lambda c: sign * tb_mean(c), B, rng),
                         "origins": sum(len(g) for g in allc), "n": sum(c.n for g in allc for c in g)}
    return out


def sub_stats(groups, fn):
    pooled, by_city = {}, {}
    for name, ys in SUBS.items():
        cs = [c for g in groups.values() for c in g if c.key in ys]
        pooled[name] = r3(fn(cs)) if cs else None
    for city, g in groups.items():
        by_city[city] = {}
        for name, ys in SUBS.items():
            cs = [c for c in g if c.key in ys]
            by_city[city][name] = r3(fn(cs)) if cs else None
    return {"pooled": pooled, "by_city": by_city}


def sim_cells(counts, r, rng, partial_ctrl=None):
    """Simulated cells: per origin n units; X, Y with true correlation r. With partial_ctrl=(c, b): columns
    [C, X, Y] where corr(X, C) = c, corr(Y, C) = b and the partial correlation of X and Y given C is r."""
    cells = []
    for k, n in enumerate(counts):
        if partial_ctrl is None:
            X, Y = [], []
            for _ in range(n):
                x = rng.gauss(0, 1)
                X.append(x); Y.append(r * x + math.sqrt(max(0.0, 1 - r * r)) * rng.gauss(0, 1))
            cells.append(Cell([X, Y], None, key=k))
        else:
            c, b = partial_ctrl
            C, X, Y = [], [], []
            for _ in range(n):
                cc, u, e = rng.gauss(0, 1), rng.gauss(0, 1), rng.gauss(0, 1)
                C.append(cc)
                X.append(c * cc + math.sqrt(max(0.0, 1 - c * c)) * u)
                w = r * math.sqrt(max(0.0, 1 - b * b))
                Y.append(b * cc + w * u + math.sqrt(max(0.0, 1 - b * b - w * w)) * e)
            cells.append(Cell([C, X, Y], None, key=k))
    return cells


def power(counts_by_city, rule, rng, runs=200, grid=None, partial_ctrl=None):
    """Smallest true r on the grid at which `rule(cells_by_city, rng)` (-> number of cities passing) passes >= 80%.
    counts_by_city {city: [n per origin]}. Returns {r: share} up to the first r reaching 0.8."""
    grid = grid or [round(0.025 * i, 3) for i in range(1, 21)]
    res = {}
    for r in grid:
        ok = 0
        for _ in range(runs):
            sim = {city: sim_cells(cn, r, rng, (partial_ctrl or {}).get(city)) for city, cn in counts_by_city.items()}
            ok += rule(sim, rng)
        res[r] = ok / runs
        if res[r] >= 0.8:
            break
    first = next((r for r, s in res.items() if s >= 0.8), None)
    return {"mde": first, "curve": res}


def cmd_zillow(B=2000, RUNS=200):
    rng = random.Random(SEED)
    nb = load_zillow(NBHD, "nbhd")
    zm = load_zillow(ZMID, "zip")
    zl = load_zillow(ZLOW, "zip")
    zh = load_zillow(ZHIGH, "zip")
    matches = load_matches()
    nzs = {c: nbhd_zip(c, matches) for c in CITIES}
    R = {"replication": {}, "C1": {}, "C2": {}, "placebo": {}, "power": {}}
    lines = []
    P = lambda *a: (lines.append(" ".join(str(x) for x in a)), print(*a, flush=True))
    MF = {"all": None, "long": SHORT_FROM - 1}

    # ---- 1b.1 replication: momentum at neighbourhood grain, beside ZIP grain
    P("== PART 1b.1: momentum at Zillow NEIGHBOURHOOD grain (units = all Zillow neighbourhoods), beside ZIP grain")
    for hist, mf in MF.items():
        for g in GAPS:
            if hist == "long" and g not in (3, 12):
                continue
            for grain, src in (("nbhd", nb), ("zip", zm)):
                for per, years in (("disc", DISC), ("conf", CONF)):
                    groups = {c: cells_of(raw_momentum(src[c], years, g, mf)) for c in CITIES}
                    st = simple_stats(groups, B if per == "conf" else 500, rng)
                    R["replication"][f"{grain}|{hist}|g{g}|{per}"] = st
                    if per == "conf":
                        st["subperiods"] = sub_stats(groups, lambda cs: rho(cs))
                        P(f"-- {grain:4s} {hist:4s} gap {g:2d} conf: " + " | ".join(
                            f"{c} {fmt(st[c]['rho'])} tb {fmt(st[c]['tb'], 2)} n {st[c]['origins']}/{st[c]['n']}"
                            for c in list(CITIES) + ["pooled"] if c in st))
                        P(f"      sub-periods pooled {st['subperiods']['pooled']}")
                        if hist == "all" and g == 3:
                            for c in CITIES:
                                P(f"      {c} per origin {st[c]['per_origin']} t-int {st[c]['t_int']}")
    st = R["replication"]["nbhd|all|g3|conf"]
    n_ok = sum(1 for c in CITIES if st[c]["rho"]["point"] >= BAR and st[c]["rho"]["lo"] > 0)
    sp = sum(1 for v in st["subperiods"]["pooled"].values() if v is not None and v > 0)
    R["replication"]["verdict"] = {"cities": n_ok, "subperiods_positive": sp, "holds": n_ok >= 2 and sp >= 2}
    P(f"   VERDICT neighbourhood-grain momentum: cities passing {n_ok}, sub-periods positive {sp} -> "
      f"{'holds' if n_ok >= 2 and sp >= 2 else 'does not hold'}")

    # ---- 1b.2 C1: does the neighbourhood's own momentum add beyond its ZIP's?
    P("\n== PART 1b.2 (C1): neighbourhood momentum beyond its ZIP's (matched neighbourhoods, assigned ZIP)")
    c1raw = {}
    for hist, mf in MF.items():
        for g in GAPS:
            if hist == "long" and g not in (3, 12):
                continue
            raws = {c: raw_beyond(nb[c], zm[c], nzs[c], CONF, g, mf) for c in CITIES}
            if hist == "all" and g == 3:
                c1raw = raws
            ga = {c: cells_of(raws[c], tb_col=1) for c in CITIES}
            gr = {c: cells_of(raws[c], tb_col=0, idx=2) for c in CITIES}
            out = {}
            for c in CITIES:
                if not ga[c]:
                    continue
                out[c] = {"partial": boot([ga[c]], lambda cs: partial(cs, 1, 2, 0), B, rng),
                          "rho_nbhd": r3(rho(ga[c], 1, 2)), "rho_zip": r3(rho(ga[c], 0, 2)),
                          "rho_nbhd_zip": r3(rho(ga[c], 0, 1)),
                          "rel_rho": boot([gr[c]], lambda cs: rho(cs, 0, 1), B, rng),
                          "rel_tb_pp": boot([gr[c]], tb_mean, B, rng),
                          "origins": len(ga[c]), "n": sum(x.n for x in ga[c]),
                          "per_origin_partial": {x.key: r3(partial([x], 1, 2, 0)) for x in ga[c]}}
            allc = [v for v in ga.values() if v]
            out["pooled"] = {"partial": boot(allc, lambda cs: partial(cs, 1, 2, 0), B, rng),
                             "rel_rho": boot([v for v in gr.values() if v], lambda cs: rho(cs, 0, 1), B, rng),
                             "rel_tb_pp": boot([v for v in gr.values() if v], tb_mean, B, rng)}
            out["subperiods"] = sub_stats(ga, lambda cs: partial(cs, 1, 2, 0))
            out["subperiods_rel"] = sub_stats(gr, lambda cs: rho(cs, 0, 1))
            R["C1"][f"{hist}|g{g}"] = out
            P(f"-- {hist:4s} gap {g:2d}: " + " | ".join(
                f"{c} partial {fmt(out[c]['partial'])} (nbhd {out[c]['rho_nbhd']}, zip {out[c]['rho_zip']}, "
                f"nbhd~zip {out[c]['rho_nbhd_zip']}) rel {fmt(out[c]['rel_rho'])} rel tb {fmt(out[c]['rel_tb_pp'], 2)} "
                f"n {out[c]['origins']}/{out[c]['n']}" for c in CITIES if c in out))
            P(f"      pooled partial {fmt(out['pooled']['partial'])} rel {fmt(out['pooled']['rel_rho'])} "
              f"rel tb {fmt(out['pooled']['rel_tb_pp'], 2)}; sub-periods partial {out['subperiods']['pooled']} "
              f"rel {out['subperiods_rel']['pooled']}")
            if hist == "all" and g == 3:
                for c in CITIES:
                    if c in out:
                        P(f"      {c} per-origin partial {out[c]['per_origin_partial']}")

    # ---- 1c C2: tier divergence
    P("\n== PART 1c (C2): tier divergence TD = low-tier minus high-tier 12-month change, same ZIP")
    disc = {c: cells_of(raw_tier(zm[c], zl[c], zh[c], DISC, 3), tb_col=1) for c in CITIES}
    drho = {c: rho(disc[c], 1, 2) for c in CITIES if disc[c]}
    sign = 1 if sum(drho.values()) / len(drho) >= 0 else -1
    R["C2"]["discovery"] = {"rho": {c: r3(v) for c, v in drho.items()}, "direction": sign,
                            "rho_M": {c: r3(rho(disc[c], 0, 2)) for c in CITIES if disc[c]},
                            "zips": {c: max((x.n for x in disc[c]), default=0) for c in CITIES}}
    P(f"   discovery rho(TD) {R['C2']['discovery']['rho']} -> direction {sign:+d}; rho(M) same origins "
      f"{R['C2']['discovery']['rho_M']}; ZIPs {R['C2']['discovery']['zips']}")
    c2raw = {}
    for hist, mf in MF.items():
        for g in GAPS:
            if hist == "long" and g not in (3, 12):
                continue
            raws = {c: raw_tier(zm[c], zl[c], zh[c], CONF, g, mf) for c in CITIES}
            if hist == "all" and g == 3:
                c2raw = raws
            gc = {c: cells_of(raws[c], tb_col=1) for c in CITIES}
            out = {}
            for c in CITIES:
                if not gc[c]:
                    continue
                o = {"rho": boot([gc[c]], lambda cs: sign * rho(cs, 1, 2), B, rng),
                     "rho_M": boot([gc[c]], lambda cs: rho(cs, 0, 2), B, rng),
                     "diff": boot([gc[c]], lambda cs: sign * rho(cs, 1, 2) - rho(cs, 0, 2), B, rng),
                     "partial": boot([gc[c]], lambda cs: sign * partial(cs, 1, 2, 0), B, rng),
                     "tb_pp": boot([gc[c]], lambda cs: sign * tb_mean(cs), B, rng),
                     "rho_TD_M": r3(rho(gc[c], 0, 1)),
                     "origins": len(gc[c]), "n": sum(x.n for x in gc[c]),
                     "per_origin": {x.key: r3(sign * rho([x], 1, 2)) for x in gc[c]}}
                pd_ = o["diff"]["p"] if o["diff"]["point"] > 0 else 1.0
                pp_ = o["partial"]["p"] if o["partial"]["point"] > 0 else 1.0
                o["p_imp"] = min(1.0, 2 * min(pd_, pp_))
                out[c] = o
            allc = [v for v in gc.values() if v]
            out["pooled"] = {"rho": boot(allc, lambda cs: sign * rho(cs, 1, 2), B, rng),
                             "partial": boot(allc, lambda cs: sign * partial(cs, 1, 2, 0), B, rng),
                             "tb_pp": boot(allc, lambda cs: sign * tb_mean(cs), B, rng)}
            out["subperiods"] = sub_stats(gc, lambda cs: sign * rho(cs, 1, 2))
            out["subperiods_partial"] = sub_stats(gc, lambda cs: sign * partial(cs, 1, 2, 0))
            R["C2"][f"{hist}|g{g}"] = out
            P(f"-- {hist:4s} gap {g:2d}: " + " | ".join(
                f"{c} rho {fmt(out[c]['rho'])} (M {round(out[c]['rho_M']['point'], 3)}) partial|M {fmt(out[c]['partial'])} "
                f"diff {fmt(out[c]['diff'])} p_imp {out[c]['p_imp']:.3g} tb {fmt(out[c]['tb_pp'], 2)} TD~M {out[c]['rho_TD_M']} "
                f"n {out[c]['origins']}/{out[c]['n']}" for c in CITIES if c in out))
            P(f"      pooled rho {fmt(out['pooled']['rho'])} partial {fmt(out['pooled']['partial'])} tb "
              f"{fmt(out['pooled']['tb_pp'], 2)}; sub-periods rho {out['subperiods']['pooled']} partial "
              f"{out['subperiods_partial']['pooled']}")
            if hist == "all" and g == 3:
                for c in CITIES:
                    if c in out:
                        P(f"      {c} per origin {out[c]['per_origin']}")

    # ---- placebo: shuffle the signal within city-origin, the rule re-run (unadjusted p < 0.05: an upper bound on
    # the false-pass rate of the Holm-adjusted rule)
    P("\n== PLACEBO (signal shuffled within city-origin; 300-resample bootstraps; unadjusted p)")
    PB = 300
    fp = {"replication": 0, "C1": 0, "C2_i_ii": 0, "C2_all": 0}
    nbraw = {c: raw_momentum(nb[c], CONF, 3) for c in CITIES}
    null_c1, null_c2 = [], []
    for run in range(RUNS):
        prng = random.Random(SEED + 1 + run)
        g1 = {c: cells_of(nbraw[c], shuffle_col=0, rng=prng) for c in CITIES}
        ok = 0
        for c in CITIES:
            b = boot([g1[c]], lambda cs: rho(cs), PB, prng)
            ok += b["point"] >= BAR and b["lo"] > 0
        sp = sum(1 for ys in SUBS.values() if (rho([x for g in g1.values() for x in g if x.key in ys]) or 0) > 0)
        fp["replication"] += ok >= 2 and sp >= 2
        g2 = {c: cells_of(c1raw[c], tb_col=1, shuffle_col=1, rng=prng) for c in CITIES if c1raw[c]}
        ok = 0
        for c, cs_ in g2.items():
            b = boot([cs_], lambda cs: partial(cs, 1, 2, 0), PB, prng)
            null_c1.append(b["point"])
            ok += b["point"] >= 0.10 and b["p"] < 0.05
        sp = sum(1 for ys in SUBS.values()
                 if (partial([x for g in g2.values() for x in g if x.key in ys], 1, 2, 0) or 0) > 0)
        fp["C1"] += ok >= 2 and sp >= 2
        g3 = {c: cells_of(c2raw[c], tb_col=1, shuffle_col=1, rng=prng) for c in CITIES if c2raw[c]}
        ok_i, ok_iii = 0, 0
        for c, cs_ in g3.items():
            b = boot([cs_], lambda cs: sign * rho(cs, 1, 2), PB, prng)
            null_c2.append(b["point"])
            ok_i += b["point"] >= BAR and b["lo"] > 0 and b["p"] < 0.05
            d = boot([cs_], lambda cs: sign * rho(cs, 1, 2) - rho(cs, 0, 2), PB, prng)
            pa = boot([cs_], lambda cs: sign * partial(cs, 1, 2, 0), PB, prng)
            pimp = min(1.0, 2 * min(d["p"] if d["point"] > 0 else 1.0, pa["p"] if pa["point"] > 0 else 1.0))
            ok_iii += pimp < 0.05
        sp = sum(1 for ys in SUBS.values() if (sign * (rho([x for g in g3.values() for x in g if x.key in ys], 1, 2) or 0)) > 0)
        fp["C2_i_ii"] += ok_i >= 2 and sp >= 2
        fp["C2_all"] += ok_i >= 2 and sp >= 2 and ok_iii >= 2
    R["placebo"] = {"runs": RUNS, "false_pass": {k: v / RUNS for k, v in fp.items()},
                    "C1_partial_null": {"mean": r3(sum(null_c1) / len(null_c1)), "lo": r3(sorted(null_c1)[int(0.025 * len(null_c1))]),
                                        "hi": r3(sorted(null_c1)[int(0.975 * len(null_c1))])},
                    "C2_rho_null": {"mean": r3(sum(null_c2) / len(null_c2)), "lo": r3(sorted(null_c2)[int(0.025 * len(null_c2))]),
                                    "hi": r3(sorted(null_c2)[int(0.975 * len(null_c2))])}}
    P(f"   {R['placebo']}")

    # ---- power
    P("\n== POWER (smallest true correlation passing the city-count part of the rule in >= 80% of 200 runs)")
    m = {"philadelphia": 5, "nyc": 3, "chicago": 3}

    def rule_simple(sim, prng, bar=BAR, part=False, holm_m=True):
        ok = 0
        for c, cs_ in sim.items():
            if part:
                b = boot([cs_], lambda cs: partial(cs, 1, 2, 0), PB, prng)
                ok += b["point"] >= 0.10 and b["p"] < 0.05 / m[c]
            else:
                b = boot([cs_], lambda cs: rho(cs), PB, prng)
                ok += b["point"] >= bar and b["lo"] > 0 and b["p"] < 0.05 / (m[c] if holm_m else 1)
        return ok >= 2

    cnt_nb = {c: [len(r[1][0]) for r in nbraw[c]] for c in CITIES}
    cnt_c1 = {c: [len(r[1][0]) for r in c1raw[c]] for c in CITIES if c1raw[c]}
    cnt_c2 = {c: [len(r[1][0]) for r in c2raw[c]] for c in CITIES if c2raw[c]}
    ctrl_c1 = {}
    for c in cnt_c1:
        cs_ = cells_of(c1raw[c], tb_col=1)
        ctrl_c1[c] = (rho(cs_, 0, 1), rho(cs_, 0, 2))
    ctrl_c2 = {}
    for c in cnt_c2:
        cs_ = cells_of(c2raw[c], tb_col=1)
        ctrl_c2[c] = (rho(cs_, 0, 1), rho(cs_, 0, 2))
    prng = random.Random(SEED + 999)
    R["power"]["replication_rule_i"] = power(cnt_nb, lambda s, r_: rule_simple(s, r_, holm_m=False), prng, runs=RUNS)
    R["power"]["C1_partial"] = power(cnt_c1, lambda s, r_: rule_simple(s, r_, part=True), prng, runs=RUNS,
                                     partial_ctrl=ctrl_c1)
    R["power"]["C2_rule_i"] = power(cnt_c2, lambda s, r_: rule_simple(s, r_), prng, runs=RUNS)

    def rule_imp(sim, prng):
        ok = 0
        for c, cs_ in sim.items():
            pa = boot([cs_], lambda cs: partial(cs, 1, 2, 0), PB, prng)
            ok += pa["point"] > 0 and min(1.0, 2 * pa["p"]) < 0.05 / m[c]
        return ok >= 2

    R["power"]["C2_rule_iii_partial"] = power(cnt_c2, rule_imp, prng, runs=RUNS, partial_ctrl=ctrl_c2)
    R["power"]["controls"] = {"C1 (corr nbhd~zip M, corr zip M~Y)": {c: [r3(a), r3(b)] for c, (a, b) in ctrl_c1.items()},
                              "C2 (corr TD~M, corr M~Y)": {c: [r3(a), r3(b)] for c, (a, b) in ctrl_c2.items()}}
    for k, v in R["power"].items():
        P(f"   {k}: {v}")

    json.dump(R, open(os.path.join(OUT, "zillow_results.json"), "w"), indent=1, default=str)
    open(os.path.join(OUT, "zillow_summary.txt"), "w").write("\n".join(lines) + "\n")


# ------------------------------------------------------------------------------------------------ Part 3 counts
def to_area(values, weights, min_cover=0.5):
    """Sales-weighted mean of ZIP values for one area (engine rent rule: 50%+ of sales in ZIPs with a value)."""
    total = sum(weights.values())
    have = {z: n for z, n in weights.items() if z in values}
    w = sum(have.values())
    if not total or w / total < min_cover:
        return None
    return sum(values[z] * n for z, n in have.items()) / w


def cmd_page():
    """Readings each option would give the site's areas at the latest month: how many areas get one, from how many
    distinct sources, how many distinct whole-percent values, and how fresh."""
    nb = load_zillow(NBHD, "nbhd")
    zp = load_zillow(ZMID, "zip")
    matches = load_matches()
    t = LAST
    out = {}
    lines = []
    P = lambda *a: (lines.append(" ".join(str(x) for x in a)), print(*a, flush=True))
    for city in CITIES:
        areas = matches[city]["areas"]
        zm = {z: ch(s, t - 12, t) for z, s in zp[city].items() if ch(s, t - 12, t) is not None}
        opt_zip, opt_nb, src_zip, src_nb, tiers = {}, {}, {}, {}, Counter()
        for k, a in areas.items():
            v = to_area(zm, a["zips"])
            if v is not None:
                opt_zip[k] = v
                src_zip[k] = "zipmix:" + ",".join(sorted(z for z in a["zips"] if z in zm))
            zn = a["zillow"][0] if a["tier"] in ("exact", "words", "part") and len(a["zillow"]) == 1 else None
            if zn and zn in nb[city] and ch(nb[city][zn], t - 12, t) is not None:
                opt_nb[k] = ch(nb[city][zn], t - 12, t)
                src_nb[k] = "nbhd:" + zn
                tiers["neighbourhood (" + a["tier"] + ")"] += 1
            elif k in opt_zip:
                opt_nb[k] = opt_zip[k]
                src_nb[k] = src_zip[k]
                tiers["ZIP fallback"] += 1
            else:
                tiers["none"] += 1
        main_zip = {k: a["main_zip"] for k, a in areas.items() if a["main_zip"] in zm}
        o = {"areas": len(areas), "month": mstr(t),
             "zip_mix": {"areas": len(opt_zip), "distinct_sources": len(set(src_zip.values())),
                         "distinct_whole_pct": len({round(v) for v in opt_zip.values()})},
             "main_zip_only": {"areas": len(main_zip), "distinct_sources": len(set(main_zip.values())),
                               "distinct_whole_pct": len({round(zm[z]) for z in main_zip.values()})},
             "nbhd_then_zip": {"areas": len(opt_nb), "distinct_sources": len(set(src_nb.values())),
                               "distinct_whole_pct": len({round(v) for v in opt_nb.values()}), "by_source": dict(tiers)}}
        own = os.path.join(OUT, f"index_{city}.json")
        if os.path.exists(own):
            d = json.load(open(own))
            for kind, lag in (("annual", 1), ("half", 2)):
                lev = d["levels"][f"TD|area|{kind}"]
                e = mi({"philadelphia": "2026-07", "chicago": "2026-04"}[city])   # last complete month of sales
                last = (sum(1 for y in range(2019, 2030) if y * 12 + 11 <= e) if kind == "annual" else
                        sum(1 for h in range(40) if 2019 * 12 + 6 * h + 5 <= e)) - 1
                vals = {}
                for k, v in lev.items():
                    u, p = k.rsplit("#", 1)
                    if int(p) == last:
                        prev = lev.get(f"{u}#{last - lag}")
                        mn = 20 if kind == "annual" else 10
                        if prev and v[1] >= mn and prev[1] >= mn:
                            vals[u] = 100 * (v[0] - prev[0])
                o[f"own_TD_{kind}"] = {"areas": len(vals), "distinct_whole_pct": len({round(v) for v in vals.values()}),
                                       "last_period_index": last}
        out[city] = o
        P(f"== {city}: {o}")
    json.dump(out, open(os.path.join(OUT, "page_counts.json"), "w"), indent=1)
    open(os.path.join(OUT, "page_counts.txt"), "w").write("\n".join(lines) + "\n")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "match":
        cmd_match()
    elif cmd == "describe":
        cmd_describe()
    elif cmd == "page":
        cmd_page()
    elif cmd == "zillow":
        cmd_zillow(int(sys.argv[2]) if len(sys.argv) > 2 else 2000, int(sys.argv[3]) if len(sys.argv) > 3 else 200)
    else:
        print(__doc__)
