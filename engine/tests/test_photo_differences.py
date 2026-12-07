"""Photo differences (listing_analysis compare pass) and how the site shows them (listing_cards photo_inconsistencies)."""
import json
import re
import tempfile
import unittest
from pathlib import Path

from engine import listing_analysis as la
from engine import listing_cards as lc
from engine import photo_hold
from engine.tests.test_listing_analysis import png

LABELS = ["KQTW", "MNPR", "ZXYB"]
BOX = {"x": 0.4, "y": 0.5, "w": 0.15, "h": 0.15}

# Every word or idea the site never uses about a photo difference: a cause, an editing or staging word, a verdict,
# a hedge, a single-photo impression, a photo's code.
BANNED = (r"edit", r"stag", r"virtual", r"alter", r"generat", r"render", r"retouch", r"fake", r"artificial", r"digital",
          r"manipulat", r"composit", r"\bai\b", r"cgi", r"computer", r"synthetic", r"insert", r"\badded\b", r"\bplaced\b",
          r"past", r"replac", r"possibl", r"suspect", r"look", r"appear", r"seem", r"likely", r"unnatural", r"illustrat",
          r"watermark", r"label", r"lighting", r"saturat", r"because", r"removed", r"renovat", r"repaired",
          r"\b[A-Z]{4}\b", r"photo \d")


def entry(a="KQTW", b="MNPR", text="Room is empty in one photo and furnished in the other", kind="furnished_vs_empty",
          room="living_room", box_a=BOX, box_b=BOX, confidence=0.8):
    return {"photo_a": a, "photo_b": b, "room": room, "same_room_evidence": "same two windows and radiator",
            "kind": kind, "text": text, "box_a": box_a, "box_b": box_b, "confidence": confidence}


class Checker:
    """Stands in for ClaudeCLI's compare and check_pairs calls."""

    def __init__(self, differences, checks=None):
        self.differences, self.checks, self.calls, self.seen = differences, checks, [], []

    def compare(self, prompt, workdir, files, schema):
        self.calls.append("compare")
        self.seen.append(sorted(p.name for p in Path(workdir).iterdir()))
        labels = schema["properties"]["differences"]["items"]["properties"]["photo_a"]["enum"]
        rows = [dict(d, photo_a=labels[d["photo_a"]], photo_b=labels[d["photo_b"]]) for d in self.differences]
        return {"structured_output": {"differences": rows}, "usage": {}, "total_cost_usd": 0.01}

    def check_pairs(self, prompt, workdir, files=None):
        self.calls.append("check")
        self.seen.append(sorted(p.name for p in Path(workdir).iterdir()))
        n = len(files) // 2
        checks = self.checks if self.checks is not None else [{"i": i, "same_spot": True, "shown": True} for i in range(n)]
        return {"structured_output": {"checks": checks}, "usage": {}, "total_cost_usd": 0.01}


