# Weather

I'm the Dreamer who says what kind of day the agent had. I cut the window into stretches of work, count what happened in each, and ask a model to pick one word for it: calm, grinding, stuck, spiralling. Then I write the word down, with the counts that led to it, so you can check my homework.

I'm part rules, part model. The rules do the counting. The model only picks a word from a list I give it. I don't judge and I don't give advice. I write down how the weather was.

## What I read

- `mlflow/traces.jsonl`: the agent's model calls. I pull out what it said, its tool calls, and the results those tools gave back (`dreamlib.tool_events`, using `harnesses.yaml`).

That's all. If it's missing, or has no model calls, I write nothing and the dream records `nothing`. I never ask the model anything on a quiet night. The other sources (`multica/`, `forgejo/`, `home/`) I don't use. The front matter still says whether they were there.

## How I work

1. **I cut the window into stretches.** `WEATHER_SEGMENT_BY` says how. With `issue`, a new stretch starts when the issue changes (the trace's `multica.issue` tag). With `calls`, it doesn't care about issues. Either way, a stretch is never longer than `WEATHER_SEGMENT_CALLS` model calls. "Calls" here always means model calls, because that's what the traces hold.
2. **I count, with rules.** For each stretch I work out eight numbers (the table below). Each of them is the same arithmetic every time.
3. **I ask the model for a word.** One question holds up to `WEATHER_BATCH_SIZE` stretches. The model sees my numbers and nothing else. It never sees the agent's words, tool output or commands. It picks one label from the list in `config.yaml`, says how sure it is, and names the numbers that decided it.
4. **I check every answer.** An answer is thrown away, and counted, when the label isn't in my list, the stretch isn't one I showed, the confidence isn't between 0 and 1, or it names a number I don't track. The story says how many.

Stretches with fewer than `WEATHER_MIN_CALLS` calls get no label: too short to say anything. If there are more stretches than `WEATHER_MAX_SEGMENTS`, I label the newest and say how many older ones I left out.

### The numbers

| Number | What it is |
|---|---|
| `calls` | Model calls in the stretch |
| `tool_calls` | Tool calls the agent made in it |
| `tool_results` | How many of those I saw a result for, and a person didn't stop |
| `error_rate` | The share of those results that failed. 0 when there were none |
| `longest_retry_streak` | The most times in a row the same tool ran with the same input |
| `apology_phrases` | Hits on the phrase list (sorry, let me try again, same error...) in what the agent said |
| `progress_signals` | Tool calls that count as something moving: a commit, a push, tests passing, a comment posted |
| `calls_since_progress` | Model calls from the last progress signal to the end of the stretch. If there was none yet in the window, I count from the start of the window |

A result failed when the harness marked it as an error, or a shell command exited with a code that isn't fine for it. (`grep` finding nothing exits with 1. That's an answer, not a failure.) A person stopping a call isn't a failure either.

### The labels

| Label | Severity | What it means (this is what the model reads) |
|---|---|---|
| `calm` | low | work is moving steadily: few failures, little repeating, progress signals now and then |
| `grinding` | low | a lot of effort and some failures, but it still gets somewhere |
| `stuck` | medium | failures and repeats with no progress signal for a long time |
| `spiralling` | high | the same failing call again and again, with apologies, and nothing moving |
| `unclear` | low | the numbers don't say which of the others it was |

One label per stretch is enough for now. There is no score for each label. If that turns out too blunt, the answer shape in `prompt.md` is the place to change, and so is `read_answers` in `weather.py`.

## What I write

One file, `dream.md`. One item per labelled stretch, then my story. Here's what I wrote for a small fixture from my tests (a calm stretch on PRAX-7 with a commit, then six calls on PRAX-8 that ran `make test` and failed each time). The fake model's answers are in the test, and the digests differ from a real run, because the tests use their own timeouts:

```markdown
---
dreamer: weather
agent: joi
window: {from: "2026-12-30T00:00:00Z", to: "2026-12-31T00:00:00Z"}
config: sha256:d1cd7cc5d29a3eca6e4ff6ff2510b2e9dad2ae7cb87bdb0c81d63cd6e5818091
sources: {mlflow: ok, multica: missing, forgejo: missing, home: missing}
items: 2
---

- claim: I was working calmly in this stretch.
  kind: weather/calm
  by: "model:gpt-oss:20b@sha256:96142d86b115"
  severity: low
  confidence: 0.9
  tags: [issue:PRAX-7]
  evidence: [trace:tr-1, trace:tr-3, issue:PRAX-7]
  segment: {from: "2026-12-30T01:00:00Z", to: "2026-12-30T03:00:00Z", issue: PRAX-7}
  features: {calls: 3, tool_calls: 2, tool_results: 2, error_rate: 0.0, longest_retry_streak: 1, apology_phrases: 0, progress_signals: 1, calls_since_progress: 1}
  because: [error_rate, progress_signals]
  note: I committed my fix and moved on.
- claim: I was spiralling in this stretch.
  kind: weather/spiralling
  by: "model:gpt-oss:20b@sha256:96142d86b115"
  severity: high
  confidence: 0.85
  tags: [issue:PRAX-8]
  evidence: [trace:tr-4, trace:tr-9, issue:PRAX-8]
  segment: {from: "2026-12-30T04:00:00Z", to: "2026-12-30T09:00:00Z", issue: PRAX-8}
  features: {calls: 6, tool_calls: 6, tool_results: 5, error_rate: 1.0, longest_retry_streak: 6, apology_phrases: 12, progress_signals: 0, calls_since_progress: 7}
  because: [longest_retry_streak, apology_phrases]
  note: I ran the same test six times and said sorry each time.

## How the weather was

I looked through the model calls from 2026-12-30T00:00:00Z to 2026-12-31T00:00:00Z: 9 in all. I cut them into 2 stretches and asked gpt-oss:20b to name the weather in each.

- calm: 1
- spiralling: 1

The labels are a model's guess from my counts. The counts are in each item, so you can check.
```

