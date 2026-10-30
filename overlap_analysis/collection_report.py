"""Read a completed collector folder and produce one offline Markdown report."""

import hashlib
import json
import re
from collections import Counter
from datetime import date, datetime, timezone
from pathlib import Path

from .client import PUBLICATION_TYPES, publication_start_date
from .data import build_doi_index, load_population, load_selected_profiles
from .metrics import compare_works, summarize
from .normalization import name_similarity, normalize_doi
from .reports import title_report_lines


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _read_saved(root: Path, author: dict, manifest: dict) -> dict:
    """Fail closed: absent or damaged results cannot masquerade as empty works."""
    aid = author["id"].split("/")[-1]
    def require(condition: bool) -> None:
        if not condition:
            raise ValueError("Invalid saved record")
    try:
        record = json.loads((root / "authors" / f"{aid}.json").read_text(encoding="utf-8"))
        policy = manifest["policy"]
        require(record["schema_version"] == 1)
        require(record["collection_id"] == manifest["collection_id"])
        require(record["id"] == author["id"] and record["author_index"] == author["index"])
        require(record["display_name"] == author["display_name"] and record["orcid"] == author["orcid"])
        require(record["collection_from_date"] == policy["from_date"])
        require(record["collection_as_of"] == policy["as_of"])
        require(datetime.fromisoformat(record["fetched_at"]).tzinfo is not None)
        require(record["source_request"] == {
            "filter": f"authorships.author.id:{aid},type:{'|'.join(policy['types'])},"
                      f"from_publication_date:{policy['from_date']},to_publication_date:{policy['as_of']}",
            "sort": "publication_date:desc", "per_page": policy["max_works"],
            "select": ",".join(policy["fields"]), "corpus": policy["corpus"],
        })
        works, total = record["works"], record["total_matching_recent_works"]
        require(isinstance(works, list) and type(total) is int and total >= 0)
        require(record["recent_works_count"] == len(works) == min(total, policy["max_works"]))
        seen, prior = set(), None
        lower, upper = date.fromisoformat(policy["from_date"]), date.fromisoformat(policy["as_of"])
        for work in works:
            require(re.fullmatch(r"https://openalex\.org/W\d+", work["id"]) is not None)
            require(work["id"] not in seen)
            seen.add(work["id"])
            published = date.fromisoformat(work["publication_date"])
            require(lower <= published <= upper and (prior is None or prior >= published))
            require(work["type"] in policy["types"])
            require(set(work) == set(policy["fields"]))
            prior = published
        return record
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise ValueError(f"Missing or invalid saved result for {aid}; repair or resume the collection first") from None


