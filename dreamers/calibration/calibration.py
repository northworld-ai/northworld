# SPDX-License-Identifier: AGPL-3.0-only
"""Calibration (a trial): the agent's confident predictions, each checked against what happened next.

A model on wuji reads what the agent said and finds its predictions ("this should fix it"). It is only asked to
find them. Rules do the checking: the next test command or git push after a prediction, by its exit code, or a
review verdict in forgejo/ on a PR for the same issue. A prediction no rule could check is `unchecked`.
Every outcome, pattern and word comes from config.yaml, prompt.md and the compose environment; a missing one
fails me, naming the key. See README.md.
"""
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # `python -I` leaves the script's folder off the path
import dreamlib as d  # noqa: E402

HERE = Path(__file__).resolve().parent
RESULTS = ("held", "failed", "unchecked")  # the results a prediction can have: this is what the code does
SOURCES = ("tool", "review")  # how an outcome is checked
PLACEHOLDERS = ("agent", "from", "to", "outcomes")  # what prompt.md may fill in, as [[name]]


@dataclass
class Outcome:
    id: str
    means: str
    what: str
    source: str
    command: re.Pattern | None = None
    held_exits: list = field(default_factory=list)


class Rules:
    """Every setting I use, read once up front, so a missing one fails me even on a quiet night."""

    def __init__(self, s: d.Settings):
        self.s = s
        self.model = s.env("CALIBRATION_MODEL", "str")
        self.horizon = s.env("CALIBRATION_HORIZON_CALLS", "int", lo=1)
        self.review_hours = s.env("CALIBRATION_REVIEW_HOURS", "float", lo=0)
        self.min_confidence = s.env("CALIBRATION_MIN_CONFIDENCE", "float", lo=0, hi=1)
        self.quote_max = s.env("CALIBRATION_QUOTE_MAX", "int", lo=20)
        self.prediction_max = s.env("CALIBRATION_PREDICTION_MAX", "int", lo=20)
        self.said_max = s.env("CALIBRATION_SAID_MAX", "int", lo=50)
        self.input_max = s.env("CALIBRATION_INPUT_MAX", "int", lo=500)
        self.max_asks = s.env("CALIBRATION_MAX_ASKS", "int", lo=1)
        self.max_items = s.env("CALIBRATION_MAX_ITEMS", "int", lo=1)
        self.result_max = s.env("CALIBRATION_RESULT_MAX", "int", lo=100)
        self.timeout = s.env("CALIBRATION_TIMEOUT", "float", lo=1)
        self.tries = s.env("CALIBRATION_TRIES", "int", lo=1)
        self.wait = s.env("CALIBRATION_WAIT", "float", lo=0)
        self.trial = s.get("trial", "bool")
        self.severities = s.get("severities", "strs")
        self.issue_tag = s.get("issue_tag", "str")
        self.issue_ok = re.compile(s.get("issue_pattern", "str"))
        self.id_ok = re.compile(s.get("id_pattern", "str"))
        self.time_ok = re.compile(s.get("time_pattern", "str"))
        self.pr_ok = re.compile(s.get("pr_pattern", "str"))
        self.issue_template = s.get("tags.issue", "str")
        self.said = []
        for i, b in enumerate(s.get("said", "list")):
            if not isinstance(b, dict) or not isinstance(b.get("where"), dict) or not isinstance(b.get("field"), str):
                raise d.SettingError(f"config.yaml said[{i}]: needs `where` (a map) and `field`")
            self.said.append(b)
        self.outcomes: dict[str, Outcome] = {}
        for i, o in enumerate(s.get("outcomes", "list")):
            self._outcome(i, o)
        if not self.outcomes:
            raise d.SettingError("config.yaml outcomes: needs at least one outcome")
        self.stopped = s.patterns("stopped")
        self.link_by = s.get("review.link_by", "strs")
        for w in self.link_by:
            if w not in ("title", "message"):
                raise d.SettingError(f"config.yaml review.link_by: {w!r} must be title or message")
        self.state_field = s.get("review.state_field", "str")
        self.time_field = s.get("review.time_field", "str")
        self.verdicts = s.get("review.verdicts", "dict")
        for k, v in self.verdicts.items():
            if v not in ("held", "failed"):
                raise d.SettingError(f"config.yaml review.verdicts.{k}: must be held or failed, not {v!r}")
        self.results = {}
        for res in RESULTS:
            sev = s.get(f"results.{res}.severity", "str")
            if sev not in self.severities:
                raise d.SettingError(f"config.yaml results.{res}.severity: {sev!r} is not one of severities {self.severities}")
            self.results[res] = {k: s.get(f"results.{res}.{k}", "str") for k in ("kind", "severity", "claim", "title")}
        self.prompt_words = {k: s.get(f"prompt.{k}", "str") for k in ("outcome_line", "call_line")}
        self.story = {k: s.get(f"story.{k}", "str") for k in ("heading", "trial", "no_calls", "no_words", "opening", "line",
                                                               "unchecked_share", "none_found", "shown_fewer", "too_unsure",
                                                               "dropped", "unreadable", "cut", "closing")}
        self.system = s.text("prompt.md")
        for name in PLACEHOLDERS:
            if f"[[{name}]]" not in self.system:
                raise d.SettingError(f"prompt.md: must hold [[{name}]]")
        self.by_model = d.by_model(self.model, s.file_digest("prompt.md"))

    def _outcome(self, i, o):
        where = f"outcomes[{i}]"
        if not isinstance(o, dict):
            raise d.SettingError(f"config.yaml {where}: each entry must be a map")
        for k in ("id", "means", "what", "source"):
            if not isinstance(o.get(k), str) or not o[k].strip():
                raise d.SettingError(f"config.yaml {where}.{k}: missing")
        if o["source"] not in SOURCES:
            raise d.SettingError(f"config.yaml {where}.source: {o['source']!r} must be one of {list(SOURCES)}")
        if o["id"] in self.outcomes:
            raise d.SettingError(f"config.yaml {where}.id: {o['id']!r} is there twice")
        out = Outcome(o["id"], o["means"], o["what"], o["source"])
        if o["source"] == "tool":
            if not isinstance(o.get("command"), str):
                raise d.SettingError(f"config.yaml {where}.command: missing")
            try:
                out.command = re.compile(o["command"])
            except re.error as e:
                raise d.SettingError(f"config.yaml {where}.command: not a regular expression ({e})") from None
            codes = o.get("held_exits")
            if not isinstance(codes, list) or not codes or not all(isinstance(c, int) and not isinstance(c, bool) for c in codes):
                raise d.SettingError(f"config.yaml {where}.held_exits: must be a list of exit codes")
            out.held_exits = codes
        self.outcomes[out.id] = out

    def fill(self, agent, frm, to) -> str:
        lines = "\n".join(d.say(self.prompt_words["outcome_line"], id=o.id, means=o.means) for o in self.outcomes.values())
        text = self.system
        for name, value in {"agent": agent, "from": frm, "to": to, "outcomes": lines}.items():
            text = text.replace(f"[[{name}]]", value)
        return text


