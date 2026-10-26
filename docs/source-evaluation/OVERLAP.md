# Overlap with OpenAlex

Checked on 2026-10-04: how many researchers of each "good enough" source also appear in the
OpenAlex author file provided by a teammate (`all_authors_by_subfield.json`), and whether
the project requirements (slide 12) can be met with OpenAlex as one of the data sets.

All numbers are measured on full entity lists, not samples, unless marked otherwise. Scripts: `openalex_index.py`
(streams the OpenAlex file into `output/openalex/authors_compact.jsonl`), `openalex_match.py`
(shared matching rules) and `overlap_<source>.py` (one per source). Results are in `output/overlap/<source>.json`.

**Matching rules** (identical for every source)

| Step | Rule | Counted as overlap? |
|---|---|---|
| 1 | Same ORCID | yes, reliable (spot checks: 8/8 and 1 error in 3,948) |
| 2a | Exact normalised name (display name or any alternative), one candidate | yes, but see precision |
| 2b | Several candidates, affiliation tokens or ROR pick one | yes, but see precision |
| 2c | Several candidates, no way to decide ("ambiguous") | no |

**Precision of name-only matches** was judged by hand on 30 random name matches per source.
"Estimated overlap" = ORCID matches + name matches × precision. The range goes from conservative
(unclear pairs counted as wrong) to optimistic (unclear pairs counted as correct). With 30 pairs,
each precision value is uncertain by about ±15 percentage points.

---

## Summary

### Overlap with OpenAlex

| Source | Entities | ORCID matches | Name matches | Name precision | Estimated overlap | in OpenAlex AI part ¹ |
|---|---|---|---|---|---|---|
| **DBLP** (≥3 AI papers) | 72,528 | **10,644** | 5,969 | 23–33 % | **12,037 – 12,634** | 13,914 raw |
| **CSRankings** (AI faculty) | 12,140 | **3,948** | 2,107 | 77–83 % | **5,563 – 5,704** | 5,110 raw |
| **ACL Anthology** (2023–25) | 47,520 | **3,759** | 5,588 | 40–47 % | **5,994 – 6,367** | 7,845 raw |
| **Semantic Scholar** (NeurIPS/ICLR/ICML) | 30,645 | 263 | 6,529 | 47–77 % | **3,310 – 5,269** | 5,784 raw |
| **Conference proceedings** | 53,388 | – (no IDs) | 8,399 | 60–73 % | **5,039 – 6,159** | 6,778 raw |
| **AMiner 2014** | 111,237 | – (no IDs) | 17,094 | 40–67 % | **6,838 – 11,396** | 13,035 raw |

¹ raw matches (before the precision correction) whose OpenAlex record has ≥20 % of its topics in AI or Computer Vision.

![Overlap with OpenAlex per source: ORCID-confirmed and estimated](output/overlap/overlap_chart.svg)

**R3 (≥1,000 shared entities) is met with every source.** For DBLP, CSRankings and the ACL Anthology the
ORCID matches alone already exceed 1,000, so this does not depend on name matching. For
Semantic Scholar, the proceedings and AMiner it rests on name matching, but even the conservative
estimates are above 3,000.

### What the OpenAlex file contains

| Fact | Value |
|---|---|
| Authors | **89,400** (no duplicates) |
| AI part (≥20 % of topics in AI or Computer Vision) | 44,902 · main subfield AI/CV: 26,337 |
| Other subfields | e.g. nuclear and high-energy physics (14,231 as main subfield), geophysics (5,423) |
| Only prolific authors | works per author: 10th percentile 89, median 136, 90th percentile 355 |
| ORCID / last known institution (AI part) | 86 % / 89 % |
| Countries (AI part, last known) | CN 8,767 · US 7,055 · GB 1,846 · JP 1,760 · FR 1,729 · IT 1,622 |
| Format problem | not valid JSON: the array closes after 299 MB and the remaining records follow without `[`; `openalex_index.py` repairs this while streaming |

### Requirements check with OpenAlex as a data set

