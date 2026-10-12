"""Showcase jobs and selections use synthetic images, fake masks and temporary databases."""
import base64
from concurrent.futures import ThreadPoolExecutor
import io
import json
import os
from pathlib import Path
import sys
import threading

import anyio
import httpx
from PIL import Image, ImageDraw
import pytest

from app import create_app
from inventory_mcp import InventoryClient, create_server
from showcase_processing import background_for, fill_holes, produce, variant_name, vision_mask
from test_app import app, client, location, H, payload, uid


def fake_cutter(preview, output):
    with Image.open(preview) as image:
        mask = Image.new('L', image.size)
    draw = ImageDraw.Draw(mask)
    draw.ellipse((5, 5, mask.width - 6, mask.height - 6), fill=255)
    draw.rectangle((mask.width // 2 - 3, mask.height // 2 - 3,
                    mask.width // 2 + 3, mask.height // 2 + 3), fill=0)
    mask.save(output / 'mask.png')
    return {'instance_count': 1}


@pytest.fixture
def entry(app, client, location):
    app.config['CUTOUT_PROCESSOR'] = fake_cutter
    data = {**payload(client, location), 'category': '数码设备/可穿戴', 'identity': 'confirmed'}
    result = client.post('/api/items', json=data, headers=H)
    assert result.status_code == 201
    return result.json


def state(client, entry):
    return client.get(f'/api/items/{entry["id"]}/showcase').json


def mutation(**kwargs):
    return {'operation_id': uid(), 'reason': '测试用户选择', **kwargs}


def candidate_photo(client, color='blue', kind='reference'):
    stream = io.BytesIO()
    Image.new('RGB', (32, 32), color).save(stream, 'PNG')
    route = '/api/photos' if kind == 'user' else '/api/showcase/photos/' + kind
    response = client.post(route, data={'photo': (io.BytesIO(stream.getvalue()), 'candidate.png')}, headers=H)
    assert response.status_code == 200, response.json
    photo_id = response.json['id']
    while client.application.run_photo_job():
        pass
    return photo_id


def add_reference(client, entry, **kwargs):
    return client.post(f'/api/items/{entry["id"]}/showcase/candidates', headers=H, json=mutation(
        kind='reference', photo_id=candidate_photo(client), official_source=True,
        source='品牌官网', source_url='https://brand.example/product',
        image_url='https://cdn.brand.example/product.jpg', **kwargs))


def test_order_reference_preserves_order_source_and_requires_selection(client, entry):
    before = client.get('/api/items').json
    body = mutation(kind='reference', photo_id=candidate_photo(client), official_source=False,
                    order_source={'platform': 'jd', 'order_number': '12345', 'sku': '900'},
                    source='must not be labeled as an official source',
                    source_url='https://item.jd.com/900.html',
                    image_url='https://img10.360buyimg.com/imgzone/jfs/image.jpg')
    route = f'/api/items/{entry["id"]}/showcase/candidates'
    response = client.post(route, headers=H, json=body)
    assert response.status_code == 201
    assert response.json['source'] == '京东订单 12345 / SKU 900'
    assert response.json['kind'] == 'reference'
    assert state(client, entry)['current']['kind'] == 'cutout'
    repeated = client.post(route, headers=H, json=body)
    assert repeated.headers['X-Inventory-Replayed'] == 'true'
    assert repeated.json['id'] == response.json['id']
    assert client.get('/api/items').json == before


@pytest.mark.parametrize('changes', [
    {'official_source': True},
    {'order_source': {'platform': 'jd', 'order_number': '12345'}},
    {'order_source': {'platform': 'jd', 'order_number': '../secret', 'sku': '900'}},
    {'source_url': 'https://item.jd.com/901.html'},
    {'image_url': 'https://img10.360buyimg.com.example/image.jpg'},
    {'kind': 'generated', 'generation_requested_by_user': True},
])
def test_order_reference_rejects_misleading_provenance(client, entry, changes):
    kind = changes.get('kind', 'reference')
    body = mutation(kind='reference', photo_id=candidate_photo(client, kind=kind), official_source=False,
                    order_source={'platform': 'jd', 'order_number': '12345', 'sku': '900'},
                    source_url='https://item.jd.com/900.html',
                    image_url='https://img10.360buyimg.com/imgzone/jfs/image.jpg')
    body.update(changes)
    route = f'/api/items/{entry["id"]}/showcase/candidates'
    assert client.post(route, headers=H, json=body).status_code == 400
    assert not [c for c in state(client, entry)['candidates'] if c['kind'] in ('reference', 'generated')]


def test_background_and_holes_keep_border_connected_transparency():
    assert [background_for(c) for c in ['开发板与模块/开发板', '数码', '书籍', '衣物/上装', '配饰', '厨房与餐具/水杯', '自由文本']] == [
        'dark', 'dark', 'warm', 'warm', 'warm', 'studio', 'studio']
    alpha = Image.new('L', (20, 20))
    ImageDraw.Draw(alpha).rectangle((3, 3, 16, 16), fill=255)
    ImageDraw.Draw(alpha).rectangle((7, 7, 10, 10), fill=0)
    alpha.putpixel((3, 6), 100)
    filled = fill_holes(alpha)
    assert filled.getpixel((8, 8)) == 255
    assert filled.getpixel((0, 0)) == 0
    assert filled.getpixel((3, 6)) == 100


def test_ready_variants_and_legacy_api_are_unchanged(app, client, entry):
    photo_id = entry['photos'][0]
    before = client.get('/api/items').json
    route = '/photos/' + variant_name(photo_id, 'cutout')
    fallback = client.get(route)
    assert fallback.mimetype == 'image/jpeg' and fallback.headers['Cache-Control'] == 'no-store'
    assert app.run_showcase_job() and not app.run_showcase_job()
    cutout = client.get(route)
    assert cutout.mimetype == 'image/webp'
    image = Image.open(io.BytesIO(cutout.data))
    assert image.mode == 'RGBA' and image.getpixel((0, 0))[3] == 0
    assert image.getpixel((image.width // 2, image.height // 2))[3] == 255
    jpeg = client.get('/photos/' + variant_name(photo_id, 'showcase'))
    assert jpeg.mimetype == 'image/jpeg'
    assert Image.open(io.BytesIO(jpeg.data)).size == (1024, 1024)
    view = state(client, entry)
    assert view['current']['resolved_kind'] == 'cutout'
    assert view['current']['background'] == 'dark'
    assert view['current']['confirmed_by_user'] is False
    assert view['candidates'][1]['job']['attempts'] == 1
    assert client.get('/api/items').json == before
    assert len(client.get(f'/api/items/{entry["id"]}/history').json) == 1
    # Missing products also fall back; existence of just the other file is insufficient.
    (app.config['DATA_DIR'] / 'photos' / variant_name(photo_id, 'cutout')).unlink()
    assert client.get(route).mimetype == 'image/jpeg'
    assert state(client, entry)['current']['resolved_kind'] == 'original'


@pytest.mark.parametrize('failure', ['empty', 'exception', 'missing_tool'])
def test_failure_retry_and_restart(app, client, entry, monkeypatch, failure):
    if failure == 'empty':
        app.config['CUTOUT_PROCESSOR'] = lambda *_: {'instance_count': 0}
    elif failure == 'exception':
        def broken(*_):
            raise RuntimeError('fake failure')
        app.config['CUTOUT_PROCESSOR'] = broken
    else:
        monkeypatch.setenv('INVENTORY_CUTOUT_TOOL', '/missing/vision-tool')
        app.config['CUTOUT_PROCESSOR'] = vision_mask
    assert app.run_showcase_job()
    job = state(client, entry)['candidates'][1]['job']
    assert job['status'] == ('fallback' if failure == 'empty' else 'failed')
    assert state(client, entry)['current']['fallback']
    assert client.get('/photos/' + variant_name(entry['photos'][0], 'showcase')).mimetype == 'image/jpeg'
    retry = mutation(photo_id=entry['photos'][0])
    route = f'/api/items/{entry["id"]}/showcase/retry'
    assert client.post(route, json=retry, headers=H).status_code == 202
    replay = client.post(route, json=retry, headers=H)
    assert replay.headers['X-Inventory-Replayed'] == 'true'
    with app.app_context(), app.db() as conn:
        conn.execute("UPDATE showcase_jobs SET status='running'")
    restarted = create_app(app.config['DATA_DIR'], password='test-password', testing=True, start_workers=True)
    restarted.config['CUTOUT_PROCESSOR'] = fake_cutter
    assert restarted.run_showcase_job()
    assert state(client, entry)['candidates'][1]['job']['attempts'] == 2
    # Replaying a retry cannot invalidate a successfully completed output.
    assert client.post(route, json=retry, headers=H).json['status'] == 'queued'
    assert state(client, entry)['candidates'][1]['job']['status'] == 'ready'


def test_waits_for_preview_and_runs_only_one_claim(app, client, location):
    raw = io.BytesIO()
    Image.new('RGB', (80, 60), 'red').save(raw, 'PNG')
    photo_id = client.post('/api/photos', data={'photo': (io.BytesIO(raw.getvalue()), 'p.png')}, headers=H).json['id']
    data = dict(id=uid(), operation_id=uid(), name='test', location_id=location, photos=[photo_id])
    assert client.post('/api/items', json=data, headers=H).status_code == 201
    assert not app.run_showcase_job()
    assert client.get('/photos/' + variant_name(photo_id, 'cutout')).mimetype == 'image/svg+xml'
    assert app.run_photo_job()
    entered, release = threading.Event(), threading.Event()
    def slow(preview, output):
        entered.set()
        assert release.wait(5)
        return fake_cutter(preview, output)
    app.config['CUTOUT_PROCESSOR'] = slow
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = pool.submit(app.run_showcase_job)
        try:
            assert entered.wait(5)
            assert pool.submit(app.run_showcase_job).result(timeout=5) is False
            retry = client.post(f'/api/items/{data["id"]}/showcase/retry', json=mutation(photo_id=photo_id), headers=H)
            assert retry.json['status'] == 'running'
        finally:
            release.set()
        assert pending.result(timeout=5)
    assert not app.run_showcase_job()


def test_candidates_confirm_version_receipts_and_provenance(app, client, entry):
    before = client.get('/api/items').json
    assert add_reference(client, entry).status_code == 201
    reference = state(client, entry)['candidates'][-1]
    assert reference['kind'] == 'reference' and reference['source'] == '品牌官网'
    assert state(client, entry)['current']['kind'] == 'cutout'
    route = f'/api/items/{entry["id"]}/showcase'
    selection = mutation(kind='reference', candidate_id=reference['id'], version=1)
    for unconfirmed in (None, False, 1, 'true'):
        assert client.put(route, headers=H, json={**selection, 'confirmed_by_user': unconfirmed}).status_code == 400
    selection['confirmed_by_user'] = True
    chosen = client.put(route, headers=H, json=selection)
    assert chosen.status_code == 200 and chosen.json['resolved_kind'] == 'reference'
    assert chosen.json['version'] == 2 and chosen.json['source_url'] == reference['source_url']
    assert client.put(route, headers=H, json=selection).headers['X-Inventory-Replayed'] == 'true'
    assert client.put(route, headers=H, json={**selection, 'operation_id': uid()}).status_code == 409
    generated = client.post(route + '/candidates', headers=H, json=mutation(
        kind='generated', photo_id=candidate_photo(client, 'red', 'generated'), generation_requested_by_user=True,
        source='试图抹掉生成标记', source_url='https://fake.example')).json
    assert generated['source'] == generated['label'] == 'AI 生成'
    assert generated['source_url'] is None
    adopted = client.put(route, headers=H, json=mutation(kind='generated', candidate_id=generated['id'],
        confirmed_by_user=True, version=2))
    assert adopted.json['label'] == 'AI 生成'
    original = client.put(route, headers=H, json=mutation(kind='original', photo_id=entry['photos'][0],
        confirmed_by_user=True, version=3))
    assert original.json['resolved_kind'] == 'original'
    assert app.run_showcase_job()
    assert state(client, entry)['current']['resolved_kind'] == 'original'
    assert len(state(client, entry)['history']) == 3
    assert client.get('/api/items').json == before
    assert len(client.get(f'/api/items/{entry["id"]}/history').json) == 1


def test_invalid_candidate_sources_cross_item_and_auth(app, client, entry, location):
    route = f'/api/items/{entry["id"]}/showcase'
    unlinked = candidate_photo(client)
    assert app.test_client().get(route).status_code == 401
    assert app.test_client().get('/api/items/showcases').status_code == 401
    assert app.test_client().get('/photos/' + variant_name(entry['photos'][0], 'cutout')).status_code == 401
    assert client.post(route + '/candidates', json={}, headers={**H, 'Origin': 'https://evil.example'}).status_code == 403
    for extra in ({}, {'official_source': 1}, {'official_source': True, 'source_url': 'javascript:alert(1)'},
                  {'official_source': True, 'source_url': 'https://user:pass@brand.example'}):
        assert client.post(route + '/candidates', headers=H, json=mutation(kind='reference',
            photo_id=unlinked, image_url='https://brand.example/x', source='品牌', **extra)).status_code == 400
    assert client.post(route + '/candidates', headers=H, json=mutation(kind='generated',
        photo_id=unlinked)).status_code == 400
    other = {**payload(client, location), 'identity': 'confirmed'}
    assert client.post('/api/items', json=other, headers=H).status_code == 201
    foreign = add_reference(client, other).json
    assert client.put(route, headers=H, json=mutation(kind='reference', candidate_id=foreign['id'],
        confirmed_by_user=True, version=1)).status_code == 400
    assert client.post(route + '/retry', headers=H, json=mutation(photo_id='../outside.preview.jpg')).status_code == 400
    assert client.get('/photos/' + 'f' * 64 + '.cutout.webp').status_code == 404


def test_candidate_must_be_ready_and_stays_out_of_real_photos(app, client, entry):
    raw = io.BytesIO()
    Image.new('RGB', (30, 30), 'blue').save(raw, 'PNG')
    photo_id = client.post('/api/showcase/photos/generated', data={'photo': (io.BytesIO(raw.getvalue()), 'candidate.png')}, headers=H).json['id']
    route = f'/api/items/{entry["id"]}/showcase'
    candidate = client.post(route + '/candidates', json=mutation(kind='generated', photo_id=photo_id,
        generation_requested_by_user=True), headers=H).json
    select = mutation(kind='generated', candidate_id=candidate['id'], version=1, confirmed_by_user=True)
    assert client.put(route, json=select, headers=H).status_code == 409
    assert app.run_photo_job()
    assert client.put(route, json=select, headers=H).status_code == 200
    assert app.run_showcase_job() and not app.run_showcase_job()
    with app.app_context():
        assert app.db().execute('SELECT 1 FROM showcase_jobs WHERE photo_id=?', (photo_id,)).fetchone() is None
    assert client.get('/api/items').json[0]['photos'] == entry['photos']


def test_shared_photo_background_change_and_removed_selection(app, client, entry, location):
    app.run_showcase_job()
    # Second item shares photo but uses its own CSS background.
    second = {**payload(client, location), 'category': '衣物/上装', 'identity': 'confirmed'}
    client.post('/api/items', json=second, headers=H)
    assert not app.run_showcase_job()
    assert state(client, second)['current']['background'] == 'warm'
    assert state(client, second)['candidates'][1]['job']['background'] == 'dark'
    changed = {**entry, 'category': '书籍', 'reason': 'change', 'operation_id': uid()}
    assert client.put('/api/items/' + entry['id'], json=changed, headers=H).status_code == 200
    assert app.run_showcase_job()
    assert state(client, entry)['candidates'][1]['job']['background'] == 'warm'
    changed.update(version=2, photos=[], operation_id=uid())
    assert client.put('/api/items/' + entry['id'], json=changed, headers=H).status_code == 200
    assert state(client, entry)['current']['url'] is None


def test_mcp_showcase_flow_http_only(app, client, entry):
    inventory = InventoryClient('http://inventory.test', app.config['DATA_DIR'], httpx.WSGITransport(app))
    # The test app password is explicit, rather than a file-created access code.
    (app.config['DATA_DIR'] / 'access-code.txt').write_text('test-password')
    unlinked = candidate_photo(client)
    async def flow():
        server = create_server(inventory)
        async def call(name, **args):
            return json.loads((await server.call_tool(name, args))[0].text)
        view = await call('get_showcase_candidates', item_id=entry['id'])
        assert view['current']['kind'] == 'cutout'
        args = dict(item_id=entry['id'], kind='reference', photo={'photo_id': unlinked},
                    official_source=True, source='品牌', source_url='https://brand.example/product',
                    image_url='https://brand.example/p.jpg', reason='官方候选')
        submitted = await call('submit_showcase_candidate', **args)
        assert (await call('submit_showcase_candidate', **args))['replayed']
        assert (await call('get_showcase_candidates', item_id=entry['id']))['current']['version'] == 1
        selection = dict(item_id=entry['id'], kind='reference', version=1, reason='用户明确采用',
                         confirmed_by_user=True, candidate_id=submitted['result']['id'])
        assert (await call('set_item_showcase', **selection))['result']['label'] == '参考图'
        assert (await call('set_item_showcase', **selection))['replayed']
        picture = await server.call_tool('get_showcase_image', {'item_id': entry['id']})
        assert picture.content[1].mimeType == 'image/jpeg'
        assert picture.structuredContent['kind'] == 'reference'
        assert picture.structuredContent['source_url'] == args['source_url']
        retry = dict(item_id=entry['id'], photo_id=entry['photos'][0])
        assert (await call('request_item_cutout', **retry))['result']['status'] == 'queued'
        assert (await call('request_item_cutout', **retry))['replayed']
        assert app.run_showcase_job()
        picture = await server.call_tool('get_showcase_image', {**retry, 'kind': 'cutout'})
        assert Image.open(io.BytesIO(base64.b64decode(picture.content[1].data))).size == (1024, 1024)
    try:
        anyio.run(flow)
    finally:
        inventory.close()


@pytest.mark.skipif(os.environ.get('INVENTORY_TEST_VISION') != '1' or sys.platform != 'darwin',
                    reason='opt-in local macOS Vision smoke test')
def test_real_vision(tmp_path):
    tool = Path(os.environ.get('INVENTORY_CUTOUT_TOOL', Path(__file__).resolve().parents[1] / 'scripts/cutout/bin/cutout'))
    if not tool.is_file():
        pytest.skip('compile the Swift tool first')
    photo = Image.new('RGB', (400, 300), '#e8e8e8')
    draw = ImageDraw.Draw(photo)
    draw.rounded_rectangle((95, 30, 305, 270), radius=25, fill='#186029', outline='black', width=6)
    draw.rectangle((135, 75, 265, 215), fill='#333333')
    path = tmp_path / ('a' * 64 + '.preview.jpg')
    photo.save(path, 'JPEG')
    status, result = produce(path, tmp_path, 'dark')
    assert status in ('ready', 'fallback')  # Vision may legitimately find no subject in a drawing.
    assert 'instance_count' in result
    if status == 'ready':
        assert Image.open(tmp_path / variant_name(path.name, 'cutout')).mode == 'RGBA'


@pytest.mark.parametrize('kind', ['reference', 'generated'])
@pytest.mark.parametrize('owner', ['same', 'another'])
def test_candidates_reject_any_inventory_photo(app, client, entry, location, kind, owner):
    target = entry
    if owner == 'another':
        target = {**payload(client, location), 'identity': 'confirmed', 'photos': [candidate_photo(client, 'yellow', 'user')]}
        assert client.post('/api/items', json=target, headers=H).status_code == 201
    request = mutation(kind=kind, photo_id=entry['photos'][0], official_source=True,
                       source='品牌', source_url='https://brand.example/product',
                       image_url='https://brand.example/image.png', generation_requested_by_user=True)
    response = client.post(f'/api/items/{target["id"]}/showcase/candidates', json=request, headers=H)
    assert response.status_code == 400 and '实拍' in response.json['error']
    assert len(state(client, target)['candidates']) == 2
    with app.app_context():
        assert app.db().execute('SELECT 1 FROM operations WHERE id=?', (request['operation_id'],)).fetchone() is None
    assert state(client, target)['current']['version'] == 1


def test_expired_claim_recovers_after_repeated_database_failures(app, client, entry, monkeypatch):
    import sqlite3
    import showcase_processing
    clock = [1000.0]
    monkeypatch.setattr(app.jobs, 'clock', lambda: clock[0])
    real_db = app.db
    failing = [True]
    failures = []
    class Connection:
        def __init__(self, conn):
            self.conn = conn
        def __enter__(self):
            self.conn.__enter__()
            return self
        def __exit__(self, *args):
            return self.conn.__exit__(*args)
        def __getattr__(self, name):
            return getattr(self.conn, name)
        def execute(self, sql, *args):
            if (failing[0] and sql.startswith('UPDATE showcase_jobs SET status=?')
                    and args[0][0] != 'running'):
                failures.append(sql)
                raise sqlite3.OperationalError('database is locked')
            return self.conn.execute(sql, *args)
    monkeypatch.setattr(app, 'db', lambda: Connection(real_db()))
    with pytest.raises(sqlite3.OperationalError):
        app.run_showcase_job()
    assert state(client, entry)['candidates'][1]['job']['status'] == 'running'
    # Live claims are not stolen, and uncommitted outputs are not served.
    assert not app.run_showcase_job()
    assert state(client, entry)['current']['resolved_kind'] == 'original'
    clock[0] += showcase_processing.JOB_LEASE_SECONDS + 1
    with pytest.raises(sqlite3.OperationalError):
        app.run_showcase_job()
    assert len(failures) == 2
    failing[0] = False
    assert app.run_showcase_job()
    recovered = state(client, entry)['candidates'][1]['job']
    assert recovered['status'] == 'ready' and recovered['attempts'] == 2
    assert recovered['started_at'] is None


def test_late_attempt_cannot_publish_after_lease_recovery(app, client, entry):
    entered, release = threading.Event(), threading.Event()
    calls = []
    def cutter(preview, output):
        calls.append(1)
        if len(calls) == 1:
            entered.set()
            assert release.wait(5)
            return fake_cutter(preview, output)
        return {'instance_count': 0}
    app.config['CUTOUT_PROCESSOR'] = cutter
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(app.run_showcase_job)
        try:
            assert entered.wait(5)
            with app.app_context(), app.db() as conn:
                conn.execute('UPDATE showcase_jobs SET started_at=0')
            assert pool.submit(app.run_showcase_job).result(timeout=5)
        finally:
            release.set()
        assert first.result(timeout=5)
    job = state(client, entry)['candidates'][1]['job']
    assert job['attempts'] == 2 and job['status'] == 'fallback'
    assert not (app.config['DATA_DIR'] / 'photos' / variant_name(entry['photos'][0], 'cutout')).exists()


def test_idle_showcase_worker_does_not_write_or_scan_inventory(app, client, entry, monkeypatch):
    assert app.run_showcase_job()
    original = app.db
    statements = []
    def traced():
        conn = original()
        conn.set_trace_callback(statements.append)
        return conn
    monkeypatch.setattr(app, 'db', traced)
    for _ in range(3):
        assert not app.run_showcase_job()
    assert not any('BEGIN' in sql or 'UPDATE' in sql or 'INSERT' in sql or 'FROM items' in sql for sql in statements)


def test_category_edit_consumed_during_processing_is_rediscovered(app, client, entry):
    entered, release = threading.Event(), threading.Event()
    def cutter(preview, output):
        entered.set()
        assert release.wait(5)
        return fake_cutter(preview, output)
    app.config['CUTOUT_PROCESSOR'] = cutter
    with ThreadPoolExecutor(max_workers=2) as pool:
        work = pool.submit(app.run_showcase_job)
        try:
            assert entered.wait(5)
            assert client.put('/api/items/' + entry['id'], headers=H,
                json={**entry, **mutation(), 'category': '书籍'}).status_code == 200
            assert not app.run_showcase_job()  # Consumes the edit; live claim is left alone.
        finally:
            release.set()
        assert work.result(timeout=5)
    assert app.run_showcase_job()
    assert state(client, entry)['candidates'][1]['job']['background'] == 'warm'
    assert not app.run_showcase_job()


@pytest.mark.parametrize('status', ['queued', 'failed'])
def test_idle_worker_skips_unready_previews(app, client, entry, monkeypatch, status):
    photo_id = entry['photos'][0]
    with app.app_context(), app.db() as conn:
        conn.execute('UPDATE photo_jobs SET status=? WHERE id=?', (status, photo_id))
    if status == 'queued':
        (app.config['DATA_DIR'] / 'photos' / photo_id).unlink()
    assert not app.run_showcase_job()
    original = app.db
    statements = []
    def traced():
        conn = original()
        conn.set_trace_callback(statements.append)
        return conn
    monkeypatch.setattr(app, 'db', traced)
    for _ in range(3):
        assert not app.run_showcase_job()
    assert not any('BEGIN' in sql or 'UPDATE' in sql or 'INSERT' in sql or 'FROM items' in sql for sql in statements)
    assert state(client, entry)['candidates'][1]['job']['attempts'] == 0
    with app.app_context(), app.db() as conn:
        conn.execute("UPDATE photo_jobs SET status='queued' WHERE id=?", (photo_id,))
    assert app.run_photo_job()
    assert app.run_showcase_job()


@pytest.mark.parametrize('error', [FileNotFoundError, PermissionError])
def test_subprocess_launch_errors_are_tool_missing(app, client, entry, monkeypatch, error):
    import showcase_processing
    monkeypatch.setattr(showcase_processing, 'tool_available', lambda: True)
    def unavailable(*args, **kwargs):
        raise error('tool could not be started')
    monkeypatch.setattr(showcase_processing.subprocess, 'run', unavailable)
    app.config.pop('CUTOUT_PROCESSOR')
    assert app.run_showcase_job()
    job = state(client, entry)['candidates'][1]['job']
    assert job['status'] == 'failed' and job['result']['error_code'] == 'tool_missing'
    assert app.run_showcase_job()  # At most one automatic retry, even with an executable broken tool.
    assert not app.run_showcase_job()
    assert state(client, entry)['candidates'][1]['job']['result']['auto_retry'] is True


def test_only_service_startup_cleans_abandoned_job_directories(app, tmp_path):
    folder = app.config['DATA_DIR'] / 'photos'
    stale = folder / '.showcase-job-abandoned'
    stale.mkdir()
    (stale / 'mask.png').write_bytes(b'partial result')
    outside = tmp_path / 'outside'
    outside.mkdir()
    symlink = folder / '.showcase-job-link'
    symlink.symlink_to(outside, target_is_directory=True)
    unrelated = folder / 'keep.png'
    unrelated.write_bytes(b'original')
    create_app(app.config['DATA_DIR'], password='test-password', testing=True)
    assert stale.is_dir()
    create_app(app.config['DATA_DIR'], password='test-password', testing=True, start_workers=True)
    assert not stale.exists()
    assert unrelated.read_bytes() == b'original' and symlink.is_symlink() and outside.is_dir()


def test_missing_tool_retries_when_installed_but_missing_output_does_not(app, client, entry, monkeypatch):
    import showcase_processing
    installed = [False]
    calls = []
    def pretend_vision(preview, output):
        calls.append(1)
        if not installed[0]:
            raise showcase_processing.ToolUnavailableError()
        return fake_cutter(preview, output)
    monkeypatch.setattr(showcase_processing, 'vision_mask', pretend_vision)
    monkeypatch.setattr(showcase_processing, 'tool_available', lambda: installed[0])
    app.config.pop('CUTOUT_PROCESSOR')
    assert app.run_showcase_job()
    assert state(client, entry)['candidates'][1]['job']['result']['error_code'] == 'tool_missing'
    assert not app.run_showcase_job()
    installed[0] = True
    assert app.run_showcase_job()
    assert not app.run_showcase_job()
    assert len(calls) == 2
    app.config['CUTOUT_PROCESSOR'] = lambda *_: {'instance_count': 1}  # No mask.png output.
    client.post(f'/api/items/{entry["id"]}/showcase/retry', headers=H,
                json=mutation(photo_id=entry['photos'][0]))
    assert app.run_showcase_job()
    job = state(client, entry)['candidates'][1]['job']
    assert job['result']['error_code'] == 'file_missing' and '产物缺失' in job['error']
    assert not app.run_showcase_job()


@pytest.mark.parametrize('source_kind', ['path', 'photo_id'])
def test_http_candidate_cannot_replay_forbidden_stdio_source(app, client, entry, tmp_path, monkeypatch, source_kind):
    from mcp.server.fastmcp.exceptions import ToolError
    from unittest.mock import Mock
    monkeypatch.delenv('INVENTORY_PHOTO_DIRS', raising=False)
    (app.config['DATA_DIR'] / 'access-code.txt').write_text('test-password')
    unlinked = candidate_photo(client)
    file = tmp_path / 'reference.jpg'
    file.write_bytes(client.get('/photos/' + unlinked).data)
    source = {'path': str(file)} if source_kind == 'path' else {'photo_id': unlinked}
    local = InventoryClient('http://inventory.test', app.config['DATA_DIR'], httpx.WSGITransport(app), checkout=tmp_path)
    remote = InventoryClient('http://inventory.test', app.config['DATA_DIR'], httpx.WSGITransport(app), checkout=tmp_path, http_mode=True)
    args = dict(item_id=entry['id'], kind='reference', photo=source, reason='官方候选', official_source=True,
                source='品牌', source_url='https://brand.example/product', image_url='https://brand.example/photo.jpg')
    async def flow():
        submitted = json.loads((await create_server(local).call_tool('submit_showcase_candidate', args))[0].text)
        assert not submitted['replayed']
        # A persisted receipt from stdio really exists for these identical arguments.
        assert remote.receipt(submitted['operation_id'])['replayed']
        receipt = Mock(wraps=remote.receipt)
        monkeypatch.setattr(remote, 'receipt', receipt)
        real_open = os.open
        reads = []
        def tracked_open(path, *args, **kwargs):
            if os.fspath(path) == str(file):
                reads.append(path)
            return real_open(path, *args, **kwargs)
        monkeypatch.setattr(os, 'open', tracked_open)
        with pytest.raises(ToolError, match='path 默认禁用|不接受 photo_id'):
            await create_server(remote).call_tool('submit_showcase_candidate', args)
        assert reads == []
        receipt.assert_not_called()
    try:
        anyio.run(flow)
    finally:
        local.close()
        remote.close()


@pytest.mark.parametrize('phase', ['processing', 'publication'])
def test_showcase_failure_logs_exclude_exception_messages(app, client, entry, monkeypatch, caplog, phase):
    if phase == 'processing':
        def broken(*_):
            raise RuntimeError('PRIVATE exception message')
        app.config['CUTOUT_PROCESSOR'] = broken
    else:
        original = Path.replace
        def broken(path, target):
            if path.parent.name.startswith('.showcase-job-'):
                raise OSError('PRIVATE exception message')
            return original(path, target)
        monkeypatch.setattr(Path, 'replace', broken)
    assert app.jobs.run_one('showcase')
    assert state(client, entry)['candidates'][1]['job']['status'] == 'failed'
    assert 'PRIVATE' not in caplog.text
    record = next(record for record in caplog.records if 'frames=' in record.msg)
    assert record.exc_info is None and entry['photos'][0] in caplog.text


def test_showcase_retry_exposes_public_failure_for_existing_running_job(app, client, entry):
    from inventory.models.errors import ModelError, encode_failure
    error = ModelError('network')
    with app.app_context(), app.db() as conn:
        conn.execute("INSERT INTO showcase_jobs(photo_id,status,background,error) VALUES(?,'running','studio',?)",
                     (entry['photos'][0], encode_failure(error)))
    result = client.post(f'/api/items/{entry["id"]}/showcase/retry', headers=H,
                        json=mutation(photo_id=entry['photos'][0])).json
    assert result['status'] == 'running'
    assert result['error'] == error.message and result['error_code'] == error.code
    assert result['retry'] == error.retry
