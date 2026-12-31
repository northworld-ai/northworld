# SPDX-License-Identifier: AGPL-3.0-only
"""Corrections: where a person corrected me, or said how they like things done, in the window.

Rules find the candidates: comments by people on my Multica issues, and reviews and comments by others on
my PRs. A model labels each one. Corrections and preferences become items, always as an observation ("I saw
kpom say ..."), never as a rule. My metric is corrections per issue.
"""
import os

import dreamlib as d

MODEL = os.environ.get("CORRECTIONS_MODEL", "gpt-oss:20b")
MAX_CANDIDATES = int(os.environ.get("CORRECTIONS_MAX_CANDIDATES", "60"))
LABELS = {  # label: what it means, for the model. Only KEEP become items.
    "correction": "the person said I got something wrong, undid it, or should have done it another way",
    "preference": "the person said how they like something done, without saying I did it wrong",
    "question": "the person asked something and did not push back",
    "approval": "the person agreed, thanked me, or accepted the work",
    "other": "anything else, such as instructions for new work or status talk",
}
KEEP = ("correction", "preference")


def inside(when):
    t, lo, hi = d.at(when), d.at(d.FROM), d.at(d.TO)
    return not (t and lo and hi) or lo < t <= hi


def candidates():
    found = []
    for i in d.issues():
        for c in i.get("comments") or []:
            if (c.get("author") or {}).get("type") == "member" and inside(c.get("created_at")):
                found.append({"who": c["author"].get("name") or "someone", "text": c.get("content") or "",
                              "_ev": [f"comment:{c.get('id')}", f"issue:{i['identifier']}"], "_tag": f"issue:{i['identifier']}"})
    for pr in d.pulls():
        ref = f"{pr.get('repository')}#{pr.get('number')}"
        said = [(r.get("reviewer"), r.get("body"), r.get("submitted_at")) for r in pr.get("reviews") or []]
        said += [(c.get("author"), c.get("body"), c.get("created_at")) for r in pr.get("reviews") or []
                 for c in r.get("comments") or []]
        said += [(c.get("author"), c.get("body"), c.get("created_at")) for c in pr.get("comments") or []]
        found += [{"who": who, "text": text, "_ev": [f"pr:{ref}"], "_tag": f"repo:{pr.get('repository')}"}
                  for who, text, at in said if who and who != pr.get("author") and text and inside(at)]
    return [x | {"id": f"c{n}", "text": x["text"][:1200]} for n, x in enumerate(found[:MAX_CANDIDATES], 1)]


def main():
    found = candidates()
    if not found and not d.issues() and not d.pulls():
        return
    items = []
    if found:
        prompt = d.prompt(__file__) + "\n\nLabels:\n" + "\n".join(f"- {k}: {v}" for k, v in LABELS.items())
        reply = d.ask(MODEL, prompt, [{k: v for k, v in x.items() if not k.startswith("_")} for x in found])
        shown = {x["id"]: x for x in found}
        for a in d.answers(reply, "comments", "id", "label", "about"):
            x = shown.pop(a["id"], None)
            if x and a["label"] in KEEP:
                verb = "correct me" if a["label"] == "correction" else "say how they like it"
                items.append(d.item(f"I saw {x['who']} {verb}: {d.clip(a['about'], 200)}", f"corrections/{a['label']}",
                                    x["_ev"], [x["_tag"]], MODEL, a.get("confidence"), said_by=x["who"],
                                    quote=d.clip(x["text"], 240)))
    story = (f"From {d.FROM} to {d.TO}, people wrote {len(found)} comments and reviews to me. {MODEL} read them, "
             f"and I wrote down {len(items)}.\n\nThese are only what one person said, once, in one place. They "
             "are not rules. Each is one more thing for the organizer to weigh.")
    d.write("corrections", items, story)


if __name__ == "__main__":
    main()
