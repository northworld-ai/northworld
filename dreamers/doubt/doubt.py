# SPDX-License-Identifier: AGPL-3.0-only
"""Doubt: where the agent was unsure and went ahead anyway.

Rules find the candidates: sentences in the agent's own words (its text outputs, and its thinking when
DOUBT_INCLUDE_THINKING is on) with a hedge from config.yaml in them. A model, one call per candidate, fills in
what a rule can't: the question, what the agent decided, the options it saw, and how sure it was. Rules
decide again afterwards whether one of the next tool calls checked the decision (the same subject).

Every pattern, severity and word comes from config.yaml, prompt.md and the compose environment; a missing
one fails me, naming the key. See README.md.
"""
import json
import re
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # `python -I` leaves the script's folder off the path
import dreamlib as d  # noqa: E402

HERE = Path(__file__).resolve().parent
UNCUT = sys.maxsize   # "no cut" for d.clean, which wants a length
DROP_KEYS = ("not_an_answer", "not_a_doubt", "claim", "fields", "numbers", "source")   # the reasons in the code


def regex(path: str, text) -> re.Pattern:
    """A pattern from config.yaml, compiled. A bad one is a SettingError naming it."""
    if not isinstance(text, str):
        raise d.SettingError(f"config.yaml {path}: must be a string, not {text!r}")
    try:
        return re.compile(text)
    except re.error as e:
        raise d.SettingError(f"config.yaml {path}: not a regular expression ({e})") from None


def dig(x, dotted: str):
    for part in dotted.split("."):
        if not isinstance(x, dict):
            return None
        x = x.get(part)
    return x


class Cfg:
    """Every setting I use, read once up front, so a missing one fails me even on a quiet night."""

    def __init__(self, s: d.Settings):
        self.s = s
        env = s.env
        self.model = env("DOUBT_MODEL")
        self.thinking = env("DOUBT_INCLUDE_THINKING", "bool")
        self.verify_calls = env("DOUBT_VERIFY_CALLS", "int", lo=1)
        self.max_candidates = env("DOUBT_MAX_CANDIDATES", "int", lo=1)
        self.quote_max = env("DOUBT_QUOTE_MAX", "int", lo=20)
        self.context_max = env("DOUBT_CONTEXT_MAX", "int", lo=100)
        self.call_max = env("DOUBT_CALL_MAX", "int", lo=20)
        self.result_max = env("DOUBT_RESULT_MAX", "int", lo=1)
        self.field_max = env("DOUBT_FIELD_MAX", "int", lo=10)
        self.claim_max = env("DOUBT_CLAIM_MAX", "int", lo=40)
        self.max_alternatives = env("DOUBT_MAX_ALTERNATIVES", "int", lo=0)
        self.subject_min = env("DOUBT_SUBJECT_MIN", "int", lo=1)
        self.timeout = env("DOUBT_MODEL_TIMEOUT", "float", lo=1)
        self.tries = env("DOUBT_MODEL_TRIES", "int", lo=1)
        self.wait = env("DOUBT_MODEL_WAIT", "float", lo=0)
        self.severities = s.get("severities", "strs")
        self.id_ok = regex("id_pattern", s.get("id_pattern", "str"))
        rewrites = s.get("quote_rewrites", "list")
        if not all(isinstance(e, dict) and isinstance(e.get("pattern"), str) and isinstance(e.get("with"), str) for e in rewrites):
            raise d.SettingError("config.yaml quote_rewrites: each entry needs a pattern and a with")
        self.quote_fix = [(regex(f"quote_rewrites[{i}].pattern", e["pattern"]), e["with"]) for i, e in enumerate(rewrites)]
        self.issue_tag, self.tag_issue = s.get("issue_tag", "str"), s.get("tags.issue", "str")
        self.harnesses = s.yaml("harnesses.yaml")
        # what I said, and where
        self.blocks = self.block_specs("text_blocks") + (self.block_specs("thinking_blocks") if self.thinking else [])
        if not self.thinking:
            self.block_specs("thinking_blocks")   # still checked, so a typo can't hide until the switch is turned on
        self.split = regex("sentence_split", s.get("sentence_split", "str"))
        self.ignore = s.patterns("ignore_sentences")
        self.hedges = []
        for i, h in enumerate(s.get("hedges", "list")):
            where = f"hedges[{i}]"
            if not isinstance(h, dict) or not all(isinstance(h.get(k), str) and h[k] for k in ("id", "pattern", "kind", "severity")):
                raise d.SettingError(f"config.yaml {where}: needs id, pattern, kind and severity")
            if not h["kind"].startswith("doubt/"):
                raise d.SettingError(f"config.yaml {where}.kind: {h['kind']!r} must start with doubt/")
            if h["severity"] not in self.severities:
                raise d.SettingError(f"config.yaml {where}.severity: {h['severity']!r} is not one of severities {self.severities}")
            self.hedges.append({**h, "re": regex(f"{where}.pattern", h["pattern"])})
        if not self.hedges:
            raise d.SettingError("config.yaml hedges: needs at least one hedge")
        # confidence
        self.sources = s.get("confidence_sources", "dict")
        for k in ("stated", "inferred"):
            s.get(f"confidence_sources.{k}", "str")
        self.stated = s.patterns("stated_confidence")
        # verifying
        self.subjects = []
        for i, e in enumerate(s.get("subjects", "list")):
            if not isinstance(e, dict) or not isinstance(e.get("id"), str):
                raise d.SettingError(f"config.yaml subjects[{i}]: needs an id and a pattern")
            self.subjects.append(regex(f"subjects[{i}].pattern", e.get("pattern")))
        self.check_tools = s.get("check_tools", "strs")
        self.verified = {k: s.get(f"verified.{k}", "str") for k in ("checked", "not_checked", "cant_tell")}
        # what the model may write
        self.claim_match = s.patterns("claim_must_match")
        self.refuse = s.patterns("text_must_not_match")
        self.input = {k: s.get(f"model_input.{k}", "str") for k in ("header", "sentence_line", "context_line", "next_header", "next_line", "no_next")}
        self.drop_words = {k: s.get(f"drop_reasons.{k}", "str") for k in DROP_KEYS}
        self.front = {k: s.get(f"front.{k}", "str") for k in ("candidates", "asked", "dropped")}
        self.prompt, self.prompt_digest = s.text("prompt.md"), s.file_digest("prompt.md")
        self.by_model = d.by_model(self.model, self.prompt_digest)
        self.story = {k: s.get(f"story.{k}", "str") for k in ("heading", "nothing", "opening", "line", "thinking_on", "thinking_off",
                                                              "asked", "cut", "dropped", "downgraded", "unusable")}
        self.titles = s.get("story.titles", "dict")
        self.verified_titles = {k: s.get(f"story.verified_titles.{k}", "str") for k in self.verified}

    def block_specs(self, path: str) -> list[dict]:
        out = []
        for i, b in enumerate(self.s.get(path, "list")):
            where = f"{path}[{i}]"
            if (not isinstance(b, dict) or not isinstance(b.get("label"), str) or not isinstance(b.get("field"), str)
                    or not isinstance(b.get("where"), dict) or not b["where"]):
                raise d.SettingError(f"config.yaml {where}: needs a label, a where map and a field")
            out.append(b)
        return out


