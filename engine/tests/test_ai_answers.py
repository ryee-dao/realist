"""The answer-reading code (engine/ai_answers.py), moved out of engine/listing_analysis.py and engine/listing_summary.py
as a pure refactor: the same output is read the same way, through the same calls. Hand-made output only."""
import json
import unittest

from engine import ai_answers, listing_analysis as la, listing_summary as ls

RESULT = {"type": "result", "subtype": "success", "is_error": False, "structured_output": {"a": 1}, "usage": {}}
LIMIT = {"type": "rate_limit_event", "rate_limit_info": {"status": "allowed", "rateLimitType": "five_hour"}}


class ParseOutputTest(unittest.TestCase):
    def test_json_and_stream_json(self):
        self.assertEqual(ai_answers.parse_output(json.dumps(RESULT)), (RESULT, []))
        stream = "\n".join(json.dumps(x) for x in ({"type": "system"}, LIMIT, "text", RESULT)) + "\nnot json\n"
        self.assertEqual(ai_answers.parse_output(stream), (RESULT, [LIMIT["rate_limit_info"]]))
        self.assertEqual(ai_answers.parse_output(""), (None, []))
        self.assertEqual(ai_answers.parse_output(None), (None, []))

    def test_the_cli_class_reads_through_it(self):
        stream = json.dumps(LIMIT) + "\n" + json.dumps(RESULT)
        self.assertEqual(la.ClaudeCLI.parse(stream), ai_answers.parse_output(stream))


class StructuredTest(unittest.TestCase):
    def test_structured(self):
        self.assertEqual(ai_answers.structured(RESULT), {"a": 1})
        self.assertIs(ai_answers.structured({"result": "x"}), ai_answers.MISSING)
        self.assertIsNone(ai_answers.structured({"result": "x"}, None))
        self.assertIsNone(ai_answers.structured({"structured_output": None}))   # present but empty: as before
        self.assertIs(ai_answers.structured("not a dict"), ai_answers.MISSING)

    def test_no_structured_output_still_raises_the_same_error(self):
        class Backend:
            def tag(self, *a, **k):
                return {"result": "declined", "usage": {}}
        row = {"url": "https://example.invalid/l/1", "photos": ["https://example.invalid/p/1"] * 3, "description": "x"}
        with self.assertRaisesRegex(ValueError, "no structured output"):
            la.analyse_photos(row, Backend(), 3, loader=lambda url: (b"img", "jpg"), labeller=lambda n: ["AAAA", "BBBB",
                                                                                                         "CCCC"][:n])


class SummaryRowsTest(unittest.TestCase):
    def test_parse_answer(self):
        answer = {"listings": [{"id": "AB", "facts": [{"fact": "x"}], "summary": "S."},
                               {"id": "AB", "facts": [], "summary": "dup"}, {"id": "ZZ", "facts": []},
                               {"id": "CD", "facts": "not a list"}, {"id": "EF", "facts": [], "summary": 3}, "junk"]}
        self.assertEqual(ai_answers.parse_answer(answer, ["AB", "CD", "EF"]),
                         {"AB": {"facts": [{"fact": "x"}], "summary": "S."}, "EF": {"facts": [], "summary": ""}})
        self.assertEqual(ai_answers.parse_answer(None, ["AB"]), {})

    def test_parse_rewrite(self):
        answer = {"listings": [{"id": "AB", "summary": "S."}, {"id": "CD", "summary": None}, {"id": "XX", "summary": "x"}]}
        self.assertEqual(ai_answers.parse_rewrite(answer, ["AB", "CD"]), {"AB": {"summary": "S."}})
        self.assertEqual(ai_answers.parse_rewrite({"listings": "x"}, ["AB"]), {})
        self.assertEqual(ai_answers.parse_rewrite({"listings": [{"id": "AB", "headline": "H"}, {"id": "CD", "summary": "S."}]},
                                                  ["AB", "CD"], "headline"), {"AB": {"headline": "H"}})

    def test_the_asker_reads_through_it(self):
        class Backend:
            model = "m"

            def summarise(self, message):
                ids = [row["id"] for row in json.loads(message)["listings"]]
                return {"structured_output": {"listings": [{"id": i, "facts": [], "summary": ""} for i in ids]},
                        "usage": {}, "total_cost_usd": 0, "duration_ms": 1}
        asker = ls.Asker(Backend(), 5, None, log=lambda *a: None)
        got = asker.ask([({"url": "u1"}, "text one"), ({"url": "u2"}, "text two")])
        self.assertEqual(sorted(got), [0, 1])
        self.assertEqual(asker.calls, 1)


class PurityTest(unittest.TestCase):
    def test_the_module_is_pure(self):
        from pathlib import Path
        from engine.repair import gate
        source = Path(ai_answers.__file__).read_text()
        change = gate.Change("engine/ai_answers.py", "engine/ai_answers.py")
        self.assertEqual(gate.check_purity([change], lambda path: source), [])


if __name__ == "__main__":
    unittest.main()
