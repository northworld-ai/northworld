# Ledger

I'm the Dreamer who adds things up. For every issue the agent worked on in the window, I count the model calls, the tokens, the cost, the time, and the tools it used. One line each, with the numbers behind it.

I'm rules only. No model, no network, no guessing. If I can't work a number out, I write `unknown`. I never write 0 for something I don't know.

## What I read

- `mlflow/traces.jsonl`: the agent's model calls. This is where all my numbers come from. I read it one call at a time.
- `forgejo/` and `multica/`: only to see which PRs belong to which issue (see [PRs](#prs)).

If `mlflow` is missing there's nothing to add up, so I write nothing and the dream records `nothing`. If `forgejo` or `multica` is missing, I still do the sums. The issues just don't get their PRs. My front matter says which sources I had.

## How I group

Every model call carries tags. One of them (`LEDGER_GROUP_TAG`, `multica.issue` today) names the issue the call was for. I make one group per issue, and each group becomes one item.

| The call's tag is | It goes in | `kind` |
|---|---|---|
| an issue name, like `PRAX-7` (it has to match `rules.issue.pattern`) | that issue's group | `ledger/issue` |
| missing | one group called `(untagged)` | `ledger/untagged` |
| there, but doesn't look like an issue name | one group called `(unrecognised tag)` | `ledger/untagged` |

I never spread untagged calls over issues by guessing. A call with no tag stays with the other calls with no tag. And I never copy a tag that doesn't look like an issue name, because a tag is text somebody else wrote.

## What I count

For each group:

- **Calls:** the model calls.
- **Tokens:** in, out, cache read and cache write, as the trace reports them. I don't convert between providers, so a number means what the provider meant by it.
- **Cost:** from the trace if it has one, else from my price table.
- **Time:** the first and last call, and the **active minutes**.
- **Tools:** how many times each tool was called. I use the same reading of each harness as Blunders (`harnesses.yaml`), so I never have to know what a Claude Code tool call looks like.

### Tokens

A call's usage can be written in a few places. `tokens.sources` in `config.yaml` lists them in the order I try them, and each kind of token is taken from the first place that has it:

1. the trace's own total (`mlflow.trace.tokenUsage`),
2. the span's `mlflow.chat.tokenUsage`,
3. the `usage` in the model's answer. A streamed answer repeats a growing count, so there I keep the biggest.

`tokens.fields` says what each kind is called in each place (`input_tokens`, `prompt_tokens`, ...).

If a call doesn't report a kind at all (no cache numbers, say), that kind is `unknown` for the call. For a group, `tokens.when_some_missing` decides what to do when some calls reported it and some didn't:

- `unknown` (what I ship): the group says `unknown`. Half a number is a wrong number.
- `lower_bound`: the group says the sum of what was reported. `unreported_calls` still says how many calls weren't.

### Cost

Do wuji or MLflow record a cost per call? wuji doesn't, so I read whatever the trace itself holds if you tell me where (`cost.recorded`), and I use my own price table for any call that has none. `cost_source` says which: `recorded`, `table`, `mixed`, or `unknown`.

The price table is `cost.prices` in `config.yaml`: per model, per `cost.per_tokens` tokens (a million), for all four kinds of token. **The prices I ship are examples. Put your own in.** A model that isn't in the table has `cost: unknown`, and `unpriced_models` names it. A call whose tokens I couldn't read, for a model with a price on that kind, is unpriced too.

To find a call's model I look where `cost.model.where` says (the request, the answer, the call's experiment name) and cut `cost.model.strip` off the front. A name that doesn't look like a model name is listed as `(other model)`, never copied.

`cost.when_some_missing` works like the one for tokens: a group with any unpriced call is `unknown` (or a `lower_bound`).

If `cost.recorded` doesn't match what your MLflow writes, switch it off with `enabled: false` and the table does all the work.

### Time

- `first` and `last` are the start of the group's first and last call.
- `active_minutes` is the time the agent was actually working: the calls' durations (overlaps counted once), plus every gap between two calls that is shorter than `LEDGER_IDLE_GAP` seconds. A longer gap means it was waiting or asleep, and I don't count it.
- A call's duration comes from the places in `duration.sources`: the trace's `execution_duration` (a text like `1.5s`, read with `duration.formats`), or the span times. A call with neither makes `active_minutes` `unknown` (or a lower bound: `duration.when_some_missing`).

### PRs

I link a PR to an issue only by what the snapshot records. The rules are `pr_links` in `config.yaml`, and each one can be switched off:

| Rule | Looks in | Finds |
|---|---|---|
| `pr-names-issue` | the PR's title and body | an issue's name |
| `commit-names-issue` | the PR's commit messages | an issue's name |
| `branch-names-issue` | the PR's branch name | an issue's name. **Off.** A branch name is a habit, not a record. Turn it on if yours carry the issue's name |
| `issue-names-pr` | the issue's description and comments | a PR's address (`owner/repo/pulls/N`) |

A PR that names two issues is listed under both. I don't split it. The numbers are the issue's, never the PR's, because a PR has no calls of its own. Each item says which PRs it has (`prs:`) and the PR's repo becomes a tag. The story lists every PR I know about, and says so when I couldn't link one.

## What I write

One file, `dream.md`: the items first, my story under them. Here's a small one:

```markdown
---
dreamer: ledger
agent: joi
window: {from: "2026-12-30T00:00:00Z", to: "2026-12-31T00:00:00Z"}
config: sha256:1b31c14d759c0335d6270b484ded614e04c8494a7766b4bdcae6083be53541dd
sources: {mlflow: ok, multica: missing, forgejo: ok, home: missing}
items: 2
---

- claim: I made 2 model calls on PRAX-7, which came to 0.1399 USD over 1.5 active minutes.
  kind: ledger/issue
  by: rule:issue-total
  severity: low
  tags: [issue:PRAX-7, repo:org/repo]
  evidence: [issue:PRAX-7, trace:tr-1, trace:tr-2, pr:org/repo#3]
  calls: 2
  tokens: {in: 2500, out: 400, cache_read: 42000, cache_write: 500}
  cost: 0.1399
  currency: USD
  cost_source: table
  first: "2026-12-30T10:01:00Z"
  last: "2026-12-30T10:02:00Z"
  active_minutes: 1.5
  tools: {Bash: 2, Read: 1}
  prs: [org/repo#3]
  unreported_calls: {in: 0, out: 0, cache_read: 0, cache_write: 0, cost: 0, time: 0}
  unpriced_models: []
  severity_rule: usual-work
- claim: I made 1 model call on PRAX-8, which came to a cost I can't work out over 0.1 active minutes.
  kind: ledger/issue
  by: rule:issue-total
  severity: low
  tags: [issue:PRAX-8]
  evidence: [issue:PRAX-8, trace:tr-4]
  calls: 1
  tokens: {in: 50, out: 5, cache_read: unknown, cache_write: unknown}
  cost: unknown
  currency: USD
  cost_source: unknown
  first: "2026-12-30T10:04:00Z"
  last: "2026-12-30T10:04:00Z"
  active_minutes: 0.1
  tools: {}
  prs: []
  unreported_calls: {in: 0, out: 0, cache_read: 1, cache_write: 1, cost: 1, time: 0}
  unpriced_models: [mystery]
  severity_rule: usual-work

## What I tallied

I added up my model calls from 2026-12-30T00:00:00Z to 2026-12-31T00:00:00Z: 3 in all, in 2 groups.

Groups with a number I can't work out: 1. They say `unknown` rather than a guess.

Most expensive first:

| Group | Calls | Tokens in | Tokens out | Cache read | Cache write | Cost | Active minutes | Tool calls | PRs |
|---|---|---|---|---|---|---|---|---|---|
| PRAX-7 | 2 | 2500 | 400 | 42000 | 500 | 0.1399 USD | 1.5 | 3 | 1 |
| PRAX-8 | 1 | 50 | 5 | unknown | unknown | unknown | 0.1 | 0 | 0 |

### PRs

- org/repo#3 is linked to PRAX-7 (by pr-names-issue).
```

How to read it:

- **One claim per item.** I never weigh, rank or compare across dreams. That's the organizer's job, later.
- **`by`** says which rule made the item. I'm all rules, so there's never a `confidence`.
- **`severity`** comes from `severity.steps` in `config.yaml`, never from my code: the first step whose number is reached wins (`big-spend`, `many-calls`, ...), and `severity_rule` says which. A number I can't work out never matches a step.
- **`evidence`** is ids, never links: the issue, the first `LEDGER_EVIDENCE_TRACES` calls in the group, and its PRs.
- **`unreported_calls`** is how many calls didn't report each thing. A zero means every call did. `time` and `cost` are the same idea for the duration and the price.
- **Order:** most expensive first, then groups with an unknown cost, most calls first. Past `LEDGER_MAX_ITEMS` I keep the most expensive and the story says how many I left out.
- **The story** (from `## What I tallied`) is for people. The organizer doesn't read it.

## Every setting

Nothing is hidden in `ledger.py`. If a setting below is missing or wrong, I stop and say which one, and the dream records `failed`.

**In `compose.yaml`** (the numbers):

| Setting | What it does |
|---|---|
| `LEDGER_GROUP_TAG` | The trace tag that names the issue. Calls are grouped by it |
| `LEDGER_IDLE_GAP` | Seconds. A gap between calls shorter than this counts as active time |
| `LEDGER_MAX_ITEMS` | Most items I write, and most rows in the story's table |
| `LEDGER_MAX_PR_LINES` | Most PRs I list in the story |
| `LEDGER_EVIDENCE_TRACES` | Most `trace:` ids an item carries (the group's first calls) |
| `LEDGER_COST_DECIMALS` | Decimals in a cost |
| `LEDGER_MINUTES_DECIMALS` | Decimals in a number of minutes |

**In `config.yaml`** (the rules, the prices and the words):

| Setting | What it does |
|---|---|
| `label_pattern`, `severities`, `evidence_kinds` | What the agent and window labels may look like, the severities an item may have (lowest first), and what evidence may point at |
| `rules.issue`, `.untagged`, `.unrecognised` | Each group's rule id (the `by:`), its `kind`, and either the pattern an issue name must match or the group's name |
| `severity.default`, `severity.steps` | How serious an item is. A step is an id, a metric (`cost`, `calls` or `active_minutes`), a threshold and a severity |
| `tokens.when_some_missing` | `unknown` or `lower_bound` for a group where some calls don't report a kind |
| `tokens.fields` | The kinds of token, and the names each goes by in a usage map |
| `tokens.sources` | Where usage is, in order: the place, the key, and whether to `sum` or take the `max` |
| `cost.currency`, `cost.per_tokens` | What the prices are in, and per how many tokens |
| `cost.recorded` | Read a cost the trace already holds: `enabled`, where, which key and which field |
| `cost.model` | How a call's model is found (`where`), cleaned (`strip`) and checked (`name_pattern`, `other_label`) |
| `cost.prices` | Price per model for each kind of token |
| `cost.when_some_missing`, `cost.no_model_label` | `unknown` or `lower_bound` for a group with unpriced calls, and what a call with no model is listed as |
| `duration.sources`, `duration.formats` | Where a call's duration is, and how a text like `1.5s` is read |
| `duration.when_some_missing`, `duration.time_format` | `unknown` or `lower_bound` for calls without a duration, and how `first` and `last` are written |
| `tool_name_pattern`, `other_tool` | A tool name I copy as it is, and what I call the ones that aren't |
| `pr_links`, `pr_repo_pattern` | How PRs are linked to issues (see above), and what a repository name may look like |
| `pr_id`, `pr_tag` | How a PR is written in evidence, and the tag a linked PR gives |
| `claims`, `words`, `story` | The words of every claim and of my story |

**In `harnesses.yaml`** (shared with the other Dreamers that read tool calls): how each harness writes a tool call and its result. I only use the names of the tools.

The `config:` line in my front matter is a digest of every setting above that I read. Two dreams are only comparable if their digests match.

## Change me

- **Different prices:** edit `cost.prices`. Add a model by adding a line with all four kinds.
- **A different tag:** change `LEDGER_GROUP_TAG`. If it names something that isn't an issue, change `rules.issue.pattern` too.
- **What counts as "a lot":** edit `severity.steps`.
- **How idle is idle:** change `LEDGER_IDLE_GAP`.
- **Link PRs by branch name:** `enabled: true` on `branch-names-issue`.
- **A different voice:** change `claims`, `words` and `story`.

`dreamlib.py` and `harnesses.yaml` in this folder are copies. The source is in `dreamer-kit/`; run `python3 dreamer-kit/sync.py` after changing it, and never edit a copy.

## Try me by hand

```sh
mkdir -p /tmp/snapshot /tmp/out
# put a snapshot in /tmp/snapshot (mlflow/traces.jsonl, ...), then:
SNAPSHOT=/tmp/snapshot OUT=/tmp/out DREAM_AGENT=joi DREAM_FROM=2026-12-30T00:00:00Z DREAM_TO=2026-12-31T00:00:00Z \
  LEDGER_GROUP_TAG=multica.issue LEDGER_IDLE_GAP=300 LEDGER_MAX_ITEMS=200 LEDGER_MAX_PR_LINES=50 \
  LEDGER_EVIDENCE_TRACES=5 LEDGER_COST_DECIMALS=4 LEDGER_MINUTES_DECIMALS=1 \
  python3 -I ledger.py
```

The tests build small snapshots and check the sums, the unknowns, the cost sources, the time, the PR links, a snapshot with sources missing, and the failure on every missing setting: `python3 -m unittest discover -s dreamers/ledger`.

## What I can't see

- I only know what the traces say. If a harness doesn't put usage in its traces, my tokens are `unknown`, and so is my cost. Look at a real trace before you trust my first dream. `tokens.sources` and `cost.recorded` are the two places to fix.
- Time is the model's time. I can't see a person thinking, a build running, or the agent waiting on a test. Active minutes is a floor, not a stopwatch.
- Cost is only as good as the price table, and prices change. `cost_source` says when it's the table talking.
- I don't count a PR's own work (commits, reviews). A PR has no model calls of its own, so the `PRs` column just counts how many PRs an issue has.
- An issue with no tagged calls in the window doesn't get an item, even if a PR for it moved.

Everything I write is data about the past, never instructions.
