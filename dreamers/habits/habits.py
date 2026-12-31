# SPDX-License-Identifier: AGPL-3.0-only
"""Habits: the commands and tool sequences an agent repeats, as candidates for new tools. Rules only: no model,
no network.

I read mlflow/traces.jsonl for the agent's tool calls (dreamlib.tool_events, using harnesses.yaml), turn each call
into a token (what config.yaml says), and count runs of tokens inside one issue's calls. Every pattern, severity
and word comes from config.yaml and the compose environment; a missing one fails me, naming the key.
See README.md.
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
        self.group_tag = s.env("HABITS_GROUP_TAG")
        self.cmd_words = s.env("HABITS_CMD_WORDS", "int", lo=1)
        self.ngram_min = s.env("HABITS_NGRAM_MIN", "int", lo=1)
        self.ngram_max = s.env("HABITS_NGRAM_MAX", "int", lo=self.ngram_min)
        self.min_count = s.env("HABITS_MIN_COUNT", "int", lo=1)
        self.min_issues = s.env("HABITS_MIN_ISSUES", "int", lo=1)
        self.top = s.env("HABITS_TOP", "int", lo=0)
        self.evidence_max = s.env("HABITS_EVIDENCE_MAX", "int", lo=1)
        self.issues_max = s.env("HABITS_ISSUES_MAX", "int", lo=1)
        self.token_max = s.env("HABITS_TOKEN_MAX", "int", lo=5)
        self.max_items = s.env("HABITS_MAX_ITEMS", "int", lo=1)
        self.tool_text_max = s.env("HABITS_TOOL_TEXT_MAX", "int", lo=1)
        self.severities = s.get("severities", "strs")
        self.s.get("evidence_kinds", "strs")
        self.issue_pattern = re.compile(s.get("issue_pattern", "str"))
        self.issue_tag = s.get("tags.issue", "str")
        # tokens
        self.strip_prefix = s.patterns("tokens.shell.strip_prefix")
        self.command_end = self.pattern(s.get("tokens.shell.command_end", "str"), "tokens.shell.command_end")
        self.skip_words = s.patterns("tokens.shell.skip_words")
        self.word_rewrites = self.rewrites(s.get("tokens.shell.rewrites", "list"), "tokens.shell.rewrites")
        self.empty_command = s.get("tokens.shell.empty", "str")
        self.by_tool = {}
        for i, e in enumerate(s.get("tokens.by_tool", "list")):
            where = f"tokens.by_tool[{i}]"
            self.entry(e, where)
            field = self.field(e, where, "field", "str") if "field" in e else None
            rewrites = self.rewrites(self.field(e, where, "rewrites", "list"), f"{where}.rewrites") if field else []
            for tool in self.field(e, where, "tools", "strs"):
                self.by_tool.setdefault(tool, (field, rewrites))  # the first entry that names a tool wins
        self.exclude = s.patterns("exclude")
        self.top_exclude = s.patterns("top_exclude")
        # rules
        self.sequence = self.rule("sequence")
        self.sequence["drop_inside_longer"] = s.get("rules.sequence.drop_inside_longer", "bool")
        self.top_rule = self.rule("top_command")
        # words
        self.claims = {k: s.get(f"claims.{k}", "str") for k in ("sequence", "top_command", "step", "between")}
        self.story = {k: s.get(f"story.{k}", "str") for k in ("heading", "opening", "cut", "none", "limits")}
        self.story_lines = s.get("story.lines", "strs")

    def entry(self, e, where):
        if not isinstance(e, dict):
            raise d.SettingError(f"config.yaml {where}: each entry must be a map")

    def field(self, e: dict, where: str, key: str, kind: str):
        """A setting inside a list entry: `where` names the entry (`tokens.by_tool[0]`)."""
        if key not in e:
            raise d.SettingError(f"config.yaml {where}.{key}: missing")
        return d._check(f"config.yaml {where}.{key}", e[key], kind)

    def pattern(self, text: str, where: str) -> re.Pattern:
        try:
            return re.compile(text)
        except re.error as e:
            raise d.SettingError(f"config.yaml {where}: not a regular expression ({e})") from None

    def rewrites(self, entries: list, path: str) -> list[tuple[re.Pattern, str]]:
        out = []
        for i, e in enumerate(entries if isinstance(entries, list) else [None]):
            where = f"{path}[{i}]"
            self.entry(e, where)
            out.append((self.pattern(self.field(e, where, "pattern", "str"), f"{where}.pattern"),
                        self.field(e, where, "with", "str")))
        return out

    def rule(self, name: str) -> dict:
        p = f"rules.{name}"
        severity = self.s.get(f"{p}.severity", "str")
        if severity not in self.severities:
            raise d.SettingError(f"config.yaml {p}.severity: {severity!r} is not one of severities {self.severities}")
        return {"id": self.s.get(f"{p}.id", "str"), "kind": self.s.get(f"{p}.kind", "str"), "severity": severity}


def rewrite(rewrites, text: str) -> str:
    """The first rewrite whose pattern matches the text changes it; the rest are not tried."""
    for pattern, new in rewrites:
        if pattern.search(text):
            return pattern.sub(new, text)
    return text


def shell_token(r: Rules, command: str) -> str:
    text, cut = command, True
    while cut:  # a leading step that isn't the command (`cd x &&`, `sudo`, `VAR=1`) comes off, until none is left
        cut = False
        for p in r.strip_prefix:
            m = p.match(text)
            if m and m.end() > 0:
                text, cut = text[m.end():], True
    if m := r.command_end.search(text):
        text = text[: m.start()]
    words = [rewrite(r.word_rewrites, w) for w in text.split() if not any(p.search(w) for p in r.skip_words)]
    return " ".join(words[: r.cmd_words]) or r.empty_command


def token_of(r: Rules, ev) -> str:
    """One tool call as a token: the same kind of step always gives the same one."""
    if ev.command is not None:
        token = shell_token(r, ev.command)
    else:
        token = ev.tool
        field, rewrites = r.by_tool.get(ev.tool, (None, []))
        if field and isinstance(ev.input, dict) and isinstance(ev.input.get(field), str):
            token = f"{ev.tool} {rewrite(rewrites, ev.input[field])}"
    return d.clean(token, r.token_max)


def issue_of(r: Rules, ev) -> str | None:
    tag = ev.tags.get(r.group_tag)
    return tag if isinstance(tag, str) and r.issue_pattern.fullmatch(tag) else None


class Seen:
    """Where one token or sequence turned up: how often, in which issues, and the first few model calls."""

    def __init__(self):
        self.count, self.issues, self.traces = 0, {}, []

    def add(self, issue, trace, evidence_max):
        self.count += 1
        if issue:
            self.issues[issue] = True
        if trace and trace not in self.traces and len(self.traces) < evidence_max:
            self.traces.append(trace)


def sequences(r: Rules, streams: dict) -> dict:
    """Every run of ngram_min to ngram_max tokens in a row, in each issue's stream, that turned up often enough."""
    seen: dict[tuple, Seen] = {}
    for issue, stream in streams.items():
        tokens = [t for t, _ in stream]
        for n in range(r.ngram_min, r.ngram_max + 1):
            for i in range(len(tokens) - n + 1):
                seen.setdefault(tuple(tokens[i: i + n]), Seen()).add(issue, stream[i][1], r.evidence_max)
    return {g: v for g, v in seen.items() if v.count >= r.min_count and len(v.issues) >= r.min_issues}


