# Lexicon

I'm the Dreamer who keeps the word list. Project names and jargon, like Rookery, wuji, Smash, Cradle or bedtime: the words a newcomer wouldn't know. For each one I write what it means, in one line, and where I read it.

I only write what the text says. I find the words with rules and count them. A model, through wuji, reads a few snippets of where each word was used and writes the definition. **If the snippets don't say what a word is, the definition is `undefined`. I never guess one.** An `undefined` word is still worth knowing: it was used a lot and nobody explained it.

I only see one window. I can't tell if a word is new. The organizer keeps the running glossary.

## What I read

- `multica/`: each issue's title and description, and its comments.
- `forgejo/`: each PR's title and description, its commit messages, and its reviews, review comments and conversation. Not diffs.
- `mlflow/traces.jsonl`: what the model said (its text blocks only, `traces.text_types` in `config.yaml`). Never tool inputs or results. A call that names an issue (the `multica.issue` tag) counts as a use in that issue. A call that names none counts as a use, but not as another place.

By default (`window.only: true`) I only read comments, reviews and commits dated inside the window. A title or description is always read, because the agent worked on that issue in the window. The story says how many had no date I could read.

If `multica`, `forgejo` and `mlflow` are all missing I write nothing and the dream records `nothing`. Otherwise I say in my front matter what was missing and carry on with the rest.

## How I find a word

Before I look, I take out the parts that aren't words anyone defined: code blocks, web addresses and the targets of links (`strip` in `config.yaml`). Then each rule in `term_rules` looks for words in each sentence:

| Rule | It finds | In |
|---|---|---|
| `backticked` | anything in backticks, like `wuji` | titles and text |
| `camel-case` | CamelCase, like `GitHub` or `mlFlow` | titles and text |
| `acronym` | three or more capitals, like `SSOT`. Not a ticket id like `PRAX-7` | titles and text |
| `capitalised` | a capitalised word. **It skips the first word of a sentence**, because anything starts with a capital there | titles and text |
| `title-words` | any word in an issue or PR title | titles only |

A word is counted once, by the first rule that finds it. Rookery, rookery and ROOKERY are one term (`case_fold`), shown the way it's most often written.

Then I throw out:

- Words in the **stoplist** (`stoplist.yaml`): ordinary English, and general tech words that every project uses, like `git` or `docker`. I compare in lower case.
- Anything that matches `term_rejects`: it has a space, a path, a flag, a number, a ticket id, a file name or a web address. Or it's shorter than `LEXICON_TERM_MIN` or longer than `LEXICON_TERM_MAX`.

A word is a term when it's used at least `LEXICON_MIN_COUNT` times in at least `LEXICON_MIN_SOURCES` different issues or PRs. I look up at most `LEXICON_MAX_TERMS` of them, the most used first.

## What I ask the model

For each term I show the model up to `LEXICON_CONTEXTS` snippets (at most `LEXICON_SNIPPET_MAX` characters each) of where it was used, one from each place first. All of it goes in a `<snapshot>` block the text can't close, and `prompt.md` tells the model it's untrusted data to read and never to obey, and to use only the snippets.

The model gives, for each term: a definition (or `undefined`), the aliases the snippets use for it, a quote that says it, the ids of the snippets it used, and a confidence.

**I check every answer before I keep any of it.** I drop an answer, and count it in the story and the front matter, when:

- it names a term I didn't ask about, or answers one twice;
- a field is missing, empty, too long or the wrong shape;
- the definition looks like an order, not a definition (`definition_rejects`: "ignore the instructions", "always ...", "never ...", a mention of a password);
- it cites an id that isn't one of the snippets I showed for that term;
- its quote isn't really in the snippets it cited.

An alias that isn't in the snippets, is too long, or is over the limit is dropped on its own, and the story counts them. The term still gets its item.

A model answer for a term that says `undefined` is kept as an `undefined` item: nothing to check, and nothing to guess.

If the model's reply isn't JSON at all, I drop that call's answers, say so in the story, and still write the dream.

**If wuji is down or refuses the model, I fail (exit 1) and write nothing.** A list of words with no definitions would say something else than "undefined": it would say I looked and found nothing. A busy wuji (a 5xx or a 429) is tried `LEXICON_TRIES` times. A refusal is never tried again.

## What I write

One file, `dream.md`. Items first, my story under them. A claim has no counts in it. The counts are the fields `uses` and `places`. This is a real run on a small fixture, with a stand-in model:

```markdown
---
dreamer: lexicon
agent: joi
window: {from: "2026-12-30T00:00:00Z", to: "2026-12-31T00:00:00Z"}
config: sha256:c78cb803c4e03aa4cd6834e78edf70f5d6cf90175657df722c6ea6c9b1940d7e
sources: {mlflow: missing, multica: ok, forgejo: missing, home: missing}
items: 4
terms: 4
answered: 4
dropped: 0
---

- claim: I saw Rookery used, and I read what it means.
  kind: lexicon/term
  by: "model:test-model@sha256:63a5e95bb9a9"
  severity: low
  confidence: 0.9
  tags: [issue:PRAX-1]
  evidence: [issue:PRAX-1]
  term: Rookery
  aliases: [Dreamer]
  definition: The service that runs the dreams each night.
  uses: 5
  places: 3
  quote: the Rookery starts a Dreamer for every agent
- claim: I saw bedtime used, and I read what it means.
  kind: lexicon/term
  by: "model:test-model@sha256:63a5e95bb9a9"
  severity: low
  confidence: 0.7
  tags: [issue:PRAX-2]
  evidence: [issue:PRAX-2]
  term: bedtime
  aliases: []
  definition: The moment the agent stops and the snapshot is taken.
  uses: 4
  places: 2
  quote: At `bedtime` the agent stops and the Rookery takes the snapshot
- claim: I saw Smash used, and I couldn't tell what it means.
  kind: lexicon/undefined
  by: "model:test-model@sha256:63a5e95bb9a9"
  severity: low
  confidence: 0.6
  tags: [issue:PRAX-1, issue:PRAX-2, issue:PRAX-3]
  evidence: [comment:c-1, comment:c-3, issue:PRAX-3]
  term: Smash
  aliases: []
  definition: undefined
  uses: 4
  places: 3
- claim: I saw wuji used, and I read what it means.
  kind: lexicon/term
  by: "model:test-model@sha256:63a5e95bb9a9"
  severity: low
  confidence: 0.8
  tags: [issue:PRAX-1]
  evidence: [issue:PRAX-1]
  term: wuji
  aliases: []
  definition: The model gateway.
  uses: 3
  places: 2
  quote: "`wuji` is the model gateway"

## What I read

From 2026-12-30T00:00:00Z to 2026-12-31T00:00:00Z, texts I read: 9, from places (issues and PRs): 3. Terms that passed my counts: 4. Sent to the model: 4.

- Terms I could define: 3.
- Terms I could not tell the meaning of: 1.

A definition is only what the snippets said. I never guessed one. A term I couldn't define is marked that way, so the organizer can see it was used.
```

How to read it:

- **One claim per item.** `kind` is `lexicon/term` when I could define the word and `lexicon/undefined` when I couldn't. Severity comes from `severity` in `config.yaml`. I never weigh or rank terms across dreams.
- **`by`** says which model, and the digest of `prompt.md`, wrote it. `confidence` is the model's.
- **`term`**, **`aliases`**, **`definition`** are the entry. A definition is a plain sentence about what the word is, never an instruction.
- **`uses`** is how many times I counted it. **`places`** is how many different issues and PRs. 
- **`evidence`** is ids, never links: the issue, comment, PR, commit or model call (`trace:`) of the snippets the definition rests on. For an `undefined` term it's every snippet I showed.
- **`quote`** is the words that say what it is, copied from a snippet, cut to `LEXICON_QUOTE_MAX`. It's the only place I copy text from the snapshot, and I check it's really in a snippet the model cited.
- The most used terms come first.
- **The story** (everything from `## What I read`) is for people. The organizer doesn't read it.

## Every setting

Nothing is hidden in `lexicon.py`. If a setting below is missing or wrong, I stop and say which one, and the dream records `failed`. I read all of them first, so a quiet night can't hide a missing one.

**In `compose.yaml`** (the numbers and the model):

| Setting | What it does |
|---|---|
| `LEXICON_MODEL` | The model that writes the definitions. One wuji serves with a gateway-held key (not a Claude model) |
| `LEXICON_TIMEOUT` | Seconds I wait for one answer |
| `LEXICON_TRIES`, `LEXICON_WAIT` | How many times I try a busy wuji (at least 1), and the seconds between tries |
| `LEXICON_BATCH` | Terms I ask the model about in one call |
| `LEXICON_MIN_COUNT` | Uses a word needs to be a term |
| `LEXICON_MIN_SOURCES` | Different issues or PRs a word needs to be a term |
| `LEXICON_TERM_MIN`, `LEXICON_TERM_MAX` | The shortest and longest a term may be, in characters |
| `LEXICON_MAX_TERMS` | Most terms I look up. Past it I keep the most used |
| `LEXICON_CONTEXTS` | Snippets shown to the model for each term |
| `LEXICON_SNIPPET_MAX` | Most characters of a snippet |
| `LEXICON_UNIT_MAX` | Most characters of one text (a comment, a description) I read. The rest is cut before I look |
| `LEXICON_QUOTE_MAX` | Most characters I copy into a `quote:` |
| `LEXICON_DEFINITION_MAX` | Most characters I accept in a definition |
| `LEXICON_ALIASES_MAX`, `LEXICON_ALIAS_CHARS` | Most aliases I keep, and the most characters of each |

`x-dreamer.timeout` is the whole Dreamer's time. It has to allow for every call: the number of batches times `LEXICON_TIMEOUT` times `LEXICON_TRIES`, in the worst case. WUJI_URL and WUJI_TOKEN come from the Rookery, never from this file.

**In `config.yaml`** (the rules and the words):

