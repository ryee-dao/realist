import contextlib
import io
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
PATH = re.compile(r"^(M\d+ \d+l-?\d+(?: ?-?\d+)+z)+$")   # relative moves: "M660 480l12 0 0-40-12 0z"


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


def grid(width, depth, n, gap=0):
    """n lots of width by depth metres in rows round the point (a street of `gap` metres between rows)."""
    kx = ld.M_PER_DEG * math.cos(math.radians(LAT))
    per_row = int(math.ceil(math.sqrt(n * (depth + gap) / width)))
    rings = []
    for i in range(n):
        col, row = i % per_row, i // per_row
        x0 = (col - per_row / 2) * width
        y0 = (row - n / per_row / 2) * (depth + gap)
        rings.append([(LON + x / kx, LAT + y / ld.M_PER_DEG)
                      for x, y in ((x0, y0), (x0 + width, y0), (x0 + width, y0 + depth), (x0, y0 + depth))])
    return rings


def numbers(path):
    """Every point of a path as absolute coordinates: xs, ys."""
    xs, ys = [], []
    for ring in re.findall(r"M[^z]*z", path):
        start, steps = ring[1:-1].split("l")
        x, y = map(int, start.split())
        nums = [int(n) for n in re.findall(r"-?\d+", steps)]
        assert len(nums) % 2 == 0, ring
        xs.append(x)
        ys.append(y)
        for dx, dy in zip(nums[0::2], nums[1::2]):
            x, y = x + dx, y + dy
            xs.append(x)
            ys.append(y)
    return xs, ys


def card(i, lat=LAT, lon=LON, day=1):
    c = {"id": f"{i} TEST ST 19100", "date": f"2026-12-{day:02d}"}
    if lat is not None:
        c.update(lat=lat, lon=lon)
    return c


