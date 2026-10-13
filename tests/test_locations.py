"""Location lifecycle tests use only temporary SQLite data and synthetic photos."""
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from app import create_app
from locations import CARRY, UNLOCATED
from test_app import app, client, H, payload, photo, uid


def create(client, code='BOX', parent=None, **extra):
    response = client.post('/api/locations', headers=H,
                           json=dict(id=uid(), code=code, name=code, parent_id=parent, **extra))
    assert response.status_code == 201
    return response.json


def change(client, location, method='put', suffix='', **fields):
    return getattr(client, method)('/api/locations/' + location['id'] + suffix, headers=H,
                                  json=dict(version=location['version'], operation_id=uid(), reason='整理位置', **fields))


def test_edit_cycle_unique_parent_version_and_qr(client):
    root = create(client)
    child = create(client, 'CHILD', root['id'])
    leaf = create(client, 'LEAF', child['id'])
    qr = client.get(f'/api/locations/{root["id"]}/qr').data
    for parent in (root, child, leaf):
        response = change(client, root, parent_id=parent['id'])
        assert response.status_code == 409
        assert response.json['code'] == 'location_cycle'
    assert change(client, root, parent_id=uid()).json['code'] == 'location_parent_missing'
    assert change(client, root, code='child').json['code'] == 'location_code_conflict'
    other = create(client, 'OTHER')
    edited = change(client, root, name='柜子', code='new', parent_id=other['id']).json
    assert (edited['name'], edited['code'], edited['parent_id'], edited['version']) == ('柜子', 'NEW', other['id'], 2)
    assert client.get(f'/api/locations/{root["id"]}/qr').data == qr
    assert change(client, root, name='过期').json['code'] == 'location_version_conflict'
    # The legacy PATCH still requires only name, ignores other fields and returns {ok:true}.
    assert client.patch(f'/api/locations/{root["id"]}', headers=H,
                        json=dict(name='旧客户端', code='IGNORED', parent_id=root['id'])).json == {'ok': True}
    assert change(client, edited, name='被旧客户端覆盖').status_code == 409
    current = next(l for l in client.get('/api/locations').json if l['id'] == root['id'])
    assert (current['code'], current['parent_id'], current['version']) == ('NEW', other['id'], 3)
    history = client.get(f'/api/locations/{root["id"]}/history').json
    assert len(history) == 2
    assert json.loads(history[0]['before_json'])['name'] == '柜子'


def test_nonempty_delete_reports_all_blockers_and_archive_preserves_content(client):
    box = create(client)
    create(client, 'CHILD', box['id'])
    item = client.post('/api/items', headers=H, json=payload(client, box['id'])).json
    batch = client.post('/api/batches', headers=H,
                        json=dict(id=uid(), photos=item['photos'], location_id=box['id'])).json
    blocked = change(client, box, 'delete')
    assert blocked.status_code == 409
    assert blocked.json['code'] == 'location_not_empty'
    assert blocked.json['counts'] == dict(items=1, children=1, batches=1, history=1, location_history=0)
    assert len(blocked.json['reasons']) == 4
    archived = change(client, box, 'post', '/archive', archived=True).json
    assert archived['archived'] == 1
    assert client.get('/api/items').json[0]['location_id'] == box['id']
    assert client.get(f'/api/batches/{batch["id"]}').status_code == 200
    assert client.get(f'/api/locations/{box["id"]}/qr').status_code == 200
    assert change(client, archived, 'delete').json['counts'] == dict(items=1, children=1, batches=1, history=1, location_history=0)
    assert change(client, archived, 'post', '/archive', archived=False).json['archived'] == 0


def test_candidate_reference_prevents_delete(app, client):
    box, draft_box = create(client), create(client, 'DRAFT')
    bid = uid()
    assert client.post('/api/batches', headers=H, json=dict(id=bid, photos=[photo(client)[0]],
                                                         location_id=box['id'])).status_code == 201
    batch = client.post(f'/api/batches/{bid}/manual', headers=H).json
    batch['candidates'][0]['location_id'] = draft_box['id']
    assert client.put(f'/api/batches/{bid}', headers=H,
                      json=dict(version=batch['version'], candidates=batch['candidates'])).status_code == 200
    assert change(client, draft_box, 'delete').json['counts'] == dict(items=0, children=0, batches=1, history=0, location_history=0)


