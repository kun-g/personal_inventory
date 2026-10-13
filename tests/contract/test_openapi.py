"""Registry completeness, generated-file freshness and raw wire validation."""
import ast
import io
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from PIL import Image

from app import create_app
from inventory.schema import ErrorEnvelope
from web.contracts import registry
from web.openapi import CONTRACT_PATH, generate, openapi_path, rendered
from contract.validation import EXCLUDED_ROUTES, validate


def assert_registered_routes(app):
    actual = {(rule.rule, method) for rule in app.url_map.iter_rules()
              for method in rule.methods - {'HEAD', 'OPTIONS'}}
    entries = registry()
    described = {(op.path, op.method) for op in entries}
    assert len(described) == len(entries), 'Duplicate route contracts'
    assert len({op.name for op in entries}) == len(entries), 'Duplicate operationId'
    assert EXCLUDED_ROUTES <= actual, 'Stale route exclusions'
    assert not described & EXCLUDED_ROUTES, 'Registered routes cannot also be excluded'
    assert actual - EXCLUDED_ROUTES == described, {
        'missing': actual - EXCLUDED_ROUTES - described, 'obsolete': described - actual}


def test_registry_matches_flask_routes_in_both_directions(tmp_path):
    assert_registered_routes(create_app(tmp_path, password='test', testing=True))


def test_registry_coverage_rejects_new_routes_even_outside_api(tmp_path):
    app = create_app(tmp_path, password='test', testing=True)
    for number, path in enumerate(['/unregistered', '/api/unregistered', '/static-extra']):
        app.add_url_rule(path, f'unregistered{number}', lambda: 'unregistered')
        with pytest.raises(AssertionError, match='missing') as error:
            assert_registered_routes(app)
        assert repr((path, 'GET')) in str(error.value)


def test_committed_contract_is_current():
    assert CONTRACT_PATH.read_text(encoding='utf-8') == rendered(), 'Run .venv/bin/python -m web.openapi'


def test_authenticated_endpoint_serves_exact_committed_bytes(tmp_path, monkeypatch):
    monkeypatch.delenv('INVENTORY_NO_AUTH', raising=False)
    app = create_app(tmp_path, password='test', testing=True)
    client = app.test_client()
    assert client.get('/api/openapi.json').status_code == 401
    assert client.post('/api/login', json={'password': 'test'},
                       headers={'X-Inventory-Client': 'web'}).status_code == 200
    response = client.get('/api/openapi.json')
    assert response.status_code == 200
    assert response.data == CONTRACT_PATH.read_bytes()
    assert response.json == generate()
    assert response.headers['Cache-Control'] == 'no-store'
    assert client.head('/api/openapi.json').data == b''


def test_photo_file_contract_covers_auth_media_placeholders_ranges_and_cache(tmp_path, monkeypatch):
    monkeypatch.delenv('INVENTORY_NO_AUTH', raising=False)
    app = create_app(tmp_path, password='test', testing=True)
    client = app.test_client()
    definition = generate()['paths']['/photos/{name}']['get']
    assert definition['security'] == [{'sessionCookie': []}, {'cloudflareAccess': []}]
    assert {'image/jpeg', 'image/png', 'image/webp', 'image/heic', 'image/svg+xml'} == set(
        definition['responses']['200']['content'])
    assert 'not_found' in definition['x-error-codes']
    assert 'content' not in definition['responses']['304']
    assert client.get('/photos/missing.jpg').status_code == 401
    assert client.post('/api/login', json={'password': 'test'},
                       headers={'X-Inventory-Client': 'web'}).status_code == 200
    previews = []
    # One app for every format: only the media type and the decoder change with it.
    for format, media in [('JPEG', 'image/jpeg'), ('PNG', 'image/png'), ('WEBP', 'image/webp')]:
        raw = io.BytesIO()
        Image.new('RGB', (8, 8), 'green').save(raw, format=format)
        upload = client.post('/api/photos', data={'photo': (io.BytesIO(raw.getvalue()), 'sample.' + format.lower())},
                             headers={'X-Inventory-Client': 'web'})
        assert upload.status_code == 200
        preview = '/photos/' + upload.json['id']
        placeholder = client.get(preview)
        assert placeholder.mimetype == 'image/svg+xml' and b'<svg' in placeholder.data
        original = '/photos/' + upload.json['original']
        full = client.get(original)
        assert full.mimetype == media and full.data == raw.getvalue()
        previews.append(preview)
    partial = client.get(original, headers={'Range': 'bytes=0-2'})
    assert partial.status_code == 206 and partial.data == raw.getvalue()[:3]
    assert client.get(original, headers={'If-None-Match': full.headers['ETag']}).status_code == 304
    invalid_range = client.get(original, headers={'Range': 'bytes=999999-'})
    assert invalid_range.status_code == 416 and invalid_range.json['code'] == 'range_not_satisfiable'
    for preview in previews:
        assert app.run_photo_job()
    assert not app.run_photo_job()
    for preview in previews:
        ready = client.get(preview)
        assert ready.mimetype == 'image/jpeg' and ready.data.startswith(b'\xff\xd8\xff')
    assert client.get('/photos/missing.jpg').json['code'] == 'not_found'


