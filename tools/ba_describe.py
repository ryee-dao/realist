#!/usr/bin/env python3
"""Buyer-attention study, step 2: describe the three-city hotness extract (no price outcomes touched).

  python3 -I tools/ba_describe.py <out_dir>      # reads <out_dir>/hot_3cities.csv, writes <out_dir>/describe.txt
"""
import csv
import json
import math
import os
import sys
from collections import Counter, defaultdict

CITIES = ("philadelphia", "nyc", "chicago")
FIELDS = ("hotness_rank", "hotness_score", "supply_score", "demand_score", "median_days_on_market",
          "page_view_count_per_property_yy", "page_view_count_per_property_vs_us", "page_view_count_per_property_mm",
          "median_listing_price")


def num(v):
    try:
        x = float(v)
        return x if math.isfinite(x) else None
    except (TypeError, ValueError):
        return None


def mi(m):
    return int(m[:4]) * 12 + int(m[4:6]) - 1


def mname(i):
    return f"{i // 12:04d}{i % 12 + 1:02d}"


def pct_ranks(xs):
    n = len(xs)
    order = sorted(range(n), key=lambda i: xs[i])
    r = [0.0] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        for k in range(i, j + 1):
            r[order[k]] = ((i + j) / 2 + 0.5) / n
        i = j + 1
    return r


def pearson(a, b):
    n = len(a)
    if n < 3:
        return None
    ma, mb = sum(a) / n, sum(b) / n
    va = sum((x - ma) ** 2 for x in a)
    vb = sum((y - mb) ** 2 for y in b)
    if va <= 0 or vb <= 0:
        return None
    return sum((x - ma) * (y - mb) for x, y in zip(a, b)) / math.sqrt(va * vb)


def spearman(a, b):
    return pearson(pct_ranks(a), pct_ranks(b))


def median(xs):
    s = sorted(xs)
    n = len(s)
    return None if not n else (s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2)


def q(xs, p):
    s = sorted(xs)
    return s[int(p * (len(s) - 1))] if s else None


