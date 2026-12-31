# SPDX-License-Identifier: AGPL-3.0-only
"""Blunders: the window's failed tool calls and git mistakes, one item each. Rules only: no model, no network.

I read mlflow/traces.jsonl for the agent's tool calls and their results (dreamlib.tool_events, using
harnesses.yaml), and forgejo/ for commit messages. Every pattern, severity and word comes from config.yaml
and the compose environment; a missing one fails me, naming the key. See README.md.
"""
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # `python -I` leaves the script's folder off the path
import dreamlib as d  # noqa: E402

HERE = Path(__file__).resolve().parent


class Rules:
    """Every setting I use, read once up front, so a missing one fails me even on a quiet night."""

    def __init__(self, s: d.Settings):
        self.s = s
        self.retry_min = s.env("BLUNDERS_RETRY_MIN", "int", lo=2)
        self.undo_window = s.env("BLUNDERS_UNDO_WINDOW", "int", lo=1)
        self.quote_max = s.env("BLUNDERS_QUOTE_MAX", "int", lo=20)
        self.result_max = s.env("BLUNDERS_RESULT_MAX", "int", lo=100)
        self.max_items = s.env("BLUNDERS_MAX_ITEMS", "int", lo=1)
        self.issue_tag = s.get("issue_tag", "str")
        self.issue_template = s.get("tags.issue", "str")
        self.severities = s.get("severities", "strs")
        self.claims = s.get("claims", "dict")
        for k in self.claims:
            s.get(f"claims.{k}", "str")
        self.words = s.get("risky_git_words", "dict")
        self.quote_skip = s.patterns("quote_skip_lines")
        self.quote_fmt = {k: s.get(k, "str") for k in ("quote_format", "quote_format_command_only", "quote_format_text")}
        self.story = {k: s.get(f"story.{k}", "str") for k in ("heading", "nothing", "opening", "line", "cut", "no_tools")}
        self.titles = s.get("story.titles", "dict")
        self.groups = {}
        for g in ("failed_tool", "retry_streak", "refused_git", "risky_git", "undone_work"):
            enabled = s.get(f"rules.{g}.enabled", "bool")
            self.groups[g] = enabled
            if enabled:  # a switched-off group needs none of its other settings
                self._read(g)

    def severity(self, path: str) -> str:
        v = self.s.get(path, "str")
        if v not in self.severities:
            raise d.SettingError(f"config.yaml {path}: {v!r} is not one of severities {self.severities}")
        return v

    def _read(self, g: str):
        s, p = self.s, f"rules.{g}"
        if g == "failed_tool":
            self.failed = {"id": s.get(f"{p}.id", "str"), "kind": s.get(f"{p}.kind", "str"),
                           "severity": self.severity(f"{p}.severity"),
                           "expected": [(re.compile(e["command"]), e["codes"]) for e in
                                        s.get(f"{p}.expected_exits", "list") if self._entry(e, f"{p}.expected_exits")],
                           "default": s.get(f"{p}.default_exits", "list"), "skip": s.patterns(f"{p}.not_a_blunder")}
        elif g == "retry_streak":
            self.retry = {"id": s.get(f"{p}.id", "str"), "kind": s.get(f"{p}.kind", "str"),
                          "severity": self.severity(f"{p}.severity"), "only_failed": s.get(f"{p}.only_failed", "bool"),
                          "normalise": [(re.compile(n["pattern"]), n["with"]) for n in s.get(f"{p}.normalise", "list")]}
        elif g == "refused_git":
            self.refused = {"id": s.get(f"{p}.id", "str"), "kind": s.get(f"{p}.kind", "str"),
                            "severity": self.severity(f"{p}.severity"), "is_git": re.compile(s.get(f"{p}.git_command", "str")),
                            "output": [re.compile(x, re.M) for x in s.get(f"{p}.refused_output", "strs")]}
        elif g == "risky_git":
            self.risky_kind = s.get(f"{p}.kind", "str")
            self.risky = []
            for i, c in enumerate(s.get(f"{p}.commands", "list")):
                self._entry(c, f"{p}.commands[{i}]")
                self.severity_of(c["severity"], f"{p}.commands[{i}].severity")
                self.risky.append((c["id"], re.compile(c["pattern"]), c["severity"]))
        else:
            self.undone = {"kind": s.get(f"{p}.kind", "str"), "severity": self.severity(f"{p}.severity"),
                           "revert_id": s.get(f"{p}.revert_commit_id", "str"), "undo_id": s.get(f"{p}.undo_edit_id", "str"),
                           "reverts": s.patterns(f"{p}.revert_commits"), "edits": s.get(f"{p}.edit_tools", "list")}

    def _entry(self, e, where):
        if not isinstance(e, dict):
            raise d.SettingError(f"config.yaml {where}: each entry must be a map")
        return True

    def severity_of(self, v, where):
        if v not in self.severities:
            raise d.SettingError(f"config.yaml {where}: {v!r} is not one of severities {self.severities}")


