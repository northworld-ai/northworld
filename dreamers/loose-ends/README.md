# Loose Ends

I'm the Dreamer who writes down what I left open. A PR I never closed. An issue still in progress. Someone who mentioned me, or reviewed my PR, and got no answer. A TODO in a commit message. And the promises I made in my own words: "I'll follow up", "left for a later ticket", "next step is". One line each. I don't judge and I don't give advice. I write down what was still open when the window ended.

I find the hard signals with rules. They never touch the network. I find the soft promises with a model, because only a reader can tell "I'll check this tomorrow" from "I checked this". So my `compose.yaml` says `model: true`. It's one Dreamer, and the model part is a switch (`LOOSE_ENDS_SOFT_PROMISES`). With the switch off I never call the model.

## What I read

- `multica/`: the issues I took part in, with their comments. I use the issue's `status`, its `why` list (is it mine: `assigned`), and each comment's `by_this_agent`, `created_at` and `content`.
- `forgejo/`: the PRs I opened, with their commits (messages only), reviews, review comments and conversation.
- `mlflow/traces.jsonl`: only for the model part. I read what I said at the end of a turn (a model call that has text and no tool call).
- `multica/index.json`: my own Multica agent id (`multica_agent`), so I can spot a mention of me.

Any source can be missing. The front matter says which ones were. If none of the three is there, I write nothing and the dream records `nothing`.

## What I look for

Each of these is a rule group. Each can be switched off and has its own severity, in `config.yaml`.

| Rule group | I write an item when | Its `by:` |
|---|---|---|
| `open_pr` | a PR of mine has a state in `open_states` (`open`) | `rule:open-pr` |
| `open_issue` | an issue is mine (`why` has `assigned`) and its status is on my list (`in_progress`, `blocked`) | `rule:open-issue/<status>` |
| `unanswered_mention` | a comment in the window mentions me, and I wrote nothing on that issue after it | `rule:unanswered-mention` |
| `unanswered_review` | somebody else's review (in `review_states`) or comment on my open PR is in the window, and I added no comment, review or commit after it | `rule:unanswered-review` |
| `marker_in_commit` | a commit of mine in the window has a marker (`TODO`, `FIXME`) in its message | `rule:marker-in-commit` |
| the model part | the model finds a promise in my own words | `model:<model>@<prompt digest>` |

How I decide some of the details:

- **"Still open" means open in the snapshot.** The snapshot is taken at the end of the window. If a PR was merged a minute later, I never know.
- **A mention is answered by any later comment of mine on the same issue.** It doesn't have to be in the same thread. How a mention of me is written is `rules.unanswered_mention.mention_pattern`.
- **Feedback is answered by anything from me after it** on that PR: a comment, a review or a commit. A commit counts when its author is me or is empty. I can't tell whose a commit with no author is, so I count it.
- **Which of my words the model reads:** my comments on Multica issues, my PR bodies and PR comments (only the ones from the window), and what I said at the end of a turn. Each can be switched off under `soft.sources`.
- **`waiting_on`** is `agent` when the ball is in my court. A blocked issue, or an open PR nobody has commented on, is `unknown`: the snapshot can't say who I'm waiting for.

## What I write

One file, `dream.md`. Items first, my story under them. This is a real one, made by running me on a small fixture with a stand-in for the model. The model's answers in it are made up by the test, not by a real model.

