# SPDX-License-Identifier: AGPL-3.0-only
"""Blunders: I list the window's failed tool calls, one item each. Rules only: no model, no network.

A tool call failed when its harness marked the result as an error, or its exit code wasn't 0. My metric is
failed calls per issue, by tool, and that's my story.
"""
import os
from collections import Counter

import dreamlib as d

MAX_ITEMS = int(os.environ.get("BLUNDERS_MAX_ITEMS", "200"))
QUOTE_MAX = 200  # the most of a command and its error I copy


def first_line(text):
    return next((line for line in (text or "").splitlines() if line.strip() and not line.startswith("Exit code")), "")


def main():
    tools = d.tools()
    if not tools:
        return
    failed = [t for t in tools if t.failed]
    items = [d.item(f"I saw {t.tool} fail" + (f" with exit code {t.exit}." if t.exit not in (None, 0) else "."),
                    "blunders/failed-tool", [f"trace:{t.trace}"] + ([f"issue:{t.issue}"] if t.issue else []),
                    [f"issue:{t.issue}"] if t.issue else [], tool=t.tool,
                    quote=d.clip(f"{t.command or t.input} -> {first_line(t.result)}", QUOTE_MAX))
             for t in failed[:MAX_ITEMS]]
    story = f"I looked at {len(tools)} tool calls from {d.FROM} to {d.TO}, and {len(failed)} of them failed.\n"
    per = Counter((t.issue or "no issue", t.tool) for t in failed)
    story += "".join(f"\n- {issue}: {tool} failed {n} times" for (issue, tool), n in sorted(per.items()))
    if len(failed) > MAX_ITEMS:
        story += f"\n\nThat was more than I keep, so I left out the last {len(failed) - MAX_ITEMS}."
    d.write("blunders", items, story)


if __name__ == "__main__":
    main()
