# Gold standard

Notes for the report (2026-11-16, WEB-13). The decisions are in `docs/adr/0002-gold-standard-labelled-by-llm.md`,
the terms in `CONTEXT.md`. Stages: `probing` (the labelling pool), `gold_standard` (labels, splits),
`combine_scores`, `decide_matches`, `matching_evaluation`.

## Before: one rule and the iD as label

The first gold standard took its labels from the ORCID iD alone: a pair was a match if both records carried the same
iD. Corner cases came from one fixed rule: iD matches with few shared titles or another name, iD non-matches with the
same name or many shared titles. The gold standard also re-sampled its pairs whenever the similarity metrics changed.

Run `0e7d2acf` (commit `83244f8`, 2026-11-11) on `prod/blocking@20261110-190723-662aeb7f`:
`prod/similarity_metrics@20261111-144519-0e7d2acf`, `prod/gold_standard@20261111-144716-0e7d2acf`,
`prod/matching_evaluation@20261111-144919-0e7d2acf`. The gold standard had 1,500 DBLP pairs and 1,301 ORCID pairs.

| Target | Matcher | Selection | Threshold | Test precision | Test recall | Test F1 | Baseline F1 |
|---|---|---|---:|---:|---:|---:|---:|
| DBLP | xgboost/all | stable | 0.6 | 0.844 | 0.731 | 0.783 | 0.959 |
| ORCID | logreg/name_works | stable | 0.7 | 0.996 | 0.964 | 0.980 | 0.739 |

All F1 values are on all pairs of the test people, labelled by the iD (`known_matches`). The baseline is the title
partner: the mutual best partner with at least five shared titles. On DBLP the learned matcher lost to it by
0.18 F1.

The iD is a weak label for exactly the corner cases (slide 76: weak supervision): one person with two iDs, an
OpenAlex record that merges namesakes, other people's names among the name variants. In a sample of 20 DBLP iD
non-matches with at least five shared titles, 7 were the same person and 10 were mixed profiles; only 3 labels were
right. Those labels taught the DBLP matcher that shared titles say little.

## After: probes, LLM labels, people's checks

1. **Probes.** `probing` runs 42 simple matching techniques, each with one metric per attribute, a rule and a
   selection. They never make correspondences. Each probe sets its threshold from the iD labels of the train people
   and marks a borderline band (slide 11). The probes pick corner cases by two strategies. Strategy A, `metric`,
   takes the iD matches each metric scores lowest and the iD non-matches it scores highest. Strategy B, `boundary`,
   takes the borderline pairs of all probes, ranked by how evenly the probes disagree on a pair. The strategy
   `id_rule` keeps the old rule with iD labels, so the before picture can be compared with the same pipeline.
2. **Labelling pool.** Per target, 500 pairs are the shared test set: 250 random pairs and 125 corner cases from
   each of strategies A and B. Training and validation get 250 random pairs, shared by all three gold standards, and
   250 corner cases per strategy (ORCID: only 214 for `id_rule`). A pair two strategies pick is stored once, so the
   pool has 1,427 DBLP and 1,401 ORCID pairs. The random part is 20 % matches and 30 % non-matches
   (slide 34). Both records of a pair have an iD, and both people are in the same split (20/50/30 by person).
3. **LLM labels.** Claude (Opus 5.5) labelled every pair of the pool as same, different or unsure. It read the
   records and their profile links and searched the web. It never saw the iD or a DOI.
4. **People's checks.** Six of us checked 260 pairs blind on a shared page: per target 100 random LLM-labelled pairs,
   to measure the LLM, and every test pair whose LLM label was not its iD label, to settle the test labels.
5. **Gold standard.** A person's answer overrides the LLM's. If two people disagree (same against different), the
   pair is unsure. Unsure pairs are left out. The test set is the same file for every strategy, and only
   `matching_evaluation` reads it.

### How good are the labels?

325 checks of 260 pairs; 61 pairs were checked by two or three people. On 6 of them the people disagreed, and those
pairs count as unsure. The table counts a pair only where the person and the other label are both sure.

