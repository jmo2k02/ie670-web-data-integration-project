# Data source check: OpenReview profiles and Semantic Scholar

Full evaluation of all of Justus' sources (incl. DBLP, CSRankings, ACL Anthology, …): see [REPORT.md](REPORT.md).

Checked 2026-10-04 against the project requirements (slide 12 of
`docs/WDI-IntroStudentProjects-HWS2026.pdf`). Use case: **AI researchers**.

```bash
uv sync
cp .env.example .env              # then fill in credentials (optional for S2)
uv run probe_semantic_scholar.py   # no key needed; uses S2_API_KEY from .env if set
uv run probe_openreview.py         # guest check; full check needs OpenReview login in .env
```

Results are in `output/<source>/summary.json`, with raw samples next to them.

## Verdict

| | OpenReview profiles | Semantic Scholar |
|---|---|---|
| Can we query it right now? | **No.** Guests are blocked (see below). | **Yes**, without a key. |
| Coverage of AI researchers | Probably very good for ML/AI conference authors (ICLR, NeurIPS, ICML, ...), but **not verified** | Very good: 12,952 distinct authors from 3,000 papers of NeurIPS'23 / ICLR'24 / ICML'23 |
| Completeness | Not measured (no access) | Poor for descriptive fields (affiliation 8 %, homepage 6 %) |
| Rate limits | 180 req / 60 s (from response headers) | Shared anonymous pool: 12 of 42 requests got 429. A key gives a dedicated 1 req/s. |
| Usable? | **Only with an OpenReview account** | **Yes**, as the "papers/metrics" source. It cannot be the only source of person attributes. |

## OpenReview profiles

### What we tried

| Endpoint (api2.openreview.net) | Guest result |
|---|---|
| `GET /profiles?id=~Yoshua_Bengio1` | 403 `ChallengeRequiredError` |
| `GET /profiles/search?term=bengio` | 403 `ForbiddenError`: "You must be logged in" |
| `GET /notes?invitation=ICLR.cc/2024/Conference/-/Submission` | 403 `ChallengeRequiredError` |
| `GET /groups?id=venues` | 200 |

The official `openreview-py` client gets the same 403 as a guest. The challenge
URL opens a "Verifying your browser" page (an interactive bot check), and the page
says *"Have an OpenReview account? Sign in to skip this check."* So guests can
no longer read profile or paper data through the API. We did not try to get past
the check.

**Fix:** one team member creates an OpenReview account. Then run
fill `OPENREVIEW_USERNAME` / `OPENREVIEW_PASSWORD` in `.env` and run `uv run probe_openreview.py`.
It pulls the profiles of ICLR 2024 submission authors and reports field fill
rates. Accounts with MFA enabled may need extra steps in the client.

### What a profile contains (from the `openreview-py` client code, not yet measured)

- `names` (several variants and a preferred name)
- `history`: a list of position, institution name/domain/country, start and end year
- `expertise`: a list of keywords
- `relations`: advisors, coauthors and coworkers (list)
- links: `homepage`, `gscholar`, `dblp`, `orcid`, `semanticScholar`, `linkedin`, `wikipedia`
- `gender` and `yearOfBirth`: optional and often private
- emails: only domains are visible to other users

Self-reported links to DBLP and Semantic Scholar would give us a gold standard
for identity resolution for free. Coverage is limited to people who submitted to
or reviewed for OpenReview venues, which is fine for AI researchers.

## Semantic Scholar

### Coverage
- Bulk paper search found 3,587 papers for NeurIPS 2023, 2,845 for ICLR 2024 and 1,914 for ICML 2023.
  The first 1,000 papers of each venue gave **12,952 distinct author IDs**, so >10,000 entities is easy.
- All 25 well-known AI researchers in the seed list were found.

### Completeness (random sample of 1,000 venue authors, `/author/batch`)

| Field | Filled |
|---|---|
| name, paperCount, citationCount, hIndex | 100 % |
| externalIds.DBLP | 88.5 % |
| externalIds.ORCID | 4.7 % |
| affiliations | **8.3 %** |
| homepage | **6.4 %** |

