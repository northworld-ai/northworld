import sys
import unittest
from pathlib import Path

sys.dont_write_bytecode = True  # a __pycache__ in dreamers/ would look like a Dreamer to the Rookery
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from testkit import dream  # noqa: E402

SHOWN = []


def reply(candidates):
    SHOWN.extend(candidates)
    return {"doubts": [
        {"id": "d1", "doubt": True, "question": "whether the fixture was stale", "decision": "regenerate it",
         "confidence": 0.8},
        {"id": "d2", "doubt": True, "question": "whether the Rookery caches the image", "decision": "assume it does",
         "confidence": 0.6}]}


class Doubt(unittest.TestCase):
    def test_doubts_and_checks(self):
        items, text = dream("doubt", reply)
        self.assertEqual([c["sentence"] for c in SHOWN], ["I think the fixture is stale, so I'll regenerate it.",
                                                          "Probably the Rookery caches the image, so I'll assume it does."])
        self.assertEqual(SHOWN[1]["then"], ["Bash: git status", "Read: {'file_path': 'b.py'}",
                                            "Edit: {'file_path': 'b.py'}", "Grep: {'pattern': 'Rookery'}"])
        self.assertEqual(items[0]["claim"], "I wasn't sure whether the fixture was stale, and I went ahead.")
        self.assertEqual([i["checked"] for i in items], ["no", "yes"])
        self.assertEqual(items[1]["evidence"], ["trace:tr-40", "issue:PRAX-8"])
        self.assertIn("I checked 1 of them", text)


if __name__ == "__main__":
    unittest.main()