def test_feedback_snapshot_reference_prevents_delete(app, client):
    box, previous = create(client), create(client, 'PREVIOUS')
    batch = client.post('/api/batches', headers=H, json=dict(id=uid(), photos=[photo(client)[0]],
                                                          location_id=box['id'])).json
    with app.app_context(), app.db() as conn:
        conn.execute('''INSERT INTO batch_feedback VALUES(?,?,?,?,?,?,?,?,?,?)''',
                     (uid(), batch['id'], '[]', '整理', 'ready',
                      json.dumps([dict(location_id=previous['id'])]), '[]', None, 'now', 'now'))
    assert change(client, previous, 'delete').json['counts'] == dict(items=0, children=0, batches=1, history=0, location_history=0)


def test_import_cannot_reuse_deleted_location_id(app, client, tmp_path):
    import uuid
    from manage import import_notes
    loc_id = str(uuid.uuid5(uuid.NAMESPACE_URL, 'inventory:legacy-location:旧盒子'))
    box = client.post('/api/locations', headers=H, json=dict(id=loc_id, code='OLD', name='旧盒子')).json
    assert change(client, box, 'delete').status_code == 200
    source = tmp_path / 'notes'
    source.mkdir()
    (source / 'part.md').write_text('---\n存放位置: 旧盒子\n---\n测试条目')
    with pytest.raises(ValueError, match='已删除'):
        import_notes(app, source, apply=True)
    assert {l['id'] for l in client.get('/api/locations').json} == {CARRY, UNLOCATED}


def test_concurrent_identical_writes_share_one_receipt(app, client):
    box = create(client)
    data = dict(version=1, operation_id=uid(), reason='同时归档', archived=True)
    def archive(_):
        own = app.test_client()
        own.post('/api/login', headers=H, json={'password': 'test-password'})
        return own.post(f'/api/locations/{box["id"]}/archive', headers=H, json=data)
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(archive, range(2)))
    assert [r.status_code for r in responses] == [200, 200]
    assert responses[0].json == responses[1].json
    assert sum(r.headers.get('X-Inventory-Replayed') == 'true' for r in responses) == 1
    assert len(client.get(f'/api/locations/{box["id"]}/history').json) == 1


@pytest.mark.parametrize('loc_id,code', [(UNLOCATED, 'UNLOCATED'), (CARRY, 'CARRY')])
def test_system_identity_survives_rename_and_protects_code_archive(client, loc_id, code):
    system = next(l for l in client.get('/api/locations').json if l['id'] == loc_id)
    assert system['is_system'] == 1
    assert system['system_type'] == code.lower()
    assert change(client, system, code='EDITED').json['code'] == 'system_location'
    assert change(client, system, 'post', '/archive', archived=True).json['code'] == 'system_location'
    renamed = change(client, system, name='自定义名称').json
    assert change(client, renamed, 'delete').json['code'] == 'system_location'


def test_delete_retry_restore_and_history_survive_restart(app, client):
    box = create(client)
    body = dict(version=1, operation_id=uid(), reason='删除测试位置')
    url = f'/api/locations/{box["id"]}'
    deleted = client.delete(url, headers=H, json=body)
    assert deleted.status_code == 200
    assert deleted.json['deleted'] is True
    assert {l['id'] for l in client.get('/api/locations').json} == {CARRY, UNLOCATED}
    assert client.get(url + '/qr').status_code == 404
    assert client.post('/api/locations', headers=H, json=box).status_code == 409
    restarted = create_app(app.config['DATA_DIR'], password='test-password', testing=True).test_client()
    restarted.post('/api/login', headers=H, json={'password': 'test-password'})
    replayed = restarted.delete(url, headers=H, json=body)
    assert replayed.json == deleted.json
    assert replayed.headers['X-Inventory-Replayed'] == 'true'
    assert restarted.delete(url, headers=H, json={**body, 'reason': '不同请求'}).status_code == 409
    restore = dict(version=2, operation_id=uid(), reason='撤销删除', history_id=deleted.json['history_id'])
    restored = restarted.post(url + '/revert', headers=H, json=restore)
    assert restored.status_code == 200
    assert restored.json['version'] == 3
    assert restored.json['id'] == box['id']
    assert restored.json['created_at'] == box['created_at']
    assert restarted.post(url + '/revert', headers=H, json=restore).json == restored.json
    # Stale deletion must not delete the restored incarnation; identical retry returns old receipt.
    assert restarted.delete(url, headers=H, json={**body, 'operation_id': uid()}).status_code == 409
    assert restarted.delete(url, headers=H, json=body).json == deleted.json
    assert restarted.get(url + '/qr').status_code == 200
    assert len(restarted.get(url + '/history').json) == 2


