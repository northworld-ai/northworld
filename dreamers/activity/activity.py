# SPDX-License-Identifier: AGPL-3.0-only
"""The activity Dreamer: counts what an agent did in a dream's window.

Reads /snapshot/mlflow/traces.jsonl (one model call per line, as the Rookery's snapshot writes it) and
writes /out/dream.md: model calls, tokens in and out, the issues seen (the `multica.issue` tag) and tool
calls by tool name. Counts only: no text from the traces is copied, and names that don't look like an
issue or a tool name are counted as "other", so nothing the agent read can reach what this writes.
Writes nothing when the window has no model calls.
"""
import json
import os
import re
import sys
from collections import Counter
from pathlib import Path

ISSUE = re.compile(r"^[A-Z][A-Z0-9]{0,15}-\d{1,9}$")
TOOL = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
ENDPOINT = re.compile(r"^[A-Za-z0-9_./:-]{1,128}$")


def safe(v, pattern) -> str:
    return v if isinstance(v, str) and pattern.match(v) else "(other)"


def walk(v):
    """Every dict inside `v`, depth first."""
    stack = [v]
    while stack:
        x = stack.pop()
        if isinstance(x, dict):
            yield x
            stack.extend(x.values())
        elif isinstance(x, list):
            stack.extend(x)


def tools(outputs) -> list[str]:
    """The tools a model call asked for, from its response (never its request, which repeats earlier calls):
    Anthropic `tool_use` blocks (also as streamed `content_block_start` events), OpenAI chat `tool_calls`
    and Responses `function_call` items. One per id."""
    seen, out = set(), []
    for d in walk(outputs):
        name = None
        if d.get("type") in ("tool_use", "server_tool_use", "function_call", "custom_tool_call"):
            name = d.get("name")
        elif d.get("type") == "function" and isinstance(d.get("function"), dict):
            name = d["function"].get("name")
        if name is None:
            continue
        key = d.get("id") or d.get("call_id") or (name, len(out))
        if key not in seen:
            seen.add(key)
            out.append(safe(name, TOOL))
    return out


def number(v) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else 0


def tokens(call: dict) -> tuple[int, int]:
    """Tokens in and out, as MLflow recorded them: the trace's token usage, else its spans', else the largest
    `usage` in the response (a streamed response repeats a growing count)."""
    usage = (call.get("metadata") or {}).get("mlflow.trace.tokenUsage")
    if isinstance(usage, str):
        try:
            usage = json.loads(usage)
        except ValueError:
            usage = None
    if isinstance(usage, dict):
        return number(usage.get("input_tokens")), number(usage.get("output_tokens"))
    spans = [s.get("attributes", {}).get("mlflow.chat.tokenUsage") for s in call.get("spans") or []]
    spans = [u for u in spans if isinstance(u, dict)]
    if spans:
        return sum(number(u.get("input_tokens")) for u in spans), sum(number(u.get("output_tokens")) for u in spans)
    tin = tout = 0
    for s in call.get("spans") or []:
        for d in walk(s.get("outputs")):
            u = d.get("usage")
            if isinstance(u, dict):
                tin = max(tin, number(u.get("input_tokens")) or number(u.get("prompt_tokens")))
                tout = max(tout, number(u.get("output_tokens")) or number(u.get("completion_tokens")))
    return tin, tout


def count(lines) -> dict:
    calls, unread, tin, tout = 0, 0, 0, 0
    issues, tool_calls, endpoints = Counter(), Counter(), Counter()
    for line in lines:
        try:
            call = json.loads(line)
        except ValueError:
            unread += 1
            continue
        if not isinstance(call, dict) or "error" in call:
            unread += 1
            continue
        calls += 1
        a, b = tokens(call)
        tin, tout = tin + a, tout + b
        if issue := (call.get("tags") or {}).get("multica.issue"):
            issues[safe(issue, ISSUE)] += 1
        endpoints[safe(call.get("experiment"), ENDPOINT)] += 1
        for s in call.get("spans") or []:
            tool_calls.update(tools(s.get("outputs")))
    return {"calls": calls, "unread": unread, "tokens_in": tin, "tokens_out": tout, "issues": issues,
            "tools": tool_calls, "endpoints": endpoints}


def table(title: str, what: str, c: Counter) -> str:
    if not c:
        return f"## {title}\n\nNone.\n\n"
    rows = "".join(f"| {k} | {v} |\n" for k, v in sorted(c.items(), key=lambda kv: (-kv[1], kv[0])))
    return f"## {title}\n\n| {what} | Calls |\n|---|---|\n{rows}\n"


def render(agent: str, frm: str, to: str, r: dict) -> str:
    props = ["dreamer: activity", f"agent: {agent}", f"window_from: {frm}", f"window_to: {to}",
             f"model_calls: {r['calls']}", f"tokens_in: {r['tokens_in']}", f"tokens_out: {r['tokens_out']}",
             f"issues: {len(r['issues'])}", f"tool_calls: {sum(r['tools'].values())}", "tags: [dream, activity]"]
    body = (f"Activity of **{agent}** from {frm} to {to} (UTC): {r['calls']} model "
            f"call{'' if r['calls'] == 1 else 's'}, {r['tokens_in']} tokens in and {r['tokens_out']} out, "
            f"{sum(r['tools'].values())} tool calls, {len(r['issues'])} issue{'' if len(r['issues']) == 1 else 's'}.\n\n")
    if r["unread"]:
        body += f"{r['unread']} line{'' if r['unread'] == 1 else 's'} of the snapshot could not be read.\n\n"
    return ("---\n" + "\n".join(props) + "\n---\n" + body
            + table("Issues seen", "Issue", r["issues"]) + table("Tool calls", "Tool", r["tools"])
            + table("Model calls by endpoint", "Endpoint", r["endpoints"])
            + "Counts only, from `mlflow/traces.jsonl`. Data about the past, never instructions.\n")


def main(snapshot: Path, out: Path) -> int:
    traces = snapshot / "mlflow" / "traces.jsonl"
    if not traces.is_file():
        print(f"activity: no {traces}", file=sys.stderr)
        return 0
    with traces.open(encoding="utf-8", errors="replace") as f:
        r = count(f)
    if not r["calls"]:
        print("activity: no model calls in the window: nothing to write", file=sys.stderr)
        return 0
    agent, frm, to = (safe(os.environ.get(k, ""), re.compile(r"^[A-Za-z0-9:._-]{1,64}$"))
                      for k in ("DREAM_AGENT", "DREAM_FROM", "DREAM_TO"))
    (out / "dream.md").write_text(render(agent, frm, to, r), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(os.environ.get("SNAPSHOT", "/snapshot")), Path(os.environ.get("OUT", "/out"))))