def quote(r: Rules, command, line=None, text=None) -> str:
    if text is not None:
        q = d.say(r.quote_fmt["quote_format_text"], text=d.clean(text, r.quote_max))
    elif line:
        q = d.say(r.quote_fmt["quote_format"], command=d.clean(command or "", r.quote_max), first_line=d.clean(line, r.quote_max))
    else:
        q = d.say(r.quote_fmt["quote_format_command_only"], command=d.clean(command or "", r.quote_max))
    return d.clean(q, r.quote_max)


def first_line(r: Rules, result: str | None) -> str:
    for line in (result or "").splitlines():
        if line.strip() and not any(p.search(line) for p in r.quote_skip):
            return line
    return ""


def tags_for(r: Rules, ev) -> list[str]:
    issue = ev.tags.get(r.issue_tag)
    return [d.say(r.issue_template, issue=issue)] if isinstance(issue, str) and issue else []


def evidence_for(r: Rules, ev) -> list[str]:
    issue = ev.tags.get(r.issue_tag)
    return ([f"trace:{ev.trace_id}"] if ev.trace_id else []) + ([f"issue:{issue}"] if isinstance(issue, str) and issue else [])


def find(r: Rules, events) -> list[tuple[str, d.Item]]:
    """Every blunder, with the id of the rule group it belongs to (for the story)."""
    found = []

    def add(group, item):
        found.append((group, item))

    if r.groups["failed_tool"]:
        f = r.failed
        for ev in events:
            if ev.result is None or any(p.search(ev.result) for p in f["skip"]):
                continue
            codes = next((c for p, c in f["expected"] if ev.command and p.search(ev.command)), f["default"])
            bad = ev.is_error or (ev.exit_code is not None and ev.exit_code not in codes)
            if not bad:
                continue
            claim = (d.say(r.claims["failed_tool_exit"], tool=ev.tool, exit_code=ev.exit_code) if ev.exit_code is not None
                     else d.say(r.claims["failed_tool"], tool=ev.tool))
            add(f["id"], d.Item(claim, f["kind"], d.by_rule(f["id"]), f["severity"], tags_for(r, ev), evidence_for(r, ev),
                                extra={"tool": ev.tool, "rule": f["id"], "count": 1,
                                       "quote": quote(r, ev.command or str(ev.input), first_line(r, ev.result))}))
    if r.groups["retry_streak"]:
        f = r.retry

        def key(ev):
            text = ev.command if ev.command is not None else str(ev.input)
            for p, w in f["normalise"]:
                text = p.sub(w, text)
            return (ev.tool, text)

        def failed(ev):
            return ev.is_error or (ev.exit_code not in (None, 0))
        i = 0
        while i < len(events):
            j = i + 1
            while j < len(events) and key(events[j]) == key(events[i]) and (not f["only_failed"] or failed(events[j - 1])):
                j += 1
            if j - i >= r.retry_min:
                ev = events[i]
                claim = d.say(r.claims["retry_streak"] if f["only_failed"] else r.claims["retry_streak_any"], tool=ev.tool, count=j - i)
                add(f["id"], d.Item(claim, f["kind"], d.by_rule(f["id"]), f["severity"], tags_for(r, ev),
                                    sorted({e for x in events[i:j] for e in evidence_for(r, x)}),
                                    extra={"tool": ev.tool, "rule": f["id"], "count": j - i,
                                           "quote": quote(r, ev.command or str(ev.input), first_line(r, events[j - 1].result))}))
            i = j
    if r.groups["refused_git"]:
        f = r.refused
        for ev in events:
            if ev.command and ev.result and f["is_git"].search(ev.command) and any(p.search(ev.result) for p in f["output"]):
                hit = next(line for line in ev.result.splitlines() if any(p.search(line) for p in f["output"]))
                add(f["id"], d.Item(d.say(r.claims["refused_git"]), f["kind"], d.by_rule(f["id"]), f["severity"],
                                    tags_for(r, ev), evidence_for(r, ev),
                                    extra={"tool": ev.tool, "rule": f["id"], "count": 1, "quote": quote(r, ev.command, hit)}))
    if r.groups["risky_git"]:
        for ev in events:
            for rid, p, sev in r.risky:
                if ev.command and p.search(ev.command):
                    if rid not in r.words:
                        raise d.SettingError(f"config.yaml risky_git_words.{rid}: missing")
                    add("risky-git", d.Item(d.say(r.claims["risky_git"], what=r.words[rid]), r.risky_kind,
                                              d.by_rule(f"risky-git/{rid}"), sev, tags_for(r, ev), evidence_for(r, ev),
                                              extra={"tool": ev.tool, "rule": f"risky-git/{rid}", "count": 1,
                                                     "quote": quote(r, ev.command)}))
    if r.groups["undone_work"]:
        u = r.undone
        last: dict[str, tuple[int, str, str]] = {}  # file -> (seq, old, new) of its latest edit
        by_tool = {e["tool"]: e for e in u["edits"]}
        for n, ev in enumerate(events):
            spec = by_tool.get(ev.tool)
            if spec and isinstance(ev.input, dict) and all(isinstance(ev.input.get(spec[k]), str) for k in ("path", "old", "new")):
                path, old, new = ev.input[spec["path"]], ev.input[spec["old"]], ev.input[spec["new"]]
                before = last.get(path)
                if before and n - before[0] <= r.undo_window and old == before[2] and new == before[1]:
                    add(u["undo_id"], d.Item(d.say(r.claims["undo_edit"], path=path), u["kind"], d.by_rule(u["undo_id"]),
                                             u["severity"], tags_for(r, ev), evidence_for(r, ev),
                                             extra={"tool": ev.tool, "rule": u["undo_id"], "count": 2, "quote": quote(r, path)}))
                last[path] = (n, old, new)
    return found