class SchemaAndWordingTests(unittest.TestCase):
    def test_schema_names_photos_by_this_calls_labels(self):
        s = la.diff_schema(LABELS)
        item = s["properties"]["differences"]["items"]
        self.assertEqual(item["properties"]["photo_a"]["enum"], LABELS)
        self.assertEqual(set(item["required"]), set(item["properties"]))
        self.assertEqual(item["properties"]["kind"]["enum"], la.DIFF_KINDS)

    def test_listed_home_and_photo_treatment_rules(self):
        # the owner's review (2026-12-07): a neighbour greyed out beside a row house was published as a sky
        # difference. Every prompt names the listed home and treats photo treatment as no difference.
        for prompt in (la.COMPARE_INSTRUCTIONS, la.DIFF_CHECK_INSTRUCTIONS, la.INSTRUCTIONS):
            text = prompt.lower()
            self.assertIn("neighbouring building", text)
            self.assertIn("greyscale" if prompt is not la.INSTRUCTIONS else "greyed", text)
        for prompt in (la.COMPARE_INSTRUCTIONS, la.INSTRUCTIONS):
            text = prompt.lower()
            for must in ("which building is the listed home", "house number", "left in colour",
                         "clearly a neighbour", "when you cannot tell whether the building",
                         "unsure_home true and a confidence of at most 0.4"):
                self.assertIn(must, text)
        check = la.DIFF_CHECK_INSTRUCTIONS.lower()
        self.assertIn("clearly shows a neighbouring building", check)
        self.assertIn("unsure_home = true when you cannot tell", check)
        self.assertIn("photo treatment is not a difference", la.COMPARE_INSTRUCTIONS.lower())
        self.assertIn("photo treatment is never a difference", la.DIFF_CHECK_INSTRUCTIONS.lower())
        self.assertNotIn("sky_or_weather_differs", la.DIFF_KINDS)
        self.assertNotIn("sky_or_weather_differs", la.COMPARE_INSTRUCTIONS)
        self.assertNotIn("sky_or_weather_differs", json.dumps(la.diff_schema(LABELS)))
        # the code-side net: lines about treatment or another building are never kept
        for t in ("Sky is dusk-coloured in one photo and pale grey in the other",
                  "Facade is in colour in one photo and grey in the other", "House is greyed out in one photo, not in the other",
                  "Neighbouring facade is red in one photo and grey in the other", "Room is darker with shadows in one photo and the other",
                  "Lawn is covered in snow in one photo and green in the other", "Window glow in one photo, not in the other",
                  "Wall is blurred in one photo and sharp in the other"):
            self.assertTrue(la.diff_is_treatment(t), t)
            self.assertIsNone(la.diff_text_ok(t), t)
        # stored under the dropped kind, or with such a line: never published, on either side
        record = {"positions": [0, 1], "photoDifferences": [
            {"text": "Sky is dusk-coloured in one photo and pale grey in the other", "kind": "sky_or_weather_differs",
             "room": "exterior_front", "confidence": 0.9, "photos": [0, 1], "crops": ["0123456789abcdef0123.jpg", "0123456789abcdef0124.jpg"], "shares": [0.1, 0.1], "shown": True},
            {"text": "Door is red in one photo and green in the other", "kind": "sky_or_weather_differs",
             "room": "exterior_front", "confidence": 0.9, "photos": [0, 1], "crops": ["0123456789abcdef0123.jpg", "0123456789abcdef0124.jpg"], "shares": [0.1, 0.1], "shown": True},
            {"text": "Door is red in one photo and green in the other", "kind": "window_or_door_differs",
             "room": "exterior_front", "confidence": 0.9, "photos": [0, 1], "crops": ["0123456789abcdef0123.jpg", "0123456789abcdef0124.jpg"], "shares": [0.1, 0.1], "shown": True}], "compareVersion": 1}
        self.assertEqual([d["kind"] for d in la.published_differences(record)], ["window_or_door_differs"])
        photo = {"differencesChecked": True, "differences": [
            {"text": "Sky is dusk-coloured in one photo and pale grey in the other", "room": "exterior_front", "confidence": 0.8,
             "crops": ["a.jpg", "b.jpg"], "shares": [0.1, 0.1]},
            {"text": "Door is red in one photo and green in the other", "room": "exterior_front", "confidence": 0.8,
             "crops": ["a.jpg", "b.jpg"], "shares": [0.1, 0.1]}]}
        self.assertEqual([x["text"] for x in lc.photo_inconsistencies(photo)], ["Door is red in one photo and green in the other"])
        old = {"editing": {"suspected": [
            {"evidence": "uniform purple dusk sky differs from daytime exterior in photo 3", "confidence": 0.9},
            {"evidence": "boarded window differs from photo 0", "confidence": 0.8}]}}
        self.assertEqual(lc.photo_inconsistencies(old), [])     # older lines: no crop pair, never published

    def test_prompt_asks_for_facts_never_causes(self):
        text = la.COMPARE_INSTRUCTIONS.lower()
        for must in ("same room", "fixed features", "furniture is never evidence", "box the same small area",
                     "never say why two photos differ", "lights on or off", "camera angle", "an empty list is the usual"):
            self.assertIn(must, text)

    def test_lines_state_only_what_differs(self):
        good = ["Room is empty in one photo and furnished in the other",
                "Window is boarded in one photo and glazed in the other", "Ceiling stain in one photo, not in the other",
                "Floor is carpet in one photo and wood in the other",
                "Wall is blue in one photo and white in the other", "Light fixture in one photo, not in the other",
                "Cast iron radiator in one photo, not in the other"]
        for t in good:
            self.assertEqual(la.diff_text_ok(t), t)
            for pattern in BANNED:
                self.assertIsNone(re.search(pattern, t, 0 if pattern.startswith(r"\b[A-Z]") else re.I), (pattern, t))
        bad = ["Furniture added to an empty room in one photo, not in the other",
               "Room looks staged in one photo and empty in the other",
               "Sofa was digitally inserted in one photo, not in the other",
               "Room is virtually staged in one photo and empty in the other",
               "Sky replaced in one photo, not in the other", "Lighting is warmer in one photo than in the other",
               "Colours saturated in one photo and muted in the other",
               "Stain in KQTW, not in the other photo", "Stain in photo 3, not in the other one",
               "Ceiling stain probably painted over in one photo, not in the other",
               "Wall repaired in one photo and cracked in the other", "Kitchen renovated in one photo, not in the other",
               "Ceiling stain removed in one photo, not in the other",
               "The 'virtually staged' text in one photo, not in the other",
               "Room is empty", "x" * 120 + " in one photo and in the other",
               "Neighbours' people visible in one photo, not in the other"]
        for t in bad:
            self.assertIsNone(la.diff_text_ok(t), t)

    def test_validation_keeps_checked_entries_and_drops_the_rest(self):
        repairs = []
        rows = [entry(confidence=0.7),
                entry(text="Furniture added to the room in one photo, not in the other"),   # a cause: dropped
                entry(a="KQTW", b="KQTW"),                                                  # one photo twice
                entry(a="ABCD"),                                                            # not this call's
                entry(room="floor_plan"),                                                   # not a room
                entry(a="MNPR", b="KQTW", confidence=0.9),                                  # same pair and kind
                entry(a="KQTW", b="ZXYB", kind="present_vs_absent", text="Ceiling stain in one photo, not in the other",
                      box_a={"x": 0, "y": 0, "w": 0.9, "h": 0.9}, confidence=0.95)]         # too big a box: None
        out = la.validate_differences({"differences": rows}, LABELS, repairs)
        self.assertEqual([(d["a"], d["b"], d["kind"], d["confidence"]) for d in out],
                         [(0, 2, "present_vs_absent", 0.95), (0, 1, "furnished_vs_empty", 0.7)])
        self.assertIsNone(out[0]["boxes"][0])
        self.assertEqual(len(repairs), 4)
        with self.assertRaises(ValueError):
            la.validate_differences({"differences": [{"photo_a": "KQTW"}]}, LABELS)
        with self.assertRaises(ValueError):
            la.validate_differences({"nope": []}, LABELS)

    def test_candidates_are_rooms_shown_twice(self):
        photos = [{"index": i, "room": r} for i, r in enumerate(
            ["exterior_front", "living_room", "living_room", "kitchen", "floor_plan", "floor_plan", "bedroom", "bedroom",
             "bedroom", "unclear", "unclear"])]
        self.assertEqual(la.compare_candidates({"photos": photos}), [1, 2, 6, 7, 8])
        self.assertEqual(la.compare_candidates({"photos": photos}, limit=4), [1, 2, 6, 8])   # spread over the bedrooms
        self.assertEqual(la.compare_candidates({"photos": photos[:4]}), [1, 2])
        self.assertEqual(la.compare_candidates({"photos": []}), [])


class CropPairTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.work, self.crops = self.dir / "work", self.dir / "crops"
        self.work.mkdir()
        for i in range(3):
            (self.work / f"photo-{i}.png").write_bytes(png(400, 300))
        self.files = [(i, f"photo-{i}.png", 10 + i, LABELS[i]) for i in range(3)]
        self.cut = []

    def tearDown(self):
        self.tmp.cleanup()

    def cropper(self, path, box):
        self.cut.append((Path(path).name, box))
        return f"crop of {Path(path).name} at {box}".encode()

    def test_a_pair_is_two_small_crops_or_none(self):
        diffs = la.validate_differences({"differences": [
            entry(confidence=0.9),
            entry(a="KQTW", b="ZXYB", kind="present_vs_absent", text="Ceiling stain in one photo, not in the other",
                  box_b={"x": 0.2, "y": 0.2, "w": 0.54, "h": 0.54}),      # cut would be 29% of the photo: no pair
            entry(a="MNPR", b="ZXYB", kind="window_or_door_differs",
                  text="Window is boarded in one photo and glazed in the other", box_a=None)]}, LABELS)
        made = la.make_diff_crops(self.work, [(lb, n) for _, n, _, lb in self.files], diffs, self.crops, self.cropper)
        self.assertEqual(made, 2)
        pair, big, nobox = diffs
        self.assertEqual(len(pair["crops"]), 2)
        self.assertTrue(la.diff_crops_ok(pair))
        self.assertTrue(all(0 < s <= la.DIFF_CROP_MAX_SHARE + la.DIFF_SHARE_SLACK for s in pair["shares"]))
        self.assertEqual((big.get("crops"), big["cropSkipped"]), (None, "too_large"))
        self.assertEqual((nobox.get("crops"), nobox["cropSkipped"]), (None, "no_box"))
        self.assertEqual(len(self.cut), 2)                       # nothing cut for a pair that does not fit
        # the check every published pair passes, and that fails a crop over the limit
        self.assertFalse(la.diff_crops_ok({"crops": ["a.jpg", "b.jpg"], "shares": [0.1, 0.3]}))
        self.assertFalse(la.diff_crops_ok({"crops": ["a.jpg", "b.jpg"], "shares": [0.1]}))
        self.assertTrue(la.diff_crops_ok({"crops": []}))
        self.assertLessEqual(la.crop_share(BOX, 400, 300), la.DIFF_CROP_MAX_SHARE + la.DIFF_SHARE_SLACK)

    def test_whole_pass_crops_checks_and_withholds(self):
        checker = Checker([dict(entry(confidence=0.9), photo_a=0, photo_b=1),
                           dict(entry(kind="present_vs_absent", text="Ceiling stain in one photo, not in the other"),
                                photo_a=0, photo_b=2)],
                          checks=[{"i": 0, "same_spot": True, "shown": True}, {"i": 1, "same_spot": False, "shown": True}])
        tags = {"photos": [{"index": i, "room": "living_room"} for i in range(3)]}
        acc = []
        diffs, calls, limit = la.compare_pass(checker, self.work, self.files, tags, self.crops, self.cropper, acc.append)
        self.assertEqual((calls, limit, checker.calls), (2, None, ["compare", "check"]))
        self.assertEqual(len(acc), 2)
        self.assertTrue(all(n.startswith("photo-") for n in checker.seen[0]))
        self.assertEqual(checker.seen[1], ["pair-0-a.jpg", "pair-0-b.jpg", "pair-1-a.jpg", "pair-1-b.jpg"])
        first, second = diffs
        self.assertEqual((first["photos"], first["shown"], first.get("withheld")), ([0, 1], True, None))
        self.assertEqual((second["photos"], second["shown"], second["withheld"]), ([0, 2], False, "not_shown"))
        # published: the confirmed pair only, at its gallery positions
        record = {"positions": [10, 11, 12], "photoDifferences": diffs, "compareVersion": la.COMPARE_VERSION}
        shown = la.published_differences(record, self.crops)
        self.assertEqual([(d["text"], d["gallery"]) for d in shown], [(first["text"], [10, 11])])
        # retention keeps the pair's crops; a takedown removes them and the line with them
        self.assertEqual(la._diff_crops(record, True), set(first["crops"]))
        self.assertEqual(la._diff_crops(record, False), set(first["crops"]))
        stripped = la._strip_crops(json.loads(json.dumps(record)))
        self.assertEqual(set(stripped), set(first["crops"]) | set(second["crops"]))

    def test_an_entry_naming_a_photo_of_another_room_is_dropped(self):
        # a label slip: the answer says bedroom, the tagger called photo 2 a kitchen
        checker = Checker([dict(entry(room="bedroom"), photo_a=0, photo_b=2),
                           dict(entry(room="dining_room"), photo_a=0, photo_b=1)])
        tags = {"photos": [{"index": 0, "room": "bedroom"}, {"index": 1, "room": "bedroom"}, {"index": 2, "room": "kitchen"},
                           {"index": 3, "room": "kitchen"}]}
        (self.work / "photo-3.png").write_bytes(png(400, 300))
        files = self.files + [(3, "photo-3.png", 13, "ZZZZ")]
        diffs, _, _ = la.compare_pass(checker, self.work, files, tags, self.crops, self.cropper, lambda _o: None)
        self.assertEqual(diffs, [])
        self.assertTrue(la.same_room_kind("dining_room", "living_room"))
        self.assertTrue(la.same_room_kind("exterior_rear_or_side", "exterior_front"))
        self.assertFalse(la.same_room_kind(None, "bedroom"))

    def test_a_listing_with_no_room_shown_twice_makes_no_call(self):
        checker = Checker([])
        tags = {"photos": [{"index": 0, "room": "kitchen"}, {"index": 1, "room": "bathroom"}]}
        self.assertEqual(la.compare_pass(checker, self.work, self.files, tags, self.crops, self.cropper, lambda _o: None),
                         ([], 0, None))
        self.assertEqual(checker.calls, [])

    def test_unanswered_pair_is_not_published(self):
        checker = Checker([dict(entry(), photo_a=0, photo_b=1)], checks=[])
        tags = {"photos": [{"index": i, "room": "living_room"} for i in range(2)]}
        diffs, _, _ = la.compare_pass(checker, self.work, self.files[:2], tags, self.crops, self.cropper, lambda _o: None)
        self.assertEqual(diffs[0]["withheld"], "pending_check")
        self.assertEqual(la.published_differences({"positions": [0, 1], "photoDifferences": diffs}), [])


