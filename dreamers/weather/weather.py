# SPDX-License-Identifier: AGPL-3.0-only
"""Weather: the agent's working state in each stretch of the window, one item per stretch.

Rules cut the window into stretches and count things in each (failures, retries, apologies, progress). A model
on wuji then picks one label for each stretch from the label set in config.yaml. The model is shown my counts
and ids, never the agent's own words. Every label, pattern, word and number comes from config.yaml, prompt.md
and the compose environment; a missing one fails me, naming the key. See README.md.
"""
import re
import sys
import uuid
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # `python -I` leaves the script's folder off the path
import dreamlib as d  # noqa: E402

HERE = Path(__file__).resolve().parent
FEATURES = ("calls", "tool_calls", "tool_results", "error_rate", "longest_retry_streak", "apology_phrases",
            "progress_signals", "calls_since_progress")  # the ids of the numbers I work out; config.yaml says what they mean
PLACEHOLDERS = ("agent", "from", "to", "labels", "features")  # what prompt.md may fill in, as [[name]]


class Rules:
    """Every setting I use, read once up front, so a missing one fails me even on a quiet night."""

    def __init__(self, s: d.Settings):
        self.s = s
        self.model = s.env("WEATHER_MODEL", "str")
        self.by = s.env("WEATHER_SEGMENT_BY", "str")
        if self.by not in ("calls", "issue"):
            raise d.SettingError(f"env WEATHER_SEGMENT_BY: must be calls or issue, not {self.by!r}")
        self.seg_calls = s.env("WEATHER_SEGMENT_CALLS", "int", lo=1)
        self.min_calls = s.env("WEATHER_MIN_CALLS", "int", lo=1)
        self.max_segments = s.env("WEATHER_MAX_SEGMENTS", "int", lo=1)
        self.batch = s.env("WEATHER_BATCH_SIZE", "int", lo=1)
        self.result_max = s.env("WEATHER_RESULT_MAX", "int", lo=100)
        self.note_max = s.env("WEATHER_NOTE_MAX", "int", lo=20)
        self.decimals = s.env("WEATHER_DECIMALS", "int", lo=0, hi=6)
        self.timeout = s.env("WEATHER_TIMEOUT", "float", lo=1)
        self.tries = s.env("WEATHER_TRIES", "int", lo=1)
        self.wait = s.env("WEATHER_WAIT", "float", lo=0)
        self.severities = s.get("severities", "strs")
        self.issue_tag = s.get("issue_tag", "str")
        self.issue_ok = re.compile(s.get("issue_pattern", "str"))
        self.id_ok = re.compile(s.get("id_pattern", "str"))
        self.time_ok = re.compile(s.get("time_pattern", "str"))
        self.issue_template = s.get("tags.issue", "str")
        self.said = []
        for i, b in enumerate(s.get("said", "list")):
            if not isinstance(b, dict) or not isinstance(b.get("where"), dict) or not isinstance(b.get("field"), str):
                raise d.SettingError(f"config.yaml said[{i}]: needs `where` (a map) and `field`")
            self.said.append(b)
        self.phrases = []
        for i, p in enumerate(s.get("phrases", "list")):
            self._entry(p, f"phrases[{i}]", "id", "pattern")
            self.phrases.append(self._regex(p["pattern"], f"phrases[{i}].pattern"))
        self.ok_exits = s.get("tool_failure.ok_exits", "list")
        self.expected = []
        for i, e in enumerate(s.get("tool_failure.expected_exits", "list")):
            self._entry(e, f"tool_failure.expected_exits[{i}]", "id", "command", "codes")
            self.expected.append((self._regex(e["command"], f"tool_failure.expected_exits[{i}].command"), e["codes"]))
        self.not_a_failure = s.patterns("tool_failure.not_a_failure")
        self.normalise = []
        for i, n in enumerate(s.get("retry_normalise", "list")):
            self._entry(n, f"retry_normalise[{i}]", "id", "pattern", "with")
            self.normalise.append((self._regex(n["pattern"], f"retry_normalise[{i}].pattern"), n["with"]))
        self.progress = []
        for i, p in enumerate(s.get("progress_signals", "list")):
            self._entry(p, f"progress_signals[{i}]", "id", "success")
            if not isinstance(p["success"], bool):
                raise d.SettingError(f"config.yaml progress_signals[{i}].success: must be true or false")
            if "tool" not in p and "command" not in p:
                raise d.SettingError(f"config.yaml progress_signals[{i}]: needs `tool`, `command` or both")
            self.progress.append((self._regex(p["tool"], f"progress_signals[{i}].tool") if "tool" in p else None,
                                  self._regex(p["command"], f"progress_signals[{i}].command") if "command" in p else None,
                                  p["success"]))
        self.feature_words = s.get("features", "dict")
        for f in FEATURES:
            s.get(f"features.{f}", "str")
        self.label_id_ok = re.compile(s.get("label_id_pattern", "str"))
        self.labels = {}
        for i, lab in enumerate(s.get("labels", "list")):
            self._entry(lab, f"labels[{i}]", "id", "means", "claim", "severity")
            if not isinstance(lab["id"], str) or not self.label_id_ok.fullmatch(lab["id"]):
                raise d.SettingError(f"config.yaml labels[{i}].id: {lab['id']!r} does not match label_id_pattern")
            if lab["id"] in self.labels:
                raise d.SettingError(f"config.yaml labels[{i}].id: {lab['id']!r} is there twice")
            for k in ("means", "claim"):
                if not isinstance(lab[k], str) or not lab[k].strip():
                    raise d.SettingError(f"config.yaml labels[{i}].{k}: must be str")
            if lab["severity"] not in self.severities:
                raise d.SettingError(f"config.yaml labels[{i}].severity: {lab['severity']!r} is not one of severities {self.severities}")
            self.labels[lab["id"]] = lab
        if not self.labels:
            raise d.SettingError("config.yaml labels: needs at least one label")
        self.kind = s.get("kind", "str")
        self.prompt_words = {k: s.get(f"prompt.{k}", "str") for k in ("label_line", "feature_line", "segment_head", "segment_line", "no_issue")}
        self.story = {k: s.get(f"story.{k}", "str") for k in ("heading", "nothing", "opening", "line", "small", "cut", "unplaced",
                                                                "dropped", "unanswered", "unreadable", "closing")}
        self.system = self._prompt(s.text("prompt.md"))
        self.by_model = d.by_model(self.model, s.file_digest("prompt.md"))

    def _entry(self, e, where, *keys):
        if not isinstance(e, dict):
            raise d.SettingError(f"config.yaml {where}: each entry must be a map")
        for k in keys:
            if k not in e:
                raise d.SettingError(f"config.yaml {where}.{k}: missing")

    def _regex(self, p, where):
        try:
            return re.compile(p)
        except (re.error, TypeError) as e:
            raise d.SettingError(f"config.yaml {where}: not a regular expression ({e})") from None

    def _prompt(self, text: str) -> str:
        """prompt.md with its [[name]] places left for `fill`; it must hold every one."""
        for name in PLACEHOLDERS:
            if f"[[{name}]]" not in text:
                raise d.SettingError(f"prompt.md: must hold [[{name}]]")
        return text

    def fill(self, agent, frm, to) -> str:
        labels = "\n".join(d.say(self.prompt_words["label_line"], id=i, means=lab["means"]) for i, lab in self.labels.items())
        features = "\n".join(d.say(self.prompt_words["feature_line"], id=f, means=self.feature_words[f]) for f in FEATURES)
        text = self.system
        for name, value in {"agent": agent, "from": frm, "to": to, "labels": labels, "features": features}.items():
            text = text.replace(f"[[{name}]]", value)
        return text


