"""Minimal F6 list/detail integration at mobile width; temporary synthetic data."""
import os
from pathlib import Path
import sys
import tempfile
import threading
from datetime import date, timedelta
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from playwright.sync_api import sync_playwright, expect
from werkzeug.serving import make_server
from app import create_app
from test_app import H, uid
from test_consumables import make, attrs, remaining, action_payload

CHROME = '/Users/kun/Library/Caches/ms-playwright/chromium-1234/chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing'
with tempfile.TemporaryDirectory() as temp:
    app = create_app(Path(temp)/'data', password='browser-test', testing=True)
    client = app.test_client()
    client.post('/api/login', headers=H, json={'password': 'browser-test'})
    loc = client.post('/api/locations', headers=H, json=dict(id=uid(), code='A01', name='合成耗材盒')).json
    item = make(client, loc['id'], name='PLA 测试耗材 <script>')
    observed = (date.today()-timedelta(days=2)).isoformat()
    with patch('inventory.items.attributes.now', return_value=observed+'T12:00:00Z'):
        attrs(client, item, **remaining(moisture_proof='是', expires_on=(date.today()+timedelta(days=5)).isoformat()))
    server = make_server('127.0.0.1', 0, app, threaded=True)
    assert server.server_port != 8765
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=os.environ.get('CHROME_PATH', CHROME), headless=True)
            page = browser.new_page(viewport={'width':390, 'height':844}, is_mobile=True)
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.goto(f'http://127.0.0.1:{server.server_port}')
            page.locator('#password').fill('browser-test')
            page.locator('#login-form button').click()
            expect(page.locator('#view-batch')).to_be_visible()
            page.locator('nav [data-view=find]').click()
            page.locator('#open-consumables').click()
            expect(page.locator('#view-consumables')).to_be_visible()
            expect(page.locator('#consumables-list')).to_contain_text('PLA 测试耗材 <script>')
            expect(page.locator('#consumables-list')).to_contain_text('打印前先烘干')
            expect(page.locator('#consumables-list')).to_contain_text('估计还能用 23 天')
            expect(page.locator('#consumables-list')).to_contain_text('分类默认速度')
            expect(page.locator('#consumables-list')).to_contain_text('约 0.46 卷')
            expect(page.locator('#consumables-list')).to_contain_text('上次记录 '+observed+'：0.5 卷')
            for mode in ('restock', 'expiry', 'moisture'):
                page.locator('#consumables-filter').select_option(mode)
                expect(page.locator('#consumables-list')).to_contain_text('PLA 测试耗材')
            page.locator('[data-consumable]').click()
            expect(page.locator('#detail-dialog')).to_be_visible()
            expect(page.locator('[data-attribute-key=remaining_quantity]')).to_have_value('0.5')
            page.locator('#close-detail').click()
            # Writes through the same HTTP contract used by MCP; list refresh reflects the new timer.
            response = client.post(f'/api/consumables/{item["id"]}/actions', headers=H,
                                   json=action_payload('replace_desiccant'))
            assert response.status_code == 200
            page.locator('#refresh-consumables').click()
            expect(page.locator('#consumables-status')).to_have_text('当前清单没有待办')
            page.locator('#consumables-filter').select_option('all')
            expect(page.locator('#consumables-list')).to_contain_text('下次更换')
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            Path('artifacts/restock').mkdir(parents=True, exist_ok=True)
            page.screenshot(path='artifacts/restock/formal-mobile.png', full_page=True)
            page.set_viewport_size({'width':1365, 'height':844})
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            page.locator('#close-consumables').click()
            expect(page.locator('#view-find')).to_be_visible()
            assert not errors, errors
            browser.close()
            print('PASS: consumables list, filters, attribute detail, timer refresh, escaped names, mobile/desktop layout')
    finally:
        server.shutdown()
