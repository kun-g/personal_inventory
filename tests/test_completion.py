"""Completion is a read projection; photo changes queue the existing inference job."""
import io
import json

import anyio
import httpx
import pytest
from PIL import Image

import batches
import recognition
from inventory.items.completion import completion, normalize_assessments
from inventory.items.service import UpdateItem
from inventory.operations import apply
from inventory_mcp import InventoryClient, create_server
from operation_http import context
from test_app import H, app, client, location, payload, photo, uid


def item(client, location, **extra):
    data = {**payload(client, location), 'category': '衣物/上装', 'identity': 'confirmed', **extra}
    response = client.post('/api/items', headers=H, json=data)
    assert response.status_code == 201
    return response.json


def suggestions(client, item_id):
    response = client.get(f'/api/items/{item_id}/completion')
    assert response.status_code == 200
    return response.json


def model_result(angles=('front', 'label'), issues=(), **extra):
    return {'name': '卫衣', 'category': '衣物/上装', 'model': '', 'evidence': '绿色',
            'uses': '', 'uncertainty': '', 'confidence': 'medium',
            'photo_assessments': [{'index': 1, 'angles': list(angles), 'issues': list(issues),
                                   'showcase_ok': not issues}], **extra}


def recognize(app, client, item_id, monkeypatch, result):
    monkeypatch.setattr(recognition, 'vision_json', lambda *args: result)
    assert client.post(f'/api/items/{item_id}/recognition', headers=H).status_code == 202
    assert app.run_recognition_job()


def new_photo(client):
    buf = io.BytesIO()
    Image.new('RGB', (60, 80), 'blue').save(buf, 'PNG')
    response = client.post('/api/photos', headers=H, data={'photo': (io.BytesIO(buf.getvalue()), 'second.png')})
    return response.json['id']


def test_read_only_gaps_follow_schema_and_saved_attributes(app, client, location):
    record = item(client, location)
    with app.app_context():
        before = app.db().total_changes
        result = completion(app.db(), record['id'])
        assert app.db().total_changes == before
    ids = {s['id'] for s in result['suggestions']}
    assert {'photo:front', 'photo:label', 'attribute:size', 'attribute:color', 'attribute:material'} <= ids
    assert 'field:model' not in ids
    assert 'count' not in result and 'total' not in result
    assert result['evaluation']['status'] == 'unassessed'
    saved = client.put(f'/api/items/{record["id"]}/attributes', headers=H, json={
        'version': 0, 'operation_id': uid(), 'reason': '核对尺码', 'document': {
            'capabilities': [], 'parameters': {'size': {'value': 'M', 'source': 'user', 'confidence': 'confirmed'}}}})
    assert saved.status_code == 200
    assert 'attribute:size' not in {s['id'] for s in suggestions(client, record['id'])['suggestions']}
    assert client.get(f'/api/items/{uid()}/completion').status_code == 404
    assert app.test_client().get(f'/api/items/{record["id"]}/completion').status_code == 401
    assert client.get('/api/completion').status_code == 404
    assert client.post(f'/api/items/{record["id"]}/completion', json={}, headers=H).status_code == 405


def test_quality_is_part_of_one_model_call_and_never_copies_private_text(app, client, location, monkeypatch):
    record = item(client, location)
    calls = []
    def fake(paths, prompt, *args):
        calls.append(prompt)
        return model_result(issues=['background'], tip='序列号 PRIVATE123456')
    monkeypatch.setattr(recognition, 'vision_json', fake)
    client.post(f'/api/items/{record["id"]}/recognition', headers=H)
    assert app.run_recognition_job()
    assert len(calls) == 1 and 'photo_assessments' in calls[0]
    result = suggestions(client, record['id'])
    assert not any(s['id'] in ('photo:front', 'photo:label') for s in result['suggestions'])
    quality = next(s for s in result['suggestions'] if s['id'] == 'photo:showcase')
    assert quality['source'] == 'model' and '纯色背景' in quality['tip']
    assert 'PRIVATE' not in json.dumps(result)
    with app.app_context():
        with_showcase = completion(app.db(), record['id'], showcase={'resolved_kind': 'generated', 'confirmed_by_user': True})
    assert not any(s['id'] == 'photo:showcase' for s in with_showcase['suggestions'])
    # A reference image cannot fill in a real-photo angle.
    recognize(app, client, record['id'], monkeypatch, model_result(angles=['front']))
    with app.app_context():
        view = completion(app.db(), record['id'], showcase={'resolved_kind': 'reference', 'confirmed_by_user': True})
    assert 'photo:label' in {s['id'] for s in view['suggestions']}


def test_bad_angles_and_old_unassessed_photos_are_not_mistaken_for_quality(app, client, location, monkeypatch):
    record = item(client, location)
    recognize(app, client, record['id'], monkeypatch, model_result(issues=['blur', 'glare']))
    view = suggestions(client, record['id'])
    label = next(s for s in view['suggestions'] if s['id'] == 'photo:label')
    assert label['source'] == 'model' and '柔光' in label['tip']
    assert sum(s['id'] in ('photo:front', 'photo:showcase') for s in view['suggestions']) == 1
    legacy = item(client, location, category='未建模式的分类')
    view = suggestions(client, legacy['id'])
    assert not view['evaluation']['photos_assessed']
    assert all(s['source'] == 'rule' for s in view['suggestions'])


