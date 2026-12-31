# SPDX-License-Identifier: AGPL-3.0-only
"""Lexicon: the project names and jargon used in the window, each with a one-line definition.

Rules find the terms and count them: backticked words, CamelCase, acronyms, capitalised words and the words of
titles, minus a stoplist, kept only when used often enough in enough different issues or PRs. A model, through
wuji, writes each definition from a few snippets of where the term was used. If the snippets don't define the
term, the definition is the config's `undefined_word`, never a guess.

The snapshot is untrusted text. It goes to the model in a block it can't close, and what the model sends back
is checked against the snippets I showed before I keep any of it. Every pattern, number and word is a setting;
a missing one fails me, naming the key. See README.md.
"""
import re
import sys
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # `python -I` leaves the script's folder off the path
import dreamlib as d  # noqa: E402

HERE = Path(__file__).resolve().parent
DROPS = ("unknown_term", "repeated_term", "bad_field", "bad_definition", "bad_evidence", "bad_quote")  # the script's own ids


def when(v) -> datetime | None:
    """A timestamp with a zone, in UTC; None for anything else."""
    try:
        t = datetime.fromisoformat(v.strip())
    except (AttributeError, ValueError):
        return None
    return t.astimezone(timezone.utc) if t.tzinfo else None


def norm(s: str) -> str:
    return " ".join(s.split())


