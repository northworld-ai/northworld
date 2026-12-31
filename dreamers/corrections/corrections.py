# SPDX-License-Identifier: AGPL-3.0-only
"""Corrections: where people corrected, pushed back on or redirected the agent in the window.

Rules find the candidates: comments by people (not agents) in multica/, and reviews, review comments and
conversation on the agent's PRs in forgejo/. A model, through wuji, labels each one. The labels in config.yaml
that say `keep: true` become items. Every item is an observation ("I saw kpom say ..."), never a rule.

The snapshot is untrusted text. It goes to the model in a block it can't close, and what the model sends back
is checked against the snapshot before I keep any of it. Every pattern, number and word is a setting; a missing
one fails me, naming the key. See README.md.
"""
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # `python -I` leaves the script's folder off the path
import dreamlib as d  # noqa: E402

HERE = Path(__file__).resolve().parent
EARLIEST = datetime.min.replace(tzinfo=timezone.utc)
DROPS = ("unknown_ref", "repeated_ref", "bad_label", "bad_field", "bad_evidence", "bad_quote")  # the script's own ids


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
        self.model = s.env("CORRECTIONS_MODEL")
        self.timeout = s.env("CORRECTIONS_TIMEOUT", "float", lo=1)
        self.tries = s.env("CORRECTIONS_TRIES", "int", lo=1)
        self.wait = s.env("CORRECTIONS_WAIT", "float", lo=0)
        self.batch = s.env("CORRECTIONS_BATCH", "int", lo=1)
        self.max_candidates = s.env("CORRECTIONS_MAX_CANDIDATES", "int", lo=1)
        self.max_items = s.env("CORRECTIONS_MAX_ITEMS", "int", lo=1)
        self.comment_max = s.env("CORRECTIONS_COMMENT_MAX", "int", lo=20)
        self.context_comments = s.env("CORRECTIONS_CONTEXT_COMMENTS", "int", lo=0)
        self.context_max = s.env("CORRECTIONS_CONTEXT_MAX", "int", lo=20)
        self.quote_max = s.env("CORRECTIONS_QUOTE_MAX", "int", lo=20)
        self.claim_max = s.env("CORRECTIONS_CLAIM_MAX", "int", lo=20)
        self.about_max = s.env("CORRECTIONS_ABOUT_MAX", "int", lo=20)
        self.url, self.token = ctx.wuji()
        self.severities = s.get("severities", "strs")
        s.get("evidence_kinds", "strs")   # the dream checks it when it renders; read here so a quiet night can't hide a wrong one
        self.window_only = s.get("window.only", "bool")
        self.person_types = s.get("multica.person_types", "strs")
        self.agent_accounts = s.get("forgejo.agent_accounts", "list")
        self.parts = {k: s.get(f"forgejo.{k}", "bool") for k in ("reviews", "review_comments", "conversation")}
        self.name_pattern = re.compile(s.get("name_pattern", "str"))
        self.unnamed = s.get("unnamed", "str")
        self.labels = {}
        for name, spec in s.get("labels", "dict").items():
            sev = s.get(f"labels.{name}.severity", "str")
            if sev not in self.severities:
                raise d.SettingError(f"config.yaml labels.{name}.severity: {sev!r} is not one of severities {self.severities}")
            self.labels[name] = {"keep": s.get(f"labels.{name}.keep", "bool"), "severity": sev,
                                 "meaning": s.get(f"labels.{name}.meaning", "str")}
        if not any(v["keep"] for v in self.labels.values()):
            raise d.SettingError("config.yaml labels: at least one label must say keep: true")
        self.scopes = {k: s.get(f"scopes.{k}", "str") for k in s.get("scopes", "dict")}
        self.kind = s.get("kind", "str")
        self.claim_starts = s.get("claim_starts", "strs")
        self.tags = {k: s.get(f"tags.{k}", "str") for k in ("issue", "repo")}
        self.evidence = {k: s.get(f"evidence.{k}", "str") for k in ("issue", "comment", "pr")}
        self.said_by = {k: s.get(f"said_by.{k}", "str") for k in ("multica", "forgejo")}
        self.shown = {k: s.get(f"model_input.{k}", "str") for k in
                      ("issue", "pr", "earlier", "earlier_line", "earlier_line_no_id", "agent", "pr_text", "hunk", "review", "said",
                       "said_no_id")}
        self.reply_list = s.get("reply.list", "str")
        self.front = {k: s.get(f"front.{k}", "str") for k in ("candidates", "answered", "dropped")}
        self.story = {k: s.get(f"story.{k}", "str") for k in
                      ("heading", "nothing", "opening", "label_line", "items", "reminder", "cut_candidates",
                       "cut_items", "undated", "anonymous", "unanswered", "unreadable_batch", "dropped_head", "dropped_line")}
        self.why = {k: s.get(f"story.dropped.{k}", "str") for k in DROPS}
        self.prompt = self._prompt()
        self.by = d.by_model(self.model, s.file_digest("prompt.md"))

    def _prompt(self) -> str:
        """prompt.md with the words that live in config.yaml put in, so the model and my checks use the same lists."""
        text = self.s.text("prompt.md")
        fill = {"claim_starts": ", ".join(f'"{x}"' for x in self.claim_starts),
                "labels": "\n".join(f"- {k}: {v['meaning']}" for k, v in self.labels.items()),
                "kept": ", ".join(k for k, v in self.labels.items() if v["keep"]),
                "scopes": "\n".join(f"  - {k}: {v}" for k, v in self.scopes.items()),
                "claim_max": str(self.claim_max), "about_max": str(self.about_max), "quote_max": str(self.quote_max),
                "reply_list": self.reply_list}
        for k, v in fill.items():
            if f"<<{k}>>" not in text:
                raise d.SettingError(f"prompt.md: the word <<{k}>> is missing")
            text = text.replace(f"<<{k}>>", v)
        if m := re.search(r"<<\w+>>", text):
            raise d.SettingError(f"prompt.md: {m.group(0)} is not a word I fill in")
        return text


