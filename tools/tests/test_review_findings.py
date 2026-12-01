"""Pure parts of tools/review_findings.py: sampling, the answer log, the report, the training adapter."""
import json
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import review_findings as rf  # noqa: E402


def make_items(n_listings=40, per=6, types=("a", "b", "c", "rare")):
    items = []
    for li in range(n_listings):
        for j in range(per):
            t = types[(li + j) % (len(types) - 1)] if (li * per + j) % 50 else "rare"
            conf = round(((li * 7 + j * 13) % 100) / 100, 2)
            f = {"type": t, "item": f"x{j}", "room": "kitchen", "evidence": "e", "confidence": conf}
            items.append({"key": rf.content_key("live", f"u{li}", f, [f"img{li}-{j}"]), "listing": f"L{li}",
                          "type": t, "confidence": conf, "source": "live", "index": j,
                          "images": [{"name": f"img{li}-{j}"}]})
    return items


class Sampling(unittest.TestCase):
    def test_size_deterministic_and_order_independent(self):
        items = make_items()
        a = rf.sample(items, 60, seed=3)
        b = rf.sample(list(reversed(items)), 60, seed=3)
        self.assertEqual(len(a), 60)
        self.assertEqual([x["key"] for x in a], [x["key"] for x in b])
        self.assertEqual(len({x["key"] for x in a}), 60)
        self.assertNotEqual([x["key"] for x in a], [x["key"] for x in rf.sample(items, 60, seed=4)])

    def test_buckets_roughly_equal_and_every_type(self):
        items = make_items()
        q = rf.sample(items, 100, seed=1)
        counts = Counter(rf.bucket(x["confidence"]) for x in q)
        self.assertEqual(sum(counts.values()), 100)
        self.assertLessEqual(max(counts.values()) - min(counts.values()), 1)
        self.assertEqual({x["type"] for x in q}, {x["type"] for x in items})

    def test_short_bucket_gives_its_places_to_others(self):
        items = [x for x in make_items() if rf.bucket(x["confidence"]) != "85%+"]
        items += make_items(1, 2)[:0]
        few = [x for x in make_items() if rf.bucket(x["confidence"]) == "85%+"][:3]
        q = rf.sample(items + few, 80, seed=2)
        self.assertEqual(len(q), 80)
        self.assertEqual(sum(1 for x in q if rf.bucket(x["confidence"]) == "85%+"), 3)

    def test_listings_not_adjacent(self):
        q = rf.sample(make_items(), 120, seed=5)
        same = sum(1 for p, n in zip(q, q[1:]) if p["listing"] == n["listing"])
        self.assertEqual(same, 0)

    def test_keep_answered_after_refresh(self):
        items = make_items()
        first = rf.sample(items, 50, seed=9)
        answered = {x["key"] for x in first[:20]}
        # a refresh: some findings re-tagged (new keys), new listings added
        refreshed = [x for x in items if x["key"] not in {first[0]["key"]}] + make_items(45, 6)[40 * 6:]
        q = rf.sample(refreshed, 50, seed=9, keep=answered)
        keys = {x["key"] for x in q}
        self.assertTrue((answered - {first[0]["key"]}) <= keys)
        self.assertNotIn(first[0]["key"], keys)
        self.assertEqual(len(q), 50)

    def test_small_pool_and_bucket_edges(self):
        self.assertEqual(rf.sample([], 10), [])
        self.assertEqual(rf.bucket(None), rf.NO_CONF)
        self.assertEqual(rf.bucket(0.4), "40-54%")
        self.assertEqual(rf.bucket(1.0), "85%+")
        self.assertEqual(rf.bucket(0.0), "<40%")

    def test_spread(self):
        its = [{"listing": "A"}] * 3 + [{"listing": "B"}] * 3
        out = rf.spread(its)
        self.assertEqual([x["listing"] for x in out], ["A", "B", "A", "B", "A", "B"])


class Log(unittest.TestCase):
    def test_resume_latest_wins(self):
        item = make_items(1, 1)[0]
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "sub" / "answers.jsonl"
            log = rf.AnswerLog(p)
            log.append(rf.answer_row(item, "real", ""))
            log.append(rf.answer_row(item, "not_real", "  a shadow  "))
            with p.open("a") as fh:
                fh.write("not json\n\n")
            again = rf.AnswerLog(p)
            self.assertEqual(again.latest[item["key"]]["answer"], "not_real")
            self.assertEqual(again.latest[item["key"]]["comment"], "a shadow")
            self.assertEqual(again.answered(), {item["key"]})
            self.assertEqual(again.bad, 1)
            self.assertEqual(len(p.read_text().strip().splitlines()), 3)   # append-only
            again.append(rf.answer_row(item, "clear", ""))
            self.assertEqual(rf.AnswerLog(p).answered(), set())

    def test_row_fields_and_validation(self):
        item = dict(make_items(1, 1)[0], listingId="1 MAIN ST", urlHash="h", label="L", backend="claude",
                    model="m", promptVersion="v4")
        row = rf.answer_row(item, "cant_tell", "x" * 5000)
        for k in ("key", "listing", "index", "type", "confidence", "backend", "model", "promptVersion", "answer",
                  "comment", "at", "source", "urlHash", "images"):
            self.assertIn(k, row)
        self.assertEqual(len(row["comment"]), rf.MAX_COMMENT)
        with self.assertRaises(ValueError):
            rf.answer_row(item, "maybe", "")

    def test_content_key_changes_on_retag(self):
        f = {"type": "t", "item": "i", "room": "r", "evidence": "e", "confidence": 0.5}
        k = rf.content_key("live", "u", f, ["a"])
        self.assertEqual(k, rf.content_key("live", "u", dict(f), ["a"]))
        self.assertNotEqual(k, rf.content_key("live", "u", dict(f, confidence=0.6), ["a"]))
        self.assertNotEqual(k, rf.content_key("live", "u", f, ["b"]))
        self.assertNotEqual(k, rf.content_key("live", "u2", f, ["a"]))


