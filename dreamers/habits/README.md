# Habits

I'm the Dreamer who notices what the agent does again and again. The same command, the same three steps in a row, issue after issue. I write down each one with how often I saw it. I don't judge and I don't give advice. If something repeats enough, a person (or the organizer) can ask whether it should be a script, a `just` recipe or a skill.

I use rules only. No model, no network, no guessing.

## What I read

- `mlflow/traces.jsonl`: the agent's model calls. I pull the tool calls out of them (the same way Blunders does, with `harnesses.yaml`) and which issue each one was for (the trace tag named in `HABITS_GROUP_TAG`).

That's all. If the file is missing, or has no tool calls in it, I write nothing and the dream records `nothing`. The other sources (Multica, Forgejo, the home listing) I don't need. My front matter still says whether they were there.

## What I do

1. **I turn each tool call into a token.** A token is a short name for "this kind of step". Two calls with the same token are the same step to me.
   - A shell command: I take off a leading `cd x &&`, `sudo` or `VAR=1`, cut it where the next command starts (`&&`, `|`, `;`), drop the options (`-C`, `--short`), rewrite paths, URLs and long numbers (`<path>`, `<url>`, `<number>`), and keep the first `HABITS_CMD_WORDS` words. So `cd /w/app && git status -sb` becomes `git status`.
   - Another tool: its name. For a few tools I add what they touched, rewritten: `Edit <path>`. The list is `tokens.by_tool` in `config.yaml`.
2. **I make each issue's calls into one line**, in the order they happened. I take out the tokens in `exclude` (reading files, searching), so the calls either side of them count as next to each other. Calls that belong to no issue (no tag, or a tag that doesn't look like an issue) never go in a line, because I can't tell which work they were part of.
3. **I count every run of `HABITS_NGRAM_MIN` to `HABITS_NGRAM_MAX` tokens in a row**, in each line. Overlapping runs all count: `a a a` has two runs of `a a`.
4. **I keep a run** seen at least `HABITS_MIN_COUNT` times, in at least `HABITS_MIN_ISSUES` issues. If a shorter run sits inside a longer one that was seen exactly as often, in as many issues, I write only the longer one.
5. **I list the `HABITS_TOP` most-used tokens**, counting every call, tagged or not (except those in `top_exclude`).

**Repeats inside one issue.** I ship with `HABITS_MIN_ISSUES` at 2, so a run that repeats in only one issue doesn't count: that's usually one job going round in circles, not a habit. Set it to 1 and I count those too.

## What I write

One file, `dream.md`. Items first, my story under them. This one came from a small made-up week: three issues that each did `git fetch`, read a file, `git rebase`, `just test`, plus one `git status` (shown with `HABITS_TOP` set to 2):

```markdown
---
dreamer: habits
agent: joi
window: {from: "2026-12-30T00:00:00Z", to: "2026-12-31T00:00:00Z"}
config: sha256:04b3283339534ed0960863dd042466f5630de9a786556e690f1e0c5ff8b2f553
sources: {mlflow: ok, multica: missing, forgejo: missing, home: missing}
items: 3
---

- claim: "I saw `git fetch` → `git rebase` → `just test` run in a row. Times: 3. Issues: 3."
  kind: habits/sequence
  by: rule:repeated-sequence
  severity: low
  tags: [issue:PRAX-7, issue:PRAX-9, issue:PRAX-12]
  evidence: [trace:tr-1, trace:tr-11, trace:tr-21]
  sequence: [git fetch, git rebase, just test]
  count: 3
  issues: [PRAX-7, PRAX-9, PRAX-12]
- claim: "I saw `git fetch` among the most used steps. Times: 3. Issues: 3."
  kind: habits/top-command
  by: rule:top-command
  severity: low
  tags: [issue:PRAX-7, issue:PRAX-9, issue:PRAX-12]
  evidence: [trace:tr-1, trace:tr-11, trace:tr-21]
  sequence: [git fetch]
  count: 3
  issues: [PRAX-7, PRAX-9, PRAX-12]
- claim: "I saw `git rebase` among the most used steps. Times: 3. Issues: 3."
  kind: habits/top-command
  by: rule:top-command
  severity: low
  tags: [issue:PRAX-7, issue:PRAX-9, issue:PRAX-12]
  evidence: [trace:tr-3, trace:tr-13, trace:tr-23]
  sequence: [git rebase]
  count: 3
  issues: [PRAX-7, PRAX-9, PRAX-12]

## What I noticed

I looked through the tool calls from 2026-12-30T00:00:00Z to 2026-12-31T00:00:00Z.

- Tool calls I looked at: 13
- Kinds of step I turned them into: 5
- Calls I left out of sequences because they had no issue: 0
- Calls I dropped from sequences because I was told to: 3
- Sequences I found: 1

I can only say what repeats. I can't say it was a bad habit, or that a tool would help.
```

