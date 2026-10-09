"""F7 minimal project UI, lost-response retry and 390px layout; synthetic temporary data only."""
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
            expect(page.locator('#item-stock')).to_contain_text('可用：1 块 · 预留：1 块 · 项目占用：1 块')
            expect(page.locator('#item-stock')).to_contain_text('温湿度显示器')
            page.locator('#close-detail').click()
            page.locator(f'#inventory-grid [data-item="{unknown["id"]}"]').click()
            expect(page.locator('#item-stock')).to_contain_text('待确认（数量未知）')
            expect(page.locator('#item-stock')).to_contain_text('意向')
            page.locator('#close-detail').click()
            page.locator('nav [data-view=projects]').click()
            expect(page.locator('#project-list')).to_contain_text('温湿度显示器')
            page.locator(f'[data-project="{project["id"]}"]').click()
            expect(page.locator('#project-materials')).to_contain_text('项目占用 1 块')
            expect(page.locator('#project-materials')).to_contain_text('意向')
            # Server commits, then the network response disappears. Retry must reuse the operation id.
            discarded = []
            def lose_first_response(route):
                if route.request.method == 'POST' and not discarded:
                    result = route.fetch()
                    assert result.status == 201
                    discarded.append(True)
                    route.abort()
                else:
                    route.continue_()
            page.route('**/api/projects', lose_first_response)
            page.locator('#project-name').fill('弱网重试项目')
            page.locator('#project-goal').fill('验证响应丢失不重复创建')
            page.locator('#project-create').click()
            expect(page.locator('#project-create-status')).to_contain_text('连接中断')
            page.locator('#project-create').click()
            expect(page.locator('#project-create-status')).to_have_text('项目已创建')
            expect(page.locator('#project-list')).to_contain_text('弱网重试项目')
            assert len(client.get('/api/projects').json['projects']) == 2
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            for width in (390, 1365):
                page.set_viewport_size({'width': width, 'height': 844})
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            assert not errors, errors
            browser.close()
            print('PASS: project list/materials, detail balances/intents, lost-response retry, mobile/desktop layout')
    finally:
        server.shutdown()
