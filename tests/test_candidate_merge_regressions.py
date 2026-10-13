"""Coordinator review regressions: undo ancestry, safe quantities and ranking."""
import copy
import json
import uuid

import pytest

from inventory.batches.service import MergeCandidate, RevertCandidateMerge, merge_attribute_history
from inventory.items.attributes import RevertAttributes
from inventory.items.service import RevertItem, UpdateItem
from inventory.operations import apply
from test_app import H, app, client, location, uid
from test_candidate_merge import setup, payload, submit, attrs, context


def undo(client, result):
    record = client.get(f"/api/candidate-merges/{result['merge_id']}").json
    return client.post(f"/api/candidate-merges/{result['merge_id']}/revert", headers=H, json=dict(
        operation_id=uid(), version=record['version'], reason='逐次撤销'))


def two_candidates(client, location):
    item, batch = setup(client, location, attributes=attrs(color='蓝色'))
    second = {**copy.deepcopy(batch['candidates'][0]), 'id': uid(), 'attributes': attrs(color='红色')}
    batch['candidates'].append(second)
    with client.application.app_context():
        conn = client.application.db()
        conn.execute('UPDATE batches SET candidates=? WHERE id=?', (json.dumps(batch['candidates']), batch['id']))
        conn.commit()
    return item, batch


def merge_next(client, batch, item, candidate, attribute_version=0):
    current = client.get(f"/api/batches/{batch['id']}").json
    body = payload(item, current)
    body.update(candidate_id=candidate['id'], quantity_mode='add_stock', photos=item['photos'],
                attribute_version=attribute_version, choices={'attributes.color': 'candidate'})
    result = submit(client, batch, body)
    assert result.status_code == 200, result.json
    return result.json


def test_sequential_merges_can_both_be_undone_with_attributes(app, client, location):
    item, batch = two_candidates(client, location)
    first = merge_next(client, batch, item, batch['candidates'][0])
    second = merge_next(client, batch, first['item'], batch['candidates'][1], first['attribute_version'])
    assert undo(client, first).status_code == 409
    assert undo(client, second).status_code == 200
    response = undo(client, first)
    assert response.status_code == 200, response.json
    assert response.json['item']['quantity'] == item['quantity']
    assert not any(row['saved'] for row in client.get(f"/api/batches/{batch['id']}").json['candidates'])
    assert client.get(f"/api/items/{item['id']}/attributes").json['document'] == attrs()
    with app.app_context():
        assert app.db().execute('SELECT COUNT(*) FROM item_version_restorations').fetchone()[0] == 4


def test_direct_apply_edit_and_revert_then_merge_undo(app, client, location):
    item, batch = setup(client, location)
    with app.app_context():
        ctx = context(app)
        merged = apply(ctx, MergeCandidate(payload(item, batch), target=batch['id'])).value
        edited = apply(ctx, UpdateItem({**merged['item'], 'name': '误改', 'operation_id': uid(), 'reason': '误改名称'}, target=item['id'])).value
        history_id = app.db().execute('SELECT MAX(id) FROM history WHERE item_id=?', (item['id'],)).fetchone()[0]
        apply(ctx, RevertItem(dict(operation_id=uid(), version=edited['version'], history_id=history_id, reason='撤回误改'), target=item['id']))
        result = apply(ctx, RevertCandidateMerge(dict(operation_id=uid(), version=merged['version'], reason='再撤合并'), target=merged['merge_id']))
        assert result.value['item']['name'] == item['name']
        assert result.value['item']['photos'] == item['photos']


def test_undo_after_interleaved_edit_and_merge_preserves_composite_barriers(client, location):
    item, batch = two_candidates(client, location)
    first = merge_next(client, batch, item, batch['candidates'][0])
    edited = client.put(f"/api/items/{item['id']}", headers=H, json={**first['item'], 'notes': '误改', 'operation_id': uid(), 'reason': '修改'}).json
    edit_history = client.get(f"/api/items/{item['id']}/history").json[0]['id']
    second = merge_next(client, batch, edited, batch['candidates'][1], first['attribute_version'])
    undone = undo(client, second)
    assert undone.status_code == 200
    # A cancelled merge is no longer an active stock barrier for an earlier field undo.
    reverted = client.post(f"/api/items/{item['id']}/revert", headers=H, json=dict(
        operation_id=uid(), version=undone.json['item']['version'], history_id=edit_history, reason='撤回修改'))
    assert reverted.status_code == 200, reverted.json
    assert undo(client, first).status_code == 200
    # Neither merge nor merge-undo may be restored alone through field snapshots.
    history = client.get(f"/api/items/{item['id']}/history").json
    for entry in history:
        if entry['operation_id'] in (first['merge_id'], second['merge_id']) or '撤销合并' in entry['reason']:
            current = client.get(f"/api/items/{item['id']}").json
            assert client.post(f"/api/items/{item['id']}/revert", headers=H, json=dict(
                operation_id=uid(), version=current['version'], history_id=entry['id'], reason='禁止半次恢复')).status_code == 409


