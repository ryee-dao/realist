"""The sold-home training tagger: production code path, stable photo ids, resumable runs and plan-usage pacing."""
import json
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from engine import listing_analysis as la
from engine import sold_tagging as st

JPEG = b"\xff\xd8\xff\xe0" + b"\0" * 64
NOW = datetime(2026, 11, 26, 12, tzinfo=timezone.utc)
BOX = {"x": 0.3, "y": 0.6, "w": 0.2, "h": 0.2}


def label_of(name):
    return name.split("-", 1)[1].split(".", 1)[0]


def ok(obj, weekly=0.2):
    return {"type": "result", "is_error": False, "structured_output": obj, "total_cost_usd": 0.01,
            "usage": {"input_tokens": 10, "output_tokens": 300, "cache_creation_input_tokens": 1000,
                      "cache_read_input_tokens": 0}, "modelUsage": {"claude-haiku-5-5": {}},
            "rate_limits": [{"status": "allowed", "rateLimitType": "seven_day", "unifiedWindows": {
                "seven_day": {"utilization": weekly, "resetsAt": int((NOW + timedelta(days=3)).timestamp())}}}]}


def answer(files, defects):
    """A tag answer in label form: photo 0 the kitchen, the rest bedrooms."""
    rooms = ["kitchen"] + ["bedroom"] * (len(files) - 1)
    return {"photos": [{"photo": label_of(f), "room": r, "room_id": f"{r}-1", "quality": "clear"} for f, r in zip(files, rooms)],
            "condition": {"value": "dated", "confidence": 0.8}, "renovation": {"value": "none_visible", "confidence": 0.7},
            "kitchen_finish": {"value": "dated", "confidence": 0.6}, "bath_finish": {"value": "not_visible", "confidence": 0.9},
            "staging": {"value": "vacant_empty", "confidence": 0.9}, "exterior_condition": {"value": "fair", "confidence": 0.6},
            "photo_set_quality": {"value": "adequate", "confidence": 0.7},
            "defects": [dict(type=t, item="ceiling", photo=label_of(files[i]), room=rooms[i] if room is None else room,
                             evidence=f"{t} on photo", confidence=0.8, box=BOX) for t, i, room in defects],
            "description_claims": [], "staging_labels": [], "edit_suspicions": [], "same_room_empty_and_furnished": []}


class Backend:
    """Stands in for ClaudeCLI. Tag call: a water stain on file 0 (checked), a crack on file 1 claimed to be in the
    kitchen (room mismatch -> find pass). Find: places nothing. Locate: crop shown unless ``hide``."""
    name, model = "claude", "haiku"

    def __init__(self, hide=False):
        self.hide, self.prompts, self.files = hide, [], []
        self.lock = threading.Lock()

    def tag(self, prompt, workdir, files=None, schema=None):
        with self.lock:
            self.prompts.append(prompt)
            self.files.append(list(files))
        return ok(answer(files, [("water_stain_ceiling", 0, None), ("structural_cracks", 1, "kitchen")]))

    def find(self, prompt, workdir, files, schema):
        return ok({"answers": [{"i": 0, "photo": "none", "box": None}]})

    def locate(self, prompt, workdir, files=None):
        return ok({"points": [{"i": i, "x": 0.5, "y": 0.5, "found": True, "shown": not self.hide}
                              for i in range(len(files))]})


def cropper(path, box):
    return b"\xff\xd8\xff" + Path(path).read_bytes()[len(JPEG):] + repr(box).encode()   # names its source photo


def make_home(root, name="888000001-2026-05-01", gallery=50, missing=()):
    d = Path(root, "homes", name)
    d.mkdir(parents=True)
    photos = []
    for pos in la.choose_photos(list(range(gallery)), la.PHOTOS_PER_LISTING):
        if pos in missing:
            continue
        f = f"p{pos:02d}.jpg"
        (d / f).write_bytes(JPEG + f.encode())
        photos.append({"position": pos, "file": f, "id": f"{pos:02d}-{pos:016x}", "bytes": 70})
    home = {"parcel": name[:9], "saleId": "doc-1", "address": "1 Main St", "zip": "19147", "type": "Single family",
            "saleDate": name[10:], "salePrice": 250000, "soldDate": name[10:], "soldPrice": 250000,
            "listDate": "2026-03-01", "listPrice": 260000, "publisher": "Movoto", "url": "https://www.movoto.test/x/",
            "galleryCount": gallery, "photoCount": len(photos), "photos": photos,
            "description": "Sold as-is. Needs TLC."}
    (d / "home.json").write_text(json.dumps(home))
    return name


