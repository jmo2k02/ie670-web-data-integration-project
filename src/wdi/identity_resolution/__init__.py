"""Identity resolution (WEB-13): which DBLP and ORCID records describe the same researcher as an OpenAlex seed
author. One module per stage, in the steps of the identity resolution process (WDI05, slide 21):

- Gather data: blocking, the candidate pairs (records: the records as matching compares them).
- Normalize, apply attribute-specific similarity metrics: similarity_metrics.
- Combine similarity scores: combine_scores.
- Decide match or non-match, then global 1:1 matching (slide 19): decide_matches, the correspondences.
- Evaluation (section 4): gold_standard (labelled pairs, slide 34; known pairs for all pairs, slide 36) and
  evaluation (the stage matching_evaluation, the only reader of the test split).

The ORCID iD is the label, never a matching attribute: only blocking and gold_standard read it. DOIs are never used.
"""
