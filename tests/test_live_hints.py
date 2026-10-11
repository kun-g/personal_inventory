"""Live hints use a fake model. Frames are not stored and failures stay readable."""
import io
import json
import threading
import time
import uuid
from pathlib import Path

import pytest
from PIL import Image

from app import create_app
from inventory.errors import DomainError
from inventory.live.gate import INTERVAL_SECONDS, HintGate
from inventory.live.model import DEFAULT_MODEL, HINT_TIMEOUT_SECONDS, configured_live_model
from inventory.live.prompt import PROMPT
from inventory.live.service import describe
from inventory.models.anthropic import MODEL, AnthropicVisionModel
from inventory.models.errors import ModelError, message_for
from inventory.models.fake import FakeVisionModel

H = {'X-Inventory-Client': 'web'}
HINT = {
    'name': '读写器',
    'model': 'PN532',
    'model_visible': True,
    'missing_evidence': '铭牌',
    'action': '翻过来拍铭牌',
    'capture_suggested': False,
}


def uid():
    return str(uuid.uuid4())


def jpeg(size=(320, 240), color=(20, 40, 60)):
    raw = io.BytesIO()
    Image.new('RGB', size, color).save(raw, 'JPEG')
    return raw.getvalue()


def post_frame(client, data=None, name='frame.jpg'):
    payload = jpeg() if data is None else data
    return client.post('/api/live/hints', data={'frame': (io.BytesIO(payload), name)}, headers=H)


@pytest.fixture
def app(tmp_path):
    result = create_app(tmp_path / 'data', password='test-password', testing=True)
    result.live_model = FakeVisionModel(HINT)
    return result


@pytest.fixture
def client(app):
    api = app.test_client()
    assert api.post('/api/login', json={'password': 'test-password'}, headers=H).status_code == 200
    return api


def test_live_model_is_independent_of_recognition(monkeypatch, tmp_path):
    monkeypatch.delenv('INVENTORY_LIVE_MODEL', raising=False)
    monkeypatch.delenv('INVENTORY_VISION_MODEL', raising=False)
    assert configured_live_model().name == DEFAULT_MODEL
    assert AnthropicVisionModel().name == MODEL
    monkeypatch.setenv('INVENTORY_LIVE_MODEL', 'live-test-model')
    monkeypatch.setenv('INVENTORY_ANTHROPIC_API_KEY', 'test-key')
    seen = {}

    def opened(request, timeout):
        seen['timeout'] = timeout
        seen['model'] = json.loads(request.data)['model']
        raise TimeoutError()

    monkeypatch.setattr('inventory.models.anthropic._open', opened)
    image = tmp_path / 'frame.jpg'
    image.write_bytes(b'not-a-real-jpeg')
    with pytest.raises(ModelError) as caught:
        configured_live_model().complete([image], PROMPT, max_tokens=400)
    assert caught.value.details['reason'] == 'timeout'
    assert seen == {'timeout': HINT_TIMEOUT_SECONDS, 'model': 'live-test-model'}


def test_gate_drops_extra_frames_without_queueing():
    now = {'t': 10.0}
    gate = HintGate(clock=lambda: now['t'])
    first = gate.acquire('session-a')
    with pytest.raises(DomainError) as busy:
        gate.acquire('session-a')
    assert busy.value.code == 'rate_limited'
    other = gate.acquire('session-b')
    gate.release('session-a', first)
    with pytest.raises(DomainError) as interval:
        gate.acquire('session-a')
    assert interval.value.code == 'rate_limited'
    now['t'] += INTERVAL_SECONDS
    again = gate.acquire('session-a')
    now['t'] += INTERVAL_SECONDS
    with pytest.raises(DomainError) as still_busy:
        gate.acquire('session-a')
    assert still_busy.value.code == 'rate_limited'
    assert (first, other, again) == (1, 1, 2)
    gate.release('session-a', again)
    gate.release('session-b', other)


def test_hint_reports_name_evidence_and_closest_stock(client, app):
    parent = dict(id=uid(), code='DR', name='抽屉')
    child = dict(id=uid(), code='BOX', name='元件盒', parent_id=parent['id'])
    assert client.post('/api/locations', json=parent, headers=H).status_code == 201
    assert client.post('/api/locations', json=child, headers=H).status_code == 201
    photo = client.post('/api/photos', data={'photo': (io.BytesIO(jpeg()), 'item.jpg')}, headers=H)
    assert photo.status_code == 200
    photo_id = photo.json['id']

    def stock(name, model, location):
        body = dict(id=uid(), operation_id=uid(), name=name, model=model, location_id=location,
                    precision='exact', quantity=1, unit='件', photos=[photo_id])
        created = client.post('/api/items', json=body, headers=H)
        assert created.status_code == 201, created.json
        return created.json

    exact = stock('读写器', 'PN532', child['id'])
    stock('读写器模块', '', child['id'])
    stock('转接板', 'PN532-MINI', parent['id'])
    stock('马克杯', '', parent['id'])
    before = {path.name for path in (app.config['DATA_DIR'] / 'photos').iterdir()}
    item_count = len(client.get('/api/items').json)
    response = post_frame(client)
    assert response.status_code == 200, response.json
    body = response.json
    assert body['name'] == '读写器'
    assert body['model_visible'] is True
    assert body['missing_evidence'] == '铭牌'
    assert body['action'] == '翻过来拍铭牌'
    assert body['capture_suggested'] is False
    assert body['degraded'] == ''
    assert [match['name'] for match in body['possible_matches']] == ['读写器', '转接板', '读写器模块']
    assert body['possible_matches'][0]['id'] == exact['id']
    assert body['possible_matches'][0]['location'] == '抽屉 / 元件盒'
    assert body['possible_matches'][0]['thumbnail'] == '/photos/' + photo_id
    assert '马克杯' not in {match['name'] for match in body['possible_matches']}
    assert len(body['possible_matches']) == 3
    assert app.live_model.calls[0].prompt == PROMPT
    assert app.live_model.calls[0].images[0].exists() is False
    assert {path.name for path in (app.config['DATA_DIR'] / 'photos').iterdir()} == before
    assert not (app.config['DATA_DIR'] / 'model-output.jsonl').exists()
    assert len(client.get('/api/items').json) == item_count
    assert client.get('/api/batches').json == []


