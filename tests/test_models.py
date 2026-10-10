"""Model boundary behavior without provider network or real inventory."""
import json
import io
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import threading

import pytest

from inventory.context import Context
from inventory.models.fake import FakeVisionModel
from inventory.models.errors import ModelError, encode_failure, public_failure
from inventory.models.vision import complete_json
from test_app import H, app, client, location, payload, photo, uid


@pytest.mark.parametrize('budget,timeout', [(5000, 240), (12000, 460), (24000, 860)])
def test_nonstreaming_timeout_scales_with_output_budget(monkeypatch, budget, timeout):
    from inventory.models import anthropic
    monkeypatch.setenv('INVENTORY_ANTHROPIC_API_KEY', 'fake-only')
    observed = []
    def wire(request, timeout):
        observed.append((json.loads(request.data)['max_tokens'], timeout))
        return io.BytesIO(b'{"content":[{"type":"text","text":"{}"}]}')
    monkeypatch.setattr(anthropic, '_open', wire)
    assert anthropic.AnthropicVisionModel().complete([], 'test', max_tokens=budget) == '{}'
    assert observed == [(budget, timeout)]


def test_fake_supports_order_photo_names_calls_and_json_text():
    fake = FakeVisionModel(responses=[{'a': 1}, '```json\n[2]\n```'])
    ctx = Context(None, model=fake)
    assert complete_json(ctx, [], 'one', 100) == {'a': 1}
    assert complete_json(ctx, [Path('b.jpg')], 'two', 200) == [2]
    assert [(c.prompt, c.max_tokens) for c in fake.calls] == [('one', 100), ('two', 200)]
    assert fake.calls[1].images == (Path('b.jpg'),)
    ctx.model = FakeVisionModel(by_photo={('b.jpg',): {'photo': 'b'}})
    assert complete_json(ctx, [Path('/tmp/b.jpg')], 'prompt') == {'photo': 'b'}


def test_model_calls_serialize_across_contexts():
    entered, release, second_started = threading.Event(), threading.Event(), threading.Event()
    def first(*args):
        entered.set()
        assert release.wait(5)
        assert not second_started.is_set()
        return {}
    def second(*args):
        second_started.set()
        return {}
    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(complete_json, Context(None, model=FakeVisionModel(first)), [], 'first')
        assert entered.wait(2)
        b = pool.submit(complete_json, Context(None, model=FakeVisionModel(second)), [], 'second')
        assert not second_started.wait(0.05)
        release.set()
        assert a.result(timeout=5) == b.result(timeout=5) == {}
    assert second_started.is_set()


@pytest.mark.parametrize('reason,retryable', [(reason, False) for reason in
    ('not_configured', 'invalid_url', 'http_401', 'certificate', 'truncated', 'image_limit', 'redirect')] +
    [(reason, True) for reason in ('http_429', 'http_408', 'http_503', 'timeout', 'network', 'invalid_response', 'empty_response', 'unparseable')])
def test_model_failures_have_stable_machine_fields(reason, retryable):
    error = ModelError(reason, retryable=retryable)
    assert error.code == ('model_unavailable' if retryable else 'model_rejected')
    assert error.status == 503 and error.retry == ('wait' if retryable else 'never')
    assert error.retryable is retryable
    assert error.details == {'reason': reason}
    recovered = public_failure({'error': encode_failure(error), 'status': 'failed'})
    assert recovered == {'error': error.message, 'error_code': error.code, 'retry': error.retry,
                         'details': error.details, 'status': 'failed'}


def test_new_and_legacy_failure_envelopes_do_not_require_schema_changes():
    for message in ['原有错误文字', '{broken', None]:
        assert public_failure({'error': message, 'status': 'failed'}) == {'error': message, 'status': 'failed'}
    value = public_failure({'error': encode_failure(ModelError('network'), feedback=True)})
    assert value['details'] == {'reason': 'network', 'feedback': True}
    assert value['error'].endswith('原建议与修改意见已保留，可重试或手动修改。')


@pytest.mark.parametrize('kind', ['single', 'batch', 'attributes'])
def test_every_model_path_records_invalid_json_privately(tmp_path, kind):
    import recognition
    import batches
    raw = 'PRIVATE label {broken'
    ctx = Context(None, model=FakeVisionModel(raw), data_dir=tmp_path)
    with pytest.raises(ModelError) as caught:
        if kind == 'single':
            recognition.recognize([], ctx=ctx)
        elif kind == 'batch':
            batches.recognize_groups([Path('one.jpg')], ctx=ctx)
        else:
            recognition.extract_attributes([], '书籍与资料/书籍', ctx=ctx)
    assert caught.value.details == {'reason': 'unparseable'}
    assert 'PRIVATE' not in json.dumps(caught.value.to_dict())
    lines = (tmp_path / 'model-output.jsonl').read_text().splitlines()
    assert len(lines) == 1 and json.loads(lines[0])['raw'] == raw


def test_worker_failure_survives_restart_and_meta_describes_injected_model(app, client, location):
    from app import create_app
    app.model_context.model = FakeVisionModel(ModelError('truncated', retryable=False), name='fixture-model')
    record = client.post('/api/items', json=payload(client, location), headers=H).json
    assert app.run_recognition_job()
    expected = client.get(f'/api/items/{record["id"]}/recognition').json
    assert expected['error_code'] == 'model_rejected'
    assert expected['details']['reason'] == 'truncated' and expected['retry'] == 'never'
    assert client.get('/api/meta').json['model']['name'] == 'fixture-model'
    restarted = create_app(app.config['DATA_DIR'], password='test-password', testing=True)
    other = restarted.test_client()
    other.post('/api/login', json={'password': 'test-password'}, headers=H)
    assert other.get(f'/api/items/{record["id"]}/recognition').json == expected
    evaluation = other.get(f'/api/items/{record["id"]}/completion').json['evaluation']
    assert evaluation['error_code'] == expected['error_code'] and evaluation['details'] == expected['details']


def test_batch_and_feedback_publish_codes_and_keep_legacy_messages(app, client, location):
    app.model_context.model = FakeVisionModel(ModelError('not_configured', retryable=False))
    result = client.post('/api/batches', json={'id': uid(), 'photos': [photo(client)[0]],
                         'location_id': location}, headers=H).json
    assert app.run_batch_job()
    failed = client.get('/api/batches/' + result['id']).json
    assert failed['status'] == 'failed' and failed['attempts'] == 1
    assert failed['error_code'] == 'model_rejected' and failed['retry'] == 'never'
    assert failed['error'] == ModelError('not_configured').message
    batch = client.post('/api/batches/' + result['id'] + '/manual', headers=H).json
    client.post('/api/batches/' + result['id'] + '/feedback', headers=H, json={
        'operation_id': uid(), 'version': batch['version'], 'opinion': '再核对',
        'candidate_ids': [batch['candidates'][0]['id']]})
    assert app.run_batch_job()
    job = client.get('/api/batches/' + result['id']).json['feedback'][0]
    assert job['error_code'] == failed['error_code'] and job['details']['feedback'] is True
