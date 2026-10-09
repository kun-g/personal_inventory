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


def line(item, result='present', note='', usage=None):
    row = {'item_id': item['id'], 'result': result, 'note': note}
    if usage is not None:
        row['usage'] = usage
    return row


def backdate_item(app, item_id, days):
    stamp = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    with app.app_context():
        app.db().execute('UPDATE items SET created_at=? WHERE id=?', (stamp, item_id))
        app.db().commit()


def decide(client, item, location_id, action, operation_id=None):
    body = dict(operation_id=operation_id or uid(), reason='用户确认这一件',
                item_id=item['id'], location_id=location_id, action=action)
    return client.post('/api/audits/idle', headers=H, json=body), body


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
    assert isinstance(moved.json['history_id'], int)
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
    assert 'history_id' not in placed.json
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


def test_usage_is_optional_and_only_a_change_writes_history(client):
    box = place(client)
    kept = add_item(client, box['id'], notes='原备注')
    skipped = add_item(client, box['id'])
    skipped_history = client.get(f'/api/items/{skipped["id"]}/history').json
    recorded, body = audit(client, box['id'], [line(kept, usage='很少'), line(skipped)])
    assert recorded.status_code == 201, recorded.json
    assert recorded.json['idle_candidates'] == []
    changed = next(row for row in recorded.json['lines'] if row['item_id'] == kept['id'])
    assert changed['usage'] == 'rare' and changed['usage_label'] == '很少' and changed['usage_changed'] is True
    untouched = next(row for row in recorded.json['lines'] if row['item_id'] == skipped['id'])
    assert untouched['usage'] is None and untouched['usage_changed'] is False and untouched['history_id'] is None
    current = next(row for row in client.get('/api/items').json if row['id'] == kept['id'])
    assert current['usage_frequency'] == 'rare' and current['version'] == kept['version'] + 1
    assert current['notes'] == '原备注' and current['condition'] == kept['condition']
    history = client.get(f'/api/items/{kept["id"]}/history').json
    assert history[0]['reason'] == '巡检这个格子' and len(history) == 2
    assert client.get(f'/api/items/{skipped["id"]}/history').json == skipped_history
    replay = client.post(f'/api/locations/{box["id"]}/audits', headers=H, json=dict(
        body, lines=[line(kept, usage='rare'), line(skipped)]))
    assert replay.status_code == 200 and replay.headers.get('X-Inventory-Replayed') == 'true'
    assert replay.json == recorded.json
    invalid = audit(client, box['id'], [line(current, usage='低'), line(skipped)])[0]
    assert invalid.status_code == 400 and invalid.json['code'] == 'audit_invalid'
    same = audit(client, box['id'], [line(current, usage='rare'), line(skipped)])[0]
    assert same.status_code == 201, same.json
    assert next(row for row in same.json['lines'] if row['item_id'] == kept['id'])['usage_changed'] is False
    quiet = next(row for row in client.get('/api/items').json if row['id'] == kept['id'])
    assert quiet['version'] == current['version'] and len(client.get(f'/api/items/{kept["id"]}/history').json) == 2
    omitted = audit(client, box['id'], [line(quiet), line(skipped)])[0]
    assert omitted.status_code == 201, omitted.json
    still = next(row for row in client.get('/api/items').json if row['id'] == kept['id'])
    assert still['usage_frequency'] == 'rare' and still['version'] == quiet['version']
    assert plan(client, box['id'])['expected'][0]['usage'] == 'rare'
    assert plan(client, box['id'])['expected'][0]['usage_label'] == '很少'


