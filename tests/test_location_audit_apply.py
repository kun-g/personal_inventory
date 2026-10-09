"""Direct apply coverage for location-audit commands. Temporary database only."""
import pytest

from inventory.audits.service import (DecideIdleCandidate, PlaceFoundItem, RecordLocationAudit,
                                      RevertLocationAudit)
from inventory.context import Context
from inventory.db import connect
from inventory.errors import DomainError
from inventory.operations import apply
from test_app import H, app, client, uid
from test_location_audits import (add_item, audit, backdate_item, line, photo, place)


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


def test_revert_disposes_an_audit_created_item(client):
    box = place(client, 'EXTRA')
    item = add_item(client, box['id'])
    recorded = audit(client, box['id'], [line(item)],
                     [{'name': '墙钩样品', 'photos': [photo(client)[0]]}])[0]
    assert recorded.status_code == 201, recorded.json
    created_id = recorded.json['extras'][0]['item_id']
    created = next(row for row in client.get('/api/items').json if row['id'] == created_id)
    assert created['version'] == 1
    undone = client.post(f'/api/locations/{box["id"]}/audits/{recorded.json["id"]}/revert', headers=H,
                         json=dict(operation_id=uid(), reason='撤销巡检新增物品'))
    assert undone.status_code == 200, undone.json
    assert created_id in undone.json['disposed_item_ids']
    stored = next(row for row in client.get('/api/items').json if row['id'] == created_id)
    assert stored['condition'] == 'disposed'