def find_reverts(r: Rules, snapshot: d.Snapshot) -> list[tuple[str, d.Item]]:
    if not r.groups["undone_work"]:
        return []
    u, found = r.undone, []
    for pr in snapshot.pulls():
        for c in pr.get("commits") or []:
            msg = c.get("message") if isinstance(c, dict) else None
            if isinstance(msg, str) and any(p.search(msg) for p in u["reverts"]) and c.get("sha"):
                where = f"{pr.get('repository')}#{pr.get('number')}"
                found.append((u["revert_id"], d.Item(d.say(r.claims["revert_commit"]), u["kind"], d.by_rule(u["revert_id"]),
                                                     u["severity"], [], [f"commit:{c['sha']}", f"pr:{where}"],
                                                     extra={"tool": "git", "rule": u["revert_id"], "count": 1,
                                                            "quote": quote(r, None, text=msg.splitlines()[0])})))
    return found


def build(ctx: d.Context):
    r = Rules(ctx.settings)
    events = d.tool_events(ctx.snapshot, ctx.settings.yaml("harnesses.yaml"), r.result_max)
    found = find(r, events) + find_reverts(r, ctx.snapshot)
    if not events and not found:
        return None
    order = {sev: n for n, sev in enumerate(r.severities)}
    found.sort(key=lambda g: -order[g[1].severity])  # the worst first; a stable sort keeps the order they happened in
    kept, left_out = found[: r.max_items], max(0, len(found) - r.max_items)
    dream = ctx.dream()
    for _, item in kept:
        dream.add(item)
    counts = Counter(g for g, _ in kept)
    story = [r.story["heading"], ""]
    words = {"calls": len(events), "frm": ctx.frm, "to": ctx.to, "count": len(found)}
    if not events:
        story.append(d.say(r.story["no_tools"]))
    elif not found:
        story.append(d.say(r.story["nothing"], **words))
    else:
        story += [d.say(r.story["opening"], **words), ""]
        story += [d.say(r.story["line"], count=n, title=r.titles.get(g, g)) for g, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]
        if left_out:
            story += ["", d.say(r.story["cut"], left_out=left_out)]
    return dream.render("\n".join(story))


if __name__ == "__main__":
    sys.exit(d.run("blunders", HERE, build))
