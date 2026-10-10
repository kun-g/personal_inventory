"""Validate raw JSON, so Pydantic coercion cannot hide a wire-type regression."""
from functools import lru_cache

from jsonschema import Draft202012Validator

from inventory.errors import ERRORS
from inventory.schema import IgnoredBody, ErrorEnvelope
from web.contracts import registry
from web.openapi import generate, openapi_path


@lru_cache(maxsize=1)
def document():
    return generate()


@lru_cache(maxsize=None)
def validator(schema_json):
    import json
    return Draft202012Validator({**json.loads(schema_json), 'components': document()['components']})


def validate(schema, value, label):
    import json
    error = next(validator(json.dumps(schema, sort_keys=True)).iter_errors(value), None)
    assert error is None, f'{label}: {list(error.absolute_path)}: {error.message}'


BY_ROUTE = {(op.path, op.method): op for op in registry()}
# Only the application shell and Flask's static files are outside the contract.
# Route completeness compares every method against this exact whitelist.
EXCLUDED_ROUTES = {('/', 'GET'), ('/static/<path:filename>', 'GET')}


def validate_exchange(request, response, *, injected_errors=False, validate_error_requests=False):
    """Called by the test-only Flask hook, including MCP WSGI/server traffic."""
    if request.method in ('HEAD', 'OPTIONS'):
        return None
    label = f'{request.method} {request.path} -> {response.status_code}'
    route = (request.url_rule.rule, request.method) if request.url_rule else None
    if route in EXCLUDED_ROUTES:
        return None
    op = BY_ROUTE.get(route)
    if response.status_code >= 400:
        assert response.mimetype == 'application/json', label
        payload = response.get_json()
        ErrorEnvelope.model_validate(payload)
        validate(ErrorEnvelope.model_json_schema(), payload, label)
        code = payload['code']
        if code in ERRORS:
            assert (response.status_code, payload['retry']) == ERRORS[code], label
        else:
            assert code == f'http_{response.status_code}', label
        if op and not injected_errors:
            assert code in op.error_codes or code.startswith('http_'), f'{label}: unlisted error {code}'
        if op and validate_error_requests:
            validate_request(op, request, label)
        return ('error', op.name if op else 'framework')
    if op is None:
        return None  # Separate registry coverage test checks the actual app map.
    definition = document()['paths'][openapi_path(op.path)][op.method.lower()]
    assert response.status_code in op.statuses, f'{label}: undocumented success status'
    if response.status_code == 304:
        return ('success', op.name)  # Conditional file responses have no body or MIME type.
    assert response.mimetype in op.response_media or '*/*' in op.response_media, label
    if 'application/json' in op.response_media and response.mimetype == 'application/json' and not response.direct_passthrough:
        payload = response.get_json()
        op.result.model_validate(payload)
        schema = definition['responses'][str(response.status_code)]['content'][response.mimetype]['schema']
        validate(schema, payload, label)
    validate_request(op, request, label)
    return ('success', op.name)


def validate_request(op, request, label):
    definition = document()['paths'][openapi_path(op.path)][op.method.lower()]
    actor = request.headers.get('X-Inventory-Actor', '').strip().lower()
    model = op.mcp_request if op.mcp_request and actor == 'mcp' else op.request
    if model is not IgnoredBody:
        if op.request_media == 'multipart/form-data':
            payload = {**request.form.to_dict(), **{key: value.filename for key, value in request.files.items()}}
        else:
            payload = request.get_json(silent=True)
        model.model_validate(payload)
        validate(definition['requestBody']['content'][op.request_media]['schema'], payload, label + ' request')
        if op.mcp_request:
            actor = 'mcp' if model is op.mcp_request else 'web'
            validate(definition['x-inventory-request-by-actor'][actor], payload, label + ' actor request')
    query = request.args.to_dict()
    op.query.model_validate(query)
    for parameter in definition['parameters']:
        if parameter['in'] == 'query' and parameter['name'] in query:
            validate(parameter['schema'], query[parameter['name']], label + ' query')
        elif parameter['in'] == 'path':
            validate(parameter['schema'], request.view_args[parameter['name']], label + ' path')
        elif parameter['in'] == 'header':
            if parameter.get('required') or parameter['name'] in request.headers:
                validate(parameter['schema'], request.headers.get(parameter['name']), label + ' header')
