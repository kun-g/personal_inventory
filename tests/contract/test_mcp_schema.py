"""Compare every MCP input with its canonical OpenAPI operation.

The MCP surface is intentionally an adapter, not a copy of HTTP: it uploads
PhotoSource, fills versions/IDs, maps reveal and supplies local search filters.
Bindings below account for every tool argument; shapes/enums of forwarded
fields are checked against the committed contract. Opaque dicts stay opaque
for SDK compatibility; actual emitted bodies (including nested audit lines)
are checked by the shared HTTP exchange hook in the integration suites.
"""
import json

import anyio
import pytest

from inventory_mcp import InventoryClient, create_server
from web.openapi import CONTRACT_PATH

# operationId, renamed wire arguments, local/transformed arguments.
# Unmentioned arguments must match a body, path or query field by name.
BINDINGS = {
    'search_items': ('items', {}, {'query', 'name', 'model', 'category', 'location_id', 'location', 'condition', 'identity'}),
    'get_item': ('item', {}, set()),
    'list_locations': ('locations', {}, set()),
    'get_location_audit': ('audit_plan', {'location_id': 'loc_id'}, set()),
    'list_due_location_audits': ('audits_due', {}, set()),
    'list_missing_findings': ('audit_findings', {}, set()),
    'list_review_queue': ('batch', {'batch_id': 'bid'}, set()),
    'get_candidate_duplicates': ('candidate_duplicates', {'batch_id': 'bid', 'candidate_id': 'cid'}, set()),
    'merge_candidate': ('merge_candidate', {'batch_id': 'bid'}, set()),
    'list_consumables': ('consumables', {}, {'days'}),
    'update_consumable': ('consumable_action', {}, set()),
    'get_job': ('job', {}, set()),
    'get_photo': ('photo_file', {'photo_id': 'name'}, set()),
    'get_showcase_candidates': ('showcase', {}, set()),
    'get_showcase_image': ('showcase', {}, {'kind', 'photo_id', 'candidate_id'}),
    'submit_showcase_candidate': ('add_showcase_candidate', {}, {'photo'}),
    'set_item_showcase': ('select_showcase', {}, set()),
    'request_item_cutout': ('retry_showcase', {}, set()),
    'update_item': ('update_item', {}, {'changes', 'identity_verified'}),
    'create_item': ('create_item', {}, {'photos', 'fields', 'identity_verified'}),
    'commit_candidates': ('commit_batch', {'batch_id': 'bid'}, {'identity_verified'}),
    'request_reorganize': ('batch_feedback', {'batch_id': 'bid'}, set()),
    'create_location': ('create_location', {}, set()),
    'update_location': ('update_location', {'location_id': 'loc_id'}, {'changes'}),
    'delete_location': ('delete_location', {'location_id': 'loc_id'}, set()),
    'archive_location': ('archive_location', {'location_id': 'loc_id'}, set()),
    'start_recognition': ('request_recognition', {}, set()),
    'collect_photos': ('collect_batch', {}, {'photos'}),
    'lookup_book_isbn': ('lookup_book', {}, set()),
    'apply_book_candidate': ('apply_book_candidate', {}, set()),
    'record_location_audit': ('record_audit', {'location_id': 'loc_id'}, {'revert_audit_id'}),
    'place_found_item': ('place_found_item', {}, set()),
    'decide_idle_candidate': ('decide_idle', {}, set()),
    'get_completion': ('completion', {}, set()),
    'get_item_attributes': ('attributes', {}, {'reveal'}),
    'search_attributes': ('search_attributes', {}, {'reveal'}),
    'set_item_attributes': ('set_attributes', {}, set()),
    'revert_change': ('revert_item', {}, {'entity'}),
    'move_stock': ('move_stock', {}, set()),
    'get_item_purchases': ('item_purchases', {}, set()),
    'list_purchase_line_items': ('purchase_line_items', {}, set()),
    'record_item_purchase': ('record_purchase', {}, {'purchase_id'}),
    'decide_purchase_link': ('decide_purchase_link', {}, set()),
    'revert_item_purchase': ('revert_purchase', {}, set()),
    'get_digital_summary': ('digital_summary', {}, set()),
    'list_digital_upcoming': ('digital_upcoming', {}, {'days'}),
    'list_digital_risks': ('digital_risks', {}, {'days', 'topup_days'}),
    'find_similar_digital_holdings': ('digital_similar', {}, set()),
}
# Alternate branches of multi-operation tools are compared as well.
ALTERNATES = [
    ('record_location_audit', 'revert_audit', {'location_id': 'loc_id', 'revert_audit_id': 'audit_id'}, {'lines', 'extras'}),
    ('revert_change', 'revert_location', {'item_id': 'loc_id'}, {'entity'}),
    ('revert_change', 'revert_attributes', {}, {'entity'}),
    ('revert_change', 'revert_candidate_merge', {'item_id': 'merge_id'}, {'entity', 'history_id'}),
    ('record_item_purchase', 'update_purchase', {}, set()),
]


def resolve(schema, root):
    while '$ref' in schema:
        value = root
        for part in schema['$ref'].removeprefix('#/').split('/'):
            value = value[part]
        schema = value
    return schema


def branches(schema, root):
    schema = resolve(schema, root)
    return [resolve(s, root) for s in schema.get('anyOf', [schema])]