@dataclass
class Candidate:
    ordinal: int       # which model call it was said in, counting from 0
    trace_id: str
    issue: str | None  # the issue the call was for, when its tag names one
    source: str        # text or thinking: the label of the block it came from
    sentence: str
    context: str       # what was said around it, cut to DOUBT_CONTEXT_MAX
    hedge: dict


def candidates(cfg: Cfg, snapshot: d.Snapshot) -> tuple[list[Candidate], dict[str, int], int, int]:
    """Every hedged sentence in what the agent said, in order; which call each trace id was (counting from 0);
    how many calls I read, and how many hedged sentences I had to skip (the call's trace id wasn't usable). I only look at responses (outputs), never at what a call was handed."""
    found, order, calls, unusable = [], {}, 0, 0
    for n, call in enumerate(snapshot.calls()):
        calls += 1
        tid = call.get("trace_id")
        issue = (call.get("tags") or {}).get(cfg.issue_tag)
        issue = issue if isinstance(issue, str) and cfg.id_ok.fullmatch(issue) else None
        if isinstance(tid, str):
            order[tid] = n
        for span in call.get("spans") or []:
            for x in d.walk(span.get("outputs")):
                for spec in cfg.blocks:
                    text = dig(x, spec["field"])
                    if isinstance(text, str) and all(dig(x, k) == v for k, v in spec["where"].items()):
                        for sentence in sentences(cfg, text):
                            hedge = next((h for h in cfg.hedges if h["re"].search(sentence)), None)
                            if hedge and not any(p.search(sentence) for p in cfg.ignore):
                                if not isinstance(tid, str) or not cfg.id_ok.fullmatch(tid):
                                    unusable += 1
                                    continue
                                found.append(Candidate(n, tid, issue, spec["label"], d.clean(sentence, UNCUT), around(cfg, text, sentence), hedge))
                        break
    return found, order, calls, unusable


