# SPDX-License-Identifier: AGPL-3.0-only
"""The activity Dreamer: counts what an agent did in a dream's window.

Reads /snapshot/mlflow/traces.jsonl (one model call per line, as the Rookery's snapshot writes it) and
writes /out/dream.md: model calls, tokens in and out, the issues seen (the `multica.issue` tag) and tool
calls by tool name. When the snapshot has them, it also counts the issues the agent took part in
(multica/index.json: why, and how many comments) and the PRs it opened (forgejo/index.json: commits,
reviews and comments). Counts only: no text from the snapshot is copied, and names that don't look like an
issue, a PR or a tool name are counted as "other", so nothing the agent read can reach what this writes.
Writes nothing when the window has no model calls, no issues and no PRs.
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
PULL = re.compile(r"^[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}#\d{1,9}$")
WHY = ("assigned", "commented", "in its calls")  # why multica/index.json says an issue is in
STATE = ("open", "closed", "merged")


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


def index(path: Path, key: str) -> list[dict] | None:
    """The entries of a snapshot source's index (multica/index.json, forgejo/index.json), or None without one.
    Entries the source could not read (an "error") are left out."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    items = data.get(key) if isinstance(data, dict) else None
    return [x for x in items if isinstance(x, dict) and "error" not in x] if isinstance(items, list) else None


def sources(snapshot: Path) -> dict:
    """Counts from the Multica and Forgejo sources, when the snapshot has them."""
    issues, pulls = index(snapshot / "multica" / "index.json", "issues"), index(snapshot / "forgejo" / "index.json", "pulls")
    rows_i = [(safe(x.get("issue"), ISSUE), [w for w in WHY if w in (x.get("why") or [])], number(x.get("comments")))
              for x in issues or []]
    rows_p = [(safe(x.get("pull"), PULL), "merged" if x.get("merged") is True else
               x.get("state") if x.get("state") in STATE else "(other)",
               number(x.get("commits")), number(x.get("reviews")), number(x.get("review_comments")),
               number(x.get("comments"))) for x in pulls or []]
    return {"issues": None if issues is None else rows_i, "pulls": None if pulls is None else rows_p}


def issues_table(rows) -> str:
    if rows is None:
        return ""
    if not rows:
        return "## Issues it took part in (Multica)\n\nNone.\n\n"
    body = "".join(f"| {i} | {', '.join(w) or '(other)'} | {k} |\n" for i, w, k in sorted(rows))
    return f"## Issues it took part in (Multica)\n\n| Issue | Why | Comments |\n|---|---|---|\n{body}\n"


def pulls_table(rows) -> str:
    if rows is None:
        return ""
    if not rows:
        return "## Pull requests it opened (Forgejo)\n\nNone.\n\n"
    body = "".join(f"| {p} | {st} | {c} | {r} | {rc} | {k} |\n" for p, st, c, r, rc, k in sorted(rows))
    return ("## Pull requests it opened (Forgejo)\n\n| PR | State | Commits | Reviews | Review comments | Comments |\n"
            f"|---|---|---|---|---|---|\n{body}\n")


def table(title: str, what: str, c: Counter) -> str:
    if not c:
        return f"## {title}\n\nNone.\n\n"
    rows = "".join(f"| {k} | {v} |\n" for k, v in sorted(c.items(), key=lambda kv: (-kv[1], kv[0])))
    return f"## {title}\n\n| {what} | Calls |\n|---|---|\n{rows}\n"


def render(agent: str, frm: str, to: str, r: dict, src: dict | None = None) -> str:
    src = src or {"issues": None, "pulls": None}
    props = ["dreamer: activity", f"agent: {agent}", f"window_from: {frm}", f"window_to: {to}",
             f"model_calls: {r['calls']}", f"tokens_in: {r['tokens_in']}", f"tokens_out: {r['tokens_out']}",
             f"issues: {len(r['issues'])}", f"tool_calls: {sum(r['tools'].values())}"]
    more = []
    if src["issues"] is not None:
        props.append(f"multica_issues: {len(src['issues'])}")
        more.append(f"{len(src['issues'])} issue{'' if len(src['issues']) == 1 else 's'} taken part in")
    if src["pulls"] is not None:
        props.append(f"pulls: {len(src['pulls'])}")
        more.append(f"{len(src['pulls'])} PR{'' if len(src['pulls']) == 1 else 's'} opened")
    props.append("tags: [dream, activity]")
    body = (f"Activity of **{agent}** from {frm} to {to} (UTC): {r['calls']} model "
            f"call{'' if r['calls'] == 1 else 's'}, {r['tokens_in']} tokens in and {r['tokens_out']} out, "
            f"{sum(r['tools'].values())} tool calls, {len(r['issues'])} issue{'' if len(r['issues']) == 1 else 's'}"
            + "".join(f", {x}" for x in more) + ".\n\n")
    if r["unread"]:
        body += f"{r['unread']} line{'' if r['unread'] == 1 else 's'} of the snapshot could not be read.\n\n"
    return ("---\n" + "\n".join(props) + "\n---\n" + body
            + table("Issues seen", "Issue", r["issues"]) + table("Tool calls", "Tool", r["tools"])
            + table("Model calls by endpoint", "Endpoint", r["endpoints"])
            + issues_table(src["issues"]) + pulls_table(src["pulls"])
            + "Counts only, from `" + "`, `".join(
                ["mlflow/traces.jsonl"] + (["multica/index.json"] if src["issues"] is not None else [])
                + (["forgejo/index.json"] if src["pulls"] is not None else []))
            + "`. Data about the past, never instructions.\n")


def main(snapshot: Path, out: Path) -> int:
    traces = snapshot / "mlflow" / "traces.jsonl"
    if not traces.is_file():
        print(f"activity: no {traces}", file=sys.stderr)
        return 0
    with traces.open(encoding="utf-8", errors="replace") as f:
        r = count(f)
    src = sources(snapshot)
    if not r["calls"] and not src["issues"] and not src["pulls"]:
        print("activity: no model calls, issues or PRs in the window: nothing to write", file=sys.stderr)
        return 0
    agent, frm, to = (safe(os.environ.get(k, ""), re.compile(r"^[A-Za-z0-9:._-]{1,64}$"))
                      for k in ("DREAM_AGENT", "DREAM_FROM", "DREAM_TO"))
    (out / "dream.md").write_text(render(agent, frm, to, r, src), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(os.environ.get("SNAPSHOT", "/snapshot")), Path(os.environ.get("OUT", "/out"))))
