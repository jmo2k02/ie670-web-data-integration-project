import json
import subprocess
import sys
from pathlib import Path

import pytest
import requests

from test_merge import inputs


def test_export_launcher_preserves_empty_authors_and_maps_publication_fields(tmp_path):
    source, collection, _ = inputs(tmp_path)
    saved = collection / 'authors/A2.json'
    record = json.loads(saved.read_text())
    record['works'][0]['primary_location'] = {'source': {'display_name': 'Example Journal'}}
    saved.write_text(json.dumps(record))
    out = tmp_path / 'pipeline'
    launcher = Path(__file__).resolve().parents[1] / 'export_pipeline.py'
    result = subprocess.run([
        sys.executable, str(launcher), '--authors', str(source),
        '--collection', str(collection), '--output-dir', str(out),
    ], cwd=tmp_path, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    rows = [json.loads(line) for line in (out / 'works.jsonl').read_text().splitlines()]
    assert [r['author_id'] for r in rows] == ['A2', 'A1']
    assert rows[1]['works'] == []
    assert rows[0]['works'] == [{
        'id': 'W22', 'title': 'A real-looking example', 'doi': '10.1234/example',
        'year': 2026, 'venue': 'Example Journal', 'coauthors': None,
        'publication_date': '2026-10-01', 'type': 'article',
    }]
    manifest = json.loads((out / 'manifest.json').read_text())
    assert manifest['counts'] == {'authors': 2, 'works': 1, 'authors_without_recent_works': 1}
    assert manifest['scope'] == 'collection'
    assert manifest['collection_manifest']['policy']['max_works'] == 50
    config = json.loads((out / 'register_dataset.yaml').read_text())['ops']['register_dataset_op']['config']
    assert config['dataset'] == 'prod/openalex_recent_works'
    assert set(config['files']) == {'works.jsonl', 'manifest.json'}
    assert set(config['inputs']) == {'prod/openalex_export'}


@pytest.mark.parametrize('damage', ['missing', 'count', 'date', 'source', 'manifest'])
def test_export_rejects_bad_inputs_without_publishing_partial_bundle(tmp_path, damage):
    from openalex_recent_works.pipeline_export import export_pipeline
    source, collection, _ = inputs(tmp_path)
    path = collection / 'authors/A2.json'
    if damage == 'missing':
        path.unlink()
    elif damage == 'source':
        source.write_text(source.read_text() + ' ')
    elif damage == 'manifest':
        path = collection / 'manifest.json'
        record = json.loads(path.read_text())
        record['collection_id'] = 'changed'
        path.write_text(json.dumps(record))
    else:
        record = json.loads(path.read_text())
        if damage == 'count':
            record['recent_works_count'] = 99
        else:
            record['works'][0]['publication_date'] = '2010-01-01'
        path.write_text(json.dumps(record))
    out = tmp_path / 'pipeline'
    with pytest.raises(ValueError):
        export_pipeline(source, collection, out)
    assert not out.exists()
    assert not list(tmp_path.glob('.pipeline-*'))


def test_export_is_offline_and_protects_sources_and_existing_output(tmp_path, monkeypatch):
    from openalex_recent_works.pipeline_export import export_pipeline
    source, collection, _ = inputs(tmp_path)
    def no_network(*args, **kwargs):
        raise AssertionError('An offline export must not call OpenAlex')
    monkeypatch.setattr(requests.Session, 'get', no_network)
    before = {p.name: p.read_bytes() for p in collection.glob('*.json')}
    out = tmp_path / 'pipeline'
    export_pipeline(source, collection, out)
    assert before == {p.name: p.read_bytes() for p in collection.glob('*.json')}
    with pytest.raises(ValueError, match='exists'):
        export_pipeline(source, collection, out)
    with pytest.raises(ValueError):
        export_pipeline(source, collection, collection / 'export')
