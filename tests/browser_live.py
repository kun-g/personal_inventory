"""Live capture with Chromium's fake camera. Uses a temporary database and a fake model."""
import io
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PIL import Image
from playwright.sync_api import expect, sync_playwright
from werkzeug.serving import make_server

from app import create_app
from inventory.models.fake import FakeVisionModel

CHROME = '/Users/kun/Library/Caches/ms-playwright/chromium-1234/chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing'
H = {'X-Inventory-Client': 'web'}
HINT = {
    'name': '读写器',
    'model': 'PN532',
    'model_visible': True,
    'missing_evidence': '铭牌',
    'action': '翻过来拍铭牌',
    'capture_suggested': True,
    'seen': '正面品牌',
    'same_item': True,
}


def uid():
    return str(uuid.uuid4())


def jpeg():
    raw = io.BytesIO()
    Image.new('RGB', (80, 60), (40, 90, 70)).save(raw, 'JPEG')
    return raw.getvalue()


def exercise_link_while_upload_lags(app, port):
    """Finish links the batch while segment uploads are held, then a refresh can finish a failed link."""
    app.live_model.response = dict(HINT)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            executable_path=os.environ.get('CHROME_PATH', CHROME), headless=True,
            args=['--use-fake-device-for-media-stream', '--use-fake-ui-for-media-stream'])
        context = browser.new_context(viewport={'width': 390, 'height': 844}, permissions=['camera'])
        page = context.new_page()
        page.add_init_script("""
          window.__releaseUploads = false;
          window.__failLinks = sessionStorage.getItem('failLinks') === '1';
          const original = window.fetch.bind(window);
          window.fetch = async (url, options) => {
            const target = String(url);
            const method = String(options && options.method || 'GET').toUpperCase();
            if (target.includes('/api/live/recordings/') && (target.endsWith('/segments') || target.endsWith('/end'))) {
              while (!window.__releaseUploads) await new Promise(resolve => setTimeout(resolve, 40));
            }
            if (window.__failLinks && method === 'POST' && target.includes('/api/live/recordings/') && target.endsWith('/batch')) {
              return new Response(JSON.stringify({error: '关联失败', code: 'unavailable', retry: 'refresh', details: {}}),
                {status: 500, headers: {'content-type': 'application/json'}});
            }
            return original(url, options);
          };
        """)
        page.goto(f'http://127.0.0.1:{port}/?view=live&liveSample=400&liveSliceMs=5000')
        page.locator('#password').fill('live-test')
        page.locator('#login-form button').click()
        expect(page.locator('#view-live')).to_be_visible()
        page.wait_for_function('() => { const video = document.querySelector("#live-video"); return video && video.videoWidth > 0; }')
        expect(page.locator('#live-groups img')).to_have_count(1, timeout=8000)
        page.evaluate("""() => {
          const loc = locations.find(item => item.code === 'BOX');
          const select = document.querySelector('#live-location');
          select.value = loc.id;
          select.dispatchEvent(new Event('change', {bubbles: true}));
        }""")
        page.locator('#live-finish').click()
        expect(page.locator('#view-batch')).to_be_visible(timeout=20000)
        recording_id = page.evaluate('window.__liveRecordingId')
        deadline = time.monotonic() + 10
        linked = None
        while time.monotonic() < deadline:
            linked = page.evaluate("""async id => {
              const response = await fetch('/api/live/recordings/' + id, {headers: {'X-Inventory-Client': 'web'}});
              return response.json();
            }""", recording_id)
            if linked.get('batch_id'):
                break
            page.wait_for_timeout(200)
        assert linked['batch_id'], linked
        assert linked['backfill']['status'] == ''
        assert linked['video_ready'] is False
        page.evaluate('window.__releaseUploads = true')
        deadline = time.monotonic() + 30
        ready = None
        while time.monotonic() < deadline:
            ready = page.evaluate("""async id => {
              const response = await fetch('/api/live/recordings/' + id, {headers: {'X-Inventory-Client': 'web'}});
              return response.json();
            }""", recording_id)
            if ready['status'] == 'ready' and ready['backfill']['status'] == 'queued':
                break
            page.wait_for_timeout(400)
        else:
            raise AssertionError(ready)
        page.evaluate("sessionStorage.setItem('failLinks', '1')")
        page.goto(f'http://127.0.0.1:{port}/?view=live&liveSample=8000&liveSliceMs=5000')
        if page.locator('#login').is_visible():
            page.locator('#password').fill('live-test')
            page.locator('#login-form button').click()
        expect(page.locator('#view-live')).to_be_visible()
        page.wait_for_function('() => { const video = document.querySelector("#live-video"); return video && video.videoWidth > 0; }')
        page.locator('#live-shutter').click()
        expect(page.locator('#live-groups img')).not_to_have_count(0, timeout=8000)
        page.evaluate("""() => {
          const loc = locations.find(item => item.code === 'BOX');
          const select = document.querySelector('#live-location');
          select.value = loc.id;
          select.dispatchEvent(new Event('change', {bubbles: true}));
        }""")
        retry_id = page.evaluate('window.__liveRecordingId')
        page.locator('#live-finish').click()
        expect(page.locator('#live-backfill')).to_contain_text('刷新页面后会继续', timeout=20000)
        page.evaluate("sessionStorage.setItem('failLinks', '0'); window.__releaseUploads = true")
        page.reload()
        if page.locator('#login').is_visible():
            page.locator('#password').fill('live-test')
            page.locator('#login-form button').click()
        expect(page.locator('#shell')).to_be_visible()
        deadline = time.monotonic() + 20
        resumed = None
        while time.monotonic() < deadline:
            resumed = page.evaluate("""async id => {
              const response = await fetch('/api/live/recordings/' + id, {headers: {'X-Inventory-Client': 'web'}});
              if (!response.ok) return null;
              return response.json();
            }""", retry_id)
            if resumed and resumed.get('batch_id'):
                break
            page.wait_for_timeout(400)
        else:
            raise AssertionError(resumed)
        assert resumed['batch_id']
        browser.close()


