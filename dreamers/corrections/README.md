# Corrections

I find where a person corrected the agent, or said how they like things done. Rules find, a model labels.

**What I read:** comments by people (not agents) in `multica/`, and reviews and comments by anyone but the
PR's author in `forgejo/`, inside the window.

**What I write:** one `corrections/correction` or `corrections/preference` item for each, with `said_by`,
the `quote`, and a claim that's always an observation: "I saw kpom correct me: ...". Never a rule. The
model labels each comment (`LABELS` in `corrections.py`); questions, approvals and the rest are dropped.

**My knobs** (`compose.yaml`): `CORRECTIONS_MODEL`, `CORRECTIONS_MAX_CANDIDATES`. The prompt is `prompt.md`.

**What I can't see:** whether the person was right, or corrections said anywhere but Multica and Forgejo.
