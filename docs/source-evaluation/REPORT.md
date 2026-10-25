# Data source evaluation: AI researchers

Checked on 2026-10-04 against the project requirements (slide 12 of
`docs/WDI-IntroStudentProjects-HWS2026.pdf`). This covers Justus' sources:
OpenReview, Semantic Scholar and the 8 additionally proposed sources.
OpenAlex, ORCID, Wikidata, Hugging Face, DBpedia and arXiv are evaluated by teammates and are not part of this report.

All numbers come from live queries made on that day, unless they are marked *(docs)*. Every source has a probe script
(`uv run probe_<source>.py`). Results are in `output/<source>/summary.json`, and the
structured per-source results are in `output/workflow_results.json`.

**Project requirements (slide 12)**

| # | Requirement |
|---|---|
| R1 | 3 different data sets (ignored here: we integrate all suitable sources) |
| R2 | ≥2,500 entities in total (good: 10k–100k) |
| R3 | ≥1,000 entities in at least two data sets |
| R4 | ≥8 attributes; entities identifiable by ≥2 attributes (e.g. name + affiliation) |
| R5 | ≥5 attributes in ≥2 data sets; some besides name in 3 (voting) |
| R6 | ideally a list attribute |

R2–R6 are rated per source below. R2 asks whether the source alone can supply enough
AI researchers. R3 is the overlap with our Semantic Scholar sample: 1,000 random authors
of NeurIPS 2023, ICLR 2024 and ICML 2023 papers.
✅ yes · ⚠️ partly · ❌ no · ⏳ not measurable yet · – not applicable.
Every requirement that is not fully met has a reason in its row and in the summary table "Why requirements are not met".

---

## Summary

### Who fits

| Source | Verdict | AI researchers | Overlap with S2 sample | Access | R2 | R3 | R4 | R5 | R6 |
|---|---|---|---|---|---|---|---|---|---|
| **DBLP** | ✅ fits | 72,445 (≥3 AI papers) | 78 % (DBLP ID) | CC0 dump, no key | ✅ | ✅ | ✅ | ✅ | ✅ |
| **CSRankings** | ✅ fits | 12,140 AI faculty | 18 % (DBLP name) | CSV on GitHub, no key; CC BY-NC-ND | ✅ | ✅ | ✅ | ✅ | ✅ |
| **ACL Anthology** | ✅ fits (NLP only) | 47,520 (2023–25) | ≤49 % (ORCID/name) | GitHub repo, no key | ✅ | ✅ | ✅ | ✅ | ✅ |
| **Semantic Scholar** | ✅ good enough | >12,952 | (reference) | Public API, key optional | ✅ | – | ⚠️ | ⚠️ | ✅ |
| **Conference proceedings** | ✅ good enough | 53,388 names | 66 % (name) | Static HTML | ✅ | ✅ | ⚠️ | ⚠️ | ✅ |
| **AMiner (2014 file)** | ✅ good enough | 111,237 (2014 data) | 14 % (name) | Dumps free, API paid | ✅ | ⚠️ | ⚠️ | ⚠️ | ✅ |
| **OpenReview** | ⏳ pending | not measured | not measured | Needs an account (approval pending) | ⏳ | ⏳ | ✅ *(docs)* | ✅ *(docs)* | ✅ |
| **GitHub API** | 🔧 auxiliary | ~9k (bio search) | ~15 % (name) | 60 req/h without token | ⚠️ | ⚠️ | ✅ | ✅ | ⚠️ |
| **Award / fellow lists** | 🔧 auxiliary | ~520 | 0.5 % | ACM/IEEE blocked | ❌ | ❌ | ⚠️ | ⚠️ | ✅ |
| **ROR** | 🔧 auxiliary (institutions) | 0 people | – | CC0 dump/API | ❌ | ❌ | ❌ | ❌ | ❌ |

**"Good enough"** means the source can deliver ≥2,500 AI researchers on its own (R2 ✅), overlaps
with the other sources by ≥1,000 people (R3 ✅ or ⚠️), and has no ❌. Six sources pass. R1
("exactly 3 data sets") is ignored on purpose: we integrate every source that is good enough.

**Recommendation**

