"""Generate the checked-in OpenAPI without starting Flask, workers or a database.

    .venv/bin/python -m web.openapi
    .venv/bin/python -m web.openapi --check
"""
import argparse
import json
from pathlib import Path
import re

from pydantic.json_schema import models_json_schema

from inventory.errors import ERRORS
from inventory.schema import IgnoredBody, ErrorEnvelope
from web.contracts import registry

CONTRACT_PATH = Path(__file__).resolve().parents[1] / 'docs/api/openapi.json'
PARAMETER = re.compile(r'<(?:(\w+):)?(\w+)>')


def openapi_path(path):
    return PARAMETER.sub(lambda match: '{' + match[2] + '}', path)


def generate():
    """Build a deterministic 3.1 document from the registry and Pydantic models."""
    operations = registry()
    models = {ErrorEnvelope}
    for op in operations:
        models.update((op.request, op.result, op.query))
    references, definitions = models_json_schema(
        [(model, 'validation') for model in sorted(models, key=lambda m: (m.__module__, m.__name__))],
        ref_template='#/components/schemas/{model}')
    schemas = definitions['$defs']

    def ref(model):
        return references[(model, 'validation')]

    def resolved(model):
        return schemas[ref(model)['$ref'].rsplit('/', 1)[1]]

    paths = {}
    for op in operations:
        parameters = [
            {'name': name, 'in': 'path', 'required': True,
             'schema': {'type': 'integer' if converter == 'int' else 'string'}}
            for converter, name in PARAMETER.findall(op.path)]
        for name, schema in resolved(op.query).get('properties', {}).items():
            parameters.append({'name': name, 'in': 'query', 'required': False, 'schema': schema})
        if op.method != 'GET':
            parameters.append({'name': 'X-Inventory-Client', 'in': 'header', 'required': True,
                               'schema': {'type': 'string', 'const': 'web'},
                               'description': 'Existing same-origin mutation guard (also sent by MCP).'})
        responses = {
            str(status): {
                'description': 'Success; a replay returns the original stored snapshot.',
                'headers': {'X-Inventory-Replayed': {'description': 'Present with value true on an operation receipt replay.',
                                                    'schema': {'type': 'string', 'const': 'true'}}},
                'content': {media: {'schema': ref(op.result)} for media in op.response_media},
            } for status in op.statuses}
        if 304 in op.statuses:
            responses['304'] = {'description': 'Not modified; conditional file response without a body.'}
        errors_by_status = {}
        for code in op.error_codes:
            status, retry = ERRORS[code]
            errors_by_status.setdefault(status, []).append(code)
        for status, codes in sorted(errors_by_status.items()):
            responses[str(status)] = {
                'description': ', '.join(codes),
                'content': {'application/json': {'schema': {
                    'allOf': [ref(ErrorEnvelope), {'properties': {'code': {'enum': codes}}}],
                }}},
                'x-error-codes': {code: {'retry': ERRORS[code][1]} for code in codes},
            }
        responses['default'] = {
            'description': 'Framework/protocol errors (including method_not_allowed and uncommon http_<status> codes).',
            'content': {'application/json': {'schema': ref(ErrorEnvelope)}},
        }
        operation = {
            'operationId': op.name,
            'summary': op.name.replace('_', ' '),
            'tags': [op.path.removeprefix('/api/agent').removeprefix('/api').split('/')[1]],
            'security': [{'sessionCookie': []}] if op.authenticated else [],
            'parameters': parameters,
            'responses': responses,
            'x-error-codes': list(op.error_codes),
        }
        if op.method != 'GET':
            operation['requestBody'] = {
                'required': op.request is not IgnoredBody,
                'content': {op.request_media: {'schema': ref(op.request)}},
            }
            if op.request is IgnoredBody:
                operation['description'] = 'The handler ignores the request body; it may be omitted.'
        if op.alias_of:
            operation['x-inventory-alias-of'] = {'path': openapi_path(op.alias_of), 'method': op.method.lower()}
            operation['description'] = 'Compatibility alias; same handler and schema, mcp audit actor. Retained until migration step 11.'
        if op.variant_of:
            operation['x-inventory-agent-variant-of'] = {'path': openapi_path(op.variant_of), 'method': op.method.lower()}
            operation['description'] = 'Dedicated legacy MCP operation with its own request/replay semantics; retained until migration step 11.'
        paths.setdefault(openapi_path(op.path), {})[op.method.lower()] = operation
    return {
        'openapi': '3.1.0',
        'info': {
            'title': '有物 Personal Inventory API',
            'version': '1.0.0',
            'description': ('Current HTTP behavior, described without adding runtime validation. '
                            'Unknown request fields remain compatible except in audit request bodies, which reject extra fields, including nested lines and extras. '
                            'Historical response extensions remain compatible. '
                            'Domain validation, resource state and receipt replay determine acceptance. '
                            'Mutations require X-Inventory-Client: web; an Origin header, when supplied, must match the host. '
                            'Session cookie authentication may be disabled explicitly by the local NO_AUTH configuration. '
                            'HEAD and OPTIONS are Flask-generated protocol operations.'),
        },
        'paths': paths,
        'components': {
            'schemas': schemas,
            'securitySchemes': {'sessionCookie': {'type': 'apiKey', 'in': 'cookie', 'name': 'session'}},
        },
        'x-inventory-error-codes': {code: {'status': status, 'retry': retry}
                                  for code, (status, retry) in sorted(ERRORS.items())},
    }


def rendered():
    return json.dumps(generate(), ensure_ascii=False, indent=2, sort_keys=True) + '\n'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    content = rendered()
    if args.check:
        if not CONTRACT_PATH.exists() or CONTRACT_PATH.read_text(encoding='utf-8') != content:
            parser.exit(1, 'OpenAPI is stale: run .venv/bin/python -m web.openapi\n')
    else:
        CONTRACT_PATH.parent.mkdir(parents=True, exist_ok=True)
        CONTRACT_PATH.write_text(content, encoding='utf-8')


if __name__ == '__main__':
    main()