class HomeRowTests(unittest.TestCase):
    def test_gallery_length_and_positions_match_the_download(self):
        with tempfile.TemporaryDirectory() as root:
            name = make_home(root, missing={4})
            home = json.loads(Path(root, "homes", name, "home.json").read_text())
            row, loader = st.home_row(Path(root, "homes", name), home)
            self.assertEqual(len(row["photos"]), 50)
            chosen = la.choose_photos(row["photos"], la.PHOTOS_PER_LISTING)
            self.assertEqual(set(chosen) - {4}, {p["position"] for p in home["photos"]})
            self.assertTrue(loader(row["photos"][0])[0].startswith(JPEG))
            with self.assertRaises(ValueError):
                loader(row["photos"][4])           # not downloaded: left out, as an unavailable photo is live
            with self.assertRaises(ValueError):
                loader("https://elsewhere/p.jpg")   # never the network

    def test_files_outside_the_home_folder_are_refused(self):
        with tempfile.TemporaryDirectory() as root:
            name = make_home(root, gallery=3)
            home = json.loads(Path(root, "homes", name, "home.json").read_text())
            home["photos"][0]["file"] = "../../secret.jpg"
            row, loader = st.home_row(Path(root, "homes", name), home)
            with self.assertRaises(ValueError):
                loader(row["photos"][0])


class TagHomeTests(unittest.TestCase):
    def test_production_path_ids_statuses_and_crops(self):
        with tempfile.TemporaryDirectory() as root:
            name = make_home(root)
            backend = Backend()
            result, record = st.tag_home(root, name, backend, cropper, now=NOW)
            # the production prompt, two calls of 12 photos, counting the gallery as live does
            self.assertEqual(len(backend.prompts), 2)
            self.assertIn("(12 of 50 in the gallery)", backend.prompts[0])
            self.assertEqual(result["promptVersion"], la.PROMPT_VERSION)
            self.assertEqual(result["model"], "haiku")
            self.assertEqual(result["backend"], "claude")
            self.assertEqual(result["salePrice"], 250000)
            self.assertEqual(result["listPrice"], 260000)
            self.assertEqual(result["calls"]["tag"], 2)
            self.assertGreaterEqual(result["calls"]["find"], 1)
            self.assertGreaterEqual(result["calls"]["locate"], 1)
            home = json.loads(Path(root, "homes", name, "home.json").read_text())
            ids = {p["id"]: p for p in home["photos"]}
            for p in result["tags"]["photos"]:
                self.assertEqual(ids[p["photoId"]]["file"], p["file"])
            verified = [d for d in result["tags"]["defects"] if d["status"] == "verified"]
            withheld = [d for d in result["tags"]["defects"] if d["status"] == "withheld"]
            self.assertEqual({d["type"] for d in verified}, {"water_stain_ceiling"})
            self.assertEqual({d["withheldReason"] for d in withheld}, {"photo_unverified"})
            v = verified[0]
            self.assertIn(v["photoId"], ids)
            self.assertEqual(v["room"], "kitchen")
            self.assertEqual(v["box"], BOX)
            # the crop was cut from the defect's own photo, and only verified crops are kept
            crop = Path(root, "crops", name, v["crop"])
            self.assertIn(v["file"].encode(), crop.read_bytes())
            self.assertEqual(sorted(p.name for p in Path(root, "crops", name).iterdir()),
                             sorted({d["crop"] for d in verified}))
            self.assertEqual(result["planUsage"]["seven_day"]["utilization"], 0.2)
            self.assertEqual(result["defectCounts"]["verified"], len(verified))
            self.assertTrue(Path(root, "results", f"{name}.json").is_file())

    def test_crops_the_check_does_not_see_are_withheld_and_deleted(self):
        with tempfile.TemporaryDirectory() as root:
            name = make_home(root)
            result, _ = st.tag_home(root, name, Backend(hide=True), cropper, now=NOW)
            self.assertFalse([d for d in result["tags"]["defects"] if d["status"] == "verified"])
            self.assertIn("not_shown", {d["withheldReason"] for d in result["tags"]["defects"]})
            self.assertFalse(Path(root, "crops", name).exists())