class SiteTests(unittest.TestCase):
    def photo(self, **over):
        p = {"findings": [{"type": "water_stain_ceiling", "confidence": 0.9, "rooms": 1, "crops": ["c.jpg"]}],
             "findingCount": 1, "differencesChecked": True,
             "differences": [
                 {"text": "Room is empty in one photo and furnished in the other", "room": "living_room",
                  "confidence": 0.85, "photos": [3, 4], "crops": ["analysis/crops/x/a.jpg", "analysis/crops/x/b.jpg"],
                  "marks": [None, {"x": 0.1, "y": 0.1, "w": 0.3, "h": 0.3}], "shares": [0.12, 0.12]},
                 {"text": "Ceiling stain in one photo, not in the other", "room": "bedroom", "confidence": 0.4,
                  "photos": [5, 6], "crops": ["analysis/crops/x/c.jpg", "analysis/crops/x/d.jpg"], "marks": [None, None],
                  "shares": [0.1, 0.1]},
                 {"text": "Window is boarded in one photo and glazed in the other", "room": "bedroom", "confidence": 0.7,
                  "photos": [7, 8], "crops": ["analysis/crops/x/e.jpg", "analysis/crops/x/f.jpg"], "marks": [None, None],
                  "shares": [0.1, 0.4]},                       # a crop over the limit: no pair, so never shown
                 {"text": "Wall stain in one photo, not in the other", "room": "bedroom", "confidence": 0.9},  # no crops
                 {"text": "Room looks staged in one photo, not in the other", "confidence": 0.9}]}   # never shown
        p.update(over)
        return p

    def test_new_style_items_carry_their_crop_pair(self):
        odd = lc.photo_inconsistencies(self.photo())
        self.assertEqual([(x["text"], x["lowConfidence"], x["room"]) for x in odd],
                         [("Room is empty in one photo and furnished in the other", False, "living room"),
                          ("Ceiling stain in one photo, not in the other", True, "bedroom")])
        self.assertEqual([c["caption"] for c in odd[0]["crops"]], ["Photo A", "Photo B"])
        self.assertEqual(odd[0]["crops"][0]["src"], "analysis/crops/x/a.jpg")
        self.assertEqual([c["src"] for c in odd[1]["crops"]], ["analysis/crops/x/c.jpg", "analysis/crops/x/d.jpg"])
        # a pair over the limit, or no crops at all: not published (never a line without its images)
        self.assertFalse(any(x["text"].startswith(("Window", "Wall")) for x in odd))
        self.assertEqual(photo_hold._oversize_pairs(json.dumps({"inconsistencies": odd})), 0)
        for x in odd:
            for pattern in BANNED:
                self.assertIsNone(re.search(pattern, x["text"], 0 if pattern.startswith(r"\b[A-Z]") else re.I))

    def test_old_records_keep_only_cross_photo_lines(self):
        photo = {"editing": {"suspected": [
            {"evidence": "saturated sunset sky", "confidence": 0.9},
            {"evidence": "furniture has uniform lighting", "confidence": 0.9},
            {"evidence": "boarded window differs from photo 0", "confidence": 0.8},
            {"evidence": "sofa casts no shadow on floor", "confidence": 0.8}],
            "emptyAndFurnished": [{"empty": 1, "furnished": 2, "confidence": 0.7}]}, "findings": [], "findingCount": 0}
        # no crop pair: none of them is published (owner's rule, 2026-12-07)
        self.assertEqual(lc.photo_inconsistencies(photo), [])
        card, _ = lc.photo_summary(photo)
        self.assertEqual((card["findings"], card["clearFindings"], card["inconsistencies"]), (0, 0, 0))

    def test_counting_switch(self):
        # the owner's choice (2026-12-07): inconsistencies are findings; a clear one is counted, a low-confidence one
        # is published (behind the toggle) but never counted; the purple mark counts the clear ones
        self.assertTrue(lc.INCONSISTENCIES_COUNT_AS_FINDINGS)
        card, minus = lc.photo_summary(self.photo())
        self.assertEqual((card["findings"], card["clearFindings"], card["inconsistencies"], card["allLow"]), (3, 2, 1, False))
        self.assertFalse(any("one photo" in m["text"] for m in minus))   # never a minus item (damage only)
        only_odd, _ = lc.photo_summary(self.photo(findings=[], findingCount=0))
        self.assertEqual((only_odd["findings"], only_odd["clearFindings"], only_odd["inconsistencies"], only_odd["allLow"]),
                         (2, 1, 1, False))
        only_low, _ = lc.photo_summary(self.photo(findings=[], findingCount=0, differences=[
            d for d in self.photo()["differences"] if d["confidence"] < lc.LOW_CONFIDENCE]))
        self.assertEqual((only_low["clearFindings"], only_low["inconsistencies"], only_low["allLow"]), (0, 0, True))
        old = lc.INCONSISTENCIES_COUNT_AS_FINDINGS
        lc.INCONSISTENCIES_COUNT_AS_FINDINGS = False
        try:   # switched off: damage findings only
            card, _ = lc.photo_summary(self.photo())
            self.assertEqual((card["findings"], card["clearFindings"], card["inconsistencies"]), (1, 1, 1))
        finally:
            lc.INCONSISTENCIES_COUNT_AS_FINDINGS = old


