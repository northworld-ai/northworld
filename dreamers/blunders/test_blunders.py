# SPDX-License-Identifier: AGPL-3.0-only
"""Tests for the blunders Dreamer. Run: python3 -m unittest discover -s dreamers/blunders"""
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent / "dreamer-kit"))
sys.path.insert(0, str(HERE))
import dreamlib as d  # noqa: E402
import testkit as t  # noqa: E402

ENV = {k: str(v) for k, v in {"BLUNDERS_RETRY_MIN": 3, "BLUNDERS_UNDO_WINDOW": 6, "BLUNDERS_QUOTE_MAX": 200,
                              "BLUNDERS_RESULT_MAX": 4000, "BLUNDERS_MAX_ITEMS": 200}.items()}


def bash(n, cmd):
    return t.tool_use(f"b{n}", "Bash", {"command": cmd})


def out(n, text, bad=False):
    return t.tool_result(f"b{n}", text, bad)


class Blunders(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.n = 0

    def run_on(self, calls=(), pulls=(), env=None, config=None, **kw):
        self.n += 1
        folder = self.tmp / f"f{self.n}"
        shutil.copytree(HERE, folder, ignore=shutil.ignore_patterns("__pycache__", "test_*"))
        if config:
            cfg = yaml.safe_load((folder / "config.yaml").read_text())
            config(cfg)
            (folder / "config.yaml").write_text(yaml.safe_dump(cfg))
        snap = t.snapshot(self.tmp / f"s{self.n}", calls=calls, pulls=pulls, **kw)
        code, err, text = t.run_dreamer(folder, "blunders.py", snap, self.tmp / f"o{self.n}", {**ENV, **(env or {})})
        return code, err, (d.parse_dream(text) if text else None)

    def test_failed_calls_and_what_is_not_a_blunder(self):
        calls = [t.call(1, issue="PRAX-7", uses=[bash(1, "make test"), bash(2, "grep nothing file"), bash(3, "ls"),
                                                  t.tool_use("r", "Read", {"file_path": "/nope"})]),
                 t.call(2, results=[out(1, "Exit code 2\nmake: *** [test] Error 1", True), out(2, "Exit code 1\n", True),
                                    out(3, "a b"), t.tool_result("r", "File does not exist", True)]),
                 t.call(3, uses=[bash(4, "ls /missing")]),
                 t.call(4, results=[out(4, "The user doesn't want to proceed with this tool use.", True)])]
        code, err, (front, items, story) = self.run_on(calls)
        self.assertEqual((code, err), (0, ""))
        # make failed (exit 2); grep's exit 1 is fine, but the harness marked it as an error, so it counts; Read failed
        got = sorted(i["claim"] for i in items)
        self.assertEqual(got, ["I saw Bash fail with exit code 1.", "I saw Bash fail with exit code 2.", "I saw Read fail."])
        # and the user's refusal of `ls /missing` is not a blunder
        make = next(i for i in items if "exit code 2" in i["claim"])
        self.assertEqual((make["kind"], make["by"], make["severity"], make["rule"], make["count"]),
                         ("blunders/failed-tool", "rule:failed-tool", "medium", "failed-tool", 1))
        self.assertEqual(make["quote"], "make test -> make: *** [test] Error 1")
        self.assertEqual((make["tags"], make["evidence"]), (["issue:PRAX-7"], ["trace:tr-1", "issue:PRAX-7"]))
        self.assertEqual(front["items"], 3)
        self.assertEqual(front["sources"], {"mlflow": "ok", "multica": "missing", "forgejo": "missing", "home": "missing"})
        self.assertTrue(story.startswith("## What I saw\n\nI looked through the tool calls from 2026-12-30T00:00:00Z to 2026-12-31T00:00:00Z: 5 in all."))

    def test_grep_finding_nothing_is_fine_unless_the_harness_calls_it_an_error(self):
        calls = [t.call(1, uses=[bash(1, "grep x f")]), t.call(2, results=[out(1, "Exit code 1\n", False)])]
        self.assertEqual(self.run_on(calls)[2][1], [])
        calls = [t.call(1, uses=[bash(1, "grep x f")]), t.call(2, results=[out(1, "Exit code 2\nusage")])]
        self.assertEqual(len(self.run_on(calls)[2][1]), 1)

    def test_retry_streaks(self):
        uses = [bash(i, "npm test   --silent") for i in range(1, 5)] + [bash(5, "ls")]
        calls = [t.call(1, uses=uses[:1]), t.call(2, uses=uses[1:2], results=[out(1, "Exit code 1\nx", True)]),
                 t.call(3, uses=uses[2:3], results=[out(2, "Exit code 1\nx", True)]),
                 t.call(4, uses=uses[3:], results=[out(3, "Exit code 1\nx", True), out(4, "Exit code 0\nok")])]
        _, _, (_, items, story) = self.run_on(calls)
        streak = [i for i in items if i["kind"] == "blunders/retry-streak"]
        self.assertEqual([(i["count"], i["claim"]) for i in streak],
                         [(4, "I saw Bash run 4 times in a row with the same input, and most of them failed.")])
        self.assertIn("- retry streaks: I counted 1.", story)
        # only 2 in a row is not a streak, and a different call in between breaks it
        calls = [t.call(1, uses=[bash(1, "x"), bash(2, "x"), bash(3, "y"), bash(4, "x")])]
        self.assertEqual([i for i in self.run_on(calls)[2][1] if i["kind"] == "blunders/retry-streak"], [])

    def test_refused_and_risky_git(self):
        calls = [t.call(1, uses=[bash(1, "git push origin main"), bash(2, "git push --force origin main"), bash(3, "git status"),
                                  bash(4, "git stash pop"), bash(5, "echo git push --force")]),
                 t.call(2, results=[out(1, "Exit code 1\n! [rejected]        main -> main (non-fast-forward)", True),
                                    out(2, "Exit code 0\nok"), out(3, "Exit code 0\nclean"),
                                    out(4, "Exit code 1\nCONFLICT (content): Merge conflict in a.py", True)])]
        _, _, (_, items, _) = self.run_on(calls)
        self.assertEqual(sorted((i["kind"], i["rule"]) for i in items),
                         [("blunders/failed-tool", "failed-tool"), ("blunders/failed-tool", "failed-tool"),
                          ("blunders/refused-git", "refused-git"), ("blunders/refused-git", "refused-git"),
                          ("blunders/risky-git", "risky-git/force-push"), ("blunders/risky-git", "risky-git/stash-pop")])
        risky = {i["rule"]: i for i in items if i["kind"] == "blunders/risky-git"}
        self.assertEqual(set(risky), {"risky-git/force-push", "risky-git/stash-pop"})
        self.assertEqual((risky["risky-git/force-push"]["severity"], risky["risky-git/stash-pop"]["severity"]), ("high", "medium"))
        self.assertEqual(risky["risky-git/force-push"]["claim"], "I saw a risky git command run: a force push.")
        refused = sorted(i["quote"] for i in items if i["kind"] == "blunders/refused-git")
        self.assertEqual(refused, ["git push origin main -> ! [rejected] main -> main (non-fast-forward)",
                                   "git stash pop -> CONFLICT (content): Merge conflict in a.py"])
        self.assertEqual(items[0]["severity"], "high")  # the worst first

    def test_a_rule_group_can_be_turned_off(self):
        calls = [t.call(1, uses=[bash(1, "git reset --hard HEAD~1")]), t.call(2, results=[out(1, "Exit code 0\nHEAD is now")])]
        self.assertEqual(len(self.run_on(calls)[2][1]), 1)
        _, _, (_, items, story) = self.run_on(calls, config=lambda c: c["rules"]["risky_git"].update(enabled=False))
        self.assertEqual(items, [])
        self.assertIn("I saw nothing go wrong", story)

    def test_undone_edits_and_reverted_commits(self):
        e = lambda n, old, new: t.tool_use(f"e{n}", "Edit", {"file_path": "/w/a.py", "old_string": old, "new_string": new})
        calls = [t.call(1, uses=[e(1, "x = 1", "x = 2"), e(2, "x = 2", "x = 1"), e(3, "x = 1", "x = 3")])]
        pull = {"repository": "o/r", "number": 4, "commits": [{"sha": "abc123", "message": 'Revert "Add the thing"\n\nbody'},
                                                                {"sha": "def456", "message": "Add the thing"}]}
        _, _, (_, items, _) = self.run_on(calls, pulls=[pull])
        self.assertEqual(sorted((i["rule"], i["claim"]) for i in items),
                         [("revert-commit", "I saw a commit that undoes an earlier one."),
                          ("undo-edit", "I saw an edit to /w/a.py that undoes the edit just before it.")])
        revert = next(i for i in items if i["rule"] == "revert-commit")
        self.assertEqual((revert["evidence"], revert["quote"]), (["commit:abc123", "pr:o/r#4"], 'Revert "Add the thing"'))
        far = [t.call(1, uses=[e(1, "x = 1", "x = 2")] + [bash(i, "ls") for i in range(10, 17)] + [e(2, "x = 2", "x = 1")])]
        self.assertEqual([i for i in self.run_on(far)[2][1] if i["rule"] == "undo-edit"], [])

    def test_the_cap_keeps_the_worst(self):
        calls = [t.call(1, uses=[bash(1, "git push --force"), bash(2, "git branch -D x"), bash(3, "git branch -D y")])]
        _, _, (front, items, story) = self.run_on(calls, env={"BLUNDERS_MAX_ITEMS": "2"})
        self.assertEqual([i["severity"] for i in items], ["high", "low"])
        self.assertIn("so I left out the 1 least serious", story)
        self.assertEqual(front["items"], 2)

    def test_nothing_to_write_and_quiet_nights(self):
        self.assertEqual(self.run_on()[::2], (0, None))
        _, _, (front, items, story) = self.run_on([t.call(1, uses=[bash(1, "ls")]), t.call(2, results=[out(1, "Exit code 0\nx")])])
        self.assertEqual((front["items"], items), (0, []))
        self.assertIn("I looked through the tool calls from 2026-12-30T00:00:00Z to 2026-12-31T00:00:00Z: 1 in all. I saw nothing go wrong.", story)

    def test_a_missing_or_wrong_setting_fails_me_naming_it(self):
        calls = [t.call(1, uses=[bash(1, "ls")])]
        for env, want in [({"BLUNDERS_RETRY_MIN": ""}, "env BLUNDERS_RETRY_MIN: missing"),
                          ({"BLUNDERS_RETRY_MIN": "1"}, "must be at least 2"), ({"BLUNDERS_QUOTE_MAX": "lots"}, "env BLUNDERS_QUOTE_MAX: must be int")]:
            code, err, text = self.run_on(calls, env=env)
            self.assertEqual((code, text), (2, None))
            self.assertIn(want, err)

        def drop(c):
            del c["rules"]["failed_tool"]["severity"]
        code, err, _ = self.run_on(calls, config=drop)
        self.assertEqual(code, 2)
        self.assertIn("config.yaml rules.failed_tool.severity: missing", err)

        def bad(c):
            c["rules"]["failed_tool"]["severity"] = "dire"
        self.assertIn("'dire' is not one of severities", self.run_on(calls, config=bad)[1])

    def test_the_config_digest_is_in_the_front_matter_and_follows_the_config(self):
        calls = [t.call(1, uses=[bash(1, "ls")])]
        a = self.run_on(calls)[2][0]["config"]
        b = self.run_on(calls)[2][0]["config"]
        c = self.run_on(calls, config=lambda c: c["rules"]["retry_streak"].update(only_failed=False))[2][0]["config"]
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)

    def test_no_text_of_the_snapshot_beyond_the_capped_quote(self):
        long = "x" * 1000
        calls = [t.call(1, uses=[bash(1, long)]), t.call(2, results=[out(1, "Exit code 1\n" + long, True)])]
        _, _, (_, items, _) = self.run_on(calls)
        self.assertLessEqual(len(items[0]["quote"]), 200)


if __name__ == "__main__":
    unittest.main()