| # | Status | Evidence |
|---|---|---|
| R1 | – | Ignored on purpose: all suitable sources are integrated. |
| R2 | ✅ | OpenAlex alone has 89,400 authors (44,902 in AI). Filter it to the AI part, and DBLP to ≥5 AI papers (42,919), to stay under 100k. |
| R3 | ✅ | ORCID-confirmed: OpenAlex∩DBLP 10,644 · OpenAlex∩CSRankings 3,948 · OpenAlex∩ACL 3,759. Estimated: Semantic Scholar 3,310+, proceedings 5,039+, AMiner 6,838+. |
| R4 | ✅ | OpenAlex adds ~15 attributes (ORCID, affiliation history with ROR and country, works, citations, h-index, i10-index, topics, name variants). Name + affiliation identifies people (affiliation filled for 95 %). |
| R5 | ✅ | Filled on both sides for matched pairs: ORCID (DBLP 14,425 pairs, ACL 5,696, CSRankings 4,488), affiliation (AMiner 11,433, DBLP 9,928, ACL 7,533, CSRankings 6,052), country (DBLP 8,694, CSRankings 5,847), name variants, paper count, first year, citations and h-index (S2, AMiner). |
| R6 | ✅ | affiliation history, name variants, topics (OpenAlex); papers, coauthors (DBLP, ACL) |

**Attributes in ≥3 data sets** (OpenAlex + two others), usable for voting:
name, ORCID (OpenAlex, DBLP, CSRankings, ACL), affiliation (OpenAlex, DBLP, CSRankings, ACL, AMiner, S2),
country (OpenAlex, DBLP, CSRankings), name variants (OpenAlex, DBLP, CSRankings, ACL),
citation count and h-index (OpenAlex, Semantic Scholar, AMiner), paper count (all).

### Recommended combination

**OpenAlex + DBLP + CSRankings**, with the ACL Anthology and Semantic Scholar as further sources.

| Pair | Shared entities | How measured |
|---|---|---|
| OpenAlex ∩ DBLP | ≥ 10,644 | ORCID |
| OpenAlex ∩ CSRankings | ≥ 3,948 | ORCID |
| DBLP ∩ CSRankings | ≈ 12,000 | CSRankings names are DBLP names (earlier probe) |

- **Voting works:** ORCID, affiliation, country and name variants are in all three.
- **Gold standard for identity resolution:** the 10,644 ORCID pairs (OpenAlex–DBLP) and 3,948 (OpenAlex–CSRankings).
- **A real matching challenge:** the naive name rule reaches only 23–83 % precision. That leaves room for
  similarity measures, blocking (OpenAlex already has a `block_key`) and evaluation.
- **Semantic Scholar** adds a third value for citations and h-index; the **ACL Anthology** adds NLP researchers with ORCID and affiliation.

### Attribute agreement on matched pairs (preview for fusion)

| Attribute | DBLP | CSRankings | ACL Anthology | Semantic Scholar | AMiner 2014 |
|---|---|---|---|---|---|
| ORCID equal | 74 % (14,425) | 88 % (4,488) | 66 % (5,696) | 75 % (349) | – |
| Affiliation (shared institution token) | 97 % (9,928) ² | 78 % (6,052) | 85 % (7,533) | 87 % (625) | 92 % (11,433) |
| Country equal | 85 % (8,694) | 94 % (5,847) | – | – | – |
| Paper count within ×2 | 65 % | 2 % ³ | 3 % ³ | 25 % | 0.3 % ⁴ |
| h-index within ×2 | – | – | – | 42 % | 0.7 % ⁴ |

Number of compared pairs in brackets. ² loose test; DBLP current note vs OpenAlex last known institution: 67 %.
³ different scope (CSRankings: top-venue papers only; ACL: ACL papers only). ⁴ AMiner values are from about 2014.
Every ORCID disagreement is a wrong name match, which shows the name rule's errors directly.

### Caveats

1. **The OpenAlex file holds only prolific authors** (median 136 works). PhD students and young researchers are
   missing. This explains why only 16–22 % of the conference-author sources (Semantic Scholar, ACL, proceedings) match.
2. **It is not AI-only.** Half of the authors are from other fields (physics, geophysics, …). Filter by topic share before integrating.
3. **OpenAlex merges people.** 1,841 records have ≥20 name variants, often other people's names
   (one "H. Wu" record has 68). One record has 176,462 works. These records produce false name matches and inflated counts.
4. **The last known institution can be wrong:** in this file Chelsea Finn is listed at the University of Washington
   and Percy Liang at Cornell; both are at Stanford.
5. **Next step for matching:** reject a name match when both sides have different ORCIDs. That alone would remove
   most false matches (DBLP: all 3,781 name matches with two ORCIDs disagree; ACL: 1,937; CSRankings: 540).

## Per source

### 1. DBLP — ✅ ≥10,644 shared

**Selection:** person records with ≥3 papers at the 12 CSRankings AI conferences (72,528); ≥5 papers: 42,919.
Matching input: name + name variants, ORCID (person record or most frequent on publications), affiliation note.

**Match counts**