def load(outdir):
    D = defaultdict(dict)   # (city, zip) -> {month index: row}
    with open(os.path.join(outdir, "hot_3cities.csv"), encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            D[(r["city"], r["postal_code"])][mi(r["month_date_yyyymm"])] = r
    return D


def avg3(series, t, field):
    vals = [num(series[m][field]) for m in (t, t - 1, t - 2) if m in series]
    vals = [v for v in vals if v is not None]
    return sum(vals) / len(vals) if len(vals) == 3 else None


def main(outdir):
    D = load(outdir)
    with open(os.path.join(outdir, "national_month.json"), encoding="utf-8") as f:
        nat = json.load(f)
    L = []
    p = L.append
    months = sorted({m for s in D.values() for m in s})
    p(f"Months {mname(months[0])}..{mname(months[-1])} ({len(months)}); city ZIP universe (Zillow ZHVI) {nat['city_zip_counts']}")
    p("National: rows per month min/median/max " + str((min(v['rows'] for v in nat['months'].values()),
      median([v['rows'] for v in nat['months'].values()]), max(v['rows'] for v in nat['months'].values())))
      + "; max hotness_rank ~ rows each month -> ranks are NATIONAL (re-rank within city).")
    p("")
    # coverage by city and year (Dec snapshot + average monthly)
    for city in CITIES:
        zs = [z for (c, z) in D if c == city]
        p(f"== {city}: {len(zs)} ZIPs ever present (of {nat['city_zip_counts'][city]} in ZHVI)")
        per_m = Counter()
        flag1 = Counter()
        pv_ok = Counter()
        for (c, z), s in D.items():
            if c != city:
                continue
            for m, r in s.items():
                per_m[m] += 1
                flag1[m] += r["quality_flag"] == "1"
                pv_ok[m] += num(r["page_view_count_per_property_vs_us"]) is not None and num(r["page_view_count_per_property_yy"]) is not None
        line = []
        for y in range(2017, 2027):
            ms = [m for m in per_m if m // 12 == y]
            if ms:
                line.append(f"{y}: rows/mo {min(per_m[m] for m in ms)}-{max(per_m[m] for m in ms)}, "
                            f"flag1 {sum(flag1[m] for m in ms) / sum(per_m[m] for m in ms):.0%}, "
                            f"pv-yy present {sum(pv_ok[m] for m in ms) / sum(per_m[m] for m in ms):.0%}")
        for x in line:
            p("   " + x)
        # gaps: months missing inside a ZIP's span
        spans = []
        gapz = 0
        for (c, z), s in D.items():
            if c != city:
                continue
            ms = sorted(s)
            span = ms[-1] - ms[0] + 1
            spans.append(len(ms))
            gapz += span != len(ms)
        p(f"   months present per ZIP: min {min(spans)} median {median(spans)} max {max(spans)}; ZIPs with interior gaps {gapz}/{len(spans)}")
    p("")
    # missingness per field
    allrows = [r for s in D.values() for r in s.values()]
    p("Field missing share (all three cities, all months): " + ", ".join(
        f"{k} {sum(num(r[k]) is None for r in allrows) / len(allrows):.1%}" for k in FIELDS))
    # quality flag in practice
    f1 = [r for r in allrows if r["quality_flag"] == "1"]
    f0 = [r for r in allrows if r["quality_flag"] == "0"]
    p(f"quality_flag: 1 on {len(f1)}/{len(allrows)} rows ({len(f1) / len(allrows):.0%}); values {Counter(r['quality_flag'] for r in allrows)}")
    for k in ("page_view_count_per_property_yy", "page_view_count_per_property_mm", "median_days_on_market_yy",
              "median_listing_price_yy", "demand_score"):
        a = [abs(num(r[k])) for r in f1 if num(r[k]) is not None]
        b = [abs(num(r[k])) for r in f0 if num(r[k]) is not None]
        p(f"   |{k}| median flag1 {median(a) if a else None:.3f} vs flag0 {median(b) if b else None:.3f}; "
          f"90th pct {q(a, .9):.3f} vs {q(b, .9):.3f}")
    # flag persistence: share of flag-1 rows whose ZIP is flagged next month
    pers = []
    for s in D.values():
        for m, r in s.items():
            if r["quality_flag"] == "1" and m + 1 in s:
                pers.append(s[m + 1]["quality_flag"] == "1")
    p(f"   flag persistence: P(flag next month | flag now) {sum(pers) / len(pers):.2f}")
    # value distribution of the primary candidate fields
    for k in ("page_view_count_per_property_yy", "page_view_count_per_property_vs_us", "demand_score", "hotness_score"):
        v = [num(r[k]) for r in allrows if num(r[k]) is not None]
        p(f"   {k}: p01 {q(v, .01):.3f} p25 {q(v, .25):.3f} median {q(v, .5):.3f} p75 {q(v, .75):.3f} p99 {q(v, .99):.3f}")
    p("")
    # noise: within-city rank stability over lags, single month vs 3-month average
    p("Within-city rank stability (Spearman of ZIP values at t vs t+lag, median over t; Dec origins and all months):")
    cands = {"pv_vs_us": "page_view_count_per_property_vs_us", "pv_yy": "page_view_count_per_property_yy",
             "demand": "demand_score", "supply": "supply_score", "hotness": "hotness_score", "dom": "median_days_on_market"}
    for name, k in cands.items():
        for mode in ("1m", "3m"):
            res = {}
            for lag in (1, 3, 12):
                rhos = defaultdict(list)
                for city in CITIES:
                    ser = {z: s for (c, z), s in D.items() if c == city}
                    for t in months:
                        if t + lag > months[-1]:
                            continue
                        a, b = [], []
                        for z, s in ser.items():
                            if mode == "1m":
                                x = num(s[t][k]) if t in s else None
                                y = num(s[t + lag][k]) if t + lag in s else None
                            else:
                                x, y = avg3(s, t, k), avg3(s, t + lag, k)
                            if x is not None and y is not None:
                                a.append(x)
                                b.append(y)
                        if len(a) >= 10:
                            r = spearman(a, b)
                            if r is not None:
                                rhos[city].append(r)
                res[lag] = {c: round(median(v), 2) if v else None for c, v in rhos.items()}
            p(f"   {name:9s} {mode}: lag1 {res[1]}  lag3 {res[3]}  lag12 {res[12]}")
    # derived: is the primary candidate (pv_yy ratio vs US) just pv_yy? check relationship with each other
    p("")
    p("Cross-sectional Spearman (within city, pooled median over months) between candidate fields:")
    pairs = [("page_view_count_per_property_yy", "page_view_count_per_property_vs_us"),
             ("page_view_count_per_property_yy", "demand_score"),
             ("page_view_count_per_property_vs_us", "demand_score"), ("demand_score", "hotness_score"),
             ("demand_score", "median_days_on_market"), ("page_view_count_per_property_yy", "median_listing_price_yy")]
    for a, b in pairs:
        out = {}
        for city in CITIES:
            rs = []
            for t in months:
                xs, ys = [], []
                for (c, z), s in D.items():
                    if c == city and t in s:
                        x, y = num(s[t][a]), num(s[t][b])
                        if x is not None and y is not None:
                            xs.append(x)
                            ys.append(y)
                if len(xs) >= 10:
                    r = spearman(xs, ys)
                    if r is not None:
                        rs.append(r)
            out[city] = round(median(rs), 2) if rs else None
        p(f"   {a} ~ {b}: {out}")
    # how demand_score relates to national rank of page views (documented: demand = views per property)
    with open(os.path.join(outdir, "describe.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(L) + "\n")
    print("\n".join(L))


if __name__ == "__main__":
    main(sys.argv[1])
