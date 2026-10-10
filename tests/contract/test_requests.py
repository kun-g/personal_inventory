"""Compatibility witnesses from actual static scripts and broad legacy inputs."""
import json
from pathlib import Path
import re
import subprocess
from urllib.parse import urlsplit

from contract.validation import validate
from web.contracts import registry
from web.openapi import generate, openapi_path

ROOT = Path(__file__).resolve().parents[2]


def test_requests_emitted_by_existing_frontend_scripts():
    samples = json.loads(subprocess.check_output(
        ['node', str(Path(__file__).with_name('frontend-requests.cjs'))], cwd=ROOT))
    operations = registry()
    document = generate()
    for sample in samples:
        path = urlsplit(sample['url']).path
        op = next(op for op in operations if op.method == sample['method'] and
                  re.fullmatch(re.sub(r'<[^>]+>', '[^/]+', op.path), path))
        if 'body' in sample:
            op.request.model_validate(sample['body'])
            schema = document['paths'][openapi_path(op.path)][op.method.lower()]['requestBody']['content'][op.request_media]['schema']
            validate(schema, sample['body'], sample['source'] + ' ' + sample['url'])


def test_legacy_item_input_keeps_numeric_strings_unknown_quantities_and_extensions():
    from inventory.items.schema import CreateItem, UpdateItem
    identifier = '00000000-0000-4000-8000-000000000001'
    payload = {'id': identifier, 'operation_id': identifier, 'location_id': identifier,
               'photos': ['a' * 64 + '.preview.jpg'], 'category': '自由分类',
               'precision': 'exact', 'quantity': '2.5', 'frontend_metadata': {'local': True}}
    CreateItem.model_validate(payload)
    CreateItem.model_validate({**payload, 'precision': 'unknown', 'quantity': {'ignored': True}})
    for version in (1, 1.0, True):
        value = {**payload, 'version': version, 'reason': '旧客户端'}
        UpdateItem.model_validate(value)
        validate(UpdateItem.model_json_schema(), value, 'legacy item')


def test_partial_location_edits_do_not_advertise_replacement_defaults():
    from inventory.locations.schema import UpdateLocation
    schema = UpdateLocation.model_json_schema()
    for name in ('name', 'code', 'parent_id'):
        assert name not in schema['required']
        assert 'default' not in schema['properties'][name]
    for changes in ({'name': 'new name'}, {'parent_id': None}):
        value = {'operation_id': '00000000-0000-4000-8000-000000000001',
                 'version': 1, 'reason': '整理位置', **changes}
        UpdateLocation.model_validate(value)
        validate(schema, value, 'partial location edit')
