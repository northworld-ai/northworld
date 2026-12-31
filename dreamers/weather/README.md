# Weather

I name the agent's working state in each stretch of the window: calm, grinding, stuck, spiralling, or
unclear. Rules count, a model picks the label.

**What I read:** `mlflow/traces.jsonl`. A stretch is a run of calls on one issue.

**What I write:** one `weather/<label>` item per stretch, with the model's `confidence` and my `counts`:
calls, tool calls, failures, error rate, the longest run of the same call, apologies, and progress (a
commit, a push, tests passing, a comment posted). The model is shown only these counts, never the agent's
words. A label I don't have, or a stretch I didn't show, is dropped.

**My knobs** (`compose.yaml`): `WEATHER_MODEL`, `WEATHER_MIN_CALLS` (shorter stretches get no label). The
labels are `LABELS` in `weather.py`, and the prompt is `prompt.md`.

**What I can't see:** what the agent was thinking. A label is a model's guess from my counts.
