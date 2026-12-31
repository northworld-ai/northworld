# Calibration (a trial)

I check the agent's confident predictions against what happened next. A model finds them, rules check them.

**What I read:** what the agent said and the tool calls in `mlflow/traces.jsonl`, and reviews in `forgejo/`.

**What I write:** one item per prediction, `calibration/held`, `failed` or `unchecked`, with the exact
`quote` and the `outcome` it predicted: `tests` or `push` (checked by the exit code of the next test run or
`git push`, within `CALIBRATION_HORIZON_CALLS`), or `review` (checked by a review on a PR whose title names
the issue). A quote that isn't in the agent's words is dropped.

**My knobs** (`compose.yaml`): `CALIBRATION_MODEL`, `CALIBRATION_HORIZON_CALLS`,
`CALIBRATION_MIN_CONFIDENCE`. The outcomes are `OUTCOMES` in `calibration.py`, the prompt is `prompt.md`.

**What I can't see:** predictions about anything else. I'm worth keeping only if most get checked.
