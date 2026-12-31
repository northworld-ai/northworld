import sys
import unittest
from pathlib import Path

sys.dont_write_bytecode = True  # a __pycache__ in dreamers/ would look like a Dreamer to the Rookery
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from testkit import dream  # noqa: E402

SHOWN = []


def reply(comments):
    SHOWN.extend(comments)
    return {"comments": [
        {"id": "c1", "label": "correction", "about": "I should open a PR, not push to main.", "confidence": 0.9},
        {"id": "c2", "label": "approval", "about": "it looked good", "confidence": 0.9},
        {"id": "c3", "label": "preference", "about": "they want the shared helper used.", "confidence": 0.7}]}


class Corrections(unittest.TestCase):
    def test_people_only(self):
        items, text = dream("corrections", reply)
        self.assertEqual([(c["who"], c["text"]) for c in SHOWN], [
            ("kpom", "Please don't push straight to main. Open a PR instead."), ("kpom", "Thanks, looks good."),
            ("kpom", "Use the shared helper instead of copying it.")])  # never the agent's own comment
        self.assertEqual([i["kind"] for i in items], ["corrections/correction", "corrections/preference"])
        self.assertEqual(items[0]["claim"], "I saw kpom correct me: I should open a PR, not push to main.")
        self.assertEqual(items[0]["evidence"], ["comment:c-1", "issue:PRAX-7"])
        self.assertEqual(items[1]["evidence"], ["pr:kpom/northworld#12"])


if __name__ == "__main__":
    unittest.main()
