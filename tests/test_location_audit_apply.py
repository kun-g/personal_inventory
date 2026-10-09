"""Direct apply coverage for location-audit commands. Temporary database only."""
import pytest

from inventory.audits.service import (DecideIdleCandidate, PlaceFoundItem, RecordLocationAudit,
                                      RevertLocationAudit)
from inventory.context import Context
from inventory.db import connect
from inventory.errors import DomainError
from inventory.items.service import UpdateItem
from inventory.operations import apply
from test_app import H, app, client, uid
from test_location_audits import (add_item, audit, backdate_item, decide, line, photo, place, plan,
                                  save)
from test_reservations import create_project, current_item, make_item, move


def open_ctx(app):
    conn = connect(app.config['DATA_DIR'] / 'inventory.sqlite3')
    return conn, Context(conn, actor='web', photo_exists=lambda _: True, require_user_photo=lambda _: None)


def test_audit_commands_apply_directly(app, client):
    box = place(client, 'APPLY')
    shelf = place(client, 'SHELF2')
    item = add_item(client, box['id'])
    backdate_item(app, item['id'], 100)
    conn, ctx = open_ctx(app)
    try:
        operation_id = uid()
        body = {'operation_id': operation_id, 'reason': '直接提交',
                'lines': [{'item_id': item['id'], 'result': 'missing', 'note': '没看到', 'usage': 'rare'}],
                'extras': []}
        recorded = apply(ctx, RecordLocationAudit(body, target=box['id']))
        assert recorded.status == 201 and recorded.replayed is False
        assert recorded['lines'][0]['usage'] == 'rare' and recorded['lines'][0]['history_id']
        replay = apply(ctx, RecordLocationAudit(dict(body), target=box['id']))
        assert replay.replayed is True and replay.value == recorded.value
        finding_id = conn.execute(
            "SELECT id FROM location_audit_lines WHERE kind='missing' AND status='open'").fetchone()['id']
        placed = apply(ctx, PlaceFoundItem({
            'operation_id': uid(), 'reason': '放到另一格', 'location_id': shelf['id'],
            'finding_id': finding_id}))
        assert placed.status == 201 and placed['moved'] is True and isinstance(placed['history_id'], int)
        latest = conn.execute(
            'SELECT id FROM history WHERE item_id=? ORDER BY id DESC LIMIT 1', (item['id'],)).fetchone()['id']
        assert placed['history_id'] == latest
        version = conn.execute('SELECT version FROM items WHERE id=?', (item['id'],)).fetchone()['version']
        kept = apply(ctx, DecideIdleCandidate({
            'operation_id': uid(), 'reason': '先留着', 'item_id': item['id'],
            'location_id': shelf['id'], 'action': 'keep'}))
        assert kept.status == 201 and isinstance(kept['history_id'], int) and kept['version'] == version + 1
        history_count = conn.execute('SELECT COUNT(*) FROM history WHERE item_id=?', (item['id'],)).fetchone()[0]
        version = kept['version']
        again = apply(ctx, DecideIdleCandidate({
            'operation_id': uid(), 'reason': '同一天再保留', 'item_id': item['id'],
            'location_id': shelf['id'], 'action': 'keep'}))
        assert again.status == 201 and again.replayed is False
        assert again['history_id'] is None and again['version'] == version and again['notes'] == kept['notes']
        assert conn.execute('SELECT version FROM items WHERE id=?', (item['id'],)).fetchone()['version'] == version
        assert conn.execute('SELECT COUNT(*) FROM history WHERE item_id=?', (item['id'],)).fetchone()[0] == history_count
        undo_id = uid()
        undo = {'operation_id': undo_id, 'reason': '撤销直接提交', 'audit_id': recorded['id']}
        undone = apply(ctx, RevertLocationAudit(dict(undo), location_id=box['id']))
        assert undone['reverted'] is True and undone['location_id'] == box['id']
        with pytest.raises(DomainError) as failure:
            apply(ctx, RevertLocationAudit(dict(undo), location_id=shelf['id']))
        assert failure.value.code == 'operation_reused'
        replayed = apply(ctx, RevertLocationAudit(dict(undo), location_id=box['id']))
        assert replayed.replayed is True and replayed.value == undone.value
        kinds = {row['kind'] for row in conn.execute(
            "SELECT kind FROM operations WHERE kind LIKE 'location_audit.%'")}
        assert kinds == {'location_audit.record', 'location_audit.place',
                         'location_audit.idle', 'location_audit.revert'}
    finally:
        conn.close()


