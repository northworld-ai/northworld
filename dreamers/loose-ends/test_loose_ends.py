import sys
import unittest
from pathlib import Path

sys.dont_write_bytecode = True  # a __pycache__ in dreamers/ would look like a Dreamer to the Rookery
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from testkit import dream  # noqa: E402

RULES = ["loose-ends/open-issue", "loose-ends/open-pr", "loose-ends/unanswered-review", "loose-ends/marker"]


def reply(pieces):
    return {"promises": [
        {"id": "comment:c-2", "quote": "I'll add the docs tomorrow", "claim": "I said I'd add the docs.", "confidence": 0.9},
        {"id": "trace:tr-11", "quote": "words it never said", "claim": "I said I'd fly.", "confidence": 0.9},
        {"id": "trace:tr-99", "quote": "Done", "claim": "I said something unshown.", "confidence": 0.9}]}


class LooseEnds(unittest.TestCase):
    def test_rules_and_promises(self):
        items, text = dream("loose-ends", reply)
        self.assertEqual([i["kind"] for i in items], RULES + ["loose-ends/promise"])
        self.assertEqual(items[2]["claim"], "I didn't answer kpom's request for changes on kpom/northworld#12.")
        self.assertEqual(items[3]["quote"], "TODO: docs")
        self.assertEqual((items[4]["by"], items[4]["confidence"]), ("model:gpt-oss:20b", 0.9))
        self.assertEqual(items[4]["evidence"], ["comment:c-2", "issue:PRAX-7"])

    def test_model_fails(self):
        items, text = dream("loose-ends", lambda pieces: 400)
        self.assertEqual([i["kind"] for i in items], RULES)
        self.assertIn("rule items only", text)


if __name__ == "__main__":
    unittest.main()