def test_undo_rechecks_unique_codes_missing_parents_and_cycles(app, client):
    root = create(client)
    child = create(client, 'CHILD', root['id'])
    moved = change(client, child, parent_id=None).json
    root = change(client, root, parent_id=child['id']).json
    assert change(client, moved, 'post', '/revert', history_id=moved['history_id']).json['code'] == 'location_cycle'
    # A separate tree has no referring history, so its leaf can be deleted/restored.
    root = create(client, 'RESTORE-ROOT')
    child = create(client, 'RESTORE-CHILD', root['id'])
    deleted = change(client, child, 'delete').json
    duplicate = create(client, 'RESTORE-CHILD')
    assert change(client, deleted, 'post', '/revert', history_id=deleted['history_id']).json['code'] == 'location_code_conflict'
    change(client, duplicate, 'delete')
    restored = change(client, deleted, 'post', '/revert', history_id=deleted['history_id']).json
    deleted = change(client, restored, 'delete').json
    # Legacy databases may already have missing historical parents; restoration still checks.
    with app.app_context(), app.db() as conn:
        conn.execute('DELETE FROM locations WHERE id=?', (root['id'],))
    assert change(client, deleted, 'post', '/revert', history_id=deleted['history_id']).json['code'] == 'location_parent_missing'


def test_undo_edit_and_archive_and_wrong_location_history(client):
    box, other = create(client), create(client, 'OTHER')
    edited = change(client, box, name='改名').json
    restored = change(client, edited, 'post', '/revert', history_id=edited['history_id']).json
    assert restored['name'] == box['name']
    archived = change(client, restored, 'post', '/archive', archived=True).json
    reverted = change(client, archived, 'post', '/revert', history_id=archived['history_id']).json
    assert reverted['archived'] == 0
    assert change(client, other, 'post', '/revert', history_id=archived['history_id']).status_code == 404


def test_concurrent_cycle_edits_are_serialized(app, client):
    first, second = create(client), create(client, 'SECOND')
    def edit(pair):
        own = app.test_client()
        own.post('/api/login', headers=H, json={'password': 'test-password'})
        source, target = pair
        return change(own, source, parent_id=target['id']).status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(edit, [(first, second), (second, first)])) == [200, 409]


def test_migrates_old_schema_and_keeps_system_identity(tmp_path):
    from inventory.db import migrate
    from test_migrations import assert_rejected_unchanged, assert_baseline
    data = tmp_path / 'legacy'
    data.mkdir()
    loc_id = CARRY
    with sqlite3.connect(data / 'inventory.sqlite3') as conn:
        conn.execute('CREATE TABLE locations(id TEXT PRIMARY KEY, code TEXT UNIQUE NOT NULL, name TEXT NOT NULL, parent_id TEXT REFERENCES locations(id), created_at TEXT NOT NULL)')
        conn.execute('INSERT INTO locations VALUES(?,?,?,?,?)', (loc_id, 'CARRY', '随身 / 在用', None, 'old'))
    assert_rejected_unchanged(data)
    migrate(data / 'inventory.sqlite3', legacy=True)
    assert_baseline(data / 'inventory.sqlite3')
    app = create_app(data, password='test-password', testing=True)
    with app.app_context():
        row = dict(app.db().execute('SELECT * FROM locations WHERE id=?', (loc_id,)).fetchone())
        assert (row['version'], row['archived'], row['is_system'], row['created_at']) == (1, 0, 1, 'old')


