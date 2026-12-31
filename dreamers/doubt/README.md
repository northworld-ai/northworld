# Doubt

I find where the agent was unsure and went ahead anyway, and whether it checked. Rules find, a model fills in.

**What I read:** what the agent said in `mlflow/traces.jsonl` (never its thinking), and its next tool calls.

**What I write:** one `doubt/unsure` item per real doubt: the `quote` (the hedged sentence), what it
`decided`, and `checked`: `yes` if one of the next tool calls names what the sentence was about, `no` if
none does, `unknown` if there was nothing to look for. Rules find sentences with a hedge ("I think",
"probably"). The model says which are real doubts, and writes the question and the decision.

**My knobs** (`compose.yaml`): `DOUBT_MODEL`, `DOUBT_VERIFY_CALLS`, `DOUBT_MAX_CANDIDATES`. The hedges are
`HEDGES` in `doubt.py`, and the prompt is `prompt.md`.

**What I can't see:** doubt the agent didn't put into words, or a check done some other way.
