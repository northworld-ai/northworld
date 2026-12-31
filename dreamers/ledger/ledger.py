# SPDX-License-Identifier: AGPL-3.0-only
"""Ledger: how much work went into each issue in the window: model calls, tokens, cost, time and tool calls.
Rules only: no model, no network.

I read mlflow/traces.jsonl, one model call at a time, and group the calls by the trace tag named in
LEDGER_GROUP_TAG. I read forgejo/ and multica/ only to see which PRs belong to which issue. Every pattern,
price, threshold and word comes from config.yaml and the compose environment; a missing one fails me,
naming the key. See README.md.
"""
import json
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # `python -I` leaves the script's folder off the path
import dreamlib as d  # noqa: E402

HERE = Path(__file__).resolve().parent
POLICIES = ("unknown", "lower_bound")
TOKEN_PLACES = ("call.metadata", "span.attributes", "span.outputs")
COST_PLACES = ("call.metadata", "span.attributes")
MODEL_PLACES = ("inputs", "outputs", "attributes", "call")
DURATION_PLACES = ("trace", "spans")
METRICS = ("cost", "calls", "active_minutes")
CASES = {"upper": str.upper, "lower": str.lower, "keep": lambda s: s}


# ------------------------------------------------------------------------------------------- settings
class Rules:
    """Every setting I use, read once up front, so a missing one fails me even on a quiet night."""

    def __init__(self, s: d.Settings):
        self.s = s
        self.tag = s.env("LEDGER_GROUP_TAG")
        self.idle_gap = s.env("LEDGER_IDLE_GAP", "float", lo=0)
        self.max_items = s.env("LEDGER_MAX_ITEMS", "int", lo=1)
        self.max_prs = s.env("LEDGER_MAX_PR_LINES", "int", lo=0)
        self.evidence_traces = s.env("LEDGER_EVIDENCE_TRACES", "int", lo=0)
        self.cost_decimals = s.env("LEDGER_COST_DECIMALS", "int", lo=0, hi=10)
        self.minutes_decimals = s.env("LEDGER_MINUTES_DECIMALS", "int", lo=0, hi=6)
        self.severities = s.get("severities", "strs")
        # grouping
        g = {k: {f: s.get(f"rules.{k}.{f}", "str") for f in ("id", "kind")} for k in ("issue", "untagged", "unrecognised")}
        self.issue_rule = g["issue"] | {"pattern": re.compile(s.get("rules.issue.pattern", "str")),
                                        "tag": s.get("rules.issue.tag", "str")}
        self.untagged_rule = g["untagged"] | {"group": s.get("rules.untagged.group", "str")}
        self.unrecognised_rule = g["unrecognised"] | {"group": s.get("rules.unrecognised.group", "str")}
        # severity
        self.severity_default = self._severity("severity.default")
        self.severity_steps = []
        for i, step in enumerate(s.get("severity.steps", "list")):
            where = f"severity.steps[{i}]"
            self._entry(step, where, ("id", "metric", "at_least", "severity"))
            if step["metric"] not in METRICS:
                raise d.SettingError(f"config.yaml {where}.metric: {step['metric']!r} is not one of {list(METRICS)}")
            self._number(step["at_least"], f"{where}.at_least")
            self._severity_value(step["severity"], f"{where}.severity")
            self.severity_steps.append(step)
        # tokens
        self.token_policy = self._policy("tokens.when_some_missing")
        self.fields = {k: [self._text(n, f"tokens.fields.{k}") for n in s.get(f"tokens.fields.{k}", "strs")]
                       for k in s.get("tokens.fields", "dict")}
        if not self.fields:
            raise d.SettingError("config.yaml tokens.fields: needs at least one kind of token")
        self.token_sources = []
        for i, src in enumerate(s.get("tokens.sources", "list")):
            where = f"tokens.sources[{i}]"
            self._entry(src, where, ("id", "in", "key", "how"))
            if src["in"] not in TOKEN_PLACES:
                raise d.SettingError(f"config.yaml {where}.in: {src['in']!r} is not one of {list(TOKEN_PLACES)}")
            if src["how"] not in ("sum", "max"):
                raise d.SettingError(f"config.yaml {where}.how: {src['how']!r} is not sum or max")
            self.token_sources.append(src)
        # cost
        self.currency = s.get("cost.currency", "str")
        self.cost_policy = self._policy("cost.when_some_missing")
        self.no_model = s.get("cost.no_model_label", "str")
        self.per_tokens = s.get("cost.per_tokens", "float", lo=1)
        self.recorded = None
        if s.get("cost.recorded.enabled", "bool"):
            self.recorded = {k: s.get(f"cost.recorded.{k}", "str") for k in ("in", "key", "field")}
            if self.recorded["in"] not in COST_PLACES:
                raise d.SettingError(f"config.yaml cost.recorded.in: {self.recorded['in']!r} is not one of {list(COST_PLACES)}")
        self.model_where = []
        for i, w in enumerate(s.get("cost.model.where", "list")):
            self._entry(w, f"cost.model.where[{i}]", ("in", "key"))
            if w["in"] not in MODEL_PLACES:
                raise d.SettingError(f"config.yaml cost.model.where[{i}].in: {w['in']!r} is not one of {list(MODEL_PLACES)}")
            self.model_where.append(w)
        self.model_strip = s.patterns("cost.model.strip")
        self.model_name = re.compile(s.get("cost.model.name_pattern", "str"))
        self.other_model = s.get("cost.model.other_label", "str")
        self.prices = {}
        for model, entry in s.get("cost.prices", "dict").items():
            for k in self.fields:
                if not isinstance(entry, dict) or k not in entry:
                    raise d.SettingError(f"config.yaml cost.prices.{model}.{k}: missing")
                if not isinstance(entry[k], (int, float)) or isinstance(entry[k], bool) or entry[k] < 0:
                    raise d.SettingError(f"config.yaml cost.prices.{model}.{k}: must be a number, 0 or more, not {entry[k]!r}")
            self.prices[str(model)] = {k: float(entry[k]) for k in self.fields}
        # time
        self.duration_policy = self._policy("duration.when_some_missing")
        self.time_format = s.get("duration.time_format", "str")
        self.duration_sources = []
        for i, src in enumerate(s.get("duration.sources", "list")):
            where = f"duration.sources[{i}]"
            self._entry(src, where, ("id", "in"))
            if src["in"] not in DURATION_PLACES:
                raise d.SettingError(f"config.yaml {where}.in: {src['in']!r} is not one of {list(DURATION_PLACES)}")
            self._entry(src, where, ("key",) if src["in"] == "trace" else ("ns_per_second",))
            if src["in"] == "spans":
                self._number(src["ns_per_second"], f"{where}.ns_per_second", lo=1)
            self.duration_sources.append(src)
        self.duration_formats = []
        for i, f in enumerate(s.get("duration.formats", "list")):
            self._entry(f, f"duration.formats[{i}]", ("pattern", "seconds_per_unit"))
            self._number(f["seconds_per_unit"], f"duration.formats[{i}].seconds_per_unit", lo=0)
            try:
                self.duration_formats.append((re.compile(f["pattern"]), float(f["seconds_per_unit"])))
            except re.error as e:
                raise d.SettingError(f"config.yaml duration.formats[{i}].pattern: not a regular expression ({e})") from None
        # tools
        self.tool_name = re.compile(s.get("tool_name_pattern", "str"))
        self.other_tool = s.get("other_tool", "str")
        # PRs
        self.pr_repo = re.compile(s.get("pr_repo_pattern", "str"))
        self.pr_id = s.get("pr_id", "str")
        self.pr_tag = s.get("pr_tag", "str")
        self.pr_links = []
        for i, rule in enumerate(s.get("pr_links", "list")):
            where = f"pr_links[{i}]"
            self._entry(rule, where, ("id", "enabled"))
            if not isinstance(rule["enabled"], bool):
                raise d.SettingError(f"config.yaml {where}.enabled: must be true or false")
            if not rule["enabled"]:
                continue  # a switched-off rule needs none of its other settings to be right
            self._entry(rule, where, ("side", "fields", "issue_case", "pattern"))
            if rule["side"] not in ("pr", "issue"):
                raise d.SettingError(f"config.yaml {where}.side: {rule['side']!r} is not pr or issue")
            if rule["issue_case"] not in CASES:
                raise d.SettingError(f"config.yaml {where}.issue_case: {rule['issue_case']!r} is not one of {list(CASES)}")
            if not isinstance(rule["fields"], list) or not all(isinstance(x, str) and x for x in rule["fields"]):
                raise d.SettingError(f"config.yaml {where}.fields: must be a list of names")
            try:
                pattern = re.compile(rule["pattern"])
            except re.error as e:
                raise d.SettingError(f"config.yaml {where}.pattern: not a regular expression ({e})") from None
            need = {"issue"} if rule["side"] == "pr" else {"repo", "number"}
            if not need <= set(pattern.groupindex):
                raise d.SettingError(f"config.yaml {where}.pattern: a side: {rule['side']} rule needs the groups {sorted(need)}")
            self.pr_links.append(rule | {"pattern": pattern})
        # words
        self.claims = {k: s.get(f"claims.{k}", "str") for k in ("issue", "untagged", "unrecognised")}
        self.words = {k: s.get(f"words.{k}", "str") for k in ("cost_known", "cost_unknown", "minutes_known", "minutes_unknown", "unknown",
                                                                                   "calls_one", "calls_many")}
        self.cost_sources = {k: s.get(f"words.cost_sources.{k}", "str") for k in ("recorded", "table", "mixed", "none")}
        self.story = {k: s.get(f"story.{k}", "str") for k in (
            "heading", "opening", "untagged_note", "unknown_note", "cut", "table_heading", "prs_heading", "prs_linked",
            "prs_unlinked", "prs_other_links", "prs_cut", "unread_note")}
        self.columns = {k: s.get(f"story.columns.{k}", "str") for k in ("group", "calls", "cost", "active", "tools", "prs")}
        self.token_columns = {k: s.get(f"story.token_columns.{k}", "str") for k in self.fields}

    # -- small checks, each naming the setting it is about
    def _entry(self, e, where, keys):
        if not isinstance(e, dict):
            raise d.SettingError(f"config.yaml {where}: each entry must be a map")
        for k in keys:
            if k not in e:
                raise d.SettingError(f"config.yaml {where}.{k}: missing")

    def _text(self, v, where):
        if not isinstance(v, str) or not v:
            raise d.SettingError(f"config.yaml {where}: must be text")
        return v

    def _number(self, v, where, lo=None):
        if not isinstance(v, (int, float)) or isinstance(v, bool) or (lo is not None and v < lo):
            raise d.SettingError(f"config.yaml {where}: must be a number{'' if lo is None else f', {lo} or more'}, not {v!r}")

    def _policy(self, path):
        v = self.s.get(path, "str")
        if v not in POLICIES:
            raise d.SettingError(f"config.yaml {path}: {v!r} is not one of {list(POLICIES)}")
        return v

    def _severity_value(self, v, where):
        if v not in self.severities:
            raise d.SettingError(f"config.yaml {where}: {v!r} is not one of severities {self.severities}")

    def _severity(self, path):
        v = {"id": self.s.get(f"{path}.id", "str"), "severity": self.s.get(f"{path}.severity", "str")}
        self._severity_value(v["severity"], f"{path}.severity")
        return v


