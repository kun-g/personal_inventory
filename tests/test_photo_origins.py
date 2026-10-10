"""Photo provenance is immutable across intake, candidates, history and retries."""
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import json
import sqlite3

import anyio
import httpx
from PIL import Image
import pytest

from app import create_app
from inventory_mcp import InventoryClient, create_server
from test_app import app, client, location, H, payload, uid
from test_showcase import entry, mutation, state


def image_bytes():
    data = io.BytesIO()
    Image.new('RGB', (29, 31), '#8963ab').save(data, 'PNG')
    return data.getvalue()


def upload(client, origin, raw=None):
    route = '/api/photos' if origin == 'user' else '/api/showcase/photos/' + origin
    return client.post(route, data={'photo': (io.BytesIO(raw or image_bytes()), 'photo.png')}, headers=H)


def candidate(client, entry, photo_id, kind):
    return client.post(f'/api/items/{entry["id"]}/showcase/candidates', headers=H, json=mutation(
        kind=kind, photo_id=photo_id, official_source=True, generation_requested_by_user=True,
        source='品牌', source_url='https://brand.example/product', image_url='https://brand.example/photo.png'))


@pytest.mark.parametrize('kind', ['reference', 'generated'])
@pytest.mark.parametrize('use', ['unlinked', 'failed_preview', 'batch', 'history', 'legacy_preview', 'legacy_history', 'legacy_batch_candidate'])
def test_all_user_photos_rejected_as_candidates(app, client, entry, location, kind, use):
    photo_id = upload(client, 'user').json['id']
    if use == 'failed_preview':
        with app.app_context(), app.db() as conn:
            conn.execute("UPDATE photo_jobs SET status='failed' WHERE id=?", (photo_id,))
    if use in ('batch', 'legacy_batch_candidate'):
        batch = client.post('/api/batches', headers=H, json=dict(id=uid(), location_id=location, photos=[photo_id])).json
        manual = client.post(f'/api/batches/{batch["id"]}/manual', headers=H)
        assert manual.status_code == 200 and manual.json['candidates'][0]['photos'] == [photo_id]
    if use in ('history', 'legacy_history'):
        # The photo appears only in before_json after this edit; no current item owns it.
        added = client.put('/api/items/' + entry['id'], headers=H,
                           json={**entry, **mutation(), 'photos': [photo_id]}).json
        removed = client.put('/api/items/' + entry['id'], headers=H,
                             json={**added, **mutation(), 'photos': entry['photos']})
        assert removed.status_code == 200
    if use.startswith('legacy_'):
        while app.run_photo_job():
            pass
        with app.app_context(), app.db() as conn:
            conn.execute('DELETE FROM photo_jobs WHERE id=?', (photo_id,))
            if use == 'legacy_batch_candidate':
                conn.execute("UPDATE batches SET photos='[]' WHERE id=?", (batch['id'],))
        if use != 'legacy_preview':
            for file in (app.config['DATA_DIR'] / 'photos').glob(photo_id[:64] + '.*'):
                file.unlink()
    response = candidate(client, entry, photo_id, kind)
    assert response.status_code == 400
    # Re-uploading the same bytes through the dedicated endpoint cannot reclassify them,
    # even when only a legacy batch candidate or historical snapshot retains the id.
    response = upload(client, kind)
    assert response.status_code == 400 and '来源' in response.json['error']
    assert all(c['kind'] in ('original', 'cutout') for c in state(client, entry)['candidates'])


@pytest.mark.parametrize('kind', ['reference', 'generated'])
@pytest.mark.parametrize('submitted', [False, True])
def test_non_user_photo_cannot_enter_inventory_or_batches(app, client, entry, location, kind, submitted):
    response = upload(client, kind)
    assert response.status_code == 200
    photo_id = response.json['id']
    if submitted:
        assert candidate(client, entry, photo_id, kind).status_code == 201
    before = client.get('/api/items').json
    data = {**payload(client, location), 'photos': [photo_id], 'reason': '测试来源边界'}
    for route in ('/api/items', '/api/agent/items'):
        rejected = client.post(route, headers=H, json=data)
        assert rejected.status_code == 400 and '实拍' in rejected.json['error']
    assert client.put('/api/items/' + entry['id'], headers=H,
                      json={**entry, **mutation(), 'photos': [photo_id]}).status_code == 400
    for route in ('/api/batches', '/api/agent/batches'):
        rejected = client.post(route, headers=H, json=dict(id=uid(), location_id=location,
            photos=[photo_id], **mutation()))
        assert rejected.status_code == 400 and '实拍' in rejected.json['error']
    assert upload(client, 'user').status_code == 400
    assert upload(client, 'generated' if kind == 'reference' else 'reference').status_code == 400
    repeated = upload(client, kind).json
    assert {k: repeated[k] for k in ('id', 'original')} == {k: response.json[k] for k in ('id', 'original')}
    assert repeated['job']['id'] == response.json['job']['id']  # Same durable job, current status.
    assert client.get('/api/items').json == before
    assert client.get('/api/batches').json == []
    with app.app_context():
        assert app.db().execute('SELECT origin FROM photo_jobs WHERE id=?', (photo_id,)).fetchone()[0] == kind
        assert app.db().execute('SELECT 1 FROM operations WHERE id=?', (data['operation_id'],)).fetchone() is None