def test_history_blocks_deleting_old_location_and_move_can_be_reverted(client):
    source, target = create(client), create(client, 'TARGET')
    item = client.post('/api/items', headers=H, json=payload(client, source['id'])).json
    moved = client.put(f'/api/items/{item["id"]}', headers=H, json={**item, 'location_id': target['id'],
                       'operation_id': uid(), 'reason': '移动'}).json
    blocked = change(client, source, 'delete')
    assert blocked.status_code == 409
    assert blocked.json['counts'] == dict(items=0, children=0, batches=0, history=2, location_history=0)
    assert blocked.json['reasons'] == [dict(kind='history', count=2)]
    assert '归档' in blocked.json['error']
    history = client.get(f'/api/items/{item["id"]}/history').json
    restored = client.post(f'/api/items/{item["id"]}/revert', headers=H, json=dict(
        version=moved['version'], operation_id=uid(), history_id=history[0]['id'], reason='[agent] ' + '因' * 242))
    assert restored.status_code == 200
    assert restored.json['location_id'] == source['id']
    assert len(client.get(f'/api/items/{item["id"]}/history').json[0]['reason']) == 250


@pytest.mark.parametrize('start_as_child', [True, False])
def test_location_history_protects_old_parent_and_child_move_can_be_reverted(client, start_as_child):
    parent = create(client, 'PARENT')
    child = create(client, 'CHILD', parent['id'] if start_as_child else None)
    if not start_as_child:
        child = change(client, child, parent_id=parent['id']).json
    moved = change(client, child, parent_id=None).json
    blocked = change(client, parent, 'delete')
    assert blocked.status_code == 409
    count = 1 if start_as_child else 2
    assert blocked.json['counts'] == dict(items=0, children=0, batches=0, history=0, location_history=count)
    assert blocked.json['reasons'] == [dict(kind='location_history', count=count)]
    assert '归档' in blocked.json['error']
    restored = change(client, moved, 'post', '/revert', history_id=moved['history_id'])
    assert restored.status_code == 200
    assert restored.json['parent_id'] == parent['id']
    # Deleting the child itself preserves its history and still protects the historical parent.
    assert change(client, restored.json, 'delete').status_code == 200
    blocked = change(client, parent, 'delete')
    assert blocked.json['counts']['children'] == 0
    assert blocked.json['counts']['location_history'] == count + 2


def test_system_ids_cannot_be_claimed_through_create(app, client):
    # One membership check covers both ids; the identity test above keeps both.
    loc_id = CARRY
    existing = next(l for l in client.get('/api/locations').json if l['id'] == loc_id)
    assert client.post('/api/locations', headers=H, json=existing).status_code == 400
    # Even when a legacy database is missing the built-in row, the public API cannot claim it.
    with app.app_context(), app.db() as conn:
        conn.execute('DELETE FROM locations WHERE id=?', (loc_id,))
    response = client.post('/api/locations', headers=H, json=dict(id=loc_id, code='CUSTOM', name='自建位置'))
    assert response.status_code == 400
    assert '系统位置编号' in response.json['error']
    assert loc_id not in {l['id'] for l in client.get('/api/locations').json}


def test_startup_unarchives_system_locations_once_with_version_and_history(app, client):
    with app.app_context(), app.db() as conn:
        conn.execute('UPDATE locations SET archived=1,version=7,name=? WHERE id IN (?,?)',
                     ('保留自定义名称', CARRY, UNLOCATED))
    restarted = create_app(app.config['DATA_DIR'], password='test-password', testing=True)
    with restarted.app_context():
        rows = [dict(r) for r in restarted.db().execute('SELECT * FROM locations ORDER BY id')]
        history = [dict(r) for r in restarted.db().execute('SELECT * FROM location_history ORDER BY id')]
        assert {r['id'] for r in rows} == {CARRY, UNLOCATED}
        assert all((r['version'], r['archived'], r['name']) == (8, 0, '保留自定义名称') for r in rows)
        assert len(history) == 2
        for entry in history:
            before, after = json.loads(entry['before_json']), json.loads(entry['after_json'])
            assert (before['archived'], before['version'], after['archived'], after['version']) == (1, 7, 0, 8)
            assert entry['version'] == after['version']
            assert entry['reason'] == '启动时恢复系统位置可用状态'
    again = create_app(app.config['DATA_DIR'], password='test-password', testing=True)
    with again.app_context():
        assert [dict(r) for r in again.db().execute('SELECT * FROM locations ORDER BY id')] == rows
        assert [dict(r) for r in again.db().execute('SELECT * FROM location_history ORDER BY id')] == history