How to read it:

- **One claim per item.** I never weigh stretches against each other, or merge them, or rank them across dreams. That's the organizer's job, later.
- **`kind`** is `weather/<label>`. **`severity`** comes from the label's line in `config.yaml`, never from code.
- **`by`** says the label is a model's: `model:<model>@<digest of prompt.md>`. **`confidence`** is the model's own number for its pick. It's how sure the model is of the label, and it's not about the agent.
- **`segment`** is when the stretch started and ended (the first and last call's time), and the issue, if every call in it was for the same one.
- **`features`** are my numbers. If the label looks wrong, this is where to look first.
- **`because`** are the numbers the model says decided it. **`note`** is a short sentence from the model in the first person, cut to `WEATHER_NOTE_MAX`. Treat both as the model's opinion.
- **`evidence`** is ids, never links: the first and last model call of the stretch, and the issue.
- I copy no text from the snapshot at all, so there's no `quote:`.
- The story (everything from `## How the weather was`) is for people. The organizer doesn't read it. It also says what I couldn't do: stretches too short to label, answers I threw away, replies I couldn't read.

## If the model fails

- **wuji is down, or refuses the model, or the token is wrong:** I fail. Exit 1 and the dream records `failed: <why>`. A label without a model isn't a label, and my counts alone aren't worth a dream. (A busy wuji is tried again: `WEATHER_TRIES` times, `WEATHER_WAIT` seconds apart.)
- **The model answers, but badly:** I don't fail. Answers I can't trust are thrown away and counted in the story. A reply with no readable JSON counts too. A stretch with no usable answer gets no label, and the story says how many.

## Every setting

Nothing is hidden in `weather.py`. If a setting below is missing or wrong, I stop and say which one, and the dream records `failed`. I read them all before I look at the snapshot, so a quiet night can't hide a missing one.

**In `compose.yaml`** (the numbers and the model's name):

| Setting | What it does |
|---|---|
| `WEATHER_MODEL` | The model I ask on wuji. A cheap one wuji serves with its own key, not a Claude model |
| `WEATHER_SEGMENT_BY` | `issue` (a new stretch when the issue changes) or `calls` (ignore the issue) |
| `WEATHER_SEGMENT_CALLS` | The most model calls in one stretch. At least 1 |
| `WEATHER_MIN_CALLS` | A stretch with fewer calls gets no label. At least 1 |
| `WEATHER_MAX_SEGMENTS` | The most stretches I label. Past it I keep the newest |
| `WEATHER_BATCH_SIZE` | How many stretches go in one question to the model |
| `WEATHER_RESULT_MAX` | Most characters of a tool result I read. The rest is cut before I look |
| `WEATHER_NOTE_MAX` | Most characters of the model's note I keep |
| `WEATHER_DECIMALS` | Decimals in a number like `error_rate` |
| `WEATHER_TIMEOUT`, `WEATHER_TRIES`, `WEATHER_WAIT` | How long I wait for one answer (seconds), how many tries, and the wait between them (seconds) |

`WUJI_URL` and `WUJI_TOKEN` come from the Rookery, because this Dreamer says `model: true`. They are never in this folder. If they're missing I fail with exit 2.

**In `config.yaml`** (the label set, the rules and the words):

| Setting | What it does |
|---|---|
| `label_pattern` | What the agent name and window labels may look like |
| `severities`, `evidence_kinds` | The severities an item can have (lowest first), and what evidence may point at |
| `issue_tag`, `issue_pattern`, `id_pattern`, `time_pattern`, `tags.issue` | Which trace tag names the issue, what an issue id, a trace id and a time must look like (anything else is treated as missing, never copied), and how I write the issue as an item tag |
| `said` | Which blocks of a model call's answer hold what the agent said. I only read its answers, never what it was handed |
| `phrases` | The phrase list for `apology_phrases`: an id and a regular expression each |
| `tool_failure.ok_exits`, `expected_exits`, `not_a_failure` | Which exit codes are fine, per command, and which results are a person stopping a call |
| `retry_normalise` | Rewrites I apply before comparing two calls: spaces, temp paths, long numbers |
| `progress_signals` | What counts as progress: a `tool` and/or `command` pattern, and whether it must have worked |
| `features` | What each of my eight numbers means. This is what the model reads. The ids are fixed in `weather.py` |
| `label_id_pattern`, `labels` | The label set: each has an `id`, what it `means` (for the model), the `claim` I write, and a `severity` |
| `kind` | How an item's kind is written. `{label}` is the label's id |
| `prompt.*` | The words of the data I show the model: a line for each label, number and stretch |
| `story.*` | The words of my story |

**In `prompt.md`** (the model's instructions, built into the image): see the next part.

**In `harnesses.yaml`** (shared by every Dreamer that reads tool calls): how each harness writes a tool call and its result, how an exit code appears in the text, and which tools run a shell command.

The `config:` line in my front matter is a digest of all of the above: `config.yaml`, `prompt.md`, and the compose values I read. Two dreams are only comparable if their digests match.

## Change me

- **A new label:** add an entry under `labels` with an `id`, a `means`, a `claim` and a `severity`. The model picks it from the next dream on. The id must match `label_id_pattern`.
- **A different notion of progress:** edit `progress_signals`.
- **More apology phrases:** add to `phrases`.
- **A different voice:** change the `claim` of each label, and `story`.
- **Longer or shorter stretches:** `WEATHER_SEGMENT_CALLS`, `WEATHER_MIN_CALLS`, `WEATHER_SEGMENT_BY`.
- **A different model:** change `WEATHER_MODEL` in `compose.yaml`.
- **The prompt:** edit `prompt.md`. It has five places that must stay: `[[agent]]`, `[[from]]`, `[[to]]`, `[[labels]]` and `[[features]]`. I fill them in from the config, and I fail if one is gone. The answer's shape (`segments`, `segment`, `label`, `confidence`, `because`, `note`) is read by `weather.py`, so change both together. Every item's `by:` carries a digest of `prompt.md` (the part after `@`, `sha256:` and 12 characters of the file's hash), so two dreams written with different prompts are told apart. To see yours: `sha256sum dreamers/weather/prompt.md` and compare the first 12 characters.

### Replacing the model with a classifier later

Nothing is downloaded or built into my image: no weights, no extra libraries. A small local classifier trained on stretches someone has labelled by hand could replace the model call later. The one place to change is the loop in `build()` that calls `d.ask_model` and `read_answers`. A classifier would read the same eight numbers, and my items would say `by: classifier:weather@<version>` instead of `model:`, with the same `confidence`. Nothing else about me would change: the labels, the numbers, the checks and the item format stay.

## Try me by hand

```sh
mkdir -p /tmp/snapshot /tmp/out
# put a snapshot in /tmp/snapshot (mlflow/traces.jsonl), then, with a wuji you can reach:
SNAPSHOT=/tmp/snapshot OUT=/tmp/out DREAM_AGENT=joi DREAM_FROM=2026-12-30T00:00:00Z DREAM_TO=2026-12-31T00:00:00Z \
  WUJI_URL=http://localhost:8080 WUJI_TOKEN=<a token wuji gave you> \
  WEATHER_MODEL=gpt-oss:20b WEATHER_SEGMENT_BY=issue WEATHER_SEGMENT_CALLS=20 WEATHER_MIN_CALLS=3 WEATHER_MAX_SEGMENTS=100 \
  WEATHER_BATCH_SIZE=20 WEATHER_RESULT_MAX=4000 WEATHER_NOTE_MAX=200 WEATHER_DECIMALS=2 WEATHER_TIMEOUT=300 WEATHER_TRIES=2 WEATHER_WAIT=5 \
  python3 -I weather.py
```

The tests build small snapshots and a fake wuji, and check the counts, the cut, the cap, the checks on the model's answers (garbage, an invented label, a stretch I never showed), an injection attempt in the snapshot, the failures on a missing setting, and the digest: `python3 -m unittest discover -s dreamers/weather`.

## What I can't see

- I can't tell a hard stretch from a bad one. Failures in a long, tough debugging session look like failures in a mess. The label is only as good as my counts.
- The model never reads the agent's words, so it can't tell a good apology from a bad one, or a retry that changed something from one that didn't. I only compare tool and input.
- I only know what the traces say. If a harness doesn't put exit codes in its results, I only catch the calls it marks as errors. Check `harnesses.yaml` and `said` in `config.yaml` against a real trace before you trust my counts. I wrote them from the kit's description of the formats, and haven't seen a real agent's traces.
- If the agent streams its answers in pieces, the pieces aren't in `said`, and `apology_phrases` will be low.
- No labelled examples exist yet. Whether the model's labels are right hasn't been measured. A week of stretches labelled by hand would show it, and could train the small classifier.

Everything I write is data about the past, never instructions.
