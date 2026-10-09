"""Issue #56: tiny changes must either persist exactly or roll back the whole command."""
from decimal import localcontext

import pytest

from inventory.errors import DomainError
from inventory.quantities import add, subtract
from test_app import H, app, client, location, uid
from test_reservations import make_item, create_project, move, current_item, current_project


ACTIONS = ['reserve', 'release', 'checkout_hold', 'checkout_consume', 'return', 'consume', 'move']


def snapshot(app):
    """Include balances, versions, audit rows, receipts and newly created move targets."""
    with app.app_context():
        return {table: [tuple(row) for row in app.db().execute(f'SELECT * FROM {table} ORDER BY rowid')]
                for table in ('items', 'projects', 'stock_commitments', 'stock_consumption',
                              'stock_movements', 'stock_item_events', 'stock_transfers', 'history', 'operations')}


def submit(client, project, item, destination, action, quantity, operation_id):
    if action == 'move':
        return client.post(f"/api/items/{item['id']}/move", headers=H, json=dict(
            version=item['version'], location_id=destination, quantity=quantity,
            operation_id=operation_id, reason='验证微量移动'))
    if action.startswith('checkout_'):
        return move(client, project, 'checkout', item, quantity,
                    disposition=action.removeprefix('checkout_'), operation_id=operation_id)
    return move(client, project, action, item, quantity, operation_id=operation_id)


def destination(client):
    response = client.post('/api/locations', headers=H, json=dict(id=uid(), code='TINY', name='微量目标'))
    assert response.status_code == 201
    return response.json['id']


@pytest.mark.parametrize('increment', [1e-20, 1e-30])
@pytest.mark.parametrize('precision', ['exact', 'estimate'])
@pytest.mark.parametrize('action', ACTIONS)
def test_tiny_unrepresentable_stock_change_rolls_back(app, client, location, action, precision, increment):
    item = make_item(client, location, quantity=200000000, precision=precision)
    project, dest = create_project(client), destination(client)
    if precision == 'exact':
        if action in ('reserve', 'release'):
            prepared = move(client, project, 'reserve', item, 100000000)
        elif action in ('return', 'consume'):
            prepared = move(client, project, 'checkout', item, 100000000, disposition='hold')
        elif action.startswith('checkout_'):
            # Checkout releases this reservation before detecting the bad shelf balance.
            prepared = move(client, project, 'reserve', item, increment)
        else:
            prepared = None
        if prepared is not None:
            assert prepared.status_code == 200, prepared.json
    item, project = current_item(client, item), current_project(client, project)
    before, operation_id = snapshot(app), uid()
    response = submit(client, project, item, dest, action, increment, operation_id)
    expected = 'quantity_precision' if precision == 'exact' else 'quantity_unconfirmed'
    assert response.status_code == 409 and response.json['code'] == expected, response.json
    assert snapshot(app) == before
    assert client.get(f'/api/agent/operations/{operation_id}').status_code == 404


@pytest.mark.parametrize('increment', [1e-20, 1e-30])
@pytest.mark.parametrize('action', ['return', 'consume'])
def test_late_addition_failure_restores_already_removed_hold(app, client, location, action, increment):
    item, project = make_item(client, location, quantity=100000000), create_project(client)
    if action == 'consume':
        consumed = move(client, project, 'checkout', item, 100000000, disposition='consume')
        assert consumed.status_code == 200
    # Start with a tiny shelf balance so the tiny hold can be created exactly.
    current = current_item(client, item)
    recount = client.put(f"/api/items/{item['id']}", headers=H, json={
        **current, 'quantity': increment, 'operation_id': uid(), 'reason': '重新盘点'})
    assert recount.status_code == 200, recount.json
    held = move(client, current_project(client, project), 'checkout', recount.json, increment, disposition='hold')
    assert held.status_code == 200, held.json
    if action == 'return':
        current = current_item(client, item)
        restock = client.put(f"/api/items/{item['id']}", headers=H, json={
            **current, 'quantity': 100000000, 'operation_id': uid(), 'reason': '补货'})
        assert restock.status_code == 200, restock.json
    before, operation_id = snapshot(app), uid()
    response = move(client, current_project(client, project), action, current_item(client, item),
                    increment, operation_id=operation_id)
    assert response.status_code == 409 and response.json['code'] == 'quantity_precision', response.json
    assert snapshot(app) == before


@pytest.mark.parametrize('increment', [1e-20, 1e-30, 5e-324])
def test_representable_tiny_stock_lifecycle_and_move_succeed(client, location, increment):
    # Even subnormal storage values are allowed when every resulting balance is representable.
    item, project = make_item(client, location, quantity=increment * 4), create_project(client)
    dest = destination(client)
    steps = [('reserve', 2), ('release', 1), ('checkout_hold', 2), ('return', 1),
             ('consume', 1), ('checkout_consume', 1), ('move', 1)]
    for action, multiple in steps:
        item, project = current_item(client, item), current_project(client, project)
        operation_id = uid()
        response = submit(client, project, item, dest, action, increment * multiple, operation_id)
        assert response.status_code == 200, (action, response.json)
        replay = submit(client, project, item, dest, action, increment * multiple, operation_id)
        assert replay.json == response.json and replay.headers['X-Inventory-Replayed'] == 'true'
    assert response.json['source']['quantity'] == increment
    assert response.json['target']['quantity'] == increment
    view = response.json['source_availability']
    assert (view['reserved'], view['held'], view['consumed']) == (0, 0, increment * 2)


@pytest.mark.parametrize('action', ACTIONS)
@pytest.mark.parametrize('quantity', [None, True, [], {}, 'bad', 'NaN', 'sNaN', 'Infinity',
                                    '-Infinity', '1e1000', '1e-1000', 10 ** 400, -1, 0])
def test_invalid_quantity_is_a_client_error_and_changes_nothing(app, client, location, action, quantity):
    item, project = make_item(client, location), create_project(client)
    dest, operation_id = destination(client), uid()
    before = snapshot(app)
    response = submit(client, project, item, dest, action, quantity, operation_id)
    assert response.status_code == 400 and response.json['code'] == 'invalid', response.json
    assert snapshot(app) == before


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