class GuardTests(unittest.TestCase):
    def test_publish_guard_fails_an_oversize_pair(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp, "data")
            (root / "philadelphia").mkdir(parents=True)
            good = {"listings": [{"photo": {"differences": [{"crops": ["a", "b"], "shares": [0.2, 0.25]}]}}]}
            (root / "philadelphia" / "listing-tags.json").write_text(json.dumps(good))
            self.assertEqual(photo_hold.check_published(root, hold_root=Path(tmp, "hold")), [])
            bad = {"photo": {"inconsistencies": [{"crops": [{"src": "a", "share": 0.2}, {"src": "b", "share": 0.31}]}]}}
            (root / "philadelphia" / "listing-detail").mkdir()
            (root / "philadelphia" / "listing-detail" / "x.json").write_text(json.dumps(bad))
            problems = photo_hold.check_published(root, hold_root=Path(tmp, "hold"))
            self.assertEqual(len(problems), 1)
            self.assertIn("photo-difference crops over the size limit", problems[0])


if __name__ == "__main__":
    unittest.main()


class UnsureHomeTests(unittest.TestCase):
    """Owner's rule (2026-12-07): a building the reader cannot tell is the listed home is reported at low confidence
    (at most UNSURE_HOME_MAX_CONFIDENCE: behind the toggle, never counted); one clearly a neighbour is never reported."""

    def test_schemas_ask_for_it(self):
        for item in (la.diff_schema(LABELS)["properties"]["differences"]["items"],
                     la.DIFF_CHECK_SCHEMA["properties"]["checks"]["items"],
                     la.tag_schema()["properties"]["defects"]["items"]):
            self.assertIn("unsure_home", item["required"])
            self.assertEqual(item["properties"]["unsure_home"], {"type": "boolean"})
        self.assertLess(la.UNSURE_HOME_MAX_CONFIDENCE, la.LOW_CONFIDENCE)
        self.assertLess(la.UNSURE_HOME_MAX_CONFIDENCE, lc.LOW_CONFIDENCE)

    def test_compare_answer_is_capped(self):
        rows = [dict(entry("KQTW", "MNPR", text="Window is boarded in one photo and glazed in the other",
                           kind="window_or_door_differs", room="exterior_front", confidence=0.9), unsure_home=True),
                dict(entry("KQTW", "ZXYB", confidence=0.9), unsure_home=False)]
        out = la.validate_differences({"differences": rows}, LABELS)
        by = {d["kind"]: d for d in out}
        self.assertEqual((by["window_or_door_differs"]["confidence"], by["window_or_door_differs"].get("unsureHome")),
                         (la.UNSURE_HOME_MAX_CONFIDENCE, True))
        self.assertEqual(by["furnished_vs_empty"]["confidence"], 0.9)
        self.assertNotIn("unsureHome", by["furnished_vs_empty"])

    def test_check_keeps_an_unsure_pair_at_low_confidence_and_withholds_a_neighbour(self):
        with tempfile.TemporaryDirectory() as tmp:
            for n in ("a.jpg", "b.jpg"):
                Path(tmp, n).write_bytes(b"x")
            diffs = [{"text": "Window is boarded in one photo and glazed in the other", "confidence": 0.8,
                      "crops": ["a.jpg", "b.jpg"]} for _ in range(3)]
            checks = [{"i": 0, "same_spot": True, "shown": True, "unsure_home": True},      # cannot tell: kept, capped
                      {"i": 1, "same_spot": True, "shown": False, "unsure_home": False},    # clearly a neighbour
                      {"i": 2, "same_spot": True, "shown": True, "unsure_home": False}]
            calls, limit = la.check_diffs(Checker([], checks), diffs, tmp, lambda _o: None)
            self.assertEqual((calls, limit), (1, None))
            self.assertEqual([(d["shown"], d.get("withheld"), d["confidence"], d.get("unsureHome")) for d in diffs],
                             [(True, None, la.UNSURE_HOME_MAX_CONFIDENCE, True), (False, "not_shown", 0.8, None),
                              (True, None, 0.8, None)])
            # an answer without the field reads as sure
            self.assertEqual(la.parse_diff_checks({"checks": [{"i": 0, "same_spot": True, "shown": True}]}, 1),
                             {0: (True, True, False)})

    def test_capped_again_at_publishing_and_shown_as_low_confidence(self):
        record = {"positions": [0, 1], "compareVersion": la.COMPARE_VERSION, "photoDifferences": [
            {"text": "Window is boarded in one photo and glazed in the other", "kind": "window_or_door_differs",
             "room": "exterior_front", "confidence": 0.9, "unsureHome": True, "photos": [0, 1], "crops": ["0123456789abcdef0123.jpg", "0123456789abcdef0124.jpg"], "shares": [0.1, 0.1], "shown": True}]}
        pub = la.published_differences(record)
        self.assertEqual(pub[0]["confidence"], la.UNSURE_HOME_MAX_CONFIDENCE)
        odd = lc.photo_inconsistencies({"differencesChecked": True, "differences": pub})
        self.assertTrue(odd[0]["lowConfidence"])
        card, _ = lc.photo_summary({"differencesChecked": True, "differences": pub, "findings": [], "findingCount": 0})
        self.assertEqual((card["findings"], card["clearFindings"], card["inconsistencies"]), (1, 0, 0))

    def test_unsure_defect_is_low_confidence_and_never_scored(self):
        from engine.tests.test_listing_analysis import good_tags
        base = good_tags(2, defects=[])
        sure = la.validate_tags(good_tags(2, defects=[
            {"type": "roof_damage", "photo_index": 0, "evidence": "missing shingles on roof", "confidence": 0.9,
             "box": None}]), 2)
        unsure = la.validate_tags(good_tags(2, defects=[
            {"type": "roof_damage", "photo_index": 0, "evidence": "missing shingles on roof", "confidence": 0.9,
             "box": None, "unsure_home": True}]), 2)
        d = unsure["defects"][0]
        self.assertEqual((d["confidence"], d["unsureHome"]), (la.UNSURE_HOME_MAX_CONFIDENCE, True))
        self.assertNotIn("unsureHome", sure["defects"][0])
        clean = la.condition_score(la.validate_tags(base, 2))
        self.assertLess(la.condition_score(sure), clean)
        self.assertEqual(la.condition_score(unsure), clean)          # the uncertain building moves nothing