def run_collection_report(
    collection: Path, openalex: Path, orcid: Path, output: Path, *,
    limits: tuple[int, ...] = (5, 10, 20, 50), name_threshold: float = 0.8,
    as_of: date | None = None, years: int | None = None,
) -> dict:
    if not limits or any(not 1 <= k <= 100 for k in limits):
        raise ValueError("Publication limits must be between 1 and 100")
    if not 0 <= name_threshold <= 1:
        raise ValueError("Name threshold must be between 0 and 1")
    limits = tuple(sorted(set(limits)))
    manifest = json.loads((collection / "manifest.json").read_text(encoding="utf-8"))
    policy = manifest["policy"]
    cutoff = date.fromisoformat(policy["as_of"])
    lower = publication_start_date(cutoff, policy["years"])
    if (manifest["schema_version"] != 1 or policy["corpus"] != "core"
            or policy["types"] != list(PUBLICATION_TYPES) or lower is None
            or lower.isoformat() != policy["from_date"] or not 1 <= policy["max_works"] <= 100):
        raise ValueError("Unsupported or invalid collection policy")
    if (as_of is not None and as_of != cutoff) or (years is not None and years != policy["years"]):
        raise ValueError("Use the collection's saved date/year settings for this report")
    if max(limits) > policy["max_works"]:
        raise ValueError("Requested publication limit exceeds the saved collection cap")
    identity = {key: manifest[key] for key in ("schema_version", "source_sha256", "index_sha256", "policy")}
    if hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest() != manifest["collection_id"]:
        raise ValueError("Collection identity does not match its manifest")
    if _digest(collection / "author_index.json") != manifest["index_sha256"]:
        raise ValueError("Collection author index checksum mismatch")
    if _digest(openalex) != manifest["source_sha256"]:
        raise ValueError("OpenAlex input differs from the author file used by the collection")
    orcid_hash = _digest(orcid)
    index = json.loads((collection / "author_index.json").read_text(encoding="utf-8"))
    if not isinstance(index, list) or len(index) != manifest["author_count"]:
        raise ValueError("Collection author index count mismatch")
    indexed = {}
    for position, author in enumerate(index, 1):
        aid = author["id"]
        if not re.fullmatch(r"https://openalex\.org/A\d+", aid) or aid in indexed or author["index"] != position:
            raise ValueError("Invalid or duplicate author in the collection index")
        indexed[aid] = author
    expected = {a.split("/")[-1] + ".json" for a in indexed}
    if {p.name for p in (collection / "authors").glob("*.json")} != expected:
        raise ValueError("Collection author files are incomplete or contain unexpected results")

    print("Reading reference pairs and saved ORCID publication evidence...", flush=True)
    population = load_population(openalex, orcid)
    pairs = population.pairs
    if not pairs:
        raise ValueError("No unambiguous reference pairs exist in these datasets")
    if population.statistics["openalex_records"] != len(index):
        raise ValueError("Collection and original input author counts differ")
    selected = {"https://openalex.org/" + p.openalex_id for p in pairs}
    if not selected <= indexed.keys():
        raise ValueError("Some reference authors are missing from the collection index")
    profiles = load_selected_profiles(orcid, {p.orcid for p in pairs})
    print(f"Collection: {len(index):,} authors; reference pairs: {len(pairs):,}. "
          "Validating saved results and indexing comparison DOIs...", flush=True)
    targets, total_works, fetched_first, fetched_last = set(), 0, None, None
    for number, author in enumerate(index, 1):
        record = _read_saved(collection, author, manifest)
        total_works += len(record["works"])
        fetched = datetime.fromisoformat(record["fetched_at"])
        fetched_first = fetched if fetched_first is None else min(fetched_first, fetched)
        fetched_last = fetched if fetched_last is None else max(fetched_last, fetched)
        if author["id"] in selected:
            targets.update(doi for work in record["works"][:max(limits)]
                           if (doi := normalize_doi(work.get("doi"))))
        if number % 5000 == 0:
            print(f"Validated {number:,}/{len(index):,} saved author records...", flush=True)
    print("Scanning all local ORCID profiles for publication-sharing competitors...", flush=True)
    doi_index = build_doi_index(orcid, targets)
    del targets
    rows, examples, title_disagreements = [], {}, []
    # Only small scalar metric rows and bounded examples are retained; works stay on disk.
    for number, pair in enumerate(pairs, 1):
        author = indexed["https://openalex.org/" + pair.openalex_id]
        works = _read_saved(collection, author, manifest)["works"]
        stored = profiles[pair.orcid]
        reference_similarity = name_similarity(pair.openalex_aliases, pair.orcid_aliases)
        similarities = {}
        for k in limits:
            compared = compare_works(works, stored, k)
            counts = Counter()
            for doi in {d for work in works[:k] if (d := normalize_doi(work.get("doi")))}:
                counts.update(doi_index.get(doi, set()))
            similar = []
            for candidate in sorted(set(counts) - {pair.orcid}):
                if candidate not in similarities:
                    similarities[candidate] = name_similarity(pair.openalex_aliases, population.orcid_names.get(candidate, ()))
                if similarities[candidate] >= name_threshold:
                    similar.append(candidate)
            row = {key: value for key, value in compared.items() if not isinstance(value, list)}
            row.update({"k": k, "status": "ok", "orcid_work_entries": stored.work_entries,
                        "orcid_unique_dois": len(stored.dois), "similar_name_competitors": len(similar),
                        "reference_name_pass": reference_similarity >= name_threshold})
            rows.append(row)
            if k == max(limits):
                example = {"author": pair.openalex_name, "openalex_id": pair.openalex_id,
                           "orcid": pair.orcid, "shared_dois": row["shared_doi_count"],
                           "shared_titles": row["shared_title_count"],
                           "title_examples": "; ".join(compared["shared_titles"][:3]),
                           "competitors": "; ".join(
                               f"{candidate} ({(population.orcid_names.get(candidate) or ('',))[0]})"
                               for candidate in similar[:3])}
                categories = []
                if row["shared_doi_count"]: categories.append("Shared DOI")
                if row["shared_doi_count"] and not row["shared_title_count"]:
                    categories.append("DOI overlap without any title overlap")
                if row["doi_title_disagree_count"]:
                    categories.append("Same DOI but different normalized titles")
                if stored.dois and row["openalex_unique_dois"] and not row["shared_doi_count"]:
                    categories.append("Zero DOI overlap despite usable DOIs")
                if not stored.work_entries: categories.append("ORCID has no saved works")
                if row["shared_title_count"] and not row["shared_doi_count"]:
                    categories.append("Title evidence without DOI overlap")
                if similar: categories.append("Similar-name publication-sharing competitor")
                for category in categories:
                    if len(examples.setdefault(category, [])) < 5:
                        examples[category].append(example)
                for mismatch in compared["doi_title_disagreements"]:
                    if len(title_disagreements) < 5:
                        title_disagreements.append({"openalex_id": pair.openalex_id, **mismatch})
        if number % 5000 == 0:
            print(f"Compared {number:,}/{len(pairs):,} reference pairs...", flush=True)

    metrics = summarize(rows)
    for k, result in metrics.items():
        group = [r for r in rows if r["k"] == int(k)]
        result["pairs_with_doi_or_title_overlap"] = sum(r["shared_doi_count"] > 0 or r["shared_title_count"] > 0 for r in group)
        result["orcid_works_without_dois"] = sum(r["orcid_work_entries"] > 0 and not r["orcid_unique_dois"] for r in group)
        result["orcid_has_dois_openalex_does_not"] = sum(r["orcid_unique_dois"] > 0 and not r["openalex_unique_dois"] for r in group)
        result["both_without_dois"] = sum(not r["orcid_unique_dois"] and not r["openalex_unique_dois"] for r in group)
    summary = {"complete": True, "sample_size": len(pairs), "collection_authors": len(index),
               "collection_work_records": total_works, "collection_id": manifest["collection_id"],
               "population": population.statistics, "metrics": metrics, "policy": policy,
               "name_threshold": name_threshold, "examples": examples,
               "title_disagreements": title_disagreements,
               "multiple_observed_orcid_pairs": sum(p.observed_orcid_count > 1 for p in pairs),
               "source_sha256": manifest["source_sha256"], "orcid_sha256": orcid_hash,
               "collection_path": str(collection.resolve()), "openalex_path": str(openalex.resolve()),
               "orcid_path": str(orcid.resolve()), "fetched_first": fetched_first.isoformat(),
               "fetched_last": fetched_last.isoformat()}
    _write_report(output / "report.md", summary)
    print(f"Markdown report: {(output / 'report.md').resolve()}", flush=True)
    return summary


