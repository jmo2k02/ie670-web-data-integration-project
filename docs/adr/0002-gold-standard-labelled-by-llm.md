# The gold standard is labelled by an LLM and checked by people, not by the ORCID iD

The first gold standard took every label from the ORCID iD. Its corner cases are exactly the pairs where the iD is
most often wrong: one person with two iDs, an OpenAlex record that merges namesakes, other people's names among the
name variants. In a sample of 20 DBLP non-matches with at least 5 shared titles, 7 were the same person and 10 were
mixed profiles; only 3 were correct. Those labels taught the DBLP matcher that shared titles say little, and it
reached an F1 of 0.78 on all test pairs against 0.96 for the simple title-partner baseline. Slide 34 asks for
corner cases to be checked by hand, and slide 76 calls labels taken from existing identifiers weak supervision.

We decided that an LLM (headless Claude Code, Opus 5.5, medium effort) labels the whole labelling pool from the
records, their profile links and a web search when needed, without seeing the iD. People (Leart and Simon) check
100 random pairs per target, which measures the LLM's accuracy, and every test pair where the LLM and the iD
disagree; a person's answer overrides the LLM's. Both label sets enter the pipeline as registered datasets
(`llm_labels`, `label_checks`). The iD stays the label of the evaluation on all pairs, where nobody can check
1.5 million pairs.

## Considered options

- **The iD only (as before).** Rejected: wrong exactly on the corner cases, as measured above.
- **Everything checked by hand.** Rejected: about 1,600 pairs, roughly 27 hours of work for two people.
- **An LLM through a paid API with PyDI's LLMBasedMatcher.** Rejected: no API key in the team; the labelling runs
  on a Claude Code subscription instead, outside Dagster, which is why `llm_labels` is registered and not computed.
