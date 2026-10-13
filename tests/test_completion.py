from inventory.models.errors import ModelError
from inventory.models.fake import FakeVisionModel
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
    app.model_context.model.response = result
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


def test_quality_is_part_of_one_model_call_and_never_copies_private_text(app, client, location, monkeypatch, fake_model):
    record = item(client, location)
    calls = []
    def fake(paths, prompt, *args):
        calls.append(prompt)
        return model_result(issues=['background'], tip='序列号 PRIVATE123456')
    fake_model.response = fake
    client.post(f'/api/items/{record["id"]}/recognition', headers=H)
    assert app.run_recognition_job()
    assert len(calls) == 2 and 'photo_assessments' in calls[0]
    assert 'photo_assessments' not in calls[1]  # category attributes only, no second photo assessment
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


def test_apply_photo_edit_queues_after_commit_and_replay_does_not_repeat(app, client, location, monkeypatch, fake_model):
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
    fake_model.response = lambda *args: model_result()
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
    app.model_context.model = FakeVisionModel(lambda paths, prompt, tokens: (_ for _ in ()).throw(ValueError('fake failure')))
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


@pytest.mark.parametrize('feedback', [False, True])
def test_batch_assessment_survives_commit_but_client_cannot_forge_it(app, client, location, monkeypatch, feedback, fake_model):
    pid = photo(client)[0]
    calls = []
    def fake(paths, prompt, *args):
        calls.append(prompt)
        angles = ['front'] if feedback and len(calls) == 1 else ['front', 'label']
        return {'items': [{**model_result(angles=angles), 'notes': '', 'photo_indices': [1]}]}
    fake_model.response = fake
    batch = client.post('/api/batches', headers=H, json={'id': uid(), 'photos': [pid], 'location_id': location}).json
    assert app.run_batch_job()
    batch = client.get('/api/batches/' + batch['id']).json
    row = batch['candidates'][0]
    if feedback:
        original_id = row['id']
        response = client.post('/api/batches/' + batch['id'] + '/feedback', headers=H, json={
            'version': batch['version'], 'operation_id': uid(),
            'candidate_ids': [original_id], 'opinion': '请核对洗标照片'})
        assert response.status_code == 202
        assert app.run_batch_job()
        batch = client.get('/api/batches/' + batch['id']).json
        row = batch['candidates'][0]
        assert row['id'] != original_id
        assert row['photo_assessments'][0]['angles'] == ['front', 'label']
        row['photo_assessments'] = [{'photo_id': pid, 'angles': [], 'issues': ['blur'], 'showcase_ok': False}]
        saved = client.put('/api/batches/' + batch['id'], headers=H, json={
            'version': batch['version'], 'candidates': [row]})
        assert saved.status_code == 200
        batch = client.get('/api/batches/' + batch['id']).json
        row = batch['candidates'][0]
        assert row['photo_assessments'][0]['angles'] == ['front', 'label']
        assert row['photo_assessments'][0]['issues'] == []
    row['selected'] = True
    row['photo_assessments'] = []  # the client cannot overwrite the server observation
    response = client.post('/api/batches/' + batch['id'] + '/commit', headers=H, json={
        'version': batch['version'], 'operation_id': uid(), 'candidates': [row]})
    assert response.status_code == 200, response.json
    view = suggestions(client, row['id'])
    assert len(calls) == (2 if feedback else 1) and all('photo_assessments' in call for call in calls)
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


@pytest.mark.parametrize('keep', ['one', 'none', 'reorder'])
def test_deleting_or_reordering_photos_reuses_assessments_without_inference(app, client, location, monkeypatch, keep):
    first = photo(client)[0]
    second = new_photo(client)
    while app.run_photo_job():
        pass
    record = item(client, location, photos=[first, second])
    result = model_result()
    result['photo_assessments'] = [
        {'index': 1, 'angles': ['front'], 'issues': [], 'showcase_ok': True},
        {'index': 2, 'angles': ['label'], 'issues': [], 'showcase_ok': True},
    ]
    recognize(app, client, record['id'], monkeypatch, result)
    remaining = {'one': [first], 'none': [], 'reorder': [second, first]}[keep]
    notifications = []
    with app.test_request_context():
        ctx = context()
        ctx.notifications['recognition'] = lambda: notifications.append('called')
        apply(ctx, UpdateItem({**record, 'photos': remaining, 'reason': '整理照片',
                              'operation_id': uid()}, target=record['id']))
        assert app.db().execute('SELECT count(*) FROM recognition_jobs').fetchone()[0] == 1
    assert notifications == [] and not app.run_recognition_job()
    view = suggestions(client, record['id'])
    ids = {s['id'] for s in view['suggestions']}
    assert view['evaluation']['photos_assessed'] == bool(remaining)
    assert ('photo:front' in ids) == (keep == 'none')
    assert ('photo:label' in ids) == (keep != 'reorder')


