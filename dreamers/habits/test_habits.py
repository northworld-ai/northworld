import sys
import unittest
from pathlib import Path

sys.dont_write_bytecode = True  # a __pycache__ in dreamers/ would look like a Dreamer to the Rookery
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from testkit import dream  # noqa: E402


class Habits(unittest.TestCase):
    def test_repeated_sequence(self):
        items, _ = dream("habits")
        self.assertEqual([i["steps"] for i in items], [["git status", "Read", "Edit"]])
        self.assertEqual(items[0]["claim"], "I ran `git status` → `Read` → `Edit` 3 times, in 2 issues.")
        self.assertEqual(items[0]["evidence"], ["trace:tr-1", "trace:tr-6", "trace:tr-40", "issue:PRAX-7", "issue:PRAX-8"])

    def test_thresholds(self):
        items, _ = dream("habits", env={"HABITS_MIN_COUNT": "2", "HABITS_MIN_ISSUES": "1"})
        self.assertEqual(items[1]["steps"], ["git status", "Read", "Edit", "pytest"])  # not its shorter parts


if __name__ == "__main__":
    unittest.main()
