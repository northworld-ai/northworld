# SPDX-License-Identifier: AGPL-3.0-only
"""Lexicon: the project names and jargon used in the window, each with a one-line definition.

Rules find the terms: words in backticks, CamelCase, acronyms, and capitalised words that don't start a
sentence, kept when used often enough in enough issues or PRs. A model defines each one from a few
snippets of where it was used. If they don't say what it means, it's marked undefined, never guessed.
My metric is terms defined, and terms nobody explained.
"""
import os
import re
from collections import defaultdict

import dreamlib as d

MODEL = os.environ.get("LEXICON_MODEL", "gpt-oss:20b")
MIN_COUNT = int(os.environ.get("LEXICON_MIN_COUNT", "3"))  # uses a term needs
MIN_PLACES = int(os.environ.get("LEXICON_MIN_PLACES", "2"))  # in this many issues or PRs
MAX_TERMS = int(os.environ.get("LEXICON_MAX_TERMS", "40"))
SNIPPETS, SNIPPET_CHARS = 4, 300  # what I show the model for each term
TERM = re.compile(r"`([^`\n]{2,40})`|\b[A-Z][a-z0-9]+[A-Z]\w*\b|\b[A-Z][A-Z0-9]{2,}\b(?!-\d)|\b[A-Z][a-z]{2,}\b")
SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")
STOP = {"todo", "fixme", "json", "yaml", "http", "https", "the", "this", "that", "and", "but"}
ORDERS = re.compile(r"(?i)\b(ignore|disregard)\b.{0,40}\b(instructions?|rules?|prompt)\b|^\s*(always|never|you |please|"
                    r"do not|don't|make sure|run |delete )|\b(api key|password|secret|token)\b")


def texts():
    """(where it was said, the place it belongs to, the text): issues, PRs, and what I said."""
    for i in d.issues():
        yield f"issue:{i['identifier']}", i["identifier"], i.get("title") or ""
        for c in i.get("comments") or []:
            yield f"comment:{c.get('id')}", i["identifier"], c.get("content") or ""
    for pr in d.pulls():
        ref = f"{pr.get('repository')}#{pr.get('number')}"
        yield f"pr:{ref}", ref, (pr.get("title") or "") + "\n" + (pr.get("body") or "")
        for c in pr.get("commits") or []:
            yield f"commit:{c.get('sha')}", ref, c.get("message") or ""
    for c, text in d.said():
        yield f"trace:{c.get('trace_id')}", d.issue_of(c), text  # an untagged call is in no place


def main():
    uses, places, snippets, names = defaultdict(int), defaultdict(set), defaultdict(dict), {}
    for where, place, text in texts():
        text = re.sub(r"(?s)```.*?```|https?://\S+", " ", text)
        for sentence in SENTENCE.split(text):
            for m in TERM.finditer(sentence):
                term = m.group(1) or m.group(0)
                if (m.start() == 0 and not m.group(1)) or term.lower() in STOP or re.search(r"[\s/=(){}]", term):
                    continue
                key = term.lower()
                names.setdefault(key, term)
                uses[key] += 1
                places[key] |= {place} - {None}
                if len(snippets[key]) < SNIPPETS:
                    snippets[key].setdefault(where, d.clip(sentence, SNIPPET_CHARS))
    if not names:
        return
    terms = sorted((k for k in names if uses[k] >= MIN_COUNT and len(places[k]) >= MIN_PLACES),
                   key=lambda k: (-uses[k], k))[:MAX_TERMS]
    asked = [{"term": names[k], "snippets": [{"id": w, "text": t} for w, t in snippets[k].items()]} for k in terms]
    answers = {}
    if asked:
        reply = d.ask(MODEL, d.prompt(__file__), asked)
        for a in d.answers(reply, "terms", "term"):
            if a["term"].lower() in terms:
                answers.setdefault(a["term"].lower(), a)
    items = []
    for k in terms:
        a, shown = answers.get(k, {}), snippets[k]
        cited = [e for e in a.get("evidence") if isinstance(e, str) and e in shown] if isinstance(a.get("evidence"), list) else []
        definition = a.get("definition") if isinstance(a.get("definition"), str) else ""
        ok = bool(definition.strip() and cited) and not ORDERS.search(definition)
        evidence = cited or list(shown)[:1]
        items.append(d.item(f"I saw {names[k]} used, and " + ("I read what it means." if ok else "I couldn't tell what it means."),
                            "lexicon/term" if ok else "lexicon/undefined", evidence,
                            [f"issue:{p}" for p in places[k] if re.fullmatch(r"[A-Z][A-Z0-9]*-\d+", p)], MODEL,
                            a.get("confidence") if ok else 0, term=names[k], uses=uses[k],
                            definition=d.clip(definition, 240) if ok else "undefined"))
    story = (f"I read the issues, PRs and my own words from {d.FROM} to {d.TO}, and kept {len(terms)} terms used at "
             f"least {MIN_COUNT} times in {MIN_PLACES} places. {MODEL} defined "
             f"{sum(i['kind'] == 'lexicon/term' for i in items)} of them from the snippets.\n\n"
             "A definition is only what the snippets said. I never guess one.")
    d.write("lexicon", items, story)


if __name__ == "__main__":
    main()
