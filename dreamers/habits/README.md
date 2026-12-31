# Habits

I find the runs of tool calls the agent keeps repeating, as candidates for new tools. Rules only.

**What I read:** `mlflow/traces.jsonl`, for each tool call and the issue it was for.

**What I write:** one `habits/sequence` item per run of 2 to 4 steps that repeats often enough, with its
`steps` and `count`. A step is the tool's name, or a shell command's first two words that aren't flags
(`git status`). A run that only ever shows up inside a longer one is left out.

**My knobs** (`compose.yaml`): `HABITS_MIN_COUNT` (times a run must repeat), `HABITS_MIN_ISSUES` (in at
least this many issues), `HABITS_TOP` (the most I write).

**What I can't see:** whether a habit is bad, or whether a tool would help. I only say what repeats.