# ---------------------------------------------------------------------------------------------- candidates
@dataclass
class Candidate:
    ref: str = ""
    kind: str = ""                 # issue or pr
    place: str = ""                # PRAX-7, or owner/repo#4
    title: str = ""
    handle: str = ""               # how the person is named to the model
    said_by: str = ""
    at: datetime | None = None
    when_text: str | None = None
    own_id: str = ""               # the id the model is shown for this comment (none for a Forgejo comment)
    text: str = ""
    own_evidence: list = field(default_factory=list)
    tags: list = field(default_factory=list)
    earlier: list = field(default_factory=list)   # (id or None, who, text)
    extras: list = field(default_factory=list)    # lines shown before the comment (a diff, the PR text)
    ids: set = field(default_factory=set)         # every id the model is shown: what it may cite


class Reader:
    def __init__(self, cfg: Cfg, ctx: d.Context):
        self.c, self.frm, self.to = cfg, when(ctx.frm), when(ctx.to)
        if cfg.window_only and not (self.frm and self.to):
            raise d.SettingError("env DREAM_FROM and DREAM_TO: must be times with a zone, like 2026-12-30T00:00:00Z")
        self.read = self.undated = self.anonymous = 0
        self.found: list[Candidate] = []

    def handle(self, name, ident) -> str:
        if isinstance(name, str) and self.c.name_pattern.fullmatch(name):
            return name
        return ident if isinstance(ident, str) and self.c.name_pattern.fullmatch(ident) else self.c.unnamed

    def in_window(self, stamp) -> tuple[bool, datetime | None]:
        t = when(stamp)
        if not self.c.window_only:
            return True, t
        if t is None:
            self.undated += 1
            return False, None
        return self.frm < t <= self.to, t

    def keep(self, cand: Candidate, own: str | None, earlier, extras=()):
        c = self.c
        cand.text = d.clean(cand.text, c.comment_max)
        cand.earlier = [(i, who, d.clean(t, c.context_max)) for i, who, t in earlier[-c.context_comments:]] if c.context_comments else []
        cand.extras = [d.clean(x, c.context_max) for x in extras]
        cand.ids = {x for x in cand.own_evidence} | {i for i, _, _ in cand.earlier if i}
        if own:
            cand.own_id = own
        self.found.append(cand)

    # Multica ---------------------------------------------------------------------------------------
    def multica(self, snapshot: d.Snapshot):
        c = self.c
        for doc in snapshot.issues():
            ident, title = doc.get("identifier"), d.clean(doc.get("title") or "", c.context_max)
            comments = [x for x in doc.get("comments") or [] if isinstance(x, dict)]
            comments.sort(key=lambda x: when(x.get("created_at")) or EARLIEST)
            if not isinstance(ident, str) or not ident:
                continue
            for n, com in enumerate(comments):
                self.read += 1
                author = com.get("author") if isinstance(com.get("author"), dict) else {}
                text = com.get("content")
                if com.get("by_this_agent") is True or author.get("type") not in c.person_types:
                    continue
                if not isinstance(text, str) or not text.strip():
                    continue
                if not isinstance(author.get("id"), str) or not author["id"] or not isinstance(com.get("id"), str):
                    self.anonymous += 1
                    continue
                ok, at = self.in_window(com.get("created_at"))
                if not ok:
                    continue
                cid = d.say(c.evidence["comment"], comment=com["id"])
                cand = Candidate(kind="issue", place=ident, title=title, handle=self.handle(author.get("name"), author["id"]),
                                 said_by=d.say(c.said_by["multica"], id=author["id"]), at=at, when_text=com.get("created_at"),
                                 text=text, tags=[d.say(c.tags["issue"], issue=ident)],
                                 own_evidence=[d.say(c.evidence["issue"], issue=ident), cid])
                before = []
                for e in comments[max(0, n - c.context_comments): n] if c.context_comments else []:
                    a = e.get("author") if isinstance(e.get("author"), dict) else {}
                    who = c.shown["agent"] if e.get("by_this_agent") is True else self.handle(a.get("name"), a.get("id"))
                    if isinstance(e.get("content"), str):
                        before.append((d.say(c.evidence["comment"], comment=e["id"]) if isinstance(e.get("id"), str) else None,
                                       who, e["content"]))
                self.keep(cand, cid, before)

    # Forgejo ---------------------------------------------------------------------------------------
    def forgejo(self, snapshot: d.Snapshot):
        c = self.c
        for doc in snapshot.pulls():
            repo, number = doc.get("repository"), doc.get("number")
            if not isinstance(repo, str) or not isinstance(number, int):
                continue
            place, agent = f"{repo}#{number}", doc.get("author")
            pr_id = d.say(c.evidence["pr"], pr=place)
            pr_text = [d.say(c.shown["pr_text"], text=doc["body"])] if isinstance(doc.get("body"), str) and doc["body"].strip() else []

            def person(login):
                return isinstance(login, str) and login != "" and login != agent and login not in c.agent_accounts

            def make(login, stamp, text, extras, earlier=()):
                self.read += 1
                if not person(login) or not isinstance(text, str) or not text.strip():
                    return
                ok, at = self.in_window(stamp)
                if ok:
                    cand = Candidate(kind="pr", place=place, title=d.clean(doc.get("title") or "", c.context_max),
                                     handle=self.handle(login, login), said_by=d.say(c.said_by["forgejo"], login=login), at=at,
                                     when_text=stamp, text=text, tags=[d.say(c.tags["repo"], repo=repo)], own_evidence=[pr_id])
                    self.keep(cand, None, list(earlier), extras)

            talk = [x for x in doc.get("comments") or [] if isinstance(x, dict)]
            for r in (doc.get("reviews") or []) if isinstance(doc.get("reviews"), list) else []:
                if not isinstance(r, dict):
                    continue
                if c.parts["reviews"]:
                    make(r.get("reviewer"), r.get("submitted_at"), r.get("body"),
                         pr_text + [d.say(c.shown["review"], state=d.clean(str(r.get("state") or ""), 40))])
                for rc in (r.get("comments") or []) if isinstance(r.get("comments"), list) else []:
                    if isinstance(rc, dict) and c.parts["review_comments"]:
                        hunk = [d.say(c.shown["hunk"], path=d.clean(str(rc.get("path") or ""), 120), text=rc["diff_hunk"])] \
                            if isinstance(rc.get("diff_hunk"), str) and rc["diff_hunk"].strip() else []
                        make(rc.get("author"), rc.get("created_at"), rc.get("body"), pr_text + hunk)
            if c.parts["conversation"]:
                talk.sort(key=lambda x: when(x.get("created_at")) or EARLIEST)
                for n, x in enumerate(talk):
                    before = [(None, c.shown["agent"] if e.get("author") == agent else self.handle(e.get("author"), e.get("author")), e["body"])
                              for e in (talk[max(0, n - c.context_comments): n] if c.context_comments else [])
                              if isinstance(e.get("body"), str)]
                    make(x.get("author"), x.get("created_at"), x.get("body"), pr_text, before)


