"""Issue #52 removes project presentation while retaining inventory guards and backend balances."""
import os
from pathlib import Path
import sys
import tempfile
import threading

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from playwright.sync_api import sync_playwright, expect
from werkzeug.serving import make_server
from app import create_app
from test_app import H, uid
from test_reservations import make_item, create_project, move

CHROME = '/Users/kun/Library/Caches/ms-playwright/chromium-1234/chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing'
with tempfile.TemporaryDirectory() as temp:
    app = create_app(Path(temp) / 'data', password='browser-test', testing=True)
    client = app.test_client()
    client.post('/api/login', headers=H, json={'password': 'browser-test'})
    loc = client.post('/api/locations', headers=H, json=dict(id=uid(), code='A01', name='合成元件盒')).json
    item = make_item(client, loc['id'], name='测试开发板', quantity=3)
    unknown = make_item(client, loc['id'], name='未知数量器件', precision='unknown', quantity=None)
    project = create_project(client, '温湿度显示器')
    reserved = move(client, project, 'reserve', item, 2)
    held = move(client, reserved.json['project'], 'checkout', item, 1, disposition='hold')
    move(client, held.json['project'], 'intend', unknown)
    server = make_server('127.0.0.1', 0, app, threaded=True)
    assert server.server_port != 8765
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=os.environ.get('CHROME_PATH', CHROME), headless=True)
            page = browser.new_page(viewport={'width': 390, 'height': 844}, is_mobile=True)
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.goto(f'http://127.0.0.1:{server.server_port}')
            page.locator('#password').fill('browser-test')
            page.locator('#login-form button').click()
            expect(page.locator('#view-batch')).to_be_visible()
            page.locator('nav [data-view=find]').click()
            page.locator(f'#inventory-grid [data-item="{item["id"]}"]').click()
            expect(page.locator('#item-stock,#view-projects,nav [data-view=projects]')).to_have_count(0)
            balance=client.get(f'/api/items/{item["id"]}').json['availability']
            assert (balance['available'],balance['reserved'],balance['held']) == (1,1,1)
            page.locator('#edit-quantity').fill('0')
            page.locator('#edit-save').click()
            expect(page.locator('#edit-save-status')).to_contain_text('保存未完成')
            expect(page.locator('#edit-quantity')).to_have_value('0')
            assert client.get(f'/api/items/{item["id"]}').json['availability']==balance
            page.locator('#close-detail').click()
            assert len(client.get('/api/projects').json['projects']) == 1
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            for width in (390, 1365):
                page.set_viewport_size({'width': width, 'height': 844})
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            assert not errors, errors
            browser.close()
            print('PASS: project UI retired, backend balances preserved, reserved quantity guard, mobile/desktop layout')
    finally:
        server.shutdown()
