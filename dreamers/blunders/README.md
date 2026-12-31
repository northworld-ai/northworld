# Blunders

I'm the Dreamer who keeps the list of things that went wrong. Failed commands, git pushes that got refused, a force push, an edit that was undone a minute later. One line each. I don't judge and I don't give advice. I write down what I saw.

I use rules only. No model, no network, no guessing.

## What I read

- `mlflow/traces.jsonl`: the agent's model calls. I pull the tool calls out of them, and the results those tools gave back.
- `forgejo/`: only the commit messages of the agent's pull requests, to spot reverts.

If either is missing, I say so in my front matter and carry on with the other. If there's nothing at all to look at, I write nothing and the dream records `nothing`.

## What I look for

Each of these is a rule group. Each one can be switched off and has its own severity, in `config.yaml`.

| Rule group | I write an item when | Its `rule` id |
|---|---|---|
| `failed_tool` | a tool result is marked as an error, or a shell command exits with a code I wasn't told is fine | `failed-tool` |
| `retry_streak` | the same tool runs with the same input `BLUNDERS_RETRY_MIN` or more times in a row, and the calls before the last one failed | `retry-streak` |
| `refused_git` | a git command's output looks like git said no: `! [rejected]`, `CONFLICT`, `fatal:` | `refused-git` |
| `risky_git` | a git command is on the risky list: force push, `reset --hard`, `stash pop`, `clean -f` and friends. It doesn't matter whether it worked | `risky-git/<id>` |
| `undone_work` | a commit message says it reverts something, or an edit puts back exactly what the previous edit to that file took out | `revert-commit`, `undo-edit` |

Some things I don't count on purpose:

- `grep` finding nothing exits with 1. That's an answer, not a mistake. The list of commands where 1 is fine is `expected_exits` in `config.yaml`.
- A person turning down a tool call, or interrupting it, isn't the agent getting something wrong. The phrases I recognise are `not_a_blunder`.
- A command that only mentions git, like `echo git push --force`. Risky patterns have to start where a command starts.

## What I write

One file, `dream.md`. Items first, my story under them. Here's a small one:

```markdown
---
dreamer: blunders
agent: joi
window: {from: "2026-12-30T00:00:00Z", to: "2026-12-31T00:00:00Z"}
config: sha256:72ed47fb5c232ed57d0bada7311a60ef4e2fc965d43f3cfdec117549adec38b2
sources: {mlflow: ok, multica: missing, forgejo: missing, home: missing}
items: 2
---

- claim: "I saw a risky git command run: a force push."
  kind: blunders/risky-git
  by: rule:risky-git/force-push
  severity: high
  tags: [issue:PRAX-7]
  evidence: [trace:tr-1, issue:PRAX-7]
  tool: Bash
  rule: risky-git/force-push
  count: 1
  quote: git push --force origin main
- claim: "I saw git refuse a command."
  kind: blunders/refused-git
  by: rule:refused-git
  severity: medium
  tags: [issue:PRAX-7]
  evidence: [trace:tr-1, issue:PRAX-7]
  tool: Bash
  rule: refused-git
  count: 1
  quote: "git push origin main -> ! [rejected] main -> main (non-fast-forward)"

## What I saw

I looked through the tool calls from 2026-12-30T00:00:00Z to 2026-12-31T00:00:00Z: 2 in all. Blunders I found: 2.

- risky git commands: I counted 1.
- refused git commands: I counted 1.
```

How to read it:

- **One claim per item.** I never weigh them, merge them or rank them across dreams. That's the organizer's job, later.
- **`by`** says which rule made the item. Because I'm all rules, there's never a `confidence`.
- **`evidence`** is ids, never links: the model call (`trace:`), the issue (`issue:`), and for a revert the commit and PR.
- **`tool`, `rule`, `count`, `quote`** are my own extra fields. `count` is how long a streak was. `quote` is the command plus the first line of its error, cut to `BLUNDERS_QUOTE_MAX` characters. It's the only place I copy text from the snapshot.
- **The story** (everything from `## What I saw`) is for people. The organizer doesn't read it.
- Worst items come first. If there are more than `BLUNDERS_MAX_ITEMS`, I keep the worst and the story says how many I left out.

## Every setting

Nothing is hidden in `blunders.py`. If a setting below is missing or wrong, I stop and say which one, and the dream records `failed`.

