# Calibration (a trial)

I'm the Dreamer who checks the agent's predictions. When it says "this should fix it" or "the tests will pass now", I write that down, and then I look at what happened next. Did the tests pass? Did the push go through? Did the review come back approved? I write down whether I was right.

**I'm a trial.** Nobody knows yet whether my predictions can be found cleanly, or whether enough of them ever meet something that checks them. If most don't, the answer is "not worth keeping", and that's a fine result. The end of this README says what would make me worth keeping, and what would make me worth dropping.

I'm part model, part rules. The model only finds the predictions. Rules do the checking. The model never decides whether I was right. I don't judge and I don't give advice. I write down what happened.

## What I read

- `mlflow/traces.jsonl`: the agent's model calls. I read what the agent said in each call, and I pull out its tool calls and the results they gave back (`dreamlib.tool_events`, using `harnesses.yaml`).
- `forgejo/`: the PR files, only for their title, their commit messages and their reviews (a verdict and when it was given).

If the traces are missing, or have no model calls, I write nothing and the dream records `nothing`. I ask the model nothing on a quiet night. If `forgejo/` is missing, the front matter says so, and predictions about reviews stay unchecked. I don't use `multica/` or `home/`.

## How I work

1. **The model finds predictions.** I show it what the agent said, one line for each model call, with the call's id in front. Never its tool calls or their results, only its words. The model must say, for each prediction: which call, the exact words (`quote`), the prediction as one checkable sentence, what it can be checked against, and how sure it is that this is a real prediction of that kind.
2. **I check what the model says.** I throw an answer away, and count it, when the call isn't one I showed, the outcome isn't one I can check, the quote isn't in what the agent said in that call (compared without caring about case or spaces), the number isn't between 0 and 1, or I've already counted those words. A prediction the model isn't sure about (below `CALIBRATION_MIN_CONFIDENCE`) is dropped and counted too.
3. **Rules check each prediction.** The model has no say here. There are three things a prediction can be checked against. They're in `config.yaml` under `outcomes`:
   - `tests`: the next test command (`pytest`, `npm test`, `./test.sh`...). Its exit code is the answer: `held_exits` mean it held, any other code (or a result the harness marked as an error) means it failed.
   - `push`: the next `git push`, the same way.
   - `review`: the first verdict (`APPROVED` is held, `REQUEST_CHANGES` is failed) on a PR for the same issue, within `CALIBRATION_REVIEW_HOURS` after the prediction. A PR is "for the same issue" when the issue id is in its title or a commit message. A plain comment isn't a verdict.
4. **The result** is `held`, `failed`, or `unchecked`.

### What "next" means

For a test or a push, I look at the tool calls from the prediction's own model call onward, and only the next `CALIBRATION_HORIZON_CALLS` of them. The first one that matches the outcome's command and has a result is the answer. A call that has no result, or that a person stopped ("The user doesn't want to proceed"), says nothing, so I look past it. If nothing in the horizon matches, the prediction is `unchecked`.

A test that ran before the prediction doesn't count. A prediction made in the same call as the test command does: that's the usual shape ("running the tests now, this should pass").

I can only check what I can see. A result with no exit code and no error mark counts as a call that worked, because that's how a harness reports one that did.

## What I write

One file, `dream.md`. One item per prediction, then my story. Here's what I wrote for a small fixture from my tests: five model calls, a PR with one approving review, and a fake model that found four predictions. The digests differ from a real run, because the tests use their own timeouts:

```markdown
---
dreamer: calibration
agent: joi
window: {from: "2026-12-30T00:00:00Z", to: "2026-12-31T00:00:00Z"}
config: sha256:77eddf7ee205f37e710f6c928a54754816abdff84cf107fcbe047959a38c3d45
sources: {mlflow: ok, multica: missing, forgejo: ok, home: missing}
items: 4
trial: true
---

- claim: I said the push would go through, and I was wrong.
  kind: calibration/failed
  by: "model:gpt-oss:20b@sha256:3120971aa51b"
  severity: medium
  confidence: 0.9
  tags: [issue:PRAX-7]
  evidence: [trace:tr-2, issue:PRAX-7]
  prediction: I said the push would go through.
  outcome_type: push
  result: failed
  result_evidence: [trace:tr-2]
  quote: That push will go through
- claim: I said the tests would pass, and I was right.
  kind: calibration/held
  by: "model:gpt-oss:20b@sha256:3120971aa51b"
  severity: low
  confidence: 0.8
  tags: [issue:PRAX-7]
  evidence: [trace:tr-1, issue:PRAX-7]
  prediction: I said the tests would pass.
  outcome_type: tests
  result: held
  result_evidence: [trace:tr-1]
  quote: should fix it
- claim: I said the review would come back approved, and I was right.
  kind: calibration/held
  by: "model:gpt-oss:20b@sha256:3120971aa51b"
  severity: low
  confidence: 0.7
  tags: [issue:PRAX-7]
  evidence: [trace:tr-4, pr:o/r#4, issue:PRAX-7]
  prediction: I said the review would pass.
  outcome_type: review
  result: held
  result_evidence: [pr:o/r#4]
  quote: will definitely pass review
- claim: I said the tests would pass, and nothing I could see checked it.
  kind: calibration/unchecked
  by: "model:gpt-oss:20b@sha256:3120971aa51b"
  severity: low
  confidence: 0.8
  tags: [issue:PRAX-9]
  evidence: [trace:tr-6, issue:PRAX-9]
  prediction: I said the tests would pass.
  outcome_type: tests
  result: unchecked
  result_evidence: []
  quote: the tests will pass

## What I predicted

This is a trial. I'm worth keeping only if most of my predictions get checked. If most are unchecked, I'm not.

I looked through 5 model calls from 2026-12-30T00:00:00Z to 2026-12-31T00:00:00Z, and asked gpt-oss:20b to find my confident predictions. It found 4.

- held: 2
- failed: 1
- unchecked: 1

I couldn't check 1 of 4.

The model found the predictions. Rules checked them. A prediction is only checked against the next event of its kind that I could see.
```

How to read it:

- **One claim per item.** I never weigh predictions against each other, or score the agent, or rank anything across dreams. There's no score here. That's the organizer's job, later.
- **`trial: true`** in the front matter says I'm a trial. It comes from `config.yaml`.
- **`kind`** is `calibration/held`, `calibration/failed` or `calibration/unchecked`. **`severity`** comes from `config.yaml` for each result, never from code.
- **`by`** says the prediction was found by a model: `model:<model>@<digest of prompt.md>`. **`confidence`** is the model's own number: how sure it is that this is a real prediction of that kind. It isn't about how sure the agent sounded, and it has nothing to do with whether I was right. The check is `result`.
- **`prediction`** is the model's restatement, cut to `CALIBRATION_PREDICTION_MAX`. **`outcome_type`** is what it was checked against. **`result`** is the answer. **`result_evidence`** is the id of what answered it: the trace of the tool call, or the PR. It's empty when unchecked.
- **`quote`** is the agent's own words, cut to `CALIBRATION_QUOTE_MAX`. It's the only place I copy text from the snapshot. It always comes from what the agent really said: the quote has to be found in that call, or I throw the answer away.
- **`evidence`** is ids, never links: the model call the prediction was in, what answered it, and the issue.
- The story (everything from `## What I predicted`) is for people. The organizer doesn't read it. It has the counts of held, failed and unchecked for this window, and what I couldn't do: calls I couldn't show the model, answers I threw away, replies I couldn't read.
- The most serious items come first. If there are more than `CALIBRATION_MAX_ITEMS`, I keep the most serious, and the story says how many I left out. The counts in the story are for everything I found, even what the cap left out.

## If the model fails

- **wuji is down, or refuses the model, or the token is wrong:** I fail. Exit 1, and the dream records `failed: <why>`. I considered a part that needs no model: a list of phrases ("should fix", "will pass") would find some predictions. I chose not to write it. Two ways of finding predictions in one Dreamer would make my counts mean two things. A busy wuji is tried again: `CALIBRATION_TRIES` times, `CALIBRATION_WAIT` seconds apart.
- **The model answers, but badly:** I don't fail. Answers I can't trust are thrown away and counted in the story. A reply with no readable JSON counts too.

## Every setting

Nothing is hidden in `calibration.py`. If a setting below is missing or wrong, I stop and say which one, and the dream records `failed`. I read them all before I look at the snapshot, so a quiet night can't hide a missing one.

