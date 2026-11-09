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

**Combined score**:
One number per candidate pair that a matcher (a weighted rule or a learned model) computes from its similarity metrics. Pairs above the threshold may become correspondences.
_Avoid_: similarity (alone), probability, confidence

**Gold standard**:
Candidate pairs with a known label, match or non-match, each in the train, validation or test split of its people: random matches, corner cases and random non-matches. The labels come from the ORCID iD.
_Avoid_: ground truth, test set (that is one split of it), reference pairs (the iD matches of blocking)

**Correspondence**:
A decision that one record of one data set and one record of another describe the same researcher.
_Avoid_: match, link, pair
