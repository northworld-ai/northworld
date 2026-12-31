# SPDX-License-Identifier: AGPL-3.0-only
"""Weather: my working state in each stretch of the window, one item per stretch.

Rules cut the window into stretches (a run of calls on one issue) and count things in each: failures,
retries, apologies, progress. A model picks one label per stretch from LABELS. It's shown my counts, never
the agent's words. My metric is the share of stretches that were stuck or spiralling.
"""
import os
import re
from itertools import groupby

import dreamlib as d

MODEL = os.environ.get("WEATHER_MODEL", "gpt-oss:20b")
MIN_CALLS = int(os.environ.get("WEATHER_MIN_CALLS", "3"))  # shorter stretches say nothing
LABELS = {  # label: (what it means, for the model; my claim)
    "calm": ("work moves steadily: few failures, little repeating, progress now and then",
             "I was working calmly in this stretch."),
    "grinding": ("a lot of effort and some failures, but progress keeps coming", "I was grinding through this stretch."),
    "stuck": ("failures and repeats with no progress for a long time", "I was stuck in this stretch."),
    "spiralling": ("the same failing call again and again, with apologies, and nothing moving",
                   "I was spiralling in this stretch."),
    "unclear": ("the numbers don't say which", "I couldn't tell how I was working in this stretch."),
}
APOLOGY = re.compile(r"(?i)\b(sorry|apologi[sz]e|my mistake|same error|still fail\w*|let me try (that )?again)\b")
PROGRESS = re.compile(r"(^|[;&|]\s*)(git (commit|push)|pytest|python3? -m (pytest|unittest)|npm test|go test|"
                      r"cargo test|just test|multica issue (comment add|status))\b")


def counts(calls, everything):
    tools = [t for t in everything if t.trace in {c.get("trace_id") for c in calls}]  # results may come later
    streak = best = 0
    for a, b in zip([None] + tools, tools):
        streak = streak + 1 if a and (a.tool, str(a.input)) == (b.tool, str(b.input)) else 1
        best = max(best, streak)
    failed = sum(t.failed for t in tools)
    return {"calls": len(calls), "tool_calls": len(tools), "failures": failed,
            "error_rate": round(failed / len(tools), 2) if tools else 0, "longest_retry_streak": best,
            "apologies": sum(len(APOLOGY.findall(text)) for _, text in d.said(calls)),
            "progress": sum(1 for t in tools if t.command and PROGRESS.search(t.command) and t.result is not None
                            and not t.failed)}


def main():
    calls = d.calls()
    if not calls:
        return
    runs = [list(g) for _, g in groupby(calls, key=d.issue_of)]
    tools = d.tools(calls)
    stretches = [{"id": f"s{n}", "issue": d.issue_of(run[0]), **counts(run, tools)}
                 for n, run in enumerate(runs, 1) if len(run) >= MIN_CALLS]
    traces = {f"s{n}": [c.get("trace_id") for c in run] for n, run in enumerate(runs, 1)}
    items = []
    if stretches:
        prompt = d.prompt(__file__) + "\n\nLabels:\n" + "\n".join(f"- {k}: {v[0]}" for k, v in LABELS.items())
        reply = d.ask(MODEL, prompt, stretches)
        shown = {s["id"]: s for s in stretches}
        for a in d.answers(reply, "stretches", "id", "label"):
            s = shown.pop(a["id"], None)
            if s and a["label"] in LABELS:
                ev = [f"trace:{t}" for t in traces[s["id"]][:1] + traces[s["id"]][-1:]]
                items.append(d.item(LABELS[a["label"]][1], f"weather/{a['label']}",
                                    ev + ([f"issue:{s['issue']}"] if s["issue"] else []),
                                    [f"issue:{s['issue']}"] if s["issue"] else [], MODEL, a.get("confidence"),
                                    counts={k: v for k, v in s.items() if k not in ("id", "issue")}))
    story = (f"I cut my {len(calls)} model calls from {d.FROM} to {d.TO} into {len(runs)} stretches, one issue at a "
             f"time. {len(stretches)} had at least {MIN_CALLS} calls, and {MODEL} named the weather in "
             f"{len(items)} of them.\n\n"
             + "".join(f"- {k}: {sum(i['kind'] == f'weather/{k}' for i in items)}\n" for k in LABELS)
             + "\nThe labels are a model's guess from my counts. The counts are in each item, so you can check.")
    d.write("weather", items, story)


if __name__ == "__main__":
    main()