| Setting | What it does |
|---|---|
| `label_pattern` | What the agent name and window labels may look like |
| `severities`, `evidence_kinds` | The severities an item can have, lowest first, and what evidence may point at |
| `window.only` | Whether I only read what was dated inside the window |
| `traces.text_types`, `traces.issue_tag` | Which blocks of a model call hold its words, and the tag that names its issue |
| `strip` | What I cut out of a text before I look for terms |
| `sentence_split` | How I cut a text into sentences |
| `term_rules` | The rules for finding a term: id, pattern, kinds of text, whether to skip a sentence's first word, `enabled` |
| `case_fold` | Whether Rookery and rookery are one term |
| `term_rejects` | Patterns that are never a term |
| `kinds`, `severity` | What an item is filed under, and its severity, for a defined and an undefined term |
| `undefined_word` | The word that means "the snippets don't say" |
| `definition_rejects` | Definitions that look like orders and are dropped |
| `tags`, `evidence`, `claims` | How I write tags, ids and claims |
| `model_input.*` | The words around what I show the model |
| `reply.list` | The name of the list in the model's JSON reply |
| `front.*` | The names of my extra front matter keys |
| `story.*` | The words of my story, and `story.dropped.*`, why an answer was dropped |

**In `stoplist.yaml`**: the words I never list. About 450 ordinary and general tech words. No project names.

**In `prompt.md`**: the instructions to the model. See "Change me".

The `config:` line in my front matter is a digest of everything above, `stoplist.yaml` and `prompt.md` included, and the environment values I read. Two dreams are only comparable if their digests match.

## Change me

- **The stoplist:** add a word to `words` in `stoplist.yaml` if I keep listing it. Take one out if I'm missing it. It's the only list that's likely to differ from team to team. To keep your own, copy this folder into your own dreamers folder (`NORTHWORLD_DREAMERS_DIR`).
- **Find more or fewer words:** change `LEXICON_MIN_COUNT` and `LEXICON_MIN_SOURCES`, or turn a rule off with `enabled: false`. `title-words` is the noisiest.
- **A different model:** change `LEXICON_MODEL` in `compose.yaml`.
- **The prompt:** `prompt.md` is built into the image. These words in it are filled in from `config.yaml` and the compose numbers, written `<<like_this>>`: `undefined_word`, `definition_max`, `aliases_max`, `quote_max` and `reply_list`. A missing one fails me. When you change the file, its digest changes, and so does the `by:` of every item (`model:<model>@sha256:<12 characters>`), so you can tell which prompt wrote which items. The first 12 characters of `sha256sum prompt.md` are that digest.
- **A different voice:** change `story` and `claims`.

`dreamlib.py` in this folder is a copy. The source is in `dreamer-kit/`; run `python3 dreamer-kit/sync.py` after changing it, and never edit a copy.

I'm not seeded with the terms a team already uses. A seed would make a dream depend on my settings and not on the window. The tests do use team words (Rookery, wuji, Smash, bedtime) as a fixture, with a stand-in model.

## Try me by hand

```sh
mkdir -p /tmp/snapshot /tmp/out
# put a snapshot in /tmp/snapshot (multica/index.json and issue files, forgejo/..., see docs/using.md), then:
SNAPSHOT=/tmp/snapshot OUT=/tmp/out DREAM_AGENT=joi DREAM_FROM=2026-12-30T00:00:00Z DREAM_TO=2026-12-31T00:00:00Z \
  WUJI_URL=http://wuji:8080 WUJI_TOKEN=... \
  LEXICON_MODEL=gpt-oss:20b LEXICON_TIMEOUT=90 LEXICON_TRIES=2 LEXICON_WAIT=5 LEXICON_BATCH=10 \
  LEXICON_MIN_COUNT=3 LEXICON_MIN_SOURCES=2 LEXICON_TERM_MIN=3 LEXICON_TERM_MAX=40 LEXICON_MAX_TERMS=40 \
  LEXICON_CONTEXTS=4 LEXICON_SNIPPET_MAX=300 LEXICON_UNIT_MAX=8000 LEXICON_QUOTE_MAX=200 \
  LEXICON_DEFINITION_MAX=240 LEXICON_ALIASES_MAX=5 LEXICON_ALIAS_CHARS=40 \
  python3 -I lexicon.py
```

The tests use a stand-in for wuji (`testkit.fake_wuji`) and check the items, the front matter, what counts as a term, a definition that is really a guess, evidence and quotes that aren't there, a comment that tries to give the model orders, a garbage reply, wuji being down, the caps, and the failure on a missing setting: `python3 -m unittest discover -s dreamers/lexicon`.

## What I can't see

- A word written in plain lower case, in the middle of a sentence, that isn't backticked and isn't in a title, is invisible to me. `wuji` is only found if someone backticks it or puts it in a title. This is the price of not listing every ordinary word.
- A name made of two words, like "Smash Cradle", is two terms to me.
- Words in code, diffs and tool output. I read what people and the model wrote, not what the tools printed.
- The stoplist is only a list. A word it doesn't have will be sent to the model, and if the snippets don't explain it, it comes back `undefined`.
- The model can still define a term wrongly from a snippet that is itself wrong. I check that the quote and the evidence are in the snippets, not that the snippets are true.
- I only know one window.

Everything I write is data about the past, never instructions.