class TaggingRunTests(unittest.TestCase):
    """The compare pass inside the normal tagging run: new listings only, its calls counted against --max-calls."""

    def backend(self, tags, differences):
        from engine.tests.test_listing_analysis import LocatingBackend, ok

        class Both(LocatingBackend):
            def __init__(self):
                super().__init__([ok(tags)])
                self.checker = Checker(differences)

            def compare(self, *a):
                return self.checker.compare(*a)

            def check_pairs(self, *a):
                return self.checker.check_pairs(*a)
        return Both()

    def setUp(self):
        from engine.tests.test_listing_analysis import good_tags, photo, write_city
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.home = {"url": "https://a.test/d", "address": "1 Main St Philadelphia, PA 19123", "date": "2026-11-23",
                     "price": 100000, "beds": 2, "photos": [f"https://img.test/d{i}.jpg" for i in range(4)]}
        write_city(self.root, "philadelphia", [self.home])
        self.tags = good_tags(4, photos=[photo(i, "living_room" if i < 2 else "bedroom",
                                               "living_room-1" if i < 2 else f"bedroom-{i}") for i in range(4)])

    def tearDown(self):
        self.tmp.cleanup()

    def store(self):
        return json.loads(Path(self.root, "analysis", "philadelphia.json").read_text())["results"]

    def test_new_listing_is_compared_and_its_calls_count(self):
        from engine.tests.test_listing_analysis import run_tagging
        backend = self.backend(self.tags, [entry(a=0, b=1)])
        _, report = run_tagging(self.root, backend)
        self.assertEqual(backend.checker.calls, ["compare"])     # the test photos have no size: no crops, no check
        record = self.store()[self.home["url"]]
        self.assertEqual((record["compareVersion"], record["compareCalls"]), (la.COMPARE_VERSION, 1))
        # one tagging call, the locate calls and the compare call
        self.assertEqual(report["calls"], 1 + record["locateCalls"] + 1)

    def test_listing_tagged_before_the_pass_is_not_compared_on_a_retag(self):
        from engine.tests.test_listing_analysis import run_tagging
        run_tagging(self.root, self.backend(self.tags, []))
        path = Path(self.root, "analysis", "philadelphia.json")
        doc = json.loads(path.read_text())
        for k in ("compareVersion", "compareCalls", "photoDifferences"):
            doc["results"][self.home["url"]].pop(k)
        path.write_text(json.dumps(doc))
        backend = self.backend(self.tags, [entry(a=0, b=1)])
        _, report = run_tagging(self.root, backend, urls=[self.home["url"]])
        self.assertEqual(backend.checker.calls, [])
        record = self.store()[self.home["url"]]
        self.assertNotIn("compareVersion", record)
        self.assertEqual(report["calls"], 1 + record["locateCalls"])


