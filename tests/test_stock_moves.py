"""Project-independent physical stock moves, audit boundaries and numeric rollback."""
from decimal import localcontext
import json

import anyio
import httpx
import pytest

from inventory.context import Context
from inventory.db import connect
from inventory.errors import DomainError
from inventory.items.service import MoveStock
from inventory.operations import apply
from inventory.quantities import add, quantity_value, subtract
from inventory_mcp import InventoryClient, create_server
from test_app import H, app, client, location, uid
from stock_helpers import make_item


def destination(client):
    result = client.post('/api/locations', headers=H, json=dict(id=uid(), code='DEST', name='移动目标'))
    assert result.status_code == 201
    return result.json['id']


def snapshot(app):
    with app.app_context():
        return {table: [tuple(row) for row in app.db().execute(f'SELECT * FROM {table} ORDER BY rowid')]
                for table in ('items', 'stock_item_events', 'stock_transfers', 'history', 'operations')}


def move(client, item, dest, quantity, **extra):
    return client.post(f"/api/items/{item['id']}/move", headers=H, json=dict(
        version=item['version'], location_id=dest, quantity=quantity,
        **{'operation_id': uid(), 'reason': '移动份额', **extra}))


def test_partial_move_is_atomic_audited_and_replayable_without_projects(app, client, location):
    item = make_item(client, location, quantity=5)
    dest, op = destination(client), uid()
    response = move(client, item, dest, 2, operation_id=op)
    assert response.status_code == 200, response.json
    assert set(response.json) == {'source', 'target'}
    source, target = response.json['source'], response.json['target']
    assert (source['quantity'], target['quantity']) == (3, 2)
    assert (source['location_id'], target['location_id']) == (location, dest)
    assert target['model'] == item['model'] and target['photos'] == item['photos']
    before = snapshot(app)
    replay = move(client, item, dest, 2, operation_id=op)
    assert replay.json == response.json and replay.headers['X-Inventory-Replayed'] == 'true'
    assert snapshot(app) == before
    assert move(client, item, dest, 1, operation_id=op).json['code'] == 'operation_reused'
    assert len([row for row in before['stock_item_events'] if row[3] == op]) == 2
    assert len(before['stock_transfers']) == 1
    for share in (source, target):
        history = client.get(f"/api/items/{share['id']}/history").json[0]
        rejected = client.post(f"/api/items/{share['id']}/revert", headers=H, json=dict(
            version=share['version'], operation_id=uid(), reason='不能只撤销一侧', history_id=history['id']))
        assert rejected.status_code == 409 and rejected.json['code'] == 'stock_committed'
    assert snapshot(app) == before


def test_direct_move_uses_pipeline_and_mcp_actor(app, client, location):
    item = make_item(client, location, quantity=4)
    dest, op = destination(client), uid()
    conn = connect(app.config['DATA_DIR'] / 'inventory.sqlite3')
    try:
        ctx = Context(conn, actor='mcp')
        command = MoveStock(dict(version=item['version'], location_id=dest, quantity=1,
                                 reason='移动', operation_id=op), target=item['id'])
        first, replay = apply(ctx, command), apply(ctx, command)
        assert replay.replayed and first.value == replay.value
        assert first['source']['quantity'] == 3
        histories = conn.execute('SELECT * FROM history WHERE operation_id=?', (op,)).fetchall()
        receipt = conn.execute('SELECT * FROM operations WHERE id=?', (op,)).fetchone()
        transfer = conn.execute('SELECT * FROM stock_transfers WHERE operation_id=?', (op,)).fetchone()
        assert len(histories) == 2
        assert all(row['actor'] == 'mcp' and row['reason'] == '[agent] 移动' for row in [*histories, receipt, transfer])
    finally:
        conn.close()


def test_mcp_move_stock_and_catalog_work_without_projects(app, client, location):
    item = make_item(client, location, quantity=3)
    dest = destination(client)
    (app.config['DATA_DIR'] / 'access-code.txt').write_text('test-password')
    # http_mode only changes photo sources; move_stock and the tool list are the same.
    inventory = InventoryClient('http://inventory.test', app.config['DATA_DIR'], httpx.WSGITransport(app), http_mode=True)
    async def workflow():
        server = create_server(inventory)
        names = {tool.name for tool in await server.list_tools()}
        assert 'move_stock' in names and not {'get_project', 'project_stock'} & names
        args = dict(item_id=item['id'], location_id=dest, quantity=1, reason='分开放', request_key='move-once')
        first = json.loads((await server.call_tool('move_stock', args))[0].text)
        second = json.loads((await server.call_tool('move_stock', args))[0].text)
        assert first['result']['source']['quantity'] == 2
        assert second['replayed'] and second['result'] == first['result']
    try:
        anyio.run(workflow)
    finally:
        inventory.close()


# Non-exact shares fail before the quantity is read; both exact increments fail in
# exact_result, whose arithmetic is covered by the pure tests below.
@pytest.mark.parametrize('precision,increment', [('exact', 1e-20), ('unknown', 1e-20)])
def test_tiny_unrepresentable_move_rolls_back(app, client, location, increment, precision):
    item = make_item(client, location, quantity=None if precision == 'unknown' else 200000000, precision=precision)
    dest, op = destination(client), uid()
    before = snapshot(app)
    response = move(client, item, dest, increment, operation_id=op)
    assert response.status_code == 409
    assert response.json['code'] == ('quantity_precision' if precision == 'exact' else 'quantity_unconfirmed')
    assert snapshot(app) == before
    assert client.get(f'/api/agent/operations/{op}').status_code == 404


