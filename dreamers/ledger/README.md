# Ledger

I add up what each issue cost in the window, one item per issue. Rules only: no model, no network.

**What I read:** `mlflow/traces.jsonl` (calls, tokens, models, times, the `multica.issue` tag, tool calls),
and `forgejo/` to see which PRs name which issue.

**What I write:** one `ledger/issue` item per issue, with `calls`, `tokens_in`, `tokens_out`, `cost_usd`,
`minutes`, `tool_calls` and `prs`. Calls with no issue tag are grouped as `(no issue)`. My story is the
same numbers as a table, most expensive first.

**My knobs** (`compose.yaml`): `LEDGER_IDLE_GAP`, the seconds between two calls past which I stop the clock.
Prices are `PRICES` at the top of `ledger.py`.

**What I can't see:** a model missing from `PRICES` (its cost is `null`, never a guess), or time the agent
spent between calls doing something else.
