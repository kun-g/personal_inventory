"""Location audits use a temporary database. Missing items stay; extras need a photo to become items."""
from datetime import datetime, timedelta, timezone

from locations import CARRY, UNLOCATED
from test_app import H, app, client, payload, photo, uid


def place(client, code='BOX', parent=None):
    response = client.post('/api/locations', headers=H, json=dict(id=uid(), code=code, name=code, parent_id=parent))
    assert response.status_code == 201, response.json
    return response.json


def add_item(client, location_id, **extra):
    response = client.post('/api/items', headers=H, json=payload(client, location_id) | extra)
    assert response.status_code == 201, response.json
    return response.json


def plan(client, location_id):
    response = client.get(f'/api/locations/{location_id}/audit')
    assert response.status_code == 200, response.json
    return response.json


def audit(client, location_id, lines, extras=None, operation_id=None, **extra):
    body = dict(operation_id=operation_id or uid(), reason='巡检这个格子', lines=lines, extras=extras or [], **extra)
    return client.post(f'/api/locations/{location_id}/audits', headers=H, json=body), body


def line(item, result='present', note=''):
    return {'item_id': item['id'], 'result': result, 'note': note}


def save(client, item, **changes):
    body = {key: item[key] for key in (
        'name', 'location_id', 'quantity', 'precision', 'unit', 'category', 'model',
        'condition', 'identity', 'notes', 'photos')}
    body.update(id=item['id'], version=item['version'], operation_id=uid(), reason='测试中改一条', **changes)
    response = client.put(f'/api/items/{item["id"]}', headers=H, json=body)
    assert response.status_code == 200, response.json
    return response.json


def test_plan_is_one_location_and_system_places_are_not_auditable(client):
    parent = place(client, 'CAB')
    child = place(client, 'DRAWER', parent['id'])
    kept = add_item(client, parent['id'])
    add_item(client, parent['id'], condition='disposed')
    add_item(client, parent['id'], condition='incoming')
    add_item(client, child['id'])
    view = plan(client, parent['id'])
    assert view['auditable'] is True and view['scope'] == 'direct'
    assert view['qr_query'] == 'location=' + parent['id']
    assert view['due_reason'] == 'never' and view['due'] is True and view['last_audit'] is None
    assert [row['item_id'] for row in view['expected']] == [kept['id']]
    assert view['expected'][0]['photo_count'] == 1
    assert view['resident_count'] == 1
    assert view['children'] == [{'id': child['id'], 'name': 'DRAWER', 'code': 'DRAWER',
                                 'archived': False, 'auditable_count': 1}]
    assert client.get(f'/api/locations/{uid()}/audit').status_code == 404
    for loc_id, phrase in ((UNLOCATED, '未定位'), (CARRY, '随身')):
        blocked = plan(client, loc_id)
        assert blocked['auditable'] is False and blocked['expected'] == []
        assert phrase in blocked['blocked_reason'] and blocked['due_reason'] == 'not_auditable'
        rejected = audit(client, loc_id, [])[0]
        assert rejected.status_code == 400 and rejected.json['code'] == 'audit_not_auditable'


def test_missing_is_a_finding_and_present_does_not_touch_the_item(client):
    box = place(client)
    item = add_item(client, box['id'])
    before = client.get(f'/api/items/{item["id"]}/history').json
    recorded, body = audit(client, box['id'], [line(item, 'missing', '格子里没看到')])
    assert recorded.status_code == 201, recorded.json
    assert recorded.headers.get('X-Inventory-Replayed') != 'true'
    again = client.post(f'/api/locations/{box["id"]}/audits', headers=H, json=body)
    assert again.status_code == 200 and again.headers.get('X-Inventory-Replayed') == 'true'
    assert again.json == recorded.json
    changed = dict(body, interval_days=180)
    conflict = client.post(f'/api/locations/{box["id"]}/audits', headers=H, json=changed)
    assert conflict.status_code == 409 and '已用于其他内容' in conflict.json['error']
    current = client.get('/api/items').json[0]
    assert (current['version'], current['condition'], current['notes'], current['location_id']) == (
        item['version'], item['condition'], item['notes'], box['id'])
    assert client.get(f'/api/items/{item["id"]}/history').json == before
    view = plan(client, box['id'])
    assert view['due_reason'] == 'scheduled' and view['due'] is False
    assert view['open_findings'] == [{'kind': 'missing', 'item_id': item['id'], 'name': item['name'],
                                      'note': '格子里没看到', 'audit_id': body['operation_id'],
                                      'current_location_id': box['id'], 'still_here': True}]
    assert view['expected'][0]['open_missing'] is True
    assert view['last_audit']['counts'] == {'present': 0, 'missing': 1, 'extra_created': 0, 'extra_pending': 0}


