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
    changed = dict(body, lines=[{**body['lines'][0], 'note': '另一句'}])
    conflict = client.post(f'/api/locations/{box["id"]}/audits', headers=H, json=changed)
    assert conflict.status_code == 409 and '已用于其他内容' in conflict.json['error']
    current = client.get('/api/items').json[0]
    assert (current['version'], current['condition'], current['notes'], current['location_id']) == (
        item['version'], item['condition'], item['notes'], box['id'])
    assert client.get(f'/api/items/{item["id"]}/history').json == before
    view = plan(client, box['id'])
    assert view['due_reason'] == 'scheduled' and view['due'] is False
    assert view['interval_days'] == 90
    finding = view['open_findings'][0]
    assert finding['kind'] == 'missing' and finding['item_id'] == item['id']
    assert finding['note'] == '格子里没看到' and finding['audit_id'] == body['operation_id']
    assert finding['current_location_id'] == box['id'] and finding['still_here'] is True
    assert finding['needs_confirmation'] is False and finding['age_days'] == 0
    assert finding['confirmation_hint'] is None and finding['condition'] == item['condition']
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
    recorded = audit(client, box['id'], [line(item)])[0]
    assert recorded.status_code == 201, recorded.json
    assert recorded.json['interval_days'] == 90
    assert recorded.json['warnings'][0]['code'] == 'location_archived'
    assert plan(client, box['id'])['warnings'][0]['code'] == 'location_archived'
    old = (datetime.now(timezone.utc) - timedelta(days=91)).isoformat()
    with app.app_context():
        app.db().execute('UPDATE location_audits SET completed_at=? WHERE id=?', (old, recorded.json['id']))
        app.db().commit()
    view = plan(client, box['id'])
    assert view['due'] is True and view['due_reason'] == 'overdue' and view['interval_days'] == 90
    started = datetime.fromisoformat(old)
    assert datetime.fromisoformat(view['next_due_at']) - started == timedelta(days=90)


def findings(client):
    response = client.get('/api/audits/findings')
    assert response.status_code == 200, response.json
    return response.json


def due_locations(client):
    response = client.get('/api/audits/due')
    assert response.status_code == 200, response.json
    return response.json


def place_found(client, finding_id, location_id, **extra):
    body = dict(operation_id=extra.pop('operation_id', None) or uid(), reason='在抽屉里找到了',
                location_id=location_id, **extra)
    return client.post(f'/api/audits/findings/{finding_id}/place', headers=H, json=body), body


def test_frequent_moves_shorten_the_cycle_and_drop_out_of_the_window(app, client):
    box = place(client, 'HOT')
    other = place(client, 'COLD')
    item = add_item(client, box['id'])
    current = item
    for target in (other['id'], box['id'], other['id']):
        current = save(client, current, location_id=target)
    quiet = audit(client, box['id'], [])[0]
    assert quiet.status_code == 201, quiet.json
    assert quiet.json['interval_days'] == 90 and quiet.json['change_count'] == 4
    assert plan(client, box['id'])['interval_days'] == 90
    current = save(client, current, location_id=box['id'])
    view = plan(client, box['id'])
    assert view['change_count'] == 5 and view['interval_days'] == 30
    assert view['due'] is False and view['due_reason'] == 'scheduled'
    started = datetime.fromisoformat(view['last_audit']['completed_at'])
    assert datetime.fromisoformat(view['next_due_at']) - started == timedelta(days=30)
    recorded = audit(client, box['id'], [line(current)])[0]
    assert recorded.status_code == 201, recorded.json
    assert recorded.json['interval_days'] == 30 and recorded.json['change_count'] == 5
    aged = (datetime.now(timezone.utc) - timedelta(days=31)).isoformat()
    with app.app_context():
        app.db().execute('UPDATE location_audits SET completed_at=? WHERE location_id=?', (aged, box['id']))
        app.db().commit()
    overdue = plan(client, box['id'])
    assert overdue['due'] is True and overdue['due_reason'] == 'overdue' and overdue['interval_days'] == 30
    listed = due_locations(client)
    hot = next(row for row in listed['locations'] if row['location_id'] == box['id'])
    assert hot['interval_days'] == 30 and hot['due_reason'] == 'overdue'
    assert listed['rule']['frequent_threshold'] == 5 and listed['rule']['default_days'] == 90
    cutoff = (datetime.now(timezone.utc) - timedelta(days=31)).isoformat()
    with app.app_context():
        app.db().execute('UPDATE history SET created_at=?', (cutoff,))
        app.db().commit()
    cooled = plan(client, box['id'])
    assert cooled['change_count'] == 0 and cooled['interval_days'] == 90 and cooled['due'] is False


def test_due_list_excludes_system_locations_and_fresh_audits(client):
    box = place(client, 'DUE')
    fresh = place(client, 'FRESH')
    add_item(client, box['id'])
    kept = add_item(client, fresh['id'])
    done = audit(client, fresh['id'], [line(kept)])[0]
    assert done.status_code == 201, done.json
    listed = due_locations(client)
    ids = {row['location_id'] for row in listed['locations']}
    assert box['id'] in ids and fresh['id'] not in ids
    assert UNLOCATED not in ids and CARRY not in ids
    row = next(item for item in listed['locations'] if item['location_id'] == box['id'])
    assert row['due_reason'] == 'never' and row['interval_days'] == 90 and row['resident_count'] == 1
    blocked = audit(client, CARRY, [line(kept)])[0]
    assert blocked.status_code == 400 and blocked.json['code'] == 'audit_not_auditable'


