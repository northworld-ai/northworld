import sys
import unittest
from pathlib import Path

sys.dont_write_bytecode = True  # a __pycache__ in dreamers/ would look like a Dreamer to the Rookery
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from testkit import dream  # noqa: E402


class Ledger(unittest.TestCase):
    def test_per_issue(self):
        items, text = dream("ledger")
        seven, eight = items
        self.assertEqual((seven["calls"], seven["tokens_in"], seven["tool_calls"], seven["prs"]),
                         (11, 11000, 10, ["kpom/northworld#12"]))
        self.assertEqual(seven["cost_usd"], 0.2475)  # 11 * (1000 * 15 + 100 * 75) / 1e6
        self.assertEqual(seven["minutes"], 10)
        self.assertEqual(seven["claim"], "I made 11 model calls on PRAX-7, which came to $0.25 over 10 active minutes.")
        self.assertIn("pr:kpom/northworld#12", seven["evidence"])
        self.assertEqual(eight["calls"], 4)
        self.assertIn("| PRAX-8 | 4 | 4000 | 400 | $0.09 | 3.0 | 4 | - |", text)

    def test_idle_gap(self):
        items, _ = dream("ledger", env={"LEDGER_IDLE_GAP": "30"})
        self.assertEqual(items[0]["minutes"], 0)


if __name__ == "__main__":
    unittest.main()