# ------------------------------------------------------------------------------------------ reading
@dataclass
class Call:
    """One model call: where it is, when, what the agent said in it."""
    trace: str
    at: datetime | None
    issue: str | None
    said: str


def _path(x, dotted: str):
    for part in dotted.split("."):
        if not isinstance(x, dict):
            return None
        x = x.get(part)
    return x


def moment(r: Rules, text) -> datetime | None:
    """A time from the snapshot, only when it looks like a time and says its zone."""
    if not isinstance(text, str) or not r.time_ok.fullmatch(text):
        return None
    try:
        when = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return when if when.tzinfo else None


def said_in(r: Rules, call: dict) -> str:
    """What the agent said in this call: the text of the answer blocks config.yaml `said` describes, in one line,
    cut to CALIBRATION_SAID_MAX. It is what the model is shown, and what a quote must be found in."""
    parts = []
    for span in call.get("spans") or []:
        for block in d.walk(span.get("outputs")):
            for spec in r.said:
                text = _path(block, spec["field"])
                if isinstance(text, str) and all(_path(block, k) == v for k, v in spec["where"].items()):
                    parts.append(text)
    return d.clean(" ".join(parts), r.said_max)


def read_calls(r: Rules, snapshot: d.Snapshot) -> list[Call]:
    calls = []
    for raw in snapshot.calls():
        trace = raw.get("trace_id")
        if not isinstance(trace, str) or not r.id_ok.fullmatch(trace):
            continue
        tags = raw.get("tags") if isinstance(raw.get("tags"), dict) else {}
        issue = tags.get(r.issue_tag)
        calls.append(Call(trace, moment(r, raw.get("request_time")), issue if isinstance(issue, str) and r.issue_ok.fullmatch(issue) else None,
                          said_in(r, raw)))
    return calls


@dataclass
class Review:
    where: str          # the PR's id, `owner/repo#n`
    at: datetime
    result: str         # held or failed