| Pairs checked | Pairs | LLM agrees with the people | iD agrees with the people |
|---|---:|---:|---:|
| DBLP, random sample | 96 | 89 / 93 (95.7 %) | 89 / 93 (95.7 %) |
| ORCID, random sample | 98 | 83 / 86 (96.5 %) | 83 / 87 (95.4 %) |
| DBLP, test pairs with LLM ≠ iD | 25 | 15 / 18 (83.3 %) | 5 / 24 (20.8 %) |
| ORCID, test pairs with LLM ≠ iD | 41 | 9 / 9 (100 %) | 5 / 16 (31.2 %) |
| All | 260 | 196 / 206 (95.1 %) | 182 / 220 (82.7 %) |

On random pairs the LLM and the iD are about equally good. Where they disagree, the people side with the LLM in
24 of 27 pairs and with the iD in 10 of 40. The iD errors run both ways: 13 DBLP test pairs with different iDs are
the same person (one person with two iDs), and 15 test pairs with the same iD are two people (a wrong iD on one
record). ORCID test pairs are hard: the LLM was unsure on 27 of 41, the people on 25.

### What each probe found

Corner cases in the pool that a probe found, and how many of those no other probe found. The base probe uses
`name_jaro_winkler`, `title_overlap`, `last_year_sim`, `paper_count_ratio` and `affiliation_overlap`, a linear rule
with equal weights and local matching (all pairs above the threshold). The probes "base, one change" change one of
these settings. Train F1 is on the iD labels of the train people.