class Cfg:
    """Every setting I use, read once up front, so a missing one fails me even on a quiet night."""

    def __init__(self, ctx: d.Context):
        s = self.s = ctx.settings
        self.model = s.env("LEXICON_MODEL")
        self.timeout = s.env("LEXICON_TIMEOUT", "float", lo=1)
        self.tries = s.env("LEXICON_TRIES", "int", lo=1)
        self.wait = s.env("LEXICON_WAIT", "float", lo=0)
        self.batch = s.env("LEXICON_BATCH", "int", lo=1)
        self.min_count = s.env("LEXICON_MIN_COUNT", "int", lo=1)
        self.min_sources = s.env("LEXICON_MIN_SOURCES", "int", lo=1)
        self.term_min = s.env("LEXICON_TERM_MIN", "int", lo=1)
        self.term_max = s.env("LEXICON_TERM_MAX", "int", lo=self.term_min)
        self.max_terms = s.env("LEXICON_MAX_TERMS", "int", lo=1)
        self.contexts = s.env("LEXICON_CONTEXTS", "int", lo=1)
        self.snippet_max = s.env("LEXICON_SNIPPET_MAX", "int", lo=20)
        self.unit_max = s.env("LEXICON_UNIT_MAX", "int", lo=100)
        self.quote_max = s.env("LEXICON_QUOTE_MAX", "int", lo=20)
        self.definition_max = s.env("LEXICON_DEFINITION_MAX", "int", lo=20)
        self.aliases_max = s.env("LEXICON_ALIASES_MAX", "int", lo=0)
        self.alias_chars = s.env("LEXICON_ALIAS_CHARS", "int", lo=1)
        self.url, self.token = ctx.wuji()
        self.severities = s.get("severities", "strs")
        s.get("evidence_kinds", "strs")   # the dream checks it when it renders; read here so a quiet night can't hide a wrong one
        self.window_only = s.get("window.only", "bool")
        self.text_types = s.get("traces.text_types", "strs")
        self.issue_tag = s.get("traces.issue_tag", "str")
        self.strip = [(re.compile(x["pattern"]), x["with"]) for x in self._entries("strip", ("id", "pattern", "with"))]
        self.split = re.compile(s.get("sentence_split", "str"))
        self.rules = []
        for x in self._entries("term_rules", ("id", "enabled", "in", "skip_first_word", "pattern")):
            if x["enabled"] is True:
                self.rules.append({"id": x["id"], "in": set(x["in"]), "skip": x["skip_first_word"] is True,
                                   "pattern": self._pattern(x["pattern"], f"term_rules {x['id']}")})
            elif x["enabled"] is not False:
                raise d.SettingError(f"config.yaml term_rules {x['id']}: enabled must be true or false")
        if not self.rules:
            raise d.SettingError("config.yaml term_rules: at least one rule must be enabled")
        self.fold = s.get("case_fold", "bool")
        self.rejects = s.patterns("term_rejects")
        stop = s.yaml("stoplist.yaml")
        if not isinstance(stop, dict) or not isinstance(stop.get("words"), list) or not all(isinstance(w, str) for w in stop["words"]):
            raise d.SettingError("stoplist.yaml words: must be a list of words")
        self.stop = {w.lower() for w in stop["words"]}
        self.kinds = {k: s.get(f"kinds.{k}", "str") for k in ("defined", "undefined")}
        self.sev = {}
        for k in ("defined", "undefined"):
            self.sev[k] = s.get(f"severity.{k}", "str")
            if self.sev[k] not in self.severities:
                raise d.SettingError(f"config.yaml severity.{k}: {self.sev[k]!r} is not one of severities {self.severities}")
        self.undefined_word = s.get("undefined_word", "str")
        self.definition_rejects = s.patterns("definition_rejects")
        self.tags = {k: s.get(f"tags.{k}", "str") for k in ("issue", "repo")}
        self.evidence = {k: s.get(f"evidence.{k}", "str") for k in ("issue", "comment", "pr", "commit", "trace")}
        self.claims = {k: s.get(f"claims.{k}", "str") for k in ("defined", "undefined")}
        self.shown = {k: s.get(f"model_input.{k}", "str") for k in ("term", "snippet")}
        self.reply_list = s.get("reply.list", "str")
        self.front = {k: s.get(f"front.{k}", "str") for k in ("terms", "answered", "dropped")}
        self.story = {k: s.get(f"story.{k}", "str") for k in
                      ("heading", "no_sources", "nothing", "opening", "defined", "undefined", "cut_terms", "undated", "unanswered",
                       "unreadable_batch", "aliases_dropped", "dropped_head", "dropped_line", "reminder")}
        self.why = {k: s.get(f"story.dropped.{k}", "str") for k in DROPS}
        self.prompt = self._prompt()
        self.by = d.by_model(self.model, s.file_digest("prompt.md"))

    def _entries(self, path: str, keys: tuple) -> list[dict]:
        out = self.s.get(path, "list")
        for i, x in enumerate(out):
            for k in keys:
                if not isinstance(x, dict) or k not in x:
                    raise d.SettingError(f"config.yaml {path}[{i}].{k}: missing")
        return out

    @staticmethod
    def _pattern(p, where):
        try:
            return re.compile(p)
        except (re.error, TypeError) as e:
            raise d.SettingError(f"config.yaml {where}.pattern: not a regular expression ({e})") from None

    def _prompt(self) -> str:
        """prompt.md with the words that live in config.yaml and compose.yaml put in."""
        text = self.s.text("prompt.md")
        fill = {"undefined_word": self.undefined_word, "definition_max": str(self.definition_max),
                "aliases_max": str(self.aliases_max), "quote_max": str(self.quote_max), "reply_list": self.reply_list}
        for k, v in fill.items():
            if f"<<{k}>>" not in text:
                raise d.SettingError(f"prompt.md: the word <<{k}>> is missing")
            text = text.replace(f"<<{k}>>", v)
        if m := re.search(r"<<\w+>>", text):
            raise d.SettingError(f"prompt.md: {m.group(0)} is not a word I fill in")
        return text


# ------------------------------------------------------------------------------------------------ texts
@dataclass
class Unit:
    """One text I read for terms. `source` is the issue or PR it belongs to (None for a model call that names no
    issue), for counting different places. `eid` is the id I cite it by."""
    source: str | None
    place: str
    tag: str | None
    kind: str          # title or text
    eid: str
    text: str