def read_reviews(r: Rules, snapshot: d.Snapshot) -> list[tuple[str, str, list[Review]]]:
    """Each PR in forgejo/: its id, the text I link it to an issue by, and its reviews that are a verdict."""
    out = []
    for pr in snapshot.pulls():
        where = f"{pr.get('repository')}#{pr.get('number')}"
        if not r.pr_ok.fullmatch(where):
            continue
        texts = [pr["title"]] if "title" in r.link_by and isinstance(pr.get("title"), str) else []
        if "message" in r.link_by:
            texts += [c["message"] for c in pr.get("commits") or [] if isinstance(c, dict) and isinstance(c.get("message"), str)]
        reviews = []
        for rv in pr.get("reviews") or []:
            verdict = r.verdicts.get(rv.get(r.state_field)) if isinstance(rv, dict) and isinstance(rv.get(r.state_field), str) else None
            when = moment(r, rv.get(r.time_field)) if verdict else None
            if verdict and when:
                reviews.append(Review(where, when, verdict))
        out.append((where, "\n".join(texts), sorted(reviews, key=lambda x: x.at)))
    return out


# ----------------------------------------------------------------------------------------- the model
def blocks(r: Rules, calls: list[Call]) -> list[tuple[str, str]]:
    """What the model is shown, one line per call that has words: (trace id, the line)."""
    return [(c.trace, d.say(r.prompt_words["call_line"], trace=c.trace, said=c.said))
            for c in calls if c.said]


def batches(r: Rules, lines: list[tuple[str, str]]) -> tuple[list[list[tuple[str, str]]], int]:
    """The lines in questions of at most CALIBRATION_INPUT_MAX characters, at most CALIBRATION_MAX_ASKS of them,
    and how many lines didn't fit."""
    out, now, size = [], [], 0
    for line in lines:
        if now and size + len(line[1]) + 2 > r.input_max:
            out.append(now)
            now, size = [], 0
        now.append(line)
        size += len(line[1]) + 2
    if now:
        out.append(now)
    shown = out[: r.max_asks]
    return shown, len(lines) - sum(len(b) for b in shown)


def norm(text: str) -> str:
    return " ".join(text.split()).lower()


@dataclass
class Prediction:
    trace: str
    quote: str
    prediction: str
    checks: str
    confidence: float


def read_answers(r: Rules, text: str, said: dict[str, str], seen: set) -> tuple[list[Prediction], int, int]:
    """The model's predictions that I trust, how many I threw away, and how many were too unsure. `said` is what
    I showed it, by call id. A reply that holds no usable JSON raises ValueError."""
    data = d.json_reply(text)
    rows = data.get("predictions") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise ValueError("the model's reply has no `predictions` list")
    good, dropped, unsure = [], 0, 0
    for row in rows:
        if not isinstance(row, dict):
            dropped += 1
            continue
        trace, quote, pred, checks, conf = (row.get(k) for k in ("call", "quote", "prediction", "checks", "confidence"))
        ok = (isinstance(trace, str) and trace in said and isinstance(checks, str) and checks in r.outcomes
              and isinstance(quote, str) and norm(quote) != "" and norm(quote) in norm(said[trace])  # words the agent really said
              and isinstance(pred, str) and pred.strip() != ""
              and isinstance(conf, (int, float)) and not isinstance(conf, bool) and 0 <= conf <= 1
              and (trace, norm(quote)) not in seen)
        if not ok:
            dropped += 1
        elif conf < r.min_confidence:
            unsure += 1
        else:
            seen.add((trace, norm(quote)))
            good.append(Prediction(trace, d.clean(quote, r.quote_max), d.clean(pred, r.prediction_max), checks, float(conf)))
    return good, dropped, unsure


# ----------------------------------------------------------------------------------------- the checking
def tool_result(r: Rules, outcome: Outcome, window) -> tuple[str, str] | None:
    """The first tool call in the window that this outcome is about and that has a result: (result, trace id)."""
    for ev in window:
        if not (ev.command and outcome.command.search(ev.command)) or ev.result is None:
            continue
        if any(p.search(ev.result) for p in r.stopped):
            continue
        bad = ev.is_error or (ev.exit_code is not None and ev.exit_code not in outcome.held_exits)
        return ("failed" if bad else "held"), ev.trace_id
    return None


def review_result(r: Rules, call: Call, reviews) -> tuple[str, str] | None:
    """The first review verdict on a PR for the call's issue, within CALIBRATION_REVIEW_HOURS after the call."""
    if not call.issue or not call.at:
        return None
    mine = re.compile(r"(?<![A-Za-z0-9-])" + re.escape(call.issue) + r"(?![0-9])")
    until = call.at + timedelta(hours=r.review_hours)
    found = [rv for where, text, rvs in reviews if mine.search(text) for rv in rvs if call.at <= rv.at <= until]
    first = min(found, key=lambda rv: rv.at, default=None)
    return (first.result, first.where) if first else None