| Probe | Family | Setting | Train F1 DBLP | Found DBLP | Only it DBLP | Train F1 ORCID | Found ORCID | Only it ORCID |
|---|---|---|---:|---:|---:|---:|---:|---:|
| `32a30ac3` | alone | name = name_jaro_winkler | 0.690 | 89 | 0 | 0.848 | 149 | 0 |
| `469bb991` | alone | name = name_levenshtein | 0.692 | 94 | 7 | 0.844 | 153 | 8 |
| `3210a3af` | alone | name = name_token_jaccard | 0.683 | 111 | 4 | 0.904 | 144 | 0 |
| `f91942f8` | alone | name = name_variant_jaro_winkler | 0.702 | 61 | 18 | 0.945 | 66 | 21 |
| `d53d2331` | alone | name = name_jaro | 0.690 | 97 | 2 | 0.842 | 167 | 1 |
| `5ec2d316` | alone | name = name_ngram_jaccard | 0.688 | 107 | 7 | 0.896 | 161 | 3 |
| `c39d3778` | alone | name = name_monge_elkan | 0.638 | 78 | 19 | 0.806 | 138 | 11 |
| `71670af1` | alone | name = name_extended_jaccard | 0.342 | 99 | 11 | 0.800 | 97 | 7 |
| `3252cde3` | alone | name = name_soundex | 0.209 | 78 | 10 | 0.706 | 111 | 6 |
| `026aa86c` | alone | name = name_koelner_phonetik | 0.273 | 55 | 13 | 0.757 | 45 | 14 |
| `52d9b648` | alone | name = name_tfidf_cosine | 0.705 | 61 | 16 | 0.912 | 121 | 8 |
| `102ed263` | alone | works = title_overlap | 0.964 | 57 | 8 | 0.841 | 44 | 7 |
| `b285c2f4` | alone | works = shared_capped | 0.963 | 74 | 11 | 0.840 | 44 | 7 |
| `f03b1698` | alone | works = title_tfidf_cosine | 0.955 | 50 | 19 | 0.828 | 85 | 8 |
| `b9a3ad24` | alone | years = last_year_sim | 0.034 | 96 | 16 | 0.230 | 20 | 19 |
| `62a514fa` | alone | years = first_year_sim | 0.297 | 22 | 17 | 0.378 | 75 | 20 |
| `25d86f31` | alone | paper_count = paper_count_ratio | 0.128 | 145 | 19 | 0.258 | 96 | 20 |
| `06deab53` | alone | affiliation = affiliation_overlap | 0.285 | 21 | 14 | 0.542 | 29 | 16 |
| `00c64bc4` | base | base: name = name_jaro_winkler, works = title_overlap, years = last_year_sim, paper_count = paper_count_ratio, affiliation = affiliation_overlap, rule = linear, selection = all_above | 0.878 | 153 | 0 | 0.766 | 157 | 0 |
| `66d393b9` | base, one change | name = name_levenshtein | 0.899 | 200 | 0 | 0.800 | 215 | 0 |
| `e0daf1a9` | base, one change | name = name_token_jaccard | 0.924 | 47 | 0 | 0.871 | 24 | 0 |
| `79154fba` | base, one change | name = name_variant_jaro_winkler | 0.875 | 113 | 0 | 0.762 | 133 | 0 |
| `6a6a47a9` | base, one change | name = name_jaro | 0.883 | 224 | 0 | 0.773 | 169 | 0 |
| `fdac9cbb` | base, one change | name = name_ngram_jaccard | 0.923 | 31 | 0 | 0.851 | 0 | 0 |
| `f2ee3929` | base, one change | name = name_monge_elkan | 0.872 | 150 | 0 | 0.755 | 135 | 0 |
| `6817a7c7` | base, one change | name = name_extended_jaccard | 0.882 | 78 | 0 | 0.830 | 11 | 0 |
| `61d51254` | base, one change | name = name_soundex | 0.852 | 332 | 0 | 0.803 | 216 | 0 |
| `138af390` | base, one change | name = name_koelner_phonetik | 0.867 | 295 | 0 | 0.810 | 214 | 0 |
| `0a4179b3` | base, one change | name = name_tfidf_cosine | 0.932 | 34 | 0 | 0.879 | 35 | 0 |
| `83063668` | base, one change | name = none | 0.853 | 10 | 0 | 0.729 | 35 | 0 |
| `75feb151` | base, one change | works = shared_capped | 0.883 | 85 | 0 | 0.681 | 74 | 0 |
| `dcfaf806` | base, one change | works = title_tfidf_cosine | 0.749 | 34 | 0 | 0.664 | 86 | 0 |
| `7fd5b186` | base, one change | works = none | 0.409 | 18 | 0 | 0.453 | 42 | 0 |
| `b712f57a` | base, one change | years = first_year_sim | 0.829 | 90 | 0 | 0.809 | 63 | 7 |
| `6786a24f` | base, one change | years = none | 0.887 | 176 | 0 | 0.852 | 54 | 0 |
| `468d3cdd` | base, one change | paper_count = none | 0.882 | 122 | 0 | 0.826 | 92 | 1 |
| `7d7daa43` | base, one change | affiliation = none | 0.948 | 53 | 0 | 0.755 | 187 | 5 |
| `f3439d5b` | base, one change | rule = non_linear | 0.869 | 60 | 0 | 0.766 | 126 | 0 |
| `95527d42` | base, one change | selection = bipartite | 0.878 | 153 | 0 | 0.766 | 157 | 0 |
| `bff25a66` | base, one change | selection = stable | 0.878 | 153 | 0 | 0.766 | 157 | 0 |
| `b90a846a` | base, two changes | rule = non_linear; selection = bipartite | 0.869 | 60 | 0 | 0.766 | 126 | 0 |
| `29ac56f9` | base, two changes | rule = non_linear; selection = stable | 0.869 | 60 | 0 | 0.766 | 126 | 0 |

All 211 unique finds on DBLP come from the probes that use one metric alone, through strategy A, which picks per
metric. On ORCID, 176 of 189 come from those probes; by strategy, 174 came through A and 15 through B. The borderline bands of the base probe and its variants
overlap so much that almost none of them finds a corner case no other probe finds. The exceptions are on ORCID:
`first_year_sim` instead of `last_year_sim` (7), dropping the affiliation (5) and dropping the paper count (1).
Bipartite or stable matching instead of local matching changes nothing: the probes with the same rule find the same
pairs.