def test_model_failures_degrade_without_calling_storage(client, app, monkeypatch):
    cases = [
        (ModelError('not_configured', retryable=False), 'not_configured', message_for('not_configured')),
        (ModelError('http_500'), 'unavailable', message_for('http_500')),
        ('不是 JSON', 'unparseable', message_for('unparseable')),
        ('```json\n' + json.dumps({**HINT, 'model': '', 'model_visible': True, 'capture_suggested': 'yes'}) + '\n```',
         '', ''),
    ]
    clock = {'now': 0.0}
    app.live_gate.clock = lambda: clock['now']
    for index, (reply, degraded, action) in enumerate(cases):
        clock['now'] = index * INTERVAL_SECONDS
        app.live_model = FakeVisionModel(reply)
        response = post_frame(client)
        assert response.status_code == 200, response.json
        if degraded:
            assert response.json['degraded'] == degraded
            assert response.json['action'] == action
            assert response.json['capture_suggested'] is False
            assert response.json['possible_matches'] == []
        else:
            assert response.json['degraded'] == ''
            assert response.json['model_visible'] is False
            assert response.json['capture_suggested'] is False
            assert response.json['name'] == '读写器'


def test_timeout_discards_the_frame_instead_of_waiting(app):
    def slow(images, prompt, tokens):
        time.sleep(0.4)
        return json.dumps(HINT)

    started = time.monotonic()
    with app.app_context():
        result = describe(app.db(), jpeg(), model=FakeVisionModel(slow), timeout=0.05)
    assert time.monotonic() - started < 0.25
    assert result['degraded'] == 'timeout'
    assert result['capture_suggested'] is False
    assert result['possible_matches'] == []


def test_rate_limit_is_per_session_and_does_not_queue(app):
    started = threading.Event()
    release = threading.Event()

    def slow(images, prompt, tokens):
        started.set()
        assert release.wait(3)
        return json.dumps(HINT)

    app.live_model = FakeVisionModel(slow)
    clock = {'now': 50.0}
    app.live_gate.clock = lambda: clock['now']
    first = app.test_client()
    second = app.test_client()
    for api in (first, second):
        with api.session_transaction() as sess:
            sess['authenticated'] = True
            sess['live_session'] = 'same-session'
    holder = {}

    def run_first():
        holder['response'] = post_frame(first)

    worker = threading.Thread(target=run_first)
    worker.start()
    assert started.wait(2)
    clock['now'] += INTERVAL_SECONDS + 1
    skipped = post_frame(second)
    assert skipped.status_code == 429
    assert skipped.json['code'] == 'rate_limited'
    assert skipped.json['retry'] == 'wait'
    other = app.test_client()
    with other.session_transaction() as sess:
        sess['authenticated'] = True
        sess['live_session'] = 'other-session'
    # The other session is admitted even while this one is busy.
    # Its model call is the same fake, so release the first waiter before joining.
    release.set()
    allowed = post_frame(other)
    worker.join(3)
    assert holder['response'].status_code == 200
    assert allowed.status_code == 200
    assert len(app.live_model.calls) == 2


def test_bad_frames_are_rejected_and_not_sent_to_the_model(client, app):
    clock = {'now': 0.0}
    app.live_gate.clock = lambda: clock['now']
    png = io.BytesIO()
    Image.new('RGB', (8, 8), 'blue').save(png, 'PNG')
    rejected = post_frame(client, png.getvalue(), name='frame.png')
    assert rejected.status_code == 400
    assert rejected.json['code'] == 'invalid'
    clock['now'] += INTERVAL_SECONDS
    huge = post_frame(client, jpeg(size=(800, 600)))
    assert huge.status_code == 413
    assert huge.json['code'] == 'payload_too_large'
    clock['now'] += INTERVAL_SECONDS
    oversized = post_frame(client, b'\xff\xd8' + b'\x00' * (512 * 1024))
    assert oversized.status_code == 413
    assert app.live_model.calls == []
    anonymous = app.test_client()
    assert post_frame(anonymous).status_code == 401