def sentences(cfg: Cfg, text: str) -> list[str]:
    out, pos = [], 0
    for m in cfg.split.finditer(text):
        out.append(text[pos:m.start()])
        pos = m.end()
    out.append(text[pos:])
    return [s.strip() for s in out if s.strip()]


def around(cfg: Cfg, block: str, sentence: str) -> str:
    """What was said around a sentence: the whole block, or DOUBT_CONTEXT_MAX characters of it with the sentence in the middle."""
    flat, s = d.clean(block, UNCUT), d.clean(sentence, UNCUT)
    if len(flat) <= cfg.context_max:
        return flat
    at = max(0, flat.find(s))
    start = max(0, min(at + len(s) // 2 - cfg.context_max // 2, len(flat) - cfg.context_max))
    return flat[start: start + cfg.context_max]


def call_text(ev) -> str:
    """What a tool call was asked to do, as one string: the shell command, the input as given, or its JSON."""
    if ev.command is not None:
        return ev.command
    return ev.input if isinstance(ev.input, str) else json.dumps(ev.input, ensure_ascii=False, sort_keys=True)


def subjects_of(cfg: Cfg, *texts: str) -> list[str]:
    out = []
    for text in texts:
        for p in cfg.subjects:
            for m in p.finditer(text):
                v = (m.group(1) if p.groups else m.group(0)).strip()
                if len(v) >= cfg.subject_min and v not in out:
                    out.append(v)
    return out


def verify(cfg: Cfg, subjects: list[str], following) -> tuple[str, str | None]:
    """Did one of my next tool calls check the decision? ("yes", the trace it was in), ("no", None) or
    ("unknown", None). A check is a call to one of check_tools whose input holds a subject. Unknown means there
    were no subjects to look for, or there were fewer calls left than DOUBT_VERIFY_CALLS."""
    w = cfg.verified
    for ev in following:
        if ev.tool in cfg.check_tools and any(sub in call_text(ev) for sub in subjects):
            return w["checked"], ev.trace_id
    if not subjects or len(following) < cfg.verify_calls:
        return w["cant_tell"], None
    return w["not_checked"], None


def sound(cfg: Cfg, v, longest: int) -> bool:
    """A string the model wrote that I'll keep: one line, not empty, not too long, nothing on the refuse list."""
    return (isinstance(v, str) and v.strip() != "" and "\n" not in v and len(v) <= longest
            and not any(p.search(v) for p in cfg.refuse))


def number(v) -> bool:
    return not isinstance(v, bool) and isinstance(v, (int, float)) and 0 <= v <= 1


def judge(cfg: Cfg, cand: Candidate, answer, following) -> tuple[d.Item | str, bool]:
    """One item from the model's answer for a candidate, or the reason I dropped it (a key of drop_reasons).
    The second value says whether I changed a `stated` confidence to `inferred`."""
    if not isinstance(answer, dict) or not isinstance(answer.get("doubt"), bool):
        return "not_an_answer", False
    if not answer["doubt"]:
        return "not_a_doubt", False
    claim = answer.get("claim")
    if not sound(cfg, claim, cfg.claim_max) or not all(p.search(claim) for p in cfg.claim_match):
        return "claim", False
    question, decision, alternatives = answer.get("question"), answer.get("decision"), answer.get("alternatives")
    if (not sound(cfg, question, cfg.field_max) or not sound(cfg, decision, cfg.field_max) or not isinstance(alternatives, list)
            or len(alternatives) > cfg.max_alternatives or not all(sound(cfg, a, cfg.field_max) for a in alternatives)):
        return "fields", False
    mine, conf = answer.get("agent_confidence"), answer.get("confidence")
    if not number(mine) or not number(conf):
        return "numbers", False
    source = answer.get("confidence_source")
    if source not in cfg.sources.values():
        return "source", False
    downgraded = False
    if source == cfg.sources["stated"] and not any(p.search(cand.sentence) for p in cfg.stated):
        source, downgraded = cfg.sources["inferred"], True
    verified, by = verify(cfg, subjects_of(cfg, cand.sentence, question, decision), following)
    evidence = [f"trace:{cand.trace_id}"] + ([f"issue:{cand.issue}"] if cand.issue else [])
    if by and cfg.id_ok.fullmatch(by) and f"trace:{by}" not in evidence:
        evidence.append(f"trace:{by}")
    extra = {"question": question.strip(), "decision": decision.strip(), "alternatives": [a.strip() for a in alternatives],
             "agent_confidence": float(mine), "confidence_source": source, "verified": verified}
    if by and cfg.id_ok.fullmatch(by):
        extra["verified_by"] = f"trace:{by}"
    extra["source"] = cand.source
    extra["hedge"] = cand.hedge["id"]
    quote = d.clean(cand.sentence, UNCUT)
    for p, w in cfg.quote_fix:
        quote = p.sub(w, quote)
    extra["quote"] = d.clean(quote, cfg.quote_max)
    tags = [d.say(cfg.tag_issue, issue=cand.issue)] if cand.issue else []
    return d.Item(claim.strip(), cand.hedge["kind"], cfg.by_model, cand.hedge["severity"], tags, evidence, float(conf), extra), downgraded


def build(ctx: d.Context):
    cfg = Cfg(ctx.settings)
    url, token = ctx.wuji()   # fail now, not only on a night when there is something to ask
    found, order, calls, unusable = candidates(cfg, ctx.snapshot)
    if not calls:
        return None
    asked_for, left_out = found[: cfg.max_candidates], max(0, len(found) - cfg.max_candidates)
    events = d.tool_events(ctx.snapshot, cfg.harnesses, cfg.result_max) if asked_for else []
    items, dropped, downgraded = [], Counter(), 0
    for cand in asked_for:
        following = [e for e in events if order.get(e.trace_id, -1) >= cand.ordinal][: cfg.verify_calls]
        nxt = [d.say(cfg.input["next_line"], tool=e.tool, input=d.clean(call_text(e), cfg.call_max)) for e in following]
        block = "\n".join([d.say(cfg.input["sentence_line"], source=cand.source, sentence=cand.sentence),
                           d.say(cfg.input["context_line"], context=cand.context), cfg.input["next_header"]]
                          + (nxt or [cfg.input["no_next"]]))
        header = d.say(cfg.input["header"], agent=ctx.agent, frm=ctx.frm, to=ctx.to, sources=", ".join(cfg.sources.values()))
        # a failure to reach the model ends the dream (RuntimeError, exit 1): half a night of doubts would look like a whole one
        reply = d.ask_model(url, token, cfg.model, cfg.prompt, header + "\n" + d.untrusted(block, "snapshot"),
                            cfg.timeout, cfg.tries, cfg.wait)
        try:
            answer = d.json_reply(reply)
        except ValueError:
            dropped["not_an_answer"] += 1
            continue
        got, changed = judge(cfg, cand, answer, following)
        if isinstance(got, str):
            dropped[got] += 1
        else:
            items.append(got)
            downgraded += changed
    front = {cfg.front["candidates"]: len(found), cfg.front["asked"]: len(asked_for), cfg.front["dropped"]: sum(dropped.values())}
    dream = ctx.dream(front)
    for item in items:
        dream.add(item)
    st = cfg.story
    words = {"calls": calls, "frm": ctx.frm, "to": ctx.to, "candidates": len(found), "count": len(items)}
    story = [st["heading"], ""]
    if not found:
        story.append(d.say(st["nothing"], **words))
    else:
        story.append(d.say(st["opening" if items else "nothing"], **words))
        story.append("")
        kinds = Counter(i.kind for i in items)
        story += [d.say(st["line"], count=n, title=cfg.titles.get(k, k)) for k, n in sorted(kinds.items(), key=lambda kv: (-kv[1], kv[0]))]
        checks = Counter(i.extra["verified"] for i in items)
        story += [d.say(st["line"], count=checks[cfg.verified[k]], title=cfg.verified_titles[k]) for k in cfg.verified if checks[cfg.verified[k]]]
        story += ["", d.say(st["asked"], asked=len(asked_for))]
        if left_out:
            story.append(d.say(st["cut"], left_out=left_out))
        if dropped:
            story.append("")
            story += [d.say(st["dropped"], count=dropped[k], reason=cfg.drop_words[k]) for k in DROP_KEYS if dropped[k]]
        story.append("")
        if downgraded:
            story.append(d.say(st["downgraded"], count=downgraded))
    story.append(st["thinking_on"] if cfg.thinking else st["thinking_off"])
    if unusable:
        story.append(d.say(st["unusable"], count=unusable))
    return dream.render("\n".join(story))


if __name__ == "__main__":
    sys.exit(d.run("doubt", HERE, build))