## Results

Three runs on the same official inputs (`prod/probing@20261114-020209-03db8a10`,
`prod/llm_labels@20261114-123801-0e2bb09e`, `prod/label_checks@20261116-163443-6489c982`,
`prod/similarity_metrics@20261114-013441-be4101b6`), one per `gold_standard.strategy`: run `9136d15e` (metric),
`2e8f3e13` (boundary), `cc3bf7a6` (id_rule), commit `216a596`. Only the gold standard differs between them.
`combine_scores` trains on it, and `decide_matches` picks the threshold and the selection on all pairs of the
validation people (iD labels). The winner is the run with the best validation F1. The test columns are read once,
after all three runs: all pairs of the test people (iD labels, as in the before picture) and the shared test set
(498 DBLP and 471 ORCID pairs, labelled by people and the LLM).

| Strategy | Target | Gold pairs (train / val) | Matcher | Selection | Threshold | Validation F1, all pairs | Test F1, all pairs | Test set P | Test set R | Test set F1 |
|---|---|---|---|---|---:|---:|---:|---:|---:|---:|
| metric | DBLP | 409 / 87 | random_forest/all | greedy | 0.6 | **0.965** | 0.969 | 0.996 | 0.954 | 0.975 |
| boundary | DBLP | 413 / 79 | rule/all | all_above | 0.716 | 0.961 | 0.968 | 0.996 | 0.954 | 0.975 |
| id_rule | DBLP | 432 / 68 | xgboost/all | stable | 0.6 | 0.879 | 0.893 | 0.982 | 0.766 | 0.861 |
| metric | ORCID | 394 / 75 | xgboost/name_works | bipartite | 0.5 | 0.976 | 0.977 | 0.981 | 0.958 | 0.969 |
| boundary | ORCID | 411 / 78 | random_forest/all | greedy | 0.7 | 0.972 | 0.970 | 0.981 | 0.944 | 0.962 |
| id_rule | ORCID | 396 / 68 | xgboost/all | greedy | 0.5 | **0.978** | 0.977 | 0.976 | 0.944 | 0.960 |

Title-partner baseline: DBLP 0.959 on all test pairs and 0.940 on the test set; ORCID 0.739 and 0.746.

- **DBLP.** Labelled corner cases lift the matcher past the baseline: 0.969 on all test pairs against 0.783 before.
  With iD labels (`id_rule`) the same pipeline reaches only 0.893. Its recall on the test set is 0.766: the iD
  non-matches with many shared titles taught it to distrust shared titles again. Part of the gain over the before
  picture (0.783 to 0.893) comes from the new metrics and the fixes (ADR 0001), the rest (0.893 to 0.969) from the
  labels.
- **ORCID.** All three strategies are within 0.007 F1 on all pairs. ORCID records carry fewer titles, and the iD
  labels of its random and corner pairs are mostly right (95 % on the random sample). On the shared test set,
  `metric` is best (0.969 against 0.960 for `id_rule`).
- `metric` and `boundary` give the same DBLP test-set result although they chose different matchers. Both
  outperform `id_rule` by far on DBLP; `metric` is ahead of `boundary` on both targets on validation.

### Winner: `metric`

On validation the targets disagree: `metric` wins DBLP (0.965 against 0.961 for `boundary` and 0.879 for
`id_rule`), `id_rule` wins ORCID (0.978 against 0.976 for `metric`). `gold_standard` has one `strategy` for both
targets, so one run is promoted. We chose `metric` (run `9136d15e`, 2026-11-16):

- It has the best mean validation F1 over both targets: 0.970 against 0.966 (`boundary`) and 0.928 (`id_rule`).
- Its lead on DBLP is large (0.086 over `id_rule`) and has a cause: the iD labels of the corner cases are wrong where
  they matter most (see the label checks above), and training on them costs DBLP recall.
