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


def add_reference(client, entry, **kwargs):
    return client.post(f'/api/items/{entry["id"]}/showcase/candidates', headers=H, json=mutation(
        kind='reference', photo_id=entry['photos'][0], official_source=True,
        source='品牌官网', source_url='https://brand.example/product',
        image_url='https://cdn.brand.example/product.jpg', **kwargs))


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
    restarted = create_app(app.config['DATA_DIR'], password='test-password', testing=True)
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
        kind='generated', photo_id=entry['photos'][0], generation_requested_by_user=True,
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
    assert app.test_client().get(route).status_code == 401
    assert app.test_client().get('/api/items/showcases').status_code == 401
    assert app.test_client().get('/photos/' + variant_name(entry['photos'][0], 'cutout')).status_code == 401
    assert client.post(route + '/candidates', json={}, headers={**H, 'Origin': 'https://evil.example'}).status_code == 403
    for extra in ({}, {'official_source': 1}, {'official_source': True, 'source_url': 'javascript:alert(1)'},
                  {'official_source': True, 'source_url': 'https://user:pass@brand.example'}):
        assert client.post(route + '/candidates', headers=H, json=mutation(kind='reference',
            photo_id=entry['photos'][0], image_url='https://brand.example/x', source='品牌', **extra)).status_code == 400
    assert client.post(route + '/candidates', headers=H, json=mutation(kind='generated',
        photo_id=entry['photos'][0])).status_code == 400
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
    photo_id = client.post('/api/photos', data={'photo': (io.BytesIO(raw.getvalue()), 'candidate.png')}, headers=H).json['id']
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
    async def flow():
        server = create_server(inventory)
        async def call(name, **args):
            return json.loads((await server.call_tool(name, args))[0].text)
        view = await call('get_showcase_candidates', item_id=entry['id'])
        assert view['current']['kind'] == 'cutout'
        args = dict(item_id=entry['id'], kind='reference', photo={'photo_id': entry['photos'][0]},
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
        assert picture[0].mimeType == 'image/jpeg'
        retry = dict(item_id=entry['id'], photo_id=entry['photos'][0])
        assert (await call('request_item_cutout', **retry))['result']['status'] == 'queued'
        assert (await call('request_item_cutout', **retry))['replayed']
        assert app.run_showcase_job()
        picture = await server.call_tool('get_showcase_image', {**retry, 'kind': 'cutout'})
        assert Image.open(io.BytesIO(base64.b64decode(picture[0].data))).size == (1024, 1024)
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
