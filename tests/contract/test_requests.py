"""Compatibility witnesses from actual static scripts and broad legacy inputs."""
import json
from pathlib import Path
import re
import subprocess
from urllib.parse import urlsplit

import pytest
from pydantic import TypeAdapter, ValidationError

from contract.validation import validate
from test_app import H, app, client, location, payload, uid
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


# Error-request validation depends only on the operation, so the origin case goes;
# duplicate stays because it is the only test of reusing an id for other content.
@pytest.mark.parametrize('case,status', [('invalid', 400), ('login', 401), ('missing', 404),
                                        ('duplicate', 409)])
def test_contract_hook_validates_structurally_valid_error_requests(client, location, api_contract, case, status):
    api_contract['validate_error_requests'] = True
    data = {'id': uid(), 'name': '另一位置', 'code': 'NEW'}
    if case == 'login':
        response = client.post('/api/login', headers=H, json={'password': 'wrong'})
    elif case == 'missing':
        response = client.put('/api/locations/' + uid(), headers=H, json={
            'operation_id': uid(), 'version': 1, 'reason': '核对', 'name': '新名'})
    else:
        if case == 'invalid':
            data['name'] = ''
        elif case == 'duplicate':
            data['id'] = location
        response = client.post('/api/locations', headers=H, json=data)
    assert response.status_code == status, response.json


def test_item_usage_omission_preserves_and_null_clears(client, location, api_contract):
    from inventory.items.schema import UpdateItem
    schema = UpdateItem.model_json_schema()
    assert 'usage_frequency' not in schema['required']
    assert 'default' not in schema['properties']['usage_frequency']
    body = payload(client, location)
    item = client.post('/api/items', headers=H, json=body).json
    route = f'/api/items/{item["id"]}'
    for change, expected in [({'usage_frequency': '常用'}, 'often'), ({}, 'often'),
                             ({'usage_frequency': None}, None)]:
        request = {**body, 'version': item['version'], 'operation_id': uid(), 'reason': '核对', **change}
        UpdateItem.model_validate(request)
        validate(schema, request, 'usage edit')
        response = client.put(route, headers=H, json=request)
        assert response.status_code == 200, response.json
        item = response.json
        assert item['usage_frequency'] == expected

    # This stale write is structurally valid: the hook must also check its body.
    api_contract['validate_error_requests'] = True
    conflict = client.put(route, headers=H, json={**request, 'operation_id': uid()})
    assert conflict.status_code == 409 and conflict.json['code'] == 'version_conflict'


def test_usage_and_idle_enums_match_domain_constants():
    from inventory.items.schema import UsageCode, UsageInput
    from inventory.items.service import USAGE_CODES, USAGE_LABELS
    from inventory.audits.schema import AuditResult, IdleActionCode
    from inventory.audits.service import IDLE_ACTIONS
    assert set(TypeAdapter(UsageInput).json_schema()['enum']) == set(USAGE_CODES)
    assert set(TypeAdapter(UsageCode).json_schema()['enum']) == set(USAGE_LABELS)
    assert set(TypeAdapter(IdleActionCode).json_schema()['enum']) == set(IDLE_ACTIONS)
    assert set(TypeAdapter(AuditResult).json_schema()['enum']) == {'present', 'missing'}


@pytest.mark.parametrize('usage', ['often', 'sometimes', 'rare', 'unused', '常用', '偶尔', '很少', '没用过', None])
def test_usage_codes_and_labels_are_accepted_by_both_request_models(usage):
    from inventory.items.schema import UpdateItem
    from inventory.audits.schema import AuditLine
    for model, body in [(UpdateItem, {'id': uid(), 'location_id': uid(), 'operation_id': uid(),
                                     'reason': '核对', 'version': 1, 'usage_frequency': usage}),
                        (AuditLine, {'item_id': uid(), 'result': 'present', 'usage': usage})]:
        model.model_validate(body)
        validate(model.model_json_schema(), body, model.__name__)


@pytest.mark.parametrize('method,suffix,changes', [('PUT', '', {'name': 'new'}), ('DELETE', '', {}),
                                                ('POST', '/archive', {'archived': True}),
                                                ('POST', '/revert', {'history_id': 1})])
def test_location_versions_are_strict_positive_integers(client, location, method, suffix, changes):
    op = next(op for op in registry() if op.path == '/api/locations/<loc_id>' + suffix and op.method == method)
    for version in (True, 1.0, '1', 0, -1):
        body = {'version': version, 'operation_id': uid(), 'reason': '调整位置', **changes}
        with pytest.raises(ValidationError):
            op.request.model_validate(body)
        response = client.open(f'/api/locations/{location}{suffix}', method=method, headers=H, json=body)
        assert response.status_code == 400 and response.json['code'] == 'invalid'
    body['version'] = 1
    op.request.model_validate(body)
    validate(op.request.model_json_schema(), body, op.name)