class EditKindGuardTests(unittest.TestCase):
    def test_publish_guard_fails_a_suspected_edit_in_a_published_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, store = Path(tmp, "data"), Path(tmp, "store")
            (root / "alameda").mkdir(parents=True)
            (root / "analysis").mkdir()
            store.mkdir()
            tags = root / "alameda" / "listing-tags.json"
            # published as it is now: the seller's label and the plain observed lines only
            ok = {"listings": [{"photo": {"editing": {
                "labelled": [{"photo": 0, "text": "Virtually Staged"}],
                "observed": [{"photo": 3, "text": "Boarded window differs from another photo", "confidence": 0.7}],
                "emptyAndFurnished": [], "checked": True}}}]}
            tags.write_text(json.dumps(ok))
            self.assertEqual(photo_hold.check_published(root, hold_root=Path(tmp, "hold")), [])
            for bad in ({"photo": {"editing": {"suspected": [{"photo": 1, "evidence": "dusk sky", "confidence": 0.5}]}}},
                        {"photo": {"editing": {"suspected": [], "x": {"kind": "sky_replaced"}}}},
                        {"kind": "heavily_edited"}, {"kind": "ai_generated"}, {"kind": "virtually_staged"}):
                tags.write_text(json.dumps({"listings": [bad]}))
                problems = photo_hold.check_published(root, hold_root=Path(tmp, "hold"))
                self.assertEqual(len(problems), 1, bad)
                self.assertIn("suspected photo edit", problems[0])
            # an empty list is not a suspicion; a local run's store under the root (analysis/<city>.json) is not a
            # published file; a store is checked by its own rule (StoreEditGuardTests)
            tags.write_text(json.dumps({"editing": {"suspected": []}}))
            raw = json.dumps({"results": {"u": {"tags": {"edit_suspicions": [{"kind": "heavily_edited"}]}}}})
            Path(root, "analysis", "alameda.json").write_text(raw)
            self.assertEqual(photo_hold.check_published(root, hold_root=Path(tmp, "hold")), [])


