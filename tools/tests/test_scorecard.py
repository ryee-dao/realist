import json
import os
import random
import tempfile
import unittest
from pathlib import Path

from tools import scorecard as S


def home(i, value=100000, low=80000, high=125000, asking=100000, parcel=True):
    return {"addressKey": f"{100 + i}|MAIN ST||19100", "parcel": f"P{i}" if parcel else None, "area": "X|",
            "asking": asking, "firstSeen": "2026-11-20", "homeType": "Single family",
            "estimate": {"kind": "model", "value": value, "low": low, "high": high, "position": "in", "vsPct": 0.0,
                         "withheld": None, "shown": True}, "noEstimate": None}


def sale(i, price, date="2027-02-01", parcel=True):
    return {"id": f"s{i}-{date}", "date": date, "month": date[:7], "price": price, "parcel": f"P{i}" if parcel else "",
            "address": f"{100 + i} Main St", "zip": "19100", "key": "X|", "type": "Single family"}


def synthetic_snapshot(homes, date="2026-11-28", rule=None):
    snap = {"format": 1, "kind": "test", "date": date, "cities": {},
            "listings": {"city": "philadelphia", "model": {"statedError": 19.4}, "homes": homes},
            "photoFindings": None, "provenance": {}}
    return S.finish(snap, rule or json.loads(json.dumps(S.RULE)), date)


class Helpers(unittest.TestCase):
    def test_months_and_days(self):
        self.assertEqual(S.add_months("2026-11-28", 6), "2027-05-28")
        self.assertEqual(S.add_months("2026-11-28", 12), "2027-11-28")
        self.assertEqual(S.add_months("2025-08-31", 6), "2026-02-28")
        self.assertEqual(S.add_days("2027-05-28", 90), "2027-08-26")

    def test_wilson_band_contains_the_target_and_narrows(self):
        lo50, hi50 = S.wilson_band(50)
        lo150, hi150 = S.wilson_band(150)
        self.assertTrue(lo50 < 80 < hi50)
        self.assertTrue(lo50 < lo150 and hi150 < hi50)
        lo, hi = S.wilson(40, 50)
        self.assertTrue(lo < 80 < hi)

    def test_pooled_share_counts_ties_half(self):
        self.assertEqual(S.pooled_share([([2, 3], [1, 2])]), (2 + 1.5) / 4 * 100)
        self.assertIsNone(S.pooled_share([([], [1])]))
        # pooled over cities by pairs, not averaged by city
        self.assertAlmostEqual(S.pooled_share([([5], [1]), ([0, 0], [1, 1])]), 1 / 5 * 100)

    def test_listing_entry_keeps_no_links_sources_or_photos(self):
        card = {"id": "1 MAIN ST 19100", "url": "https://example.com/x", "address": "1 Main St Philadelphia, PA 19100",
                "price": 200000, "source": "SomeSite", "links": [{"source": "SomeSite", "url": "https://example.com/x"}],
                "photo": {"crops": ["https://example.com/p.jpg"], "credit": "SomeSite"}, "quotes": {"a": "text"},
                "firstSeen": "2026-11-24", "area": {"key": "X|"}, "facts": {"homeType": "Single family"},
                "estimate": {"kind": "model", "value": 210000, "low": 150000, "high": 260000, "position": "in", "vsPct": -4.8}}
        e = S.listing_entry(card, "P1")
        blob = json.dumps(e)
        for bad in ("http", "SomeSite", "photo", "quotes", "Philadelphia, PA"):
            self.assertNotIn(bad, blob)
        self.assertEqual(e["addressKey"], "1|MAIN ST||19100")
        self.assertTrue(e["estimate"]["shown"])


