"""Mobile location management regression on a temporary server; never accesses real inventory."""
import os
import io
from pathlib import Path
import sys
import tempfile
import threading
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from playwright.sync_api import sync_playwright, expect
from PIL import Image
from werkzeug.serving import make_server
from app import create_app
from locations import CARRY, UNLOCATED

CHROME = '/Users/kun/Library/Caches/ms-playwright/chromium-1234/chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing'
H = {'X-Inventory-Client': 'web'}

with tempfile.TemporaryDirectory() as temp:
    app = create_app(Path(temp) / 'data', password='browser-test', testing=True)
    client = app.test_client()
    client.post('/api/login', headers=H, json={'password': 'browser-test'})
    def create(code, parent=None):
        return client.post('/api/locations', headers=H, json=dict(
            id=str(uuid.uuid4()), code=code, name=code, parent_id=parent)).json
    parent = create('CABINET')
    box = create('BOX', parent['id'])
    system = next(l for l in client.get('/api/locations').json if l['id'] == CARRY)
    unlocated = next(l for l in client.get('/api/locations').json if l['id'] == UNLOCATED)
    # A previous version could rename the system code; filtering must use identity even then.
    with app.app_context(), app.db() as conn:
        conn.execute('UPDATE locations SET code=? WHERE id=?', ('LEGACY-UNLOCATED', UNLOCATED))
    draft_location = create('DRAFT')
    gone_location = create('GONE')
    image = Path(temp) / 'photo.png'
    Image.new('RGB', (40, 40), 'blue').save(image)
    photo_id = client.post('/api/photos', headers=H, data={'photo': (io.BytesIO(image.read_bytes()), 'photo.png')}).json['id']
    for loc in (system, unlocated):
        client.post('/api/items', headers=H, json=dict(id=str(uuid.uuid4()), operation_id=str(uuid.uuid4()),
            name=loc['code'], location_id=loc['id'], photos=[photo_id]))
    def change(loc, suffix='', method='post', **fields):
        current = next(l for l in client.get('/api/locations').json if l['id'] == loc['id'])
        return getattr(client, method)('/api/locations/' + loc['id'] + suffix, headers=H, json=dict(
            version=current['version'], operation_id=str(uuid.uuid4()), reason='浏览器测试', **fields))
    server = make_server('127.0.0.1', 0, app, threaded=True)
    assert server.server_port != 8765
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f'http://127.0.0.1:{server.server_port}'
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=os.environ.get('CHROME_PATH', CHROME), headless=True)
            page = browser.new_page(viewport={'width': 390, 'height': 844}, is_mobile=True)
            errors = []
            page.on('pageerror', lambda e: errors.append(str(e)))
            page.on('dialog', lambda d: d.accept())
            page.goto(base)
            page.locator('#password').fill('browser-test')
            page.locator('#login-form button').click()
            expect(page.locator('#view-batch')).to_be_visible()
            page.locator('nav [data-view=locations]').click()
            def open_location(loc):
                page.locator(f'[data-manage-location="{loc["id"]}"]').click()
                expect(page.locator('#location-edit-dialog')).to_be_visible()
            open_location(parent)
            page.locator('#location-delete').click()
            expect(page.locator('#location-edit-status')).to_contain_text('子位置 1')
            page.locator('#location-edit-close').click()
            open_location(box)
            page.locator('#location-edit-name').fill('元件盒')
            page.locator('#location-edit-code').fill('A01')
            page.locator('#location-edit-parent').select_option('')
            page.locator('#location-edit-form button[type=submit]').click()
            expect(page.locator('#location-edit-dialog')).not_to_be_visible()
            expect(page.locator('#location-list')).to_contain_text('元件盒')
            open_location(box)
            page.locator('#location-edit-name').fill('保留未保存的文字')
            client.patch('/api/locations/' + box['id'], headers=H, json={'name': '其他客户端改名'})
            page.locator('#location-edit-form button[type=submit]').click()
            expect(page.locator('#location-edit-status')).to_contain_text('位置已被修改')
            expect(page.locator('#location-edit-name')).to_have_value('保留未保存的文字')
            page.locator('#location-edit-close').click()
            open_location(box)
            page.locator('#location-archive').click()
            expect(page.locator('#location-edit-dialog')).not_to_be_visible()
            expect(page.locator(f'#batch-location option[value="{box["id"]}"]')).to_have_count(0)
            expect(page.locator(f'#capture-location option[value="{box["id"]}"]')).to_have_count(0)
            expect(page.locator(f'#filter-location option[value="{box["id"]}"]')).to_have_count(1)
            expect(page.locator(f'#edit-location option[value="{box["id"]}"]')).to_have_count(1)
            page.locator('#location-show-archived').click()
            open_location(box)
            page.locator('#location-detail-print').click()
            expect(page.locator('#print-area img')).to_have_attribute('src', f'/api/locations/{box["id"]}/qr')
            page.locator('#close-label').click()
            page.locator('#location-edit-close').click()
            open_location(box)
            expect(page.locator('#location-archive')).to_have_text('取消归档')
            page.locator('#location-archive').click()
            expect(page.locator('#location-edit-dialog')).not_to_be_visible()
            expect(page.locator(f'#batch-location option[value="{box["id"]}"]')).to_have_count(1)
            open_location(system)
            expect(page.locator('#location-delete')).not_to_be_visible()
            expect(page.locator('#location-archive')).not_to_be_visible()
            expect(page.locator('#location-edit-code')).to_be_disabled()
            page.locator('#location-edit-name').fill('我的随身物品')
            page.locator('#location-edit-form button[type=submit]').click()
            expect(page.locator('#location-edit-dialog')).not_to_be_visible()
            open_location(unlocated)
            expect(page.locator('#location-edit-code')).to_be_disabled()
            page.locator('#location-edit-name').fill('待安排位置')
            page.locator('#location-edit-form button[type=submit]').click()
            expect(page.locator('#location-edit-dialog')).not_to_be_visible()
            page.locator('nav [data-view=find]').click()
            page.locator('#filter-state').select_option('unlocated')
            expect(page.locator('#result-count')).to_have_text('共 1 条记录')
            expect(page.locator('.item-card')).to_contain_text('UNLOCATED')
            page.locator('nav [data-view=locations]').click()
            open_location(draft_location)
            page.locator('#location-edit-name').fill('随身 / 在用')
            page.locator('#location-edit-form button[type=submit]').click()
            expect(page.locator('#location-edit-dialog')).not_to_be_visible()
            open_location(draft_location)
            expect(page.locator('#location-delete')).to_be_visible()
            expect(page.locator('#location-archive')).to_be_visible()
            page.locator('#location-edit-close').click()
            open_location(box)
            # The backend commits, but the response is lost; retry uses the same operation ID.
            def lose_response(route):
                route.fetch()
                route.abort()
            page.route('**/api/locations/' + box['id'], lose_response, times=1)
            page.locator('#location-delete').click()
            expect(page.locator('#location-edit-status')).to_contain_text('连接中断')
            page.locator('#location-delete').click()
            expect(page.locator('#location-edit-dialog')).not_to_be_visible()
            expect(page.locator(f'[data-manage-location="{box["id"]}"]')).to_have_count(0)
            # Both photo drafts retain their selected archived location across reloads and refresh.
            page.evaluate("switchView('capture')")
            page.locator('#capture-location').select_option(draft_location['id'])
            page.locator('#item-name').fill('草稿照片')
            page.locator('#album-input').set_input_files(str(image))
            expect(page.locator('#photo-preview img')).to_have_count(1)
            page.evaluate('draftChain')
            page.locator('nav [data-view=collect]').click()
            page.locator('#batch-location-picker').click()
            page.locator(f'[data-pick-location="{draft_location["id"]}"]').click()
            page.locator('#batch-files').set_input_files(str(image))
            expect(page.locator('#batch-photo-draft img')).to_have_count(1)
            page.evaluate('batchLocalChain')
            assert change(draft_location, '/archive', archived=True).status_code == 200
            page.reload()
            expect(page.locator('#view-collect')).to_be_visible()
            page.locator('nav [data-view=collect]').click()
            expect(page.locator('#batch-location')).to_have_value(draft_location['id'])
            expect(page.locator('#batch-location option:checked')).to_contain_text('已归档')
            expect(page.locator('#batch-photo-draft img')).to_have_count(1)
            page.evaluate("switchView('capture')")
            expect(page.locator('#capture-location')).to_have_value(draft_location['id'])
            expect(page.locator('#capture-location option:checked')).to_contain_text('已归档')
            expect(page.locator('#photo-preview img')).to_have_count(1)
            page.evaluate('refresh()')
            expect(page.locator('#capture-location')).to_have_value(draft_location['id'])
            # A deleted location cannot strand an uploaded queue photo: repair changes only location.
            page.locator('#capture-location').select_option(gone_location['id'])
            page.route('**/api/items', lambda route: route.abort() if route.request.method == 'POST' else route.continue_())
            page.locator('#save-item').click()
            expect(page.locator('#queue-count')).to_have_text('1')
            expect(page.locator('#queue-list')).to_contain_text('连接中断')
            before = page.evaluate('queueSnapshot()')[0]
            assert before['uploaded'] and before['photos']
            assert change(gone_location, '/archive', archived=True).status_code == 200
            page.evaluate('refresh()')
            expect(page.locator('#queue-list option:checked')).to_contain_text('已归档')
            assert change(gone_location, method='delete').status_code == 200
            page.unroute('**/api/items')
            page.locator('#retry-all').click()
            expect(page.locator('#queue-list [data-repair-location]')).to_be_visible()
            expect(page.locator('#queue-list option:checked')).to_contain_text('已删除')
            retained = page.evaluate('queueSnapshot()')[0]
            assert retained['uploaded'] == before['uploaded'] and len(retained['photos']) == len(before['photos'])
            page.locator('#queue-list [data-queue-location]').select_option(system['id'])
            page.locator('#queue-list [data-repair-location]').click()
            expect(page.locator('#queue-count')).to_have_text('0')
            saved = next(i for i in client.get('/api/items').json if i['id'] == before['data']['id'])
            assert saved['location_id'] == CARRY and saved['photos'] == before['uploaded']
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            assert not errors, errors
            browser.close()
            print('Mobile location edit, conflict, archive, QR, deletion and lost-response retry passed')
    finally:
        server.shutdown()