class Report(unittest.TestCase):
    def test_report(self):
        rows = [
            {"key": "1", "answer": "real", "type": "peeling_paint", "confidence": 0.9, "source": "live"},
            {"key": "2", "answer": "not_real", "type": "peeling_paint", "confidence": 0.9, "source": "live",
             "comment": "just a <shadow>", "label": "Peeling paint"},
            {"key": "3", "answer": "real", "type": "roof_damage", "confidence": 0.3, "source": "live"},
            {"key": "3", "answer": "cant_tell", "type": "roof_damage", "confidence": 0.3, "source": "live"},
            {"key": "4", "answer": "real", "type": "x", "confidence": None, "source": "training"},
            {"key": "4", "answer": "clear", "type": "x", "confidence": None, "source": "training"},
        ]
        text = rf.report(rows)
        self.assertIn("Answers: 3", text)
        self.assertIn("real 1, not_real 1, cant_tell 1", text)
        line = next(l for l in text.splitlines() if l.startswith("85%+"))
        self.assertTrue(line.rstrip().endswith("50%"))
        line = next(l for l in text.splitlines() if l.startswith("<40%"))
        self.assertTrue(line.rstrip().endswith("-"))
        self.assertIn("just a <shadow>", text)
        self.assertIn("Comments (1)", text)
        self.assertIn("Answers: 0", rf.report([]))


class Training(unittest.TestCase):
    def test_adapter(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "results").mkdir()
            (root / "homes" / "H1").mkdir(parents=True)
            (root / "homes" / "H1" / "p00.jpg").write_bytes(b"\xff\xd8\xff")
            (root / "secret.jpg").write_bytes(b"\xff\xd8\xff")
            box = {"x": 0.1, "y": 0.2, "w": 0.3, "h": 0.4}
            defect = {"type": "peeling_paint", "item": "wall", "room": "living_room", "note": "e", "confidence": 0.7,
                      "photoId": "00-ab", "file": "p00.jpg", "box": box, "status": "verified", "withheldReason": None}
            rec = {"home": "H1", "url": "https://x/1", "backend": "claude", "model": "haiku",
                   "promptVersion": "listing-tags-v6",
                   "tags": {"photos": [{"index": 0, "photoId": "00-ab", "file": "p00.jpg", "room": "living_room"}],
                            "defects": [defect,
                                        dict(defect, box=None, status="withheld", withheldReason="no_box"),
                                        dict(defect, file="../secret.jpg"),
                                        dict(defect, file="p99.jpg")]}}
            (root / "results" / "H1.json").write_text(json.dumps(rec))
            items = rf.load_training(root, log=lambda *_: None)
            self.assertEqual(len(items), 2)
            it = items[0]
            self.assertEqual(it["source"], "training")
            self.assertEqual(it["room"], "living room")
            self.assertEqual(it["evidence"], "e")
            self.assertEqual(it["backend"], "claude")
            self.assertEqual(it["status"], "verified")
            self.assertEqual(it["images"][0]["box"], box)
            self.assertEqual(it["images"][0]["src"], "/img/training/H1/p00.jpg")
            self.assertEqual((items[1]["status"], items[1]["images"][0]["box"]), ("withheld", None))
            self.assertNotIn("withheld", json.dumps(rf.public(it, rf.AnswerLog("/nonexistent/a.jsonl"))))


class Server(unittest.TestCase):
    def test_host_check_and_public_fields(self):
        app = rf.App([], rf.AnswerLog("/nonexistent/answers.jsonl"))
        for h in ("localhost:3003", "127.0.0.1:3003", "[::1]:3003", "192.168.1.5"):
            self.assertTrue(app.host_ok(h), h)
        for h in ("evil.example:3003", "", None):
            self.assertFalse(app.host_ok(h), h)
        item = dict(make_items(1, 1)[0], label="L", item="i", room="r", evidence="e")
        item["images"] = [{"name": "n", "src": "/img/live/p/n.jpg", "file": "/secret/path", "remote": "https://x",
                           "box": None, "point": None}]
        pub = rf.public(item, app.log)
        self.assertNotIn("file", json.dumps(pub))
        self.assertNotIn("/secret/path", json.dumps(pub))


if __name__ == "__main__":
    unittest.main()