class Tiers(unittest.TestCase):
    def areas(self):
        rnd = random.Random(3)
        out = []
        for i in range(20):
            out.append({"key": f"a{i}", "change5y": rnd.uniform(-10, 40), "change5yWeight": rnd.uniform(0.2, 1),
                        "sales12": rnd.randint(20, 400), "yield": rnd.uniform(4, 10), "under50kShare": 5,
                        "violentRate": rnd.uniform(1, 20), "listings": {"active": rnd.randint(1, 50), "newListings": rnd.randint(0, 9)}})
        return out

    def test_tier_shares_and_guard(self):
        areas = self.areas()
        areas[0]["under50kShare"] = 50          # yield flagged: missing, counts as 50 and may not be S
        areas[0].update(change5y=99, sales12=999, listings={"active": 99, "newListings": 99})
        plain = S.area_standings(self.areas())
        self.assertEqual([s["tier"] for s in plain.values()].count("S"), 2)      # 10% of 20
        st = S.area_standings(areas)
        self.assertEqual(st["a0"]["blend"], max(s["blend"] for s in st.values()))
        self.assertEqual([s["tier"] for s in st.values()].count("S"), 1)        # S is not backfilled
        self.assertEqual(st["a0"]["missing"], ["yield"])
        self.assertEqual(st["a0"]["tier"], "A")
        self.assertIsNone(st["a0"]["parts"]["yield"])

    def test_tier_verdicts(self):
        rnd = random.Random(1)
        good = {"c": {f"h{i}": ("A", 5.0 + i * 0.01, 0.0) for i in range(40)} | {f"l{i}": ("D", -5.0 - i * 0.01, 0.0) for i in range(40)}}
        rule = S.RULE
        self.assertEqual(S.verdict_tiers(good, rule, rnd, "repeat")["verdict"], "held")
        flat = S.verdict_tiers(good, rule, rnd, "median")
        self.assertEqual(flat["share"], 50.0)
        self.assertEqual(flat["verdict"], "held")             # the coin-flip statement holds
        bad = {"c": {k: (t, -r, m) for k, (t, r, m) in good["c"].items()}}
        self.assertEqual(S.verdict_tiers(bad, rule, rnd, "repeat")["verdict"], "did not hold")
        few = {"c": {k: v for k, v in list(good["c"].items())[:10]}}
        self.assertEqual(S.verdict_tiers(few, rule, rnd, "repeat")["verdict"], "too few to say")

    def test_growth_verdicts(self):
        rnd = random.Random(2)
        rem = {"c": [(True, 5.0 + i % 3) for i in range(30)] + [(False, 20.0 + i % 5) for i in range(30)]}
        self.assertEqual(S.verdict_growth(rem, S.RULE, rnd)["verdict"], "held")
        rem = {"c": [(True, 20.0 + i % 3) for i in range(30)] + [(False, 5.0 + i % 5) for i in range(30)]}
        self.assertEqual(S.verdict_growth(rem, S.RULE, rnd)["verdict"], "did not hold")
        self.assertEqual(S.verdict_growth({"c": [(True, 1.0)] * 30}, S.RULE, rnd)["verdict"], "too few to say")


class Matching(unittest.TestCase):
    def test_parcel_then_address_window_and_other_deeds(self):
        homes = [home(1), home(2, parcel=False), home(3), home(4)]
        rows = [sale(1, 99000, "2026-11-20"),            # before the snapshot: ignored
                sale(1, 101000, "2027-01-10"), sale(1, 150000, "2027-03-01"),   # first after counts
                sale(2, 97000, "2027-02-01", parcel=False),                     # matched by address
                sale(3, 20000, "2027-02-01"),                                   # 20% of asking: another deed
                sale(4, 100000, "2027-06-01")]                                  # after a 6-month horizon
        sold, counts = S.match_sales(homes, rows, "2026-11-28", "2027-05-28", S.RULE["saleAskBounds"])
        got = {h["addressKey"]: p for h, p, _ in sold}
        self.assertEqual(got, {"101|MAIN ST||19100": 101000, "102|MAIN ST||19100": 97000})
        self.assertEqual(counts, {"matched": 2, "leftOutAsAnotherDeed": 1})