The 25 seed researchers look similar: affiliation 20 %, homepage 20 %, DBLP 96 %.
S2 has **no** birth date, gender, country or research-interest fields on author
records. `aliases` is documented but rejected by `/author/search` and `/author/batch`
("Unrecognized or unsupported fields").

### Reliability issues (relevant for identity resolution)
- **Split profiles:** "Yoshua Bengio" has 19 author records, 5 of them with ≥10
  papers (e.g. "Y. Bengio" with 355 papers next to "Yoshua Bengio" with 804).
- **Merged profiles:** the top-paperCount hit for "Michael I. Jordan" is
  "J. D. De Oliveira" with 6,906 papers. Author 49404145 carries two DBLP
  identities ("Hongwei Li", "Hongwei Li 0001").
- **Name formats:** 13 % of the sample have abbreviated first names ("A. Ng", "P. Abbeel").
- Counts (paperCount, hIndex) change daily, so they are good conflict material for
  fusion, but take a snapshot and record its date.

### Rate limits
Without a key, all anonymous users share one pool. With 1.1 s between calls and
backoff, 12 of 42 requests still got 429; the run took 68 s. For the real crawl,
request a free key (https://www.semanticscholar.org/product/api#api-key-form).
`/author/batch` (up to 1,000 IDs per call) and `/paper/search/bulk` (1,000 papers
per page) keep the number of calls small.

## Check against the project requirements

| # | Requirement | Status with OpenReview + S2 | Gap |
|---|---|---|---|
| 1 | 3 data sets | ❌ only 2 | **Need a third source** (see below) |
| 2 | ≥2,500 entities total (good: 10k–100k) | ✅ S2 alone gives >10k | none |
| 3 | ≥1,000 entities in ≥2 data sets | ⚠️ likely (both cover ML venue authors) but unverified | needs OpenReview access to estimate |
| 4 | ≥8 attributes; identifiable by ≥2 attributes | ⚠️ OpenReview has enough attributes. S2 has ~8, but half are IDs or metrics | name + affiliation fails in S2 (8 % affiliation) |
| 5 | ≥5 attributes in ≥2 data sets; some in 3 (voting) | ⚠️ shared: name, affiliation, homepage, DBLP ID, ORCID. In S2 most of these are sparse | **nothing besides name is in 3 sets** without a third source |
| 6 | a list attribute | ✅ S2 papers/affiliations; OpenReview history, expertise, relations | none |

### Main gaps
1. **Third data set missing.** Quick checks of candidates:
   - **CSRankings** (`csrankings.csv` on GitHub): 34,655 faculty with name,
     affiliation, homepage, Google Scholar ID and ORCID (45 % are the placeholder
     `0000-0000-…`). 20 % of the S2 venue sample match a CSRankings name exactly.
     This is a good third source for affiliation and homepage voting.
     The licence is CC BY-NC-ND, so check that this is OK for a course project.
   - **Wikidata**: only 2,572 humans with field of work = AI (575 with a birth
     date, 782 with a DBLP ID, 133 with an S2 ID). It adds birth date, nationality,
     employer and awards, but only for well-known people.
   - **DBLP**: the search API is behind a bot check from this machine, but the XML
     dump (`dblp.xml.gz`, 1.1 GB) downloads fine. It has person records with
     affiliations, homepages and ORCID, plus publication lists.
2. **Sparse descriptive attributes in S2.** Affiliation and homepage are mostly
   empty, so fusion would rely on OpenReview and the third source for them.
3. **IDs make matching trivial.** DBLP IDs exist in S2 (88 %) and OpenReview. Use
   them to build the gold standard, but match on name + affiliation (+ homepage)
   so that the identity resolution step is not trivial.
4. **OpenReview access** must be solved before the abstract deadline
   (Tue 6 Oct, 23:59). Without it, the numbers for Tables 1 and 2 cannot be produced.