def test_missing_list_place_prompt_and_replay(app, client):
    home = place(client, 'HOME')
    shelf = place(client, 'SHELF')
    item = add_item(client, home['id'])
    other = add_item(client, home['id'])
    recorded = audit(client, home['id'], [line(item, 'missing', '没看到'), line(other)])[0]
    assert recorded.status_code == 201, recorded.json
    found = findings(client)['findings']
    assert len(found) == 1 and found[0]['item_id'] == item['id']
    assert found[0]['location_id'] == home['id'] and found[0]['needs_confirmation'] is False
    finding_id = found[0]['id']
    original = next(row for row in client.get('/api/items').json if row['id'] == item['id'])
    recent = (datetime.now(timezone.utc) - timedelta(days=179)).isoformat()
    older = (datetime.now(timezone.utc) - timedelta(days=181)).isoformat()
    with app.app_context():
        app.db().execute('UPDATE location_audit_lines SET created_at=? WHERE id=?', (recent, finding_id))
        app.db().commit()
    assert findings(client)['findings'][0]['needs_confirmation'] is False
    with app.app_context():
        app.db().execute('UPDATE location_audit_lines SET created_at=? WHERE id=?', (older, finding_id))
        app.db().commit()
    prompted = findings(client)['findings'][0]
    assert prompted['needs_confirmation'] is True and '180' in prompted['confirmation_hint']
    current = next(row for row in client.get('/api/items').json if row['id'] == item['id'])
    assert (current['condition'], current['version'], current['location_id']) == (
        original['condition'], original['version'], home['id'])
    rejected = place_found(client, finding_id, UNLOCATED)[0]
    assert rejected.status_code == 400 and rejected.json['code'] == 'audit_not_auditable'
    assert findings(client)['findings'][0]['id'] == finding_id
    moved, body = place_found(client, finding_id, shelf['id'])
    assert moved.status_code == 201, moved.json
    assert moved.json['moved'] is True and moved.json['location_id'] == shelf['id']
    assert finding_id in moved.json['closed_finding_ids']
    replay = client.post(f'/api/audits/findings/{finding_id}/place', headers=H, json=body)
    assert replay.status_code == 200 and replay.headers.get('X-Inventory-Replayed') == 'true'
    assert replay.json == moved.json
    stored = next(row for row in client.get('/api/items').json if row['id'] == item['id'])
    assert stored['location_id'] == shelf['id'] and stored['version'] == original['version'] + 1
    assert stored['condition'] == original['condition']
    assert findings(client)['findings'] == []
    assert plan(client, home['id'])['open_findings'] == []
    assert plan(client, shelf['id'])['expected'][0]['item_id'] == item['id']
    closed = place_found(client, finding_id, home['id'])[0]
    assert closed.status_code == 409 and closed.json['code'] == 'audit_finding_closed'
    conflict = place_found(client, finding_id, home['id'], operation_id=body['operation_id'])[0]
    assert conflict.status_code == 409 and '已用于其他内容' in conflict.json['error']


def test_place_where_it_already_is_does_not_write_item_history(client):
    box = place(client)
    item = add_item(client, box['id'])
    recorded = audit(client, box['id'], [line(item, 'missing')])[0]
    assert recorded.status_code == 201, recorded.json
    finding_id = findings(client)['findings'][0]['id']
    history = client.get(f'/api/items/{item["id"]}/history').json
    placed = place_found(client, finding_id, box['id'])[0]
    assert placed.status_code == 201, placed.json
    assert placed.json['moved'] is False and placed.json['version'] == item['version']
    current = next(row for row in client.get('/api/items').json if row['id'] == item['id'])
    assert current['version'] == item['version'] and current['location_id'] == box['id']
    assert client.get(f'/api/items/{item["id"]}/history').json == history
    assert findings(client)['findings'] == []


def test_place_closes_every_open_missing_line_and_refuses_a_disposed_item(client):
    box = place(client, 'BOX')
    shelf = place(client, 'NEXT')
    item = add_item(client, box['id'])
    kept = add_item(client, box['id'])
    first = audit(client, box['id'], [line(item, 'missing'), line(kept)])[0]
    assert first.status_code == 201, first.json
    second = audit(client, box['id'], [line(item, 'missing'), line(kept)])[0]
    assert second.status_code == 201, second.json
    rows = findings(client)['findings']
    assert len(rows) == 2 and {row['item_id'] for row in rows} == {item['id']}
    disposed = save(client, item, condition='disposed')
    refused = place_found(client, rows[0]['id'], shelf['id'])[0]
    assert refused.status_code == 409 and refused.json['code'] == 'audit_place_conflict'
    assert len(findings(client)['findings']) == 2
    still = next(row for row in client.get('/api/items').json if row['id'] == item['id'])
    assert still['condition'] == 'disposed' and still['location_id'] == box['id']
    restored = save(client, disposed, condition='untested')
    placed = place_found(client, rows[0]['id'], shelf['id'])[0]
    assert placed.status_code == 201, placed.json
    assert set(placed.json['closed_finding_ids']) == {row['id'] for row in rows}
    assert findings(client)['findings'] == []
    moved = next(row for row in client.get('/api/items').json if row['id'] == item['id'])
    assert moved['location_id'] == shelf['id'] and moved['condition'] == restored['condition']


def test_same_operation_different_body_conflicts_on_the_message(client):
    box = place(client)
    item = add_item(client, box['id'])
    _, body = audit(client, box['id'], [line(item)])
    other = dict(body, reason='另一次说明')
    conflict = client.post(f'/api/locations/{box["id"]}/audits', headers=H, json=other)
    assert conflict.status_code == 409 and '已用于其他内容' in conflict.json['error']