def exercise_slice_modes(app, port):
    """Chrome's fake camera records webm. Cover timeslice concat and stop/start concat."""
    with sync_playwright() as pw:
        for mode in ('A', 'B'):
            browser = pw.chromium.launch(
                executable_path=os.environ.get('CHROME_PATH', CHROME), headless=True,
                args=['--use-fake-device-for-media-stream', '--use-fake-ui-for-media-stream'])
            page = browser.new_context(viewport={'width': 390, 'height': 844}, permissions=['camera']).new_page()
            errors = []
            page.on('pageerror', lambda error, bucket=errors: bucket.append(str(error)))
            page.goto(f'http://127.0.0.1:{port}/?view=live&liveSample=8000&liveSlice={mode}&liveSliceMs=600')
            page.locator('#password').fill('live-test')
            page.locator('#login-form button').click()
            expect(page.locator('#view-live')).to_be_visible()
            page.wait_for_function('() => { const video = document.querySelector("#live-video"); return video && video.videoWidth > 0; }')
            expect(page.locator('#live-record-status')).to_contain_text('录制', timeout=8000)
            deadline = time.monotonic() + 20
            ready = None
            while time.monotonic() < deadline:
                ready = page.evaluate('''async mode => {
                  const id = window.__liveRecordingId;
                  if (!id) return null;
                  const response = await fetch('/api/live/recordings/' + id, {headers: {'X-Inventory-Client': 'web'}});
                  if (!response.ok) return null;
                  const body = await response.json();
                  return body.received && body.received.length >= 2 && body.slice_mode === mode ? body : null;
                }''', mode)
                if ready:
                    break
                page.wait_for_timeout(400)
            else:
                raise AssertionError(mode + ' ' + page.locator('#live-record-status').inner_text() + ' ' + str(errors))
            pending = page.evaluate('() => LiveRecorder.finish()')
            assert pending == 0, page.locator('#live-record-status').inner_text()
            recording_id = page.evaluate('window.__liveRecordingId')
            with app.app_context():
                row = app.db().execute('SELECT status, slice_mode FROM live_recordings WHERE id=?', (recording_id,)).fetchone()
            assert row['slice_mode'] == mode
            if mode == 'A':
                assert row['status'] == 'ready', row['status']
            else:
                assert row['status'] in ('ready', 'concat_failed')
            assert page.evaluate('() => LiveRecorder.pendingCount()') == 0
            assert errors == [], errors
            browser.close()