| Status | All OpenAlex | AI part |
|---|---|---|
| ORCID | 10,644 | 9,269 |
| Name, unique | 4,822 | 3,750 |
| Name + affiliation | 1,147 | 895 |
| Ambiguous | 2,736 | – |
| Not found | 53,179 | – |
| **Raw overlap** | **16,613 (22.9 %)** | 13,914 (19.2 %) |

For DBLP persons with ≥5 AI papers: 12,588 matches (29.3 %), of which 8,429 by ORCID.

**Precision of name matches:** 7 correct, 20 wrong, 3 unclear of 30. Most DBLP authors are not in the file, so
a unique namesake there is usually someone else (common Chinese names, merged OpenAlex records).
**Estimated overlap: 12,037 – 12,634.**

**Attributes compared with OpenAlex** (16,613 matched pairs)

| Attribute | DBLP filled | OpenAlex filled | Agreement |
|---|---|---|---|
| ORCID | 88 % | 94 % | 74 % equal |
| affiliation | 60 % | 100 % | 97 % loose / 67 % strict |
| country | 55 % (parsed) | 94 % | 85 % |
| paper count | 100 % | 100 % | 65 % within ×2 |
| first year | 100 % | 100 % | 43 % within 2 years |
| name variants | 14 % | 89 % | 74 % |
| citations, h-index | – | 100 % | OpenAlex only |

**Issues:** 1,225 OpenAlex records are matched by several DBLP persons (DBLP splits namesakes, e.g. "Wei Xu 0055").
In all 3,781 name matches where both sides have an ORCID, the ORCIDs differ.

### 2. CSRankings — ✅ ≥3,948 shared

**Selection:** all faculty with ≥1 paper at CSRankings AI venues (12,140), 8,852 with a real ORCID.

**Match counts**

| Status | All OpenAlex | AI part |
|---|---|---|
| ORCID | 3,948 | 3,366 |
| Name, unique | 1,923 | 1,598 |
| Name + affiliation | 184 | 146 |
| Ambiguous | 584 | – |
| Not found | 5,501 | – |
| **Raw overlap** | **6,055 (49.9 %)** | 5,110 (42.1 %) |

**Precision of name matches:** 23 correct, 5 wrong, 2 unclear of 30, the best of all sources (faculty are prolific, so they
are likely to be in the file). **Estimated overlap: 5,563 – 5,704.**

**Attributes compared with OpenAlex** (6,055 matched pairs)

| Attribute | CSRankings filled | OpenAlex filled | Agreement |
|---|---|---|---|
| ORCID | 75 % | 96 % | 88 % equal |
| affiliation | 100 % | 100 % | 78 % |
| country | 100 % | 97 % | 94 % |
| name variants | 20 % | 100 % | 74 % |
| first year | 100 % | 100 % | 31 % (different scope) |
| paper count | 100 % | 100 % | 2 % (top venues only) |
| Google Scholar ID | 91 % | – | CSRankings only |

**Issues:** 540 name matches have conflicting ORCIDs. Abbreviated affiliations ("CUHK (SZ)") defeat the token comparison;
a ROR mapping would help. 945 matches have an AI topic share below 20 %, and some of them are correct (e.g. Anru Zhang, Marc Mézard), so the AI filter is too strict for some faculty.

### 3. ACL Anthology — ✅ ≥3,759 shared

**Selection:** persons with ≥1 paper at the main ACL venues 2023–2025 (47,520), of which 26,868 have no verified Anthology ID.

**Match counts**

| Status | All OpenAlex | AI part |
|---|---|---|
| ORCID | 3,759 | 3,448 |
| Name, unique | 5,018 | 3,946 |
| Name + affiliation | 570 | 451 |
| Ambiguous | 2,146 | – |
| Not found | 36,027 | – |
| **Raw overlap** | **9,347 (19.7 %)** | 7,845 (16.5 %) |

**Precision of name matches:** 12 correct, 16 wrong, 2 unclear of 30. **Estimated overlap: 5,994 – 6,367.**

**Attributes compared with OpenAlex** (9,347 matched pairs)

| Attribute | ACL filled | OpenAlex filled | Agreement |
|---|---|---|---|
| ORCID | 62 % | 96 % | 66 % equal |
| affiliation | 81 % | 100 % | 85 % |
| name variants | 9 % | 87 % | 87 % |
| first year | 100 % | 100 % | 10 % (ACL papers only) |
| paper count | 100 % | 100 % | 3 % (ACL papers only) |
| country, citations, h-index | – | ≥96 % | OpenAlex only |