def test_attribute_edit_reverted_allows_composite_undo(app, client, location):
    item, batch = setup(client, location, attributes=attrs(color='蓝色'))
    merged = submit(client, batch, payload(item, batch)).json
    changed = client.put(f"/api/items/{item['id']}/attributes", headers=H, json=dict(
        version=1, operation_id=uid(), reason='误改', document=attrs(color='绿色'))).json
    with app.app_context():
        ctx = context(app)
        ctx.merge_attribute_history = merge_attribute_history
        apply(ctx, RevertAttributes(dict(version=changed['version'], history_id=changed['history_id'], operation_id=uid(), reason='撤回误改'), target=item['id']))
    assert undo(client, merged).status_code == 200


def test_equal_field_values_without_undo_do_not_bypass_ancestry(client, location):
    item, batch = setup(client, location)
    merged = submit(client, batch, payload(item, batch)).json
    # Even a no-op ordinary edit is not an explicit reversal of the later version.
    response = client.put(f"/api/items/{item['id']}", headers=H, json={**merged['item'], 'operation_id': uid(), 'reason': '普通保存'})
    assert response.status_code == 200
    assert undo(client, merged).status_code == 409


# incoming and disposed are listed separately in the not-on-hand check; every other
# state only differs from the target's, so one of them suffices.
@pytest.mark.parametrize('state,code', [('incoming', 'not_on_hand'), ('disposed', 'not_on_hand'), ('broken', 'invalid_state')])
def test_add_stock_rejects_nonphysical_or_incompatible_candidate_atomically(app, client, location, state, code):
    item, batch = setup(client, location, attributes=attrs(color='蓝色'))
    batch['candidates'][0]['condition'] = state
    batch = client.put(f"/api/batches/{batch['id']}", headers=H, json=dict(version=batch['version'], candidates=batch['candidates'])).json
    body = {**payload(item, batch), 'quantity_mode': 'add_stock'}
    before = client.get(f"/api/items/{item['id']}/history").json
    denied = submit(client, batch, body)
    assert denied.status_code == 409 and denied.json['code'] == code
    assert client.get(f"/api/items/{item['id']}/history").json == before
    assert client.get(f"/api/items/{item['id']}/attributes").json['version'] == 0
    assert client.get(f"/api/agent/operations/{body['operation_id']}").status_code == 404
    assert not client.get(f"/api/batches/{batch['id']}").json['candidates'][0]['saved']
    with app.app_context():
        assert app.db().execute('SELECT COUNT(*) FROM candidate_merges').fetchone()[0] == 0
    # Explicit same-object correction retains the existing physical state.
    assert submit(client, batch, {**body, 'quantity_mode': 'same_item'}).status_code == 200


def test_unrepresentable_increment_rolls_back_all_writes(app, client, location):
    # Every precision and increment fails in the same exact_result check, whose
    # arithmetic test_stock_moves covers; this test owns the whole-merge rollback.
    precision, increment = 'exact', 1e-30
    item, batch = setup(client, location, quantity=100000000, precision=precision, attributes=attrs(color='蓝色'))
    batch['candidates'][0].update(quantity=increment, precision=precision)
    batch = client.put(f"/api/batches/{batch['id']}", headers=H, json=dict(version=batch['version'], candidates=batch['candidates'])).json
    body = {**payload(item, batch), 'quantity_mode': 'add_stock'}
    before = client.get(f"/api/items/{item['id']}/history").json
    before_item = client.get(f"/api/items/{item['id']}").json
    before_attributes = client.get(f"/api/items/{item['id']}/attributes").json
    denied = submit(client, batch, body)
    assert denied.status_code == 409 and denied.json['code'] == 'quantity_precision'
    assert client.get(f"/api/items/{item['id']}").json == before_item
    assert client.get(f"/api/items/{item['id']}/attributes").json == before_attributes
    assert client.get(f"/api/batches/{batch['id']}").json == batch
    assert client.get(f"/api/items/{item['id']}/history").json == before
    assert not client.get(f"/api/batches/{batch['id']}").json['candidates'][0]['saved']
    assert client.get(f"/api/items/{item['id']}/attributes").json['version'] == 0
    assert client.get(f"/api/agent/operations/{body['operation_id']}").status_code == 404
    with app.app_context():
        assert app.db().execute('SELECT COUNT(*) FROM candidate_merges').fetchone()[0] == 0