class Pipeline(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out = Path(self.tmp.name)

    def tearDown(self):
        for root, dirs, files in os.walk(self.tmp.name):
            for f in files:
                os.chmod(os.path.join(root, f), 0o644)
        self.tmp.cleanup()

    def make(self, n=40, inside=32):
        homes = [home(i) for i in range(n)]
        rows = [sale(i, 100000 if i < inside else 200000) for i in range(n)]   # 200k: above the range
        snap, text = synthetic_snapshot(homes)
        S.write_snapshot(self.out, snap, text)
        return rows

    def test_snapshot_is_immutable_and_hashed(self):
        self.make()
        d = self.out / "2026-11-28"
        self.assertFalse(os.access(d / "snapshot.json", os.W_OK) and os.geteuid() != 0)
        snap, text = synthetic_snapshot([home(1)])
        with self.assertRaises(FileExistsError):
            S.write_snapshot(self.out, snap, text)
        loaded, _ = S.load_snapshot(self.out, "2026-11-28")
        self.assertEqual(loaded["hash"]["sha256"], S.snapshot_hash(loaded))
        self.assertIn("preregistered 2026-11-28", (d / "preregistration.txt").read_text())

    def test_tampering_is_refused(self):
        self.make()
        d = self.out / "2026-11-28"
        os.chmod(d / "snapshot.json", 0o644)
        snap = json.loads((d / "snapshot.json").read_text())
        snap["listings"]["homes"][0]["estimate"]["high"] = 10 ** 9
        (d / "snapshot.json").write_text(json.dumps(snap))
        with self.assertRaises(S.Refused):
            S.load_snapshot(self.out, "2026-11-28")

    def test_rule_tampering_is_refused(self):
        self.make()
        p = self.out / "2026-11-28" / "preregistration.txt"
        os.chmod(p, 0o644)
        p.write_text(p.read_text() + "\nHeld: always.\n")
        with self.assertRaises(S.Refused):
            S.load_snapshot(self.out, "2026-11-28")

    def test_no_peeking(self):
        rows = self.make()
        rbc = {"philadelphia": rows}
        with self.assertRaises(S.NotDue):
            S.score(self.out, "2026-11-28", "2027-01-15", today="2027-01-15", rows_by_city=rbc)
        with self.assertRaises(S.Refused):
            S.score(self.out, "2026-11-28", "2027-01-15", today="2027-01-15", horizons=[6], rows_by_city=rbc)
        with self.assertRaises(S.Refused):     # --asof in the future
            S.score(self.out, "2026-11-28", "2027-06-01", today="2027-01-15", rows_by_city=rbc)
        done = S.score(self.out, "2026-11-28", "2027-01-15", today="2027-01-15", horizons=[6], preliminary=True, rows_by_city=rbc)
        self.assertEqual(done[0][0]["status"], "preliminary")
        self.assertIsNone(done[0][2])
        self.assertIn("PRELIMINARY", done[0][1])
        self.assertFalse((self.out / "2026-11-28" / "results").exists())

    def test_score_applies_the_rule_and_never_overwrites(self):
        rows = self.make()
        rbc = {"philadelphia": rows}
        done = S.score(self.out, "2026-11-28", "2027-06-01", today="2027-06-01", rows_by_city=rbc)
        self.assertEqual([r["horizonMonths"] for r, _, _ in done], [6])      # 12 months not due: skipped quietly
        res, text, path = done[0]
        self.assertEqual(res["status"], "first read")
        q = res["questions"]
        self.assertEqual(q["Q1 ranges"]["share"], 80.0)
        self.assertEqual(q["Q1 ranges"]["verdict"], "held")
        self.assertEqual(q["Q2 accuracy"]["verdict"], "held")
        self.assertEqual(q["Q2 accuracy"]["askingMiss"], 0.0)
        self.assertTrue(path.exists() and path.with_suffix(".txt").exists())
        with self.assertRaises(S.Refused):
            S.score(self.out, "2026-11-28", "2027-06-01", today="2027-06-01", rows_by_city=rbc)
        final = S.score(self.out, "2026-11-28", "2027-12-01", today="2028-03-01", rows_by_city=rbc)
        status = {r["horizonMonths"]: r["status"] for r, _, _ in final}
        self.assertEqual(status, {6: "final", 12: "first read"})
        twelve = next(r for r, _, _ in final if r["horizonMonths"] == 12)["questions"]
        self.assertEqual(twelve["Q4 tiers, same homes"]["verdict"], "too few to say")
        self.assertEqual(twelve["Q5 greyed 5-year"]["verdict"], "too few to say")

    def test_ranges_too_narrow_and_too_few(self):
        rows = self.make(n=60, inside=20)
        res = S.score(self.out, "2026-11-28", "2027-09-01", today="2027-09-01", horizons=[6], rows_by_city={"philadelphia": rows})[0][0]
        self.assertEqual(res["questions"]["Q1 ranges"]["verdict"], "did not hold")
        self.assertEqual(res["questions"]["Q1 ranges"]["direction"], "ranges too narrow")
        self.assertEqual(res["questions"]["Q2 accuracy"]["verdict"], "did not hold")
        few = S.verdict_range([(home(1), 100000, "2027-01-01")] * 5, S.RULE, random.Random(0))
        self.assertEqual(few["verdict"], "too few to say")

    def test_bargain_question(self):
        rnd = random.Random(4)
        rule = S.RULE
        # asking 10-40% under the estimate; sale tracks the asking price -> no signal
        sold = [(home(i, value=100000 * (1 + (i % 4) / 10), asking=100000), 100000 * (1 + ((i * 7) % 5 - 2) / 100), "2027-01-01") for i in range(60)]
        self.assertEqual(S.verdict_bargain(sold, rule, rnd)["verdict"], "held")
        # sale tracks the estimate -> slope near 1
        sold = [(h, h["estimate"]["value"], d) for h, _, d in sold]
        self.assertEqual(S.verdict_bargain(sold, rule, rnd)["verdict"], "did not hold")



class Signals(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def zhvi_file(self):
        import gzip
        months = ["2025-09-30", "2025-10-31", "2026-09-30", "2026-10-31"]
        lines = ["RegionName,State,City," + ",".join(months)]
        for i in range(12):
            z = f"191{i:02d}"
            lines.append(f"{z},PA,Philadelphia,100,100,{110 + i},{100 + 10 * i}")
        lines.append("19200,PA,Pittsburgh,100,100,100,100")
        lines.append("19111,PA,Philadelphia,100,100,100,")          # no value in the latest month: left out
        p = self.root / "zhvi.csv.gz"
        with gzip.open(p, "wt", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        return p

    def store(self):
        from engine.store import Store
        rows = {f"191{i:02d}": {"month": "2026-10", "demand": float(i), "views_vs_us": 0.1 * i} for i in range(10)}
        rows["19150"] = {"month": "2026-10", "demand": 99.0, "views_vs_us": 2.0}     # outside Zillow's city set
        Store(str(self.root / "store")).write_lookup("philadelphia_attention", rows, ["month", "demand", "views_vs_us"])
        return self.root / "store"

    def test_with_zhvi(self):
        block = S.signal_block(self.store(), self.zhvi_file(), log=lambda m: None)
        ph = block["cities"]["philadelphia"]
        self.assertEqual(block["zhvi"]["file"], "zhvi.csv.gz")
        self.assertEqual(len(block["zhvi"]["sha256"]), 64)
        self.assertEqual(ph["zhviMonth"], "2026-10")
        self.assertEqual(ph["attentionMonth"], "2026-10")
        self.assertEqual(ph["zipSet"], "zillow-city")
        self.assertNotIn("19150", ph["zips"])
        self.assertNotIn("19111", ph["zips"])
        self.assertEqual(ph["zips"]["19103"]["momentum12"], 30.0)
        self.assertEqual(ph["zips"]["19103"]["zhvi"], 130)
        self.assertEqual(ph["zips"]["19100"]["attentionLevel"], "low")
        self.assertEqual(ph["zips"]["19109"]["attentionLevel"], "high")
        self.assertIsNone(ph["zips"]["19110"]["attention"])               # in the city, no attention figure

    def test_without_zhvi_skips_cleanly(self):
        said = []
        block = S.signal_block(self.store(), self.root / "missing.csv.gz", log=said.append)
        ph = block["cities"]["philadelphia"]
        self.assertIsNone(block["zhvi"]["file"])
        self.assertEqual(ph["zipSet"], "attention-lookup")
        self.assertIn("19150", ph["zips"])
        self.assertIsNone(ph["zips"]["19103"]["momentum12"])
        self.assertTrue(said)
        self.assertEqual(S.signal_block(self.store(), "none", log=said.append)["zhvi"]["file"], None)

    def test_area_entries_carry_attention_and_price_level(self):
        areas = [{"key": f"A{i}", "name": f"A{i}", "median12": 100000 + i * 1000, "sales12": 50, "zips": ["19103"],
                  "buyerAttention": float(i), "buyerCompetition": "high" if i > 7 else "typical"} for i in range(10)]
        block = S.city_block({"through": "2026-10", "areas": areas})
        e = {a["key"]: a for a in block["areas"]}
        self.assertEqual(e["A9"]["buyerCompetition"], "high")
        self.assertEqual(e["A9"]["buyerAttention"], 9.0)
        self.assertEqual(e["A9"]["priceLevel"], "high")
        self.assertEqual(e["A0"]["priceLevel"], "low")
        self.assertEqual(e["A0"]["zips"], ["19103"])

    def test_rule_text(self):
        text = S.preregistration_text(S.RULE, "2026-12-01", 19.4)
        self.assertIn("Q6 buyer attention", text)
        self.assertIn("Q8 price level", text)
        old = {k: v for k, v in S.RULE.items() if not k.startswith("signal")}
        self.assertNotIn("Q6", S.preregistration_text(old, "2026-12-01", 19.4))


if __name__ == "__main__":
    unittest.main()