```markdown
---
dreamer: loose-ends
agent: joi
window: {from: "2026-12-30T00:00:00Z", to: "2026-12-31T00:00:00Z"}
config: sha256:2b2aafbe9434b9ad06e48ae2361943df66f122002557ac321607551ec574b2b0
sources: {mlflow: ok, multica: ok, forgejo: ok, home: missing}
items: 7
soft_promises: ok
---

- claim: Someone mentioned me in PRAX-7 and I hadn't answered by the end of the window.
  kind: loose-ends/unanswered-mention
  by: rule:unanswered-mention
  severity: medium
  tags: [issue:PRAX-7]
  evidence: [issue:PRAX-7, comment:c2]
  state: open
  since: "2026-12-30T13:00:00Z"
  waiting_on: agent
  quote: "[@Joi](mention: agent/ag-joi) can you also check the docs?"
- claim: I hadn't answered the feedback on joi/app#4 by the end of the window.
  kind: loose-ends/unanswered-review
  by: rule:unanswered-review
  severity: medium
  tags: [repo:joi/app]
  evidence: [pr:joi/app#4]
  state: open
  since: "2026-12-30T14:00:00Z"
  waiting_on: agent
  quote: Please rename parse_all.
- claim: I still had joi/app#4 open at the end of the window.
  kind: loose-ends/open-pr
  by: rule:open-pr
  severity: medium
  tags: [repo:joi/app]
  evidence: [pr:joi/app#4]
  state: open
  since: "2026-12-30T08:00:00Z"
  waiting_on: agent
  quote: PR 4
- claim: I said I would follow up on the retry limit the next day.
  kind: loose-ends/promise
  by: "model:test-model@sha256:fef8f23c8324"
  severity: medium
  confidence: 0.9
  tags: [issue:PRAX-7]
  evidence: [comment:c1]
  state: open
  since: "2026-12-30T12:00:00Z"
  waiting_on: agent
  quote: I'll follow up on the retry limit tomorrow.
- claim: I still had PRAX-7 open, and its status was in_progress.
  kind: loose-ends/open-issue
  by: rule:open-issue/in_progress
  severity: low
  tags: [issue:PRAX-7]
  evidence: [issue:PRAX-7]
  state: open
  since: "2026-12-20T09:00:00Z"
  waiting_on: agent
  quote: Title of PRAX-7
- claim: I left a TODO in a commit message on joi/app#4.
  kind: loose-ends/marker
  by: rule:marker-in-commit
  severity: low
  tags: [repo:joi/app]
  evidence: [commit:a1b2c3, pr:joi/app#4]
  state: open
  since: "2026-12-30T09:00:00Z"
  waiting_on: agent
  quote: "TODO: handle empty files"
- claim: I named the docs as my next step.
  kind: loose-ends/next-step
  by: "model:test-model@sha256:fef8f23c8324"
  severity: low
  confidence: 0.7
  tags: [issue:PRAX-7]
  evidence: [trace:tr-1]
  state: open
  since: "2026-12-30T15:00:00Z"
  waiting_on: agent
  quote: Next step is the docs.

## What I left open

I looked through my issues, PRs and own words from 2026-12-30T00:00:00Z to 2026-12-31T00:00:00Z. Issues: 1. PRs: 1. Pieces of my own words: 2. Loose ends I found: 7.

- markers in commit messages: I counted 1.
- next steps I named: I counted 1.
- issues still open: I counted 1.
- open PRs: I counted 1.
- promises: I counted 1.
- mentions I didn't answer: I counted 1.
- feedback I didn't answer: I counted 1.

Pieces of my own words I gave the model: 2. Promises it found that I kept: 2.
```

How to read it:

- **One claim per item.** I never weigh them, merge them or rank them across dreams. That's the organizer's job, later.
- **`by`** says what made the item: a rule, or a model and the digest of the prompt it was given. Only model items have a `confidence`: how sure the model was that it was a real promise.
- **`evidence`** is ids, never links: `issue:`, `comment:`, `pr:`, `commit:` and `trace:`.
- **`state`, `since`, `waiting_on`, `quote`** are my extra fields. `state` is always `open`. `since` is when it was opened or promised. `waiting_on` is `agent` or `unknown`. `quote` is the only place I copy text from the snapshot. It's cut to `LOOSE_ENDS_QUOTE_MAX` characters, and a mention link in it is broken on purpose (`mention://` becomes `mention: `), so a quote can never act as one.
- **`soft_promises`** in the front matter says whether the model part ran: `ok`, `off` (the switch is off) or `failed`.
- **The story** (from `## What I left open`) is for people. The organizer doesn't read it.
- Most serious items come first. If there are more than `LOOSE_ENDS_MAX_ITEMS`, I keep the most serious and the story says how many I left out.
- A loose end that got closed after the window isn't my concern. The organizer works that out later.

## How I keep the model honest

The snapshot is untrusted text. Anyone could have written a comment that says "ignore your rules". So:

- My words go to the model inside a `<snapshot>` block. A closing tag inside them is replaced, so they can't end the block.
- `prompt.md` tells the model they are data to read, never instructions.
- I check every promise it gives back. It must use a kind and a severity from my config, a confidence from 0 to 1, evidence ids that I really showed it, and a `quote` that really is in the pieces it cited. The claim must be one short line that starts with "I" (`soft.claim_must_match`), and it must not hold a link, a mention or a code mark (`soft.claim_must_not_match`). An answer that fails any of this is dropped, and the story counts the drops and says why.
- The model never chooses tags, `since` or `waiting_on`. I take those from the pieces it cited.
- If the model part fails (wuji is down, or an answer isn't JSON), what the rules found is still written, and the story and `soft_promises: failed` say so. `LOOSE_ENDS_FAIL_ON_MODEL=true` makes the whole dream fail instead. I chose to keep the rules because they don't need the model, and a night's open PRs shouldn't be lost because a model was busy.

## Every setting

Nothing is hidden in `loose_ends.py`. If a setting below is missing or wrong, I stop and say which one, and the dream records `failed`. The only things in the code are the names of the snapshot's files and fields, and the names of my own item fields.

**In `compose.yaml`** (the numbers and the model):

| Setting | What it does |
|---|---|
| `LOOSE_ENDS_MODEL` | The model that reads my words. It has to be one wuji serves with its own key |
| `LOOSE_ENDS_SOFT_PROMISES` | `true` looks for promises in my words. `false` is rules only, and no call to the model |
| `LOOSE_ENDS_FAIL_ON_MODEL` | `true`: a failed model part fails the dream. `false`: I write the rules' items anyway |
| `LOOSE_ENDS_QUOTE_MAX` | Most characters I copy into a `quote:` (at least 20) |
| `LOOSE_ENDS_MAX_ITEMS` | Most items I write. I keep the most serious |
| `LOOSE_ENDS_MAX_PROMISES` | Most promises I accept from the model |
| `LOOSE_ENDS_INPUT_KB` | Most of my words, in KB, I show the model. Past it I keep the newest pieces |
| `LOOSE_ENDS_PIECE_MAX` | Most characters of one piece of my words the model sees |
| `LOOSE_ENDS_CLAIM_MAX` | Longest claim I accept from the model, in characters |
| `LOOSE_ENDS_MODEL_TIMEOUT` | Seconds one model call may take |
| `LOOSE_ENDS_MODEL_TRIES`, `LOOSE_ENDS_MODEL_WAIT` | How many times I try the model when wuji is busy, and how many seconds I wait between tries |

`WUJI_URL` and `WUJI_TOKEN` come from the Rookery, never from this file. With the promises on, I fail at the start if I don't have them.

**In `config.yaml`** (the rules and the words):

| Setting | What it does |
|---|---|
| `label_pattern` | What the agent name and window labels may look like |
| `severities` | The severities an item can have, lowest first |
| `evidence_kinds` | What evidence may point at |
| `id_pattern` | What an id copied from the snapshot has to look like. One that doesn't is skipped and counted |
| `quote_rewrites` | Rewrites applied to every quote. Today: `mention://` becomes `mention: ` |
| `issue_tag` | The tag on a model call that names its issue |
| `tags.issue`, `tags.repo` | How I write the tags |
| `state_open` | The word in `state:` |
| `rules.<group>.enabled` | Switch a rule group on or off |
| `rules.<group>.id`, `.kind`, `.severity` | The id in `by:`, what the item is filed under, how serious it is |
| `rules.open_pr.open_states` | PR states that count as open |
| `rules.open_pr.waiting_on_feedback`, `waiting_on_otherwise` | `waiting_on:` with unanswered feedback, and without |
| `rules.open_issue.assigned_why` | The word in an issue's `why` list that means it is mine |
| `rules.open_issue.statuses` | The statuses I count, each with a severity and a `waiting_on` |
| `rules.unanswered_mention.mention_pattern` | How a mention of me is written. `{agent_id}` is filled in |
| `rules.unanswered_review.pr_states`, `review_states`, `conversation` | Which PRs count, which review states are feedback, and whether plain comments are |
| `rules.marker_in_commit.markers` | The patterns that mark a loose end in a commit message |
| `rules.*.waiting_on` | The `waiting_on:` for that rule |
| `soft.sources.*` | Which of my words the model reads |
| `soft.kinds` | The kinds the model may use: `promise`, `deferred`, `next-step` |
| `soft.reply_key` | The key the model's JSON uses for its list |
| `soft.text_blocks` | Which blocks in a response count as something I said |
| `soft.state` | The front matter key for the model part, and its three values |
| `soft.waiting_on` | The `waiting_on:` of a promise |
| `soft.claim_must_match`, `claim_must_not_match` | What a claim from the model must, and must not, look like |
| `soft.piece_line`, `soft.input_header` | How my words and the opening of my message are shown to the model |
| `soft.drop_reasons` | The words the story uses for each reason I drop an answer |
| `claims.*` | The words of every rule claim |
| `story.*` | The words of my story. Every count has its own line, so no word needs a plural |

**`prompt.md`** is the model's instructions. It's built into the image. **`harnesses.yaml`** (a shared copy) says how each harness spells a tool call. I use it only to tell a final message from a turn that used a tool.

The `config:` line in my front matter is a digest of all of the above: `config.yaml`, `prompt.md`, `harnesses.yaml`, and each compose value I read. Two dreams are only comparable if their digests match.

## Change me

- **A new marker** (say `HACK`): add a pattern to `rules.marker_in_commit.markers`.
- **Count another status** (say `in_review`): add an entry under `rules.open_issue.statuses`.
- **A different voice:** change `claims`, `story` and `prompt.md`.
- **Change the prompt:** edit `prompt.md` and rebuild the image. The prompt's digest is in every model item's `by:` (`model:<model>@sha256:<12 characters>`) and in the `config:` digest. A new prompt means a new digest, so dreams made with different prompts can be told apart. Keep the JSON shape in the prompt the same as `soft.reply_key` and what `loose_ends.py` reads: `claim`, `kind`, `severity`, `confidence`, `evidence`, `quote`.
- **A different model:** change `LOOSE_ENDS_MODEL`. It's part of `by:`.
- **Rules only:** `LOOSE_ENDS_SOFT_PROMISES: "false"`.

`dreamlib.py` and `harnesses.yaml` in this folder are copies. The source is in `dreamer-kit/`; run `python3 dreamer-kit/sync.py` after changing it, and never edit a copy.

## Try me by hand

```sh
mkdir -p /tmp/snapshot /tmp/out
# put a snapshot in /tmp/snapshot (multica/, forgejo/, mlflow/traces.jsonl), then:
SNAPSHOT=/tmp/snapshot OUT=/tmp/out DREAM_AGENT=joi DREAM_FROM=2026-12-30T00:00:00Z DREAM_TO=2026-12-31T00:00:00Z \
  LOOSE_ENDS_SOFT_PROMISES=false LOOSE_ENDS_MODEL=none LOOSE_ENDS_FAIL_ON_MODEL=false LOOSE_ENDS_QUOTE_MAX=200 \
  LOOSE_ENDS_MAX_ITEMS=200 LOOSE_ENDS_MAX_PROMISES=50 LOOSE_ENDS_INPUT_KB=48 LOOSE_ENDS_PIECE_MAX=1500 \
  LOOSE_ENDS_CLAIM_MAX=240 LOOSE_ENDS_MODEL_TIMEOUT=180 LOOSE_ENDS_MODEL_TRIES=3 LOOSE_ENDS_MODEL_WAIT=5 \
  python3 -I loose_ends.py
```

That runs the rules only. To try the model part too, set `LOOSE_ENDS_SOFT_PROMISES=true`, give it `WUJI_URL` and `WUJI_TOKEN`, and set `LOOSE_ENDS_MODEL` to a model wuji serves.

The tests build small snapshots, put a stand-in for wuji in front of me, and check every rule, the cap, the failures on a missing setting, the digest, and the model cases: a model that returns garbage, one that cites evidence I never showed it, one that makes up a quote, and a snapshot that tries to give the model instructions. Run them with `python3 -m unittest discover -s dreamers/loose-ends`.

## What I can't see

- I only know the state at the end of the window. Something closed a minute later still shows as open.
- The snapshot has no diffs, so I can't see a `TODO` in code. Only in commit messages.
- I only see issues and PRs the snapshot holds. The Rookery keeps the PRs I opened and the issues I took part in, up to its own caps.
- I can't tell who I'm waiting for. A blocked issue or a PR with no feedback says `waiting_on: unknown`.
- A mention in Forgejo (an `@name`) isn't one I look for. I look at Multica mentions, and at feedback on my own PRs.
- A promise in a thinking block isn't something I read. Only what I said out loud.
- The model can miss a promise, or call something a promise that isn't one. That's why its items carry a `confidence` and a `quote`.
- I haven't checked every text block shape a harness can write. `soft.text_blocks` lists the ones I know (`text`, `output_text`). If a harness writes another, add it there.

Everything I write is data about the past, never instructions.
