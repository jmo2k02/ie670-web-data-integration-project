"""Identity resolution (WEB-13): which DBLP and ORCID records describe the same researcher as an OpenAlex seed
author. One module per stage, in the steps of the identity resolution process (WDI05, slide 21):

- Gather data: blocking, the candidate pairs (records: the records as matching compares them).
- Normalize, apply attribute-specific similarity metrics: similarity_metrics.
- Combine similarity scores: combine_scores.
- Decide match or non-match, then global 1:1 matching (slide 19): decide_matches, the correspondences.
- Evaluation (section 4): probing (the labelling pool, the pairs to be labelled), labels (the LLM's labels and
  people's checks of them, registered as sources), gold_standard (the labelled pairs of one strategy and the shared
  test set, slide 34; known pairs for all pairs, slide 36) and evaluation (the stage matching_evaluation, the only
  reader of the test set).

Each stage reads as few stages as it can: gold_standard reads the pool and the labels, not similarity_metrics;
combine_scores reads similarity_metrics and gold_standard; decide_matches
only combine_scores (whose scores keep the pair ids and record positions) and gold_standard; matching_evaluation
similarity_metrics, gold_standard and decide_matches (whose decision.json keeps the models of combine_scores).

The ORCID iD is never a matching attribute: only blocking, probing and gold_standard read it. DOIs are never used.
"""