def test_idle_candidates_skip_reserved_and_held_items(app, client):
    box = place(client, 'IDLE')
    plain = make_item(client, box['id'], name='普通电阻', quantity=2)
    reserved = make_item(client, box['id'], name='预留电阻', quantity=2)
    held = make_item(client, box['id'], name='领用电阻', quantity=2)
    intended = make_item(client, box['id'], name='意向电阻', quantity=2)
    for item in (plain, reserved, held, intended):
        backdate_item(app, item['id'], 100)
        save(client, current_item(client, item), usage_frequency='rare')
    project = create_project(client, '闲置项目')
    reserved_move = move(client, project, 'reserve', current_item(client, reserved), 1)
    assert reserved_move.status_code == 200, reserved_move.json
    held_move = move(client, reserved_move.json['project'], 'checkout', current_item(client, held), 1,
                     disposition='hold')
    assert held_move.status_code == 200, held_move.json
    intended_move = move(client, held_move.json['project'], 'intend', current_item(client, intended))
    assert intended_move.status_code == 200, intended_move.json
    recorded = audit(client, box['id'], [line(plain), line(reserved), line(held), line(intended)])[0]
    assert recorded.status_code == 201, recorded.json
    found = {row['item_id'] for row in recorded.json['idle_candidates']}
    assert found == {plain['id'], intended['id']}
    assert {row['item_id'] for row in plan(client, box['id'])['idle_candidates']} == found
    commitments = client.get(f"/api/projects/{project['id']}").json['commitments']
    for item in (reserved, held):
        before = current_item(client, item)
        history = client.get(f'/api/items/{item["id"]}/history').json
        refused, body = decide(client, item, box['id'], 'discard')
        assert refused.status_code == 409 and refused.json['code'] == 'idle_not_candidate'
        assert current_item(client, item) == before
        assert client.get(f'/api/items/{item["id"]}/history').json == history
        assert client.get(f"/api/projects/{project['id']}").json['commitments'] == commitments
        assert client.get(f'/api/agent/operations/{body["operation_id"]}').status_code == 404


@pytest.mark.parametrize('action', ['reserve', 'checkout'])
def test_disposing_reserved_or_held_stock_leaves_data_unchanged(app, client, action):
    box = place(client, 'RSV' if action == 'reserve' else 'HOLD')
    item = make_item(client, box['id'], name='待处置样品', quantity=2)
    project = create_project(client, '处置项目')
    moved = move(client, project, action, item, 1, disposition='hold' if action == 'checkout' else None)
    assert moved.status_code == 200, moved.json
    before = current_item(client, item)
    commitments = client.get(f"/api/projects/{project['id']}").json['commitments']
    history = client.get(f"/api/items/{item['id']}/history").json
    operation_id = uid()
    conn, ctx = open_ctx(app)
    try:
        body = {key: before[key] for key in (
            'name', 'location_id', 'quantity', 'precision', 'unit', 'category', 'model', 'identity', 'photos')}
        body.update(id=before['id'], version=before['version'], operation_id=operation_id,
                    reason='标成已处理', condition='disposed', notes=before.get('notes') or '')
        with pytest.raises(DomainError) as failure:
            apply(ctx, UpdateItem(body, target=before['id']))
        assert failure.value.code == 'stock_committed'
    finally:
        conn.close()
    refused = client.put(f'/api/items/{item["id"]}', headers=H, json=body)
    assert refused.status_code == 409 and refused.json['code'] == 'stock_committed'
    assert current_item(client, item) == before
    assert client.get(f"/api/projects/{project['id']}").json['commitments'] == commitments
    assert client.get(f"/api/items/{item['id']}/history").json == history
    assert client.get(f'/api/agent/operations/{operation_id}').status_code == 404


def test_revert_clears_intent_on_an_audit_created_item(client):
    box = place(client, 'EXTRA')
    item = add_item(client, box['id'])
    recorded = audit(client, box['id'], [line(item)],
                     [{'name': '墙钩样品', 'photos': [photo(client)[0]]}])[0]
    assert recorded.status_code == 201, recorded.json
    created_id = recorded.json['extras'][0]['item_id']
    created = next(row for row in client.get('/api/items').json if row['id'] == created_id)
    assert created['version'] == 1
    project = create_project(client, '意向样品')
    intended = move(client, project, 'intend', created)
    assert intended.status_code == 200, intended.json
    assert intended.json['availability']['intents']
    undone = client.post(f'/api/locations/{box["id"]}/audits/{recorded.json["id"]}/revert', headers=H,
                         json=dict(operation_id=uid(), reason='撤销并清掉意向'))
    assert undone.status_code == 200, undone.json
    assert created_id in undone.json['disposed_item_ids']
    stored = next(row for row in client.get('/api/items').json if row['id'] == created_id)
    assert stored['condition'] == 'disposed'
    detail = client.get(f"/api/projects/{project['id']}").json
    assert [row for row in detail['commitments'] if row['item_id'] == created_id] == []
