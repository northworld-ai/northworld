# SPDX-License-Identifier: AGPL-3.0-only
"""Habits: the runs of tool calls I keep repeating, as candidates for new tools. Rules only: no model, no
network. My metric is how often a sequence repeats, and in how many issues.

Each tool call becomes a step: the tool's name, or for a shell command its first two words that aren't
flags. I count runs of 2 to 4 steps inside one issue's calls, in order.
"""
import os
import re
from collections import defaultdict

import dreamlib as d

MIN_COUNT = int(os.environ.get("HABITS_MIN_COUNT", "3"))  # times a sequence must repeat
MIN_ISSUES = int(os.environ.get("HABITS_MIN_ISSUES", "2"))  # in at least this many issues
TOP = int(os.environ.get("HABITS_TOP", "10"))  # the most habits I write
LENGTHS = range(2, 5)
SHELL_PREFIX = re.compile(r"^\s*(cd\s+\S+\s*(&&|;)\s*|sudo\s+|[A-Za-z_]\w*=\S*\s+)*")


def step(t):
    if t.command is None:
        return t.tool
    words = [w for w in SHELL_PREFIX.sub("", t.command).split() if not w.startswith("-")]
    return " ".join(words[:2]) or t.tool


def main():
    tools = d.tools()
    if not tools:
        return
    by_issue = defaultdict(list)
    for t in tools:
        if t.issue:
            by_issue[t.issue].append(t)
    seen = defaultdict(list)  # sequence -> the tool calls that start it
    for run in by_issue.values():
        steps = [step(t) for t in run]
        for n in LENGTHS:
            for i in range(len(steps) - n + 1):
                seen[tuple(steps[i:i + n])].append(run[i])
    found = {s: ts for s, ts in seen.items() if len(ts) >= MIN_COUNT and len({t.issue for t in ts}) >= MIN_ISSUES}
    inside = {s for s in found for o in found  # a run that only ever appears inside a longer one
              if len(o) > len(s) and len(found[o]) == len(found[s]) and any(o[i:i + len(s)] == s for i in range(len(o)))}
    habits = sorted((s for s in found if s not in inside), key=lambda s: (-len(found[s]), -len(s), s))[:TOP]
    items = []
    for s in habits:
        ts, issues = found[s], sorted({t.issue for t in found[s]})
        items.append(d.item(f"I ran {' → '.join(f'`{x}`' for x in s)} {len(ts)} times, in {len(issues)} issues.",
                            "habits/sequence", [f"trace:{t.trace}" for t in ts[:5]] + [f"issue:{i}" for i in issues],
                            [f"issue:{i}" for i in issues], steps=list(s), count=len(ts)))
    story = (f"I turned {len(tools)} tool calls from {d.FROM} to {d.TO} into steps and looked for runs that repeat "
             f"at least {MIN_COUNT} times in {MIN_ISSUES} issues or more. I found {len(habits)}.\n\n"
             "I can only say what repeats. I can't say whether it's a bad habit, or whether a tool would help.")
    d.write("habits", items, story)


if __name__ == "__main__":
    main()