@pytest.mark.parametrize('kind', ['reference', 'generated'])
def test_legacy_candidate_is_rejected_even_with_user_metadata(app, client, entry, location, kind):
    photo_id = upload(client, 'user').json['id']
    # Existing PR data used the ordinary upload route for both kinds; never relabel it.
    with app.app_context(), app.db() as conn:
        conn.execute('INSERT INTO showcase_candidates VALUES(?,?,?,?,?,?,?,?,?)',
                     (uid(), entry['id'], kind, photo_id, None, None, kind, '', '2026-01-01'))
    data = {**payload(client, location), 'photos': [photo_id]}
    response = client.post('/api/items', json=data, headers=H)
    assert response.status_code == 400 and '实拍' in response.json['error']
    assert upload(client, 'user').status_code == 400
    assert candidate(client, entry, photo_id, kind).status_code == 400


@pytest.mark.parametrize('kind', ['reference', 'generated'])
def test_revert_cannot_restore_candidate_as_real_photo(app, client, entry, kind):
    photo_id = upload(client, kind).json['id']
    assert candidate(client, entry, photo_id, kind).status_code == 201
    with app.app_context(), app.db() as conn:
        history_id = conn.execute('INSERT INTO history(item_id,before_json,after_json,reason,created_at) VALUES(?,?,?,?,?)',
            (entry['id'], json.dumps({**entry, 'photos': [photo_id]}), json.dumps(entry), '旧库编辑', '2026-01-01')).lastrowid
    request = mutation(version=entry['version'], history_id=history_id)
    rejected = client.post('/api/items/' + entry['id'] + '/revert', headers=H, json=request)
    assert rejected.status_code == 400 and '实拍' in rejected.json['error']
    assert client.get('/api/items').json == [entry]
    with app.app_context():
        assert app.db().execute('SELECT 1 FROM operations WHERE id=?', (request['operation_id'],)).fetchone() is None


@pytest.mark.parametrize('kind', ['reference', 'generated'])
@pytest.mark.parametrize('route', ['web', 'agent'])
def test_stored_batch_candidates_revalidated_before_commit(app, client, entry, location, kind, route):
    photo_id = upload(client, kind).json['id']
    assert candidate(client, entry, photo_id, kind).status_code == 201
    batch = client.post('/api/batches', headers=H, json=dict(id=uid(), photos=entry['photos'], location_id=location)).json
    batch = client.post(f'/api/batches/{batch["id"]}/manual', headers=H).json
    row = {**batch['candidates'][0], 'photos': [photo_id], 'selected': True}
    # Represent an already persisted draft from before provenance enforcement.
    with app.app_context(), app.db() as conn:
        conn.execute('UPDATE batches SET photos=?,candidates=? WHERE id=?',
                     (json.dumps([photo_id]), json.dumps([row]), batch['id']))
        before_history = conn.execute('SELECT count(*) FROM history').fetchone()[0]
    data = mutation(version=batch['version'], candidates=[row], candidate_ids=[row['id']])
    url = f'/api/{"agent/" if route == "agent" else ""}batches/{batch["id"]}/commit'
    rejected = client.post(url, headers=H, json=data)
    assert rejected.status_code == 400 and '实拍' in rejected.json['error']
    assert client.put(f'/api/batches/{batch["id"]}', headers=H, json=data).status_code == 400
    with app.app_context():
        assert app.db().execute('SELECT count(*) FROM history').fetchone()[0] == before_history
        assert app.db().execute('SELECT 1 FROM items WHERE id=?', (row['id'],)).fetchone() is None
        assert app.db().execute('SELECT 1 FROM operations WHERE id=?', (data['operation_id'],)).fetchone() is None
    assert client.get('/api/batches/' + batch['id']).json['version'] == batch['version']


