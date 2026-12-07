"""Photo identity: a finding is cropped only from the photo it was seen in, and published only with a checked crop.

Background: prompt v5 named photos by number ("Photo 3: photo-3.jpg (gallery position 4)"), and in a second call
"Photo 0: photo-12.jpg". The model mixed those numbers up: stored answers numbered second-call photos by file name
(their per-photo entries were dropped as out of range), and a defect could name the wrong photo, so its crop was cut
from a different photo than the one described. These tests pin down the replacement: random labels checked
against each call, a room echo, a find pass for anything that does not check out, a crop check, and withholding.
"""
import json
import re
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from engine import listing_analysis as la
from engine.tests.test_listing_analysis import (JPEG, FakeBackend, LocatingBackend, good_tags, label_of, ok, photo,
                                                pts, write_city)

NOW = datetime(2026, 11, 24, tzinfo=timezone.utc)
HOME = {"url": "https://a.test/w", "address": "5 Wood Ave Philadelphia, PA 19131", "date": "2026-11-22",
        "price": 185000, "photos": [f"https://img.test/w{i}.jpg" for i in range(4)]}
BOX = {"x": 0.3, "y": 0.8, "w": 0.3, "h": 0.15}


def loader(url):
    """Each photo's bytes carry its gallery URL, so a crop shows which photo it was cut from."""
    return JPEG + url.encode(), "jpg"


def cropper(path, box):
    return b"\xff\xd8\xff" + Path(path).read_bytes()[len(JPEG):] + repr(box).encode()


def crop_source(root, name, store="analysis"):
    data = Path(root, store, "crops", "philadelphia", name).read_bytes()
    return re.search(rb"https://img\.test/w\d+\.jpg", data).group().decode()


def rooms4():
    """Photos 0 and 2 the front, 1 and 3 the rear with the garage (in label form, by file order)."""
    return [photo(0, "exterior_front", "exterior_front-1"), photo(1, "exterior_rear_or_side", "exterior_rear_or_side-1"),
            photo(2, "exterior_front", "exterior_front-1"), photo(3, "exterior_rear_or_side", "exterior_rear_or_side-1")]


def trash(i, room):
    """A defect as the model answers it, on file number i, echoing ``room``."""
    return {"type": "debris_or_cleanout_needed", "item": "trash bags", "photo_index": i, "room": room,
            "evidence": "black trash bags piled at base of garage", "confidence": 0.6, "box": BOX}


class FindingBackend(LocatingBackend):
    """LocatingBackend with the find pass. ``finds``: callables (files, schema) -> answer object, called in order."""

    def __init__(self, outputs, located=(), finds=()):
        super().__init__(outputs, located)
        self.finds, self.find_prompts, self.find_files = list(finds), [], []

    def find(self, prompt, workdir, files, schema):
        self.find_prompts.append(prompt)
        self.find_files.append(list(files))
        answer = self.finds.pop(0)
        return ok(answer(files, schema))


def place(*rows):
    """A find answer: rows of (finding number, which candidate file (index into files) or None, box)."""
    return lambda files, schema: {"answers": [
        {"i": i, "photo": "none" if j is None else label_of(files[j]), "box": None if j is None else box}
        for i, j, box in rows]}


def run(root, backend, **kw):
    return la.analyse_city(root, "philadelphia", backend=backend, loader=loader, cropper=cropper, now=NOW,
                           log=lambda *_: None, **kw)


def stored(root):
    return json.loads(Path(root, "analysis", "philadelphia.json").read_text())["results"]


class LabelTests(unittest.TestCase):
    def test_labels_are_distinct_letters_and_never_numbers(self):
        labels = la.photo_labels(60)
        self.assertEqual(len(set(labels)), 60)
        self.assertTrue(all(re.fullmatch(r"[A-HJ-NP-Z]{4}", label) for label in labels))

    def test_prompt_names_photos_by_label_only(self):
        files = [(0, "photo-KQTW.jpg", 7, "KQTW"), (1, "photo-BXRM.jpg", 9, "BXRM")]
        prompt = la.build_prompt({"photos": ["u"] * 20, "description": "Nice."}, files)
        self.assertIn("- Photo KQTW: photo-KQTW.jpg", prompt)
        listed = prompt.split("Listing description")[0]
        self.assertNotRegex(listed.split("Read each file:")[1], r"\d")   # no number, position or order to mix up
        schema = la.tag_schema(["KQTW", "BXRM"])
        for path in (("photos", "photo"), ("defects", "photo"), ("staging_labels", "photo")):
            self.assertEqual(schema["properties"][path[0]]["items"]["properties"][path[1]]["enum"], ["KQTW", "BXRM"])
        self.assertFalse(set(la.RETIRED_TAG_FIELDS) & set(schema["properties"]))
        self.assertEqual(schema["properties"]["defects"]["items"]["properties"]["room"]["enum"], la.ROOMS)


