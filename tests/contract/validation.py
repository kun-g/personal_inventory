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


def validate_exchange(request, response, *, injected_errors=False):
    """Called by the test-only Flask hook, including MCP WSGI/server traffic."""
    if not request.path.startswith('/api/') or request.method == 'OPTIONS':
        return None
    label = f'{request.method} {request.path} -> {response.status_code}'
    op = BY_ROUTE.get((request.url_rule.rule, request.method)) if request.url_rule else None
    if request.method == 'HEAD':
        return None  # Body suppressed by the HTTP protocol, not a JSON result.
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
        return ('error', op.name if op else 'framework')
    if op is None:
        return None  # Separate registry coverage test checks the actual app map.
    definition = document()['paths'][openapi_path(op.path)][op.method.lower()]
    assert response.status_code in op.statuses, f'{label}: undocumented success status'
    assert response.mimetype == op.response_media, label
    if response.mimetype == 'application/json' and not response.direct_passthrough:
        payload = response.get_json()
        op.result.model_validate(payload)
        schema = definition['responses'][str(response.status_code)]['content'][op.response_media]['schema']
        validate(schema, payload, label)
    if op.request is not IgnoredBody:
        if op.request_media == 'multipart/form-data':
            payload = {**request.form.to_dict(), **{key: value.filename for key, value in request.files.items()}}
        else:
            payload = request.get_json(silent=True)
        op.request.model_validate(payload)
        validate(definition['requestBody']['content'][op.request_media]['schema'], payload, label + ' request')
    query = request.args.to_dict()
    op.query.model_validate(query)
    for parameter in definition['parameters']:
        if parameter['in'] == 'query' and parameter['name'] in query:
            validate(parameter['schema'], query[parameter['name']], label + ' query')
        elif parameter['in'] == 'path':
            validate(parameter['schema'], request.view_args[parameter['name']], label + ' path')
        elif parameter['in'] == 'header':
            validate(parameter['schema'], request.headers.get(parameter['name']), label + ' header')
    return ('success', op.name)
