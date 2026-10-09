"""PR #42 review regressions and direct unified-pipeline contract tests."""
import json

import pytest

from inventory.context import Context
from inventory.db import connect
from inventory.errors import DomainError
from inventory.items.service import MoveStock
from inventory.operations import apply
from inventory.projects import service as projects
from test_app import H, app, client, location, uid
from test_reservations import make_item, create_project, move, current_item, current_project


def edit(client, item, **fields):
    return client.put(f"/api/items/{item['id']}", headers=H, json={
        **current_item(client, item), 'operation_id': uid(), 'reason': '补货或重新盘点', **fields})


def test_consumption_does_not_block_restock_or_recount_and_keeps_original_units(client, location):
    item, project = make_item(client, location, quantity=1), create_project(client)
    consumed = move(client, project, 'checkout', item, 1, disposition='consume')
    assert consumed.status_code == 200
    assert edit(client, item, quantity=5).status_code == 200
    assert edit(client, item, quantity=None, precision='unknown', unit='袋').status_code == 200
    detail = client.get(f"/api/items/{item['id']}").json['availability']
    assert detail['consumed_by_unit'] == {'块': 1}
    assert detail['consumed'] == 0 and detail['available'] is None
    assert edit(client, item, quantity=4, precision='estimate').status_code == 200
    assert edit(client, item, quantity=4, precision='exact').status_code == 200
    later = move(client, current_project(client, project), 'checkout', current_item(client, item), 2, disposition='consume')
    assert later.status_code == 200, later.json
    assert later.json['availability']['consumed_by_unit'] == {'块': 1, '袋': 2}
    detail = client.get(f"/api/projects/{project['id']}").json
    assert {(row['unit'], row['quantity']) for row in detail['commitments']} == {('块', 1), ('袋', 2)}
    undone = move(client, later.json['project'], 'undo', current_item(client, item), movement_id=later.json['movement_id'])
    assert undone.status_code == 200
    assert undone.json['availability']['consumed_by_unit'] == {'块': 1}
    assert undone.json['availability']['on_hand'] == 4
    assert move(client, undone.json['project'], 'undo', current_item(client, item),
                movement_id=consumed.json['movement_id']).status_code == 409


@pytest.mark.parametrize('action', ['checkout', 'release', 'clear_intent', 'return', 'consume'])
def test_closed_project_undo_cannot_restore_commitments_or_reduce_on_hand(client, location, action):
    item, project = make_item(client, location, quantity=3), create_project(client)
    prep = 'intend' if action == 'clear_intent' else 'checkout' if action in ('return', 'consume') else 'reserve'
    first = move(client, project, prep, item, None if prep == 'intend' else 1, disposition='hold')
    changed = move(client, first.json['project'], action, current_item(client, item),
                   None if action == 'clear_intent' else 1, disposition='hold')
    assert changed.status_code == 200, changed.json
    closed = move(client, changed.json['project'], 'close')
    before = client.get(f"/api/projects/{project['id']}").json
    current = current_item(client, item)
    op = uid()
    rejected = move(client, closed.json['project'], 'undo', current, movement_id=changed.json['movement_id'], operation_id=op)
    assert rejected.status_code == 409 and rejected.json['code'] == 'project_closed'
    assert client.get(f"/api/projects/{project['id']}").json == before
    assert current_item(client, item) == current
    assert client.get(f'/api/agent/operations/{op}').status_code == 404
    reopened = move(client, closed.json['project'], 'reopen')
    allowed = move(client, reopened.json['project'], 'undo', current, movement_id=changed.json['movement_id'])
    assert allowed.status_code == 200


@pytest.mark.parametrize('action,own_reserved', [('reserve', 0), ('checkout', 0), ('checkout', 1e8), ('move', 0)])
def test_comparison_only_balances_keep_tiny_other_reservation(client, location, action, own_reserved):
    item = make_item(client, location, quantity=1e9)
    owner, other = create_project(client, '微量预留'), create_project(client, '另一个项目')
    assert move(client, owner, 'reserve', item, 1e-9).status_code == 200
    if own_reserved:
        reserved = move(client, other, 'reserve', item, own_reserved)
        assert reserved.status_code == 200, reserved.json
        other = reserved.json['project']
    dest = client.post('/api/locations', headers=H, json=dict(id=uid(), code='TINY', name='移动目标')).json

    def submit(quantity, operation_id):
        if action == 'move':
            return client.post(f"/api/items/{item['id']}/move", headers=H, json=dict(
                version=item['version'], operation_id=operation_id, reason='测试比较精度',
                location_id=dest['id'], quantity=quantity))
        return move(client, other, action, item, quantity, disposition='hold', operation_id=operation_id)

    denied_id = uid()
    denied = submit(1e9, denied_id)
    assert denied.status_code == 409 and denied.json['code'] == 'insufficient_available', denied.json
    assert 'available' in denied.json['details'] and 'available' not in denied.json
    assert client.get(f'/api/agent/operations/{denied_id}').status_code == 404
    operation_id = uid()
    result = submit(1, operation_id)
    assert result.status_code == 200, result.json
    assert submit(1, operation_id).json == result.json
    assert current_item(client, item)['quantity'] == (1e9 if action == 'reserve' else 1e9 - 1)
    commitments = client.get(f"/api/projects/{owner['id']}").json['commitments']
    assert [(row['bucket'], row['quantity']) for row in commitments] == [('reserved', 1e-9)]


