"""Validate, sample and translate the separately collected 10-year/50-work OpenAlex variant."""

import hashlib
import json
import re
from datetime import date
from pathlib import Path

import ijson

from wdi.sources import sample
from wdi.translation import openalex

TYPES = {'article', 'conference-paper', 'review', 'book-chapter', 'data-paper', 'software-paper'}


def digest(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def validate_bundle(authors: Path, works: Path, manifest: Path, *, scope: str = 'collection') -> dict:
    """Reject incomplete/mismatched exports before any translation output is written."""
    meta = json.loads(manifest.read_text(encoding='utf-8'))
    collection = meta['collection_manifest']
    policy = collection['policy']
    identity = {k: collection[k] for k in ('schema_version', 'source_sha256', 'index_sha256', 'policy')}
    if (meta['schema_version'] != 1 or collection['schema_version'] != 1
            or meta['scope'] != scope or scope not in {'collection', 'sample'}
            or hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest() != collection['collection_id']):
        raise ValueError('Invalid recent-works manifest or collection identity')
    lower, upper = date.fromisoformat(policy['from_date']), date.fromisoformat(policy['as_of'])
    try:
        expected_lower = upper.replace(year=upper.year - 10)
    except ValueError:
        expected_lower = upper.replace(year=upper.year - 10, day=28)
    if (policy['years'] != 10 or policy['max_works'] != 50 or policy['corpus'] != 'core'
            or set(policy['types']) != TYPES or lower != expected_lower):
        raise ValueError('Expected a 10-year, at-most-50-work core-publication collection')
    if meta.get('coauthors_collected') is not False:
        raise ValueError('This variant does not collect coauthors')
    if digest(authors) != meta['author_source_sha256']:
        raise ValueError('Recent works were collected for a different author export (checksum mismatch)')
    if scope == 'collection' and meta['author_source_sha256'] != collection['source_sha256']:
        raise ValueError('Author export differs from the original collection')
    if digest(works) != meta['works_sha256']:
        raise ValueError('Recent-works JSONL checksum mismatch')
    expected = set()
    with authors.open('rb') as stream:
        for author in ijson.items(stream, 'item'):
            raw = author.get('id') if isinstance(author, dict) else None
            match = re.fullmatch(r'(?:https://openalex\.org/)?(A\d+)', raw) if isinstance(raw, str) else None
            if not match or match[1] in expected:
                raise ValueError('Invalid or duplicate author in the matching export')
            expected.add(match[1])
    if scope == 'collection' and len(expected) != collection['author_count']:
        raise ValueError('Author count differs from the collection manifest')
    counts = {'authors': 0, 'works': 0, 'authors_without_recent_works': 0}
    seen = set()
    with works.open(encoding='utf-8') as stream:
        for line in stream:
            record = json.loads(line)
            aid, entries = record['author_id'], record['works']
            if aid not in expected or aid in seen or not isinstance(entries, list) or len(entries) > 50:
                raise ValueError('Unexpected, duplicate, or invalid author result in recent works')
            seen.add(aid)
            prior, work_ids = None, set()
            for work in entries:
                published = date.fromisoformat(work['publication_date'])
                if (not re.fullmatch(r'W\d+', work['id']) or work['id'] in work_ids
                        or not lower <= published <= upper or (prior is not None and published > prior)
                        or type(work['year']) is not int or work['year'] != published.year
                        or work['type'] not in TYPES or work.get('coauthors') is not None):
                    raise ValueError(f'Invalid recent publication for {aid}')
                if any(work[k] is not None and not isinstance(work[k], str) for k in ('title', 'doi', 'venue')):
                    raise ValueError(f'Invalid publication metadata for {aid}')
                prior = published
                work_ids.add(work['id'])
            counts['authors'] += 1
            counts['works'] += len(entries)
            counts['authors_without_recent_works'] += not entries
    if seen != expected or counts != meta['counts']:
        raise ValueError('Recent works are incomplete or their manifest counts do not match')
    return meta


def registration_validation(paths: dict[str, Path], inputs: dict[str, dict[str, Path]]) -> dict:
    meta = validate_bundle(inputs['prod/openalex_export']['authors.json'], paths['works.jsonl'], paths['manifest.json'])
    return {'config': meta['collection_manifest']['policy'], 'metrics': meta['counts']}


def sample_bundle(authors: Path, works: Path, manifest: Path, sampled_authors: Path, out: Path) -> dict:
    meta = validate_bundle(authors, works, manifest)
    ids = sample.author_ids(sampled_authors)
    counts = sample.works(works, ids, out / 'works.jsonl')
    counts['authors_without_recent_works'] = sum(
        not json.loads(line)['works'] for line in (out / 'works.jsonl').read_text(encoding='utf-8').splitlines())
    sampled = {**meta, 'scope': 'sample', 'author_source_sha256': digest(sampled_authors),
               'works_sha256': digest(out / 'works.jsonl'), 'counts': counts}
    (out / 'manifest.json').write_text(json.dumps(sampled, indent=2) + '\n', encoding='utf-8')
    validate_bundle(sampled_authors, out / 'works.jsonl', out / 'manifest.json', scope='sample')
    return counts


def translate(authors: Path, works: Path, manifest: Path, out: Path, *, scope: str = 'collection') -> dict:
    meta = validate_bundle(authors, works, manifest, scope=scope)
    profile = openalex.convert(authors, min_ai_share=0.0, name='openalex_recent', out_dir=out, works=works)
    profile.update(authors_without_recent_works=meta['counts']['authors_without_recent_works'],
                   collection_policy=meta['collection_manifest']['policy'])
    (out / 'openalex_recent_profile.json').write_text(json.dumps(profile, indent=2) + '\n', encoding='utf-8')
    return profile
