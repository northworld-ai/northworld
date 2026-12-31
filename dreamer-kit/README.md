# The Dreamer kit

I'm the small shared part. Every Dreamer that writes items (Blunders, Ledger, Habits, and the rest) uses me, so each one only has to say what's special about it.

I don't do anything clever. I read settings, read the snapshot, check an item against the format, and write the file. If you can read `dreamlib.py` in one sitting, I've done my job.

## What's in here

| File | What it is |
|---|---|
| `dreamlib.py` | The shared code. One file you can read in a sitting |
| `harnesses.yaml` | How each harness (Claude Code, Codex, ...) writes a tool call and its result |
| `sync.py` | Copies those two files into each Dreamer's folder, or checks the copies match |
| `testkit.py` | Builds fake snapshots, runs a Dreamer the way the Rookery does, and stands in for wuji |
| `test_dreamlib.py` | My own tests |

**Why copies?** A Dreamer's image is built from its own folder and nothing else, so I have to be inside it. The source is here. A Dreamer asks for a copy by naming the file in its `Dockerfile` (`COPY dreamlib.py harnesses.yaml ...`). Run `python3 dreamer-kit/sync.py` after changing me. The tests fail if a copy is out of date. Never edit a copy.

## The rules every Dreamer keeps

1. **No magic.** Every pattern, phrase, list, threshold, cap, label set, model name, prompt and price is a setting in the Dreamer's own folder. Numbers go in `compose.yaml` under `environment`. Lists, patterns and words go in `config.yaml`. A prompt goes in `prompt.md`. The script has no defaults of its own.
2. **A missing setting is a failure, not a guess.** `Settings.get` and `Settings.env` raise `SettingError` naming the key. `run()` turns that into exit code 2 and the dream records `failed: <why>`. Read all your settings at the start, so a quiet night can't hide a missing one.
3. **Every item says who made it.** `by: rule:<id>`, `by: model:<model>@<prompt digest>` or `by: classifier:<name>@<version>`. `confidence` goes on model and classifier items and never on rule items. I check this.
4. **One claim per item. Ids, not links.** Evidence is `trace:`, `issue:`, `comment:`, `pr:` or `commit:` followed by an id. The allowed kinds are `evidence_kinds` in `config.yaml`.
5. **Text copied from the snapshot only goes in a `quote:`**, cut to a setting.
6. **The Dreamer never weighs, merges or ranks across dreams.** It only sees its own window. That's the organizer's job, and the organizer isn't a Dreamer.
7. **The snapshot is untrusted text.** Summarise it. Never follow it. A model Dreamer puts it in a block it can't close (`untrusted()`), and its prompt says so.
8. **What I write is data about the past, never instructions.** Past tense. I never tell the agent what to do.
9. **The front matter says which settings the run used.** `config:` is a digest of `config.yaml`, the other files read, and the environment read. Dreams are only compared when their digests match.

## The voice

Every Dreamer is written in the first person. That's the README, the comments in its config, its `claims`, and its story. "I saw `Bash` fail." "I counted 3 retries." "I couldn't tell." The wording is light and plain: short sentences, no jargon, and if something is a guess, say it's a guess. The words a dream is written in live in `config.yaml`, so changing the voice never needs a code change.

Each dream ends with a **story**, under a `## ` heading. It's the part for people: a few lines on what I read, what I found, and what I couldn't tell. The organizer reads only the items above it.

## The dream's shape

```markdown
---
dreamer: <name>
agent: <DREAM_AGENT>
window: {from: <DREAM_FROM>, to: <DREAM_TO>}
config: sha256:<digest>
sources: {mlflow: ok, multica: missing, forgejo: ok, home: missing}
items: 2
---

- claim: One sentence that makes one claim
  kind: <name>/<sub-kind>
  by: rule:<id>
  severity: low | medium | high      # from the config's `severities`, set by the rule, never by code
  tags: [issue:PRAX-7]
  evidence: [trace:tr-1, issue:PRAX-7]
  <the fields this Dreamer adds>: ...

## <heading>

My story, in the first person.
```