- **Core: DBLP, CSRankings, Semantic Scholar, ACL Anthology.** All four can be fetched today
  without a key or account. They share DBLP names or ORCID iDs, which gives a gold standard.
- **Additional: conference proceedings and AMiner.** They are good enough, but add little:
  the proceedings are mostly a subset of DBLP, and the AMiner data is from about 2014.
  They are useful as extra conflict cases for fusion.
- **OpenReview** joins as soon as the account is approved. Its profile fields (career history,
  expertise, links) are exactly the descriptive data the others lack.
- **Helpers, not data sets:** ROR to normalise affiliation and country, the award lists for an
  `awards` attribute, GitHub for homepage, company and location of linked people.
- **Size:** together the core sources exceed 100,000 people. Filter DBLP to ≥5 AI papers
  (42,867) or ACL to ≥2 papers (19,442) to stay in the 10k–100k range.

### Why requirements are not met

| Source | Req. | Status | Reason |
|---|---|---|---|
| Semantic Scholar | R3 | – | Not rated: S2 is the reference sample that all overlaps are measured against. |
| Semantic Scholar | R4 | ⚠️ | ~10 attributes, but people are hard to identify: affiliation is filled for only 8 %, so name + affiliation rarely works. Author profiles are also split ("Yoshua Bengio": 19 records) or merged. |
| Semantic Scholar | R5 | ⚠️ | The shared attributes exist, but are mostly empty (affiliation 8 %, homepage 6 %, ORCID 5 %), so S2 rarely contributes a vote. |
| Conference proceedings | R4 | ⚠️ | ~8 attributes, all derived from the paper lists. The HTML pages have no affiliation, homepage or IDs (affiliations are only in the PDFs), so people can only be identified by name + coauthors. |
| Conference proceedings | R5 | ⚠️ | Only name, papers, coauthors and paper count are shared. The attributes needed for voting (affiliation, homepage, IDs) are missing. |
| AMiner (2014 file) | R3 | ⚠️ | 14 % of S2 names match (≈ 1,800 of 12,952), but only by name: there are no shared IDs and many homonyms, so the real overlap is uncertain. |
| AMiner (2014 file) | R4 | ⚠️ | 9 fields is just above 8, and the affiliation (63 %) dates from about 2014, so name + affiliation often points to an old employer. |
| AMiner (2014 file) | R5 | ⚠️ | The attributes are shared, but the 2014 values (affiliation, counts) are outdated and will conflict with every current source. The current OAG dump has only id, name and org. |
| OpenReview | R2, R3 | ⏳ | Not measurable yet: guests get HTTP 403 (browser check / login required), and the account approval is pending. R4–R6 come from the client documentation, not from data. |
| GitHub API | R2 | ⚠️ | ~9k researcher-like profiles exist, but AI researchers can only be found by bio keywords, and 60 requests/hour without a token makes 2,500 profiles take ~42 h. |
| GitHub API | R3 | ⚠️ | Only ~15 % of S2 names give one unambiguous GitHub match (6 of 40 tested). The sample is too small to confirm ≥1,000 shared people. |
| GitHub API | R6 | ⚠️ | List attributes (orgs, repos) exist, but each costs one extra request per user. |
| Award / fellow lists | R2 | ❌ | Only ≈ 520 AI award holders, far below 2,500. |
| Award / fellow lists | R3 | ❌ | 5 of 1,000 S2 authors match: fellows are senior researchers, while conference authors are mostly young. |
| Award / fellow lists | R4, R5 | ⚠️ | The AAAI page alone has only name, affiliation at election, year and citation. Everything else would come from Wikidata (a teammate's source). The ACM and IEEE pages block scripts. |
| ROR | R2–R6 | ❌ | ROR contains institutions, not people, so it cannot supply AI researcher entities. It is only a helper for normalising affiliations. |

### Joint attributes of the suitable sources

All six "good enough" sources, plus OpenReview as expected from its documentation. Values are
measured fill rates; "der." means derivable from other fields, *docs* means documented but not measured.
**# sets** counts the six measured sources only.

| Attribute | Type | S2 | DBLP | CSRankings | ACL Anth. | Proceedings | AMiner 2014 | OpenReview | # sets |
|---|---|---|---|---|---|---|---|---|---|
| name | string | 100 % | 100 % | 100 % | 100 % | 100 % | 100 % | *docs* | **6** |
| paper_count | int | 100 % | 100 % | 100 % ¹ | 100 % ¹ | 100 % ¹ | 100 % ² | – | **6** |
| affiliation | string | 8 % | 22 % | 100 % | 64 % | – | 63 % ² | *docs* | **5** |
| orcid | string | 5 % | 58 % | 73 % | 43 % | – | – | *docs* | **4** |
| name_variants | list | – | 8 % | 18 % | 4 % | 1 % | – | *docs* | **4** |
| papers | list | available | 100 % | – | 100 % | 100 % | – | – | **4** |
| first_year / last_year | int | – | 100 % | 100 % | 100 % | 100 % | – | – | **4** |
| venues | list | der. | 100 % | 100 % (areas) | 100 % | 100 % | – | – | **4** |
| homepage | url | 6 % | 13 % | 100 % | – | – | – | *docs* | **3** |
| dblp_id | string | 89 % | 100 % | 100 % ³ | – | – | – | *docs* | **3** |
| coauthors | list | der. | 100 % | – | 100 % | 100 % | – | *docs* (relations) | **3** |
| given_name / family_name | string | – | – | – | 100 % | 100 % (der.) | – | *docs* | **2** |
| affiliation_history | list | – | 7 % | – | 64 % | – | – | *docs* (career history) | **2** |
| country | string | – | der. | 100 % | – | – | – | *docs* | **2** |
| google_scholar_id | string | – | 8 % | 90 % | – | – | – | *docs* | **2** |
| openreview_id | string | – | 2 % | – | 63 % | – | – | 100 % | **2** |
| citation_count | int | 100 % | – | – | – | – | 100 % ² | – | **2** |
| h_index | int | 100 % | – | – | – | – | 100 % ² | – | **2** |
| awards | list | – | 0.1 % | 4 % | – | – | – | – | **2** |
| research_interests | list | – | – | – | – | – | 99 % | *docs* (expertise) | 1 |
| education | string | – | – | – | 2 % | – | – | *docs* | 1 |
| s2_id | string | 100 % | – | – | – | – | – | *docs* | 1 |
| wikidata_id | string | – | 12 % | – | – | – | – | – | 1 |
| gender, year of birth | string/int | – | – | – | – | – | – | *docs* (often private) | 0 |

¹ counted only within that source (AI venues / ACL venues / crawled volumes) · ² values from about 2014 ·
³ the CSRankings name is the DBLP name

**Against the requirements**

| # | Status | Evidence |
|---|---|---|
| R1 | – | Ignored on purpose: we integrate all six suitable sources instead of exactly three. |
| R2 | ✅ | Far above 2,500. The union exceeds 100k, so filter DBLP (≥5 AI papers: 42,867) and ACL (≥2 papers: 19,442). |
| R3 | ✅ | S2∩DBLP ≈ 10k, S2∩proceedings ≈ 8.5k (inflated: same venues), S2∩ACL up to ≈ 6k, S2∩CSRankings ≈ 2,400, DBLP∩CSRankings ≈ all 12k. |
| R4 | ✅ | 23 measured attributes (plus OpenReview's documented fields). Name + affiliation identifies people (CSRankings 100 %, ACL 64 %); name + coauthors works for DBLP, ACL and the proceedings. |
| R5 | ✅ | 19 attributes in ≥2 sources. In ≥3 sources: name, paper count, affiliation, ORCID, name variants, papers, years, venues, homepage, DBLP ID, coauthors. |
| R6 | ✅ | papers, coauthors, name_variants, venues, affiliation_history, awards |

**Caveats to address in the abstract**

1. **Voting is uneven.** Affiliation is in five sources but filled for only 8 % in S2 and 22 % in
   DBLP. Most votes for affiliation will come from CSRankings, ACL and AMiner.
2. **The sources are not independent.** CSRankings is built from DBLP names, S2 stores DBLP
   names, and the proceedings contain the same papers as DBLP. Matching on IDs would make identity
   resolution trivial. Use the IDs only for the **gold standard**, and match on name + affiliation
   (+ homepage, coauthors).
3. **paper_count has different meanings** in every source (all papers, AI venues only, ACL only,
   crawled volumes only, 2014 values). Either normalise it or treat it as a conflict to explain in fusion.
4. **Stale data:** AMiner values are from about 2014. Use them as a fusion example (recency), not as truth.
5. **CSRankings licence CC BY-NC-ND.** "No derivatives" may conflict with publishing an
   integrated data set. Ask the course staff.

---

## Per source

### 1. DBLP — ✅ fits

**Access**
- XML dump `https://dblp.org/xml/dblp.xml.gz`, 1.1 GB gz / ~5 GB XML. The probe parsed it in under 4 minutes.
- No authentication. Licence **CC0 1.0**.
- The search API and `/pid/` person pages answer with an Anubis bot challenge, and `robots.txt` disallows crawling. **The dump is the only clean access path.**
- With lxml 6.1.3, the parser cannot read the `.gz` directly, so the probe streams it through `gzip.open`.

**Selecting AI researchers:** count each person's papers at AI venues by DBLP key prefix
(AAAI, IJCAI, CVPR, ECCV, ICCV, ICML, ICLR, KDD, NeurIPS, ACL, EMNLP, NAACL), then apply a threshold.

**Requirements**

| | |
|---|---|
| R2 ✅ | 220,691 persons with ≥1 AI paper · **72,445 with ≥3** · 42,867 with ≥5 · 61,751 with ≥3 since 2018 |
| R3 ✅ | 783/1,000 S2 authors match by DBLP name (ID match); 720 by normalised name alone |
| R4 ✅ | ~15 attributes; name + coauthors / ORCID identify people (affiliation only 22 %) |
| R5 ✅ | shares name, affiliation, homepage, ORCID, Scholar ID, paper count with S2 and CSRankings |
| R6 ✅ | coauthors, papers, name_variants, affiliation_history, awards |

**Attributes** (sample: 938 AI persons)

| Attribute | Field | Fill |
|---|---|---|
| name | `www/author[1]` | 100 % |
| dblp_id | `www/@key` | 100 % |
| name_variants (list) | `www/author[2..]` | 8 % |
| affiliation | `note[@type=affiliation]` | 22 % (29 % for ≥3 AI papers) |
| affiliation_history (list) | `note[@type=affiliation][@label]` | 7 % |
| homepage | `www/url` | 13 % |
| orcid | `author/@orcid` (person or publications) | 58 % |
| google_scholar_id / wikidata_id / twitter / github / other links | `www/url` | 8 % / 12 % / 1 % / 1 % / 4 % |
| awards (list) | `note[@type=award]` | 0.1 % |
| paper_count, AI paper count, first/last year, research areas (list) | derived from publications | 100 % |
| papers (list), coauthors (list) | publication records | 100 % |

**Issues:** 16,494 disambiguation pages among AI names, where papers aren't assigned to a person. Names carry
suffixes like `" 0013"`. ORCID format is mixed. Affiliation is free text with the country embedded.

**Sources**

- **Origin:** Curated by hand (Schloss Dagstuhl / Univ. of Trier) from publisher and venue tables of contents and arXiv. Staff add affiliations and homepages, which can be outdated.
- **Depends on:** no other candidate; CSRankings, Semantic Scholar and AMiner build on DBLP.
- **Docs:** <https://dblp.org/faq/> · <https://dblp.org/xml/README.txt>


### 2. CSRankings — ✅ fits

**Access**
- Static CSVs on GitHub raw (`csrankings.csv`, `generated-author-info.csv`, `institutions.csv`, `dblp-aliases.csv`, `acm-fellows.csv`, `turing.csv`), about 26 MB.
- No authentication, and no rate-limit headers.
- Licence **CC BY-NC-ND 4.0**: non-commercial, no derivatives. Clarify with the course staff.
- Covers **faculty only**: no students, no industry researchers.

**Selecting AI researchers:** join with `generated-author-info.csv` and keep faculty with
papers in the CSRankings AI areas: ai, vision, mlmining, nlp.

**Requirements**

| | |
|---|---|
| R2 ✅ | 34,655 faculty in total; **12,140 with ≥1 AI paper**, 8,248 with ≥3 |
| R3 ✅ | 184/1,000 S2 authors (DBLP name), ≈ 2,400 of the S2 venue authors; near-complete overlap with DBLP |
| R4 ✅ | ~12 attributes; **name + affiliation 100 % filled** |
| R5 ✅ | shares name, affiliation, homepage, ORCID, Scholar ID, paper count with DBLP/S2 |
| R6 ✅ | research areas, name_variants, awards |

**Attributes** (all 12,140 AI faculty)

| Attribute | Field | Fill |
|---|---|---|
| name | `name` (= DBLP name) | 100 % |
| affiliation | `affiliation` | 100 % |
| homepage | `homepage` | 100 % |
| country, region | `institutions.csv` | 100 % |
| google_scholar_id | `scholarid` | 90 % |
| orcid | `orcid` | 73 % (placeholder `0000-0000-…` excluded) |
| name_variants (list) | `dblp-aliases.csv` | 18 % |
| research areas (list) | `generated-author-info.csv` | 100 % |
| AI paper count, first/last year | `generated-author-info.csv` | 100 % |
| awards (list) | `acm-fellows.csv`, `turing.csv` | 4 % |

**Issues:** there is one row per person, so no affiliation history. Placeholders `NOSCHOLARPAGE` and
`0000-0000-0000-0000` must be treated as missing. The data is derived from DBLP, so it is not independent of it.

**Sources**

- **Origin:** Faculty list (affiliation, homepage, Scholar ID) maintained through reviewed GitHub contributions, checked against faculty homepages. Names and paper counts are generated from the DBLP dump.
- **Depends on:** Names and paper counts come from DBLP; affiliation and homepage are maintained independently.
- **Docs:** <https://github.com/emeryberger/CSrankings/blob/gh-pages/README.md> · <https://csrankings.org/faq.html>


### 3. ACL Anthology — ✅ fits (NLP researchers only)

**Access**
- GitHub repo `acl-org/acl-anthology` (`data/json/people.json` + `data/xml/*.xml`): a 58 MB tarball that downloads in 7 s.
- No authentication.
- Licences: code Apache 2.0 (measured); metadata CC BY 4.0 since 2016 *(docs)*.

**Selecting AI researchers:** every author is an NLP/CL researcher. Filter by venue and year from the XML file name.

**Requirements**

| | |
|---|---|
| R2 ✅ | **47,520 persons** at main venues 2023–2025 (19,442 with ≥2 papers); 134,460 overall |
| R3 ✅ | 488/1,000 S2 authors via ORCID (19) + name. This is an upper bound: 68 are ambiguous |
| R4 ✅ | ~12 attributes; name + affiliation 64 %, name + ORCID 43 % |
| R5 ✅ | shares name, affiliation, ORCID, paper count, papers/coauthors |
| R6 ✅ | affiliation_history, name_variants, papers, coauthors, venues |

**Attributes** (sample: 1,000 persons)

| Attribute | Field | Fill |
|---|---|---|
| person id | `author/@id` or name slug | 100 % |
| name, given/family name | `author/first`, `author/last` | 100 % |
| name_variants (list) | `people.json names[]` | 4 % |
| orcid | `people.json` / `author/@orcid` | 43 % |
| openreview_id | `author/@openreview` | 63 % |
| affiliation (latest) / affiliation_history (list) | `author/affiliation` per paper | 64 % |
| education | `people.json degree` | 2 % |
| paper_count, papers (list), coauthors (list), venues/years (list) | XML | 100 % |

**Issues:** per-paper affiliations only exist from 2022 on. Only 44 % of persons have a verified ID;
the rest are resolved by name slug. There's no homepage, country or gender. The **OpenReview IDs** in
the XML would make a good gold-standard link to OpenReview.

**Sources**

- **Origin:** Official proceedings sent in by the publication chairs (START / OpenReview via aclpub2). Authors enter their own names, affiliation and ORCID at submission; editors fix name variants by hand.
- **Depends on:** OpenReview IDs (and possibly affiliations) come from OpenReview. DBLP and Semantic Scholar harvest the Anthology, not the other way round.
- **Docs:** <https://aclanthology.org/info/development/> · <https://github.com/acl-org/acl-anthology>


### 4. Semantic Scholar — ✅ good enough (sparse descriptive data)

**Access**
- Public Graph API (`api.semanticscholar.org/graph/v1`) with **no key needed**.
- Anonymous calls share one pool: 12 of 42 requests got 429. A free key gives a dedicated 1 req/s.
- Endpoints used: `author/search`, `paper/search/bulk`, `author/batch` (up to 1,000 IDs per call).
- The `aliases` field is documented but rejected by the API.

**Selecting AI researchers:** author records have no topic field. Select through papers at AI venues
(`paper/search/bulk?venue=…&year=…`). `fieldsOfStudy` only goes down to "Computer Science".

**Requirements**

| | |
|---|---|
| R2 ✅ | 12,952 distinct authors from the first 3,000 papers of 3 venues (8,346 papers available) |
| R3 – | **Not rated:** S2 is the reference sample that all overlaps are measured against |
| R4 ⚠️ | ~10 attributes. **Not fully met because** affiliation is filled for only 8 %, so name + affiliation rarely identifies a person; author profiles are also split or merged |
| R5 ⚠️ | shares name, affiliation, homepage, ORCID, DBLP ID, paper count. **Not fully met because** most are nearly empty (affiliation 8 %, homepage 6 %, ORCID 5 %), so S2 rarely adds a vote |
| R6 ✅ | papers (list), affiliations (list) |

**Attributes** (sample: 1,000 venue authors)

| Attribute | Field | Fill |
|---|---|---|
| s2_id, url | `authorId`, `url` | 100 % |
| name | `name` | 100 % |
| paper_count, citation_count, h_index | `paperCount`, `citationCount`, `hIndex` | 100 % |
| dblp_id | `externalIds.DBLP` | 89 % |
| orcid | `externalIds.ORCID` | 5 % |
| affiliation (list) | `affiliations` | 8 % |
| homepage | `homepage` | 6 % |
| papers (list) | `papers` | available, not measured |

**Issues:** "Yoshua Bengio" is split over 19 records, and some records merge different people.
13 % of names are abbreviated. The metrics change daily, so take a dated snapshot.

**Sources**

- **Origin:** Publisher feeds, arXiv, DBLP, ACL Anthology, formerly Microsoft Academic Graph, plus its own PDF crawl. Author profiles are built by a machine-learning model (S2AND); affiliation and homepage come mostly from authors who claimed their profile.
- **Depends on:** Depends on DBLP (paper lists, DBLP IDs), ACL Anthology and MAG, so it is not independent for paper data.
- **Docs:** <https://arxiv.org/abs/2301.10140> · <https://www.semanticscholar.org/faq> · <https://github.com/allenai/S2AND>


### 5. OpenReview profiles — ⏳ blocked until the account is approved

**Access**
- API v2 (`api2.openreview.net`) / `openreview-py`.
- **Guests are blocked:** `profiles` and `notes` return 403 `ChallengeRequiredError` (browser verification), and `profiles/search` says "must be logged in".
- Rate limit 180 req/60 s (headers). An account was requested on 2026-10-04 and approval is pending.
- Run `probe_openreview.py` with credentials in `.env` once access is granted.

**Selecting AI researchers:** authors of ICLR, NeurIPS, ICML and TMLR submissions (all hosted on OpenReview).

**Requirements**

| | |
|---|---|
| R2 ⏳ | **Not measurable yet:** guests get HTTP 403 (browser check / login required); the account approval is pending |
| R3 ⏳ | **Not measurable yet:** same reason; the overlap can only be checked with a login |
| R4 ✅ | many profile fields *(from the client code)*; name + current institution should identify people |
| R5 ✅ | homepage, DBLP, ORCID, Scholar links and institution are shared with other sources *(docs)* |
| R6 ✅ | names, career history, expertise, relations |

**Attributes** *(from the client code, fill rates not measured)*: names (list), career history
(position, institution, domain, country, years; list), expertise keywords (list), relations
(advisors/coauthors; list), homepage, DBLP, Semantic Scholar, ORCID, Google Scholar, LinkedIn,
Wikipedia links, gender and year of birth (often private), email domains.

**Sources**

- **Origin:** Entered by the researchers themselves (needed to submit or review), moderated by OpenReview staff. Publications come from OpenReview venues, plus an optional import from DBLP.
- **Depends on:** Career history and expertise are independent; publication lists can be copied from DBLP.
- **Docs:** <https://docs.openreview.net/getting-started/creating-an-openreview-profile> · <https://openreview.net/about>


### 6. Conference proceedings (PMLR, NeurIPS, CVF) — ✅ good enough (no affiliations)

**Access**
- Static HTML index pages: one per volume, 9 volumes (ICML, NeurIPS and CVPR 2023–25).
- No authentication, no rate-limit headers, `robots.txt` 404.
- No open data licence: copyright stays with the authors / PMLR / CVF.
- NeurIPS 2025 is incomplete (64 papers). ICLR lives on OpenReview (login needed).

**Requirements**

| | |
|---|---|
| R2 ✅ | 23,805 papers → **53,388 distinct author names** |
| R3 ✅ | 655/1,000 S2 names. Inflated, because the S2 sample comes from the same volumes |
| R4 ⚠️ | ~8 attributes, all derived from papers. **Not fully met because** the pages have **no affiliation, homepage or IDs** (affiliations are only in the PDFs), so people can only be identified by name + coauthors |
| R5 ⚠️ | shares only name, papers, coauthors, paper count. **Not fully met because** the attributes needed for voting (affiliation, homepage, IDs) are missing |
| R6 ✅ | papers, coauthors, venues |

**Attributes:** name, given/family name (derived), name_variants (1 %), papers (list), coauthors
(list), paper_count, venues (list), first/last year, OpenReview forum link (PMLR, 43 %),
affiliation 0 % (it is only inside the PDFs).

**Issues:** the entities are name strings: 1,429 first+last collisions and 602 multi-spelling names.
It is largely a subset of DBLP/S2.

**Sources**

- **Origin:** Official accepted-paper lists exported by the organisers from the submission systems (often OpenReview, or CMT). Names are as the authors typed them; affiliations are only in the PDFs.
- **Depends on:** Upstream of DBLP and Semantic Scholar; author data overlaps with OpenReview for NeurIPS and ICML.
- **Docs:** <https://github.com/mlresearch/mlresearch.github.io> · <https://proceedings.neurips.cc/>


### 7. AMiner / Open Academic Graph — ✅ good enough (2014 data)

**Access**
- OAG v3.3 person dump: free, 1.2 GB zip, but **only id, name and org**.
- Publications: 119 GB (not downloaded).
- AMiner-Author file: free, from about 2014.
- AMiner API: **account + paid token** (person detail 1 CNY per call); without a token it returns HTTP 500 `40308`.
- Licence ODC-BY *(docs, not confirmed live)*.

**Selecting AI researchers:** only the 2014 file allows it, via an `interests` keyword match.

**Requirements**

| | |
|---|---|
| R2 ✅ | 111,237 AI-keyword persons (2014 file); OAG has 34.4 M persons that can't be filtered to AI |
| R3 ⚠️ | 14 % of S2 names (≈ 1,800 of 12,952). **Not fully met because** matching is by name only: no shared IDs and many homonyms, so the real overlap is uncertain |
| R4 ⚠️ | 9 fields. **Not fully met because** affiliation (63 %) is from about 2014, so name + affiliation often points to an old employer |
| R5 ⚠️ | shares name, affiliation, paper/citation count, h-index. **Not fully met because** the 2014 values conflict with every current source |
| R6 ✅ | interests (list) |

**Attributes:** id, name, affiliation (86 % OAG / 63 % 2014), paper_count, citation_count,
h_index, p/up-index, interests (list, 99 %). The AI 2000 list (2,000 rows) adds gender, country and rank.
Awards, education and position are API-only (paid).

**Sources**

- **Origin:** Crawled automatically: homepages and bibliographic databases, with profile extraction and author disambiguation. The 2014 file is built mainly on DBLP/ACM; OAG links AMiner to Microsoft Academic Graph.
- **Depends on:** Depends on DBLP and MAG, so it is not independent for paper data or metrics.
- **Docs:** <https://www.aminer.cn/citation> · <https://www.aminer.cn/oag-2-1> · <https://arxiv.org/abs/2103.00226>


### 8. GitHub API — 🔧 auxiliary

**Access**
- REST API, **60 req/h without a token**; search 10/min with max 1,000 results per query.
- A token (5,000/h) needs an account.
- GitHub's Acceptable Use Policy allows research use of personal data only if the results are open access *(docs)*.

**Selecting AI researchers:** no field filter, only self-written bio keywords
(`"research scientist" in:bio`: 6,381; `"PhD student" "machine learning"`: 1,694).

**Requirements**

| | |
|---|---|
| R2 ⚠️ | ~9k researcher-like hits. **Not fully met because** AI researchers can only be found by bio keywords, and 2,500 profiles take ~42 h at 60 requests/hour without a token |
| R3 ⚠️ | 6/40 S2 names give a plausible unique match (≈ 15 %). **Not fully met because** many names are ambiguous and the test sample is too small to confirm ≥1,000 |
| R4 ✅ | ~12 attributes; name + company (71 %) or homepage (83 %) |
| R5 ✅ | shares name, affiliation, homepage, country, twitter |
| R6 ⚠️ | orgs/repos are lists. **Not fully met because** each costs one extra request per user |

**Attributes** (sample: 42 profiles, biased towards researchers): login, name, company (71 %),
blog/homepage (83 %), location (74 %), bio (100 %), twitter (48 %), followers, public repos,
email (0 %).

**Sources**

- **Origin:** Entered by the users in their profile settings; GitHub does not verify it or enrich it.
- **Depends on:** Independent of all other candidates.
- **Docs:** <https://docs.github.com/en/rest/users/users#get-a-user>


### 9. Award / fellow lists — 🔧 auxiliary

**Access**
- AAAI Fellows page: fetch once, because `robots.txt` asks for a 12 h crawl delay.
- **ACM pages are blocked** (HTTP 403 from Cloudflare), and the **IEEE directory is blocked** (AWS WAF challenge). Neither was bypassed.
- The ACM Fellow and Turing lists are also available as CSVs in the CSRankings repo.

**Requirements**

| | |
|---|---|
| R2 ❌ | **Not met because** there are only ≈ 520 AI award holders, far below 2,500 |
| R3 ❌ | **Not met because** only 5/1,000 S2 authors match: fellows are senior, conference authors mostly young |
| R4 ⚠️ | **Not fully met because** the AAAI page alone has only name, affiliation at election, year and citation; richer data comes only through Wikidata (teammate's source), and the ACM/IEEE pages block scripts |
| R5 ⚠️ | **Not fully met because** only name and affiliation are shared without Wikidata |
| R6 ✅ | awards (list) |

**Use:** an extra `awards` list attribute, joined by name or Wikidata/DBLP IDs.

**Sources**

- **Origin:** Official records: peer nominations, elected by committees of AAAI, ACM and IEEE. The affiliation is the one at the time of the award and is not updated later.
- **Depends on:** Independent; Wikidata copies from these lists, not the other way round.
- **Docs:** <https://aaai.org/about-aaai/aaai-awards/the-aaai-fellows-program/> · <https://awards.acm.org/fellows>


### 10. ROR (Research Organization Registry) — 🔧 auxiliary

**Access**
- REST API + Zenodo dump (37.5 MB), no authentication, licence **CC0**.
- No rate-limit headers were seen in 145 requests (*docs*: ~2,000 per 5 min).

**Requirements:** ❌ R2–R6 **not met because** ROR contains institutions, not people, so it cannot supply AI researcher entities.

**Content:** 141,528 organisations, of which 29,769 are active education organisations. **No people.**

**Use:** normalise free-text affiliations to ROR IDs. 69 % of the S2 affiliation strings and 73 % of
the AI 2000 org names got a confident match. This also adds country, city, org type and Wikidata ID.
It makes affiliation and country comparable across sources for identity resolution and fusion.

**Sources**

- **Origin:** Started in 2019 from the GRID database; since then curated through community change requests (California Digital Library, Crossref, DataCite).
- **Depends on:** Linked to Wikidata, ISNI and Crossref Funder IDs; no person data.
- **Docs:** <https://ror.org/about/>
