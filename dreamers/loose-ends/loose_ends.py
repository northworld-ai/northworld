# SPDX-License-Identifier: AGPL-3.0-only
"""Loose Ends: what the agent left open or promised at the end of the window.

Rules find the hard signals: PRs still open, issues still in progress, mentions and reviews with no answer,
TODO markers in commit messages. They read multica/ and forgejo/ and never use the network. A model finds
the soft promises ("I'll follow up") in the agent's own words, when LOOSE_ENDS_SOFT_PROMISES is on.

Every pattern, severity and word comes from config.yaml, prompt.md and the compose environment; a missing
one fails me, naming the key. See README.md.
"""
import json
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # `python -I` leaves the script's folder off the path
import dreamlib as d  # noqa: E402

HERE = Path(__file__).resolve().parent
DROP_KEYS = ("not_an_item", "kind", "severity", "confidence", "evidence", "quote", "claim", "too_many")  # the reasons in the code


def when(s) -> datetime | None:
    """A snapshot's timestamp, or None when it isn't one (or has no zone)."""
    if not isinstance(s, str):
        return None
    try:
        t = datetime.fromisoformat(s)
    except ValueError:
        return None
    return t if t.tzinfo else None


def regex(path: str, text: str) -> re.Pattern:
    """A pattern from config.yaml, compiled. A bad one is a SettingError naming it."""
    try:
        return re.compile(text)
    except re.error as e:
        raise d.SettingError(f"config.yaml {path}: not a regular expression ({e})") from None


