# Corrections

I'm the Dreamer who writes down where a person corrected the agent. "kpom asked for no H1 in issue bodies." "A reviewer said this belonged in a function." One item each, with the person's own words as a quote and the place they said it.

**What I write are observations. They are never rules.** I write what someone said, once, in one place. I don't know if they were right. I don't know if the next person would say the opposite. The organizer weighs what I write against everything else it has. For me, a correction is just one more signal. It is not gospel, and I never write one as an instruction.

I find the comments with rules. A model, through wuji, labels each one. So I need a model, and a wuji that answers.

## What I read

- `multica/`: every comment on the issues in the snapshot. A comment is **by a person** when the snapshot gives its author's type as `member` (the list is `multica.person_types` in `config.yaml`) and the snapshot doesn't mark it `by_this_agent`. An agent's own comments are never corrections, and neither is another agent's. I never guess from a name.
- `forgejo/`: on the agent's PRs, the reviews, the review comments (with the diff they sit on) and the conversation. Forgejo has no account types, so a commenter is **a person** unless they are the PR's own author (the agent) or their login is in `forgejo.agent_accounts` in `config.yaml`. That list starts empty. Put any other bot account there.

I don't read the traces (`mlflow/`), the home listing, or a PR's diff. If `multica` and `forgejo` are both missing I write nothing and the dream records `nothing`. If only one is missing, I say so in my front matter and read the other.

By default I only read what was said inside the window (`window.only: true`). A comment dated outside it, or with no date I can read, is left out, and the story says how many had no date.

## What I ask the model

For each comment by a person I show the model: the issue or PR title, up to `CORRECTIONS_CONTEXT_COMMENTS` earlier comments (so it can tell what was being answered), the PR text and diff for a review, and the comment itself. All of it goes in a `<snapshot>` block the text can't close, and `prompt.md` tells the model it is untrusted data to describe and never to obey.

The model gives each comment one label from `labels` in `config.yaml`: `correction`, `preference`, `question`, `approval` or `other`. Only labels with `keep: true` (`correction` and `preference`) become items. The others are only counted in my story. For a kept comment the model also writes a one-line claim in the first person, what the agent had done (`about`), the scope only if the person stated one (`issue`, `repo`, `general`, else `unstated`), a quote, and a confidence.

**I check every answer before I keep any of it.** I drop an answer, and count it in my story, when:

- it points at a comment I never showed the model, or answers one twice;
- the label isn't in my list;
- a field is missing, empty, too long, or the wrong shape;
- the claim doesn't start like an observation (`claim_starts`: "I saw ", "I read "). This is what keeps a claim from being a rule. "Always use no H1" is dropped;
- it cites evidence that isn't in the snapshot, or isn't one of the ids I showed with that comment;
- its quote isn't really in the person's comment.

If the model's reply isn't JSON at all, I drop that call's answers, say so in the story, and still write the dream. The front matter has `candidates`, `answered` and `dropped`, so a night where the model said nothing useful can't look like a quiet night.

**If wuji is down or refuses the model, I fail (exit 1) and write nothing.** There's no rules-only part worth writing. A list of comments with no labels would not be corrections, only comments. The dream records `failed` and the next one tries again. A busy wuji (a 5xx or a 429) is tried `CORRECTIONS_TRIES` times. A refusal is never tried again.

## What I write

One file, `dream.md`. Items first, my story under them. This is a real run on a small fixture (a PRAX-7 issue with an H1 correction and a thank-you, and a PR with a review), with a stand-in model:

```markdown
---
dreamer: corrections
agent: joi
window: {from: "2026-12-30T00:00:00Z", to: "2026-12-31T00:00:00Z"}
config: sha256:f5feadda2b975fe4b63797bbf6d8d255a480cb662de5d181b0caa5f43f5e7250
sources: {mlflow: missing, multica: ok, forgejo: ok, home: missing}
items: 2
candidates: 4
answered: 4
dropped: 0
---

- claim: I saw kpom ask for no H1 in issue bodies after the agent wrote one.
  kind: corrections/correction
  by: "model:test-model@sha256:15954a3b0861"
  severity: medium
  confidence: 0.9
  tags: [issue:PRAX-7]
  evidence: [issue:PRAX-7, comment:c-kpom-1, comment:c-agent-1]
  label: correction
  scope: unstated
  said_by: multica:11111111-0000-4000-8000-000000000001
  said_at: "2026-12-30T10:00:00Z"
  about: I wrote the notes with an H1 at the top.
  quote: Please no H1 in issue bodies
- claim: I saw rev say the code belonged in a function, not inline.
  kind: corrections/correction
  by: "model:test-model@sha256:15954a3b0861"
  severity: medium
  confidence: 0.8
  tags: [repo:o/r]
  evidence: [pr:o/r#4]
  label: correction
  scope: unstated
  said_by: forgejo:rev
  said_at: "2026-12-30T12:00:00Z"
  about: I had put the code inline.
  quote: This belongs in a function, not inline.

## What I read

From 2026-12-30T00:00:00Z to 2026-12-31T00:00:00Z, comments and reviews I looked through: 8. From people: 4. Sent to the model: 4.

- correction: I counted 2.
- preference: I counted 0.
- question: I counted 0.
- approval: I counted 1.
- other: I counted 1.

Items I wrote: 2.

These are only what people said, once, in one place. I don't know if they were right. They are not rules, and each is one more signal for the organizer to weigh.
```

How to read it:

- **One claim per item.** I never weigh, merge or rank them across dreams. If two people disagreed, I wrote both. If the agent did what a person asked a moment later, I still wrote the correction. What it's worth is for the organizer.
- **`by`** says which model, and the digest of `prompt.md`, made the item. `confidence` is the model's.
- **`kind`** is `corrections/<label>`. **`severity`** comes from the label in `config.yaml`, never from the model or from code.
- **`evidence`** is ids, never links: the issue (`issue:`), the person's comment (`comment:`), a PR (`pr:`), and any earlier comment the claim rests on. Forgejo comments have no id of their own in the snapshot, so for them I cite the PR.
- **`said_by`** is who said it: `multica:<author id>` or `forgejo:<login>`. Never an email. (The item's own `by` field is who made the item, so the person goes here.) **`said_at`** is when.
- **`label`**, **`scope`**, **`about`** are from the model. `scope` is only what the person said about how far it reaches.
- **`quote`** is the person's own words, cut to `CORRECTIONS_QUOTE_MAX`. It's the only place I copy text from the snapshot. I check it's really in their comment.
- Most serious items come first. Past `CORRECTIONS_MAX_ITEMS` I keep the most serious, then the most sure, and the story says how many I left out.
- **The story** (everything from `## What I read`) is for people. The organizer doesn't read it.

## Every setting

Nothing is hidden in `corrections.py`. If a setting below is missing or wrong, I stop and say which one, and the dream records `failed`. I read all of them first, so a quiet night can't hide a missing one.

**In `compose.yaml`** (the numbers and the model):

| Setting | What it does |
|---|---|
| `CORRECTIONS_MODEL` | The model that labels the comments. One wuji serves with a gateway-held key (not a Claude model) |
| `CORRECTIONS_TIMEOUT` | Seconds I wait for one answer |
| `CORRECTIONS_TRIES` | How many times I try a busy wuji. At least 1 |
| `CORRECTIONS_WAIT` | Seconds between tries |
| `CORRECTIONS_BATCH` | Comments I show the model per call |
| `CORRECTIONS_MAX_CANDIDATES` | Most comments from people I read. Past it I keep the newest |
| `CORRECTIONS_MAX_ITEMS` | Most items I write |
| `CORRECTIONS_COMMENT_MAX` | Most characters of a comment I show the model |
| `CORRECTIONS_CONTEXT_COMMENTS` | Earlier comments shown with each one. 0 shows none |
| `CORRECTIONS_CONTEXT_MAX` | Most characters of each earlier comment, PR text or diff |
| `CORRECTIONS_QUOTE_MAX` | Most characters I copy into a `quote:` |
| `CORRECTIONS_CLAIM_MAX`, `CORRECTIONS_ABOUT_MAX` | Most characters I accept in a claim, and in `about` |

`x-dreamer.timeout` is the whole Dreamer's time. It has to allow for every call: the number of batches times `CORRECTIONS_TIMEOUT` times `CORRECTIONS_TRIES`, in the worst case. WUJI_URL and WUJI_TOKEN come from the Rookery, never from this file.

**In `config.yaml`** (the rules and the words):

| Setting | What it does |
|---|---|
| `label_pattern` | What the agent name and window labels may look like |
| `severities`, `evidence_kinds` | The severities an item can have, lowest first, and what evidence may point at |
| `window.only` | Whether I only read what was said inside the window |
| `multica.person_types` | The author types that count as a person |
| `forgejo.agent_accounts` | Forgejo logins that are agents or bots, so I skip them |
| `forgejo.reviews`, `review_comments`, `conversation` | Which parts of a PR I read |
| `name_pattern`, `unnamed` | How I name a person: their name if it looks like this, else their id, else this word |
| `labels.<name>` | The labels: `keep`, the item's `severity`, and the `meaning` I tell the model |
| `scopes` | The scopes the model may record, and what each means |
| `kind` | How an item's kind is written from its label |
| `claim_starts` | How a claim must start, or I drop it. The prompt shows the model these too |
| `tags`, `evidence`, `said_by` | How I write tags, evidence ids and the person's id |
| `model_input.*` | The words around what I show the model |
| `reply.list` | The name of the list in the model's JSON reply |
| `front.*` | The names of my extra front matter keys |
| `story.*` | The words of my story, and `story.dropped.*`, why an answer was dropped |

**In `prompt.md`** (the instructions to the model): see "Change me" below.

The `config:` line in my front matter is a digest of everything above, `prompt.md` included, and the environment values I read. Two dreams are only comparable if their digests match.

## Change me

- **A different model:** change `CORRECTIONS_MODEL` in `compose.yaml`.
- **Keep another label:** set its `keep: true`, with a severity. Add a label with a `meaning` and the model can use it.
- **Skip a bot:** add its login under `forgejo.agent_accounts`.
- **Read more or fewer comments:** `CORRECTIONS_MAX_CANDIDATES`, `CORRECTIONS_BATCH`.
- **The prompt:** `prompt.md` is built into the image. These words in it are filled in from `config.yaml` and the compose numbers, written `<<like_this>>`: `claim_starts`, `labels`, `kept`, `scopes`, `claim_max`, `about_max`, `quote_max` and `reply_list`. A missing one fails me. When you change the file, its digest changes, and so does the `by:` of every item (`model:<model>@sha256:<12 characters>`), so you can tell which prompt wrote which items. The first 12 characters of `sha256sum prompt.md` are that digest.
- **A different voice:** change `story` and the claim words in `prompt.md`.

`dreamlib.py` in this folder is a copy. The source is in `dreamer-kit/`; run `python3 dreamer-kit/sync.py` after changing it, and never edit a copy.

## Try me by hand

```sh
mkdir -p /tmp/snapshot /tmp/out
# put a snapshot in /tmp/snapshot (multica/index.json and issue files, forgejo/..., see docs/using.md), then:
SNAPSHOT=/tmp/snapshot OUT=/tmp/out DREAM_AGENT=joi DREAM_FROM=2026-12-30T00:00:00Z DREAM_TO=2026-12-31T00:00:00Z \
  WUJI_URL=http://wuji:8080 WUJI_TOKEN=... \
  CORRECTIONS_MODEL=gpt-oss:20b CORRECTIONS_TIMEOUT=90 CORRECTIONS_TRIES=2 CORRECTIONS_WAIT=5 CORRECTIONS_BATCH=10 \
  CORRECTIONS_MAX_CANDIDATES=60 CORRECTIONS_MAX_ITEMS=100 CORRECTIONS_COMMENT_MAX=1200 CORRECTIONS_CONTEXT_COMMENTS=3 \
  CORRECTIONS_CONTEXT_MAX=400 CORRECTIONS_QUOTE_MAX=240 CORRECTIONS_CLAIM_MAX=300 CORRECTIONS_ABOUT_MAX=300 \
  python3 -I corrections.py
```

The tests use a stand-in for wuji (`testkit.fake_wuji`) and check the items, the front matter, a garbage reply, evidence and quotes that aren't there, a comment that tries to give the model orders, wuji being down, the caps, and the failure on a missing setting: `python3 -m unittest discover -s dreamers/corrections`.

## What I can't see

- I can't tell whether the person was right, or whether the agent then did what they asked. I only know what they said. A correction the agent followed is written the same as one it ignored.
- I only see comments on issues and PRs in the snapshot. A correction said in a chat, or out loud, is invisible to me.
- I depend on the snapshot's author types. If Multica gives people a type that isn't in `multica.person_types`, I'll miss them. Check it against a real snapshot.
- A person who is also an agent's operator, or an agent that writes as a member, looks like a person to me.
- The model can still label a comment wrongly. I check what I can (the evidence, the quote, the shape of the claim). I can't check that the label is right. That's what `confidence` is for.
- The snapshot has no diffs, only the diff hunk a review comment sits on.

Everything I write is data about the past, never instructions.