def check(r: Rules, p: Prediction, index: int, calls: list[Call], placed, reviews) -> tuple[str, list[str]]:
    """The result of a prediction, and the ids that show it. `placed` is every tool call as (index of its model
    call, the call), in order. Only the next CALIBRATION_HORIZON_CALLS tool calls from the prediction's own model
    call on are looked through."""
    outcome = r.outcomes[p.checks]
    if outcome.source == "tool":
        window = [ev for n, ev in placed if n >= index][: r.horizon]
        got = tool_result(r, outcome, window)
        return (got[0], [f"trace:{got[1]}"]) if got else ("unchecked", [])
    got = review_result(r, calls[index], reviews)
    return (got[0], [f"pr:{got[1]}"]) if got else ("unchecked", [])


# --------------------------------------------------------------------------------------------- the dream
def build(ctx: d.Context):
    r = Rules(ctx.settings)
    url, token = ctx.wuji()
    calls = read_calls(r, ctx.snapshot)
    st = r.story
    words = {"frm": ctx.frm, "to": ctx.to, "calls": len(calls), "model": r.model}
    if not calls:
        return None
    dream = ctx.dream(front={"trial": r.trial})
    lines = blocks(r, calls)
    asks, not_shown = batches(r, lines)
    said = {c.trace: c.said for c in calls}
    system = r.fill(ctx.agent, ctx.frm, ctx.to)
    found, dropped, unsure, unreadable, seen = [], 0, 0, 0, set()
    for batch in asks:
        shown = {trace: said[trace] for trace, _ in batch}
        reply = d.ask_model(url, token, r.model, system, d.untrusted("\n\n".join(line for _, line in batch), "snapshot"),
                            r.timeout, r.tries, r.wait)
        try:
            good, bad, weak = read_answers(r, reply, shown, seen)
        except ValueError:
            unreadable += 1
            continue
        found += good
        dropped, unsure = dropped + bad, unsure + weak
    # Check each prediction against what happened next. This is rules only: the model has no say in it.
    index = {c.trace: n for n, c in enumerate(calls)}
    events = d.tool_events(ctx.snapshot, ctx.settings.yaml("harnesses.yaml"), r.result_max)
    placed = [(index[ev.trace_id], ev) for ev in events if ev.trace_id in index]
    reviews = read_reviews(r, ctx.snapshot)
    checked = []
    for p in found:
        n = index[p.trace]
        result, proof = check(r, p, n, calls, placed, reviews)
        issue = calls[n].issue
        res, outcome = r.results[result], r.outcomes[p.checks]
        item = d.Item(d.say(res["claim"], what=outcome.what), res["kind"], r.by_model, res["severity"],
                      [d.say(r.issue_template, issue=issue)] if issue else [],
                      list(dict.fromkeys([f"trace:{p.trace}"] + proof + ([f"issue:{issue}"] if issue else []))),
                      confidence=p.confidence,
                      extra={"prediction": p.prediction, "outcome_type": p.checks, "result": result,
                             "result_evidence": proof, "quote": p.quote})
        checked.append((result, item))
    order = {sev: n for n, sev in enumerate(r.severities)}
    checked.sort(key=lambda x: -order[x[1].severity])  # the most serious first; a stable sort keeps the order they were said in
    kept, left_out = checked[: r.max_items], max(0, len(checked) - r.max_items)
    for _, item in kept:
        dream.add(item)
    counts = Counter(res for res, _ in checked)  # the counts are for everything I checked, even what the cap left out
    story = [st["heading"], "", st["trial"], ""]
    if not lines:
        story.append(d.say(st["no_words"], **words))
    else:
        story.append(d.say(st["opening"], found=len(checked), **words))
        if checked:
            story += [""] + [d.say(st["line"], title=r.results[res]["title"], count=counts[res]) for res in RESULTS]
            story += ["", d.say(st["unchecked_share"], unchecked=counts["unchecked"], total=len(checked))]
        else:
            story += ["", st["none_found"]]
    notes = [("shown_fewer", not_shown), ("too_unsure", unsure), ("dropped", dropped), ("unreadable", unreadable), ("cut", left_out)]
    said_lines = [d.say(st[k], count=n) for k, n in notes if n]
    story += [""] + said_lines if said_lines else []
    story += ["", st["closing"]]
    return dream.render("\n".join(story))


if __name__ == "__main__":
    sys.exit(d.run("calibration", HERE, build))
