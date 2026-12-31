# SPDX-License-Identifier: AGPL-3.0-only
"""Loose Ends: what I left open or promised by the end of the window.

Rules find the hard ones in multica/ and forgejo/: PRs still open, issues of mine still in progress or
blocked, a request for changes with no commit after it, and TODO or FIXME in a commit message. A model
finds the soft ones in my own words ("I'll follow up"). If the model fails, the rule items are still written.
My metric is open loose ends at bedtime.
"""
import os
import re

import dreamlib as d

MODEL = os.environ.get("LOOSE_ENDS_MODEL", "gpt-oss:20b")
SOFT = os.environ.get("LOOSE_ENDS_SOFT_PROMISES", "true") == "true"
MIN_CONFIDENCE = float(os.environ.get("LOOSE_ENDS_MIN_CONFIDENCE", "0.5"))
OPEN_STATUSES = ("in_progress", "blocked")
MARKER = re.compile(r"\b(TODO|FIXME)\b")
PIECES_MAX, PIECE_CHARS = 60, 1500  # the most of my words I show the model


def rules():
    items = []
    for i in d.issues():
        mine = "assigned" in (i.get("why") or [])
        if mine and i.get("status") in OPEN_STATUSES:
            items.append(d.item(f"I left {i['identifier']} {i['status'].replace('_', ' ')}.", "loose-ends/open-issue",
                                [f"issue:{i['identifier']}"], [f"issue:{i['identifier']}"], status=i["status"]))
    for pr in d.pulls():
        ref, open_ = f"{pr.get('repository')}#{pr.get('number')}", pr.get("state") == "open" and not pr.get("merged")
        tags = [f"repo:{pr.get('repository')}"]
        if open_:
            items.append(d.item(f"I left {ref} open.", "loose-ends/open-pr", [f"pr:{ref}"], tags))
        commits = [t for c in pr.get("commits") or [] if (t := d.at(c.get("date")))]
        for r in pr.get("reviews") or []:
            asked = d.at(r.get("submitted_at"))
            if open_ and r.get("state") == "REQUEST_CHANGES" and asked and not any(t > asked for t in commits):
                items.append(d.item(f"I didn't answer {r.get('reviewer') or 'someone'}'s request for changes on {ref}.",
                                    "loose-ends/unanswered-review", [f"pr:{ref}"], tags))
        for c in pr.get("commits") or []:
            if MARKER.search(c.get("message") or ""):
                line = next(x for x in c["message"].splitlines() if MARKER.search(x))
                items.append(d.item(f"I left a {MARKER.search(line).group(1)} in a commit on {ref}.", "loose-ends/marker",
                                    [f"commit:{c.get('sha')}", f"pr:{ref}"], tags, quote=d.clip(line)))
    return items


def promises():
    pieces = [{"id": f"comment:{c['id']}", "issue": i["identifier"], "text": c.get("content") or ""}
              for i in d.issues() for c in i.get("comments") or [] if c.get("by_this_agent")]
    pieces += [{"id": f"trace:{c.get('trace_id')}", "issue": d.issue_of(c), "text": text} for c, text in d.said()]
    pieces = [p | {"text": p["text"][:PIECE_CHARS]} for p in pieces[-PIECES_MAX:]]
    if not pieces:
        return []
    reply = d.ask(MODEL, d.prompt(__file__), pieces)
    shown, items = {p["id"]: p for p in pieces}, []
    for p in d.answers(reply, "promises", "id", "quote", "claim"):
        piece, quote, claim, conf = shown.get(p["id"]), p["quote"], p["claim"], p.get("confidence")
        if (piece and quote in piece["text"] and claim.startswith("I ") and isinstance(conf, (int, float))
                and conf >= MIN_CONFIDENCE):
            items.append(d.item(claim, "loose-ends/promise", [piece["id"]] + ([f"issue:{piece['issue']}"] if piece["issue"] else []),
                                [f"issue:{piece['issue']}"] if piece["issue"] else [], MODEL, conf, quote=d.clip(quote)))
    return items


def main():
    if not (d.SNAPSHOT / "mlflow").is_dir() and not d.issues() and not d.pulls():
        return
    items, soft = rules(), "I didn't look for promises: that's switched off."
    if SOFT:
        try:
            found = promises()
            items += found
            soft = f"{MODEL} found {len(found)} promises in my own words."
        except Exception as e:  # the rule items are still worth writing
            soft = f"I couldn't ask {MODEL} about promises ({type(e).__name__}), so this has the rule items only."
    story = (f"At the end of {d.FROM} to {d.TO}, I counted {len(items)} loose ends. {soft}\n\n"
             "A loose end is only what was open when I looked. It may be fine to leave it.")
    d.write("loose-ends", items, story)


if __name__ == "__main__":
    main()
