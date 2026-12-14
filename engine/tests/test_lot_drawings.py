import json
import math
import re
import tempfile
import unittest
from pathlib import Path

from engine import lot_drawings as ld
from engine.http import FetchError

FIXTURES = Path(__file__).parent / "fixtures" / "lots"
LAT, LON = 39.95, -75.16
PATH = re.compile(r"^(M\d+ \d+( L\d+ \d+)+ Z ?)+$")


def square(cx, cy, half):
    """A square ring (lon, lat) around metres (cx, cy) east and north of (LAT, LON)."""
    kx = ld.M_PER_DEG * math.cos(math.radians(LAT))
    return [(LON + (cx + dx) / kx, LAT + (cy + dy) / ld.M_PER_DEG)
            for dx, dy in ((-half, -half), (half, -half), (half, half), (-half, half))]


def row_houses(n=600):
    """n narrow lots (5 m by 20 m) packed around the point, like a dense row-house block."""
    kx = ld.M_PER_DEG * math.cos(math.radians(LAT))
    rings = []
    for i in range(n):
        col, row = i % 50, i // 50
        x0, y0 = -125 + col * 5, -120 + row * 20
        rings.append([(LON + x / kx, LAT + y / ld.M_PER_DEG)
                      for x, y in ((x0, y0), (x0 + 5, y0), (x0 + 5, y0 + 20), (x0, y0 + 20))])
    return rings


def card(i, lat=LAT, lon=LON, day=1):
    c = {"id": f"{i} TEST ST 19100", "date": f"2026-12-{day:02d}"}
    if lat is not None:
        c.update(lat=lat, lon=lon)
    return c


class FakeClient:
    """Answers every query with a Carto-shaped list of squares; counts the calls."""
    def __init__(self, answer=None, error=None):
        self.calls, self.answer, self.error = 0, answer, error

    def get_json(self, url, params, headers=None):
        self.calls += 1
        if self.error:
            raise self.error
        if self.answer is not None:
            return self.answer
        rings = [square(0, 0, 8), square(30, 0, 8), square(0, 40, 8)]
        return {"type": "FeatureCollection", "features": [
            {"type": "Feature", "geometry": {"type": "Polygon", "coordinates": [r + r[:1]]}} for r in rings]}


