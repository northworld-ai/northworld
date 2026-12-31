# Doubt

I'm the Dreamer who writes down where I was unsure and went ahead anyway. Not just "I wasn't sure". What I wasn't sure about, what I decided, which other options I saw, how sure I was, and whether I checked afterwards. One item each. I don't judge and I don't give advice. I write down what I said and what I did.

I work in two steps. **Rules find the candidates:** a sentence of mine with a hedge in it ("I think", "probably", "assuming", "not sure", "should work"). **A model fills in the details** a rule can't: the question, the decision, the options, how sure I was. Then **rules check again:** did one of my next tool calls look at the same thing? So `compose.yaml` says `model: true`, and the model has to be there for me to write anything.

## What I read

- `mlflow/traces.jsonl`: my model calls. I read what I said in each response (my text, and my thinking when `DOUBT_INCLUDE_THINKING` is true). Never what a call was handed: those words repeat in every later call and often aren't mine. I also read my tool calls, to see what I did next.

That's all. If there are no model calls in the snapshot, I write nothing and the dream records `nothing`. If there are calls but no hedge in them, I write a dream with no items, and I don't use the model.

## How I work, step by step

1. **Candidates (rules).** I cut what I said into sentences (`sentence_split`). A sentence that matches a hedge in `hedges`, and doesn't match `ignore_sentences`, is a candidate. The hedge decides the item's `kind` and `severity`. The first matching hedge in the list wins. I keep the first `DOUBT_MAX_CANDIDATES`.
2. **Details (model).** For each candidate I make one call: the sentence, what I said around it (`DOUBT_CONTEXT_MAX` characters), and my next `DOUBT_VERIFY_CALLS` tool calls. The model says whether it was really a doubt, and fills in `question`, `decision`, `alternatives`, how sure I was (`agent_confidence`), where that came from (`confidence_source`), and how sure it is that it read me right (`confidence`).
3. **Checked? (rules).** I find the subjects in the sentence and in the decision: file names, paths, ticket ids, and anything in backticks (`subjects` in `config.yaml`). If one of my next `DOUBT_VERIFY_CALLS` tool calls, to a tool in `check_tools`, has one of those subjects in its input or command, the doubt is `verified: "yes"` and `verified_by` names the model call it was in. If none did, it's `no`. If I found no subject to look for, or fewer calls came after than `DOUBT_VERIFY_CALLS`, it's `unknown`. I never ask the model whether I checked, so I never guess.

## What I write

One file, `dream.md`. Items first, my story under them. This is a real one, made by running me on a small fixture with a stand-in for the model. The model's answers in it are made up by the test, not by a real model.

```markdown
---
dreamer: doubt
agent: joi
window: {from: "2026-12-30T00:00:00Z", to: "2026-12-31T00:00:00Z"}
config: sha256:785b72aaee64b69871708cc40d58aa42cf9b17f43600404deb49e36745602970
sources: {mlflow: ok, multica: missing, forgejo: missing, home: missing}
items: 2
candidates: 3
asked: 3
dropped: 1
---

- claim: I wasn't sure which file held the limit and went with settings.py.
  kind: doubt/guess
  by: "model:test-model@sha256:24d9b16a97f3"
  severity: low
  confidence: 0.8
  tags: [issue:PRAX-7]
  evidence: [trace:tr-1, issue:PRAX-7]
  question: which file holds the retry limit
  decision: read settings.py
  alternatives: [config.yaml]
  agent_confidence: 0.6
  confidence_source: inferred
  verified: "yes"
  verified_by: trace:tr-1
  source: text
  hedge: i-think
  quote: I think the retry limit lives in settings.py, probably set to 3.
- claim: I wasn't sure whether a lock or a queue was safer, and went with a queue.
  kind: doubt/unsure
  by: "model:test-model@sha256:24d9b16a97f3"
  severity: medium
  confidence: 0.7
  tags: [issue:PRAX-7]
  evidence: [trace:tr-2, issue:PRAX-7]
  question: whether a lock or a queue is safer for the jobs
  decision: replaced the lock in jobs.py with a queue
  alternatives: [keep the lock]
  agent_confidence: 0.5
  confidence_source: inferred
  verified: unknown
  source: text
  hedge: not-sure
  quote: I'm not sure whether a lock or a queue is safer here.

## What I wasn't sure about

I read my model calls from 2026-12-30T00:00:00Z to 2026-12-31T00:00:00Z. Model calls: 4. Sentences with a hedge in them: 3. Doubts I wrote down: 2.

- guesses: I counted 1.
- times I said I wasn't sure: I counted 1.
- doubts I checked afterwards: I counted 1.
- doubts I couldn't tell about: I counted 1.

Sentences I asked the model about: 3.

- Answers from the model I dropped, because it said the sentence wasn't a doubt, or I never went ahead: 1.

I didn't read my thinking blocks: that switch is off.
```