def test_stale_checklist_duplicate_and_bad_interval_write_nothing(app, client):
    box = place(client)
    first, second = add_item(client, box['id']), add_item(client, box['id'])
    missing = audit(client, box['id'], [line(first)])[0]
    assert missing.status_code == 409 and missing.json['code'] == 'audit_stale'
    assert set(missing.json['expected']) == {first['id'], second['id']}
    duplicate = audit(client, box['id'], [line(first), line(first), line(second)])[0]
    assert duplicate.status_code == 400 and duplicate.json['code'] == 'audit_invalid'
    interval = audit(client, box['id'], [line(first), line(second)], interval_days=True)[0]
    assert interval.status_code == 400 and interval.json['code'] == 'audit_invalid'
    assert plan(client, box['id'])['last_audit'] is None
    with app.app_context():
        assert app.db().execute('SELECT COUNT(*) FROM location_audits').fetchone()[0] == 0
        assert app.db().execute('SELECT COUNT(*) FROM items').fetchone()[0] == 2


def test_extra_without_photo_waits_and_photo_failure_does_not_stick(app, client):
    box = place(client)
    item = add_item(client, box['id'])
    recorded, body = audit(client, box['id'], [line(item)], [{'name': '备用胶带', 'note': '抽屉角落'}])
    assert recorded.status_code == 201, recorded.json
    extra = recorded.json['extras'][0]
    assert extra['intake'] == 'pending_photo' and extra['item_id'] is None
    assert len(client.get('/api/items').json) == 1
    observation = extra['observation_id']
    failed = audit(client, box['id'], [line(item)],
                   [{'observation_id': observation, 'photos': ['not-a-photo']}])[0]
    assert failed.status_code == 400
    assert len(client.get('/api/items').json) == 1
    assert plan(client, box['id'])['open_findings'][0]['observation_id'] == observation
    photo_id = photo(client)[0]
    created = audit(client, box['id'], [line(item)],
                    [{'observation_id': observation, 'photos': [photo_id]}])[0]
    assert created.status_code == 201, created.json
    assert created.json['extras'][0]['intake'] == 'created'
    new_id = created.json['extras'][0]['item_id']
    stored = next(row for row in client.get('/api/items').json if row['id'] == new_id)
    assert stored['location_id'] == box['id'] and stored['identity'] == 'pending'
    assert stored['precision'] == 'unknown' and stored['quantity'] is None
    assert stored['photos'] == [photo_id] and stored['name'] == '备用胶带'
    assert stored['condition'] == 'untested'
    assert client.get(f'/api/items/{new_id}/recognition').json is None
    assert plan(client, box['id'])['open_findings'] == []
    with app.app_context():
        assert app.db().execute("SELECT COUNT(*) FROM location_audits WHERE status='completed'").fetchone()[0] == 2