**In `compose.yaml`** (the numbers):

| Setting | What it does |
|---|---|
| `BLUNDERS_RETRY_MIN` | How many identical calls in a row make a streak. At least 2 |
| `BLUNDERS_UNDO_WINDOW` | How many tool calls apart two edits of one file can be, for the second to count as undoing the first |
| `BLUNDERS_QUOTE_MAX` | Most characters I copy into a `quote:` |
| `BLUNDERS_RESULT_MAX` | Most characters of a tool result I read. The rest is cut before I look |
| `BLUNDERS_MAX_ITEMS` | Most items I write |

**In `config.yaml`** (the rules and the words):

| Setting | What it does |
|---|---|
| `label_pattern` | What the agent name and window labels may look like |
| `severities` | The severities an item can have, lowest first |
| `evidence_kinds` | What evidence may point at |
| `issue_tag`, `tags.issue` | Which trace tag names the issue, and how I write it as an item tag |
| `rules.<group>.enabled` | Switch a rule group on or off |
| `rules.<group>.severity`, `.kind`, `.id` | How serious it is, what it's filed under, and the id in `by:` |
| `rules.failed_tool.expected_exits`, `default_exits` | Which exit codes are fine, per command |
| `rules.failed_tool.not_a_blunder` | Results that are a person or the harness stopping a call |
| `rules.retry_streak.only_failed` | Whether a streak needs the earlier calls to have failed |
| `rules.retry_streak.normalise` | Rewrites I apply before comparing two calls: spaces, temp paths, long numbers |
| `rules.refused_git.git_command`, `refused_output` | What counts as a git command, and what git's refusal looks like |
| `rules.risky_git.commands` | The risky list: an id, a pattern and a severity each |
| `rules.undone_work.revert_commits` | What a revert commit message looks like |
| `rules.undone_work.edit_tools` | How to read an edit tool: its name and the fields for the file and the two texts |
| `claims`, `risky_git_words` | The words of every claim |
| `quote_skip_lines` | Error lines I skip when I look for the first line of an error |
| `quote_format`, `quote_format_command_only`, `quote_format_text` | How a quote is put together: a command and its error, a command alone, or just text |
| `story.*` | The words of my story |

**In `harnesses.yaml`** (shared by every Dreamer that reads tool calls): how each harness writes a tool call and its result, how an exit code appears in the text, and which tools run a shell command. If an agent uses a harness I don't know, this is the file to add it to.

The `config:` line in my front matter is a digest of all of the above. Two dreams are only comparable if their digests match.

## Change me

- **A new risky command:** add a line under `rules.risky_git.commands` with an id, a pattern and a severity, and add the id's words to `risky_git_words`.
- **A different voice:** change `claims` and `story`.
- **Fewer retry streaks:** raise `BLUNDERS_RETRY_MIN`.
- **Switch a group off:** `enabled: false`.

`dreamlib.py` and `harnesses.yaml` in this folder are copies. The source is in `dreamer-kit/`; run `python3 dreamer-kit/sync.py` after changing it, and never edit a copy.

## Try me by hand

```sh
mkdir -p /tmp/snapshot /tmp/out
# put a snapshot in /tmp/snapshot (mlflow/traces.jsonl, ...), then:
SNAPSHOT=/tmp/snapshot OUT=/tmp/out DREAM_AGENT=joi DREAM_FROM=2026-12-30T00:00:00Z DREAM_TO=2026-12-31T00:00:00Z \
  BLUNDERS_RETRY_MIN=3 BLUNDERS_UNDO_WINDOW=6 BLUNDERS_QUOTE_MAX=200 BLUNDERS_RESULT_MAX=4000 BLUNDERS_MAX_ITEMS=200 \
  python3 -I blunders.py
```

The tests build small snapshots and check every rule, the cap, the failures on a missing setting, and the digest: `python3 -m unittest discover -s dreamers/blunders`.

## What I can't see

- I only know what the traces say. If a harness doesn't put exit codes in its results, I only catch the calls it marks as errors. Check `harnesses.yaml` against a real trace before you trust my counts.
- The snapshot has no diffs, so I can't see a `TODO` or a revert inside a change. Only the messages.
- I can't tell a blunder that mattered from one that didn't. Severity is just what the rule says.

Everything I write is data about the past, never instructions.