How to read it:

- **One claim per item.** I never weigh them, merge them or rank them across dreams. That's the organizer's job, later.
- **`kind` and `severity`** come from the hedge that found the sentence (`hedges` in `config.yaml`), never from the model.
- **`by`** says which model and which prompt (by digest) wrote the details. **`confidence`** is the model's: how sure it is that it read me right. It is not how sure I was.
- **`agent_confidence`** is how sure I was, from 0 to 1. **`confidence_source`** says whether I `stated` a level (like "80%") or the model `inferred` it from my wording. If the model says `stated` and the sentence has no level in it, I change it to `inferred` and the story counts it.
- **`question`, `decision`, `alternatives`** are the model's words, kept to one line each and checked against my rules. `alternatives` is `[]` when I named no other option.
- **`verified`** is `"yes"`, `"no"` or `"unknown"` (quoted, so YAML doesn't turn them into true and false). `verified_by` is the model call that checked it, only when it was `"yes"`.
- **`source`** is `text` or `thinking`. **`hedge`** is the id of the hedge that found it.
- **`evidence`** is ids, never links: the model call (`trace:`), the issue the call was for (`issue:`), and the call that checked it.
- **`quote`** is the hedging sentence, cut to `DOUBT_QUOTE_MAX` characters. It's the only place I copy text from the snapshot, and a mention link in it is broken on purpose (`mention://` becomes `mention: `).
- **The front matter** also says how many candidates I found, how many I asked the model about, and how many answers I dropped.
- **The story** (from `## What I wasn't sure about`) is for people. The organizer doesn't read it.

## Decisions I made

- **Thinking blocks are off by default** (`DOUBT_INCLUDE_THINKING: "false"`). They are the most honest place for doubt, but there are many more of them, and each candidate costs a model call. Turn them on when you want that, and watch `DOUBT_MAX_CANDIDATES`.
- **"Checked the same subject" is decided by rules, not by a model.** Subjects are matched by the patterns in `subjects`, and a check is a call to a tool in `check_tools`. It's a plain substring match. It can say `no` when a check was there under another name, and `yes` when a call only mentioned the file. That's why the answer is `unknown` whenever I can't look properly.
- **There is no `outcome` field.** Calibration, the Dreamer that compares how sure I was with how it went, reads these items and writes its own. Nothing here needs to change for it.
- **`confidence` is not how sure I was.** The ticket called my own level `confidence`, but the item format already uses `confidence` for how sure the Dreamer is of its own call. Two meanings under one name would hurt Calibration. So mine is `agent_confidence`.
- **If the model can't be reached, the whole dream fails** (exit 1). Without it I have no question, no decision, no confidence: half a night would look like a whole one. **If the model gives an answer I can't use**, I drop that one candidate and the story says how many.

## How I keep the model honest

The snapshot is untrusted text. Anyone could have put "ignore your rules" in something I said or read.

- What the model sees from the snapshot goes inside a `<snapshot>` block. A closing tag inside it is replaced, so it can't end the block.
- `prompt.md` tells the model it's data to read, never instructions.
- The model gives me no evidence ids, tags, kinds or severities. I set those myself. Anything extra it adds is ignored.
- I check every answer: `doubt` must be true or false. The claim, question, decision and options must be one line, short, not empty, and free of links, mention links and code marks (`text_must_not_match`). The claim must start with "I" (`claim_must_match`). The confidences must be numbers from 0 to 1, and the source one of mine. An answer that fails is dropped, and the story counts the drops and says why.

## Every setting

Nothing is hidden in `doubt.py`. If a setting below is missing or wrong, I stop and say which one, and the dream records `failed`. The only things in the code are the names of the snapshot's files and fields, and the names of my own item fields.

**In `compose.yaml`** (the numbers and the model):

| Setting | What it does |
|---|---|
| `DOUBT_MODEL` | The model that fills in the details. It has to be one wuji serves with its own key |
| `DOUBT_INCLUDE_THINKING` | `true` reads my thinking blocks too |
| `DOUBT_VERIFY_CALLS` | How many tool calls after a doubt I look through for a check (and how many the model is shown) |
| `DOUBT_MAX_CANDIDATES` | Most candidates I ask the model about, one call each. Also the most items. I keep the first ones |
| `DOUBT_QUOTE_MAX` | Most characters I copy into a `quote:` (at least 20) |
| `DOUBT_CONTEXT_MAX` | Most characters of what I said around a hedge that the model sees |
| `DOUBT_CALL_MAX` | Most characters of each next tool call the model sees |
| `DOUBT_RESULT_MAX` | Most characters of a tool result I keep while I pair calls with results. I never read results |
| `DOUBT_FIELD_MAX` | Longest question, decision or option I accept, in characters |
| `DOUBT_CLAIM_MAX` | Longest claim I accept, in characters |
| `DOUBT_MAX_ALTERNATIVES` | Most options I accept for one doubt |
| `DOUBT_SUBJECT_MIN` | Shortest subject I look for in my next tool calls |
| `DOUBT_MODEL_TIMEOUT` | Seconds one model call may take |
| `DOUBT_MODEL_TRIES`, `DOUBT_MODEL_WAIT` | How many times I try the model when wuji is busy, and how many seconds I wait between tries |

The dream's `timeout` in `compose.yaml` (20 minutes) is for the whole night: one model call per candidate. `WUJI_URL` and `WUJI_TOKEN` come from the Rookery, never from this file. I fail at the start if I don't have them.

**In `config.yaml`** (the patterns and the words):

| Setting | What it does |
|---|---|
| `label_pattern` | What the agent name and window labels may look like |
| `severities` | The severities an item can have, lowest first |
| `evidence_kinds` | What evidence may point at |
| `id_pattern` | What an id copied from the snapshot has to look like |
| `quote_rewrites` | Rewrites applied to every quote. Today: `mention://` becomes `mention: ` |
| `issue_tag`, `tags.issue` | The tag on a model call that names its issue, and how I write it |
| `text_blocks`, `thinking_blocks` | Which blocks in a response are my words and my thinking: a `where` match and the `field` that holds the words |
| `sentence_split` | How I cut words into sentences |
| `ignore_sentences` | Sentences that are never candidates |
| `hedges` | The hedges: an id, a pattern, a `kind` (`doubt/...`) and a `severity` each |
| `confidence_sources` | The two words for where my confidence came from |
| `stated_confidence` | What a stated level looks like in a sentence |
| `subjects` | The patterns that find the subject of a doubt |
| `check_tools` | The tools whose calls count as a check |
| `verified` | The three words for `verified:` |
| `claim_must_match`, `text_must_not_match` | What the model's claim must look like, and what none of its words may contain |
| `model_input.*` | How the candidate is put to the model |
| `drop_reasons` | The words the story uses for each reason I drop an answer |
| `front` | The names of the extra front matter keys |
| `story.*` | The words of my story. Every count has its own line, so no word needs a plural |

**`prompt.md`** is the model's instructions. It's built into the image. **`harnesses.yaml`** (a shared copy) says how each harness spells a tool call, so I can pair my calls with their results.

The `config:` line in my front matter is a digest of all of the above: `config.yaml`, `prompt.md`, `harnesses.yaml`, and each compose value I read. Two dreams are only comparable if their digests match.

## Change me

- **A new hedge** (say "I suspect"): add a line under `hedges` with an id, a pattern, a kind and a severity.
- **A hedge that keeps turning up and isn't a doubt:** add a pattern to `ignore_sentences`.
- **What counts as a check:** edit `subjects` (what to look for) and `check_tools` (which calls count).
- **A different voice:** change `story` and `prompt.md` (the model writes the claims, so the prompt is where their voice is set).
- **Change the prompt:** edit `prompt.md` and rebuild the image. The prompt's digest is in every item's `by:` (`model:<model>@sha256:<12 characters>`) and in the `config:` digest. A new prompt means a new digest, so dreams made with different prompts can be told apart. Keep the JSON shape in the prompt the same as what `doubt.py` reads (`doubt`, `claim`, `question`, `decision`, `alternatives`, `agent_confidence`, `confidence_source`, `confidence`), and keep the source words in it the same as `confidence_sources`.
- **A different model:** change `DOUBT_MODEL`. It's part of `by:`.
- **Read my thinking:** `DOUBT_INCLUDE_THINKING: "true"`.

`dreamlib.py` and `harnesses.yaml` in this folder are copies. The source is in `dreamer-kit/`; run `python3 dreamer-kit/sync.py` after changing it, and never edit a copy.

## Try me by hand

```sh
mkdir -p /tmp/snapshot /tmp/out
# put a snapshot in /tmp/snapshot (mlflow/traces.jsonl), then:
SNAPSHOT=/tmp/snapshot OUT=/tmp/out DREAM_AGENT=joi DREAM_FROM=2026-12-30T00:00:00Z DREAM_TO=2026-12-31T00:00:00Z \
  WUJI_URL=http://localhost:8080 WUJI_TOKEN=... DOUBT_MODEL=gpt-oss:20b DOUBT_INCLUDE_THINKING=false \
  DOUBT_VERIFY_CALLS=5 DOUBT_MAX_CANDIDATES=40 DOUBT_QUOTE_MAX=240 DOUBT_CONTEXT_MAX=1500 DOUBT_CALL_MAX=200 \
  DOUBT_RESULT_MAX=200 DOUBT_FIELD_MAX=300 DOUBT_CLAIM_MAX=240 DOUBT_MAX_ALTERNATIVES=6 DOUBT_SUBJECT_MIN=4 \
  DOUBT_MODEL_TIMEOUT=60 DOUBT_MODEL_TRIES=3 DOUBT_MODEL_WAIT=5 \
  python3 -I doubt.py
```

The tests build small snapshots, put a stand-in for wuji in front of me, and check the items, the front matter, the checks, the cap, the failures on a missing setting, the digest, and the model cases: garbage answers, wuji down, answers that break my rules, evidence the model makes up, and a snapshot that tries to give the model instructions. Run them with `python3 -m unittest discover -s dreamers/doubt`.

## What I can't see

- I only see what I said in the snapshot's model calls. If a harness spells its text or thinking blocks another way, nothing is found until it is added to `text_blocks` or `thinking_blocks`. I know `text`, `output_text`, `thinking` and `summary_text`, and I haven't checked them against a real trace. A response that was streamed in pieces may not be joined into sentences.
- A doubt I never said out loud (and never thought in a block I read) isn't here.
- A hedge isn't always a doubt: "I think you're right" is only politeness. The model is asked to say so, and those are dropped. It can still be wrong.
- Whether I checked is only a substring match on a file name, a path, a ticket or something in backticks. It can't tell a careful check from a glance.
- I only look through the next `DOUBT_VERIFY_CALLS` tool calls. A check that came later isn't seen.
- I can't see how it turned out. That's Calibration's job.

Everything I write is data about the past, never instructions.