def test_masked_attribute_fields_describe_read_and_write_semantics():
    from inventory.items.schema import AttributeFact, AttributeGap, AttributeQuery, ParameterSchema
    for model, field in ((AttributeFact, 'value'), (AttributeFact, 'evidence'), (AttributeGap, 'mask'),
                         (ParameterSchema, 'mask'), (AttributeQuery, 'reveal')):
        description = model.model_json_schema()['properties'][field]['description']
        assert all(term in description for term in ('last four', 'reveal=1', 'preserves the stored originals'))


def test_every_component_is_valid_json_schema_and_references_resolve():
    document = generate()
    for schema in document['components']['schemas'].values():
        Draft202012Validator.check_schema(schema)

    def walk(value):
        if isinstance(value, dict):
            if '$ref' in value:
                current = document
                for part in value['$ref'].removeprefix('#/').split('/'):
                    current = current[part]
            for child in value.values():
                walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)
    walk(document)


def test_agent_aliases_are_explicit_and_share_models():
    operations = registry()
    canonical = {(op.path, op.method): op for op in operations}
    document = generate()
    for op in operations:
        if op.alias_of:
            base = canonical[(op.alias_of, op.method)]
            assert (op.request, op.result, op.error_codes) == (base.mcp_request or base.request, base.result, base.error_codes)
            assert document['paths'][openapi_path(op.path)][op.method.lower()]['x-inventory-alias-of']
            assert document['paths'][openapi_path(op.path)][op.method.lower()]['deprecated'] is True


def test_validator_rejects_wrong_response_types_and_missing_fields():
    schema = generate()['paths']['/api/session']['get']['responses']['200']['content']['application/json']['schema']
    validate(schema, {'authenticated': True, 'no_auth': False}, 'session')
    for broken in ({'authenticated': True}, {'authenticated': 'true', 'no_auth': False}):
        with pytest.raises(AssertionError):
            validate(schema, broken, 'session')
    with pytest.raises(AssertionError):
        validate(ErrorEnvelope.model_json_schema(), {'error': 'oops'}, 'error')


def test_every_operation_lists_errors_with_status_and_retry():
    from inventory.errors import ERRORS
    document = generate()
    for op in registry():
        responses = document['paths'][openapi_path(op.path)][op.method.lower()]['responses']
        for code in op.error_codes:
            status, retry = ERRORS[code]
            response = responses[str(status)]
            assert response['x-error-codes'][code]['retry'] == retry
            validate(response['content']['application/json']['schema'],
                     {'error': 'sample', 'code': code, 'retry': retry, 'details': {}}, op.name)


def test_domain_wire_schemas_only_compose_declarative_public_models():
    root = Path(__file__).resolve().parents[2]
    for domain in ('items', 'locations', 'batches', 'showcase', 'audits', 'jobs', 'photos', 'recognition'):
        tree = ast.parse((root / 'inventory' / domain / 'schema.py').read_text())
        for node in ast.walk(tree):
            assert not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)), domain
            if isinstance(node, ast.ImportFrom):
                assert node.module in ('typing', 'pydantic') or node.module.endswith('.schema'), domain
                assert all(not alias.name.startswith('_') for alias in node.names), domain