@pytest.mark.parametrize('raw', [
    None, [], {'unknown': []}, {'fields': 'model'}, {'fields': ['secret']},
    {'fields': ['model', 'model']}, {'photos': {}}, {'photos': [None]},
    {'photos': [{'label': '正面', 'tip': '拍全'}]},
    {'photos': [{'angle': 'front', 'tip': '拍全'}]},
    {'photos': [{'angle': 'front', 'label': '正面'}]},
    {'photos': [{'angle': 'unknown', 'label': '正面', 'tip': '拍全'}]},
    {'photos': [{'angle': 'front', 'label': ' ', 'tip': '拍全'}]},
    {'photos': [{'angle': 'front', 'label': '正面', 'tip': '拍全', 'fields': ['private']}]},
    {'photos': [{'angle': 'front', 'label': '正面', 'tip': '拍全'}] * 2},
])
def test_completion_schema_rejects_malformed_local_config_before_serving(raw):
    from inventory.items.attribute_schema import AttributesInvalid, _expand
    with pytest.raises(AttributesInvalid, match='补全模式'):
        _expand({'completion': raw})


def test_completion_field_titles_use_the_field_label(app, client, location, monkeypatch):
    from inventory.items.attribute_schema import SCHEMAS, _expand
    schema = _expand({'completion': {'fields': ['notes', 'model'], 'photos': []}})
    monkeypatch.setitem(SCHEMAS, '衣物/上装', schema)
    record = item(client, location)
    titles = {s['id']: s['title'] for s in suggestions(client, record['id'])['suggestions']}
    assert titles == {'field:model': '补充型号', 'field:notes': '补充备注'}


def test_batch_output_budget_scales_with_photos_and_feedback_candidates(monkeypatch, fake_model, model_context):
    from pathlib import Path
    calls = []
    def fake(paths, prompt, max_tokens):
        calls.append(max_tokens)
        return {'items': [{'name': '物品', 'photo_indices': [1]}]}
    fake_model.response = fake
    for count, originals in [(1, None), (5, None), (20, None), (1, [{}] * 20)]:
        batches.recognize_groups([Path(str(n)) for n in range(count)], originals=originals, ctx=model_context)
    assert 5000 < calls[0] < calls[1] < calls[2] <= 24000
    assert calls[3] > calls[0]  # known candidate count matters even for one crowded photo


def test_truncated_batch_reports_actionable_error_without_repeating_same_request(app, client, location, monkeypatch):
    monkeypatch.setenv('INVENTORY_ANTHROPIC_API_KEY', 'test-key')
    calls = []
    def fake(*args, **kwargs):
        calls.append(1)
        return io.BytesIO(json.dumps({'stop_reason': 'max_tokens',
            'content': [{'type': 'text', 'text': '{"items":['}]}).encode())
    from inventory.models.anthropic import AnthropicVisionModel
    app.model_context.model = AnthropicVisionModel()
    monkeypatch.setattr('inventory.models.anthropic._open', fake)
    pid = photo(client)[0]
    batch = client.post('/api/batches', headers=H, json={'id': uid(), 'photos': [pid], 'location_id': location}).json
    assert app.run_batch_job()
    batch = client.get('/api/batches/' + batch['id']).json
    assert batch['status'] == 'failed' and batch['retry_at'] is None
    assert '截断' in batch['error'] and '减少' in batch['error'] and '手动' in batch['error']
    assert batch['photos'] == [pid] and len(calls) == 1
    assert not app.run_batch_job()


# Either way the job publishes after the deletion, so phase and outcome are
# independent; each value appears once.
@pytest.mark.parametrize('phase,outcome', [('queued', 'ready'), ('running', 'failed')])
def test_deleting_old_photo_keeps_covering_job_status_and_result(app, client, location, monkeypatch, phase, outcome, fake_model):
    record = item(client, location)
    added = new_photo(client)
    while app.run_photo_job():
        pass
    saved = client.put(f'/api/items/{record["id"]}', headers=H, json={
        **record, 'photos': [*record['photos'], added], 'reason': '补拍洗标', 'operation_id': uid()}).json
    original_job = client.get(f'/api/items/{record["id"]}/recognition').json
    assert original_job['status'] == 'queued'
    removed = []

    def delete_old():
        response = client.put(f'/api/items/{record["id"]}', headers=H, json={
            **saved, 'photos': [added], 'reason': '删除旧照片', 'operation_id': uid()})
        assert response.status_code == 200
        view = suggestions(client, record['id'])
        assert view['evaluation']['status'] == phase
        assert not view['evaluation']['photos_assessed']
        assert client.get(f'/api/items/{record["id"]}/recognition').json['id'] == original_job['id']
        removed.append(True)

    def fake(paths, *args):
        if phase == 'running':
            delete_old()
        if outcome == 'failed':
            raise ModelError('not_configured', retryable=False)
        return model_result(photo_assessments=[
            {'index': index, 'angles': ['front', 'label'], 'issues': [], 'showcase_ok': True}
            for index in (1, 2)])

    fake_model.response = fake
    if phase == 'queued':
        delete_old()
    assert app.run_recognition_job() and removed == [True]
    # Attribute extraction calls the model inside recognition's except; check every call here.
    assert fake_model.calls and all([path.name for path in call.images] == saved['photos']
                                    for call in fake_model.calls)
    view = suggestions(client, record['id'])
    assert view['evaluation']['status'] == outcome
    if outcome == 'ready':
        assert view['evaluation']['photos_assessed']
        assert not any(s['kind'] == 'photo' for s in view['suggestions'])
    else:
        assert view['evaluation']['error'] == ModelError('not_configured').message
        assert any(s['kind'] == 'photo' for s in view['suggestions'])
    with app.app_context():
        assert app.db().execute('SELECT count(*) FROM recognition_jobs').fetchone()[0] == 1
    assert not app.run_recognition_job()