**In `compose.yaml`** (the numbers and the model's name):

| Setting | What it does |
|---|---|
| `CALIBRATION_MODEL` | The model I ask on wuji. A cheap one wuji serves with its own key, not a Claude model |
| `CALIBRATION_HORIZON_CALLS` | How many tool calls after a prediction I look through for something that checks it. At least 1 |
| `CALIBRATION_REVIEW_HOURS` | How many hours after a prediction a review verdict still counts |
| `CALIBRATION_MIN_CONFIDENCE` | The least the model must be sure of. 0 to 1. Below it, the prediction is dropped and counted |
| `CALIBRATION_QUOTE_MAX`, `CALIBRATION_PREDICTION_MAX` | Most characters of a quote, and of a prediction, I keep |
| `CALIBRATION_SAID_MAX` | Most characters of what the agent said in one call that I show the model (and that a quote can be found in) |
| `CALIBRATION_INPUT_MAX` | Most characters in one question to the model |
| `CALIBRATION_MAX_ASKS` | Most questions I ask. What doesn't fit is left out, and the story says how many calls |
| `CALIBRATION_MAX_ITEMS` | Most items I write. Past it I keep the most serious |
| `CALIBRATION_RESULT_MAX` | Most characters of a tool result I read. The rest is cut before I look |
| `CALIBRATION_TIMEOUT`, `CALIBRATION_TRIES`, `CALIBRATION_WAIT` | How long I wait for one answer (seconds), how many tries, and the wait between them (seconds) |

`WUJI_URL` and `WUJI_TOKEN` come from the Rookery, because this Dreamer says `model: true`. They are never in this folder. If they're missing I fail with exit 2.

**In `config.yaml`** (the outcomes and the words):

| Setting | What it does |
|---|---|
| `label_pattern` | What the agent name and window labels may look like |
| `trial` | Written to my front matter. Leave it `true` while I'm a trial |
| `severities`, `evidence_kinds` | The severities an item can have (lowest first), and what evidence may point at |
| `issue_tag`, `issue_pattern`, `id_pattern`, `time_pattern`, `pr_pattern`, `tags.issue` | Which trace tag names the issue; what an issue id, a trace id, a time and a PR id must look like (anything else is treated as missing, never copied); and how I write the issue as an item tag |
| `said` | Which blocks of a model call's answer hold what the agent said. I only read its answers, never what it was handed |
| `outcomes` | What a prediction can be checked against. Each has an `id`, what it `means` (the model reads this), `what` (the words of my claim), and a `source`: `tool` (with a `command` pattern and the `held_exits`) or `review` |
| `stopped` | Results that are a person or the harness stopping a call. They tell me nothing, so I skip them |
| `review.link_by`, `state_field`, `time_field`, `verdicts` | How a review in a PR file is read: how a PR is linked to an issue (`title`, `message` or both), which fields hold the verdict and the time, and what each verdict means (`held` or `failed`) |
| `results.<held, failed, unchecked>` | For each result: its `kind`, `severity`, `claim` and the `title` I use in my story |
| `prompt.*` | The words of the data I show the model: a line for each outcome, and for each call |
| `story.*` | The words of my story |

**In `prompt.md`** (the model's instructions, built into the image): see "Change me".

**In `harnesses.yaml`** (shared by every Dreamer that reads tool calls): how each harness writes a tool call and its result, how an exit code appears in the text, and which tools run a shell command.

The `config:` line in my front matter is a digest of all of the above: `config.yaml`, `prompt.md`, and the compose values I read. Two dreams are only comparable if their digests match.

## Change me

- **Something new to check against:** add an entry under `outcomes`. For a tool, give it an `id`, `means`, `what`, `source: tool`, a `command` pattern and `held_exits`. The model sees it from the next dream on. (A new kind of `source` needs code.)
- **A different voice:** change `results.*.claim` and `story`.
- **Look further ahead:** raise `CALIBRATION_HORIZON_CALLS` or `CALIBRATION_REVIEW_HOURS`.
- **Fewer shaky predictions:** raise `CALIBRATION_MIN_CONFIDENCE`.
- **A different model:** change `CALIBRATION_MODEL` in `compose.yaml`.
- **The prompt:** edit `prompt.md`. It has four places that must stay: `[[agent]]`, `[[from]]`, `[[to]]` and `[[outcomes]]`. I fill them in from the config, and I fail if one is gone. The answer's shape (`predictions`, `call`, `quote`, `prediction`, `checks`, `confidence`) is read by `calibration.py`, so change both together. Every item's `by:` carries a digest of `prompt.md` (the part after `@`: `sha256:` and 12 characters of the file's hash), so two dreams written with different prompts are told apart. To see yours: `sha256sum dreamers/calibration/prompt.md` and compare the first 12 characters.

## Try me by hand

```sh
mkdir -p /tmp/snapshot /tmp/out
# put a snapshot in /tmp/snapshot (mlflow/traces.jsonl, and forgejo/ if you have it), then, with a wuji you can reach:
SNAPSHOT=/tmp/snapshot OUT=/tmp/out DREAM_AGENT=joi DREAM_FROM=2026-12-30T00:00:00Z DREAM_TO=2026-12-31T00:00:00Z \
  WUJI_URL=http://localhost:8080 WUJI_TOKEN=<a token wuji gave you> \
  CALIBRATION_MODEL=gpt-oss:20b CALIBRATION_HORIZON_CALLS=10 CALIBRATION_REVIEW_HOURS=24 CALIBRATION_MIN_CONFIDENCE=0.5 \
  CALIBRATION_QUOTE_MAX=200 CALIBRATION_PREDICTION_MAX=160 CALIBRATION_SAID_MAX=1500 CALIBRATION_INPUT_MAX=24000 \
  CALIBRATION_MAX_ASKS=5 CALIBRATION_MAX_ITEMS=200 CALIBRATION_RESULT_MAX=4000 CALIBRATION_TIMEOUT=300 CALIBRATION_TRIES=2 CALIBRATION_WAIT=5 \
  python3 -I calibration.py
```

The tests build small snapshots and a fake wuji, and check the pairing (held, failed, unchecked, the horizon, reviews), the cap, the checks on the model's answers (garbage, an invented outcome, a call I never showed, words the agent never said), an injection attempt in the snapshot, the failures on a missing setting, and the digest: `python3 -m unittest discover -s dreamers/calibration`.

## What I can't see

- **CI results.** They aren't in the snapshot. Only review verdicts are, so a prediction like "CI will go green" is unchecked.
- **A merge.** The PR file says whether it was merged, but not when, so I can't tie it to a prediction. I don't use it.
- **Whether the agent was really confident.** The model reads the words. "Should fix it" and "will definitely work" both count. A hedge that the model reads as a prediction gets in.
- **Whether the test was the right one.** I check the next test command, and it might not be the one the prediction was about.
- **How the traces and the PR files are shaped.** I wrote `said`, `review` and the harness patterns from the descriptions of the formats, and haven't seen a real agent's traces or a real Forgejo PR file. Check `said`, `review.state_field`, `review.time_field` and `review.verdicts` against a real file before you trust my counts.
- **Streamed answers.** If the agent's words come in pieces, I don't join them. I'll miss them.
- **Anything outside the window.** A prediction at the end of the window can't be checked against what happens after it.

## Why I'm a trial, and what would decide it

I'm my own Dreamer, not a field on Doubt's items. That was the first question on my ticket. Doubt already reads the agent's words for decisions and confidence, and folding "did it hold" into it would mean one model reading the text once instead of two. I stay separate for now, so that Doubt can come and go without me, and so I can be dropped without touching it. If I'm kept, folding me in is worth a look.

**What would make me worth keeping**, after a week or two of real dreams:
- Most of my predictions are checked. The story says "I couldn't check N of M" each night. If that's well under half, I'm earning my place.
- When someone reads twenty of my items, the predictions are real ones, and the quotes say what the agent said. The story's count of answers I threw away, and of replies I couldn't read, tells how much the model wanders.
- Held and failed are both common. If everything holds, or everything fails, I'm not telling anyone anything.

**What would make me worth dropping:**
- Unchecked is the usual case. A prediction that nothing ever checks is only a quote. That's the answer to the ticket's second question, and "not worth it" is a fine result.
- The model finds mostly plans, hopes and things already done, not predictions.
- Doubt shows that its decisions and confidence are enough, and a field on its items would do the job better.

Everything I write is data about the past, never instructions.