def test_origin_migration_and_legacy_preview_compatibility(tmp_path):
    from inventory.db import migrate
    from test_migrations import assert_rejected_unchanged, assert_baseline
    data = tmp_path / 'legacy'
    folder = data / 'photos'
    folder.mkdir(parents=True)
    raw = image_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    photo_id = digest + '.preview.jpg'
    (folder / (digest + '.png')).write_bytes(raw)
    with sqlite3.connect(data / 'inventory.sqlite3') as conn:
        conn.execute('CREATE TABLE photo_jobs(id TEXT PRIMARY KEY, original TEXT NOT NULL, status TEXT NOT NULL, error TEXT, attempts INTEGER NOT NULL DEFAULT 0)')
        conn.execute('INSERT INTO photo_jobs(id,original,status) VALUES(?,?,?)', (photo_id, digest + '.png', 'queued'))
    assert_rejected_unchanged(data)
    migrate(data / 'inventory.sqlite3', legacy=True)
    assert_baseline(data / 'inventory.sqlite3')
    for _ in range(2):
        app = create_app(data, password='test-password', testing=True)
        with app.app_context():
            row = app.db().execute('SELECT origin,status FROM photo_jobs WHERE id=?', (photo_id,)).fetchone()
            assert tuple(row) == ('user', 'queued')
    assert app.run_photo_job()
    with app.app_context(), app.db() as conn:
        conn.execute('DELETE FROM photo_jobs WHERE id=?', (photo_id,))
    client = app.test_client()
    client.post('/api/login', headers=H, json={'password': 'test-password'})
    loc = dict(id=uid(), code='LEGACY', name='旧库存')
    assert client.post('/api/locations', headers=H, json=loc).status_code == 201
    response = client.post('/api/items', headers=H,
        json=dict(id=uid(), operation_id=uid(), location_id=loc['id'], photos=[photo_id], identity='confirmed'))
    assert response.status_code == 201
    assert upload(client, 'reference').status_code == 400


def test_simultaneous_uploads_cannot_assign_two_origins(app):
    def request(origin):
        client = app.test_client()
        client.post('/api/login', json={'password': 'test-password'}, headers=H)
        return origin, upload(client, origin)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(request, ('user', 'generated')))
    assert sorted(r.status_code for _, r in results) == [200, 400]
    winner, result = next((origin, r) for origin, r in results if r.status_code == 200)
    with app.app_context():
        assert app.db().execute('SELECT origin FROM photo_jobs WHERE id=?', (result.json['id'],)).fetchone()[0] == winner


@pytest.mark.parametrize('kind', ['reference', 'generated'])
def test_mcp_submits_with_dedicated_origin(app, client, entry, kind):
    (app.config['DATA_DIR'] / 'access-code.txt').write_text('test-password')
    inventory = InventoryClient('http://inventory.test', app.config['DATA_DIR'], httpx.WSGITransport(app), http_mode=True)
    async def flow():
        server = create_server(inventory)
        args = dict(item_id=entry['id'], kind=kind, photo={'base64': base64.b64encode(image_bytes()).decode()},
                    reason='候选', official_source=True, generation_requested_by_user=True, source='品牌',
                    source_url='https://brand.example/product', image_url='https://brand.example/photo.png')
        result = json.loads((await server.call_tool('submit_showcase_candidate', args))[0].text)
        assert result['result']['kind'] == kind and not result['replayed']
        assert json.loads((await server.call_tool('submit_showcase_candidate', args))[0].text)['replayed']
        return result['result']['photo_id']
    try:
        photo_id = anyio.run(flow)
    finally:
        inventory.close()
    with app.app_context():
        assert app.photo_origin(photo_id) == kind
    other = 'generated' if kind == 'reference' else 'reference'
    assert candidate(client, entry, photo_id, other).status_code == 400
    assert upload(client, 'user').status_code == 400


def test_dedicated_upload_auth_and_origin_cannot_be_supplied_on_user_route(app, client):
    assert upload(app.test_client(), 'generated').status_code == 401
    assert client.post('/api/showcase/photos/reference').status_code == 403
    assert upload(client, 'anything').status_code == 400
    response = client.post('/api/photos', headers=H,
        data={'origin': 'generated', 'photo': (io.BytesIO(image_bytes()), 'photo.png')})
    assert response.status_code == 200
    with app.app_context():
        assert app.photo_origin(response.json['id']) == 'user'