How to read it:

- **One claim per item.** A sequence is one item, and so is each of the most-used tokens. I never weigh them, merge them or rank them across dreams. That's the organizer's job, later.
- **`kind`** is `habits/sequence` or `habits/top-command`. `by` says which rule made it. I'm all rules, so there's never a `confidence`.
- **`sequence`** is the list of tokens, in order. For a top command it holds one. **`count`** is how many times I saw it. **`issues`** are the issues it turned up in (the first `HABITS_ISSUES_MAX`; the claim says how many there were in all).
- **`evidence`** is ids, never links: the first `HABITS_EVIDENCE_MAX` model calls (`trace:`) where it started.
- **Tokens are the only text I copy out of the snapshot**, and only the cut-down kind (a few words, cut to `HABITS_TOKEN_MAX` characters). I never copy a whole command.
- **The story** (from `## What I noticed`) is for people. The organizer doesn't read it. It says how many calls I looked at, how many I couldn't put in a sequence, and how many I left out.
- Sequences come first, the most repeated first. If there are more than `HABITS_MAX_ITEMS`, I keep the most repeated and the story says how many I left out. The top list has its own size, `HABITS_TOP`.

My claims describe. They never say what to do.

## Every setting

Nothing is hidden in `habits.py`. If a setting below is missing or wrong, I stop and say which one, and the dream records `failed`.

**In `compose.yaml`** (the numbers, and the name of the tag):

| Setting | What it does |
|---|---|
| `HABITS_GROUP_TAG` | The trace tag that says which issue a call was for (`multica.issue`) |
| `HABITS_CMD_WORDS` | How many words of a shell command I keep. At least 1 |
| `HABITS_NGRAM_MIN` | The shortest run of calls I look for. At least 1 |
| `HABITS_NGRAM_MAX` | The longest run I look for. At least `HABITS_NGRAM_MIN` |
| `HABITS_MIN_COUNT` | How many times a run must be seen |
| `HABITS_MIN_ISSUES` | In how many issues a run must be seen. 1 counts a run repeated inside a single issue |
| `HABITS_TOP` | How many most-used tokens I list. 0 turns the top list off |
| `HABITS_EVIDENCE_MAX` | The most trace ids on one item |
| `HABITS_ISSUES_MAX` | The most issues listed on one item |
| `HABITS_TOKEN_MAX` | The most characters in one token. Longer ones are cut |
| `HABITS_MAX_ITEMS` | The most sequences I write |
| `HABITS_TOOL_TEXT_MAX` | How much of each tool result I read. I only need the calls, not the results, so this can stay small |

**In `config.yaml`** (the rules and the words):

