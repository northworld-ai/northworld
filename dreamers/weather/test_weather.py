import sys
import unittest
from pathlib import Path

sys.dont_write_bytecode = True  # a __pycache__ in dreamers/ would look like a Dreamer to the Rookery
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from testkit import dream  # noqa: E402

SHOWN = []


def reply(stretches):
    SHOWN.extend(stretches)
    return {"stretches": [{"id": "s1", "label": "grinding", "confidence": 0.7},
                          {"id": "s2", "label": "sunny", "confidence": 0.9},  # not a label I have
                          {"id": "s9", "label": "calm", "confidence": 0.9}]}  # not a stretch I showed


class Weather(unittest.TestCase):
    def test_counts_and_labels(self):
        items, text = dream("weather", reply)
        self.assertEqual(SHOWN[0], {"id": "s1", "issue": "PRAX-7", "calls": 11, "tool_calls": 10, "failures": 3,
                                    "error_rate": 0.3, "longest_retry_streak": 2, "apologies": 2, "progress": 1})
        self.assertNotIn("text", str(SHOWN))  # counts only, never the agent's words
        self.assertEqual([(i["kind"], i["confidence"]) for i in items], [("weather/grinding", 0.7)])
        self.assertEqual(items[0]["evidence"], ["trace:tr-1", "trace:tr-11", "issue:PRAX-7"])
        self.assertIn("- grinding: 1", text)


if __name__ == "__main__":
    unittest.main()