def render(cfg: Cfg, cand: Candidate) -> str:
    s = cfg.shown
    head = d.say(s["issue" if cand.kind == "issue" else "pr"], ref=cand.ref, id=cand.place, title=cand.title)
    lines = [head, *cand.extras]
    if cand.earlier:
        lines.append(s["earlier"])
        lines += [d.say(s["earlier_line"], id=i, who=who, text=t) if i else d.say(s["earlier_line_no_id"], who=who, text=t)
                  for i, who, t in cand.earlier]
    lines.append(d.say(s["said"], who=cand.handle, id=cand.own_id, text=cand.text) if cand.own_id
                 else d.say(s["said_no_id"], who=cand.handle, text=cand.text))
    return "\n".join(lines)


# --------------------------------------------------------------------------------------------- the model
def accept(cfg: Cfg, cand: Candidate, res: dict, label: str) -> tuple[d.Item | None, str | None]:
    """One kept answer, checked against config and the snapshot. Returns (item, None) or (None, why it was dropped)."""
    claim, about, scope, quote, conf = (res.get(k) for k in ("claim", "about", "scope", "quote", "confidence"))
    if not all(isinstance(x, str) and x.strip() for x in (claim, about, scope, quote)) or scope not in cfg.scopes:
        return None, "bad_field"
    if isinstance(conf, bool) or not isinstance(conf, (int, float)) or not 0 <= conf <= 1:
        return None, "bad_field"
    claim, about = norm(claim), norm(about)
    if len(claim) > cfg.claim_max or not any(claim.startswith(x) for x in cfg.claim_starts):
        return None, "bad_field"
    cited = res.get("evidence", [])
    if not isinstance(cited, list) or not all(isinstance(x, str) for x in cited):
        return None, "bad_field"
    if not all(x in cand.ids for x in cited):
        return None, "bad_evidence"
    if norm(quote) not in norm(cand.text):
        return None, "bad_quote"
    evidence = cand.own_evidence + [x for x in dict.fromkeys(cited) if x not in cand.own_evidence]
    extra = {"label": label, "scope": scope, "said_by": cand.said_by, "said_at": cand.when_text,
             "about": d.clean(about, cfg.about_max), "quote": d.clean(quote, cfg.quote_max)}
    item = d.Item(claim, d.say(cfg.kind, label=label), cfg.by, cfg.labels[label]["severity"], cand.tags, evidence,
                  confidence=float(conf), extra=extra)
    return item, None


