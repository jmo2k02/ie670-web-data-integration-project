"""The recent-works variant is separate, complete, and tied to its original author export."""

import hashlib
import json

import pytest

from test_pipeline import oa


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def bundle(tmp_path):
    source = tmp_path / 'authors.json'
    source.write_text(json.dumps([oa('A1', 'Ada Lovelace'), oa('A2', 'Bob Byron')]))
    types = ['article', 'conference-paper', 'review', 'book-chapter', 'data-paper', 'software-paper']
    policy = {'as_of': '2026-10-25', 'from_date': '2016-10-25', 'years': 10,
              'max_works': 50, 'types': types, 'corpus': 'core',
              'fields': ['id', 'title', 'doi', 'type', 'publication_date', 'publication_year', 'primary_location']}
    identity = {'schema_version': 1, 'source_sha256': digest(source), 'index_sha256': '0' * 64,
                'policy': policy}
    collection = {**identity, 'collection_id': hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest(),
                  'author_count': 2}
    work = {'id': 'W1', 'title': 'Engines & Numbers', 'doi': '10.1234/example', 'year': 2025,
            'venue': 'Example Journal', 'coauthors': None, 'publication_date': '2025-02-01', 'type': 'article'}
    rows = [{'author_id': 'A1', 'works': [work]}, {'author_id': 'A2', 'works': []}]
    works = tmp_path / 'works.jsonl'
    works.write_text(''.join(json.dumps(r) + '\n' for r in rows))
    manifest = tmp_path / 'manifest.json'
    manifest.write_text(json.dumps({'schema_version': 1, 'scope': 'collection', 'collection_manifest': collection,
                                   'author_source_sha256': digest(source), 'works_sha256': digest(works),
                                   'counts': {'authors': 2, 'works': 1, 'authors_without_recent_works': 1},
                                   'coauthors_collected': False}))
    return source, works, manifest


def test_recent_bundle_validation_preserves_empty_authors_and_lifetime_attributes(tmp_path):
    from wdi.translation import recent_works
    source, works, manifest = bundle(tmp_path)
    info = recent_works.validate_bundle(source, works, manifest)
    assert info['counts'] == {'authors': 2, 'works': 1, 'authors_without_recent_works': 1}
    out = tmp_path / 'unified'
    result = recent_works.translate(source, works, manifest, out)
    rows = [json.loads(r) for r in (out / 'openalex_recent.jsonl').read_text().splitlines()]
    assert rows[0]['source_id'] == 'A1'
    assert rows[0]['paper_count'] == 10
    assert rows[0]['works'] == [{'title': 'Engines & Numbers', 'doi': '10.1234/example',
                                 'year': 2025, 'venue': 'Example Journal'}]
    assert rows[1]['works'] == []
    assert result['records'] == 2 and result['works_total'] == 1
    assert result['authors_without_recent_works'] == 1
    assert result['schema_problems'] == {}


@pytest.mark.parametrize('damage', ['source', 'checksum', 'date', 'year', 'type', 'duplicate_author',
                                    'missing_author', 'duplicate_work', 'cap', 'count', 'collection', 'scope'])
def test_invalid_recent_bundle_cannot_be_translated(tmp_path, damage):
    from wdi.translation import recent_works
    source, works, manifest = bundle(tmp_path)
    rows = [json.loads(r) for r in works.read_text().splitlines()]
    meta = json.loads(manifest.read_text())
    if damage == 'source':
        source.write_text(source.read_text() + ' ')
    elif damage == 'checksum':
        works.write_text(works.read_text() + '\n')
    elif damage == 'count':
        meta['counts']['works'] = 10
    elif damage == 'collection':
        meta['collection_manifest']['collection_id'] = 'changed'
    elif damage == 'scope':
        meta['scope'] = 'sample'
    else:
        if damage == 'date': rows[0]['works'][0]['publication_date'] = '2010-01-01'
        if damage == 'year': rows[0]['works'][0]['year'] = 2010
        if damage == 'type': rows[0]['works'][0]['type'] = 'dataset'
        if damage == 'duplicate_author': rows.append(rows[0])
        if damage == 'missing_author': rows.pop()
        if damage == 'duplicate_work': rows[0]['works'] *= 2
        if damage == 'cap': rows[0]['works'] *= 51
        works.write_text(''.join(json.dumps(r) + '\n' for r in rows))
        meta['works_sha256'] = digest(works)
    manifest.write_text(json.dumps(meta))
    out = tmp_path / 'unified'
    with pytest.raises(ValueError):
        recent_works.translate(source, works, manifest, out)
    assert not out.exists()


def test_recent_sampling_keeps_empty_results_and_records_the_sample_export_hash(tmp_path):
    from wdi.translation import recent_works
    source, works, manifest = bundle(tmp_path)
    sample = tmp_path / 'sample_authors.json'
    sample.write_text(json.dumps([oa('A2', 'Bob Byron')]))
    out = tmp_path / 'sample'
    out.mkdir()
    counts = recent_works.sample_bundle(source, works, manifest, sample, out)
    assert counts == {'authors': 1, 'works': 0, 'authors_without_recent_works': 1}
    assert [json.loads(r) for r in (out / 'works.jsonl').read_text().splitlines()] == [
        {'author_id': 'A2', 'works': []}]
    info = recent_works.validate_bundle(sample, out / 'works.jsonl', out / 'manifest.json', scope='sample')
    assert info['author_source_sha256'] == digest(sample)
    assert info['scope'] == 'sample'


def test_recent_source_does_not_replace_the_existing_asset_paths(tmp_path):
    from wdi.pipeline.assets import DATASETS
    from wdi.pipeline.stages import Stage
    from wdi.pipeline.definitions import definitions
    for env in ('prod', 'dev'):
        defs = definitions(env)
        graph = defs.resolve_asset_graph()
        assert graph.has(__import__('dagster').AssetKey([env, 'openalex_recent_works']))
        assert graph.has(__import__('dagster').AssetKey([env, 'openalex_recent_unified']))
        node = graph.get(__import__('dagster').AssetKey([env, 'openalex_recent_unified']))
        columns = node.metadata['dagster/column_schema'].columns
        assert next(c for c in columns if c.name == 'paper_count').description == 'works_count (lifetime; not the recent-list length)'
        assert next(c for c in columns if c.name == 'works').type.startswith('array')
        recent = DATASETS[f'{env}/openalex_recent_unified']
        assert isinstance(recent, Stage)
        assert set(recent.inputs) == {f'{env}/openalex_export', f'{env}/openalex_recent_works'}
        old_paths = set(DATASETS[f'{env}/openalex_unified'].outputs.values())
        assert not old_paths & set(recent.outputs.values())
        assert f'{env}/openalex_recent_unified' not in DATASETS[f'{env}/overlap'].inputs