# ------------------------------------------------------------------------------------------ reading
@dataclass
class Call:
    """One model call: where it is, what the agent said in it, and the tool calls it made."""
    trace: str
    at: str | None
    issue: str | None
    said: str
    events: list = field(default_factory=list)


def _path(x, dotted: str):
    for part in dotted.split("."):
        if not isinstance(x, dict):
            return None
        x = x.get(part)
    return x


def said_in(r: Rules, call: dict) -> str:
    """What the agent said in this call: the text of the answer blocks config.yaml `said` describes."""
    parts = []
    for span in call.get("spans") or []:
        for block in d.walk(span.get("outputs")):
            for spec in r.said:
                text = _path(block, spec["field"])
                if isinstance(text, str) and all(_path(block, k) == v for k, v in spec["where"].items()):
                    parts.append(text)
    return "\n".join(parts)


def read_calls(r: Rules, snapshot: d.Snapshot, events) -> tuple[list[Call], int]:
    """The usable model calls in order, and how many I had to leave out for want of a trace id."""
    by_trace: dict[str, list] = {}
    for ev in events:
        by_trace.setdefault(ev.trace_id, []).append(ev)
    calls, unplaced = [], 0
    for raw in snapshot.calls():
        trace = raw.get("trace_id")
        if not isinstance(trace, str) or not r.id_ok.fullmatch(trace):
            unplaced += 1
            continue
        issue = (raw.get("tags") or {}).get(r.issue_tag) if isinstance(raw.get("tags"), dict) else None
        at = raw.get("request_time")
        calls.append(Call(trace, at if isinstance(at, str) and r.time_ok.fullmatch(at) else None,
                          issue if isinstance(issue, str) and r.issue_ok.fullmatch(issue) else None,
                          said_in(r, raw), by_trace.get(trace, [])))
    return calls, unplaced


