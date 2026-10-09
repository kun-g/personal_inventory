"""Location lifecycle tests use only temporary SQLite data and synthetic photos."""
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from app import create_app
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
    assert blocked.json['counts'] == dict(items=1, children=1, batches=1)
    assert len(blocked.json['reasons']) == 3
    archived = change(client, box, 'post', '/archive', archived=True).json
    assert archived['archived'] == 1
    assert client.get('/api/items').json[0]['location_id'] == box['id']
    assert client.get(f'/api/batches/{batch["id"]}').status_code == 200
    assert client.get(f'/api/locations/{box["id"]}/qr').status_code == 200
    assert change(client, archived, 'delete').json['counts'] == dict(items=1, children=1, batches=1)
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
    assert change(client, draft_box, 'delete').json['counts'] == dict(items=0, children=0, batches=1)


def test_feedback_snapshot_reference_prevents_delete(app, client):
    box, previous = create(client), create(client, 'PREVIOUS')
    batch = client.post('/api/batches', headers=H, json=dict(id=uid(), photos=[photo(client)[0]],
                                                          location_id=box['id'])).json
    with app.app_context(), app.db() as conn:
        conn.execute('''INSERT INTO batch_feedback VALUES(?,?,?,?,?,?,?,?,?,?)''',
                     (uid(), batch['id'], '[]', '整理', 'ready',
                      json.dumps([dict(location_id=previous['id'])]), '[]', None, 'now', 'now'))
    assert change(client, previous, 'delete').json['counts'] == dict(items=0, children=0, batches=1)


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
    assert client.get('/api/locations').json == []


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


@pytest.mark.parametrize('code', ['UNLOCATED', 'CARRY'])
def test_system_identity_survives_rename_and_code_change(client, code):
    system = create(client, code)
    assert system['is_system'] == 1
    renamed = change(client, system, code='EDITED', name='自定义名称').json
    assert change(client, renamed, 'delete').json['code'] == 'system_location'


def test_delete_retry_restore_and_history_survive_restart(app, client):
    box = create(client)
    body = dict(version=1, operation_id=uid(), reason='删除测试位置')
    url = f'/api/locations/{box["id"]}'
    deleted = client.delete(url, headers=H, json=body)
    assert deleted.status_code == 200
    assert deleted.json['deleted'] is True
    assert client.get('/api/locations').json == []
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


def test_undo_rechecks_unique_codes_missing_parents_and_cycles(client):
    root = create(client)
    child = create(client, 'CHILD', root['id'])
    moved = change(client, child, parent_id=None).json
    root = change(client, root, parent_id=child['id']).json
    assert change(client, moved, 'post', '/revert', history_id=moved['history_id']).json['code'] == 'location_cycle'
    root = change(client, root, parent_id=None).json
    deleted = change(client, moved, 'delete').json
    duplicate = create(client, 'CHILD')
    assert change(client, deleted, 'post', '/revert', history_id=deleted['history_id']).json['code'] == 'location_code_conflict'
    change(client, duplicate, 'delete')
    restored = change(client, deleted, 'post', '/revert', history_id=deleted['history_id']).json
    child = change(client, restored, parent_id=root['id']).json
    deleted = change(client, child, 'delete').json
    assert change(client, root, 'delete').status_code == 200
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
    data = tmp_path / 'legacy'
    data.mkdir()
    loc_id = uid()
    with sqlite3.connect(data / 'inventory.sqlite3') as conn:
        conn.execute('CREATE TABLE locations(id TEXT PRIMARY KEY, code TEXT UNIQUE NOT NULL, name TEXT NOT NULL, parent_id TEXT REFERENCES locations(id), created_at TEXT NOT NULL)')
        conn.execute('INSERT INTO locations VALUES(?,?,?,?,?)', (loc_id, 'CARRY', '随身 / 在用', None, 'old'))
    app = create_app(data, password='test-password', testing=True)
    with app.app_context():
        row = dict(app.db().execute('SELECT * FROM locations').fetchone())
        assert (row['version'], row['archived'], row['is_system'], row['created_at']) == (1, 0, 1, 'old')