class Cfg:
    """Every setting I use, read once up front, so a missing one fails me even on a quiet night."""

    def __init__(self, s: d.Settings):
        self.s = s
        env = s.env
        self.model = env("LOOSE_ENDS_MODEL")
        self.soft_on = env("LOOSE_ENDS_SOFT_PROMISES", "bool")
        self.fail_on_model = env("LOOSE_ENDS_FAIL_ON_MODEL", "bool")
        self.quote_max = env("LOOSE_ENDS_QUOTE_MAX", "int", lo=20)
        self.max_items = env("LOOSE_ENDS_MAX_ITEMS", "int", lo=1)
        self.max_promises = env("LOOSE_ENDS_MAX_PROMISES", "int", lo=1)
        self.input_chars = env("LOOSE_ENDS_INPUT_KB", "int", lo=1) * 1024
        self.piece_max = env("LOOSE_ENDS_PIECE_MAX", "int", lo=50)
        self.claim_max = env("LOOSE_ENDS_CLAIM_MAX", "int", lo=40)
        self.timeout = env("LOOSE_ENDS_MODEL_TIMEOUT", "float", lo=1)
        self.tries = env("LOOSE_ENDS_MODEL_TRIES", "int", lo=1)
        self.wait = env("LOOSE_ENDS_MODEL_WAIT", "float", lo=0)
        self.severities = s.get("severities", "strs")
        self.id_ok = regex("id_pattern", s.get("id_pattern", "str"))
        self.quote_fix = [(regex(f"quote_rewrites[{i}].pattern", e["pattern"]), e["with"]) for i, e in enumerate(s.get("quote_rewrites", "list"))
                          if isinstance(e, dict) and isinstance(e.get("pattern"), str) and isinstance(e.get("with"), str)]
        if len(self.quote_fix) != len(s.get("quote_rewrites", "list")):
            raise d.SettingError("config.yaml quote_rewrites: each entry needs a pattern and a with")
        self.tag_issue, self.tag_repo = s.get("tags.issue", "str"), s.get("tags.repo", "str")
        self.state_open = s.get("state_open", "str")
        self.claims = {k: s.get(f"claims.{k}", "str") for k in
                       ("open_pr", "open_issue", "unanswered_mention", "unanswered_review", "marker_in_commit")}
        self.story = {k: s.get(f"story.{k}", "str") for k in
                      ("heading", "nothing", "opening", "line", "cut", "soft_off", "soft_none", "soft_read",
                       "soft_left_out", "soft_dropped", "soft_failed", "no_agent_id", "unusable", "no_times")}
        self.titles = s.get("story.titles", "dict")
        # the soft part
        self.prompt, self.prompt_digest = s.text("prompt.md"), s.file_digest("prompt.md")
        self.by_model = d.by_model(self.model, self.prompt_digest)
        self.kinds = s.get("soft.kinds", "strs")
        self.reply_key = s.get("soft.reply_key", "str")
        self.text_blocks = s.get("soft.text_blocks", "strs")
        self.issue_tag = s.get("issue_tag", "str")
        self.soft_state = {k: s.get(f"soft.state.{k}", "str") for k in ("key", "ok", "skipped", "failed")}
        self.soft_waiting = s.get("soft.waiting_on", "str")
        self.sources = {k: s.get(f"soft.sources.{k}", "bool") for k in ("multica_comments", "pr_texts", "final_messages")}
        self.claim_match = s.patterns("soft.claim_must_match")
        self.claim_refuse = s.patterns("soft.claim_must_not_match")
        self.piece_line = s.get("soft.piece_line", "str")
        self.input_header = s.get("soft.input_header", "str")
        self.drop_words = {k: s.get(f"soft.drop_reasons.{k}", "str") for k in DROP_KEYS}
        self.harnesses = s.yaml("harnesses.yaml")
        # the rule groups
        self.groups = {}
        for g in ("open_pr", "open_issue", "unanswered_mention", "unanswered_review", "marker_in_commit"):
            enabled = s.get(f"rules.{g}.enabled", "bool")
            self.groups[g] = enabled
            if enabled:  # a switched-off group needs none of its other settings
                self._read(g)

    def severity(self, v, where):
        if v not in self.severities:
            raise d.SettingError(f"config.yaml {where}: {v!r} is not one of severities {self.severities}")
        return v

    def _read(self, g):
        s, p = self.s, f"rules.{g}"
        base = {"id": s.get(f"{p}.id", "str"), "kind": s.get(f"{p}.kind", "str")}
        if g == "open_issue":
            self.open_issue = {**base, "assigned_why": s.get(f"{p}.assigned_why", "str"), "statuses": {}}
            for i, e in enumerate(s.get(f"{p}.statuses", "list")):
                where = f"{p}.statuses[{i}]"
                if not isinstance(e, dict) or not all(isinstance(e.get(k), str) and e[k] for k in ("status", "severity", "waiting_on")):
                    raise d.SettingError(f"config.yaml {where}: needs status, severity and waiting_on")
                self.open_issue["statuses"][e["status"]] = (self.severity(e["severity"], f"{where}.severity"), e["waiting_on"])
            return
        base["severity"] = self.severity(s.get(f"{p}.severity", "str"), f"{p}.severity")
        if g == "open_pr":
            self.open_pr = {**base, "states": s.get(f"{p}.open_states", "strs"),
                            "feedback": s.get(f"{p}.waiting_on_feedback", "str"), "otherwise": s.get(f"{p}.waiting_on_otherwise", "str")}
        elif g == "unanswered_mention":
            pattern = s.get(f"{p}.mention_pattern", "str")
            if "{agent_id}" not in pattern:
                raise d.SettingError(f"config.yaml {p}.mention_pattern: must hold {{agent_id}}")
            regex(f"{p}.mention_pattern", pattern.replace("{agent_id}", "x"))
            self.mention = {**base, "pattern": pattern, "waiting_on": s.get(f"{p}.waiting_on", "str")}
        elif g == "unanswered_review":
            self.review = {**base, "pr_states": s.get(f"{p}.pr_states", "strs"), "review_states": s.get(f"{p}.review_states", "strs"),
                           "conversation": s.get(f"{p}.conversation", "bool"), "waiting_on": s.get(f"{p}.waiting_on", "str")}
        else:
            self.marker = {**base, "patterns": s.patterns(f"{p}.markers"), "waiting_on": s.get(f"{p}.waiting_on", "str")}


def quoted(cfg: Cfg, text: str) -> str:
    """Text from the snapshot as a quote: one line, rewritten by quote_rewrites, cut to LOOSE_ENDS_QUOTE_MAX."""
    for p, w in cfg.quote_fix:
        text = p.sub(w, text)
    return d.clean(text, cfg.quote_max)


class Window:
    def __init__(self, frm: str, to: str):
        self.frm, self.to = when(frm), when(to)
        for name, v, label in (("DREAM_FROM", self.frm, frm), ("DREAM_TO", self.to, to)):
            if v is None:
                raise d.SettingError(f"env {name}: {label!r} is not a timestamp with a zone")
        self.unreadable = 0

    def has(self, s) -> bool:
        """Whether a timestamp is inside the window (after its start, up to its end). One I can't read counts as outside."""
        t = when(s)
        if t is None:
            self.unreadable += 1
            return False
        return self.frm < t <= self.to


