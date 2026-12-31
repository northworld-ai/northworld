import sys
import unittest
from pathlib import Path

sys.dont_write_bytecode = True  # a __pycache__ in dreamers/ would look like a Dreamer to the Rookery
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from testkit import dream  # noqa: E402


def reply(pieces):
    assert "This should fix the test." in pieces[1]["text"]
    return {"predictions": [
        {"id": "trace:tr-5", "quote": "This should fix the test.", "outcome": "tests", "confidence": 0.9},
        {"id": "trace:tr-10", "quote": "Tests pass now.", "outcome": "review", "confidence": 0.6},
        {"id": "trace:tr-11", "quote": "I'll follow up", "outcome": "push", "confidence": 0.2},  # not sure enough
        {"id": "trace:tr-40", "quote": "made up", "outcome": "tests", "confidence": 0.9}]}  # not in the text


class Calibration(unittest.TestCase):
    def test_checked_by_rules(self):
        items, text = dream("calibration", reply)
        self.assertEqual([i["kind"] for i in items], ["calibration/failed", "calibration/failed"])
        self.assertEqual(items[0]["claim"], "I said the tests would pass, and I was wrong.")
        self.assertEqual(items[0]["evidence"], ["trace:tr-5", "issue:PRAX-7"])  # its test run was in the same call
        self.assertEqual(items[1]["evidence"], ["trace:tr-10", "pr:kpom/northworld#12", "issue:PRAX-7"])
        self.assertIn("wrong 2 times", text)


if __name__ == "__main__":
    unittest.main()
