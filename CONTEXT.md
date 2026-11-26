# Researcher Integration

Integrates AI researchers from DBLP and OpenAlex into one schema and measures how far the two sources overlap.

## Language

### Overlap

**Confirmed by ORCID**:
A researcher whose ORCID iD occurs in both data sets.
_Avoid_: ORCID match, true overlap

**Shared DOIs**:
The DOIs that occur in the works of both records of a pair.
_Avoid_: common works, DOI matches

**DOI partner**:
The one record of the other data set that has the most shared DOIs with a record, with no tie, and that has the most shared DOIs with this record in turn (mutual).
_Avoid_: best match, DOI candidate

**Confirmed by DOI**:
A record whose DOI partner has at least the configured minimum of shared DOIs.
_Avoid_: DOI overlap, DOI match

### Identity resolution

**Identity resolution**:
Finding the records of different data sets that describe the same researcher, in two steps: blocking, then matching.
_Avoid_: matching (for the whole process)

**Blocking**:
The step of identity resolution that decides which pairs of records are compared at all.
_Avoid_: filtering, indexing

**Matching**:
The step of identity resolution that decides for each candidate pair whether it is a correspondence, in the stages of the lecture's process: similarity metrics, combined score, decision (with global 1:1 matching), and its evaluation on the gold standard.
_Avoid_: identity resolution (for this step alone)

**Seed**:
The authors of the OpenAlex export, with their recent works. The fused data set holds one record for each of them.
_Avoid_: population, candidates

**Target record**:
A DBLP or ORCID record. It enters the fused data set only through a correspondence with a seed author.
_Avoid_: candidate, seed

**Candidate pair**:
A seed author and a target record that blocking puts together to be compared.
_Avoid_: candidate (alone), match

**Shared titles**:
The work titles that occur in both records of a pair, ignoring case, punctuation and titles too short to identify a work.
_Avoid_: shared works, common papers

**Title partner**:
The one record of the other data set that has the most shared titles with a record, with no tie, and that has the most shared titles with this record in turn (mutual).
_Avoid_: DOI partner (that is the overlap measure), best match

**Similarity metric**:
How similar the two records of a candidate pair are in one attribute, as a number: the Jaro-Winkler similarity of their names, their number of shared titles, the distance of their first publication years.
_Avoid_: feature (that is a similarity metric a matcher reads), score

**Feature set**:
The similarity metrics a matcher may read, grouped by attribute (names, works, everything). Comparing feature sets shows what each attribute adds.
_Avoid_: features (alone), metric set

**Combined score**:
One number per candidate pair that a matcher (a weighted rule or a learned model) computes from its similarity metrics. Pairs above the threshold may become correspondences.
_Avoid_: similarity (alone), probability, confidence

**Gold standard**:
Labelled candidate pairs that matchers learn from (train) and are tuned on (validation), each in the split of its people: random matches, corner cases and random non-matches. Gold standards differ in how their corner cases were picked; every one is graded on the same test set.
_Avoid_: ground truth, golden dataset, test set (that is shared by all gold standards), reference pairs (the iD matches of blocking)

**Test set**:
Labelled candidate pairs of the test people on which a matcher is graded once, the same for every gold standard: random pairs and corner cases picked in every way.
_Avoid_: test split (of one gold standard), held-out set

**Label**:
Whether the two records of a pair describe the same researcher: match, non-match or unsure. It is judged from the records themselves; the ORCID iD is only a second opinion. Unsure pairs stay out of the gold standard and the test set.
_Avoid_: ground truth, iD label (that is the second opinion)

**Corner case**:
A pair of the gold standard that simple matching techniques get wrong or are unsure about: a match whose records look different, or a non-match whose records look alike (a near miss).
_Avoid_: hard match (it can be a non-match), hard pair

**Probe**:
A simple matching technique, one choice for each step of matching, that only serves to find corner cases for the gold standard and never produces correspondences.
_Avoid_: combination, configuration (that is a set of blocking routes), matcher (that produces correspondences)

**Labelling pool**:
The candidate pairs the probes pick to be labelled, from which every gold standard is drawn.
_Avoid_: gold candidates, sample

**Correspondence**:
A decision that one record of one data set and one record of another describe the same researcher.
_Avoid_: match, link, pair