def multica_agent(snapshot: d.Snapshot) -> str | None:
    """My Multica agent id, which multica/index.json holds as `multica_agent`."""
    try:
        data = json.loads((snapshot.path / "multica" / "index.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    me = data.get("multica_agent") if isinstance(data, dict) else None
    return me if isinstance(me, str) and me else None


class Finder:
    """Finds the hard signals. Everything it writes is an item with `by: rule:<id>`."""

    def __init__(self, cfg: Cfg, win: Window, snapshot: d.Snapshot):
        self.c, self.w, self.snap = cfg, win, snapshot
        self.found: list[tuple[str, d.Item]] = []   # (the group the story counts it under, the item)
        self.unusable = 0
        self.no_agent_id = False

    def ident(self, v) -> str | None:
        if isinstance(v, str) and self.c.id_ok.fullmatch(v):
            return v
        self.unusable += 1
        return None

    def quote(self, text) -> str | None:
        return quoted(self.c, text) if isinstance(text, str) and text.strip() else None

    def add(self, group, rule_id, spec, claim, tags, evidence, since, waiting_on, quote):
        item = d.Item(claim, spec["kind"], d.by_rule(rule_id), spec["severity"], tags, evidence,
                      extra={"state": self.c.state_open, "since": since, "waiting_on": waiting_on, "quote": quote})
        if quote is None:
            del item.extra["quote"]
        self.found.append((group, item))

    # ---- Multica
    def issues(self):
        c = self.c
        me = multica_agent(self.snap) if c.groups["unanswered_mention"] else None
        if c.groups["unanswered_mention"] and self.snap.sources()["multica"] == "ok" and me is None:
            self.no_agent_id = True
        mention = re.compile(c.mention["pattern"].replace("{agent_id}", re.escape(me))) if me and c.groups["unanswered_mention"] else None
        for doc in self.snap.issues():
            ident = self.ident(doc.get("identifier"))
            if ident is None:
                continue
            tags = [d.say(c.tag_issue, issue=ident)]
            if c.groups["open_issue"]:
                o = c.open_issue
                why = doc.get("why") if isinstance(doc.get("why"), list) else []
                status = doc.get("status")
                if o["assigned_why"] in why and isinstance(status, str) and status in o["statuses"]:
                    sev, waiting = o["statuses"][status]
                    self.add(o["id"], f"{o['id']}/{status}", {"kind": o["kind"], "severity": sev},
                             d.say(c.claims["open_issue"], issue=ident, status=status),
                             tags, [f"issue:{ident}"], doc.get("created_at"), waiting, self.quote(doc.get("title")))
            if mention:
                self.mentions(doc, ident, tags, mention)

    def mentions(self, doc, ident, tags, mention):
        m = self.c.mention
        comments = [x for x in doc.get("comments") or [] if isinstance(x, dict)]
        mine = [when(x.get("created_at")) for x in comments if x.get("by_this_agent") is True]
        mine = [t for t in mine if t]
        for x in comments:
            at, text = when(x.get("created_at")), x.get("content")
            if x.get("by_this_agent") is True or not isinstance(text, str) or not mention.search(text) or not self.w.has(x.get("created_at")):
                continue
            if any(t > at for t in mine):
                continue
            cid = self.ident(x.get("id"))
            if cid is None:
                continue
            self.add("unanswered-mention", m["id"], m, d.say(self.c.claims["unanswered_mention"], issue=ident), tags,
                     [f"issue:{ident}", f"comment:{cid}"], x.get("created_at"), m["waiting_on"], self.quote(text))

    # ---- Forgejo
    def pulls(self):
        c = self.c
        for pr in self.snap.pulls():
            repo, number = pr.get("repository"), pr.get("number")
            where = f"{repo}#{number}"
            if self.ident(where) is None or not isinstance(number, int) or self.ident(repo) is None:
                continue
            author = pr.get("author")
            tags = [d.say(c.tag_repo, repo=repo)]
            feedback = self.feedback(pr, author) if c.groups["unanswered_review"] and pr.get("state") in c.review["pr_states"] else []
            for at, who, text in feedback:
                r = c.review
                self.add("unanswered-review", r["id"], r, d.say(c.claims["unanswered_review"], pr=where), tags, [f"pr:{where}"],
                         at, r["waiting_on"], self.quote(text))
            if c.groups["open_pr"] and pr.get("state") in c.open_pr["states"]:
                o = c.open_pr
                self.add("open-pr", o["id"], o, d.say(c.claims["open_pr"], pr=where), tags, [f"pr:{where}"], pr.get("created_at"),
                         o["feedback"] if feedback else o["otherwise"], self.quote(pr.get("title")))
            if c.groups["marker_in_commit"]:
                self.markers(pr, where, author, tags)

    def mine(self, who, author) -> bool:
        return isinstance(who, str) and who == author

    def feedback(self, pr, author):
        """Feedback from somebody else in the window, with nothing from me after it: (time, who, text)."""
        r = self.c.review
        asked, replies = [], []   # what others said, and when I answered
        for rv in pr.get("reviews") or []:
            if not isinstance(rv, dict):
                continue
            if self.mine(rv.get("reviewer"), author):
                replies.append(rv.get("submitted_at"))
            elif rv.get("state") in r["review_states"] and self.w.has(rv.get("submitted_at")):
                first = next((x.get("body") for x in rv.get("comments") or [] if isinstance(x, dict) and x.get("body")), None)
                asked.append((rv.get("submitted_at"), rv.get("reviewer"), rv.get("body") or first))
            for x in rv.get("comments") or []:
                if isinstance(x, dict) and self.mine(x.get("author"), author):
                    replies.append(x.get("created_at"))
        for x in pr.get("comments") or []:
            if not isinstance(x, dict):
                continue
            if self.mine(x.get("author"), author):
                replies.append(x.get("created_at"))
            elif r["conversation"] and self.w.has(x.get("created_at")):
                asked.append((x.get("created_at"), x.get("author"), x.get("body")))
        for cm in pr.get("commits") or []:
            if isinstance(cm, dict) and (cm.get("author") in (author, None)):
                replies.append(cm.get("date"))
        mine = [t for t in map(when, replies) if t]
        return [(at, who, text) for at, who, text in asked if not any(t > when(at) for t in mine)]

    def markers(self, pr, where, author, tags):
        m = self.c.marker
        for cm in pr.get("commits") or []:
            msg = cm.get("message") if isinstance(cm, dict) else None
            if not isinstance(msg, str) or cm.get("author") not in (author, None) or not self.w.has(cm.get("date")):
                continue
            hit = next(((p.search(line), line) for p in m["patterns"] for line in msg.splitlines() if p.search(line)), None)
            sha = self.ident(cm.get("sha")) if hit else None
            if hit and sha:
                word = d.clean(hit[0].group(0), self.c.quote_max)
                self.add("marker-in-commit", m["id"], m, d.say(self.c.claims["marker_in_commit"], marker=word, pr=where), tags,
                         [f"commit:{sha}", f"pr:{where}"], cm.get("date"), m["waiting_on"], self.quote(hit[1]))


# ------------------------------------------------------------------------------------------ soft promises
@dataclass
class Piece:
    id: str          # the evidence id the model cites: comment:<id>, pr:<repo#n>, trace:<id>
    at: str          # when it was written, as the snapshot spells it
    text: str        # what was written, one line, cut to LOOSE_ENDS_PIECE_MAX
    tags: list = field(default_factory=list)


def has_tool_call(call: dict, harnesses: dict) -> bool:
    """Whether a model call's response holds a tool call (any harness spelling in harnesses.yaml)."""
    for span in call.get("spans") or []:
        for x in d.walk(span.get("outputs")):
            for h in harnesses["harnesses"]:
                spec = h["call"]
                if all(_dig(x, k) == v for k, v in spec["where"].items()) and isinstance(_dig(x, spec["id"]), str):
                    return True
    return False


def _dig(x, dotted):
    for part in dotted.split("."):
        if not isinstance(x, dict):
            return None
        x = x.get(part)
    return x


def pieces(cfg: Cfg, win: Window, snapshot: d.Snapshot, finder: Finder) -> list[Piece]:
    """My own words in the window, oldest first."""
    out = []

    def add(pid, at, text, tags):
        pid = finder.ident(pid)
        if pid and isinstance(text, str) and text.strip():
            out.append(Piece(pid, at, d.clean(text, cfg.piece_max), tags))

    if cfg.sources["multica_comments"]:
        for doc in snapshot.issues():
            ident = doc.get("identifier")
            tags = [d.say(cfg.tag_issue, issue=ident)] if isinstance(ident, str) and cfg.id_ok.fullmatch(ident) else []
            for x in doc.get("comments") or []:
                if isinstance(x, dict) and x.get("by_this_agent") is True and win.has(x.get("created_at")):
                    cid = x.get("id")
                    add(f"comment:{cid}" if isinstance(cid, str) else None, x.get("created_at"), x.get("content"), tags)
    if cfg.sources["pr_texts"]:
        for pr in snapshot.pulls():
            repo, number, author = pr.get("repository"), pr.get("number"), pr.get("author")
            if not isinstance(repo, str) or not isinstance(number, int):
                continue
            tags, pid = ([d.say(cfg.tag_repo, repo=repo)] if cfg.id_ok.fullmatch(repo) else []), f"pr:{repo}#{number}"
            if win.has(pr.get("created_at")):
                add(pid, pr.get("created_at"), pr.get("body"), tags)
            for x in pr.get("comments") or []:
                if isinstance(x, dict) and author and x.get("author") == author and win.has(x.get("created_at")):
                    add(pid, x.get("created_at"), x.get("body"), tags)
    if cfg.sources["final_messages"]:
        for call in snapshot.calls():
            if has_tool_call(call, cfg.harnesses) or not win.has(call.get("request_time")):
                continue
            issue = (call.get("tags") or {}).get(cfg.issue_tag)
            tags = [d.say(cfg.tag_issue, issue=issue)] if isinstance(issue, str) and cfg.id_ok.fullmatch(issue) else []
            for span in call.get("spans") or []:
                said = [x.get("text") for x in d.walk(span.get("outputs")) if x.get("type") in cfg.text_blocks and isinstance(x.get("text"), str)]
                tid = call.get("trace_id")
                add(f"trace:{tid}" if isinstance(tid, str) else None, call.get("request_time"), " ".join(said), tags)
    return sorted(out, key=lambda p: when(p.at))


def shown(cfg: Cfg, ps: list[Piece]) -> tuple[list[Piece], int]:
    """The newest pieces that fit LOOSE_ENDS_INPUT_KB, and how many older ones were left out."""
    kept, used = [], 0
    for p in reversed(ps):
        line = d.say(cfg.piece_line, id=p.id, at=p.at, text=p.text)
        if used + len(line) + 1 > cfg.input_chars and kept:
            break
        used += len(line) + 1
        kept.append(p)
    kept.reverse()
    return kept, len(ps) - len(kept)


def norm(text: str) -> str:
    return " ".join(text.split()).casefold()


def check(cfg: Cfg, raw, by_id: dict[str, list[Piece]]) -> d.Item | str:
    """One item from the model, checked against my settings and the pieces I showed it. A string back is
    the reason it was dropped (a key of drop_reasons)."""
    if not isinstance(raw, dict):
        return "not_an_item"
    kind, sev, conf, ev, quote, claim = (raw.get(k) for k in ("kind", "severity", "confidence", "evidence", "quote", "claim"))
    if kind not in cfg.kinds:
        return "kind"
    if sev not in cfg.severities:
        return "severity"
    if isinstance(conf, bool) or not isinstance(conf, (int, float)) or not 0 <= conf <= 1:
        return "confidence"
    if not isinstance(ev, list) or not ev or not all(isinstance(e, str) and e in by_id for e in ev):
        return "evidence"
    cited = [p for e in dict.fromkeys(ev) for p in by_id[e]]
    if not isinstance(quote, str) or not quote.strip() or norm(quote) not in " ".join(norm(p.text) for p in cited):
        return "quote"
    if (not isinstance(claim, str) or not claim.strip() or "\n" in claim or len(claim) > cfg.claim_max
            or not all(p.search(claim) for p in cfg.claim_match) or any(p.search(claim) for p in cfg.claim_refuse)):
        return "claim"
    tags = list(dict.fromkeys(t for p in cited for t in p.tags))
    since = min(cited, key=lambda p: when(p.at)).at
    return d.Item(claim.strip(), f"loose-ends/{kind}", cfg.by_model, sev, tags, list(dict.fromkeys(ev)), float(conf),
                  {"state": cfg.state_open, "since": since, "waiting_on": cfg.soft_waiting, "quote": quoted(cfg, quote)})


def soft(ctx: d.Context, cfg: Cfg, ps: list[Piece], url: str, token: str):
    """Ask the model for the promises in `ps`. Returns (items, how many pieces I showed, dropped counts)."""
    kept, _ = shown(cfg, ps)
    lines = "\n".join(d.say(cfg.piece_line, id=p.id, at=p.at, text=p.text) for p in kept)
    header = d.say(cfg.input_header, agent=ctx.agent, frm=ctx.frm, to=ctx.to, kinds=", ".join(cfg.kinds),
                   severities=", ".join(cfg.severities))
    reply = d.ask_model(url, token, cfg.model, cfg.prompt, header + "\n" + d.untrusted(lines, "snapshot"), cfg.timeout, cfg.tries, cfg.wait)
    data = d.json_reply(reply)
    data = data.get(cfg.reply_key) if isinstance(data, dict) else data
    if not isinstance(data, list):
        raise ValueError(f"the model's reply holds no list under {cfg.reply_key!r}")
    by_id: dict[str, list[Piece]] = {}
    for p in kept:
        by_id.setdefault(p.id, []).append(p)
    items, dropped = [], Counter()
    for raw in data:
        got = check(cfg, raw, by_id)
        if isinstance(got, str):
            dropped[got] += 1
        elif len(items) >= cfg.max_promises:
            dropped["too_many"] += 1
        else:
            items.append(got)
    return items, len(kept), dropped


def build(ctx: d.Context):
    cfg = Cfg(ctx.settings)
    win = Window(ctx.frm, ctx.to)
    url = token = ""
    if cfg.soft_on:
        url, token = ctx.wuji()   # fail now, not only on a night when there is something to read
    sources = ctx.snapshot.sources()
    if not any(sources[k] == "ok" for k in ("mlflow", "multica", "forgejo")):
        return None
    finder = Finder(cfg, win, ctx.snapshot)
    finder.issues()
    finder.pulls()
    found = finder.found
    # the soft part
    state, kept_pieces, left_out_pieces, dropped, ps = "skipped", 0, 0, Counter(), []
    if cfg.soft_on:
        ps = pieces(cfg, win, ctx.snapshot, finder)
        state = "ok"
        if ps:
            try:
                items, kept_pieces, dropped = soft(ctx, cfg, ps, url, token)
                left_out_pieces = len(ps) - kept_pieces
                found += [(i.kind.split("/", 1)[1], i) for i in items]
            except (RuntimeError, ValueError) as e:
                if cfg.fail_on_model:
                    raise
                print(f"loose-ends: the model part failed: {e}", file=sys.stderr)
                state = "failed"
    order = {sev: n for n, sev in enumerate(cfg.severities)}
    found.sort(key=lambda g: -order[g[1].severity])  # the most serious first; a stable sort keeps the order I found them in
    kept, left_out = found[: cfg.max_items], max(0, len(found) - cfg.max_items)
    front = {cfg.soft_state["key"]: cfg.soft_state[state]}
    dream = ctx.dream(front)
    for _, item in kept:
        dream.add(item)
    # the story
    st = cfg.story
    words = {"issues": len(list(ctx.snapshot.issue_index())), "pulls": len(ctx.snapshot.pull_index()), "pieces": len(ps),
             "frm": ctx.frm, "to": ctx.to, "count": len(found)}
    story = [st["heading"], ""]
    counts = Counter(g for g, _ in kept)
    if not found:
        story.append(d.say(st["nothing"], **words))
    else:
        story += [d.say(st["opening"], **words), ""]
        story += [d.say(st["line"], count=n, title=cfg.titles.get(g, g)) for g, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]
        if left_out:
            story += ["", d.say(st["cut"], left_out=left_out)]
    story.append("")
    if not cfg.soft_on:
        story.append(st["soft_off"])
    elif state == "failed":
        story.append(st["soft_failed"])
    elif not ps:
        story.append(st["soft_none"])
    else:
        story.append(d.say(st["soft_read"], pieces=kept_pieces, count=sum(1 for _, i in kept if i.by == cfg.by_model)))
        if left_out_pieces:
            story.append(d.say(st["soft_left_out"], count=left_out_pieces))
        if dropped:
            story.append("")
            story += [d.say(st["soft_dropped"], count=dropped[k], reason=cfg.drop_words[k]) for k in DROP_KEYS if dropped[k]]
            story.append("")
    if finder.no_agent_id:
        story.append(st["no_agent_id"])
    if finder.unusable:
        story.append(d.say(st["unusable"], count=finder.unusable))
    if win.unreadable:
        story.append(d.say(st["no_times"], count=win.unreadable))
    return dream.render("\n".join(story))


if __name__ == "__main__":
    sys.exit(d.run("loose-ends", HERE, build))