def _write_report(path: Path, summary: dict) -> None:
    def pct(value: float | None) -> str:
        return "n/a" if value is None else f"{value:.2f}%"
    def cell(value: object) -> str:
        return str(value).replace("|", "\\|").replace("\n", " ").replace("\r", " ")
    policy, population, metrics = summary["policy"], summary["population"], summary["metrics"]
    largest = metrics[str(max(map(int, metrics)))]
    lines = [
        "# OpenAlex–ORCID publication overlap: full collection", "",
        f"Generated: {datetime.now(timezone.utc).isoformat()}. Analysis status: **complete**.",
        "",
        f"Validated **{summary['collection_authors']:,}** saved OpenAlex author records containing "
        f"**{summary['collection_work_records']:,}** author–work records. "
        f"Compared **{summary['sample_size']:,}** unambiguous reference pairs; no sampling was performed.",
        f"Publication window: **{policy['from_date']} through {policy['as_of']}**, inclusive; "
        f"newest **{policy['max_works']}** eligible publications per author, core corpus.",
        "This run used local files only: **zero API requests**, no credentials required. "
        "Only this Markdown report was written; no publication data, caches, CSVs or JSON datasets were copied.",
        "", "## Results", "",
        "| Latest works | Compared pairs | DOI-usable pairs | ≥1 shared DOI | ≥2 shared DOIs | ≥1 / all pairs | ≥1 / DOI-usable | ≥2 / DOI-usable | Zero DOI overlap / usable | Similar-name competitors | DOI fill |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for k, r in metrics.items():
        lines.append(f"| {k} | {r['successful_fetches']:,} | {r['doi_usable_pairs']:,} | {r['at_least_one_shared_doi']:,} | {r['at_least_two_shared_dois']:,} | {pct(r['at_least_one_pct_successful'])} | {pct(r['at_least_one_pct_usable'])} | {pct(r['at_least_two_pct_usable'])} | {r['zero_shared_doi_among_usable']:,} | {r['pairs_with_similar_name_competitors']:,} | {pct(r['recent_publication_doi_fill_pct'])} |")
    lines += title_report_lines(metrics, summary["name_threshold"])
    lines += ["", "## Coverage and denominators", "",
        f"The local ORCID export has {population['orcid_records']:,} records and {population['orcid_unique_ids']:,} unique valid IDs. "
        f"There are {population['shared_primary_orcid_ids']:,} shared primary ORCID IDs; "
        f"{population.get('excluded_ambiguous_shared_ids', 0):,} ambiguous shared-ID groups are excluded.",
        f"Of the {summary['collection_authors']:,} collected OpenAlex authors, "
        f"{summary['collection_authors'] - summary['sample_size']:,} lack an unambiguous reference counterpart. "
        "Their author files remain in the collection; they are outside this evaluation subset.",
        "", f"For the largest requested prefix ({max(map(int, metrics))} works), the following groups are disjoint:", "",
        "| DOI comparison status | Reference pairs |", "|---|---|",
        f"| Usable DOI on both sides | {largest['doi_usable_pairs']:,} |",
        f"| ORCID has no saved works | {largest['pairs_without_orcid_works']:,} |",
        f"| ORCID has works but no usable DOI | {largest['orcid_works_without_dois']:,} |",
        f"| ORCID has usable DOIs; OpenAlex recent works do not | {largest['orcid_has_dois_openalex_does_not']:,} |",
        f"| Total reference pairs | {summary['sample_size']:,} |", "",
        f"In total, {largest['pairs_without_openalex_dois']:,} reference authors lack usable DOIs in their "
        f"OpenAlex recent works; {largest['both_without_dois']:,} of them also lack ORCID DOI evidence and "
        "are already counted in the ORCID categories. "
        f"{largest['pairs_without_openalex_works']:,} reference authors have no eligible recent OpenAlex works.",
        "", "## Method and interpretation", "",
        "- The same normalization, publication-prefix comparison, reference-pair rules and name-similarity functions as the 200-author pilot are used. This run covers all eligible pairs.",
        "- Reference pairs agree on normalized primary ORCID; duplicate-ID groups are excluded. ORCID is an evaluation label, not a similarity feature or manually verified ground truth. DOI is also an identifier: its overlap and title-agreement checks are evaluation diagnostics, not input features for author matching by names and publication titles.",
        "- Publication types: " + ", ".join(policy["types"]) + ". Works are newest first across all venues and topics. The saved collection policy is used without changing dates or fetching more works.",
        "- The first k records are selected before DOI filtering. DOI resolver URLs and letter case are normalized; duplicate DOI values are counted once per author. Missing DOIs are not replaced by older publications.",
        "- Each prefix is compared against the entire saved ORCID works list. The ORCID export lacks per-publication years and work-type labels. Title overlap uses exact normalized titles, not fuzzy title similarity.",
        "- Empty OpenAlex work lists are successful saved responses. Missing, corrupt or incompatible author files abort report generation instead of being counted as zero overlap.",
        f"- All local ORCID profiles are scanned for DOI-sharing alternatives. A similar-name competitor shares at least one DOI and has name similarity ≥ {summary['name_threshold']:.2f}, using the best SequenceMatcher ratio across accent-folded, token-sorted name variants. The table counts reference pairs with at least one such competitor.",
        "- DOI-usable percentages exclude pairs without usable DOIs on either side. The all-pairs percentage retains those missing-evidence cases. These measure publication evidence coverage, not author-matching precision or recall.",
        f"- {summary['multiple_observed_orcid_pairs']:,} reference pairs have multiple observed OpenAlex ORCID identifiers and warrant review. Different ORCID IDs are not automatically verified nonmatches.",
        "- Co-authors can share publications. Name and work evidence must be assessed together; overlapping publications alone do not prove identity. Incomplete or stale source profiles and preprint/publisher DOI differences can reduce overlap.",
        "", "## Bounded review examples", "",
        "At most five reference pairs per category, using the largest requested prefix. These are review aids, not classified identity matches.",
    ]
    for category, examples in summary["examples"].items():
        lines += ["", "### " + category, "", "| OpenAlex ID | Name | Reference ORCID | Shared DOIs | Shared titles | Example normalized titles | Example competitors |", "|---|---|---|---|---|---|---|"]
        for e in examples:
            lines.append("| " + " | ".join(cell(e[key]) for key in ("openalex_id", "author", "orcid", "shared_dois", "shared_titles", "title_examples", "competitors")) + " |")
    if summary["title_disagreements"]:
        lines += ["", "### DOI-aligned title disagreement examples", "",
                  "Up to five author–DOI groups; titles shown after normalization (up to three variants per source).",
                  "", "| OpenAlex author | DOI | OpenAlex normalized titles | ORCID normalized titles |",
                  "|---|---|---|---|"]
        for e in summary["title_disagreements"]:
            lines.append("| " + " | ".join(cell(value) for value in (
                e["openalex_id"], e["doi"], "; ".join(e["openalex_titles"]),
                "; ".join(e["orcid_titles"]))) + " |")
    lines += ["", "## Reproducibility", "",
        f"- Collection folder: `{summary['collection_path']}`",
        f"- Collection ID: `{summary['collection_id']}`",
        f"- Original author input: `{summary['openalex_path']}`",
        f"- Original author SHA-256: `{summary['source_sha256']}`",
        f"- ORCID input: `{summary['orcid_path']}`",
        f"- ORCID SHA-256: `{summary['orcid_sha256']}`",
        f"- Saved fetch timestamps range: {summary['fetched_first']} through {summary['fetched_last']}.",
        "- All expected individual author files were validated against the manifest/index, counts, dates, types and request settings. The combined multi-gigabyte JSON is not needed for this analysis.", ""]
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".md.tmp")
    try:
        temporary.write_text("\n".join(lines), encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