class Pipeline(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "data"
        self.store = Path(self.tmp.name) / "store"
        self.store.mkdir()
        self.logs = []

    def tearDown(self):
        self.tmp.cleanup()

    def cards(self, cards):
        path = self.root / "philadelphia" / "listing-cards.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"city": "philadelphia", "cards": cards}))
        return path

    def run_refresh(self, client, **kw):
        return ld.refresh(self.root, ["philadelphia"], str(self.store), client=client, log=self.logs.append,
                          pause=lambda s: None, **kw)["philadelphia"]

    def lots(self):
        return json.loads((self.root / "philadelphia" / ld.FILE).read_text())


class TestParse(unittest.TestCase):
    def test_parse_each_source(self):
        for city, source in ld.SOURCES.items():
            with self.subTest(city=city):
                rings = source.parse(json.loads((FIXTURES / f"{city}.json").read_text()))
                self.assertGreaterEqual(len(rings), 10)
                for ring in rings:
                    self.assertGreaterEqual(len(ring), 3)
                    self.assertTrue(all(-180 <= x <= 180 and -90 <= y <= 90 for x, y in ring))

    def test_parse_rejects_html(self):
        html = (FIXTURES / "error.html").read_text()
        for source in ld.SOURCES.values():
            with self.assertRaises(FetchError):
                source.parse(html)


class TestHomeParcel(unittest.TestCase):
    def test_home_parcel_contains(self):
        rings = [square(-40, 0, 8), square(40, 0, 8), square(0, 0, 8)]
        self.assertEqual(ld.home_parcel(rings, LAT, LON), 2)

    def test_home_parcel_near(self):
        self.assertEqual(ld.home_parcel([square(18, 0, 8)], LAT, LON), 0)     # edge 10 m east
        self.assertIsNone(ld.home_parcel([square(38, 0, 8)], LAT, LON))       # edge 30 m east


class TestDraw(unittest.TestCase):
    def bbox(self, path):
        nums = [int(n) for n in re.findall(r"\d+", path)]
        xs, ys = nums[0::2], nums[1::2]
        return min(xs), min(ys), max(xs), max(ys)

    def test_draw_home_centred_north_up(self):
        rings = [square(0, 0, 8), square(0, 60, 8)]
        d = ld.draw(rings, 0, LAT, LON)
        x0, y0, x1, y1 = self.bbox(d["home"])
        self.assertTrue(x0 <= 660 <= x1 and y0 <= 480 <= y1)
        self.assertLess(self.bbox(d["near"])[3], y0)          # the ring to the north sits above the home

    def test_draw_size_cap(self):
        rings = row_houses(600)
        d = ld.draw(rings, ld.home_parcel(rings, LAT, LON), LAT, LON)
        self.assertLessEqual(len(d["home"]) + len(d["near"]), 3000)
        self.assertTrue(d["near"])

    def test_draw_integer_paths(self):
        rings = row_houses(600) + [square(0, 0, 3)]
        d = ld.draw(rings, ld.home_parcel(rings, LAT, LON), LAT, LON)
        self.assertRegex(d["home"], PATH)
        self.assertRegex(d["near"], PATH)

    def test_draw_fixtures(self):
        for city, source in ld.SOURCES.items():
            with self.subTest(city=city):
                rings = source.parse(json.loads((FIXTURES / f"{city}.json").read_text()))
                lon, lat = rings[0][0]
                d = ld.draw(rings, 0, lat, lon)
                self.assertRegex(d["home"], PATH)
                self.assertRegex(d["near"], PATH)

    def test_no_home_no_drawing(self):
        self.assertIsNone(ld.draw([square(0, 0, 8)], None, LAT, LON))


class TestRefresh(Pipeline):
    def test_no_position_no_drawing(self):
        self.cards([card(1, lat=None)])
        client = FakeClient()
        counts = self.run_refresh(client)
        self.assertEqual(client.calls, 0)
        self.assertEqual(counts["noPosition"], 1)
        self.assertEqual(self.lots()["lots"], {})

    def test_no_parcel_is_cached(self):
        self.cards([card(1, lat=LAT + 0.01)])     # about 1 km north of every outline the fake answers
        client = FakeClient()
        self.assertEqual(self.run_refresh(client)["noParcel"], 1)
        self.assertEqual(self.run_refresh(client)["noParcel"], 1)
        self.assertEqual(client.calls, 1)

    def test_drawn(self):
        self.cards([card(1)])
        counts = self.run_refresh(FakeClient())
        self.assertEqual(counts, {"cards": 1, "drawn": 1, "noPosition": 0, "noParcel": 0, "waiting": 0})
        doc = self.lots()
        self.assertEqual((doc["city"], doc["box"]), ("philadelphia", [1320, 960]))
        self.assertEqual(set(doc["lots"]["1 TEST ST 19100"]), {"home", "near"})

    def test_source_failure_never_raises(self):
        html = (FIXTURES / "error.html").read_text()
        for client in (FakeClient(error=FetchError("phl.carto.com failed after 3 attempts")), FakeClient(answer=html)):
            with self.subTest(client=client.error or "html"):
                self.store = Path(self.tmp.name) / f"store-{id(client)}"
                self.store.mkdir()
                self.cards([card(1, day=3)])
                self.run_refresh(FakeClient())                     # one drawing cached by an earlier run
                path = self.cards([card(1, day=3), card(2, day=2), card(3, day=1)])
                before = path.read_text()
                counts = self.run_refresh(client)
                self.assertEqual(client.calls, 1)                  # the first failure stops the city's fetching
                self.assertEqual((counts["drawn"], counts["waiting"]), (1, 2))
                self.assertEqual(path.read_text(), before)
                self.assertEqual(list(self.lots()["lots"]), ["1 TEST ST 19100"])
                failure = [line for line in self.logs if "lot drawings wait for the next run" in line]
                self.assertEqual(len(failure), 1)
                self.assertNotIn("carto", failure[0])        # the class and code only, never the message
                self.logs.clear()

    def test_never_refetched(self):
        self.cards([card(1), card(2, lon=LON + 0.0003)])
        self.run_refresh(FakeClient())
        client = FakeClient()
        counts = self.run_refresh(client)
        self.assertEqual(client.calls, 0)
        self.assertEqual(counts["drawn"], 2)

    def test_file_only_holds_current_cards(self):
        self.cards([card(1), card(2)])
        self.run_refresh(FakeClient())
        self.cards([card(2)])
        self.run_refresh(FakeClient())
        self.assertEqual(list(self.lots()["lots"]), ["2 TEST ST 19100"])

    def test_max_new(self):
        self.cards([card(i, day=i) for i in range(1, 6)])
        client = FakeClient()
        counts = self.run_refresh(client, max_new=2)
        self.assertEqual(client.calls, 2)
        self.assertEqual(counts["waiting"], 3)
        self.assertEqual(set(self.lots()["lots"]), {"5 TEST ST 19100", "4 TEST ST 19100"})   # newest first

    def test_no_store_no_fetching(self):
        self.cards([card(1)])
        client = FakeClient()
        self.assertEqual(ld.refresh(self.root, ["philadelphia"], str(self.store / "absent"), client=client,
                                    log=self.logs.append), {})
        self.assertEqual(client.calls, 0)
        self.assertFalse((self.root / "philadelphia" / ld.FILE).exists())

    def test_missing_cards_file(self):
        self.assertEqual(ld.refresh(self.root, ["philadelphia", "norfolk"], str(self.store), client=FakeClient(),
                                    log=self.logs.append), {})


if __name__ == "__main__":
    unittest.main()