# ----------------------------------------------------------------------------------------- the counts
def failed(r: Rules, ev) -> bool | None:
    """Did this tool call fail? None when I never saw its result, or a person stopped it."""
    if ev.result is None or any(p.search(ev.result) for p in r.not_a_failure):
        return None
    codes = next((c for p, c in r.expected if ev.command and p.search(ev.command)), r.ok_exits)
    return ev.is_error or (ev.exit_code is not None and ev.exit_code not in codes)


def is_progress(r: Rules, ev) -> bool:
    for tool, command, success in r.progress:
        if tool and not tool.search(ev.tool):
            continue
        if command and not (ev.command and command.search(ev.command)):
            continue
        if success and (ev.result is None or failed(r, ev) is not False):
            continue
        return True
    return False


def streak(r: Rules, events) -> int:
    """The most times in a row the same tool ran with the same input."""
    def key(ev):
        text = ev.command if ev.command is not None else str(ev.input)
        for p, w in r.normalise:
            text = p.sub(w, text)
        return (ev.tool, text)
    best = run = 0
    for n, ev in enumerate(events):
        run = run + 1 if n and key(ev) == key(events[n - 1]) else 1
        best = max(best, run)
    return best


@dataclass
class Segment:
    id: str
    first: int          # index of its first call in the window
    last: int           # index of its last call
    issue: str | None   # the one issue every call in it was for, if there is one
    features: dict = field(default_factory=dict)


def cut(r: Rules, calls: list[Call]) -> list[Segment]:
    """Cut the calls into stretches: a new one at a change of issue (when WEATHER_SEGMENT_BY says so) and
    every WEATHER_SEGMENT_CALLS calls. Then count what is in each."""
    spans, start = [], 0
    for n in range(1, len(calls) + 1):
        if n == len(calls) or n - start >= r.seg_calls or (r.by == "issue" and calls[n].issue != calls[start].issue):
            spans.append((start, n - 1))
            start = n
    last_progress, marks = -1, []
    for n, c in enumerate(calls):
        if any(is_progress(r, ev) for ev in c.events):
            last_progress = n
        marks.append(last_progress)
    out = []
    for first, last in spans:
        mine = calls[first: last + 1]
        events = [ev for c in mine for ev in c.events]
        known = [f for f in (failed(r, ev) for ev in events) if f is not None]
        issues = {c.issue for c in mine}
        out.append(Segment("", first, last, issues.pop() if len(issues) == 1 else None, {
            "calls": len(mine), "tool_calls": len(events), "tool_results": len(known),
            "error_rate": round(sum(known) / len(known), r.decimals) if known else 0,
            "longest_retry_streak": streak(r, events),
            "apology_phrases": sum(len(p.findall(c.said)) for c in mine for p in r.phrases),
            "progress_signals": sum(is_progress(r, ev) for ev in events),
            "calls_since_progress": last - marks[last]}))
    return out


# -------------------------------------------------------------------------------------- the model
def question(r: Rules, calls: list[Call], batch: list[Segment]) -> str:
    """The batch as data for the model: my counts and ids, never the agent's words."""
    blocks = []
    for seg in batch:
        head = d.say(r.prompt_words["segment_head"], id=seg.id, issue=seg.issue or r.prompt_words["no_issue"],
                     start=calls[seg.first].at or "?", end=calls[seg.last].at or "?")
        blocks.append("\n".join([head] + [d.say(r.prompt_words["segment_line"], feature=f, value=seg.features[f]) for f in FEATURES]))
    return d.untrusted("\n\n".join(blocks), "snapshot")