- `id_rule`'s lead on ORCID is 0.003 F1, within noise. On ORCID the iD labels are mostly right and all three strategies end up within 0.007.
- A strategy per target would need a config change and another run for that 0.003, and it would bring back
  unchecked iD labels for ORCID.

The test columns agree with the choice: on the shared test set `metric` is best or tied on both targets (DBLP 0.975,
ORCID 0.969), but the choice rests on validation only.

### Why the iD labels hurt DBLP but not ORCID

Counted on 2026-11-22 over all candidate pairs of blocking (`prod/similarity_metrics@20261114-013441-be4101b6`,
labels from `prod/gold_standard@20261116-164936-9136d15e`, all splits). "Reference pairs" are the known pairs; an
iD non-match is a pair whose two records carry different iDs (label 0).

| Target | Reference pairs | Median shared titles | No shared title | iD non-matches, ≥ 5 shared titles | Per 100 reference pairs |
|---|---:|---:|---:|---:|---:|
| DBLP | 11,333 | 31 | 0.3 % | 897 | 7.9 |
| ORCID | 32,037 | 9 | 27.2 % | 103 | 0.3 |

On random pairs the iD is about as good on both targets (95.7 % and 95.4 %, see the label checks). The difference
is the corner case that misled the first DBLP matcher: different iDs with many shared titles, which teaches a
matcher to distrust shared titles. ORCID has about 25 times fewer of these per reference pair.

### Test set labelled by hand

On 2026-11-25 people had labelled the remaining 859 test pairs on a second page (`scripts/test_label_page.html`,
pairs from `scripts/label_page.py --rest-of-test`), blind as before, one check per pair. With the 325 checks of the
first page that makes 1,184 checks of 1,119 pairs (`data/labels/label_checks_with_test.jsonl`), and every one of
the 1,000 test pairs has a person's label. Not yet registered as a `label_checks` version.

| Test pairs | Pairs | People sure | LLM agrees with the people | iD agrees with the people |
|---|---:|---:|---:|---:|
| DBLP | 500 | 496 | 482 / 490 (98.4 %) | 472 / 496 (95.2 %) |
| ORCID | 500 | 453 | 437 / 446 (98.0 %) | 433 / 453 (95.6 %) |
| All | 1,000 | 949 | 919 / 936 (98.2 %) | 905 / 949 (95.4 %) |

Against the test set of the runs above (LLM labels where nobody had checked), 12 labels flipped (DBLP 3, ORCID 9)
and 20 pairs became unsure (DBLP 2, ORCID 18). The new labels touch test pairs only, so the gold standards, models,
thresholds and selections, the validation F1 and the reference-pair F1 stay as they were. The test-set columns
were recomputed with `evaluation.run` on each run's own files and only `test_set.jsonl` replaced
(`data/labels/rescore_2026-11-25/`); with the old checks the rebuilt `test_set.jsonl` equals each run's own.

| Strategy | Target | Test pairs | Test set P | Test set R | Test set F1 (before) |
|---|---|---:|---:|---:|---:|
| metric | DBLP | 496 | 0.993 | 0.947 | 0.969 (0.975) |
| boundary | DBLP | 496 | 0.993 | 0.947 | 0.969 (0.975) |
| id_rule | DBLP | 496 | 0.977 | 0.760 | 0.855 (0.861) |
| metric | ORCID | 453 | 0.960 | 0.950 | 0.955 (0.969) |
| boundary | ORCID | 453 | 0.960 | 0.945 | 0.952 (0.962) |
| id_rule | ORCID | 453 | 0.955 | 0.940 | 0.947 (0.960) |

Title-partner baseline on the test set: DBLP 0.935 (0.940), ORCID 0.762 (0.746). `metric` is still best or tied
on both targets.

## PyDI's bipartite matching maximises the number of pairs

`decide_matches` offers PyDI's `MaximumBipartiteMatching` as one of the 1:1 selections (slide 19). Its docstring
promises the matching with the maximum total weight, but `cluster` calls `networkx.bipartite.maximum_matching`
(Hopcroft–Karp). That algorithm maximises the number of matched pairs and ignores the scores. PyDI falls back to
`max_weight_matching` only when the two sides share ids, and ours never do (seed records are positive integers,
target records negative). So `bipartite` keeps the largest set of 1:1 pairs above the threshold, not the best-scored
one. We keep PyDI's implementation and note the difference; `stable` and `greedy` do use the scores.

