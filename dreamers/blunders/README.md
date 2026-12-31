# Blunders

I list the tool calls that failed in the window, one item each. Rules only: no model, no network.

**What I read:** `mlflow/traces.jsonl`, for each tool call and the result handed back to the agent.

**What I write:** one `blunders/failed-tool` item per tool call whose result was marked as an error, or whose
exit code wasn't 0. It names the `tool`, and the `quote` is the command and the first line of the error.
My story counts failed calls per issue, by tool.

**My knobs** (`compose.yaml`): `BLUNDERS_MAX_ITEMS`, the most items I write.

**What I can't see:** why a call failed, or whether failing was fine (a `grep` that finds nothing exits 1).
Nothing about git: a failed `git push` is a failed tool call like any other.