def compare_shape(source, target, source_root, target_root, label):
    """Wire kinds, array elements, dictionary values and finite enum domains.

    The unchanged MCP schemas leave lengths/ranges to HTTP domain validation.
    None defaults are omitted/defaulted by adapters (except actual nullable
    quantities); compare the non-null forwarded value in that case.
    This is one-way shape compatibility, not a reverse HTTP-required-fields
    check: adapters supply/omit fields. The autouse API contract hook validates
    actual forwarded requests (including HTTP required fields) in MCP tests.
    """
    targets = branches(target, target_root)
    for branch in branches(source, source_root):
        kind = branch.get('type')
        if kind == 'null' and source.get('default', object()) is None:
            continue
        matches = [t for t in targets if not t.get('type') or t['type'] == kind
                   or (kind == 'integer' and t['type'] == 'number')]
        assert matches, f'{label}: MCP {kind} not accepted by HTTP {targets}'
        enum = branch.get('enum', [branch['const']] if 'const' in branch else None)
        if enum:
            assert any('enum' not in t or set(enum) <= set(t['enum']) for t in matches), label
        if kind == 'array' and branch.get('items'):
            compare_shape(branch['items'], matches[0].get('items', {}), source_root, target_root, label + '[]')
        if kind == 'object' and isinstance(branch.get('additionalProperties'), dict):
            target_values = matches[0].get('additionalProperties', {})
            if isinstance(target_values, dict):
                compare_shape(branch['additionalProperties'], target_values, source_root, target_root, label + '{}')


@pytest.fixture(scope='module')
def catalog(tmp_path_factory):
    client = InventoryClient('http://inventory.test', tmp_path_factory.mktemp('mcp-schema'))
    try:
        async def read():
            return {tool.name: tool for tool in await create_server(client).list_tools()}
        return anyio.run(read)
    finally:
        client.close()


@pytest.fixture(scope='module')
def contract():
    return json.loads(CONTRACT_PATH.read_text())


def operation(contract, name):
    return next(op for methods in contract['paths'].values() for op in methods.values() if op['operationId'] == name)


def inputs(contract, name):
    op = operation(contract, name)
    schema = op.get('x-inventory-request-by-actor', {}).get('mcp')
    if schema is None:
        schema = op.get('requestBody', {}).get('content', {}).get('application/json', {}).get('schema', {})
    body = resolve(schema, contract).get('properties', {})
    return {**body, **{p['name']: p['schema'] for p in op['parameters'] if p['in'] in ('path', 'query')}}


def test_every_tool_is_bound_to_a_canonical_http_contract(catalog):
    assert len(catalog) == 48
    assert catalog.keys() == BINDINGS.keys()


def check_binding(catalog, contract, tool_name, operation_name, renamed, adapted):
    tool = catalog[tool_name].inputSchema
    wire = inputs(contract, operation_name)
    assert renamed.keys() <= tool['properties'].keys()
    assert adapted <= tool['properties'].keys()
    for name, schema in tool['properties'].items():
        if name == 'request_key':
            assert 'operation_id' in wire  # Persisted fingerprint, never sent as request_key.
            assert schema['type'] == 'string'
        elif name not in adapted:
            target = renamed.get(name, name)
            assert target in wire, f'{tool_name}.{name}: missing HTTP field {operation_name}.{target}'
            compare_shape(schema, wire[target], tool, contract, tool_name + '.' + name)


@pytest.mark.parametrize('tool_name', BINDINGS)
def test_mcp_inputs_match_openapi(catalog, contract, tool_name):
    check_binding(catalog, contract, tool_name, *BINDINGS[tool_name])


@pytest.mark.parametrize('tool_name,operation_name,renamed,adapted', ALTERNATES)
def test_alternate_commands_match_openapi(catalog, contract, tool_name, operation_name, renamed, adapted):
    check_binding(catalog, contract, tool_name, operation_name, renamed, adapted)


def test_transformed_inputs_have_explicit_http_destinations(catalog, contract):
    # These are not forwarded verbatim. Assert each transformed destination so a
    # backend rename/type change cannot silently disappear in the adapter list.
    for tool, op in [('create_item', 'create_item'), ('collect_photos', 'collect_batch')]:
        assert catalog[tool].inputSchema['properties']['photos']['items']['$ref'].endswith('/PhotoSource')
        assert inputs(contract, op)['photos']['items']['type'] == 'string'
    assert inputs(contract, 'add_showcase_candidate')['photo_id']['type'] == 'string'
    for tool, op in [('get_item_attributes', 'attributes'), ('search_attributes', 'search_attributes')]:
        assert catalog[tool].inputSchema['properties']['reveal']['type'] == 'boolean'
        assert inputs(contract, op)['reveal']['type'] == 'string'
    assert catalog['list_consumables'].inputSchema['properties']['days']['type'] == 'integer'
    assert inputs(contract, 'consumables')['days']['type'] == 'string'
    for tool, op in [('list_digital_upcoming', 'digital_upcoming'), ('list_digital_risks', 'digital_risks')]:
        assert catalog[tool].inputSchema['properties']['days']['type'] == 'integer'
        assert inputs(contract, op)['days']['type'] == 'string'
    assert inputs(contract, 'digital_risks')['topup_days']['type'] == 'string'
    # Open dict patches expand into this established HTTP field set; versions and
    # unchanged item values are filled from reads by InventoryClient.
    from inventory_mcp import ITEM_FIELDS
    assert ITEM_FIELDS <= inputs(contract, 'update_item').keys()
    assert ITEM_FIELDS <= inputs(contract, 'create_item').keys()
    assert {'name', 'code', 'parent_id'} <= inputs(contract, 'update_location').keys()


def test_comparison_rejects_schema_drift():
    with pytest.raises(AssertionError):
        compare_shape({'type': 'array', 'items': {'type': 'string'}},
                      {'type': 'array', 'items': {'type': 'integer'}}, {}, {}, 'photos')
    with pytest.raises(AssertionError):
        compare_shape({'type': 'string', 'enum': ['keep', 'sell']},
                      {'type': 'string', 'enum': ['keep']}, {}, {}, 'action')