class Reader:
    def __init__(self, cfg: Cfg, ctx: d.Context):
        self.c, self.frm, self.to = cfg, when(ctx.frm), when(ctx.to)
        if cfg.window_only and not (self.frm and self.to):
            raise d.SettingError("env DREAM_FROM and DREAM_TO: must be times with a zone, like 2026-12-30T00:00:00Z")
        self.units: list[Unit] = []
        self.undated = 0

    def add(self, source, place, tag, kind, eid, text, stamp=False):
        """Keep a text. `stamp` is its date when it has to be in the window (a comment, review or commit)."""
        c = self.c
        if not isinstance(text, str) or not text.strip():
            return
        if stamp is not False and c.window_only:
            t = when(stamp)
            if t is None:
                self.undated += 1
                return
            if not self.frm < t <= self.to:
                return
        text = d.CONTROL.sub(" ", text)[: c.unit_max]
        for p, w in c.strip:
            text = p.sub(w, text)
        self.units.append(Unit(source, place, tag, kind, eid, text))

    def multica(self, snapshot: d.Snapshot):
        c = self.c
        for doc in snapshot.issues():
            ident = doc.get("identifier")
            if not isinstance(ident, str) or not ident:
                continue
            src, tag = d.say(c.evidence["issue"], issue=ident), d.say(c.tags["issue"], issue=ident)
            self.add(src, src, tag, "title", src, doc.get("title"))
            self.add(src, src, tag, "text", src, doc.get("description"))
            for com in doc.get("comments") or []:
                if isinstance(com, dict) and isinstance(com.get("id"), str):
                    self.add(src, src, tag, "text", d.say(c.evidence["comment"], comment=com["id"]), com.get("content"),
                             com.get("created_at"))

    def forgejo(self, snapshot: d.Snapshot):
        c = self.c
        for doc in snapshot.pulls():
            repo, number = doc.get("repository"), doc.get("number")
            if not isinstance(repo, str) or not isinstance(number, int):
                continue
            src, tag = d.say(c.evidence["pr"], pr=f"{repo}#{number}"), d.say(c.tags["repo"], repo=repo)
            self.add(src, src, tag, "title", src, doc.get("title"))
            self.add(src, src, tag, "text", src, doc.get("body"))
            for cm in doc.get("commits") or []:
                if isinstance(cm, dict) and isinstance(cm.get("sha"), str):
                    self.add(src, src, tag, "text", d.say(c.evidence["commit"], sha=cm["sha"]), cm.get("message"), cm.get("date"))
            for r in doc.get("reviews") or []:
                if isinstance(r, dict):
                    self.add(src, src, tag, "text", src, r.get("body"), r.get("submitted_at"))
                    for rc in r.get("comments") or [] if isinstance(r.get("comments"), list) else []:
                        if isinstance(rc, dict):
                            self.add(src, src, tag, "text", src, rc.get("body"), rc.get("created_at"))
            for cm in doc.get("comments") or []:
                if isinstance(cm, dict):
                    self.add(src, src, tag, "text", src, cm.get("body"), cm.get("created_at"))

    def traces(self, snapshot: d.Snapshot):
        c = self.c
        for call in snapshot.calls():
            trace = call.get("trace_id")
            if not isinstance(trace, str) or not trace:
                continue
            issue = (call.get("tags") or {}).get(c.issue_tag)
            src = d.say(c.evidence["issue"], issue=issue) if isinstance(issue, str) and issue else None
            tag = d.say(c.tags["issue"], issue=issue) if src else None
            eid = d.say(c.evidence["trace"], trace=trace)
            for span in call.get("spans") or []:
                for node in d.walk(span.get("outputs")):
                    if node.get("type") in c.text_types:
                        self.add(src, src or eid, tag, "text", eid, node.get("text"))


# ------------------------------------------------------------------------------------------------ terms
def find_terms(cfg: Cfg, units: list[Unit]):
    """Count each term: every use, the places it was used in, and the ways it was written."""
    counts, places, surfaces = Counter(), {}, {}
    for u in units:
        taken: list[tuple[int, int]] = []
        bounds, pos = [], 0
        for sep in cfg.split.finditer(u.text):
            bounds.append((pos, sep.start()))
            pos = sep.end()
        bounds.append((pos, len(u.text)))
        for rule in cfg.rules:
            if u.kind not in rule["in"]:
                continue
            for a, b in bounds:
                start = a
                if rule["skip"] and (first := re.match(r"\W*\w+", u.text[a:b])):
                    start = a + first.end()
                for m in rule["pattern"].finditer(u.text, start, b):
                    if any(m.start() < y and x < m.end() for x, y in taken):
                        continue
                    taken.append((m.start(), m.end()))
                    term = (m.group(1) if m.re.groups else m.group(0)).strip()
                    key = term.lower() if cfg.fold else term
                    if (not cfg.term_min <= len(term) <= cfg.term_max or term.lower() in cfg.stop
                            or any(p.search(term) for p in cfg.rejects)):
                        continue
                    counts[key] += 1
                    surfaces.setdefault(key, Counter())[term] += 1
                    if u.source:
                        places.setdefault(key, set()).add(u.source)
    return counts, places, surfaces


