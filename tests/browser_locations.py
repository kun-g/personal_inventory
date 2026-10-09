"""Mobile location management regression on a temporary server; never accesses real inventory."""
import os
from pathlib import Path
import sys
import tempfile
import threading
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from playwright.sync_api import sync_playwright, expect
from werkzeug.serving import make_server
from app import create_app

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
    system = create('CARRY')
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
            page.locator(f'[data-label="{box["id"]}"]').click()
            expect(page.locator('#print-area img')).to_have_attribute('src', f'/api/locations/{box["id"]}/qr')
            page.locator('#close-label').click()
            open_location(box)
            expect(page.locator('#location-archive')).to_have_text('取消归档')
            page.locator('#location-archive').click()
            expect(page.locator('#location-edit-dialog')).not_to_be_visible()
            expect(page.locator(f'#batch-location option[value="{box["id"]}"]')).to_have_count(1)
            open_location(system)
            expect(page.locator('#location-delete')).not_to_be_visible()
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
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            assert not errors, errors
            browser.close()
            print('Mobile location edit, conflict, archive, QR, deletion and lost-response retry passed')
    finally:
        server.shutdown()