def entry(at, weekly=None, five=None, **kw):
    limits = {}
    if weekly is not None:
        limits["seven_day"] = {"utilization": weekly, "resetsAt": int((NOW + timedelta(days=2)).timestamp())}
    if five is not None:
        limits["five_hour"] = {"utilization": five, "resetsAt": int((NOW + timedelta(hours=2)).timestamp())}
    return dict({"at": at.isoformat(), "backend": "claude", "calls": 3, "usd": 0.02, "rateLimits": limits}, **kw)


class DecideTests(unittest.TestCase):
    def test_production_slow_marks(self):
        self.assertEqual(st.decide([entry(NOW, weekly=0.3)], NOW)[0], "normal")
        self.assertEqual(st.decide([entry(NOW, weekly=0.3, five=la.SLOW_5H)], NOW, stop_5h=0.9)[0], "slow")
        self.assertEqual(st.decide([entry(NOW, weekly=la.SLOW_7D)], NOW, stop_7d=0.9)[0], "slow")

    def test_own_stops_wait_for_the_reported_reset(self):
        mode, until, why = st.decide([entry(NOW, weekly=0.71)], NOW, stop_7d=0.70)
        self.assertEqual(mode, "pause")
        self.assertEqual(until, NOW + timedelta(days=2))
        mode, until, _ = st.decide([entry(NOW, weekly=0.1, five=0.9)], NOW, stop_5h=0.85)
        self.assertEqual((mode, until), ("pause", NOW + timedelta(hours=2)))

    def test_a_window_past_its_reset_no_longer_pauses(self):
        later = NOW + timedelta(days=2, minutes=1)
        self.assertEqual(st.decide([entry(NOW, weekly=0.71)], later, stop_7d=0.70)[0], "normal")

    def test_usage_limit_cools_down_then_resumes(self):
        reset = int((NOW + timedelta(hours=1)).timestamp())
        hit = entry(NOW, limitHit=True, resetsAt=reset)
        self.assertEqual(st.decide([hit], NOW + timedelta(minutes=5))[0], "pause")
        self.assertEqual(st.decide([hit], NOW + timedelta(hours=1, minutes=1))[0], "normal")

    def test_daily_budget(self):
        times = [NOW - timedelta(hours=h) for h in (1, 2, 30)]
        mode, until, _ = st.decide([], NOW, times, per_day=2)
        self.assertEqual((mode, until), ("pause", NOW - timedelta(hours=2) + timedelta(hours=24)))
        self.assertEqual(st.decide([], NOW, times, per_day=3)[0], "normal")


class Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += timedelta(seconds=seconds)