@pytest.mark.parametrize('reserved', [0, 1, 1e-9])
def test_restock_with_holds_requires_reserved_plus_held(client, location, reserved):
    item, project = make_item(client, location, quantity=10), create_project(client)
    checked = move(client, project, 'checkout', item, 5, disposition='hold')
    consumed = move(client, checked.json['project'], 'consume', current_item(client, item), 3)
    assert consumed.status_code == 200
    if reserved:
        assert move(client, consumed.json['project'], 'reserve', current_item(client, item), reserved).status_code == 200
    before = current_item(client, item)
    assert before['quantity'] == 5
    denied = edit(client, item, quantity=2 if reserved else 1)
    assert denied.status_code == 409 and denied.json['code'] == 'stock_committed', denied.json
    assert denied.json['details'] == dict(reserved=reserved, held=2, minimum=reserved + 2)
    assert '预留与项目占用之和' in denied.json['error']
    assert current_item(client, item) == before
    restocked = edit(client, item, quantity=15)
    assert restocked.status_code == 200, restocked.json
    view = client.get(f"/api/items/{item['id']}").json['availability']
    assert (view['on_hand'], view['held'], view['consumed']) == (15, 2, 3)
    assert edit(client, item, quantity=reserved + 2).status_code == 200


def test_metadata_edit_does_not_apply_restock_minimum(client, location):
    item, project = make_item(client, location, quantity=5), create_project(client)
    assert move(client, project, 'checkout', item, 5, disposition='hold').status_code == 200
    note = edit(client, item, notes='全部已经领走，只补备注')
    assert note.status_code == 200 and note.json['quantity'] == 0


@pytest.mark.parametrize('entity', ['item', 'project'])
def test_project_version_conflicts_identify_entity_in_details(client, location, entity):
    item, project = make_item(client, location, quantity=5), create_project(client)
    if entity == 'item':
        assert edit(client, item, notes='推进物品版本').status_code == 200
    else:
        assert move(client, project, 'intend', item).status_code == 200
    response = move(client, project, 'reserve', item, 1)
    assert response.status_code == 409 and response.json['code'] == 'version_conflict'
    assert response.json['retry'] == 'refresh'
    assert response.json['details'] == {'entity': entity, 'current': 2}
    assert 'current' not in response.json


def test_reads_tolerate_float_precision_for_single_and_same_model_totals(client, app, location):
    big = make_item(client, location, quantity=1e9)
    small = make_item(client, location, quantity=0.000000001)
    project = create_project(client)
    # An old stored fractional reservation must not make details inaccessible.
    with app.app_context(), app.db() as conn:
        conn.execute("INSERT INTO stock_commitments VALUES(?,?,'reserved',?,?)", (project['id'], big['id'], 1e-9, big['unit']))
    for path in (f"/api/items/{big['id']}", f"/api/items/{big['id']}/availability",
                 f"/api/agent/items/{small['id']}/availability", f"/api/projects/{project['id']}"):
        response = client.get(path)
        assert response.status_code == 200, (path, response.json)
    value = client.get(f"/api/items/{big['id']}").json['availability']
    assert value['reserved'] == 1e-9 and value['same_model_available'] == 1e9


def test_project_and_transfer_commands_use_apply_without_flask_context(app, client, location):
    item = make_item(client, location, quantity=4)
    dest = client.post('/api/locations', headers=H, json=dict(id=uid(), code='DIRECT', name='目标')).json
    conn = connect(app.config['DATA_DIR'] / 'inventory.sqlite3')
    try:
        ctx = Context(conn, actor='mcp')
        with pytest.raises(DomainError) as failure:
            apply(ctx, projects.CreateProject(dict(id=uid(), name='缺少原因', operation_id=uid())))
        assert failure.value.code == 'invalid'
        created = apply(ctx, projects.CreateProject(dict(id=uid(), name='直接调用', reason='建立项目', operation_id=uid())))
        project = created['project']
        op = uid()
        command = projects.ProjectStock(dict(action='checkout', item_id=item['id'], item_version=item['version'],
            project_version=project['version'], quantity=1, disposition='hold', operation_id=op, reason='直接领用'), target=project['id'])
        first = apply(ctx, command)
        second = apply(ctx, command)
        assert first.value == second.value and second.replayed is True
        history = conn.execute('SELECT * FROM history WHERE operation_id=?', (op,)).fetchone()
        receipt = conn.execute('SELECT * FROM operations WHERE id=?', (op,)).fetchone()
        movement = conn.execute('SELECT * FROM stock_movements WHERE operation_id=?', (op,)).fetchone()
        assert history['actor'] == receipt['actor'] == movement['actor'] == 'mcp'
        assert history['reason'] == receipt['reason'] == movement['reason'] == '[agent] 直接领用'
        assert json.loads(history['before_json'])['quantity'] == 4
        assert json.loads(history['after_json'])['quantity'] == 3
        item_version = conn.execute('SELECT version FROM items WHERE id=?', (item['id'],)).fetchone()[0]
        moved_op = uid()
        moved = apply(ctx, MoveStock(dict(version=item_version, location_id=dest['id'], quantity=1,
                                         reason='移动', operation_id=moved_op), target=item['id']))
        assert moved['source']['quantity'] == 2 and moved['target']['quantity'] == 1
        histories = conn.execute('SELECT * FROM history WHERE operation_id=?', (moved_op,)).fetchall()
        assert len(histories) == 2 and all(row['actor'] == 'mcp' for row in histories)
        assert {row[0] for row in conn.execute('SELECT kind FROM stock_item_events WHERE operation_id=?', (moved_op,))} == {'item.move'}
    finally:
        conn.close()