# ----------------------------------------------------------------------------------------- reading a call
def dig(v, dotted: str):
    """A value inside nested maps, by dotted name; None when any step is missing."""
    for part in dotted.split("."):
        if not isinstance(v, dict) or part not in v:
            return None
        v = v[part]
    return v


def count(v):
    """A token count: a whole number, 0 or more. Anything else is not a count (None)."""
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None


def number(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0 else None


def as_map(v):
    """A map, or the map in a JSON string, else None."""
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except ValueError:
            return None
    return v if isinstance(v, dict) else None


def usage_groups(call: dict, src: dict) -> list[list[dict]]:
    """The usage maps one token source finds in a call: a list per place (the trace, or each span)."""
    if src["in"] == "call.metadata":
        meta = call.get("metadata")
        m = as_map(meta.get(src["key"])) if isinstance(meta, dict) else None
        return [[m]] if m else []
    out = []
    for span in call.get("spans") or []:
        if not isinstance(span, dict):
            continue
        if src["in"] == "span.attributes":
            m = as_map((span.get("attributes") or {}).get(src["key"])) if isinstance(span.get("attributes"), dict) else None
            maps = [m] if m else []
        else:
            maps = [x[src["key"]] for x in d.walk(span.get("outputs")) if isinstance(x.get(src["key"]), dict)]
        if maps:
            out.append(maps)
    return out


def call_tokens(r: Rules, call: dict) -> dict:
    """The call's tokens by kind: a count, or None for a kind no source reports."""
    got = {k: None for k in r.fields}
    for src in r.token_sources:
        per_span = []
        for maps in usage_groups(call, src):
            one = {}
            for k, names in r.fields.items():
                vals = [c for m in maps for n in names if (c := count(dig(m, n))) is not None]
                if vals:
                    one[k] = max(vals) if src["how"] == "max" else sum(vals)
            per_span.append(one)
        for k in r.fields:
            have = [p[k] for p in per_span if k in p]
            if got[k] is None and have:
                got[k] = sum(have)
    return got


def call_model(r: Rules, call: dict) -> str | None:
    """The model's name, as `cost.model` says to find it and clean it."""
    for w in r.model_where:
        if w["in"] == "call":
            found = dig(call, w["key"])
        else:
            found = next((x[w["key"]] for span in call.get("spans") or [] if isinstance(span, dict)
                          for x in d.walk(span.get(w["in"]))
                          if isinstance(x.get(w["key"]), str) and x[w["key"]]), None)
        if isinstance(found, str) and found:
            for p in r.model_strip:
                found = p.sub("", found, count=1)
            return found if r.model_name.match(found) else r.other_model
    return None


def recorded_cost(r: Rules, call: dict):
    """A cost the trace already holds, or None."""
    if not r.recorded:
        return None
    rec = r.recorded
    if rec["in"] == "call.metadata":
        maps = [as_map((call.get("metadata") or {}).get(rec["key"]))]
    else:
        maps = [as_map((span.get("attributes") or {}).get(rec["key"])) for span in call.get("spans") or []
                if isinstance(span, dict) and isinstance(span.get("attributes"), dict)]
    vals = [v for m in maps if m and (v := number(dig(m, rec["field"]))) is not None]
    return sum(vals) if vals else None


def table_cost(r: Rules, model: str | None, tokens: dict):
    """The call's cost from the price table, or None when the model isn't in it or a token count it
    needs is missing."""
    price = r.prices.get(model or "")
    if price is None:
        return None
    total = 0.0
    for k, p in price.items():
        if tokens[k] is None:
            if p != 0:
                return None
        else:
            total += tokens[k] / r.per_tokens * p
    return total


def parse_time(text) -> datetime | None:
    if not isinstance(text, str):
        return None
    try:
        t = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def call_seconds(r: Rules, call: dict) -> float | None:
    """How long the call took, from the first duration source that has one."""
    for src in r.duration_sources:
        if src["in"] == "trace":
            text = call.get(src["key"])
            for pattern, per in r.duration_formats:
                if isinstance(text, str) and (m := pattern.match(text)):
                    return float(m.group(1)) * per
        else:
            spans = [s for s in call.get("spans") or [] if isinstance(s, dict)]
            starts = [s["start_ns"] for s in spans if isinstance(s.get("start_ns"), int) and s["start_ns"] > 0]
            ends = [s["end_ns"] for s in spans if isinstance(s.get("end_ns"), int) and s["end_ns"] > 0]
            if starts and ends and max(ends) >= min(starts):
                return (max(ends) - min(starts)) / src["ns_per_second"]
    return None


# ---------------------------------------------------------------------------------------------- groups
@dataclass
class Group:
    label: str
    rule: dict
    kind_of: str                       # "issue", "untagged" or "unrecognised"
    calls: int = 0
    tokens: dict = field(default_factory=dict)       # kind -> sum of what calls reported
    token_calls: dict = field(default_factory=dict)  # kind -> how many calls reported it
    cost: float = 0.0
    cost_by: Counter = field(default_factory=Counter)  # "recorded" / "table" -> calls priced that way
    unpriced: int = 0
    unpriced_models: set = field(default_factory=set)
    spans: list = field(default_factory=list)        # (start, seconds) of calls with both
    untimed: int = 0                                 # calls without a start time or a duration
    starts: list = field(default_factory=list)
    traces: list = field(default_factory=list)
    tools: Counter = field(default_factory=Counter)
    prs: dict = field(default_factory=dict)          # pr id -> set of link rule ids


def classify(r: Rules, tags) -> tuple[str, str]:
    """(which kind of group, its label) for a call's tags."""
    value = tags.get(r.tag) if isinstance(tags, dict) else None
    if value is None or value == "":
        return "untagged", r.untagged_rule["group"]
    if isinstance(value, str) and r.issue_rule["pattern"].match(value):
        return "issue", value
    return "unrecognised", r.unrecognised_rule["group"]


def tally(r: Rules, snapshot: d.Snapshot) -> dict[tuple, Group]:
    """One pass over the model calls, one at a time, into groups."""
    groups: dict[tuple, Group] = {}
    for call in snapshot.calls():
        kind_of, label = classify(r, call.get("tags"))
        g = groups.get((kind_of, label))
        if g is None:
            g = groups[(kind_of, label)] = Group(label, getattr(r, f"{kind_of}_rule"), kind_of,
                                                 tokens={k: 0 for k in r.fields}, token_calls={k: 0 for k in r.fields})
        g.calls += 1
        tokens = call_tokens(r, call)
        for k, v in tokens.items():
            if v is not None:
                g.tokens[k] += v
                g.token_calls[k] += 1
        priced = recorded_cost(r, call)
        how = "recorded"
        if priced is None:
            model = call_model(r, call)
            priced, how = table_cost(r, model, tokens), "table"
            if model is None:
                g.unpriced_models.add(r.no_model)
            elif model not in r.prices:
                g.unpriced_models.add(model)
        if priced is None:
            g.unpriced += 1
        else:
            g.cost += priced
            g.cost_by[how] += 1
        start, seconds = parse_time(call.get("request_time")), call_seconds(r, call)
        if start is not None:
            g.starts.append(start)
        if start is not None and seconds is not None:
            g.spans.append((start.timestamp(), seconds))
        else:
            g.untimed += 1
        if isinstance(call.get("trace_id"), str) and call["trace_id"] and len(g.traces) < r.evidence_traces:
            g.traces.append(call["trace_id"])
    return groups


def active_seconds(spans: list, idle_gap: float) -> float:
    """The sum of the calls' durations, with overlaps counted once, plus the gaps between them that are
    shorter than the idle gap."""
    total, end = 0.0, None
    for start, seconds in sorted(spans):
        if end is None:
            total += seconds
            end = start + seconds
        elif start <= end:
            if start + seconds > end:
                total += start + seconds - end
                end = start + seconds
        else:
            if start - end < idle_gap:
                total += start - end
            total += seconds
            end = start + seconds
    return total


@dataclass
class Totals:
    """A group's numbers, with `None` for what can't be worked out."""
    tokens: dict
    cost: float | None
    cost_source: str
    minutes: float | None
    first: datetime | None
    last: datetime | None
    unreported: dict


def totals(r: Rules, g: Group) -> Totals:
    tokens = {k: (g.tokens[k] if g.token_calls[k] == g.calls or (r.token_policy == "lower_bound" and g.token_calls[k]) else None)
              for k in r.fields}
    cost = g.cost if g.cost_by and (not g.unpriced or r.cost_policy == "lower_bound") else None
    source = (r.cost_sources["none"] if cost is None else r.cost_sources["mixed"] if len(g.cost_by) > 1
              else r.cost_sources[next(iter(g.cost_by))])
    minutes = None
    if g.spans and (not g.untimed or r.duration_policy == "lower_bound"):
        minutes = active_seconds(g.spans, r.idle_gap) / 60
    unreported = {k: g.calls - g.token_calls[k] for k in r.fields} | {"cost": g.unpriced, "time": g.untimed}
    return Totals(tokens, cost, source, minutes, min(g.starts, default=None), max(g.starts, default=None), unreported)


# ------------------------------------------------------------------------------------------------ PRs
def values_at(doc, path: str) -> list[str]:
    """The text at a dotted name in a document. A list is searched in every entry."""
    nodes = [doc]
    for part in path.split("."):
        nodes = [x for n in nodes for x in (n if isinstance(n, list) else [n]) if isinstance(x, dict) and part in x]
        nodes = [n[part] for n in nodes]
    return [s for n in nodes for s in (n if isinstance(n, list) else [n]) if isinstance(s, str)]


def link_prs(r: Rules, snapshot: d.Snapshot, groups: dict[tuple, Group]) -> dict:
    """Link PRs to issues, only as the enabled `pr_links` rules say. Returns every PR I know of:
    pr id -> {issue name -> set of rule ids}. A PR no rule links to an issue has an empty map."""
    prs: dict[str, dict[str, set]] = {}

    def pr_name(repo, number):
        return d.say(r.pr_id, repo=repo, number=number)

    for pr in snapshot.pulls():
        repo, number = pr.get("repository"), pr.get("number")
        if not (isinstance(repo, str) and r.pr_repo.match(repo) and isinstance(number, int) and not isinstance(number, bool)):
            continue
        links = prs.setdefault(pr_name(repo, number), {})
        for rule in (x for x in r.pr_links if x["side"] == "pr"):
            for path in rule["fields"]:
                for text in values_at(pr, path):
                    for m in rule["pattern"].finditer(text):
                        links.setdefault(CASES[rule["issue_case"]](m.group("issue")), set()).add(rule["id"])
    for doc in snapshot.issues():
        ident = doc.get("identifier")
        if not (isinstance(ident, str) and r.issue_rule["pattern"].match(ident)):
            continue
        for rule in (x for x in r.pr_links if x["side"] == "issue"):
            for path in rule["fields"]:
                for text in values_at(doc, path):
                    for m in rule["pattern"].finditer(text):
                        prs.setdefault(pr_name(m.group("repo"), m.group("number")), {}).setdefault(
                            CASES[rule["issue_case"]](ident), set()).add(rule["id"])
    for pr, links in prs.items():
        for issue, rules in links.items():
            g = groups.get(("issue", issue))
            if g:
                g.prs.setdefault(pr, set()).update(rules)
    return prs


# ------------------------------------------------------------------------------------------- the dream
def number_text(v: float, decimals: int) -> str:
    return f"{round(v, decimals):.{decimals}f}"


def severity_of(r: Rules, t: Totals, g: Group) -> dict:
    values = {"cost": t.cost, "calls": g.calls, "active_minutes": t.minutes}
    for step in r.severity_steps:
        v = values[step["metric"]]
        if v is not None and v >= step["at_least"]:
            return step
    return r.severity_default


def sort_key(g_t):
    g, t = g_t
    return (t.cost is None, -(t.cost or 0), -g.calls, g.label)


def item_for(r: Rules, g: Group, t: Totals) -> d.Item:
    w, unknown = r.words, r.words["unknown"]
    cost = d.say(w["cost_known"], amount=number_text(t.cost, r.cost_decimals), currency=r.currency) if t.cost is not None else d.say(w["cost_unknown"])
    minutes = d.say(w["minutes_known"], minutes=number_text(t.minutes, r.minutes_decimals)) if t.minutes is not None else d.say(w["minutes_unknown"])
    calls = d.say(w["calls_one" if g.calls == 1 else "calls_many"], calls=g.calls)
    claim = d.say(r.claims[g.kind_of], calls=calls, issue=g.label, cost=cost, minutes=minutes)
    step = severity_of(r, t, g)
    tags, evidence = [], []
    if g.kind_of == "issue":
        tags.append(d.say(r.issue_rule["tag"], issue=g.label))
        evidence.append(f"issue:{g.label}")
    tags += sorted({d.say(r.pr_tag, repo=p.rsplit("#", 1)[0]) for p in g.prs})
    evidence += [f"trace:{x}" for x in g.traces] + [f"pr:{p}" for p in sorted(g.prs)]
    tools = dict(sorted(g.tools.items(), key=lambda kv: (-kv[1], kv[0])))
    fmt = r.time_format
    extra = {
        "calls": g.calls,
        "tokens": {k: (unknown if v is None else v) for k, v in t.tokens.items()},
        "cost": unknown if t.cost is None else round(t.cost, r.cost_decimals),
        "currency": r.currency,
        "cost_source": t.cost_source,
        "first": unknown if t.first is None else t.first.astimezone(timezone.utc).strftime(fmt),
        "last": unknown if t.last is None else t.last.astimezone(timezone.utc).strftime(fmt),
        "active_minutes": unknown if t.minutes is None else round(t.minutes, r.minutes_decimals),
        "tools": tools,
        "prs": sorted(g.prs),
        "unreported_calls": t.unreported,
        "unpriced_models": sorted(g.unpriced_models),
        "severity_rule": step["id"],
    }
    return d.Item(claim, g.rule["kind"], d.by_rule(g.rule["id"]), step["severity"], tags, evidence, extra=extra)


def build(ctx: d.Context):
    r = Rules(ctx.settings)
    harnesses = ctx.settings.yaml("harnesses.yaml")
    groups = tally(r, ctx.snapshot)
    unread = ctx.snapshot.unread
    if not groups:
        return None
    # tool calls by name: the same reading of the harnesses as Blunders; I never look at a result's text
    for ev in d.tool_events(ctx.snapshot, harnesses, 0):
        kind_of, label = classify(r, ev.tags)
        name = ev.tool if r.tool_name.match(ev.tool) else r.other_tool
        if g := groups.get((kind_of, label)):
            g.tools[name] += 1
    prs = link_prs(r, ctx.snapshot, groups)
    rows = sorted(((g, totals(r, g)) for g in groups.values()), key=sort_key)
    kept, left_out = rows[: r.max_items], max(0, len(rows) - r.max_items)
    dream = ctx.dream()
    for g, t in kept:
        dream.add(item_for(r, g, t))
    return dream.render(story(r, ctx, kept, left_out, rows, prs, unread))


def story(r: Rules, ctx: d.Context, kept, left_out, rows, prs, unread) -> str:
    st, unknown, col = r.story, r.words["unknown"], r.columns
    calls = sum(g.calls for g, _ in rows)
    lines = [st["heading"], "", d.say(st["opening"], frm=ctx.frm, to=ctx.to, calls=calls, groups=len(rows)), ""]
    loose = sum(g.calls for g, _ in rows if g.kind_of != "issue")
    if loose:
        lines += [d.say(st["untagged_note"], calls=loose), ""]
    blind = sum(1 for g, t in rows if t.cost is None or t.minutes is None or None in t.tokens.values())
    if blind:
        lines += [d.say(st["unknown_note"], count=blind), ""]
    if unread:
        lines += [d.say(st["unread_note"], count=unread), ""]
    heads = [col["group"], col["calls"], *r.token_columns.values(), col["cost"], col["active"], col["tools"], col["prs"]]
    lines += [st["table_heading"], "", "| " + " | ".join(heads) + " |", "|" + "---|" * len(heads)]
    for g, t in kept:
        cells = [g.label, g.calls, *(unknown if t.tokens[k] is None else t.tokens[k] for k in r.fields),
                 unknown if t.cost is None else f"{number_text(t.cost, r.cost_decimals)} {r.currency}",
                 unknown if t.minutes is None else number_text(t.minutes, r.minutes_decimals),
                 sum(g.tools.values()), len(g.prs)]
        lines.append("| " + " | ".join(str(c) for c in cells) + " |")
    if left_out:
        lines += ["", d.say(st["cut"], left_out=left_out)]
    if prs and r.max_prs:
        grouped = {label for kind_of, label in ((g.kind_of, g.label) for g, _ in rows) if kind_of == "issue"}
        lines += ["", st["prs_heading"], ""]
        for pr in sorted(prs)[: r.max_prs]:
            links = prs[pr]
            mine = sorted(i for i in links if i in grouped)
            if mine:
                rules = sorted({x for i in mine for x in links[i]})
                lines.append(d.say(st["prs_linked"], pr=pr, issues=", ".join(mine), rules=", ".join(rules)))
            elif links:
                lines.append(d.say(st["prs_other_links"], pr=pr, issues=", ".join(sorted(links))))
            else:
                lines.append(d.say(st["prs_unlinked"], pr=pr))
        if len(prs) > r.max_prs:
            lines += ["", d.say(st["prs_cut"], left_out=len(prs) - r.max_prs)]
    return "\n".join(lines)


if __name__ == "__main__":
    sys.exit(d.run("ledger", HERE, build))