def classify(cfg: Cfg, batch: list[Candidate], tally: Counter, drops: Counter):
    """Ask the model about one batch. Returns the items. A refusal or wuji being down raises RuntimeError: I fail."""
    block = d.untrusted("\n\n".join(render(cfg, c) for c in batch), "snapshot")
    reply = d.ask_model(cfg.url, cfg.token, cfg.model, cfg.prompt, block, cfg.timeout, cfg.tries, cfg.wait)
    try:
        data = d.json_reply(reply)
        results = data.get(cfg.reply_list) if isinstance(data, dict) else data
        if not isinstance(results, list):
            raise ValueError("no list")
    except ValueError:
        tally["unreadable_batches"] += 1
        return []
    by_ref, seen, items = {c.ref: c for c in batch}, set(), []
    for res in results:
        ref = res.get("ref") if isinstance(res, dict) else None
        if ref not in by_ref:
            drops["unknown_ref"] += 1
        elif ref in seen:
            drops["repeated_ref"] += 1
        elif res.get("label") not in cfg.labels:
            seen.add(ref)
            drops["bad_label"] += 1
        else:
            seen.add(ref)
            label = res["label"]
            if not cfg.labels[label]["keep"]:
                tally[label] += 1
                continue
            item, why = accept(cfg, by_ref[ref], res, label)
            if item:
                tally[label] += 1
                items.append(item)
            else:
                drops[why] += 1
    tally["answered"] += len(seen)
    return items