def test_idle_candidates_actions_and_revert(app, client):
    box = place(client)
    rare = add_item(client, box['id'], notes='袖口起球')
    unused = add_item(client, box['id'], notes='旧话\n处置：送人')
    often = add_item(client, box['id'])
    young = add_item(client, box['id'])
    missing = add_item(client, box['id'])
    for item, days in ((rare, 90), (unused, 120), (often, 400), (missing, 200)):
        backdate_item(app, item['id'], days)
    backdate_item(app, young['id'], 89)
    recorded = audit(client, box['id'], [
        line(rare, usage='很少'), line(unused, usage='unused'), line(often, usage='常用'),
        line(young, usage='没用过'), line(missing, 'missing', usage='很少')])[0]
    assert recorded.status_code == 201, recorded.json
    found = {row['item_id']: row for row in recorded.json['idle_candidates']}
    assert set(found) == {rare['id'], unused['id']}
    assert found[rare['id']]['usage'] == 'rare' and found[rare['id']]['held_days'] >= 90
    assert found[rare['id']]['actions'] == [
        {'action': 'keep', 'label': '保留'}, {'action': 'give', 'label': '送人'},
        {'action': 'sell', 'label': '卖掉'}, {'action': 'discard', 'label': '丢弃'}]
    assert {row['item_id'] for row in plan(client, box['id'])['idle_candidates']} == set(found)
    missing_item = next(row for row in client.get('/api/items').json if row['id'] == missing['id'])
    assert missing_item['usage_frequency'] == 'rare'
    assert decide(client, rare, UNLOCATED, 'sell')[0].status_code == 400
    assert decide(client, young, box['id'], 'give')[0].json['code'] == 'idle_not_candidate'
    assert decide(client, missing, box['id'], 'discard')[0].json['code'] == 'idle_not_candidate'
    assert decide(client, often, box['id'], 'keep')[0].json['code'] == 'idle_not_candidate'
    kept, keep_body = decide(client, rare, box['id'], 'keep')
    assert kept.status_code == 201, kept.json
    assert kept.json['condition'] == rare['condition'] and kept.json['action'] == 'keep'
    assert '袖口起球' in kept.json['notes'] and kept.json['notes'].endswith('保留')
    assert kept.json['notes'].splitlines()[-1].startswith('复盘：')
    kept_history = client.get(f'/api/items/{rare["id"]}/history').json
    repeated = decide(client, rare, box['id'], 'keep')[0]
    assert repeated.status_code == 201, repeated.json
    assert repeated.json['version'] == kept.json['version'] and repeated.json['history_id'] is None
    assert repeated.json['notes'] == kept.json['notes'] and repeated.json['condition'] == kept.json['condition']
    quiet = next(row for row in client.get('/api/items').json if row['id'] == rare['id'])
    assert quiet['version'] == kept.json['version'] and quiet['notes'] == kept.json['notes']
    assert client.get(f'/api/items/{rare["id"]}/history').json == kept_history
    replay = client.post('/api/audits/idle', headers=H, json=keep_body)
    assert replay.status_code == 200 and replay.headers.get('X-Inventory-Replayed') == 'true'
    assert replay.json == kept.json
    prepared = next(row for row in client.get('/api/items').json if row['id'] == unused['id'])
    sold, _ = decide(client, prepared, box['id'], 'sell')
    assert sold.status_code == 201, sold.json
    assert sold.json['condition'] == 'disposed' and sold.json['notes'] == '旧话\n处置：卖掉'
    assert sold.json['notes'].count('处置：') == 1
    refused = decide(client, prepared, box['id'], 'give')[0]
    assert refused.status_code == 409 and refused.json['code'] == 'idle_already_settled'
    stored = next(row for row in client.get('/api/items').json if row['id'] == unused['id'])
    assert stored['notes'] == '旧话\n处置：卖掉' and stored['usage_frequency'] == 'unused'
    undone = client.post(f'/api/items/{unused["id"]}/revert', headers=H, json=dict(
        operation_id=uid(), history_id=sold.json['history_id'], version=sold.json['version'], reason='撤销卖掉'))
    assert undone.status_code == 200, undone.json
    assert undone.json['condition'] == 'untested' and undone.json['notes'] == '旧话\n处置：送人'
    assert undone.json['usage_frequency'] == 'unused'


def test_reverting_an_audit_restores_the_frequency_it_wrote(app, client):
    box = place(client)
    item = add_item(client, box['id'])
    recorded = audit(client, box['id'], [line(item, usage='偶尔')])[0]
    assert recorded.status_code == 201, recorded.json
    assert recorded.json['idle_candidates'] == []
    undo_body = dict(operation_id=uid(), reason='撤销这次频率')
    undone = client.post(f'/api/locations/{box["id"]}/audits/{recorded.json["id"]}/revert',
                         headers=H, json=undo_body)
    assert undone.status_code == 200, undone.json
    assert undone.json['restored_usage_item_ids'] == [item['id']]
    restored = next(row for row in client.get('/api/items').json if row['id'] == item['id'])
    assert restored['usage_frequency'] is None
    again = audit(client, box['id'], [line(restored, usage='很少')])[0]
    assert again.status_code == 201, again.json
    changed = next(row for row in client.get('/api/items').json if row['id'] == item['id'])
    edited = client.put(f'/api/items/{item["id"]}', headers=H, json={
        'id': item['id'], 'version': changed['version'], 'operation_id': uid(), 'reason': '另改频率',
        'name': changed['name'], 'location_id': changed['location_id'], 'quantity': changed['quantity'],
        'precision': changed['precision'], 'unit': changed['unit'], 'category': changed['category'],
        'model': changed['model'], 'condition': changed['condition'], 'identity': changed['identity'],
        'notes': changed['notes'], 'photos': changed['photos'], 'usage_frequency': 'often'})
    assert edited.status_code == 200, edited.json
    blocked = client.post(f'/api/locations/{box["id"]}/audits/{again.json["id"]}/revert', headers=H,
                          json=dict(operation_id=uid(), reason='想撤销'))
    assert blocked.status_code == 409 and blocked.json['code'] == 'audit_revert_conflict'
    still = next(row for row in client.get('/api/items').json if row['id'] == item['id'])
    assert still['usage_frequency'] == 'often'