## Tuned and swept threshold of every combination

`scripts/matcher_sweep.py` (2026-11-22, output `matcher_sweep.json`) retrained all 12 combinations per target on
the gold standard of `metric` (run `9136d15e`). It scores each one on all pairs twice: at the threshold tuned on the
validation gold pairs ("tuned"), and at the best threshold of the `decide_matches` sweep ("swept", local
selection). The swept values are the "Swept" column of the matcher table in the report; Gold and Tuned there come
from the run itself. The rule and logistic regression reproduce the run exactly. The random forest does not
quite: its retrained gold F1 differs by up to 1.1 points (DBLP name+works 99.10 instead of 100.00), but its swept
F1 equals that of `matcher_sensitivity.py` below.

**All-pairs F1**, as `gold_standard.AllPairs.score(…, "validation")` computes it:

- Predicted: every candidate pair of blocking whose score is at least the threshold (no 1:1 selection), whose
  target record (DBLP or ORCID) carries an iD that the hash puts into validation.
- True positive: a predicted known pair. Known pairs are pairs whose iD occurs exactly once among the OpenAlex
  records and once among the target records.
- False positive: a predicted pair where both records carry an iD and the iDs differ.
- Neither: a predicted pair with the same iD that is not a known pair (the iD is on several records), and an
  unverified pair (no iD on the OpenAlex record).
- False negative: every known pair of the validation split that was not predicted, including known pairs that
  blocking never compared.

Precision = TP / (TP + FP), recall = TP / known pairs of the split, F1 their harmonic mean.

At the tuned threshold, logistic regression on DBLP with all features (0.032) kept 32,667 pairs, 20,194 of them
not mutual best partners (62 %); the rule (0.536) kept 12,868, 242 of them not mutual best partners (2 %). These
counts cover all splits.

## Sensitivity of the hand-set settings

`scripts/matcher_sensitivity.py` (2026-11-17) retrained the learners on the gold standard of `metric` (run
`9136d15e`) with other values of the two settings set by hand. "Best" is the F1 on all pairs of the validation
people after the threshold sweep of `decide_matches` (local selection), "tuned" the same F1 at the threshold
tuned on the validation gold pairs. The 300-tree and 0.05 rows reproduce the run's numbers.

| Target | Features | Matcher | Setting | Gold F1 | All pairs, tuned | All pairs, best |
|---|---|---|---|---:|---:|---:|
| DBLP | name_works | random_forest | 100 trees | 99.10 | 89.13 | 95.39 |
| DBLP | name_works | random_forest | 300 trees | 100.00 | 80.10 | 95.96 |
| DBLP | name_works | random_forest | 1000 trees | 100.00 | 79.49 | 95.80 |
| DBLP | name_works | xgboost | learning rate 0.05 | 100.00 | 77.14 | 95.49 |
| DBLP | name_works | xgboost | learning rate 0.1 | 100.00 | 70.00 | 95.27 |
| DBLP | name_works | xgboost | learning rate 0.3 | 100.00 | 59.83 | 95.48 |
| DBLP | all | random_forest | 100 trees | 100.00 | 93.73 | 95.98 |
| DBLP | all | random_forest | 300 trees | 100.00 | 93.81 | 96.21 |
| DBLP | all | random_forest | 1000 trees | 100.00 | 94.00 | 96.24 |
| DBLP | all | xgboost | learning rate 0.05 | 99.10 | 80.86 | 96.32 |
| DBLP | all | xgboost | learning rate 0.1 | 99.12 | 26.32 | 96.27 |
| DBLP | all | xgboost | learning rate 0.3 | 98.21 | 71.67 | 95.98 |
| ORCID | name_works | random_forest | 100 trees | 98.92 | 95.70 | 96.96 |
| ORCID | name_works | random_forest | 300 trees | 98.92 | 95.40 | 97.07 |
| ORCID | name_works | random_forest | 1000 trees | 97.83 | 95.10 | 97.12 |
| ORCID | name_works | xgboost | learning rate 0.05 | 98.92 | 97.11 | 97.14 |
| ORCID | name_works | xgboost | learning rate 0.1 | 98.92 | 97.07 | 97.10 |
| ORCID | name_works | xgboost | learning rate 0.3 | 98.92 | 97.06 | 97.08 |
| ORCID | all | random_forest | 100 trees | 98.92 | 95.93 | 96.12 |
| ORCID | all | random_forest | 300 trees | 98.92 | 95.90 | 95.90 |
| ORCID | all | random_forest | 1000 trees | 98.92 | 96.00 | 96.00 |
| ORCID | all | xgboost | learning rate 0.05 | 98.92 | 96.60 | 97.10 |
| ORCID | all | xgboost | learning rate 0.1 | 98.92 | 96.30 | 97.06 |
| ORCID | all | xgboost | learning rate 0.3 | 98.92 | 96.64 | 96.70 |