@pytest.mark.parametrize('serial_count', [1, 12])
def test_all_serial_matches_survive_ten_result_limit(app, client, location, serial_count):
    from inventory.items.service import candidate_duplicates
    item, batch = setup(client, location, attributes=attrs(serial_number='SECRET-1234'))
    with app.app_context():
        conn = app.db()
        for index in range(12 + serial_count):
            iid = str(uuid.UUID(int=index + 1))
            # Smaller IDs fill the ordinary 1.0 results first under the old sort.
            conn.execute('''INSERT INTO items(id,name,model,category,photos,location_id,condition,precision,unit,created_at,updated_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?)''', (iid, item['name'], item['model'], item['category'], '[]', location, 'usable', 'unknown', '件', 't', 't'))
            if index >= 12:
                conn.execute('INSERT INTO item_attributes VALUES(?,?,?,?)', (iid, json.dumps(attrs(serial_number='SECRET-1234')), 1, 't'))
        results = candidate_duplicates(conn, batch['candidates'][0])
        assert len([r for r in results if r['same_identity']]) == serial_count
        assert all(r['same_identity'] for r in results[:serial_count])
        assert len(results) == max(10, serial_count)
        assert 'SECRET' not in json.dumps(results)


@pytest.mark.parametrize('name,other', [('电阻', '电阻'), ('螺丝', '螺丝刀'), ('温度传感器模块', '温度传感器模组')])
def test_name_only_is_weak_evidence(name, other):
    from inventory.items.duplicates import compare, THRESHOLD
    candidate = dict(name=name, model='', category='', photos=['a'])
    item = dict(id='item', name=other, model='', category='', photos=[], location_id='loc')
    result = compare(candidate, item, {}, None)
    assert result['score'] < THRESHOLD and result['suggested_action'] == 'new_item'


@pytest.mark.parametrize('visual,expected', [(0.0, False), (0.779, False), (0.7799, False), (0.78, True), (0.8, True)])
def test_threshold_boundary_and_default_separate(monkeypatch, visual, expected):
    from inventory.items import duplicates
    # Both text similarities = 0.7: weighted score is .525 + .25 * visual.
    candidate = dict(name='abcdefghij', model='abcdefghij', category='', photos=['a'])
    item = dict(id='item', name='abcdefgxyz', model='abcdefgxyz', category='', photos=['b'], location_id='loc')
    monkeypatch.setattr(duplicates, 'photo_similarity', lambda *a, **kw: visual)
    result = duplicates.compare(candidate, item, {}, None)
    assert (result['score'] >= duplicates.THRESHOLD) == expected
    assert result['suggested_action'] == 'new_item'  # Text still too weak to default to one object.


def test_weak_text_skips_decoding_and_preview_does_not_rank_inventory(app, client, location, monkeypatch):
    from inventory.items import duplicates
    item, batch = setup(client, location)
    monkeypatch.setattr(duplicates, 'photo_similarity', lambda *a, **kw: pytest.fail('weak text must skip photos'))
    candidate = {**batch['candidates'][0], 'name': 'abcdef', 'model': 'zzzzzz'}
    assert duplicates.compare(candidate, item, {}, None)['score'] < duplicates.THRESHOLD
    monkeypatch.setattr(duplicates, 'photo_similarity', lambda *a, **kw: 0)
    monkeypatch.setattr(duplicates, 'matches', lambda *a, **kw: pytest.fail('preview must not scan inventory'))
    response = client.get(f"/api/batches/{batch['id']}/candidates/{batch['candidates'][0]['id']}/duplicates", query_string={'item_id': item['id']})
    assert response.status_code == 200
    assert response.json['merge_plan']['suggested_action'] == 'new_item'
    assert '可能是同款的另一件' in str(response.json['merge_plan']['comparison']['reasons'])