with tempfile.TemporaryDirectory() as temp:
    app = create_app(Path(temp) / 'data', password='live-test', testing=True)
    app.model_context.model = FakeVisionModel(lambda paths, prompt, tokens: {'name': '读写器', 'model': 'PN532', 'category': '工具'})
    app.live_model = FakeVisionModel(HINT)
    seed = app.test_client()
    assert seed.post('/api/login', json={'password': 'live-test'}, headers=H).status_code == 200
    parent = dict(id=uid(), code='DR', name='抽屉')
    child = dict(id=uid(), code='BOX', name='元件盒', parent_id=parent['id'])
    assert seed.post('/api/locations', json=parent, headers=H).status_code == 201
    assert seed.post('/api/locations', json=child, headers=H).status_code == 201
    photo = seed.post('/api/photos', data={'photo': (io.BytesIO(jpeg()), 'stock.jpg')}, headers=H)
    assert photo.status_code == 200
    while app.run_photo_job():
        pass
    item = dict(id=uid(), operation_id=uid(), name='读写器', model='PN532', location_id=child['id'],
                precision='exact', quantity=1, unit='件', photos=[photo.json['id']])
    assert seed.post('/api/items', json=item, headers=H).status_code == 201
    server = make_server('127.0.0.1', 0, app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            executable_path=os.environ.get('CHROME_PATH', CHROME), headless=True,
            args=['--use-fake-device-for-media-stream', '--use-fake-ui-for-media-stream'])
        context = browser.new_context(viewport={'width': 390, 'height': 844}, permissions=['camera'])
        page = context.new_page()
        page.add_init_script("""
          window.__spoken = [];
          const synth = window.speechSynthesis;
          synth.speak = utterance => window.__spoken.push(String(utterance && utterance.text || ''));
        """)
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.goto(f'http://127.0.0.1:{server.server_port}/?view=live&liveSample=400&liveSpeech=1')
        page.locator('#password').fill('live-test')
        page.locator('#login-form button').click()
        expect(page.locator('#view-live')).to_be_visible()
        page.wait_for_function('() => { const video = document.querySelector("#live-video"); return video && video.videoWidth > 0; }')
        expect(page.locator('#live-record-status')).to_contain_text('录制', timeout=8000)
        expect(page.locator('#live-overlay')).to_contain_text('读写器 ✓')
        expect(page.locator('#live-overlay')).to_contain_text('翻过来拍铭牌')
        expect(page.locator('#live-matches')).to_contain_text('读写器')
        expect(page.locator('#live-matches')).to_contain_text('元件盒')
        page.wait_for_function('''() => {
          const status = document.querySelector('#live-record-status').textContent || '';
          if (!status.includes('录制')) return false;
          const note = document.querySelector('#live-speech-note');
          const held = note && note.textContent.includes('语音播报');
          if (held) return window.__spoken.length === 0;
          return window.__spoken.length === 1;
        }''')
        if page.evaluate('window.__spoken.length') == 1:
            page.wait_for_timeout(3500)
            assert page.evaluate('window.__spoken.length') == 1
            assert '读写器' in page.evaluate('window.__spoken[0]')
        else:
            expect(page.locator('#live-speech-note')).to_contain_text('语音播报')
            expect(page.locator('#live-speech')).not_to_be_checked()
        expect(page.locator('#live-groups img')).to_have_count(1)
        expect(page.locator('#live-count')).to_have_text('当前 1 件 · 1 张')
        expect(page.locator('#live-flash')).to_contain_text('已抓拍 · 第 1 件 · 共 1 张')
        app.live_model.response = {**HINT, 'action': '再拍侧面'}
        expect(page.locator('#live-overlay')).to_contain_text('再拍侧面', timeout=8000)
        expect(page.locator('#live-groups img')).to_have_count(1)
        page.locator('#live-shutter').click()
        expect(page.locator('#live-groups img')).to_have_count(2)
        page.locator('#live-groups button').first.click()
        expect(page.locator('#live-groups img')).to_have_count(1)
        page.locator('#live-close').click()
        expect(page.locator('#view-collect')).to_be_visible()
        assert page.evaluate('() => !document.querySelector("#live-video").srcObject')
        paste = {**HINT, 'name': '牙膏', 'model': '', 'model_visible': False, 'missing_evidence': '背面规格',
                 'action': '翻到背面', 'capture_suggested': False, 'seen': '正面品牌', 'same_item': True}
        app.live_model.response = paste
        page.locator('#open-live').click()
        expect(page.locator('#view-live')).to_be_visible()
        expect(page.locator('#live-groups img')).to_have_count(1)
        page.wait_for_function('() => { const video = document.querySelector("#live-video"); return video && video.videoWidth > 0; }')
        expect(page.locator('#live-groups img')).to_have_count(2, timeout=8000)
        expect(page.locator('#live-count')).to_have_text('当前 2 件 · 2 张')
        expect(page.locator('#live-flash')).to_contain_text('已抓拍 · 第 2 件 · 共 2 张')
        page.wait_for_timeout(2500)
        expect(page.locator('#live-groups img')).to_have_count(2)
        app.live_model.response = {**paste, 'name': '黑人牙膏', 'seen': '背面规格', 'same_item': True}
        expect(page.locator('#live-groups img')).to_have_count(3, timeout=8000)
        expect(page.locator('#live-groups h3')).to_have_count(2)
        expect(page.locator('#live-groups h3').nth(1)).to_contain_text('黑人牙膏')
        app.live_model.response = {**paste, 'name': '牙膏', 'seen': '侧面日期', 'same_item': True}
        expect(page.locator('#live-groups img')).to_have_count(4, timeout=8000)
        expect(page.locator('#live-count')).to_have_text('当前 2 件 · 4 张')
        expect(page.locator('#live-flash')).to_contain_text('已抓拍 · 第 2 件 · 共 4 张')
        expect(page.locator('#live-groups h3')).to_have_count(2)
        capped = len(app.live_model.calls)
        app.live_model.response = {**paste, 'name': '高露洁', 'seen': '底部批号', 'same_item': True}

        def wait_until_calls(timeout_ms=8000):
            waited = 0
            while waited <= timeout_ms:
                if len(app.live_model.calls) > capped:
                    return
                page.wait_for_timeout(200)
                waited += 200
            raise AssertionError('timed out waiting for another live hint')

        wait_until_calls()
        page.wait_for_timeout(1200)
        expect(page.locator('#live-groups img')).to_have_count(4)
        expect(page.locator('#live-groups h3')).to_have_count(2)
        page.evaluate("""() => {
          const loc = locations.find(item => item.code === 'BOX');
          const select = document.querySelector('#live-location');
          select.value = loc.id;
          select.dispatchEvent(new Event('change', {bubbles: true}));
        }""")
        submitted = []

        def batch_response(route):
            if route.request.method != 'POST' or not route.request.url.endswith('/api/batches'):
                return route.continue_()
            submitted.append(route.request.post_data_json)
            if len(submitted) == 1:
                assert route.fetch().status == 201
                route.abort()
            else:
                route.continue_()

        page.route('**/api/batches', batch_response)
        page.locator('#live-finish').click()
        expect(page.locator('#live-status')).to_contain_text('草稿已保留')
        page.locator('#live-finish').click()
        expect(page.locator('#view-batch')).to_be_visible()
        assert len(submitted) == 2 and submitted[0]['id'] == submitted[1]['id']
        assert submitted[0]['photo_notes'] == submitted[1]['photo_notes']
        assert '读写器' in submitted[0]['note']
        assert '黑人牙膏' in submitted[0]['note']
        assert '信息够了' not in submitted[0]['note']
        assert '够用了' not in submitted[0]['note']
        photo_notes = ' '.join(submitted[0]['photo_notes'].values())
        assert '读写器' in photo_notes
        assert '已看到' in photo_notes
        assert '信息够了' not in photo_notes
        assert '够用了' not in photo_notes
        assert '翻过来拍铭牌' not in photo_notes
        batches = page.evaluate('() => api("/api/batches")')
        assert len(batches) == 1
        replay = page.evaluate("""batch => api('/api/batches', {method: 'POST', body: {
          id: batch.id, location_id: batch.location_id, photos: batch.photos,
          note: batch.note, photo_notes: batch.photo_notes}})""", batches[0])
        assert replay['id'] == batches[0]['id']
        assert len(page.evaluate('() => api("/api/batches")')) == 1
        assert page.evaluate('() => !document.querySelector("#live-video").srcObject')
        page.evaluate('switchView("live")')
        page.wait_for_function('() => { const video = document.querySelector("#live-video"); return video && video.videoWidth > 0; }')
        page.set_default_timeout(120000)
        page.evaluate("""async () => {
          const hint = {name: '螺丝', model_visible: false, missing_evidence: '', action: '拍全', degraded: '', capture_suggested: false};
          const limit = batchPhotoLimit();
          for (let i = 0; i < limit; i++) {
            const before = livePhotos().length;
            await rememberLiveStill(hint);
            if (i + 1 < limit && livePhotos().length !== before + 1) throw new Error('抓拍没有增加');
          }
        }""")
        page.set_default_timeout(30000)
        assert page.evaluate('livePhotos().length') < page.evaluate('batchPhotoLimit()')
        expect(page.locator('#live-status')).to_contain_text('新的一批')
        rotated = page.evaluate("""async () => {
          const response = await fetch('/api/live/recordings/' + window.__liveRecordingId, {headers: {'X-Inventory-Client': 'web'}});
          return response.json();
        }""")
        assert rotated['batch_id'] and rotated['batch_ids'] == [rotated['batch_id']]
        page.evaluate("""() => rememberLiveStill({name: '螺丝', model_visible: false, missing_evidence: '', action: '再来一张', degraded: '', capture_suggested: false})""")
        expect(page.locator('#live-groups img')).to_have_count(1)
        app.live_model.response = {**HINT, 'name': '新零件', 'action': '拍标签', 'capture_suggested': True}
        page.evaluate('resetLiveItem()')
        expect(page.locator('#live-overlay')).to_contain_text('新零件', timeout=8000)

        def wait_until(predicate, timeout_ms=8000):
            waited = 0
            while waited <= timeout_ms:
                if predicate():
                    return
                page.wait_for_timeout(200)
                waited += 200
            raise AssertionError('timed out waiting for a live hint')

        marked = len(app.live_model.calls)
        wait_until(lambda: any('前面几帧已经看到' in call.prompt and '新零件' in call.prompt
                               for call in app.live_model.calls[marked:]))
        app.live_model.response = {**HINT, 'name': '', 'action': '', 'missing_evidence': '', 'seen': '', 'capture_suggested': False, 'same_item': True}
        page.wait_for_function('() => !liveHinting')
        expect(page.locator('#live-next')).to_have_text('下一件')
        held = page.evaluate('livePhotos().length')
        page.locator('#live-next').click()
        expect(page.locator('#live-overlay')).to_have_text('下一件：把物品拿到画面中央')
        cleared = len(app.live_model.calls)
        wait_until(lambda: any('前面几帧已经看到' not in call.prompt for call in app.live_model.calls[cleared:]))
        assert page.evaluate('livePhotos().length') == held
        page.evaluate('() => window.ClientLog ? window.ClientLog.flush() : null')
        page.locator('#logout').click()
        expect(page.locator('#login')).to_be_visible()
        assert page.evaluate('() => !document.querySelector("#live-video").srcObject')

        def deny_hint(route):
            route.fulfill(status=401, content_type='application/json',
                          body='{"error":"请重新登录","code":"auth_required","retry":"refresh","details":{}}')

        page.route('**/api/live/hints', deny_hint)
        page.locator('#password').fill('live-test')
        page.locator('#login-form button').click()
        page.wait_for_function('() => { const video = document.querySelector("#live-video"); return video && video.videoWidth > 0; }')
        expect(page.locator('#login')).to_be_visible(timeout=10000)
        assert page.evaluate('() => !document.querySelector("#live-video").srcObject')
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        assert errors == [], errors
        browser.close()
    exercise_slice_modes(app, server.server_port)
    exercise_link_while_upload_lags(app, server.server_port)
    from inventory.activity import render_timeline
    with app.app_context():
        linked = app.db().execute(
            "SELECT id FROM live_recordings WHERE batch_id IS NOT NULL AND batch_id != '' ORDER BY updated_at").fetchall()
    assert linked, '边拍边录没有关联批次'
    timelines = [render_timeline(Path(temp) / 'data', recording_id=row['id']) for row in linked]
    combined = '\n'.join(timelines)

    def at(text, label):
        token = f'  {label}'
        index = text.find(token)
        assert index >= 0, label + '\n' + text
        return index

    # The last linked recording can be the refresh retry, which does not flush
    # client logs. Order is checked on the recording that actually has each pair.
    # armFinish posts /end without waiting, so the batch link can land before /end.
    captured = next((text for text in timelines if '  抓拍' in text and '  结束' in text), '')
    assert captured, '边拍边录没有抓拍和结束\n' + combined
    assert at(captured, '开始录像') < at(captured, '抓拍') < at(captured, '结束'), captured
    ended = next((text for text in timelines if '  片段' in text and '  /end' in text), '')
    assert ended, '边拍边录没有片段和 /end\n' + combined
    assert at(ended, '片段') < at(ended, '/end'), ended
    filled = next((text for text in timelines if '  关联批次' in text and '  补漏任务' in text), '')
    assert filled, '边拍边录没有关联后的补漏\n' + combined
    assert at(filled, '关联批次') < at(filled, '补漏任务'), filled
    lowered = combined.lower()
    assert 'live-test' not in lowered and 'password' not in lowered and 'cookie' not in lowered
    server.shutdown()
print('browser_live ok')