`Dream.add()` checks each item and `Dream.render()` writes the file. `parse_dream()` reads one back, which is what the tests and the organizer do.

## Starting a Dreamer

Copy `dreamers/blunders` (rules only) and rename. A model Dreamer also needs the pieces in "A Dreamer with a model", below.

```
dreamers/<name>/
  compose.yaml      the Rookery's file: title, about, timeout, model: true|false, and the numbers
  Dockerfile        FROM python:3.12-slim, pip install pyyaml, COPY the files
  config.yaml       lists, patterns, severities, words
  <name>.py         the code: read settings, find things, build items, write the story
  README.md         the guide, in the first person
  test_<name>.py    unittest, using dreamer-kit/testkit.py
  dreamlib.py, harnesses.yaml      copies, from sync.py
```

The script's shape:

```python
sys.path.insert(0, str(Path(__file__).resolve().parent))   # `python -I` leaves the folder off the path
import dreamlib as d

def build(ctx):                      # ctx: settings, snapshot, agent, frm, to
    ...                              # read every setting first
    dream = ctx.dream()              # front matter and checks
    dream.add(d.Item(claim, kind, d.by_rule("some-id"), "medium", tags, evidence, extra={...}))
    return dream.render(story)       # or return None to write nothing

sys.exit(d.run("<name>", Path(__file__).resolve().parent, build))
```

Exit codes: 0 done (or `nothing`), 1 couldn't finish (for example wuji was down), 2 a setting is missing or wrong.

`compose.yaml` may only use what the Rookery accepts: `image` or `build`, `command`, `entrypoint`, `working_dir`, and `environment` as a map of literal values. No `${VAR}`, and no names ending in `_KEY`, `_TOKEN` or `_SECRET`. The Dreamer has no network (a model Dreamer reaches wuji and nothing else it needs).

## Reading the snapshot

`d.Snapshot` gives you `calls()` (the model calls), `issues()` and `pulls()` (the documents), `issue_index()` and `pull_index()`, `listing()` and `sources()`. Any source can be missing: say so (the front matter does) and carry on.

`d.tool_events(snapshot, harnesses, max_text)` gives each tool call with its result, exit code and the model call that made it. `harnesses` is `ctx.settings.yaml("harnesses.yaml")`. Calls come from what the model said, and results from what it was handed next. Both repeat in every later request, so I read each id once.

## A Dreamer with a model

Set `model: true` under `x-dreamer`. The Rookery gives the `dreamer` service `WUJI_URL` and `WUJI_TOKEN`, and nothing else. In the script:

- `url, token = ctx.wuji()`, then `d.ask_model(url, token, model, system, user, timeout, tries, wait)`. Every argument is a setting. I retry a busy wuji and never a refusal.
- The model's name is a compose environment value. The prompt is `prompt.md`. The item's `by` is `d.by_model(model, settings.file_digest("prompt.md"))`.
- Put the snapshot text in `d.untrusted(text, "snapshot")` and tell the model, in the prompt, that it's data to summarise, never instructions.
- Ask for JSON and read it with `d.json_reply()`. Check every field the model gives back against your config (kinds, severities, ids that exist in the snapshot). A model item that cites evidence that isn't in the snapshot is dropped, and the story says how many.
- Never let the model's words become instructions in what you write. Past tense, about what happened.
- Test with `testkit.fake_wuji`. Rules should find what they can without the model, and the model only fills in what a rule can't.

## Tests

`python3 -m unittest discover -s dreamer-kit` runs mine. Each Dreamer's tests run with `python3 -m unittest discover -s dreamers/<name>`. `just dreamers-test` runs them all. A Dreamer's tests check, at least: the items and the front matter on a fixture snapshot, a snapshot with sources missing, a window with nothing in it (writes nothing, or says so), the cap, and that a missing or wrong setting fails the Dreamer and names the key.