def read_answers(r: Rules, text: str, shown: set[str]) -> tuple[dict, int]:
    """The model's answers that I trust, by segment id, and how many I threw away. A reply that holds no usable
    JSON raises ValueError."""
    data = d.json_reply(text)
    rows = data.get("segments") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise ValueError("the model's reply has no `segments` list")
    good, dropped = {}, 0
    for row in rows:
        if not isinstance(row, dict):
            dropped += 1
            continue
        conf, because, note = row.get("confidence"), row.get("because"), row.get("note")
        ok = (row.get("segment") in shown and row["segment"] not in good
              and isinstance(row.get("label"), str) and row["label"] in r.labels
              and isinstance(conf, (int, float)) and not isinstance(conf, bool) and 0 <= conf <= 1
              and isinstance(because, list) and all(isinstance(b, str) and b in FEATURES for b in because)
              and (note is None or isinstance(note, str)))
        if not ok:
            dropped += 1
            continue
        good[row["segment"]] = {"label": row["label"], "confidence": float(conf), "because": list(dict.fromkeys(because)),
                                "note": d.clean(note, r.note_max) if note else ""}
    return good, dropped


# --------------------------------------------------------------------------------------------- the dream
def flow(token_map: dict, mapping: dict) -> str:
    """A map as a YAML flow map, the way the front matter writes `sources`. dreamlib writes an extra field's map as
    a quoted string, so I put a token there and swap it after the dream is rendered."""
    token = "flow" + uuid.uuid4().hex
    token_map[token] = "{" + ", ".join(f"{k}: {d.scalar(v, True)}" for k, v in mapping.items()) + "}"
    return token


def build(ctx: d.Context):
    r = Rules(ctx.settings)
    url, token = ctx.wuji()
    events = d.tool_events(ctx.snapshot, ctx.settings.yaml("harnesses.yaml"), r.result_max)
    calls, unplaced = read_calls(r, ctx.snapshot, events)
    if not calls:
        return None
    words = {"frm": ctx.frm, "to": ctx.to, "calls": len(calls), "min": r.min_calls, "model": r.model}
    segments = cut(r, calls)
    small = [s for s in segments if s.features["calls"] < r.min_calls]
    keep = [s for s in segments if s.features["calls"] >= r.min_calls]
    left_out = max(0, len(keep) - r.max_segments)
    keep = keep[left_out:]  # the newest
    for n, seg in enumerate(keep, 1):
        seg.id = f"s{n}"  # the names the model answers by
    answers, dropped, unreadable = {}, 0, 0
    system = r.fill(ctx.agent, ctx.frm, ctx.to)
    for i in range(0, len(keep), r.batch):
        batch = keep[i: i + r.batch]
        reply = d.ask_model(url, token, r.model, system, question(r, calls, batch), r.timeout, r.tries, r.wait)
        try:
            good, bad = read_answers(r, reply, {s.id for s in batch})
        except ValueError:
            unreadable += 1
            continue
        answers.update(good)
        dropped += bad
    dream = ctx.dream()
    maps: dict[str, str] = {}
    counts = {label: 0 for label in r.labels}
    for seg in keep:
        a = answers.get(seg.id)
        if a is None:
            continue
        lab = r.labels[a["label"]]
        counts[a["label"]] += 1
        first, last = calls[seg.first], calls[seg.last]
        evidence = list(dict.fromkeys([f"trace:{first.trace}", f"trace:{last.trace}"] + ([f"issue:{seg.issue}"] if seg.issue else [])))
        extra = {"segment": flow(maps, {"from": first.at, "to": last.at, "issue": seg.issue}),
                 "features": flow(maps, seg.features), "because": a["because"]}
        if a["note"]:
            extra["note"] = a["note"]
        dream.add(d.Item(d.say(lab["claim"]), d.say(r.kind, label=a["label"]), r.by_model, lab["severity"],
                         [d.say(r.issue_template, issue=seg.issue)] if seg.issue else [], evidence,
                         confidence=a["confidence"], extra=extra))
    st = r.story
    story = [st["heading"], ""]
    if not keep:
        story.append(d.say(st["nothing"], **words))
    else:
        story += [d.say(st["opening"], segments=len(keep), **words), ""]
        story += [d.say(st["line"], label=label, count=n) for label, n in counts.items() if n]
    notes = [("small", len(small)), ("cut", left_out), ("unplaced", unplaced), ("dropped", dropped),
             ("unanswered", len(keep) - len(answers)), ("unreadable", unreadable)]
    said = [d.say(st[k], count=n, min=r.min_calls) for k, n in notes if n]
    story += [""] + said if said else []
    story += ["", st["closing"]]
    text = dream.render("\n".join(story))
    for token, mapping in maps.items():
        text = text.replace(token, mapping)
    return text


if __name__ == "__main__":
    sys.exit(d.run("weather", HERE, build))