class ValidateLabelTests(unittest.TestCase):
    labels = ["KQTW", "BXRM", "PLCA", "DFGH"]

    def answer(self, defects, **over):
        tags = good_tags(4, photos=[{**p, "photo": self.labels[p.pop("index")]} for p in rooms4()], defects=defects)
        tags.update(over)
        return tags

    def test_label_and_room_echo_are_checked(self):
        repairs = []
        def said(label):
            d = trash(0, "exterior_rear_or_side")
            d.pop("photo_index")
            return dict(d, photo=label)
        clean = la.validate_tags(self.answer([
            said("BXRM"),        # label and room agree
            said("KQTW"),        # a front photo with the rear room: the label names the wrong photo
            said("ZZZZ"),        # no such photo in this call
            said(3),             # a number is not a label
        ]), 0, repairs, labels=self.labels)
        got = [(d["photo_index"], d["photoCheck"], d.get("claimedRoom")) for d in clean["defects"]]
        self.assertEqual(got, [(1, "ok", None), (0, "room_mismatch", "exterior_rear_or_side"),
                               (None, "unknown_photo", "exterior_rear_or_side"),
                               (None, "unknown_photo", "exterior_rear_or_side")])
        self.assertEqual([p["index"] for p in clean["photos"]], [0, 1, 2, 3])

    def test_unknown_labels_drop_photo_and_edit_entries_not_the_listing(self):
        repairs = []
        tags = self.answer([], staging_labels=[{"photo": "NOPE", "text": "Virtually staged"}],
                           edit_suspicions=[{"photo": "PLCA", "kind": "sky_replaced", "evidence": "flat sky", "confidence": 0.7}],
                           same_room_empty_and_furnished=[{"empty_photo": "KQTW", "furnished_photo": "NOPE", "confidence": 0.8}])
        tags["photos"].append({"photo": "NOPE", "room": "kitchen", "room_id": "kitchen-1", "quality": "clear"})
        clean = la.validate_tags(tags, 0, repairs, labels=self.labels)
        self.assertEqual(len(clean["photos"]), 4)
        self.assertEqual(clean["staging_labels"], [])
        # an older answer's retired fields are dropped, not judged (nothing about them is kept)
        self.assertFalse(set(la.RETIRED_TAG_FIELDS) & set(clean))
        self.assertEqual(sum("unknown photo label" in r for r in repairs), 2)

    def test_old_numeric_form_still_validates_for_stored_entries(self):
        clean = la.validate_tags(good_tags(2), 2)
        self.assertEqual(clean["defects"][0]["photo_index"], 1)
        self.assertNotIn("photoCheck", clean["defects"][0])