def snippets_for(cfg: Cfg, units: list[Unit], term: str) -> list[tuple[Unit, str]]:
    """Up to LEXICON_CONTEXTS snippets of where the term was used: one per place first, then more."""
    pat = re.compile(r"(?<!\w)" + re.escape(term) + r"(?!\w)", re.I if cfg.fold else 0)
    hits = []
    for u in units:
        if m := pat.search(u.text):
            a = max(0, m.start() - cfg.snippet_max // 2)
            hits.append((u, d.clean(u.text[a: a + cfg.snippet_max], cfg.snippet_max)))
    chosen, seen = [], set()
    for u, s in hits:
        if len(chosen) < cfg.contexts and (u.source or u.eid) not in seen:
            seen.add(u.source or u.eid)
            chosen.append((u, s))
    for h in hits:
        if len(chosen) < cfg.contexts and h not in chosen:
            chosen.append(h)
    return chosen


@dataclass
class Term:
    ref: str
    term: str
    uses: int
    places: int
    snippets: list


def render(cfg: Cfg, t: Term) -> str:
    return "\n".join([d.say(cfg.shown["term"], ref=t.ref, term=t.term)] +
                     [d.say(cfg.shown["snippet"], id=u.eid, place=u.place, text=s) for u, s in t.snippets])


# --------------------------------------------------------------------------------------------- the model
def accept(cfg: Cfg, t: Term, res: dict, tally: Counter) -> tuple[d.Item | None, str | None]:
    """One answer, checked against config and the snippets I showed. Returns (item, None) or (None, why it was dropped)."""
    conf, definition = res.get("confidence"), res.get("definition")
    if isinstance(conf, bool) or not isinstance(conf, (int, float)) or not 0 <= conf <= 1:
        return None, "bad_field"
    if not isinstance(definition, str) or not definition.strip():
        return None, "bad_field"
    ids = [u.eid for u, _ in t.snippets]
    tags = list(dict.fromkeys(u.tag for u, _ in t.snippets if u.tag))
    base = {"term": t.term, "uses": t.uses, "places": t.places}
    if norm(definition).rstrip(".").casefold() == cfg.undefined_word.casefold():
        extra = {"term": t.term, "aliases": [], "definition": cfg.undefined_word, "uses": t.uses, "places": t.places}
        return d.Item(d.say(cfg.claims["undefined"], term=t.term), cfg.kinds["undefined"], cfg.by, cfg.sev["undefined"], tags,
                      list(dict.fromkeys(ids)), confidence=float(conf), extra=extra), None
    definition = norm(definition)
    if len(definition) > cfg.definition_max:
        return None, "bad_field"
    if any(p.search(definition) for p in cfg.definition_rejects):
        return None, "bad_definition"
    cited, quote, aliases = res.get("evidence"), res.get("quote"), res.get("aliases", [])
    if not (isinstance(cited, list) and cited and all(isinstance(x, str) for x in cited)):
        return None, "bad_field"
    if not (isinstance(quote, str) and quote.strip() and isinstance(aliases, list) and all(isinstance(a, str) for a in aliases)):
        return None, "bad_field"
    if not all(x in ids for x in cited):
        return None, "bad_evidence"
    shown = [norm(s) for u, s in t.snippets if u.eid in cited]
    if not any(norm(quote) in s for s in shown):
        return None, "bad_quote"
    every = " ".join(norm(s) for _, s in t.snippets).casefold()
    kept = [a for a in dict.fromkeys(norm(a) for a in aliases)
            if a and len(a) <= cfg.alias_chars and a.casefold() != t.term.casefold() and a.casefold() in every][: cfg.aliases_max]
    tally["aliases_dropped"] += len(aliases) - len(kept)
    tags = list(dict.fromkeys(u.tag for u, _ in t.snippets if u.tag and u.eid in cited))
    extra = {"term": t.term, "aliases": kept, "definition": definition, "uses": t.uses, "places": t.places,
             "quote": d.clean(quote, cfg.quote_max)}
    return d.Item(d.say(cfg.claims["defined"], term=t.term), cfg.kinds["defined"], cfg.by, cfg.sev["defined"], tags,
                  list(dict.fromkeys(cited)), confidence=float(conf), extra=extra), None


def ask(cfg: Cfg, batch: list[Term], tally: Counter, drops: Counter) -> dict:
    """Ask the model about one batch. Returns {ref: item}. wuji being down or refusing raises RuntimeError: I fail."""
    block = d.untrusted("\n\n".join(render(cfg, t) for t in batch), "snapshot")
    reply = d.ask_model(cfg.url, cfg.token, cfg.model, cfg.prompt, block, cfg.timeout, cfg.tries, cfg.wait)
    try:
        data = d.json_reply(reply)
        results = data.get(cfg.reply_list) if isinstance(data, dict) else data
        if not isinstance(results, list):
            raise ValueError("no list")
    except ValueError:
        tally["unreadable_batches"] += 1
        return {}
    by_term, got = {t.term: t for t in batch}, {}
    for res in results:
        name = res.get("term") if isinstance(res, dict) else None
        if name not in by_term:
            drops["unknown_term"] += 1
        elif name in got:
            drops["repeated_term"] += 1
        else:
            got[name] = None
            item, why = accept(cfg, by_term[name], res, tally)
            if item:
                got[name] = item
            else:
                drops[why] += 1
    tally["answered"] += len(got)
    return {n: i for n, i in got.items() if i}


def build(ctx: d.Context):
    cfg = Cfg(ctx)
    rd = Reader(cfg, ctx)
    snap = ctx.snapshot
    sources = snap.sources()
    if all(sources[k] == "missing" for k in ("mlflow", "multica", "forgejo")):
        return None
    rd.multica(snap)
    rd.forgejo(snap)
    rd.traces(snap)
    counts, places, surfaces = find_terms(cfg, rd.units)
    found = sorted((k for k in counts if counts[k] >= cfg.min_count and len(places.get(k, ())) >= cfg.min_sources),
                   key=lambda k: (-counts[k], k))
    left_out = max(0, len(found) - cfg.max_terms)
    terms = []
    for n, key in enumerate(found[: cfg.max_terms], 1):
        shown = sorted(surfaces[key].items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
        terms.append(Term(f"t{n}", shown, counts[key], len(places[key]), snippets_for(cfg, rd.units, shown)))
    items, tally, drops = [], Counter(), Counter()
    for i in range(0, len(terms), cfg.batch):
        got = ask(cfg, terms[i: i + cfg.batch], tally, drops)
        items += [got[t.term] for t in terms[i: i + cfg.batch] if t.term in got]
    front = {cfg.front["terms"]: len(terms), cfg.front["answered"]: tally["answered"], cfg.front["dropped"]: sum(drops.values())}
    dream = ctx.dream(front)
    for it in items:
        dream.add(it)
    st = cfg.story
    story = [st["heading"], ""]
    known = len({u.source for u in rd.units if u.source})
    words = {"units": len(rd.units), "places": known, "frm": ctx.frm, "to": ctx.to, "found": len(found), "asked": len(terms)}
    if not rd.units:
        story.append(d.say(st["no_sources"]))
    else:
        story.append(d.say(st["opening" if terms else "nothing"], **words))
    undefined = sum(1 for i in items if i.kind == cfg.kinds["undefined"])
    if terms:
        story += ["", d.say(st["defined"], count=len(items) - undefined), d.say(st["undefined"], count=undefined)]
    notes = []
    if left_out:
        notes.append(d.say(st["cut_terms"], max=cfg.max_terms, left_out=left_out))
    if rd.undated:
        notes.append(d.say(st["undated"], count=rd.undated))
    if terms and len(terms) - tally["answered"]:
        notes.append(d.say(st["unanswered"], count=len(terms) - tally["answered"]))
    if tally["unreadable_batches"]:
        notes.append(d.say(st["unreadable_batch"], count=tally["unreadable_batches"]))
    if tally["aliases_dropped"]:
        notes.append(d.say(st["aliases_dropped"], count=tally["aliases_dropped"]))
    story += ([""] + notes) if notes else []
    if drops:
        story += ["", d.say(st["dropped_head"], count=sum(drops.values()))]
        story += [d.say(st["dropped_line"], count=drops[k], why=cfg.why[k]) for k in DROPS if drops[k]]
    story += ["", st["reminder"]]
    return dream.render("\n".join(story))


if __name__ == "__main__":
    sys.exit(d.run("lexicon", HERE, build))
