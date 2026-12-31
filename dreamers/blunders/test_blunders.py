import sys
import unittest
from pathlib import Path

sys.dont_write_bytecode = True  # a __pycache__ in dreamers/ would look like a Dreamer to the Rookery
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from testkit import dream  # noqa: E402


class Blunders(unittest.TestCase):
    def test_failed_calls_only(self):
        items, text = dream("blunders")
        self.assertEqual([i["quote"] for i in items], [
            "pytest -q -> FAILED test_a.py::test_one", "pytest -q -> FAILED test_a.py::test_one",
            "git push origin prax-7 -> fatal: could not read Username"])
        self.assertEqual(items[2]["claim"], "I saw Bash fail with exit code 128.")
        self.assertEqual(items[0]["evidence"], ["trace:tr-4", "issue:PRAX-7"])
        self.assertEqual(items[0]["by"], "rule")
        self.assertIn("I looked at 14 tool calls", text)
        self.assertIn("- PRAX-7: Bash failed 3 times", text)

    def test_nothing_to_read(self):
        self.assertEqual(dream("blunders", empty=True), ([], None))


if __name__ == "__main__":
    unittest.main()