def test_upgrade_preserves_web_actor_old_consumption_and_runs_once(client, app, location, monkeypatch):
    item, project = make_item(client, location, quantity=2), create_project(client)
    op = uid()
    body = dict(action='checkout', item_id=item['id'], item_version=item['version'], project_version=project['version'],
                quantity=1, disposition='consume', reason='网页消耗', operation_id=op)
    response = client.post(f"/api/projects/{project['id']}/stock", json=body, headers=H)
    assert response.status_code == 200
    with app.app_context(), app.db() as conn:
        # Recreate the old tables' information, without the new migration marker.
        conn.execute('DELETE FROM project_schema')
        conn.execute("INSERT INTO stock_commitments SELECT project_id,item_id,'consumed',quantity,unit FROM stock_consumption")
        conn.execute('DELETE FROM stock_consumption')
        conn.execute('ALTER TABLE stock_movements DROP COLUMN actor')
        conn.execute('DELETE FROM stock_item_events')
        conn.execute('UPDATE history SET actor=?,operation_id=NULL WHERE operation_id=?', ('mcp', op))
        conn.execute('UPDATE operations SET actor=NULL,reason=NULL WHERE id=?', (op,))
    from app import create_app
    upgraded = create_app(app.config['DATA_DIR'], password='test-password', testing=True)
    with upgraded.app_context():
        conn = upgraded.db()
        assert conn.execute('SELECT actor FROM stock_movements WHERE operation_id=?', (op,)).fetchone()[0] == 'web'
        assert conn.execute('SELECT actor FROM history WHERE operation_id=?', (op,)).fetchone()[0] == 'web'
        assert conn.execute('SELECT actor FROM operations WHERE id=?', (op,)).fetchone()[0] == 'web'
        assert conn.execute('SELECT quantity FROM stock_consumption').fetchone()[0] == 1
        assert conn.execute("SELECT 1 FROM stock_commitments WHERE bucket='consumed'").fetchone() is None
    def should_not_run(*args):
        raise AssertionError('full movement scan repeated')
    monkeypatch.setattr(projects, 'backfill_stock_events', should_not_run)
    create_app(app.config['DATA_DIR'], password='test-password', testing=True)


def test_project_material_read_queries_do_not_grow_per_item(client, app, location):
    project = create_project(client)
    for _ in range(8):
        item = make_item(client, location)
        project = move(client, project, 'intend', item).json['project']
    with app.app_context():
        statements = []
        conn = app.db()
        conn.set_trace_callback(statements.append)
        result = projects.project_detail(conn, project['id'])
        conn.set_trace_callback(None)
    assert len(result['items']) == 8
    assert len([sql for sql in statements if sql.lstrip().upper().startswith('SELECT')]) <= 4


def test_cli_normalize_on_pre_project_snapshot_remains_supported(client, app, location):
    from inventory.items.service import NormalizeCategory
    item = make_item(client, location)
    with app.app_context(), app.db() as conn:
        for table in ('stock_item_events', 'stock_transfers', 'stock_consumption', 'stock_movements',
                      'stock_commitments', 'project_schema', 'projects'):
            conn.execute(f'DROP TABLE {table}')
    conn = connect(app.config['DATA_DIR'] / 'inventory.sqlite3')
    try:
        result = apply(Context(conn, actor='cli'), NormalizeCategory(dict(
            id=item['id'], version=item['version'], category='开发板与模块', reason='历史快照分类归一', operation_id=uid())))
        assert result['category'] == '开发板与模块'
        assert conn.execute("SELECT 1 FROM sqlite_master WHERE name='projects'").fetchone() is None
        assert conn.execute('SELECT actor FROM history ORDER BY id DESC LIMIT 1').fetchone()[0] == 'cli'
    finally:
        conn.close()
