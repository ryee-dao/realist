"""Run with python3 -B tools/codex_rent_value.py discovery, then confirmation."""
import argparse
import csv
import gzip
import json
import random
from pathlib import Path
from statistics import fmean

ROOT = Path("/home/node/.devstate/realist-training/analysis")
OUT = ROOT / "codex-review"
CITIES = (("PA", "Philadelphia"), ("NY", "New York"), ("IL", "Chicago"))


def load(metric, dates):
    path = ROOT / "combined-signals/raw" / f"{metric}_zip_3cities.csv.gz"
    with gzip.open(path, "rt", newline="") as stream:
        records = csv.DictReader(stream)
        columns = [k for k in records.fieldnames if k[:7] in dates]
        result = {}
        for row in records:
            city = row["State"], row["City"]
            if city in CITIES:
                key = city[1], row["RegionName"].zfill(5)
                assert key not in result
                result[key] = {k[:7]: float(row[k]) for k in columns if row[k]}
        return result


def groups_for(city, year, prices, rents):
    march = f"{year}-03"
    ordered = []
    for key, series in prices.items():
        if key[0] != city:
            continue
        rent = rents.get(key, {}).get(march, 0)
        past, now, start, end = (series.get(d, 0) for d in
                                (f"{year-1}-03", march, f"{year}-06", f"{year+1}-06"))
        if min(rent, past, now, start, end) > 0:
            ordered.append((now / past, key[1], 12 * rent / now, 100 * (end / start - 1)))
    buckets = [[], [], []]
    for i, (_, zipcode, ratio, growth) in enumerate(sorted(ordered)):
        buckets[3 * i // len(ordered)].append((ratio, zipcode, growth))
    return [[v for _, _, v in sorted(bucket)] for bucket in buckets]


def spread(groups, rng=None):
    gaps = []
    for outcomes in groups:
        ordered = outcomes if rng is None else rng.sample(outcomes, len(outcomes))
        n = len(ordered) // 5
        gaps.append(fmean(ordered[-n:]) - fmean(ordered[:n]))
    return fmean(gaps)


def run(phase):
    discovery = phase == "discovery"
    years = range(2016, 2020) if discovery else range(2021, 2026)
    dates = {d for y in years for d in
             (f"{y-1}-03", f"{y}-03", f"{y}-06", f"{y+1}-06")}
    prices = load("zhvi", dates)
    rents = load("zori", {f"{y}-03" for y in years})
    cells, rows, annual = [], [], {}
    for year in years:
        gaps = []
        for _, city in CITIES:
            groups = groups_for(city, year, prices, rents)
            gap = None
            if min(map(len, groups)) >= 5:
                gap = spread(groups)
                gaps.append(gap)
                cells.append(groups)
            rows.append(dict(year=year, city=city, n=sum(map(len, groups)), gap=gap))
        if len(gaps) == len(CITIES):
            annual[year] = fmean(gaps)
    average = fmean(annual.values()) if annual else None
    result = dict(cells=rows, annual=annual, mean=average)
    if discovery:
        result["selected"] = average is not None and average > 0
    else:
        selected = json.loads((OUT / "discovery.json").read_text())["selected"]
        city_means = {city: fmean(r["gap"] for r in rows if r["city"] == city and
                                  r["year"] in annual) for _, city in CITIES} if annual else {}
        rng = random.Random(20261201)
        complete = len(annual) == len(years)
        if complete:
            null = [fmean(spread(groups, rng) for groups in cells) for _ in range(999)]
            p = (1 + sum(v >= average for v in null)) / 1000
            result.update(placebo_mean=fmean(null), placebo_p=p)
        result.update(city_means=city_means, passed=bool(selected and complete and average >= 2
                      and sum(v > 0 for v in city_means.values()) >= 2
                      and sum(v > 0 for v in annual.values()) >= 4 and p <= .05))
    (OUT / f"{phase}.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("phase", choices=["discovery", "confirmation"])
    run(parser.parse_args().phase)