class PipelineTests(unittest.TestCase):
    def test_wrong_photo_is_refound_and_cropped_from_the_right_one(self):
        """The model names a front photo for the garage trash bags (its own room echo says rear): no crop is cut
        from the named photo; the find pass places it on a rear photo, the crop comes from there and is checked."""
        with tempfile.TemporaryDirectory() as tmp:
            write_city(Path(tmp), "philadelphia", [HOME])
            tags = good_tags(4, photos=rooms4(), defects=[trash(0, "exterior_rear_or_side")])
            # find candidates: the named photo first, then the rear photos -> files[2] is the third candidate (w3)
            backend = FindingBackend([ok(tags)], finds=[place((0, 2, {"x": 0.1, "y": 0.82, "w": 0.3, "h": 0.15}))])
            doc, report = run(Path(tmp), backend)
            d, = stored(tmp)[HOME["url"]]["tags"]["defects"]
            self.assertEqual((d["photoCheck"], d["photo_index"], d["gallery_position"]), ("refound", 3, 3))
            self.assertEqual(crop_source(tmp, d["crop"]), "https://img.test/w3.jpg")
            self.assertEqual(len(backend.find_files[0]), 3)            # the named photo and the two rear photos
            self.assertNotIn("img.test", backend.find_prompts[0])
            self.assertTrue(d["shown"])
            finding, = doc["listings"][0]["photo"]["findings"]
            self.assertEqual((finding["room"], finding["positions"]), ("exterior_rear_or_side", [3]))

    def test_unconfirmed_photo_is_withheld_not_guessed(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_city(Path(tmp), "philadelphia", [HOME])
            tags = good_tags(4, photos=rooms4(), defects=[trash(0, "exterior_rear_or_side"),
                                                          dict(trash(1, "exterior_rear_or_side"), photo_index=99)])
            backend = FindingBackend([ok(tags)], finds=[place((0, None, None), (1, None, None))])
            doc, report = run(Path(tmp), backend)
            defects = stored(tmp)[HOME["url"]]["tags"]["defects"]
            self.assertEqual([(d["withheld"], d.get("crop")) for d in defects],
                             [("photo_unverified", None), ("photo_unverified", None)])
            photo_doc = doc["listings"][0]["photo"]
            self.assertEqual((photo_doc["findings"], photo_doc["defects"], photo_doc["withheld"]),
                             ([], [], {"photo_unverified": 2}))
            self.assertEqual(doc["summary"]["withheldFindings"], {"photo_unverified": 2})
            self.assertEqual(report["withheld"], {"photo_unverified": 2})
            self.assertFalse(list(Path(tmp, "analysis", "crops", "philadelphia").glob("*.jpg")))
            self.assertIn("withheld", la.needs_retag(stored(tmp)[HOME["url"]]))

    def test_without_a_find_pass_nothing_is_cropped_from_an_unchecked_photo(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_city(Path(tmp), "philadelphia", [HOME])
            tags = good_tags(4, photos=rooms4(), defects=[trash(0, "exterior_rear_or_side"), trash(1, "exterior_rear_or_side")])
            doc, _ = run(Path(tmp), LocatingBackend([ok(tags)]))
            defects = stored(tmp)[HOME["url"]]["tags"]["defects"]
            self.assertEqual([d.get("withheld") for d in defects], ["photo_unverified", None])
            self.assertIsNone(defects[0].get("crop"))
            self.assertEqual(crop_source(tmp, defects[1]["crop"]), "https://img.test/w1.jpg")
            self.assertEqual(doc["listings"][0]["photo"]["withheld"], {"photo_unverified": 1})
            self.assertEqual(len(doc["listings"][0]["photo"]["findings"]), 1)

    def test_crop_that_does_not_show_its_finding_is_refound_or_withheld(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_city(Path(tmp), "philadelphia", [HOME])
            # the label and room check out (photo 1 is a rear photo), but the crop check does not see the bags there
            tags = good_tags(4, photos=rooms4(), defects=[trash(1, "exterior_rear_or_side"), trash(3, "exterior_rear_or_side")])
            backend = FindingBackend([ok(tags)], located=[pts((0, 0, 0, False, False), (1, 0.5, 0.5, True, True))],
                                     finds=[place((0, None, None))])   # no photo shows it clearly
            doc, report = run(Path(tmp), backend)
            d0, d1 = stored(tmp)[HOME["url"]]["tags"]["defects"]
            self.assertEqual((d0["withheld"], d0["findTried"], d0["shown"]), ("not_shown", True, False))
            self.assertEqual(len(backend.find_files[0]), 2)               # its photo and the other rear photo
            self.assertFalse(Path(tmp, "analysis", "crops", "philadelphia", d0["crop"]).exists())   # removed at once
            self.assertTrue(d1["shown"])
            self.assertEqual(doc["listings"][0]["photo"]["withheld"], {"not_shown": 1})
            self.assertEqual([len(f["crops"]) for f in doc["listings"][0]["photo"]["findings"]], [1])

    def test_crop_that_does_not_show_its_finding_moves_to_the_photo_that_does(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_city(Path(tmp), "philadelphia", [HOME])
            tags = good_tags(4, photos=rooms4(), defects=[trash(1, "exterior_rear_or_side")])
            backend = FindingBackend([ok(tags)], located=[pts((0, 0, 0, False, False)), pts((0, 0.4, 0.4, True, True))],
                                     finds=[place((0, 1, {"x": 0.5, "y": 0.8, "w": 0.2, "h": 0.15}))])
            doc, _ = run(Path(tmp), backend)
            d, = stored(tmp)[HOME["url"]]["tags"]["defects"]
            self.assertEqual((d["photoCheck"], d["photo_index"], d.get("withheld"), d["shown"]), ("refound", 3, None, True))
            self.assertEqual(crop_source(tmp, d["crop"]), "https://img.test/w3.jpg")
            self.assertEqual(len(doc["listings"][0]["photo"]["findings"]), 1)

    def test_codex_listings_are_checked_by_the_claude_backend(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_city(Path(tmp), "philadelphia", [HOME])
            tags = good_tags(4, photos=rooms4(), defects=[trash(1, "exterior_rear_or_side")])
            codex = FakeBackend([ok(tags)])
            codex.name, codex.model = "codex", None
            claude = FindingBackend([])
            doc, report = run(Path(tmp), claude, codex=codex, codex_share=1.0)
            self.assertEqual(report["byBackend"], {"codex": 1})
            self.assertEqual(len(claude.locate_prompts), 1)              # the crop was checked by Claude
            d, = stored(tmp)[HOME["url"]]["tags"]["defects"]
            self.assertTrue(d["shown"])
            self.assertEqual(len(doc["listings"][0]["photo"]["findings"]), 1)


class UnboxedFindingTests(unittest.TestCase):
    def test_unboxed_and_unconfirmed_findings_share_one_find_call(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_city(Path(tmp), "philadelphia", [HOME])
            unboxed = dict(trash(1, "exterior_rear_or_side"), box=None, type="peeling_paint", item="garage trim",
                           evidence="peeling paint on garage door header")
            tags = good_tags(4, photos=rooms4(), defects=[trash(0, "exterior_rear_or_side"), unboxed])
            # candidates: the named photos 0 and 1 first, then the rear photos -> [0, 1, 3]
            backend = FindingBackend([ok(tags)], finds=[place((0, 2, BOX), (1, 1, {"x": 0.4, "y": 0.6, "w": 0.2, "h": 0.1}))])
            doc, _ = run(Path(tmp), backend)
            self.assertEqual(len(backend.find_prompts), 1)
            d0, d1 = stored(tmp)[HOME["url"]]["tags"]["defects"]
            self.assertEqual([(d["photo_index"], d["photoCheck"], d["shown"]) for d in (d0, d1)],
                             [(3, "refound", True), (1, "refound", True)])
            self.assertEqual(crop_source(tmp, d1["crop"]), "https://img.test/w1.jpg")
            p = doc["listings"][0]["photo"]
            self.assertEqual((p["withheld"], sum(len(f["crops"]) for f in p["findings"])), ({}, 2))

    def test_unboxed_finding_that_cannot_be_placed_is_withheld_and_queued(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_city(Path(tmp), "philadelphia", [HOME])
            tags = good_tags(4, photos=rooms4(), defects=[dict(trash(1, "exterior_rear_or_side"), box=None)])
            doc, _ = run(Path(tmp), FindingBackend([ok(tags)], finds=[place((0, None, None))]))
            record = stored(tmp)[HOME["url"]]
            self.assertEqual(record["tags"]["defects"][0]["withheld"], "no_box")
            self.assertEqual(doc["listings"][0]["photo"]["withheld"], {"no_box": 1})
            self.assertIn("withheld", la.needs_retag(record))

    def test_stored_unboxed_finding_queues_a_retag(self):
        record = {"promptVersion": "listing-tags-v5", "tags": {"defects": [
            {"type": "peeling_paint", "photo_index": 0, "evidence": "x", "confidence": 0.7, "box": None}]}}
        self.assertIn("1 findings withheld", la.needs_retag(record))
        self.assertIsNone(la.needs_retag(dict(record, source="Movoto", cropsRemoved=True)))   # crops taken down


class CountedEqualsShownTests(unittest.TestCase):
    def compact(self, tmp, defects, photos):
        for d in defects:
            if d.get("crop"):
                Path(tmp, d["crop"]).write_bytes(b"\xff\xd8\xff")
        tags = dict(good_tags(len(photos), photos=photos, condition={"value": "updated", "confidence": 0.8}),
                    defects=defects)
        return la._compact_photo({"tags": tags, "positions": list(range(len(photos)))}, "philadelphia", tmp,
                                 {"type": "Condo", "beds": 1, "baths": 1})

    def test_withheld_findings_do_not_count_until_verified(self):
        photos = [photo(0, "kitchen", "kitchen-1"), photo(1, "bathroom", "bathroom-1"), photo(2, "bedroom", "bedroom-1"),
                  photo(3, "living_room", "living_room-1")] + [photo(i, "bedroom", "bedroom-1") for i in range(4, 10)]
        shown = {"type": "peeling_paint", "photo_index": 0, "evidence": "paint", "confidence": 0.9, "box": BOX,
                 "gallery_position": 0, "crop": "a" * 20 + ".jpg", "shown": True, "pointVersion": 2, "point": None}
        held = {"type": "structural_cracks", "photo_index": 1, "evidence": "crack", "confidence": 0.9, "box": BOX,
                "gallery_position": 1, "crop": "b" * 20 + ".jpg", "pointVersion": 2, "point": None, "shown": False,
                "withheld": "not_shown"}
        with tempfile.TemporaryDirectory() as tmp:
            p = self.compact(tmp, [shown, held], photos)
            alone = self.compact(tmp, [shown], photos)
            self.assertEqual((p["score"], p["findingCount"], len(p["findings"])), (alone["score"], 1, 1))
            only_held = self.compact(tmp, [held], photos)
            self.assertEqual((only_held["findingCount"], only_held["seenClean"]["value"]), (0, "not_enough_shown"))
            self.assertEqual(only_held["score"], self.compact(tmp, [], photos)["score"])
            self.assertEqual(self.compact(tmp, [], photos)["seenClean"]["value"], "no_problems_seen")
            verified = dict(held, shown=True)
            verified.pop("withheld")
            later = self.compact(tmp, [shown, verified], photos)
            self.assertEqual((later["findingCount"], later["withheld"]), (2, {}))
            self.assertLess(later["score"], p["score"])


class StoredEntryTests(unittest.TestCase):
    """Entries tagged with photo numbers (v5): checked crops stay, the rest are checked before they are shown."""

    def store(self, root, defects, repairs=()):
        crops = Path(root, "analysis", "crops", "philadelphia")
        crops.mkdir(parents=True)
        for d in defects:
            if d.get("crop"):
                (crops / d["crop"]).write_bytes(b"\xff\xd8\xff" + d["crop"].encode())
        subject = la.photo_subject(HOME)
        record = {"url": HOME["url"], "address": HOME["address"], "date": HOME["date"], "price": HOME["price"],
                  "positions": [0, 1, 2, 3], "model": "haiku", "promptVersion": "listing-tags-v5",
                  "key": la.cache_key(subject, "haiku", "listing-tags-v5"), "repairs": list(repairs),
                  "tags": dict(good_tags(4, photos=rooms4()), defects=defects)}
        Path(root, "analysis", "philadelphia.json").write_text(json.dumps({"version": 1, "results": {HOME["url"]: record}}))

    def v5(self, i, crop, **extra):
        return {"type": "debris_or_cleanout_needed", "item": "trash bags", "photo_index": i, "gallery_position": i,
                "evidence": "black trash bags at garage", "confidence": 0.6, "box": BOX, "crop": crop, "cropVersion": 2,
                "mark": None, **extra}

    def test_unchecked_crops_are_hidden_then_checked_and_wrong_ones_removed(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_city(Path(tmp), "philadelphia", [HOME])
            pinned = "a" * 20 + ".jpg"      # a point was put on the damage before: checked
            missed = "b" * 20 + ".jpg"      # asked before, not found: the Woodbine case
            never = "c" * 20 + ".jpg"       # never asked (a Codex listing)
            self.store(tmp, [self.v5(1, pinned, point={"x": 0.4, "y": 0.5}, pointVersion=1),
                             self.v5(0, missed, point=None, pointVersion=1), self.v5(3, never)])
            # a publish-only run cannot check: only the checked crop is published, and copied to the site
            doc, _ = la.analyse_city(Path(tmp), "philadelphia", now=NOW, log=lambda *_: None, cache_dir=Path(tmp, "analysis"))
            p = doc["listings"][0]["photo"]
            self.assertEqual([c.rsplit("/", 1)[1] for f in p["findings"] for c in f["crops"]], [pinned])
            self.assertEqual(p["withheld"], {"pending_check": 2})
            # a tagging run checks the other two first; the one that does not show its finding is removed
            backend = FindingBackend([], located=[lambda n, w: pts((0, 0, 0, False, False), (1, 0.3, 0.3, True, True))])
            doc, report = run(Path(tmp), backend, limit=0)
            self.assertEqual(report["checked"]["notShown"], 1)
            by = {d["crop"]: d for d in stored(tmp)[HOME["url"]]["tags"]["defects"]}
            self.assertEqual((by[missed]["withheld"], by[never]["shown"]), ("not_shown", True))
            self.assertFalse(Path(tmp, "analysis", "crops", "philadelphia", missed).exists())
            p = doc["listings"][0]["photo"]
            self.assertEqual(sorted(c.rsplit("/", 1)[1] for f in p["findings"] for c in f["crops"]), sorted([pinned, never]))
            self.assertEqual(p["withheld"], {"not_shown": 1})
            self.assertIn("withheld", la.needs_retag(stored(tmp)[HOME["url"]]))

    def test_withheld_listing_is_retagged_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_city(Path(tmp), "philadelphia", [HOME])
            self.store(tmp, [self.v5(0, "b" * 20 + ".jpg", point=None, pointVersion=2, shown=False, withheld="not_shown")])
            tags = good_tags(4, photos=rooms4(), defects=[trash(1, "exterior_rear_or_side")])
            plan, report = run(Path(tmp), FindingBackend([]), dry_run=True)
            self.assertIn("withheld", report["planned"][0]["reason"])
            doc, report = run(Path(tmp), FindingBackend([ok(tags)]))
            self.assertEqual(report["tagged"], 1)
            record = stored(tmp)[HOME["url"]]
            self.assertEqual((record["promptVersion"], record["retagAttempts"]), (la.PROMPT_VERSION, 1))
            self.assertEqual(len(doc["listings"][0]["photo"]["findings"]), 1)
            record["tags"]["defects"][0]["withheld"] = "not_shown"     # even if it fails again: not re-tagged again
            self.assertIsNone(la.needs_retag(record))

    def test_photos_left_undescribed_by_numbering_are_retagged(self):
        record = {"repairs": ["photo entry 12: index out of range or repeated, dropped"], "tags": {"defects": []}}
        self.assertIn("numbering", la.needs_retag(record))
        self.assertIsNone(la.needs_retag(dict(record, retagAttempts=1)))

    def test_nothing_is_published_without_a_checked_crop(self):
        tags = good_tags(2, photos=[photo(0, "kitchen", "kitchen-1"), photo(1, "kitchen", "kitchen-1")], defects=[
            {"type": "peeling_paint", "photo_index": 0, "evidence": "x", "confidence": 0.9, "box": None, "gallery_position": 0},
            {"type": "peeling_paint", "photo_index": 1, "evidence": "y", "confidence": 0.9, "box": BOX, "gallery_position": 1,
             "crop": "d" * 20 + ".jpg", "shown": True, "pointVersion": 2, "point": None},
            {"type": "water_stain_wall", "photo_index": 1, "evidence": "z", "confidence": 0.9, "box": BOX,
             "gallery_position": 1, "crop": "e" * 20 + ".jpg"}])
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("d" * 20 + ".jpg", "e" * 20 + ".jpg"):
                Path(tmp, name).write_bytes(b"\xff\xd8\xff")
            p = la._compact_photo({"tags": tags, "positions": [0, 1]}, "philadelphia", tmp)
        self.assertEqual([f["crops"] for f in p["findings"]], [["analysis/crops/philadelphia/" + "d" * 20 + ".jpg"]])
        self.assertTrue(all(d.get("crop") for d in p["defects"]))
        self.assertEqual(p["withheld"], {"no_box": 1, "pending_check": 1})

    def test_recut_crop_is_checked_again(self):
        d = self.v5(1, None, point={"x": 0.4, "y": 0.5}, pointVersion=1)
        d.pop("crop")
        d.pop("mark")
        with tempfile.TemporaryDirectory() as tmp:
            subject = la.photo_subject(HOME)
            record = {"url": HOME["url"], "model": "haiku", "promptVersion": "listing-tags-v5",
                      "key": la.cache_key(subject, "haiku", "listing-tags-v5"), "tags": {"defects": [d]}}
            la.recut_small_crops({HOME["url"]: record}, [HOME], "philadelphia", Path(tmp), cropper, loader=loader,
                                 log=lambda *_: None)
        self.assertTrue(d["crop"])
        self.assertNotIn("pointVersion", d)
        self.assertTrue(la.needs_check(d))


if __name__ == "__main__":
    unittest.main()