class FakeClient:
    """Answers every query with a Carto-shaped list of squares (or the given pages in turn); counts the calls."""
    def __init__(self, answer=None, error=None, pages=None):
        self.calls, self.answer, self.error, self.pages, self.params = 0, answer, error, pages, []

    def get_json(self, url, params, headers=None):
        self.calls += 1
        self.params.append(params)
        if self.error:
            raise self.error
        if self.pages is not None:
            return self.pages[self.calls - 1]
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

    def test_arcgis_pages_advance_by_features_returned(self):
        def page(squares, more):
            return {"features": [{"geometry": {"rings": [list(reversed(r)) + [list(reversed(r))[0]]]}} for r in squares],
                    "exceededTransferLimit": more}
        first = [square(i * 20, 0, 8) for i in range(3)]       # a server that caps a page at 3, not 2,000
        second = [square(i * 20, 40, 8) for i in range(2)]
        client = FakeClient(pages=[page(first, True), page(second, False)])
        rings = ld.SOURCES["nyc"].fetch(client, LAT, LON, ld.FETCH_M)
        self.assertEqual([p["resultOffset"] for p in client.params], [0, 3])
        self.assertEqual(len(rings), 5)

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
        xs, ys = numbers(path)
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
        d = ld.draw(rings, ld.home_parcel(rings, LAT, LON), LAT, LON, budget=6000)
        self.assertLessEqual(len(d["home"]) + len(d["near"]), 6000)

    def test_relative_path(self):
        self.assertEqual(ld._relative([(660, 480), (672, 480), (672, 440), (660, 440)]), "M660 480l12 0 0-40-12 0z")

    def test_budget_per_city(self):
        self.assertEqual(ld.budget_for(263), 1_350_000 // 263)      # Philadelphia: about 5.1 KB a drawing
        self.assertEqual(ld.budget_for(509), 2700)                   # Alameda: the floor
        self.assertEqual(ld.budget_for(100), 6000)                   # a small list: the ceiling
        self.assertEqual(ld.budget_for(0), 6000)

    def test_larger_budget_zooms_out(self):
        rings = grid(12, 30, 600)
        home = ld.home_parcel(rings, LAT, LON)
        self.assertGreater(ld._draw(rings, home, LAT, LON, 6000)[1], ld._draw(rings, home, LAT, LON, 2700)[1])

    def test_draw_integer_paths(self):
        rings = row_houses(600) + [square(0, 0, 3)]
        d = ld.draw(rings, ld.home_parcel(rings, LAT, LON), LAT, LON)
        self.assertRegex(d["home"], PATH)
        self.assertRegex(d["near"], PATH)

    def test_dense_fills_the_frame(self):
        rings = grid(12, 30, 600)
        d = ld.draw(rings, ld.home_parcel(rings, LAT, LON), LAT, LON)
        self.assertLessEqual(len(d["home"]) + len(d["near"]), ld.MAX_BYTES)
        xs, ys = numbers(d["near"])
        w, h = ld.BOX
        self.assertTrue(min(xs) <= 0.05 * w and max(xs) >= 0.95 * w and min(ys) <= 0.05 * h and max(ys) >= 0.95 * h)

    def test_sparse_keeps_the_widest_scale(self):
        rings = grid(60, 60, 20, gap=10)
        home = ld.home_parcel(rings, LAT, LON)
        xs, _ = numbers(ld.draw(rings, home, LAT, LON)["home"])
        self.assertEqual(max(xs) - min(xs), round(60 * ld.BOX[1] / 2 / 150))   # 60 m at 150 m to the top edge

    def test_paths_inside_the_box(self):
        cases = [grid(12, 30, 600), row_houses(600), grid(60, 60, 20, gap=10)]
        for rings in cases:
            d = ld.draw(rings, ld.home_parcel(rings, LAT, LON), LAT, LON)
            for path in (d["home"], d["near"]):
                xs, ys = numbers(path)
                self.assertTrue(all(0 <= x <= ld.BOX[0] for x in xs) and all(0 <= y <= ld.BOX[1] for y in ys))

    def test_empty_home_path_no_drawing(self):
        rings = [square(0, 0, 8), square(2000, 0, 8)]     # the "home" 2 km away clips to nothing
        self.assertIsNone(ld.draw(rings, 1, LAT, LON))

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
                # the class and the run log's code only, never the message
                self.assertRegex(failure[0], r"^philadelphia: lot drawings wait for the next run \(FetchError, [\w-]+/[\w-]+\)$")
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

    def run_city(self, client, today, **kw):
        return ld.refresh_city(self.root, "philadelphia", str(self.store), client=client, log=self.logs.append,
                               pause=lambda s: None, today=today, **kw)

    def cache(self):
        return json.loads(ld.cache_path(self.store, "philadelphia").read_text())["lots"]

    def test_cache_holds_current_cards_only(self):
        self.cards([card(1), card(2), card(3)])
        self.run_city(FakeClient(), "2026-11-01")
        self.cards([card(2), card(3)])
        self.run_city(FakeClient(), "2026-11-02")               # 1 gone from the cards: gone from the cache the same run
        self.assertEqual(sorted(self.cache()), ["2 TEST ST 19100", "3 TEST ST 19100"])
        self.cards([card(3)])
        self.run_city(FakeClient(), "2026-11-03")
        cache = self.cache()
        self.assertEqual(sorted(cache), ["3 TEST ST 19100"])
        self.assertNotIn("at", cache["3 TEST ST 19100"])          # no "last seen" stamp: nothing outlives its card

    def test_page_file_size_cap(self):
        self.cards([card(i, day=i) for i in range(1, 6)])
        self.run_refresh(FakeClient())
        one = len(json.dumps(self.lots()["lots"], separators=(",", ":"))) // 5
        old = ld.FILE_MAX
        ld.FILE_MAX = 200 + 3 * one + 10
        try:
            self.run_refresh(FakeClient())
        finally:
            ld.FILE_MAX = old
        self.assertEqual(sorted(self.lots()["lots"]), [f"{i} TEST ST 19100" for i in (3, 4, 5)])
        self.assertEqual(len(self.cache()), 5)                   # left out of the page, still cached
        self.assertTrue(any("the 2 oldest listings are left out" in line for line in self.logs))

    def test_draw_failure_costs_one_card(self):
        self.cards([card(1, day=2), card(2, day=1)])
        real, calls = ld.draw, []

        def flaky(*args, **kw):
            calls.append(1)
            if len(calls) == 1:
                raise ValueError("odd outline")
            return real(*args, **kw)
        ld.draw = flaky
        try:
            client = FakeClient()
            counts = self.run_refresh(client)
        finally:
            ld.draw = real
        self.assertEqual(client.calls, 2)
        self.assertEqual((counts["drawn"], counts["noParcel"]), (1, 1))
        self.assertIsNone(self.cache()["1 TEST ST 19100"]["lot"])
        self.assertEqual(list(self.lots()["lots"]), ["2 TEST ST 19100"])

    def test_no_parcel_retried_after_14_days(self):
        self.cards([card(1, lat=LAT + 0.01)])
        client = FakeClient()
        self.run_city(client, "2026-12-01")
        self.run_city(client, "2026-12-14")
        self.assertEqual(client.calls, 1)
        self.run_city(client, "2026-12-16")
        self.assertEqual(client.calls, 2)

    def test_pause_before_every_fetch(self):
        self.cards([card(1), card(2)])
        pauses = []
        ld.refresh(self.root, ["philadelphia"], str(self.store), client=FakeClient(), log=self.logs.append,
                   pause=pauses.append)
        self.assertEqual(pauses, [ld.PAUSE_S, ld.PAUSE_S])

    def test_client_paced_one_request_a_second(self):
        self.cards([card(1)])
        made = []

        class Recorder(FakeClient):
            def __init__(self, **kw):
                made.append(kw)
                super().__init__()
        real = ld.Client
        ld.Client = Recorder
        try:
            ld.refresh(self.root, ["philadelphia"], str(self.store), log=self.logs.append, pause=lambda s: None)
        finally:
            ld.Client = real
        self.assertEqual(made[0]["min_interval"], ld.PAUSE_S)   # extra ArcGIS pages too, not only one per listing

    def test_cli_exit_0_when_source_fails(self):
        self.cards([card(1)])

        class Down(ld.Source):
            def fetch(self, client, lat, lon, radius_m):
                raise FetchError("phl.carto.com failed after 3 attempts: HTTP 502")
        real = ld.SOURCES["philadelphia"]
        ld.SOURCES["philadelphia"] = Down(real.url, real.kind, table=real.table)
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                code = ld.main(["--output", str(self.root), "--store", str(self.store), "--city", "philadelphia"])
        finally:
            ld.SOURCES["philadelphia"] = real
        self.assertEqual(code, 0)
        self.assertIn("philadelphia: lot drawings wait for the next run (FetchError, server/http_5xx)", out.getvalue())
        self.assertEqual(self.lots()["lots"], {})

    def test_missing_cards_file(self):
        self.assertEqual(ld.refresh(self.root, ["philadelphia", "norfolk"], str(self.store), client=FakeClient(),
                                    log=self.logs.append), {})


if __name__ == "__main__":
    unittest.main()