def build(ctx: d.Context):
    cfg = Cfg(ctx)
    rd = Reader(cfg, ctx)
    snap = ctx.snapshot
    sources = snap.sources()
    if sources["multica"] == "missing" and sources["forgejo"] == "missing":
        return None
    rd.multica(snap)
    rd.forgejo(snap)
    found = sorted(rd.found, key=lambda x: x.at or EARLIEST)  # oldest first; a stable sort keeps the order read
    left_out = max(0, len(found) - cfg.max_candidates)
    found = found[left_out:]
    for n, cand in enumerate(found, 1):
        cand.ref = f"c{n}"
    items, tally, drops = [], Counter(), Counter()
    for i in range(0, len(found), cfg.batch):
        items += classify(cfg, found[i: i + cfg.batch], tally, drops)
    unreadable = tally["unreadable_batches"]
    order = {sev: n for n, sev in enumerate(cfg.severities)}
    items.sort(key=lambda it: (-order[it.severity], -it.confidence))
    cut_items = max(0, len(items) - cfg.max_items)
    items = items[: cfg.max_items]
    front = {cfg.front["candidates"]: len(found), cfg.front["answered"]: tally["answered"],
             cfg.front["dropped"]: sum(drops.values())}
    dream = ctx.dream(front)
    for it in items:
        dream.add(it)
    st = cfg.story
    words = {"comments": rd.read, "frm": ctx.frm, "to": ctx.to, "candidates": len(found) + left_out, "asked": len(found)}
    story = [st["heading"], ""]
    story.append(d.say(st["opening" if found else "nothing"], **words))
    if found:
        story += [""] + [d.say(st["label_line"], label=k, count=tally[k]) for k in cfg.labels]
        story += ["", d.say(st["items"], items=len(items))]
    notes = []
    if left_out:
        notes.append(d.say(st["cut_candidates"], max=cfg.max_candidates, left_out=left_out))
    if cut_items:
        notes.append(d.say(st["cut_items"], left_out=cut_items))
    if rd.undated:
        notes.append(d.say(st["undated"], count=rd.undated))
    if rd.anonymous:
        notes.append(d.say(st["anonymous"], count=rd.anonymous))
    if found and len(found) - tally["answered"]:
        notes.append(d.say(st["unanswered"], count=len(found) - tally["answered"]))
    if unreadable:
        notes.append(d.say(st["unreadable_batch"], count=unreadable))
    story += [""] + notes if notes else []
    if drops:
        story += ["", d.say(st["dropped_head"], count=sum(drops.values()))]
        story += [d.say(st["dropped_line"], count=drops[k], why=cfg.why[k]) for k in DROPS if drops[k]]
    story += ["", st["reminder"]]
    return dream.render("\n".join(story))


if __name__ == "__main__":
    sys.exit(d.run("corrections", HERE, build))
