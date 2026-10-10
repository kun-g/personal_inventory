"""Registry completeness, generated-file freshness and raw wire validation."""
import ast
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from app import create_app
from inventory.schema import ErrorEnvelope
from web.contracts import registry
from web.openapi import CONTRACT_PATH, generate, openapi_path, rendered
from contract.validation import validate


def test_registry_matches_flask_routes_in_both_directions(tmp_path):
    app = create_app(tmp_path, password='test', testing=True)
    actual = {(rule.rule, method) for rule in app.url_map.iter_rules()
              if rule.rule.startswith('/api/') for method in rule.methods - {'HEAD', 'OPTIONS'}}
    entries = registry()
    described = {(op.path, op.method) for op in entries}
    assert len(described) == len(entries), 'Duplicate route contracts'
    assert len({op.name for op in entries}) == len(entries), 'Duplicate operationId'
    assert actual == described, {'missing': actual - described, 'obsolete': described - actual}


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
            assert (op.request, op.result, op.error_codes) == (base.request, base.result, base.error_codes)
            assert document['paths'][openapi_path(op.path)][op.method.lower()]['x-inventory-alias-of']
        if op.variant_of:
            assert document['paths'][openapi_path(op.path)][op.method.lower()]['x-inventory-agent-variant-of']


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