class RunnerTests(unittest.TestCase):
    def fake_tag(self, outcomes, seen):
        def tag(root, name, backend, cropper, now=None):
            seen.append(name)
            out = outcomes.get(name, [None]).pop(0) if outcomes.get(name) else None
            if isinstance(out, Exception):
                raise out
            result = {"home": name, "analysedAt": now.isoformat(), "seconds": 1.0,
                      "calls": {"total": 3, "tag": 2, "find": 0, "locate": 1},
                      "defectCounts": {"total": 0, "verified": 0, "withheld": 0, "withheldBy": {}},
                      "planUsage": {}, "apiEquivalentUsd": 0.01}
            st.write_json(Path(root, "results", f"{name}.json"), result)
            return result, {"calls": 3, "usage": {}, "rateLimits": {
                "seven_day": {"utilization": 0.1, "resetsAt": int((NOW + timedelta(days=3)).timestamp())}}}
        return tag

    def test_tags_each_home_once_retries_a_failure_once_and_exits_when_done(self):
        with tempfile.TemporaryDirectory() as root:
            for n in ("a00000001-2026-01-01", "b00000002-2026-01-02", "c00000003-2026-01-03"):
                make_home(root, n, gallery=3)
            Path(root, "homes", "d00000004-2026-01-04").mkdir()       # still downloading: no home.json
            st.write_json(Path(root, "results", "a00000001-2026-01-01.json"), {"home": "a"})   # tagged earlier
            seen, clock = [], Clock()
            outcomes = {"c00000003-2026-01-03": [ValueError("no structured output"), ValueError("again")]}
            r = st.Runner(root, workers=2, poll=1, sleep=clock.sleep, clock=clock, downloader_alive=lambda: False,
                          tag=self.fake_tag(outcomes, seen))
            self.assertEqual(r.run(), 0)
            self.assertEqual(sorted(seen), ["b00000002-2026-01-02", "c00000003-2026-01-03", "c00000003-2026-01-03"])
            self.assertEqual(r.state["failures"]["c00000003-2026-01-03"]["attempts"], 2)
            # a restart tags nothing again
            seen.clear()
            st.Runner(root, workers=2, poll=1, sleep=clock.sleep, clock=clock, downloader_alive=lambda: False,
                      tag=self.fake_tag({}, seen)).run()
            self.assertEqual(seen, [])

    def test_usage_limit_waits_for_the_reset_and_resumes_by_itself(self):
        with tempfile.TemporaryDirectory() as root:
            make_home(root, "a00000001-2026-01-01", gallery=3)
            seen, clock = [], Clock()
            reset = int((NOW + timedelta(hours=3)).timestamp())
            outcomes = {"a00000001-2026-01-01": [la.UsageLimit("limit reached|%d" % reset, reset)]}
            r = st.Runner(root, workers=1, poll=60, sleep=clock.sleep, clock=clock, downloader_alive=lambda: False,
                          tag=self.fake_tag(outcomes, seen))
            self.assertEqual(r.run(), 0)
            self.assertEqual(seen, ["a00000001-2026-01-01"] * 2)
            self.assertGreaterEqual(clock.now, NOW + timedelta(hours=3))
            self.assertTrue(Path(root, "results", "a00000001-2026-01-01.json").is_file())

    def test_waits_for_the_downloader_and_picks_up_new_homes(self):
        with tempfile.TemporaryDirectory() as root:
            Path(root, "homes").mkdir()
            seen, clock, polls = [], Clock(), []

            def alive():
                polls.append(1)
                if len(polls) == 2:
                    make_home(root, "a00000001-2026-01-01", gallery=3)
                return len(polls) < 4
            r = st.Runner(root, workers=3, poll=60, sleep=clock.sleep, clock=clock, downloader_alive=alive,
                          tag=self.fake_tag({}, seen))
            self.assertEqual(r.run(), 0)
            self.assertEqual(seen, ["a00000001-2026-01-01"])

    def test_stop_file_and_unavailable_login(self):
        with tempfile.TemporaryDirectory() as root:
            for n in ("a00000001-2026-01-01", "b00000002-2026-01-02"):
                make_home(root, n, gallery=3)
            seen, clock = [], Clock()
            outcomes = {"a00000001-2026-01-01": [la.BackendUnavailable("not logged in")]}
            r = st.Runner(root, workers=1, poll=1, sleep=clock.sleep, clock=clock, downloader_alive=lambda: True,
                          tag=self.fake_tag(outcomes, seen))
            self.assertEqual(r.run(), 2)
            self.assertEqual(seen, ["a00000001-2026-01-01"])

    def test_summary(self):
        with tempfile.TemporaryDirectory() as root:
            name = make_home(root)
            st.tag_home(root, name, Backend(), cropper, now=NOW)
            s = st.summarize(root)
            self.assertEqual((s["downloaded"], s["tagged"]), (1, 1))
            self.assertEqual(s["tagCallsPerHome"], 2)
            self.assertEqual(s["verified"] + s["withheld"], s["defects"])


if __name__ == "__main__":
    unittest.main()
