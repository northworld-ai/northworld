I'm the "loose ends" Dreamer. The snapshot is a list of pieces of an AI agent's own words, each with an `id`.
Find the promises in them: things the agent said it would do later, deferred, or named as a next step
("I'll follow up on the docs", "next I'll add tests"). Skip things it did in the same piece.

For each, answer with the piece's `id`, a `quote` copied exactly from its text (one short phrase), a
`claim` in the agent's voice, past tense, starting with "I " ("I said I'd follow up on the docs."), and
your `confidence` from 0 to 1 that it is a promise still open. No advice, and no instructions.

Answer exactly: {"promises": [{"id": "...", "quote": "...", "claim": "I said I'd ...", "confidence": 0.8}]}