# 1e-20 stands for every tiny normal float; 5e-324 is the subnormal boundary.
@pytest.mark.parametrize('increment', [1e-20, 5e-324])
def test_representable_tiny_move_succeeds(client, location, increment):
    item = make_item(client, location, quantity=increment * 2)
    response = move(client, item, destination(client), increment)
    assert response.status_code == 200, response.json
    assert response.json['source']['quantity'] == response.json['target']['quantity'] == increment


# One value per branch of quantity_value plus the move's own `<= 0` check; the
# remaining boundary values are checked on quantity_value directly below.
@pytest.mark.parametrize('quantity', [None, True, 'bad', 'NaN', 10 ** 400, -1, 0])
def test_invalid_move_quantity_changes_nothing(app, client, location, quantity):
    item = make_item(client, location)
    dest, before = destination(client), snapshot(app)
    response = move(client, item, dest, quantity)
    assert response.status_code == 400 and response.json['code'] == 'invalid'
    assert snapshot(app) == before


@pytest.mark.parametrize('quantity', [[], {}, 'sNaN', 'Infinity', '-Infinity', '1e1000'])
def test_quantity_value_rejects_non_physical_boundaries(quantity):
    with pytest.raises(ValueError):
        quantity_value(quantity)


def test_underflowing_quantity_is_zero_so_moves_reject_it():
    assert quantity_value('1e-1000') == 0


@pytest.mark.parametrize('fault', ['same_location', 'not_found', 'location_archived', 'item_exists', 'version_conflict', 'not_on_hand', 'insufficient_available'])
def test_move_rejections_change_nothing(app, client, location, fault):
    item = make_item(client, location, quantity=3, condition='disposed' if fault == 'not_on_hand' else 'usable')
    dest = destination(client)
    extra = {}
    if fault == 'same_location':
        dest = location
    elif fault == 'not_found':
        item = {**item, 'id': uid()}
    elif fault == 'location_archived':
        with app.app_context(), app.db() as conn:
            conn.execute('UPDATE locations SET archived=1 WHERE id=?', (dest,))
    elif fault == 'item_exists':
        extra['target_item_id'] = item['id']
    elif fault == 'version_conflict':
        item = {**item, 'version': 0}
    before = snapshot(app)
    response = move(client, item, dest, 4 if fault == 'insufficient_available' else 1, **extra)
    assert response.json['code'] == fault, response.json
    if fault == 'version_conflict':
        assert response.json['details'] == {'entity': 'item', 'current': 1}
    assert snapshot(app) == before


def test_late_move_failure_rolls_back_target_source_history_and_receipt(app, client, location, monkeypatch):
    import inventory.items.service as items
    item = make_item(client, location, quantity=3)
    dest, before = destination(client), snapshot(app)
    original = items.change_stock_quantity
    def fail(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError('failure after both item writes')
    monkeypatch.setattr(items, 'change_stock_quantity', fail)
    response = move(client, item, dest, 1)
    assert response.status_code == 500
    assert response.json == {'error': '服务暂时出错，请重试', 'code': 'internal',
                             'retry': 'same', 'details': {}}
    assert snapshot(app) == before


def test_move_comparison_does_not_round_with_low_caller_precision(app, client, location):
    item = make_item(client, location, quantity=100.1)
    dest, before = destination(client), snapshot(app)
    with localcontext() as caller:
        caller.prec = 3
        response = move(client, item, dest, 100.10000000000001)
        assert response.json['code'] == 'insufficient_available'
        assert snapshot(app) == before
        assert move(client, item, dest, 0.1).json['source']['quantity'] == 100
        assert caller.prec == 3


@pytest.mark.parametrize('operation', [add, subtract])
@pytest.mark.parametrize('value', ['Infinity', '-Infinity', 'NaN', 'sNaN'])
@pytest.mark.parametrize('side', ['left', 'right'])
def test_non_finite_arithmetic_returns_domain_error(operation, value, side):
    with pytest.raises(DomainError) as failure:
        operation(value, 1) if side == 'left' else operation(1, value)
    assert failure.value.code == 'invalid_quantity'


@pytest.mark.parametrize('operation', [add, subtract])
@pytest.mark.parametrize('increment', [1e-20, 1e-30])
def test_arithmetic_rejects_rounding_without_changing_caller_context(operation, increment):
    with localcontext() as caller:
        caller.prec = 3
        with pytest.raises(DomainError) as error:
            operation(100000000, increment)
        assert error.value.code == 'quantity_precision'
        assert caller.prec == 3


@pytest.mark.parametrize('operation,left,right,expected', [
    (add, 100.1, 0.2, 100.3), (subtract, 100.3, 0.2, 100.1),
    (add, 999.9, 0.1, 1000), (subtract, 1e-30, 1e-30, 0),
])
def test_representable_arithmetic_is_independent_of_caller_precision(operation, left, right, expected):
    with localcontext() as caller:
        caller.prec = 3
        assert operation(left, right) == expected
        assert caller.prec == 3
