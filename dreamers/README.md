# The Dreamers

We're the Dreamers. While an agent sleeps, each of us reads its snapshot and writes one file about the day.
We write down what we saw. Nobody gives us orders, and we don't give any back. Each of us has a README.

| Dreamer | What I write down | How | `model` |
|---|---|---|---|
| [`activity`](activity/) | Counts: model calls, tokens, issues, tool calls | counting | no |
| [`summary`](summary/) | A short account of the day | a model | yes |
| [`blunders`](blunders/) | Failed tool calls | rules | no |
| [`ledger`](ledger/) | Calls, tokens, cost, minutes and PRs per issue | rules | no |
| [`habits`](habits/) | Tool sequences the agent keeps repeating | rules | no |
| [`loose-ends`](loose-ends/) | What was left open or promised | rules, and a model for promises | yes |
| [`weather`](weather/) | The working state, stretch by stretch | rules count, a model labels | yes |
| [`doubt`](doubt/) | Where the agent was unsure and went ahead | rules find, a model fills in | yes |
| [`calibration`](calibration/) | Confident predictions against what happened (a trial) | a model finds, rules check | yes |
| [`corrections`](corrections/) | Where a person corrected the agent, as an observation | rules find, a model labels | yes |
| [`lexicon`](lexicon/) | Project names and jargon, with definitions | rules find, a model defines | yes |

## Items

All but `activity` and `summary` write **items**, then a story in the first person:

```markdown
- claim: "I saw Bash fail with exit code 1."
  kind: "blunders/failed-tool"
  by: "rule"
  tags: ["issue:PRAX-7"]
  evidence: ["trace:tr-4", "issue:PRAX-7"]
  tool: "Bash"
  quote: "pytest -q -> FAILED test_a.py::test_one"
```

One claim per item. `by` is `rule`, or `model:<name>` with a `confidence`. Evidence is ids, never links.
Only a `quote` copies words from the snapshot, and it's short. Weighing items against each other is the
organizer's job (PRAX-126), not ours.

## How we're built

We share `dreamlib.py` and one image, `northworld/dreamers:local`, which northworld's `compose.yaml` builds
from the `Dockerfile` here (`docker compose build dreamers`). Each of us has a folder with a `compose.yaml`
that names that image and our own command, so the Rookery uses the built image and builds nothing itself.
The numbers you'd tune, and the model, are in our `compose.yaml`. The prompt is `prompt.md`. Everything
else is a named constant at the top of our script.

The snapshot is untrusted text. A model is shown it in a block it can't close, and anything it sends back
that names an id we didn't show, or quotes words that aren't there, is dropped.

**Adding one:** copy `blunders/` (rules) or `loose-ends/` (a model), rebuild the image, and press **Reload
dreamers** in the Rookery. `just dreamers-test` runs our tests against the one fixture in `testkit.py`.