def test_name_code_and_old_history_flags_do_not_create_system_identity(app, client):
    box = create(client)
    edited = change(client, box, name='随身 / 在用', code='ORDINARY').json
    assert edited['is_system'] == 0 and edited['system_type'] is None
    client.patch(f'/api/locations/{box["id"]}', headers=H, json=dict(name='未定位'))
    edited = next(l for l in client.get('/api/locations').json if l['id'] == box['id'])
    history = client.get(f'/api/locations/{box["id"]}/history').json[0]
    before = json.loads(history['before_json'])
    before.update(is_system=1, system_type='carry')  # An old heuristic snapshot is not authority.
    with app.app_context(), app.db() as conn:
        conn.execute('UPDATE location_history SET before_json=? WHERE id=?', (json.dumps(before), history['id']))
    restored = change(client, edited, 'post', '/revert', history_id=history['id']).json
    assert restored['is_system'] == 0 and restored['system_type'] is None
    assert change(client, restored, 'delete').status_code == 200


def test_existing_ordinary_system_code_is_not_merged_or_promoted(tmp_path, caplog):
    code = 'UNLOCATED'  # Both system rows are created by the same loop.
    from inventory.db import migrate
    from test_migrations import assert_rejected_unchanged, assert_baseline
    data = tmp_path / 'legacy'
    data.mkdir()
    loc_id = uid()
    with sqlite3.connect(data / 'inventory.sqlite3') as conn:
        conn.execute('CREATE TABLE locations(id TEXT PRIMARY KEY, code TEXT UNIQUE NOT NULL, name TEXT NOT NULL, parent_id TEXT REFERENCES locations(id), created_at TEXT NOT NULL)')
        conn.execute('INSERT INTO locations VALUES(?,?,?,?,?)', (loc_id, code, '旧位置', None, 'old'))
    assert_rejected_unchanged(data)
    migrate(data / 'inventory.sqlite3', legacy=True)
    assert_baseline(data / 'inventory.sqlite3')
    app = create_app(data, password='test-password', testing=True)
    with app.app_context():
        row = dict(app.db().execute('SELECT * FROM locations WHERE id=?', (loc_id,)).fetchone())
        assert row['code'] == code and row['name'] == '旧位置'
        assert row['is_system'] == 0 and row['system_type'] is None
    assert f'{code} 已被普通位置占用' in caplog.text


def test_long_revert_reason_is_truncated_with_suffix(client):
    box = create(client)
    edited = change(client, box, name='编辑').json
    response = client.post(f'/api/locations/{box["id"]}/revert', headers=H, json=dict(
        version=edited['version'], operation_id=uid(), history_id=edited['history_id'], reason='因' * 250))
    assert response.status_code == 200
    history = client.get(f'/api/locations/{box["id"]}/history').json[0]
    assert len(history['reason']) == 250
    assert history['reason'].endswith(f'(revert #{edited["history_id"]})')


def test_item_location_rechecked_after_validation_before_write(app, client, monkeypatch):
    import app as app_module
    real_transaction = app_module.transaction_item
    box = create(client)
    def raced_transaction(conn, data, fields, *args, **kwargs):
        with conn:
            conn.execute('DELETE FROM locations WHERE id=?', (box['id'],))
        return real_transaction(conn, data, fields, *args, **kwargs)
    monkeypatch.setattr(app_module, 'transaction_item', raced_transaction)
    response = client.post('/api/items', headers=H, json=payload(client, box['id']))
    assert response.status_code == 400
    assert response.json['code'] == 'location_missing'
    assert client.get('/api/items').json == []


def test_create_child_validates_parent_under_write_lock(app, client):
    parent = create(client)
    statements = []
    with app.app_context():
        app.db().set_trace_callback(statements.append)
        child = create(client, 'CHILD', parent['id'])
    begin = next(i for i, sql in enumerate(statements) if sql == 'BEGIN IMMEDIATE')
    check = next(i for i, sql in enumerate(statements) if sql.startswith('SELECT 1 FROM locations WHERE id='))
    assert begin < check
    assert child['parent_id'] == parent['id']
