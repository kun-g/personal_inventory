"""API transport regression with temporary inventory, synthetic photos and a random port."""
import io
import logging
import os
from pathlib import Path
import sys
import tempfile
import threading
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PIL import Image
from playwright.sync_api import sync_playwright, expect
from werkzeug.serving import make_server
from app import create_app
from inventory.models.fake import FakeVisionModel
from test_app import H

CHROME = '/Users/kun/Library/Caches/ms-playwright/chromium-1234/chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing'
logging.getLogger('werkzeug').setLevel(logging.ERROR)

with tempfile.TemporaryDirectory(prefix='issue75-') as temp:
    app = create_app(Path(temp) / 'data', password='api-test', testing=True)
    app.model_context.model = FakeVisionModel()
    client = app.test_client()
    client.post('/api/login', headers=H, json={'password':'api-test'})
    photo = io.BytesIO()
    Image.new('RGB', (200,200), '#325746').save(photo, 'JPEG')
    photo_bytes = photo.getvalue()
    photo.seek(0)
    photo_id = client.post('/api/photos', headers=H, data={'photo':(photo,'test.jpg')}).json['id']
    location_id = str(uuid.uuid4())
    assert client.post('/api/locations', headers=H, json={
        'id':location_id, 'name':'会话恢复测试位置', 'code':'AUTH79',
    }).status_code == 201
    while app.run_photo_job():
        pass
    item_id = str(uuid.uuid4())
    assert client.post('/api/items', headers=H, json={
        'id':item_id, 'operation_id':str(uuid.uuid4()), 'name':'会话恢复测试物品',
        'location_id':location_id, 'photos':[photo_id], 'precision':'exact', 'quantity':1, 'unit':'件',
    }).status_code == 201
    added_photo = io.BytesIO()
    Image.new('RGB', (160,120), '#927346').save(added_photo, 'JPEG')
    added_bytes = added_photo.getvalue()
    review_photo = io.BytesIO()
    Image.new('RGB', (120,160), '#456789').save(review_photo, 'JPEG')
    review_photo.seek(0)
    review_photo_id = client.post('/api/photos', headers=H, data={'photo':(review_photo,'review.jpg')}).json['id']
    while app.run_photo_job():
        pass
    batch_id = str(uuid.uuid4())
    assert client.post('/api/batches', headers=H, json={
        'id':batch_id, 'location_id':location_id, 'photos':[review_photo_id],
    }).status_code == 201
    candidate_id = client.post(f'/api/batches/{batch_id}/manual', headers=H).json['candidates'][0]['id']
    server = make_server('127.0.0.1', 0, app, threaded=True)
    assert server.server_port != 8765
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.environ.get('CHROME_PATH', CHROME), headless=True)
            page = browser.new_page(viewport={'width':390,'height':844})
            errors = []
            page.on('pageerror', lambda error:errors.append(str(error)))
            page.goto(f'http://127.0.0.1:{server.server_port}')

            def login(view='collect'):
                page.locator('#password').fill('api-test')
                page.locator('#login-form button').click()
                expect(page.locator('#view-' + view)).to_be_visible()

            login('batch')
            # Binary image responses remain intact, with the browser's session cookie.
            result = page.evaluate('''async ({photo, location}) => {
              const partial = await api.raw('/photos/' + photo, {headers:{Range:'bytes=0-2'}});
              const qr = await api.raw('/api/locations/' + location + '/qr');
              return {status:partial.status, bytes:(await partial.arrayBuffer()).byteLength,
                range:partial.headers.get('Content-Range'), qr:qr.headers.get('Content-Type'),
                qrBytes:(await qr.arrayBuffer()).byteLength};
            }''', {'photo':photo_id, 'location':location_id})
            assert result['status'] == 206 and result['bytes'] == 3 and result['range'].startswith('bytes 0-2/')
            assert result['qr'] == 'image/png' and result['qrBytes'] > 0
            page.locator('nav [data-view=collect]').click()
            page.locator('#batch-files').set_input_files({'name':'test.jpg','mimeType':'image/jpeg','buffer':photo_bytes})
            expect(page.locator('#batch-photo-draft img')).to_have_count(1)
            page.wait_for_function('batchUpload.photos.length === 1 && !batchBusy')
            draft_id = page.evaluate('batchUpload.id')

            # Let both readers stop while suspended, then verify they keep polling
            # after login and the inventory refresh does not replace the editor draft.
            reads = {'recognition': 0, 'completion': 0}
            def record_read(request):
                for kind in reads:
                    if request.url.endswith(f'/api/items/{item_id}/{kind}'):
                        reads[kind] += 1
            page.on('request', record_read)
            page.evaluate('id => openItem(id)', item_id)
            page.locator('#completion-panel summary').click()
            expect(page.locator('#completion-result')).to_contain_text('照片已保存')
            page.locator('#edit-name').fill('恢复轮询时保留草稿')
            page.route('**/api/categories', lambda route:route.fulfill(status=401, json={
                'error':'请登录', 'code':'auth_required', 'retry':'never', 'details':{}}))
            page.evaluate("api('/api/categories',{background:true}).catch(()=>{})")
            expect(page.locator('#login')).to_be_visible()
            page.evaluate('id => Promise.all([loadRecognition(id),loadCompletion(id)])', item_id)
            previous = dict(reads)
            current = client.get('/api/items/' + item_id).json
            assert client.put('/api/items/' + item_id, headers=H, json={
                **current, 'name':'服务器列表最新名称', 'operation_id':str(uuid.uuid4()), 'reason':'测试列表刷新',
            }).status_code == 200
            page.unroute('**/api/categories')
            login()
            expect(page.locator('#edit-name')).to_have_value('恢复轮询时保留草稿')
            page.wait_for_function("id => items.some(item=>item.id===id&&item.name==='服务器列表最新名称')", arg=item_id)
            # Observe another poll after the immediate resume read for each endpoint.
            with page.expect_request(f'**/api/items/{item_id}/recognition', timeout=6000):
                with page.expect_request(f'**/api/items/{item_id}/completion', timeout=6000):
                    page.wait_for_function('recognitionJob?.status === "queued"')
            assert all(reads[kind] >= previous[kind] + 2 for kind in reads), reads
            page.locator('#close-detail').click()

            # Background GET expiry invokes the same login transition as foreground requests.
            page.evaluate("document.getElementById('detail-dialog').showModal(); document.getElementById('location-picker-dialog').showModal()")
            expect(page.locator('dialog[open]')).to_have_count(2)
            page.route('**/api/categories', lambda route:route.fulfill(status=401, json={
                'error':'请登录', 'code':'auth_required', 'retry':'never', 'details':{}}))
            code = page.evaluate("api('/api/categories',{background:true}).catch(error=>error.code)")
            assert code == 'auth_required'
            expect(page.locator('dialog[open]')).to_have_count(0)
            expect(page.locator('#login')).to_be_visible()
            expect(page.locator('#shell')).not_to_be_visible()
            page.unroute('**/api/categories')
            login()
            expect(page.locator('dialog[open]')).to_have_count(2)
            page.locator('#location-picker-close').click()
            page.locator('#close-detail').click()
            page.locator('nav [data-view=collect]').click()
            expect(page.locator('#batch-photo-draft img')).to_have_count(1)
            assert page.evaluate('batchUpload.id') == draft_id

            # Multipart upload expiry keeps the saved local draft for explicit retry.
            page.evaluate("document.getElementById('label-dialog').showModal()")
            expect(page.locator('dialog[open]')).to_have_count(1)
            page.route('**/api/photos', lambda route:route.fulfill(status=401, json={
                'error':'请登录', 'code':'auth_required', 'retry':'never', 'details':{}}))
            envelope = page.evaluate('''async () => {
              const form = new FormData(); form.append('photo',new Blob(['synthetic']), 'test.jpg');
              try {await uploadPhotoWithProgress(form,()=>{}).promise;}
              catch(error) {return {status:error.status,code:error.code,retry:error.retry};}
            }''')
            assert envelope == {'status':401,'code':'auth_required','retry':'never'}
            expect(page.locator('dialog[open]')).to_have_count(0)
            expect(page.locator('#login')).to_be_visible()
            page.unroute('**/api/photos')
            login()
            expect(page.locator('#label-dialog')).to_be_visible()
            page.locator('#close-label').click()
            page.reload()
            expect(page.locator('#view-collect')).to_be_visible()
            page.locator('nav [data-view=collect]').click()
            expect(page.locator('#batch-photo-draft img')).to_have_count(1)
            assert page.evaluate('batchUpload.id') == draft_id
            assert page.evaluate('(async()=> (await photoBytes(batchUpload.photos[0])).byteLength)()') == len(photo_bytes)

            # Real item editor: unsaved bytes and text survive both background expiry
            # and an expired upload, then save successfully without reopening the item.
            for expired_upload in (False, True):
                edited_name = '上传失效后保留' if expired_upload else '后台失效后保留'
                new_photo_bytes = added_bytes if not expired_upload else photo_bytes
                page.evaluate('id => openItem(id)', item_id)
                page.locator('#edit-name').fill(edited_name)
                count = page.evaluate('editPhotos.length')
                page.locator('#edit-album-input').set_input_files({
                    'name':'unsaved.jpg', 'mimeType':'image/jpeg', 'buffer':new_photo_bytes})
                page.wait_for_function(f'editPhotos.length === {count + 1} && !editPhotosBusy')
                path = '**/api/photos' if expired_upload else '**/api/categories'
                page.route(path, lambda route:route.fulfill(status=401, json={
                    'error':'请登录', 'code':'auth_required', 'retry':'never', 'details':{}}))
                if expired_upload:
                    page.locator('#edit-save').click()
                else:
                    page.evaluate("api('/api/categories',{background:true}).catch(()=>{})")
                expect(page.locator('#login')).to_be_visible()
                expect(page.locator('dialog[open]')).to_have_count(0)
                page.wait_for_function('!editPhotosBusy')
                assert page.evaluate('editPhotos.length') == count + 1
                assert page.evaluate('(async()=>Array.from(new Uint8Array(await photoBytes(editPhotos.at(-1)))))()') == list(new_photo_bytes)
                page.unroute(path)
                if not expired_upload:
                    page.locator('#password').fill('wrong-password')
                    page.locator('#login-form button').click()
                    expect(page.locator('#toast')).to_have_text('访问口令不正确')
                    expect(page.locator('dialog[open]')).to_have_count(0)
                login()
                expect(page.locator('#detail-dialog')).to_be_visible()
                expect(page.locator('#edit-name')).to_have_value(edited_name)
                assert page.evaluate('(async()=>Array.from(new Uint8Array(await photoBytes(editPhotos.at(-1)))))()') == list(new_photo_bytes)
                page.locator('#edit-save').click()
                expect(page.locator('#detail-dialog')).not_to_be_visible()
                saved = client.get('/api/items/' + item_id).json
                assert saved['name'] == edited_name
                assert len(saved['photos']) == count + 1
                page.wait_for_function('editPhotos.length === 0')

            # Location inputs resume as entered, without openLocationEditor resetting them.
            page.evaluate('id => openLocationEditor(id)', location_id)
            page.locator('#location-edit-name').fill('位置修改仍保留')
            page.locator('#location-edit-code').fill('RESUME79')
            page.route('**/api/categories', lambda route:route.fulfill(status=401, json={
                'error':'请登录', 'code':'auth_required', 'retry':'never', 'details':{}}))
            page.evaluate("api('/api/categories',{background:true}).catch(()=>{})")
            expect(page.locator('dialog[open]')).to_have_count(0)
            page.unroute('**/api/categories')
            login()
            expect(page.locator('#location-edit-dialog')).to_be_visible()
            expect(page.locator('#location-edit-name')).to_have_value('位置修改仍保留')
            expect(page.locator('#location-edit-code')).to_have_value('RESUME79')
            page.locator('#location-edit-form button[type=submit]').click()
            expect(page.locator('#location-edit-dialog')).not_to_be_visible()
            saved_location = next(row for row in client.get('/api/locations').json if row['id'] == location_id)
            assert (saved_location['name'], saved_location['code']) == ('位置修改仍保留', 'RESUME79')

            # Review is suspended in place; after resuming, its ordinary closeReview
            # still captures the form, waits for IndexedDB and clears the review session.
            page.evaluate('async ids => {await loadBatchList(); await openReview(...ids)}', [batch_id,candidate_id])
            page.locator('#review-name').fill('核对修改仍保留')
            page.route('**/api/categories', lambda route:route.fulfill(status=401, json={
                'error':'请登录', 'code':'auth_required', 'retry':'never', 'details':{}}))
            page.evaluate("api('/api/categories',{background:true}).catch(()=>{})")
            expect(page.locator('dialog[open]')).to_have_count(0)
            page.unroute('**/api/categories')
            login()
            expect(page.locator('#review-dialog')).to_be_visible()
            expect(page.locator('#review-name')).to_have_value('核对修改仍保留')
            # No input event: the closeReview path must capture this final edit itself.
            page.evaluate("document.getElementById('review-name').value='关闭时完整落盘'")
            page.locator('#review-close').click()
            expect(page.locator('#review-dialog')).not_to_be_visible()
            page.wait_for_function('reviewFocus === null')
            page.wait_for_function('!reviewSyncing.size')
            assert client.get(f'/api/batches/{batch_id}').json['candidates'][0]['name'] == '关闭时完整落盘'
            assert not errors, errors
            browser.close()
            print('PASS: Range/QR, collection drafts, 401 suspension/resume, item photo bytes/text/save, upload expiry, location edits and closeReview persistence')
    finally:
        server.shutdown()
