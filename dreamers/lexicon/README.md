# Lexicon

I collect the project's names and jargon, each with a one-line definition. Rules find, a model defines.

**What I read:** issue titles and comments in `multica/`, PR titles, bodies and commits in `forgejo/`, and
what the agent said in `mlflow/traces.jsonl`.

**What I write:** one item per term used often enough in enough places: `lexicon/term` with a `definition`
written from the snippets I showed, or `lexicon/undefined` when they don't say what it means. A
definition that cites no snippet I showed, or reads like an order, counts as undefined.

**My knobs** (`compose.yaml`): `LEXICON_MODEL`, `LEXICON_MIN_COUNT`, `LEXICON_MIN_PLACES`,
`LEXICON_MAX_TERMS`. The term patterns are at the top of `lexicon.py`, the prompt is `prompt.md`.

**What I can't see:** terms used once, or the meaning of a term nobody explained.