class UnpairedGuardTests(unittest.TestCase):
    def test_publish_guard_fails_an_inconsistency_without_its_crop_pair(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp, "data")
            (root / "philadelphia" / "listing-detail").mkdir(parents=True)
            detail = root / "philadelphia" / "listing-detail" / "x.json"
            pair = [{"src": "a", "share": 0.1}, {"src": "b", "share": 0.1}]
            detail.write_text(json.dumps({"photo": {"inconsistencies": [{"text": "Room is empty in one photo and furnished "
                                                                          "in the other", "crops": pair}]}}))
            self.assertEqual(photo_hold.check_published(root, hold_root=Path(tmp, "hold")), [])
            detail.write_text(json.dumps({"photo": {"inconsistencies": [
                {"text": "Same room shown empty and furnished", "confidence": 0.7, "lowConfidence": False}]}}))
            problems = photo_hold.check_published(root, hold_root=Path(tmp, "hold"))
            self.assertEqual(len(problems), 1)
            self.assertIn("1 photo inconsistencies without their crop pair", problems[0])
            detail.unlink()
            tags = root / "philadelphia" / "listing-tags.json"
            tags.write_text(json.dumps({"listings": [{"photo": {"differences": [
                {"text": "Window is boarded in one photo and glazed in the other", "crops": []}]}}]}))
            self.assertEqual(len(photo_hold.check_published(root, hold_root=Path(tmp, "hold"))), 1)


class StoreEditGuardTests(unittest.TestCase):
    def test_publish_guard_fails_a_retired_edit_answer_in_a_store(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp, "store")
            (store / "tag-history").mkdir(parents=True)
            path = store / "alameda.json"
            clean = {"version": 1, "results": {"u": {"tags": {"staging_labels": [{"photo_index": 0, "text": "Virtually Staged"}],
                                                              "staging": {"value": "staged", "confidence": 0.8}}}}}
            path.write_text(json.dumps(clean))
            self.assertEqual(photo_hold.check_published(stores=[store], hold_root=Path(tmp, "hold")), [])
            for bad in ({"edit_suspicions": [{"photo_index": 0, "kind": "heavily_edited", "evidence": "x", "confidence": 0.6}]},
                        {"edit_suspicions": [{"photo_index": 0}]}, {"x": {"kind": "ai_generated"}}):
                path.write_text(json.dumps({"version": 1, "results": {"u": {"tags": bad}}}))
                problems = photo_hold.check_published(stores=[store], hold_root=Path(tmp, "hold"))
                self.assertEqual(len(problems), 1, bad)
                self.assertIn("retired answer", problems[0])
            path.write_text(json.dumps(clean))
            (store / "tag-history" / "alameda.jsonl").write_text('{"kind":"sky_replaced"}\n')
            self.assertEqual(len(photo_hold.check_published(stores=[store], hold_root=Path(tmp, "hold"))), 1)
            # an empty list (an old record not yet rewritten would be caught; an empty one says nothing)
            (store / "tag-history" / "alameda.jsonl").write_text('{"edit_suspicions":[]}\n')
            self.assertEqual(photo_hold.check_published(stores=[store], hold_root=Path(tmp, "hold")), [])
