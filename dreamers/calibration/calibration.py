# SPDX-License-Identifier: AGPL-3.0-only
"""Calibration (a trial): my confident predictions, each checked against what happened next.

A model reads what I said and finds my predictions ("this should fix it"). It only finds them. Rules do the
checking: the next test run or git push, by its exit code, or a review on a PR for the same issue. A
prediction nothing checked is `unchecked`. My metric is the share I got right, and the share I could check.
"""
import os
import re

import dreamlib as d

MODEL = os.environ.get("CALIBRATION_MODEL", "gpt-oss:20b")
HORIZON = int(os.environ.get("CALIBRATION_HORIZON_CALLS", "10"))  # how many tool calls later a check may come
MIN_CONFIDENCE = float(os.environ.get("CALIBRATION_MIN_CONFIDENCE", "0.5"))
OUTCOMES = {  # id: (what it means, for the model; what I said; the command that checks it, or None for a review)
    "tests": ("the tests or checks will pass", "the tests would pass",
              re.compile(r"(^|[;&|]\s*)(pytest|python3? -m (pytest|unittest)|npm (run )?test|go test|cargo test|"
                         r"make test|just test|\./test\.sh)\b")),
    "push": ("a git push will go through", "the push would go through", re.compile(r"(^|[;&|]\s*)git push\b")),
    "review": ("a pull request will be approved", "the review would come back approved", None),
}
VERDICTS = {"APPROVED": "held", "REQUEST_CHANGES": "failed"}


def check(outcome, n, issue, when, tools, pulls):
    if OUTCOMES[outcome][2]:
        t = next((t for t in [t for t in tools if t.n >= n][:HORIZON]
                  if t.command and OUTCOMES[outcome][2].search(t.command) and t.result is not None), None)
        return (("failed" if t.failed else "held"), f"trace:{t.trace}") if t else ("unchecked", None)
    named = re.compile(rf"\b{re.escape(issue or '-')}\b")
    for pr in pulls:  # the first verdict after the prediction, on a PR whose title names the issue
        verdicts = sorted((d.at(r.get("submitted_at")), r["state"]) for r in pr.get("reviews") or []
                          if r.get("state") in VERDICTS and d.at(r.get("submitted_at")))
        later = [s for t, s in verdicts if not when or t > when]
        if issue and named.search(pr.get("title") or "") and later:
            return VERDICTS[later[0]], f"pr:{pr.get('repository')}#{pr.get('number')}"
    return "unchecked", None


def main():
    calls = d.calls()
    if not calls:
        return
    pieces = [{"id": f"trace:{c.get('trace_id')}", "text": text[:1500], "_n": calls.index(c), "_issue": d.issue_of(c),
               "_at": d.at(c.get("request_time"))} for c, text in d.said(calls)]
    items, tools, pulls = [], d.tools(calls), d.pulls()
    if pieces:
        prompt = d.prompt(__file__) + "\n\nOutcomes:\n" + "\n".join(f"- {k}: {v[0]}" for k, v in OUTCOMES.items())
        reply = d.ask(MODEL, prompt, [{k: v for k, v in p.items() if not k.startswith("_")} for p in pieces])
        shown = {p["id"]: p for p in pieces}
        for a in d.answers(reply, "predictions", "id", "outcome", "quote"):
            p, conf = shown.get(a["id"]), a.get("confidence")
            if not p or a["outcome"] not in OUTCOMES or not isinstance(conf, (int, float)) or conf < MIN_CONFIDENCE \
                    or a["quote"] not in p["text"]:
                continue
            result, proof = check(a["outcome"], p["_n"], p["_issue"], p["_at"], tools, pulls)
            said = OUTCOMES[a["outcome"]][1]
            claim = {"held": f"I said {said}, and I was right.", "failed": f"I said {said}, and I was wrong.",
                     "unchecked": f"I said {said}, and nothing I could see checked it."}[result]
            items.append(d.item(claim, f"calibration/{result}", [p["id"]] + ([proof] if proof else [])
                                + ([f"issue:{p['_issue']}"] if p["_issue"] else []),
                                [f"issue:{p['_issue']}"] if p["_issue"] else [], MODEL, conf,
                                outcome=a["outcome"], quote=d.clip(a["quote"])))
    count = {k: sum(i["kind"] == f"calibration/{k}" for i in items) for k in ("held", "failed", "unchecked")}
    story = (f"{MODEL} found {len(items)} predictions in what I said from {d.FROM} to {d.TO}. I was right "
             f"{count['held']} times, wrong {count['failed']} times, and couldn't check {count['unchecked']}.\n\n"
             "This is a trial. I'm worth keeping only if most of my predictions get checked.")
    d.write("calibration", items, story)


if __name__ == "__main__":
    main()