def test_next_present_closes_missing_and_revert_reopens_it(app, client):
    box = place(client, 'SHELF')
    other = place(client, 'OTHER')
    item = add_item(client, box['id'])
    first, first_body = audit(client, box['id'], [line(item, 'missing')])
    assert first.status_code == 201
    moved = save(client, item, location_id=other['id'])
    cleared, _ = audit(client, box['id'], [])
    assert cleared.status_code == 201, cleared.json
    assert cleared.json['stale_finding_ids']
    assert plan(client, box['id'])['open_findings'] == []
    assert plan(client, other['id'])['expected'][0]['item_id'] == item['id']
    # Put it back and mark it missing again, then confirm it on the following visit.
    item = save(client, moved, location_id=box['id'])
    second = audit(client, box['id'], [line(item, 'missing', '又没看到')])[0]
    assert second.status_code == 201, second.json
    photo_id = photo(client)[0]
    third = audit(client, box['id'], [line(item, 'present')],
                  [{'name': '多出来的线', 'photos': [photo_id]}])[0]
    assert third.status_code == 201, third.json
    assert plan(client, box['id'])['open_findings'] == []
    created_id = third.json['extras'][0]['item_id']
    too_early = client.post(f'/api/locations/{box["id"]}/audits/{second.json["id"]}/revert', headers=H,
                            json=dict(operation_id=uid(), reason='撤销早了'))
    assert too_early.status_code == 409 and too_early.json['code'] == 'audit_not_latest'
    edited = save(client, next(row for row in client.get('/api/items').json if row['id'] == created_id), notes='改过')
    blocked = client.post(f'/api/locations/{box["id"]}/audits/{third.json["id"]}/revert', headers=H,
                          json=dict(operation_id=uid(), reason='想撤销'))
    assert blocked.status_code == 409 and blocked.json['code'] == 'audit_revert_conflict'
    save(client, edited, notes='')
    # The edit bumped the version, so revert stays refused and the item is unchanged.
    still = client.post(f'/api/locations/{box["id"]}/audits/{third.json["id"]}/revert', headers=H,
                        json=dict(operation_id=uid(), reason='再试一次'))
    assert still.status_code == 409
    fresh = audit(client, box['id'], [line(item, 'present'), line(
        next(row for row in client.get('/api/items').json if row['id'] == created_id), 'present')])[0]
    assert fresh.status_code == 201, fresh.json
    # A brand-new extra on the latest audit can still be reverted.
    newer = audit(client, box['id'], [line(item), line(
        next(row for row in client.get('/api/items').json if row['id'] == created_id))],
        [{'name': '另一卷', 'photos': [photo(client)[0]]}])[0]
    assert newer.status_code == 201, newer.json
    undo_body = dict(operation_id=uid(), reason='撤销这次多记的物品')
    undone = client.post(f'/api/locations/{box["id"]}/audits/{newer.json["id"]}/revert', headers=H, json=undo_body)
    assert undone.status_code == 200, undone.json
    replay = client.post(f'/api/locations/{box["id"]}/audits/{newer.json["id"]}/revert', headers=H, json=undo_body)
    assert replay.status_code == 200 and replay.headers.get('X-Inventory-Replayed') == 'true'
    assert replay.json == undone.json
    disposed_id = undone.json['disposed_item_ids'][0]
    disposed = next(row for row in client.get('/api/items').json if row['id'] == disposed_id)
    assert disposed['condition'] == 'disposed'
    assert len(client.get(f'/api/items/{disposed_id}/history').json) == 2
    view = plan(client, box['id'])
    assert view['last_audit']['id'] == fresh.json['id']
    assert all(row['kind'] != 'extra_pending' for row in view['open_findings'])
    assert view['recent'][0]['status'] == 'reverted'
    with app.app_context():
        assert app.db().execute(
            'SELECT COUNT(*) FROM items WHERE id=? AND condition=?', (disposed_id, 'disposed')).fetchone()[0] == 1


def test_archived_location_can_be_audited_and_overdue_is_derived(app, client):
    box = place(client)
    item = add_item(client, box['id'])
    archived = client.post(f'/api/locations/{box["id"]}/archive', headers=H,
                           json=dict(version=box['version'], operation_id=uid(), reason='先归档', archived=True))
    assert archived.status_code == 200, archived.json
    recorded = audit(client, box['id'], [line(item)], interval_days=30)[0]
    assert recorded.status_code == 201, recorded.json
    assert recorded.json['warnings'][0]['code'] == 'location_archived'
    assert plan(client, box['id'])['warnings'][0]['code'] == 'location_archived'
    old = (datetime.now(timezone.utc) - timedelta(days=40)).isoformat()
    with app.app_context():
        app.db().execute('UPDATE location_audits SET completed_at=? WHERE id=?', (old, recorded.json['id']))
        app.db().commit()
    view = plan(client, box['id'])
    assert view['due'] is True and view['due_reason'] == 'overdue'
    started = datetime.fromisoformat(old)
    assert datetime.fromisoformat(view['next_due_at']) - started == timedelta(days=30)


def test_same_operation_different_body_conflicts_on_the_message(client):
    box = place(client)
    item = add_item(client, box['id'])
    _, body = audit(client, box['id'], [line(item)])
    other = dict(body, reason='另一次说明')
    conflict = client.post(f'/api/locations/{box["id"]}/audits', headers=H, json=other)
    assert conflict.status_code == 409 and '已用于其他内容' in conflict.json['error']