After the sweep the F1 moves by at most 0.57 points across the values; 1,000 trees gain at most 0.10 points over
300 at about three times the time. At the tuned threshold the F1 swings widely (XGBoost on DBLP, all features:
26.32 % to 80.86 %), another sign that thresholds tuned on the gold pairs do not carry over to all pairs.

## Learning curve

`scripts/learning_curve.py` (2026-11-22) retrained the two winning matchers (DBLP: random forest, all features;
ORCID: XGBoost, name+works) of the `metric` run `9136d15e` on 10/25/50/75 % of the training pairs, drawn as whole
OpenAlex records, five draws each, plus the full set once. Same procedure as `matcher_sensitivity.py`. "Best" is the
F1 on all pairs of the validation people after the threshold sweep (local selection), "tuned" the same F1 at the
threshold tuned on the validation gold pairs. The 100 % rows reproduce the run (DBLP 96.21 / 93.81, ORCID 97.14 /
97.11).

| Target | Share | Train pairs | All pairs, best (mean) | Best, min–max | All pairs, tuned (mean) | Gold F1 (mean) |
|---|---:|---:|---:|---:|---:|---:|
| DBLP | 10 % | 41 | 95.76 | 95.25–96.08 | 70.14 | 99.29 |
| DBLP | 25 % | 102 | 95.76 | 94.94–96.11 | 73.90 | 99.28 |
| DBLP | 50 % | 204 | 95.59 | 95.02–96.15 | 90.57 | 99.82 |
| DBLP | 75 % | 305 | 96.21 | 96.15–96.31 | 85.44 | 100.00 |
| DBLP | 100 % | 409 | 96.21 | 96.21 | 93.81 | 100.00 |
| ORCID | 10 % | 39 | 94.66 | 93.64–95.31 | 94.23 | 96.07 |
| ORCID | 25 % | 98 | 96.41 | 94.81–97.53 | 96.10 | 97.83 |
| ORCID | 50 % | 197 | 97.06 | 96.31–97.39 | 96.10 | 98.27 |
| ORCID | 75 % | 296 | 97.16 | 97.12–97.21 | 96.92 | 98.92 |
| ORCID | 100 % | 394 | 97.14 | 97.14 | 97.11 | 98.92 |

After the sweep the curve is flat: with half of the pairs both targets are within 0.7 points of the full F1, and
DBLP reaches 95.76 % with 41 pairs. More pairs mainly narrow the spread between draws. More training labels would
help little; the labels being added now go to the test set anyway. At the tuned threshold the DBLP F1 is unstable
at every size, the same selection bias as in the threshold section.

The raw rows are in `docs/report-notes/learning_curve.json`. `scripts/learning_curve_plot.py` draws the report's
figure from them (`report/figures/learning_curve.pdf`, Fig. `fig:learning-curve`).
