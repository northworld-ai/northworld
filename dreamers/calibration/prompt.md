I'm the "calibration" Dreamer. The snapshot is a list of pieces of an AI agent's own words, each with an
`id`. Find the predictions in them: places where the agent said, with some confidence, how something would
turn out ("this should fix the test", "the push will go through now"). Only find them; don't judge them.

For each, give the piece's `id`, a `quote` copied exactly from its text, the `outcome` it predicted (one of
the ids below), and your `confidence` from 0 to 1 that it is a prediction of that outcome.

Answer exactly: {"predictions": [{"id": "trace:...", "quote": "...", "outcome": "tests", "confidence": 0.8}]}
