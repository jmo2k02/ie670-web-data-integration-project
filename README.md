# ie670-web-data-integration-project

AI researchers from DBLP and OpenAlex in one integrated schema (project abstract, Table 3),
plus the overlap between the two data sets.

## Setup

Needs [uv](https://docs.astral.sh/uv/). From the repo root:

```bash
uv sync
```

## Commands

| Command | Input | Output |
|---|---|---|
| `uv run dblp-to-unified` | DBLP XML dump in `data/dblp/` (downloaded automatically, 1.1 GB) | `data/unified/dblp.jsonl` |
| `uv run openalex-to-unified <export.json>` | an OpenAlex author export | `data/unified/openalex.jsonl` |
| `uv run overlap [left.jsonl] [right.jsonl]` | two unified files (default: dblp vs openalex) | `data/overlap/<left>__<right>.json` |

```bash
uv run dblp-to-unified                                                     # ~5 min
uv run openalex-to-unified all_authors_by_subfield.json --min-ai-share 0.2 # seed of the abstract
uv run overlap
```

Options:

- `dblp-to-unified --min-ai-papers 5` selects DBLP persons with at least 5 papers at the 12 AI
  conferences (AAAI, IJCAI, CVPR, ECCV, ICCV, ICML, ICLR, KDD, NeurIPS, ACL, EMNLP, NAACL). Default 3.
- `openalex-to-unified --min-ai-share 0.2` keeps authors with at least 20 % of their topics in AI or
  Computer Vision. Default: keep all. Every team export works as input (they share the same fields);
  the broken JSON of `all_authors_by_subfield.json` is repaired while reading.
- `--name <name>` on both converters writes `data/unified/<name>.jsonl`, so several versions can sit
  side by side (e.g. `--name openalex_h12`, then `uv run overlap data/unified/dblp.jsonl data/unified/openalex_h12.jsonl`).

`data/` is git-ignored. Run `uv run pytest` for the tests.

## Integrated schema

One JSON object per line and researcher (`data/unified/schema.json` has the JSON Schema):

| Attribute | Type | DBLP | OpenAlex |
|---|---|---|---|
| `source`, `source_id` | string | `dblp`, person id (`56/953`) | `openalex`, author id (`A5023888391`) |
| `name` | string | first name of the person record, `0001` numbers removed | `display_name` |
| `name_variants` | list | other names of the person record | `display_name_alternatives` ("Last, First" flipped) |
| `orcid` | string | person record, else most frequent on its papers | `orcid` |
| `current_affiliation` | string | affiliation note without label | first last known institution |
| `country` | string | – | its country code |
| `homepage` | string | first non-profile URL | – |
| `paper_count` | integer | number of works | `works_count` |
| `first_publication_year`, `last_publication_year` | integer | from the works | from `counts_by_year` |
| `citation_count`, `h_index` | integer | – | `cited_by_count`, `summary_stats.h_index` |
| `works` | list of `{title, doi, year, venue}` | all papers of the person | `null` (exports contain no works) |

`null` means the source has no value. Fill rates per attribute are written to
`data/unified/<name>_profile.json`.

## Overlap

`overlap` measures what the abstract describes, with the ORCID iD used only for checking:

- **Confirmed by ORCID iD:** researchers whose iD is in both files.
- **Name matching without ORCID:** exact normalised name or name variant; if several records share
  the name, the current affiliation must single one out, otherwise the record counts as ambiguous.
  Each name match is checked against the iDs (correct / wrong / unverified) to get its precision.
- **Estimated overlap** = confirmed + unverified name matches × precision.

Result for DBLP (16 Oct 2026 dump, 73,499) vs. the OpenAlex seed (44,902): 9,303 confirmed by ORCID,
13,748 name matches with a precision of 70 %, estimated overlap 10,653.
