"""API transport regression with temporary inventory, synthetic photos and a random port."""
import io
import logging
import os
from pathlib import Path
import sys
import tempfile
import threading

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PIL import Image
from playwright.sync_api import sync_playwright, expect
from werkzeug.serving import make_server
from app import create_app
from test_app import H

CHROME = '/Users/kun/Library/Caches/ms-playwright/chromium-1234/chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing'
logging.getLogger('werkzeug').setLevel(logging.ERROR)

with tempfile.TemporaryDirectory(prefix='issue75-') as temp:
    app = create_app(Path(temp) / 'data', password='api-test', testing=True)
    client = app.test_client()
    client.post('/api/login', headers=H, json={'password':'api-test'})
    photo = io.BytesIO()
    Image.new('RGB', (200,200), '#325746').save(photo, 'JPEG')
    photo_bytes = photo.getvalue()
    photo.seek(0)
    photo_id = client.post('/api/photos', headers=H, data={'photo':(photo,'test.jpg')}).json['id']
    location_id = client.get('/api/locations').json[0]['id']
    while app.run_photo_job():
        pass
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
            page.reload()
            expect(page.locator('#view-collect')).to_be_visible()
            page.locator('nav [data-view=collect]').click()
            expect(page.locator('#batch-photo-draft img')).to_have_count(1)
            assert page.evaluate('batchUpload.id') == draft_id
            assert page.evaluate('(async()=> (await photoBytes(batchUpload.photos[0])).byteLength)()') == len(photo_bytes)
            assert not errors, errors
            browser.close()
            print('PASS: Range/QR binary responses, background/upload 401 closes all dialogs, login recovery and photo draft bytes/ID')
    finally:
        server.shutdown()