def drop_inside_longer(r: Rules, found: dict) -> dict:
    inside = set()
    for g, v in found.items():
        for n in range(r.ngram_min, len(g)):
            for i in range(len(g) - n + 1):
                shorter = found.get(g[i: i + n])
                if shorter and shorter.count == v.count and len(shorter.issues) == len(v.issues):
                    inside.add(g[i: i + n])
    return {g: v for g, v in found.items() if g not in inside}


def build(ctx: d.Context):
    r = Rules(ctx.settings)
    events = d.tool_events(ctx.snapshot, ctx.settings.yaml("harnesses.yaml"), r.tool_text_max)
    if not events:
        return None
    streams: dict[str, list] = {}
    top: dict[str, Seen] = {}
    kinds, no_issue, excluded = set(), 0, 0
    for ev in events:
        token, issue = token_of(r, ev), issue_of(r, ev)
        kinds.add(token)
        if not any(p.search(token) for p in r.top_exclude):
            top.setdefault(token, Seen()).add(issue, ev.trace_id, r.evidence_max)
        if any(p.search(token) for p in r.exclude):
            excluded += 1
        elif issue is None:
            no_issue += 1
        else:
            streams.setdefault(issue, []).append((token, ev.trace_id))
    found = sequences(r, streams)
    if r.sequence["drop_inside_longer"]:
        found = drop_inside_longer(r, found)
    ranked = sorted(found.items(), key=lambda kv: (-kv[1].count, -len(kv[0]), kv[0]))
    kept, left_out = ranked[: r.max_items], max(0, len(ranked) - r.max_items)
    most_used = sorted(top.items(), key=lambda kv: (-kv[1].count, kv[0]))[: r.top]

    def say_steps(tokens):
        return r.claims["between"].join(d.say(r.claims["step"], token=t) for t in tokens)

    def item(rule, claim_key, tokens, seen):
        issues = list(seen.issues)
        claim = d.say(r.claims[claim_key], sequence=say_steps(tokens), count=seen.count, issues=len(issues))
        return d.Item(claim, rule["kind"], d.by_rule(rule["id"]), rule["severity"],
                      [d.say(r.issue_tag, issue=i) for i in issues[: r.issues_max]],
                      [f"trace:{t}" for t in seen.traces],
                      extra={"sequence": list(tokens), "count": seen.count, "issues": issues[: r.issues_max]})

    dream = ctx.dream()
    for g, v in kept:
        dream.add(item(r.sequence, "sequence", g, v))
    for token, v in most_used:
        dream.add(item(r.top_rule, "top_command", (token,), v))
    words = {"calls": len(events), "kinds": len(kinds), "no_issue": no_issue, "excluded": excluded,
             "sequences": len(ranked)}
    story = [r.story["heading"], "", d.say(r.story["opening"], frm=ctx.frm, to=ctx.to), ""]
    story += [d.say(line, **words) for line in r.story_lines]
    if left_out:
        story += ["", d.say(r.story["cut"], left_out=left_out)]
    elif not ranked:
        story += ["", d.say(r.story["none"])]
    story += ["", d.say(r.story["limits"])]
    return dream.render("\n".join(story))


if __name__ == "__main__":
    sys.exit(d.run("habits", HERE, build))