def test_apply_photo_edit_queues_after_commit_and_replay_does_not_repeat(app, client, location, monkeypatch):
    record = item(client, location)
    recognize(app, client, record['id'], monkeypatch, model_result(angles=['front']))
    added = new_photo(client)
    data = {**record, 'photos': [added], 'version': record['version'], 'operation_id': uid(), 'reason': '补拍洗标'}
    notifications = []
    with app.test_request_context():
        ctx = context()
        ctx.notifications['recognition'] = lambda: notifications.append(app.db().in_transaction)
        saved = apply(ctx, UpdateItem(data, target=record['id']))
        replay = apply(ctx, UpdateItem(data, target=record['id']))
        assert replay.replayed and replay.value == saved.value
    assert notifications == [False]
    view = suggestions(client, record['id'])
    assert view['evaluation']['status'] == 'queued'
    assert not view['evaluation']['photos_assessed']
    assert 'photo:front' in {s['id'] for s in view['suggestions']}  # removed photo is ignored
    # Preview wait, then the same recognition job evaluates the new photo.
    assert not app.run_recognition_job()
    while app.run_photo_job():
        pass
    monkeypatch.setattr(recognition, 'vision_json', lambda *args: model_result())
    assert app.run_recognition_job()
    view = suggestions(client, record['id'])
    assert view['evaluation']['status'] == 'ready'
    assert not any(s['kind'] == 'photo' for s in view['suggestions'])
    # Text-only edits preserve assessment and do not queue another inference.
    edited = client.put(f'/api/items/{record["id"]}', headers=H, json={
        **saved.value, 'operation_id': uid(), 'reason': '改名', 'name': '卫衣 M'})
    assert edited.status_code == 200
    assert not app.run_recognition_job()
    assert suggestions(client, record['id'])['evaluation']['photos_assessed']


def test_failed_reassessment_keeps_rule_suggestions(app, client, location):
    record = item(client, location)
    app.config['RECOGNIZER'] = lambda paths: (_ for _ in ()).throw(ValueError('fake failure'))
    client.post(f'/api/items/{record["id"]}/recognition', headers=H)
    assert app.run_recognition_job()
    view = suggestions(client, record['id'])
    assert view['evaluation']['status'] == 'failed' and view['suggestions']


def test_normalization_rejects_unbound_and_malformed_assessments():
    entries = [
        {'index': True, 'angles': [], 'issues': [], 'showcase_ok': True},
        {'index': 2, 'angles': ['front'], 'issues': [], 'showcase_ok': True},
        {'index': 1, 'angles': ['invented'], 'issues': [], 'showcase_ok': True},
        {'index': 1, 'angles': ['front'], 'issues': ['blur'], 'showcase_ok': 'false'},
        {'index': 1, 'angles': ['front'], 'issues': ['blur'], 'showcase_ok': True},
    ]
    assert normalize_assessments(entries, ['one']) == [
        {'photo_id': 'one', 'angles': ['front'], 'issues': ['blur'], 'showcase_ok': False}]


def test_batch_assessment_survives_commit_but_client_cannot_forge_it(app, client, location, monkeypatch):
    pid = photo(client)[0]
    calls = []
    def fake(paths, prompt, *args):
        calls.append(prompt)
        return {'items': [{**model_result(), 'notes': '', 'photo_indices': [1]}]}
    monkeypatch.setattr(batches, 'vision_json', fake)
    batch = client.post('/api/batches', headers=H, json={'id': uid(), 'photos': [pid], 'location_id': location}).json
    assert app.run_batch_job()
    batch = client.get('/api/batches/' + batch['id']).json
    row = batch['candidates'][0]
    row['selected'] = True
    row['photo_assessments'] = []  # the client cannot overwrite the server observation
    response = client.post('/api/batches/' + batch['id'] + '/commit', headers=H, json={
        'version': batch['version'], 'operation_id': uid(), 'candidates': [row]})
    assert response.status_code == 200, response.json
    view = suggestions(client, row['id'])
    assert len(calls) == 1 and 'photo_assessments' in calls[0]
    assert view['evaluation']['photos_assessed']
    assert not any(s['kind'] == 'photo' for s in view['suggestions'])


def test_mcp_completion_reads_the_http_projection(app, client, location, tmp_path):
    record = item(client, location)
    inventory = InventoryClient('http://inventory.test', app.config['DATA_DIR'], transport=httpx.WSGITransport(app=app))
    # Authenticate the MCP client's independent cookie jar.
    inventory.http.post('/api/login', json={'password': 'test-password'}, headers=H)
    async def check():
        server = create_server(inventory)
        tools = {tool.name: tool for tool in await server.list_tools()}
        assert tools['get_completion'].annotations.readOnlyHint
        result = await server.call_tool('get_completion', {'item_id': record['id']})
        content = result[0] if isinstance(result, tuple) else result
        if isinstance(content, list):
            content = content[0]
        assert json.loads(content.text) == suggestions(client, record['id'])
    anyio.run(check)