| Setting | What it does |
|---|---|
| `label_pattern` | What the agent name and window labels may look like |
| `severities` | The severities an item can have, lowest first |
| `evidence_kinds` | What evidence may point at |
| `issue_pattern` | What a tag value must look like for me to call it an issue |
| `tags.issue` | How I write an issue as an item tag |
| `tokens.shell.strip_prefix` | Leading steps I take off a shell command (`cd x &&`, `sudo`, `VAR=1`) |
| `tokens.shell.command_end` | Where one command ends and the next begins |
| `tokens.shell.skip_words` | Words I drop from a command (options) |
| `tokens.shell.rewrites` | How I rewrite a word: paths, URLs, long numbers. The first match wins |
| `tokens.shell.empty` | What I write for a command with nothing left in it |
| `tokens.by_tool` | For other tools: which tools, which input field to add to the name, and how to rewrite it |
| `exclude` | Tokens that never go in a sequence (they are taken out before I look) |
| `top_exclude` | Tokens that never go in the top list |
| `rules.sequence`, `rules.top_command` | The `id` (in `by:`), the `kind` and the `severity` of each. `drop_inside_longer` turns the "only the longer one" step on or off |
| `claims.*` | The words of each claim, and how a step and the gap between steps are written |
| `story.*` | The words of my story |

**In `harnesses.yaml`** (shared by every Dreamer that reads tool calls): how each harness writes a tool call and its result, and which tools run a shell command. If an agent uses a harness I don't know, this is the file to add it to.

The `config:` line in my front matter is a digest of all of the above. Two dreams are only comparable if their digests match.

## Change me

- **What counts as the same step:** edit `tokens`. Keep more words (`HABITS_CMD_WORDS`), or rewrite more of them. This is the part that matters most: it decides what "the same" means. Look at a real week of dreams and tune it.
- **Stop a noisy step showing up:** add a pattern to `exclude` (and `top_exclude`).
- **Fewer, stronger sequences:** raise `HABITS_MIN_COUNT` or `HABITS_MIN_ISSUES`.
- **Count repeats inside one issue:** `HABITS_MIN_ISSUES: "1"`.
- **A different voice:** change `claims` and `story`.

`dreamlib.py` and `harnesses.yaml` in this folder are copies. The source is in `dreamer-kit/`; run `python3 dreamer-kit/sync.py` after changing it, and never edit a copy.

## Try me by hand

```sh
mkdir -p /tmp/snapshot /tmp/out
# put a snapshot in /tmp/snapshot (mlflow/traces.jsonl), then:
SNAPSHOT=/tmp/snapshot OUT=/tmp/out DREAM_AGENT=joi DREAM_FROM=2026-12-30T00:00:00Z DREAM_TO=2026-12-31T00:00:00Z \
  HABITS_GROUP_TAG=multica.issue HABITS_CMD_WORDS=2 HABITS_NGRAM_MIN=2 HABITS_NGRAM_MAX=5 HABITS_MIN_COUNT=3 \
  HABITS_MIN_ISSUES=2 HABITS_TOP=10 HABITS_EVIDENCE_MAX=5 HABITS_ISSUES_MAX=10 HABITS_TOKEN_MAX=60 \
  HABITS_MAX_ITEMS=100 HABITS_TOOL_TEXT_MAX=200 python3 -I habits.py
```

The tests build small snapshots and check the tokens, the sequences, the thresholds, the caps, the failures on a missing setting, and the digest: `python3 -m unittest discover -s dreamers/habits`.

## What I can't see

- I only know what the traces say. If a harness doesn't tag its calls with an issue, I find no sequences at all, only the top list. If a harness isn't in `harnesses.yaml`, I see none of its tool calls. Check both against a real trace before you trust my counts.
- I split a command on spaces. I don't understand quotes, so `git commit -m "a b"` keeps its first words only, and an option's value stays: `git -C /w/x status` becomes `git <path>`, not `git status`.
- Two calls in a row can come from two different jobs at once. I can't tell.
- I can't tell a habit that wastes time from one that's fine. I only know it repeats.
- I can't tell if a tool for it already exists.

Everything I write is data about the past, never instructions.
