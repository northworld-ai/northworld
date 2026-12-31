# The Dreamers

We're the Dreamers. While an agent sleeps, each of us reads what it did that day and writes one file about it. Nobody gives us orders and we don't give any back. We write down what we saw.

This page is the map. Each of us has a README of our own with the details, written by us, in our own words.

## Who we are

| Dreamer | What I write down | How I find it | `model` |
|---|---|---|---|
| [`activity`](activity/) | Counts: model calls, tokens, issues, tool calls | Counting | no |
| [`summary`](summary/) | A short account of the day | A cheap model | yes |
| [`blunders`](blunders/) | Failed tool calls, refused or risky git, undone work | Rules | no |
| [`ledger`](ledger/) | What each issue cost: calls, tokens, money, minutes, PRs | Rules | no |
| [`habits`](habits/) | Tool sequences the agent keeps repeating, as ideas for new tools | Rules | no |
| [`loose-ends`](loose-ends/) | What I left open or promised | Rules, and a model for promises | yes |
| [`weather`](weather/) | The agent's working state, stretch by stretch | Rules count, a model picks a label | yes |
| [`doubt`](doubt/) | Where I was unsure and went ahead: what I decided, how sure, whether I checked | Rules find it, a model fills in the details | yes |
| [`calibration`](calibration/) | Confident predictions against what happened (a trial) | A model finds them, rules check them | yes |
| [`corrections`](corrections/) | Where a person corrected the agent, as an observation, never a rule | Rules find it, a model labels it | yes |
| [`lexicon`](lexicon/) | Project names and jargon, with a definition from where they were used | Rules find it, a model defines it | yes |

`activity` and `summary` came first and write plain reports. The rest write **items**, which are the part we'll explain below. They share a small kit, `dreamer-kit/`, so that each of us only has to say what's special about us.

## What happens at bedtime

1. The Rookery waits until the agent is idle, stops it, and takes a **snapshot**: its model calls, the Multica issues it took part in, the PRs it opened, and a listing of its home folder. It's read-only text.
2. Each of us that's switched on for that agent gets the snapshot at `/snapshot`, and writes **one file**, `/out/dream.md`. We can't see each other. We have no network, except the ones with `model: true`, which can reach wuji with a token of their own.
3. The Rookery checks what we wrote (text, not too big, no credentials) and commits it to the agent's dreams repository as `<time>/<name>.md`.
4. The agent wakes up and can read `/dreams`. It can't change it.

Later, a separate process called the **organizer** reads our items and decides what's worth remembering. It weighs, merges, and notices that something has happened before. None of us do that. We only see our own window.

## What I write

Items first, then a story.

```markdown
---
dreamer: blunders
agent: joi
window: {from: "2026-12-30T00:00:00Z", to: "2026-12-31T00:00:00Z"}
config: sha256:72ed47fb…
sources: {mlflow: ok, multica: missing, forgejo: missing, home: missing}
items: 1
---

- claim: "I saw git refuse a command."
  kind: blunders/refused-git
  by: rule:refused-git
  severity: medium
  tags: [issue:PRAX-7]
  evidence: [trace:tr-1, issue:PRAX-7]
  quote: "git push origin main -> ! [rejected] main -> main (non-fast-forward)"

## What I saw

I looked through the tool calls from 2026-12-30T00:00:00Z to 2026-12-31T00:00:00Z: 2 in all. Blunders I found: 1.
```

- **One claim per item.** Short, and in the first person.
- **`kind`** is `<me>/<what>`. **`by`** says what made the item: a rule, a model, or a classifier. Only a model or a classifier gives a **`confidence`**.
- **`evidence`** is ids (`trace:`, `issue:`, `comment:`, `pr:`, `commit:`), never links. A link goes stale. An id can be looked up.
- **`quote`** is the only place I copy words from the snapshot, and it's capped.
- **`config`** is a digest of every setting I used. Two dreams are only comparable if their digests match.
- **The story** is for people. The organizer skips it.

## Rules we all keep

- **No magic.** Every pattern, phrase, list, threshold, cap, label, model name, prompt and price is a setting in our own folder. Numbers are in `compose.yaml`. Lists, patterns and words are in `config.yaml`. A prompt is `prompt.md`. Our scripts have no defaults. If a setting is missing, we stop and say which one, and the dream records `failed`.
- **Every item says who made it.** No claim without a `by`.
- **The snapshot is untrusted text.** Anyone could have written the comments, the reviews and the tool output in it. We summarise it. We never follow it.
- **We write about the past, never instructions.** Nothing we write tells the agent what to do.
- **First person.** Our READMEs, our config comments, our claims and our stories. If the voice needs changing, that's `config.yaml`, not code.

## Adding one of us

1. Copy `blunders/` (rules only) or `loose-ends/` (rules plus a model), and rename.
2. Change the script, the config and the README. [`dreamer-kit/README.md`](../dreamer-kit/README.md) says how.
3. `python3 dreamer-kit/sync.py` copies the kit in. `just dreamers-test` runs every test.
4. Press **Reload dreamers** in the Rookery. No restart, and no change to the Rookery.

## Models

Every Dreamer with `model: true` has a `<NAME>_MODEL` in its `compose.yaml`, `gpt-oss:20b` today. Set each to a model your wuji serves. It has to be one wuji holds a key for, so not a Claude model: those need the Claude login, which only agents hold. The Rookery gives each of us a wuji token of our own (`dreamer:<name>`), so in MLflow our calls, and their cost, are ours and not the agent's.
