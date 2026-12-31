# Loose Ends

I list what the agent left open or promised by the end of the window. Rules, and a model for promises.

**What I read:** `multica/` (my issues and comments), `forgejo/` (my PRs, their reviews and commits), and
what I said in `mlflow/traces.jsonl`.

**What I write:**
- Rules: `loose-ends/open-issue` (assigned to me, still in progress or blocked), `loose-ends/open-pr`,
  `loose-ends/unanswered-review` (a request for changes with no commit after it), `loose-ends/marker`
  (TODO or FIXME in a commit message).
- The model: `loose-ends/promise`, a thing I said I'd do later, with the exact `quote`. A quote that isn't in
  my words, or an id I didn't show, is dropped. If the model fails, the rule items are still written.

**My knobs** (`compose.yaml`): `LOOSE_ENDS_MODEL`, `LOOSE_ENDS_SOFT_PROMISES` (`false`: rules only),
`LOOSE_ENDS_MIN_CONFIDENCE`. The prompt is `prompt.md`.

**What I can't see:** whether a loose end matters, or was picked up after the window.
