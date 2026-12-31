# SPDX-License-Identifier: AGPL-3.0-only
"""Tests for the habits Dreamer. Run: python3 -m unittest discover -s dreamers/habits"""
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

ENV = {k: str(v) for k, v in {"HABITS_GROUP_TAG": "multica.issue", "HABITS_CMD_WORDS": 2, "HABITS_NGRAM_MIN": 2,
                              "HABITS_NGRAM_MAX": 5, "HABITS_MIN_COUNT": 3, "HABITS_MIN_ISSUES": 2, "HABITS_TOP": 10,
                              "HABITS_EVIDENCE_MAX": 5, "HABITS_ISSUES_MAX": 10, "HABITS_TOKEN_MAX": 60,
                              "HABITS_MAX_ITEMS": 100, "HABITS_TOOL_TEXT_MAX": 200}.items()}


def bash(n, cmd):
    return t.tool_use(f"b{n}", "Bash", {"command": cmd})


def read(n, path="/w/a.py"):
    return t.tool_use(f"r{n}", "Read", {"file_path": path})


class Habits(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.n = 0

    def run_on(self, calls=(), env=None, config=None, **kw):
        self.n += 1
        folder = self.tmp / f"f{self.n}"
        shutil.copytree(HERE, folder, ignore=shutil.ignore_patterns("__pycache__", "test_*"))
        if config:
            cfg = yaml.safe_load((folder / "config.yaml").read_text())
            config(cfg)
            (folder / "config.yaml").write_text(yaml.safe_dump(cfg))
        snap = t.snapshot(self.tmp / f"s{self.n}", calls=calls, **kw)
        code, err, text = t.run_dreamer(folder, "habits.py", snap, self.tmp / f"o{self.n}", {**ENV, **(env or {})})
        return code, err, (d.parse_dream(text) if text else None)

    def rebase_habit(self, issues=("PRAX-1", "PRAX-2", "PRAX-3"), first=1):
        """For each issue: fetch, read a file, rebase, test. Every id is its own."""
        calls, n = [], first
        for issue in issues:
            calls += [t.call(n, issue=issue, uses=[bash(n, "git fetch origin")]),
                      t.call(n + 1, issue=issue, uses=[read(n + 1)]),
                      t.call(n + 2, issue=issue, uses=[bash(n + 2, "git rebase origin/main")]),
                      t.call(n + 3, issue=issue, uses=[bash(n + 3, "just test")])]
            n += 10
        return calls

    def test_a_sequence_repeated_across_issues_and_the_top_commands(self):
        code, err, (front, items, story) = self.run_on(self.rebase_habit())
        self.assertEqual((code, err), (0, ""))
        seqs = [i for i in items if i["kind"] == "habits/sequence"]
        # The Read between is dropped, and shorter runs inside the longer one are not written again.
        self.assertEqual(len(seqs), 1)
        s = seqs[0]
        self.assertEqual(s["sequence"], ["git fetch", "git rebase", "just test"])
        self.assertEqual((s["count"], s["issues"], s["by"], s["severity"]), (3, ["PRAX-1", "PRAX-2", "PRAX-3"], "rule:repeated-sequence", "low"))
        self.assertEqual(s["claim"], "I saw `git fetch` → `git rebase` → `just test` run in a row. Times: 3. Issues: 3.")
        self.assertEqual(s["tags"], ["issue:PRAX-1", "issue:PRAX-2", "issue:PRAX-3"])
        self.assertEqual(s["evidence"], ["trace:tr-1", "trace:tr-11", "trace:tr-21"])
        top = {i["sequence"][0]: i for i in items if i["kind"] == "habits/top-command"}
        self.assertEqual(sorted(top), ["git fetch", "git rebase", "just test"])  # Read is in top_exclude
        self.assertEqual((top["just test"]["count"], top["just test"]["by"]), (3, "rule:top-command"))
        self.assertEqual(top["just test"]["claim"], "I saw `just test` among the most used steps. Times: 3. Issues: 3.")
        self.assertEqual(front["dreamer"], "habits")
        self.assertEqual(front["items"], 4)
        self.assertEqual(front["sources"], {"mlflow": "ok", "multica": "missing", "forgejo": "missing", "home": "missing"})
        self.assertTrue(story.startswith("## What I noticed\n\nI looked through the tool calls from 2026-12-30T00:00:00Z to 2026-12-31T00:00:00Z."))
        self.assertIn("- Tool calls I looked at: 12", story)
        self.assertIn("- Calls I dropped from sequences because I was told to: 3", story)
        self.assertIn("- Sequences I found: 1", story)

    def test_repeats_inside_one_issue_only_count_when_min_issues_is_one(self):
        calls = self.rebase_habit(issues=("PRAX-1", "PRAX-1", "PRAX-1"))
        _, _, (_, items, _) = self.run_on(calls)
        self.assertEqual([i for i in items if i["kind"] == "habits/sequence"], [])
        _, _, (_, items, _) = self.run_on(calls, env={"HABITS_MIN_ISSUES": "1"})
        seq = [i for i in items if i["kind"] == "habits/sequence"]
        self.assertEqual([(i["sequence"], i["count"], i["issues"]) for i in seq],
                         [(["git fetch", "git rebase", "just test"], 3, ["PRAX-1"])])

    def test_calls_without_an_issue_make_no_sequence_but_are_counted(self):
        calls = [t.call(i, uses=[bash(i, "git fetch"), bash(i + 100, "git rebase")]) for i in range(1, 5)]
        calls += [t.call(9, issue="not an issue", uses=[bash(9, "git fetch")])]
        _, _, (_, items, story) = self.run_on(calls, env={"HABITS_MIN_ISSUES": "1"})
        self.assertEqual([i for i in items if i["kind"] == "habits/sequence"], [])
        top = next(i for i in items if i["sequence"] == ["git fetch"])
        self.assertEqual((top["count"], top["issues"], top["tags"]), (5, [], []))
        self.assertIn("- Calls I left out of sequences because they had no issue: 9", story)

    def test_the_same_step_gets_the_same_token(self):
        cmds = ["git status", "cd /w/x && git status -sb", "FOO=1 git -C /w/x status", "sudo git status --short | head",
                "git status; ls", "./run.sh --now", "/usr/bin/env python3", "curl https://example.com/a 2>&1", "   ", "ls 123456"]
        calls = [t.call(i, issue="PRAX-1", uses=[bash(i, c)]) for i, c in enumerate(cmds, 1)]
        calls.append(t.call(20, issue="PRAX-1", uses=[t.tool_use("e", "Edit", {"file_path": "/w/b.py"}), t.tool_use("g", "Mystery", {"x": 1}),
                                                       t.tool_use("w", "Write", {"nope": 1})]))
        _, _, (_, items, _) = self.run_on(calls, env={"HABITS_TOP": "20"})
        top = {i["sequence"][0]: i["count"] for i in items if i["kind"] == "habits/top-command"}
        self.assertEqual(top["git status"], 4)                  # cd, sudo, the options, `| head` and `; ls` are not part of it
        self.assertEqual(top["git <path>"], 1)                  # an option's value stays: `git -C /w/x status` is not `git status`
        self.assertEqual(top["<path>"], 1)                      # ./run.sh: the option is dropped, the path is rewritten
        self.assertEqual(top["<path> python3"], 1)              # /usr/bin/env python3
        self.assertEqual(top["curl <url>"], 1)
        self.assertEqual(top["(empty command)"], 1)
        self.assertEqual(top["ls <number>"], 1)
        self.assertEqual((top["Edit <path>"], top["Mystery"], top["Write"]), (1, 1, 1))

    def test_a_word_limit_and_a_token_limit(self):
        calls = [t.call(1, issue="PRAX-1", uses=[bash(1, "just test --fast now please")])]
        top = lambda env: [i["sequence"] for i in self.run_on(calls, env=env)[2][1]]
        self.assertEqual(top({"HABITS_CMD_WORDS": "3"}), [["just test now"]])
        self.assertEqual(top({"HABITS_CMD_WORDS": "1"}), [["just"]])
        self.assertEqual(top({"HABITS_CMD_WORDS": "3", "HABITS_TOKEN_MAX": "8"}), [["just te…"]])

    def test_without_the_drop_setting_every_shorter_run_is_written(self):
        _, _, (_, items, _) = self.run_on(self.rebase_habit(), config=lambda c: c["rules"]["sequence"].update(drop_inside_longer=False))
        seqs = sorted(i["sequence"] for i in items if i["kind"] == "habits/sequence")
        self.assertEqual(seqs, [["git fetch", "git rebase"], ["git fetch", "git rebase", "just test"], ["git rebase", "just test"]])

    def test_thresholds(self):
        calls = self.rebase_habit()
        for env in ({"HABITS_MIN_COUNT": "4"}, {"HABITS_MIN_ISSUES": "4"}, {"HABITS_NGRAM_MIN": "4"}):
            _, _, (_, items, story) = self.run_on(calls, env=env)
            self.assertEqual([i for i in items if i["kind"] == "habits/sequence"], [], env)
            self.assertIn("I found no sequence that repeated often enough, so I wrote none.", story)
        _, _, (_, items, _) = self.run_on(calls, env={"HABITS_NGRAM_MAX": "2"})
        self.assertEqual(sorted(i["sequence"] for i in items if i["kind"] == "habits/sequence"),
                         [["git fetch", "git rebase"], ["git rebase", "just test"]])

    def test_evidence_and_issue_lists_are_capped(self):
        issues = [f"PRAX-{n}" for n in range(1, 9)]
        _, _, (_, items, _) = self.run_on(self.rebase_habit(issues), env={"HABITS_EVIDENCE_MAX": "2", "HABITS_ISSUES_MAX": "3"})
        seq = next(i for i in items if i["kind"] == "habits/sequence")
        self.assertEqual((seq["count"], len(seq["evidence"]), seq["issues"], len(seq["tags"])), (8, 2, ["PRAX-1", "PRAX-2", "PRAX-3"], 3))
        self.assertIn("Issues: 8.", seq["claim"])

    def test_the_cap_keeps_the_most_repeated(self):
        calls = self.rebase_habit(issues=("PRAX-1", "PRAX-2", "PRAX-3", "PRAX-4"))
        calls += [t.call(100 + i, issue=f"PRAX-{i}", uses=[bash(100 + i, "make build"), bash(200 + i, "make deploy")]) for i in (5, 6, 7)]
        _, _, (front, items, story) = self.run_on(calls, env={"HABITS_MAX_ITEMS": "1", "HABITS_TOP": "0"})
        self.assertEqual([i["sequence"] for i in items], [["git fetch", "git rebase", "just test"]])
        self.assertEqual(front["items"], 1)
        self.assertIn("so I left out 1 of the least repeated.", story)

    def test_the_top_list_has_its_own_size(self):
        _, _, (_, items, _) = self.run_on(self.rebase_habit(), env={"HABITS_TOP": "1", "HABITS_MIN_COUNT": "99"})
        self.assertEqual([(i["kind"], i["count"]) for i in items], [("habits/top-command", 3)])
        self.assertEqual(items[0]["sequence"], ["git fetch"])  # the tie goes to the first by name

    def test_nothing_to_write(self):
        self.assertEqual(self.run_on()[::2], (0, None))                    # no mlflow source at all
        self.assertEqual(self.run_on([t.call(1, said="no tools today")])[::2], (0, None))   # no tool calls in the window

    def test_sources_that_are_missing_are_said(self):
        issue = {"identifier": "PRAX-1", "title": "x", "status": "todo", "comments": []}
        _, _, (front, _, _) = self.run_on(self.rebase_habit(), issues=[issue], listing=["a"])
        self.assertEqual(front["sources"], {"mlflow": "ok", "multica": "ok", "forgejo": "missing", "home": "ok"})

    def test_a_missing_or_wrong_setting_fails_me_naming_it(self):
        calls = self.rebase_habit()
        for env, want in [({"HABITS_MIN_COUNT": ""}, "env HABITS_MIN_COUNT: missing"),
                          ({"HABITS_NGRAM_MIN": "0"}, "must be at least 1"), ({"HABITS_TOP": "lots"}, "env HABITS_TOP: must be int"),
                          ({"HABITS_NGRAM_MAX": "1"}, "env HABITS_NGRAM_MAX: must be at least 2"),
                          ({"HABITS_GROUP_TAG": ""}, "env HABITS_GROUP_TAG: missing")]:
            code, err, text = self.run_on(calls, env=env)
            self.assertEqual((code, text), (2, None), env)
            self.assertIn(want, err)

        def drop(c):
            del c["tokens"]["shell"]["empty"]
        code, err, _ = self.run_on(calls, config=drop)
        self.assertEqual(code, 2)
        self.assertIn("config.yaml tokens.shell.empty: missing", err)

        def bad(c):
            c["rules"]["sequence"]["severity"] = "dire"
        self.assertIn("'dire' is not one of severities", self.run_on(calls, config=bad)[1])

        def broken(c):
            c["exclude"] = ["("]
        self.assertIn("config.yaml exclude[0]: not a regular expression", self.run_on(calls, config=broken)[1])

        def no_rewrites(c):
            del c["tokens"]["by_tool"][0]["rewrites"]
        self.assertIn("config.yaml tokens.by_tool[0].rewrites: missing", self.run_on(calls, config=no_rewrites)[1])

        def no_words(c):
            del c["claims"]["between"]
        self.assertIn("config.yaml claims.between: missing", self.run_on(calls, config=no_words)[1])

    def test_a_missing_setting_fails_even_when_there_is_nothing_to_look_at(self):
        code, err, text = self.run_on(env={"HABITS_TOP": ""})
        self.assertEqual((code, text), (2, None))
        self.assertIn("env HABITS_TOP: missing", err)

    def test_the_config_digest_is_in_the_front_matter_and_follows_the_config(self):
        calls = self.rebase_habit()
        a = self.run_on(calls)[2][0]["config"]
        b = self.run_on(calls)[2][0]["config"]
        c = self.run_on(calls, config=lambda c: c["exclude"].append("^Edit"))[2][0]["config"]
        e = self.run_on(calls, env={"HABITS_TOP": "9"})[2][0]["config"]
        self.assertEqual(a, b)
        self.assertTrue(a.startswith("sha256:"))
        self.assertEqual(len({a, c, e}), 3)

    def test_a_tag_in_exclude_never_shows_in_a_sequence(self):
        calls = self.rebase_habit()
        _, _, (_, items, _) = self.run_on(calls, config=lambda c: c["exclude"].append("^just "))
        seqs = [i["sequence"] for i in items if i["kind"] == "habits/sequence"]
        self.assertEqual(seqs, [["git fetch", "git rebase"]])


if __name__ == "__main__":
    unittest.main()