@pytest.mark.parametrize('path,body', [
    ('/api/locations/<loc_id>/audits', {'lines': []}),
    ('/api/locations/<loc_id>/audits/<audit_id>/revert', {}),
    ('/api/audits/findings/<int:finding_id>/place', {'location_id': '00000000-0000-4000-8000-000000000001'}),
    ('/api/audits/idle', {'location_id': '00000000-0000-4000-8000-000000000001',
                        'item_id': '00000000-0000-4000-8000-000000000002', 'action': 'keep'}),
])
def test_audit_request_fields_match_service_and_reject_extensions(client, path, body):
    from inventory.audits import service
    fields = dict(zip(('record_audit', 'revert_audit', 'place_found_item', 'decide_idle'),
                      (service.RECORD_FIELDS, service.REVERT_FIELDS, service.PLACE_FIELDS, service.IDLE_FIELDS)))
    op = next(op for op in registry() if op.path == path and op.method == 'POST')
    assert set(op.request.model_fields) == fields[op.name]
    value = {'operation_id': uid(), 'reason': '巡检', **body}
    op.request.model_validate(value)
    schema = op.request.model_json_schema()
    validate(schema, value, op.name)
    assert schema['additionalProperties'] is False
    value['unexpected'] = True
    with pytest.raises(ValidationError):
        op.request.model_validate(value)
    with pytest.raises(AssertionError):
        validate(schema, value, op.name)
    url = path.replace('<loc_id>', uid()).replace('<audit_id>', uid()).replace('<int:finding_id>', '1')
    response = client.post(url, headers=H, json=value)
    assert response.status_code == 400 and response.json['code'] == 'audit_invalid'


@pytest.mark.parametrize('key,row', [('lines', {'item_id': '00000000-0000-4000-8000-000000000001', 'result': 'present'}),
                                   ('extras', {'name': '多出来的物品'})])
def test_nested_audit_requests_reject_extensions(client, location, key, row):
    from inventory.audits.schema import RecordLocationAudit
    from inventory.audits.service import LINE_FIELDS, EXTRA_FIELDS
    from inventory.audits.schema import AuditLine, AuditExtra
    for model, fields in ((AuditLine, LINE_FIELDS), (AuditExtra, EXTRA_FIELDS)):
        assert set(model.model_fields) == fields
        assert model.model_json_schema()['additionalProperties'] is False
    body = {'operation_id': uid(), 'reason': '巡检', 'lines': [], key: [{**row, 'unexpected': True}]}
    with pytest.raises(ValidationError):
        RecordLocationAudit.model_validate(body)
    with pytest.raises(AssertionError):
        validate(RecordLocationAudit.model_json_schema(), body, key)
    response = client.post(f'/api/locations/{location}/audits', headers=H, json=body)
    assert response.status_code == 400 and response.json['code'] == 'audit_invalid'


@pytest.mark.parametrize('field,limit', [('name', 150), ('unit', 20), ('category', 80), ('model', 150), ('notes', 5000), ('photos', 8)])
def test_item_field_limits_match_http_behavior(client, location, field, limit):
    from inventory.items.schema import CreateItem
    body = payload(client, location)
    body[field] = body['photos'] * limit if field == 'photos' else '字' * limit
    CreateItem.model_validate(body)
    validate(CreateItem.model_json_schema(), body, field)
    assert client.post('/api/items', headers=H, json=body).status_code == 201
    body[field] += body['photos'][:1] if field == 'photos' else '字'
    body.update(id=uid(), operation_id=uid())
    with pytest.raises(ValidationError):
        CreateItem.model_validate(body)
    with pytest.raises(AssertionError):
        validate(CreateItem.model_json_schema(), body, field)
    response = client.post('/api/items', headers=H, json=body)
    assert response.status_code == 400 and response.json['code'] == 'invalid'


def test_unknown_precision_accepts_arbitrary_quantity_and_returns_null(client, location):
    from inventory.items.schema import CreateItem
    body = {**payload(client, location), 'precision': 'unknown', 'quantity': {'ignored': ['anything']}}
    CreateItem.model_validate(body)
    validate(CreateItem.model_json_schema(), body, 'unknown quantity')
    response = client.post('/api/items', headers=H, json=body)
    assert response.status_code == 201 and response.json['quantity'] is None


@pytest.mark.parametrize('quantity', [1.5, '1.5', 'legacy text', None])
def test_candidate_and_item_read_models_preserve_legacy_quantity(quantity):
    from inventory.batches.schema import Candidate
    from inventory.items.schema import Item
    candidate = dict(id=uid(), name='合成样本', location_id=uid(), quantity=quantity,
                     precision='exact', unit='件', category='', model='', condition='untested',
                     identity='pending', notes='', photos=[], selected=False, saved=False)
    for model, body in [(Candidate, candidate), (Item, {**candidate, 'source': None, 'created_at': '',
                                                      'updated_at': '', 'version': 1})]:
        assert model.model_validate(body).quantity == quantity
        validate(model.model_json_schema(), body, 'legacy quantity')
