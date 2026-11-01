# Overlap confirmed by shared DOIs

Notes for the report (2026-10-25).

## Method

We compare each DBLP researcher with the OpenAlex researchers. We count the DOIs that both researchers list in
their works. We call these DOIs shared DOIs.

Co-authors list the same papers in their works. So co-authors also have shared DOIs. For this reason, we pick
the OpenAlex researcher with the most shared DOIs. We then check the other direction. Among all DBLP
researchers, our DBLP researcher must have the most shared DOIs with this OpenAlex researcher. If two
researchers have the same highest count, we reject the match. A match also needs at least five shared DOIs.
Users can change this minimum in the configuration (`overlap.min_shared_dois` in `config.yaml`).

We never use the ORCID iD to match researchers. We use the ORCID iD only to check the matches afterwards.

## Results

The method matches 13,507 DBLP researchers with OpenAlex researchers. In 12,764 of these matches, both
researchers have an ORCID iD. In 11,059 of these 12,764 matches, the two ORCID iDs are equal. So 86.6 percent
of the checked matches are correct. Name matching reaches only 73.3 percent. For comparison, 11,370
researchers have the same ORCID iD in both data sets.

Some wrong matches remain. Two co-authors can match each other. This happens when each co-author appears in
only one data set.

| Measurement | Matches | Correct | Wrong | Not checked | Share correct |
|---|---|---|---|---|---|
| Same ORCID iD | 11,370 | – | – | – | – |
| Shared DOIs (at least 5) | 13,507 | 11,059 | 1,705 | 743 | 86.6 % |
| Name matching | 15,569 | 10,589 | 3,865 | 1,115 | 73.3 % |

## Data versions

| Dataset | Version |
|---|---|
| DBLP | `prod/dblp_unified@20261025-153732-b95a21c0` |
| OpenAlex works | `prod/openalex_works@20261025-232632-8c235d55` (official) |
| OpenAlex | `prod/openalex_unified@20261025-233452-2595e05b` |
| Overlap | `prod/overlap@20261025-234158-fb8a52eb` |

The overlap version comes from commit `91aa0db` with `min_shared_dois: 5`. Load it in a notebook with
`wdi.datasets.load("prod/overlap@20261025-234158-fb8a52eb")`. The file also holds random correct and wrong
matches for manual inspection (`sample_doi_correct`, `sample_doi_wrong`).
