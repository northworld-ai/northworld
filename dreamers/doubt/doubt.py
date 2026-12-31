# SPDX-License-Identifier: AGPL-3.0-only
"""Doubt: where I was unsure and went ahead anyway.

Rules find the candidates: sentences in my own words with a hedge in them ("I think", "probably"). A model
says which are real doubts, and fills in the question and what I decided. Then a rule checks whether one
of my next tool calls looked at what the sentence was about. My metric is doubts, and how many I checked.
"""
import os
import re

import dreamlib as d

MODEL = os.environ.get("DOUBT_MODEL", "gpt-oss:20b")
VERIFY_CALLS = int(os.environ.get("DOUBT_VERIFY_CALLS", "5"))  # how many of my next tool calls may check it
MAX_CANDIDATES = int(os.environ.get("DOUBT_MAX_CANDIDATES", "40"))
HEDGES = re.compile(r"(?i)\b(I think|probably|I guess|hopefully|assuming|I assume|not (sure|certain)|unsure|"
                    r"should (work|be fine))\b")
SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")
SUBJECT = re.compile(r"`([^`]+)`|[\w./-]*\w\.\w+|\b[A-Za-z]{5,}\b")  # code, file names, and longer words
COMMON = {"think", "probably", "guess", "hopefully", "assuming", "assume", "should", "would", "could", "there",
          "which", "where", "about", "that's", "going", "first", "maybe"}


def checked(sentence, later):
    """yes: a later tool call names what the sentence is about; no: none does; unknown: nothing to look for."""
    subjects = {s for m in SUBJECT.finditer(sentence) if (s := m.group(1) or m.group(0)).lower() not in COMMON}
    if not subjects:
        return "unknown"
    return "yes" if any(s.lower() in str(t.command or t.input).lower() for t in later for s in subjects) else "no"


def main():
    calls = d.calls()
    if not calls:
        return
    tools, candidates = d.tools(calls), []
    for c, text in d.said(calls):
        n = calls.index(c)
        for s in SENTENCE.split(text):
            if HEDGES.search(s) and len(candidates) < MAX_CANDIDATES:
                later = [t for t in tools if t.n >= n][:VERIFY_CALLS]
                candidates.append({"id": f"d{len(candidates) + 1}", "sentence": s.strip(), "said": d.clip(text, 1500),
                                   "then": [d.clip(f"{t.tool}: {t.command or t.input}", 200) for t in later],
                                   "_call": c, "_checked": checked(s, later)})
    items = []
    if candidates:
        reply = d.ask(MODEL, d.prompt(__file__), [{k: v for k, v in x.items() if not k.startswith("_")} for x in candidates])
        shown = {x["id"]: x for x in candidates}
        for a in d.answers(reply, "doubts", "id", "question", "decision"):
            x = shown.pop(a["id"], None)
            if not x or a.get("doubt") is not True:
                continue
            issue = d.issue_of(x["_call"])
            items.append(d.item(f"I wasn't sure {d.clip(a['question'], 200).rstrip('?')}, and I went ahead.", "doubt/unsure",
                                [f"trace:{x['_call'].get('trace_id')}"] + ([f"issue:{issue}"] if issue else []),
                                [f"issue:{issue}"] if issue else [], MODEL, a.get("confidence"),
                                decided=d.clip(a["decision"], 300), checked=x["_checked"], quote=d.clip(x["sentence"], 240)))
    story = (f"I read what I said from {d.FROM} to {d.TO} and found {len(candidates)} sentences with a hedge in "
             f"them. {MODEL} said {len(items)} were real doubts, where I went ahead anyway. I checked "
             f"{sum(i['checked'] == 'yes' for i in items)} of them in my next {VERIFY_CALLS} tool calls, and didn't "
             f"check {sum(i['checked'] == 'no' for i in items)}.")
    d.write("doubt", items, story)


if __name__ == "__main__":
    main()