def test_same_item_preview_warns_about_location_and_attribute_write(client, location):
    item, batch = setup(client, location, attributes=attrs(serial_number='PRIVATE-1234'))
    other = client.post('/api/locations', headers=H, json=dict(id=uid(), name='另一个位置', code='B')).json
    batch['candidates'][0]['location_id'] = other['id']
    batch = client.put(f"/api/batches/{batch['id']}", headers=H, json=dict(version=batch['version'], candidates=batch['candidates'])).json
    plan = client.get(f"/api/batches/{batch['id']}/candidates/{batch['candidates'][0]['id']}/duplicates", query_string={'item_id': item['id']}).json['merge_plan']
    assert '位置' in plan['warnings'][0] and '保留已有位置' in plan['warnings'][0]
    assert '序列号' in plan['attribute_notice'] and '普通确认入库' in plan['attribute_notice']
    assert 'PRIVATE' not in json.dumps(plan)


def test_attribute_edit_can_revert_after_later_merge_is_undone(client, location):
    item, batch = two_candidates(client, location)
    first = merge_next(client, batch, item, batch['candidates'][0])
    edited = client.put(f"/api/items/{item['id']}/attributes", headers=H, json=dict(
        version=first['attribute_version'], document=attrs(color='绿色'), reason='误改', operation_id=uid()))
    assert edited.status_code == 200, edited.json
    second = merge_next(client, batch, first['item'], batch['candidates'][1], edited.json['version'])
    assert undo(client, second).status_code == 200
    version = client.get(f"/api/items/{item['id']}/attributes").json['version']
    restored = client.post(f"/api/items/{item['id']}/attributes/revert", headers=H, json=dict(
        version=version, history_id=edited.json['history_id'], reason='撤销误改', operation_id=uid()))
    assert restored.status_code == 200, restored.json
    assert undo(client, first).status_code == 200
    assert client.get(f"/api/items/{item['id']}/attributes").json['document'] == attrs()


def test_old_snapshot_without_version_does_not_invent_undo_ancestry(app, client, location):
    item, _ = setup(client, location)
    edited = client.put(f"/api/items/{item['id']}", headers=H, json={**item, 'notes': '新备注', 'operation_id': uid(), 'reason': '修改'}).json
    history_id = client.get(f"/api/items/{item['id']}/history").json[0]['id']
    with app.app_context():
        conn = app.db()
        snapshot = json.loads(conn.execute('SELECT before_json FROM history WHERE id=?', (history_id,)).fetchone()[0])
        snapshot.pop('version')
        conn.execute('UPDATE history SET before_json=? WHERE id=?', (json.dumps(snapshot), history_id)); conn.commit()
    restored = client.post(f"/api/items/{item['id']}/revert", headers=H, json=dict(
        version=edited['version'], history_id=history_id, reason='撤回旧历史', operation_id=uid()))
    assert restored.status_code == 200, restored.json
    assert restored.json['notes'] == item['notes']
    with app.app_context():
        assert app.db().execute('SELECT COUNT(*) FROM item_version_restorations').fetchone()[0] == 0


# The subnormal boundary, a sum that float addition or caller precision would round,
# and zero. Other tiny values are test_stock_moves' (same quantities.add).
@pytest.mark.parametrize('quantity,increment,total', [(5e-324, 5e-324, 1e-323), (100.1, 0.2, 100.3), (0, 0, 0)])
def test_direct_apply_representable_addition_keeps_tiny_quantities(app, client, location, quantity, increment, total):
    from decimal import localcontext
    item, batch = setup(client, location, quantity=quantity)
    batch['candidates'][0]['quantity'] = increment
    batch = client.put(f"/api/batches/{batch['id']}", headers=H, json=dict(version=batch['version'], candidates=batch['candidates'])).json
    body = {**payload(item, batch), 'quantity_mode': 'add_stock'}
    with app.app_context(), localcontext() as caller:
        caller.prec = 3
        result = apply(context(app), MergeCandidate(body, target=batch['id'])).value
        assert caller.prec == 3  # Merge must not change the caller's arithmetic context.
    assert result['item']['quantity'] == total
    assert result['item']['precision'] == 'exact'
    assert client.get(f"/api/batches/{batch['id']}").json['candidates'][0]['saved']