**Issues:** 1,937 name matches have conflicting ORCIDs. 1,282 name matches only work through a noisy OpenAlex alternative
name. 682 OpenAlex records are matched by several Anthology persons.

### 4. Semantic Scholar — ✅ ≈3,300+ shared (name-based)

**Selection:** all authors of all 8,346 papers of NeurIPS 2023, ICLR 2024 and ICML 2023 (30,645 author IDs).

**Match counts**

| Status | All OpenAlex | AI part |
|---|---|---|
| ORCID | 263 | 239 |
| Name, unique | 6,481 | 5,504 |
| Name + affiliation | 48 | 41 |
| Ambiguous | 3,785 | – |
| Not found | 20,068 | – |
| **Raw overlap** | **6,792 (22.2 %)** | 5,784 (18.9 %) |

**Precision of name matches:** 14 correct, 7 wrong, 9 unclear of 30. **Estimated overlap: 3,310 – 5,269.**
96 % of the matches are name-only, because S2 has ORCID for only 4 % and affiliation for 8 % of authors.

**Attributes compared with OpenAlex** (6,792 matched pairs)

| Attribute | S2 filled | OpenAlex filled | Agreement |
|---|---|---|---|
| ORCID | 5 % | 95 % | 75 % equal |
| affiliation | 9 % | 100 % | 87 % |
| citation count | 100 % | 100 % | 30 % within ×2 (OpenAlex ≈5× higher) |
| h-index | 100 % | 100 % | 42 % within ×2 |
| paper count | 100 % | 100 % | 25 % within ×2 |
| homepage | 7 % | – | S2 only |

**Issues:** most conference authors are students, who are not in the prolific-only OpenAlex file. Split S2 profiles
make count comparisons unreliable even for correct matches.

### 5. Conference proceedings — ✅ ≈5,000+ shared (name-based)

**Selection:** all 53,388 distinct author names of ICML, NeurIPS and CVPR 2023–2025 (9 volumes).

**Match counts**

| Status | All OpenAlex | AI part |
|---|---|---|
| Name, unique | 8,399 | 6,778 |
| Ambiguous | 2,306 | – |
| Not found | 42,683 | – |
| **Raw overlap** | **8,399 (15.7 %)** | 6,778 (12.7 %) |

**Precision of name matches:** 18 correct, 8 wrong, 4 unclear of 30. **Estimated overlap: 5,039 – 6,159.**
Overlap rises with activity: 10.6 % of authors with 1 paper, 28.7 % with ≥3 papers.

**Attributes compared with OpenAlex**

| Attribute | Proceedings | OpenAlex | Agreement |
|---|---|---|---|
| name | 100 % | 100 % | 74 % same display name |
| name variants | 2 % | 87 % | 100 % |
| topic (AI venue) | 100 % | 100 % | 95 % have AI/CS topics |
| affiliation, ORCID, country, citations | – | ≥95 % | OpenAlex only |

**Issues:** names only, so no tie-breaker for the 2,306 ambiguous names. NeurIPS 2025 is almost missing (64 papers online).

### 6. AMiner 2014 — ⚠️ ≈6,800+ shared, but stale

**Selection:** the 111,237 persons of the 2014 AMiner-Author file whose interests contain AI keywords.

**Match counts**

| Status | All OpenAlex | AI part |
|---|---|---|
| Name, unique | 15,645 | 11,980 |
| Name + affiliation | 1,449 | 1,055 |
| Ambiguous | 7,727 | – |
| Not found | 86,416 | – |
| **Raw overlap** | **17,094 (15.4 %)** | 13,035 (11.7 %) |

**Precision of name matches:** 12 correct, 10 wrong, 8 unclear of 30. **Estimated overlap: 6,838 – 11,396.**
The 17,094 matches point to only 11,883 distinct OpenAlex records (AMiner splits people).

**Attributes compared with OpenAlex** (17,094 matched pairs)

| Attribute | AMiner filled | OpenAlex filled | Agreement |
|---|---|---|---|
| affiliation | 67 % | 100 % | 92 % (loose) |
| research topics | 100 % | 100 % | 76 % |
| paper count | 100 % | 100 % | 0.3 % (2014 values) |
| citation count | 100 % | 100 % | 0.4 % (OpenAlex ≈230× higher) |
| h-index | 100 % | 100 % | 0.7 % |
| ORCID, country | – | ≥90 % | OpenAlex only |

**Issues:** no ORCID, so no reliable reference matches. The 2014 metrics conflict with every current value.
24 % of the matches point to OpenAlex records outside AI, many of them namesakes.
